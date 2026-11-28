"""Local MCP grants. Only token hashes persist; settings are never model tools."""
import hashlib
import json
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager


@contextmanager
def _runtime_sequence():
    # Grant mutations and the final local send handoff share the same lock.
    # Import lazily: runtime_control also uses the access layer.
    from .runtime_control import _command_lock
    with _command_lock:
        yield

from .client_accounts import bound_account
from .retrieval import Plan, date_bound

CHAT_MEDIA_FLAGS = ('chat_images', 'chat_sticker_send', 'chat_sticker_collect')
CHAT_EXTRA_FLAGS = ('chat_reactions',)
CHAT_MEDIA_TOOLS = ('read_chat_image','list_chat_stickers','read_chat_sticker','note_chat_sticker','send_chat_sticker','collect_chat_sticker')
SCOPE_FLAGS = ('media', 'prepare', 'voice', 'onebot', 'send', 'manage', 'chat', *CHAT_MEDIA_FLAGS, *CHAT_EXTRA_FLAGS)

DEFAULT_PORT = 18777


def normalize_scope(scope):
    """Fill fields missing from legacy grants; old tokens stay valid."""
    value = scope if isinstance(scope, dict) else {}
    platforms = value.get('platforms') if isinstance(value.get('platforms'), list) else []
    conversations = value.get('conversations') if isinstance(value.get('conversations'), list) else []
    result = dict(platforms=[p for p in platforms if p in ('qq', 'wechat')],
                  conversations=[c for c in conversations if isinstance(c, str)])
    result['start'] = value.get('start') if isinstance(value.get('start'), str) else ''
    result['end'] = value.get('end') if isinstance(value.get('end'), str) else ''
    for key in SCOPE_FLAGS:
        result[key] = value.get(key) is True
    account = value.get('chat_account')
    if isinstance(account, str) and account:
        result['chat_account'] = account
    return result


def plan_key(grant):
    scope = grant['scope']
    return (tuple(scope['platforms']), tuple(scope['conversations']), scope['start'], scope['end'])


class AccessDenied(ValueError):
    pass


class VersionConflict(ValueError):
    """The caller edited a stale revision; no write was applied."""
    status = 409
    code = 'version_conflict'

    def __init__(self, message, *, current_revision):
        super().__init__(message)
        self.current_revision = current_revision


class RateLimited(ValueError):
    pass


class IdempotencyConflict(ValueError):
    """The same key was reused with a different request body."""
    status = 400
    code = 'idempotency_conflict'

    def __init__(self, message, *, current_revision=None):
        super().__init__(message)
        self.current_revision = current_revision


class MCPAccess:
    def __init__(self, store, *, path=None):
        self.store = store
        self.path = path or store.path.parent / 'mcp-access.sqlite3'
        with self.connect() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL, port INTEGER NOT NULL);
                INSERT OR IGNORE INTO settings VALUES(1,0,18777);
                CREATE TABLE IF NOT EXISTS grants(
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
                    scope TEXT NOT NULL, epoch TEXT NOT NULL, accounts TEXT NOT NULL,
                    created_at REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0,
                    revision INTEGER NOT NULL DEFAULT 1, updated_at REAL NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS calls(
                    id INTEGER PRIMARY KEY, grant_id TEXT NOT NULL, tool TEXT NOT NULL,
                    at REAL NOT NULL, status TEXT NOT NULL, seconds REAL NOT NULL DEFAULT 0,
                    messages INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS calls_budget ON calls(grant_id,tool,at);
                CREATE TABLE IF NOT EXISTS grant_commands(
                    idempotency_key TEXT PRIMARY KEY, command TEXT NOT NULL,
                    result TEXT NOT NULL, at REAL NOT NULL);
            ''')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(grants)')}
            for name, definition in [('revision', 'INTEGER NOT NULL DEFAULT 1'),
                                     ('updated_at', 'REAL NOT NULL DEFAULT 0')]:
                if name not in columns:
                    db.execute(f'ALTER TABLE grants ADD COLUMN {name} {definition}')
            db.execute('UPDATE grants SET updated_at=created_at WHERE updated_at=0')


    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def settings(self):
        with self.connect() as db:
            row = dict(db.execute('SELECT enabled,port FROM settings WHERE id=1').fetchone())
        row['enabled'] = bool(row['enabled'])
        return row

    def configure(self, enabled, port):
        if type(enabled) is not bool or type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError('启用状态或端口无效；端口范围 1024–65535。')
        with _runtime_sequence(), self.connect() as db:
            db.execute('UPDATE settings SET enabled=?,port=? WHERE id=1', (enabled, port))

    def epoch(self):
        with self.store.connect() as db:
            return db.execute('SELECT epoch FROM local_change_meta WHERE id=1').fetchone()[0]

    def accounts(self, platforms):
        return {p: bound_account(self.store, p) or '' for p in platforms}

    def create(self, body):
        fields = {'name', 'platforms', 'conversations', 'all_conversations', 'start', 'end', *SCOPE_FLAGS}
        if not isinstance(body, dict) or set(body) - fields:
            raise ValueError('连接配置字段无效。')
        name = body.get('name', '')
        if not isinstance(name, str) or not name.strip() or len(name) > 60 or any(ord(c) < 32 for c in name):
            raise ValueError('请填写不超过 60 字的连接名称。')
        platforms = body.get('platforms')
        if not isinstance(platforms, list) or not platforms or any(p not in ('qq', 'wechat') for p in platforms):
            raise ValueError('请选择允许访问的平台。')
        scope = self.requested_scope(body, platforms=platforms)
        token = secrets.token_urlsafe(32)
        gid = uuid.uuid4().hex
        now = time.time()
        with self.connect() as db:
            db.execute('INSERT INTO grants(id,name,token_hash,scope,epoch,accounts,created_at,revision,updated_at) '
                       'VALUES(?,?,?,?,?,?,?,1,?)',
                       (gid, name.strip(), self.digest(token), json.dumps(scope), self.epoch(),
                        json.dumps(self.accounts(platforms)), now, now))
        return dict(id=gid, token=token)

    def update_scope(self, gid, body, *, expected_revision=None, idempotency_key=''):
        """Edit an existing grant in place: same id, same token hash, new scope.

        ``expected_revision`` rejects stale pages. Without it, a concurrent
        change between the read and the write is still reported as a conflict
        instead of silently overwriting the other edit.
        """
        fields = {'platforms', 'conversations', 'all_conversations', 'start', 'end', *SCOPE_FLAGS}
        if not isinstance(body, dict) or set(body) - fields:
            raise ValueError('连接权限字段无效。')
        if expected_revision is not None and type(expected_revision) is not int:
            raise ValueError('expected_revision 必须是整数。')
        with self.connect() as db:
            row = db.execute('SELECT * FROM grants WHERE id=? AND revoked=0', (gid,)).fetchone()
        if not row:
            raise LookupError('连接不存在或已撤销。')
        read_revision = int(row['revision'])
        previous = normalize_scope(json.loads(row['scope']))
        if 'platforms' in body:
            platforms = body['platforms']
            if (not isinstance(platforms, list) or any(p not in ('qq', 'wechat') for p in platforms)
                    or sorted(set(platforms)) != sorted(set(previous['platforms']))):
                raise ValueError('连接的平台不可修改；如需更换平台，请新建连接。')
        scope = self.requested_scope(body, platforms=previous['platforms'], previous=previous)
        command = hashlib.sha256(json.dumps([gid, body, expected_revision], sort_keys=True,
                                            ensure_ascii=False).encode()).hexdigest()
        if not isinstance(idempotency_key, str) or len(idempotency_key) > 80:
            raise ValueError('幂等编号必须是最多 80 字符的字符串。')
        with _runtime_sequence(), self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT command,result FROM grant_commands WHERE idempotency_key=?',
                             (idempotency_key,)).fetchone() if idempotency_key else None
            if old:
                if old['command'] != command:
                    raise IdempotencyConflict('同一幂等编号已用于不同权限修改。', current_revision=read_revision)
                return json.loads(old['result'])
            current = db.execute('SELECT * FROM grants WHERE id=? AND revoked=0', (gid,)).fetchone()
            if not current:
                raise LookupError('连接不存在或已撤销。')
            revision = int(current['revision'])
            stale = revision != expected_revision if expected_revision is not None else revision != read_revision
            if stale:
                raise VersionConflict('连接权限已被其他操作修改，请刷新后重试。', current_revision=revision)
            now = time.time()
            changed = db.execute('UPDATE grants SET scope=?,revision=revision+1,updated_at=? '
                                 'WHERE id=? AND revoked=0 AND revision=?',
                                 (json.dumps(scope), now, gid, revision)).rowcount
            if not changed:
                current = db.execute('SELECT revision FROM grants WHERE id=?', (gid,)).fetchone()
                raise VersionConflict('连接权限已被其他操作修改，请刷新后重试。',
                                      current_revision=int(current['revision']) if current else revision)
            updated = db.execute('SELECT * FROM grants WHERE id=?', (gid,)).fetchone()
            result = self.public(updated)
            if idempotency_key:
                db.execute('INSERT INTO grant_commands(idempotency_key,command,result,at) VALUES(?,?,?,?)',
                           (idempotency_key, command, json.dumps(result), now))
        return result

    def requested_scope(self, body, *, platforms, previous=None):
        """Validate a create/edit request; old selections are not re-probed."""
        for flag in ('all_conversations', *SCOPE_FLAGS):
            if flag in body and type(body[flag]) is not bool:
                raise ValueError('权限开关必须为布尔值。')
        if 'conversations' in body:
            conversations = body.get('conversations')
            if not isinstance(conversations, list) or len(conversations) > 500:
                raise ValueError('请选择最多 500 个会话。')
        elif previous is not None:
            conversations = [json.loads(pair) for pair in previous['conversations']]
        else:
            conversations = []
        if 'all_conversations' in body:
            all_conversations = body['all_conversations'] is True
        else:
            all_conversations = not conversations
        old_pairs = {tuple(json.loads(pair)) for pair in previous['conversations']} if previous else set()
        # Live chat can be authorized before importing any native chat history.
        chat_account = previous.get('chat_account') if previous else None
        live_groups = set()
        new_qq = any(isinstance(pair, list) and len(pair) == 2 and pair[0] == 'qq'
                     and isinstance(pair[1], str) and tuple(pair) not in old_pairs
                     for pair in conversations)
        if body.get('chat') is True and body.get('send') is True and 'qq' in platforms and not all_conversations \
                and (not chat_account or new_qq):
            from .onebot import Client
            client = Client(timeout=3)
            chat_account = chat_account or client.login()
            live_groups = {f'{chat_account}:group:{g["group_id"]}' for g in client.call('get_group_list', {})
                           if isinstance(g, dict) and str(g.get('group_id', '')).isdigit()}
        selections = []
        for pair in conversations:
            if (not isinstance(pair, list) or len(pair) != 2 or pair[0] not in platforms
                    or not isinstance(pair[1], str) or not 1 <= len(pair[1]) <= 200):
                raise ValueError('会话选择无效。')
            if tuple(pair) not in old_pairs:
                with self.store.connect() as db:
                    if not db.execute('SELECT 1 FROM messages WHERE platform=? AND conversation_id=? LIMIT 1', pair).fetchone() and not (pair[0] == 'qq' and pair[1] in live_groups):
                        raise ValueError('所选会话已不存在，请重新选择。')
            selection = json.dumps(pair, ensure_ascii=False)
            if selection not in selections:
                selections.append(selection)
        if all_conversations:
            selections = []
        elif not selections:
            raise ValueError('请选择会话，或明确允许所选平台的全部会话。')
        dates = {}
        for key in ('start', 'end'):
            value = body.get(key, previous.get(key, '') if previous else '')
            if not isinstance(value, str) or len(value) > 10:
                raise ValueError('日期应为 YYYY-MM-DD。')
            if value:
                from datetime import date
                try:
                    if date.fromisoformat(value).isoformat() != value:
                        raise ValueError()
                except ValueError:
                    raise ValueError('日期应为 YYYY-MM-DD。') from None
            dates[key] = value
        start, end = date_bound(dates['start']), date_bound(dates['end'], True)
        if start is not None and end is not None and start >= end:
            raise ValueError('开始日期不能晚于截止日期。')
        scope = dict(platforms=sorted(set(platforms)), conversations=selections, **dates,
                     **{k: body.get(k, previous.get(k, False) if previous else False) for k in SCOPE_FLAGS})
        if (scope['send'] or scope['manage']) and 'qq' not in platforms:
            raise ValueError('发送和群管理需要选择 QQ 平台。')
        if scope['chat'] and not scope['send']:
            raise ValueError('持续聊天需要同时允许直接发送 QQ 消息。')
        if scope['chat_reactions'] and not scope['chat']:
            raise ValueError('消息表情回应需要开启持续群聊及发送权限。')
        if any(scope[k] for k in CHAT_MEDIA_FLAGS) and not scope['chat']:
            raise ValueError('表情包子功能需要开启持续群聊。')
        if (scope['chat_sticker_send'] or scope['chat_sticker_collect']) and not scope['chat_images']:
            raise ValueError('发送和收藏表情需要先允许持续聊天看图。')
        if chat_account and scope['chat'] and scope['send'] and 'qq' in platforms:
            scope['chat_account'] = chat_account
        return scope

    def get(self, gid):
        with self.connect() as db:
            row = db.execute('SELECT * FROM grants WHERE id=?', (gid,)).fetchone()
        if not row:
            raise LookupError('连接不存在。')
        return self.public(row)

    def public(self, row):
        grant = dict(row)
        grant['scope'] = normalize_scope(json.loads(grant['scope']))
        grant['accounts'] = json.loads(grant['accounts'])
        try:
            valid = (not grant['revoked'] and grant['epoch'] == self.epoch()
                     and grant['accounts'] == self.accounts(grant['scope']['platforms']))
        except ValueError:
            valid = False
        return dict(id=grant['id'], name=grant['name'], created_at=grant['created_at'],
                    revision=int(grant.get('revision') or 1),
                    updated_at=float(grant.get('updated_at') or grant['created_at']),
                    revoked=bool(grant['revoked']), valid=valid, scope=grant['scope'],
                    all_conversations=not grant['scope']['conversations'],
                    accounts=grant['accounts'], token_recoverable=False,
                    dependencies=self.dependencies(grant['scope']))

    @staticmethod
    def dependencies(scope):
        checks = dict(
            send_requires_qq=not (scope['send'] or scope['manage']) or 'qq' in scope['platforms'],
            onebot_requires_qq=not scope['onebot'] or 'qq' in scope['platforms'],
            chat_requires_send=not scope['chat'] or scope['send'],
            chat_reactions_requires_chat=not scope['chat_reactions'] or scope['chat'],
            chat_media_requires_chat=not any(scope[k] for k in CHAT_MEDIA_FLAGS) or scope['chat'],
            sticker_requires_images=not (scope['chat_sticker_send'] or scope['chat_sticker_collect']) or scope['chat_images'])
        checks['ok'] = all(checks.values())
        return checks

    def rotate(self, gid):
        """Replace only the credential; the grant id and scope stay unchanged."""
        token = secrets.token_urlsafe(32)
        with _runtime_sequence(), self.connect() as db:
            changed = db.execute('UPDATE grants SET token_hash=? WHERE id=? AND revoked=0',
                                 (self.digest(token), gid)).rowcount
        if not changed:
            raise LookupError('连接不存在或已撤销。')
        return dict(id=gid, token=token)

    @staticmethod
    def digest(token):
        return hashlib.sha256(token.encode('utf-8')).hexdigest()

    def authorize(self, token, *, source=True):
        if not isinstance(token, str) or not 20 <= len(token) <= 200 or not self.settings()['enabled']:
            raise AccessDenied('MCP 未启用或连接凭据已失效。')
        with self.connect() as db:
            row = db.execute('SELECT * FROM grants WHERE token_hash=? AND revoked=0', (self.digest(token),)).fetchone()
        if not row:
            raise AccessDenied('连接凭据无效或已撤销。')
        return self.validate_grant(row, source=source)

    def by_id(self, gid, *, source=True):
        if not self.settings()['enabled']:
            raise AccessDenied('MCP 服务已停用。')
        with self.connect() as db:
            row = db.execute('SELECT * FROM grants WHERE id=? AND revoked=0', (gid,)).fetchone()
        if not row:
            raise AccessDenied('连接凭据无效或已撤销。')
        return self.validate_grant(row, source=source)

    def validate_grant(self, row, *, source=True):
        grant = dict(row)
        grant['scope'] = normalize_scope(json.loads(grant['scope']))
        if not source:return grant  # Authentication only. Tool-specific checks still apply.
        try:
            valid = grant['epoch'] == self.epoch() and json.loads(grant['accounts']) == self.accounts(grant['scope']['platforms'])
        except ValueError:
            valid = False
        if not valid:
            raise AccessDenied('数据来源或账号已改变，请在 Tulpa 重新授权。')
        return grant

    def revoke(self, gid):
        with _runtime_sequence(), self.connect() as db:
            return bool(db.execute('UPDATE grants SET revoked=1,revision=revision+1,updated_at=? '
                                   'WHERE id=? AND revoked=0', (time.time(), gid)).rowcount)

    def revoke_connection(self, gid, *, expected_revision=None, idempotency_key=''):
        """Explicit revoke with the same revision/idempotency rules as edits."""
        if expected_revision is not None and type(expected_revision) is not int:
            raise ValueError('expected_revision 必须是整数。')
        if not isinstance(idempotency_key, str) or len(idempotency_key) > 80:
            raise ValueError('幂等编号必须是最多 80 字符的字符串。')
        command = hashlib.sha256(json.dumps([gid, expected_revision], sort_keys=True).encode()).hexdigest()
        with _runtime_sequence(), self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT command,result FROM grant_commands WHERE idempotency_key=?',
                             (idempotency_key,)).fetchone() if idempotency_key else None
            if old:
                if old['command'] != command:
                    raise IdempotencyConflict('同一幂等编号已用于不同撤销请求。')
                return json.loads(old['result'])
            row = db.execute('SELECT * FROM grants WHERE id=?', (gid,)).fetchone()
            if not row or row['revoked']:
                # Baseline behaviour: an already revoked connection is not an
                # active resource. Exact retries with the same key are replayed
                # above and keep their original 200 receipt.
                raise LookupError('连接不存在或已撤销。')
            revision = int(row['revision'])
            if expected_revision is not None and revision != expected_revision:
                raise VersionConflict('连接权限已被其他操作修改，请刷新后重试。',
                                      current_revision=revision)
            now = time.time()
            changed = db.execute('UPDATE grants SET revoked=1,revision=revision+1,updated_at=? '
                                 'WHERE id=? AND revoked=0 AND revision=?',
                                 (now, gid, revision)).rowcount
            if not changed:
                current = db.execute('SELECT revision FROM grants WHERE id=?', (gid,)).fetchone()
                raise VersionConflict('连接权限已被其他操作修改，请刷新后重试。',
                                      current_revision=int(current['revision']) if current else revision)
            revision += 1
            result = dict(revoked=True, changed=True, revision=revision,
                          note='连接已撤销；旧 Token 与排队任务不再放行，已完成的外部操作无法撤回。')
            if idempotency_key:
                db.execute('INSERT INTO grant_commands(idempotency_key,command,result,at) VALUES(?,?,?,?)',
                           (idempotency_key, command, json.dumps(result), time.time()))
        return result


    def list(self):
        rows = []
        with self.connect() as db:
            for row in db.execute('SELECT * FROM grants ORDER BY created_at DESC').fetchall():
                item = self.public(row)
                item['calls'] = db.execute('SELECT count(*) FROM calls WHERE grant_id=?', (item['id'],)).fetchone()[0]
                rows.append(item)
            recent = [dict(r) for r in db.execute('SELECT c.*,g.name FROM calls c JOIN grants g ON c.grant_id=g.id ORDER BY c.id DESC LIMIT 30')]
        return dict(connections=rows, recent=recent)

    def begin_call(self, gid, tool):
        # Per-page processing limits, not an artificial task-wide message cap.
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            limit = {'prepare_file': 12, 'download_file': 12, 'transcribe_voice': 12, 'read_image': 60,
                     'read_chat_image':60,'read_chat_sticker':60,'collect_chat_sticker':12}.get(tool)
            group = ('prepare_file','download_file') if tool in ('prepare_file','download_file') else ('read_chat_image','read_chat_sticker') if tool in ('read_chat_image','read_chat_sticker') else (tool,)
            if limit and db.execute('SELECT count(*) FROM calls WHERE grant_id=? AND tool IN ('+','.join('?' for _ in group)+') AND at>?',
                                    (gid, *group, time.time()-3600)).fetchone()[0] >= limit:
                raise RateLimited('本连接已达到该按需处理工具的每小时上限；请稍后继续。')
            # A busy Agent must always be able to stop its own session.
            family = 'IN' if tool in CHAT_MEDIA_TOOLS else 'NOT IN'
            placeholders = ','.join('?' for _ in CHAT_MEDIA_TOOLS)
            if tool != 'stop_chat_session' and db.execute(f"SELECT count(*) FROM calls WHERE grant_id=? AND at>? AND tool!='stop_chat_session' AND tool {family} ({placeholders})", (gid, time.time()-60, *CHAT_MEDIA_TOOLS)).fetchone()[0] >= 120:
                raise RateLimited('本连接请求过于频繁，请稍后继续。')
            if tool=='send_chat_sticker' and db.execute("SELECT count(*) FROM calls WHERE grant_id=? AND tool=? AND at>?",(gid,tool,time.time()-60)).fetchone()[0]>=12:
                raise RateLimited('表情发送过于频繁，请稍后继续；普通聊天不受影响。')
            return db.execute('INSERT INTO calls(grant_id,tool,at,status) VALUES(?,?,?,?)',
                              (gid, tool, time.time(), 'running')).lastrowid

    def finish_call(self, call_id, status, seconds, messages=0):
        with self.connect() as db:
            db.execute('UPDATE calls SET status=?,seconds=?,messages=? WHERE id=?', (status, round(seconds, 3), messages, call_id))

    @staticmethod
    def plan(grant):
        scope = grant['scope']
        return Plan(platforms=scope['platforms'], conversations=scope['conversations'],
                    start=date_bound(scope['start']), end=date_bound(scope['end'], True))
