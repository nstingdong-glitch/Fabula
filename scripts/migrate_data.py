"""Offline data migration with per-step checkpoints (standard library only).

This tool never runs inside a live installation.  It is invoked against a
stopped copy and copies user state (databases, personas, memory, preferences)
from an older installation tree into a newer one.  A journal records every
completed step, so a hard interrupt can be resumed without appending rows
twice.  Consumer handover is explicit: a running old consumer blocks apply.
"""
import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import time

try:
    from .installation_paths import PathError, declared as declared_assets, NATIVE_PERSONA_DIR
except ImportError:
    from installation_paths import PathError, declared as declared_assets, NATIVE_PERSONA_DIR

# Load the shared fence from this checkout by path. A runtime directory may
# already provide an older ``chatlocal`` package on sys.path; the migrator must
# share the app's implementation, not that unrelated copy.
_LEASE_PATH = Path(__file__).resolve().parents[1] / 'chatlocal' / 'consumer_lease.py'
if _LEASE_PATH.is_file():
    import importlib.util
    _lease_spec = importlib.util.spec_from_file_location('tulpa_consumer_lease', _LEASE_PATH)
    _lease_module = importlib.util.module_from_spec(_lease_spec)
    _lease_spec.loader.exec_module(_lease_module)
    ConsumerLease, ConsumerLeaseError = _lease_module.ConsumerLease, _lease_module.ConsumerLeaseError
    lease_state = _lease_module.state
else:  # pragma: no cover - only a hand-built script tree lacks the app package
    from chatlocal.consumer_lease import ConsumerLease, ConsumerLeaseError
    from chatlocal.consumer_lease import state as lease_state

JOURNAL_DIR = '.tmp/data-migration'
# Optional databases are copied only when present; every destination is still
# checked for schema compatibility before the first write. The controller
# database is resolved from the effective configuration, not a fixed name.
DATABASES = ('data/chats.sqlite3', 'data/mcp-access.sqlite3', 'data/admin.sqlite3',
             'data/agent-sessions.sqlite3')
LEGACY_LAYOUT = {'state_directory': 'controller-state', 'persona_path': 'personas',
                 'memory_path': 'memory', 'stickers.index_path': 'data/stickers.json',
                 'native_persona_catalog': NATIVE_PERSONA_DIR}
USER_KEYS = tuple(LEGACY_LAYOUT)
STATE_DB = 'state.sqlite3'
STATE_MARKER = 'initialized.json'
# Runtime-only files are listed as excluded instead of being copied silently.
STATE_SKIP_NAMES = {'instance.lock', 'control.json'}
STATE_SKIP_SUFFIXES = ('.lock', '.tmp', '.migrating', '-wal', '-shm', '-journal')
ASSET_FILES = ('data/desktop-preferences.json', 'data/qq-snapshot-info.json',
               'data/wechat-snapshot-info.json')
REQUIRED = {'data/chats.sqlite3': ('messages',),
            'data/mcp-access.sqlite3': ('grants', 'operations')}


class MigrationError(ValueError):
    def __init__(self, code, message, *, status=409):
        super().__init__(message)
        self.code, self.status = code, status


class MigrationInterrupted(RuntimeError):
    pass


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def safe(root, name):
    root = Path(root).resolve()
    p = PurePosixPath(name)
    if not name or '\\' in name or ':' in name or p.is_absolute() or '..' in p.parts:
        raise MigrationError('unsafe_path', '迁移清单包含不安全的路径。', status=400)
    path = root
    for part in p.parts:
        path = path / part
        if path.is_symlink() or path.is_junction():
            raise MigrationError('unsafe_path', '迁移目录包含链接或目录联接。', status=400)
    if not path.resolve().is_relative_to(root):
        raise MigrationError('unsafe_path', '迁移路径超出安装目录。', status=400)
    return path


def manifest(root):
    path = Path(root) / 'build-manifest.json'
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text('utf-8'))
        version = tuple(int(x) for x in str(value.get('version', '0.0.0')).split('.'))
        return dict(version=version, edition=value.get('edition', 'full'),
                    product=value.get('product', 'Tulpa'))
    except (OSError, TypeError, ValueError):
        raise MigrationError('manifest_invalid', '安装清单损坏，未执行迁移。') from None


def _quoted(name):
    return '"' + str(name).replace('"', '""') + '"'


def database_state(path):
    path = Path(path)
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)) as db:
            integrity = db.execute('PRAGMA quick_check').fetchone()[0]
            tables = [row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            columns, counts = {}, {}
            schema = dict(db.execute("SELECT type||':'||name,sql FROM sqlite_master "
                                     "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"))
            for table in tables:
                columns[table] = [row[1] for row in db.execute(
                    'PRAGMA table_info(' + _quoted(table) + ')')]
                counts[table] = db.execute(
                    'SELECT count(*) FROM ' + _quoted(table)).fetchone()[0]
            content = hashlib.sha256()
            for line in db.iterdump():
                content.update(line.encode('utf-8'))
                content.update(b'\n')
    except (sqlite3.Error, OSError) as exc:
        raise MigrationError('database_unreadable', f'数据库无法只读打开：{path.name}') from exc
    if integrity != 'ok':
        raise MigrationError('source_corrupt', f'数据库完整性检查未通过：{path.name}')
    return dict(integrity=integrity, columns=columns, counts=counts, schema=schema,
                sha256=digest(path), content_sha256=content.hexdigest())


def user_layout(root, assets=None):
    """Effective user-state paths: explicit map, controller config, then legacy."""
    try:
        found = declared_assets(root, assets)
    except PathError as exc:
        raise MigrationError(exc.code, str(exc), status=400) from None
    layout = {key: dict(path=rel, origin=origin) for key, (rel, origin) in found.items()}
    for key, rel in LEGACY_LAYOUT.items():
        layout.setdefault(key, dict(path=rel, origin='legacy-default'))
    return layout


def _join(*parts):
    return PurePosixPath(*[part for part in parts if part]).as_posix()


def _state_guard(root, layout, role):
    """A previous initialization marker without its database must stop us."""
    directory = safe(root, layout['state_directory']['path'])
    if (directory / STATE_MARKER).is_file() and not (directory / STATE_DB).is_file():
        raise MigrationError(
            'state_incomplete',
            f'{role}控制器状态目录有 initialized.json 但缺少 state.sqlite3，拒绝迁移。')


def _skipped(name):
    lowered = name.lower()
    if lowered in STATE_SKIP_NAMES:
        return 'runtime_state'
    if lowered.endswith(STATE_SKIP_SUFFIXES):
        return 'runtime_temp'
    return ''


def _assets(root, layout, role):
    """Enumerate every declared asset once; return entries/missing/excluded."""
    entries, missing, excluded = [], [], []
    for key in USER_KEYS:
        rel = layout[key]['path']
        base = safe(root, rel)
        if not base.exists():
            missing.append(dict(key=key, path=rel))
            continue
        if base.is_file():
            # A declared file maps to exactly that path, not into itself.
            entries.append(dict(key=key, source=rel, suffix=''))
            continue
        if not base.is_dir():
            raise MigrationError('asset_not_file', f'{role}资产路径类型未知：{rel}')
        if key == 'stickers.index_path':
            raise MigrationError('asset_not_file', f'{role}表情索引不是文件：{rel}')
        for path in sorted(base.rglob('*')):
            if not path.is_file():
                continue
            suffix = path.relative_to(base).as_posix()
            source = path.relative_to(root).as_posix()
            safe(root, source)
            if key == 'state_directory' and suffix == STATE_DB:
                continue  # the database step owns it
            reason = _skipped(path.name) if key == 'state_directory' else ''
            if reason:
                excluded.append(dict(key=key, source=source, reason=reason))
            else:
                entries.append(dict(key=key, source=source, suffix=suffix))
    return entries, missing, excluded


def _steps(source, target, source_layout, target_layout):
    steps = []
    for name in DATABASES:
        path = safe(source, name)
        if not path.is_file():
            continue
        state = database_state(path)
        for table in REQUIRED.get(name, ()):
            if table not in state['columns']:
                raise MigrationError('source_incomplete',
                                     f'源数据库缺少必要表：{name}:{table}')
        steps.append(dict(name=name, source=name, kind='database', sha256=state['sha256'],
                          content_sha256=state['content_sha256'],
                          tables=dict(state['counts'])))
    source_state = safe(source, source_layout['state_directory']['path'])
    if (source_state / STATE_DB).is_file():
        name = _join(target_layout['state_directory']['path'], STATE_DB)
        rel = _join(source_layout['state_directory']['path'], STATE_DB)
        state = database_state(source_state / STATE_DB)
        steps.append(dict(name=name, source=rel, kind='database', sha256=state['sha256'],
                          content_sha256=state['content_sha256'],
                          tables=dict(state['counts'])))
    entries, _, _ = _assets(source, source_layout, '源')
    destinations = {}
    for entry in entries:
        name = _join(target_layout[entry['key']]['path'], entry['suffix'])
        previous = destinations.get(name)
        if previous is not None:
            if previous != entry['source']:
                raise MigrationError('asset_layout_conflict',
                                     f'两个源资产映射到同一目标：{name}', status=400)
            continue
        destinations[name] = entry['source']
        safe(target, name)
        steps.append(dict(name=name, source=entry['source'], kind='asset',
                          sha256=digest(safe(source, entry['source']))))
    for name in ASSET_FILES:
        path = safe(source, name)
        if path.is_file():
            steps.append(dict(name=name, source=name, kind='asset', sha256=digest(path)))
    # A configured state directory can contain the known databases or other
    # assets. A database must retain its SQLite backup step, never be replaced
    # by an overlapping raw-file asset step in the checkpoint dictionary.
    unique = {}
    for step in steps:
        key = os.path.normcase(str(safe(target, step['name'])))
        previous = unique.get(key)
        if previous is not None:
            if safe(source, previous['source']) != safe(source, step['source']):
                raise MigrationError('asset_layout_conflict',
                                     f'两个源资产映射到同一目标：{step["name"]}', status=400)
            continue  # database steps are listed before overlapping assets
        unique[key] = step
    return list(unique.values())


def _coverage(root, layout, entries, missing, excluded):
    return dict(layout={key: dict(layout[key], key=key) for key in USER_KEYS},
                origin=layout['state_directory']['origin'],
                files=[entry['source'] for entry in entries],
                missing=missing, excluded=excluded)


def plan(source, target, *, assets=None):
    """Read-only compatibility/inventory report; never writes the target."""
    source, target = Path(source).resolve(), Path(target).resolve()
    if source == target or source.is_relative_to(target) or target.is_relative_to(source):
        raise MigrationError('nested_roots', '源与目标必须是互不包含的独立目录。', status=400)
    old, new = manifest(source), manifest(target)
    if old.get('version') and new.get('version') and old['version'] > new['version']:
        raise MigrationError('downgrade_refused', '不支持把新版本数据迁入旧版本。')
    source_layout = user_layout(source, assets)
    target_layout = user_layout(target, assets)
    for key in USER_KEYS:
        if (source_layout[key]['path'] != target_layout[key]['path']
                and target_layout[key]['origin'] == 'legacy-default'):
            raise MigrationError(
                'asset_layout_regression',
                f'目标未声明 {key}，拒绝把已声明的用户资产退回默认目录。', status=400)
    _state_guard(source, source_layout, '源')
    _state_guard(target, target_layout, '目标')
    steps = _steps(source, target, source_layout, target_layout)
    source_entries, source_missing, source_excluded = _assets(source, source_layout, '源')
    target_entries, target_missing, target_excluded = _assets(target, target_layout, '目标')
    coverage = dict(source=_coverage(source, source_layout, source_entries,
                                     source_missing, source_excluded),
                    target=_coverage(target, target_layout, target_entries,
                                     target_missing, target_excluded),
                    explicit=bool(assets), config_source=source_layout['state_directory']['origin'],
                    config_target=target_layout['state_directory']['origin'])
    for step in steps:
        if step['kind'] != 'database':
            continue
        src = safe(source, step.get('source', step['name']))
        state = database_state(src)
        dst = safe(target, step['name'])
        if dst.is_file():
            target_state = database_state(dst)
            # This is a snapshot copier, not a schema converter. Replacing a
            # newer empty DB must not silently drop its tables/indexes/columns.
            if target_state['schema'] != state['schema']:
                raise MigrationError('schema_incompatible',
                                     f'源和目标结构不同，需显式迁移适配器：{step["name"]}')
            for table, columns in state['columns'].items():
                if table not in target_state['columns']:
                    raise MigrationError('schema_incompatible',
                                         f'目标库缺少表：{step["name"]}:{table}')
                missing = set(columns) - set(target_state['columns'][table])
                if missing:
                    raise MigrationError('schema_incompatible',
                                         f'目标表缺少列：{step["name"]}:{table}')
    required = 0
    for step in steps:
        path = safe(source, step.get('source', step['name']))
        required += path.stat().st_size if path.is_file() else 0
    return dict(source_version=old.get('version'), target_version=new.get('version'),
                compatible=True, steps=steps, required_free_bytes=required,
                source_bytes=required, dry_run=True, applied=False,
                user_assets=coverage)


def _write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    with temp.open('w', encoding='utf-8') as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def _load_json(path):
    try:
        return json.loads(Path(path).read_text('utf-8'))
    except (OSError, ValueError):
        return None


def consumer_state(root):
    """Same handover state the running app maintains, validated once."""
    root = Path(root).resolve()
    safe(root, JOURNAL_DIR)
    try:
        return lease_state(root)
    except ConsumerLeaseError as exc:
        raise MigrationError(exc.code, str(exc)) from None


@contextmanager
def consumer_lease(target, *, owner='new', recover=False):
    """Hold the same fence the application uses for its whole lifetime.

    The OS file lock is authoritative: a live app or a second migrator makes
    this fail closed, while a clean exit publishes ``ready`` before unlocking.
    A stale ``running`` marker after an abrupt exit needs explicit recovery.
    """
    target = Path(target).resolve()
    lease = ConsumerLease(target, owner=owner, role='migration', recover=recover,
                          writer=_write_json)
    try:
        lease.acquire()
    except ConsumerLeaseError as exc:
        raise MigrationError(exc.code, str(exc)) from None
    try:
        yield lease.receipt
    finally:
        lease.release()


def _copy_database(source, target, *, source_counts, expected_content, before_publish):
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + '.migrating')
    if temp.exists():
        temp.unlink()
    try:
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True, timeout=5)) as src:
            with closing(sqlite3.connect(temp)) as dst:
                src.backup(dst)
        state = database_state(temp)
        if state['content_sha256'] != expected_content:
            raise MigrationError('source_changed', '复制过程中源数据库内容发生变化。')
        for table, count in source_counts.items():
            if state['counts'].get(table) != count:
                raise MigrationError('verify_failed', f'行数不一致：{table}')
        before_publish(digest(temp))
        os.replace(temp, target)
        return digest(target)
    finally:
        if temp.exists():
            temp.unlink()


def _copy_asset(source, target, expected, before_publish):
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + '.migrating')
    shutil.copyfile(source, temp)
    if digest(temp) != expected:
        temp.unlink()
        raise MigrationError('verify_failed', f'资产校验失败：{target.name}')
    before_publish(digest(temp))
    os.replace(temp, target)
    return digest(target)


def _input_fingerprint(report, source, target):
    value = dict(source=str(source), target=str(target),
                 source_version=report['source_version'], target_version=report['target_version'],
                 steps=report['steps'], user_assets=report.get('user_assets'))
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(',', ':')).encode()).hexdigest()


def _preflight(source, target, resume, *, assets=None, recover=False):
    """Validate every destination and resume input before changing any file."""
    report = plan(source, target, assets=assets)
    source_consumers = consumer_state(source)
    if (source_consumers['old'] != 'stopped'
            or (source_consumers['new'] in ('running', 'started') and not recover)):
        raise MigrationError('consumer_running', '源目录消费者必须处于停机状态。')
    consumers = consumer_state(target)
    if (consumers['old'] != 'stopped'
            or (consumers['new'] in ('running', 'started') and not recover)):
        raise MigrationError('consumer_running', '新旧消费者必须均处于停机状态。')
    path = safe(target, JOURNAL_DIR + '/journal.json')
    journal = _load_json(path) if path.exists() else None
    identity = _input_fingerprint(report, source, target)
    if path.exists():
        if (not isinstance(journal, dict) or not isinstance(journal.get('steps'), list)
                or journal.get('status') not in ('running', 'interrupted', 'failed', 'complete')):
            raise MigrationError('journal_invalid', '迁移检查点损坏，未修改目标。')
        if journal.get('input_fingerprint') != identity:
            raise MigrationError('migration_input_changed', '源/目标/清单已变化，不能复用旧迁移检查点。')
        if journal['status'] != 'complete' and not resume:
            raise MigrationError('migration_in_progress', '迁移未完成，请显式续办。')
    known = {step['name']: step for step in journal['steps']} if journal else {}
    for step in report['steps']:
        destination = safe(target, step['name'])
        record = known.get(step['name'], {})
        if record.get('state') in ('copied', 'verified'):
            if destination.is_file() and digest(destination) == record.get('target_sha256'):
                continue
            if record['state'] == 'verified' or (journal and journal['status'] == 'complete'):
                raise MigrationError('target_changed', '已核验的迁移目标已变化，拒绝覆盖。')
        if destination.exists():
            if not destination.is_file():
                raise MigrationError('target_not_empty', '目标路径不是普通文件。')
            if step['kind'] == 'database':
                if any(database_state(destination)['counts'].values()):
                    raise MigrationError('target_not_empty', f'目标库已有数据：{step["name"]}')
            elif digest(destination) != step['sha256']:
                raise MigrationError('target_not_empty', f'目标资产已有不同内容：{step["name"]}')
    return report, consumers, journal, identity


@contextmanager
def _migration_guard(target):
    """Exclude concurrent apply/resume; process death releases the OS lock."""
    path = safe(target, JOURNAL_DIR + '/migration.lock')
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = path.open('a+b')
    locked = False
    try:
        stream.seek(0, 2)
        if stream.tell() == 0:
            stream.write(b'0')
            stream.flush()
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError as exc:
            raise MigrationError('migration_in_progress', '另一个迁移进程持有锁。') from exc
        yield
    finally:
        if locked:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        stream.close()
        # Keep the inode: unlinking it lets another process lock a different file.


def apply(source, target, *, dry_run=False, resume=False, interrupt_after=None,
          assets=None, recover=False):
    """Copy stopped synthetic snapshots, with a bound, atomic checkpoint log."""
    if dry_run:
        return plan(source, target, assets=assets)
    source, target = Path(source).resolve(), Path(target).resolve()
    _preflight(source, target, resume, assets=assets, recover=recover)
    # Hold both installation fences until all snapshots are published. Recovery
    # may acknowledge a stale marker, but cannot bypass a live source OS lock.
    with consumer_lease(source, owner='migration-source', recover=recover), \
            _migration_guard(target), consumer_lease(target, owner='migration', recover=recover):
        report, consumers, journal, identity = _preflight(source, target, resume,
                                                          assets=assets, recover=recover)
        return _apply_locked(source, target, report, consumers, journal, identity,
                             resume=resume, interrupt_after=interrupt_after)


def _apply_locked(source, target, report, consumers, journal, identity, *, resume, interrupt_after):
    journal_dir = safe(target, JOURNAL_DIR)
    journal_path = journal_dir / 'journal.json'
    if journal and journal['status'] == 'complete':
        check = verify(source, target)
        if not check['ok']:
            raise MigrationError('verify_failed', '已完成目标复核不通过。')
        return dict(report, applied=True, already_migrated=True, resumed=False)
    if not journal:
        journal = dict(status='running', source=str(source), target=str(target),
                       input_fingerprint=identity, started_at=time.time(), consumer=consumers,
                       steps=[dict(**s, state='pending', target_sha256='') for s in report['steps']])
    known = {step['name']: step for step in journal['steps']}
    _write_json(journal_path, journal)
    completed = 0
    try:
        for step in report['steps']:
            record = known.get(step['name'])
            destination = safe(target, step['name'])
            if (record.get('state') in ('copied', 'verified') and destination.is_file()
                    and digest(destination) == record.get('target_sha256')):
                record['state'] = 'verified'
                _write_json(journal_path, journal)
                continue
            origin = safe(source, step.get('source', step['name']))
            def before_publish(sha):
                record['state'] = 'copied'
                record['target_sha256'] = sha
                _write_json(journal_path, journal)
            if step['kind'] == 'database':
                if destination.is_file():
                    state = database_state(destination)
                    if any(state['counts'].values()):
                        raise MigrationError('target_not_empty',
                                             f'目标库已有数据，拒绝覆盖：{step["name"]}')
                record['target_sha256'] = _copy_database(
                    origin, destination, source_counts=step['tables'],
                    expected_content=step['content_sha256'], before_publish=before_publish)
            else:
                record['target_sha256'] = _copy_asset(origin, destination, step['sha256'], before_publish)
            record['state'] = 'verified'
            journal['status'] = 'running'
            _write_json(journal_path, journal)
            completed += 1
            if interrupt_after is not None and completed >= interrupt_after:
                raise MigrationInterrupted('interrupted after checkpoint')
        # Copying files does not launch or fence an actual consumer.
        journal['consumer'] = dict(old='stopped', new='ready')
        journal['status'] = 'complete'
        _write_json(journal_path, journal)
        _write_json(journal_dir / 'consumers.json', journal['consumer'])
        return dict(report, applied=True, already_migrated=False, resumed=bool(resume))
    except MigrationInterrupted:
        journal['status'] = 'interrupted'
        _write_json(journal_path, journal)
        raise
    except Exception as exc:
        journal['status'] = 'failed'
        journal['error'] = str(exc)
        _write_json(journal_path, journal)
        raise


def verify(source, target, *, assets=None):
    """Compare source and target counts/hashes after apply."""
    report = plan(source, target, assets=assets)
    problems = []
    for step in report['steps']:
        destination = safe(target, step['name'])
        if not destination.is_file():
            problems.append(f'缺失：{step["name"]}')
            continue
        if step['kind'] == 'asset' and digest(destination) != step['sha256']:
            problems.append(f'资产不一致：{step["name"]}')
        if step['kind'] == 'database':
            state = database_state(destination)
            if state['content_sha256'] != step['content_sha256']:
                problems.append(f'内容不一致：{step["name"]}')
            for table, count in step['tables'].items():
                if state['counts'].get(table) != count:
                    problems.append(f'行数不一致：{step["name"]}:{table}')
    claim_path = safe(target, JOURNAL_DIR + '/consumer-claim.json')
    claim = _load_json(claim_path) if claim_path.exists() else None
    return dict(ok=not problems, problems=problems, steps=len(report['steps']),
                consumer=consumer_state(target),
                consumer_claim=claim if isinstance(claim, dict) else None)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Tulpa 离线数据迁移（仅停机副本）')
    parser.add_argument('command', choices=('plan', 'apply', 'resume', 'verify'))
    parser.add_argument('source')
    parser.add_argument('target')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--assets', help='显式资产映射 JSON，例如 {"state_directory": "var/controller"}')
    parser.add_argument('--recover', action='store_true', help='显式接管崩溃后遗留的 running 标记')
    args = parser.parse_args(argv)
    mapping = None
    if args.assets:
        try:
            mapping = json.loads(args.assets)
        except ValueError:
            parser.error('--assets 必须是 JSON 对象')
    if args.command == 'plan':
        result = plan(args.source, args.target, assets=mapping)
    elif args.command == 'apply':
        result = apply(args.source, args.target, dry_run=args.dry_run,
                       assets=mapping, recover=args.recover)
    elif args.command == 'resume':
        result = apply(args.source, args.target, resume=True,
                       assets=mapping, recover=args.recover)
    else:
        result = verify(args.source, args.target, assets=mapping)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get('ok', True) else 1


if __name__ == '__main__':
    raise SystemExit(main())
