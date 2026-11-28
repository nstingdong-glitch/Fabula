"""Human-readable durable timeline of model reasoning chains and tool calls.

Captures every mounted model turn (including silent/no-reply, blocked, and
background runs) inside the shared MCPAccess database with secret scrubbing,
per-step size bounds, retention pruning, and one-click body clearing.
"""
from __future__ import annotations

import base64
import datetime
import hashlib
import json
import math
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from .sqlite_schema import table_exists

REASONING_LIMIT = 32000
OUTPUT_LIMIT = 12000
TOOL_DATA_LIMIT = 8000
PREVIEW_LIMIT = 320
MAX_STEPS = 48
RETENTION_DEFAULT_DAYS = 30

_lock = threading.Lock()
_default = None


def set_default_traces(recorder):
    global _default
    with _lock:
        _default = recorder
    return recorder


def default_traces():
    with _lock:
        return _default


def reset_default_traces():
    return set_default_traces(None)


def record_default(**kwargs):
    recorder = default_traces()
    if recorder is None:
        return None
    try:
        return recorder.record(**kwargs)
    except Exception:
        return None


COMPONENT_LABELS = {
    'group_controller': '群聊机器人',
    'growth_reflection': '成长与风格反思',
    'memory': '长期记忆整理',
    'stage_interaction': '立绘台词互动',
    'vision': '视觉识图',
    'model_trial': '模型试跑测试',
    'llm_qa': '聊天证据问答',
    'native_agent': '本地对话 Agent',
    'other': '其他模型调用',
}

TRIGGER_LABELS = {
    'native_at': '@了星糖',
    'at': '@了星糖',
    'poke': '拍了拍星糖',
    'native_reply': '引用回复了星糖',
    'called': '叫到了名字',
    'keyword': '叫到了名字',
    'action_intent': '提出了动作/媒体请求',
    'continuation': '延续上一轮对话',
    'inflight_followup': '处理中追问插话',
    'proactive': '主动发起/接续话题',
    'topic': '主动发起话题',
    'quiet_topic': '安静时段主动话题',
    'ordinary_batch': '群聊日常闲聊判断',
    'batch_trigger': '群聊合并触发判断',
    'ambient': '群内自然插话判断',
    'direct': '直接对话触发',
    'task_ack': '群聊任务接手回应',
    'reflection': '后台复盘对话与成长反思',
    'personal_growth_reflection': '后台复盘对话与成长反思',
    'memory_consolidate': '整理群聊长期社交记忆',
    'stage_tap': '主界面立绘点击互动',
    'vision_inspect': '识图理解群聊/回复图片',
    'model_trial': '设置页模型试跑检测',
    'qa_answer': '本地检索问答总结',
    'native_agent_turn': '桌面问答 Agent 对话',
}

STAGE_LABELS = {
    'chat': '群聊思考与工具决策',
    'search_answer': '联网检索整理与作答',
    'chat_style': '表达润色与人设检查',
    'task_ack': '群聊任务接手确认',
    'blank_repair': '空回复补救重试',
    'reasoning_only': '纯思考无输出补救重试',
    'growth_reflection': '风格成长复盘分析',
    'memory': '社交记忆归纳整理',
    'stage_interaction': '角色立绘台词生成',
    'vision': '图片视觉内容解析',
    'model_trial': '模型连通性与输出试测',
    'llm_qa': '聊天证据综合推理',
    'native_agent': '多步证据检索与回答',
}

OUTCOME_LABELS = {
    'replied': '已发出回复',
    'action_only': '仅执行动作（未发文字）',
    'silent': '思考后决定沉默（无回复）',
    'blocked': '在发出前被拦下（无回复）',
    'failed': '调用或执行失败（无回复）',
    'incomplete': '输出未完成/截断（无回复）',
    'completed': '已完成',
}

REASON_LABELS = {
    'model_silent': '模型主观判断当前不插话，选择保持沉默',
    'action_not_executed': '动作在联网派发前未通过校验或被取消，未向 QQ 实际发出',
    'self_tool_result_unknown': '动作结果未能完全确认，系统禁止模型假装成功',
    'budget_exceeded': '触发共享 Token 预算上限，停止后续生成或发送',
    'budget_unavailable': '预算账本暂不可用，保护性终止',
    'generation_blocked': '受紧急停止、群暂停或消息已过期/被新追问顶替影响，放弃发送',
    'command_chatter_reply': '回复命中命令回执/内部状态拦截规则，未发出',
    'reasoning_only': '模型只返回了思考过程而未输出可见文本或工具调用',
    'output_truncated': '模型输出超过单轮 token 上限被截断，未采用',
    'model_finish_invalid': '模型结束状态异常，保护性丢弃',
    'empty_reply': '模型未生成有效文字或可用表情',
    'sticker_not_found': '模型指定的表情在本地表情库中未找到',
    'not_searched': '需联网核实的问题尚未成功执行搜索',
    'no_results': '联网搜索没有找到有效结果',
    'connect_failed': '连接模型服务失败（请求未发出）',
    'timeout': '等待模型响应超时',
    '429': '模型接口触发限流（429）',
}

TOOL_LABELS = {
    'web_search': ('联网搜索', '在公网检索最新信息'),
    'web_fetch': ('读取网页', '抓取候选链接的正文细节'),
    'list_chat_stickers': ('查找表情包', '在本地表情库里按语境/关键词挑图'),
    'read_chat_sticker': ('查看表情详情', '查看候选表情的画面与适用语境'),
    'note_chat_sticker': ('标注表情含义', '补充/更新表情的理解说明'),
    'read_reply_image': ('看群聊图片', '查看当前消息或引用里的图片细节'),
    'send_chat_sticker': ('发送表情包', '把选中的本地表情发到群里'),
    'collect_chat_sticker': ('收藏表情包', '把群友发的图收进本地表情库'),
    'make_meme_sticker': ('制作动态梗图', '按模板与配文现做一张梗图/表情'),
    'search_group_history': ('查群聊历史', '翻找以前的本地群聊原话记录'),
    'remember_chat_fact': ('写入长期记忆', '把明确要求记住的事情存进长期记忆'),
    'remember_style': ('记录说话偏好', '记下对方提到的表达风格偏好'),
    'choose_self_name': ('确定自称/名字', '把选好的名字写入自我档案'),
    'remember_self': ('写入自我记忆', '记录自己的偏好、经历或设定'),
    'revise_self_memory': ('修订自我记忆', '更新自己之前的记忆条目'),
    'forget_self_memory': ('忘掉自我记忆', '移除不再适用的自我记忆'),
    'rest_proactive': ('暂停主动插话', '暂时休息一会儿，不再主动挑起话题'),
    'set_self_reminder': ('设置生活提醒', '为后续时间点记录一个提醒事项'),
    'poke_chat_member': ('拍一拍对方', '在群里拍一拍指定成员的头像'),
    'react_to_chat_message': ('贴表情回应', '给群里的指定消息贴上 QQ 表情回应'),
    'recall_own_message': ('撤回自己消息', '撤回刚才发出的一条自己的消息'),
    'send_group_forward_msg': ('发送合并转发', '把较长内容打包成 QQ 合并转发消息发出'),
    'send_profile_like': ('给对方名片点赞', '在 QQ 资料卡上给对方点赞'),
    'pin_essence_message': ('设为群精华', '把指定群消息设为群精华'),
    'send_morning_briefing': ('发送早报/海报', '发送或预览每日 60s 早报/海报'),
    'world_act': ('调整小世界活动', '切换到小世界指定区域、家具位置与姿态'),
    'world_write_note': ('留小房间便利贴', '在电脑桌/茶吧桌面给主人写一张便利贴'),
    'world_feed': ('小世界投喂同步', '把群聊收到投喂的茶点饮品同步到小世界'),
    'world_interact': ('小世界互动同步', '把摸头/牵手/戳脸互动同步到小世界羁绊'),
    'world_status': ('查询小世界详情', '按主题查询背包、菜地、烤箱、日记、计划、小镇或群友关系'),
    'world_request': ('小世界行动请求', '向小世界命令队列提交浇水/收菜/移动/逛小镇等行动请求'),
    'request_capability': ('申请更多工具', '向控制器申请加载更多能力组（记忆/图像/动作等）'),
    'json_sticker_field': ('按回复附带表情', '在最终回复 JSON 的 sticker 字段里选配表情发送'),
    'json_reaction_field': ('按回复附带贴表情', '在最终回复 JSON 的 reaction 字段里顺便贴表情回应'),
    'json_recall_field': ('按回复执行撤回', '在最终回复 JSON 里选择撤回上一句'),
    'inline_sticker_tag': ('回复带 [表情:…] 触发发图', '文本中含表情标签并尝试匹配本地表情发送'),
}


def scrub_text(value, secrets=()):
    """Redact credentials, tokens, signed URLs and raw base64 image payloads."""
    if not isinstance(value, str):
        value = str(value or '')
    if value.startswith('data:image/'):
        return '[图片数据 sha256:' + hashlib.sha256(value.encode('utf-8', 'replace')).hexdigest()[:16] + ']'
    for secret in secrets or ():
        if isinstance(secret, str) and len(secret) > 3:
            value = value.replace(secret, '[已脱敏]')
    value = re.sub(r'(?i)Bearer\s+[^\s,;"]+', 'Bearer [已脱敏]', value)
    value = re.sub(r'\bsk-[A-Za-z0-9_-]{8,}', '[已脱敏]', value)
    value = re.sub(
        r'https?://[^\s"<>]+',
        lambda m: (
            m[0].split('?', 1)[0] + '?[已脱敏]'
            if re.search(r'(?i)[?&](?:rkey|token|access_token|signature|sign|auth|key)=', m[0])
            else m[0]
        ),
        value,
    )
    value = re.sub(
        r'(?i)((?:api[_-]?key|access[_-]?token|token|password|secret|cookie)\s*[=:]\s*)[^\s,;"}&]+',
        r'\1[已脱敏]',
        value,
    )
    return value


def clean_value(value, *, secrets=(), max_str=TOOL_DATA_LIMIT, depth=0):
    if depth > 6:
        return '[层级过深已省略]'
    if isinstance(value, dict):
        out = {}
        for k, v in list(value.items())[:80]:
            ks = str(k)
            is_secret_key = (
                bool(re.search(r'(?:api[_-]?key|password|secret|cookie|authorization)', ks, re.I))
                or (
                    bool(re.search(r'token', ks.replace('tokens', '').replace('token_limit', ''), re.I))
                    and not ks.endswith('_tokens')
                    and ks not in (
                        'prompt_tokens', 'completion_tokens', 'total_tokens', 'reasoning_tokens',
                        'output_tokens', 'input_tokens', 'cache_hit_tokens', 'cache_miss_tokens',
                    )
                )
            )
            if is_secret_key:
                out[ks] = '[已脱敏]'
            else:
                out[ks] = clean_value(v, secrets=secrets, max_str=max_str, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [clean_value(item, secrets=secrets, max_str=max_str, depth=depth + 1) for item in value[:80]]
    if isinstance(value, str):
        cleaned = scrub_text(value, secrets=secrets)
        if len(cleaned) > max_str:
            return cleaned[:max_str] + f'…（共 {len(cleaned)} 字）'
        return cleaned
    if value is None or type(value) in (bool, int, float):
        return value
    return scrub_text(str(value), secrets=secrets)[:max_str]


def _arg_summary(tool_name, args):
    if not isinstance(args, dict) or not args:
        return ''
    parts = []
    if tool_name == 'web_search' and args.get('query'):
        parts.append(f'搜索关键词：「{str(args["query"])[:80]}」')
    elif tool_name == 'web_fetch' and args.get('source_id'):
        parts.append(f'目标来源编号：{args["source_id"]}')
    elif tool_name == 'make_meme_sticker':
        if args.get('template'):
            parts.append(f'模板：{args["template"]}')
        if args.get('text'):
            parts.append(f'配文：「{str(args["text"])[:60]}」')
        if args.get('avatar_qq'):
            parts.append(f'头像 QQ：{args["avatar_qq"]}')
    elif tool_name in ('list_chat_stickers', 'search_group_history'):
        if args.get('query'):
            parts.append(f'检索词：「{str(args["query"])[:60]}」')
        elif args.get('recent'):
            parts.append('优先看刚出现的表情')
    elif tool_name in ('send_chat_sticker', 'read_chat_sticker'):
        if args.get('sticker_id'):
            parts.append(f'表情 ID：{args["sticker_id"]}')
        if args.get('sticker'):
            parts.append(f'表情标签：「{args["sticker"]}」')
    elif tool_name == 'poke_chat_member':
        uid = args.get('user_id') or args.get('target_qq') or '当前发言者'
        parts.append(f'目标成员：{uid}')
    elif tool_name in ('react_to_chat_message', 'json_reaction_field'):
        emoji = args.get('emoji') or args.get('emoji_id') or ''
        if emoji:
            parts.append(f'贴表情：{emoji}')
    elif tool_name == 'send_profile_like':
        parts.append(f'目标：{args.get("user_id") or "对方"} · 点赞 {args.get("times", 1)} 次')
    elif tool_name == 'remember_style' and args.get('summary'):
        parts.append(f'总结偏好：「{str(args["summary"])[:80]}」')
    elif tool_name in ('remember_chat_fact', 'remember_self', 'revise_self_memory') and args.get('content'):
        parts.append(f'记忆内容：「{str(args["content"])[:80]}」')
    elif tool_name == 'set_self_reminder' and args.get('content'):
        parts.append(f'提醒事项：「{str(args["content"])[:80]}」')
    elif tool_name == 'request_capability' and args.get('group'):
        parts.append(f'申请能力组：{args["group"]}')
    else:
        for k, v in list(args.items())[:3]:
            if v not in (None, '', [], {}):
                parts.append(f'{k}={str(v)[:50]}')
    return '；'.join(parts)


def _tool_result_summary(ok, error_code, result):
    if ok:
        if isinstance(result, dict):
            if result.get('state') == 'SUCCEEDED' and (result.get('result') or {}).get('message_id'):
                return f"执行成功（QQ 回执 ID：{(result.get('result') or {}).get('message_id')}）"
            if result.get('state') == 'SUCCEEDED':
                return '执行成功'
            if result.get('state') == 'SKIPPED':
                return '本地已处理（QQ 侧跳过）'
            if 'results' in result and isinstance(result.get('results'), list):
                return f"返回 {len(result['results'])} 条搜索结果"
            if 'items' in result and isinstance(result.get('items'), list):
                return f"找到 {len(result['items'])} 条候选项"
            if result.get('saved') is True:
                return '已保存成功'
            if result.get('note'):
                return str(result['note'])[:120]
        return '执行成功'
    if error_code == 'action_not_executed':
        return '在联网派发前被安全/状态守卫拦下，明确未向 QQ 执行'
    if error_code == 'self_tool_result_unknown':
        return '操作结果未知（禁止模型假设成功）'
    if error_code == 'no_results':
        return '无匹配结果'
    if error_code in REASON_LABELS:
        return REASON_LABELS[error_code]
    if isinstance(result, dict) and result.get('message'):
        return str(result['message'])[:120]
    return f'未完成（{error_code or "failed"}）'


def normalize_steps(raw_steps, *, secrets=()):
    steps = []
    reasoning_chars_total = 0
    tool_names = []
    action_tags = []
    tool_count = 0
    tool_error_count = 0

    for idx, item in enumerate(list(raw_steps or ())[:MAX_STEPS], 1):
        if not isinstance(item, dict):
            continue
        kind = str(item.get('kind') or 'model')
        if kind == 'model':
            reasoning = scrub_text(str(item.get('reasoning_content') or ''), secrets=secrets)
            reasoning_raw_chars = len(reasoning)
            reasoning_truncated = reasoning_raw_chars > REASONING_LIMIT
            if reasoning_truncated:
                reasoning = reasoning[:REASONING_LIMIT]
            reasoning_chars_total += reasoning_raw_chars

            raw_output = scrub_text(str(item.get('output') or ''), secrets=secrets)
            output_raw_chars = len(raw_output)
            output_truncated = output_raw_chars > OUTPUT_LIMIT
            if output_truncated:
                raw_output = raw_output[:OUTPUT_LIMIT]

            calls_out = []
            for c in item.get('tool_calls') or ():
                if not isinstance(c, dict):
                    continue
                fn = c.get('function') if isinstance(c.get('function'), dict) else c
                tname = str(fn.get('name') or c.get('name') or '')
                args_raw = fn.get('arguments') if 'arguments' in fn else c.get('arguments')
                if isinstance(args_raw, str):
                    try:
                        parsed_args = json.loads(args_raw)
                    except (ValueError, TypeError):
                        parsed_args = args_raw
                else:
                    parsed_args = args_raw
                label = TOOL_LABELS.get(tname, (tname, ''))[0]
                calls_out.append(dict(
                    id=str(c.get('id') or ''),
                    name=tname,
                    label=label,
                    arguments=clean_value(parsed_args, secrets=secrets, max_str=TOOL_DATA_LIMIT),
                ))

            stage = str(item.get('stage') or 'chat')
            stage_label = str(item.get('stage_label') or STAGE_LABELS.get(stage, stage))
            step_obj = dict(
                seq=idx,
                kind='model',
                stage=stage,
                stage_label=stage_label,
                model=str(item.get('model') or ''),
                finish_reason=str(item.get('finish_reason') or ''),
                elapsed_ms=(round(float(item['elapsed_ms']), 1)
                            if item.get('elapsed_ms') is not None and math.isfinite(float(item['elapsed_ms'])) else None),
                usage=clean_value(item.get('usage') or {}, secrets=secrets),
                reasoning_content=reasoning,
                reasoning_chars=reasoning_raw_chars,
                reasoning_truncated=reasoning_truncated,
                output=raw_output,
                output_chars=output_raw_chars,
                output_truncated=output_truncated,
                tool_calls=calls_out,
                error=str(item.get('error') or ''),
                repair_reason=str(item.get('repair_reason') or ''),
                note=scrub_text(str(item.get('note') or ''), secrets=secrets)[:400],
            )
            steps.append(step_obj)
        elif kind == 'tool':
            tname = str(item.get('tool') or item.get('name') or 'unknown_tool')
            title, desc = TOOL_LABELS.get(tname, (tname, ''))
            args_cleaned = clean_value(item.get('arguments') if 'arguments' in item else {}, secrets=secrets, max_str=TOOL_DATA_LIMIT)
            res_cleaned = clean_value(item.get('result') if 'result' in item else {}, secrets=secrets, max_str=TOOL_DATA_LIMIT)
            ok = bool(item.get('ok'))
            error_code = str(item.get('error') or '')
            tool_count += 1
            if not ok:
                tool_error_count += 1
            if tname not in tool_names:
                tool_names.append(tname)
            arg_text = _arg_summary(tname, args_cleaned)
            res_text = scrub_text(str(item.get('reason_text') or _tool_result_summary(ok, error_code, res_cleaned)), secrets=secrets)[:240]
            action_tags.append(dict(
                name=tname,
                label=title,
                ok=ok,
                error=error_code,
                detail=arg_text or res_text,
            ))
            steps.append(dict(
                seq=idx,
                kind='tool',
                call_id=str(item.get('call_id') or ''),
                tool=tname,
                tool_label=title,
                tool_desc=desc,
                implicit=bool(item.get('implicit')),
                arguments=args_cleaned,
                arg_summary=arg_text,
                ok=ok,
                error=error_code,
                result=res_cleaned,
                result_summary=res_text,
                elapsed_ms=(round(float(item['elapsed_ms']), 1)
                            if item.get('elapsed_ms') is not None and math.isfinite(float(item['elapsed_ms'])) else None),
            ))
        else:
            # Decision / style-review / policy rewrite note
            steps.append(dict(
                seq=idx,
                kind='decision',
                stage=str(item.get('stage') or 'decision'),
                stage_label=scrub_text(str(item.get('stage_label') or '策略评估与回复定稿'), secrets=secrets)[:120],
                note=scrub_text(str(item.get('note') or ''), secrets=secrets)[:1200],
                detail=clean_value(item.get('detail') or {}, secrets=secrets, max_str=TOOL_DATA_LIMIT),
            ))

    return dict(
        steps=steps,
        reasoning_chars=reasoning_chars_total,
        tool_count=tool_count,
        tool_error_count=tool_error_count,
        tool_names=tool_names,
        action_tags=action_tags,
    )


def _first_thought_excerpt(steps, limit=120):
    for s in steps:
        if s.get('kind') == 'model' and s.get('reasoning_content'):
            lines = [ln.strip() for ln in s['reasoning_content'].splitlines() if ln.strip()]
            if lines:
                excerpt = ' '.join(lines)[:limit]
                return excerpt + ('…' if len(' '.join(lines)) > limit else '')
    return ''


def build_why_summary(*, component, trigger_label, normalized, outcome, outcome_reason, output_preview):
    parts = [f'因「{trigger_label}」触发{COMPONENT_LABELS.get(component, component)}。']
    steps = normalized['steps']
    rchars = normalized['reasoning_chars']
    model_steps = [s for s in steps if s.get('kind') == 'model']
    if rchars > 0:
        excerpt = _first_thought_excerpt(steps, 90)
        parts.append(f'模型输出了 {rchars} 字思考过程（例如：“{excerpt}”）。' if excerpt else f'模型输出了 {rchars} 字思考过程。')
    elif model_steps:
        parts.append('本次模型直接给出了决策/答复（未单独返回思维链文本）。')

    tags = normalized['action_tags']
    if tags:
        tag_desc = []
        for t in tags[:4]:
            detail = f"（{t['detail']}）" if t.get('detail') else ''
            status = '✓' if t.get('ok') else f"✗ {t.get('error') or '失败'}"
            tag_desc.append(f"{t['label']}{detail}[{status}]")
        extra = f' 等共 {len(tags)} 项动作' if len(tags) > 4 else ''
        parts.append('动用工具/动作：' + '、'.join(tag_desc) + extra + '。')

    for s in steps:
        if s.get('kind') == 'decision' and s.get('stage') == 'style_review' and s.get('note'):
            parts.append(s['note'])
            break

    reason_text = REASON_LABELS.get(outcome_reason, '')
    if outcome == 'replied':
        parts.append(f'最终决定回复：{output_preview[:90]}' if output_preview else '最终发出了回复。')
    elif outcome == 'action_only':
        parts.append('模型执行了上述群内动作或表情，未附带额外文本。')
    elif outcome == 'silent':
        parts.append(reason_text or '模型决定本次不说话，保持沉默（无回复）。')
    elif outcome in ('blocked', 'failed', 'incomplete'):
        parts.append(reason_text or f'{OUTCOME_LABELS.get(outcome, outcome)}（{outcome_reason or "未知原因"}）。')
    else:
        parts.append(reason_text or f'{OUTCOME_LABELS.get(outcome, outcome)}。')
    return ' '.join(parts)[:600]


class ThoughtTraces:
    """Durable, searchable and scrubbed storage for model thought/tool traces."""

    def __init__(self, access, *, secrets=None, clock=time.time, logs=None, retention_days_fn=None):
        self.access = access
        self._secrets_source = secrets
        self.clock = clock
        self.logs = logs
        self.retention_days_fn = retention_days_fn
        with access.connect() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS model_thought_traces(
              id TEXT PRIMARY KEY,
              component TEXT NOT NULL,
              component_label TEXT NOT NULL,
              source TEXT NOT NULL,
              group_id TEXT NOT NULL,
              sender_id TEXT NOT NULL,
              sender_name TEXT NOT NULL,
              rid TEXT NOT NULL,
              trace_id TEXT NOT NULL,
              trigger TEXT NOT NULL,
              trigger_label TEXT NOT NULL,
              model TEXT NOT NULL,
              outcome TEXT NOT NULL,
              outcome_label TEXT NOT NULL,
              outcome_reason TEXT NOT NULL,
              input_preview TEXT NOT NULL,
              output_preview TEXT NOT NULL,
              why_summary TEXT NOT NULL,
              reasoning_tokens INTEGER NOT NULL DEFAULT 0,
              reasoning_chars INTEGER NOT NULL DEFAULT 0,
              prompt_tokens INTEGER NOT NULL DEFAULT 0,
              completion_tokens INTEGER NOT NULL DEFAULT 0,
              tool_count INTEGER NOT NULL DEFAULT 0,
              tool_error_count INTEGER NOT NULL DEFAULT 0,
              has_reply INTEGER NOT NULL DEFAULT 0,
              tool_names_json TEXT NOT NULL,
              action_tags_json TEXT NOT NULL,
              steps_json TEXT NOT NULL,
              body_cleared INTEGER NOT NULL DEFAULT 0,
              created REAL NOT NULL,
              updated REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS thought_traces_created ON model_thought_traces(created DESC, id);
            CREATE INDEX IF NOT EXISTS thought_traces_component ON model_thought_traces(component, created DESC);
            CREATE INDEX IF NOT EXISTS thought_traces_group ON model_thought_traces(group_id, created DESC);
            CREATE INDEX IF NOT EXISTS thought_traces_rid ON model_thought_traces(rid);
            CREATE INDEX IF NOT EXISTS thought_traces_trace ON model_thought_traces(trace_id);
            ''')

    def _secrets(self):
        out = []
        src = self._secrets_source() if callable(self._secrets_source) else self._secrets_source
        if src:
            out.extend(src)
        if self.logs is not None:
            out.extend(getattr(self.logs, 'secrets', ()) or ())
        return [s for s in out if isinstance(s, str) and len(s) > 3]

    def _retention_days(self):
        if callable(self.retention_days_fn):
            try:
                days = int(self.retention_days_fn())
                return max(1, min(365, days))
            except Exception:
                pass
        return RETENTION_DEFAULT_DAYS

    def record(self, *, component='group_controller', source='', group_id='', sender_id='',
               sender_name='', rid='', trace_id='', trigger='', model='', outcome='completed',
               outcome_reason='', input_preview='', output_preview='', has_reply=None,
               steps=(), trace_pk=None):
        secrets = self._secrets()
        comp = str(component or 'other')[:60]
        comp_label = COMPONENT_LABELS.get(comp, comp)
        trig = str(trigger or '')[:60]
        trig_label = TRIGGER_LABELS.get(trig, trig or comp_label)
        out = str(outcome or 'completed')[:40]
        out_label = OUTCOME_LABELS.get(out, out)
        if has_reply is None:
            has_reply = out == 'replied'
        normalized = normalize_steps(steps, secrets=secrets)
        prompt_tokens = 0
        completion_tokens = 0
        reasoning_tokens = 0
        resolved_model = str(model or '')[:160]
        for s in normalized['steps']:
            if s.get('kind') == 'model':
                if not resolved_model and s.get('model'):
                    resolved_model = str(s['model'])[:160]
                u = s.get('usage') or {}
                if isinstance(u.get('prompt_tokens'), int):
                    prompt_tokens += max(0, u['prompt_tokens'])
                if isinstance(u.get('completion_tokens'), int):
                    completion_tokens += max(0, u['completion_tokens'])
                if isinstance(u.get('reasoning_tokens'), int):
                    reasoning_tokens += max(0, u['reasoning_tokens'])
                elif isinstance((u.get('completion_tokens_details') or {}).get('reasoning_tokens'), int):
                    reasoning_tokens += max(0, u['completion_tokens_details']['reasoning_tokens'])

        in_prev = scrub_text(str(input_preview or ''), secrets=secrets)[:PREVIEW_LIMIT]
        out_prev = scrub_text(str(output_preview or ''), secrets=secrets)[:PREVIEW_LIMIT]
        why = build_why_summary(
            component=comp, trigger_label=trig_label, normalized=normalized,
            outcome=out, outcome_reason=str(outcome_reason or ''), output_preview=out_prev,
        )
        now = float(self.clock())
        pk = str(trace_pk or f'tr_{uuid.uuid4().hex}')
        row_values = (
            pk, comp, comp_label, str(source or '')[:120], str(group_id or '')[:80],
            str(sender_id or '')[:80], scrub_text(str(sender_name or ''), secrets=secrets)[:80],
            str(rid or '')[:80], str(trace_id or '')[:80], trig, trig_label, resolved_model,
            out, out_label, str(outcome_reason or '')[:120],
            in_prev, out_prev, why,
            reasoning_tokens, normalized['reasoning_chars'], prompt_tokens, completion_tokens,
            normalized['tool_count'], normalized['tool_error_count'], int(bool(has_reply)),
            json.dumps(normalized['tool_names'], ensure_ascii=False),
            json.dumps(normalized['action_tags'], ensure_ascii=False),
            json.dumps(normalized['steps'], ensure_ascii=False),
            0, now, now,
        )
        try:
            with self.access.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('''
                    INSERT OR REPLACE INTO model_thought_traces(
                      id, component, component_label, source, group_id, sender_id, sender_name,
                      rid, trace_id, trigger, trigger_label, model, outcome, outcome_label,
                      outcome_reason, input_preview, output_preview, why_summary,
                      reasoning_tokens, reasoning_chars, prompt_tokens, completion_tokens,
                      tool_count, tool_error_count, has_reply, tool_names_json,
                      action_tags_json, steps_json, body_cleared, created, updated
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ''', row_values)
            return pk
        except (sqlite3.Error, OSError):
            return None

    def prune(self, *, cutoff=None):
        limit_ts = float(cutoff if cutoff is not None else self.clock() - self._retention_days() * 86400)
        try:
            with self.access.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                cur = db.execute('DELETE FROM model_thought_traces WHERE created < ?', (limit_ts,))
                return int(cur.rowcount or 0)
        except (sqlite3.Error, OSError):
            return 0

    def clear_bodies(self, *, component=''):
        now = float(self.clock())
        where = ['body_cleared=0']
        args = [now]
        if component:
            where.append('component=?')
            args.append(str(component))
        try:
            with self.access.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                cur = db.execute(
                    "UPDATE model_thought_traces "
                    "SET steps_json='[]', input_preview='', output_preview='', action_tags_json='[]', "
                    "why_summary='已由用户在控制台一键清空轨迹正文（仅保留触发、次数与元数据）。', "
                    "body_cleared=1, updated=? WHERE " + ' AND '.join(where),
                    args,
                )
                cleared = int(cur.rowcount or 0)
            return dict(ok=True, cleared_rows=cleared, cleared_at=now)
        except (sqlite3.Error, OSError):
            return dict(ok=False, cleared_rows=0, cleared_at=now)

    @staticmethod
    def _summary_row(row):
        return dict(
            id=row['id'],
            component=row['component'],
            component_label=row['component_label'],
            source=row['source'],
            group_id=row['group_id'],
            sender_id=row['sender_id'],
            sender_name=row['sender_name'],
            rid=row['rid'],
            trace_id=row['trace_id'],
            trigger=row['trigger'],
            trigger_label=row['trigger_label'],
            model=row['model'],
            outcome=row['outcome'],
            outcome_label=row['outcome_label'],
            outcome_reason=row['outcome_reason'],
            input_preview=row['input_preview'],
            output_preview=row['output_preview'],
            why_summary=row['why_summary'],
            reasoning_tokens=row['reasoning_tokens'],
            reasoning_chars=row['reasoning_chars'],
            prompt_tokens=row['prompt_tokens'],
            completion_tokens=row['completion_tokens'],
            tool_count=row['tool_count'],
            tool_error_count=row['tool_error_count'],
            has_reply=bool(row['has_reply']),
            tool_names=json.loads(row['tool_names_json'] or '[]'),
            action_tags=json.loads(row['action_tags_json'] or '[]'),
            body_cleared=bool(row['body_cleared']),
            created=row['created'],
            updated=row['updated'],
        )

    def _agent_session_traces(self, sessions_db, *, limit=100, q='', component=''):
        if component and component not in ('all', 'native_agent'):
            return []
        if not sessions_db or not Path(sessions_db).exists():
            return []
        secrets = self._secrets()
        items = []
        try:
            conn = sqlite3.connect(sessions_db, timeout=3)
            conn.row_factory = sqlite3.Row
            try:
                if not table_exists(conn, 'turns'):
                    return []
                rows = conn.execute('SELECT id, session_id, question, status, created, record FROM turns ORDER BY created DESC LIMIT ?', (min(200, max(20, limit)),)).fetchall()
            finally:
                conn.close()
        except (sqlite3.Error, OSError):
            return []
        for row in rows:
            try:
                rec = json.loads(row['record'] or '{}')
            except (TypeError, ValueError):
                rec = {}
            if not isinstance(rec, dict):
                rec = {}
            created_raw = row['created']
            try:
                created_ts = datetime.datetime.fromisoformat(str(created_raw).replace('Z', '+00:00')).timestamp()
            except (TypeError, ValueError):
                created_ts = 0.0
            steps = []
            reasoning_items = rec.get('reasoning') or ()
            if isinstance(reasoning_items, list):
                for item in reasoning_items:
                    if isinstance(item, dict) and item.get('text'):
                        steps.append(dict(kind='model', stage='native_agent', model=str(rec.get('model') or ''),
                                          reasoning_content=item.get('text') or '', usage=rec.get('usage') or {}))
            for ev in rec.get('events') or ():
                if not isinstance(ev, dict):
                    continue
                if ev.get('type') == 'tool_end':
                    res = ev.get('result') or {}
                    steps.append(dict(kind='tool', tool=str(ev.get('name') or 'tool'),
                                      arguments=ev.get('arguments') or {},
                                      ok=not bool(res.get('error')),
                                      error=str(res.get('error') or ''),
                                      result=res))
            if not steps and (rec.get('usage') or rec.get('result')):
                steps.append(dict(kind='model', stage='native_agent', model=str(rec.get('model') or ''),
                                  reasoning_content='', output=json.dumps(rec.get('result') or {}, ensure_ascii=False)[:OUTPUT_LIMIT],
                                  usage=rec.get('usage') or {}))
            if not steps:
                continue
            normalized = normalize_steps(steps, secrets=secrets)
            ans_claims = ((rec.get('result') or {}).get('claims') or [])
            out_prev = '；'.join(str(c.get('text') or '') for c in ans_claims[:2])[:PREVIEW_LIMIT]
            status = str(row['status'] or 'completed')
            outcome = 'replied' if out_prev and status == 'completed' else ('failed' if status == 'error' else 'completed')
            item = dict(
                id='agent-turn:' + str(row['id']),
                component='native_agent',
                component_label=COMPONENT_LABELS['native_agent'],
                source='agent:' + str(row['session_id']),
                group_id='',
                sender_id='',
                sender_name='本机用户',
                rid='',
                trace_id=str(row['id']),
                trigger='native_agent_turn',
                trigger_label=TRIGGER_LABELS['native_agent_turn'],
                model=str(rec.get('model') or ''),
                outcome=outcome,
                outcome_label=OUTCOME_LABELS.get(outcome, outcome),
                outcome_reason=status,
                input_preview=scrub_text(str(row['question'] or ''), secrets=secrets)[:PREVIEW_LIMIT],
                output_preview=scrub_text(out_prev, secrets=secrets)[:PREVIEW_LIMIT],
                why_summary=build_why_summary(
                    component='native_agent', trigger_label=TRIGGER_LABELS['native_agent_turn'],
                    normalized=normalized, outcome=outcome, outcome_reason=status, output_preview=out_prev,
                ),
                reasoning_tokens=0,
                reasoning_chars=normalized['reasoning_chars'],
                prompt_tokens=int((rec.get('usage') or {}).get('prompt_tokens') or 0),
                completion_tokens=int((rec.get('usage') or {}).get('completion_tokens') or 0),
                tool_count=normalized['tool_count'],
                tool_error_count=normalized['tool_error_count'],
                has_reply=bool(out_prev),
                tool_names=normalized['tool_names'],
                action_tags=normalized['action_tags'],
                body_cleared=False,
                created=created_ts,
                updated=created_ts,
                steps=normalized['steps'],
            )
            if q and q.lower() not in json.dumps(item, ensure_ascii=False).lower():
                continue
            items.append(item)
        return items

    def list_traces(self, *, component='', group_id='', trigger='', tool='', outcome='',
                    has_reply='', q='', rid='', trace_id='', limit=50, cursor='',
                    since=0.0, until=None, sessions_db=None):
        limit = max(1, min(100, int(limit or 50)))
        until_ts = float(until if until is not None else self.clock() + 3600)
        where = ['created>=?', 'created<=?']
        args = [float(since or 0.0), until_ts]
        if cursor:
            try:
                cat, cid = json.loads(base64.urlsafe_b64decode(cursor + '=' * ((-len(cursor)) % 4)))
                if not isinstance(cid, str) or not math.isfinite(float(cat)):
                    raise ValueError()
                where.append('(created<? OR (created=? AND id>?))')
                args.extend((float(cat), float(cat), cid))
            except (ValueError, TypeError, UnicodeError):
                raise ValueError('分页位置无效，请重新筛选。') from None
        if component and component != 'all':
            where.append('component=?'); args.append(str(component))
        if group_id:
            where.append('group_id=?'); args.append(str(group_id))
        if trigger:
            where.append('trigger=?'); args.append(str(trigger))
        if outcome:
            if outcome == 'no_reply':
                where.append('has_reply=0')
            elif outcome == 'replied_or_action':
                where.append("outcome IN ('replied','action_only','completed')")
            elif outcome == 'issues':
                where.append("(outcome IN ('blocked','failed','incomplete') OR tool_error_count>0)")
            else:
                where.append('outcome=?'); args.append(str(outcome))
        if has_reply in ('0', '1', 0, 1, False, True):
            where.append('has_reply=?'); args.append(int(has_reply in ('1', 1, True)))
        if rid:
            where.append('rid=?'); args.append(str(rid))
        if trace_id:
            where.append('trace_id=?'); args.append(str(trace_id))
        if tool:
            # Exact JSON string element match avoids substring false positives.
            where.append("tool_names_json LIKE ?"); args.append(f'%"{tool}"%')
        if q:
            like = '%' + str(q).strip()[:100] + '%'
            where.append('(input_preview LIKE ? OR output_preview LIKE ? OR why_summary LIKE ? OR steps_json LIKE ? OR model LIKE ? OR trace_id LIKE ?)')
            args.extend([like] * 6)

        with self.access.connect() as db:
            rows = db.execute(
                'SELECT id, component, component_label, source, group_id, sender_id, sender_name, '
                'rid, trace_id, trigger, trigger_label, model, outcome, outcome_label, outcome_reason, '
                'input_preview, output_preview, why_summary, reasoning_tokens, reasoning_chars, '
                'prompt_tokens, completion_tokens, tool_count, tool_error_count, has_reply, '
                'tool_names_json, action_tags_json, body_cleared, created, updated '
                'FROM model_thought_traces WHERE ' + ' AND '.join(where)
                + ' ORDER BY created DESC, id LIMIT ?',
                (*args, limit + 1),
            ).fetchall()
            stats_row = db.execute(
                'SELECT COUNT(*) total, COALESCE(SUM(CASE WHEN has_reply=0 THEN 1 ELSE 0 END),0) no_reply_count, '
                'COALESCE(SUM(CASE WHEN tool_count>0 THEN 1 ELSE 0 END),0) with_tools, '
                'COALESCE(SUM(reasoning_tokens),0) reasoning_tokens, COALESCE(SUM(reasoning_chars),0) reasoning_chars '
                'FROM model_thought_traces'
            ).fetchone()
            facets_comp = [r[0] for r in db.execute('SELECT DISTINCT component FROM model_thought_traces ORDER BY component')]
            facets_groups = [r[0] for r in db.execute("SELECT DISTINCT group_id FROM model_thought_traces WHERE group_id<>'' ORDER BY group_id")]
            tool_rows = db.execute("SELECT DISTINCT tool_names_json FROM model_thought_traces WHERE tool_count>0 LIMIT 200").fetchall()

        has_more = len(rows) > limit
        page_rows = rows[:limit]
        items = [self._summary_row(r) for r in page_rows]
        if not cursor and not group_id and not rid and not outcome and not tool:
            agent_items = self._agent_session_traces(sessions_db, limit=20, q=q, component=component)
            if agent_items:
                for it in agent_items:
                    it_summary = {k: v for k, v in it.items() if k != 'steps'}
                    items.append(it_summary)
                items.sort(key=lambda x: (-float(x.get('created') or 0), str(x.get('id') or '')))
                items = items[:limit]

        tools_set = []
        for tr in tool_rows:
            try:
                for tn in json.loads(tr[0] or '[]'):
                    if tn not in tools_set:
                        tools_set.append(tn)
            except ValueError:
                pass
        next_cursor = None
        if has_more and page_rows:
            last = page_rows[-1]
            next_cursor = base64.urlsafe_b64encode(
                json.dumps([last['created'], last['id']]).encode('utf-8')
            ).decode('ascii').rstrip('=')

        return dict(
            items=items,
            has_more=has_more,
            next_cursor=next_cursor,
            updated_at=float(self.clock()),
            stats=dict(
                total=int(stats_row['total'] or 0),
                no_reply_count=int(stats_row['no_reply_count'] or 0),
                with_tools=int(stats_row['with_tools'] or 0),
                reasoning_tokens=int(stats_row['reasoning_tokens'] or 0),
                reasoning_chars=int(stats_row['reasoning_chars'] or 0),
            ),
            facets=dict(
                components=[dict(id=c, label=COMPONENT_LABELS.get(c, c)) for c in facets_comp],
                groups=facets_groups,
                tools=[dict(id=t, label=TOOL_LABELS.get(t, (t, ''))[0]) for t in sorted(tools_set)],
            ),
        )

    def get_trace(self, trace_pk, *, sessions_db=None):
        if str(trace_pk or '').startswith('agent-turn:') and sessions_db:
            tid = str(trace_pk).split(':', 1)[1]
            for item in self._agent_session_traces(sessions_db, limit=200):
                if item['trace_id'] == tid:
                    return item
            return None
        with self.access.connect() as db:
            row = db.execute('SELECT * FROM model_thought_traces WHERE id=?', (str(trace_pk),)).fetchone()
        if row is None:
            return None
        out = self._summary_row(row)
        out['steps'] = json.loads(row['steps_json'] or '[]')
        return out

    def get_by_rid(self, rid):
        if not rid:
            return None
        with self.access.connect() as db:
            row = db.execute('SELECT * FROM model_thought_traces WHERE rid=? ORDER BY created DESC LIMIT 1', (str(rid),)).fetchone()
        if row is None:
            return None
        out = self._summary_row(row)
        out['steps'] = json.loads(row['steps_json'] or '[]')
        return out


def record_simple_completion(*, component, source, trigger, model, parsed=None, raw_text='',
                             input_preview='', output_preview='', outcome='completed',
                             outcome_reason='', elapsed_ms=None, stage='', steps=(), extra_note=''):
    """Uniform single-call recorder for background/non-controller LLM modules."""
    parsed_dict = parsed if isinstance(parsed, dict) else {}
    reasoning = str(parsed_dict.get('reasoning') or '')
    text = str(raw_text if raw_text != '' else (parsed_dict.get('text') or ''))
    usage = parsed_dict.get('usage') if isinstance(parsed_dict.get('usage'), dict) else {}
    all_steps = list(steps or ())
    if not all_steps:
        all_steps.append(dict(
            kind='model',
            stage=stage or component,
            model=model or str(parsed_dict.get('provider_model') or ''),
            reasoning_content=reasoning,
            output=text,
            usage=usage,
            elapsed_ms=elapsed_ms,
            error=outcome_reason if outcome in ('failed', 'incomplete') else '',
            note=extra_note,
        ))
    return record_default(
        component=component,
        source=source,
        trigger=trigger,
        model=model or str(parsed_dict.get('provider_model') or ''),
        outcome=outcome,
        outcome_reason=outcome_reason,
        input_preview=input_preview,
        output_preview=output_preview or (text if outcome == 'completed' else ''),
        has_reply=(outcome in ('replied', 'completed') and bool(output_preview or text)),
        steps=all_steps,
    )
