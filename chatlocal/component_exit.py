"""Ordered exit protocol for the local component tree.

prepare() is side-effect free. It reads the current control revision, managed
ownership and engine state and returns a short-lived confirmation token bound
to exactly those values. execute() re-reads them, rejects a changed token, then
stops new automatic work, retires engines, waits briefly for in-flight work,
stops only the verified owned SnowLuma tree and writes a queryable report.

This protocol cannot cancel messages that were already transmitted, cannot stop
external controllers/model requests, and never kills a process by port, PID or
image name without ownership verification. The native desktop shell has no
materials in this workspace, so that gap is reported instead of invented.
"""
import hashlib
import hmac
import json
import threading
import time
from datetime import datetime
from pathlib import Path

from .normalize import TZ
from .snowluma_secure import ManagedError, atomic_json, read_json
from .snowluma_runtime import port_diagnostics

CONFIRM_TTL = 120.0
MAX_WAIT = 10.0
STEPS = ('confirm', 'stop_new_tasks', 'retire_engines', 'wait_inflight',
         'stop_managed', 'ports', 'write_report')
NATIVE_ROOT = Path(__file__).resolve().parents[1] / 'desktop' / 'native'
NATIVE_SHELL_MATERIALS = (
    dict(id='csharp_source', label='原生 C# 壳源码', required=True),
    dict(id='exit_handshake', label='原生退出握手', required=True),
    dict(id='restart_hook', label='下次启动恢复钩子', required=True),
    dict(id='single_instance_mutex', label='单实例互斥', required=True),
)
# Static markers only prove that the protocol was written into the source.
# They never prove a real shell exit, so protocol_verified stays false.
NATIVE_MARKERS = {
    'csharp_source': (),
    'exit_handshake': ('/api/admin/components/exit/prepare', '/api/admin/components/exit'),
    'restart_hook': ('desktop-shell-state.json', '--recover'),
    'single_instance_mutex': ('Local\\\\ChatWeave.',),
}


def _read_shell_json(path):
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def shell_receipts(data_root=None):
    """Read shell-written receipts; absent files stay absent, never synthesized."""
    base = Path(data_root) if data_root is not None else NATIVE_ROOT.parents[1] / 'data'
    state = _read_shell_json(base / 'desktop-shell-state.json')
    exit_value = _read_shell_json(base / 'desktop-shell-exit.json')
    summary = None
    if isinstance(state, dict):
        summary = dict(generation=state.get('generation'), previous_generation=state.get('previous_generation'),
                       phase=str(state.get('phase') or ''), mode=str(state.get('mode') or ''),
                       written_by=str(state.get('written_by') or ''),
                       started_at=str(state.get('started_at') or ''),
                       pid=state.get('pid'))
    exit_summary = None
    if isinstance(exit_value, dict):
        exit_summary = dict(mode=str(exit_value.get('mode') or ''),
                            written_at=str(exit_value.get('written_at') or ''),
                            written_by=str(exit_value.get('written_by') or ''),
                            verified=bool(exit_value.get('verified')),
                            backend_exited=exit_value.get('backend_exited'),
                            coordinator_state=str(exit_value.get('coordinator_state') or ''))
    return dict(source=str(base), state=summary, exit=exit_summary)


def native_materials(root=None, data_root=None):
    """Static material view; source presence is checked, runtime acceptance is not claimed."""
    base = Path(root) if root is not None else NATIVE_ROOT
    source = base / 'ChatWeave.cs'
    found = source.is_file()
    text = ''
    if found:
        try:
            text = source.read_text(encoding='utf-8', errors='replace')
        except OSError:
            found, text = False, ''
    items = []
    for item in NATIVE_SHELL_MATERIALS:
        entry = {key: value for key, value in item.items()}
        markers = NATIVE_MARKERS[item['id']]
        matched = bool(found and item['id'] != 'csharp_source'
                       and all(marker in text for marker in markers))
        if not found:
            status = 'missing'
        elif item['id'] == 'csharp_source':
            status = 'source_found'
        else:
            status = 'implemented_unverified' if matched else 'not_implemented'
        entry['status'] = status
        entry['available'] = found
        entry['verified_in_source'] = matched
        items.append(entry)
    return dict(materials=items, available=False, materials_ready=found,
                source_dir=str(base), source_found=found, protocol_verified=False,
                receipt=shell_receipts(data_root),
                note=('壳源码已在工作区，退出/恢复协议已写入源码但未做真机验收；'
                      '本协议仍不能声称壳已退出。' if found else
                      '壳源码未找到；本协议不能管理壳进程，材料缺失如实列出。'))


def unmanaged_items(*, registry=None, root=None):
    """Unmanaged list projected from real engine state, never a fixed success claim."""
    from .engine_registry import controller_coverage
    materials = native_materials(root)
    native = dict(id='native_shell', label='原生桌面壳', source='src/tulpa/desktop/native',
                  state='partial', coverage='partial',
                  materials_ready=materials['materials_ready'],
                  protocol_verified=False, managed_exit=False,
                  reason=materials['note'])
    controllers = controller_coverage(registry)
    if controllers:
        controller = dict(id='controller', label='独立群聊控制器',
                          source='src/controller（Codex 负责）',
                          state='partial', coverage='partial', registered=True,
                          engines=len(controllers), real_transport=False,
                          reason='控制器引擎已注册并受派发边界约束；旧自动发言与真实传输未验证，不能视为完整纳管。')
    else:
        controller = dict(id='controller', label='独立群聊控制器',
                          source='src/controller（Codex 负责）',
                          state='unmanaged', coverage='none', registered=False,
                          engines=0, real_transport=False,
                          reason='控制器未注册引擎；其自动发言不能由本状态证明已停止。')
    return [
        native,
        controller,
        dict(id='external_model', label='外部 Agent 模型请求', source='MCP 宿主',
             state='unmanaged', coverage='none', reason='请求由外部 Agent 发起，Tulpa 只能停止本地服务，不能撤回已发出的模型请求。'),
        dict(id='dsh', label='DSH 项目任务', source='工作台外', state='unmanaged',
             coverage='none', reason='DSH 进程与任务未接入运行控制或退出协议。'),
        dict(id='qq_desktop', label='QQ 桌面进程', source='用户自启', state='unmanaged',
             coverage='none', reason='QQ 不属于托管实例，退出协议不会结束它。'),
    ]


class ExitBlocked(ValueError):
    """Stable machine-readable error; routes map code/status without guessing."""

    def __init__(self, code, message, *, status=400, **extra):
        super().__init__(message)
        self.code, self.status, self.extra = code, status, extra


def _iso(now):
    return datetime.fromtimestamp(float(now), TZ).isoformat(timespec='seconds')


def _ports(values):
    result = []
    for value in values or []:
        try:
            port = int(value)
        except (TypeError, ValueError):
            continue
        if 1024 <= port <= 65535 and port not in result:
            result.append(port)
    return result[:16]


class ExitCoordinator:
    def __init__(self, control, *, managed=None, registry=None, service=None,
                 report_path=None, clock=time.time, ports=None, native_root=None, controller=None):
        self.control, self.managed, self.registry = control, managed, registry
        self.service = service
        self.controller = controller
        self.report_path = Path(report_path) if report_path else None
        self.clock = clock
        self.ports = ports or port_diagnostics
        self.native_root = native_root
        self._lock = threading.RLock()
        self._executing = False

    def _managed_status(self):
        if self.managed is None:
            return {}
        try:
            value = self.managed.status()
        except Exception:
            return {}
        return value if isinstance(value, dict) else {}

    def _recorded_ports(self):
        status = self._managed_status()
        recorded = status.get('ports') if isinstance(status.get('ports'), dict) else {}
        return _ports(list(recorded.values()) if recorded else [])

    def _snapshot(self):
        now = self.clock()
        snapshot = self.control.snapshot()
        inflight = self.control.inflight()
        if self.managed is not None:
            ownership = self.managed.ownership()
        else:
            ownership = dict(ownership='absent', owned=False, managed=False, pid=None,
                             recorded_pid=None, instance='', generation=0, folder='',
                             reason='未安装 SnowLuma 托管。', checked_at=now)
        registry = (self.registry.summary() if self.registry is not None else
                    dict(engines=0, active_engines=0, stale_engines=0,
                         retired_engines=0, permits_open=0, reserved=0, permitted=0,
                         transmitting=0, unknown=0, active_leases=0))
        return dict(now=now, runtime_revision=int(snapshot.get('revision') or 0),
                    emergency=bool(snapshot.get('emergency')),
                    mode=str(snapshot.get('mode') or 'auto'),
                    inflight=inflight, ownership=ownership, registry=registry,
                    ports=self._recorded_ports())

    def _core(self, snapshot):
        ownership = snapshot['ownership']
        return dict(
            runtime_revision=snapshot['runtime_revision'],
            ownership=str(ownership.get('ownership') or 'unknown'),
            pid=ownership.get('pid') or ownership.get('recorded_pid'),
            instance=str(ownership.get('instance') or ''),
            generation=int(ownership.get('generation') or 0),
            mode=snapshot['mode'], emergency=snapshot['emergency'],
            ports=snapshot['ports'])

    @staticmethod
    def _token(core, now):
        expires = int(now + CONFIRM_TTL)
        payload = json.dumps(core, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        return f'{expires}:{hashlib.sha256(payload.encode()).hexdigest()}', expires

    def _verify(self, token, core, now):
        if not isinstance(token, str) or ':' not in token:
            raise ExitBlocked('confirm_required', '请先调用退出预览取得确认令牌。')
        expiry_text, _, digest = token.partition(':')
        if not expiry_text.isdigit() or len(digest) != 64:
            raise ExitBlocked('confirm_invalid', '确认令牌格式无效，请重新预览。')
        expiry = int(expiry_text)
        if now > expiry:
            raise ExitBlocked('confirm_expired', '确认令牌已过期，请重新预览当前状态。',
                              status=409, expires_at=expiry)
        payload = json.dumps(core, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        if not hmac.compare_digest(hashlib.sha256(payload.encode()).hexdigest(), digest):
            raise ExitBlocked('state_changed',
                              '运行状态、托管归属或端口在确认后已变化，请重新预览。',
                              status=409, confirm=core)

    def _plan(self, snapshot):
        blockers, warnings = [], []
        ownership = snapshot['ownership']
        kind = str(ownership.get('ownership') or 'unknown')
        if kind == 'unknown':
            blockers.append(dict(code='ownership_unknown', label='托管归属无法读取',
                                 reason=str(ownership.get('reason') or '')))
        elif kind == 'external':
            blockers.append(dict(code='external_service', label='外部 QQ 服务未纳管',
                                 reason=str(ownership.get('reason') or '')))
        elif kind == 'stale_record':
            warnings.append(dict(code='stale_owner_record', label='托管记录不可核验',
                                 reason=str(ownership.get('reason') or '')))
        inflight = snapshot['inflight']
        if inflight.get('actions') or inflight.get('operations') or inflight.get('plans'):
            warnings.append(dict(code='inflight_work', label='仍有在途工作',
                                 reason='退出会短暂等待；已进入传输/远端的动作不能撤回，UNKNOWN 不会自动重试。'))
        registry = snapshot['registry']
        if registry.get('permits_open'):
            warnings.append(dict(code='open_permits', label='仍有未完成派发',
                                 reason='未进入传输的预留会在退出时取消；TRANSMITTING 等待真实回执。'))
        if registry.get('transmitting'):
            warnings.append(dict(code='transmitting', label='派发已进入传输',
                                 reason='已进入传输的派发不能撤回，退出报告不会声称已取消。'))
        if self.report_path is None:
            blockers.append(dict(code='report_unavailable', label='退出报告路径未配置',
                                 reason='没有可查询的退出报告，不能证明退出结果。'))
        return blockers, warnings

    def prepare(self, *, reason='组件退出'):
        with self._lock:
            snapshot = self._snapshot()
            core = self._core(snapshot)
            token, expires = self._token(core, snapshot['now'])
            blockers, warnings = self._plan(snapshot)
            return dict(
                schema=1, ready=not blockers, token=token, expires_at=expires,
                ttl_seconds=CONFIRM_TTL, confirm=core, plan=dict(steps=list(STEPS)),
                blockers=blockers, warnings=warnings,
                report_path=str(self.report_path) if self.report_path else '',
                native_shell=native_materials(self.native_root),
                unmanaged=unmanaged_items(registry=self.registry, root=self.native_root),
                note='预览不改变任何状态；确认令牌绑定运行 revision、托管归属与端口，状态变化后需重新预览。')

    def _wait_inflight(self, seconds):
        deadline = time.monotonic() + max(0.0, seconds)
        while True:
            snapshot = self._snapshot()
            inflight = snapshot['inflight']
            # UNKNOWN is a durable result needing review, not a running worker.
            left = dict(actions=inflight['actions'] - inflight['by_state'].get('UNKNOWN', 0),
                        operations=inflight['operations'] - inflight['operation_states'].get('UNKNOWN', 0),
                        unknown=inflight['unknown'],
                        plans=int(inflight.get('plans') or 0),
                        sessions=int(inflight.get('sessions') or 0),
                        permits_open=int(snapshot['registry'].get('permits_open') or 0))
            if not (left['actions'] or left['operations'] or left['plans'] or left['permits_open']):
                return left, True
            if time.monotonic() >= deadline:
                return left, False
            time.sleep(.05)

    def _stop_local_service(self, reason, steps, errors):
        if self.controller is not None:
            try:
                self.controller.close()
                steps.append('owned_controller_stopped')
            except Exception:
                errors.append(dict(step='stop_new_tasks', code='controller_stop_failed',
                                   message='托管控制器停止未确认。'))
        if self.service is None:
            steps.append('local_service_absent')
            return
        try:
            self.service.tools.chat.stop_all(reason=f'{reason}（组件退出）')
            steps.append('chat_sessions_stopped')
        except Exception:
            errors.append(dict(step='stop_new_tasks', code='chat_stop_failed',
                               message='聊天会话未能全部停止；结果以退出报告为准。'))
        try:
            self.service.stop()
            steps.append('local_service_stopped')
        except Exception:
            errors.append(dict(step='stop_new_tasks', code='service_stop_failed',
                               message='本机 MCP 服务未能停止；结果以退出报告为准。'))

    def execute(self, token, *, operator='管理员', reason='组件退出', wait_seconds=3.0):
        wait_seconds = max(0.0, min(float(wait_seconds or 0), MAX_WAIT))
        with self._lock:
            if self._executing:
                raise ExitBlocked('exit_busy', '退出协议正在执行，请等待本轮报告。', status=409)
            snapshot = self._snapshot()
            self._verify(token, self._core(snapshot), snapshot['now'])
            self._executing = True
        try:
            return self._execute(token, snapshot, operator, reason, wait_seconds)
        finally:
            with self._lock:
                self._executing = False

    def _execute(self, token, snapshot, operator, reason, wait_seconds):
        started = self.clock()
        steps, errors = [], []
        inflight_before = dict(snapshot['inflight'])
        try:
            pause = self.control.pause(
                'global', '', reason=f'{reason}（需显式恢复）', operator=operator,
                idempotency_key='exit-' + hashlib.sha256(token.encode()).hexdigest()[:24])
            steps.append('global_pause')
        except Exception as exc:
            pause = dict(error=str(exc), code=getattr(exc, 'code', 'pause_failed'))
            errors.append(dict(step='stop_new_tasks', code=dict(pause).get('code', 'pause_failed'),
                               message='未能设置全局暂停，自动动作可能仍会开始。'))
        self._stop_local_service(reason, steps, errors)
        remaining, drained = self._wait_inflight(wait_seconds)
        if not drained:
            steps.append('inflight_timeout')
        try:
            retired = (self.registry.retire_all(reason=reason, operator=operator)
                       if self.registry is not None else
                       dict(engines_retired=0, leases_released=0, permits_cancelled=0,
                            transmitting=0, note='未安装引擎注册表。'))
            steps.append('engines_retired')
        except Exception as exc:
            retired = dict(error=str(exc), code=getattr(exc, 'code', 'retire_failed'))
            errors.append(dict(step='retire_engines', code=dict(retired).get('code', 'retire_failed'),
                               message='引擎未能全部注销；旧引擎可能仍在运行。'))
        if self.managed is not None:
            try:
                managed = self.managed.shutdown(reason=reason, wait_seconds=wait_seconds)
                steps.append('managed_shutdown')
            except Exception as exc:
                managed = dict(state='unknown', code=getattr(exc, 'code', 'shutdown_failed'),
                               residual=True, message=str(exc))
                errors.append(dict(step='stop_managed', code=managed['code'],
                                   message='托管服务未能确认停止。'))
        else:
            managed = dict(state='absent', residual=False, stopped=False,
                           note='未安装 SnowLuma 托管。')
        try:
            ports = managed.get('ports') if isinstance(managed, dict) else None
            if not isinstance(ports, dict):
                recorded = self._recorded_ports()
                ports = (self.ports(recorded) if recorded else
                         dict(schema=1, checked_at=self.clock(), ports=[], error='no_ports',
                              source='', bind_probed=False,
                              note='没有已记录的托管端口可诊断。'))
                steps.append('ports_rechecked')
        except Exception as exc:
            ports = dict(schema=1, checked_at=self.clock(), ports=[], error='diagnostics_failed',
                         note=str(exc))
            errors.append(dict(step='ports', code='diagnostics_failed',
                               message='端口诊断失败，不能确认下次可重启。'))
        finished = self.clock()
        residual = bool(isinstance(managed, dict) and managed.get('residual'))
        state = ('failed' if any(item.get('step') in ('stop_new_tasks', 'retire_engines')
                                 and item.get('code') in ('pause_failed', 'retire_failed')
                                 for item in errors) else
                 'partial' if errors or residual or not drained else 'completed')
        after = self._snapshot()
        report = dict(
            schema=1, state=state, reason=str(reason)[:200], operator=str(operator)[:80],
            started_at=started, finished_at=finished,
            elapsed=round(max(0.0, finished-started), 3),
            generated_at=_iso(finished), steps=steps, errors=errors,
            confirm=dict(expires_at=int(str(token).partition(':')[0] or 0),
                         runtime_revision=snapshot['runtime_revision'],
                         ownership=snapshot['ownership'].get('ownership'),
                         pid=snapshot['ownership'].get('pid')),
            pause=pause, registry=retired, managed=managed,
            inflight=dict(before={k: inflight_before.get(k) for k in
                                  ('actions', 'operations', 'plans', 'sessions', 'unknown')},
                          remaining=remaining, drained=bool(drained)),
            ports=ports,
            after=dict(runtime_revision=after['runtime_revision'],
                       ownership=after['ownership'].get('ownership'),
                       permits_open=after['registry'].get('permits_open')),
            native_shell=native_materials(self.native_root),
            unmanaged=unmanaged_items(registry=self.registry, root=self.native_root),
            notes=[
                '全局暂停会保留到下次启动；恢复聊天需要显式操作，QQ 在线不会自动恢复 AI。',
                '已交给 QQ 的消息无法撤回；UNKNOWN 不自动重试。',
                '本协议不结束 QQ、外部控制器、DSH 或原生壳；这些项在 unmanaged 中如实列出。',
                '端口诊断只在本机只读执行，区分 LISTENING 与 TIME_WAIT，不按端口结束进程。',
            ])
        if self.report_path is not None:
            try:
                atomic_json(self.report_path, report)
                report['written'] = True
            except (ManagedError, OSError) as exc:
                report['written'] = False
                report['write_error'] = getattr(exc, 'code', 'report_write_failed')
                if state == 'completed':
                    report['state'] = 'partial'
                    report['errors'] = errors + [dict(step='write_report',
                                                      code='report_write_failed',
                                                      message='退出报告未能落盘。')]
        else:
            report['written'] = False
        return report

    def ports_now(self, extra=None):
        values = self._recorded_ports()
        values += [port for port in _ports(extra or []) if port not in values]
        if not values:
            return dict(schema=1, checked_at=self.clock(), ports=[], error='no_ports',
                        source='', bind_probed=False,
                        note='没有已记录的托管端口可诊断。')
        return self.ports(values[:16])

    def report(self):
        if self.report_path is None:
            return None
        try:
            if not self.report_path.exists():
                return None
            value = read_json(self.report_path)
        except (ManagedError, OSError):
            return dict(schema=1, state='unknown', code='report_unreadable',
                        message='退出报告无法读取；未重置该文件。', finished_at=0)
        return value or None
