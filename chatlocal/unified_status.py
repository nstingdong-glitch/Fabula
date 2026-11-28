"""Read-only projection of the one local runtime state.

The console needs a single answer to "what is blocked, what is running and
which parts are not managed". This module only reads existing control rows,
service flags and component status. It never starts a model, sends a message,
probes a network port or writes files.
"""
import time
from datetime import datetime

from .component_exit import native_materials
from .engine_registry import (ADMISSION_TTL, PERMIT_STATES, STAGE_ORDER,
                              controller_coverage)
from .normalize import TZ
from .runtime_control import ACTIVE_STATES, SUPPORTED_SWITCHES, SWITCH_LABELS

CONTRACT_VERSION = '1.2'
CONTRACT_BASELINE = 'B0-20261021-cbef025abc6d'

# Capabilities the backend can actually honour in this contract version.
CAPABILITIES = {
    'runtime_unified_status': True,
    'permission_revision': True,
    'idempotent_control': True,
    'engine_registry': True,
    'dispatch_permits': True,
    'dispatch_admission': True,
    'stop_dispatch_boundary': True,
    'transport_gateway': True,
    'activity_leases': True,
    'component_exit_protocol': True,
    'port_diagnostics': True,
    'budget_policy': True,
    'budget_topup': True,
    'budget_producer': True,
    'budget_reservation': False,
    'activity_cursor': True,
    'model_unbind': True,
    'simulated_transport': True,
    'real_transport': False,
    'native_shell_managed_exit': False,
}

DOMAINS = {
    'runtime': dict(status='ready', version='1.2',
                    note='统一状态、停止、暂停、开关、审批与动作取消已可联调；全局停止同时取消未消费的派发准入。'),
    'connections': dict(status='ready', version='1.2',
                        note='连接身份、原 Token 改权限、权限 revision 与撤销已可联调；授权变化会取消预留中的派发。'),
    'components': dict(status='ready', version='1.2',
                       note='托管归属分类、端口诊断与确认式退出协议已可联调；原生壳源码已纳入但真机验收未完成。'),
    'dispatch': dict(status='ready', version='1.2',
                     note='引擎注册、心跳、预留/许可/准入/开始/回执与租约 fencing 已可联调；deliver 是唯一执行发送的入口，与停止共用同一序列锁；真实传输仍为 false。'),
    'model_bindings': dict(status='ready', version='1.2',
                           note='配置读取、重置预览与确认式 .env 解绑已实现；不发起真实模型请求。'),
    'usage': dict(status='partial', version='1.2',
                  note='已有用量汇总、预算策略与手动追加；原生 Agent/Reply/Workspace/记忆/识图与已注册控制器的模型调用已接入预算预留与结算；DSH/外部 Agent 的模型调用不可采集，budget_reservation=false，reserved 只统计真实预留表。'),
    'activity': dict(status='ready', version='1.2',
                     note='跨来源活动游标已实现；只返回脱敏摘要，不含正文与密钥。'),
}

UNMANAGED_REASONS = {
    'external_model': '请求由外部 Agent 发起，Tulpa 只看到调用与回执。',
    'dsh': 'DSH 进程与任务未接入运行控制或预算。',
    'native_memory': '记忆整理与外部控制器未接入运行控制。',
}


def _unmanaged(registry, native):
    """Project unmanaged items from real state, not a fixed success claim."""
    controllers = controller_coverage(registry)
    if controllers:
        controller = dict(id='controller', label='独立群聊控制器',
                          source='src/controller（Codex 负责）',
                          state='partial', coverage='partial', registered=True,
                          engines=len(controllers), real_transport=False,
                          reason='控制器引擎已注册并受统一派发边界约束；旧自动发言与真实传输未验证，不能视为完整纳管。')
    else:
        controller = dict(id='controller', label='独立群聊控制器',
                          source='src/controller（Codex 负责）',
                          state='unmanaged', coverage='none', registered=False,
                          engines=0, real_transport=False,
                          reason='控制器未注册引擎；其自动发言不能由本状态证明已停止。')
    items = [
        dict(id='native_shell', label='原生桌面壳', source='src/tulpa/desktop/native',
             state='partial', coverage='partial',
             materials_ready=bool(native.get('materials_ready')),
             protocol_verified=False, managed_exit=False,
             reason=str(native.get('note') or '')),
        controller,
    ]
    for name in ('external_model', 'dsh', 'native_memory'):
        items.append(dict(id=name, state='unmanaged', coverage='none',
                          reason=UNMANAGED_REASONS[name],
                          source={'external_model': 'MCP 宿主',
                                  'dsh': '工作台外',
                                  'native_memory': 'Tulpa 原生链路'}[name],
                          label={'external_model': '外部 Agent 模型请求',
                                 'dsh': 'DSH 项目任务',
                                 'native_memory': '原生长期记忆整理'}[name]))
    return items


def iso(now):
    return datetime.fromtimestamp(now, TZ).isoformat(timespec='seconds')


def _component(service, managed, ownership=None, registry=None):
    items = []
    try:
        status = service.status() if service is not None else None
    except Exception:
        status = None
    if isinstance(status, dict):
        running = bool(status.get('running'))
        items.append(dict(id='tulpa_mcp', state='running' if running else 'stopped',
                          phase='serving' if running else 'off', owned=True,
                          reason='' if running else (status.get('error') or 'MCP 服务未启动。'),
                          source='app.state.tulpa_mcp'))
    else:
        items.append(dict(id='tulpa_mcp', state='unknown', phase='unknown', owned=True,
                          reason='MCP 服务状态尚未安装或无法读取。', source='app.state.tulpa_mcp'))
    try:
        snow = managed.status() if managed is not None else None
    except Exception:
        snow = dict(phase='error', code='status_unavailable', message='托管状态无法读取。')
    if isinstance(snow, dict):
        phase = str(snow.get('phase') or 'idle')
        state = ('running' if phase == 'ready' else
                 'degraded' if phase in ('error', 'reconnecting') else
                 'stopped' if phase in ('idle', 'cancelled', 'revoked', 'stopped') else
                 'degraded')
        items.append(dict(id='snowluma', state=state, phase=phase,
                          owned=bool(ownership.get('owned')) if isinstance(ownership, dict)
                          else bool(snow.get('enabled') and snow.get('service_pid')),
                          ownership=str(ownership.get('ownership') or '') if isinstance(ownership, dict) else '',
                          pid=(ownership.get('pid') or ownership.get('recorded_pid')) if isinstance(ownership, dict) else snow.get('service_pid'),
                          reason=str(snow.get('message') or snow.get('code') or ''),
                          source='snowluma_managed',
                          account=str(snow.get('account') or '')))
    else:
        items.append(dict(id='snowluma', state='unknown', phase='unknown', owned=False,
                          ownership='unknown',
                          reason='未安装 SnowLuma 托管或未读取状态。', source='snowluma_managed'))
    controllers = controller_coverage(registry)
    if controllers:
        items.append(dict(id='controller', state='partial', phase='registered', owned=False,
                          registered=True, engines=len(controllers), real_transport=False,
                          coverage='partial',
                          reason='控制器引擎已注册并受派发边界约束；旧自动发言与真实传输未验证。',
                          source='src/controller'))
    else:
        items.append(dict(id='controller', state='unmanaged', phase='unmanaged', owned=False,
                          registered=False, engines=0, real_transport=False,
                          reason='独立控制器未注册统一 Runtime。', source='src/controller'))
    return items


def _dispatch(registry):
    admission = dict(required=True, ttl_seconds=ADMISSION_TTL,
                     issue_stage='admission', start_stage='transmit_enter',
                     start_route='/api/admin/dispatch/{permit_id}/start',
                     deliver_route='/api/admin/dispatch/{permit_id}/deliver',
                     send_entry='deliver', gateway='transport_gateway',
                     stop_cancels_unconsumed=True, replay_never_sends=True,
                     note='transmit 只签发短时准入；start 只消费准入，deliver 在同一序列内完成发送；停止先取消未消费准入。')
    if registry is None:
        return dict(available=False, engines=0, active_engines=0, stale_engines=0,
                    retired_engines=0, permits_open=0, reserved=0, permitted=0,
                    transmitting=0, unknown=0, active_leases=0,
                    stages=list(STAGE_ORDER), permit_states=list(PERMIT_STATES),
                    admission=admission, real_transport=False,
                    note='引擎注册表未安装；不能证明外部引擎已停止发言。')
    value = registry.summary()
    value.update(available=True, stages=list(STAGE_ORDER),
                 permit_states=list(PERMIT_STATES),
                 admission=admission, real_transport=False,
                 note='RESERVED/PERMITTED 尚未传输；TRANSMITTING 表示准入已在发送入口消费；UNKNOWN 不自动重试。')
    return value


def _exit(report):
    if not isinstance(report, dict):
        return dict(phase='idle', tracked=False, updated=0, residual=False,
                    reason='尚未执行组件退出；不能据此声称任何组件已停止。')
    managed = report.get('managed') if isinstance(report.get('managed'), dict) else {}
    before = managed.get('before') if isinstance(managed.get('before'), dict) else {}
    state = str(report.get('state') or 'unknown')
    return dict(phase=state if state in ('completed', 'partial', 'failed', 'unknown', 'idle')
                else 'unknown',
                tracked=True, updated=float(report.get('finished_at') or 0),
                reason=str(report.get('reason') or ''),
                elapsed=float(report.get('elapsed') or 0),
                residual=bool(managed.get('residual')),
                stopped=bool(managed.get('stopped')),
                ownership=str(before.get('ownership') or ''),
                inflight=report.get('inflight') if isinstance(report.get('inflight'), dict) else {},
                ports=report.get('ports') if isinstance(report.get('ports'), dict) else {},
                native_shell=report.get('native_shell') if isinstance(report.get('native_shell'), dict) else {},
                written=bool(report.get('written')))


def _qq(service, now):
    receiver = None
    try:
        receiver = service.tools.chat.receiver if service is not None else None
        status = receiver.status() if receiver is not None else None
    except Exception:
        status = None
    if not isinstance(status, dict):
        return dict(state='unknown', account='', source='event_receiver_not_installed',
                    checked_at=iso(now), reason='事件接收器尚未安装。')
    state = str(status.get('state') or 'unknown')
    mapped = ('online' if state == 'connected' else
              'offline' if state in ('stopped', 'disconnected') else
              'unknown')
    return dict(state=mapped, raw_state=state, account=str(status.get('account') or ''),
                source='onebot_event_receiver', checked_at=iso(now),
                reason=str(status.get('note') or ''))


def _blockers(snapshot):
    items = []
    now = float(snapshot.get('updated') or 0)
    if snapshot.get('emergency'):
        if snapshot.get('emergency_persistence_confirmed') is False:
            items.append(dict(code='stop_persistence_unconfirmed', label='急停持久化未确认',
                              scope='global', source='runtime_control', since=now,
                              reason='本进程已阻断；请排查存储。不能保证所有写入失败后的重启状态。',
                              clearable_by='repair_storage_then_explicit_release'))
        items.append(dict(code='emergency_stop', label='全局急停', scope='global',
                          source='runtime_control', since=float(snapshot.get('emergency_since') or now),
                          reason=str(snapshot.get('emergency_reason') or '管理员全局急停'),
                          clearable_by='explicit_release'))
    for pause in snapshot.get('pauses') or []:
        if not pause.get('active'):
            continue
        scope = f"{pause.get('scope_type')}:{pause.get('scope_id')}"
        items.append(dict(code='paused', label='范围暂停', scope=scope,
                          source='runtime_control', since=float(pause.get('updated') or now),
                          reason=str(pause.get('reason') or '管理员暂停'),
                          clearable_by='release_pause'))
    mode = str(snapshot.get('mode') or 'auto')
    if mode != 'auto':
        items.append(dict(code='observe_only' if mode == 'observe' else 'approval_required',
                          label='只观察模式' if mode == 'observe' else '人工批准模式',
                          scope='global', source='runtime_control',
                          since=float(snapshot.get('mode_updated') or now),
                          reason='运行模式不是自动。', clearable_by='set_mode_auto'))
    for switch in snapshot.get('switches') or []:
        if (switch.get('scope_type') == 'global' and switch.get('enabled') is False
                and switch.get('category') in SUPPORTED_SWITCHES):
            items.append(dict(code='behavior_disabled',
                              label=f"行为开关：{SWITCH_LABELS.get(switch.get('category'), switch.get('category'))}",
                              scope='global', source='runtime_control',
                              since=float(switch.get('updated') or now),
                              reason='全局行为开关已关闭。', clearable_by='switch_on'))
    return items


def _ai_state(snapshot, inflight):
    if snapshot.get('emergency'):
        return 'stopped'
    active_pauses = [p for p in snapshot.get('pauses') or [] if p.get('active')]
    if any(p.get('scope_type') == 'global' for p in active_pauses):
        return 'stopped'
    if active_pauses:
        return 'paused'
    if str(snapshot.get('mode') or 'auto') != 'auto':
        return 'restricted'
    if any(s.get('scope_type') == 'global' and s.get('enabled') is False
           and s.get('category') in SUPPORTED_SWITCHES for s in snapshot.get('switches') or []):
        return 'restricted'
    if inflight.get('actions') or inflight.get('sessions') or inflight.get('plans') or inflight.get('operations'):
        return 'active'
    return 'idle'


def unified(control, *, service=None, managed=None, registry=None, exit_report=None,
            clock=time.time):
    """Build the unified runtime view; all reads are local and side-effect free."""
    now = clock()
    snapshot = control.snapshot()
    queue = control.queue()
    inflight = control.inflight()
    blockers = _blockers(snapshot)
    ownership = None
    reader = getattr(managed, 'ownership', None)
    if callable(reader):
        try:
            ownership = reader()
        except Exception:
            ownership = None
    return dict(
        contract_version=CONTRACT_VERSION,
        generated_at=iso(now),
        revision=int(snapshot.get('revision') or 0),
        ai=dict(intent=str(snapshot.get('mode') or 'auto'),
                state=_ai_state(snapshot, inflight),
                note='这是 Tulpa 本地投影；窗口可见性不是 AI 运行证据，外部控制器与模型未完全纳管。'),
        emergency=dict(engaged=bool(snapshot.get('emergency')),
                       persistence_confirmed=bool(snapshot.get('emergency_persistence_confirmed')),
                       since=float(snapshot.get('emergency_since') or 0),
                       by=str(snapshot.get('emergency_by') or ''),
                       reason=str(snapshot.get('emergency_reason') or '')),
        blockers=blockers,
        qq=_qq(service, now),
        components=_component(service, managed, ownership, registry),
        dispatch=_dispatch(registry),
        exit=_exit(exit_report),
        inflight=inflight,
        queue=queue,
        unmanaged=_unmanaged(registry, native_materials()),
        managed_scope=str(snapshot.get('managed_scope') or ''),
        notes=[
            '急停、暂停、开关和审批来自本地数据库，重启后保留。',
            '外部控制器、原生模型、DSH 与原生记忆未完全纳管，不能由本状态证明其已停止。',
            '已交给 QQ 的消息无法撤回；取消只表示请求，结果以真实回执为准。',
            'transmit 只签发准入；实际发送必须在入口调用 start 消费，停止会先取消未消费的准入。',
        ],
    )


def contract():
    """Capability discovery for frontends; no runtime read or side effect."""
    return dict(contract_version=CONTRACT_VERSION, baseline=CONTRACT_BASELINE,
                generated_at=iso(time.time()), timezone='Asia/Shanghai',
                domains={key: dict(value) for key, value in DOMAINS.items()},
                capabilities=dict(CAPABILITIES),
                notes=[
                    '外部控制器、原生模型、DSH 与原生记忆未完全纳管。',
                    '本接口只反映 Tulpa 已持久化的状态与已声明的能力。',
                    '计划项返回 false，不得在前端显示为已完成。',
                ])
