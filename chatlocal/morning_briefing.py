"""60s Morning Briefing & group daily briefing composer (nonebot-plugin-60s style).

Fetches configurable public HTTPS 60s news APIs through SSRF-guarded web_reader
(or offline injected sources), caches by date in SQLite, and formats either
chat text or structured data for daily_poster visual rendering.
"""

from __future__ import annotations

import datetime
import json
import sqlite3
import time

from . import link_parser

# Public open 60s endpoints (all HTTPS; strictly validated via PinnedHTTPS/SSRF guard).
DEFAULT_60S_URLS = (
    'https://60s.viki.moe/v2/60s',
    'https://60s-api.viki.moe/v2/60s',
)


def initialize(db: sqlite3.Connection) -> None:
    db.executescript('''
        CREATE TABLE IF NOT EXISTS daily_briefings(
            day_key TEXT PRIMARY KEY,
            source_url TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            items_json TEXT NOT NULL DEFAULT '[]',
            raw_json TEXT NOT NULL DEFAULT '{}',
            fetched_at REAL NOT NULL
        );
    ''')


def _today_key(now: float | None = None) -> str:
    tz = datetime.timezone(datetime.timedelta(hours=8))
    dt = datetime.datetime.fromtimestamp(now if now is not None else time.time(), tz)
    return dt.strftime('%Y-%m-%d')


def _normalize_60s_payload(raw_text: str, source_url: str, day_key: str) -> dict:
    data = json.loads(raw_text)
    if not isinstance(data, dict):
        raise ValueError('invalid_briefing_json')
    inner = data.get('data') if isinstance(data.get('data'), dict) else data
    news = inner.get('news') or inner.get('items') or []
    clean_items = []
    for entry in news:
        if isinstance(entry, str) and entry.strip():
            clean_items.append(re_clean(entry))
        elif isinstance(entry, dict):
            text = entry.get('title') or entry.get('text') or entry.get('desc') or ''
            if str(text).strip():
                clean_items.append(re_clean(str(text)))
        if len(clean_items) >= 15:
            break
    if not clean_items:
        raise ValueError('empty_briefing_items')
    tip = str(inner.get('tip') or inner.get('weiyu') or '').strip()[:160]
    date_label = str(inner.get('date') or day_key)[:32]
    lunar = str(inner.get('lunar_date') or inner.get('lunar') or '')[:32]
    weekday = str(inner.get('day_of_week') or '')[:16]
    return {
        'ok': True,
        'day_key': day_key,
        'date': date_label,
        'weekday': weekday,
        'lunar': lunar,
        'title': f'每日 60 秒早报 · {date_label}',
        'items': clean_items,
        'tip': tip,
        'source_url': source_url,
        'cached': False,
    }


def re_clean(text: str) -> str:
    return ' '.join(str(text or '').strip().split())[:220]


def get_morning_briefing(
    store=None,
    *,
    day_key: str | None = None,
    urls: tuple[str, ...] | list[str] | None = None,
    force_refresh: bool = False,
    fetcher=None,
) -> dict:
    """Return today's 60s briefing from SQLite cache or fetch safely from public HTTPS."""
    key = day_key or _today_key()
    if store is not None and not force_refresh:
        with store.connect() as db:
            initialize(db)
            row = db.execute('SELECT * FROM daily_briefings WHERE day_key=?', (key,)).fetchone()
            if row:
                try:
                    raw = json.loads(row['raw_json'] or '{}')
                    items = json.loads(row['items_json'] or '[]')
                    if items:
                        return {
                            'ok': True,
                            'day_key': key,
                            'date': raw.get('date') or key,
                            'weekday': raw.get('weekday', ''),
                            'lunar': raw.get('lunar', ''),
                            'title': row['title'] or f'每日 60 秒早报 · {key}',
                            'items': items,
                            'tip': raw.get('tip', ''),
                            'source_url': row['source_url'],
                            'fetched_at': row['fetched_at'],
                            'cached': True,
                        }
                except ValueError:
                    pass

    feed_urls = list(urls or DEFAULT_60S_URLS)
    last_error = 'unfetched'
    for candidate in feed_urls:
        try:
            # Check SSRF gate first even when an explicit offline fetcher is provided.
            if fetcher is None:
                from . import web_reader
                web_reader.public_destination(candidate, 8)
            else:
                link_parser._offline_ssrf_guard(candidate)
            text, final_url, status = link_parser._http_get_text(
                candidate, timeout=8, max_bytes=262144, fetcher=fetcher
            )
            if status >= 400:
                last_error = f'http_{status}'
                continue
            briefing = _normalize_60s_payload(text, final_url, key)
            if store is not None:
                with store.connect() as db:
                    initialize(db)
                    db.execute(
                        '''INSERT OR REPLACE INTO daily_briefings(day_key,source_url,title,items_json,raw_json,fetched_at)
                           VALUES(?,?,?,?,?,?)''',
                        (
                            key,
                            briefing['source_url'],
                            briefing['title'],
                            json.dumps(briefing['items'], ensure_ascii=False),
                            json.dumps(
                                {
                                    'date': briefing['date'],
                                    'weekday': briefing['weekday'],
                                    'lunar': briefing['lunar'],
                                    'tip': briefing['tip'],
                                },
                                ensure_ascii=False,
                            ),
                            time.time(),
                        ),
                    )
            return briefing
        except Exception as exc:
            last_error = str(exc) or type(exc).__name__
            continue

    return {
        'ok': False,
        'day_key': key,
        'title': f'每日早报 · {key}',
        'items': [],
        'error': last_error[:160],
    }


def format_briefing_text(briefing: dict, *, group_digest: dict | None = None) -> str:
    """Format a compact QQ-friendly morning briefing message."""
    if not briefing.get('ok'):
        return f"今日早报暂未拉取成功（{briefing.get('error', '网络不可达')}）。"
    lines = [f"📰 {briefing.get('title') or '每日 60 秒早报'}"]
    sub = ' '.join(x for x in (briefing.get('weekday'), briefing.get('lunar')) if x)
    if sub:
        lines.append(sub)
    for idx, item in enumerate(briefing.get('items') or [], 1):
        lines.append(f'{idx}. {item}')
    if briefing.get('tip'):
        lines.append(f"💬 微语：{briefing['tip']}")
    if group_digest and group_digest.get('total_messages'):
        lines.append(
            f"📌 本群动态：共 {group_digest['total_messages']} 条消息 / "
            f"{group_digest.get('participants', 0)} 人发言"
            + (f"（热词：{'、'.join(group_digest.get('keywords', [])[:5])}）" if group_digest.get('keywords') else '')
        )
    return '\n'.join(lines)
