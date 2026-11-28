"""User-chosen local data folder, with verified whole-directory migration.

Fabula keeps one data folder (chat database, authorization, persona storage,
memory, attachments, indexes and controller state). Moving it is done only
after a boundary check, a copy, a read-back verification and an atomic pointer
write. The old folder is never deleted, and a failed migration keeps running
from the original folder.
"""
import json
import os
import shutil
import sqlite3
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .config import DATA, DATA_POINTER, DATA_WARNING, ROOT

SQLITE_SUFFIXES = ('.sqlite3', '.db')
SKIP_SUFFIXES = ('-wal', '-shm', '-journal')
# WebView2 profile/cache folder (ChatWeave.cs uses data/desktop-webview). The
# running browser locks its files, so copying it can block migration, and the
# cache is rebuilt after restart; it is not user data.
EXCLUDED_DIRS = ('desktop-webview',)
SCOPE = (
    '聊天记录与会话数据库（保留账号、群关联和可见范围）',
    '人格、记忆、学习与授权数据库（原样整体迁移）',
    '附件、图片与媒体文件',
    '控制器配置、预算账本与本地停止状态',
    '导入快照与索引文件',
    '桌面界面缓存（desktop-webview）不迁移，重启后自动重建',
)
NOTE = ('迁移会整体复制 data 目录，不拆分共享数据库，也不复制 .env 或登录凭据；'
        '完成后旧目录保留，重启 Fabula 才使用新位置。')


class StorageError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.status = code, status


def _pointer():
    if not DATA_POINTER.exists():
        return {}
    try:
        value = json.loads(DATA_POINTER.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise StorageError('pointer_invalid', '数据位置记录损坏，未执行迁移。', 409) from None
    return value if isinstance(value, dict) else {}


def _resolved(raw):
    path = Path(str(raw or '').strip())
    if not str(raw or '').strip():
        return None
    if not path.is_absolute():
        path = ROOT / path
    return path.resolve()


def _usage(folder):
    size = files = 0
    for root, dirs, names in os.walk(folder, followlinks=False):
        for name in dirs:
            path = Path(root) / name
            try:
                if path.is_symlink():
                    raise StorageError('unsafe_path', f'数据目录包含链接，未迁移：{path}', 409)
            except OSError as exc:
                raise StorageError('folder_unreadable', f'无法读取数据文件：{exc}', 409) from None
        dirs[:] = [name for name in dirs if name not in EXCLUDED_DIRS]
        for name in names:
            path = Path(root) / name
            try:
                if path.is_symlink():
                    raise StorageError('unsafe_path', f'数据目录包含链接，未迁移：{path}', 409)
                size += path.stat().st_size
                files += 1
            except FileNotFoundError:
                # Live app state uses atomic temp files (name~RF*.TMP) that
                # vanish between listdir and stat; they carry no user data.
                continue
            except OSError as exc:
                raise StorageError('folder_unreadable', f'无法读取数据文件：{exc}', 409) from None
    return size, files


def status():
    size, files = _usage(DATA)
    pointer = _pointer()
    recorded = _resolved(pointer.get('current'))
    default = (ROOT / 'data').resolve()
    try:
        free = shutil.disk_usage(DATA).free
    except OSError:
        free = None
    return dict(
        path=str(DATA), default=str(default), files=files, bytes=size,
        free_bytes=free, pointer=str(DATA_POINTER), recorded=str(recorded) if recorded else '',
        previous=str(pointer.get('previous') or ''), fallback=bool(DATA_WARNING),
        warning=DATA_WARNING, pending_restart=bool(recorded and recorded != DATA.resolve()),
        scope=list(SCOPE), note=NOTE,
        privacy='记忆保存在本机。只有按需检索或实际调用模型时，相关片段才会发送给当前模型服务商；'
                '打开本页或查看路径不会触发模型调用。')


def _target(folder, *, require_parent=True):
    raw = str(folder or '').strip()
    if not raw:
        raise StorageError('folder_required', '请填写新的数据位置。')
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise StorageError('folder_required', '请填写绝对路径。')
    try:
        path = path.resolve()
    except OSError as exc:
        raise StorageError('folder_unavailable', f'该位置不可用：{exc}') from None
    source = DATA.resolve()
    if path == source:
        raise StorageError('folder_same', '新位置与当前位置相同。')
    if path == Path(path.anchor):
        raise StorageError('folder_root', '不能把磁盘根目录作为数据目录。')
    if source in path.parents:
        raise StorageError('folder_inside', '新位置不能位于当前数据目录内部。')
    if path.exists():
        if not path.is_dir():
            raise StorageError('folder_unavailable', '该路径已存在且不是文件夹。')
        try:
            entries = list(path.iterdir())
        except OSError as exc:
            raise StorageError('folder_unavailable', f'无法读取目标文件夹：{exc}') from None
        if entries:
            raise StorageError('folder_not_empty', '目标文件夹不是空目录；为避免覆盖，未执行迁移。')
        parent = path.parent
    else:
        parent = path.parent
        if require_parent and not parent.is_dir():
            raise StorageError('folder_unavailable', '目标位置的上级文件夹不存在，请先创建磁盘目录。')
    try:
        free = shutil.disk_usage(parent).free
    except OSError as exc:
        raise StorageError('folder_unavailable', f'目标磁盘不可用：{exc}') from None
    return path, free


def preview(folder):
    source = DATA.resolve()
    size, files = _usage(source)
    target, free = _target(folder)
    needed = size + max(64 * 1024 * 1024, int(size * 0.1))
    if free < needed:
        raise StorageError('disk_space', '目标磁盘剩余空间不足；未执行迁移。', 409)
    return dict(ok=True, source=str(source), target=str(target), files=files, bytes=size,
                free_bytes=free, required_bytes=needed, scope=list(SCOPE), note=NOTE,
                becomes_current_after_restart=True)


def _sqlite_files(folder):
    return [path for path in folder.rglob('*')
            if path.is_file() and path.suffix.lower() in SQLITE_SUFFIXES]


SQLITE_HEADER = b'SQLite format 3\x00'


def _is_sqlite(path):
    try:
        with path.open('rb') as stream:
            return stream.read(16) == SQLITE_HEADER
    except OSError:
        return False


def _copy_database(source, target):
    """Copy a SQLite database with its online backup; keep other containers as bytes.

    QQ snapshots store ``SQLite header 3.`` containers (encrypted, not readable
    by sqlite3). ``.db`` is just an extension there, so those files are copied
    byte-for-byte. A real database that cannot be backed up aborts the move:
    copying only its main file could silently drop committed WAL pages.
    """
    try:
        con = sqlite3.connect(str(source), timeout=15)
        try:
            dest = sqlite3.connect(str(target))
            try:
                con.backup(dest)
            finally:
                dest.close()
        finally:
            con.close()
    except sqlite3.DatabaseError:
        if _is_sqlite(source):
            raise StorageError('database_unavailable',
                               f'数据库 {source.name} 被占用或已损坏，未完成备份；未执行迁移。', 409) from None
        shutil.copy2(source, target)
        return False
    return True


def _verify_database(source, target):
    def inspect(path):
        con = sqlite3.connect(str(path), timeout=10)
        try:
            check = con.execute('PRAGMA integrity_check').fetchone()
            tables = con.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
            return (check[0] if check else ''), tables
        finally:
            con.close()
    src, dst = inspect(source), inspect(target)
    if dst != src or dst[0] != 'ok':
        raise StorageError('verify_failed', f'数据库复本校验失败：{source.name}', 409)


def _changed_since(path, since_ns):
    """A SQLite file also changes through its write-ahead log."""
    try:
        return max(p.stat().st_mtime_ns for p in (path, Path(str(path) + '-wal'), Path(str(path) + '-journal'))
                   if p.exists()) >= since_ns
    except OSError:
        return True


def _copy_pass(source, target, since_ns=None):
    """Copy the data tree; with ``since_ns`` only what changed since that instant."""
    copied, databases = 0, []
    for root, dirs, names in os.walk(source, followlinks=False):
        for name in dirs:
            if (Path(root) / name).is_symlink():
                raise StorageError('unsafe_path', f'数据目录包含链接，未迁移：{name}', 409)
        dirs[:] = [name for name in dirs if name not in EXCLUDED_DIRS]
        for name in names:
            path = Path(root) / name
            if path.is_symlink():
                raise StorageError('unsafe_path', f'数据目录包含链接，未迁移：{path}', 409)
            if path.name.endswith(SKIP_SUFFIXES):
                continue
            if since_ns is not None and not _changed_since(path, since_ns):
                continue
            dest = target / path.relative_to(source)
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                if path.suffix.lower() in SQLITE_SUFFIXES:
                    if _copy_database(path, dest):
                        databases.append((path, dest))
                else:
                    shutil.copy2(path, dest)
            except FileNotFoundError:
                # Atomic temp files from live state can vanish mid-copy.
                continue
            copied += 1
    return copied, databases


@contextmanager
def _imports_held():
    """Hold both import fences so no message batch is half-committed in the copy."""
    from .sync import ingestion_lock
    with ExitStack() as stack:
        for attempt in range(20):
            try:
                stack.enter_context(ingestion_lock())
                break
            except ValueError as exc:
                # A live commit only holds the fence for a moment; give it time.
                if '正在读取或导入数据' not in str(exc) or attempt == 19:
                    raise
                time.sleep(.5)
        yield


def _write_pointer(target):
    value = dict(version=1, current=str(target), previous=str(DATA.resolve()),
                 updated_at=time.time())
    temp = DATA_POINTER.with_name('.' + DATA_POINTER.name + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temp, DATA_POINTER)


def migrate(folder, confirmed):
    if confirmed is not True:
        raise StorageError('confirm_required', '迁移前需要确认范围与重启要求。')
    plan = preview(folder)
    source, target = Path(plan['source']), Path(plan['target'])
    created = False
    existed = target.exists()
    if existed and any(target.iterdir()):
        raise StorageError('folder_not_empty', '目标文件夹在确认前已变为非空；未执行迁移。')
    try:
        if not target.exists():
            target.mkdir(parents=True)
            created = True
        with _imports_held():
            started = time.time_ns()
            copied, databases = _copy_pass(source, target)
            for src, dest in databases:
                _verify_database(src, dest)
            # The application keeps running while it is copied. Pick up what it
            # wrote meanwhile; whatever it writes after this stays in the old folder.
            late, changed = _copy_pass(source, target, since_ns=started)
            for src, dest in changed:
                _verify_database(src, dest)
            copied += late
        _write_pointer(target)
    except BaseException:
        if created:
            shutil.rmtree(target, ignore_errors=True)
        elif existed:
            for child in target.iterdir():
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink(missing_ok=True)
        raise
    return dict(ok=True, source=str(source), target=str(target), copied=copied,
                databases=len({path for path, _ in databases} | {path for path, _ in changed}),
                bytes=plan['bytes'], restart_required=True, old_kept=True,
                note='迁移与校验已完成，旧目录保留。请立即完全退出并重新打开 Fabula；在此之前产生的新数据只写入旧目录。')


def open_folder():
    folder = DATA.resolve()
    if not folder.is_dir():
        raise StorageError('folder_unavailable', '数据目录当前不可用。', 409)
    if os.name == 'nt':
        os.startfile(str(folder))
    else:
        raise StorageError('unsupported', '当前系统不支持从界面打开目录。', 409)
    return dict(ok=True, path=str(folder))


def repair():
    """Align the pointer with the folder this process actually opened."""
    if not DATA_WARNING:
        return dict(ok=True, changed=False, path=str(DATA))
    pointer = _pointer()
    _write_pointer(DATA.resolve())
    return dict(ok=True, changed=True, path=str(DATA), previous=pointer.get('current') or '',
                note='已把可用目录写回位置记录；无需再次迁移。')
