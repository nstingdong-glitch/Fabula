"""Loopback-only read model for participation and relationship statistics."""
import sqlite3
from urllib.parse import urlparse

from fastapi import HTTPException, Request

from .participation_stats import view as stats_view
from .relationship import RelationshipState
from .store import Store


def install_participation_routes(app, *, store=None, closure=None, relationship=None):
    store = store or getattr(getattr(app.state, 'tulpa', None), 'store', None) or Store()
    closure = closure or getattr(app.state, 'tulpa_closure', None)
    relationship = relationship or getattr(app.state, 'tulpa_relationship', None) or RelationshipState(store)
    app.state.tulpa_relationship = relationship

    def local(request):
        if not request.client or request.client.host not in ('127.0.0.1', '::1'):
            raise HTTPException(403)
        if urlparse(str(request.base_url)).hostname not in ('127.0.0.1', 'localhost', '::1'):
            raise HTTPException(403)
        if request.headers.get('origin') not in (None, str(request.base_url).rstrip('/')) \
                or request.headers.get('sec-fetch-site') == 'cross-site':
            raise HTTPException(403, '只允许本机同源管理操作。')

    def scope():
        controller = getattr(app.state, 'tulpa_controller', None)
        if controller is None:
            return '', '', []
        try:
            from .controller_managed import controller_context
            cfg,account = controller_context(controller)
        except (OSError, ValueError):
            return '', '', []
        persona = str(cfg.get('persona_id') or 'custom')
        groups = [str(x) for x in (cfg.get('reply_groups') or cfg.get('groups') or [])]
        return account, persona, groups

    @app.get('/api/admin/participation-stats')
    def view(request: Request, group: str = '', days: int = 7):
        local(request)
        account, persona, groups = scope()
        if not groups:
            return dict(groups=[], group='', days=days, empty=True,
                        note='还没有允许回复的群；先在“管理账号与获准群”设置群范围。')
        target = group or groups[0]
        if target not in groups:
            raise HTTPException(400, '只能查看当前允许回复的群。')
        if closure is None:
            return dict(groups=groups, group=target, days=days, empty=True,
                        note='参与记录暂时不可用；不会读取或修改其他数据。')
        try:
            value = stats_view(closure, relationship, account, persona, target,
                               days=max(1, min(30, int(days))))
            settings = closure.settings(target)
            value['attention_enabled'] = bool(settings.get('attention_enabled', True))
            value['ordinary_probability'] = round(float(settings.get('ordinary_probability') or 0) * 100)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except sqlite3.Error:
            raise HTTPException(503, '本地统计暂时无法读取，请稍后重试。') from None
        except OSError:
            raise HTTPException(503, '本地记录暂时无法访问，请稍后重试。') from None
        value['groups'] = groups
        value['group'] = target
        value['empty'] = False
        return value
