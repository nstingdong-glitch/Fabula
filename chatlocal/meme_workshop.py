"""Offline Pillow meme renderer and server-side, scoped source selection.

The model supplies anonymous speaker labels, never a QQ number, URL or path.
Avatar downloads have a bounded foreground wait and use pinned public TLS
without proxies or redirects. Rendering, previews and fallback need no network.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
from pathlib import Path
import queue
import random
import re
import socket
import threading
import time
from urllib.parse import parse_qs, urlsplit
import uuid

from PIL import Image, ImageDraw, ImageFont, ImageOps

MAX_BYTES = 1536 * 1024
AVATAR_BYTES = 1024 * 1024
AVATAR_CACHE_BYTES = 32 * 1024 * 1024
MAX_FRAMES = 16
MAX_EDGE = 480
EPHEMERAL_KEEP = 40
_DOWNLOAD_SLOTS = threading.BoundedSemaphore(4)
_CACHE_LOCK = threading.RLock()
WORKSHOP_INTENT = re.compile(
    r'摸头|摸摸.{0,12}头|rua|举牌|小黑屋|喜报|悲报|震动|撒花|打\s?call'
    r'|做(?:张|个|一张|一个).{0,6}(?:图|表情)|梗图工坊|p\s?个图|配个字|加上?字', re.I)
TEMPLATES = (
    dict(id='petpet', name='摸头 rua', animated=True, text_required=False),
    dict(id='shake', name='震动 / 地震', animated=True, text_required=False),
    dict(id='cheers', name='撒花 / 打 call', animated=True, text_required=False),
    dict(id='signboard', name='举牌子', animated=False, text_required=True, text_max=24),
    dict(id='prison', name='关小黑屋', animated=False, text_required=False),
    dict(id='caption', name='梗图加字', animated=False, preserves_animation=True, text_required=True),
    dict(id='goodnews', name='经典喜报', animated=False, text_required=True, text_min=4),
    dict(id='badnews', name='经典悲报', animated=False, text_required=True, text_min=4),
)


class WorkshopError(ValueError):
    pass


def text_value(value, limit=36):
    if not isinstance(value, str):
        raise WorkshopError('文案必须是文字。')
    text = re.sub(r'[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]', ' ', value)
    text = ' '.join(text.split())
    if len(text) > limit:
        raise WorkshopError(f'文案最多 {limit} 字，请缩短后再试。')
    return text


def font(size):
    for name in ('msyhbd.ttc', 'msyh.ttc', 'simhei.ttf', 'NotoSansSC-VF.ttf', 'Dengb.ttf'):
        path = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Fonts' / name
        if path.is_file():
            return ImageFont.truetype(str(path), size)
    return ImageFont.load_default(size=size)


def _lines(draw, text, face, width):
    lines, current = [], ''
    for char in text:
        if current and draw.textlength(current + char, font=face) > width:
            lines.append(current)
            current = char
        else:
            current += char
    if current:
        lines.append(current)
    return lines


def _fit_text(image, text, box, *, fill='#302b38', largest=40, stroke=0, stroke_fill='white'):
    draw = ImageDraw.Draw(image)
    left, top, right, bottom = box
    for size in range(largest, 7, -1):
        face = font(size)
        lines = _lines(draw, text, face, right-left-2*stroke-4)
        if len(lines) > 1:
            # Balance short CJK lines so a six-character sign does not leave
            # its last character alone on the second line.
            balanced_width = min(right-left-2*stroke-4,
                                 math.ceil(draw.textlength(text, font=face)/len(lines))+2)
            balanced = _lines(draw, text, face, balanced_width)
            if len(balanced) == len(lines):
                lines = balanced
        line_height = size + max(5, size // 5)
        if len(lines) * line_height <= bottom-top-2*stroke:
            break
    else:
        raise WorkshopError('文案在画布中放不下，请缩短后再试。')
    y = top + (bottom-top-len(lines)*line_height)/2
    for line in lines:
        # Anchor to the actual ink box, including CJK ascent and descenders.
        bbox = draw.textbbox((0, 0), line, font=face, stroke_width=stroke)
        x = left + (right-left-(bbox[2]-bbox[0]))/2 - bbox[0]
        draw.text((x, y-bbox[1]+(line_height-(bbox[3]-bbox[1]))/2), line,
                  font=face, fill=fill, stroke_width=stroke, stroke_fill=stroke_fill)
        y += line_height


def fallback_avatar(label='群友'):
    label = text_value(str(label or '群友')[:24], 24)
    seed = hashlib.sha256(label.encode()).digest()
    image = Image.new('RGB', (320, 320), '#fff8f2')
    draw = ImageDraw.Draw(image)
    for y in range(320):
        ratio = y / 319
        draw.line((0, y, 320, y), fill=(int(240-25*ratio), int(218+15*ratio), int(226+15*ratio)))
    hue = (140+seed[0]//4, 120+seed[1]//4, 150+seed[2]//4)
    draw.ellipse((58, 44, 262, 248), fill='#fffcf8', outline=hue, width=5)
    draw.ellipse((42, 225, 278, 414), fill=hue)
    draw.arc((98, 166, 222, 217), 8, 172, fill=hue, width=5)
    _fit_text(image, label[:1] or '友', (88, 80, 232, 174), fill=hue, largest=70)
    out = io.BytesIO()
    image.save(out, 'PNG')
    return out.getvalue()


def _input_frames(raw):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= 12*1024*1024:
        raise WorkshopError('图片缓存为空或超过 12 MiB。')
    try:
        with Image.open(io.BytesIO(raw)) as source:
            if source.format not in ('PNG', 'JPEG', 'GIF', 'WEBP') or source.width*source.height > 16_000_000:
                raise WorkshopError('素材格式或像素尺寸超出本地工坊限制。')
            count = getattr(source, 'n_frames', 1)
            count = count if count <= MAX_FRAMES else 1
            frames, durations = [], []
            for index in range(count):
                source.seek(index)
                frame = ImageOps.exif_transpose(source).convert('RGBA')
                frame.thumbnail((360, 360), Image.Resampling.LANCZOS)
                frames.append(frame.copy())
                durations.append(max(30, min(400, int(source.info.get('duration') or 80))))
            return frames, durations
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        if isinstance(exc, WorkshopError):
            raise
        raise WorkshopError('无法解码这张图片，请换一张缓存中的图片。') from None


def render_meme(template, text='', source=None, *, sample_label='群友'):
    spec = next((item for item in TEMPLATES if item['id'] == template), None)
    if spec is None:
        raise WorkshopError('未知梗图模板。')
    text = text_value(text, spec.get('text_max', 36))
    if spec['text_required'] and len(text) < spec.get('text_min', 1):
        raise WorkshopError(f"{spec['name']}需要 {spec.get('text_min', 1)}–{spec.get('text_max', 36)} 字文案。")
    source_frames, durations = _input_frames(source or fallback_avatar(sample_label))
    avatar = ImageOps.fit(source_frames[0], (240, 240), method=Image.Resampling.LANCZOS)
    frames = []
    if template in ('petpet', 'shake', 'cheers'):
        edge = 220 if template == 'petpet' else 240
        total = 10 if template == 'petpet' else 8
        for i in range(total):
            phase = 2*math.pi*i/total
            image = Image.new('RGB', (edge, edge), '#fff9f2')
            draw = ImageDraw.Draw(image)
            if template == 'petpet':
                squeeze = (1-math.cos(phase))/2
                width, height = int(158+24*squeeze), int(157-38*squeeze)
                target = avatar.resize((width, height), Image.Resampling.LANCZOS)
                mask = Image.new('L', target.size)
                ImageDraw.Draw(mask).rounded_rectangle((1, 1, width-2, height-2), 44, fill=255)
                x, y = (edge-width)//2, 203-height
                image.paste(target, (x, y), mask)
                # Supersampled hand: wrist, palm and four separate rounded fingers.
                hand = Image.new('RGBA', (440, 220))
                hd = ImageDraw.Draw(hand)
                skin, outline = '#ffdbc0', '#9d6c58'
                hd.rounded_rectangle((242, 34, 461, 96), 24, fill=skin, outline=outline, width=4)
                hd.ellipse((124, 30, 302, 112), fill=skin, outline=outline, width=4)
                for fx, fy in ((119, 62), (142, 82), (167, 91), (193, 91)):
                    hd.rounded_rectangle((fx, fy, fx+36, fy+43), 17, fill=skin, outline=outline, width=3)
                hd.arc((211, 48, 280, 102), 80, 225, fill=outline, width=4)
                image.paste(hand.resize((220, 110), Image.Resampling.LANCZOS),
                            (int(-4+7*math.sin(phase)), int(12+22*squeeze)),
                            hand.resize((220, 110), Image.Resampling.LANCZOS))
            elif template == 'shake':
                rng = random.Random(i+171)
                target = avatar.resize((178, 178), Image.Resampling.LANCZOS).rotate(rng.uniform(-7, 7),
                    Image.Resampling.BICUBIC, expand=True)
                image.paste(target, ((edge-target.width)//2+rng.randint(-9, 9), 9+rng.randint(-8, 8)), target)
                for x, y, dx, dy in ((7, 12, 23, 31), (232, 12, -25, 28), (7, 178, 24, -25), (232, 178, -23, -28)):
                    draw.line((x, y, x+dx, y+dy), fill='#5f455e', width=3+(i%2))
                _fit_text(image, text or '震 撼', (8, 188, 232, 235), largest=30, stroke=1)
            else:
                bounce = int(9*math.sin(phase))
                target = avatar.resize((150, 150), Image.Resampling.LANCZOS)
                mask = Image.new('L', (150, 150)); ImageDraw.Draw(mask).ellipse((0, 0, 149, 149), fill=255)
                image.paste(target, (45, 25+bounce), mask)
                colors = ('#ed6c88', '#e8b84a', '#7ebca3', '#8798de', '#ce8bbd')
                for j in range(24):
                    x = (j*73+13) % 236
                    y = (j*41+i*19) % 182
                    color = colors[j%5]
                    if j%2:
                        draw.regular_polygon((x, y, 4+j%3), 5, rotation=i*13, fill=color)
                    else:
                        draw.line((x, y, x+4, y+8), fill=color, width=3)
                draw.rounded_rectangle((8, 188, 232, 235), 18, fill='#fce4bc')
                _fit_text(image, text or '好 耶！', (14, 190, 226, 234), largest=29)
            frames.append(image)
        durations = [60 if template == 'petpet' else 45 if template == 'shake' else 75]*total
    elif template == 'caption':
        for original in source_frames:
            # Add a separate subtitle strip; neither the image nor text is cropped.
            width = max(240, original.width)
            probe = Image.new('RGB', (width, 120))
            count = len(_lines(ImageDraw.Draw(probe), text, font(24), width-24))
            strip = max(58, min(120, count*31+20))
            max_height = 480-strip
            scaled = ImageOps.contain(original, (360, max_height), Image.Resampling.LANCZOS)
            image = Image.new('RGB', (width, scaled.height+strip), '#fff9f2')
            image.paste(scaled, ((width-scaled.width)//2, 0), scaled)
            ImageDraw.Draw(image).rectangle((0, scaled.height, width, image.height), fill='#25242d')
            _fit_text(image, text, (10, scaled.height+6, width-10, image.height-6), fill='white', largest=24)
            frames.append(image)
    elif template in ('signboard', 'prison'):
        image = Image.new('RGB', (320, 320), '#fbf1e7')
        draw = ImageDraw.Draw(image)
        if template == 'signboard':
            target = avatar.resize((104, 104), Image.Resampling.LANCZOS)
            mask = Image.new('L', target.size); ImageDraw.Draw(mask).ellipse((0, 0, 103, 103), fill=255)
            image.paste(target, (108, 197), mask)
            draw.rounded_rectangle((22, 32, 298, 226), 18, fill='white', outline='#7f668b', width=5)
            draw.ellipse((16, 186, 58, 235), fill='#ffdbc0', outline='#a67869', width=3)
            draw.ellipse((262, 186, 304, 235), fill='#ffdbc0', outline='#a67869', width=3)
            _fit_text(image, text, (48, 52, 272, 197), largest=44)
        else:
            target = ImageOps.fit(avatar, (288, 244), method=Image.Resampling.LANCZOS)
            target = ImageOps.colorize(ImageOps.grayscale(target), '#132235', '#a9adba').convert('RGBA')
            image.paste(target, (16, 24))
            for x in range(-24, 340, 32):
                draw.polygon(((x, 0), (x+17, 0), (x+45, 25), (x+28, 25)), fill='#d0a83d')
            for x in range(34, 310, 44):
                draw.rectangle((x+3, 25, x+14, 267), fill='#161f29')
                draw.rectangle((x, 25, x+5, 267), fill='#a7adb6')
                draw.line((x+1, 25, x+1, 266), fill='#e1e3e5', width=2)
            draw.rectangle((0, 267, 320, 320), fill='#26313e')
            _fit_text(image, '罪名：'+(text or '太可爱了'), (12, 270, 308, 315), fill='#f5e1a5', largest=24)
        frames = [image]
    else:
        good = template == 'goodnews'
        image = Image.new('RGB', (480, 360), '#a52f30' if good else '#cad1d8')
        draw = ImageDraw.Draw(image)
        if good:
            for angle in range(0, 360, 20):
                points = [(240, 170)] + [(240+650*math.cos(math.radians(a)), 170+650*math.sin(math.radians(a)))
                                        for a in (angle, angle+7)]
                draw.polygon(points, fill='#c64939')
        draw.rounded_rectangle((14, 14, 466, 346), 8, outline='#e9c36c' if good else '#738091', width=5)
        draw.rectangle((25, 25, 455, 335), outline='#e9c36c' if good else '#738091', width=1)
        draw.rounded_rectangle((40, 42, 440, 318), 14, fill='#fff0c6' if good else '#e8edf0')
        _fit_text(image, '喜报' if good else '悲报', (50, 48, 430, 138), fill='#bb2b2d' if good else '#465368', largest=72)
        draw.line((80, 147, 400, 147), fill='#d9aa50' if good else '#a0adba', width=2)
        _fit_text(image, text, (64, 166, 416, 301), fill='#9d302c' if good else '#38465b', largest=39)
        frames = [image]
    out = io.BytesIO()
    animated = len(frames) > 1
    if animated:
        frames[0].save(out, 'GIF', save_all=True, append_images=frames[1:], loop=0,
                       duration=durations, disposal=2, optimize=False)
    else:
        frames[0].save(out, 'PNG', optimize=True)
    raw = out.getvalue()
    from .sticker_packs import inspect_bytes
    from .mcp_chat_media import pixels
    info = inspect_bytes(raw)
    pixels(raw)
    if len(raw) > MAX_BYTES or max(frames[0].size) > MAX_EDGE or info['frames'] > MAX_FRAMES:
        raise WorkshopError('生成作品超出工坊限制，未保存或发送。')
    if template == 'petpet' and len(raw) >= 450*1024:
        raise WorkshopError('摸头动图超过体积限制。')
    return raw, dict(template=template, format='GIF' if animated else 'PNG',
                     mime='image/gif' if animated else 'image/png', bytes=len(raw),
                     frames=info['frames'], width=frames[0].width, height=frames[0].height)


def validate_avatar_url(url):
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or not re.fullmatch(r'q[1-4]?\.qlogo\.cn', parsed.netloc)
            or parsed.path != '/g' or parsed.fragment):
        raise WorkshopError('头像来源只允许 QQ 官方头像 HTTPS 地址。')
    query = parse_qs(parsed.query)
    if (set(query) != {'b', 'nk', 's'} or query['b'] != ['qq'] or query['s'] != ['640']
            or len(query['nk']) != 1 or not re.fullmatch(r'[0-9]{5,20}', query['nk'][0])):
        raise WorkshopError('头像地址参数无效。')
    return parsed


def fetch_avatar(qq):
    from .web_reader import PinnedHTTPS, connect_any, public_destination
    url = f'https://q1.qlogo.cn/g?b=qq&nk={qq}&s=640'
    validate_avatar_url(url)
    started = time.monotonic()
    target, host, addresses = public_destination(url, timeout=3.5)

    class DirectPinnedHTTPS(PinnedHTTPS):
        def connect(self):
            raw = socket.create_connection((self.address, 443), self.timeout)
            try:
                self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
            except BaseException:
                raw.close()
                raise

    parsed = validate_avatar_url(target)
    conn = connect_any(host, addresses, max(.1, 3.5-(time.monotonic()-started)), DirectPinnedHTTPS)
    try:
        conn.request('GET', parsed.path+'?'+parsed.query, headers={'Accept': 'image/*', 'Connection': 'close'})
        response = conn.getresponse()
        # All redirects are refused, including redirects to other public sites.
        if response.status != 200:
            raise WorkshopError('头像服务暂时不可用。')
        if int(response.getheader('Content-Length') or 0) > AVATAR_BYTES:
            raise WorkshopError('头像文件过大。')
        raw = response.read(AVATAR_BYTES+1)
        if len(raw) > AVATAR_BYTES:
            raise WorkshopError('头像文件过大。')
        return raw
    finally:
        conn.close()


def _bounded_fetch(fetcher, qq):
    if not _DOWNLOAD_SLOTS.acquire(blocking=False):
        return None
    result = queue.Queue(maxsize=1)
    def run():
        try:
            result.put(fetcher(qq))
        except Exception:
            result.put(None)
        finally:
            _DOWNLOAD_SLOTS.release()
    threading.Thread(target=run, name='meme-avatar', daemon=True).start()
    try:
        return result.get(timeout=3.6)
    except queue.Empty:
        return None


def avatar_bytes(root, qq, label, *, fetcher=None, now=None):
    if not re.fullmatch(r'[0-9]{5,20}', str(qq)):
        return fallback_avatar(label), True
    now = time.time() if now is None else float(now)
    root = Path(root) / 'meme-workshop' / 'avatar-cache'
    path = root / (hashlib.sha256(str(qq).encode()).hexdigest()+'.png')
    try:
        with _CACHE_LOCK:
            if (path.resolve() == path and path.is_file() and path.stat().st_size <= AVATAR_BYTES
                    and 0 <= now-path.stat().st_mtime < 86400):
                raw = path.read_bytes()
                _input_frames(raw)
                return raw, False
    except (OSError, ValueError):
        pass
    raw = _bounded_fetch(fetcher or fetch_avatar, str(qq))
    try:
        if not isinstance(raw, bytes) or len(raw) > AVATAR_BYTES:
            raise WorkshopError('头像未取得。')
        frames, _ = _input_frames(raw)
        image = ImageOps.fit(frames[0], (320, 320), method=Image.Resampling.LANCZOS)
        out = io.BytesIO(); image.save(out, 'PNG'); raw = out.getvalue()
        with _CACHE_LOCK:
            if root.resolve() != root:
                raise WorkshopError('头像缓存位置已变化。')
            root.mkdir(parents=True, exist_ok=True)
            temp = root / (uuid.uuid4().hex+'.tmp')
            try:
                temp.write_bytes(raw); os.replace(temp, path); os.utime(path, (now, now))
            finally:
                temp.unlink(missing_ok=True)
            used = 0
            for item in sorted(root.glob('*.png'), key=lambda p:p.stat().st_mtime, reverse=True):
                used += item.stat().st_size
                if used > AVATAR_CACHE_BYTES or now-item.stat().st_mtime >= 86400:
                    item.unlink(missing_ok=True)
        return raw, False
    except (OSError, ValueError):
        return fallback_avatar(label), True


def resolve_target(adapter, event, target='sender'):
    target = text_value(target or 'sender', 40)
    bot = str(adapter.ctrl.c['bot_qq'])
    directory = getattr(event, 'speaker_directory', {}) or {}
    names = ('self', '星糖', getattr(adapter, 'current_name', lambda:'')())
    if target in names:
        return bot, getattr(adapter, 'current_name', lambda:'自己')()
    ats = list(dict.fromkeys(str(q) for q in getattr(event, 'at_users', ()) if str(q) != bot))
    if target in ('sender', '@', 'at'):
        if len(ats) == 1:
            return ats[0], '群友'
        if target != 'sender':
            raise WorkshopError('当前 @ 目标不唯一，请使用群友X指明。')
        return str(event.user), getattr(event, 'nickname', '') or '群友'
    if target.isdigit():
        raise WorkshopError('请使用群友X、展示名、self 或 sender，不接受 QQ 号。')
    if target in directory:
        return str(directory[target]['qq']), str(directory[target].get('name') or target)
    found = [item for item in directory.values() if item.get('name') == target]
    if len(found) == 1:
        return str(found[0]['qq']), target
    if len(found) > 1:
        raise WorkshopError('这个展示名有重名，请使用本轮的群友X指明对象。')
    raise WorkshopError('找不到这个近期发言人，请使用群友X、self 或 sender。')


def resolve_meme_source(adapter, event, args):
    source = args.get('source_image', 'auto')
    if source not in ('auto', 'avatar', 'quoted', 'recent'):
        raise WorkshopError('素材类型无效。')
    grant = adapter.grant(event); row = adapter.row(event, grant)
    adapter.guard(grant, row['id'], 'read_chat_image', adapter.ctrl.stopping)
    candidates = list(getattr(event, 'image_source_candidates', ()) or ())
    if source == 'quoted':
        candidates = [x for x in candidates if str(x['message_id']) in event.reply_ids]
    elif source == 'recent':
        candidates = candidates[-1:]
    elif source == 'auto':
        if args.get('target_speaker') or getattr(event, 'at_users', ()):
            candidates = []
        else:
            current = [x for x in candidates if str(x['message_id']) == event.mid]
            quoted = [x for x in candidates if str(x['message_id']) in event.reply_ids]
            candidates = current or quoted
    else:
        candidates = []
    if candidates:
        if len(candidates) != 1:
            raise WorkshopError('有多张素材，请原生引用唯一的一张图片。')
        choice = candidates[0]
        with adapter.media.access.connect() as db:
            valid = db.execute('SELECT 1 FROM controller_image_sources WHERE session_id=? '
                'AND conversation_id=? AND message_id=? AND asset_id=? AND valid=1',
                (row['id'], row['conversation_id'], str(choice['message_id']), choice['asset_id'])).fetchone()
        if not valid:
            raise WorkshopError('图片不属于本轮会话，或原消息已撤回。')
        asset = adapter.media.asset(row['id'], choice['asset_id'])
        if asset['origin'].startswith('video-frame:'):
            raise WorkshopError('视频关键帧不能用作梗图素材。')
        raw = adapter.media.cached(asset['digest'])
        if raw is None:
            raise WorkshopError('图片尚未缓存或缓存已过期，请重新发送该图片。')
        return raw, dict(source='chat_image', fallback=False)
    if source in ('quoted', 'recent') or args.get('template') == 'caption':
        raise WorkshopError('没有可用的聊天图片缓存，请发一张图或原生引用图片。')
    qq, label = resolve_target(adapter, event, args.get('target_speaker') or 'sender')
    raw, fallback = avatar_bytes(adapter.media.access.path.parent, qq, label,
        fetcher=getattr(adapter.ctrl, 'avatar_fetcher', None))
    return raw, dict(source='avatar', fallback=fallback)
