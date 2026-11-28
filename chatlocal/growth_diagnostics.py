"""Allowlisted growth diagnostics: never retain provider bodies or credentials."""
import json
import sqlite3

import httpx


# code: (stage, explanation, next action)
REASONS = {
    'ready': ('eligibility', '已满足整理条件，等待后台检查。', '无需手动调用模型。'),
    'collecting': ('eligibility', '正在积累新的交流与相关反馈。', '继续正常交流；只有已确认发出的回复才计入。'),
    'running': ('request', '正在整理本批交流与反馈。', '稍后刷新即可。'),
    'cooldown': ('eligibility', '已满足整理条件，正在等待最短整理间隔。', '到达时间后由后台再次检查。'),
    'retry_wait': ('eligibility', '前次整理尚在等待期。', '到达时间后由后台再次检查。'),
    'controller_disabled': ('eligibility', '群聊控制器尚未启用。', '在群聊设置中核对启用状态。'),
    'controller_stopped': ('eligibility', '群聊已停止，学习暂不执行。', '需要继续时，由你在运行控制中恢复。'),
    'observe_only': ('eligibility', '当前处于观察模式，暂不整理个人风格。', '在运行控制中核对当前模式。'),
    'cloud_not_approved': ('eligibility', '尚未允许将本群交流用于模型整理。', '在群聊接入中核对授权。'),
    'guided_mode': ('eligibility', '当前使用引导表达模式，未启用自主成长。', '在群聊设置中核对表达模式。'),
    'scope_unavailable': ('eligibility', '当前账号或群不在获准的学习范围内。', '核对已连接账号和允许回复的群。'),
    'memory_disabled': ('eligibility', '记忆开关已关闭，个人风格学习暂停。', '在记忆设置中核对开关。'),
    'growth_disabled': ('eligibility', '持续成长已暂停。', '在认知与人格设置中核对成长状态。'),
    'paused': ('eligibility', '当前范围已暂停，学习暂不执行。', '需要继续时，由你在运行控制中恢复。'),
    'emergency_stop': ('eligibility', '紧急停止仍然有效，学习已阻止。', '在运行控制中查看停止原因。'),
    'behavior_disabled': ('eligibility', '学习行为已关闭。', '在权限与行为设置中核对学习开关。'),
    'approval_required': ('eligibility', '当前学习需要有效授权。', '在权限与运行控制中核对授权。'),
    'learning_scope_paused_or_revoked': ('eligibility', '整理期间学习权限已暂停或撤销，本批未保存。', '先核对授权与暂停状态。'),
    'learning_source_invalidated': ('validation', '整理依据已撤回或修订，本批结果未保存。', '撤回的内容不会继续用于学习。'),
    'status_unavailable': ('eligibility', '暂时无法核对学习条件，已阻止新的整理。', '稍后刷新；若持续发生，请查看运行记录。'),
    'model_unconfigured': ('configuration', '尚未配置可用模型。', '在模型与连接中核对模型配置。'),
    'model_address_invalid': ('configuration', '模型地址未通过格式与连接边界检查。', '在模型与连接中核对地址。'),
    'budget_unavailable': ('budget', '预算账本尚未就绪，本次未开始模型整理。', '在用量与预算中核对状态。'),
    'budget_gate_unavailable': ('budget', '预算门禁尚未就绪，本次未开始模型整理。', '在用量与预算中核对状态。'),
    'budget_exceeded': ('budget', '当前可用预算不足，本次未开始模型整理。', '在用量与预算中查看剩余额度。'),
    'budget_settlement_failed': ('budget', '本次用量结算未能确认。', '查看用量记录；结果未知的消耗不会自动清零。'),
    'provider_auth_failed': ('request', '模型服务拒绝鉴权。', '在模型与连接中核对凭据和访问权限。'),
    'provider_rate_limited': ('request', '模型服务暂时限制请求频率。', '等待下一次后台尝试。'),
    'provider_unavailable': ('request', '模型服务暂时不可用。', '等待下一次后台尝试，或核对服务状态。'),
    'provider_rejected': ('request', '模型服务拒绝本次请求。', '核对模型能力与服务配置。'),
    'request_timeout': ('request', '等待模型服务超时，本批交流保留。', '等待下一次后台尝试；本次用量以账本为准。'),
    'connect_failed': ('request', '无法连接模型服务，本批交流保留。', '核对网络与模型地址。'),
    'transport_failed': ('request', '模型请求传输未完成，本批交流保留。', '等待下一次后台尝试；本次用量以账本为准。'),
    'invalid_json': ('response', '模型返回的内容不是有效 JSON，本批未保存。', '等待下一次后台尝试。'),
    'invalid_response': ('response', '模型返回结构不完整，本批未保存。', '核对模型是否支持当前整理格式。'),
    'reflection_truncated': ('response', '模型整理结果被截断，本批未保存。', '等待下一次后台尝试。'),
    'input_bound': ('prepare', '本批上下文超出整理范围，已暂缓。', '待学习交流保留；持续发生时请检查程序。'),
    'invalid_insights': ('validation', '模型未返回有效的风格列表，本批未保存。', '等待下一次后台尝试。'),
    'invalid_insight': ('validation', '模型返回的风格条目格式无效，本批未保存。', '等待下一次后台尝试。'),
    'invalid_evidence': ('validation', '风格条目引用了无效证据，本批未保存。', '待学习交流保留，不会将无效条目写成记忆。'),
    'feedback_not_for_cited_exchange': ('validation', '反馈与所引用交流不对应，本批未保存。', '待学习交流保留，不会将错配反馈写成记忆。'),
    'review_not_for_cited_source': ('validation', '人工评价与引用对象不对应，本批未保存。', '原有评价保留，等待下一次整理。'),
    'missing_exchange_evidence': ('validation', '风格条目缺少可核验的交流或直接评价，本批未保存。', '不把无依据的总结作为风格记忆。'),
    'foreign_insight': ('validation', '模型尝试修改本批以外的风格条目，本批未保存。', '原有风格保留，等待下一次后台尝试。'),
    'invalid_summary': ('validation', '风格摘要未通过内容检查，本批未保存。', '原有风格与待学习交流保留。'),
    'insight_conflict': ('validation', '已有同类型、同内容的风格条目，本次修订未保存。', '保留原条目，或使用不同内容后再修订。'),
    'database_unavailable': ('persistence', '学习记录暂时无法读写。', '核对磁盘空间与访问权限；原有记录不会清空。'),
    'unexpected_error': ('worker', '本次整理未完成，已保留原有记忆与待学习交流。', '查看诊断编号和发生阶段，供后续检查。'),
}
STAGES = {
    'eligibility': '学习条件', 'configuration': '模型配置', 'prepare': '整理输入',
    'budget': '用量预算', 'request': '请求模型', 'response': '读取结果',
    'validation': '校验证据', 'persistence': '保存记录', 'worker': '后台检查',
}
TYPES = {'ValueError', 'TypeError', 'KeyError', 'IndexError', 'TimeoutError', 'ConnectionError',
         'RuntimeError', 'OSError', 'DatabaseError', 'IntegrityError', 'OperationalError',
         'JSONDecodeError', 'HTTPStatusError', 'ReadTimeout', 'ConnectTimeout', 'WriteTimeout',
         'PoolTimeout', 'ConnectError', 'ReadError', 'WriteError', 'RemoteProtocolError',
         'BudgetError', 'ControlBlocked', 'GrowthFailure', 'LearningUnavailable', 'LearningError'}


class GrowthFailure(ValueError):
    def __init__(self, code):
        self.code = code if code in REASONS else 'unexpected_error'
        super().__init__(self.code)


def describe(code, *, stage='', exception_type='', http_status=0):
    code = code if code in REASONS else 'unexpected_error'
    default_stage, message, action = REASONS[code]
    stage = stage if stage in STAGES else default_stage
    return dict(code=code, stage=stage, stage_label=STAGES[stage], message=message, action=action,
                exception_type=exception_type if exception_type in TYPES else '',
                http_status=http_status if type(http_status) is int and 400 <= http_status <= 599 else 0)


def failure(exc, stage='worker'):
    """Read only exact known codes; never return str(exc), URLs, or response bodies."""
    code = getattr(exc, 'code', None)
    if not isinstance(code,str) or code not in REASONS:
        arg = exc.args[0] if len(exc.args) == 1 and isinstance(exc.args[0], str) else None
        code = arg if arg in REASONS else None
    status = 0
    if code is None:
        if isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            code = ('provider_auth_failed' if status in (401, 403) else
                    'provider_rate_limited' if status == 429 else
                    'provider_unavailable' if status >= 500 else 'provider_rejected')
        elif isinstance(exc, (httpx.TimeoutException, TimeoutError)):
            code = 'request_timeout'
        elif isinstance(exc, (httpx.ConnectError, ConnectionError)):
            code = 'connect_failed'
        elif isinstance(exc, httpx.HTTPError):
            code = 'transport_failed'
        elif isinstance(exc, json.JSONDecodeError):
            code = 'invalid_json'
        elif isinstance(exc, (sqlite3.Error, OSError)) and stage in ('persistence', 'prepare', 'worker'):
            code = 'database_unavailable'
        else:
            code = 'unexpected_error'
    # Known reasons own their stage; unknown errors keep the bounded execution stage.
    chosen = stage if code == 'unexpected_error' else ''
    return describe(code, stage=chosen, exception_type=type(exc).__name__, http_status=status)
