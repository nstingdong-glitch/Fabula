"""SillyTavern Character Card v1/v2/v3 PNG & JSON parser -> Fabula Markdown converter.

Supports:
- PNG chunks ``ccv3`` (v3) and ``chara`` (v2/v1) in ``tEXt``, ``iTXt`` and ``zTXt``.
- Standalone JSON character card files (v1 flat, ``chara_card_v2``, ``chara_card_v3``).
- Embedded ``character_book`` Lorebook extraction into structured Markdown sections,
  kept strictly within Fabula's 64 KiB persona file limit.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import struct
import zlib
from pathlib import Path

from PIL import Image

PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
MAX_UPLOAD_BYTES = 16 * 1024 * 1024
MAX_CARD_BYTES = 64 * 1024
RESERVED_IDS = {'behavior', 'readme'}


def _extract_png_text_chunks(raw: bytes) -> dict[str, str]:
    found: dict[str, str] = {}
    # Fast path via Pillow metadata
    try:
        with Image.open(io.BytesIO(raw)) as im:
            for k, v in (im.info or {}).items():
                if isinstance(k, str) and isinstance(v, (str, bytes)):
                    found[k.lower()] = v.decode('utf-8', errors='replace') if isinstance(v, bytes) else v
    except Exception:
        pass

    # Explicit PNG chunk scanner for zTXt / iTXt / tEXt (guaranteed v3 ccv3 fidelity).
    if raw.startswith(PNG_SIGNATURE):
        pos = 8
        total = len(raw)
        while pos + 12 <= total:
            length = struct.unpack('>I', raw[pos:pos + 4])[0]
            ctype = raw[pos + 4:pos + 8]
            data_start = pos + 8
            data_end = data_start + length
            if data_end + 4 > total:
                break
            chunk = raw[data_start:data_end]
            pos = data_end + 4
            if ctype == b'tEXt' and b'\x00' in chunk:
                key_b, val_b = chunk.split(b'\x00', 1)
                key = key_b.decode('latin-1', errors='replace').lower()
                found[key] = val_b.decode('latin-1', errors='replace')
            elif ctype == b'zTXt' and b'\x00' in chunk:
                key_b, rest = chunk.split(b'\x00', 1)
                if len(rest) >= 2 and rest[0] == 0:
                    try:
                        val = zlib.decompress(rest[1:]).decode('utf-8', errors='replace')
                        found[key_b.decode('latin-1', errors='replace').lower()] = val
                    except zlib.error:
                        pass
            elif ctype == b'iTXt' and b'\x00' in chunk:
                key_b, rest = chunk.split(b'\x00', 1)
                if len(rest) >= 2:
                    comp_flag = rest[0]
                    after = rest[2:]
                    parts = after.split(b'\x00', 2)
                    if len(parts) == 3:
                        text_bytes = parts[2]
                        if comp_flag == 1:
                            try:
                                text_bytes = zlib.decompress(text_bytes)
                            except zlib.error:
                                text_bytes = b''
                        if text_bytes:
                            found[key_b.decode('latin-1', errors='replace').lower()] = text_bytes.decode('utf-8', errors='replace')
            if ctype == b'IEND':
                break
    return found


def _decode_b64_json(text: str) -> dict:
    raw = re.sub(r'\s+', '', str(text or ''))
    if not raw:
        raise ValueError('角色卡元数据为空。')
    padded = raw + '=' * (-len(raw) % 4)
    decoded = base64.b64decode(padded, validate=False)
    obj = json.loads(decoded.decode('utf-8'))
    if not isinstance(obj, dict):
        raise ValueError('角色卡 JSON 顶层必须是对象。')
    return obj


def _normalize_card(payload: dict) -> tuple[str, dict]:
    spec = str(payload.get('spec') or '').strip()
    if spec in ('chara_card_v2', 'chara_card_v3') or isinstance(payload.get('data'), dict):
        data = dict(payload.get('data') or {})
        version = 'v3' if 'v3' in spec else 'v2'
    else:
        data = dict(payload)
        version = 'v1'

    name = str(data.get('name') or payload.get('name') or '').strip()
    if not name:
        raise ValueError('角色卡缺少 name 字段，无法导入。')

    book_raw = data.get('character_book') or payload.get('character_book')
    entries = []
    if isinstance(book_raw, dict):
        raw_entries = book_raw.get('entries') or []
        if isinstance(raw_entries, dict):
            raw_entries = list(raw_entries.values())
        for item in raw_entries:
            if not isinstance(item, dict):
                continue
            if item.get('enabled', True) is False:
                continue
            content = str(item.get('content') or '').strip()
            if not content:
                continue
            keys = [str(k).strip() for k in (item.get('keys') or []) if str(k).strip()]
            sec = [str(k).strip() for k in (item.get('secondary_keys') or []) if str(k).strip()]
            entries.append({
                'name': str(item.get('name') or item.get('comment') or '')[:80],
                'keys': keys[:8],
                'secondary_keys': sec[:6],
                'content': content,
            })

    return version, {
        'name': name[:60],
        'description': str(data.get('description') or '').strip(),
        'personality': str(data.get('personality') or '').strip(),
        'scenario': str(data.get('scenario') or '').strip(),
        'first_mes': str(data.get('first_mes') or '').strip(),
        'mes_example': str(data.get('mes_example') or '').strip(),
        'system_prompt': str(data.get('system_prompt') or '').strip(),
        'post_history_instructions': str(data.get('post_history_instructions') or '').strip(),
        'creator_notes': str(data.get('creator_notes') or data.get('creatorcomment') or '').strip(),
        'tags': [str(t).strip() for t in (data.get('tags') or []) if str(t).strip()][:16],
        'creator': str(data.get('creator') or '').strip()[:80],
        'lorebook_entries': entries,
    }


def _safe_persona_id(preferred: str, name: str, filename: str, digest_seed: str) -> str:
    candidate = str(preferred or '').strip()
    if not candidate and filename:
        candidate = Path(filename).stem
    if not candidate:
        candidate = name
    # Preserve CJK or ASCII characters while obeying PersonaAdmin filename checks.
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', '_', candidate).strip('. ')
    if not cleaned or cleaned.lower() in RESERVED_IDS:
        cleaned = 'st_card_' + hashlib.sha256(digest_seed.encode('utf-8')).hexdigest()[:8]
    return cleaned[:72]


def _render_markdown(card: dict, version: str) -> tuple[str, bool]:
    name = card['name']
    replace_char = lambda s: str(s or '').replace('{{char}}', name).replace('{{CHAR}}', name)
    parts = [f'# {name}']
    meta_bits = [f'SillyTavern {version.upper()} 导入']
    if card['creator']:
        meta_bits.append(f"作者：{card['creator']}")
    if card['tags']:
        meta_bits.append('标签：' + '、'.join(card['tags'][:8]))
    parts.append('> ' + ' · '.join(meta_bits))

    sections = [
        ('角色设定与描述', card['description']),
        ('性格特征', card['personality']),
        ('系统补充设定', card['system_prompt']),
        ('当前情景背景', card['scenario']),
        ('群聊交流与回复原则', card['post_history_instructions']),
        ('示例开场 / 语气参考', card['first_mes']),
        ('对话示例', card['mes_example']),
        ('作者备注', card['creator_notes']),
    ]
    for title, body in sections:
        text = replace_char(body).strip()
        if text:
            parts.append(f'## {title}\n{text}')

    if card['lorebook_entries']:
        lore_lines = ['## 世界书设定（Lorebook）']
        for idx, entry in enumerate(card['lorebook_entries'][:32], 1):
            label = entry['name'] or f'条目 {idx}'
            keys = '、'.join(entry['keys']) if entry['keys'] else '通用触发'
            lore_lines.append(f"### {label}（关键词：{keys}）\n{replace_char(entry['content'])}")
        parts.append('\n\n'.join(lore_lines))

    markdown = '\n\n'.join(parts).strip() + '\n'
    truncated = False
    max_target = MAX_CARD_BYTES - 256
    if len(markdown.encode('utf-8')) > max_target:
        truncated = True
        # Trim down gracefully at UTF-8 char boundary while adding a clear notice.
        suffix = '\n\n> [注] 原 SillyTavern 角色卡/世界书内容超过 64 KiB 上限，已自动截断尾部示例或词条。\n'
        budget = max_target - len(suffix.encode('utf-8'))
        encoded = markdown.encode('utf-8')[:budget]
        markdown = encoded.decode('utf-8', errors='ignore').rstrip() + suffix
    return markdown, truncated


def parse_character_card(raw: bytes, *, filename: str = '', preferred_id: str = '') -> dict:
    """Parse SillyTavern PNG (v2/v3) or JSON character card bytes into Fabula persona format."""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise ValueError('上传文件为空。')
    raw = bytes(raw)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError('角色卡文件超过 16 MiB 上限。')

    source_kind = 'json'
    payload = None
    if raw.startswith(PNG_SIGNATURE) or Path(filename).suffix.lower() == '.png':
        source_kind = 'png'
        chunks = _extract_png_text_chunks(raw)
        encoded = chunks.get('ccv3') or chunks.get('chara')
        if not encoded:
            raise ValueError('该 PNG 中未检测到 SillyTavern ccv3/chara 角色卡元数据块。')
        payload = _decode_b64_json(encoded)
    else:
        try:
            payload = json.loads(raw.decode('utf-8-sig'))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError(f'无法解析角色卡 JSON：{exc}') from None
        if not isinstance(payload, dict):
            raise ValueError('角色卡 JSON 必须是一个对象。')

    version, card = _normalize_card(payload)
    markdown, truncated = _render_markdown(card, version)
    suggested_id = _safe_persona_id(preferred_id, card['name'], filename, raw[:256].hex())
    return {
        'id': suggested_id,
        'name': card['name'],
        'spec_version': version,
        'source_kind': source_kind,
        'content': markdown,
        'lorebook_count': len(card['lorebook_entries']),
        'tags': card['tags'],
        'truncated': truncated,
    }
