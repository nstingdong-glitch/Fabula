"""Loopback-only routes for budget control, activity cursor and model unbind."""
import sqlite3
from urllib.parse import urlparse

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from .activity_feed import ActivityFeed
from .budget_ledger import BudgetLedger
from .budget_producer import ModelBudgetGate, set_default_gate, set_managed_mode
from .model_binding import ModelBinding
from .provider_account import ProviderAccount
from .runtime_control import control_for
from .usage_view import UsageView


def install_budget_routes(app, *, access, usage=None, activity=None, binding=None,
                          control=None, provider_account=None):
    usage = usage or UsageView()
    control = control or control_for(access)
    ledger = BudgetLedger(access, usage=usage)
    gate = set_default_gate(ModelBudgetGate(ledger, guard=control.check))
    gate.recover()
    set_managed_mode(True)
    activity = activity or ActivityFeed(access, usage=usage)
    try:
        activity.prune()
    except Exception:
        pass
    binding = binding or ModelBinding(access=access)
    app.state.tulpa_usage = dict(ledger=ledger, usage=usage, activity=activity,
                                 binding=binding, provider_account=provider_account)

    @app.middleware('http')
    async def budget_no_store(request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path.startswith('/api/admin/usage/') or path.startswith('/api/admin/activity') \
                or path.startswith('/api/admin/model-binding'):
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
            return JSONResponse(status_code=503,
                                content=dict(detail='本地账本或活动库暂时无法读写，请稍后重试。',
                                             error_code='budget_unavailable'),
                                headers={'Cache-Control': 'no-store'})
        except OSError:
            return JSONResponse(status_code=503,
                                content=dict(detail='本地文件暂时无法读写，请稍后重试。',
                                             error_code='budget_unavailable'),
                                headers={'Cache-Control': 'no-store'})

    def controller_manager():
        manager = getattr(app.state, 'tulpa_controller', None)
        if manager is None:
            raise HTTPException(503, '控制器尚未就绪，暂时无法读取或保存每小时上限。')
        return manager

    def provider():
        account = app.state.tulpa_usage.get('provider_account')
        if account is None:
            account = ProviderAccount()
            app.state.tulpa_usage['provider_account'] = account
        return account

    @app.get('/api/admin/usage/budget')
    def usage_budget(request: Request):
        local(request)
        result = guard(ledger.status)
        # Cached supplier reading only; this endpoint never performs a network
        # request and never folds the balance into remaining token budget.
        if isinstance(result, dict) and app.state.tulpa_usage.get('provider_account') is not None:
            try:
                result['provider_account'] = app.state.tulpa_usage['provider_account'].summary()
            except Exception:
                result['provider_account'] = dict(
                    configured=False, supported=False, state='unavailable', low=False,
                    error='供应商余额状态暂时无法读取。')
        return result

    @app.get('/api/admin/usage/provider-account')
    def usage_provider_account(request: Request):
        local(request)
        return guard(provider().status)

    @app.post('/api/admin/usage/provider-account/refresh')
    def usage_provider_account_refresh(request: Request, body: dict = None):
        local(request, True)
        if body not in (None, {}):
            raise HTTPException(400, '余额刷新不接受额外参数。')
        return guard(provider().refresh)

    @app.put('/api/admin/usage/provider-account/calibration')
    def usage_provider_account_calibration(request: Request, body: dict):
        local(request, True)
        return guard(lambda: provider().calibrate(body))

    @app.put('/api/admin/usage/provider-account/threshold')
    def usage_provider_account_threshold(request: Request, body: dict):
        local(request, True)
        return guard(lambda: provider().set_threshold(body))

    @app.get('/api/admin/usage/sources')
    def usage_sources(request: Request):
        local(request)
        return guard(ledger.sources)

    @app.put('/api/admin/usage/budget/policy')
    def usage_budget_policy(request: Request, body: dict):
        local(request, True)
        return guard(lambda: ledger.set_policy(body))

    @app.get('/api/admin/usage/hourly-limit')
    def usage_hourly_limit(request: Request):
        local(request)
        manager = controller_manager()
        status = manager.status()
        return dict(tokens_per_hour=manager.hourly_limit(),
                    controller_running=bool(status.get('running')),
                    note='本机控制器的每小时 Token 安全上限，用于请求前预检；保存后约 3 秒内自动重启控制器，QQ 连接与暂停状态保留。')

    @app.put('/api/admin/usage/hourly-limit')
    def usage_hourly_limit_set(request: Request, body: dict):
        local(request, True)
        if set(body) != {'tokens_per_hour'}:
            raise HTTPException(400, '每小时上限参数无效。')
        return dict(tokens_per_hour=controller_manager().set_hourly_limit(body['tokens_per_hour']), saved=True)

    @app.post('/api/admin/usage/budget/topup')
    def usage_budget_topup(request: Request, body: dict):
        local(request, True)
        return guard(lambda: ledger.topup(body))

    # Managed model-call lifecycle used by the controller process. Reservations
    # are attributed to "controller"; the estimate is reserved before the request
    # and only a settle records a usage receipt. Unknown outcomes keep counting.
    @app.post('/api/admin/usage/budget/model/begin')
    def usage_model_begin(request: Request, body: dict):
        local(request, True)
        source = str(body.get('source') or 'controller')
        if source not in ('controller', 'dsh_controller'):
            raise HTTPException(400, '预算来源无效。')
        return guard(lambda: gate.begin(
            source=source, estimated_tokens=body.get('estimated_tokens'),
            task_id=str(body.get('task_id') or ''), call_id=str(body.get('call_id') or ''),
            detail=body.get('detail') if isinstance(body.get('detail'), dict) else {}))

    @app.post('/api/admin/usage/budget/model/{reservation_id}/start')
    def usage_model_start(request: Request, reservation_id: str, body: dict):
        local(request, True)
        return guard(lambda: gate.started(reservation_id))

    @app.post('/api/admin/usage/budget/model/{reservation_id}/settle')
    def usage_model_settle(request: Request, reservation_id: str, body: dict):
        local(request, True)
        usage = body.get('usage') if isinstance(body.get('usage'), dict) else None
        return guard(lambda: gate.settle(reservation_id, usage))

    @app.post('/api/admin/usage/budget/model/{reservation_id}/unknown')
    def usage_model_unknown(request: Request, reservation_id: str, body: dict):
        local(request, True)
        return guard(lambda: gate.unknown(reservation_id))

    @app.post('/api/admin/usage/budget/model/{reservation_id}/release')
    def usage_model_release(request: Request, reservation_id: str, body: dict):
        local(request, True)
        return guard(lambda: gate.release(reservation_id,
                                          reason=str(body.get('reason') or 'request_not_started'),
                                          require_unstarted=True))

    @app.get('/api/admin/activity')
    def activity_items(request: Request, cursor: str = '', limit: int = 50,
                       source: str = '', level: str = '', result: str = '',
                       event_id: str = '', task_id: str = '', call_id: str = ''):
        local(request)
        return guard(lambda: activity.items(
            cursor=cursor or None, limit=limit, source=source, level=level, result=result,
            event_id=event_id, task_id=task_id, call_id=call_id))

    @app.get('/api/admin/model-binding')
    def model_binding_status(request: Request):
        local(request)
        return guard(binding.status)

    @app.post('/api/admin/model-binding/reset/preview')
    def model_binding_preview(request: Request, body: dict = None):
        local(request, True)
        if body not in (None, {}):
            raise HTTPException(400, '解绑预览不接受额外参数。')
        return guard(binding.preview)

    @app.post('/api/admin/model-binding/reset')
    def model_binding_reset(request: Request, body: dict):
        local(request, True)
        return guard(lambda: binding.reset(body))

    return app
