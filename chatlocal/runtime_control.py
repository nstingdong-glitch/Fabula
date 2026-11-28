"""Unified runtime action registry and local control latch.

The console needs one place that answers what is running, what is queued and
which local control currently blocks new work. State lives in the existing
MCP access database, so an emergency stop survives an application restart.
No control path calls a model or an external service.
"""
import json
import hashlib
import math
import re
import sqlite3
import threading
import time
import uuid
import weakref
from contextlib import contextmanager
from contextvars import ContextVar

_instances = weakref.WeakKeyDictionary()
_instances_lock = threading.Lock()
_command_lock = threading.RLock()
_active_action = ContextVar('tulpa_runtime_action', default=None)
_active_effect = ContextVar('tulpa_runtime_effect', default='')


def metadata(value, depth=0):
    """Default ledger keeps bounded metadata, never request bodies or secrets."""
    if depth > 6:
        return '[未采集]'
    if isinstance(value, dict):
        result = {}
        for key, item in list(value.items())[:40]:
            key = str(key)[:80]
            if re.search(r'key|token|authorization|cookie|password|secret|credential', key, re.I) and key not in ('total_tokens', 'input_tokens', 'output_tokens', 'prompt_tokens', 'completion_tokens'):
                result[key] = '[已脱敏]'
            elif re.search(r'reasoning|thought|messages|prompt|content|body|answer|response|text', key, re.I):
                result[key] = '[未采集]'
            else:
                result[key] = metadata(item, depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [metadata(item, depth + 1) for item in value[:40]]
    if isinstance(value, str):
        value = re.split(r'\n发送[：:]', value, maxsplit=1)[0]
        value = re.sub(r'(?i)(?:authorization\s*:\s*)?Bearer\s+\S+', '[已脱敏]', value)
        value = re.sub(r'(?i)(?:api[_-]?key|access[_-]?token|password|secret)\s*[:=]\s*\S+', '[已脱敏]', value)
        value = re.sub(r'\bsk-[A-Za-z0-9_-]{12,}', '[已脱敏]', value)
        return value[:1000]
    return value if value is None or type(value) in (bool, int, float) else '[未采集]'

# Tools that stay reachable while the emergency latch is engaged, so an
# operator can still inspect state and stop sessions.
SAFE_TOOLS = {
    'stop_chat_session', 'get_chat_session', 'list_chat_sessions',
    'list_chat_groups', 'list_chat_personas', 'get_qq_operation',
}

# Tool name -> behavior switch. Kept explicit so a new tool cannot silently
# bypass a category the user disabled in the console.
TOOL_SWITCHES = {
    'send_qq_message': 'send', 'send_chat_message': 'send', 'send_chat_reply': 'send',
    'send_chat_sticker': 'sticker_send', 'collect_chat_sticker': 'sticker_autocollect',
    'react_to_chat_message': 'reactions',
    'search_files': 'external_tools', 'search_file_content': 'external_tools',
    'read_qq_group': 'onebot', 'get_group_knowledge': 'onebot',
    'manage_qq_group': 'group_manage', 'prepare_file': 'external_tools',
    'download_file': 'external_tools',
    'note_chat_sticker': 'sticker_autocollect',
}

SWITCH_LABELS = {
    'proactive_interjection': '主动插话',
    'proactive_topic': '主动话题',
    'web_search': '联网检索',
    'external_tools': '外部工具/文件',
    'send': '发送消息',
    'reactions': '消息回应',
    'sticker_send': '发送表情',
    'sticker_autocollect': '自动收藏表情',
    'memory_write': '写入长期记忆',
    'memory_organize': '自动整理记忆',
    'dsh_dispatch': 'DSH 项目派发',
    'onebot': 'OneBot 直连读取',
    'group_manage': '群管理',
    'emotion': '人格情绪',
}
DEFAULT_SWITCHES = {name: True for name in SWITCH_LABELS}
SUPPORTED_SWITCHES = {'send', 'reactions', 'sticker_send', 'sticker_autocollect',
                      'web_search', 'external_tools', 'onebot', 'group_manage',
                      'proactive_interjection', 'proactive_topic', 'memory_write'}

# Categories that start a new external side effect or a charged request the
# console can actually prevent. Read-only waits and inspections stay open.
SIDE_EFFECT_CATEGORIES = {'send', 'reactions', 'sticker_send', 'sticker_autocollect',
                          'group_manage', 'dsh_dispatch', 'memory_write',
                          'memory_organize', 'external_tools'}
MODES = ('auto', 'observe', 'manual')
APPROVABLE_CATEGORIES = SUPPORTED_SWITCHES.intersection(SIDE_EFFECT_CATEGORIES) | {'memory_write'}
MODE_NOTES = {
    'auto': '默认自动：受管路径按现有权限与开关执行。',
    'observe': '只观察：阻止已接线的 MCP 发送、表情/收藏、文件工具与学习写入；接收仍可用。外部模型/控制器/DSH 和原生记忆尚未接管，不能保证其无新费用。',
    'manual': '人工批准：批准绑定具体受管动作与范围；同一动作的多次边界检查复用短租约，仍检查权限、目标、时效与去重；未提供人工编辑发送草稿。',
}

# Capability catalogue. "observe" states what the backend can actually see;
# "control" is the strongest action the backend can honour. Anything not
# implemented is reported as unsupported instead of implied.
CATALOG = [
    dict(category='receive', label='消息接收与合批', observe=True, pause=True, cancel=False,
         disable=False, takeover=False, uncontrollable='已由 OneBot 推送的事件不可撤回'),
    dict(category='participate_judge', label='MCP 接话规划', observe=True, pause=True, cancel=True,
         disable=False, takeover=False,
         uncontrollable='外部 Agent 模型请求未受管；只观察/人工批准只作用于 Tulpa 侧副作用'),
    dict(category='model_request', label='内置模型请求／外部模型边界', observe=True, pause=True, cancel=False,
         disable=True, takeover=False,
         uncontrollable='内置控制器请求前检查群暂停、发送与主动行为开关；已进入远端的请求无法撤回，外部 Agent 模型请求仍未受管'),
    dict(category='master_command', label='主人本地指令', observe=True, pause=False, cancel=False,
         disable=False, takeover=False,
         uncontrollable='只作用于 Tulpa 本地会话/队列；外部控制器与已交出的远端请求未接管'),
    dict(category='tool', label='MCP 会话工具', observe=True, pause=True, cancel=True,
         disable=True, takeover=False, uncontrollable='已交给远端接口的调用'),
    dict(category='memory', label='原生长期记忆', observe=False, pause=True, cancel=False,
         disable=True, takeover=False, uncontrollable='内置群聊写入受 memory_write 控制；既有自动整理仍需独立记忆开关与预算，外部模型不可控'),
    dict(category='sticker', label='内置群聊／MCP 表情与收藏', observe=False, pause=True, cancel=False,
         disable=True, takeover=False, uncontrollable='QQ 已接受的收藏；独立媒体操作未注册可取消动作'),
    dict(category='send', label='草稿与分条发送', observe=True, pause=True, cancel=True,
         disable=True, takeover=False, uncontrollable='内置群聊与 MCP 发送受管；已交给 QQ 的消息无法撤回；人工编辑草稿未接入'),
    dict(category='dsh_dispatch', label='DSH 派发与回报', observe=False, pause=False, cancel=False,
         disable=False, takeover=False,
         uncontrollable='独立控制器与原生工作区/DSH 未接入，不能阻止其派发或确认进程退出'),
]

ACTIVE_STATES = ('PENDING', 'QUEUED', 'RUNNING', 'CANCEL_REQUESTED', 'UNKNOWN')
CLOSED_STATES = ('SUCCEEDED', 'FAILED', 'CANCELLED')


class ControlBlocked(ValueError):
    def __init__(self, code, message, *, revision=None, scope=None):
        super().__init__(message)
        self.code, self.revision, self.scope = code, revision, scope


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def control_for(access):
    """One registry per access object so in-process callers share the latch."""
    with _instances_lock:
        control = _instances.get(access)
        if control is None:
            control = RuntimeControl(access)
            _instances[access] = control
        return control


class RuntimeControl:
    def __init__(self, access, *, clock=time.time):
        self.access, self.clock = access, clock
        self._transaction = threading.local()
        self.command_lock = _command_lock
        from .emergency_latch import for_database
        self.local_stop = for_database(access.path)
        self._dispatch_gate = None
        with access.connect() as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runtime_control'").fetchone():
                rows = db.execute('SELECT id,emergency,revision FROM runtime_control').fetchall()
                if (len(rows) != 1 or rows[0]['id'] != 1 or rows[0]['emergency'] not in (0, 1)
                        or not isinstance(rows[0]['revision'], int) or rows[0]['revision'] < 1):
                    raise sqlite3.DatabaseError('Critical runtime state missing or invalid; refusing startup')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS runtime_control(
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    revision INTEGER NOT NULL DEFAULT 1,
                    emergency INTEGER NOT NULL DEFAULT 0,
                    emergency_reason TEXT NOT NULL DEFAULT '',
                    emergency_by TEXT NOT NULL DEFAULT '',
                    emergency_since REAL NOT NULL DEFAULT 0,
                    mode TEXT NOT NULL DEFAULT 'auto',
                    mode_by TEXT NOT NULL DEFAULT '',
                    mode_updated REAL NOT NULL DEFAULT 0,
                    updated REAL NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS runtime_pauses(
                    scope_type TEXT NOT NULL, scope_id TEXT NOT NULL,
                    until REAL NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '',
                    operator TEXT NOT NULL DEFAULT '', updated REAL NOT NULL,
                    PRIMARY KEY(scope_type,scope_id));
                CREATE TABLE IF NOT EXISTS runtime_switches(
                    category TEXT NOT NULL, scope_type TEXT NOT NULL, scope_id TEXT NOT NULL,
                    enabled INTEGER NOT NULL, operator TEXT NOT NULL DEFAULT '',
                    updated REAL NOT NULL, PRIMARY KEY(category,scope_type,scope_id));
                CREATE TABLE IF NOT EXISTS runtime_actions(
                    id TEXT PRIMARY KEY, trace_id TEXT NOT NULL, parent_id TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL, state TEXT NOT NULL, scope_type TEXT NOT NULL DEFAULT '',
                    scope_id TEXT NOT NULL DEFAULT '', grant_id TEXT NOT NULL DEFAULT '',
                    session_id TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '', created REAL NOT NULL, started REAL NOT NULL DEFAULT 0,
                    finished REAL NOT NULL DEFAULT 0, updated REAL NOT NULL,
                    detail TEXT NOT NULL DEFAULT '{}');
                CREATE INDEX IF NOT EXISTS runtime_actions_created ON runtime_actions(created);
                CREATE INDEX IF NOT EXISTS runtime_actions_state ON runtime_actions(state);
                CREATE TABLE IF NOT EXISTS runtime_events(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, trace_id TEXT NOT NULL,
                    action_id TEXT NOT NULL, kind TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '{}', at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS runtime_commands(
                    idempotency_key TEXT PRIMARY KEY, command TEXT NOT NULL,
                    result TEXT NOT NULL, at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS runtime_approvals(
                    id TEXT PRIMARY KEY, category TEXT NOT NULL,
                    scope_type TEXT NOT NULL, scope_id TEXT NOT NULL DEFAULT '',
                    max_uses INTEGER NOT NULL DEFAULT 1, used INTEGER NOT NULL DEFAULT 0,
                    expires REAL NOT NULL DEFAULT 0, lease_seconds REAL NOT NULL DEFAULT 120,
                    lease_until REAL NOT NULL DEFAULT 0, operator TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT '', revoked INTEGER NOT NULL DEFAULT 0,
                    created REAL NOT NULL, updated REAL NOT NULL);
            ''')
            # Existing databases predate the operating mode; migrate in place.
            columns = {row['name'] for row in db.execute('PRAGMA table_info(runtime_control)')}
            for name, definition in [('mode', "TEXT NOT NULL DEFAULT 'auto'"),
                                     ('mode_by', "TEXT NOT NULL DEFAULT ''"),
                                     ('mode_updated', 'REAL NOT NULL DEFAULT 0')]:
                if name not in columns:
                    db.execute(f'ALTER TABLE runtime_control ADD COLUMN {name} {definition}')
            if 'lease_key' not in {row['name'] for row in db.execute('PRAGMA table_info(runtime_approvals)')}:
                db.execute("ALTER TABLE runtime_approvals ADD COLUMN lease_key TEXT NOT NULL DEFAULT ''")
                # Old unbound leases must not remain reusable by arbitrary work.
                db.execute('UPDATE runtime_approvals SET lease_until=0')
            db.execute('INSERT OR IGNORE INTO runtime_control(id,revision,updated) VALUES(1,1,?)', (self.clock(),))
            if 'emergency_pending' not in {r['name'] for r in db.execute('PRAGMA table_info(runtime_control)')}:
                db.execute('ALTER TABLE runtime_control ADD COLUMN emergency_pending INTEGER NOT NULL DEFAULT 0')
        self._ensure_defaults()

    def _ensure_defaults(self):
        # Explicit rows make the effective value and its source visible.
        with self._connect() as db:
            for name, enabled in DEFAULT_SWITCHES.items():
                db.execute('INSERT OR IGNORE INTO runtime_switches(category,scope_type,scope_id,enabled,operator,updated) '
                           'VALUES(?,?,?,?,\'default\',?)', (name, 'global', '', 1 if enabled else 0, self.clock()))

    def _row(self, db):
        raw = db.execute('SELECT * FROM runtime_control WHERE id=1').fetchone()
        if raw is None:
            raise sqlite3.DatabaseError('Runtime state missing; refusing execution')
        row = dict(raw)
        row['emergency_persisted'] = bool(row['emergency'])
        row['emergency'] = bool(row['emergency'] or row.get('emergency_pending') or self.local_stop.event.is_set())
        return row

    def revision(self):
        with self._connect() as db:
            return self._row(db)['revision']

    def _bump(self, db):
        db.execute('UPDATE runtime_control SET revision=revision+1,updated=? WHERE id=1', (self.clock(),))
        return self._row(db)['revision']

    def _idempotent(self, key, command, action):
        if not isinstance(key, str) or len(key) > 80:
            raise ValueError('幂等编号必须是最多 80 字符的字符串。')
        command = hashlib.sha256(command.encode('utf-8')).hexdigest()
        # The receipt and mutation commit together. BEGIN IMMEDIATE also
        # serializes other registry objects/processes using this SQLite file.
        with self.command_lock, self.access.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._transaction.replayed = False
            old = db.execute('SELECT command,result FROM runtime_commands WHERE idempotency_key=?', (key,)).fetchone() if key else None
            if old:
                if old['command'] != command:
                    raise ControlBlocked('idempotency_conflict', '同一幂等编号已用于不同命令或参数。')
                self._transaction.replayed = True
                return json.loads(old['result'])
            self._transaction.db = db
            try:
                result = action()
                if key:
                    db.execute('INSERT INTO runtime_commands(idempotency_key,command,result,at) VALUES(?,?,?,?)',
                               (key, command, dump(result), self.clock()))
                return result
            finally:
                del self._transaction.db

    @contextmanager
    def _connect(self):
        active = getattr(self._transaction, 'db', None)
        if active is not None:
            yield active
        else:
            with self.access.connect() as db:
                yield db

    @property
    def command_replayed(self):
        return getattr(self._transaction, 'replayed', False)

    def complete_receipt(self, key, result):
        if key:
            with self._connect() as db:
                db.execute('UPDATE runtime_commands SET result=? WHERE idempotency_key=?', (dump(result), key))

    @contextmanager
    def bind_action(self, action_id):
        token = _active_action.set((self, action_id))
        try:
            yield
        finally:
            _active_action.reset(token)

    @contextmanager
    def bind_effect(self, effect_id, *, inherit=False):
        identity = _active_effect.get() if inherit and _active_effect.get() else str(effect_id)
        token = _active_effect.set(identity)
        try:
            yield
        finally:
            _active_effect.reset(token)

    def check_action(self, action_id):
        with self._connect() as db:
            row = db.execute('SELECT state FROM runtime_actions WHERE id=?', (action_id,)).fetchone()
        if row and row['state'] in ('CANCEL_REQUESTED', 'CANCELLED'):
            raise ControlBlocked('action_cancelled', '动作已请求取消，未开始后续操作。')
        return True

    def snapshot(self):
        now = self.clock()
        with self._connect() as db:
            row = self._row(db)
            pauses = [dict(r) for r in db.execute('SELECT * FROM runtime_pauses WHERE until=0 OR until>?', (now,))]
            switches = [dict(r) for r in db.execute('SELECT * FROM runtime_switches ORDER BY category,scope_type')]
            approvals = [dict(a, revoked=bool(a['revoked']), active=bool(
                not a['revoked'] and (a['expires'] == 0 or a['expires'] > now)
                and (a['used'] < a['max_uses'] or a['lease_until'] > now)))
                for a in db.execute('SELECT * FROM runtime_approvals ORDER BY created DESC LIMIT 50')]
        return dict(revision=row['revision'], emergency=bool(row['emergency']),
                    emergency_persistence_confirmed=bool(row['emergency_persisted']),
                    emergency_pending=bool(row.get('emergency_pending')),
                    emergency_reason=row['emergency_reason'], emergency_by=row['emergency_by'],
                    emergency_since=row['emergency_since'], updated=row['updated'],
                    mode=row['mode'], mode_by=row['mode_by'], mode_updated=row['mode_updated'],
                    modes=[dict(id=name, note=MODE_NOTES[name]) for name in MODES],
                    side_effect_categories=sorted(APPROVABLE_CATEGORIES),
                    approvals=approvals,
                    pauses=[dict(p, active=bool(p['until'] == 0 or p['until'] > now)) for p in pauses],
                    switches=[dict(s, enabled=bool(s['enabled'])) for s in switches],
                    catalog=CATALOG,
                    managed_scope='MCP 工具与发送边界；外部控制器/原生模型/工作区/DSH 未接入',
                    switches_catalog=[dict(id=k, label=v) for k, v in SWITCH_LABELS.items() if k in SUPPORTED_SWITCHES],
                    unsupported_switches=[dict(id=k, label=v, reason='尚未接入执行点，不能报告已生效')
                                          for k, v in SWITCH_LABELS.items() if k not in SUPPORTED_SWITCHES])

    def brief(self):
        with self._connect() as db:
            row = self._row(db)
        return dict(revision=row['revision'], emergency=bool(row['emergency']), mode=row['mode'])

    def mode(self):
        with self._connect() as db:
            row = self._row(db)
        return dict(mode=row['mode'], mode_by=row['mode_by'], mode_updated=row['mode_updated'],
                    revision=row['revision'], modes=[dict(id=name, note=MODE_NOTES[name]) for name in MODES],
                    side_effect_categories=sorted(APPROVABLE_CATEGORIES),
                    unmanaged_side_effect_categories=sorted(SIDE_EFFECT_CATEGORIES - APPROVABLE_CATEGORIES))

    def set_mode(self, mode, *, operator='', idempotency_key=''):
        if mode not in MODES:
            raise ControlBlocked('invalid_mode', '运行模式只能是 auto/observe/manual。')

        def action():
            with self._connect() as db:
                old = self._row(db)['mode']
                if old != mode:
                    db.execute('UPDATE runtime_control SET mode=?,mode_by=?,mode_updated=?,'
                               'updated=?,revision=revision+1 WHERE id=1',
                               (mode, metadata(str(operator))[:80], self.clock(), self.clock()))
                row = self._row(db)
            return dict(mode=row['mode'], changed=old != mode, revision=row['revision'],
                        mode_by=row['mode_by'], mode_updated=row['mode_updated'],
                        note=MODE_NOTES[mode])
        return self._idempotent(idempotency_key, dump(['mode', mode, operator]), action)

    def approve(self, category, *, scope_type='global', scope_id='', uses=1, lease_seconds=120,
                expires=0, operator='', reason='', idempotency_key=''):
        if category != '*' and category not in SIDE_EFFECT_CATEGORIES:
            raise ControlBlocked('unknown_category', '批准类别必须是副作用类别或 *。')
        if category != '*' and category not in APPROVABLE_CATEGORIES:
            raise ControlBlocked('unsupported_behavior', '此类别尚无受管执行点，不能下发有效批准。')
        if scope_type not in ('global', 'group', 'session'):
            raise ControlBlocked('invalid_scope', '批准范围只能是 global/group/session。')
        if scope_type != 'global' and not str(scope_id or ''):
            raise ControlBlocked('invalid_scope', '请提供批准范围的具体标识。')
        if type(uses) is not int or not 1 <= uses <= 20:
            raise ControlBlocked('invalid_uses', '批准次数必须是 1–20 的整数。')
        lease_seconds = float(lease_seconds or 0)
        if not math.isfinite(lease_seconds) or not 0 <= lease_seconds <= 3600:
            raise ControlBlocked('invalid_lease', '批准租约必须是 0–3600 秒。')
        expires = float(expires or 0)
        if not math.isfinite(expires) or (expires and expires < self.clock()):
            raise ControlBlocked('invalid_until', '批准到期时间必须晚于当前时间；长期有效请传 0。')
        scope_id = '' if scope_type == 'global' else str(scope_id)

        def action():
            now = self.clock()
            aid = uuid.uuid4().hex
            with self._connect() as db:
                db.execute('INSERT INTO runtime_approvals(id,category,scope_type,scope_id,max_uses,used,'
                           'expires,lease_seconds,lease_until,operator,reason,revoked,created,updated) '
                           'VALUES(?,?,?,?,?,0,?,?,0,?,?,0,?,?)',
                           (aid, category, scope_type, scope_id, uses, expires, lease_seconds,
                            metadata(str(operator))[:80], metadata(str(reason))[:300], now, now))
                revision = self._bump(db)
            return dict(approval=dict(id=aid, category=category, scope=f'{scope_type}:{scope_id}',
                                      max_uses=uses, used=0, expires=expires,
                                      lease_seconds=lease_seconds, active=True),
                        revision=revision,
                        note='一次性批准；同一轮多个边界复用短租约，不重复扣减。')
        return self._idempotent(idempotency_key, dump(['approve', category, scope_type, scope_id,
                                                        uses, lease_seconds, expires, operator, reason]), action)

    def approvals(self, *, active_only=True):
        now = self.clock()
        with self._connect() as db:
            rows = [dict(r) for r in db.execute('SELECT * FROM runtime_approvals ORDER BY created DESC LIMIT 100')]
        for row in rows:
            row['revoked'] = bool(row['revoked'])
            row['active'] = bool(not row['revoked'] and (row['expires'] == 0 or row['expires'] > now)
                                 and (row['used'] < row['max_uses'] or row['lease_until'] > now))
            row['scope'] = f"{row['scope_type']}:{row['scope_id']}"
        if active_only:
            rows = [row for row in rows if row['active']]
        return dict(approvals=rows, total=len(rows))

    def revoke_approval(self, approval_id, *, operator='', idempotency_key=''):
        def action():
            with self._connect() as db:
                changed = db.execute('UPDATE runtime_approvals SET revoked=1,lease_until=0,updated=? '
                                     'WHERE id=? AND revoked=0', (self.clock(), approval_id)).rowcount
                current = db.execute('SELECT revoked FROM runtime_approvals WHERE id=?', (approval_id,)).fetchone()
                if not current:
                    raise ControlBlocked('approval_missing', '批准记录不存在。')
                revision = self._bump(db) if changed else self._row(db)['revision']
            return dict(approval_id=approval_id, revoked=bool(current['revoked']), changed=bool(changed), revision=revision,
                        note='已撤销的批准立即失效；不会撤销已经发出的外部操作。')
        return self._idempotent(idempotency_key, dump(['revoke_approval', approval_id, operator]), action)

    def _consume_approval(self, db, category, *, conversation_id=None, session_id=None):
        now = self.clock()
        if category not in APPROVABLE_CATEGORIES:
            return None
        effect = _active_effect.get()
        if not effect:
            return None
        lease_key = hashlib.sha256(dump([effect, category, conversation_id or session_id]).encode()).hexdigest()
        rows = db.execute('SELECT * FROM runtime_approvals WHERE revoked=0 '
                          'AND (used<max_uses OR lease_until>?) '
                          'AND (expires=0 OR expires>?) ORDER BY scope_type DESC,created',
                          (now, now)).fetchall()
        for row in rows:
            if row['category'] not in ('*', category):
                continue
            scope_ok = (row['scope_type'] == 'global'
                        or (row['scope_type'] == 'group' and conversation_id and row['scope_id'] == conversation_id)
                        or (row['scope_type'] == 'session' and session_id and row['scope_id'] == session_id))
            if not scope_ok:
                continue
            if row['lease_key'] == lease_key and row['lease_until'] > now:
                return row
            if row['used'] >= row['max_uses']:
                continue
            db.execute('UPDATE runtime_approvals SET used=used+1,lease_until=?,lease_key=?,updated=? WHERE id=?',
                       (now + row['lease_seconds'], lease_key, now, row['id']))
            return db.execute('SELECT * FROM runtime_approvals WHERE id=?', (row['id'],)).fetchone()
        return None

    def _pause_for(self, db, *, conversation_id=None, persona=None, session_scope=None):
        now = self.clock()
        rows = db.execute('SELECT * FROM runtime_pauses WHERE until=0 OR until>?', (now,)).fetchall()
        for row in rows:
            if row['scope_type'] == 'global':
                return row
            if row['scope_type'] == 'group' and conversation_id and row['scope_id'] == conversation_id:
                return row
            if row['scope_type'] == 'persona' and persona and row['scope_id'] == persona:
                return row
            if row['scope_type'] == 'session' and session_scope and row['scope_id'] == session_scope:
                return row
        return None

    def _switch_off(self, db, category, *, conversation_id=None, persona=None):
        rows = db.execute('SELECT * FROM runtime_switches WHERE category=?', (category,)).fetchall()
        effective = True
        for row in rows:
            if row['scope_type'] == 'global':
                effective = bool(row['enabled'])
        for row in rows:
            if row['scope_type'] == 'group' and conversation_id and row['scope_id'] == conversation_id:
                effective = bool(row['enabled'])
            if row['scope_type'] == 'persona' and persona and row['scope_id'] == persona:
                effective = bool(row['enabled'])
        return not effective

    def check(self, *, category=None, conversation_id=None, persona=None, session_id=None,
              allow_when_stopped=False):
        """Local high-priority gate, evaluated immediately before work starts."""
        if self.local_stop.event.is_set() and not allow_when_stopped:
            raise ControlBlocked('emergency_stop', '本进程急停已锁存；新的动作被阻止。', scope='global')
        active = _active_action.get()
        if active and active[0].access.path == self.access.path:
            self.check_action(active[1])
            if active[1] and not session_id:
                session_id = self.action(active[1])['session_id'] or None
        with self._connect() as db:
            if category in SIDE_EFFECT_CATEGORIES and not db.in_transaction:
                db.execute('BEGIN IMMEDIATE')
            row = self._row(db)
            revision = row['revision']
            if row['emergency'] and not allow_when_stopped:
                raise ControlBlocked('emergency_stop',
                                     '全局急停已锁存，新的请求、工具与发送被阻止；请在控制台显式恢复。',
                                     revision=revision, scope='global')
            pause = self._pause_for(db, conversation_id=conversation_id, persona=persona,
                                    session_scope=session_id)
            if pause and not allow_when_stopped:
                raise ControlBlocked('paused',
                                     f"已暂停：{pause['reason'] or '管理员暂停'}（{pause['scope_type']}:{pause['scope_id']}）。",
                                     revision=revision, scope=f"{pause['scope_type']}:{pause['scope_id']}")
            if category and self._switch_off(db, category, conversation_id=conversation_id, persona=persona):
                raise ControlBlocked('behavior_disabled',
                                     f'行为开关“{SWITCH_LABELS.get(category, category)}”已关闭，未执行。',
                                     revision=revision, scope=category)
            mode = row['mode']
            if category in SIDE_EFFECT_CATEGORIES and mode != 'auto':
                if mode == 'observe':
                    raise ControlBlocked('observe_only',
                                         '当前为只观察模式：不启动新的收费请求或外部副作用；读取与等待仍可用。',
                                         revision=revision, scope=category)
                if self._consume_approval(db, category, conversation_id=conversation_id,
                                          session_id=session_id) is None:
                    raise ControlBlocked('approval_required',
                                         '当前为人工接管模式：该副作用需要管理员一次性批准后才会执行。',
                                         revision=revision, scope=category)
        return True

    def check_tool(self, name, *, conversation_id=None, persona=None, session_id=None):
        if name in SAFE_TOOLS:
            return True
        if session_id:
            with self._connect() as db:
                row = db.execute('SELECT conversation_id,persona_preset FROM chat_sessions WHERE id=?', (session_id,)).fetchone()
            if row:
                conversation_id, persona = row['conversation_id'], row['persona_preset']
        switch = TOOL_SWITCHES.get(name)
        self.check(category=switch, conversation_id=conversation_id, persona=persona, session_id=session_id)
        return True

    def attach_dispatch(self, gate):
        """Wire the final admission boundary owned by the engine registry.

        The gate is called only after the control transaction commits; calling
        it inside BEGIN IMMEDIATE would nest two writers on the same database.
        """
        self._dispatch_gate = gate
        return gate

    def _stop_dispatch(self, result, *, reason):
        gate = self._dispatch_gate
        if gate is None:
            result['dispatch'] = dict(schema=1, available=False, cancelled=0, transmitting=0,
                                      drained=False, gateway='not_attached',
                                      note='派发准入边界未安装；不能由本次停止证明新的发送已不可能开始。')
            return result
        try:
            result['dispatch'] = dict(gate.stop_boundary(reason=reason), available=True)
        except Exception:
            result['dispatch'] = dict(schema=1, available=False, cancelled=0, transmitting=0,
                                      drained=False, gateway='error',
                                      note='派发准入边界未能确认；停止仍已锁存，但未消费的准入结果未知。')
        return result

    def engage_emergency(self, operator, reason='管理员全局急停', idempotency_key=''):
        if not isinstance(idempotency_key, str) or len(idempotency_key) > 80:
            raise ValueError('幂等编号必须是最多 80 字符的字符串。')
        command = dump(['emergency.engage', operator, str(reason)])
        with self.local_stop.lock:
            was_stopped = self.local_stop.event.is_set()
            epoch = self.local_stop.engage()
        # A retry of a previously completed stop must not re-stop a recovered run.
        if idempotency_key:
            try:
                with self.access.connect() as db:
                    old = db.execute('SELECT command,result FROM runtime_commands WHERE idempotency_key=?',
                                     (idempotency_key,)).fetchone()
                if old:
                    if old['command'] != hashlib.sha256(command.encode()).hexdigest():
                        if not was_stopped:
                            self.local_stop.release(epoch)
                        raise ControlBlocked('idempotency_conflict', '同一幂等编号已用于不同命令或参数。')
                    self._transaction.replayed = True
                    if not was_stopped:
                        self.local_stop.release(epoch)
                    return json.loads(old['result'])
            except (sqlite3.Error, OSError):
                pass
        def action():
            with self._connect() as db:
                if self._row(db)['emergency_persisted']:
                    return dict(emergency=True, revision=self._row(db)['revision'], changed=False,
                                note='急停已处于锁存状态。')
                now = self.clock()
                db.execute('UPDATE runtime_control SET emergency=1,emergency_reason=?,emergency_by=?,'
                           'emergency_since=?,updated=?,revision=revision+1 WHERE id=1',
                           (metadata(str(reason))[:500], str(operator)[:80], now, now))
                revision = self._row(db)['revision']
            return dict(emergency=True, revision=revision, changed=True,
                        cleanup='pending', stopped_sessions=None,
                        note='已锁存受管 MCP 工具与发送；清理待确认，外部控制器/原生模型/DSH 未接管，已交给 QQ 的消息无法撤回。')
        try:
            # Separate durable intent survives a rejected final emergency UPDATE.
            # If ALL writes fail, local_stop still blocks this process; no claim
            # is made that such an unconfirmed stop survives a process restart.
            with self.access.connect() as db:
                db.execute('UPDATE runtime_control SET emergency_pending=1 WHERE id=1')
            result = self._idempotent(idempotency_key, command, action)
            result['persistence_confirmed'] = True
        except (sqlite3.Error, OSError):
            self._transaction.replayed = False
            result = dict(emergency=True, changed=True, persistence_confirmed=False,
                          error_code='stop_persistence_unconfirmed', cleanup='pending',
                          note='本进程已阻断；急停持久化未确认，不能声称重启安全。请排查本地存储。')
        if result.get('emergency') and not self.command_replayed:
            self._stop_dispatch(result, reason=f'{reason}（急停）')
            try:
                self.complete_receipt(idempotency_key, result)
            except (sqlite3.Error, OSError):
                result['persistence_confirmed'] = False
        return result

    def release_emergency(self, operator, reason='管理员显式恢复', idempotency_key=''):
        epoch = self.local_stop.epoch
        def action():
            with self._connect() as db:
                if not self._row(db)['emergency']:
                    return dict(emergency=False, revision=self._row(db)['revision'], changed=False,
                                note='急停未处于锁存状态。')
                db.execute('INSERT OR IGNORE INTO runtime_pauses(scope_type,scope_id,until,reason,operator,updated) '
                           'VALUES(?,?,0,?,?,?)', ('global', '', '急停解除后保持暂停，请显式恢复',
                                                    str(operator)[:80], self.clock()))
                db.execute('UPDATE runtime_control SET emergency=0,emergency_pending=0,emergency_reason=\'\',emergency_by=\'\','
                           'emergency_since=0,updated=?,revision=revision+1 WHERE id=1', (self.clock(),))
                revision = self._row(db)['revision']
            return dict(emergency=False, revision=revision, changed=True,
                        note='已解除急停；聊天不会自动恢复，需要用户重新继续。')
        result = self._idempotent(idempotency_key, dump(['emergency.release', operator, str(reason)]), action)
        if not self.command_replayed and not self.local_stop.release(epoch):
            raise ControlBlocked('control_changed', '解除期间收到新的急停；本进程继续阻断，请刷新状态。')
        return result

    def pause(self, scope_type, scope_id, *, until=0, reason='', operator='', idempotency_key=''):
        if scope_type not in ('global', 'group', 'persona', 'session'):
            raise ControlBlocked('invalid_scope', '暂停范围只能是 global/group/persona/session。')
        if scope_type != 'global' and not str(scope_id or ''):
            raise ControlBlocked('invalid_scope', '请提供暂停范围的具体标识。')
        until = float(until or 0)
        if not math.isfinite(until) or (until and until < self.clock()):
            raise ControlBlocked('invalid_until', '暂停结束时间必须晚于当前时间；永久暂停请传 0。')
        scope_id = '' if scope_type == 'global' else str(scope_id)

        def action():
            with self._connect() as db:
                db.execute('INSERT INTO runtime_pauses(scope_type,scope_id,until,reason,operator,updated) '
                           'VALUES(?,?,?,?,?,?) ON CONFLICT(scope_type,scope_id) DO UPDATE SET '
                           'until=excluded.until,reason=excluded.reason,operator=excluded.operator,updated=excluded.updated',
                           (scope_type, scope_id, until, metadata(str(reason))[:500], str(operator)[:80], self.clock()))
                revision = self._bump(db)
            return dict(paused=True, scope=f'{scope_type}:{scope_id}', until=until, revision=revision)
        result = self._idempotent(idempotency_key,
                                  dump(['pause', scope_type, scope_id, until, str(reason), operator]), action)
        if scope_type == 'global' and result.get('paused') and not self.command_replayed:
            self._stop_dispatch(result, reason=reason or '全局暂停')
            self.complete_receipt(idempotency_key, result)
        return result

    def release_pause(self, scope_type, scope_id='', idempotency_key=''):
        if scope_type not in ('global', 'group', 'persona', 'session') or (scope_type != 'global' and not scope_id):
            raise ControlBlocked('invalid_scope', '请提供有效暂停范围及标识。')
        scope_id = '' if scope_type == 'global' else str(scope_id or '')

        def action():
            with self._connect() as db:
                changed = db.execute('DELETE FROM runtime_pauses WHERE scope_type=? AND scope_id=?',
                                     (scope_type, scope_id)).rowcount
                revision = self._bump(db) if changed else self._row(db)['revision']
            return dict(paused=False, scope=f'{scope_type}:{scope_id}', changed=bool(changed), revision=revision)
        return self._idempotent(idempotency_key, dump(['resume_pause', scope_type, scope_id]), action)

    def set_switch(self, category, enabled, *, scope_type='global', scope_id='', operator='', idempotency_key=''):
        if type(enabled) is not bool:
            raise ValueError('enabled 必须是布尔值。')
        if category not in SWITCH_LABELS:
            raise ControlBlocked('unknown_category', '未知行为类别。')
        if category not in SUPPORTED_SWITCHES:
            raise ControlBlocked('unsupported_behavior', '此行为尚未接入执行点，未修改开关。')
        if scope_type not in ('global', 'group', 'persona'):
            raise ControlBlocked('invalid_scope', '行为开关范围只能是 global/group/persona。')
        scope_id = '' if scope_type == 'global' else str(scope_id or '')
        if scope_type != 'global' and not scope_id:
            raise ControlBlocked('invalid_scope', '请提供开关范围的具体标识。')

        def action():
            with self._connect() as db:
                db.execute('INSERT INTO runtime_switches(category,scope_type,scope_id,enabled,operator,updated) '
                           'VALUES(?,?,?,?,?,?) ON CONFLICT(category,scope_type,scope_id) DO UPDATE SET '
                           'enabled=excluded.enabled,operator=excluded.operator,updated=excluded.updated',
                           (category, scope_type, scope_id, 1 if enabled else 0, str(operator)[:80], self.clock()))
                revision = self._bump(db)
            return dict(category=category, enabled=bool(enabled), scope=f'{scope_type}:{scope_id}', revision=revision)
        return self._idempotent(idempotency_key, dump(['switch', category, enabled, scope_type, scope_id, operator]), action)

    def begin_action(self, category, *, conversation_id='', session_id='', grant_id='',
                     summary='', parent_id='', trace_id='', action_id='', state='RUNNING', detail=None):
        now = self.clock()
        aid = action_id or uuid.uuid4().hex
        active = _active_action.get()
        if active and active[0].access.path == self.access.path:
            parent_id = parent_id or active[1] or ''
            if parent_id and not trace_id:
                trace_id = self.action(parent_id)['trace_id']
        tid = trace_id or uuid.uuid4().hex
        if session_id and not conversation_id:
            with self._connect() as db:
                row = db.execute('SELECT conversation_id FROM chat_sessions WHERE id=?', (session_id,)).fetchone()
            if row:
                conversation_id = row['conversation_id']
        scope_type = 'group' if conversation_id else 'session' if session_id else ''
        scope_id = conversation_id or session_id or ''
        with self._connect() as db:
            db.execute('INSERT INTO runtime_actions(id,trace_id,parent_id,category,state,scope_type,scope_id,'
                       'grant_id,session_id,summary,created,started,updated,detail) '
                       'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING',
                       (aid, tid, parent_id, category, state, scope_type, scope_id, grant_id, session_id,
                        metadata(str(summary))[:500], now, now if state == 'RUNNING' else 0, now, dump(metadata(detail or {}))))
            self._event(db, tid, aid, 'created', dict(state=state))
        return aid

    def finish_action(self, action_id, state, *, error='', detail=None):
        if state not in CLOSED_STATES and state not in ('UNKNOWN', 'CANCEL_REQUESTED'):
            raise ValueError('动作结束状态无效。')
        now = self.clock()
        with self._connect() as db:
            row = db.execute('SELECT * FROM runtime_actions WHERE id=?', (action_id,)).fetchone()
            if not row:
                return False
            if row['state'] in CLOSED_STATES:
                return False
            db.execute('UPDATE runtime_actions SET state=?,error=?,finished=?,updated=?,detail=? WHERE id=?',
                       (state, metadata(str(error))[:1000], 0 if state == 'CANCEL_REQUESTED' else now, now,
                        dump(metadata(detail if detail is not None else json.loads(row['detail']))), action_id))
            self._event(db, row['trace_id'], action_id, 'finished', dict(state=state, error=str(error)[:300]))
            db.execute("DELETE FROM runtime_actions WHERE id IN (SELECT id FROM runtime_actions WHERE state IN ('SUCCEEDED','FAILED','CANCELLED') ORDER BY created DESC LIMIT -1 OFFSET 5000)")
        return True

    def _event(self, db, trace_id, action_id, kind, detail):
        db.execute('INSERT INTO runtime_events(trace_id,action_id,kind,detail,at) VALUES(?,?,?,?,?)',
                   (trace_id, action_id, kind, dump(metadata(detail)), self.clock()))
        db.execute('DELETE FROM runtime_events WHERE id IN (SELECT id FROM runtime_events ORDER BY id DESC LIMIT -1 OFFSET 8000)')

    def action(self, action_id):
        with self._connect() as db:
            row = db.execute('SELECT * FROM runtime_actions WHERE id=?', (action_id,)).fetchone()
            if not row:
                raise ControlBlocked('action_missing', '动作不存在。')
            events = [dict(r) for r in db.execute('SELECT * FROM runtime_events WHERE action_id=? ORDER BY id', (action_id,))]
        result = dict(row)
        result['summary'] = metadata(result['summary'])
        result['error'] = metadata(result['error'])
        result['detail'] = metadata(json.loads(result['detail']))
        result['events'] = [dict(e, detail=metadata(json.loads(e['detail']))) for e in events]
        result['content_state'] = 'not_collected'
        return result

    def actions(self, *, state=None, category=None, conversation_id=None, trace_id=None,
                since=None, offset=0, limit=50):
        where, values = [], []
        if state:
            if state not in ACTIVE_STATES + CLOSED_STATES:
                raise ControlBlocked('invalid_state', '未知动作状态。')
            where.append('state=?'); values.append(state)
        if category:
            where.append('category=?'); values.append(category)
        if conversation_id:
            where.append('scope_id=?'); values.append(conversation_id)
        if trace_id:
            where.append('trace_id=?'); values.append(trace_id)
        if since:
            where.append('created>=?'); values.append(float(since))
        clause = (' WHERE ' + ' AND '.join(where)) if where else ''
        limit = max(1, min(int(limit or 50), 200)); offset = max(0, int(offset or 0))
        with self._connect() as db:
            total = db.execute('SELECT count(*) FROM runtime_actions' + clause, values).fetchone()[0]
            rows = db.execute('SELECT * FROM runtime_actions' + clause + ' ORDER BY created DESC LIMIT ? OFFSET ?',
                              values + [limit, offset]).fetchall()
        return dict(actions=[dict(r, summary=metadata(r['summary']), error=metadata(r['error']),
                                  detail=metadata(json.loads(r['detail'])), content_state='not_collected') for r in rows], total=total,
                    offset=offset, limit=limit, has_more=offset + len(rows) < total)

    def cancel_action(self, action_id, *, operator='', reason='管理员取消', idempotency_key=''):
        def action():
            with self._connect() as db:
                row = db.execute('SELECT * FROM runtime_actions WHERE id=?', (action_id,)).fetchone()
                if not row:
                    raise ControlBlocked('action_missing', '动作不存在。')
                if row['state'] in CLOSED_STATES:
                    return dict(action_id=action_id, state=row['state'], changed=False,
                                note='动作已结束；已完成的远端操作不能撤销。')
                if row['state'] in ('UNKNOWN', 'CANCEL_REQUESTED'):
                    return dict(action_id=action_id, state=row['state'], changed=False,
                                note='取消请求或投递结果尚未确认，不能报告已取消；不会自动重发。')
                # Running work may already be outside this process. Report a
                # request, never a cancellation that did not happen.
                new_state = 'CANCEL_REQUESTED' if row['state'] == 'RUNNING' else 'CANCELLED'
                db.execute('UPDATE runtime_actions SET state=?,updated=?,error=? WHERE id=?',
                           (new_state, self.clock(), metadata(str(reason))[:300], action_id))
                self._event(db, row['trace_id'], action_id, 'cancel_requested', dict(reason=metadata(str(reason))[:300]))
            return dict(action_id=action_id, state=new_state, changed=True,
                        note='已请求取消；在途远端操作可能仍会完成，结果以真实回执为准。')
        return self._idempotent(idempotency_key, dump(['cancel', action_id, operator, str(reason)]), action)

    def inflight(self):
        """Counts for active actions and durable queues, without starting work."""
        placeholders = ','.join('?' for _ in ACTIVE_STATES)
        with self._connect() as db:
            rows = db.execute(f'SELECT state,count(*) count FROM runtime_actions '
                              f'WHERE state IN ({placeholders}) GROUP BY state', ACTIVE_STATES).fetchall()
            by_state = {row['state']: row['count'] for row in rows}
            operations = db.execute("SELECT state,count(*) count FROM operations "
                                    "WHERE state IN ('EXECUTING','UNKNOWN') GROUP BY state").fetchall()
            sessions = db.execute('SELECT count(*) FROM chat_sessions WHERE active=1').fetchone()[0]
            plans = db.execute("SELECT count(*) FROM chat_turn_plans "
                               "WHERE state IN ('READY','WAITING','SENDING')").fetchone()[0]
        operation_counts = {row['state']: row['count'] for row in operations}
        return dict(actions=sum(by_state.values()), by_state=by_state,
                    unknown=by_state.get('UNKNOWN', 0) + operation_counts.get('UNKNOWN', 0),
                    operations=sum(operation_counts.values()),
                    operation_states=operation_counts,
                    sessions=sessions, plans=plans)

    def queue(self):
        """Read-only view over the durable queues that already exist."""
        with self._connect() as db:
            sessions = [dict(r) for r in db.execute(
                'SELECT id,grant_id,conversation_id,persona_preset,active,updated FROM chat_sessions WHERE active=1')]
            plans = [dict(r) for r in db.execute(
                "SELECT id,session_id,state,created,updated,reason FROM chat_turn_plans "
                "WHERE state IN ('READY','WAITING','SENDING') ORDER BY created")]
            operations = [dict(r) for r in db.execute(
                "SELECT id,grant_id,kind,conversation_id,state,created,updated FROM operations "
                "WHERE state IN ('EXECUTING','UNKNOWN') ORDER BY created")]
        return dict(sessions=sessions, plans=plans, operations=operations,
                    counts=dict(sessions=len(sessions), plans=len(plans), operations=len(operations)))

    def discard_drafts(self, session_id, *, operator='', reason='管理员放弃未发草稿', idempotency_key=''):
        def action():
            with self._connect() as db:
                changed = db.execute("UPDATE chat_turn_plans SET state='CANCELLED',reason=?,updated=? "
                                     "WHERE session_id=? AND state IN ('READY','WAITING')",
                                     (metadata(str(reason))[:200], self.clock(), session_id)).rowcount
            return dict(session_id=session_id, cancelled=changed,
                        note='未发送的草稿已作废；已发送的部分无法撤回。')
        return self._idempotent(idempotency_key, dump(['discard', session_id, operator, str(reason)]), action)
