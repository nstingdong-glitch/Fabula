"""Read-only model binding status and a confirmed local `.env` unbind.

Preview binds API_BASE, MODEL, API_KEY presence and the workspace `.env` mtime
into a short-lived token. Reset re-reads them, refuses while tasks are active,
then removes only the API_KEY line with a same-directory backup and atomic
replace. No model request, credential rotation or data deletion happens here.
"""
import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from . import config as config_module
from .normalize import TZ

CONTRACT_VERSION = '1.2'
CONFIRM_TTL = 120.0
ENV_LINE = re.compile(r'^\s*(?:export\s+)?API_KEY\s*=', re.IGNORECASE)


class ModelBindingError(ValueError):
    def __init__(self, code, message, *, status=400, **extra):
        super().__init__(message)
        self.code, self.status, self.extra = code, status, extra


def iso(ts):
    return datetime.fromtimestamp(float(ts), TZ).isoformat(timespec='seconds')


def _read_error(status):
    return status.get('error') if isinstance(status, dict) else None


class ModelBinding:
    def __init__(self, *, access=None, root=None, chats_db=None, sessions_db=None,
                 clock=time.time):
        self.root = Path(root or config_module.ROOT)
        self.env_path = self.root / '.env'
        self.access = access
        data_dir = Path(access.path).parent if access is not None else config_module.DATA
        self.chats_db = Path(chats_db or data_dir / 'chats.sqlite3')
        self.sessions_db = Path(sessions_db or data_dir / 'agent-sessions.sqlite3')
        self.clock = clock
        self._lock = threading.RLock()
        self._tokens = {}
        self._ensure()

    def _ensure(self):
        if self.access is None:
            return
        with self._lock, self.access.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS model_binding_resets(
                idempotency_key TEXT PRIMARY KEY, request TEXT NOT NULL,
                result TEXT NOT NULL, at REAL NOT NULL)''')

    # ---- read-only state -------------------------------------------------
    def _file_values(self):
        values = {}
        if not self.env_path.exists():
            return values, ''
        try:
            from dotenv import dotenv_values
            raw = dotenv_values(self.env_path)
            for key, value in raw.items():
                if isinstance(key, str) and isinstance(value, str):
                    values[key] = value
            return values, ''
        except (OSError, ValueError) as exc:
            return values, f'工作区 .env 无法读取：{type(exc).__name__}。'

    def _merged(self, values, key, default):
        env_value = os.environ.get(key)
        if isinstance(env_value, str) and env_value.strip():
            return env_value.strip()
        file_value = values.get(key)
        if isinstance(file_value, str) and file_value.strip():
            return file_value.strip()
        return default

    def status(self):
        values, error = self._file_values()
        env_key = os.environ.get('API_KEY')
        file_key = values.get('API_KEY')
        env_key = env_key.strip() if isinstance(env_key, str) else ''
        file_key = file_key.strip() if isinstance(file_key, str) else ''
        source = 'env' if env_key else ('dotenv' if file_key else 'none')
        merged = {}
        for key, (default, _, _) in config_module.AGENT_LIMITS.items():
            merged[key] = self._merged(values, key, str(default))
        merged['AGENT_REASONING_EFFORT'] = self._merged(values, 'AGENT_REASONING_EFFORT', 'high')
        options, options_error = {}, None
        try:
            options = config_module.agent_options(merged)
        except ValueError as exc:
            options_error = str(exc)
        warnings = []
        if error:
            warnings.append(error)
        if not self.env_path.exists():
            warnings.append('工作区 .env 尚不存在；解绑预览会如实说明没有可移除的文件行。')
        return dict(
            contract_version=CONTRACT_VERSION, generated_at=iso(self.clock()),
            target=str(self.env_path), env_exists=self.env_path.exists(),
            api_base=self._merged(values, 'API_BASE', 'https://api.deepseek.com'),
            model=self._merged(values, 'MODEL', 'deepseek-flash'),
            has_api_key=bool(env_key or file_key), api_key_source=source,
            runtime_env_override=bool(env_key),
            agent_options=options, agent_options_error=options_error,
            test_state='unknown',
            warnings=warnings,
            note='只读取本机配置；test_state=unknown 表示未发起真实模型请求，不能据此声称连接可用。')

    # ---- affected tasks --------------------------------------------------
    def _tasks(self):
        items, warnings = [], []
        checks = [
            (self.sessions_db, 'turns', 'status', 'agent_turn'),
            (self.chats_db, 'reply_generations', 'status', 'reply_generation'),
            (self.chats_db, 'workspace_tasks', 'state', 'workspace_task'),
        ]
        for path, table, column, kind in checks:
            if not path.exists():
                continue
            db = None
            try:
                db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=3)
                db.row_factory = sqlite3.Row
                tables = {row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                if table not in tables:
                    continue
                rows = db.execute(
                    f"SELECT id,{column} AS state FROM {table} "
                    f"WHERE lower({column}) IN ('running','pending','queued','streaming','starting') "
                    'ORDER BY id LIMIT 50').fetchall()
                for row in rows:
                    items.append(dict(kind=kind, id=str(row['id']), state=str(row['state'])))
            except sqlite3.Error:
                warnings.append(dict(kind=kind, reason='任务状态库暂时无法读取；不能证明没有活动任务。'))
            finally:
                if db is not None:
                    db.close()
        return items, warnings

    # ---- preview ---------------------------------------------------------
    def _core(self):
        values, error = self._file_values()
        if error:
            raise ModelBindingError('binding_unavailable', '工作区 .env 无法核验，未做修改。', status=503)
        try:
            mtime = self.env_path.stat().st_mtime
            content_hash = hashlib.sha256(self.env_path.read_bytes()).hexdigest()
        except FileNotFoundError:
            mtime, content_hash = 0.0, ''
        except OSError:
            raise ModelBindingError('binding_unavailable', '工作区 .env 无法核验，未做修改。', status=503) from None
        env_key = os.environ.get('API_KEY')
        has_key = bool((isinstance(env_key, str) and env_key.strip())
                       or (values.get('API_KEY') or '').strip())
        return dict(api_base=self._merged(values, 'API_BASE', 'https://api.deepseek.com'),
                    model=self._merged(values, 'MODEL', 'deepseek-flash'),
                    has_api_key=has_key, env_exists=self.env_path.exists(),
                    env_mtime=round(float(mtime), 6), content_hash=content_hash,
                    runtime_key_hash=hashlib.sha256((env_key or '').encode()).hexdigest())

    @staticmethod
    def _digest(core):
        payload = json.dumps(core, ensure_ascii=False, sort_keys=True,
                             separators=(',', ':'))
        return 'sha256:' + hashlib.sha256(payload.encode()).hexdigest()

    def preview(self):
        with self._lock:
            now = float(self.clock())
            core = self._core()
            expires = now + CONFIRM_TTL
            token = 'sha256:' + secrets.token_hex(32)
            self._tokens[token] = dict(expires=expires, core=core, digest=self._digest(core))
            for key in [k for k, v in self._tokens.items() if v['expires'] < now]:
                self._tokens.pop(key, None)
            tasks, task_warnings = self._tasks()
            values, _ = self._file_values()
            will_keep = sorted(key for key in values if key.upper() != 'API_KEY')
            warnings = []
            if core['has_api_key'] and not self.env_path.exists():
                warnings.append('API_KEY 来自进程环境变量，工作区 .env 没有可移除的行。')
            if not core['has_api_key']:
                warnings.append('当前未检测到 API_KEY；解绑不会产生实际变化。')
            if not core['env_exists']:
                warnings.append('工作区 .env 不存在；将只记录一次无文件变更的解绑。')
            if tasks:
                warnings.append('检测到运行中任务；解绑会返回 tasks_active，需先安全停止任务。')
            warnings.extend(task_warnings)
            return dict(
                contract_version=CONTRACT_VERSION, generated_at=iso(now),
                target=str(self.env_path), env_exists=core['env_exists'],
                will_remove=['API_KEY'], will_keep=will_keep,
                affected_tasks=tasks, affected_task_count=len(tasks),
                confirmation_token=token, expires_at=expires, ttl_seconds=CONFIRM_TTL,
                runtime_env_override=bool(os.environ.get('API_KEY', '').strip()),
                warnings=warnings,
                note='预览不修改任何文件；令牌绑定 API_BASE、MODEL、API_KEY 存在性与 .env mtime，'
                     '任一变化都会要求重新预览。')

    # ---- reset -----------------------------------------------------------
    def _audit(self, key):
        if self.access is None:
            return None
        try:
            with self.access.connect() as db:
                row = db.execute('SELECT request,result FROM model_binding_resets WHERE idempotency_key=?',
                                 (key,)).fetchone()
            return dict(request=row['request'], result=json.loads(row['result'])) if row else None
        except (sqlite3.Error, ValueError):
            raise ModelBindingError('binding_unavailable', '幂等回执无法核验，未做修改。', status=503) from None

    def _record(self, key, request, result):
        if self.access is None:
            return False
        try:
            with self._lock, self.access.connect() as db:
                db.execute('INSERT INTO model_binding_resets(idempotency_key,request,result,at) '
                           'VALUES(?,?,?,?)',
                           (key, request, json.dumps(result, ensure_ascii=False, sort_keys=True),
                            float(self.clock())))
            return True
        except sqlite3.Error:
            return False

    def _verify(self, token, now):
        if not isinstance(token, str) or not token.startswith('sha256:'):
            raise ModelBindingError('confirmation_invalid', '请先调用解绑预览取得确认令牌。',
                                    status=409)
        stored = self._tokens.get(token)
        if stored is None:
            raise ModelBindingError('confirmation_invalid',
                                    '确认令牌无效或已被使用，请重新预览。', status=409)
        if now > stored['expires']:
            raise ModelBindingError('confirmation_expired', '确认令牌已过期，请重新预览当前状态。',
                                    status=409, expires_at=stored['expires'])
        if self._digest(self._core()) != stored['digest']:
            raise ModelBindingError('confirmation_invalid',
                                    '配置在预览后已变化，请重新预览。', status=409)
        return stored

    def _rewrite(self, expected_hash=None):
        if not self.env_path.exists():
            return None, 0
        try:
            original = self.env_path.read_bytes()
            text = original.decode('utf-8-sig')
        except (OSError, UnicodeError):
            raise ModelBindingError('binding_unavailable', '工作区 .env 无法读取，未做修改。',
                                    status=503) from None
        if expected_hash is not None and hashlib.sha256(original).hexdigest() != expected_hash:
            raise ModelBindingError('confirmation_invalid', '配置在核验期间已变化，请重新预览。', status=409)
        from dotenv.parser import parse_stream
        from io import StringIO
        bindings = list(parse_stream(StringIO(text)))
        if any(binding.error for binding in bindings):
            raise ModelBindingError('binding_unavailable', '.env 格式无法安全解析，未做修改。', status=503)
        removed = sum(binding.key is not None and binding.key.upper() == 'API_KEY' for binding in bindings)
        kept = ''.join(binding.original.string for binding in bindings
                       if binding.key is None or binding.key.upper() != 'API_KEY')
        replacement = (b'\xef\xbb\xbf' if original.startswith(b'\xef\xbb\xbf') else b'') + kept.encode('utf-8')
        if removed == 0:
            return None, 0
        stamp = time.strftime('%Y%m%d-%H%M%S', time.localtime(self.clock()))
        backup = self.env_path.with_name(f'.env.bak-{stamp}')
        counter = 1
        while backup.exists():
            backup = self.env_path.with_name(f'.env.bak-{stamp}-{counter}')
            counter += 1
        temp = self.env_path.with_name(f'.env.tmp-{os.getpid()}-{int(self.clock() * 1000)}')
        try:
            backup.write_bytes(original)
            with open(temp, 'wb') as handle:
                handle.write(replacement)
                handle.flush()
                os.fsync(handle.fileno())
            if self.env_path.read_bytes() != original:
                temp.unlink()
                raise ModelBindingError('confirmation_invalid', '配置在核验期间已变化，请重新预览。', status=409)
            os.replace(temp, self.env_path)
        except OSError:
            try:
                if temp.exists():
                    temp.unlink()
            except OSError:
                pass
            raise ModelBindingError('binding_unavailable', '工作区 .env 无法安全写入，未做修改。',
                                    status=503) from None
        return str(backup), removed

    def reset(self, body):
        if not isinstance(body, dict):
            raise ModelBindingError('invalid_argument', '请求体必须是对象。')
        unknown = set(body) - {'confirmation_token', 'idempotency_key', 'reason'}
        if unknown:
            raise ModelBindingError('invalid_argument',
                                    f'不支持的字段：{", ".join(sorted(unknown))}。')
        token = body.get('confirmation_token')
        key = body.get('idempotency_key')
        reason = body.get('reason', '')
        if not isinstance(key, str) or not 8 <= len(key) <= 128:
            raise ModelBindingError('invalid_argument', 'idempotency_key 需要 8–128 个字符。')
        if reason is None:
            reason = ''
        if not isinstance(reason, str) or len(reason) > 200:
            raise ModelBindingError('invalid_argument', 'reason 不能超过 200 个字符。')
        with self._lock:
            request = json.dumps(dict(confirmation_token=token, reason=reason.strip()),
                                 ensure_ascii=False, sort_keys=True)
            replay = self._audit(key)
            if replay is not None:
                if replay['request'] != request:
                    raise ModelBindingError('idempotency_conflict', '同一幂等编号已用于不同解绑请求。', status=400)
                return dict(replay['result'], replayed=True)
            now = float(self.clock())
            verified = self._verify(token, now)
            tasks, task_warnings = self._tasks()
            if task_warnings:
                raise ModelBindingError('binding_unavailable', '任务状态无法核验，未修改 .env；请先恢复任务库。',
                                        status=503, warnings=task_warnings)
            if tasks:
                raise ModelBindingError('tasks_active', '仍有运行中任务，未修改 .env；请先安全停止任务。',
                                        status=409, affected_tasks=tasks)
            backup, removed = self._rewrite(expected_hash=verified['core']['content_hash'])
            runtime_override = bool(os.environ.get('API_KEY', '').strip())
            warnings = list(task_warnings)
            if runtime_override:
                warnings.append('进程环境变量仍提供 API_KEY；需重启并清理系统环境变量后才会真正解绑。')
            if removed == 0 and not self.env_path.exists():
                warnings.append('工作区 .env 不存在，没有文件行被移除。')
            result = dict(
                contract_version=CONTRACT_VERSION, changed=removed > 0,
                target=str(self.env_path), removed=['API_KEY'] if removed else [],
                removed_lines=removed, backup_path=backup,
                runtime_env_override=runtime_override,
                has_api_key=runtime_override, requires_restart=runtime_override,
                affected_tasks=tasks, warnings=warnings, reason=reason.strip(),
                note='只移除工作区 .env 的 API_KEY 行；MODEL、API_BASE、人格、记忆、授权与账本均未改动。'
                     '未发起任何模型请求。')
            result['recorded'] = self._record(key, request, result)
            if not result['recorded']:
                result['warnings'].append('解绑已完成，但幂等回执未能写入本地数据库。')
            self._tokens.pop(token, None)
            return dict(result, replayed=False)
