"""Per-group web-search quota, cooldown and administrator approval.

Policy: other group members share 10 searches per rolling 60 minutes. The 11th
request starts a 60-minute cooldown. While cooling down, a request is held as a
pending approval and the bot asks the administrator; an approved request is
executed once without resetting the cooldown.
"""
import re
import sqlite3
import threading
import time
from pathlib import Path

from .config import DATA

DEFAULT_PATH = DATA / 'search-policy.sqlite3'
WINDOW_SECONDS = 3600
SEARCH_LIMIT = 10
COOLDOWN_SECONDS = 3600
APPROVAL_TTL = 600

APPROVE = re.compile(r'^(?:可以|行|批准|同意|准了|帮吧|搜吧|没问题|好(?:的)?|ok)(?:[，,。.!！\s]|$)', re.I)
REJECT = re.compile(r'^(?:不行|不可以|不批|拒绝|算了|别搜|不用|不要)(?:[，,。.!！\s]|$)', re.I)

_LOCK = threading.RLock()
_READY = set()


def _connect(path=None):
    target = Path(path or DEFAULT_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(target), timeout=10)
    db.row_factory = sqlite3.Row
    key = str(target.resolve())
    if key not in _READY:
        db.executescript('''
        CREATE TABLE IF NOT EXISTS search_quota(
          group_id TEXT PRIMARY KEY,window_start REAL NOT NULL,count INTEGER NOT NULL,
          cooldown_until REAL NOT NULL DEFAULT 0,updated REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS search_approvals(
          id INTEGER PRIMARY KEY AUTOINCREMENT,group_id TEXT NOT NULL,requester TEXT NOT NULL,
          query TEXT NOT NULL,mid TEXT NOT NULL DEFAULT '',record_id TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL DEFAULT 'pending',created REAL NOT NULL,expires REAL NOT NULL,
          updated REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS search_approvals_pending
          ON search_approvals(group_id,status,expires);
        ''')
        db.commit()
        _READY.add(key)
    return db


def _row(row):
    return {key: row[key] for key in row.keys()} if row is not None else None


def check(group_id, now=None, *, path=None):
    """Count one non-admin search when allowed; otherwise start/keep cooldown."""
    group = str(group_id or '').strip()
    now = float(now or time.time())
    if not group:
        return dict(allowed=False, reason='missing_group', count=0, cooldown_until=0)
    with _LOCK:
        db = _connect(path)
        try:
            row = db.execute('SELECT * FROM search_quota WHERE group_id=?', (group,)).fetchone()
            if row is None:
                db.execute('INSERT INTO search_quota(group_id,window_start,count,cooldown_until,updated) '
                           'VALUES(?,?,?,?,?)', (group, now, 1, 0, now))
                db.commit()
                return dict(allowed=True, reason='', count=1, cooldown_until=0)
            count = int(row['count'])
            window_start = float(row['window_start'])
            cooldown_until = float(row['cooldown_until'])
            if cooldown_until > now:
                return dict(allowed=False, reason='cooldown', count=count,
                            cooldown_until=cooldown_until)
            if now - window_start >= WINDOW_SECONDS:
                count = 0
                window_start = now
                cooldown_until = 0
            if count >= SEARCH_LIMIT:
                cooldown_until = now + COOLDOWN_SECONDS
                db.execute('UPDATE search_quota SET count=?,window_start=?,cooldown_until=?,updated=? '
                           'WHERE group_id=?', (count, window_start, cooldown_until, now, group))
                db.commit()
                return dict(allowed=False, reason='quota', count=count,
                            cooldown_until=cooldown_until)
            count += 1
            db.execute('UPDATE search_quota SET count=?,window_start=?,cooldown_until=?,updated=? '
                       'WHERE group_id=?', (count, window_start, cooldown_until, now, group))
            db.commit()
            return dict(allowed=True, reason='', count=count, cooldown_until=cooldown_until)
        finally:
            db.close()


def latest(group_id, now=None, *, path=None):
    """Return the unexpired pending approval for a group, if any."""
    group = str(group_id or '').strip()
    now = float(now or time.time())
    if not group:
        return None
    with _LOCK:
        db = _connect(path)
        try:
            row = db.execute('''SELECT * FROM search_approvals
                                WHERE group_id=? AND status='pending' AND expires>?
                                ORDER BY id DESC LIMIT 1''', (group, now)).fetchone()
            return _row(row)
        finally:
            db.close()


def request(group_id, requester, query, mid, record_id, now=None, *, path=None):
    """Create one pending approval per group; return the existing one if present."""
    group = str(group_id or '').strip()
    now = float(now or time.time())
    query = str(query or '').strip()[:240]
    existing = latest(group, now, path=path)
    if existing:
        existing['created'] = False
        return existing
    with _LOCK:
        db = _connect(path)
        try:
            cur = db.execute('''INSERT INTO search_approvals
                                (group_id,requester,query,mid,record_id,status,created,expires,updated)
                                VALUES(?,?,?,?,?,'pending',?,?,?)''',
                             (group, str(requester or ''), query, str(mid or ''),
                              str(record_id or ''), now, now + APPROVAL_TTL, now))
            db.commit()
            row = db.execute('SELECT * FROM search_approvals WHERE id=?', (cur.lastrowid,)).fetchone()
            value = _row(row)
            value['created'] = True
            return value
        finally:
            db.close()


def decide(group_id, admin_qq, text, now=None, *, path=None, names=None):
    """Apply an administrator's approve/reject reply to the pending request."""
    group = str(group_id or '').strip()
    now = float(now or time.time())
    pending = latest(group, now, path=path)
    if not pending:
        return None
    value = str(text or '').strip()
    if names is None:
        try:
            from .persona_identity import address_names
            names = address_names()
        except (ImportError, OSError, ValueError):
            names = []
    calls = [str(name).strip() for name in names or () if str(name).strip()]
    if calls:
        value = re.sub(r'^@?(?:(?:' + '|'.join(re.escape(name) for name in calls)
                       + r')[，,:：\s]*)+', '', value, flags=re.I).strip()
    if APPROVE.match(value):
        status = 'approved'
    elif REJECT.match(value):
        status = 'denied'
    else:
        return None
    with _LOCK:
        db = _connect(path)
        try:
            db.execute('UPDATE search_approvals SET status=?,updated=? WHERE id=?',
                       (status, now, pending['id']))
            db.commit()
        finally:
            db.close()
    pending['status'] = status
    pending['admin'] = str(admin_qq or '')
    return pending
