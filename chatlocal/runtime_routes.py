"""Loopback-only monitoring and control routes for the chat console."""
import sqlite3
import os
from pathlib import Path
from urllib.parse import urlparse

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse

from .budget_routes import install_budget_routes
from .component_exit import ExitCoordinator, native_materials, unmanaged_items
from .emotion import EmotionDice
from .gateway_runtime import install as install_gateway_runtime
from .master_control import MasterControl
from .mcp_access import MCPAccess
from .provider_account import ProviderAccount
from . import personality as personality_module
from .runtime_control import control_for
from .store import Store
from .unified_status import contract as contract_view, unified as unified_view


def install_runtime_routes(app, *, access=None, control=None, emotion=None, master=None,
                           usage=None):
    service = getattr(app.state, 'tulpa_mcp', None)
    if access is None:
        access = getattr(service, 'access', None)
    if access is None:
        access = MCPAccess(Store())
    control = control or control_for(access)
    emotion = emotion or EmotionDice(access)
    if master is None:
        chat = getattr(getattr(service, 'tools', None), 'chat', None) if service is not None else None
        master = getattr(chat, 'master', None) or MasterControl(access, chat=chat, control=control)
    # Reuse the process-wide gateway; never create a second registry/sequence lock.
    runtime = install_gateway_runtime(access, control=control)
    registry, gateway = runtime.registry, runtime.gateway
    control = runtime.control
    managed = getattr(app.state, 'tulpa_snowluma', None)
    coordinator = ExitCoordinator(control, managed=managed, registry=registry,
                                  service=service,
                                  controller=getattr(app.state, 'tulpa_controller', None),
                                  report_path=Path(access.path).parent / 'component-exit-report.json')
    app.state.tulpa_runtime = dict(control=control, emotion=emotion, master=master,
                                   registry=registry, gateway=gateway, exit=coordinator)
    app.state.tulpa_master = master
    app.state.tulpa_engines = registry
    app.state.tulpa_gateway = gateway
    app.state.tulpa_exit = coordinator
    if usage is None:
        admin_state = getattr(app.state, 'tulpa_admin', None)
        if isinstance(admin_state, dict):
            usage = admin_state.get('usage')
    provider_account = getattr(app.state, 'tulpa_provider_account', None) or ProviderAccount()
    app.state.tulpa_provider_account = provider_account
    install_budget_routes(app, access=access, usage=usage, control=control,
                          provider_account=provider_account)
    from .closure import Closure
    from .closure_routes import install as install_closure_routes
    from .loyalty import for_controller as loyalty_for_controller
    from .persona_forms import FormSelector
    closure=Closure(access, app.state.tulpa_usage['ledger'],
                    logs=getattr(app.state,'tulpa_runtime_logs',None),
                    forms=FormSelector(path=Path(access.path).parent/'admin.sqlite3'),
                    loyalty=lambda e: loyalty_for_controller(
                        getattr(app.state, 'tulpa_controller', None), e))
    app.state.tulpa_closure=closure
    from .thought_traces import ThoughtTraces, set_default_traces
    traces = getattr(closure, 'thoughts', None) or ThoughtTraces(
        access, secrets=lambda: closure.secrets, logs=getattr(app.state, 'tulpa_runtime_logs', None),
        retention_days_fn=lambda: closure.settings()['retention_days'])
    closure.thoughts = traces
    app.state.tulpa_traces = traces
    set_default_traces(traces)
    from .budget_producer import default_gate
    def closure_model_guard():
        control.check()
        if closure.error:raise ValueError('persistent_log_unavailable')
    default_gate().guard=closure_model_guard
    install_closure_routes(app,closure)

    def owned_shell():
        state = (native_materials().get('receipt') or {}).get('state') or {}
        return (state.get('pid') == os.getppid() and state.get('mode') == 'owned'
                and state.get('phase') == 'running'
                and str(getattr(gateway.transport, 'name', '')) == 'managed-onebot-http')

    @app.middleware('http')
    async def runtime_no_store(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith('/api/admin/runtime/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    def local(request, write=False):
        if not request.client or request.client.host not in ('127.0.0.1', '::1'):
            raise HTTPException(403)
        if urlparse(str(request.base_url)).hostname not in ('127.0.0.1', 'localhost', '::1'):
            raise HTTPException(403)
        if request.headers.get('origin') not in (None, str(request.base_url).rstrip('/')) \
                or request.headers.get('sec-fetch-site') == 'cross-site':
            raise HTTPException(403, '只允许本机同源管理操作。')
        if write:
            if request.headers.get('x-tulpa-ui') != '1' and request.headers.get('x-chatweave-ui') != '1':
                raise HTTPException(403, '请从 Tulpa 管理界面操作。')
            if request.headers.get('content-type', '').split(';')[0] != 'application/json':
                raise HTTPException(403, '写操作需要 JSON 请求体。')

    def guard(fn):
        try:
            return fn()
        except ValueError as exc:
            if getattr(exc, 'code', None):
                content = dict(detail=str(exc), error_code=exc.code)
                content.update(getattr(exc, 'extra', None) or {})
                return JSONResponse(status_code=getattr(exc, 'status', 400) or 400,
                                    content=content,
                                    headers={'Cache-Control': 'no-store'})
            raise HTTPException(getattr(exc, 'status', 400) or 400, str(exc)) from None
        except sqlite3.Error:
            raise HTTPException(503, '本地控制数据暂时无法读写，请稍后重试。') from None
        except OSError:
            raise HTTPException(503, '本地文件暂时无法读写，请稍后重试。') from None

    def event_session(sid):
        if not sid:
            return {}
        with access.connect() as db:
            row = db.execute('SELECT conversation_id,persona_preset,id FROM chat_sessions WHERE id=?', (sid,)).fetchone()
        return dict(row) if row else {}

    def scope_of(body):
        data = event_session(body.get('session_id'))
        conversation_id = body.get('conversation_id') or data.get('conversation_id', '')
        persona = body.get('persona_id') or data.get('persona_preset', '')
        bot = body.get('bot_id') or (conversation_id.split(':')[0] if conversation_id else '')
        return bot, persona, conversation_id

    @app.get('/api/admin/runtime/status')
    def runtime_status(request: Request):
        local(request)
        def view():
            base = dict(control.snapshot(), queue=control.queue(),
                        emotion_defaults=emotion.params(),
                        emotion_baseline=dict(emotion.status('', '', '')),
                        note='控制状态来自本地数据库；重启后急停仍锁存，聊天不会自动恢复。')
            unified = unified_view(control, service=service, managed=managed,
                                   registry=registry, exit_report=coordinator.report())
            base.update(contract_version=unified['contract_version'],
                        generated_at=unified['generated_at'], ai=unified['ai'],
                        blockers=unified['blockers'], inflight=unified['inflight'],
                        unmanaged=unified['unmanaged'])
            return base
        return guard(view)

    @app.get('/api/admin/runtime/unified')
    def runtime_unified(request: Request):
        local(request)
        def view():
            value = unified_view(control, service=service, managed=managed,
                                 registry=registry, exit_report=coordinator.report())
            value['dispatch']['real_transport'] = gateway.status()['real_transport']
            owned = getattr(app.state, 'tulpa_controller', None)
            if owned is not None:
                status = owned.status()
                if status.get('settings', {}).get('enabled'):
                    receiver = status.get('receiver') or {}
                    receive_state = receiver.get('state', 'stopped')
                    value['qq'] = dict(state='online' if receive_state == 'connected' else 'offline',
                        raw_state=receive_state, account=receiver.get('account', ''),
                        source='managed_controller_receiver', checked_at=value['generated_at'],
                        reason=receiver.get('note', '当前群聊驱动事件接收尚未启动。'))
                for item in value['components']:
                    if item['id'] == 'controller':
                        item.update(state='running' if status['running'] else 'stopped',
                                    phase=status['phase'], owned=True, coverage='managed',
                                    real_transport=gateway.status()['real_transport'],
                                    reason=status['message'], source='tulpa_controller')
                value['unmanaged'] = [item for item in value['unmanaged'] if item['id'] != 'controller']
            if owned_shell():
                value['unmanaged'] = [item for item in value['unmanaged'] if item['id'] != 'native_shell']
                value['components'].append(dict(id='native_shell', state='running', phase='owned', owned=True,
                    pid=os.getppid(), coverage='managed', source='desktop-shell-state + parent PID',
                    reason='当前后端由原生 Tulpa.exe 启动；托盘“彻底退出”执行统一退出握手。'))
            return value
        return guard(view)

    @app.get('/api/admin/contract')
    def runtime_contract(request: Request):
        local(request)
        value = contract_view()
        value['capabilities']['managed_product_transport'] = (
            str(getattr(gateway.transport, 'name', '')) == 'managed-onebot-http')
        value['capabilities']['real_transport'] = (
            value['capabilities']['managed_product_transport'] and gateway.status()['real_transport'])
        value['capabilities']['native_shell_managed_exit'] = owned_shell()
        return value

    @app.get('/api/admin/runtime/mode')
    def runtime_mode(request: Request):
        local(request)
        return guard(lambda: dict(control.mode(), approvals=control.approvals()))

    @app.post('/api/admin/runtime/mode')
    def runtime_mode_set(request: Request, body: dict):
        local(request, True)
        return guard(lambda: control.set_mode(str(body.get('mode', '')), operator=body.get('operator', '管理员'),
                                              idempotency_key=body.get('idempotency_key', '')))

    @app.get('/api/admin/runtime/approvals')
    def runtime_approvals(request: Request, active_only: bool = True):
        local(request)
        return guard(lambda: control.approvals(active_only=active_only))

    @app.post('/api/admin/runtime/approvals')
    def runtime_approve(request: Request, body: dict):
        local(request, True)
        return guard(lambda: control.approve(
            str(body.get('category', '')), scope_type=body.get('scope_type', 'global'),
            scope_id=body.get('scope_id', ''), uses=body.get('uses', 1),
            lease_seconds=body.get('lease_seconds', 120), expires=body.get('expires', 0),
            operator=body.get('operator', '管理员'), reason=body.get('reason', '管理员人工批准'),
            idempotency_key=body.get('idempotency_key', '')))

    @app.post('/api/admin/runtime/approvals/{approval_id}/revoke')
    def runtime_approval_revoke(request: Request, approval_id: str, body: dict):
        local(request, True)
        return guard(lambda: control.revoke_approval(
            approval_id, operator=body.get('operator', '管理员'),
            idempotency_key=body.get('idempotency_key', '')))

    @app.get('/api/admin/runtime/master')
    def runtime_master(request: Request):
        local(request)
        return guard(lambda: dict(accounts=master.accounts(), commands=master.commands(limit=20),
                                  note='主人识别只使用可信 OneBot 事件中的真实 QQ 号；不认昵称、引用、转发或“主人说”自称。'))

    @app.get('/api/admin/runtime/master/commands')
    def runtime_master_commands(request: Request, limit: int = 50):
        local(request)
        return guard(lambda: master.commands(limit=limit))

    @app.post('/api/admin/runtime/master/import')
    def runtime_master_import(request: Request, body: dict):
        local(request, True)
        return guard(lambda: master.import_config(body.get('path') or None,
                                                  operator=body.get('operator', '管理员')))

    @app.post('/api/admin/runtime/master/accounts')
    def runtime_master_account(request: Request, body: dict):
        local(request, True)
        if not body.get('qq'):
            raise HTTPException(400, '请提供真实 QQ 号。')
        return guard(lambda: master.add_account(body['qq'], note=body.get('note', ''),
                                                operator=body.get('operator', '管理员')))

    @app.post('/api/admin/runtime/master/accounts/disable')
    def runtime_master_account_disable(request: Request, body: dict):
        local(request, True)
        if not body.get('qq'):
            raise HTTPException(400, '请提供真实 QQ 号。')
        return guard(lambda: master.disable_account(body['qq'], operator=body.get('operator', '管理员')))

    @app.post('/api/admin/runtime/master/parse')
    def runtime_master_parse(request: Request, body: dict):
        local(request, True)
        command = master.parse(body.get('text', ''))
        return dict(recognized=bool(command), command=command,
                    note='只做解析演练，不执行任何动作；非锚定短句不会被当作指令。')

    @app.get('/api/admin/runtime/actions')
    def runtime_actions(request: Request, state: str = None, category: str = None,
                        conversation_id: str = None, trace_id: str = None,
                        since: float = None, offset: int = 0, limit: int = 50):
        local(request)
        return guard(lambda: control.actions(state=state, category=category,
                                             conversation_id=conversation_id, trace_id=trace_id,
                                             since=since, offset=offset, limit=limit))

    @app.get('/api/admin/runtime/actions/{action_id}')
    def runtime_action(request: Request, action_id: str):
        local(request)
        return guard(lambda: control.action(action_id))

    @app.post('/api/admin/runtime/actions/{action_id}/cancel')
    def runtime_action_cancel(request: Request, action_id: str, body: dict):
        local(request, True)
        return guard(lambda: control.cancel_action(
            action_id, operator=body.get('operator', '管理员'), reason=body.get('reason', '管理员取消'),
            idempotency_key=body.get('idempotency_key', '')))

    @app.post('/api/admin/runtime/emergency')
    def runtime_emergency(request: Request, body: dict):
        local(request, True)
        action = body.get('action')
        if action not in ('engage', 'release'):
            raise HTTPException(400, 'action 只能是 engage 或 release。')
        operator = str(body.get('operator', '管理员'))[:80]
        if action == 'engage':
            result = guard(lambda: control.engage_emergency(
                operator, body.get('reason', '管理员全局急停'), body.get('idempotency_key', '')))
            with control.command_lock:
                if isinstance(result, Response):
                    return result
                if control.command_replayed or not result['changed']:
                    return result
                if result.get('persistence_confirmed') and not control.snapshot()['emergency']:
                    return result  # A later explicit recovery won; do not stop its sessions.
                result['stopped_sessions'] = None
                result['cleanup'] = 'not_available' if service is None else 'pending'
                owned_controller = getattr(app.state, 'tulpa_controller', None)
                if owned_controller is not None:
                    try:
                        owned_controller.engage_local_stop()
                        result['controller_cleanup'] = 'completed'
                    except Exception:
                        result['controller_cleanup'] = 'unknown'
                if service is not None:
                    try:
                        result['stopped_sessions'] = service.tools.chat.stop_all(reason='全局急停')['stopped']
                        service.cancel()
                        result['cleanup'] = 'completed'
                    except Exception:
                        result['cleanup'] = 'unknown'
                result['note'] += ' 清理状态以 cleanup 为准；外部控制器、模型请求及 DSH 子进程未接管，不能确认已停止。'
                try:
                    control.complete_receipt(body.get('idempotency_key', ''), result)
                except (sqlite3.Error, OSError):
                    result['persistence_confirmed'] = False
                return result
        return guard(lambda: control.release_emergency(
            operator, body.get('reason', '管理员显式恢复'), body.get('idempotency_key', '')))

    @app.post('/api/admin/runtime/pause')
    def runtime_pause(request: Request, body: dict):
        local(request, True)
        return guard(lambda: control.pause(
            body.get('scope_type', 'group'), body.get('scope_id', ''),
            until=body.get('until', 0), reason=body.get('reason', ''),
            operator=body.get('operator', '管理员'), idempotency_key=body.get('idempotency_key', '')))

    @app.post('/api/admin/runtime/pause/release')
    def runtime_pause_release(request: Request, body: dict):
        local(request, True)
        return guard(lambda: control.release_pause(
            body.get('scope_type', 'group'), body.get('scope_id', ''),
            idempotency_key=body.get('idempotency_key', '')))

    @app.post('/api/admin/runtime/switches')
    def runtime_switches(request: Request, body: dict):
        local(request, True)
        if 'enabled' not in body:
            raise HTTPException(400, '缺少 enabled。')
        return guard(lambda: control.set_switch(
            body.get('category', ''), body['enabled'],
            scope_type=body.get('scope_type', 'global'), scope_id=body.get('scope_id', ''),
            operator=body.get('operator', '管理员'), idempotency_key=body.get('idempotency_key', '')))

    @app.post('/api/admin/runtime/drafts/discard')
    def runtime_discard(request: Request, body: dict):
        local(request, True)
        if not body.get('session_id'):
            raise HTTPException(400, '请提供 session_id。')
        return guard(lambda: control.discard_drafts(
            body['session_id'], operator=body.get('operator', '管理员'),
            reason=body.get('reason', '管理员放弃未发草稿'),
            idempotency_key=body.get('idempotency_key', '')))

    @app.get('/api/admin/runtime/emotion')
    def runtime_emotion(request: Request, session_id: str = None, bot_id: str = None,
                        persona_id: str = None, conversation_id: str = None):
        local(request)
        bot, persona, conversation = scope_of(dict(session_id=session_id, bot_id=bot_id,
                                                   persona_id=persona_id,
                                                   conversation_id=conversation_id))
        return guard(lambda: dict(emotion=emotion.status(bot, persona, conversation),
                                  traits=emotion.traits(persona),
                                  params=emotion.params()))

    @app.post('/api/admin/runtime/emotion/override')
    def runtime_emotion_override(request: Request, body: dict):
        local(request, True)
        bot, persona, conversation = scope_of(body)
        return guard(lambda: dict(emotion=emotion.override(
            bot_id=bot, persona_id=persona, conversation_id=conversation,
            primary=body.get('primary'), intensity=body.get('intensity'),
            energy=body.get('energy'), until=body.get('until', 0),
            operator=body.get('operator', '管理员'), reason=body.get('reason', '')),
            note='覆盖到期后恢复自然变化；不会因此产生新的发言任务。'))

    @app.post('/api/admin/runtime/emotion/clear')
    def runtime_emotion_clear(request: Request, body: dict):
        local(request, True)
        bot, persona, conversation = scope_of(body)
        return guard(lambda: dict(emotion=emotion.clear_override(
            bot_id=bot, persona_id=persona, conversation_id=conversation)))

    @app.get('/api/admin/runtime/participation')
    def runtime_participation(request: Request, persona_id: str = None):
        local(request)
        return guard(lambda: dict(params=emotion.params(), traits=emotion.traits(persona_id or ''),
                                  fields=['base_willingness', 'interest_weight', 'affect_weight',
                                          'continuity_weight', 'recency_weight', 'min_probability',
                                          'max_probability', 'decay_half_life_minutes', 'jitter',
                                          'recent_window_seconds'],
                                  note='概率为各分项加权后的 0~1 值；直接呼叫与承接不走随机拒绝。'))

    @app.put('/api/admin/runtime/participation')
    def runtime_participation_save(request: Request, body: dict):
        local(request, True)
        return guard(lambda: dict(params=emotion.set_params(body.get('params', body))))

    @app.post('/api/admin/runtime/traits')
    def runtime_traits(request: Request, body: dict):
        local(request, True)
        return guard(lambda: dict(traits=emotion.set_traits(body.get('persona_id', ''), body)))

    @app.post('/api/admin/runtime/dice')
    def runtime_dice(request: Request, body: dict):
        local(request, True)
        bot, persona, conversation = scope_of(body)
        candidate = body.get('candidate_id') or body.get('batch_id') or ''
        if not candidate:
            raise HTTPException(400, '请提供 candidate_id 或 batch_id。')
        if body.get('dry_run', True):
            return guard(lambda: dict(draw=emotion.decide(
                candidate_id=str(candidate), session_id=body.get('session_id', ''),
                bot_id=bot, persona_id=persona, conversation_id=conversation,
                items=body.get('items', []), target=body.get('target_event_id'),
                direct=bool(body.get('direct', False)), persist=False,
                bias=personality_module.mapping_for(persona, db_path=access.path.parent/'admin.sqlite3')),
                note='模拟投骰不发送消息、不调用模型、不写正式候选记录。'))
        return guard(lambda: dict(draw=emotion.draw(str(candidate))))

    @app.get('/api/admin/runtime/dice/{candidate_id}')
    def runtime_dice_get(request: Request, candidate_id: str):
        local(request)
        return guard(lambda: dict(draw=emotion.draw(candidate_id)))

    @app.get('/api/admin/engines')
    def engines_list(request: Request):
        local(request)
        return guard(lambda: dict(registry.engines(), summary=registry.summary(),
                                  kinds=['controller', 'adapter', 'mcp_host', 'dsh', 'test'],
                                  note='只在心跳有效期内接受新自动动作；旧代次令牌立即失效。'))

    @app.post('/api/admin/engines/register')
    def engines_register(request: Request, body: dict):
        local(request, True)
        return guard(lambda: registry.register(body))

    @app.post('/api/admin/engines/{engine_id}/heartbeat')
    def engines_heartbeat(request: Request, engine_id: str, body: dict):
        local(request, True)
        return guard(lambda: registry.heartbeat(engine_id, body))

    @app.post('/api/admin/engines/{engine_id}/retire')
    def engines_retire(request: Request, engine_id: str, body: dict):
        local(request, True)
        return guard(lambda: registry.retire(engine_id, operator=body.get('operator', '管理员'),
                                             reason=body.get('reason', '管理员注销引擎')))

    @app.get('/api/admin/dispatch')
    def dispatch_list(request: Request, state: str = None, engine_id: str = None,
                      account: str = None, conversation: str = None,
                      offset: int = 0, limit: int = 50):
        local(request)
        return guard(lambda: registry.permits(state=state, engine_id=engine_id, account=account,
                                              conversation=conversation, offset=offset, limit=limit))

    @app.get('/api/admin/dispatch/summary')
    def dispatch_summary(request: Request):
        local(request)
        return guard(lambda: registry.summary())

    @app.post('/api/admin/dispatch/reserve')
    def dispatch_reserve(request: Request, body: dict):
        local(request, True)
        return guard(lambda: registry.reserve(body))

    @app.post('/api/admin/dispatch/{permit_id}/permit')
    def dispatch_permit(request: Request, permit_id: str, body: dict):
        local(request, True)
        return guard(lambda: registry.permit(permit_id, body))

    @app.post('/api/admin/dispatch/{permit_id}/transmit')
    def dispatch_transmit(request: Request, permit_id: str, body: dict):
        local(request, True)
        return guard(lambda: registry.transmit(permit_id, body))

    @app.post('/api/admin/dispatch/{permit_id}/start')
    def dispatch_start(request: Request, permit_id: str, body: dict):
        # Internal admission consumption only: it proves the permit was entered,
        # not that a message left the gateway. Use /deliver for real sending.
        local(request, True)
        return guard(lambda: registry.start(permit_id, body))

    @app.post('/api/admin/dispatch/{permit_id}/deliver')
    def dispatch_deliver(request: Request, permit_id: str, body: dict):
        # Executable send protocol: admission consumption, transport handoff and
        # receipt happen in the gateway; stop shares its sequence lock.
        local(request, True)
        return guard(lambda: gateway.deliver(permit_id, body))

    @app.post('/api/admin/dispatch/{permit_id}/receipt')
    def dispatch_receipt(request: Request, permit_id: str, body: dict):
        local(request, True)
        return guard(lambda: registry.receipt(permit_id, body))

    @app.post('/api/admin/dispatch/{permit_id}/cancel')
    def dispatch_cancel(request: Request, permit_id: str, body: dict):
        local(request, True)
        return guard(lambda: registry.cancel(permit_id, operator=body.get('operator', '管理员'),
                                             reason=body.get('reason', '管理员取消派发')))

    @app.get('/api/admin/leases')
    def leases_list(request: Request):
        local(request)
        return guard(lambda: registry.leases())

    @app.post('/api/admin/leases/acquire')
    def leases_acquire(request: Request, body: dict):
        local(request, True)
        return guard(lambda: registry.acquire_lease(body))

    @app.post('/api/admin/leases/release')
    def leases_release(request: Request, body: dict):
        local(request, True)
        return guard(lambda: registry.release_lease(body))

    @app.post('/api/admin/leases/revoke')
    def leases_revoke(request: Request, body: dict):
        local(request, True)
        return guard(lambda: registry.revoke_lease(body, operator=body.get('operator', '管理员')))

    @app.get('/api/admin/components')
    def components_view(request: Request):
        local(request)
        def view():
            status = {}
            if managed is not None:
                try:
                    status = managed.status()
                except Exception:
                    status = dict(phase='error', code='status_unavailable',
                                  message='托管状态无法读取。')
            native = native_materials()
            unmanaged = unmanaged_items(registry=registry)
            owned = getattr(app.state, 'tulpa_controller', None)
            if owned is not None:
                unmanaged = [item for item in unmanaged if item['id'] != 'controller']
            if owned_shell():
                unmanaged = [item for item in unmanaged if item['id'] != 'native_shell']
                native.update(available=True, managed_exit=True,
                              note='当前后端由原生壳持有，支持统一退出握手；退出结果以实际回执和进程检查为准。')
            return dict(ownership=(managed.ownership() if managed is not None else
                                   dict(ownership='absent', owned=False, managed=False,
                                        reason='未安装 SnowLuma 托管。')),
                        managed=status, exit=coordinator.report(),
                        native_shell=native, controller=owned.status() if owned else None,
                        unmanaged=unmanaged,
                        note='托管归属只读核验；不按端口、PID 或进程名结束任何进程。')
        return guard(view)

    @app.get('/api/admin/components/ports')
    def components_ports(request: Request):
        local(request)
        return guard(lambda: coordinator.ports_now())

    @app.get('/api/admin/components/exit')
    def component_exit_report(request: Request):
        local(request)
        return guard(lambda: coordinator.report() or
                     dict(schema=1, state='idle', tracked=False, finished_at=0,
                          note='尚未执行组件退出；不能据此声称任何组件已停止。'))

    @app.post('/api/admin/components/exit/prepare')
    def component_exit_prepare(request: Request, body: dict):
        local(request, True)
        return guard(lambda: coordinator.prepare(reason=body.get('reason', '组件退出')))

    @app.post('/api/admin/components/exit')
    def component_exit_execute(request: Request, body: dict):
        local(request, True)
        return guard(lambda: coordinator.execute(
            body.get('token', ''), operator=body.get('operator', '管理员'),
            reason=body.get('reason', '组件退出'), wait_seconds=body.get('wait_seconds', 3)))

    return app
