"""Bounded local runtime records and an allowlisted diagnostic download."""
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re
import time

FIELDS = frozenset(('reason', 'state', 'code', 'mode', 'trigger', 'direct', 'at_bot',
    'group_allowed', 'elapsed_ms', 'input_tokens', 'output_tokens', 'total_tokens',
    'usage_state', 'exception_type', 'finish_reason', 'segments_total', 'segments_sent',
    'response_chars', 'response_shape', 'source', 'stage', 'reply_origin',
    'model_call_index', 'parse_category', 'field_types', 'decision', 'probability', 'style',
    'diagnostic','generation','tool_choice','error_code','timings','authorization_ms','directory_ms','original_read_ms','operation_ms','total_ms','identity_check_ms','qq_send_ms','tool', 'qq_state', 'local_state', 'notes_state', 'record_id',
    'content_chars', 'visible_chars', 'http_status', 'source_id',
    'prompt_blocks','tool_schema_bytes','context_messages','context_chars','static_prefix_chars','request_id'))
LABELS = {
    'received': '收到群消息', 'accepted': '收到目标群的 @，正在准备回复',
    'model_input': '正在生成模型回复', 'model_result': '模型请求结束',
    'sent': '回复已发送（可信回执）', 'send_attempt': '正在发送回复',
    'send_failed': '回复发送失败或结果未知', 'model_failure': '模型请求失败',
    'receiver': '群聊事件连接状态变化', 'driver_start': '群聊驱动已启动',
    'driver_stop': '群聊驱动已停止', 'startup': '本实例服务启动',
    'driver_error': '群聊驱动启动失败',
    'model_blank': '模型返回空白内容，本轮补发一次请求',
    'model_blank_repair': '空白回复补发结果',
    'fetch_attempt': '网页正文抓取结果（仅记录来源与正文摘要信息）',
    'model_evidence': '本轮带入模型的证据来源',
}
REASONS = {
    'send_result_unknown': '发送结果未知，已停止后续回复；请先核对原消息，再明确恢复，不会自动重发',
    'admin_presence_unavailable': '管理账号在群状态尚未核实，请检查QQ连接后重试开始',
    'private_scope_denied': '私聊只向当前已配置管理员开放',
    'central_emergency_stop': '人工急停仍生效',
    'master_left_group': '未回复：管理 QQ 不在目标群或该群仍待明确恢复，请核对管理账号后点击开始群聊',
    'read_only_group': '未回复：群发送权限未开启', 'paused': '未回复：群聊已暂停',
    'emergency_stop': '未回复：急停仍生效', 'duplicate': '未回复：重复消息',
    'self_or_known_bot': '未回复：自身或机器人消息',
    'unauthorized_or_wrong_account': '未回复：群未授权或机器人账号不匹配',
    'probability_skip': '普通闲聊未参与（直接 @ 本账号不走此随机规则）',
    'attention_ignore': '按上下文判断不值得接话，保持旁观',
    'attention_observe': '按上下文先观察，不立即接话',
    'private_or_other_dialogue': '未回复：隐私提示或其他成员的对话',
    'array_format_required': '未回复：事件消息格式不受支持',
    '401': '模型请求失败：鉴权失败', '403': '模型请求失败：无访问权限',
    '429': '模型请求失败：服务限流', 'timeout': '模型请求超时',
    'send_unknown': '发送结果未知，未自动重发', 'send_failed': '发送被拒绝，未写成成功',
    'queued': '有效消息已进入回复队列', 'observe_no_model': '仅观察，未调用模型',
    'budget_requests_or_tokens': '未回复：请求或 Token 预算不足',
    'central_global_pause': '未回复：全局暂停仍生效',
    'invalid_response': '模型已返回，但不符合回复格式；未作为有效模型回答发送',
    'input_limit': '请求内容超过本地输入额度，未调用模型',
}


def anonymous(value):
    return hashlib.sha256(str(value).encode()).hexdigest()[:16] if value else ''


def clean(value, secrets=()):
    if isinstance(value, dict):
        return {str(k): clean(v, secrets) for k, v in value.items()
                if not re.search(r'authorization|cookie|password|api.?key|access.?token|secret', str(k), re.I)}
    if isinstance(value, (list, tuple)):
        return [clean(v, secrets) for v in value]
    if not isinstance(value, str):
        return value
    for secret in sorted((str(s) for s in secrets if s and len(str(s)) >= 4), key=len, reverse=True):
        value = value.replace(secret, '[REDACTED]')
    value = re.sub(r'(?im)(authorization|cookie|set-cookie)\s*:\s*[^\r\n]+', r'\1: [REDACTED]', value)
    value = re.sub(r'(?i)Bearer\s+[^\s,;]+|sk-[A-Za-z0-9_-]+', '[REDACTED]', value)
    value = re.sub(r'(?i)((?:api[_-]?key|access[_-]?token|token|password|secret)\s*[=:]\s*)[^\s,;"}&]+', r'\1[REDACTED]', value)
    return re.sub(r'(?<!\d)\d{5,12}(?!\d)', '[ID]', value)[:1024]


def summary(row):
    if row.get('event')=='media_action_failed' and row.get('diagnostic'):
        detail=row['diagnostic'];code=detail.get('code','media_unavailable')
        labels=dict(binding_not_ready='QQ绑定未就绪',source_expired='图片来源已过期或撤回',image_empty='图片为空',decode_invalid='图片损坏或格式不支持',image_too_large='图片超过限制',download_timeout='下载超时',permission_revoked='授权或运行状态已变化',local_write_failed='本地写入失败',source_read_failed='原地址及后备读取未成功')
        return '图片操作未完成：'+labels.get(code,code)+'（'+str(detail.get('stage','media'))+'）'
    if row.get('event') == 'sent' and row.get('reply_origin') == 'local_action':
        return '本地操作结果已送达（非模型回答）'
    if row.get('event') == 'media_tool':
        return '表情／记忆工具：' + str(row.get('tool','')) + ' · ' + str(row.get('state','未知')) + (' · QQ '+row['qq_state'] if row.get('qq_state') else '')
    if row.get('event') == 'sent' and row.get('reply_origin') == 'local_error':
        return '本地错误提示已送达（不计为正常模型回答）'
    if row.get('reason') in REASONS:
        return REASONS[row['reason']]
    if row.get('event') == 'driver_error' and row.get('reason'):
        return str(row['reason'])
    if row.get('event') == 'receiver' and row.get('state') in ('disconnected', 'stopped', 'auth_error', 'handshake_error'):
        return '群聊接收未连接，点击修复 QQ 连接；状态：' + row['state']
    return LABELS.get(row.get('event'), '群聊处理阶段：' + str(row.get('event', 'unknown')))


def records(directory, *, since=0, until=float('inf'), limit=5000):
    rows, invalid = [], 0
    directory = Path(directory)
    for name in ('events.jsonl.2', 'events.jsonl.1', 'events.jsonl'):
        path = directory/name
        if not path.exists():
            continue
        with path.open(encoding='utf-8') as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict) or not isinstance(row.get('time'), (int, float)):
                        raise ValueError()
                except (ValueError, TypeError):
                    invalid += 1
                    continue
                if since <= row['time'] <= until:
                    rows.append(row)
    rows.sort(key=lambda r: (r['time'], r.get('id', '')), reverse=True)
    return rows[:limit], dict(truncated=len(rows) > limit, invalid_lines=invalid,
                             retained_files=3, max_bytes_per_file=2000000)


class RuntimeLogs:
    def __init__(self, root, data_dir):
        self.root, self.data_dir = Path(root), Path(data_dir)
        from dotenv import dotenv_values
        import os
        values = dict(dotenv_values(self.root/'.env'))
        values.update({k: v for k, v in os.environ.items() if k in values})
        self.secrets = tuple(v for k, v in values.items() if v and re.search(r'key|token|secret|password|cookie', k, re.I))
        self.directory = self.data_dir/'runtime-logs'
        self.directory.mkdir(parents=True, exist_ok=True)
        self.log = logging.getLogger('fabula.runtime.' + anonymous(self.directory))
        self.log.setLevel(logging.INFO)
        self.log.propagate = False
        if not self.log.handlers:
            handler = RotatingFileHandler(self.directory/'events.jsonl', maxBytes=2000000,
                                          backupCount=2, encoding='utf-8')
            handler.setFormatter(logging.Formatter('%(message)s'))
            self.log.addHandler(handler)

    def protect(self, *values):
        self.secrets = tuple(set(self.secrets).union(v for v in values if v))

    def record(self, event, *, group='', message_id='', account='', **fields):
        row = dict(time=time.time(), event=clean(event),
                   group=anonymous(group), account=anonymous(account),
                   trace_id=anonymous(str(group)+':'+str(message_id)) if message_id else '')
        row.update(clean({k: v for k, v in fields.items() if k in FIELDS}, self.secrets))
        if re.fullmatch('[a-f0-9]{64}',str(fields.get('record_id',''))):row['record_id']=fields['record_id']
        row['id'] = anonymous(json.dumps(row, sort_keys=True))
        self.log.info(json.dumps(row, ensure_ascii=False))

    def close(self):
        for handler in list(self.log.handlers):
            handler.close()
            self.log.removeHandler(handler)

    def export(self, app, *, hours=24):
        from dotenv import dotenv_values
        from .desktop_routes import read_product_settings
        from .version import VERSION
        now = time.time()
        rows, retention = records(self.directory, since=now-hours*3600, until=now)
        # Old numeric/enumerated audit evidence is useful; never export its raw lines.
        for path in sorted((self.data_dir/'controller').glob('audit.jsonl*')):
            with path.open(encoding='utf-8') as stream:
                for line in stream:
                    try:
                        old = json.loads(line)
                    except ValueError:
                        retention['invalid_lines'] += 1
                        continue
                    if now-hours*3600 <= old.get('time', 0) <= now:
                        row = {k: v for k, v in old.items() if k in FIELDS or k in ('time', 'event', 'group_hash')}
                        row['event'] = 'legacy_' + str(row.get('event', 'unknown'))
                        if row['event'] == 'legacy_social_group_left':
                            row['reason'] = 'master_left_group'
                        rows.append(row)
        settings = read_product_settings(self.root)
        controller = app.state.tulpa_controller.status()
        managed = app.state.tulpa_snowluma.status()
        cfg = controller.get('settings') or {}
        state = dict(controller={k: controller.get(k) for k in ('phase', 'running', 'thread_alive', 'reply_ready', 'block_reason', 'receiver')},
                     component={k: managed.get(k) for k in ('phase', 'code', 'qq_ready')},
                     model=dict(configured=settings['configured'], name=settings['model']),
                     groups=[anonymous(g) for g in cfg.get('groups', [])],
                     reply_groups=[anonymous(g) for g in cfg.get('reply_groups', [])],
                     admin=anonymous(cfg.get('admin_qq')), persona=cfg.get('persona_id'))
        receiver = state['controller'].get('receiver')
        if isinstance(receiver, dict):
            state['controller']['receiver'] = {k: v for k, v in receiver.items()
                                               if k in ('state', 'last_event_at', 'last_message_at')}
        values = dotenv_values(self.root/'.env')
        secrets = [v for k, v in values.items() if re.search(r'key|token|secret|password|cookie', k, re.I)]
        profile = self.root/'product-build.json'
        build = json.loads(profile.read_text('utf-8')) if profile.exists() else {}
        rows.sort(key=lambda r: r['time'], reverse=True)
        retention['truncated'] |= len(rows) > 5000
        rows = rows[:5000]
        for row in rows:
            row['summary'] = summary(row)
        return clean(dict(version=VERSION, build={k: build.get(k) for k in ('version', 'built_at', 'source')},
            exported_at=now, requested_range=dict(start=now-hours*3600, end=now, hours=hours),
            actual_range=dict(start=min((r['time'] for r in rows), default=None), end=max((r['time'] for r in rows), default=None)),
            paths=dict(root=str(self.root), data=str(self.data_dir), config=str(self.root/'.env'),
                       component=managed.get('component', {}).get('folder'), logs=str(self.directory)),
            status=state, retention=retention, records=rows,
            note='包含诊断信息，不含密钥和聊天全文；仅当前实例，记录启用前的历史无法补齐。最近24小时是请求窗口，实际覆盖见 actual_range；轮转容量与最多5000条限制可能使记录不完整。' +
                 ('暂无运行记录。' if not rows else '')), tuple(secrets)+self.secrets)
