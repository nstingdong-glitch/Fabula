import atexit
import email.utils
import hashlib
import re
from pathlib import Path

from chatlocal.config import DATA, ROOT
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
import uvicorn

GODOT_TYPES = {
    '.html': 'text/html', '.js': 'application/javascript; charset=utf-8',
    '.wasm': 'application/wasm', '.pck': 'application/octet-stream',
    '.png': 'image/png', '.svg': 'image/svg+xml', '.ico': 'image/x-icon',
    '.json': 'application/json', '.wav': 'audio/wav', '.ogg': 'audio/ogg', '.mp3': 'audio/mpeg',
}
GODOT_CSP = ("default-src 'self' blob: data:; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval' blob:; "
             "style-src 'self' 'unsafe-inline'; connect-src 'self' blob: data:; img-src 'self' blob: data:; "
             "worker-src 'self' blob:; object-src 'none'; frame-ancestors 'self'; base-uri 'self'")
INDEX_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
             "img-src 'self' data:; connect-src 'self'; frame-src 'self'; "
             "object-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
API_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
_GODOT_ETAG_CACHE: dict[str, tuple[int, int, str]] = {}


def _godot_etag(path: Path, st) -> str:
    key = str(path)
    cached = _GODOT_ETAG_CACHE.get(key)
    if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1048576), b''):
            digest.update(chunk)
    etag = f'"{digest.hexdigest()[:24]}"'
    _GODOT_ETAG_CACHE[key] = (st.st_mtime_ns, st.st_size, etag)
    return etag


def _if_none_match_hit(header_value: str, etag: str) -> bool:
    if not header_value:
        return False
    target = etag.strip()
    if target.startswith('W/'):
        target = target[2:].strip()
    for part in header_value.split(','):
        token = part.strip()
        if token == '*':
            return True
        if token.startswith('W/'):
            token = token[2:].strip()
        if token == target:
            return True
    return False


def _if_modified_since_hit(header_value: str, mtime: float) -> bool:
    if not header_value:
        return False
    try:
        since = email.utils.parsedate_to_datetime(header_value)
    except (TypeError, ValueError, IndexError):
        return False
    if since is None:
        return False
    return int(mtime) <= int(since.timestamp())


def create_app():
    # The same fence the offline migrator checks: one live consumer per
    # installation. A crash releases the OS lock; the next start recovers the
    # stale running marker without resending or rewriting any ledger.
    from chatlocal import consumer_lease
    owner=consumer_lease.ApplicationLease(ROOT)
    try:
        app=_create_app(owner.lease)
        _bind_consumer_lifespan(app,owner)
        atexit.register(owner.release)
        return app
    except BaseException:
        owner.release()
        raise


def _unify_lifespan_events(app):
    """Drain any legacy @app.on_event handlers into the unified lifespan context."""
    import inspect
    from contextlib import asynccontextmanager
    startup_handlers = list(app.router.on_startup)
    shutdown_handlers = list(app.router.on_shutdown)
    if not startup_handlers and not shutdown_handlers:
        return
    app.router.on_startup.clear()
    app.router.on_shutdown.clear()
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def unified_lifespan(application):
        for handler in startup_handlers:
            if inspect.iscoroutinefunction(handler):
                await handler()
            else:
                result = handler()
                if inspect.isawaitable(result):
                    await result
        try:
            async with previous(application) as state:
                yield state
        finally:
            first_error = None
            for handler in reversed(shutdown_handlers):
                try:
                    if inspect.iscoroutinefunction(handler):
                        await handler()
                    else:
                        result = handler()
                        if inspect.isawaitable(result):
                            await result
                except BaseException as exc:
                    if first_error is None:
                        first_error = exc
            if first_error is not None:
                raise first_error

    app.router.lifespan_context = unified_lifespan


def _bind_consumer_lifespan(app,owner):
    from contextlib import asynccontextmanager
    previous=app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        application.state.tulpa_consumer_lease=owner.start()
        try:
            async with previous(application) as state:
                yield state
        finally:
            # Release after all registered services have stopped, including
            # partial-startup failure. No other live factory loses its fence.
            owner.release()
    app.router.lifespan_context=lifespan
    app.state.tulpa_consumer_owner=owner


def _create_app(lease):
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    from chatlocal.product_policy import retired_route
    from fastapi.responses import JSONResponse
    @app.middleware('http')
    async def retired_product_surface(request,call_next):
        if retired_route(request.url.path):
            return JSONResponse(dict(detail='该旧入口已停用；请从正式导航使用群聊、记忆和本地表情。',code='capability_retired'),status_code=410)
        if request.method in ('POST','PUT','PATCH','DELETE'):
            from chatlocal.storage_location import is_data_frozen
            allowed = ('/api/desktop/quit','/api/desktop/exit-request','/api/desktop/storage/open','/api/desktop/storage/repair')
            if request.url.path not in allowed and is_data_frozen(DATA):
                return JSONResponse(dict(detail='数据目录正在迁移或已完成迁移待重启，已暂停写入旧目录以避免丢失数据；请完全退出并重新打开 Fabula。',code='migration_frozen'),status_code=409)
        return await call_next(request)
    app.state.tulpa_consumer_lease=lease
    from chatlocal.mcp_access import MCPAccess
    from chatlocal.store import Store
    from chatlocal.gateway_runtime import install as install_gateway, gateway_sender_for
    access=MCPAccess(Store())
    # Exactly one registry/gateway per process and database file. Every business
    # send below reuses it; no route creates a second sequence lock.
    install_gateway(access)
    from chatlocal.chat_view import install_chat_routes
    install_chat_routes(app)
    from chatlocal.group_admin_routes import install_group_admin_routes
    install_group_admin_routes(app, action_sender=lambda: gateway_sender_for('qq'))
    from chatlocal.tulpa_routes import install_tulpa_routes
    install_tulpa_routes(app)
    from chatlocal.artifact_routes import install_artifact_routes
    install_artifact_routes(app)
    from chatlocal.desktop_routes import install_desktop_routes
    install_desktop_routes(app)
    from chatlocal.mcp_routes import install_mcp_routes
    install_mcp_routes(app,access=access,sender_factory=lambda platform='qq': gateway_sender_for(platform))
    from chatlocal.admin_routes import install_admin_routes
    install_admin_routes(app)
    from chatlocal.search_routes import install_search_routes
    install_search_routes(app, access=access)
    from chatlocal.product_routes import install_product_routes
    install_product_routes(app)
    from chatlocal.runtime_routes import install_runtime_routes
    install_runtime_routes(app,access=access)
    from chatlocal.life_routes import install_life_routes
    install_life_routes(app)
    from chatlocal.world_routes import install_world_routes
    install_world_routes(app)
    from chatlocal.participation_routes import install_participation_routes
    install_participation_routes(app)
    from chatlocal.persona_form_routes import install_persona_form_routes
    install_persona_form_routes(app)
    from chatlocal.daily_routes import install as install_daily_routes
    install_daily_routes(app)
    web=ROOT/'web'

    @app.middleware('http')
    async def world_isolation(request, call_next):
        response = await call_next(request)
        path = request.url.path
        godot = path.startswith('/world-godot/')
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        if godot or path == '/':
            response.headers['Cross-Origin-Opener-Policy'] = 'same-origin'
            response.headers['Cross-Origin-Embedder-Policy'] = 'require-corp'
        if godot or path.startswith(('/ui/', '/api/')):
            response.headers['Cross-Origin-Resource-Policy'] = 'same-origin'
        if path.startswith('/api/'):
            response.headers.setdefault('Content-Security-Policy', API_CSP)
        if godot:
            response.headers['Cache-Control'] = 'no-cache'
        return response

    @app.api_route('/world-godot/{name:path}', methods=['GET', 'HEAD'])
    def world_asset(name: str, request: Request):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]*', name) or '..' in name or '//' in name:
            raise HTTPException(404)
        folder = (web / 'world-godot').resolve()
        path = (folder / name).resolve()
        mime = GODOT_TYPES.get(path.suffix.lower())
        if not mime or folder not in path.parents or not path.is_file():
            raise HTTPException(404)
        st = path.stat()
        etag = _godot_etag(path, st)
        last_modified = email.utils.formatdate(st.st_mtime, usegmt=True)
        headers = {
            'ETag': etag,
            'Last-Modified': last_modified,
            'Cache-Control': 'no-cache',
        }
        if path.suffix.lower() == '.html':
            headers['Content-Security-Policy'] = GODOT_CSP
            headers['X-Frame-Options'] = 'SAMEORIGIN'
        inm = request.headers.get('if-none-match', '')
        ims = request.headers.get('if-modified-since', '')
        if _if_none_match_hit(inm, etag) or (not inm and _if_modified_since_hit(ims, st.st_mtime)):
            return Response(status_code=304, headers=headers)
        return FileResponse(path, media_type=mime, headers=headers, stat_result=st)

    @app.get('/api/agent-presets')
    def agent_presets():
        from chatlocal.agent_profiles import profile_catalog
        return profile_catalog()

    @app.get('/api/read-options')
    def client_read_options():
        from chatlocal.read_options import READ_LIMITS
        return READ_LIMITS

    @app.get('/api/vision-options')
    def vision_options():
        from chatlocal.config import settings
        from chatlocal.vision import with_vision_mode
        from chatlocal import model_provider
        cfg=settings()
        try:resolved=with_vision_mode(cfg,'native')
        except ValueError as exc:return dict(default='ocr',native_available=False,note=str(exc))
        provider_name=''
        try:
            status=model_provider.profile_status(cfg)
            if status.get('ok'):
                provider_name=str(status.get('provider_name') or status.get('provider') or '').strip()
        except Exception:
            provider_name=''
        if not provider_name:
            provider_id=str(resolved.get('VISION_PROVIDER') or cfg.get('PROVIDER') or '').strip()
            if provider_id and provider_id!='custom':
                provider_name=provider_id
        provider_label=f'{provider_name} API' if provider_name else '模型服务商 API'
        return dict(
            default='ocr',
            native_available=True,
            provider_name=provider_name or '当前模型服务商',
            note=f'开启后仅在按需看图时，将指定图片和附近少量消息发送给当前 {provider_label}；关闭使用本地 OCR。',
        )

    @app.get('/')
    def index(request:Request):
        headers={
            'Cache-Control':'no-store',
            'Content-Security-Policy':INDEX_CSP,
            'X-Frame-Options':'DENY',
            'X-Content-Type-Options':'nosniff',
            'Referrer-Policy':'no-referrer',
        }
        page=(web/'index.html').read_text(encoding='utf-8')
        if (web/'dompurify.js').is_file() and '/ui/dompurify.js' not in page:
            page=page.replace('<script src="/ui/app.js','<script src="/ui/dompurify.js?v=20261202" defer></script>\n  <script src="/ui/app.js',1)
        if request.query_params.get('desktop')=='1':
            page=page.replace('<html lang="zh-CN"','<html lang="zh-CN" data-desktop="true"',1)
        return HTMLResponse(page,headers=headers)

    @app.get('/ui/{name:path}')
    def asset(name:str):
        # Front-end assets live directly in web/ (phaser/ and vendor/ are the
        # only nested folders). Keep the parent fixed so a crafted name cannot
        # read outside it; no directory listing.
        if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]*',name)
                or '..' in name or '//' in name):
            raise HTTPException(404)
        path=(web/name).resolve()
        if web.resolve() not in path.parents or not path.is_file() \
                or path.suffix.lower() not in ('.css','.js','.png','.svg','.ico','.woff','.woff2','.json','.wav'):
            raise HTTPException(404)
        return FileResponse(path,headers={'Cache-Control':'no-cache'})

    from chatlocal.plugin_routes import install_plugin_routes
    install_plugin_routes(app)

    _unify_lifespan_events(app)

    # Daily Fabula has no local generic-agent queue or legacy Gradio mount.
    # Shared read-only chat evidence, memory and media routes remain above.
    return app

if __name__ == '__main__':
    uvicorn.run(create_app(),host='127.0.0.1',port=7860,access_log=False)
