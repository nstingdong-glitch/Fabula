"""Loopback-only admin routes for Fabula plugin ecosystem features.

Exposes vector/CLIP/dedup diagnostics, ChineseBQB/starter sticker pack tools,
paginated sticker folder scan, 60s morning briefing, daily PNG poster
rendering & serving, link preview test, and MaiBot hippocampus consolidation.
"""

from __future__ import annotations

import datetime
import base64
import json
import re
from pathlib import Path
from urllib.parse import urlparse

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse

from . import daily_poster, daily_sticker_import, link_parser, morning_briefing, sticker_packs
from .config import DATA
from .hippocampus import Hippocampus
from .sticker_vision_index import get_clip_engine
from .store import Store
from .vector_store import VectorIndex


def install_plugin_routes(app, *, store=None, access=None, library=None):
    def get_store():
        if store is not None:
            return store
        tulpa = getattr(app.state, 'tulpa', None)
        if tulpa is not None and getattr(tulpa, 'store', None) is not None:
            return tulpa.store
        return Store()

    def get_library():
        if library is not None:
            return library
        mcp = getattr(app.state, 'tulpa_mcp', None)
        if mcp is not None and getattr(mcp, 'tools', None) is not None:
            return mcp.tools.chat.media.library
        from .mcp_access import MCPAccess
        from .mcp_sticker_library import StickerLibrary
        acc = access or MCPAccess(get_store(), path=DATA / 'mcp-access.sqlite3')
        return StickerLibrary(type('M', (), {'access': acc, 'chat': None})())

    def get_access():
        if access is not None:
            return access
        mcp = getattr(app.state, 'tulpa_mcp', None)
        if mcp is not None and getattr(mcp, 'tools', None) is not None:
            return mcp.tools.chat.access
        lib = get_library()
        return lib.access

    def local(request: Request, write: bool = False):
        if not request.client or request.client.host not in ('127.0.0.1', '::1'):
            raise HTTPException(403)
        if urlparse(str(request.base_url)).hostname not in ('127.0.0.1', 'localhost', '::1'):
            raise HTTPException(403)
        if request.headers.get('origin') not in (None, str(request.base_url).rstrip('/')) \
                or request.headers.get('sec-fetch-site') == 'cross-site':
            raise HTTPException(403, '只允许本机同源管理操作。')
        if write and request.headers.get('x-tulpa-ui') != '1' and request.headers.get('x-chatweave-ui') != '1':
            raise HTTPException(403, '缺少桌面控制台写操作校验头。')

    def resolve_account_and_groups(st: Store):
        bot_qq = ''
        groups = []
        ctrl_holder = getattr(app.state, 'tulpa_controller', None)
        ctrl = getattr(ctrl_holder, 'controller', None) or ctrl_holder
        if ctrl is not None and getattr(ctrl, 'c', None):
            bot_qq = str(ctrl.c.get('bot_qq') or '')
            groups = [str(g) for g in (ctrl.c.get('authorized_groups') or [])]
        if not bot_qq or not groups:
            try:
                with st.connect() as db:
                    rows = db.execute(
                        "SELECT DISTINCT conversation_id, conversation FROM messages "
                        "WHERE platform='qq' AND conversation_id LIKE '%:group:%' ORDER BY timestamp DESC LIMIT 20"
                    ).fetchall()
                for r in rows:
                    parts = str(r['conversation_id'] or '').split(':')
                    if len(parts) >= 3 and parts[1] == 'group':
                        if not bot_qq:
                            bot_qq = parts[0]
                        if parts[2] not in groups:
                            groups.append(parts[2])
            except Exception:
                pass
        return bot_qq, groups

    @app.get('/api/admin/daily/insights')
    def plugin_insights(request: Request):
        local(request)
        st = get_store()
        acc = get_access()
        lib = get_library()
        bot_qq, groups = resolve_account_and_groups(st)
        dedup = lib.deduplicate_stickers(apply=False)
        clip = get_clip_engine().status()
        vec_facts = VectorIndex(st, 'facts').backend_status()
        vec_stickers = VectorIndex(acc, 'stickers').backend_status()
        vec_hippo = VectorIndex(st, 'hippocampus').backend_status()

        hippo = Hippocampus(st)
        topics = []
        for g in groups[:5]:
            cid = f'{bot_qq}:group:{g}' if bot_qq else f':group:{g}'
            topics.extend(hippo.list_topics(cid, limit=4))

        today = morning_briefing._today_key()
        briefing_cached = None
        with st.connect() as db:
            morning_briefing.initialize(db)
            row = db.execute('SELECT day_key,title,fetched_at,items_json FROM daily_briefings WHERE day_key=?', (today,)).fetchone()
            if row:
                try:
                    cnt = len(json.loads(row['items_json'] or '[]'))
                except ValueError:
                    cnt = 0
                briefing_cached = {'day_key': row['day_key'], 'title': row['title'], 'count': cnt, 'fetched_at': row['fetched_at']}

        posters = []
        if daily_poster.POSTERS_DIR.is_dir():
            for p in sorted(daily_poster.POSTERS_DIR.glob('*.png'), key=lambda x: x.stat().st_mtime, reverse=True)[:12]:
                stat = p.stat()
                posters.append({
                    'filename': p.name,
                    'bytes': int(stat.st_size),
                    'created_at': float(stat.st_mtime),
                    'url': '/api/admin/daily/poster-image/' + p.name,
                })

        return {
            'ok': True,
            'bot_qq': bot_qq,
            'groups': groups,
            'vectors': {
                'facts': vec_facts,
                'stickers': vec_stickers,
                'hippocampus': vec_hippo,
            },
            'clip': clip,
            'sticker_duplicates': {
                'groups': dedup['duplicate_groups'],
                'redundant_count': dedup['redundant_count'],
                'clusters': dedup['clusters'][:15],
            },
            'hippocampus_topics': topics[:10],
            'briefing_today': briefing_cached,
            'posters': posters,
        }

    @app.get('/api/admin/daily/meme-workshop')
    def meme_workshop_status(request: Request):
        local(request)
        from .meme_workshop import TEMPLATES, EPHEMERAL_KEEP
        lib = get_library()
        with lib.access.connect() as db:
            rows = db.execute("SELECT * FROM sticker_library WHERE origin LIKE 'workshop:%'").fetchall()
        temporary = [row for row in rows if lib.temporary_generated(row)]
        cache = lib.access.path.parent/'meme-workshop'/'avatar-cache'
        cache_bytes = 0
        for path in cache.glob('*.png'):
            try:
                cache_bytes += path.stat().st_size
            except OSError:
                pass
        controller = getattr(app.state, 'tulpa_controller', None)
        cfg = controller.configuration() if controller is not None and callable(getattr(controller, 'configuration', None)) else {}
        active = getattr(controller, 'controller', None)
        speakers = []
        seen = set()
        # Only authorized group history is eligible; IDs stay inside the server.
        groups = cfg.get('reply_groups') or cfg.get('groups') or []
        if active is not None and groups and hasattr(active, 'mutex'):
            with active.mutex:
                history = list(active.history.get(str(groups[0]), ()))
            for event in reversed(history):
                qq = str(event.user)
                if qq in seen or qq == str(active.c.get('bot_qq')):
                    continue
                seen.add(qq)
                tag = '群友'+str(len(speakers)+1)
                label = re.sub(r'[\x00-\x1f\x7f]|[0-9]{5,}', '', str(getattr(event, 'nickname', '') or ''))[:24]
                speakers.append(dict(tag=tag, display_name=label or tag))
                if len(speakers) >= 8:
                    break
        return dict(ok=True, templates=list(TEMPLATES), max_ephemeral=EPHEMERAL_KEEP,
                    temporary_count=len(temporary), temporary_bytes=sum(row['local_bytes'] for row in temporary),
                    avatar_cache_bytes=cache_bytes, daily_life_slices=cfg.get('daily_life_slices', True),
                    sample_speakers=speakers or [dict(tag='sample', display_name='测试群友')])

    @app.post('/api/admin/daily/meme-workshop/preview')
    def meme_workshop_preview(request: Request, body: dict):
        local(request, True)
        from .meme_workshop import render_meme, WorkshopError, text_value
        if set(body) - {'template', 'text', 'sample_label'}:
            raise HTTPException(400, '试做只接受模板、文案和样例名字。')
        try:
            label = text_value(body.get('sample_label', '测试群友'), 24)
            raw, meta = render_meme(body.get('template'), body.get('text', ''), sample_label=label)
        except WorkshopError as exc:
            raise HTTPException(400, str(exc)) from None
        return dict(ok=True, **meta, data_url='data:'+meta['mime']+';base64,'+base64.b64encode(raw).decode('ascii'))

    @app.post('/api/admin/daily/life-slices/settings')
    def life_slices_settings(request: Request, body: dict):
        local(request, True)
        if set(body) != {'enabled'} or type(body.get('enabled')) is not bool:
            raise HTTPException(400, '请提供布尔值 enabled。')
        controller = getattr(app.state, 'tulpa_controller', None)
        setter = getattr(controller, 'set_daily_life_slices', None)
        if not callable(setter):
            raise HTTPException(503, '控制器设置暂时不可用。')
        return setter(body['enabled'])

    @app.get('/api/admin/daily/sticker-files-page')
    def sticker_files_page(request: Request, offset: int = 0, limit: int = 200, recursive: bool = False):
        local(request)
        lib = get_library()
        return daily_sticker_import.scan_page(lib, offset=offset, limit=limit, recursive=recursive)

    @app.post('/api/admin/daily/sticker-dedup')
    def sticker_dedup(request: Request, body: dict):
        local(request, True)
        lib = get_library()
        apply = bool((body or {}).get('apply', False))
        try:
            dist = max(0, min(16, int((body or {}).get('max_distance', 5))))
        except (TypeError, ValueError):
            dist = 5
        return lib.deduplicate_stickers(apply=apply, max_distance=dist)

    @app.post('/api/admin/daily/sticker-starter-pack')
    def sticker_starter_pack(request: Request):
        local(request, True)
        lib = get_library()
        return sticker_packs.install_starter_pack(lib)

    @app.post('/api/admin/daily/sticker-pack-import')
    def sticker_pack_import(request: Request, body: dict):
        local(request, True)
        raw_path = str((body or {}).get('path') or '').strip()
        if not raw_path:
            raise HTTPException(400, '请提供表情包目录或 .zip 压缩包的本机完整路径。')
        target = Path(raw_path)
        kind = str((body or {}).get('kind') or 'auto').lower()
        try:
            max_files = max(1, min(1000, int((body or {}).get('max_files', 300))))
        except (TypeError, ValueError):
            max_files = 300
        lib = get_library()
        try:
            if kind == 'zip' or (kind == 'auto' and target.is_file() and target.suffix.lower() == '.zip'):
                return sticker_packs.import_zip(lib, target, max_files=max_files)
            return sticker_packs.import_folder(lib, target, max_files=max_files)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.post('/api/admin/daily/briefing')
    def daily_briefing_run(request: Request, body: dict):
        local(request, True)
        st = get_store()
        force = bool((body or {}).get('force_refresh', False))
        day_key = str((body or {}).get('day_key') or '').strip() or None
        briefing = morning_briefing.get_morning_briefing(st, day_key=day_key, force_refresh=force)
        return {**briefing, 'formatted_text': morning_briefing.format_briefing_text(briefing)}

    @app.post('/api/admin/daily/poster')
    def daily_poster_generate(request: Request, body: dict):
        local(request, True)
        st = get_store()
        data = body or {}
        kind = str(data.get('kind') or 'group').strip()
        theme = str(data.get('theme') or 'claude').strip()
        bot_qq, groups = resolve_account_and_groups(st)
        group_id = str(data.get('group_id') or (groups[0] if groups else '')).strip()
        date_str = str(data.get('date') or '').strip() or None
        if date_str:
            try:
                datetime.datetime.strptime(date_str, '%Y-%m-%d')
            except ValueError:
                raise HTTPException(400, '日期格式须为 YYYY-MM-DD。') from None

        if kind == 'morning':
            briefing = morning_briefing.get_morning_briefing(st, day_key=date_str, force_refresh=bool(data.get('force_refresh', False)))
            if not briefing.get('ok'):
                raise HTTPException(502, f"早报暂未拉取成功：{briefing.get('error', '网络不可用')}")
            stats = None
            if group_id and bot_qq:
                stats = daily_poster.build_group_digest_stats(st, group_id, bot_qq, date_str=date_str)
            png_bytes, meta = daily_poster.render_morning_briefing_poster(
                briefing, group_stats=stats, theme=theme if theme in ('claude', 'gpt', 'deepseek') else 'newspaper'
            )
            saved = daily_poster.save_poster(png_bytes, prefix='morning')
            return {'ok': True, 'kind': 'morning', 'filename': saved.name, 'url': '/api/admin/daily/poster-image/' + saved.name, 'meta': meta, 'briefing': briefing}

        if not group_id:
            raise HTTPException(400, '尚未指定 QQ 群号，且未检测到已入库的群记录。')
        hippo = Hippocampus(st)
        stats = daily_poster.build_group_digest_stats(st, group_id, bot_qq, date_str=date_str, hippocampus=hippo)
        png_bytes, meta = daily_poster.render_group_daily_poster(stats, theme=theme if theme in daily_poster.THEMES else 'claude')
        saved = daily_poster.save_poster(png_bytes, prefix=f'group_{group_id}')
        return {'ok': True, 'kind': 'group', 'filename': saved.name, 'url': '/api/admin/daily/poster-image/' + saved.name, 'meta': meta, 'stats': stats}

    @app.get('/api/admin/daily/poster-image/{name}')
    def daily_poster_image(request: Request, name: str):
        local(request)
        if not re.fullmatch(r'[A-Za-z0-9._-]+\.png', name) or '..' in name:
            raise HTTPException(404)
        base = daily_poster.POSTERS_DIR.resolve()
        target = (base / name).resolve()
        if target.parent != base or not target.is_file():
            raise HTTPException(404)
        return FileResponse(target, media_type='image/png', headers={'Cache-Control': 'no-cache'})

    @app.post('/api/admin/daily/hippocampus-consolidate')
    def hippocampus_consolidate(request: Request, body: dict):
        local(request, True)
        st = get_store()
        bot_qq, groups = resolve_account_and_groups(st)
        data = body or {}
        group_id = str(data.get('group_id') or (groups[0] if groups else '')).strip()
        if not group_id:
            raise HTTPException(400, '尚未指定群号，且无已记录群聊。')
        try:
            hours = max(1.0, min(720.0, float(data.get('lookback_hours', 48.0))))
        except (TypeError, ValueError):
            hours = 48.0
        hippo = Hippocampus(st)
        cid = f'{bot_qq}:group:{group_id}' if bot_qq else f':group:{group_id}'
        summary = hippo.consolidate(cid, lookback_hours=hours, min_messages=3)
        topics = hippo.list_topics(cid, limit=12)
        return {'ok': True, **summary, 'topics': topics}

    @app.post('/api/admin/daily/link-preview')
    def test_link_preview(request: Request, body: dict):
        local(request, True)
        url = str((body or {}).get('url') or '').strip()
        if not url:
            raise HTTPException(400, '请输入链接地址。')
        return link_parser.parse_link(url)
