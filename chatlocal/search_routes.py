"""Local administration for the independent network-search surface.

Reads the same .env keys as the controller, never returns the search key, and
exposes only the bounded status/quota view plus one explicit test call.
"""
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlparse

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from .config import DATA, settings
from .desktop_routes import ROOT, SettingsConflict, save_product_settings, settings_revision
from .search_policy import APPROVAL_TTL, COOLDOWN_SECONDS, SEARCH_LIMIT, WINDOW_SECONDS

TEST_LIMITS = dict(count=5, timeout_seconds=20, max_response_bytes=200000,
                   max_summary_chars=1200, max_content_chars=12000, max_query_chars=128)


def install_search_routes(app, *, store=None, access=None):
    service = getattr(app.state, 'tulpa_mcp', None)
    if access is None:
        access = getattr(service, 'access', None)
    if store is None:
        store = getattr(getattr(app.state, 'tulpa', None), 'store', None)

    def local(request, write=False):
        if not request.client or request.client.host not in ('127.0.0.1', '::1'):
            raise HTTPException(403)
        if urlparse(str(request.base_url)).hostname not in ('127.0.0.1', 'localhost', '::1'):
            raise HTTPException(403)
        if request.headers.get('origin') not in (None, str(request.base_url).rstrip('/')) \
                or request.headers.get('sec-fetch-site') == 'cross-site':
            raise HTTPException(403, '只允许本机同源管理操作。')
        if write:
            if request.headers.get('x-tulpa-ui') != '1' or \
                    request.headers.get('content-type', '').split(';')[0] != 'application/json':
                raise HTTPException(403, '请从 Tulpa 管理界面保存搜索设置。')

    def policy_path():
        path = getattr(access, 'path', None)
        return Path(path).with_name('search-policy.sqlite3') if path else DATA / 'search-policy.sqlite3'

    def provider_of(base):
        from .controller_search import DeepSeek, Tavily, Zhipu, validate_base
        try:
            normalized = validate_base(str(base or ''))
        except ValueError:
            return '', '地址不受支持'
        if normalized == Zhipu.service_base:
            return normalized, '智谱 GLM'
        if normalized == DeepSeek.service_base:
            return normalized, 'DeepSeek'
        if normalized == Tavily.service_base:
            return normalized, 'Tavily'
        return normalized, '未知'

    def last_search():
        path = DATA / 'controller' / 'state.sqlite3'
        if not path.exists():
            return {}
        try:
            db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=3)
            db.row_factory = sqlite3.Row
            try:
                values = {row['key']: row['value'] for row in db.execute('SELECT key,value FROM meta')}
            finally:
                db.close()
            return dict(at=float(values.get('search_last_at') or 0),
                        ok=str(values.get('search_last_ok') or '') == '1',
                        error=str(values.get('search_last_error') or ''),
                        count=int(values.get('search_last_count') or 0))
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return {}

    def quota_rows():
        path = policy_path()
        if not path.exists():
            return [], []
        try:
            db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=3)
            db.row_factory = sqlite3.Row
            try:
                now = time.time()
                groups = [dict(row) for row in db.execute(
                    'SELECT * FROM search_quota ORDER BY updated DESC LIMIT 20')]
                pending = [dict(row) for row in db.execute(
                    "SELECT * FROM search_approvals WHERE status='pending' AND expires>? "
                    'ORDER BY id DESC LIMIT 20', (now,))]
                return groups, pending
            finally:
                db.close()
        except (sqlite3.Error, OSError):
            return [], []

    @app.get('/api/admin/search')
    def search_status(request: Request):
        local(request)
        values = settings()
        base = str(values.get('SEARCH_BASE') or '')
        has_key = bool(str(values.get('SEARCH_API_KEY') or ''))
        normalized, label = provider_of(base)
        groups, pending = quota_rows()
        return dict(configured=bool(base and has_key), enabled=bool(base and has_key),
                    base=base, normalized_base=normalized, provider=label,
                    has_key=has_key, revision=settings_revision(ROOT),
                    policy=dict(window_seconds=WINDOW_SECONDS, limit=SEARCH_LIMIT,
                                cooldown_seconds=COOLDOWN_SECONDS,
                                approval_ttl=APPROVAL_TTL),
                    last=last_search(), groups=groups, pending=pending,
                    note='群友每个群 10 次/60 分钟；第 11 次进入 60 分钟冷却；'
                         '冷却期间请求会先 @管理员批准。管理员本人不计次。')

    @app.put('/api/admin/search')
    def search_save(request: Request, body: dict):
        local(request, True)
        if not isinstance(body, dict) or set(body) - {'search_base', 'search_api_key', 'revision'}:
            raise HTTPException(400, '搜索设置字段无效。')
        payload = {key: body[key] for key in ('search_base', 'search_api_key') if key in body}
        if not payload:
            raise HTTPException(400, '没有需要保存的搜索设置。')
        revision = body.get('revision')
        if revision is not None:
            revision = str(revision).strip().strip('"')
            if len(revision) != 64 or any(c not in '0123456789abcdef' for c in revision):
                raise HTTPException(400, '设置修订格式无效。')
        try:
            saved = save_product_settings(payload, expected_revision=revision)
        except SettingsConflict as exc:
            return JSONResponse(status_code=409, content=dict(
                detail=str(exc), error_code='revision_conflict',
                current_revision=settings_revision(ROOT)))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return dict(settings=saved, settings_revision=settings_revision(ROOT),
                    note='已保存到本机 .env；下一次搜索请求使用新配置。')

    @app.post('/api/admin/search/test')
    def search_test(request: Request, body: dict):
        local(request, True)
        query = str((body or {}).get('query') or '').strip()
        if not 1 <= len(query) <= 128:
            raise HTTPException(400, '请输入 1–128 字的测试搜索词。')
        values = settings()
        base = str(values.get('SEARCH_BASE') or '')
        key = str(values.get('SEARCH_API_KEY') or '')
        if not base or not key:
            raise HTTPException(400, '尚未配置搜索地址或密钥。')
        from .controller_search import DeepSeek, Tavily, Zhipu, validate_base
        try:
            normalized = validate_base(base)
            provider = (DeepSeek if normalized == DeepSeek.service_base
                        else Zhipu if normalized == Zhipu.service_base else Tavily)
            client = provider({'SEARCH_BASE': normalized, 'SEARCH_API_KEY': key}, TEST_LIMITS)
            result = client.search(query)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except (OSError, sqlite3.Error):
            raise HTTPException(503, '搜索服务暂时无法访问。') from None
        return dict(query=query, **result,
                    note='这是管理员本机测试，不计入群友配额，不发送到群里。')
