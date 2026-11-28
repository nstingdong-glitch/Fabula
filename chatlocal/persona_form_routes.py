"""Loopback-only daily persona form, weights, and custom form read/write."""
import re
import sqlite3
from pathlib import Path
from urllib.parse import urlparse

from fastapi import HTTPException, Request

from . import mcp_chat_prompts as prompts
from . import persona_forms

_BAD_PID_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')


def _clean_pid(value):
    pid = str(value or '').strip()
    if not pid:
        return ''
    if len(pid) > 80 or _BAD_PID_RE.search(pid) or pid in ('.', '..'):
        raise ValueError('人格卡 ID 格式无效。')
    return pid


def _default_pct_map(audience, items):
    base = persona_forms.DEFAULT_WEIGHTS[audience]
    total = sum(base.values()) or 1.0
    out = {}
    for item in items:
        if not item.get('enabled', True):
            continue
        fid = item['id']
        val = base.get(fid, 0.0)
        if val <= 0:
            out[fid] = 0
        else:
            pct = round((val / total) * 100.0, 1)
            out[fid] = int(pct) if pct == int(pct) else pct
    return out


def install_persona_form_routes(app, *, db_path=None, personas_dir=None):
    def admin_personas():
        admin_state = getattr(app.state, 'tulpa_admin', None)
        if isinstance(admin_state, dict):
            return admin_state.get('personas')
        return None

    def resolved_db():
        if db_path is not None:
            return Path(db_path)
        p_admin = admin_personas()
        if p_admin is not None and getattr(p_admin, 'db_path', None):
            return Path(p_admin.db_path)
        return Path(persona_forms.DEFAULT_PATH)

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
                raise HTTPException(403, '请通过本机管理页保存形态设置。')
            if json_body and request.headers.get('content-type', '').split(';')[0] != 'application/json':
                raise HTTPException(403, '请通过本机管理页保存形态设置。')

    def active_persona_id():
        controller = getattr(app.state, 'tulpa_controller', None)
        if controller is not None:
            try:
                from .controller_managed import controller_context
                cfg, _ = controller_context(controller)
                pid = str((cfg or {}).get('persona_id') or '').strip()
                if pid:
                    return pid
            except (OSError, ValueError):
                pass
        try:
            return prompts.default_persona_id(resolved_db()) or ''
        except (OSError, ValueError, sqlite3.Error):
            return ''

    def available_personas(active_pid):
        directory = personas_dir
        if directory is None:
            p_admin = admin_personas()
            if p_admin is not None and getattr(p_admin, 'directory', None):
                directory = p_admin.directory
        try:
            catalog_data = prompts.persona_catalog(directory)
            items = [
                dict(id=p['id'], name=p['name'], active=(p['id'] == active_pid))
                for p in catalog_data.get('personas', [])
            ]
        except (OSError, ValueError):
            items = []
        if active_pid and not any(x['id'] == active_pid for x in items):
            items.insert(0, dict(id=active_pid, name=active_pid, active=True))
        return items

    def forms_for(audience, items):
        return [
            persona_forms.form_meta(item, audience)
            for item in items if item.get('enabled', True)
        ]

    def defaults_map(items):
        active_items = [item for item in items if item.get('enabled', True)]
        return {
            audience: {
                item['id']: int(persona_forms.DEFAULT_WEIGHTS[audience].get(item['id'], 0))
                for item in active_items
            }
            for audience in persona_forms.AUDIENCES
        }

    def empty_snapshot(active_pid='', note=''):
        path = resolved_db()
        items = persona_forms.catalog(path=path, include_disabled=True)
        enabled = persona_forms.state('', path=path, audience='others')['enabled']
        audiences = {
            audience: dict(day='', persona_id='', audience=audience, enabled=enabled,
                           form='', label='', hint='', source='', manual=False)
            for audience in persona_forms.AUDIENCES
        }
        default_pct = {
            aud: (persona_forms.percentage_weights('', aud, path=path)
                  if persona_forms.DEFAULT_MODE[aud] == 'daily_random'
                  else _default_pct_map(aud, items))
            for aud in persona_forms.AUDIENCES
        }
        defaults = defaults_map(items)
        modes = dict(persona_forms.DEFAULT_MODE)
        daily_pools = {
            aud: (persona_forms.daily_pool('', aud, path=path)
                  if modes[aud] == 'daily_random'
                  else dict(day='', persona_id='', audience=aud, weights={},
                            candidates=[x['id'] for x in items if x.get('enabled', True)], excluded=[]))
            for aud in persona_forms.AUDIENCES
        }
        return dict(
            ok=False, day='', persona_id='', active_persona_id=active_pid,
            enabled=enabled, form='', label='', hint='', source='', manual=False,
            audience='others', note=note,
            personas=available_personas(active_pid),
            modes=modes,
            daily_pools=daily_pools,
            weights=default_pct['others'],
            profiles=default_pct,
            weights_raw=defaults,
            weights_customized={aud: False for aud in persona_forms.AUDIENCES},
            defaults=defaults,
            forms={aud: forms_for(aud, items) for aud in persona_forms.AUDIENCES},
            catalog=[persona_forms.form_detail(item) for item in items],
            combo_dimensions=persona_forms.COMBO_DIMENSIONS,
            audiences=audiences,
        )

    def snapshot(pid, *, active_pid=None):
        path = resolved_db()
        if active_pid is None:
            active_pid = active_persona_id()
        if not pid:
            return empty_snapshot(
                active_pid=active_pid,
                note='尚未配置默认人格卡；可在上方先选一张人格卡配置权重，或到“人格版本与绑定”里选择默认卡。',
            )
        items = persona_forms.catalog(path=path, include_disabled=True)
        values = {
            audience: dict(persona_forms.state(pid, path=path, audience=audience), manual=False)
            for audience in persona_forms.AUDIENCES
        }
        for value in values.values():
            value['manual'] = value.get('source') == 'manual'

        configs = {
            aud: persona_forms.profile_config(pid, aud, path=path)
            for aud in persona_forms.AUDIENCES
        }
        modes = {aud: configs[aud]['mode'] for aud in persona_forms.AUDIENCES}
        daily_pools = {
            aud: (persona_forms.daily_pool(pid, aud, path=path)
                  if modes[aud] == 'daily_random'
                  else dict(day=values[aud]['day'], persona_id=pid, audience=aud, weights={},
                            candidates=configs[aud]['candidates'], excluded=configs[aud]['excluded']))
            for aud in persona_forms.AUDIENCES
        }
        raw_entries = {
            aud: persona_forms.raw_weights(pid, aud, path=path)
            for aud in persona_forms.AUDIENCES
        }
        pct_profiles = {
            aud: persona_forms.percentage_weights(pid, aud, path=path)
            for aud in persona_forms.AUDIENCES
        }
        value = dict(values['others'], ok=True)
        value['active_persona_id'] = active_pid
        value['personas'] = available_personas(active_pid)
        value['audiences'] = values
        value['modes'] = modes
        value['daily_pools'] = daily_pools
        value['profiles'] = pct_profiles
        value['weights_raw'] = {aud: raw_entries[aud]['weights'] for aud in persona_forms.AUDIENCES}
        value['weights_customized'] = {aud: raw_entries[aud]['customized'] for aud in persona_forms.AUDIENCES}
        value['defaults'] = defaults_map(items)
        value['forms'] = {aud: forms_for(aud, items) for aud in persona_forms.AUDIENCES}
        value['catalog'] = [persona_forms.form_detail(item) for item in items]
        value['combo_dimensions'] = persona_forms.COMBO_DIMENSIONS
        # Keep the legacy top-level fields pointing at the "others" profile.
        value['weights'] = pct_profiles['others']
        value['audience'] = 'others'
        return value

    def resolve_target_pid(requested):
        active_pid = active_persona_id()
        clean = _clean_pid(requested) if requested else ''
        return (clean or active_pid), active_pid

    @app.get('/api/admin/persona-form')
    def read_form(request: Request, persona_id: str = ''):
        local(request)
        try:
            target_pid, active_pid = resolve_target_pid(persona_id)
            return snapshot(target_pid, active_pid=active_pid)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except (OSError, sqlite3.Error):
            raise HTTPException(503, '形态记录暂时无法读取。') from None

    @app.put('/api/admin/persona-form')
    def write_form(request: Request, body: dict):
        local(request, True)
        body = body if isinstance(body, dict) else {}
        allowed = {
            'persona_id', 'form', 'enabled', 'auto', 'audience',
            'weights', 'reset_weights', 'mode', 'excluded', 'reroll_daily',
        }
        if not body or set(body) - allowed:
            raise HTTPException(400, '没有需要保存的形态设置。')
        audience = str(body.get('audience') or 'others')
        if audience not in persona_forms.AUDIENCES:
            raise HTTPException(400, '未知的形态对象。')

        path = resolved_db()
        try:
            target_pid, active_pid = resolve_target_pid(body.get('persona_id', ''))
            needs_pid = bool(set(body) & {
                'form', 'auto', 'weights', 'reset_weights', 'mode', 'excluded', 'reroll_daily',
            })
            if needs_pid and not target_pid:
                raise HTTPException(400, '尚未配置人格卡，请先选择要配置的人格卡。')

            if 'enabled' in body:
                persona_forms.set_enabled(body['enabled'], path=path)
            if 'mode' in body or 'excluded' in body:
                persona_forms.set_profile_settings(
                    target_pid, audience,
                    mode=body.get('mode'), excluded=body.get('excluded'), path=path,
                )
            if body.get('reroll_daily') is True:
                persona_forms.reroll_daily(target_pid, audience=audience, path=path)
            elif 'reroll_daily' in body and type(body['reroll_daily']) is not bool:
                raise HTTPException(400, '重抽今日阵容需要布尔值。')
            if body.get('reset_weights') is True:
                persona_forms.reset_weights(target_pid, audience=audience, path=path)
            elif 'reset_weights' in body and type(body['reset_weights']) is not bool:
                raise HTTPException(400, '恢复默认权重需要布尔值。')
            if 'weights' in body:
                persona_forms.set_weights(target_pid, audience, body['weights'], path=path)
            if 'auto' in body:
                if type(body['auto']) is not bool:
                    raise HTTPException(400, '恢复自动掷骰需要布尔值。')
                if body['auto']:
                    persona_forms.clear_today(target_pid, path=path, audience=audience)
            if 'form' in body:
                persona_forms.set_form(target_pid, str(body.get('form') or ''), path=path, audience=audience)
            return snapshot(target_pid, active_pid=active_pid)
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except (OSError, sqlite3.Error):
            raise HTTPException(503, '形态设置暂时无法保存。') from None

    @app.post('/api/admin/persona-form/custom')
    def create_custom(request: Request, body: dict, persona_id: str = ''):
        local(request, True)
        path = resolved_db()
        try:
            created = persona_forms.save_custom_form(body, path=path)
            target_pid, active_pid = resolve_target_pid(persona_id)
            return dict(created=created, snapshot=snapshot(target_pid, active_pid=active_pid))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except (OSError, sqlite3.Error):
            raise HTTPException(503, '自定义形态暂时无法保存。') from None

    @app.put('/api/admin/persona-form/custom/{form_id}')
    def update_custom(form_id: str, request: Request, body: dict, persona_id: str = ''):
        local(request, True)
        path = resolved_db()
        try:
            updated = persona_forms.save_custom_form(body, form_id=form_id, path=path)
            target_pid, active_pid = resolve_target_pid(persona_id)
            return dict(updated=updated, snapshot=snapshot(target_pid, active_pid=active_pid))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except (OSError, sqlite3.Error):
            raise HTTPException(503, '自定义形态暂时无法保存。') from None

    @app.delete('/api/admin/persona-form/custom/{form_id}')
    def remove_custom(form_id: str, request: Request, persona_id: str = ''):
        local(request, True, json_body=False)
        path = resolved_db()
        try:
            deleted = persona_forms.delete_custom_form(form_id, path=path)
            target_pid, active_pid = resolve_target_pid(persona_id)
            return dict(deleted=deleted, snapshot=snapshot(target_pid, active_pid=active_pid))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except (OSError, sqlite3.Error):
            raise HTTPException(503, '自定义形态暂时无法删除。') from None
