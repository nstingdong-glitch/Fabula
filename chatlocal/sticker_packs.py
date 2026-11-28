"""Open-source meme pack importer (ChineseBQB / ZIP / Folder), starter pack & auto-steal.

Integrates cleanly with StickerLibrary, perceptual hash deduplication, and vector indexing
so imported memes are immediately searchable without overflowing prompts or disk.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .mcp_sticker_library import SHARED_ACCOUNT, SHARED_GRANT_ID
from .sticker_vision_index import (
    compute_hashes,
    find_near_duplicates,
    index_sticker_bytes,
    is_sticker_like_dimensions,
    update_sticker_semantic_vector,
)

SUPPORTED_EXTS = {'.png', '.jpg', '.jpeg', '.gif', '.webp'}


def inspect_bytes(raw: bytes) -> dict:
    """Validate and measure raw image bytes cleanly via Pillow without re-encoding."""
    with Image.open(io.BytesIO(raw)) as img:
        fmt = str(img.format or '').upper()
        if fmt not in ('PNG', 'JPEG', 'GIF', 'WEBP'):
            raise ValueError(f'unsupported_format:{fmt}')
        width, height = img.size
        frames = int(getattr(img, 'n_frames', 1) or 1)
    return {'format': fmt, 'width': int(width), 'height': int(height), 'frames': frames}
MAX_IMAGE_BYTES = 6 * 1024 * 1024
MAX_ZIP_TOTAL_BYTES = 128 * 1024 * 1024

_EMOTION_KEYWORDS = {
    '开心': ('开心', '高兴', '快乐', '哈哈', '笑', '撒花', '喜', '欢呼', '比心', '可爱'),
    '震惊': ('震惊', '惊', '吓', '离谱', '呆', 'wc', '卧槽', '惊讶'),
    '无语': ('无语', '沉默', '懵', '摊手', '问号', '流汗', '尴尬', '发呆'),
    '委屈': ('委屈', '难过', '哭', '泪', '伤心', '心碎', 'emo'),
    '生气': ('生气', '怒', '愤怒', '拳头', '打你', '哼', '烦躁'),
    '摸鱼': ('摸鱼', '打工', '下班', '上班', '加班', '摆烂', '躺平'),
    '困倦': ('困', '睡', '晚安', '早安', '哈欠', '熬夜'),
    '认可': ('赞', '点赞', '收到', 'ok', '好', '棒', '强', '牛', '没问题'),
    '好奇': ('观察', '吃瓜', '盯', '偷看', '围观', '路过'),
}

_STARTER_SPECS = (
    ('点赞认可.png', '举起大拇指真诚点赞的小可爱表情', '认可', ['点赞', '认可', '厉害', '棒'], '👍 干得漂亮！', '#FFF3DF', '#D96B27', '#2B1F18'),
    ('摸鱼中.png', '端着奶茶悠闲摸鱼划水的打工人表情', '摸鱼', ['摸鱼', '划水', '打工', '放松'], '🐟 正在摸鱼...', '#E8F4F8', '#2A7B9B', '#1C2C33'),
    ('震惊猫猫.png', '瞳孔地震张大嘴的震惊猫猫头表情', '震惊', ['震惊', '离谱', '猫猫', '惊讶'], '⁉️ 真的假的？', '#FDECEF', '#C73E59', '#301920'),
    ('暗中观察.png', '从角落探出半个脑袋暗中观察的吃瓜表情', '好奇', ['暗中观察', '吃瓜', '围观', '偷看'], '👀 暗中观察', '#EFF5EA', '#3F7D43', '#1D291E'),
    ('开心撒花.png', '两眼放光开心转圈撒花的庆祝表情', '开心', ['开心', '撒花', '庆祝', '快乐'], '✨ 好耶撒花！', '#FFF5E8', '#E06D3B', '#331F16'),
    ('无语摊手.png', '面无表情豆豆眼摊手的无语吐槽表情', '无语', ['无语', '摊手', '沉默', '尴尬'], '🫠 这合理吗', '#F2F0F7', '#5E548E', '#242030'),
    ('收到没问题.png', '认真敬礼表示收到安排的响应表情', '认可', ['收到', 'OK', '没问题', '了解'], '👌 收到！没问题', '#EBF7F0', '#1B7F5A', '#152B22'),
    ('晚安困了.png', '抱着枕头眯眼打哈欠准备睡觉的晚安表情', '困倦', ['晚安', '困了', '睡觉', '熬夜'], '🌙 困困…晚安', '#EAEEF8', '#3F5BA9', '#192136'),
)


def find_cjk_font(size: int = 24) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        Path(r'C:\Windows\Fonts\msyhbd.ttc'),
        Path(r'C:\Windows\Fonts\msyh.ttc'),
        Path(r'C:\Windows\Fonts\simhei.ttf'),
        Path(r'C:\Windows\Fonts\simsun.ttc'),
        Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'),
    ]
    for path in candidates:
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _render_starter_png(caption: str, bg: str, accent: str, fg: str, filename: str) -> bytes:
    w, h = 320, 320
    img = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Give each starter meme a distinct composition/silhouette so pHash dedup stays >8 bits apart.
    if '暗中观察' in filename:
        draw.rounded_rectangle((8, 8, w - 8, h - 8), radius=24, fill='#233D2C', outline=accent, width=6)
        draw.rectangle((18, 22, w - 18, 130), fill=bg)
        cx, cy = 228, 128
        draw.ellipse((cx - 56, cy - 54, cx + 56, cy + 54), fill='#FFFFFF', outline=fg, width=5)
        draw.polygon([(cx - 42, cy - 34), (cx - 28, cy - 72), (cx - 8, cy - 46)], fill='#FFFFFF', outline=fg)
        draw.polygon([(cx + 42, cy - 34), (cx + 28, cy - 72), (cx + 8, cy - 46)], fill='#FFFFFF', outline=fg)
        draw.ellipse((cx - 28, cy - 12, cx - 10, cy + 8), fill=fg)
        draw.ellipse((cx + 8, cy - 12, cx + 26, cy + 8), fill=fg)
        draw.rectangle((18, 130, w - 18, 198), fill=accent)
        banner_box = (22, 224, w - 22, 290)
    elif '晚安' in filename:
        draw.rounded_rectangle((8, 8, w - 8, h - 8), radius=36, fill='#1B2340', outline='#89A2F5', width=6)
        draw.ellipse((206, 26, 286, 106), fill='#FFE380')
        draw.ellipse((226, 20, 298, 92), fill='#1B2340')
        for sx, sy in ((46, 52), (88, 34), (54, 114), (112, 76)):
            draw.ellipse((sx - 5, sy - 5, sx + 5, sy + 5), fill='#FFE380')
        cx, cy = 122, 146
        draw.ellipse((cx - 64, cy - 58, cx + 64, cy + 58), fill='#FFFFFF', outline='#0F1426', width=5)
        draw.arc((cx - 34, cy - 10, cx - 8, cy + 8), start=180, end=360, fill='#0F1426', width=4)
        draw.arc((cx + 8, cy - 10, cx + 34, cy + 8), start=180, end=360, fill='#0F1426', width=4)
        draw.ellipse((cx - 7, cy + 16, cx + 7, cy + 28), fill=accent)
        banner_box = (22, 226, w - 22, 292)
    elif '摸鱼' in filename:
        draw.rounded_rectangle((8, 8, w - 8, h - 8), radius=36, fill=bg, outline=accent, width=6)
        for stripe_y in range(36, 210, 32):
            draw.rectangle((18, stripe_y, w - 18, stripe_y + 12), fill='#CBE6EF')
        cx, cy = 104, 152
        draw.ellipse((cx - 58, cy - 54, cx + 58, cy + 54), fill='#FFFFFF', outline=fg, width=5)
        draw.ellipse((202, 92, 288, 170), fill=accent, outline=fg, width=4)
        draw.polygon([(276, 130), (304, 102), (304, 158)], fill=accent)
        draw.ellipse((cx - 26, cy - 12, cx - 10, cy + 4), fill=fg)
        draw.ellipse((cx + 8, cy - 12, cx + 24, cy + 4), fill=fg)
        draw.arc((cx - 14, cy + 8, cx + 14, cy + 26), start=0, end=180, fill=accent, width=4)
        banner_box = (22, 224, w - 22, 290)
    elif '点赞' in filename:
        draw.rounded_rectangle((8, 8, w - 8, h - 8), radius=36, fill=bg, outline=accent, width=6)
        # Top banner + huge left accent block for distinctive DCT silhouette
        draw.rectangle((22, 104, 96, 290), fill='#FAD5B8', outline=accent, width=4)
        cx, cy = 204, 198
        draw.ellipse((cx - 64, cy - 60, cx + 64, cy + 60), fill='#FFFFFF', outline=fg, width=5)
        draw.polygon([(cx - 48, cy - 36), (cx - 34, cy - 78), (cx - 12, cy - 52)], fill='#FFFFFF', outline=fg)
        draw.polygon([(cx + 48, cy - 36), (cx + 34, cy - 78), (cx + 12, cy - 52)], fill='#FFFFFF', outline=fg)
        draw.ellipse((cx - 28, cy - 14, cx - 12, cy + 4), fill=fg)
        draw.ellipse((cx + 12, cy - 14, cx + 28, cy + 4), fill=fg)
        draw.arc((cx - 18, cy + 10, cx + 18, cy + 32), start=0, end=180, fill=accent, width=5)
        banner_box = (22, 24, w - 22, 88)
    elif '收到' in filename:
        draw.rounded_rectangle((8, 8, w - 8, h - 8), radius=36, fill=bg, outline=accent, width=6)
        draw.polygon([(w // 2, 24), (w - 34, 62), (w - 48, 178), (w // 2, 212), (48, 178), (34, 62)], fill=accent)
        draw.line((106, 126, 146, 166, 218, 86), fill='#FFFFFF', width=14)
        banner_box = (22, 224, w - 22, 290)
    elif '开心' in filename:
        draw.rounded_rectangle((8, 8, w - 8, h - 8), radius=36, fill=bg, outline=accent, width=6)
        for bx, by, br, bc in ((52, 56, 22, '#FF8C42'), (266, 62, 24, '#FFD166'), (46, 176, 18, '#F25F5C'), (274, 170, 20, '#FF8C42')):
            draw.ellipse((bx - br, by - br, bx + br, by + br), fill=bc)
        cx, cy = w // 2, 126
        draw.ellipse((cx - 66, cy - 60, cx + 66, cy + 60), fill='#FFFFFF', outline=fg, width=5)
        draw.polygon([(cx - 52, cy - 36), (cx - 42, cy - 82), (cx - 14, cy - 52)], fill='#FFFFFF', outline=fg)
        draw.polygon([(cx + 52, cy - 36), (cx + 42, cy - 82), (cx + 14, cy - 52)], fill='#FFFFFF', outline=fg)
        draw.arc((cx - 34, cy - 16, cx - 10, cy + 8), start=0, end=180, fill=fg, width=5)
        draw.arc((cx + 10, cy - 16, cx + 34, cy + 8), start=0, end=180, fill=fg, width=5)
        draw.chord((cx - 22, cy + 4, cx + 22, cy + 36), start=0, end=180, fill=accent)
        banner_box = (22, 224, w - 22, 290)
    elif '无语' in filename:
        draw.rounded_rectangle((8, 8, w - 8, h - 8), radius=36, fill='#D9D5E6', outline=accent, width=6)
        draw.polygon([(14, 14), (w - 14, 14), (14, h - 14)], fill=bg)
        cx, cy = w // 2, 130
        draw.rounded_rectangle((cx - 72, cy - 56, cx + 72, cy + 56), radius=26, fill='#FFFFFF', outline=fg, width=5)
        draw.line((cx - 38, cy - 8, cx - 12, cy - 8), fill=fg, width=6)
        draw.line((cx + 12, cy - 8, cx + 38, cy - 8), fill=fg, width=6)
        draw.line((cx - 18, cy + 24, cx + 18, cy + 24), fill=fg, width=5)
        banner_box = (22, 224, w - 22, 290)
    else:
        # 震惊 / fallback starburst layout
        draw.rounded_rectangle((8, 8, w - 8, h - 8), radius=36, fill='#3B1722', outline=accent, width=6)
        draw.polygon([(160, 18), (220, 62), (288, 42), (254, 114), (296, 178), (214, 198), (160, 222), (106, 198), (24, 178), (66, 114), (32, 42), (100, 62)], fill=bg)
        cx, cy = w // 2, 128
        draw.ellipse((cx - 64, cy - 58, cx + 64, cy + 58), fill='#FFFFFF', outline=fg, width=5)
        draw.ellipse((cx - 34, cy - 18, cx - 10, cy + 8), outline=fg, width=5)
        draw.ellipse((cx + 10, cy - 18, cx + 34, cy + 8), outline=fg, width=5)
        draw.ellipse((cx - 14, cy + 14, cx + 14, cy + 44), fill=accent)
        banner_box = (22, 224, w - 22, 290)

    clean_text = re.sub(r'^[^\w\u4e00-\u9fff]+', '', caption).strip() or caption
    font = find_cjk_font(28)
    box = draw.textbbox((0, 0), clean_text, font=font)
    tw = box[2] - box[0]
    tx = max(18, (w - tw) // 2)
    draw.rounded_rectangle(banner_box, radius=18, fill=accent)
    draw.text((tx, banner_box[1] + 14), clean_text, fill='#FFFFFF', font=font)

    out = io.BytesIO()
    img.save(out, format='PNG', optimize=True)
    return out.getvalue()


def parse_chinesebqb_filename(rel_path: str) -> dict:
    """Infer readable Chinese meme description, emotion & tags from ChineseBQB-style paths."""
    parts = [p for p in Path(rel_path).parts if p and p not in ('.', '..')]
    stem = Path(rel_path).stem
    category = parts[-2] if len(parts) >= 2 else ''
    category = re.sub(r'^\d{2,5}[_-]?', '', category).strip('_- ')
    label = re.sub(r'^\d{2,6}[_-]?', '', stem).strip('_- ')
    # Skip meaningless purely hex/UUID stems when deciding readiness.
    meaningful = bool(label and not re.fullmatch(r'[0-9a-fA-F_-]{12,}', label))
    raw_tokens = [t.strip() for t in re.split(r'[\s_+｜|,，/]+', f'{category} {label}') if t.strip()]
    tags = list(dict.fromkeys(t[:20] for t in raw_tokens if len(t) >= 1))[:6]

    haystack = f'{category} {label}'.casefold()
    emotion = ''
    for emo, words in _EMOTION_KEYWORDS.items():
        if any(w in haystack for w in words):
            emotion = emo
            break

    if meaningful:
        desc = f'{category}：{label}' if category and category != label else label
    elif category:
        desc = f'{category} 表情图'
    else:
        desc = ''

    return {
        'filename': Path(rel_path).name[:180],
        'category': category[:60],
        'label': label[:120],
        'meaningful': meaningful,
        'description': desc[:120],
        'emotion': emotion[:40],
        'tags': tags,
        'usage': f'适合表达“{emotion or (tags[0] if tags else "日常接话")}”场景' if (emotion or tags) else '',
    }


def compress_static_sticker_to_webp(raw: bytes, *, min_bytes: int = 120 * 1024) -> tuple[bytes, str]:
    """Losslessly or cleanly convert oversized static raster stickers to WebP for new imports.

    Never touches animated GIF/APNG/WebP frames or existing files already on disk.
    Returns ``(new_bytes, 'webp')`` only when WebP saves at least 15% space.
    """
    if not raw or len(raw) < min_bytes:
        return raw, ''
    try:
        with Image.open(io.BytesIO(raw)) as im:
            fmt = str(im.format or '').upper()
            frames = int(getattr(im, 'n_frames', 1) or 1)
            if frames > 1 or getattr(im, 'is_animated', False) or fmt == 'WEBP':
                return raw, ''
            if fmt not in ('PNG', 'JPEG', 'BMP'):
                return raw, ''
            target = im if im.mode in ('RGBA', 'RGB') else im.convert('RGBA')
            buf = io.BytesIO()
            target.save(buf, format='WEBP', lossless=True, method=4)
            candidate = buf.getvalue()
            if len(candidate) >= len(raw) * 0.85:
                buf = io.BytesIO()
                target.save(buf, format='WEBP', quality=90, method=4)
                candidate = buf.getvalue()
            if 0 < len(candidate) < len(raw) * 0.85:
                return candidate, 'webp'
    except (OSError, ValueError):
        pass
    return raw, ''


def _import_single_bytes(
    library,
    grant: dict,
    row: dict,
    raw: bytes,
    rel_name: str,
    *,
    meta: dict | None = None,
    max_hamming: int = 5,
    ready: bool = True,
) -> dict:
    if not (0 < len(raw) <= MAX_IMAGE_BYTES):
        return {'state': 'skipped_size', 'filename': rel_name}
    raw, converted_ext = compress_static_sticker_to_webp(raw)
    if converted_ext == 'webp' and not rel_name.lower().endswith('.webp'):
        rel_name = str(Path(rel_name).with_suffix('.webp'))
    try:
        info = inspect_bytes(raw)
    except (OSError, ValueError):
        return {'state': 'skipped_invalid', 'filename': rel_name}

    sha = hashlib.sha256(raw).hexdigest()
    existing = library.find(grant, row, sha)
    if existing and existing.get('local_bytes', 0) > 0:
        return {'state': 'duplicate_sha', 'digest': sha, 'filename': rel_name}

    hashes = compute_hashes(raw)
    near = find_near_duplicates(library.access, hashes['phash'], max_distance=max_hamming, exclude_digest=sha)
    if near:
        return {
            'state': 'duplicate_phash',
            'digest': sha,
            'duplicate_of': near[0]['digest'],
            'distance': near[0]['distance'],
            'filename': rel_name,
        }

    parsed = dict(meta) if meta else parse_chinesebqb_filename(rel_name)
    if converted_ext == 'webp' and parsed.get('filename') and not str(parsed['filename']).lower().endswith('.webp'):
        parsed['filename'] = str(Path(str(parsed['filename'])).with_suffix('.webp'))
    sem = {
        'description': parsed.get('description') or '',
        'emotion': parsed.get('emotion') or '',
        'tags': list(parsed.get('tags') or [])[:6],
        'usage': parsed.get('usage') or '',
        'avoid': '',
        'uncertainty': not bool(ready and parsed.get('description')),
        'pack_source': parsed.get('pack_source') or 'pack_import',
    }
    info_dict = {
        'format': info['format'],
        'width': info['width'],
        'height': info['height'],
        'frames': info['frames'],
        'bytes': len(raw),
        'manual_filename': parsed['filename'],
        'phash': hashes['phash'],
        'dhash': hashes['dhash'],
    }
    asset = {
        'ref': 'pack:' + parsed['filename'][:60],
        'origin': parsed.get('pack_source') or 'pack_import',
    }
    if not library.remember(grant, row, asset, raw, info_dict):
        return {'state': 'skipped_limit', 'note': '本地表情库已达 2000 条上限', 'filename': rel_name}
    db_item = library.find(grant, row, sha)
    if not db_item:
        return {'state': 'skipped_limit', 'note': '本地表情写入失败', 'filename': rel_name}
    pinned = library.pin(grant, row, db_item, raw)
    if pinned.get('state') != 'SAVED':
        return {'state': 'skipped_limit', 'note': pinned.get('note', ''), 'filename': rel_name}

    if sem['description'] and not sem['uncertainty']:
        now = time.time()
        with library.access.connect() as db:
            has_notes = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_sticker_notes'"
            ).fetchone()
            if has_notes:
                db.execute(
                    'INSERT OR REPLACE INTO chat_sticker_notes VALUES(?,?,?,?,?,?)',
                    (SHARED_GRANT_ID, SHARED_ACCOUNT, sha, sem['description'], json.dumps(sem['tags'], ensure_ascii=False), now),
                )
            db.execute(
                'UPDATE sticker_library SET semantic=?, ready=1, updated=? WHERE grant_id=? AND digest=?',
                (json.dumps(sem, ensure_ascii=False), now, SHARED_GRANT_ID, sha),
            )
            db.execute('DELETE FROM sticker_terms WHERE grant_id=? AND digest=?', (SHARED_GRANT_ID, sha))
            from .mcp_sticker_library import terms
            word_list = terms(' '.join([sem['description'], sem['emotion'], sem['usage'], *sem['tags']]))
            db.executemany(
                'INSERT OR IGNORE INTO sticker_terms VALUES(?,?,?,?)',
                [(SHARED_GRANT_ID, SHARED_ACCOUNT, w, sha) for w in word_list],
            )
    index_sticker_bytes(
        library.access,
        sha,
        raw,
        semantic_text=f"{sem['description']} {sem['emotion']} {' '.join(sem['tags'])} {parsed['filename']}",
    )
    update_sticker_semantic_vector(library.access, sha, sem, filename=parsed['filename'])
    return {'state': 'imported', 'digest': sha, 'filename': parsed['filename'], 'phash': hashes['phash']}


def install_starter_pack(library, grant: dict | None = None, row: dict | None = None) -> dict:
    """Install built-in high-contrast starter Chinese memes with ready semantics."""
    grant = grant or {'id': SHARED_GRANT_ID}
    row = row or {'conversation_id': 'shared:starter_pack'}
    counts = {'imported': 0, 'duplicate_sha': 0, 'duplicate_phash': 0, 'skipped': 0}
    imported_files = []
    for filename, desc, emotion, tags, caption, bg, accent, fg in _STARTER_SPECS:
        raw = _render_starter_png(caption, bg, accent, fg, filename)
        res = _import_single_bytes(
            library,
            grant,
            row,
            raw,
            filename,
            meta={
                'filename': filename,
                'description': desc,
                'emotion': emotion,
                'tags': tags,
                'usage': f'表达{emotion}或群聊互动接梗时发送',
                'pack_source': 'fabula_starter_pack',
            },
            ready=True,
        )
        st = res['state']
        if st in counts:
            counts[st] += 1
        else:
            counts['skipped'] += 1
        if st == 'imported':
            imported_files.append(filename)
    return {'ok': True, 'pack': 'fabula_starter_v1', 'imported_files': imported_files, **counts}


def import_folder(
    library,
    folder_path: str | Path,
    *,
    grant: dict | None = None,
    row: dict | None = None,
    max_files: int = 300,
    max_hamming: int = 5,
    recursive: bool = True,
) -> dict:
    """Safely import a local meme folder (including nested ChineseBQB categories)."""
    root = Path(folder_path).resolve()
    if not root.is_dir():
        raise ValueError(f'目录不存在：{folder_path}')
    grant = grant or {'id': SHARED_GRANT_ID}
    row = row or {'conversation_id': f'pack:{root.name}'}

    files: list[Path] = []
    if recursive:
        for cur, dirs, names in os.walk(root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not d.startswith('.') and not (Path(cur) / d).is_symlink())
            for name in sorted(names):
                p = Path(cur) / name
                if p.suffix.lower() in SUPPORTED_EXTS and not p.is_symlink():
                    files.append(p)
    else:
        for p in sorted(root.iterdir()):
            if p.is_file() and not p.is_symlink() and p.suffix.lower() in SUPPORTED_EXTS:
                files.append(p)

    counts = {'imported': 0, 'duplicate_sha': 0, 'duplicate_phash': 0, 'skipped': 0}
    samples = []
    for p in files[: max(1, min(int(max_files), 1000))]:
        try:
            resolved = p.resolve()
            resolved.relative_to(root)
            raw = resolved.read_bytes()
        except (OSError, ValueError):
            counts['skipped'] += 1
            continue
        rel = str(resolved.relative_to(root))
        parsed = parse_chinesebqb_filename(rel)
        parsed['pack_source'] = f'folder:{root.name}'
        res = _import_single_bytes(
            library,
            grant,
            row,
            raw,
            rel,
            meta=parsed,
            max_hamming=max_hamming,
            ready=parsed['meaningful'],
        )
        st = res['state']
        if st in counts:
            counts[st] += 1
        else:
            counts['skipped'] += 1
        if st == 'imported' and len(samples) < 20:
            samples.append(res['filename'])
        if st == 'skipped_limit':
            break
    return {
        'ok': True,
        'source': str(root),
        'discovered': len(files),
        'processed': min(len(files), max(1, min(int(max_files), 1000))),
        'samples': samples,
        **counts,
    }


def import_zip(
    library,
    zip_path: str | Path,
    *,
    grant: dict | None = None,
    row: dict | None = None,
    max_files: int = 300,
    max_hamming: int = 5,
) -> dict:
    """Safely import a ZIP meme archive (zip-slip & zip-bomb guarded)."""
    zpath = Path(zip_path).resolve()
    if not zpath.is_file():
        raise ValueError(f'压缩包不存在：{zip_path}')
    grant = grant or {'id': SHARED_GRANT_ID}
    row = row or {'conversation_id': f'pack:{zpath.stem}'}

    counts = {'imported': 0, 'duplicate_sha': 0, 'duplicate_phash': 0, 'skipped': 0}
    total_read = 0
    processed = 0
    samples = []

    with zipfile.ZipFile(zpath, 'r') as zf:
        members = [
            m for m in zf.infolist()
            if not m.is_dir()
            and Path(m.filename).suffix.lower() in SUPPORTED_EXTS
            and '..' not in Path(m.filename).parts
            and not m.filename.startswith(('/', '\\'))
        ]
        for member in members[: max(1, min(int(max_files), 1000))]:
            if member.file_size <= 0 or member.file_size > MAX_IMAGE_BYTES:
                counts['skipped'] += 1
                continue
            total_read += member.file_size
            if total_read > MAX_ZIP_TOTAL_BYTES:
                break
            raw = zf.read(member.filename)
            processed += 1
            parsed = parse_chinesebqb_filename(member.filename)
            parsed['pack_source'] = f'zip:{zpath.name}'
            res = _import_single_bytes(
                library,
                grant,
                row,
                raw,
                member.filename,
                meta=parsed,
                max_hamming=max_hamming,
                ready=parsed['meaningful'],
            )
            st = res['state']
            if st in counts:
                counts[st] += 1
            else:
                counts['skipped'] += 1
            if st == 'imported' and len(samples) < 20:
                samples.append(res['filename'])
            if st == 'skipped_limit':
                break
    return {
        'ok': True,
        'source': str(zpath),
        'discovered': len(members),
        'processed': processed,
        'samples': samples,
        **counts,
    }


def evaluate_auto_steal(
    library,
    raw: bytes,
    *,
    is_mface: bool = False,
    context_text: str = '',
    max_hamming: int = 5,
) -> dict:
    """Decide whether an inbound chat image/mface should be auto-collected ("偷图").

    Rejects large screenshots/photos and perceptually duplicate memes, while proposing
    lightweight context/OCR metadata for unique sticker candidates.
    """
    if not (0 < len(raw) <= MAX_IMAGE_BYTES):
        return {'collect': False, 'reason': 'size_out_of_range'}
    try:
        info = inspect_bytes(raw)
    except (OSError, ValueError):
        return {'collect': False, 'reason': 'invalid_image'}

    if not is_mface:
        ok_dim, dim_reason = is_sticker_like_dimensions(info['width'], info['height'], info['frames'])
        if not ok_dim:
            return {'collect': False, 'reason': dim_reason, 'info': info}

    sha = hashlib.sha256(raw).hexdigest()
    hashes = compute_hashes(raw)
    with library.access.connect() as db:
        exists = db.execute(
            'SELECT digest FROM sticker_library WHERE grant_id=? AND digest=? AND local_bytes>0',
            (SHARED_GRANT_ID, sha),
        ).fetchone()
    if exists:
        return {
            'collect': False,
            'reason': 'duplicate_sha',
            'duplicate_of': sha,
            'distance': 0,
            'phash': hashes['phash'],
        }
    near = find_near_duplicates(library.access, hashes['phash'], max_distance=max_hamming, exclude_digest=sha)
    if near:
        return {
            'collect': False,
            'reason': 'duplicate_phash',
            'duplicate_of': near[0]['digest'],
            'distance': near[0]['distance'],
            'phash': hashes['phash'],
        }

    mood = ''
    for emo, words in _EMOTION_KEYWORDS.items():
        if context_text and any(w in context_text.casefold() for w in words):
            mood = emo
            break
    return {
        'collect': True,
        'reason': 'unique_mface' if is_mface else 'unique_sticker_image',
        'digest': sha,
        'phash': hashes['phash'],
        'dhash': hashes['dhash'],
        'suggested_emotion': mood,
        'info': info,
    }


def _clean_steal_context(text: str) -> str:
    cleaned = re.sub(r'\[(?:图片|动画表情|表情|视频|语音|文件|分享链接)\]|\[QQ表情:[^\]]*\]', ' ', str(text or ''))
    return ' '.join(cleaned.split())[:60]


def steal_inbound_sticker(
    library,
    raw: bytes,
    *,
    is_mface: bool = False,
    context_text: str = '',
    ocr_text: str = '',
    run_ocr: bool = False,
    source_id: str = '',
    max_hamming: int = 5,
) -> dict:
    """Evaluate, optionally WebP-compress, and persist one unique inbound sticker into local library."""
    clean_ctx = _clean_steal_context(context_text)
    verdict = evaluate_auto_steal(
        library, raw, is_mface=is_mface, context_text=clean_ctx, max_hamming=max_hamming,
    )
    if not verdict.get('collect'):
        return dict(verdict, imported=False)
    ocr_clean = ' '.join(str(ocr_text or '').split())[:60]
    if not ocr_clean and run_ocr:
        try:
            from . import vision
            ocr_res = vision.ocr_frames([raw]) or {}
            ocr_clean = ' '.join(str(ocr_res.get('ocr') or '').split())[:60]
        except Exception:
            ocr_clean = ''
    if len(re.sub(r'\s+', '', ocr_clean)) > 26:
        return dict(verdict, collect=False, imported=False, reason='dense_text_screenshot', ocr_text=ocr_clean)
    mood = verdict.get('suggested_emotion') or ''
    if not mood and ocr_clean:
        for emo, words in _EMOTION_KEYWORDS.items():
            if any(w in ocr_clean.casefold() for w in words):
                mood = emo
                break
    info = verdict.get('info') or {}
    is_anim = info.get('frames', 1) > 1
    label = mood or ('动态' if is_anim else '群友')
    label_word = label if label.endswith('表情') else f'{label}表情'
    ext = 'gif' if info.get('format') == 'GIF' else ('webp' if info.get('format') == 'WEBP' else 'png')
    short_ocr = re.sub(r'[^\w\u4e00-\u9fff]+', '', ocr_clean)[:10]
    tag_slug = f'{label}-{short_ocr}' if short_ocr else label
    fname = f'群聊偷图-{tag_slug}-{verdict["digest"][:8]}.{ext}'
    parts = [f'从群聊自动收藏的{label_word}']
    if ocr_clean:
        parts.append(f'画面文字：“{ocr_clean}”')
    if clean_ctx:
        parts.append(f'（语境：{clean_ctx[:28]}）')
    desc = '，'.join(parts[:2]) + (parts[2] if len(parts) > 2 else '')
    desc = desc[:120]
    ocr_tags = [t for t in re.split(r'[\s,，。！？!?~～、/]+', ocr_clean) if 1 <= len(t) <= 10][:3]
    tags = list(dict.fromkeys([t for t in (mood, *ocr_tags, '自动收藏', '群聊表情') if t]))[:6]
    meta = {
        'filename': fname,
        'description': desc,
        'emotion': mood or label_word,
        'tags': tags,
        'usage': f'{mood}、接梗或附和群友时使用' if mood else (f'回应“{short_ocr}”或日常斗图接梗时使用' if short_ocr else '群聊接梗或日常斗图时使用'),
        'pack_source': 'auto_steal:' + (source_id[:24] if source_id else 'group'),
    }
    res = _import_single_bytes(
        library,
        {'id': SHARED_GRANT_ID},
        {'conversation_id': 'shared:auto_steal'},
        raw,
        fname,
        meta=meta,
        max_hamming=max_hamming,
        ready=True,
    )
    return dict(res, imported=(res.get('state') == 'imported'), suggested_emotion=mood, ocr_text=ocr_clean)
