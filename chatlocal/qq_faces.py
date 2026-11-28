"""QQ system face / super-emoji catalog helper backed by SnowLuma's sys-face-catalog.json."""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path

from .config import ROOT

_LOCK = threading.Lock()
_CATALOG: dict | None = None

# Minimal offline fallback for tests that stage chatlocal without components/snowluma/data.
_FALLBACK_FACES = {
    '4': '得意', '5': '流泪', '14': '微笑', '20': '偷笑', '21': '可爱',
    '76': '赞', '79': '握手', '97': '擦汗', '98': '抠鼻', '99': '鼓掌',
    '100': '糗大了', '101': '坏笑', '106': '委屈', '109': '左哼哼',
    '111': '可怜', '175': '鹅心', '176': '小纠结', '178': '斜眼笑',
    '182': '笑哭', '212': '托腮', '265': '辣眼睛', '277': '狗头',
    '285': '摸鱼', '297': '拜谢', '307': '哇', '311': '打call',
    '318': '崇拜', '319': '比心', '320': '庆祝', '324': '吃糖',
    '326': '生气', '337': '花朵脸', '339': '舔屏', '344': '怨种',
}

_PROTECTED_TOKENS = frozenset((
    '图片', '视频', '动画表情', '表情', '语音', '分享链接', '聊天记录',
    '图片和视频', '引用非文本消息', '回复',
))


def _normalize_name(raw: str) -> str:
    name = str(raw or '').strip()
    if name.startswith('/'):
        name = name[1:]
    return name.strip()[:24]


def _catalog_path() -> Path:
    return Path(__file__).resolve().parents[1] / 'components' / 'snowluma' / 'data' / 'sys-face-catalog.json'


def load_catalog() -> dict:
    global _CATALOG
    with _LOCK:
        if _CATALOG is not None:
            return _CATALOG
        id_to_name = dict(_FALLBACK_FACES)
        name_to_id: dict[str, str] = {}
        for fid, fname in _FALLBACK_FACES.items():
            name_to_id.setdefault(fname.casefold(), fid)

        for candidate in (_catalog_path(), Path(ROOT) / 'components' / 'snowluma' / 'data' / 'sys-face-catalog.json'):
            if not candidate.is_file():
                continue
            try:
                raw = json.loads(candidate.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            packs = raw.get('packs') if isinstance(raw, dict) else None
            if isinstance(packs, list):
                for pack in packs:
                    if not isinstance(pack, dict):
                        continue
                    for item in pack.get('emojis') or ():
                        if not isinstance(item, dict):
                            continue
                        fid = str(item.get('qSid') or '').strip()
                        if not fid or not fid.isdigit():
                            continue
                        name = _normalize_name(item.get('qDes') or '')
                        if name:
                            id_to_name[fid] = name
                            name_to_id.setdefault(name.casefold(), fid)
                        for alias in item.get('emojiNameAlias') or ():
                            al = _normalize_name(alias)
                            if al:
                                name_to_id.setdefault(al.casefold(), fid)
                break

        for alias, target_id in (('狗头', '277'), ('doge', '277'), ('dog', '277')):
            name_to_id.setdefault(alias.casefold(), target_id)

        _CATALOG = {'id_to_name': id_to_name, 'name_to_id': name_to_id}
        return _CATALOG


def face_label(face_id: str | int, segment_data: dict | None = None) -> str:
    fid = str(face_id or '').strip()
    if not fid:
        return '[QQ表情]'
    cat = load_catalog()
    name = cat['id_to_name'].get(fid, '')
    if not name and isinstance(segment_data, dict):
        raw = segment_data.get('raw') if isinstance(segment_data.get('raw'), dict) else {}
        name = _normalize_name(raw.get('faceText') or segment_data.get('text') or '')
    return f'[QQ表情:{name}]' if name else f'[QQ表情#{fid}]'


def resolve_face_id(token: str) -> str | None:
    s = str(token or '').strip()
    if not s or s in _PROTECTED_TOKENS:
        return None
    cat = load_catalog()
    if s.isdigit():
        return s if s in cat['id_to_name'] or 0 <= int(s) <= 999 else None
    norm = _normalize_name(s).casefold()
    return cat['name_to_id'].get(norm)


_FACE_TOKEN_RE = re.compile(r'\[(?:QQ表情|face|Face)\s*[:：#]\s*([^\[\]]{1,24})\]|\[([^\[\]/\s]{1,12})\]')


def split_text_and_faces(text: str, *, max_faces: int = 3) -> list[dict]:
    """Split text containing explicit `[QQ表情:狗头]` / `[face:277]` / known `[狗头]` into OneBot segments."""
    src = str(text or '')
    if not src:
        return []
    segments: list[dict] = []
    pos = 0
    face_count = 0
    for m in _FACE_TOKEN_RE.finditer(src):
        explicit = m.group(1)
        bracket = m.group(2)
        token = explicit if explicit is not None else bracket
        # Keep non-face brackets literal unless explicitly tagged as QQ表情/face or matched in catalog.
        fid = resolve_face_id(token)
        if not fid or (explicit is None and token in _PROTECTED_TOKENS):
            continue
        if explicit is None and token not in load_catalog()['name_to_id'] and token.casefold() not in load_catalog()['name_to_id']:
            continue
        if face_count >= max_faces:
            continue
        if m.start() > pos:
            segments.append({'type': 'text', 'data': {'text': src[pos:m.start()]}})
        segments.append({'type': 'face', 'data': {'id': str(fid)}})
        face_count += 1
        pos = m.end()
    if pos < len(src):
        segments.append({'type': 'text', 'data': {'text': src[pos:]}})
    if not segments:
        segments.append({'type': 'text', 'data': {'text': src}})
    return segments
