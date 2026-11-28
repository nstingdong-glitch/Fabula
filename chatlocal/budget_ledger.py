"""Token budget policy, top-ups and reservation primitives.

This module owns control rows only; it is not a second usage ledger. Actual and
pending usage still come from UsageView's persisted run records. Reserved
tokens are counted only from real reservation rows, and no model call path is
wired to reserve here, so an unproduced reservation stays zero instead of being
invented.
"""
import hashlib
import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
from pathlib import Path

from .normalize import TZ
from . import budget_time
from .usage_view import UsageView

CONTRACT_VERSION = '1.2'
DEFAULT_DAILY_TOKENS = 1_000_000
MAX_DAILY_TOKENS = 1_000_000_000_000
MAX_TOPUP_TOKENS = 1_000_000_000
RESERVATION_STATES = ('RESERVED', 'COMMITTED', 'RELEASED', 'EXPIRED')


class BudgetError(ValueError):
    """Machine-readable error mapped to an HTTP status by the route layer."""

    def __init__(self, code, message, *, status=400, **extra):
        super().__init__(message)
        self.code, self.status, self.extra = code, status, extra


def iso(ts):
    return datetime.fromtimestamp(float(ts), TZ).isoformat(timespec='seconds')


def window(now=None):
    """Unbound helper; a live ledger always uses its persisted calendar."""
    return budget_time.natural_window(time.time() if now is None else now,budget_time.system_timezone())


def _integer(value, *, low, high, field):
    if type(value) is not int or not low <= value <= high:
        raise BudgetError('invalid_argument', f'{field} 必须是 {low}–{high} 之间的整数。',
                          field=field)
    return value


def _text(value, *, field, limit, required=False):
    if value is None and not required:
        return ''
    if not isinstance(value, str):
        raise BudgetError('invalid_argument', f'{field} 必须是字符串。', field=field)
    value = value.strip()
    if required and not value:
        raise BudgetError('invalid_argument', f'{field} 不能为空。', field=field)
    if len(value) > limit:
        raise BudgetError('invalid_argument', f'{field} 不能超过 {limit} 个字符。', field=field)
    return value


class BudgetLedger:
    def __init__(self, access, *, usage=None, clock=time.time, path=None):
        self.access = access
        self.usage = usage or UsageView()
        self.clock = clock
        self.path = Path(path or access.path)
        self._lock = threading.RLock()
        self._ensure()

    def window(self, now=None):
        with self._read() as db:
            return budget_time.window(db, float(self.clock() if now is None else now))

    def iso(self, ts):
        return datetime.fromtimestamp(float(ts), budget_time.zone(self.policy()['timezone'])).isoformat(timespec='seconds')

    # ---- storage ---------------------------------------------------------
    @contextmanager
    def _write(self):
        with self._lock, self.access.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            yield db

    @contextmanager
    def _read(self):
        with self._lock, self.access.connect() as db:
            yield db

    def _ensure(self):
        with self._lock, self.access.connect() as db:
            existed = db.execute("SELECT 1 FROM sqlite_master WHERE name='budget_policy'").fetchone() is not None
            db.executescript('''
                CREATE TABLE IF NOT EXISTS budget_policy(
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    daily_tokens INTEGER NOT NULL DEFAULT 0,
                    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
                    auto_topup INTEGER NOT NULL DEFAULT 0,
                    revision INTEGER NOT NULL DEFAULT 1,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS budget_topups(
                    idempotency_key TEXT PRIMARY KEY,
                    window_start REAL NOT NULL,
                    amount_tokens INTEGER NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    revision INTEGER NOT NULL,
                    at REAL NOT NULL,
                    result TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS budget_reservations(
                    id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    task_id TEXT NOT NULL DEFAULT '',
                    call_id TEXT NOT NULL DEFAULT '',
                    window_start REAL NOT NULL,
                    estimated_tokens INTEGER NOT NULL,
                    committed_tokens INTEGER NOT NULL DEFAULT 0,
                    state TEXT NOT NULL,
                    created REAL NOT NULL,
                    updated REAL NOT NULL,
                    expires_at REAL NOT NULL DEFAULT 0,
                    detail TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS budget_res_state
                    ON budget_reservations(window_start,state);
                CREATE UNIQUE INDEX IF NOT EXISTS budget_res_call
                    ON budget_reservations(call_id) WHERE call_id<>'';
            ''')
            # New databases start with the documented daily default. INSERT OR
            # IGNORE deliberately leaves an existing row alone, including a 0
            # chosen by the operator, so startup never silently rewrites policy.
            db.execute('INSERT OR IGNORE INTO budget_policy(id,daily_tokens,timezone,auto_topup,revision,updated_at) '
                       'VALUES(1,?,?,0,1,?)',
                       (DEFAULT_DAILY_TOKENS, budget_time.system_timezone(), float(self.clock())))
            old = self._policy(db)['timezone']
            budget_time.ensure(db, float(self.clock()), old, existed)

    @staticmethod
    def _policy(db):
        row = db.execute('SELECT daily_tokens,timezone,auto_topup,revision,updated_at '
                         'FROM budget_policy WHERE id=1').fetchone()
        if row is None:
            raise BudgetError('budget_unavailable', '预算策略尚未初始化。', status=503)
        return dict(daily_tokens=int(row['daily_tokens']), timezone=str(row['timezone']),
                    auto_topup=bool(row['auto_topup']), revision=int(row['revision']),
                    updated_at=float(row['updated_at']))

    def policy(self):
        with self._read() as db:
            return self._policy(db)

    # ---- policy write ----------------------------------------------------
    def set_policy(self, body):
        if not isinstance(body, dict):
            raise BudgetError('invalid_argument', '请求体必须是对象。')
        unknown = set(body) - {'daily_tokens', 'expected_revision', 'timezone', 'auto_topup'}
        if unknown:
            raise BudgetError('invalid_argument', f'不支持的字段：{", ".join(sorted(unknown))}。')
        daily = _integer(body.get('daily_tokens'), low=0, high=MAX_DAILY_TOKENS, field='daily_tokens')
        expected = _integer(body.get('expected_revision'), low=1, high=2 ** 62, field='expected_revision')
        timezone = body.get('timezone', self.policy()['timezone'])
        try:budget_time.zone(timezone)
        except ValueError as exc:raise BudgetError('invalid_argument',str(exc),field='timezone') from None
        if 'auto_topup' in body and body.get('auto_topup') is not False:
            raise BudgetError('invalid_argument', 'auto_topup 只接受 false；本轮不自动追加消费。',
                              field='auto_topup')
        now = float(self.clock())
        with self._write() as db:
            current = self._policy(db)
            if current['revision'] != expected:
                raise BudgetError('revision_conflict', '预算策略已被其他操作修改，请刷新后重试。',
                                  status=409, current_revision=current['revision'])
            changed = (current['daily_tokens'] != daily or current['timezone'] != timezone)
            db.execute('UPDATE budget_policy SET daily_tokens=?,timezone=?,auto_topup=0,'
                       'revision=revision+1,updated_at=? WHERE id=1', (daily, timezone, now))
            budget_time.change(db, now, timezone)
            saved = self._policy(db)
        return dict(contract_version=CONTRACT_VERSION, changed=changed, policy=saved)

    # ---- top-up ----------------------------------------------------------
    def topup(self, body, *, transaction=None):
        if not isinstance(body, dict):
            raise BudgetError('invalid_argument', '请求体必须是对象。')
        unknown = set(body) - {'amount_tokens', 'expected_revision', 'idempotency_key', 'reason'}
        if unknown:
            raise BudgetError('invalid_argument', f'不支持的字段：{", ".join(sorted(unknown))}。')
        amount = _integer(body.get('amount_tokens'), low=1, high=MAX_TOPUP_TOKENS,
                          field='amount_tokens')
        expected = _integer(body.get('expected_revision'), low=1, high=2 ** 62,
                            field='expected_revision')
        key = _text(body.get('idempotency_key'), field='idempotency_key', limit=128, required=True)
        if len(key) < 8:
            raise BudgetError('invalid_argument', 'idempotency_key 至少需要 8 个字符。',
                              field='idempotency_key')
        reason = _text(body.get('reason'), field='reason', limit=200)
        now = float(self.clock())
        start, end = self.window(now)
        request = json.dumps(dict(amount_tokens=amount, reason=reason, window_start=start),
                             ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        with (self._write() if transaction is None else nullcontext(transaction)) as db:
            existing = db.execute('SELECT result FROM budget_topups WHERE idempotency_key=?',
                                  (key,)).fetchone()
            if existing is not None:
                stored = json.loads(existing['result'])
                if stored.get('request') != request:
                    raise BudgetError('idempotency_conflict',
                                      '同一 idempotency_key 已用于不同的追加请求。',
                                      current_revision=self._policy(db)['revision'])
                response = stored.get('response') or {}
                return dict(response, replayed=True)
            current = self._policy(db)
            if current['revision'] != expected:
                raise BudgetError('revision_conflict', '预算策略已被其他操作修改，请刷新后重试。',
                                  status=409, current_revision=current['revision'])
            db.execute('UPDATE budget_policy SET revision=revision+1,updated_at=? WHERE id=1',
                       (now,))
            saved = self._policy(db)
            response = dict(
                contract_version=CONTRACT_VERSION, replayed=False,
                topup=dict(amount_tokens=amount, reason=reason,
                           window_start=start, window_start_iso=self.iso(start),
                           window_end=end, window_end_iso=self.iso(end), at=now),
                policy=saved)
            db.execute('INSERT INTO budget_topups(idempotency_key,window_start,amount_tokens,'
                       'reason,revision,at,result) VALUES(?,?,?,?,?,?,?)',
                       (key, start, amount, reason, saved['revision'], now,
                        json.dumps(dict(request=request, response=response),
                                   ensure_ascii=False, sort_keys=True)))
        return response

    # ---- reservation primitives -----------------------------------------
    def reserve(self, source, estimated_tokens, *, task_id='', call_id='',
                ttl_seconds=0, detail=None):
        """Create a real reservation. No model path calls this in this round."""
        source = _text(source, field='source', limit=64, required=True)
        estimated = _integer(estimated_tokens, low=0, high=MAX_DAILY_TOKENS,
                             field='estimated_tokens')
        task_id = _text(task_id, field='task_id', limit=200)
        call_id = _text(call_id, field='call_id', limit=200)
        ttl = 0 if ttl_seconds in (None, 0) else _integer(ttl_seconds, low=1, high=86400,
                                                          field='ttl_seconds')
        now = float(self.clock())
        start, _ = self.window(now)
        rid = uuid.uuid4().hex
        expires = now + ttl if ttl else 0
        payload = json.dumps(detail if isinstance(detail, dict) else {},
                             ensure_ascii=False, sort_keys=True)
        with self._write() as db:
            db.execute('INSERT INTO budget_reservations(id,source,task_id,call_id,window_start,'
                       'estimated_tokens,committed_tokens,state,created,updated,expires_at,detail) '
                       'VALUES(?,?,?,?,?,?,0,?,?,?,?,?)',
                       (rid, source, task_id, call_id, start, estimated, 'RESERVED',
                        now, now, expires, payload))
        return dict(id=rid, source=source, task_id=task_id, call_id=call_id,
                    window_start=start, estimated_tokens=estimated, committed_tokens=0,
                    state='RESERVED', created=now, updated=now, expires_at=expires)

    def reserve_checked(self, source, estimated_tokens, *, task_id='', call_id='',
                        ttl_seconds=0, detail=None, daily_limit=None, consumed_tokens=0,
                        enforce_policy=False):
        """Reserve once for a call identity and enforce the daily limit atomically.

        ``consumed_tokens`` is the UsageView actual+estimated snapshot. ``None``
        means usage is unreadable/unknown: with a positive limit the request is
        refused instead of being counted as zero. The limit check and insert run
        in the same BEGIN IMMEDIATE transaction, so concurrent callers cannot
        both pass a stale remaining value.
        """
        source = _text(source, field='source', limit=64, required=True)
        estimated = _integer(estimated_tokens, low=0, high=MAX_DAILY_TOKENS,
                             field='estimated_tokens')
        task_id = _text(task_id, field='task_id', limit=200)
        call_id = _text(call_id, field='call_id', limit=200)
        ttl = 0 if ttl_seconds in (None, 0) else _integer(ttl_seconds, low=1, high=86400,
                                                          field='ttl_seconds')
        now = float(self.clock())
        start, _ = self.window(now)
        rid = uuid.uuid4().hex
        expires = now + ttl if ttl else 0
        payload = detail if isinstance(detail, dict) else {}
        with self._write() as db:
            if enforce_policy:
                policy = self._policy(db)
                daily_limit = int(policy['daily_tokens'])
                if daily_limit:
                    daily_limit += int(db.execute('SELECT COALESCE(SUM(amount_tokens),0) '
                                                  'FROM budget_topups WHERE window_start=?',
                                                  (start,)).fetchone()[0])
                    actual, estimated_usage, unknown, _, missing, _ = self._usage_window(
                        start, self.window(now)[1], db=db)
                    consumed_tokens = (None if unknown or missing or actual is None else
                                       actual + estimated_usage)
            if call_id:
                existing = db.execute('SELECT * FROM budget_reservations WHERE call_id=?',
                                      (call_id,)).fetchone()
                if existing is not None:
                    return dict(existing, replayed=True)
            reserved = pending = 0
            for row in db.execute('SELECT state,estimated_tokens,committed_tokens,detail '
                                  'FROM budget_reservations',
                                  ()).fetchall():
                if row['state'] == 'RESERVED':
                    reserved += int(row['estimated_tokens'] or 0)
                elif row['state'] == 'COMMITTED':
                    try:
                        info = json.loads(row['detail'] or '{}')
                    except ValueError:
                        info = {}
                    if not info.get('receipt_at'):
                        pending += int(row['committed_tokens'] or 0)
            if daily_limit:
                if consumed_tokens is None:
                    raise BudgetError('budget_exceeded',
                                      '用量库不可读，无法确认剩余额度，已拒绝本次模型请求。',
                                      status=429, remaining_tokens=None,
                                      reason='usage_unknown')
                remaining = int(daily_limit) - int(consumed_tokens) - reserved - pending
                if estimated > remaining:
                    raise BudgetError('budget_exceeded',
                                      '本次请求预计超出当日剩余额度，已在发送前拒绝。',
                                      status=429, remaining_tokens=max(0, remaining),
                                      estimated_tokens=estimated)
            try:
                db.execute('INSERT INTO budget_reservations(id,source,task_id,call_id,window_start,'
                           'estimated_tokens,committed_tokens,state,created,updated,expires_at,detail) '
                           'VALUES(?,?,?,?,?,?,0,?,?,?,?,?)',
                           (rid, source, task_id, call_id, start, estimated, 'RESERVED',
                            now, now, expires,
                            json.dumps(payload, ensure_ascii=False, sort_keys=True)))
            except sqlite3.IntegrityError:
                existing = db.execute('SELECT * FROM budget_reservations WHERE call_id=?',
                                      (call_id,)).fetchone()
                if existing is None:
                    raise
                return dict(existing, replayed=True)
        return dict(id=rid, source=source, task_id=task_id, call_id=call_id,
                    window_start=start, estimated_tokens=estimated, committed_tokens=0,
                    state='RESERVED', created=now, updated=now, expires_at=expires)

    def start(self, reservation_id):
        """Mark a reservation as having entered the network request.

        Recovery uses this marker to distinguish "sent, outcome unknown" from
        "never sent". Only started reservations are counted as pending after a
        crash; never-started ones expire and release their estimate.
        """
        rid = _text(reservation_id, field='reservation_id', limit=64, required=True)
        now = float(self.clock())
        with self._write() as db:
            row = self._reservation(db, rid)
            if row['state'] != 'RESERVED':
                raise BudgetError('reservation_not_reserved', '只有 RESERVED 预留可以开始。',
                                  status=409, current_state=row['state'])
            detail = json.loads(row['detail'] or '{}')
            already = bool(detail.get('started'))
            if already:
                raise BudgetError('reservation_already_started', '该预留已开始，不允许重复请求。', status=409)
            detail.update(started=True, started_at=now)
            db.execute('UPDATE budget_reservations SET updated=?,detail=? WHERE id=?',
                       (now, json.dumps(detail, ensure_ascii=False, sort_keys=True), rid))
            return dict(self._reservation(db, rid), already_started=already)

    def recover(self, now=None):
        """Resolve stale reservations left by a crash in one transaction.

        Started reservations become COMMITTED with no receipt (pending), so
        their estimate keeps counting and a retry cannot double-charge the same
        call identity. Never-started ones expire and release their estimate.
        """
        now = float(self.clock() if now is None else now)
        recovered = expired = 0
        with self._write() as db:
            rows = db.execute('SELECT * FROM budget_reservations '
                              "WHERE state='RESERVED' AND expires_at>0 AND expires_at<=?",
                              (now,)).fetchall()
            for row in rows:
                try:
                    detail = json.loads(row['detail'] or '{}')
                except ValueError:
                    detail = {}
                if detail.get('started'):
                    detail.update(outcome='unknown', recovered_at=now)
                    db.execute('UPDATE budget_reservations SET state=?,committed_tokens=?,'
                               'updated=?,detail=? WHERE id=?',
                               ('COMMITTED', int(row['estimated_tokens'] or 0), now,
                                json.dumps(detail, ensure_ascii=False, sort_keys=True),
                                row['id']))
                    recovered += 1
                else:
                    db.execute('UPDATE budget_reservations SET state=?,updated=? WHERE id=?',
                               ('EXPIRED', now, row['id']))
                    expired += 1
        return dict(recovered=recovered, expired=expired, at=now)

    def _reservation(self, db, rid):
        row = db.execute('SELECT * FROM budget_reservations WHERE id=?', (rid,)).fetchone()
        if row is None:
            raise BudgetError('reservation_not_found', '预留记录不存在。', status=404)
        return dict(row)

    def by_call_id(self, call_id):
        """Read-only lookup so an idempotent request can read back its state."""
        call_id = _text(call_id, field='call_id', limit=200, required=True)
        with self._read() as db:
            row = db.execute('SELECT * FROM budget_reservations WHERE call_id=?',
                             (call_id,)).fetchone()
        return dict(row) if row else None

    def annotate(self, reservation_id, values):
        """Merge display/status fields into the detail; never changes token math."""
        rid = _text(reservation_id, field='reservation_id', limit=64, required=True)
        fields = values if isinstance(values, dict) else {}
        now = float(self.clock())
        with self._write() as db:
            row = self._reservation(db, rid)
            detail = json.loads(row['detail'] or '{}')
            detail.update({str(key): value for key, value in fields.items()})
            db.execute('UPDATE budget_reservations SET updated=?,detail=? WHERE id=?',
                       (now, json.dumps(detail, ensure_ascii=False, sort_keys=True), rid))
            return dict(self._reservation(db, rid))

    def commit(self, reservation_id, committed_tokens=None, *, receipt_at=None, outcome=None):
        rid = _text(reservation_id, field='reservation_id', limit=64, required=True)
        now = float(self.clock())
        with self._write() as db:
            row = self._reservation(db, rid)
            if row['state'] == 'COMMITTED':
                detail = json.loads(row['detail'] or '{}')
                if receipt_at is not None and committed_tokens is not None:
                    value = _integer(committed_tokens, low=0, high=MAX_DAILY_TOKENS,
                                     field='committed_tokens')
                    if detail.get('receipt_at') and value != row['committed_tokens']:
                        raise BudgetError('receipt_conflict', '同一预留的用量回执不一致。', status=409)
                    if not detail.get('receipt_at'):
                        db.execute('UPDATE budget_reservations SET committed_tokens=? WHERE id=?',
                                   (value, rid))
                changed = False
                if outcome is not None and detail.get('outcome') != outcome:
                    detail['outcome'] = str(outcome)
                    changed = True
                if receipt_at is not None and not detail.get('receipt_at'):
                    detail['receipt_at'] = float(receipt_at)
                    changed = True
                if changed:
                    db.execute('UPDATE budget_reservations SET updated=?,detail=? WHERE id=?',
                               (now, json.dumps(detail, ensure_ascii=False, sort_keys=True), rid))
                    return dict(self._reservation(db, rid), already_committed=True)
                return dict(row, already_committed=True)
            if row['state'] != 'RESERVED':
                raise BudgetError('reservation_not_reserved', '只有 RESERVED 预留可以提交。',
                                  status=409, current_state=row['state'])
            value = row['estimated_tokens'] if committed_tokens is None else _integer(
                committed_tokens, low=0, high=MAX_DAILY_TOKENS, field='committed_tokens')
            detail = json.loads(row['detail'] or '{}')
            if outcome is not None:
                detail['outcome'] = str(outcome)
            if receipt_at is not None:
                detail['receipt_at'] = float(receipt_at)
            elif 'receipt_at' in detail:
                detail.pop('receipt_at', None)
            db.execute('UPDATE budget_reservations SET state=?,committed_tokens=?,updated=?,'
                       'detail=? WHERE id=?',
                       ('COMMITTED', value, now,
                        json.dumps(detail, ensure_ascii=False, sort_keys=True), rid))
            return dict(self._reservation(db, rid), already_committed=False)

    def release(self, reservation_id, *, reason='', require_unstarted=False):
        rid = _text(reservation_id, field='reservation_id', limit=64, required=True)
        reason = _text(reason, field='reason', limit=200)
        now = float(self.clock())
        with self._write() as db:
            row = self._reservation(db, rid)
            if row['state'] == 'RELEASED':
                return dict(row, already_released=True)
            if row['state'] != 'RESERVED':
                raise BudgetError('reservation_not_reserved', '只有 RESERVED 预留可以释放。',
                                  status=409, current_state=row['state'])
            detail = json.loads(row['detail'] or '{}')
            if require_unstarted and detail.get('started'):
                raise BudgetError('reservation_already_started',
                                  '请求已经开始，不能释放为零用量。', status=409)
            detail['release_reason'] = reason
            db.execute('UPDATE budget_reservations SET state=?,updated=?,detail=? WHERE id=?',
                       ('RELEASED', now, json.dumps(detail, ensure_ascii=False, sort_keys=True), rid))
            return dict(self._reservation(db, rid), already_released=False)

    def expire(self, now=None):
        return self.recover(now)

    # ---- window projection ----------------------------------------------
    def _usage_window(self, start, end, *, db=None):
        # Model receipts are authoritative before a parent turn is persisted.
        # Link persisted aggregates by reservation identity to avoid double counting.
        if db is None:
            with self._read() as connection:
                return self._usage_window(start, end, db=connection)
        settled, tracked = {}, set()
        for row in db.execute("SELECT id,state,window_start,committed_tokens,detail FROM budget_reservations "
                              "WHERE state IN ('RESERVED','COMMITTED','RELEASED','EXPIRED')"):
            try:
                info = json.loads(row['detail'] or '{}')
            except ValueError:
                continue
            if info.get('phase') == 'model':
                tracked.add(row['id'])
            if row['state'] == 'COMMITTED' and info.get('phase') == 'model' and info.get('receipt_at'):
                settled[row['id']] = (row['window_start'], int(row['committed_tokens'] or 0))
        actual = estimated = 0
        actual = sum(value for at, value in settled.values() if at == start)
        unknown = False
        records = 0
        estimated_unknown = 0
        partial = 0
        try:
            data = self.usage.records()
            items = data.get('items') if isinstance(data, dict) else []
            if not isinstance(data, dict) or any(
                    component.get('state') == 'error' for component in data.get('components', [])
                    if isinstance(component, dict)):
                return None, None, True, 0, 0, 0
        except Exception:
            return None, None, True, 0, 0, 0
        for item in items if isinstance(items, list) else []:
            at = item.get('at')
            if at is None or not start <= float(at) < end:
                continue
            records += 1
            state = str(item.get('usage_state') or '')
            total = item.get('total_tokens')
            linked = item.get('budget_reservation_ids') or []
            linked = linked if isinstance(linked, list) else []
            if linked and all(isinstance(v, str) and v in tracked for v in linked):
                # All calls in this new-format parent are represented by the
                # producer rows, including unknown/partial/cross-day requests.
                continue
            covered = sum(settled[v][1] for v in set(linked) if isinstance(v, str) and v in settled)
            if type(total) is int:
                total = max(0, total - covered)
            if item.get('pending') or state == 'pending':
                if type(total) is int and total >= 0:
                    estimated += total
                else:
                    estimated_unknown += 1
                continue
            if state in ('confirmed', 'partial'):
                if type(total) is int and total >= 0:
                    actual += total
                if state == 'partial':
                    partial += 1
            elif state == 'unknown':
                unknown = True
        return actual, estimated, unknown, records, estimated_unknown, partial

    def _reservation_window(self, db, start):
        # Only reservations from this window may reduce today's remaining
        # balance. A crash-left pending row from an older window is history,
        # not a permanent charge against every future window.
        rows = db.execute('SELECT state,estimated_tokens,committed_tokens,detail '
                          'FROM budget_reservations WHERE window_start=?',
                          (start,)).fetchall()
        reserved = pending = 0
        for row in rows:
            if row['state'] == 'RESERVED':
                reserved += int(row['estimated_tokens'] or 0)
            elif row['state'] == 'COMMITTED':
                try:
                    detail = json.loads(row['detail'] or '{}')
                except ValueError:
                    detail = {}
                if not detail.get('receipt_at'):
                    pending += int(row['committed_tokens'] or 0)
        return reserved, pending, len(rows)

    def status(self):
        now = float(self.clock())
        start, end = self.window(now)
        policy = self.policy()
        actual, estimated, unknown, records, estimated_unknown, partial = \
            self._usage_window(start, end)
        with self._read() as db:
            reserved, pending, reservation_rows = self._reservation_window(db, start)
            topup_row = db.execute('SELECT COALESCE(SUM(amount_tokens),0) AS total, COUNT(*) AS n '
                                   'FROM budget_topups WHERE window_start=?', (start,)).fetchone()
            topups = int(topup_row['total'] or 0)
            topup_count = int(topup_row['n'] or 0)
        available = actual is not None and estimated is not None
        effective = policy['daily_tokens'] + topups if policy['daily_tokens'] else None
        unknown_tokens = None if (unknown or not available) else 0
        remaining = None
        notes = [
            '账期按持久化时区；换时区先结束已发放的原账期，再进入首个缩短的新账期，不重复发放基础额度。',
            '模型请求预留与结算按真实记录统计；轮次落盘通过预留ID去重，未接入来源不伪造覆盖。',
            '预留不是实际消耗；未知用量保持 null，不自动释放，也不会按 0 计算剩余。',
        ]
        if policy['daily_tokens'] == 0:
            notes.append('未设置每日限额，remaining_tokens 为 null，不伪造剩余额度。')
        elif not available:
            notes.append('用量记录暂时无法读取，remaining_tokens 无法计算。')
        elif unknown_tokens is None:
            notes.append('本窗口存在未知用量，remaining_tokens 无法计算；未知不会自动转为 0。')
        else:
            remaining = max(0, effective - actual - estimated - reserved - pending)
        if estimated_unknown:
            notes.append('有进行中记录尚未上报 token，estimated_tokens 只是已知部分，不是结算值。')
        if partial:
            notes.append('有部分上报记录，actual_tokens 只累计已知字段。')
        return dict(
            contract_version=CONTRACT_VERSION, generated_at=self.iso(now),
            timezone=policy['timezone'], policy=policy,
            window=dict(start=self.iso(start), end=self.iso(end),
                        start_ts=start, end_ts=end),
            usage=dict(actual_tokens=actual, estimated_tokens=estimated,
                       reserved_tokens=reserved, pending_tokens=pending,
                       unknown_tokens=unknown_tokens, records=records,
                       reservation_rows=reservation_rows),
            topups=dict(tokens=topups, count=topup_count,
                        effective_daily_tokens=effective),
            remaining_tokens=remaining,
            sources=self.sources()['sources'],
            notes=notes)

    # ---- source coverage -------------------------------------------------
    def sources(self):
        now = float(self.clock())
        components = {}
        failure = None
        try:
            data = self.usage.records()
            for item in (data.get('components') or []):
                if isinstance(item, dict) and item.get('id'):
                    components[item['id']] = item
        except Exception as exc:
            failure = str(exc)
        labels = [('native_agent', 'Tulpa 原生对话 Agent'),
                  ('reply_copilot', '回复副驾驶'),
                  ('workspace', '工作区任务'),
                  ('memory', 'Tulpa 记忆整理'),
                  ('vision', '视觉识图')]
        items = []
        for key, label in labels:
            if key == 'vision':
                available = any((components.get(name) or {}).get('state') == 'available'
                                for name in ('native_agent', 'reply_copilot', 'workspace'))
                managed = available and failure is None
                items.append(dict(
                    id=key, label=label,
                    state='managed_partial' if managed else 'unmanaged',
                    coverage='partial' if managed else 'none',
                    reason=('云端识图用量随所属轮次落盘；已接入预算门禁，缓存命中不重复请求。'
                            if managed else '所属用量库暂时无法读取，未猜测识图用量。')))
                continue
            component = components.get(key) or {}
            state = str(component.get('state') or 'error')
            managed = state == 'available' and failure is None
            reason = ('已有落盘用量；该来源的模型调用已接入预算门禁，超额或无门禁即拒绝；'
                      'token 只按实际记录汇总。'
                      if managed else
                      ('数据库尚不存在，未猜测其用量。' if state == 'missing'
                       else '用量库暂时无法读取，未猜测其用量。'))
            items.append(dict(id=key, label=label,
                              state='managed_partial' if managed else 'unmanaged',
                              coverage='partial' if managed else 'none', reason=reason))
        controller_count = 0
        try:
            with self._read() as db:
                tables = {row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                if 'engines' in tables:
                    controller_count = int(db.execute(
                        "SELECT COUNT(*) FROM engines WHERE state='active' AND kind='controller'").fetchone()[0])
        except sqlite3.Error:
            controller_count = 0
        items.append(dict(
            id='controller', label='独立群聊控制器',
            state='managed_partial' if controller_count else 'unmanaged',
            coverage='partial' if controller_count else 'none', engines=controller_count,
            reason=('控制器已注册并受派发边界约束；模型调用已接入统一预算预留；'
                    'DSH 任务在子进程启动前预留、结束后结算；真实扣费仍需联调。'
                    if controller_count else '控制器未注册引擎；其模型调用不在本账本内。')))
        items.append(dict(id='dsh', label='DSH / 外部 Agent', state='unsupported',
                          coverage='none',
                          reason='未纳管的 DSH / 外部 Agent 直接调用模型，token 不经过 Tulpa，'
                                 '无法采集；控制器托管的 DSH 任务由 TaskManager 在子进程启动前'
                                 '预留并另行结算。'))
        items.append(dict(id='external_agent', label='外部 Agent 模型请求', state='unsupported',
                          coverage='none', reason='只能看到 MCP 调用与回执，不记录模型 token。'))
        items.append(dict(id='mcp_client_calls', label='外部 Agent MCP 调用',
                          state='managed_partial', coverage='calls_only',
                          reason='只记录调用次数与字符数，不计模型 token，也不进入预算预留。'))
        return dict(contract_version=CONTRACT_VERSION, generated_at=self.iso(now),
                    sources=items,
                    notes=['managed_partial 表示该来源已接入预算门禁且用量来自实际记录；'
                           'unsupported 表示路径不可见，不做估算；'
                           'capability=true 不代表全机硬限额。'])
