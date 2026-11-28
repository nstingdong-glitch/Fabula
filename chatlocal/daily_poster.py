"""Visual PNG poster renderer for Group Daily Digest & 60s Morning Briefing.

Uses bundled Pillow + CJK system fonts with theme-matched palettes
('claude', 'gpt', 'deepseek', 'newspaper') and pixel-accurate line wrapping.
"""

from __future__ import annotations

import datetime
import io
import re
import time
import uuid
from collections import Counter
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .config import DATA

POSTERS_DIR = DATA / 'daily-posters'

THEMES = {
    'claude': {
        'bg': '#F7F2EC',
        'card': '#FFFDF9',
        'border': '#E4D8CC',
        'accent': '#C65B33',
        'accent_soft': '#FAE9E1',
        'text': '#2B221D',
        'muted': '#7D6A5D',
        'bar_idle': '#EBDCD0',
    },
    'gpt': {
        'bg': '#F3F7F5',
        'card': '#FFFFFF',
        'border': '#D5E3DC',
        'accent': '#10896A',
        'accent_soft': '#E3F5EF',
        'text': '#182621',
        'muted': '#5B7067',
        'bar_idle': '#DCEBE4',
    },
    'deepseek': {
        'bg': '#EEF2FA',
        'card': '#FFFFFF',
        'border': '#D2DDF2',
        'accent': '#3B5BDB',
        'accent_soft': '#E7EDFC',
        'text': '#182138',
        'muted': '#5C6B8A',
        'bar_idle': '#DBE4F8',
    },
    'newspaper': {
        'bg': '#F5F1E6',
        'card': '#FFFDF7',
        'border': '#D8CFC0',
        'accent': '#9B3B2B',
        'accent_soft': '#F5E7E3',
        'text': '#221E1A',
        'muted': '#6F665B',
        'bar_idle': '#E6DDD0',
    },
}

_STOP_WORDS = {
    '这个', '那个', '什么', '怎么', '为什么', '可以', '不是', '就是', '还是', '因为',
    '所以', '但是', '不过', '然后', '如果', '这样', '那样', '这么', '那么', '我们',
    '你们', '他们', '自己', '现在', '已经', '没有', '有点', '一下', '感觉', '觉得',
    '真的', '确实', '哈哈', '哈哈哈', '哈哈哈哈', '图片', '动画表情', '表情', '视频', '语音',
}


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            r'C:\Windows\Fonts\msyhbd.ttc',
            r'C:\Windows\Fonts\simhei.ttf',
            r'C:\Windows\Fonts\msyh.ttc',
        ]
        if bold
        else [
            r'C:\Windows\Fonts\msyh.ttc',
            r'C:\Windows\Fonts\simsun.ttc',
            r'C:\Windows\Fonts\simhei.ttf',
        ]
    )
    for item in candidates:
        p = Path(item)
        if p.is_file():
            try:
                return ImageFont.truetype(str(p), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    lines: list[str] = []
    for raw_line in str(text or '').splitlines() or ['']:
        cur = ''
        for ch in raw_line:
            trial = cur + ch
            if draw.textlength(trial, font=font) <= max_width or not cur:
                cur = trial
            else:
                lines.append(cur)
                cur = ch
        if cur:
            lines.append(cur)
    return lines or ['']


def build_group_digest_stats(
    store,
    group_id: str,
    bot_qq: str,
    *,
    date_str: str | None = None,
    group_name: str = '',
    hippocampus=None,
) -> dict:
    """Aggregate verifiable single-day group statistics from local messages table."""
    tz = datetime.timezone(datetime.timedelta(hours=8))
    if date_str:
        day = datetime.datetime.strptime(date_str, '%Y-%m-%d').replace(tzinfo=tz)
    else:
        now_dt = datetime.datetime.now(tz)
        day = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    start_ms = int(day.timestamp() * 1000)
    end_ms = int((day + datetime.timedelta(days=1)).timestamp() * 1000)
    prefix = f'{bot_qq}:group:{group_id}'

    with store.connect() as db:
        rows = db.execute(
            "SELECT sender_id,sender,conversation,timestamp,content,is_self FROM messages "
            "WHERE platform='qq' AND (conversation_id=? OR conversation_id LIKE ?) "
            "AND timestamp>=? AND timestamp<? ORDER BY timestamp,id",
            (prefix, prefix + ':%', start_ms, end_ms),
        ).fetchall()

    hourly = [0] * 24
    speaker_counts: Counter[str] = Counter()
    speaker_names: dict[str, str] = {}
    kw_counts: Counter[str] = Counter()
    quotes: list[dict] = []
    media_count = 0
    bot_count = 0
    resolved_group = group_name

    from .store import tokens

    for row in rows:
        if not resolved_group and row['conversation']:
            resolved_group = str(row['conversation'])
        ts = int(row['timestamp'] or 0)
        dt = datetime.datetime.fromtimestamp(ts / 1000.0, tz)
        hourly[dt.hour] += 1
        sid = str(row['sender_id'] or '')
        sname = str(row['sender'] or sid or '群友')[:16]
        is_self = bool(row['is_self']) or (sid == str(bot_qq))
        if is_self:
            bot_count += 1
        if sid:
            speaker_counts[sid] += 1
            if sname and sname != sid:
                speaker_names[sid] = sname
            elif sid not in speaker_names:
                speaker_names[sid] = 'Bot' if is_self else f'群友#{len(speaker_names) + 1}'

        content = ' '.join(str(row['content'] or '').split())
        if re.fullmatch(r'\[(?:图片|动画表情|表情|视频|语音|文件)\]', content):
            media_count += 1
            continue
        if len(content) >= 12 and not is_self and not content.startswith('/'):
            quotes.append({
                'time': dt.strftime('%H:%M'),
                'speaker': speaker_names.get(sid, sname),
                'text': content[:96],
                'score': len(content) + (6 if ('？' in content or '！' in content or '?' in content) else 0),
            })
        if not is_self:
            for tok in tokens(content).split():
                if len(tok) >= 2 and not tok.isdigit() and tok not in _STOP_WORDS:
                    kw_counts[tok] += 1

    top_speakers = [
        {'sender_id': sid, 'name': speaker_names.get(sid, sid), 'count': cnt}
        for sid, cnt in speaker_counts.most_common(5)
    ]
    quotes.sort(key=lambda x: (-x['score'], x['time']))
    picked_quotes = []
    seen_speakers = set()
    for q in quotes:
        if q['speaker'] in seen_speakers and len(picked_quotes) < 2:
            continue
        picked_quotes.append({'time': q['time'], 'speaker': q['speaker'], 'text': q['text']})
        seen_speakers.add(q['speaker'])
        if len(picked_quotes) >= 4:
            break

    topics = []
    if hippocampus is not None:
        try:
            topics = [
                t['summary']
                for t in hippocampus.list_topics(f'{bot_qq}:group:{group_id}', limit=4)
                if t.get('summary')
            ]
        except Exception:
            topics = []

    peak_hour = max(range(24), key=lambda h: hourly[h]) if rows else 0
    return {
        'date': day.strftime('%Y-%m-%d'),
        'group_id': str(group_id),
        'group_name': resolved_group or f'QQ 群 {group_id}',
        'total_messages': len(rows),
        'participants': len(speaker_counts),
        'bot_messages': bot_count,
        'media_messages': media_count,
        'peak_hour': f'{peak_hour:02d}:00',
        'hourly': hourly,
        'top_speakers': top_speakers,
        'keywords': [w for w, c in kw_counts.most_common(10) if c >= 1],
        'quotes': picked_quotes,
        'topics': topics,
    }


def render_group_daily_poster(
    stats: dict,
    *,
    theme: str = 'claude',
    bot_name: str = 'Fabula',
) -> tuple[bytes, dict]:
    """Render a crisp 1080px PNG group chat daily report poster."""
    pal = THEMES.get(theme, THEMES['claude'])
    w = 1080
    pad = 52
    card_w = w - pad * 2

    f_title = _load_font(44, bold=True)
    f_sub = _load_font(22, bold=False)
    f_sec = _load_font(26, bold=True)
    f_body = _load_font(22, bold=False)
    f_kpi = _load_font(38, bold=True)
    f_small = _load_font(18, bold=False)

    # Pre-measure dynamic quote & topic heights using a scratch draw surface.
    scratch = Image.new('RGB', (w, 100))
    sdraw = ImageDraw.Draw(scratch)
    quotes = stats.get('quotes') or []
    quote_blocks = []
    quotes_height = 68
    for q in quotes[:4]:
        wrapped = _wrap_text(sdraw, f"“{q['text']}”", f_body, card_w - 72)
        quote_blocks.append((q, wrapped))
        quotes_height += 36 + len(wrapped) * 32 + 16
    if not quote_blocks:
        quotes_height += 48

    topics = [str(t) for t in (stats.get('topics') or [])[:3] if str(t).strip()]
    topics_height = 64 + sum(len(_wrap_text(sdraw, '• ' + t, f_body, card_w - 64)) * 32 + 10 for t in topics) if topics else 0

    keywords = (stats.get('keywords') or [])[:10]
    speakers = (stats.get('top_speakers') or [])[:5]
    speakers_height = 68 + max(1, len(speakers)) * 54 + 16
    kw_height = 128 if keywords else 0

    total_h = (
        52 + 150 + 24 + 130 + 24 + 230 + 24 + speakers_height
        + (kw_height + 24 if kw_height else 0)
        + (topics_height + 24 if topics_height else 0)
        + quotes_height + 76
    )

    img = Image.new('RGB', (w, total_h), pal['bg'])
    draw = ImageDraw.Draw(img)

    y = 48
    # Header banner
    draw.rounded_rectangle((pad, y, w - pad, y + 148), radius=24, fill=pal['accent'])
    group_label = str(stats.get('group_name') or f"群 {stats.get('group_id', '')}")[:24]
    draw.text((pad + 36, y + 28), f'{group_label} · 每日群聊日报', fill='#FFFFFF', font=f_title)
    draw.text(
        (pad + 36, y + 92),
        f"日期：{stats.get('date', '')}    |    整理：{bot_name}    |    本地可核实统计",
        fill='#FFF5EE',
        font=f_sub,
    )
    y += 172

    # 4 KPI cards
    kpis = [
        ('今日消息', str(stats.get('total_messages', 0))),
        ('活跃群友', str(stats.get('participants', 0))),
        ('峰值时段', str(stats.get('peak_hour', '—'))),
        ('媒体表情', str(stats.get('media_messages', 0))),
    ]
    kw = (card_w - 3 * 18) // 4
    for idx, (label, val) in enumerate(kpis):
        kx = pad + idx * (kw + 18)
        draw.rounded_rectangle((kx, y, kx + kw, y + 126), radius=18, fill=pal['card'], outline=pal['border'], width=2)
        draw.text((kx + 22, y + 20), label, fill=pal['muted'], font=f_small)
        draw.text((kx + 22, y + 54), val, fill=pal['accent'], font=f_kpi)
    y += 150

    # 24-hour Activity Chart
    draw.rounded_rectangle((pad, y, w - pad, y + 230), radius=20, fill=pal['card'], outline=pal['border'], width=2)
    draw.text((pad + 28, y + 20), '24 小时活跃分布', fill=pal['text'], font=f_sec)
    hourly = list(stats.get('hourly') or [0] * 24)[:24]
    max_h = max(1, max(hourly))
    chart_x0, chart_y0, chart_w, chart_h = pad + 32, y + 70, card_w - 64, 110
    bw = max(12, (chart_w - 23 * 8) // 24)
    step_x = chart_w / 24.0
    for hr, cnt in enumerate(hourly):
        bx = int(chart_x0 + hr * step_x)
        bh = max(4, int((cnt / max_h) * chart_h)) if cnt > 0 else 4
        color = pal['accent'] if cnt == max_h and cnt > 0 else (pal['accent'] if cnt > 0 else pal['bar_idle'])
        draw.rounded_rectangle((bx, chart_y0 + chart_h - bh, bx + bw, chart_y0 + chart_h), radius=5, fill=color)
        if hr in (0, 6, 12, 18, 23):
            draw.text((bx - 4, chart_y0 + chart_h + 10), f'{hr:02d}h', fill=pal['muted'], font=f_small)
    y += 254

    # Top Speakers
    draw.rounded_rectangle((pad, y, w - pad, y + speakers_height), radius=20, fill=pal['card'], outline=pal['border'], width=2)
    draw.text((pad + 28, y + 20), '活跃度排行', fill=pal['text'], font=f_sec)
    if not speakers:
        draw.text((pad + 28, y + 72), '今日暂无文本发言记录', fill=pal['muted'], font=f_body)
    else:
        max_sc = max(1, speakers[0]['count'])
        sy = y + 70
        for rank, sp in enumerate(speakers, 1):
            label = f"{rank}. {sp['name']}"
            draw.text((pad + 28, sy + 4), label[:18], fill=pal['text'], font=f_body)
            bar_x = pad + 290
            bar_max_w = card_w - 410
            fill_w = max(16, int((sp['count'] / max_sc) * bar_max_w))
            draw.rounded_rectangle((bar_x, sy + 10, bar_x + bar_max_w, sy + 28), radius=9, fill=pal['bar_idle'])
            draw.rounded_rectangle((bar_x, sy + 10, bar_x + fill_w, sy + 28), radius=9, fill=pal['accent'])
            draw.text((bar_x + bar_max_w + 18, sy + 4), f"{sp['count']} 条", fill=pal['muted'], font=f_body)
            sy += 54
    y += speakers_height + 24

    # Keywords Pills
    if keywords:
        draw.rounded_rectangle((pad, y, w - pad, y + kw_height), radius=20, fill=pal['card'], outline=pal['border'], width=2)
        draw.text((pad + 28, y + 18), '今日热词', fill=pal['text'], font=f_sec)
        px, py = pad + 28, y + 66
        for kw_item in keywords:
            tw = int(draw.textlength(kw_item, font=f_body)) + 28
            if px + tw > w - pad - 28:
                break
            draw.rounded_rectangle((px, py, px + tw, py + 40), radius=18, fill=pal['accent_soft'])
            draw.text((px + 14, py + 6), kw_item, fill=pal['accent'], font=f_body)
            px += tw + 12
        y += kw_height + 24

    # Optional Hippocampus Topics
    if topics:
        draw.rounded_rectangle((pad, y, w - pad, y + topics_height), radius=20, fill=pal['card'], outline=pal['border'], width=2)
        draw.text((pad + 28, y + 18), '话题梳理（海马体记忆摘要）', fill=pal['text'], font=f_sec)
        ty = y + 62
        for t in topics:
            for line in _wrap_text(draw, '• ' + t, f_body, card_w - 64):
                draw.text((pad + 28, ty), line, fill=pal['text'], font=f_body)
                ty += 32
            ty += 8
        y += topics_height + 24

    # Golden Quotes
    draw.rounded_rectangle((pad, y, w - pad, y + quotes_height), radius=20, fill=pal['card'], outline=pal['border'], width=2)
    draw.text((pad + 28, y + 18), '今日发言摘录', fill=pal['text'], font=f_sec)
    qy = y + 66
    if not quote_blocks:
        draw.text((pad + 28, qy), '今日暂无较长文本摘录', fill=pal['muted'], font=f_body)
    else:
        for q, wrapped in quote_blocks:
            draw.text((pad + 28, qy), f"{q['time']} · {q['speaker']}", fill=pal['accent'], font=f_small)
            qy += 28
            for line in wrapped:
                draw.text((pad + 36, qy), line, fill=pal['text'], font=f_body)
                qy += 32
            qy += 14
    y += quotes_height + 20

    draw.text(
        (pad, y),
        f'Generated by Fabula · {datetime.datetime.now().strftime("%Y-%m-%d %H:%M")} · 基于本机真实消息归档',
        fill=pal['muted'],
        font=f_small,
    )

    out = io.BytesIO()
    img.save(out, format='PNG', optimize=True)
    raw = out.getvalue()
    return raw, {'width': w, 'height': total_h, 'bytes': len(raw), 'theme': theme, 'date': stats.get('date', '')}


def render_morning_briefing_poster(
    briefing: dict,
    *,
    group_stats: dict | None = None,
    theme: str = 'newspaper',
) -> tuple[bytes, dict]:
    """Render a readable 1080px PNG morning briefing newspaper poster."""
    pal = THEMES.get(theme, THEMES['newspaper'])
    w = 1080
    pad = 52
    card_w = w - pad * 2
    f_title = _load_font(46, bold=True)
    f_sub = _load_font(22, bold=False)
    f_body = _load_font(23, bold=False)
    f_num = _load_font(23, bold=True)
    f_small = _load_font(18, bold=False)

    items = list(briefing.get('items') or [])[:15]
    scratch = Image.new('RGB', (w, 100))
    sdraw = ImageDraw.Draw(scratch)
    wrapped_items = []
    items_height = 36
    for idx, item in enumerate(items, 1):
        lines = _wrap_text(sdraw, str(item), f_body, card_w - 110)
        wrapped_items.append((idx, lines))
        items_height += len(lines) * 34 + 16
    if not wrapped_items:
        items_height += 64

    tip_text = str(briefing.get('tip') or '').strip()
    tip_lines = _wrap_text(sdraw, f'微语：{tip_text}', f_body, card_w - 64) if tip_text else []
    tip_height = (len(tip_lines) * 32 + 36) if tip_lines else 0
    total_h = 48 + 152 + 24 + items_height + (tip_height + 24 if tip_height else 0) + 72

    img = Image.new('RGB', (w, total_h), pal['bg'])
    draw = ImageDraw.Draw(img)

    y = 48
    draw.rounded_rectangle((pad, y, w - pad, y + 150), radius=22, fill=pal['accent'])
    draw.text((pad + 36, y + 26), '每日 60 秒读懂世界', fill='#FFFFFF', font=f_title)
    meta_parts = [p for p in (briefing.get('date'), briefing.get('weekday'), briefing.get('lunar')) if p]
    if group_stats and group_stats.get('group_name'):
        meta_parts.append(str(group_stats['group_name'])[:16])
    draw.text((pad + 36, y + 96), '  |  '.join(meta_parts) or 'Fabula 每日早报', fill='#FFF5EE', font=f_sub)
    y += 174

    draw.rounded_rectangle((pad, y, w - pad, y + items_height), radius=20, fill=pal['card'], outline=pal['border'], width=2)
    iy = y + 24
    if not wrapped_items:
        draw.text((pad + 32, iy), '暂未获取到今日新闻条目，请检查网络或稍后刷新。', fill=pal['muted'], font=f_body)
    else:
        for idx, lines in wrapped_items:
            draw.rounded_rectangle((pad + 26, iy + 2, pad + 64, iy + 32), radius=10, fill=pal['accent_soft'])
            draw.text((pad + 34 if idx < 10 else pad + 29, iy + 3), str(idx), fill=pal['accent'], font=f_num)
            for line in lines:
                draw.text((pad + 80, iy), line, fill=pal['text'], font=f_body)
                iy += 34
            iy += 14
    y += items_height + 24

    if tip_lines:
        draw.rounded_rectangle((pad, y, w - pad, y + tip_height), radius=18, fill=pal['accent_soft'], outline=pal['border'], width=1)
        ty = y + 18
        for line in tip_lines:
            draw.text((pad + 32, ty), line, fill=pal['accent'], font=f_body)
            ty += 32
        y += tip_height + 24

    draw.text((pad, y), f"Fabula 早报海报 · 数据来自公开 60s 源 · {briefing.get('day_key', '')}", fill=pal['muted'], font=f_small)
    out = io.BytesIO()
    img.save(out, format='PNG', optimize=True)
    raw = out.getvalue()
    return raw, {'width': w, 'height': total_h, 'bytes': len(raw), 'theme': theme, 'date': briefing.get('day_key', '')}


def save_poster(raw: bytes, prefix: str = 'poster') -> Path:
    POSTERS_DIR.mkdir(parents=True, exist_ok=True)
    safe_prefix = re.sub(r'[^a-zA-Z0-9_-]', '_', prefix)[:24] or 'poster'
    name = f'{safe_prefix}-{int(time.time())}-{uuid.uuid4().hex[:8]}.png'
    target = (POSTERS_DIR / name).resolve()
    target.relative_to(POSTERS_DIR.resolve())
    target.write_bytes(raw)
    # Keep recent 60 posters so disk usage stays bounded.
    existing = sorted(POSTERS_DIR.glob('*.png'), key=lambda p: p.stat().st_mtime, reverse=True)
    for stale in existing[60:]:
        stale.unlink(missing_ok=True)
    return target
