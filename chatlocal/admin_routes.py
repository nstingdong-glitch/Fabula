"""Loopback-only administration routes for personas, usage and permissions."""
import sqlite3
from urllib.parse import urlparse

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from .mcp_access import MCPAccess
from .persona_admin import PersonaAdmin, PersonaError
from .permission_view import PermissionView
from .store import Store
from .usage_view import UsageView


def install_admin_routes(app, *, store=None, access=None, personas=None, usage=None, permissions=None):
    service = getattr(app.state, 'tulpa_mcp', None)
    if access is None:
        # Reuse the access layer installed with the MCP service instead of
        # opening a second independent manager over the same database.
        access = getattr(service, 'access', None)
    if access is None:
        access = MCPAccess(store or Store())
    if store is None:
        store = getattr(getattr(app.state, 'tulpa', None), 'store', None)
    store = store or Store()

    def rename_hook(pid, name, note):
        from .life import Life
        return Life(store).rename_persona(pid, name, note)

    personas = personas or PersonaAdmin(access=access, rename_hook=rename_hook)
    usage = usage or UsageView()
    permissions = permissions or PermissionView(access, service)
    app.state.tulpa_admin = dict(personas=personas, usage=usage, permissions=permissions)

    @app.middleware('http')
    async def admin_no_cache(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith('/api/admin/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    def local(request, write=False, json_body=True):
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
            if json_body and request.headers.get('content-type', '').split(';')[0] != 'application/json':
                raise HTTPException(403, '写操作需要 JSON 请求体。')

    def guard(fn):
        try:
            return fn()
        except PersonaError as exc:
            return JSONResponse(status_code=exc.status, content=dict(detail=str(exc), **exc.details))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except sqlite3.Error:
            raise HTTPException(503, '本地数据暂时无法读取，请稍后重试。') from None
        except OSError:
            raise HTTPException(503, '本地文件暂时无法读写，请稍后重试。') from None

    @app.get('/api/admin/personas')
    def persona_list(request: Request):
        local(request)
        return guard(personas.list)

    @app.post('/api/admin/personas')
    def persona_create(request: Request, body: dict):
        local(request, True)
        return guard(lambda: personas.create(body))

    @app.post('/api/admin/personas/import-card')
    def persona_import_card(request: Request, body: dict):
        local(request, True)
        return guard(lambda: personas.import_sillytavern(body))

    @app.put('/api/admin/personas/{pid}')
    def persona_update(pid: str, request: Request, body: dict):
        local(request, True)
        return guard(lambda: personas.update(pid, body))

    @app.post('/api/admin/personas/{pid}/duplicate')
    def persona_duplicate(pid: str, request: Request, body: dict):
        local(request, True)
        return guard(lambda: personas.duplicate(pid, body))

    @app.delete('/api/admin/personas/{pid}')
    def persona_delete(pid: str, request: Request, replacement_id: str = ''):
        local(request, True, json_body=False)
        return guard(lambda: personas.delete(pid, replacement_id or None))

    @app.post('/api/admin/personas/{pid}/activate')
    def persona_activate(pid: str, request: Request, body: dict = None):
        local(request, True, json_body=False)
        if body not in (None, {}):
            raise HTTPException(400, '切换操作不接受额外参数。')
        return guard(lambda: personas.activate(pid, body))

    @app.get('/api/admin/personas/{pid}/versions')
    def persona_versions(pid: str, request: Request):
        local(request)
        return guard(lambda: personas.versions(pid))

    @app.post('/api/admin/personas/{pid}/restore')
    def persona_restore(pid: str, request: Request, body: dict):
        local(request, True)
        return guard(lambda: personas.restore(pid, body))

    @app.get('/api/admin/personas/{pid}/other-names')
    def persona_other_names_get(pid: str, request: Request):
        local(request)
        return guard(lambda: personas.get_other_names(pid))

    @app.put('/api/admin/personas/{pid}/other-names')
    def persona_other_names_put(pid: str, request: Request, body: dict):
        local(request, True)
        return guard(lambda: personas.set_other_names(pid, body))

    @app.post('/api/admin/personas/{pid}/other-names/copy')
    def persona_other_names_copy(pid: str, request: Request, body: dict = None):
        local(request, True, json_body=False)
        return guard(lambda: personas.copy_other_names(pid, body or {}))

    @app.get('/api/admin/usage/summary')
    def usage_summary(request: Request):
        local(request)
        return guard(usage.summary)

    @app.get('/api/admin/usage/requests')
    def usage_requests(request: Request, component: str = '', model: str = '', api_config: str = '',
                       source: str = '', status: str = '', usage_state: str = '',
                       start: str = '', end: str = '', limit: int = 50, offset: int = 0):
        local(request)
        if not 1 <= limit <= 200 or offset < 0:
            raise HTTPException(400, 'limit 须为 1–200，offset 不能为负。')
        if any(len(value) > 200 for value in (component, model, api_config, source, status, usage_state, start, end)):
            raise HTTPException(400, '筛选参数过长。')
        return guard(lambda: usage.requests_page(
            component=component, model=model, api_config=api_config, source=source,
            status=status, usage_state=usage_state, start=start or None, end=end or None,
            limit=limit, offset=offset))

    @app.get('/api/admin/usage/pricing')
    def usage_pricing(request: Request):
        local(request)
        return guard(usage.pricing)

    @app.put('/api/admin/usage/pricing')
    def usage_pricing_save(request: Request, body: dict):
        local(request, True)
        return guard(lambda: usage.save_pricing(body))

    @app.get('/api/admin/permissions')
    def permission_status(request: Request):
        local(request)
        return guard(permissions.status)
