import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from chatlocal import storage_location
from chatlocal.storage_location import StorageError
from chatlocal.sync import message_commit_lock


def execute(path, *statements):
    db = sqlite3.connect(path)
    try:
        with db:
            for statement in statements:
                db.execute(statement)
    finally:
        db.close()


def rows(path):
    db = sqlite3.connect(path)
    try:
        return [row[0] for row in db.execute('SELECT value FROM t ORDER BY rowid')]
    finally:
        db.close()


class StorageMoveTest(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp(prefix='fabula-move-'))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        self.root = base / 'program'
        self.data = self.root / 'data'
        self.data.mkdir(parents=True)
        self.pointer = self.root / 'data-location.json'
        self.target = base / 'moved'
        patcher = patch.multiple(storage_location, DATA=self.data, ROOT=self.root,
                                 DATA_POINTER=self.pointer)
        patcher.start()
        self.addCleanup(patcher.stop)

    def database(self):
        path = self.data / 'chats.sqlite3'
        execute(path, 'CREATE TABLE t(value TEXT)', "INSERT INTO t VALUES('first')")
        return path

    def test_writes_during_the_copy_are_picked_up(self):
        path = self.database()
        (self.data / 'notes.txt').write_text('first', encoding='utf-8')
        # Keep a connection open so later writes land in the write-ahead log
        # and the main database file itself keeps its old timestamp.
        holder = sqlite3.connect(path)
        self.addCleanup(holder.close)
        holder.execute('PRAGMA journal_mode=WAL')
        copy2, fired = shutil.copy2, []

        def write_while_copying(source, target, *args, **kwargs):
            copy2(source, target, *args, **kwargs)
            if Path(source).name == 'notes.txt' and not fired:
                fired.append(True)
                holder.execute("INSERT INTO t VALUES('late')")
                holder.commit()
                Path(source).write_text('late', encoding='utf-8')

        with patch.object(storage_location.shutil, 'copy2', side_effect=write_while_copying):
            result = storage_location.migrate(str(self.target), True)
        self.assertTrue(fired)
        self.assertEqual(rows(self.target / 'chats.sqlite3'), ['first', 'late'])
        self.assertEqual((self.target / 'notes.txt').read_text(encoding='utf-8'), 'late')
        self.assertEqual(result['databases'], 1)
        self.assertIn('旧目录', result['note'])

    def test_unchanged_files_are_copied_once(self):
        self.database()
        (self.data / 'notes.txt').write_text('same', encoding='utf-8')
        with patch.object(storage_location.shutil, 'copy2', wraps=shutil.copy2) as copied:
            result = storage_location.migrate(str(self.target), True)
        self.assertEqual([Path(call.args[0]).name for call in copied.call_args_list], ['notes.txt'])
        self.assertEqual(result['copied'], 2)
        self.assertEqual(rows(self.target / 'chats.sqlite3'), ['first'])
        self.assertEqual(self.pointer.exists(), True)

    def test_real_database_that_cannot_be_backed_up_aborts_the_move(self):
        (self.data / 'broken.sqlite3').write_bytes(b'SQLite format 3\x00' + bytes(4096))
        with self.assertRaises(StorageError) as raised:
            storage_location.migrate(str(self.target), True)
        self.assertEqual(raised.exception.code, 'database_unavailable')
        self.assertFalse(self.target.exists())
        self.assertFalse(self.pointer.exists())

    def test_encrypted_container_is_copied_byte_for_byte(self):
        source = self.data / 'nt_msg.db'
        source.write_bytes(b'SQLite header 3.' + bytes(range(64)))
        self.target.mkdir()
        target = self.target / 'nt_msg.db'
        self.assertFalse(storage_location._copy_database(source, target))
        self.assertEqual(target.read_bytes(), source.read_bytes())

    def test_busy_import_fence_reports_instead_of_copying(self):
        self.database()
        with message_commit_lock(), patch.object(storage_location.time, 'sleep') as sleep, \
                self.assertRaises(ValueError) as raised:
            storage_location.migrate(str(self.target), True)
        self.assertIn('正在读取或导入数据', str(raised.exception))
        self.assertEqual(sleep.call_count, 19)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.pointer.exists())


if __name__ == '__main__':
    unittest.main()
