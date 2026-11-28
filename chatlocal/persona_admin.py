"""Persona card administration over the existing Markdown catalog.

Files remain the source of truth. This module only writes inside the existing
persona directory, keeps version snapshots in a separate local SQLite database,
and never rewrites the persona snapshot of a running chat session.
"""
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from . import mcp_chat_prompts as prompts
from . import persona_forms
from . import persona_identity
from . import persona_other_names
from .config import DATA
from .sqlite_schema import table_exists

MAX_BYTES = prompts.MAX_PERSONA_BYTES
RESERVED = prompts.RESERVED_MARKDOWN
BAD_ID = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')
DEVICE_ID = re.compile(r'^(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$)', re.I)
LOCK = threading.RLock()


class PersonaError(ValueError):
    def __init__(self, message, status=400, details=None):
        super().__init__(message)
        self.status = status
        self.details = details or {}


def _normalize(text):
    return text.replace('\r\n', '\n').replace('\r', '\n')


def _heading(text, fallback):
    line = next((item[2:].strip().rstrip('#').strip() for item in text.splitlines()
                 if item.startswith('# ') and item[2:].strip()), '')
    return (line or fallback)[:160]


def _clean_id(value):
    if not isinstance(value, str):
        raise PersonaError('人格 ID 必须是字符串。')
    if value != value.strip():
        raise PersonaError('人格 ID 不能以空格开头或结尾。')
    if not 1 <= len(value) <= 80:
        raise PersonaError('人格 ID 需要 1–80 个字符。')
    if value in ('.', '..') or value.startswith('.') or value != value.rstrip('. '):
        raise PersonaError('人格 ID 不能以点开头或以点/空格结尾。')
    if BAD_ID.search(value):
        raise PersonaError('人格 ID 不能包含路径分隔符或文件名保留字符。')
    if DEVICE_ID.match(value):
        raise PersonaError('人格 ID 不能使用 Windows 设备保留名。')
    if value.casefold().endswith('.md'):
        raise PersonaError('人格 ID 不需要 .md 后缀。')
    if (value + '.md').casefold() in RESERVED:
        raise PersonaError('该名称是保留文件，不能作为人格卡。')
    return value


def _note(value):
    if value is None:
        return ''
    if not isinstance(value, str) or len(value) > 500:
        raise PersonaError('修改说明需要文本，且不能超过 500 字。')
    return value


def _rename_content(content, old, new):
    """Write the new role name into the heading and, when safe, the body."""
    content = _normalize(content)
    lines = content.splitlines(keepends=True)
    replaced = False
    for index, line in enumerate(lines):
        if line.startswith('# ') and line[2:].strip():
            lines[index] = '# ' + new + ('\n' if line.endswith('\n') else '')
            replaced = True
            break
    content = ''.join(lines)
    if not replaced:
        content = '# ' + new + '\n\n' + content
    # A public model/company name (Claude/GPT) may be a factual reference in the
    # card text; only a private role name is rewritten throughout.
    if old and old != new and not persona_identity.is_legacy_name(old):
        content = content.replace(old, new)
    return content


class PersonaAdmin:
    def __init__(self, directory=None, db_path=None, access=None, rename_hook=None):
        self.directory = Path(directory or prompts.ROOT)
        self.db_path = Path(db_path or DATA / 'admin.sqlite3')
        self.access = access
        self.rename_hook = rename_hook
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS persona_meta(
                    id TEXT PRIMARY KEY, active INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS persona_one_active
                    ON persona_meta(active) WHERE active=1;
                CREATE TABLE IF NOT EXISTS persona_versions(
                    persona_id TEXT NOT NULL, version INTEGER NOT NULL,
                    content TEXT NOT NULL, content_sha256 TEXT NOT NULL,
                    name TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
                    origin TEXT NOT NULL, created_at REAL NOT NULL,
                    PRIMARY KEY(persona_id,version));
            ''')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    # ---- files -----------------------------------------------------------
    def _path(self, pid, existing=False):
        pid = _clean_id(pid)
        base = self.directory.resolve()
        path = base / (pid + '.md')
        # Inspect the directory entry before resolving it: resolve() hides links.
        if path.is_symlink() or (path.exists() and getattr(path.lstat(), 'st_file_attributes', 0) & 0x400):
            raise PersonaError('只管理人格目录中的普通 Markdown 文件。', 409)
        path = path.resolve()
        if path.parent != base or path.name != pid + '.md':
            raise PersonaError('人格卡路径无效。', 400)
        if existing and not path.exists():
            raise PersonaError('人格卡不存在或已删除。', 404)
        if path.exists():
            info = path.lstat()
            if not path.is_file() or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise PersonaError('只管理人格目录中的普通 Markdown 文件。', 409)
        return path

    def _read(self, pid):
        path = self._path(pid, True)
        try:
            data = path.read_bytes()
        except OSError:
            raise PersonaError('人格卡暂时无法读取，可能正在保存。', 409) from None
        if len(data) > MAX_BYTES:
            raise PersonaError('人格卡超过 64 KiB，未读取。', 409)
        try:
            text = _normalize(data.decode('utf-8-sig'))
        except UnicodeDecodeError:
            raise PersonaError('人格卡不是 UTF-8 编码，请另存为 UTF-8。', 409) from None
        if not text.strip():
            raise PersonaError('人格卡为空。', 409)
        if '\x00' in text:
            raise PersonaError('人格卡含无效文本。', 409)
        return text, hashlib.sha256(text.encode('utf-8')).hexdigest()

    def _write(self, pid, content):
        if not isinstance(content, str):
            raise PersonaError('人格卡内容必须是 Markdown 文本。')
        content = _normalize(content)
        if not content.strip():
            raise PersonaError('人格卡内容不能为空。')
        if len(content.encode('utf-8')) > MAX_BYTES:
            raise PersonaError('人格卡内容不能超过 64 KiB。')
        if '\x00' in content:
            raise PersonaError('人格卡内容不能包含空字符。')
        path = self._path(pid)
        temp = path.with_name(f'.{pid}.{uuid.uuid4().hex}.tmp')
        try:
            temp.write_text(content, encoding='utf-8', newline='\n')
            os.replace(temp, path)
        except OSError:
            raise PersonaError('人格卡写入失败，请检查目录权限。', 500) from None
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
        return content, hashlib.sha256(content.encode('utf-8')).hexdigest()

    # ---- versions --------------------------------------------------------
    def _versions(self, pid):
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                'SELECT version,content_sha256,name,note,origin,created_at,length(CAST(content AS BLOB)) bytes '
                'FROM persona_versions WHERE persona_id=? ORDER BY version DESC', (pid,))]

    def _version(self, pid, version):
        with self.connect() as db:
            row = db.execute('SELECT * FROM persona_versions WHERE persona_id=? AND version=?',
                             (pid, version)).fetchone()
        if not row:
            raise PersonaError('历史版本不存在。', 404)
        return dict(row)

    def _save_version(self, db, pid, content, origin, note=''):
        row = db.execute('SELECT coalesce(max(version),0) FROM persona_versions WHERE persona_id=?',
                         (pid,)).fetchone()
        version = int(row[0]) + 1
        digest = hashlib.sha256(content.encode('utf-8')).hexdigest()
        db.execute('''INSERT INTO persona_versions(persona_id,version,content,content_sha256,name,note,origin,created_at)
                      VALUES(?,?,?,?,?,?,?,?)''',
                   (pid, version, content, digest, _heading(content, pid), str(note or '')[:500],
                    origin, time.time()))
        return version

    def _capture_current(self, db, pid):
        """Keep the file as it was before an API write."""
        try:
            content, digest = self._read(pid)
        except PersonaError:
            return
        latest = db.execute('SELECT content_sha256 FROM persona_versions WHERE persona_id=? ORDER BY version DESC LIMIT 1',
                            (pid,)).fetchone()
        if latest and latest[0] == digest:
            return
        self._save_version(db, pid, content, 'adopted' if latest is None else 'external',
                           'API 修改前自动保存的当前文件')

    def versions(self, pid):
        self._path(pid, True)
        content, digest = self._read(pid)
        versions = self._versions(pid)
        return dict(id=pid, current=dict(content=content, content_version=digest),
                    versions=versions, count=len(versions),
                    note='首次通过管理接口保存前，当前文件会作为 adopted 版本自动保存。')

    def restore(self, pid, body):
        if not isinstance(body, dict) or set(body) - {'version', 'base_version', 'note'}:
            raise PersonaError('恢复参数无效。')
        version = body.get('version')
        if type(version) is not int:
            raise PersonaError('请选择要恢复的版本。')
        _note(body.get('note'))
        with LOCK:
            content, current = self._read(pid)
            if body.get('base_version') != current:
                raise PersonaError('人格卡已被修改，请刷新后重试。', 409,
                                   dict(current_version=current))
            target = self._version(pid, version)
            if target['content_sha256'] == current:
                raise PersonaError('该版本已经是当前内容。')
            previous_name = _heading(content, pid)
            new_content, digest = self._commit_content(pid, target['content'], content, 'restore',
                body.get('note') or f'恢复自版本 {version}')
        final_name = _heading(new_content, '')
        self._apply_rename(pid, final_name if final_name and final_name != previous_name else '',
                           body.get('note') or f'恢复自版本 {version}')
        return self._card(pid, new_content, digest)

    def _commit_content(self, pid, content, previous, origin, note):
        """Commit file and history together, restoring bytes if SQLite fails."""
        original_bytes = self._path(pid, True).read_bytes()
        written = False
        try:
            with self.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                self._capture_current(db, pid)
                saved, digest = self._write(pid, content)
                written = True
                self._save_version(db, pid, saved, origin, note)
                now = time.time()
                db.execute('''INSERT INTO persona_meta(id,active,created_at,updated_at) VALUES(?,0,?,?)
                    ON CONFLICT(id) DO UPDATE SET updated_at=excluded.updated_at''', (pid, now, now))
        except Exception:
            if written:
                path = self._path(pid)
                temp = path.with_name(f'.{pid}.{uuid.uuid4().hex}.tmp')
                try:
                    temp.write_bytes(original_bytes)
                    os.replace(temp, path)
                finally:
                    temp.unlink(missing_ok=True)
            raise
        return saved, digest

    # ---- cards -----------------------------------------------------------
    def _meta(self):
        with self.connect() as db:
            rows = {row['id']: dict(row) for row in db.execute('SELECT * FROM persona_meta')}
        return rows

    def _active_id(self):
        with self.connect() as db:
            row = db.execute('SELECT id FROM persona_meta WHERE active=1').fetchone()
        return row[0] if row else None

    @staticmethod
    def _binding_rows(db):
        if not table_exists(db, 'chat_sessions'):
            return []
        rows = db.execute('''SELECT s.id,s.grant_id,s.conversation_id,s.name,s.active,
            s.persona,s.persona_preset,s.persona_name,s.updated,g.name connection_name
            FROM chat_sessions s LEFT JOIN grants g ON s.grant_id=g.id
            ORDER BY s.active DESC,s.updated DESC''').fetchall()
        return [dict(row) for row in rows]

    def _bindings(self):
        try:
            if self.access is not None:
                with self.access.connect() as db:
                    return self._binding_rows(db)
            # A custom admin database belongs to its own data directory. Never
            # consult a different installation's access database as a fallback.
            path = self.db_path.parent / 'mcp-access.sqlite3'
            try:
                path.stat()
            except FileNotFoundError:
                return []
            try:
                with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro',
                                             uri=True, timeout=3)) as db:
                    db.row_factory = sqlite3.Row
                    return self._binding_rows(db)
            except sqlite3.Error:
                with closing(sqlite3.connect(str(path), timeout=3)) as db:
                    db.execute('PRAGMA query_only = ON')
                    db.row_factory = sqlite3.Row
                    return self._binding_rows(db)
        except (sqlite3.Error, OSError, TypeError):
            raise PersonaError('无法核实人格卡会话绑定，请稍后重试。', 503) from None

    @staticmethod
    def _binding(row):
        return dict(session_id=row['id'], connection_id=row['grant_id'],
                    connection_name=row.get('connection_name') or '',
                    conversation_id=row['conversation_id'], name=row['name'],
                    active=bool(row['active']), persona_name=row.get('persona_name') or '',
                    updated_at=row.get('updated'))

    def _card(self, pid, content, digest, bindings=None, meta=None):
        bindings = bindings if bindings is not None else self._bindings()
        mine = [self._binding(row) for row in bindings if row.get('persona_preset') == pid]
        versions = self._versions(pid)
        meta = meta if meta is not None else self._meta().get(pid, {})
        latest = versions[0] if versions else None
        card_name = _heading(content, pid)
        other_info = persona_other_names.get_other_names(
            pid, path=self.db_path, directory=self.directory, self_name=card_name)
        return dict(
            id=pid, name=card_name, file=pid + '.md', content=content,
            content_version=digest, summary=next((line.strip() for line in content.splitlines()
                if line.strip() and not line.lstrip().startswith('#')), '')[:180],
            active=bool(meta.get('active')), compatibility='claude_markdown' if pid.casefold() == 'claude' else 'tulpa_markdown',
            bindings=mine, active_sessions=sum(1 for item in mine if item['active']),
            versions_count=len(versions), latest_version=latest['version'] if latest else None,
            latest_version_sha=latest['content_sha256'] if latest else None,
            external_change=bool(latest and latest['content_sha256'] != digest),
            other_names=other_info['names'],
            other_names_customized=other_info['customized'],
            other_names_updated_at=other_info['updated_at'],
            created_at=meta.get('created_at'), updated_at=meta.get('updated_at'))

    def list(self):
        catalog = prompts.persona_catalog(self.directory)
        bindings = self._bindings()
        active = self._active_id()
        metas = self._meta()
        if active and not any(item['id'] == active for item in catalog['personas']):
            catalog['warnings'].append(dict(file=active + '.md', reason='新会话默认卡当前无法加载；请选择其他默认卡。'))
        cards = [self._card(item['id'], item['prompt'],
                            hashlib.sha256(item['prompt'].encode('utf-8')).hexdigest(),
                            bindings, metas.get(item['id'], {}))
                 for item in catalog['personas']]
        runtime = [dict(session_id=row['id'], connection_id=row['grant_id'],
                        conversation_id=row['conversation_id'], name=row['name'],
                        persona_preset=row.get('persona_preset') or '',
                        persona_name=row.get('persona_name') or '',
                        prompt_version=prompts.version(dict(persona=row.get('persona') or '')),
                        active=bool(row['active']), connection_name=row.get('connection_name') or '')
                   for row in bindings if row['active']]
        return dict(personas=cards, count=len(cards), active_id=active, warnings=catalog['warnings'],
                    runtime_bindings=runtime,
                    note='人格文件改动会在下一次读取目录或新建会话时生效；运行中的会话保留启动时快照。')

    def create(self, body):
        if not isinstance(body, dict) or set(body) - {'id', 'content', 'note'}:
            raise PersonaError('新增人格参数无效。')
        pid = _clean_id(body.get('id'))
        _note(body.get('note'))
        content = body.get('content')
        if not isinstance(content, str) or not content.strip():
            raise PersonaError('请填写人格卡内容。')
        with LOCK:
            existing = {path.stem.casefold() for path in self.directory.glob('*.md')}
            if pid.casefold() in existing:
                raise PersonaError('已存在同名（忽略大小写）的人格卡。', 409)
            saved, digest = self._write(pid, content)
            try:
                with self.connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    now = time.time()
                    db.execute('INSERT INTO persona_meta(id,active,created_at,updated_at) VALUES(?,0,?,?)',
                               (pid, now, now))
                    self._save_version(db, pid, saved, 'create', body.get('note') or '')
            except Exception:
                (self.directory / (pid + '.md')).unlink(missing_ok=True)
                raise
        return self._card(pid, saved, digest)

    def import_sillytavern(self, body):
        """Parse a SillyTavern v1/v2/v3 PNG or JSON character card and save it."""
        import base64 as _b64
        from .sillytavern_import import parse_character_card
        if not isinstance(body, dict) or set(body) - {'data_base64', 'filename', 'id', 'note'}:
            raise PersonaError('导入酒馆角色卡参数无效。')
        b64 = body.get('data_base64')
        if not isinstance(b64, str) or not b64.strip():
            raise PersonaError('请上传有效的角色卡文件内容。')
        if ',' in b64[:64] and b64.lstrip().startswith('data:'):
            b64 = b64.split(',', 1)[1]
        if len(b64) > 24 * 1024 * 1024:
            raise PersonaError('上传文件超过 16 MiB 上限。')
        try:
            raw = _b64.b64decode(b64.strip(), validate=False)
        except Exception:
            raise PersonaError('Base64 文件解码失败。') from None
        explicit_id = str(body.get('id') or '').strip()
        filename = str(body.get('filename') or '').strip()
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            parsed = parse_character_card(raw, filename=filename, preferred_id=explicit_id)
        except ValueError as exc:
            raise PersonaError(str(exc)) from None

        pid = _clean_id(parsed['id'])
        existing = {path.stem.casefold() for path in self.directory.glob('*.md')}
        if pid.casefold() in existing:
            if explicit_id:
                raise PersonaError('已存在同名（忽略大小写）的人格卡。', 409)
            base_pid = pid[:68]
            for idx in range(2, 100):
                trial = f'{base_pid}_{idx}'
                if trial.casefold() not in existing:
                    pid = trial
                    break
        note = body.get('note') or f"SillyTavern {parsed['spec_version'].upper()} ({parsed['source_kind'].upper()}) 导入"
        card = self.create({'id': pid, 'content': parsed['content'], 'note': str(note)[:500]})
        card['import_info'] = {
            'spec_version': parsed['spec_version'],
            'source_kind': parsed['source_kind'],
            'lorebook_count': parsed['lorebook_count'],
            'truncated': parsed['truncated'],
            'tags': parsed['tags'],
        }
        return card

    def update(self, pid, body):
        pid = _clean_id(pid)
        if not isinstance(body, dict) or set(body) - {'content', 'base_version', 'note', 'name'}:
            raise PersonaError('保存人格参数无效。')
        _note(body.get('note'))
        requested = body.get('name', None)
        if requested is not None:
            if not isinstance(requested, str):
                raise PersonaError('角色名必须是文本。')
            requested = persona_identity.clean_name(requested, '')
            if not requested:
                raise PersonaError('角色名需为 1–24 个字符，且不能包含网址、联系方式或换行。')
        content, current = self._read(pid)
        if not isinstance(body.get('content'), str):
            raise PersonaError('请填写人格卡内容。')
        if body.get('base_version') != current:
            raise PersonaError('人格卡已被其他操作修改，请刷新后重试。', 409,
                               dict(current_version=current))
        with LOCK:
            content, current = self._read(pid)
            if body.get('base_version') != current:
                raise PersonaError('人格卡已被其他操作修改，请刷新后重试。', 409,
                                   dict(current_version=current))
            previous_name = _heading(content, pid)
            target = body['content']
            explicit_name = _heading(target, '')
            if requested and (not explicit_name or requested != previous_name):
                target = _rename_content(target, previous_name, requested)
                final_name = requested
            else:
                final_name = explicit_name or previous_name
            saved, digest = self._commit_content(pid, target, content, 'save', body.get('note') or '')
        renamed = final_name if final_name != previous_name else ''
        sync_error = self._apply_rename(pid, renamed, body.get('note') or '')
        card = self._card(pid, saved, digest)
        if sync_error:
            card['identity_sync_error'] = sync_error
        return card

    def _apply_rename(self, pid, name, note):
        persona_identity.invalidate()
        if not name or self.rename_hook is None:
            return ''
        try:
            self.rename_hook(pid, name, note)
        except (OSError, ValueError, sqlite3.Error) as exc:
            return str(exc) or '身份记录同步失败。'
        return ''

    def duplicate(self, pid, body):
        pid = _clean_id(pid)
        if not isinstance(body, dict) or set(body) - {'new_id', 'note'}:
            raise PersonaError('复制参数无效。')
        _note(body.get('note'))
        new_id = _clean_id(body.get('new_id'))
        if new_id.casefold() == pid.casefold():
            raise PersonaError('新人格 ID 不能与原卡相同。')
        content, _ = self._read(pid)
        with LOCK:
            existing = {path.stem.casefold() for path in self.directory.glob('*.md')}
            if new_id.casefold() in existing:
                raise PersonaError('已存在同名（忽略大小写）的人格卡。', 409)
            saved, digest = self._write(new_id, content)
            try:
                with self.connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    now = time.time()
                    db.execute('INSERT INTO persona_meta(id,active,created_at,updated_at) VALUES(?,0,?,?)',
                               (new_id, now, now))
                    self._save_version(db, new_id, saved, 'duplicate',
                                       body.get('note') or f'复制自 {pid}')
            except Exception:
                self._path(new_id, True).unlink()
                raise
        persona_other_names.duplicate_other_names(
            pid, new_id, path=self.db_path, directory=self.directory)
        persona_forms.duplicate_weights(pid, new_id, path=self.db_path)
        return self._card(new_id, saved, digest)

    def activate(self, pid, body=None):
        pid = _clean_id(pid)
        if body not in (None, {}):
            raise PersonaError('切换参数无效。')
        with LOCK:
            content, digest = self._read(pid)
            with self.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                now = time.time()
                db.execute('UPDATE persona_meta SET active=0')
                db.execute('''INSERT INTO persona_meta(id,active,created_at,updated_at) VALUES(?,1,?,?)
                          ON CONFLICT(id) DO UPDATE SET active=1,updated_at=excluded.updated_at''',
                       (pid, now, now))
        persona_identity.invalidate()
        return dict(active_id=pid, card=self._card(pid, content, digest),
                    effective='new_session_only',
                    controller_effective='next_generation_when_following_default',
                    note='内置群聊跟随默认人格时，下一轮会切换到此卡；固定绑定和外部会话的既有快照保持不变。已形成的成长记忆保留。')

    def delete(self, pid, replacement_id=None):
        with LOCK:
            return self._delete(pid, replacement_id)

    def _delete(self, pid, replacement_id=None):
        pid = _clean_id(pid)
        path = self._path(pid, True)
        active = self._active_id()
        bindings = self._bindings()
        running = [self._binding(row) for row in bindings
                   if row.get('persona_preset') == pid and row.get('active')]
        if running:
            raise PersonaError('该人格卡仍被运行中的群聊会话使用，请先停止相关会话。', 409,
                               dict(bindings=running))
        replacement = None
        if replacement_id:
            replacement = _clean_id(replacement_id)
            if replacement.casefold() == pid.casefold():
                raise PersonaError('替代人格不能是正在删除的卡片。')
            self._read(replacement)
        if active == pid and not replacement:
            raise PersonaError('该人格卡是管理页当前选中的卡片，请先选择替代卡。', 409,
                               dict(active_id=active))
        original = path.read_bytes()
        deleted = False
        try:
            with self.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                if replacement:
                    db.execute('UPDATE persona_meta SET active=0')
                    db.execute('''INSERT INTO persona_meta(id,active,created_at,updated_at) VALUES(?,1,?,?)
                                  ON CONFLICT(id) DO UPDATE SET active=1,updated_at=excluded.updated_at''',
                               (replacement, time.time(), time.time()))
                try:
                    path.unlink()
                    deleted = True
                except OSError:
                    raise PersonaError('人格卡删除失败，请检查文件是否被占用。', 500) from None
                db.execute('DELETE FROM persona_versions WHERE persona_id=?', (pid,))
                db.execute('DELETE FROM persona_meta WHERE id=?', (pid,))
        except Exception:
            if deleted:
                path.write_bytes(original)
            raise
        persona_other_names.delete_other_names(pid, path=self.db_path)
        persona_forms.delete_persona_data(pid, path=self.db_path)
        persona_identity.invalidate()
        return dict(deleted=pid, replacement_id=replacement, active_id=self._active_id())

    def get_other_names(self, pid):
        pid = _clean_id(pid)
        content, _ = self._read(pid)
        card_name = _heading(content, pid)
        return persona_other_names.get_other_names(
            pid, path=self.db_path, directory=self.directory, self_name=card_name)

    def set_other_names(self, pid, body):
        pid = _clean_id(pid)
        self._path(pid, True)
        if not isinstance(body, dict) or set(body) - {'names'} or 'names' not in body:
            raise PersonaError('保存称呼参数无效。')
        return persona_other_names.save_other_names(pid, body.get('names'), path=self.db_path)

    def copy_other_names(self, pid, body=None):
        pid = _clean_id(pid)
        self._path(pid, True)
        if body is None:
            body = {}
        if not isinstance(body, dict) or set(body) - {'names'}:
            raise PersonaError('复制称呼参数无效。')
        catalog = prompts.persona_catalog(self.directory)
        targets = [item['id'] for item in catalog['personas'] if item['id'] != pid]
        names = body.get('names') if 'names' in body else None
        return persona_other_names.copy_other_names(
            pid, targets, names=names, path=self.db_path, directory=self.directory)
