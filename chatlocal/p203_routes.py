"""P2-03 local HTTP surface: persona, per-contact mood, approvals, drivers, stage.

Every route is loopback-only and same-origin. Write routes also require the
``X-ChatWeave-UI: 1`` header and a JSON body. Responses never echo keys,
authorization credentials or raw remote text, and every response is marked
``Cache-Control: no-store``.
"""
import hashlib
import os
import re
import sqlite3
import time
from urllib.parse import urlparse

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from .config import ROOT
from .closure import confirmed_segments
from .desktop_routes import settings_revision
from .driver_ownership import DriverError, DriverOwners
from .emotion_events import EventLog
from .interpersonal import InterpersonalError, InterpersonalState
from .personality import PersonalityAdmin, PersonalityError, admin as personality_admin, preview
from .personality_evolution import PersonalityEvolution
from .social_auth import SocialAuth, SocialError, SendGuard
from .stage_interaction import StageError, StageInteraction

NO_STORE = {'Cache-Control': 'no-store'}
ERRORS = (PersonalityError, InterpersonalError, SocialError, DriverError, StageError)


def _provider_config(root):
    """Only the three provider fields a stage call needs; never returned."""
    from dotenv import dotenv_values
    values = dotenv_values(root / '.env')

    def value(key):
        return (os.environ.get(key) or values.get(key) or '').strip()

    return dict(API_BASE=value('API_BASE'), API_KEY=value('API_KEY'), MODEL=value('MODEL'))


def _admin_path(access):
    return access.path.parent / 'admin.sqlite3'


def install_p203_routes(app, access=None, root=ROOT):
    """Install once per app; safe to call again (no duplicate routes)."""
    if getattr(app.state, 'tulpa_p203', False):
        return app.state.tulpa_p203
    if access is None:
        from .gateway_runtime import get as gateway_get
        runtime = gateway_get()
        access = runtime.access if runtime is not None else None
    if access is None:
        from .mcp_access import MCPAccess
        from .store import Store
        access = MCPAccess(Store())
    from .master_control import MasterControl
    from .runtime_control import control_for
    control = control_for(access)
    admin = personality_admin(_admin_path(access))
    interpersonal = InterpersonalState(access, clock=time.time)
    social = SocialAuth(access, master=MasterControl(access, control=control), clock=time.time)
    owners = DriverOwners(access, clock=time.time)
    stage = getattr(app.state, 'tulpa_p203_stage', None) or StageInteraction()
    app.state.tulpa_p203_stage = stage
    event_log = EventLog(access, clock=time.time)
    store = getattr(access, 'store', None)
    if store is None:
        from .store import Store
        store = Store()
    def growth_identity(bot,persona):
        controller=getattr(app.state,'tulpa_controller',None)
        if controller is not None:
            try:
                if controller.configuration().get('style_mode','growth')=='growth':return '__fabula_growth__'
            except (ValueError,OSError):pass
        return persona or 'custom'
    evolution = PersonalityEvolution(store, admin, clock=time.time,persistent=True,identity=growth_identity)
    # Automatic personality drift is retired; explicit growth memories remain.
    from .personal_growth import PersonalGrowth, GrowthWorker
    from .controller_managed import controller_context
    def growth_scopes():
        try:
            cfg,account=controller_context(getattr(app.state,'tulpa_controller',None))
            if (not account or not cfg.get('enabled') or cfg.get('mode')!='live'
                    or not cfg.get('cloud_approved') or cfg.get('stopped')
                    or cfg.get('style_mode','growth')!='growth'):
                return []
            return [(account,str(g)) for g in cfg.get('reply_groups',[])]
        except (OSError,ValueError):return []
    def growth_availability(bot,group):
        try:
            cfg,account=controller_context(getattr(app.state,'tulpa_controller',None))
        except (OSError,ValueError):return dict(allowed=False,code='status_unavailable')
        if not account or str(bot)!=str(account) or str(group) not in [str(g) for g in cfg.get('reply_groups',[])]:
            return dict(allowed=False,code='scope_unavailable')
        if not cfg.get('enabled'):return dict(allowed=False,code='controller_disabled')
        if cfg.get('mode')!='live':return dict(allowed=False,code='observe_only')
        if not cfg.get('cloud_approved'):return dict(allowed=False,code='cloud_not_approved')
        if cfg.get('stopped'):return dict(allowed=False,code='controller_stopped')
        if cfg.get('style_mode','growth')!='growth':return dict(allowed=False,code='guided_mode')
        memory=getattr(app.state,'tulpa',None)
        if memory is not None and not memory.control()['enabled']:return dict(allowed=False,code='memory_disabled')
        try:
            control.check(category='memory_write',conversation_id=str(bot)+':group:'+str(group))
        except ValueError as exc:return dict(allowed=False,code=getattr(exc,'code','scope_unavailable'))
        return dict(allowed=True,code='ready')
    def growth_allowed(bot,group):
        return growth_availability(bot,group)['allowed']
    def growth_persona(bot,group):
        """The actual card loaded in the running controller, never a preset."""
        controller=getattr(app.state,'tulpa_controller',None)
        active=getattr(controller,'controller',None)
        content=str(getattr(active,'persona','') or '')
        if not content.strip():return None
        persona_id=str(getattr(active,'personality_id','') or '')
        version=0
        if persona_id:
            try:
                db=sqlite3.connect(_admin_path(access).as_uri()+'?mode=ro',uri=True,timeout=3)
                try:
                    row=db.execute('SELECT max(version) FROM persona_versions WHERE persona_id=?',
                                   (persona_id,)).fetchone()
                    version=int(row[0] or 0) if row else 0
                finally:
                    db.close()
            except (sqlite3.Error,OSError,ValueError):
                version=0
        return dict(persona_id=persona_id,version=version,name='',content=content,
                    digest=hashlib.sha256(content.encode('utf-8')).hexdigest())
    growth=PersonalGrowth(store,allowed=growth_allowed,availability=growth_availability,
                          persona=growth_persona)
    def reflected(bot,group,ids):
        # Growth insights are explicit, revisable memories; automatic personality
        # drift is retired, so reflection no longer writes evolution offsets.
        return
    growth.on_reflection=reflected
    growth_worker=GrowthWorker(growth,growth_scopes)
    app.state.tulpa_growth=growth
    app.state.tulpa_growth_worker=growth_worker

    @app.on_event('startup')
    def start_growth():growth_worker.start()

    @app.on_event('shutdown')
    def stop_growth():growth_worker.stop()
    service = getattr(app.state, 'tulpa_mcp', None)
    if service is not None and hasattr(service, 'tools'):
        event_log.emotion = service.tools.chat.emotion

    def local(request, write=False):
        if request.client and request.client.host not in ('127.0.0.1', '::1', 'testclient'):
            raise HTTPException(403)
        if urlparse(str(request.base_url)).hostname not in ('127.0.0.1', 'localhost', '::1', 'testserver'):
            raise HTTPException(403)
        origin = request.headers.get('origin')
        if (origin and origin != str(request.base_url).rstrip('/')
                or request.headers.get('sec-fetch-site') == 'cross-site'):
            raise HTTPException(403, '只允许本机同源操作。')
        if write and request.headers.get('x-chatweave-ui') != '1':
            raise HTTPException(403, '请通过 Tulpa 界面保存。')
        if (write and request.method != 'DELETE'
                and request.headers.get('content-type', '').split(';')[0] != 'application/json'):
            raise HTTPException(403, '请通过 Tulpa 界面保存。')

    async def on_error(request, exc):
        payload = dict(detail=str(exc), error_code=getattr(exc, 'code', 'invalid_request'))
        payload.update(getattr(exc, 'extra', None) or {})
        return JSONResponse(payload, status_code=getattr(exc, 'status', 400), headers=NO_STORE)

    for error in ERRORS:
        app.add_exception_handler(error, on_error)

    def reply(value, status=200):
        return JSONResponse(value, status_code=status, headers=NO_STORE)

    def identity():
        persona_id = admin.default_persona_id() or ''
        return persona_id, admin.effective(persona_id=persona_id or None)

    def runtime_scope():
        controller = getattr(app.state, 'tulpa_controller', None)
        if controller is None:
            return '', (admin.default_persona_id() or ''), []
        try:
            cfg,account = controller_context(controller)
        except (OSError, ValueError):
            return '', (admin.default_persona_id() or ''), []
        persona = str(cfg.get('persona_id') or admin.default_persona_id() or '')
        groups = [str(x) for x in (cfg.get('reply_groups') or cfg.get('groups') or [])]
        return account, persona, groups

    @app.get('/api/evolution')
    def evolution_view(request: Request, group: str = '', contact: str = '', days: int = 7):
        local(request)
        account, persona, groups = runtime_scope()
        if not groups:
            return reply(dict(groups=[], group='', persona_id=persona, days=days, empty=True,
                              note='还没有允许回复的群；先在“管理账号与获准群”设置群范围。'))
        target = group or groups[0]
        if target not in groups:
            raise HTTPException(400, '只能查看当前允许回复的群。')
        days = max(1, min(30, int(days)))
        try:
            value = evolution.summary(account, persona, target)
            value['growth']=growth.view(account,target)
            value['events'] = event_log.events(account, persona, target, contact,
                                               days=days, limit=30)
            value['repairs'] = event_log.repairs(account, persona, target, limit=10)
            if contact:
                value['repairs'] = [x for x in value['repairs'] if x.get('contact_id') == contact]
        except (sqlite3.Error, OSError):
            raise HTTPException(503, '本地变化记录暂时无法读取，请稍后重试。') from None
        value.update(groups=groups, group=target, contact=contact, days=days, empty=False,
                     note=value.get('note', '') + ' 只读展示，不改变人格、情绪或关系。')
        return reply(value)

    @app.get('/api/evolution/review-context')
    def growth_review_context(request: Request, record_id: str):
        local(request)
        if not re.fullmatch(r'[a-f0-9]{64}', record_id):
            raise HTTPException(400, '消息记录编号无效。')
        account, _, groups = runtime_scope()
        closure = getattr(app.state, 'tulpa_closure', None)
        if not closure or not account or not groups:
            return reply(dict(available=False, reason='当前账号没有可评价的群回复。'))
        try:
            rows = closure.records(record_id=record_id, account=account, limit=1)
            if not rows:
                return reply(dict(available=False, reason='当前账号的消息记录不可用。'))
            row = rows[0]
            source, _, group = row['source'].partition(':')
            if source != 'group' or group not in groups:
                return reply(dict(available=False, reason='只有当前获准群的回复可以评价。'))
            state = row.get('linked_state', row['state'])
            if state == 'unavailable':
                return reply(dict(available=False, reason='合并到的原回复已不可用。'))
            if state not in ('sent', 'partial'):
                return reply(dict(available=False, reason='等回复取得发送确认后再评价。'))
            parts = row.get('linked_segments', row['data'].get('segments'))
            ids = [part['message_id'] for part in confirmed_segments(parts)
                   if isinstance(part.get('text'), str) and part['text'].strip()]
            if not ids:
                return reply(dict(available=False, reason='这条记录没有可评价的文字回复。'))
            result = growth.review_for_reply_ids(account, group, ids)
            if result is None:
                return reply(dict(available=False, reason='没有有效的成长记录。旧记录、撤回的回复和本地提示可能没有评价入口。'))
            return reply(dict(available=True, group=group, **result))
        except (OSError, sqlite3.Error):
            raise HTTPException(503, '这条回复的评价暂时无法读取，请稍后重试。') from None

    @app.post('/api/evolution/reviews')
    def growth_review(request: Request, body: dict):
        local(request, True)
        account, persona, groups = runtime_scope()
        allowed={'group','rating','comment','preferred_reply','exchange_id','insight_id','review_id','revision','active',
                 'submission_id'}
        if not isinstance(body,dict) or set(body)-allowed:
            raise HTTPException(400,'评价参数无效。')
        target=str(body.get('group') or '')
        if not account or target not in groups:
            raise HTTPException(400,'只能评价当前账号获准群中的回复。')
        try:
            return reply(growth.review(account,target,**{k:v for k,v in body.items() if k!='group'}))
        except (ValueError,TypeError) as exc:
            raise HTTPException(400,str(exc)) from None
        except (OSError,sqlite3.Error):
            raise HTTPException(503,'评价暂时没有保存，请稍后重试。') from None

    # ---- personality ----------------------------------------------------
    @app.get('/api/personality/{persona_id}')
    def personality_get(persona_id: str, request: Request):
        local(request)
        return reply(admin.get(persona_id))

    @app.put('/api/personality/{persona_id}')
    def personality_save(persona_id: str, request: Request, body: dict):
        local(request, True)
        return reply(admin.save(persona_id, body))

    @app.post('/api/personality/default')
    def personality_default(request: Request, body: dict):
        local(request, True)
        if not isinstance(body, dict) or set(body) != {'persona_id'}:
            raise PersonalityError('设置默认人格需要 persona_id。')
        return reply(admin.set_default(body.get('persona_id')))

    @app.delete('/api/personality/default')
    def personality_default_clear(request: Request):
        local(request, True)
        return reply(admin.clear_default())

    @app.post('/api/personality/{persona_id}/preview')
    def personality_preview(persona_id: str, request: Request, body: dict):
        local(request, True)
        if not isinstance(body, dict) or set(body) - {'dimensions', 'scene', 'seed'}:
            raise PersonalityError('预览参数无效。')
        dimensions = body.get('dimensions')
        if dimensions is None:
            dimensions = admin.get(persona_id)['dimensions']
        return reply(preview(dimensions, scene=body.get('scene', 'group_question'),
                             seed=body.get('seed', 'fixed')))

    @app.put('/api/personality/sessions/{session_id}')
    def personality_bind(session_id: str, request: Request, body: dict):
        local(request, True)
        return reply(admin.bind(session_id, body))

    @app.get('/api/personality/effective/{session_id}')
    def personality_effective(session_id: str, request: Request):
        local(request)
        return reply(admin.snapshot_for(session_id=session_id))

    # ---- per-contact mood ------------------------------------------------
    @app.get('/api/interpersonal/{contact_id}')
    def interpersonal_get(contact_id: str, request: Request, bot_id: str = '', persona_id: str = ''):
        local(request)
        return reply(interpersonal.status(contact_id, bot_id=bot_id, persona_id=persona_id))

    @app.put('/api/interpersonal/{contact_id}/override')
    def interpersonal_override(contact_id: str, request: Request, body: dict,
                               bot_id: str = '', persona_id: str = ''):
        local(request, True)
        return reply(interpersonal.override(contact_id, body, bot_id=bot_id, persona_id=persona_id))

    @app.post('/api/interpersonal/{contact_id}/release')
    def interpersonal_release(contact_id: str, request: Request, body: dict,
                              bot_id: str = '', persona_id: str = ''):
        local(request, True)
        if not isinstance(body, dict):
            raise InterpersonalError('请求体必须是 JSON 对象。')
        return reply(interpersonal.release(contact_id, bot_id=bot_id, persona_id=persona_id))

    @app.put('/api/interpersonal/{contact_id}/settings')
    def interpersonal_settings(contact_id: str, request: Request, body: dict,
                               bot_id: str = '', persona_id: str = ''):
        local(request, True)
        if (not isinstance(body, dict) or not body
                or set(body) - {'updates_enabled', 'locked'}):
            raise InterpersonalError('设置只能包含 updates_enabled 或 locked。')
        if 'updates_enabled' in body and type(body['updates_enabled']) is not bool:
            raise InterpersonalError('updates_enabled 必须是布尔值。')
        if 'locked' in body and type(body['locked']) is not bool:
            raise InterpersonalError('locked 必须是布尔值。')
        result = None
        if 'updates_enabled' in body:
            result = interpersonal.disable_updates(contact_id, bot_id=bot_id, persona_id=persona_id,
                                                   enabled=body['updates_enabled'])
        if 'locked' in body:
            result = interpersonal.lock(contact_id, bot_id=bot_id, persona_id=persona_id,
                                        locked=body['locked'])
        return reply(result)

    # ---- social authorization / approvals -------------------------------
    @app.get('/api/social/approvals')
    def social_approvals(request: Request, status: str = 'pending'):
        local(request)
        return reply(social.approvals(status))

    @app.post('/api/social/approvals/{approval_id}')
    def social_decide(approval_id: str, request: Request, body: dict):
        local(request, True)
        return reply(social.decide(approval_id, body))

    @app.get('/api/social/authorizations')
    def social_authorizations(request: Request):
        local(request)
        return reply(social.authorizations())

    @app.post('/api/social/authorizations')
    def social_grant(request: Request, body: dict):
        local(request, True)
        return reply(social.grant(body))

    @app.post('/api/social/authorizations/{authorization_id}/revoke')
    def social_revoke(authorization_id: str, request: Request, body: dict):
        local(request, True)
        return reply(social.revoke(authorization_id, body))

    @app.post('/api/social/inbound')
    def social_inbound(request: Request, body: dict):
        local(request, True)
        return reply(social.record_inbound(body))

    @app.get('/api/social/notifications')
    def social_notifications(request: Request, due: int = 0):
        local(request)
        return reply(social.notifications(due=bool(due)))

    @app.post('/api/social/notifications/{notification_id}/attempt')
    def social_attempt(notification_id: str, request: Request, body: dict):
        local(request, True)
        raise HTTPException(403, '通知状态只由本机传输回执更新，请刷新查看。')

    # ---- driver ownership ----------------------------------------------
    @app.get('/api/drivers/groups')
    def drivers_groups(request: Request, group_id: str = ''):
        local(request)
        if group_id:
            return reply(dict(group=owners.owner(group_id)))
        return reply(owners.groups())

    @app.post('/api/drivers/groups/{group_id}/claim')
    def drivers_claim(group_id: str, request: Request, body: dict):
        local(request, True)
        from .product_profile import installed
        if installed() and body.get('driver') not in ('controller','none'):
            raise HTTPException(410,'产品暂不启用DSH或通用驱动切换。')
        return reply(owners.claim(group_id, body, control=control))

    @app.post('/api/drivers/actions')
    def drivers_action(request: Request, body: dict):
        local(request, True)
        if not isinstance(body, dict):
            raise DriverError('请求体必须是 JSON 对象。')
        payload = dict(body)
        payload['control'] = control
        return reply(owners.begin_action(payload))

    @app.post('/api/drivers/actions/{action_id}/complete')
    def drivers_complete(action_id: str, request: Request, body: dict):
        local(request, True)
        return reply(owners.complete_action(action_id, body))

    # ---- stage click ----------------------------------------------------
    @app.post('/api/stage/interaction')
    def stage_begin(request: Request, body: dict):
        local(request, True)
        if not isinstance(body, dict):
            raise StageError('invalid_request', '请求体必须是 JSON 对象。')
        payload = dict(body)
        persona_id = str(payload.get('persona_id') or '')
        if not persona_id:
            persona_id, effective = identity()
            payload['persona_id'] = persona_id
        else:
            effective = admin.effective(persona_id=persona_id)
        snapshot = None
        try:
            from .emotion import EmotionDice
            snapshot = EmotionDice(access).status('', persona_id, str(payload.get('group_id') or ''))
        except Exception:
            snapshot = None
        result = stage.begin(payload, _provider_config(root), settings_revision(root), control=control,
                             persona_version=int(effective.get('version') or 0),
                             emotion_snapshot=snapshot)
        return reply(result)

    @app.get('/api/stage/interaction/{request_id}')
    def stage_status(request_id: str, request: Request):
        local(request)
        return reply(stage.status(request_id))

    @app.post('/api/stage/interaction/{request_id}/cancel')
    def stage_cancel(request_id: str, request: Request, body: dict):
        local(request, True)
        return reply(stage.cancel(request_id))

    app.state.tulpa_p203 = dict(access=access, admin=admin, interpersonal=interpersonal,
                                social=social, owners=owners, stage=stage, control=control,
                                events=event_log, evolution=evolution, growth=growth,
                                send_guard=SendGuard(social, control, owners))
    service = getattr(app.state, 'tulpa_mcp', None)
    if service is not None:
        service.tools.chat.social = social
    return app.state.tulpa_p203
