"""Loopback-only read model for self identity, self memory and life events."""
import sqlite3
from urllib.parse import urlparse

from fastapi import HTTPException, Request

from .life import Life, LifeError, persona_name
from .relationship import RelationshipState
from .store import Store


def install_life_routes(app, *, store=None):
    store = store or getattr(getattr(app.state, 'tulpa', None), 'store', None) or Store()
    layer = Life(store)
    relationships = RelationshipState(store)
    app.state.tulpa_life = layer
    app.state.tulpa_relationship = relationships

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
            return '', '', '未命名', [],False,True,''
        try:
            from .controller_managed import controller_context
            cfg,account = controller_context(controller)
        except (OSError, ValueError):
            return '', '', '未命名', [],False,True,''
        persona = str(cfg.get('persona_id') or 'custom')
        holder = getattr(controller, 'controller', None) or controller
        default = persona_name(getattr(holder, 'persona_original', '')
                               or getattr(holder, 'persona', ''))
        groups = [str(x) for x in (cfg.get('reply_groups') or cfg.get('groups') or [])]
        persona_text = getattr(holder, 'persona_original', '') or getattr(holder, 'persona', '')
        return (account, persona, default, groups, cfg.get('style_mode','growth')=='growth',
                cfg.get('daily_life_slices', True), persona_text)

    @app.get('/api/admin/life')
    def view(request: Request, group: str = '', limit: int = 50):
        local(request)
        account, persona, default, groups,shared,enabled,persona_text = scope()
        try:
            value = layer.view(account, persona, default, group=group or None,
                               limit=min(max(int(limit), 1), 100),shared=shared)
            if enabled:
                slices = layer.ensure_today_slices(account, persona, default_name=default,
                                                   persona_text=persona_text, shared=shared)
                value['daily_slices'] = {k:slices[k] for k in ('day_key','active_slot','enabled','slices')}
            else:
                value['daily_slices'] = dict(day_key='', active_slot=None, enabled=False, slices=[])
        except LifeError as exc:
            raise HTTPException(400, str(exc)) from None
        except sqlite3.Error:
            raise HTTPException(503, '本地生活记录暂时无法读取，请稍后重试。') from None
        except OSError:
            raise HTTPException(503, '本地记录暂时无法访问，请稍后重试。') from None
        value['groups'] = sorted(set(groups) | set(value.get('groups') or []))
        value['group'] = group
        value['relationships'] = []
        if group and account:
            try:
                value['relationships'] = relationships.listing(account, persona, group, limit=20)
            except sqlite3.Error:
                value['relationships'] = []
            except OSError:
                value['relationships'] = []
        return value
