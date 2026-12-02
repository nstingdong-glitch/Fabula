"""Installed product entry and owned controller controls."""
from contextlib import asynccontextmanager
import re
from urllib.parse import urlparse
from fastapi import HTTPException, Request
from .config import ROOT, DATA
from .product_profile import installed
from .controller_managed import ManagedController
from .onboarding import Onboarding


def install_product_routes(app):
    from .runtime_logs import RuntimeLogs
    logs = RuntimeLogs(ROOT, DATA)
    app.state.tulpa_runtime_logs = logs
    closure=getattr(app.state,'tulpa_closure',None)
    if closure is not None:closure.logs=logs
    logs.record('startup')
    managed = getattr(app.state, 'tulpa_snowluma', None)
    if managed is not None:
        managed.resume_after_exit = installed()
    controller = ManagedController(app)
    app.state.tulpa_controller = controller
    onboarding = Onboarding(app)
    app.state.tulpa_onboarding = onboarding
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with previous(application):
            if installed():
                controller.start()
            try:
                yield
            finally:
                import anyio
                onboarding.halt.set()  # Cancel waiting only; never a manual stop.
                await anyio.to_thread.run_sync(controller.close)
                logs.record('driver_stop')
                logs.close()
    app.router.lifespan_context = lifespan

    def local(request, write=False):
        if not request.client or request.client.host not in ('127.0.0.1', '::1'):
            raise HTTPException(403)
        origin = str(request.base_url).rstrip('/')
        if (urlparse(origin).hostname not in ('127.0.0.1', 'localhost', '::1')
                or request.headers.get('origin') not in (None, origin)
                or request.headers.get('sec-fetch-site') == 'cross-site'):
            raise HTTPException(403)
        if write and (request.headers.get('x-tulpa-ui') != '1'
                      or request.headers.get('content-type', '').split(';')[0] != 'application/json'):
            raise HTTPException(403)

    @app.get('/api/desktop/product')
    def product(request: Request):
        local(request)
        from .version import VERSION
        folder = managed.component_folder() if managed is not None else ''
        return dict(installed=installed(), version=VERSION, storage=str(ROOT),
                    snowluma_folder=folder,
                    controller=controller.status(),
                    acceptance_mode=__import__('os').environ.get('TULPA_DELIVERY_CHECK') == '1')

    @app.get('/api/desktop/controller')
    def status(request: Request):
        local(request)
        return controller.status()

    @app.get('/api/desktop/runtime-logs/export')
    def export_runtime_logs(request: Request):
        local(request)
        import json
        from fastapi.responses import Response
        try:
            report = logs.export(app)
        except (OSError, ValueError) as exc:
            logs.record('export_failed', exception_type=type(exc).__name__)
            raise HTTPException(503, '运行日志暂时无法读取，请检查当前资料目录权限后重试；未生成成功文件。') from None
        return Response(json.dumps(report, ensure_ascii=False, indent=2), media_type='application/json',
                        headers={'Content-Disposition': 'attachment; filename="Fabula-runtime-logs.json"',
                                 'Cache-Control': 'no-store'})

    @app.put('/api/desktop/controller')
    def save(request: Request, body: dict):
        local(request, True)
        try:
            return controller.save(body)
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from None

    @app.post('/api/desktop/controller/{action}')
    def action(action: str, request: Request, body: dict):
        local(request, True)
        try:
            if action == 'stop':
                return controller.manual_stop()
            if action == 'retry':
                controller.save(controller.configuration())
                return controller.status()
            if action in ('pause', 'resume', 'reset-stop', 'reset-circuit'):
                if not controller.controller:
                    if action == 'resume' and controller.configuration().get('stopped'):
                        return controller.resume_manual()
                    if action in ('reset-stop', 'resume'):
                        return controller.status()
                    raise ValueError('控制器尚未运行。')
                with controller.lock:
                    controller.controller.control(action)
                return controller.status()
            raise ValueError('未知控制器操作。')
        except (ValueError, OSError, RuntimeError) as exc:
            raise HTTPException(400, str(exc)) from None

    @app.get('/api/desktop/start')
    def onboarding_status(request: Request):
        local(request)
        return onboarding.status()

    @app.post('/api/desktop/connection/{action}')
    def repair_connection(action: str, request: Request, body: dict):
        local(request, True)
        target_account = body.get('target_account', '')
        if (action not in ('repair', 'reset', 'takeover') or set(body)-{'accept_terms', 'target_account'}
                or type(body.get('accept_terms', False)) is not bool
                or ('target_account' in body and (action != 'reset' or not isinstance(target_account, str)
                    or not re.fullmatch(r'[1-9][0-9]{4,9}', target_account)))):
            raise HTTPException(400, '连接操作参数无效。')
        from .snowluma_secure import ManagedError
        try:
            return onboarding.repair_connection(action, accepted=body.get('accept_terms', False),
                                                target_account=target_account)
        except ManagedError as exc:
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=409, content=dict(detail=str(exc), code=exc.code,
                conflict=managed.conflict(), retryable=exc.retryable))

    @app.get('/api/desktop/exit-request')
    def exit_requested(request: Request):
        local(request)
        return dict(requested=bool(getattr(app.state, 'desktop_exit_requested', False)))

    @app.post('/api/desktop/exit-request')
    def request_exit(request: Request, body: dict):
        local(request, True)
        if body.get('confirmed') is not True or set(body)-{'confirmed', 'handoff_to', 'instance'}:
            raise HTTPException(400, '请明确确认退出旧实例并接管。')
        if body.get('handoff_to'):
            from .snowluma_secure import local_path, read_json, file_lock
            target = local_path(body['handoff_to'])
            target_state = read_json(target/'data/snowluma-managed/state.json')
            state = managed.state()
            if not body.get('instance') or body['instance'] != state.get('instance') or target_state.get('instance') != body['instance']:
                raise HTTPException(409, '交接副本身份已变化，未请求退出。')
            with file_lock(managed.directory/'state.lock'):
                state = managed.state()
                state['handoff_to'] = dict(root=str(target), instance=body['instance'])
                managed._write(state)
        app.state.desktop_exit_requested = True
        return dict(requested=True)

    @app.post('/api/desktop/start')
    def onboarding_start(request: Request, body: dict):
        local(request, True)
        try:
            return onboarding.begin(body)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.post('/api/desktop/start/stop')
    def onboarding_stop(request: Request):
        local(request, True)
        try:
            return onboarding.stop()
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from None

    @app.post('/api/desktop/start/resume')
    def onboarding_resume(request: Request):
        local(request, True)
        try:
            return onboarding.resume()
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    def storage_error(exc):
        from .storage_location import StorageError
        if isinstance(exc, StorageError):
            raise HTTPException(exc.status, str(exc)) from None
        if isinstance(exc, (OSError, ValueError, RuntimeError)):
            raise HTTPException(409, str(exc)) from None
        raise exc

    @app.get('/api/desktop/storage')
    def storage_status(request: Request):
        local(request)
        from .storage_location import status
        return status()

    @app.post('/api/desktop/storage/preview')
    def storage_preview(request: Request, body: dict):
        local(request, True)
        from .storage_location import preview
        try:
            return preview(body.get('folder'))
        except Exception as exc:
            storage_error(exc)

    def _quiesce_for_migration():
        onboarding.halt.set()
        for obj, method in (
            (controller, 'close'),
            (getattr(app.state, 'tulpa_growth_worker', None), 'stop'),
            (getattr(app.state, 'tulpa_world_ticker', None), 'stop'),
            (getattr(app.state, 'tulpa_sticker_importer', None), 'stop'),
            (getattr(app.state, 'tulpa_memory_worker', None), 'stop'),
            (getattr(app.state, 'tulpa_live', None), 'stop'),
        ):
            fn = getattr(obj, method, None) if obj is not None else None
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass
        mcp_service = getattr(app.state, 'tulpa_mcp', None)
        if mcp_service is not None:
            try:
                mcp_service.tools.chat.stop_all(reason='数据目录正在迁移，已暂停读写')
            except Exception:
                pass
        try:
            from . import voice as voice_mod
            with voice_mod._guard:
                services = list(voice_mod._services.values())
            for svc in services:
                try:
                    svc.close()
                except Exception:
                    pass
        except Exception:
            pass

    @app.post('/api/desktop/storage/migrate')
    def storage_migrate(request: Request, body: dict):
        local(request, True)
        from .storage_location import migrate
        try:
            return migrate(body.get('folder'), body.get('confirmed') is True,
                           quiesce=_quiesce_for_migration)
        except Exception as exc:
            storage_error(exc)

    @app.post('/api/desktop/storage/open')
    def storage_open(request: Request, body: dict):
        local(request, True)
        from .storage_location import open_folder
        try:
            return open_folder()
        except Exception as exc:
            storage_error(exc)

    @app.post('/api/desktop/storage/repair')
    def storage_repair(request: Request, body: dict):
        local(request, True)
        from .storage_location import repair
        try:
            return repair()
        except Exception as exc:
            storage_error(exc)

    from .p203_routes import install_p203_routes
    install_p203_routes(app)
