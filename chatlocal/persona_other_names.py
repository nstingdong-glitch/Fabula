"""Per-persona "other names" list to prevent claiming calls aimed at other bots/members.

When a group message calls one of these names and does not address this bot,
the controller suppresses unsolicited claims/continuations and labels the message
as "在叫别人" in conversation context.
"""
import json
import re
import sqlite3
import threading
import time
from pathlib import Path

from .config import DATA

DEFAULT_PATH = DATA / 'admin.sqlite3'
DEFAULT_OTHER_NAMES = (
    '哈基米', '哈基咪', '双子', '大肥鱼', '小肥鱼', '肥肥',
    'GPT', 'Claude', '格萝克', 'grok', '豆包', '哈吉米', 'GLM', '嘎喇嘛',
)
MAX_NAME_CHARS = 24
MAX_NAMES = 60
_CACHE_SECONDS = 5.0
_READY = set()
LOCK = threading.RLock()
_CACHE = {}


def _connect(path=None):
    target = Path(path or DEFAULT_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(target), timeout=10)
    db.row_factory = sqlite3.Row
    key = str(target.resolve())
    if key not in _READY:
        db.executescript('''
        CREATE TABLE IF NOT EXISTS persona_other_names (
            persona_id TEXT PRIMARY KEY,
            names_json TEXT NOT NULL,
            updated_at REAL NOT NULL
        );
        ''')
        db.commit()
        _READY.add(key)
    return db


def invalidate(persona_id=None):
    """Clear cached other-names snapshots after writes."""
    with LOCK:
        if persona_id is None:
            _CACHE.clear()
        else:
            pid = str(persona_id or '').strip()
            for key in [k for k in _CACHE if k[1] == pid]:
                _CACHE.pop(key, None)


def clean_name_item(value):
    """Normalize one name chip; return '' when empty or unsafe."""
    text = str(value or '').strip()
    text = text.strip('"\'“”‘’「」『』')
    text = re.sub(r'\s+', ' ', text)
    if not text or len(text) > MAX_NAME_CHARS:
        return ''
    if re.search(r'[\r\n\x00-\x1f\x7f]|https?://', text, re.I):
        return ''
    return text


def clean_other_names(values, *, strict=False):
    """Validate and deduplicate (case-insensitively) an iterable of other names."""
    if values is None:
        return []
    if not isinstance(values, (list, tuple)):
        raise ValueError('别人的名字必须是数组。')
    out = []
    seen = set()
    for raw in values:
        if not isinstance(raw, str):
            if strict:
                raise ValueError('名字列表里的每一项都必须是文本。')
            continue
        item = clean_name_item(raw)
        if not item:
            if strict and str(raw or '').strip():
                raise ValueError(f'“{str(raw).strip()[:16]}”过长或包含非法字符（最多 {MAX_NAME_CHARS} 字）。')
            continue
        folded = item.casefold()
        if folded in seen:
            continue
        seen.add(folded)
        out.append(item)
        if len(out) >= MAX_NAMES:
            if strict and len(values) > MAX_NAMES:
                raise ValueError(f'最多保存 {MAX_NAMES} 个名字。')
            break
    return out


def default_other_names(self_name=''):
    """Return initial default other-bot names, omitting the card's own role name."""
    self_folded = str(self_name or '').strip().casefold()
    return [
        name for name in DEFAULT_OTHER_NAMES
        if not self_folded or name.casefold() != self_folded
    ]


def _self_name_for(persona_id, directory=None):
    try:
        from . import mcp_chat_prompts as prompts
        from .persona_identity import name_from_prompt
        base = Path(directory) if directory is not None else prompts.ROOT
        path = base / (str(persona_id) + '.md')
        if path.is_file():
            text = path.read_text(encoding='utf-8-sig')
            return name_from_prompt(text, '')
    except (ImportError, OSError, ValueError, TypeError):
        pass
    return ''


def get_other_names(persona_id, *, path=None, directory=None, self_name=''):
    """Read a persona card's configured other-names list (cached briefly)."""
    pid = str(persona_id or '').strip()
    if not pid:
        return dict(persona_id='', names=[], customized=False, updated_at=None)
    db_key = str(Path(path or DEFAULT_PATH).resolve())
    now = time.monotonic()
    with LOCK:
        cached = _CACHE.get((db_key, pid))
        if cached and now - cached['at'] < _CACHE_SECONDS:
            return dict(cached['data'], names=list(cached['data']['names']))
        db = _connect(path)
        try:
            row = db.execute(
                'SELECT names_json, updated_at FROM persona_other_names WHERE persona_id=?',
                (pid,),
            ).fetchone()
        finally:
            db.close()
        if row is not None:
            try:
                parsed = clean_other_names(json.loads(row['names_json']))
            except (ValueError, TypeError):
                parsed = []
            data = dict(
                persona_id=pid,
                names=parsed,
                customized=True,
                updated_at=float(row['updated_at']),
            )
        else:
            own = self_name or _self_name_for(pid, directory=directory)
            data = dict(
                persona_id=pid,
                names=default_other_names(own),
                customized=False,
                updated_at=None,
            )
        _CACHE[(db_key, pid)] = {'at': now, 'data': dict(data, names=list(data['names']))}
        return dict(data, names=list(data['names']))


def save_other_names(persona_id, names, *, path=None):
    """Persist one persona card's other-names list to admin.sqlite3."""
    pid = str(persona_id or '').strip()
    if not pid:
        raise ValueError('人格 ID 不能为空。')
    cleaned = clean_other_names(names, strict=True)
    now = time.time()
    payload = json.dumps(cleaned, ensure_ascii=False)
    with LOCK:
        db = _connect(path)
        try:
            db.execute('BEGIN IMMEDIATE')
            db.execute(
                '''INSERT INTO persona_other_names(persona_id, names_json, updated_at)
                   VALUES(?,?,?)
                   ON CONFLICT(persona_id) DO UPDATE SET
                   names_json=excluded.names_json, updated_at=excluded.updated_at''',
                (pid, payload, now),
            )
            db.commit()
        finally:
            db.close()
        invalidate(pid)
    return dict(persona_id=pid, names=cleaned, customized=True, updated_at=now)


def copy_other_names(source_id, target_ids, names=None, *, path=None, directory=None):
    """Copy a list of other names from source card to all other persona cards."""
    src = str(source_id or '').strip()
    if not src:
        raise ValueError('源人格 ID 不能为空。')
    if names is None:
        resolved = get_other_names(src, path=path, directory=directory)['names']
    else:
        resolved = clean_other_names(names, strict=True)
    targets = [str(t).strip() for t in (target_ids or ()) if str(t).strip() and str(t).strip() != src]
    now = time.time()
    payload = json.dumps(resolved, ensure_ascii=False)
    with LOCK:
        db = _connect(path)
        try:
            db.execute('BEGIN IMMEDIATE')
            for tid in targets:
                db.execute(
                    '''INSERT INTO persona_other_names(persona_id, names_json, updated_at)
                       VALUES(?,?,?)
                       ON CONFLICT(persona_id) DO UPDATE SET
                       names_json=excluded.names_json, updated_at=excluded.updated_at''',
                    (tid, payload, now),
                )
            db.commit()
        finally:
            db.close()
        for tid in targets:
            invalidate(tid)
    return dict(source_id=src, names=resolved, copied_to=targets, count=len(targets), updated_at=now)


def delete_other_names(persona_id, *, path=None):
    """Delete stored other names when a persona card is removed."""
    pid = str(persona_id or '').strip()
    if not pid:
        return
    with LOCK:
        db = _connect(path)
        try:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM persona_other_names WHERE persona_id=?', (pid,))
            db.commit()
        finally:
            db.close()
        invalidate(pid)


def duplicate_other_names(source_id, new_id, *, path=None, directory=None):
    """Preserve customized other names when duplicating a persona card."""
    state = get_other_names(source_id, path=path, directory=directory)
    if state.get('customized'):
        save_other_names(new_id, state['names'], path=path)
