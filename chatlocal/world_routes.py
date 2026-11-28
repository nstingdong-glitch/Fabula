"""Loopback-only routes for the authoritative 2D World simulation.

Every read is zero-token. ``local_only=false`` is the only path that may ask
the existing stage budget gate for one bounded inference; all refusals fall
back to the local line pool. Legacy world-stage routes (/facility and
/manor/backyard) have been retired.
"""
import json
import sqlite3
import time
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .config import ROOT
from .store import Store
from .world import DEFAULT_PERSONA, SimTicker, WorldError, get_world
from .world_autonomy import AutonomyError, WorldAutonomy
from .world_weather import WeatherError, WorldWeather

MAX_BODY_FIELDS = {'part', 'local_only', 'group_id', 'request_id'}
FEED_FIELDS = {'item_id', 'group_id', 'arrival', 'feed_source', 'food_label', 'actor_label', 'sender_id'}
ACTIVITY_FIELDS = {'anchor_id', 'pose', 'duration_sec', 'group_id', 'zone_id', 'arrival', 'detail'}
PORTAL_FIELDS = {'portal_id', 'from_zone', 'group_id', 'arrival'}
COMMAND_FIELDS = {'cmd_id', 'verb', 'target', 'source', 'sender_id', 'actor_label', 'group_id'}
NOTE_REPLY_FIELDS = {'reply_text', 'local_only', 'group_id', 'request_id'}
SNAPSHOT_IMAGE_FIELDS = {'image_b64', 'mime_type', 'zone_id', 'caption'}
VISITOR_FIELDS = {'member_id', 'display_name', 'zone_id', 'duration_sec'}
SFX_MANIFEST = {
    'pat': '/ui/world-sfx-pat.wav',
    'eat': '/ui/world-sfx-eat.wav',
    'note': '/ui/world-sfx-note.wav',
    'chime': '/ui/world-sfx-chime.wav',
    'door': '/ui/world-sfx-door.wav',
    'windchime': '/ui/world-sfx-windchime.wav',
    'meow': '/ui/world-sfx-meow.wav',
    'oven': '/ui/world-sfx-oven.wav',
    'water': '/ui/world-sfx-water.wav',
    'stairs': '/ui/world-sfx-stairs.wav',
    'music': '/ui/world-sfx-music.wav',
    'gacha': '/ui/world-sfx-gacha.wav',
    'switch': '/ui/world-sfx-switch.wav',
}


def install_world_routes(app: FastAPI, *, store=None, clock=time.time, start_ticker: bool = True):
    """Install once per app; a second call reuses the first world layer."""
    existing = getattr(app.state, 'tulpa_world', None)
    if existing is not None:
        return existing
    store = store or getattr(getattr(app.state, 'tulpa', None), 'store', None) or Store()
    world = get_world(store, clock=clock)
    autonomy = WorldAutonomy(store, world, clock=clock)
    weather = WorldWeather(store, clock=clock)
    ticker = SimTicker(world, autonomy=autonomy, interval_sec=60.0, clock=clock)
    app.state.tulpa_world = world
    app.state.tulpa_world_autonomy = autonomy
    app.state.tulpa_world_weather = weather
    app.state.tulpa_world_ticker = ticker
    app.state.tulpa_world_store = store

    if start_ticker:
        @app.on_event('startup')
        def _start_world_ticker():
            ticker.start()

        @app.on_event('shutdown')
        def _stop_world_ticker():
            ticker.stop()

    @app.middleware('http')
    async def world_no_store(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith('/api/admin/world/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    def local(request: Request, write=False):
        if not request.client or request.client.host not in ('127.0.0.1', '::1'):
            raise HTTPException(403)
        if urlparse(str(request.base_url)).hostname not in ('127.0.0.1', 'localhost', '::1'):
            raise HTTPException(403)
        if request.headers.get('origin') not in (None, str(request.base_url).rstrip('/')) \
                or request.headers.get('sec-fetch-site') == 'cross-site':
            raise HTTPException(403, '只允许本机同源管理操作。')
        if write:
            if request.headers.get('x-tulpa-ui') != '1' and request.headers.get('x-chatweave-ui') != '1':
                raise HTTPException(403, '请从 Fabula 管理界面操作。')
            if request.headers.get('content-type', '').split(';')[0] != 'application/json':
                raise HTTPException(403, '写操作需要 JSON 请求体。')
            token = request.headers.get('x-fabula-world-scope')
            if token is not None and request.url.path != '/api/admin/world/godot-save':
                values = scope()
                if token != world.godot_scope(values['account'], values['persona']):
                    raise HTTPException(409, '角色档案已切换，请重新载入小世界。')

    def guard(fn):
        try:
            return fn()
        except (WorldError, AutonomyError, WeatherError) as exc:
            return JSONResponse(status_code=exc.status,
                                content=dict(detail=str(exc), error_code=exc.code))
        except sqlite3.Error:
            return JSONResponse(status_code=503, content=dict(
                detail='小世界记录暂时无法读写，请稍后重试。', error_code='world_storage_unavailable'))
        except OSError:
            return JSONResponse(status_code=503, content=dict(
                detail='本地记录暂时无法访问，请稍后重试。', error_code='world_storage_unavailable'))

    def scope():
        controller = getattr(app.state, 'tulpa_controller', None)
        if controller is None:
            return dict(account='', persona=DEFAULT_PERSONA, name='星糖', groups=[],
                        shared=True, enabled=True, persona_text='')
        try:
            from .controller_managed import controller_context
            cfg, account = controller_context(controller)
        except (OSError, ValueError):
            return dict(account='', persona=DEFAULT_PERSONA, name='星糖', groups=[],
                        shared=True, enabled=True, persona_text='')
        holder = getattr(controller, 'controller', None) or controller
        persona = str(cfg.get('persona_id') or DEFAULT_PERSONA)
        persona_text = getattr(holder, 'persona_original', '') or getattr(holder, 'persona', '')
        try:
            from .life import persona_name
            name = persona_name(persona_text, fallback='星糖') if persona_text else '星糖'
        except (OSError, ValueError):
            name = '星糖'
        groups = [str(item) for item in (cfg.get('reply_groups') or cfg.get('groups') or [])]
        return dict(account=str(account or ''), persona=persona, name=name, groups=groups,
                    shared=cfg.get('style_mode', 'growth') == 'growth',
                    enabled=bool(cfg.get('daily_life_slices', True)),
                    persona_text=persona_text)

    def context(requested_group, values=None):
        values = values or scope()
        group = str(requested_group or '').strip()
        if not group:
            group = values['groups'][0] if values['groups'] else ''
        return values, group

    def paid_call(part, request_id, group_id, persona_id):
        try:
            from .desktop_routes import settings_revision
            from .p203_routes import _provider_config
            from .stage_interaction import StageInteraction
            stage = getattr(app.state, 'tulpa_p203_stage', None)
            if stage is None:
                stage = StageInteraction()
                app.state.tulpa_p203_stage = stage
            control = (getattr(app.state, 'tulpa_p203', None) or {}).get('control')
            revision = settings_revision(ROOT)
            payload = dict(request_id=str(request_id), part=part, local_only=False, confirm=True,
                           settings_revision=revision, group_id=str(group_id or ''),
                           persona_id=str(persona_id or ''))
            result = stage.begin(payload, _provider_config(ROOT), revision, control=control)
            deadline = time.monotonic() + 2.5
            while result.get('state') in ('starting', 'running') and time.monotonic() < deadline:
                time.sleep(.2)
                result = stage.status(str(request_id))
            return dict(line=str(result.get('line') or ''), billed=bool(result.get('billed')),
                        state=str(result.get('state') or 'local_fallback'))
        except Exception:
            return None

    def enrich_state(state, values, chosen):
        page = autonomy.notes(values['account'], values['persona'], limit=5)
        reason = autonomy.eligible_reason(values['account'], values['persona'], group=chosen)
        settings = autonomy.settings()
        today = autonomy.today_state(values['account'], values['persona'])
        state.update(
            godot_scope=world.godot_scope(values['account'], values['persona']),
            autonomy=dict(settings=settings, state=today,
                          eligible=not reason, reason=reason, **settings),
            weather=weather.snapshot(trigger_refresh=True),
            unread_notes_count=page['unread_count'],
            latest_notes=page['items'],
            sfx_manifest=dict(SFX_MANIFEST))
        return state

    def build_state(values, chosen):
        return enrich_state(world.state(
            values['account'], values['persona'], group=chosen,
            default_name=values['name'], persona_text=values['persona_text'],
            shared=values['shared'], use_slices=values['enabled']), values, chosen)

    @app.get('/api/admin/world/godot-runtime')
    def godot_runtime(request: Request):
        local(request)
        folder = ROOT / 'web' / 'world-godot'
        required = ('index.html', 'index.js', 'index.pck', 'index.wasm', 'index.worker.js')
        return dict(available=all((folder / name).is_file() for name in required),
                    entry_url='/world-godot/index.html')

    @app.get('/api/admin/world/godot-save')
    def godot_save_get(request: Request):
        local(request)
        values = scope()
        return guard(lambda: world.get_godot_save(values['account'], values['persona']))

    @app.put('/api/admin/world/godot-save')
    async def godot_save_put(request: Request):
        local(request, True)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 262144:
                return JSONResponse(dict(error_code='save_too_large', detail='存档请求超过 256 KB。'), status_code=413)
            raw.extend(chunk)
        try:
            body = json.loads(raw.decode('utf-8'))
        except (ValueError, RecursionError):
            raise HTTPException(400, '无效的 JSON 存档。') from None
        if not isinstance(body, dict) or set(body) != {'schema_version', 'base_revision', 'data'}:
            raise HTTPException(400, '存档字段不完整或无效。')
        values = scope()
        account, persona = values['account'], values['persona']

        def save():
            token = request.headers.get('x-fabula-world-scope')
            if token is not None and token != world.godot_scope(account, persona):
                return JSONResponse(dict(error_code='save_scope_changed', detail='角色档案已切换。'), status_code=409)
            supersede_raw = request.headers.get('x-fabula-supersede-revision')
            supersede_rev = None
            if supersede_raw is not None:
                try:
                    supersede_rev = int(supersede_raw)
                except ValueError:
                    supersede_rev = None
            try:
                return world.put_godot_save(account, persona, **body, supersede_revision=supersede_rev)
            except WorldError as exc:
                if exc.code != 'save_revision_conflict':
                    raise
                return JSONResponse(dict(error_code=exc.code, latest=world.get_godot_save(account, persona)),
                                    status_code=409)

        return await run_in_threadpool(guard, save)

    @app.get('/api/admin/world/state')
    def world_state(request: Request, group: str = ''):
        local(request)
        values, chosen = context(group)
        result = guard(lambda: build_state(values, chosen))
        if isinstance(result, dict):
            try:
                autonomy.maybe_start_background(
                    values['account'], values['persona'], group=chosen,
                    default_name=values['name'], persona_text=values['persona_text'],
                    shared=values['shared'])
            except Exception:
                pass
        return result

    @app.get('/api/admin/world/events')
    def world_events(request: Request, after: int = 0, limit: int = 50):
        local(request)
        values = scope()
        return guard(lambda: world.events_since(values['account'], values['persona'],
                                                after_id=after, limit=limit))

    @app.post('/api/admin/world/command')
    def world_command_post(request: Request, body: dict):
        local(request, True)
        if not isinstance(body, dict) or set(body) - COMMAND_FIELDS:
            raise HTTPException(400, '命令参数无效。')
        verb = body.get('verb')
        if not isinstance(verb, str) or not verb:
            raise HTTPException(400, '需要 verb。')
        target = body.get('target')
        if target is not None and not isinstance(target, dict):
            raise HTTPException(400, 'target 需要是对象。')
        values, chosen = context(body.get('group_id'))
        src = str(body.get('source') or 'guide')

        def run_cmd():
            res = world.submit_command(
                values['account'], values['persona'], verb=verb, target=target or {},
                source=src, sender_id=str(body.get('sender_id') or ''),
                actor_label=str(body.get('actor_label') or '主人'),
                is_owner=(src in ('guide', 'observe', 'web')),
                cmd_id=str(body.get('cmd_id') or ''), group=chosen,
            )
            res['state'] = enrich_state(res['state'], values, chosen)
            return res

        return guard(run_cmd)

    @app.delete('/api/admin/world/command/{cmd_id}')
    def world_command_cancel(cmd_id: str, request: Request):
        local(request, False)
        if request.headers.get('x-tulpa-ui') != '1' and request.headers.get('x-chatweave-ui') != '1':
            raise HTTPException(403, '请从 Fabula 管理界面操作。')
        values = scope()
        return guard(lambda: world.cancel_command(values['account'], values['persona'], cmd_id))

    @app.get('/api/admin/world/timeline')
    def world_timeline(request: Request, limit: int = 60):
        local(request)
        values = scope()
        return guard(lambda: world.timeline(values['account'], values['persona'], limit=limit))

    @app.get('/api/admin/world/status')
    def world_status_topic(request: Request, topic: str = 'bag'):
        local(request)
        values = scope()
        return guard(lambda: world.status_topic(values['account'], values['persona'], topic))

    @app.post('/api/admin/world/snapshot-image')
    def world_snapshot_post(request: Request, body: dict):
        local(request, True)
        if not isinstance(body, dict) or set(body) - SNAPSHOT_IMAGE_FIELDS:
            raise HTTPException(400, '截图参数无效。')
        values = scope()
        return guard(lambda: world.save_snapshot_image(
            values['account'], values['persona'],
            image_b64=str(body.get('image_b64') or ''),
            mime_type=str(body.get('mime_type') or 'image/png'),
            zone_id=str(body.get('zone_id') or 'house_1f'),
            caption=str(body.get('caption') or ''),
        ))

    @app.get('/api/admin/world/snapshot-image')
    def world_snapshot_get(request: Request):
        local(request)
        values = scope()
        snap = world.get_snapshot_image(values['account'], values['persona'])
        if snap is None:
            return {'available': False}
        return {'available': True, **snap}

    @app.post('/api/admin/world/visitor')
    def world_visitor_post(request: Request, body: dict):
        local(request, True)
        if not isinstance(body, dict) or set(body) - VISITOR_FIELDS:
            raise HTTPException(400, '访客参数无效。')
        values = scope()
        return guard(lambda: world.spawn_visitor(
            values['account'], values['persona'],
            member_id=str(body.get('member_id') or ''),
            display_name=str(body.get('display_name') or '群友'),
            zone_id=str(body.get('zone_id') or 'front_yard'),
            duration_sec=float(body.get('duration_sec') or 1800.0),
        ))

    @app.post('/api/admin/world/season')
    def world_season(request: Request, body: dict):
        local(request, True)
        if not isinstance(body, dict) or set(body) - {'mode'}:
            raise HTTPException(400, '季节参数无效。')
        mode = body.get('mode')
        if not isinstance(mode, str):
            raise HTTPException(400, '需要 mode。')
        values, chosen = context('')
        return guard(lambda: enrich_state(world.set_season(
            values['account'], values['persona'], mode, group=chosen,
            default_name=values['name'], persona_text=values['persona_text'],
            shared=values['shared'], use_slices=values['enabled']), values, chosen))

    @app.get('/api/admin/world/weather')
    def world_weather_get(request: Request):
        local(request)
        return guard(lambda: weather.snapshot(trigger_refresh=True))

    @app.post('/api/admin/world/weather')
    def world_weather_post(request: Request, body: dict):
        local(request, True)
        return guard(lambda: weather.save_settings(body))

    @app.get('/api/admin/world/notes')
    def world_notes(request: Request, limit: int = 20, before_id: int = 0):
        local(request)
        values = scope()
        return guard(lambda: autonomy.notes(values['account'], values['persona'],
                                            limit=limit, before_id=before_id))

    @app.post('/api/admin/world/notes/{note_id}/read')
    def world_note_read(note_id: int, request: Request, body: dict | None = None):
        local(request, True)
        values = scope()
        return guard(lambda: autonomy.mark_read(note_id, values['account'], values['persona']))

    @app.post('/api/admin/world/notes/{note_id}/reply')
    def world_note_reply(note_id: int, request: Request, body: dict):
        local(request, True)
        if not isinstance(body, dict) or set(body) - NOTE_REPLY_FIELDS:
            raise HTTPException(400, '纸条回复参数无效。')
        reply_text = body.get('reply_text')
        if not isinstance(reply_text, str):
            raise HTTPException(400, '需要 reply_text。')
        local_only = body.get('local_only', True)
        if type(local_only) is not bool:
            raise HTTPException(400, 'local_only 需要为布尔值。')
        values, chosen = context(body.get('group_id'))
        return guard(lambda: autonomy.reply_note(
            note_id, reply_text, values['account'], values['persona'], group=chosen,
            local_only=local_only, request_id=str(body.get('request_id') or ''),
            persona_text=values['persona_text']))

    @app.post('/api/admin/world/autonomy/settings')
    def world_autonomy_settings(request: Request, body: dict):
        local(request, True)
        return guard(lambda: dict(ok=True, settings=autonomy.save_settings(body)))

    @app.post('/api/admin/world/autonomy/tick')
    def world_autonomy_tick(request: Request, body: dict | None = None):
        local(request, True)
        payload = body if isinstance(body, dict) else {}
        if set(payload) - {'force'}:
            raise HTTPException(400, '自主思考参数无效。')
        force = payload.get('force', True)
        if type(force) is not bool:
            raise HTTPException(400, 'force 需要为布尔值。')
        values, chosen = context('')
        return guard(lambda: autonomy.tick(
            values['account'], values['persona'], group=chosen, force=force,
            default_name=values['name'], persona_text=values['persona_text'],
            shared=values['shared']))

    @app.post('/api/admin/world/interact')
    def world_interact(request: Request, body: dict):
        local(request, True)
        if not isinstance(body, dict) or set(body) - MAX_BODY_FIELDS:
            raise HTTPException(400, '互动参数无效。')
        part = str(body.get('part') or '')
        local_only = body.get('local_only', True)
        if type(local_only) is not bool:
            raise HTTPException(400, 'local_only 需要为布尔值。')
        request_id = str(body.get('request_id') or '')
        values, chosen = context(body.get('group_id'))
        return guard(lambda: world.interact(
            values['account'], values['persona'], part, local_only=local_only, group=chosen,
            request_id=request_id, paid_call=paid_call, default_name=values['name'],
            persona_text=values['persona_text'], shared=values['shared'],
            use_slices=values['enabled']))

    @app.post('/api/admin/world/feed')
    def world_feed(request: Request, body: dict):
        local(request, True)
        if not isinstance(body, dict) or set(body) - FEED_FIELDS:
            raise HTTPException(400, '投喂参数无效。')
        item_id = body.get('item_id')
        if not isinstance(item_id, str):
            raise HTTPException(400, '需要 item_id。')
        values, chosen = context(body.get('group_id'))
        return guard(lambda: world.feed(
            values['account'], values['persona'], item_id, group=chosen,
            default_name=values['name'], persona_text=values['persona_text'],
            shared=values['shared'], use_slices=values['enabled'],
            arrival=body.get('arrival'),
            feed_source=str(body.get('feed_source') or ''),
            food_label=str(body.get('food_label') or ''),
            actor_label=str(body.get('actor_label') or ''),
            sender_id=str(body.get('sender_id') or '')))

    @app.post('/api/admin/world/activity')
    def world_activity(request: Request, body: dict):
        local(request, True)
        if not isinstance(body, dict) or set(body) - ACTIVITY_FIELDS:
            raise HTTPException(400, '活动参数无效。')
        values, chosen = context(body.get('group_id'))
        return guard(lambda: world.activity(
            values['account'], values['persona'], str(body.get('anchor_id') or ''),
            str(body.get('pose') or ''), body.get('duration_sec'), group=chosen,
            default_name=values['name'], persona_text=values['persona_text'],
            shared=values['shared'], use_slices=values['enabled'],
            zone_id=str(body.get('zone_id') or ''), arrival=body.get('arrival'),
            detail=str(body.get('detail') or '')))

    @app.post('/api/admin/world/portal')
    def world_portal(request: Request, body: dict):
        local(request, True)
        if not isinstance(body, dict) or set(body) - PORTAL_FIELDS:
            raise HTTPException(400, '传送参数无效。')
        values, chosen = context(body.get('group_id'))
        return guard(lambda: world.portal(
            values['account'], values['persona'], str(body.get('portal_id') or ''),
            from_zone=str(body.get('from_zone') or ''), group=chosen,
            default_name=values['name'], persona_text=values['persona_text'],
            shared=values['shared'], use_slices=values['enabled'], arrival=body.get('arrival')))

    return world
