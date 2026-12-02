"""Tool dispatch, error copy, and reply formatting/sanitization for research dialogues."""
from __future__ import annotations

import hashlib
import json
import re
import time

import dialogue_style
import fish_policy as fp
import style_guard
from web_guard import public_url


def growing(c):
    return c.get('behavior', {}).get('style_mode') == 'growth'


def style_check_mode(c):
    value = str((c.get('behavior') or {}).get('style_check') or '').strip().lower()
    if value in ('off', 'log', 'enforce'):
        return value
    # 本轮灰度：growth 默认只记录，guided 沿用旧强制检查。
    return 'log' if growing(c) else 'enforce'


class ReplyLimitError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


SEGMENT_END = '。！？!?…；;\n'
THINK_TAG = re.compile(r'</?(?:think|thinking|reasoning)(?:\s+[^>]*)?>', re.I)
STAR_ACTION = re.compile(r'\*（[^）\n]{1,80}）\*')
LEADING_ACTION = re.compile(
    r'^\s*（(?:把|将|拿|接|抬|低|转|笑|叹|看|听|站|坐|伸|收|点|摇|皱|抿|眨|扶|按|搁|抱|凑|停|愣|沉|默|轻|忍|吸|吐|歪|挠|抓|拍|敲|推|拉|放|合|打|摸|蹭|哼|咳|顿|回|走|靠|蹲|趴|躺|闭|睁|垂|弯|扬|挑|翻|摊|耸肩|咬|舔|缩|躲|指尖|声音|语气)[^）\n]{0,60}）\s*')
HEADING = re.compile(r'^\s{0,3}#{1,6}\s+', re.M)
BULLET = re.compile(r'^\s*(?:[-*+•]|\d+[.、)])\s+', re.M)
INLINE_URL = re.compile(r'https?://\S+')
SOURCE_LABEL = re.compile(r'\n+来源[:：]\s*\S*\s*$')


def sanitize_reply_text(text, *, kind='chat', allow_links=False, allow_actions=False):
    """Remove provider/role-play artefacts before a reply can reach the group.

    The persona already forbids stage directions and the JSON protocol already
    rejects provider reasoning, yet a model can still place ``</think>`` inside
    the answer or wrap an action in full-width brackets.  This gate only removes
    visibly non-dialogue wrappers; ordinary punctuation and wording are kept.
    """
    if not isinstance(text, str):
        return text
    value = THINK_TAG.sub('', text)
    for _ in range(0 if allow_actions else 3):
        previous = value
        value = STAR_ACTION.sub('', value)
        value = LEADING_ACTION.sub('', value, count=1)
        if value == previous:
            break
    if kind == 'chat' and '```' not in value:
        if not allow_actions:
            value = HEADING.sub('', value)
            value = BULLET.sub('', value)
            value = re.sub(r'\*\*|__|`', '', value)
        if not allow_links:
            value = INLINE_URL.sub('', value)
            value = SOURCE_LABEL.sub('', value)
        value = re.sub(r'\n{2,}', '\n', value)
    return value.strip()


def format_reply(c, event, result, body=None):
    # Operate only on parsed fields. Overlong output is rejected as a whole, never sliced.
    b = c['behavior']
    text = result['text'] if body is None else body
    kind = result.get('kind', 'chat')
    mode = style_check_mode(c)
    asks_link = bool(re.search(r'链接|网址|地址|来源|出处|url', getattr(event, 'text', '') or '', re.I))
    verbatim = dialogue_style.preserve_requested_text(getattr(event, 'text', ''))
    text = sanitize_reply_text(text, kind=kind, allow_links=kind == 'knowledge' or asks_link, allow_actions=(mode != 'enforce'))
    if not verbatim and mode == 'enforce':
        text = style_guard.finalize(text)
    text = re.sub(r'[\x00-\x08\x0b-\x1f\x7f]', '', text).strip()
    limit = b['serious_reply_chars'] if result.get('kind') in ('knowledge', 'discussion', 'clarify') or fp.SERIOUS.search(event.text) else b['reply_chars']
    if len(text) > limit:
        raise ReplyLimitError('reply_body_limit')
    comment = result.get('news_comment') if result.get('evidence_notice') else ''
    if comment and len(text) + 1 + len(comment) <= limit:
        text += '\n' + comment
    links = result.get('links') or []
    max_links = max(3, int(((c or {}).get('search') or {}).get('count') or 3))
    if len(links) > max_links or any(not public_url(url) for url in links):
        raise ReplyLimitError('reply_sources_invalid')
    notice = result.get('evidence_notice') if links else ''
    area = '\n'.join([notice, *links] if notice else links)
    if len(area) > b['source_links_chars']:
        raise ReplyLimitError('reply_source_limit')
    return text + ('\n' + area if area else '')


def split_chat_reply(c, event, result, text, sticker=None):
    """Split an already-generated plain-chat reply locally; never calls a model."""
    b = c['behavior']
    if not b.get('segment_chat_replies') or not text:
        return [text]
    if sticker or result.get('links') or result.get('kind') in ('knowledge', 'discussion', 'clarify', 'task'):
        return [text]
    request = getattr(event, 'text', '') or ''
    explicit_segments = bool(re.search(r'按(?:正常|自然)?(?:文字)?分条发送|正常分条发送', request))
    if fp.SERIOUS.search(request) and not explicit_segments:
        return [text]
    if '```' in text or re.search(r'https?://', text):
        return [text]
    sentences, start, nesting = [], 0, []
    pairs = {'“': '”', '‘': '’', '「': '」', '『': '』', '《': '》', '（': '）', '(': ')', '[': ']', '【': '】'}
    for index, char in enumerate(text):
        if nesting and char == nesting[-1]:
            nesting.pop()
        elif char in pairs:
            nesting.append(pairs[char])
        elif char == '"':
            if nesting and nesting[-1] == '"':
                nesting.pop()
            else:
                nesting.append('"')
        if char in SEGMENT_END and not nesting:
            if index + 1 < len(text) and text[index + 1] in '。！？!?…；;':
                continue
            sentences.append(text[start:index + 1])
            start = index + 1
    if start < len(text):
        sentences.append(text[start:])
    # Consecutive newlines are formatting, not sendable messages. Keep every
    # character while attaching whitespace-only fragments to a real sentence.
    merged = []
    prefix = ''
    for sentence in sentences:
        if not sentence.strip():
            if merged:
                merged[-1] += sentence
            else:
                prefix += sentence
        else:
            merged.append(prefix + sentence)
            prefix = ''
    if prefix and merged:
        merged[-1] += prefix
    sentences = merged
    if b.get('_natural_segment_replies'):
        # One to three coherent bubbles without losing or rewriting a sentence.
        if len(sentences) < 2:
            return [text]
        maximum = min(3, b['segment_max_parts'])
        if maximum < 2:
            return [text]
        if len(sentences) <= maximum:
            return sentences
        return sentences[:maximum - 1] + [''.join(sentences[maximum - 1:])]
    if len(text) <= b['segment_chars']:
        return [text]
    chars = b['segment_chars']
    if any(len(sentence) > chars for sentence in sentences):
        return [text]
    parts, current = [], ''
    for sentence in sentences:
        if current and len(current) + len(sentence) > chars:
            parts.append(current)
            current = sentence
        else:
            current += sentence
    if current:
        parts.append(current)
    if len(parts) < 2 or len(parts) > b['segment_max_parts'] or ''.join(parts) != text:
        return [text]
    return parts


def tools(fetch=False, *, search=True):
    values = []
    if search:
        values.append({'type': 'function', 'function': {'name': 'web_search', 'description': 'Search public sources using full dialogue.',
                'parameters': {'type': 'object', 'properties': {'query': {'type': 'string', 'maxLength': 120}}, 'required': ['query'], 'additionalProperties': False}}})
    if fetch:
        values.append({'type': 'function', 'function': {'name': 'web_fetch', 'description': 'Read a returned source_id.',
                       'parameters': {'type': 'object', 'properties': {'source_id': {'type': 'string'}}, 'required': ['source_id'], 'additionalProperties': False}}})
    return values


ERRORS = {'search_disabled': '联网搜索未启用，本轮没有查询。',
        'media_send_failed': '图片发送未完成，本次未取得图片成功回执；请查看连接与操作诊断。',
        'media_not_sent': '这次没有执行图片发送，原图未发出；没有把口头回应当作发送成功。',
        'required_tool_not_called': '这次模型没有执行要求的图片发送工具，原图未发出；本条没有自动重试。',
        'required_search_not_called': '这次模型没有执行联网搜索，本轮没有查询，不能用历史结果代替。',
        'approval_required': '本群联网搜索额度已用完或正在冷却，已向管理员请示；批准后再搜。',
        'approval_pending': '已经有一条搜索请求在等管理员批准，请稍等。',
        'required_fetch_not_called': '这次模型没有执行网页正文抓取，尚未读取原文，不能仅用搜索摘要代替。',
        'fetch_timeout': '网页正文抓取超时，本轮未取得原文。',
        'output_truncated': '这次生成被输出上限截断，未发布不完整答案；没有自动重试，请缩小问题范围后再问。',
        'model_finish_invalid': '模型没有返回有效的完成标记，本轮未发布答案，也未自动重试。',
        'reply_body_limit': '这次回答超过正文长度上限，未发送不完整内容；请缩小问题范围。',
        'reply_source_limit': '这次来源链接合计超出上限，未截断网址或发布缺少来源的答案。',
        'reply_sources_invalid': '本轮来源对应关系无效，证据不足，未发布答案。',
        'search_quota': '搜索/网页读取额度已耗尽，本轮查询未执行；额度恢复后可再查。',
        'budget_cost': '本地估算费用预算不足，查询未执行。',
        'blocked:budget_exceeded': '中央预算不足，本轮查询未执行。',
        'blocked:budget_unavailable': '中央预算账本暂不可用，本轮查询未执行。',
        'no_results': '搜索已执行，但返回结果为空，无法据此作答。',
        'search_failed': '搜索接口调用失败，本轮未取得资料，不能据此说网上没有。',
        'timeout': '搜索接口超时，本轮未取得资料。',
        'fetch_disabled': '网页正文读取未启用，本轮未读取页面。',
        'js_rendered_empty': '该页面正文依赖前端脚本动态渲染，静态抓取未取得正文内容。',
        'empty_page': '页面返回空正文，尚无足够证据。',
        'unsupported_content_type': '该链接返回的内容类型不支持正文读取。',
        'unsupported_content_encoding': '该页面使用了不支持的响应压缩格式，尚未读取正文。',
        'invalid_content_encoding': '网页响应压缩数据损坏，未能读取正文。',
        'response_too_large': '网页响应体积超过读取上限，未能读取完整正文。',
        'encrypted_pdf': '该 PDF 文档已加密，无法直接读取正文。',
        'pdf_unreadable': '该 PDF 文件无法解析，尚未取得正文。',
        'page_unavailable': '网页连接或传输失败，暂未能打开页面。',
        'dns_unavailable': '该网页域名解析失败，未能打开页面。',
        'private_destination': '出于安全限制，不读取内网或本地地址。',
        'public_https_required': '出于安全限制，只读取公开 HTTPS 网页。',
        'fetch_failed': '页面无法读取，尚未取得页面正文。',
        'empty': '页面返回空正文，尚无足够证据。',
        'bad_tool_arguments': '工具参数不完整或无效，本轮未完成查询。',
        'tool_limit': '本轮工具调用上限已到；现有证据不足，暂不能确认。',
        'model_call_limit': '本轮模型请求上限已到，未完成查询作答；没有自动重试。',
        'input_limit': '这次问题和引用内容有点长，请把关键问题或引用精简一下。',
    'native_collection_unknown': 'QQ收藏回执未知，请先在QQ核对；本条不会自动重试，也不算已收藏成功。',
    'native_collection_failed': '未取得QQ收藏成功回执；本地保存与QQ收藏分开，未宣称已加入QQ收藏。',
    'local_collection_failed': '本地表情保存未完成，请检查空间与存储权限；没有加入QQ收藏。',
        'invalid_response': '本轮回答格式不完整，未确认有效结论。',
        'answer_unavailable': '查到了资料，但这次没整理出有效回答。',
        'not_searched': '本轮未执行联网搜索，暂不能提供经查询核实的结论。',
        'no_progress': '同一工具和参数没有产生新结果，已停止重复调用。',
        'media_budget_exhausted': '本次图片处理超过单次时间预算，已停止，未重发原图。',
        'insufficient': '已有资料不足以支持结论，暂不能确认。',
        'insufficient_after_fetch': '已读取该页面正文，但其中没有你问的那项数据；没有替你编一个数值。'}


def error_text(code):
    if str(code).startswith('fetch_http_'):
        return '网页读取服务返回 ' + str(code)[11:] + '，尚未取得正文；没有用摘要或常识冒充原文。'
    if str(code).startswith('http_'):
        return '搜索服务返回 ' + str(code) + '，本轮未取得所需资料。'
    return ERRORS.get(code, '本轮查询受阻（' + str(code)[:40] + '），未确认结论。')


def user_error_text(code):
    """Short, truthful chat copy; the diagnostic code stays in the local trace."""
    code = str(code)
    if code == 'js_rendered_empty':
        return '这个网页正文是前端脚本动态加载的，我还读不到正文。'
    if code == 'fetch_disabled':
        return '现在没有开启网页读取，我还打不开链接。'
    if code in ('unsupported_content_type', 'unsupported_content_encoding', 'invalid_content_encoding', 'response_too_large', 'encrypted_pdf', 'pdf_unreadable'):
        return '这个链接的格式或体积超出了当前网页读取范围，我还读不到正文。'
    if code in ('fetch_failed', 'fetch_timeout', 'empty', 'empty_page', 'page_unavailable', 'dns_unavailable', 'redirect_limit') or code.startswith('fetch_http_'):
        return '网页这次没打开，我还看不到正文。'
    if code == 'insufficient_after_fetch':
        return '网页看到了，但里面没找到你问的那项。'
    if code in ('budget_cost', 'blocked:budget_exceeded', 'blocked:budget_unavailable', 'search_quota'):
        return '这会儿的查询额度不够，暂时查不了。'
    if code == 'search_disabled':
        return '现在没有开启联网，我还没查过。'
    if code in ('media_send_failed', 'media_not_sent', 'required_tool_not_called'):
        return '图片这次没确认发成功。'
    if code in ('native_collection_unknown', 'native_collection_failed'):
        return 'QQ收藏还没确认成功，可以先在QQ里看一下。'
    if code == 'local_collection_failed':
        return '这张图暂时没存好。'
    if code in ('input_limit', 'reply_body_limit', 'reply_source_limit', 'output_truncated'):
        return '这次内容没能完整处理，可以先缩小一点范围。'
    if code in ('no_progress', 'media_budget_exhausted'):
        return '这次图片处理没有新进展，先停下来了。'
    if code in ('required_search_not_called', 'required_fetch_not_called', 'not_searched'):
        return '这次没有完成查询，我还不能说已经核实。'
    if code == 'insufficient':
        return '这次查到的内容还不足以确认，换个更具体的问法我再查。'
    if code == 'no_results':
        return '刚才联网搜过了，但这组关键词暂时没查到结果，换个更具体的词我再试。'
    if code in ('tool_limit', 'model_call_limit', 'no_progress'):
        return '刚才想得有点卡壳，换个问法或者等会儿再问我呀。'
    return '刚刚没接顺，再和我说一遍吧？'


SELF_TOOLS = frozenset((
    'search_group_history', 'remember_style', 'choose_self_name', 'remember_self',
    'revise_self_memory', 'forget_self_memory', 'rest_proactive', 'set_self_reminder',
    'poke_chat_member', 'react_to_chat_message', 'recall_own_message',
    'send_group_forward_msg', 'send_profile_like', 'pin_essence_message',
    'send_morning_briefing', 'world_act', 'world_write_note', 'world_feed',
    'world_interact', 'world_status', 'world_request',
))


class ToolExecutorMixin:
    """Mixin implementing tool dispatch and media/self tool helpers for Dialogue."""

    def retain_media_exchange(self, calls, outcomes):
        """Keep the full assistant/tool exchange inside one tool transaction.

        Protocol compatibility needs the assistant message that carried the tool
        calls (including the reasoning content when the vendor requires it to be
        echoed) followed by one tool message per call. Nothing here is copied to
        audit logs, long-term memory or the permanent prompt.
        """
        if not isinstance(calls, list) or not calls:
            return
        assistant = dict(self.assistant_message) if isinstance(self.assistant_message, dict) else {}
        tool_calls = []
        for index, call in enumerate(calls):
            if not isinstance(call, dict):
                continue
            fn = call.get('function') if isinstance(call.get('function'), dict) else {}
            call_id = call.get('id') or 'call-' + str(len(self.media_messages) // 2 + index + 1)
            entry = dict(id=call_id, type='function',
                function=dict(name=str(fn.get('name') or ''), arguments=str(fn.get('arguments') or '{}')))
            if isinstance(call.get('extra_content'), dict):
                entry['extra_content'] = call['extra_content']
            tool_calls.append(entry)
        if not tool_calls:
            return
        payload = dict(role='assistant', content=str(assistant.get('content') or ''), tool_calls=tool_calls)
        reasoning = assistant.get('reasoning_content')
        if isinstance(reasoning, str) and reasoning:
            # Bounded and transaction-only; never logged or stored as memory.
            payload['reasoning_content'] = reasoning[:12000]
        self.media_messages.append(payload)
        for index, tool_call in enumerate(tool_calls):
            call, error = outcomes[index] if index < len(outcomes) else ({}, '')
            result = next((x for x in reversed(self.events)
                         if x.get('tool') == tool_call['function']['name']), {})
            if error == 'no_results':
                value = dict(error='no_results', message='该关键词未检索到结果；请精简或更换更通用的关键词重新 web_search，或在无法查到时如实说明。')
            elif error == 'soft_media_unavailable':
                value = dict(error='media_unavailable', message='该编号或引用中没有可额外读取的本地条目/原图；如消息或上下文中已传入原图，直接根据画面内容自然回应即可，不要重复调用该工具。')
            else:
                value = result.get('result', {}) if not error else dict(error=error, diagnostic=result.get('diagnostic'))
            text = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
            if len(text) > 6000:
                text = text[:6000] + '…'
            self.media_messages.append(dict(role='tool', tool_call_id=tool_call['id'], content=text))
        # The transaction is bounded: keep the newest exchanges only, and never
        # start the retained slice with an orphan tool message.
        if len(self.media_messages) > 18:
            self.media_messages = self.media_messages[-18:]
            while self.media_messages and self.media_messages[0].get('role') == 'tool':
                self.media_messages.pop(0)

    def send_sticker_field(self, name):
        """Send the optional JSON sticker field; tool calls stay available too."""
        if getattr(self.e, 'native_media_outcome', None):
            return
        opportunity = getattr(self.e, 'sticker_opportunity', {}) or {}
        if not (opportunity.get('selected') or getattr(self.e, 'media_lookup_required', False)):
            self._record_thought(dict(
                kind='decision', stage='sticker_skipped', stage_label='表情附加未触发',
                note=f'模型填写了 sticker=「{str(name)[:40]}」，但本轮未选中表情机会（{opportunity.get("reason","未达发图频控窗口")}），未附带发送。',
            ))
            return
        adapter = getattr(self.ctrl, 'capabilities', None)
        execute = getattr(adapter, 'execute', None)
        if not callable(execute):
            return
        t0 = time.perf_counter()
        try:
            value, _ = execute(self.e, 'send_chat_sticker', dict(filename=name))
        except Exception as exc:
            self._record_thought(dict(
                kind='tool', tool='json_sticker_field', implicit=True,
                arguments=dict(sticker=name), ok=False, error=type(exc).__name__,
                result=dict(exception_type=type(exc).__name__), elapsed_ms=(time.perf_counter() - t0) * 1000,
            ))
            trace = getattr(self.ctrl, 'trace', None)
            if callable(trace):
                trace(self.e, 'sticker_field_failed', exception_type=type(exc).__name__)
            return
        state = value.get('state') if isinstance(value, dict) else ''
        self._record_thought(dict(
            kind='tool', tool='json_sticker_field', implicit=True,
            arguments=dict(sticker=name), ok=(state == 'SUCCEEDED'),
            error='' if state == 'SUCCEEDED' else str(state or 'failed').lower(),
            result=value if isinstance(value, dict) else {},
            elapsed_ms=(time.perf_counter() - t0) * 1000,
        ))
        if isinstance(value, dict) and value.get('state') in ('SUCCEEDED', 'UNKNOWN'):
            trace = getattr(self.ctrl, 'trace', None)
            if callable(trace):
                trace(self.e, 'sticker_field', state=value.get('state'), filename=name[:80])

    def _fallback_send(self):
        """An explicit image request must not end as a promise when the model fails."""
        if not getattr(self.e, 'media_lookup_required', False) or getattr(self.e, 'native_media_outcome', None):
            return False
        adapter = getattr(self.ctrl, 'capabilities', None)
        sender = getattr(adapter, 'send_best_match', None)
        if not callable(sender):
            return False
        try:
            value = sender(self.e, getattr(self.e, 'text', ''))
        except Exception as exc:
            self._audit('media_fallback_send_failed', exception_type=type(exc).__name__)
            trace = getattr(self.ctrl, 'trace', None)
            if callable(trace):
                trace(self.e, 'media_fallback_failed', source='match', exception_type=type(exc).__name__)
            return False
        if isinstance(value, dict) and value.get('state') in ('SUCCEEDED', 'UNKNOWN'):
            trace = getattr(self.ctrl, 'trace', None)
            if callable(trace):
                trace(self.e, 'media_fallback', state=value.get('state'), source='match')
            return True
        return False

    def execute_self(self, call, name, fn):
        """Local writes retain normal round limits and return real tool receipts."""
        if self.ctrl.generation_block(self.e):
            return 'stopped'
        adapter = getattr(self.ctrl, 'capabilities', None)
        cache = getattr(self, 'self_calls', None)
        if cache is None:
            self.self_calls = cache = {}
        call_id = call.get('id')
        if call_id is not None and (not isinstance(call_id, str) or not 1 <= len(call_id) <= 200):
            return 'bad_tool_arguments'
        signature = json.dumps(fn, sort_keys=True, ensure_ascii=False)
        if call_id and call_id in cache:
            previous = cache[call_id]
            if previous['signature'] != signature:
                return 'bad_tool_arguments'
            self.events.append(previous['event'])
            return ''
        used = getattr(self, 'self_tool_calls', 0)
        if used + sum(self.counts.values()) >= self.ctrl.c['search']['max_tool_calls']:
            self._record_thought(dict(kind='tool', call_id=call_id or '', tool=name, arguments=fn.get('arguments', ''), ok=False, error='tool_limit', result=dict(error='tool_limit')))
            return 'tool_limit'
        self.self_tool_calls = used + 1
        code = 'self_tool_unavailable'
        t0 = time.perf_counter()
        parsed_args = fn.get('arguments', '')
        try:
            schema = next((t['function']['parameters'] for t in adapter.tools(self.e)
                         if t.get('function', {}).get('name') == name), None) if adapter else None
            if schema is None:
                raise ValueError()
            code = 'bad_tool_arguments'
            args = json.loads(fn.get('arguments', ''))
            parsed_args = args
            if not isinstance(args, dict) or set(args) - set(schema['properties']) or set(schema.get('required', [])) - set(args):
                raise ValueError()
            for key, value in args.items():
                prop = schema['properties'][key]
                kind = prop.get('type')
                if ((kind == 'string' and (not isinstance(value, str) or len(value) > prop.get('maxLength', 10000)))
                        or (kind == 'integer' and (type(value) is not int or value < prop.get('minimum', value) or value > prop.get('maximum', value)))
                        or (kind == 'boolean' and type(value) is not bool)
                        or (kind == 'array' and (not isinstance(value, list) or len(value) > prop.get('maxItems', 50)))
                        or ('enum' in prop and value not in prop['enum'])):
                    raise ValueError()
            code = 'self_tool_not_saved'
            value, _ = adapter.execute(self.e, name, args)
            event = dict(tool=name, ok=True, result=value)
        except Exception as exc:
            # A failed write is reported to the model, never described as saved.
            # Definite pre-transport action rejections stay distinct from ambiguous UNKNOWN.
            explicit_code = getattr(exc, 'code', None)
            if explicit_code in ('action_not_executed', 'self_tool_not_saved', 'self_tool_result_unknown'):
                code = explicit_code
                d = dict(code=explicit_code, exception_type=type(exc).__name__)
            elif type(exc).__name__ in ('SendFailed', 'RuntimeBlocked', 'EngineBlocked'):
                code = 'action_not_executed'
                d = dict(code=code, exception_type=type(exc).__name__)
            else:
                from chatlocal.growth_diagnostics import failure
                d = failure(exc, 'persistence')
                if code == 'self_tool_not_saved' and d['code'] == 'unexpected_error':
                    code = 'self_tool_result_unknown'
                elif d['code'] == 'insight_conflict':
                    code = 'insight_conflict'
            messages = {
                'self_tool_unavailable': '当前工具未获准使用。',
                'bad_tool_arguments': '工具参数不符合要求，未执行。',
                'action_not_executed': '本次动作在发送前未通过校验或被取消，明确未向 QQ 执行；请勿声称或暗示已经执行成功，直接继续正常聊天即可。',
                'self_tool_not_saved': '本次操作未能确认保存。',
                'self_tool_result_unknown': '本次操作结果无法确认，请核对记录，不要自动重复写入或直接声称成功。',
                'insight_conflict': '已有相同类型和内容的风格记忆，请保留原条目或使用不同内容。',
            }
            payload = dict(saved=False, error=code, message=messages[code], diagnostic=d)
            if code == 'action_not_executed':
                payload['executed'] = False
            event = dict(tool=name, ok=False, result=payload)
        self.events.append(event)
        if call_id:
            cache[call_id] = dict(signature=signature, event=event)
        self._record_thought(dict(
            kind='tool', call_id=call_id or '', tool=name, arguments=parsed_args,
            ok=event['ok'], error='' if event['ok'] else str(event['result'].get('error', '')),
            result=event['result'], elapsed_ms=(time.perf_counter() - t0) * 1000,
        ))
        self.ctrl.trace(self.e, 'self_tool', tool=name, ok=event['ok'], error=event['result'].get('error', ''))
        return ''

    def execute(self, call):
        s = self.ctrl.c['search']
        fn = call.get('function') if isinstance(call, dict) else None
        if not isinstance(fn, dict):
            return 'bad_tool_arguments'
        name = fn.get('name')
        kind = {'web_search': 'search', 'web_fetch': 'fetch'}.get(name)
        # Same tool + same arguments + no new state is a loop, not progress.
        # Send/collect are excluded because their idempotency and UNKNOWN rules
        # already decide whether a replay is allowed.
        if name not in ('send_chat_sticker', 'collect_chat_sticker', 'make_meme_sticker') and name not in SELF_TOOLS:
            signature = name + '|' + json.dumps(fn.get('arguments', ''), sort_keys=True, ensure_ascii=False)
            seen = self.tool_signatures.get(signature, 0)
            if seen:
                return 'no_progress'
            self.tool_signatures[signature] = seen + 1
        if name == 'request_capability':
            adapter = getattr(self.ctrl, 'capabilities', None)
            if adapter is None:
                return 'bad_tool_arguments'
            t0 = time.perf_counter()
            try:
                args = json.loads(fn.get('arguments', ''))
                if not isinstance(args, dict):
                    raise ValueError()
                value, _ = adapter.execute(self.e, name, args)
            except (ValueError, KeyError, TypeError):
                self._record_thought(dict(kind='tool', call_id=call.get('id', ''), tool=name, arguments=fn.get('arguments', ''), ok=False, error='bad_tool_arguments', result=dict(error='bad_tool_arguments'), elapsed_ms=(time.perf_counter() - t0) * 1000))
                return 'bad_tool_arguments'
            self.events.append(dict(tool=name, ok=True, result=value))
            self._record_thought(dict(kind='tool', call_id=call.get('id', ''), tool=name, arguments=args, ok=True, result=value, elapsed_ms=(time.perf_counter() - t0) * 1000))
            self.ctrl.trace(self.e, 'capability_request', group=value.get('group', ''))
            return ''
        if name in SELF_TOOLS:
            return self.execute_self(call, name, fn)
        if name in ('list_chat_stickers', 'read_chat_sticker', 'note_chat_sticker', 'read_reply_image', 'send_chat_sticker', 'collect_chat_sticker', 'remember_chat_fact', 'make_meme_sticker'):
            adapter = getattr(self.ctrl, 'capabilities', None)
            if adapter is None:
                return 'bad_tool_arguments'
            t0 = time.perf_counter()
            parsed_args = fn.get('arguments', '')
            try:
                args = json.loads(fn.get('arguments', ''))
                parsed_args = args
                if not isinstance(args, dict):
                    return 'bad_tool_arguments'
                # Media work is governed by the live budget, cancellation and
                # event lifetime, not the web search round/action counters.
                self.media_workflow = True
                self.e.media_workflow = True
                if not getattr(self.e, 'media_workflow_active', False) and not self.ctrl.generation_block(self.e):
                    self.e.media_workflow_active = True
                self.max_rounds = None
                self.e.model_calls_remaining = -1
                expected = getattr(self.e, 'required_media_asset_id', None)
                if name in ('send_chat_sticker', 'read_chat_sticker') and expected and args.get('sticker_id') != expected:
                    self._record_thought(dict(kind='tool', call_id=call.get('id', ''), tool=name, arguments=parsed_args, ok=False, error='media_selected_asset_mismatch', result=dict(error='media_selected_asset_mismatch'), elapsed_ms=(time.perf_counter() - t0) * 1000))
                    return 'media_selected_asset_mismatch'
                self.e.media_tool_calls = getattr(self.e, 'media_tool_calls', 0) + 1
                if name == 'list_chat_stickers' and self.recent_media and not args.get('recent'):
                    # The user pointed at the just-saved original; read it by the
                    # deterministic recent entry instead of a paraphrased query.
                    args.pop('query', None)
                    args['recent'] = True
                value, frames = adapter.execute(self.e, name, args)
                if name == 'send_chat_sticker' and value.get('state') in ('SUCCEEDED', 'UNKNOWN'):
                    self.e.native_media_outcome = value
                    self.e.native_media_aid = args.get('sticker_id')
                # Whole tool results are bounded context units. Image frames are
                # attached only when the configured model supports vision.
                self.events.append(dict(tool=name, result=value))
                if frames and (value.get('sticker_id') or name) not in self.media_frames:
                    fresh = []
                    for frame in frames:
                        raw_data = getattr(frame, 'data', b'') or b''
                        if isinstance(raw_data, str):
                            raw_data = raw_data.encode('utf-8')
                        digest = hashlib.sha256(raw_data).hexdigest()
                        if digest in self.media_digests:
                            continue
                        self.media_digests.add(digest)
                        fresh.append(frame)
                    if fresh:
                        self.media_frames[value.get('sticker_id') or name] = fresh
                receipt = value.get('result') or {}
                if self.ctrl.closure:
                    self.ctrl.closure.update(self.e.record_id, media_operations=self.events)
                self.ctrl.trace(self.e, 'media_tool', tool=name, operation_id=value.get('id', ''), receipt=receipt, timings=receipt.get('timings', {}), state=value.get('state', 'read'),
                    qq_state=(receipt.get('qq') or {}).get('state', ''),
                    local_state=(receipt.get('local') or {}).get('state', ''),
                    notes_state=(receipt.get('notes') or {}).get('state', ''), diagnostic=receipt.get('diagnostic'), error_code=(receipt.get('diagnostic') or {}).get('code', ''))
                failed_send = name in ('send_chat_sticker', 'make_meme_sticker') and value.get('state') == 'FAILED'
                self._record_thought(dict(
                    kind='tool', call_id=call.get('id', ''), tool=name, arguments=parsed_args,
                    ok=(not failed_send and value.get('state') != 'FAILED'),
                    error='media_send_failed' if failed_send else ((receipt.get('diagnostic') or {}).get('code', '') if value.get('state') == 'FAILED' else ''),
                    result=value, elapsed_ms=(time.perf_counter() - t0) * 1000,
                ))
                if failed_send:
                    return 'media_send_failed'
                return ''
            except (ValueError, KeyError, TypeError, OSError) as exc:
                from chatlocal.media_errors import diagnostic
                detail = diagnostic(exc)
                self.events.append(dict(tool=name, ok=False, error='media_permission_source_or_transport_unavailable', diagnostic=detail))
                self._record_thought(dict(
                    kind='tool', call_id=call.get('id', ''), tool=name, arguments=parsed_args,
                    ok=False, error=detail.get('code') or 'media_unavailable',
                    result=dict(error='media_permission_source_or_transport_unavailable', diagnostic=detail),
                    elapsed_ms=(time.perf_counter() - t0) * 1000,
                ))
                self.ctrl.trace(self.e, 'media_action_failed', tool=name, code=detail['code'], diagnostic=detail)
                if name in ('read_chat_sticker', 'list_chat_stickers', 'note_chat_sticker', 'read_reply_image') and not getattr(self.e, 'media_lookup_required', False):
                    return 'soft_media_unavailable'
                return 'media_permission_source_or_transport_unavailable'
        if not kind:
            return 'bad_tool_arguments'
        if sum(self.counts.values()) + getattr(self, 'self_tool_calls', 0) >= s['max_tool_calls'] or self.counts[kind] >= s['max_' + kind + '_calls']:
            return 'tool_limit'
        try:
            args = json.loads(fn.get('arguments', ''))
            if not isinstance(args, dict):
                raise ValueError()
            if kind == 'search':
                query = args.get('query')
                if not isinstance(query, str) or not 1 <= len(query.strip()) <= s['max_query_chars']:
                    raise ValueError()
                value = query.strip()
                if self.ctrl.traces.clean(value) != value:
                    raise ValueError()
            else:
                row = self.sources.get(args.get('source_id'))
                if not row or row['id'] not in self.shown:
                    raise ValueError()
                if not public_url(row['url']):
                    self._audit('fetch_ssrf_blocked', source_id=str(row['id']))
                    return 'private_destination'
                value = row['url']
        except (ValueError, TypeError, KeyError):
            return 'bad_tool_arguments'
        if self.ctrl.generation_block(self.e):
            return 'stopped'
        if self.ctrl.event_expired(self.e):
            return 'stale_queue'
        self.counts[kind] += 1
        group = str(self.e.group)
        conversation = ('qq:private:' + group.split(':', 1)[1] if group.startswith('private:')
                      else 'qq:group:' + group)
        fetch_client = (getattr(self.e, 'fetcher_snapshot', None) or getattr(self.e, 'searcher_snapshot', None))
        t0 = time.perf_counter()
        result = (self.ctrl._run_search(value, conversation, searcher=getattr(self.e, 'searcher_snapshot', None), event=self.e) if kind == 'search'
                else self.ctrl._run_fetch(value, conversation, searcher=fetch_client))
        if kind == 'fetch' and result.get('ok'):
            redirect_targets = [u for u in (result.get('url'), result.get('redirect_url'), result.get('final_url')) if u]
            if isinstance(result.get('redirects'), (list, tuple)):
                redirect_targets.extend(u for u in result['redirects'] if u)
            if any(not public_url(target) for target in redirect_targets):
                self._audit('fetch_redirect_ssrf_blocked', source_id=str(args.get('source_id') or ''))
                result = dict(result, ok=False, error='private_destination')
            elif not str(result.get('content') or '').strip():
                result = dict(result, ok=False, error='empty_page')
        self.ctrl.trace(self.e, 'tool', name=name, argument=args, result=result)
        if kind == 'search':
            accepted = sum(isinstance(item, dict) and public_url(item.get('url'))
                           for item in (result.get('results') or [])[:s['count']]) if result.get('ok') else 0
            self.ctrl.trace(self.e, 'web_search_result', ok=bool(accepted),
                            source_count=accepted, error=str(result.get('error') or ('' if accepted else 'no_results'))[:60])
        self.events.append({'tool': name, 'argument': args, 'ok': bool(result.get('ok')), 'error': result.get('error', '')})
        tool_result_view = (
            dict(ok=bool(result.get('ok')), error=result.get('error', ''),
                 results=[dict(title=str(r.get('title', ''))[:100], url=r.get('url', '')) for r in (result.get('results') or [])[:6] if isinstance(r, dict)])
            if kind == 'search' else
            dict(ok=bool(result.get('ok')), error=result.get('error', ''), title=str(result.get('title', ''))[:120], url=value, content_chars=len(str(result.get('content') or '')))
        )
        self._record_thought(dict(
            kind='tool', call_id=call.get('id', ''), tool=name, arguments=args,
            ok=bool(result.get('ok')), error=str(result.get('error') or ''),
            result=tool_result_view, elapsed_ms=(time.perf_counter() - t0) * 1000,
        ))
        if kind == 'fetch':
            content = str(result.get('content') or '')
            # Fetch failures must be attributable: which source id, which url,
            # which error code. The page text itself is never recorded.
            self.ctrl.trace(self.e, 'fetch_attempt', source_id=str(args.get('source_id') or ''), source_url=value[:300],
                ok=bool(result.get('ok')), error=str(result.get('error') or '')[:60],
                page_title=str(result.get('title') or '')[:200], index_title=str(row.get('title') or '')[:200],
                content_chars=len(content), truncated=bool(result.get('ok') and result.get('truncated')),
                content_sha256=hashlib.sha256(content.encode('utf-8')).hexdigest() if content else '')
        if not result.get('ok'):
            error = result.get('error') or kind + '_failed'
            # A page-read failure is not a search failure; keep the stages apart.
            if kind == 'fetch' and error.startswith('http_'):
                error = 'fetch_' + error
            return 'fetch_timeout' if kind == 'fetch' and error == 'timeout' else error
        if kind == 'search':
            for raw in (result.get('results') or [])[:s['count']]:
                if not isinstance(raw, dict) or not public_url(raw.get('url', '')):
                    continue
                if any(r['url'] == raw['url'] and not r.get('reused') for r in self.sources.values()):
                    continue
                sid = 'S' + str(len(self.sources) + 1)
                self.sources[sid] = {'id': sid, 'title': str(raw.get('title', ''))[:120], 'url': raw['url'],
                                   'summary': str(raw.get('summary', ''))[:s['max_summary_chars']],
                                   'date': str(raw.get('date') or raw.get('published_at') or '')[:60],
                                   'obtained_at': self.ctrl.clock()}
            if not [r for r in self.sources.values() if r['id'].startswith('S')]:
                return 'no_results'
        else:
            row['content'] = str(result.get('content', ''))[:s['max_content_chars']]
            row['obtained_at'] = self.ctrl.clock()
            row.pop('reused', None)
            row['page_truncated'] = bool(result.get('truncated') or len(str(result.get('content', ''))) > s['max_content_chars'])
            if public_url(result.get('url', '')):
                row['resolved_url'] = result['url']
            if result.get('title'):
                row['title'] = str(result['title'])[:120]
            if result.get('published'):
                row['date'] = str(result['published'])[:60]
        return ''
