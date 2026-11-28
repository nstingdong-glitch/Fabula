"""Offline, same-directory upgrade of a portable installation (stdlib only).

Run with the NEW package's Python, targeting the OLD installation. User state
never moves; IDs, absolute cache paths, MCP token hashes and live cursors survive.
Neither this script nor its output belongs to the MCP model tool surface.
"""
import argparse
from contextlib import ExitStack, closing
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid

try:
    from .installation_paths import PathError, declared as declared_assets, NATIVE_PERSONA_DIR, native_persona_path
    from .migrate_data import consumer_lease, MigrationError
except ImportError:
    from installation_paths import PathError, declared as declared_assets, NATIVE_PERSONA_DIR, native_persona_path
    from migrate_data import consumer_lease, MigrationError

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = {'data', 'imports', 'reports', 'exports', '.tmp', '.git', '.env',
           'controller-state', 'personas', 'memory'}
LEGACY_LAYOUT = {'state_directory': 'controller-state', 'persona_path': 'personas',
                 'memory_path': 'memory', 'stickers.index_path': 'data/stickers.json',
                 'native_persona_catalog': NATIVE_PERSONA_DIR}
USER_KEYS = tuple(LEGACY_LAYOUT)
STATE_SKIP_NAMES = {'instance.lock', 'control.json'}
STATE_SKIP_SUFFIXES = ('.lock', '.tmp', '.migrating', '-shm', '-journal')


class UpgradeError(ValueError):
    pass


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def child(root, name):
    """Check every component before touching a path, including Windows junctions."""
    root = Path(root).resolve()  # Windows may provide TEMP using an 8.3 short name.
    p = PurePosixPath(name)
    if not name or '\\' in name or ':' in name or p.is_absolute() or '..' in p.parts:
        raise UpgradeError('安装清单包含不安全的路径。')
    path = root
    for part in p.parts:
        path = path / part
        if path.is_symlink() or path.is_junction():
            raise UpgradeError('安装目录包含链接或目录联接，请使用普通本地目录。')
    if not path.resolve().is_relative_to(root):
        raise UpgradeError('路径超出安装目录。')
    return path


def user_layout(root):
    """Effective user-state paths: controller config first, legacy defaults last."""
    try:
        found = declared_assets(root)
    except PathError as exc:
        raise UpgradeError(str(exc)) from None
    layout = {key: dict(path=rel, origin=origin) for key, (rel, origin) in found.items()}
    for key, rel in LEGACY_LAYOUT.items():
        layout.setdefault(key, dict(path=rel, origin='legacy-default'))
    return layout


def private_paths(root):
    """Top-level names a program manifest or rollback must never claim."""
    names = set(PRIVATE)
    for key, item in user_layout(root).items():
        if key == 'native_persona_catalog':
            continue  # protect the exact catalog, not all chatlocal program code
        parts = PurePosixPath(item['path']).parts
        if parts:
            names.add(parts[0].lower())
    return names


def _join(*parts):
    return PurePosixPath(*[part for part in parts if part]).as_posix()


def _runtime_file(name):
    lowered = name.lower()
    return lowered in STATE_SKIP_NAMES or lowered.endswith(STATE_SKIP_SUFFIXES)


def manifest(root, *, incoming=False):
    try:
        value = json.loads(child(root, 'build-manifest.json').read_text('utf-8'))
        version = tuple(int(x) for x in value['version'].split('.'))
        # Before 0.5.0 there was only the full edition and no edition field.
        if not incoming and 'edition' not in value and version < (0, 5, 0) and (root / 'app.py').is_file() and not (root / 'mcp-edition.json').exists():
            value['edition'] = 'full'
        if value['product'] != 'Tulpa' or len(version) != 3 or value.get('edition') not in ('full', 'mcp'):
            raise ValueError()
        files = value['files']
        if not isinstance(files, list) or len(set(files)) != len(files):
            raise ValueError()
        private = private_paths(root)
        for name in files:
            path = child(root, name)
            p = PurePosixPath(name)
            if p.parts[0].lower() in private or (p.name.lower().startswith('.env') and p.name.lower() != '.env.example'):
                raise ValueError()
            if incoming and not path.is_file():
                raise ValueError()
        if incoming:
            hashes = value['file_sha256']
            if set(hashes) != set(files) or value.get('working_tree_overlay') or value.get('local_update'):
                raise ValueError()
            for name in files:
                if digest(child(root, name)) != hashes[name]:
                    raise UpgradeError('新版文件校验失败，请重新完整解压官方 ZIP。')
        return value, version, set(files) | {'build-manifest.json'}
    except (OSError, KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, UpgradeError):
            raise
        raise UpgradeError('缺少或损坏的安装清单；请指定完整的 Tulpa 文件夹。') from None


def running_in(roots):
    """Read process inventory; never print command lines or credentials."""
    if os.name != 'nt':
        raise UpgradeError('升级工具仅支持 Windows。')
    try:
        command = '[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new(); Get-CimInstance Win32_Process | Select-Object ProcessId,ExecutablePath,CommandLine | ConvertTo-Json -Compress'
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command],
                                capture_output=True, encoding='utf-8', errors='replace', timeout=30,
                                creationflags=subprocess.CREATE_NO_WINDOW, check=True)
        rows = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise UpgradeError('无法检查正在运行的程序，未执行升级。') from None
    matches = []
    for row in rows:
        if row['ProcessId'] == os.getpid():
            continue
        exe, command = str(row.get('ExecutablePath') or '').lower(), str(row.get('CommandLine') or '').lower()
        for root in roots:
            prefix = str(root).lower().rstrip('\\/') + '\\'
            # Only program paths, not the parent shell whose command invokes this upgrader.
            is_app = exe.startswith(prefix) or (Path(exe).name in ('python.exe', 'pythonw.exe') and
                       any(prefix + name in command for name in ('app.py', 'app_mcp.py', 'desktop\\serve.py', 'scripts\\live_reader.py')))
            if is_app:
                matches.append(row['ProcessId'])
                break
    return matches


def state_files(root, layout=None):
    """Every declared user file, using the same paths as the migrator.

    The controller state directory is read from its effective configuration
    (``var/controller`` in the shipped config), never assumed to be
    ``controller-state``. Runtime locks and ephemeral control files are skipped
    and are documented as excluded, not silently backed up.
    """
    root = Path(root).resolve()
    layout = layout or user_layout(root)
    names = ['.env', 'data/chats.sqlite3', 'data/chats.sqlite3-wal',
             'data/mcp-access.sqlite3', 'data/mcp-access.sqlite3-wal',
             'data/admin.sqlite3', 'data/admin.sqlite3-wal',
             'data/agent-sessions.sqlite3', 'data/agent-sessions.sqlite3-wal',
             'data/desktop-preferences.json',
             'data/qq-snapshot-info.json', 'data/wechat-snapshot-info.json']
    state_dir = layout['state_directory']['path']
    names.extend([_join(state_dir, 'state.sqlite3'), _join(state_dir, 'state.sqlite3-wal')])
    for key in ('state_directory', 'persona_path', 'memory_path', 'native_persona_catalog'):
        base = child(root, layout[key]['path'])
        if base.is_file():
            names.append(layout[key]['path'])
        elif base.is_dir():
            for path in sorted(base.rglob('*')):
                if not path.is_file():
                    continue
                if key == 'state_directory' and _runtime_file(path.name):
                    continue
                names.append(path.relative_to(root).as_posix())
    stickers = child(root, layout['stickers.index_path']['path'])
    if stickers.is_file():
        names.append(layout['stickers.index_path']['path'])
    return {name: digest(child(root, name)) for name in dict.fromkeys(names)
            if child(root, name).is_file()
            and (not name.endswith('-wal') or child(root, name).stat().st_size > 0)}


def database_files(root, layout):
    """Databases frozen with BEGIN IMMEDIATE for the whole program update."""
    names = list(dict.fromkeys((
        'data/chats.sqlite3', 'data/mcp-access.sqlite3', 'data/admin.sqlite3',
        'data/agent-sessions.sqlite3')))
    names.append(_join(layout['state_directory']['path'], 'state.sqlite3'))
    return [name for name in names if child(root, name).is_file()]


def database_summary(root):
    result = {}
    for name, tables in [('chats.sqlite3', ('messages', 'sources', 'artifact_sources', 'workspaces', 'sessions')),
                         ('mcp-access.sqlite3', ('grants', 'operations', 'chat_sessions'))]:
        path = child(root, 'data/' + name)
        if not path.exists():
            continue
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)) as db:
            if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise UpgradeError('本机数据库完整性检查未通过，未执行升级。')
            present = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            result[name] = {t: db.execute('SELECT count(*) FROM "' + t + '"').fetchone()[0] for t in tables if t in present}
    return result


def upgrade(source, target, *, apply=False, progress=print):
    for raw in (source, target):
        path = Path(raw).absolute()
        if any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)):
            raise UpgradeError('请使用普通本地安装目录，不通过链接或目录联接升级。')
    source, target = Path(source).resolve(), Path(target).resolve()
    if source == target or source.is_relative_to(target) or target.is_relative_to(source):
        raise UpgradeError('新版和旧版必须在互不包含的独立目录。工具应从新解压的目录运行。')
    if running_in((source, target)):
        raise UpgradeError('请先从托盘“彻底退出”新旧 Tulpa，并停止对应开发服务，再重试。')
    progress('正在校验新版程序和旧版安装清单…', flush=True)
    new, nv, new_files = manifest(source, incoming=True)
    old, ov, old_files = manifest(target)
    # The stock catalog and locally edited cards share one directory. Preserve
    # the entire installed catalog, including deliberate deletions; an upgrade
    # must never guess which Markdown file is still a pristine bundled card.
    catalog_files = sorted(n for n in new_files | old_files if native_persona_path(n))
    new_files = {n for n in new_files if not native_persona_path(n)}
    old_files = {n for n in old_files if not native_persona_path(n)}
    installed_manifest = dict(new)
    if catalog_files:
        installed_manifest['files'] = [n for n in new['files'] if not native_persona_path(n)]
        if 'file_sha256' in new:
            installed_manifest['file_sha256'] = {n: h for n, h in new['file_sha256'].items()
                                                if not native_persona_path(n)}
        installed_manifest['preserved_user_paths'] = [NATIVE_PERSONA_DIR]
        installed_manifest['local_update'] = True
    target_private = private_paths(target)
    for name in new_files:
        if PurePosixPath(name).parts[0].lower() in target_private:
            raise UpgradeError('新版程序清单包含本机用户数据路径，拒绝升级。')
    if ov > nv:
        raise UpgradeError('不支持降级；请保留现有目录并联系维护者。')
    if old['edition'] != new['edition']:
        raise UpgradeError('请使用相同版本类型升级：完整版对应完整版，MCP 轻量版对应轻量版。')
    for name in new_files | old_files:
        child(target, name)
    changed = sorted(name for name in new_files if not child(target, name).is_file() or
                     digest(child(target, name)) != digest(child(source, name)))
    if catalog_files and 'build-manifest.json' not in changed:
        changed.append('build-manifest.json')
    obsolete = sorted(old_files - new_files)
    layout = user_layout(target)
    before = database_summary(target)
    state_before = state_files(target, layout)
    backup_size = sum(child(target, n).stat().st_size for n in changed + obsolete if child(target, n).is_file())
    backup_size += sum(child(target, n).stat().st_size for n in state_before)
    new_size = sum(child(source, n).stat().st_size for n in changed)
    required = backup_size + new_size + 64 * 1024 * 1024
    report = dict(from_version=old['version'], to_version=new['version'], edition=new['edition'],
                  changed_files=len(changed), retired_files=len(obsolete), required_free_bytes=required,
                  free_bytes=shutil.disk_usage(target).free, preserved=before, applied=False,
                  preserved_persona_catalog=NATIVE_PERSONA_DIR,
                  catalog_update_policy='preserve_installed_catalog',
                  skipped_catalog_program_files=catalog_files)
    if report['free_bytes'] < required:
        raise UpgradeError('磁盘空间不足，不能同时保留备份和新版程序。请清理其他文件后重试。')
    if not apply:
        return report
    if not changed and not obsolete:
        return dict(report, applied=True, already_current=True)
    lock = child(target, '.tmp/upgrade.lock')
    lock.parent.mkdir(exist_ok=True)
    try:
        lock.open('x', encoding='utf-8').close()
    except FileExistsError:
        raise UpgradeError('上一次升级仍在执行或被中断；请先检查 reports/private/upgrades 中的 journal.json 和备份。') from None
    backup = child(target, 'reports/private/upgrades/' + time.strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:8])
    journal = dict(report, state='preparing', files=[])
    def save():
        (backup / 'journal.json').write_text(json.dumps(journal, ensure_ascii=False, indent=2), 'utf-8')
    safe_to_unlock = True
    try:
        if running_in((source, target)):
            raise UpgradeError('检测到程序重新启动，未执行升级。')
        backup.mkdir(parents=True)
        locks = ExitStack()
        with locks:
            for directory in (source, target):
                try:
                    locks.enter_context(consumer_lease(directory, owner='upgrade'))
                except MigrationError as exc:
                    raise UpgradeError('安装目录消费者未停止，拒绝升级：' + exc.code) from None
            # Every backed-up database must remain frozen for the whole update.
            for name in database_files(target, layout):
                dbpath = child(target, name)
                db = sqlite3.connect(dbpath.as_uri() + '?mode=rw', uri=True, timeout=0)
                locks.callback(db.close)
                db.execute('BEGIN IMMEDIATE')
                locks.callback(db.rollback)
            if state_files(target, layout) != state_before:
                raise UpgradeError('升级检查后数据发生变化，请停止读取任务后重试。')
            # Raw DB + WAL remain a matching recovery set; locks prevent changes.
            for name in state_before:
                dst = child(backup, 'userdata/' + name)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(child(target, name), dst)
            for name in changed + obsolete:
                original = child(target, name)
                if original.is_file():
                    dst = child(backup, 'program/' + name)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(original, dst)
            journal['state'] = 'installing'
            save()
            total = len(changed) + len(obsolete)
            last_progress = 0
            for i, name in enumerate(changed + obsolete, 1):
                dst = child(target, name)
                # Journal before mutation, so abrupt power loss is recoverable too.
                journal['files'].append(name)
                save()
                if name in new_files:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if name == 'build-manifest.json' and catalog_files:
                        dst.write_text(json.dumps(installed_manifest, ensure_ascii=False, indent=2), 'utf-8')
                        if json.loads(dst.read_text('utf-8')) != installed_manifest:
                            raise UpgradeError('更新后的安装清单校验失败。')
                    else:
                        shutil.copy2(child(source, name), dst)
                        if digest(dst) != digest(child(source, name)):
                            raise UpgradeError('更新后的程序校验失败。')
                elif dst.is_file():
                    dst.unlink()  # Exact manifest path, already backed up; never recursive.
                if time.monotonic() - last_progress > 1 or i == total:
                    progress(f'更新程序 {i}/{total}', flush=True)
                    last_progress = time.monotonic()
            if state_files(target, layout) != state_before:
                raise UpgradeError('个人数据校验不一致，停止升级。')
            journal.update(state='completed', applied=True, preserved_state_verified=True)
            save()
    except BaseException:
        # Restore only program files we touched, never overwrite current user data.
        try:
            for name in reversed(journal['files']):
                dst, saved = child(target, name), child(backup, 'program/' + name)
                if saved.is_file():
                    shutil.copy2(saved, dst)
                elif dst.is_file():
                    dst.unlink()
            journal['state'] = 'rolled_back'
            if backup.exists():
                save()
        except BaseException:
            safe_to_unlock = False
            journal['state'] = 'recovery_required'
            save()
        raise
    finally:
        if safe_to_unlock:
            lock.unlink(missing_ok=True)
    return dict(report, applied=True, preserved_state_verified=True, backup=str(backup))


def rollback(target, backup, *, apply=False, progress=print):
    """Restore only program files from a completed upgrade backup.

    User data is never copied back: the current databases are authoritative and
    may contain newer emergency-stop, revocation, budget, UNKNOWN or notice
    state. The backup is validated as a child of this installation, and every
    touched program file is snapshotted under the backup before replacement.
    """
    for raw in (target, backup):
        path = Path(raw).absolute()
        if any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)):
            raise UpgradeError('请使用普通本地目录回退，不通过链接或目录联接。')
    target, backup = Path(target).resolve(), Path(backup).resolve()
    base = child(target, 'reports/private/upgrades')
    if backup == base or not backup.is_relative_to(base):
        raise UpgradeError('备份目录不在本安装的 reports/private/upgrades 下。')
    journal_path = child(backup, 'journal.json')
    try:
        journal = json.loads(journal_path.read_text('utf-8'))
        names, state = journal['files'], journal['state']
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ValueError()
    except (OSError, KeyError, TypeError, ValueError):
        raise UpgradeError('备份记录损坏，未执行回退。') from None
    report = dict(target=str(target), backup=str(backup), state=state,
                  from_version=journal.get('from_version', ''),
                  to_version=journal.get('to_version', ''), files=len(names), applied=False)
    if state == 'rolled_back':
        return dict(report, applied=True, already_rolled_back=True)
    if state != 'completed':
        raise UpgradeError('只有已完成的升级才能从该备份回退；请按 journal.json 人工检查。')
    # Validate the entire journal before taking a lock or mutating any file.
    # Missing original backups must never be interpreted as newly added files.
    old_manifest, _, original_files = manifest(child(backup, 'program'))
    current_manifest, _, installed_files = manifest(target)
    if (current_manifest['version'] != journal.get('to_version') or
            old_manifest['version'] != journal.get('from_version') or
            len(set(names)) != len(names)):
        raise UpgradeError('备份记录与当前程序版本不一致，未执行回退。')
    for name in names:
        path = PurePosixPath(name)
        child(target, name)
        if (not path.parts or native_persona_path(name) or path.parts[0].lower() in private_paths(target) or
                (path.name.lower().startswith('.env') and path.name.lower() != '.env.example') or
                name not in original_files | installed_files):
            raise UpgradeError('回退记录包含非程序路径，未执行回退。')
        if name in original_files and not child(backup, 'program/' + name).is_file():
            raise UpgradeError('原程序备份不完整，未执行回退。')
    if running_in((target,)):
        raise UpgradeError('请先从托盘“彻底退出” Tulpa，再重试回退。')
    if not apply:
        return report
    lock = child(target, '.tmp/upgrade.lock')
    lock.parent.mkdir(exist_ok=True)
    try:
        lock.open('x', encoding='utf-8').close()
    except FileExistsError:
        raise UpgradeError('另有升级或回退正在执行；请先检查 journal.json 和备份。') from None
    pre = backup / ('rollback-pre-' + time.strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:8])
    safe_to_unlock, pre_ready, touched = True, False, []
    consumers = ExitStack()
    try:
        try:
            consumers.enter_context(consumer_lease(target, owner='rollback'))
        except MigrationError as exc:
            raise UpgradeError('安装目录消费者未停止，拒绝回退：' + exc.code) from None
        if running_in((target,)):
            raise UpgradeError('检测到程序重新启动，未执行回退。')
        pre.mkdir(parents=True)
        pre_ready = True
        journal['rollback_pre'] = pre.relative_to(backup).as_posix()
        for name in names:
            current = child(target, name)
            saved = child(backup, 'program/' + name)
            if current.is_file():
                dst = child(pre, name)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(current, dst)
            touched.append(name)
            if saved.is_file():
                current.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(saved, current)
                if digest(current) != digest(saved):
                    raise UpgradeError('回退后的程序校验失败。')
            elif current.is_file():
                current.unlink()
        journal.update(state='rolled_back', rolled_back_at=time.time())
        journal_path.write_text(json.dumps(journal, ensure_ascii=False, indent=2), 'utf-8')
        progress(f'已回退 {len(names)} 个程序文件；个人数据未覆盖。', flush=True)
    except BaseException:
        # Put the post-upgrade program files back; user data was never touched.
        try:
            if pre_ready:
                for name in reversed(touched):
                    current = child(target, name)
                    saved = child(pre, name)
                    if saved.is_file():
                        current.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(saved, current)
                    elif current.is_file():
                        current.unlink()
                journal.update(state='rollback_failed')
                journal_path.write_text(json.dumps(journal, ensure_ascii=False, indent=2), 'utf-8')
        except BaseException:
            safe_to_unlock = False
            journal.update(state='recovery_required')
            journal_path.write_text(json.dumps(journal, ensure_ascii=False, indent=2), 'utf-8')
        raise
    finally:
        consumers.close()
        if safe_to_unlock:
            lock.unlink(missing_ok=True)
    return dict(report, applied=True, rolled_back=True)


def main():
    p = argparse.ArgumentParser(description='保留原目录全部个人数据，校验后更新程序；默认只检查。')
    p.add_argument('--target', required=True, help='原来使用的 Tulpa 文件夹（包含 Tulpa.exe）')
    p.add_argument('--apply', action='store_true', help='备份并执行升级；省略时只检查')
    p.add_argument('--rollback', metavar='BACKUP',
                   help='从 reports/private/upgrades 下的已完成备份回退程序文件（默认只检查）')
    args = p.parse_args()
    try:
        if args.rollback:
            result = rollback(args.target, args.rollback, apply=args.apply)
        else:
            result = upgrade(ROOT, args.target, apply=args.apply)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result.get('rolled_back'):
            print('程序文件已回退；个人数据未覆盖，备份仍保留。')
        elif result.get('already_rolled_back'):
            print('该备份已完成回退，无需重复操作。')
        elif result['applied']:
            print('升级完成。请打开原目录的 Tulpa.exe；无需重新导入。MCP 客户端重新连接即可。')
    except (UpgradeError, OSError, sqlite3.Error) as exc:
        # OS errors may include account paths; keep diagnostics local and concise.
        print(str(exc) if isinstance(exc, UpgradeError) else '操作未完成（' + type(exc).__name__ + '）。请检查本机备份记录，勿删除原目录。', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
