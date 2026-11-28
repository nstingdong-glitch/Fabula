"""Engine registry, dispatch permits and activity leases.

An engine is any process that may issue automatic actions. This module stores
identity, capability, generation and health, and makes the final send boundary
provable: the unified control revision is re-read before every stage, a control
change cancels a permit that has not entered transmission, and leases carry a
monotonic fencing token so a reconnected old engine cannot speak for an account.

All state lives in the existing mcp-access database; no second database, model
call, network request or external process is created here.
"""
import hashlib
import hmac
import json
import math
import secrets
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime

from .normalize import TZ
from .runtime_control import SIDE_EFFECT_CATEGORIES, ControlBlocked, metadata

ENGINE_TTL = 15.0
MIN_ENGINE_TTL = 5.0
MAX_ENGINE_TTL = 120.0
PERMIT_TTL = 60.0
MIN_PERMIT_TTL = 5.0
MAX_PERMIT_TTL = 300.0
ADMISSION_TTL = 10.0
MIN_ADMISSION_TTL = 1.0
MAX_ADMISSION_TTL = 30.0
LEASE_TTL = 20.0
MIN_LEASE_TTL = 5.0
MAX_LEASE_TTL = 300.0

ENGINE_STATES = ('active', 'stale', 'retired')
PERMIT_STATES = ('RESERVED', 'PERMITTED', 'TRANSMITTING', 'DONE', 'FAILED', 'UNKNOWN',
                 'CANCELLED', 'EXPIRED')
OPEN_PERMIT_STATES = ('RESERVED', 'PERMITTED', 'TRANSMITTING')
CLOSED_PERMIT_STATES = ('DONE', 'FAILED', 'UNKNOWN', 'CANCELLED', 'EXPIRED')
RECEIPT_STATES = {'done': 'DONE', 'failed': 'FAILED', 'unknown': 'UNKNOWN'}
DISPATCH_CATEGORIES = tuple(sorted(SIDE_EFFECT_CATEGORIES |
                                   {'receive', 'participate_judge', 'master_command'}))
KINDS = ('controller', 'adapter', 'mcp_host', 'dsh', 'test')
STAGE_ORDER = ('check', 'reserve', 'permit', 'admission', 'transmit_enter', 'receipt')


class EngineBlocked(ValueError):
    """Stable machine-readable error; routes map code/status without guessing."""

    def __init__(self, code, message, *, status=400, **extra):
        super().__init__(message)
        self.code, self.status, self.extra = code, status, extra


def _iso(now):
    return datetime.fromtimestamp(float(now), TZ).isoformat(timespec='seconds')


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _text(value, label, limit, *, required=True):
    if value is None and not required:
        return ''
    if not isinstance(value, str):
        raise EngineBlocked('invalid_argument', f'{label}必须是字符串。')
    value = value.strip()
    if (required and not value) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise EngineBlocked('invalid_argument', f'{label}为空或超过 {limit} 字符，且不能含控制字符。')
    return value


def _seconds(value, default, low, high, label):
    if value is None:
        return float(default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EngineBlocked('invalid_argument', f'{label}必须是数字。')
    value = float(value)
    if not math.isfinite(value) or not low <= value <= high:
        raise EngineBlocked('invalid_argument', f'{label}必须在 {low:g}–{high:g} 秒之间。')
    return value


def _mapping(value, label, limit=2000):
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > 40:
        raise EngineBlocked('invalid_argument', f'{label}必须是最多 40 个字段的对象。')
    cleaned = metadata(value)
    if not isinstance(cleaned, dict) or len(_dump(cleaned)) > limit:
        raise EngineBlocked('invalid_argument', f'{label}过大或格式无效。')
    return cleaned


def authorization_revision(access):
    """Digest of grant id/revision/revoked. Scope edits and revokes change it."""
    with access.connect() as db:
        rows = db.execute('SELECT id,revision,revoked FROM grants ORDER BY id').fetchall()
    return hashlib.sha256(_dump([[r['id'], int(r['revision']), int(r['revoked'])]
                                 for r in rows]).encode()).hexdigest()[:16]


def controller_coverage(registry):
    """Active controller engines; registration proves fencing, not full coverage."""
    if registry is None:
        return []
    try:
        rows = registry.engines().get('engines') or []
    except Exception:
        return []
    return [row for row in rows
            if row.get('kind') == 'controller' and row.get('state') == 'active']


class EngineRegistry:
    def __init__(self, access, *, control, clock=time.time):
        self.access, self.control, self.clock = access, control, clock
        self._lock = threading.RLock()
        with access.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS engines(
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
                    instance TEXT NOT NULL, generation INTEGER NOT NULL,
                    token_hash TEXT NOT NULL, capabilities TEXT NOT NULL DEFAULT '{}',
                    metadata TEXT NOT NULL DEFAULT '{}',
                    registered_at REAL NOT NULL, heartbeat_at REAL NOT NULL,
                    expires_at REAL NOT NULL, ttl_seconds REAL NOT NULL,
                    authorization_revision TEXT NOT NULL DEFAULT '',
                    runtime_revision INTEGER NOT NULL DEFAULT 0,
                    state TEXT NOT NULL DEFAULT 'active',
                    UNIQUE(name,instance));
                CREATE INDEX IF NOT EXISTS engines_health ON engines(state,expires_at);
                CREATE TABLE IF NOT EXISTS dispatch_permits(
                    id TEXT PRIMARY KEY, engine_id TEXT NOT NULL, generation INTEGER NOT NULL,
                    account TEXT NOT NULL DEFAULT '', conversation TEXT NOT NULL DEFAULT '',
                    action TEXT NOT NULL, category TEXT NOT NULL DEFAULT 'send',
                    automatic INTEGER NOT NULL DEFAULT 1, lease_fencing TEXT NOT NULL DEFAULT '',
                    authorization_revision TEXT NOT NULL DEFAULT '',
                    runtime_revision INTEGER NOT NULL DEFAULT 0,
                    state TEXT NOT NULL, cancel_requested INTEGER NOT NULL DEFAULT 0,
                    created REAL NOT NULL, updated REAL NOT NULL, expires REAL NOT NULL,
                    admission_hash TEXT NOT NULL DEFAULT '',
                    admission_expires REAL NOT NULL DEFAULT 0,
                    transmit_at REAL NOT NULL DEFAULT 0, receipt_at REAL NOT NULL DEFAULT 0,
                    result TEXT NOT NULL DEFAULT '{}', error_code TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '');
                CREATE INDEX IF NOT EXISTS dispatch_state ON dispatch_permits(state,created);
                CREATE INDEX IF NOT EXISTS dispatch_engine ON dispatch_permits(engine_id,created);
                CREATE TABLE IF NOT EXISTS activity_leases(
                    account TEXT NOT NULL, conversation TEXT NOT NULL,
                    owner_engine TEXT NOT NULL, generation INTEGER NOT NULL,
                    fencing_token TEXT NOT NULL, acquired REAL NOT NULL,
                    expires_at REAL NOT NULL, PRIMARY KEY(account,conversation));
                CREATE TABLE IF NOT EXISTS engine_meta(name TEXT PRIMARY KEY,value TEXT NOT NULL);
                INSERT OR IGNORE INTO engine_meta(name,value) VALUES('fence','0');
                CREATE TABLE IF NOT EXISTS engine_commands(
                    idempotency_key TEXT PRIMARY KEY, command TEXT NOT NULL,
                    result TEXT NOT NULL, at REAL NOT NULL);
            ''')
            # Existing V1.1 databases gain the final admission columns in place.
            columns = {row['name'] for row in db.execute('PRAGMA table_info(dispatch_permits)')}
            for name, definition in (('admission_hash', "TEXT NOT NULL DEFAULT ''"),
                                     ('admission_expires', 'REAL NOT NULL DEFAULT 0')):
                if name not in columns:
                    db.execute(f'ALTER TABLE dispatch_permits ADD COLUMN {name} {definition}')

    @contextmanager
    def _txn(self):
        with self.control.command_lock, self._lock, self.access.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            yield db

    @contextmanager
    def _read(self):
        with self.access.connect() as db:
            yield db

    def _runtime_revision(self, db):
        row = db.execute('SELECT revision FROM runtime_control WHERE id=1').fetchone()
        if not row:
            raise EngineBlocked('control_unavailable', '统一运行控制尚未初始化。', status=503)
        return int(row['revision'])

    def _authz(self, db):
        rows = db.execute('SELECT id,revision,revoked FROM grants ORDER BY id').fetchall()
        return hashlib.sha256(_dump([[r['id'], int(r['revision']), int(r['revoked'])]
                                     for r in rows]).encode()).hexdigest()[:16]

    def _engine_public(self, row):
        now = self.clock()
        state = ('retired' if row['state'] == 'retired'
                 else 'active' if float(row['expires_at']) > now else 'stale')
        return dict(
            id=row['id'], name=row['name'], kind=row['kind'], instance=row['instance'],
            generation=int(row['generation']), state=state,
            health=dict(fresh=state == 'active',
                        heartbeat_age=round(max(0.0, now - float(row['heartbeat_at'])), 3),
                        expires_in=round(float(row['expires_at']) - now, 3)),
            capabilities=json.loads(row['capabilities'] or '{}'),
            registered_at=float(row['registered_at']), heartbeat_at=float(row['heartbeat_at']),
            expires_at=float(row['expires_at']), ttl_seconds=float(row['ttl_seconds']),
            authorization_revision=row['authorization_revision'],
            runtime_revision=int(row['runtime_revision']))

    def _permit_public(self, row):
        state = row['state']
        return dict(
            id=row['id'], engine_id=row['engine_id'], generation=int(row['generation']),
            account=row['account'], conversation=row['conversation'], action=row['action'],
            category=row['category'], automatic=bool(row['automatic']),
            lease_fencing=row['lease_fencing'], state=state,
            cancel_requested=bool(row['cancel_requested']),
            authorization_revision=row['authorization_revision'],
            runtime_revision=int(row['runtime_revision']),
            created=float(row['created']), updated=float(row['updated']),
            expires=float(row['expires']),
            admission_active=bool(state == 'PERMITTED' and row['admission_hash']
                                  and float(row['admission_expires']) > self.clock()),
            admission_expires=float(row['admission_expires']),
            transmit_at=float(row['transmit_at']),
            receipt_at=float(row['receipt_at']),
            result=metadata(json.loads(row['result'] or '{}')),
            error_code=row['error_code'], error=metadata(row['error']),
            retry_allowed=False,
            stage_note=('数据库预留不等于已经开始传输。' if state == 'RESERVED' else
                        '已取得许可；准入令牌必须在实际发送入口消费，停止会使其失效。'
                        if state == 'PERMITTED' else
                        '已在最终入口消费准入，才开始传输；不能撤回，以真实回执为准。'
                        if state == 'TRANSMITTING' else
                        '已结束；UNKNOWN 不自动重试。'))

    def _verify(self, row, token, *, generation=None, allow_retired=False,
                require_fresh=False, now=None):
        if not row:
            raise EngineBlocked('engine_missing', '引擎不存在或已注销。', status=404)
        digest = hashlib.sha256(token.encode()).hexdigest() if isinstance(token, str) and token else ''
        if not digest or not hmac.compare_digest(row['token_hash'], digest):
            raise EngineBlocked('engine_auth_failed', '引擎凭据无效或已被新代次替换。', status=403)
        if row['state'] == 'retired' and not allow_retired:
            raise EngineBlocked('engine_retired', '引擎已注销，不能发起或推进新动作。', status=409)
        if generation is not None and int(generation) != int(row['generation']):
            raise EngineBlocked('engine_generation_mismatch', '引擎代次已变化，请重新注册并丢弃旧缓存。',
                                status=409, current_generation=int(row['generation']))
        now = self.clock() if now is None else now
        if require_fresh and float(row['expires_at']) <= now:
            raise EngineBlocked('engine_stale', '引擎心跳已过期，拒绝新的自动动作；请先恢复心跳。',
                                status=409, expires_at=float(row['expires_at']))
        return row

    def register(self, body):
        if not isinstance(body, dict) or set(body) - {'name', 'kind', 'instance', 'capabilities',
                                                      'metadata', 'ttl_seconds'}:
            raise EngineBlocked('invalid_argument', '引擎注册字段无效。')
        name = _text(body.get('name'), '引擎名称', 40)
        kind = _text(body.get('kind'), '引擎类型', 32)
        if kind not in KINDS:
            raise EngineBlocked('invalid_argument', '引擎类型只能是 ' + '/'.join(KINDS) + '。')
        instance = _text(body.get('instance'), '实例标识', 120)
        capabilities = _mapping(body.get('capabilities'), '能力声明')
        extra = _mapping(body.get('metadata'), '引擎元数据')
        ttl = _seconds(body.get('ttl_seconds'), ENGINE_TTL, MIN_ENGINE_TTL, MAX_ENGINE_TTL, '心跳有效期')
        now = self.clock()
        runtime_revision = int(self.control.revision())
        with self._read() as db:
            authz = self._authz(db)
        token = secrets.token_urlsafe(32)
        with self._txn() as db:
            existing = db.execute('SELECT * FROM engines WHERE name=? AND instance=?',
                                  (name, instance)).fetchone()
            if existing:
                eid = existing['id']
                generation = int(existing['generation']) + 1
                db.execute('UPDATE engines SET kind=?,generation=?,token_hash=?,capabilities=?,'
                           'metadata=?,registered_at=?,heartbeat_at=?,expires_at=?,ttl_seconds=?,'
                           "authorization_revision=?,runtime_revision=?,state='active' WHERE id=?",
                           (kind, generation, self.digest(token), _dump(capabilities), _dump(extra),
                            now, now, now + ttl, ttl, authz, runtime_revision, eid))
            else:
                eid, generation = 'eng_' + uuid.uuid4().hex[:20], 1
                db.execute('INSERT INTO engines(id,name,kind,instance,generation,token_hash,'
                           'capabilities,metadata,registered_at,heartbeat_at,expires_at,ttl_seconds,'
                           "authorization_revision,runtime_revision,state) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'active')",
                           (eid, name, kind, instance, generation, self.digest(token), _dump(capabilities),
                            _dump(extra), now, now, now + ttl, ttl, authz, runtime_revision))
            row = db.execute('SELECT * FROM engines WHERE id=?', (eid,)).fetchone()
        return dict(engine=self._engine_public(row), engine_token=token,
                    superseded=bool(existing), runtime_revision=runtime_revision,
                    authorization_revision=authz,
                    note='令牌只返回一次；同一名称+实例重新注册会提升代次并使旧令牌立即失效。')

    @staticmethod
    def digest(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def heartbeat(self, engine_id, body):
        if not isinstance(body, dict) or set(body) - {'engine_token', 'generation',
                                                      'capabilities', 'authorization_revision'}:
            raise EngineBlocked('invalid_argument', '心跳字段无效。')
        token = body.get('engine_token')
        generation = body.get('generation')
        seen = body.get('authorization_revision')
        if seen is not None and (not isinstance(seen, str) or len(seen) > 64):
            raise EngineBlocked('invalid_argument', 'authorization_revision 格式无效。')
        now = self.clock()
        snapshot = self.control.snapshot()
        runtime_revision = int(snapshot['revision'])
        with self._read() as db:
            authz = self._authz(db)
        with self._txn() as db:
            row = db.execute('SELECT * FROM engines WHERE id=?', (engine_id,)).fetchone()
            self._verify(row, token, generation=generation, now=now)
            previous = row['authorization_revision']
            capabilities = _mapping(body.get('capabilities'), '能力声明') if 'capabilities' in body else None
            stale_before = float(row['expires_at']) <= now
            if capabilities is None:
                db.execute('UPDATE engines SET heartbeat_at=?,expires_at=?,authorization_revision=?,'
                           'runtime_revision=? WHERE id=?',
                           (now, now + float(row['ttl_seconds']), authz, runtime_revision, engine_id))
            else:
                db.execute('UPDATE engines SET heartbeat_at=?,expires_at=?,capabilities=?,'
                           'authorization_revision=?,runtime_revision=? WHERE id=?',
                           (now, now + float(row['ttl_seconds']), _dump(capabilities), authz,
                            runtime_revision, engine_id))
            row = db.execute('SELECT * FROM engines WHERE id=?', (engine_id,)).fetchone()
        pauses = [p for p in snapshot.get('pauses') or [] if p.get('active')]
        paused_conversations = sorted({str(p.get('scope_id') or '') for p in pauses
                                       if p.get('scope_type') == 'group' and p.get('scope_id')})
        switches, scoped_switches = {}, []
        for item in snapshot.get('switches') or []:
            if item.get('scope_type') == 'global':
                switches[str(item.get('category') or '')] = bool(item.get('enabled'))
            else:
                scoped_switches.append(dict(category=str(item.get('category') or ''),
                                            scope_type=str(item.get('scope_type') or ''),
                                            scope_id=str(item.get('scope_id') or ''),
                                            enabled=bool(item.get('enabled'))))
        return dict(
            engine=self._engine_public(row), runtime_revision=runtime_revision,
            authorization_revision=authz,
            authorization_changed=bool((seen is not None and seen != authz) or
                                       (previous and previous != authz)),
            recovered=stale_before,
            control=dict(emergency=bool(snapshot.get('emergency')),
                         mode=str(snapshot.get('mode') or 'auto'),
                         global_paused=any(p.get('scope_type') == 'global' for p in pauses),
                         paused_conversations=paused_conversations,
                         switches=switches,
                         scoped_switches=scoped_switches,
                         revision=int(snapshot.get('revision') or 0)),
            note='心跳只证明实例仍在线；每次派发阶段都会重新检查停止、授权与代次。')

    def retire(self, engine_id, *, operator='', reason='管理员注销引擎'):
        now = self.clock()
        with self._txn() as db:
            row = db.execute('SELECT * FROM engines WHERE id=?', (engine_id,)).fetchone()
            if not row:
                raise EngineBlocked('engine_missing', '引擎不存在。', status=404)
            if row['state'] == 'retired':
                return dict(engine=self._engine_public(row), changed=False, leases_released=0,
                            permits_cancelled=0,
                            note='引擎已处于注销状态；在途传输仍等待真实回执。')
            db.execute("UPDATE engines SET state='retired' WHERE id=?", (engine_id,))
            leases = db.execute('DELETE FROM activity_leases WHERE owner_engine=?', (engine_id,)).rowcount
            permits = db.execute(
                "UPDATE dispatch_permits SET state='CANCELLED',error_code='engine_retired',"
                "error=?,updated=?,admission_hash='',admission_expires=0 "
                "WHERE engine_id=? AND state IN ('RESERVED','PERMITTED')",
                (metadata(f'{reason}（{operator or "管理员"}）'), now, engine_id)).rowcount
            row = db.execute('SELECT * FROM engines WHERE id=?', (engine_id,)).fetchone()
        return dict(engine=self._engine_public(row), changed=True, leases_released=leases,
                    permits_cancelled=permits,
                    note='已释放该引擎的活动租约，并取消尚未进入传输的预留；TRANSMITTING 不撤回，等待真实回执。')

    def engines(self):
        now = self.clock()
        with self._read() as db:
            rows = db.execute('SELECT * FROM engines ORDER BY registered_at DESC').fetchall()
            permits = dict(db.execute(
                "SELECT engine_id,COUNT(*) FROM dispatch_permits WHERE state IN ('RESERVED','PERMITTED','TRANSMITTING') "
                'GROUP BY engine_id').fetchall())
        items = []
        for row in rows:
            value = self._engine_public(row)
            value['open_permits'] = int(permits.get(row['id'], 0))
            items.append(value)
        active = sum(1 for item in items if item['state'] == 'active')
        return dict(engines=items, total=len(items), active=active,
                    stale=sum(1 for item in items if item['state'] == 'stale'),
                    retired=sum(1 for item in items if item['state'] == 'retired'),
                    generated_at=_iso(now),
                    note='stale 表示心跳过期；stale/retired 引擎不能发起新的自动动作。')

    def _lease_row(self, db, account, conversation):
        return db.execute('SELECT * FROM activity_leases WHERE account=? AND conversation=?',
                          (account, conversation)).fetchone()

    def _lease_public(self, row, *, now=None, engine_name=''):
        now = self.clock() if now is None else now
        return dict(account=row['account'], conversation=row['conversation'],
                    engine_id=row['owner_engine'], generation=int(row['generation']),
                    fencing_token=row['fencing_token'], acquired=float(row['acquired']),
                    expires_at=float(row['expires_at']),
                    active=float(row['expires_at']) > now, engine_name=engine_name)

    def _next_fence(self, db):
        row = db.execute("SELECT value FROM engine_meta WHERE name='fence'").fetchone()
        value = int(row['value']) + 1 if row else 1
        db.execute("INSERT INTO engine_meta(name,value) VALUES('fence',?) "
                   "ON CONFLICT(name) DO UPDATE SET value=excluded.value", (str(value),))
        return str(value)

    def acquire_lease(self, body):
        if not isinstance(body, dict) or set(body) - {'engine_id', 'engine_token', 'account',
                                                      'conversation', 'ttl_seconds', 'generation'}:
            raise EngineBlocked('invalid_argument', '租约字段无效。')
        account = _text(body.get('account'), '账号', 80)
        conversation = _text(body.get('conversation'), '会话', 200)
        ttl = _seconds(body.get('ttl_seconds'), LEASE_TTL, MIN_LEASE_TTL, MAX_LEASE_TTL, '租约有效期')
        token = body.get('engine_token')
        generation = body.get('generation')
        now = self.clock()
        snapshot = self.control.snapshot()
        # The token proves the engine; engine_id selects the identity row.
        with self._txn() as db:
            row = db.execute('SELECT * FROM engines WHERE id=?',
                             (body.get('engine_id') or '',)).fetchone()
            self._verify(row, token, generation=generation, require_fresh=True, now=now)
            current = self._lease_row(db, account, conversation)
            renewed = False
            if current is None:
                fence = self._next_fence(db)
                db.execute('INSERT INTO activity_leases(account,conversation,owner_engine,generation,'
                           'fencing_token,acquired,expires_at) VALUES(?,?,?,?,?,?,?)',
                           (account, conversation, row['id'], int(row['generation']), fence, now,
                            now + ttl))
            elif (current['owner_engine'] == row['id']
                  and int(current['generation']) == int(row['generation'])
                  and float(current['expires_at']) > now):
                fence = current['fencing_token']
                db.execute('UPDATE activity_leases SET expires_at=? WHERE account=? AND conversation=?',
                           (now + ttl, account, conversation))
                renewed = True
            else:
                holder = db.execute('SELECT * FROM engines WHERE id=?',
                                    (current['owner_engine'],)).fetchone()
                if float(current['expires_at']) > now:
                    raise EngineBlocked('lease_held', '该账号/会话的自动发言租约由其他引擎持有。',
                                        status=409, holder=self._lease_public(
                                            current, now=now,
                                            engine_name=holder['name'] if holder else ''))
                fence = self._next_fence(db)
                db.execute('UPDATE activity_leases SET owner_engine=?,generation=?,fencing_token=?,'
                           'acquired=?,expires_at=? WHERE account=? AND conversation=?',
                           (row['id'], int(row['generation']), fence, now, now + ttl,
                            account, conversation))
            lease = self._lease_row(db, account, conversation)
        pauses = [p for p in snapshot.get('pauses') or [] if p.get('active')]
        return dict(lease=self._lease_public(lease, now=now), renewed=renewed,
                    fencing_token=lease['fencing_token'],
                    control=dict(emergency=bool(snapshot.get('emergency')),
                                 mode=str(snapshot.get('mode') or 'auto'),
                                 global_paused=any(p.get('scope_type') == 'global' for p in pauses),
                                 revision=int(snapshot.get('revision') or 0)),
                    note='租约只提供排他拥有权；停止、授权与代次仍会在预留、许可和进入传输时复查。')

    def release_lease(self, body):
        if not isinstance(body, dict) or set(body) - {'engine_id', 'engine_token', 'account',
                                                      'conversation', 'fencing_token', 'generation'}:
            raise EngineBlocked('invalid_argument', '释放租约字段无效。')
        account = _text(body.get('account'), '账号', 80)
        conversation = _text(body.get('conversation'), '会话', 200)
        fencing = _text(body.get('fencing_token'), 'fencing_token', 40)
        now = self.clock()
        with self._txn() as db:
            row = db.execute('SELECT * FROM engines WHERE id=?',
                             (body.get('engine_id') or '',)).fetchone()
            self._verify(row, body.get('engine_token'), generation=body.get('generation'),
                         allow_retired=True, now=now)
            current = self._lease_row(db, account, conversation)
            if not current:
                return dict(released=False, state='absent', note='租约已不存在。')
            if current['owner_engine'] != row['id'] or current['fencing_token'] != fencing:
                raise EngineBlocked('lease_lost', '租约已由其他代次或引擎持有，未删除他人租约。',
                                    status=409, holder=self._lease_public(current, now=now))
            db.execute('DELETE FROM activity_leases WHERE account=? AND conversation=?',
                       (account, conversation))
        return dict(released=True, state='released', account=account, conversation=conversation,
                    note='已释放；旧 fencing_token 不能再次取得租约或通过传输校验。')

    def revoke_lease(self, body, *, operator=''):
        if not isinstance(body, dict) or set(body) - {'account', 'conversation'}:
            raise EngineBlocked('invalid_argument', '撤销租约字段无效。')
        account = _text(body.get('account'), '账号', 80)
        conversation = _text(body.get('conversation'), '会话', 200)
        with self._txn() as db:
            current = self._lease_row(db, account, conversation)
            if not current:
                return dict(revoked=False, note='租约已不存在。')
            previous = self._lease_public(current)
            db.execute('DELETE FROM activity_leases WHERE account=? AND conversation=?',
                       (account, conversation))
        return dict(revoked=True, previous=previous, operator=str(operator)[:80],
                    note='管理员撤销的租约立即失效；已进入传输的调用不能撤回，等待真实回执。')

    def leases(self):
        now = self.clock()
        with self._read() as db:
            rows = db.execute('SELECT l.*,e.name AS engine_name FROM activity_leases l '
                              'LEFT JOIN engines e ON e.id=l.owner_engine ORDER BY l.expires_at').fetchall()
        items = [self._lease_public(row, now=now, engine_name=row['engine_name'] or '') for row in rows]
        return dict(leases=items, total=len(items), active=sum(1 for item in items if item['active']),
                    generated_at=_iso(now),
                    note='同一账号/会话只有一个有效拥有者；fencing_token 单调递增，旧代次不能借旧租约发言。')

    def reserve(self, body):
        allowed = {'engine_id', 'engine_token', 'account', 'conversation', 'action', 'category',
                   'automatic', 'ttl_seconds', 'authorization_revision', 'idempotency_key',
                   'summary'}
        if not isinstance(body, dict) or set(body) - allowed:
            raise EngineBlocked('invalid_argument', '派发预留字段无效。')
        engine_id = _text(body.get('engine_id'), '引擎 ID', 40)
        token = body.get('engine_token')
        account = _text(body.get('account'), '账号', 80)
        conversation = _text(body.get('conversation'), '会话', 200)
        action = _text(body.get('action'), '动作名称', 60)
        category = body.get('category', 'send')
        if category not in DISPATCH_CATEGORIES:
            raise EngineBlocked('invalid_argument', '派发类别不在已声明范围。')
        automatic = body.get('automatic', True)
        if type(automatic) is not bool:
            raise EngineBlocked('invalid_argument', 'automatic 必须是布尔值。')
        ttl = _seconds(body.get('ttl_seconds'), PERMIT_TTL, MIN_PERMIT_TTL, MAX_PERMIT_TTL,
                       '预留有效期')
        expected_authz = body.get('authorization_revision')
        if expected_authz is not None and (not isinstance(expected_authz, str) or len(expected_authz) > 64):
            raise EngineBlocked('invalid_argument', 'authorization_revision 格式无效。')
        key = body.get('idempotency_key', '')
        if not isinstance(key, str) or len(key) > 80:
            raise EngineBlocked('invalid_argument', '幂等编号必须是最多 80 字符的字符串。')
        now = self.clock()
        with self._read() as db:
            engine = db.execute('SELECT * FROM engines WHERE id=?', (engine_id,)).fetchone()
            authz = self._authz(db)
        self._verify(engine, token, require_fresh=True, now=now)
        if expected_authz is not None and expected_authz != authz:
            raise EngineBlocked('authorization_changed',
                                '连接授权在模型请求后已变化，结果不能按旧权限派发。',
                                status=409, authorization_revision=authz)
        before = int(self.control.revision())
        self.control.check(category=category, conversation_id=conversation)
        command = hashlib.sha256(_dump([engine_id, account, conversation, action, category,
                                        automatic, expected_authz]).encode()).hexdigest()
        with self._txn() as db:
            if key:
                old = db.execute('SELECT command,result FROM engine_commands WHERE idempotency_key=?',
                                 (key,)).fetchone()
                if old:
                    if old['command'] != command:
                        raise EngineBlocked('idempotency_conflict',
                                            '同一幂等编号已用于不同的派发预留。', status=400)
                    return dict(json.loads(old['result']), replayed=True)
            current_engine = db.execute('SELECT * FROM engines WHERE id=?', (engine_id,)).fetchone()
            self._verify(current_engine, token, require_fresh=True, now=now)
            revision = self._runtime_revision(db)
            if revision != before:
                raise EngineBlocked('control_changed',
                                    '统一运行控制在预留前发生变化，请重新检查后再派发。',
                                    status=409, runtime_revision=revision)
            lease = self._lease_row(db, account, conversation)
            if automatic:
                if not lease:
                    raise EngineBlocked('lease_required',
                                        '自动派发需要先取得该账号/会话的活动租约。',
                                        status=409)
                if (lease['owner_engine'] != engine_id
                        or int(lease['generation']) != int(current_engine['generation'])
                        or float(lease['expires_at']) <= now):
                    raise EngineBlocked('lease_held',
                                        '该账号/会话的自动发言租约不属于当前引擎或已过期。',
                                        status=409, holder=self._lease_public(lease, now=now))
            pid = 'dsp_' + uuid.uuid4().hex[:20]
            db.execute('INSERT INTO dispatch_permits(id,engine_id,generation,account,conversation,'
                       'action,category,automatic,lease_fencing,authorization_revision,'
                       'runtime_revision,state,created,updated,expires) '
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?,'RESERVED',?,?,?)",
                       (pid, engine_id, int(current_engine['generation']), account, conversation,
                        action, category, 1 if automatic else 0,
                        lease['fencing_token'] if lease else '', authz, revision, now, now,
                        now + ttl))
            row = db.execute('SELECT * FROM dispatch_permits WHERE id=?', (pid,)).fetchone()
            result = dict(permit=self._permit_public(row), stage='reserved',
                          runtime_revision=revision, authorization_revision=authz,
                          expires_at=now + ttl,
                          note='预留已写入本地数据库，但尚未开始传输；停止可在许可或传输入口拦截。')
            if key:
                db.execute('INSERT INTO engine_commands(idempotency_key,command,result,at) '
                           'VALUES(?,?,?,?)', (key, command, _dump(result), now))
                db.execute('DELETE FROM engine_commands WHERE idempotency_key IN '
                           '(SELECT idempotency_key FROM engine_commands ORDER BY at DESC LIMIT -1 OFFSET 2000)')
        return result

    def _close_permit(self, permit_id, state, code, message):
        now = self.clock()
        with self._txn() as db:
            row = db.execute('SELECT * FROM dispatch_permits WHERE id=?', (permit_id,)).fetchone()
            if not row or row['state'] not in ('RESERVED', 'PERMITTED'):
                return False
            db.execute("UPDATE dispatch_permits SET state=?,error_code=?,error=?,updated=?,"
                       "admission_hash='',admission_expires=0 WHERE id=?",
                       (state, code, metadata(str(message))[:1000], now, permit_id))
            return True

    def _cancel_locked(self, db, permit_id, code, message, now):
        db.execute("UPDATE dispatch_permits SET state='CANCELLED',error_code=?,error=?,updated=?,"
                   "admission_hash='',admission_expires=0 WHERE id=?",
                   (code, metadata(str(message))[:1000], now, permit_id))

    def _advance(self, permit_id, body, target):
        allowed = {'engine_token', 'generation'}
        if target == 'TRANSMITTING':
            allowed = allowed | {'admission_ttl_seconds'}
        if not isinstance(body, dict) or set(body) - allowed:
            raise EngineBlocked('invalid_argument', '阶段推进字段无效。')
        token = body.get('engine_token')
        admission_ttl = _seconds(body.get('admission_ttl_seconds'), ADMISSION_TTL,
                                 MIN_ADMISSION_TTL, MAX_ADMISSION_TTL, '准入有效期')
        now = self.clock()
        with self._read() as db:
            permit = db.execute('SELECT * FROM dispatch_permits WHERE id=?', (permit_id,)).fetchone()
        if not permit:
            raise EngineBlocked('permit_missing', '派发预留不存在。', status=404)
        with self._read() as db:
            engine = db.execute('SELECT * FROM engines WHERE id=?', (permit['engine_id'],)).fetchone()
        self._verify(engine, token, generation=body.get('generation'), require_fresh=True, now=now)
        if int(engine['generation']) != int(permit['generation']):
            raise EngineBlocked('engine_generation_mismatch', '派发预留属于旧代次，不能继续推进。',
                                status=409, current_generation=int(engine['generation']))
        if permit['state'] == target and target != 'TRANSMITTING':
            return dict(permit=self._permit_public(permit), stage='permitted',
                        replayed=True, note='该阶段已推进，本次为重放，不重复发送。')
        if permit['state'] == 'TRANSMITTING':
            # A consumed admission can never be replayed into another send.
            return dict(permit=self._permit_public(permit), stage='transmit_enter',
                        replayed=True, admission_granted=False, may_send=False,
                        note='准入已在最终入口消费；重放不会产生第二次发送。')
        expected = 'RESERVED' if target == 'PERMITTED' else 'PERMITTED'
        if permit['state'] != expected:
            raise EngineBlocked('permit_closed', f'派发许可当前状态为 {permit["state"]}，不能继续推进。',
                                status=409, state=permit['state'])
        if now > float(permit['expires']):
            self._close_permit(permit_id, 'EXPIRED', 'permit_expired',
                               '派发预留已过期，未开始传输。')
            raise EngineBlocked('permit_expired', '派发预留已过期，未开始传输。', status=409)
        revision = int(self.control.revision())
        if revision != int(permit['runtime_revision']):
            self._close_permit(permit_id, 'CANCELLED', 'control_changed',
                               '统一运行控制在预留后发生变化，已取消该派发。')
            raise EngineBlocked('control_changed', '统一运行控制在预留后发生变化，已取消该派发。',
                                status=409, runtime_revision=revision)
        with self._read() as db:
            authz = self._authz(db)
        if authz != permit['authorization_revision']:
            self._close_permit(permit_id, 'CANCELLED', 'authorization_changed',
                               '连接授权在预留后已变化，已取消该派发。')
            raise EngineBlocked('authorization_changed',
                                '连接授权在预留后已变化，旧权限不能继续推进派发。',
                                status=409, authorization_revision=authz)
        try:
            self.control.check(category=permit['category'], conversation_id=permit['conversation'])
        except ControlBlocked as exc:
            closed = self._close_permit(permit_id, 'CANCELLED', exc.code, str(exc))
            if not closed:
                raise EngineBlocked('permit_state_changed',
                                    '停止检查与阶段推进同时发生，请刷新派发状态。',
                                    status=409, state=self._permit_state(permit_id)) from None
            raise
        outcome = {}
        with self._txn() as db:
            current = db.execute('SELECT * FROM dispatch_permits WHERE id=?', (permit_id,)).fetchone()
            if not current:
                outcome['error'] = EngineBlocked('permit_missing', '派发预留不存在。', status=404)
            elif current['state'] == 'TRANSMITTING':
                outcome['result'] = dict(permit=self._permit_public(current),
                                         stage='transmit_enter', replayed=True,
                                         admission_granted=False, may_send=False,
                                         note='准入已在最终入口消费；重放不会产生第二次发送。')
            elif current['state'] != expected:
                outcome['error'] = EngineBlocked('permit_closed',
                                                 f'派发许可当前状态为 {current["state"]}，不能继续推进。',
                                                 status=409, state=current['state'])
            else:
                latest = self._runtime_revision(db)
                latest_authz = self._authz(db)
                if latest != int(current['runtime_revision']) or latest != revision:
                    self._cancel_locked(db, permit_id, 'control_changed',
                                        '统一运行控制在阶段推进时发生变化，已取消该派发。', now)
                    outcome['error'] = EngineBlocked(
                        'control_changed', '统一运行控制在阶段推进时发生变化，已取消该派发。',
                        status=409, runtime_revision=latest)
                elif latest_authz != current['authorization_revision']:
                    self._cancel_locked(db, permit_id, 'authorization_changed',
                                        '连接授权在阶段推进时发生变化，已取消该派发。', now)
                    outcome['error'] = EngineBlocked(
                        'authorization_changed',
                        '连接授权在阶段推进时已变化，旧权限不能继续推进派发。',
                        status=409, authorization_revision=latest_authz)
                else:
                    live_engine = db.execute('SELECT * FROM engines WHERE id=?',
                                             (current['engine_id'],)).fetchone()
                    try:
                        self._verify(live_engine, token, generation=current['generation'],
                                     require_fresh=True, now=now)
                    except EngineBlocked as exc:
                        self._cancel_locked(db, permit_id, exc.code, str(exc), now)
                        outcome['error'] = exc
                    else:
                        lease = self._lease_row(db, current['account'], current['conversation'])
                        if bool(current['automatic']):
                            if (not lease or lease['owner_engine'] != current['engine_id']
                                    or int(lease['generation']) != int(current['generation'])
                                    or lease['fencing_token'] != current['lease_fencing']
                                    or float(lease['expires_at']) <= now):
                                self._cancel_locked(
                                    db, permit_id, 'lease_lost',
                                    '活动租约已失效或属于其他引擎，已取消派发。', now)
                                outcome['error'] = EngineBlocked(
                                    'lease_lost', '活动租约已失效或属于其他引擎，已取消派发；旧引擎不能发言。',
                                    status=409)
                        if 'error' not in outcome:
                            if target == 'PERMITTED':
                                db.execute('UPDATE dispatch_permits SET state=?,runtime_revision=?,'
                                           'updated=?,transmit_at=? WHERE id=?',
                                           (target, latest, now, float(current['transmit_at']), permit_id))
                                row = db.execute('SELECT * FROM dispatch_permits WHERE id=?',
                                                 (permit_id,)).fetchone()
                                outcome['result'] = dict(
                                    permit=self._permit_public(row), stage='permitted',
                                    replayed=False,
                                    note='已取得许可；停止仍可在准入消费前拦截。')
                            else:
                                admission = secrets.token_urlsafe(32)
                                expires = now + admission_ttl
                                db.execute('UPDATE dispatch_permits SET runtime_revision=?,updated=?,'
                                           'admission_hash=?,admission_expires=? WHERE id=?',
                                           (latest, now, self.digest(admission), expires, permit_id))
                                row = db.execute('SELECT * FROM dispatch_permits WHERE id=?',
                                                 (permit_id,)).fetchone()
                                outcome['result'] = dict(
                                    permit=self._permit_public(row), stage='admission',
                                    admission_token=admission, admission_expires=expires,
                                    admission_granted=True, may_send=False, replayed=False,
                                    note='准入令牌不是发送标记；必须在实际发送入口调用 start 消费，'
                                         '停止会先取消未消费的准入。')
        if 'error' in outcome:
            raise outcome['error']
        return outcome['result']

    def _permit_state(self, permit_id):
        with self._read() as db:
            row = db.execute('SELECT state FROM dispatch_permits WHERE id=?', (permit_id,)).fetchone()
        return row['state'] if row else 'missing'

    def permit(self, permit_id, body):
        return self._advance(permit_id, body, 'PERMITTED')

    def transmit(self, permit_id, body):
        return self._advance(permit_id, body, 'TRANSMITTING')

    def start(self, permit_id, body, *, preflight_started_at=None):
        """Consume the admission at the final send entry; stop drains it first."""
        if not isinstance(body, dict) or set(body) - {'engine_token', 'generation',
                                                      'admission_token'}:
            raise EngineBlocked('invalid_argument', '最终准入字段无效。')
        admission = body.get('admission_token')
        if not isinstance(admission, str) or not 8 <= len(admission) <= 120:
            raise EngineBlocked('invalid_argument', '准入令牌格式无效。')
        now = self.clock()
        with self._read() as db:
            permit = db.execute('SELECT * FROM dispatch_permits WHERE id=?', (permit_id,)).fetchone()
            if not permit:
                raise EngineBlocked('permit_missing', '派发预留不存在。', status=404)
            engine = db.execute('SELECT * FROM engines WHERE id=?', (permit['engine_id'],)).fetchone()
        if permit['state'] == 'PERMITTED':
            self.control.check(category=permit['category'], conversation_id=permit['conversation'])
        self._verify(engine, body.get('engine_token'), generation=body.get('generation'),
                     require_fresh=True, now=now)
        outcome = {}
        with self._txn() as db:
            current = db.execute('SELECT * FROM dispatch_permits WHERE id=?', (permit_id,)).fetchone()
            if not current:
                outcome['error'] = EngineBlocked('permit_missing', '派发预留不存在。', status=404)
            elif current['state'] == 'TRANSMITTING':
                outcome['result'] = dict(permit=self._permit_public(current), stage='transmit_enter',
                                         started=False, replayed=True, may_send=False,
                                         note='该准入已被消费，不能再次发送；丢失响应时提交 unknown 回执。')
            elif current['state'] != 'PERMITTED':
                outcome['error'] = EngineBlocked('permit_closed',
                                                 f'派发许可当前状态为 {current["state"]}，不能开始传输。',
                                                 status=409, state=current['state'])
            elif not current['admission_hash']:
                outcome['error'] = EngineBlocked(
                    'admission_required', '尚未取得准入令牌，不能开始传输。', status=409)
            elif float(current['admission_expires']) <= now and not (
                    type(preflight_started_at) in (int,float)
                    and float(current['updated']) <= preflight_started_at < float(current['admission_expires'])
                    and preflight_started_at <= now):
                self._cancel_locked(db, permit_id, 'admission_expired',
                                    '准入令牌已过期，未开始传输。', now)
                outcome['error'] = EngineBlocked('admission_expired',
                                                 '准入令牌已过期，未开始传输；请重新预留。', status=409)
            elif not hmac.compare_digest(current['admission_hash'], self.digest(admission)):
                outcome['error'] = EngineBlocked('admission_invalid',
                                                 '准入令牌无效或已被新的准入替换。', status=409)
            else:
                latest = self._runtime_revision(db)
                latest_authz = self._authz(db)
                if latest != int(current['runtime_revision']):
                    self._cancel_locked(db, permit_id, 'control_changed',
                                        '统一运行控制在准入后发生变化，已取消该派发。', now)
                    outcome['error'] = EngineBlocked(
                        'control_changed', '统一运行控制在准入后发生变化，已取消该派发。',
                        status=409, runtime_revision=latest)
                elif latest_authz != current['authorization_revision']:
                    self._cancel_locked(db, permit_id, 'authorization_changed',
                                        '连接授权在准入后发生变化，已取消该派发。', now)
                    outcome['error'] = EngineBlocked(
                        'authorization_changed', '连接授权在准入后已变化，不能开始传输。',
                        status=409, authorization_revision=latest_authz)
                else:
                    live_engine = db.execute('SELECT * FROM engines WHERE id=?',
                                             (current['engine_id'],)).fetchone()
                    try:
                        self._verify(live_engine, body.get('engine_token'),
                                     generation=current['generation'], require_fresh=True, now=now)
                    except EngineBlocked as exc:
                        self._cancel_locked(db, permit_id, exc.code, str(exc), now)
                        outcome['error'] = exc
                    else:
                        lease = self._lease_row(db, current['account'], current['conversation'])
                        if bool(current['automatic']) and (
                                not lease or lease['owner_engine'] != current['engine_id']
                                or int(lease['generation']) != int(current['generation'])
                                or lease['fencing_token'] != current['lease_fencing']
                                or float(lease['expires_at']) <= now):
                            self._cancel_locked(db, permit_id, 'lease_lost',
                                                '活动租约在准入后失效，已取消派发。', now)
                            outcome['error'] = EngineBlocked(
                                'lease_lost', '活动租约在准入后失效，已取消派发；旧引擎不能发言。',
                                status=409)
                        else:
                            db.execute("UPDATE dispatch_permits SET state='TRANSMITTING',"
                                       'runtime_revision=?,updated=?,transmit_at=?,'
                                       "admission_hash='',admission_expires=0 WHERE id=?",
                                       (latest, now, now, permit_id))
                            row = db.execute('SELECT * FROM dispatch_permits WHERE id=?',
                                             (permit_id,)).fetchone()
                            outcome['result'] = dict(
                                permit=self._permit_public(row), stage='transmit_enter',
                                started=True, replayed=False, may_send=True,
                                note='已在最终入口消费准入；立即发送一次，之后只能提交真实回执。')
        if 'error' in outcome:
            raise outcome['error']
        return outcome['result']

    def check_inflight(self, permit_id, body):
        """Fence every partial nonblocking write against stop/revoke/old owner."""
        with self._read() as db:
            row = db.execute('SELECT * FROM dispatch_permits WHERE id=?', (permit_id,)).fetchone()
            if row is None or row['state'] != 'TRANSMITTING':
                raise EngineBlocked('permit_closed', '派发已结束，不能继续写入。', status=409)
            engine = db.execute('SELECT * FROM engines WHERE id=?', (row['engine_id'],)).fetchone()
            self._verify(engine, body.get('engine_token'), generation=row['generation'],
                         require_fresh=True, now=self.clock())
            if self._runtime_revision(db) != row['runtime_revision']:
                raise EngineBlocked('control_changed', '运行状态已变化，停止后续写入。', status=409)
            if self._authz(db) != row['authorization_revision']:
                raise EngineBlocked('authorization_changed', '授权已变化，停止后续写入。', status=409)
            lease = self._lease_row(db, row['account'], row['conversation'])
            if row['automatic'] and (not lease or lease['fencing_token'] != row['lease_fencing']
                    or lease['owner_engine'] != row['engine_id'] or lease['expires_at'] <= self.clock()):
                raise EngineBlocked('lease_lost', '消费者租约已失效。', status=409)
        self.control.check(category=row['category'], conversation_id=row['conversation'])
        return True

    def receipt(self, permit_id, body):
        if not isinstance(body, dict) or set(body) - {'engine_token', 'generation', 'outcome',
                                                      'result', 'error'}:
            raise EngineBlocked('invalid_argument', '回执字段无效。')
        outcome = body.get('outcome')
        if not isinstance(outcome, str) or outcome.lower() not in RECEIPT_STATES:
            raise EngineBlocked('invalid_argument', '回执结果只能是 done/failed/unknown。')
        target = RECEIPT_STATES[outcome.lower()]
        now = self.clock()
        with self._read() as db:
            permit = db.execute('SELECT * FROM dispatch_permits WHERE id=?', (permit_id,)).fetchone()
            if not permit:
                raise EngineBlocked('permit_missing', '派发预留不存在。', status=404)
            engine = db.execute('SELECT * FROM engines WHERE id=?', (permit['engine_id'],)).fetchone()
        self._verify(engine, body.get('engine_token'), generation=body.get('generation'),
                     allow_retired=True, now=now)
        result = _mapping(body.get('result'), '回执摘要', limit=4000)
        error = _text(body.get('error'), '错误说明', 1000, required=False)
        receipt = {}
        with self._txn() as db:
            current = db.execute('SELECT * FROM dispatch_permits WHERE id=?', (permit_id,)).fetchone()
            if not current:
                receipt['error'] = EngineBlocked('permit_missing', '派发预留不存在。', status=404)
            elif current['state'] == target:
                receipt['result'] = dict(permit=self._permit_public(current), receipt='recorded',
                                         replayed=True, retry_allowed=False,
                                         note='回执已记录，本次为重放；不会重复发送。')
            elif current['state'] in CLOSED_PERMIT_STATES:
                receipt['error'] = EngineBlocked('receipt_conflict',
                                                 f'派发已结束为 {current["state"]}，不能改写真实回执。',
                                                 status=409, state=current['state'])
            elif current['state'] != 'TRANSMITTING':
                receipt['error'] = EngineBlocked('receipt_not_transmitting',
                                                 '该派发尚未进入传输，不能提交投递回执。',
                                                 status=409, state=current['state'])
            else:
                db.execute('UPDATE dispatch_permits SET state=?,result=?,error_code=?,error=?,'
                           'receipt_at=?,updated=? WHERE id=?',
                           (target, _dump(result), outcome.lower() if error else '',
                            metadata(error), now, now, permit_id))
                row = db.execute('SELECT * FROM dispatch_permits WHERE id=?', (permit_id,)).fetchone()
                receipt['result'] = dict(permit=self._permit_public(row), receipt='recorded',
                                         replayed=False, retry_allowed=False,
                                         note=('回执未知：不自动重试、不显示成功，等待人工核对。'
                                               if target == 'UNKNOWN' else
                                               '回执已记录；该派发已结束。'))
        if 'error' in receipt:
            raise receipt['error']
        return receipt['result']

    def cancel(self, permit_id, *, operator='', reason='管理员取消派发'):
        now = self.clock()
        with self._txn() as db:
            row = db.execute('SELECT * FROM dispatch_permits WHERE id=?', (permit_id,)).fetchone()
            if not row:
                raise EngineBlocked('permit_missing', '派发预留不存在。', status=404)
            state = row['state']
            if state in ('RESERVED', 'PERMITTED'):
                db.execute("UPDATE dispatch_permits SET state='CANCELLED',error_code='cancelled',"
                           "error=?,updated=?,admission_hash='',admission_expires=0 WHERE id=?",
                           (metadata(f'{reason}（{operator or "管理员"}）'), now, permit_id))
                row = db.execute('SELECT * FROM dispatch_permits WHERE id=?', (permit_id,)).fetchone()
                result = dict(cancelled=True, in_flight=False, state=row['state'],
                              permit=self._permit_public(row),
                              note='尚未进入传输，已取消；不会发出该派发。')
            elif state == 'TRANSMITTING':
                db.execute('UPDATE dispatch_permits SET cancel_requested=1,updated=? WHERE id=?',
                           (now, permit_id))
                row = db.execute('SELECT * FROM dispatch_permits WHERE id=?', (permit_id,)).fetchone()
                result = dict(cancelled=False, in_flight=True, state=row['state'],
                              permit=self._permit_public(row),
                              note='已经进入传输，不能撤回；以真实回执为准，UNKNOWN 不自动重试。')
            else:
                result = dict(cancelled=False, in_flight=False, state=state,
                              permit=self._permit_public(row),
                              note='派发已结束；取消不改变真实回执。')
        return result

    def permits(self, *, state=None, engine_id=None, account=None, conversation=None,
                offset=0, limit=50):
        where, values = [], []
        if state:
            if state not in PERMIT_STATES:
                raise EngineBlocked('invalid_argument', '未知派发状态。')
            where.append('state=?'); values.append(state)
        if engine_id:
            where.append('engine_id=?'); values.append(str(engine_id))
        if account:
            where.append('account=?'); values.append(str(account))
        if conversation:
            where.append('conversation=?'); values.append(str(conversation))
        clause = (' WHERE ' + ' AND '.join(where)) if where else ''
        limit = max(1, min(int(limit or 50), 200))
        offset = max(0, int(offset or 0))
        with self._read() as db:
            total = db.execute('SELECT COUNT(*) FROM dispatch_permits' + clause,
                               values).fetchone()[0]
            rows = db.execute('SELECT * FROM dispatch_permits' + clause +
                              ' ORDER BY created DESC LIMIT ? OFFSET ?',
                              values + [limit, offset]).fetchall()
        return dict(permits=[self._permit_public(row) for row in rows], total=int(total),
                    offset=offset, limit=limit, has_more=offset + len(rows) < total,
                    generated_at=_iso(self.clock()),
                    stage_order=list(STAGE_ORDER),
                    note='RESERVED/PERMITTED 尚未传输；TRANSMITTING 不能撤回；UNKNOWN 是最终状态，不自动重试。')

    def summary(self):
        now = self.clock()
        with self._read() as db:
            engines = db.execute('SELECT state,expires_at FROM engines').fetchall()
            counts = dict(db.execute('SELECT state,COUNT(*) FROM dispatch_permits GROUP BY state').fetchall())
            leases = db.execute('SELECT COUNT(*) FROM activity_leases WHERE expires_at>?',
                                (now,)).fetchone()[0]
        active = sum(1 for row in engines if row['state'] == 'active' and float(row['expires_at']) > now)
        stale = sum(1 for row in engines if row['state'] == 'active' and float(row['expires_at']) <= now)
        open_count = sum(int(counts.get(name, 0))
                         for name in ('RESERVED', 'PERMITTED', 'TRANSMITTING'))
        return dict(engines=len(engines), active_engines=active, stale_engines=stale,
                    retired_engines=sum(1 for row in engines if row['state'] == 'retired'),
                    permits_open=open_count,
                    reserved=int(counts.get('RESERVED', 0)),
                    permitted=int(counts.get('PERMITTED', 0)),
                    transmitting=int(counts.get('TRANSMITTING', 0)),
                    unknown=int(counts.get('UNKNOWN', 0)),
                    active_leases=int(leases), generated_at=_iso(now))

    def retire_all(self, *, reason='组件退出', operator=''):
        now = self.clock()
        with self._txn() as db:
            engines = db.execute("UPDATE engines SET state='retired' WHERE state='active'").rowcount
            leases = db.execute('DELETE FROM activity_leases').rowcount
            permits = db.execute(
                "UPDATE dispatch_permits SET state='CANCELLED',error_code='engine_retired',"
                "error=?,updated=?,admission_hash='',admission_expires=0 "
                "WHERE state IN ('RESERVED','PERMITTED')",
                (metadata(f'{reason}（{operator or "退出协议"}）'), now)).rowcount
            transmitting = db.execute(
                "SELECT COUNT(*) FROM dispatch_permits WHERE state='TRANSMITTING'").fetchone()[0]
        return dict(engines_retired=int(engines), leases_released=int(leases),
                    permits_cancelled=int(permits), transmitting=int(transmitting),
                    note='已注销引擎并取消未传输的预留；在途传输不撤回，等待真实回执。')

    def stop_boundary(self, *, reason='统一停止', operator=''):
        """Cancel unconsumed admissions and report real transmissions.

        The cancellation and the count commit in one write transaction. A
        concurrent start() either committed before this call and is reported as
        transmitting, or blocks and then finds a cancelled permit. The caller
        must therefore treat `drained` as the only proof that no new send can
        begin after stop returns.
        """
        now = self.clock()
        with self._txn() as db:
            cancelled = db.execute(
                "UPDATE dispatch_permits SET state='CANCELLED',error_code='control_changed',"
                "error=?,updated=?,admission_hash='',admission_expires=0 "
                "WHERE state IN ('RESERVED','PERMITTED')",
                (metadata(f'{reason}（{operator or "统一停止"}）'), now)).rowcount
            transmitting = int(db.execute(
                "SELECT COUNT(*) FROM dispatch_permits WHERE state='TRANSMITTING'").fetchone()[0])
        return dict(schema=1, cancelled=int(cancelled), transmitting=transmitting,
                    drained=transmitting == 0, at=now,
                    note='停止已在同一事务内取消全部未消费准入；随后不会再开始新的发送。'
                         'TRANSMITTING 是停止前已消费准入的在途传输，如实报告，不声称已撤回。')
