import hashlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# chatlocal.config repoints TEMP into the program folder when it is imported.
# Remember the real system temp first, so this test can use a data folder outside it.
SYSTEM_TEMP = tempfile.gettempdir()

from PIL import Image  # noqa: E402

from chatlocal import config, data_delete, media, preferences, voice  # noqa: E402
from chatlocal.artifacts import Artifacts  # noqa: E402
from chatlocal.normalize import stamp  # noqa: E402
from chatlocal.store import Store  # noqa: E402


def png():
    buffer = io.BytesIO()
    Image.new('RGB', (2, 2), 'red').save(buffer, 'PNG')
    return buffer.getvalue()


class DataFolderTest(unittest.TestCase):
    """A data folder on another disk must work like the default one."""

    def setUp(self):
        self.outside = Path(tempfile.mkdtemp(prefix='fabula-outside-', dir=SYSTEM_TEMP)).resolve()
        self.addCleanup(shutil.rmtree, self.outside, ignore_errors=True)
        # Modules import DATA by value when they load; point each at the new folder.
        for module in (config, media):
            patcher = patch.object(module, 'DATA', self.outside)
            patcher.start()
            self.addCleanup(patcher.stop)

    def export(self, name='qq.json'):
        payload = {'chatInfo': dict(name='合成测试群', type='group', peerUid='g1', selfUid='me'),
                   'messages': [dict(id='q1', timestamp=stamp('2026-09-19 12:00'),
                                     sender=dict(uid='alice', name='张三'), content=dict(text='测试'))]}
        path = self.outside / name
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        return path

    def test_import_records_the_archive_relative_to_the_data_folder(self):
        store = Store(self.outside / 'chats.sqlite3')
        self.assertEqual(store.import_file(self.export())['imported'], 1)
        with store.connect() as db:
            archive = db.execute('SELECT archive FROM sources').fetchone()[0]
        self.assertTrue(archive.startswith('sources/'), archive)
        saved = config.data_path(archive)
        self.assertEqual(saved.parent, (self.outside / 'sources').resolve())
        self.assertEqual(hashlib.sha256(saved.read_bytes()).hexdigest(), archive[8:-5])

    def test_media_is_cached_and_served_from_the_data_folder(self):
        data = png()
        item = media.cache_image(data)
        path = media.media_path(item)
        self.assertEqual(path.parent.parent, (self.outside / 'media').resolve())
        self.assertEqual(path.read_bytes(), data)
        # An export carries the same reference back through the import path.
        self.assertEqual(media.import_media([item])[0]['status'], 'available')

    def test_truncated_cached_image_is_rewritten(self):
        data = png()
        path = media.media_path(media.cache_image(data))
        path.write_bytes(data[:10])
        media.cache_image(data)
        self.assertEqual(path.read_bytes(), data)

    def test_artifact_cache_resolves_inside_the_data_folder(self):
        layer = Artifacts(Store(self.outside / 'chats.sqlite3'))
        blob = layer.root / ('a' * 64 + '.blob')
        blob.write_bytes(b'x')
        row = dict(local_path=config.stored_path(blob))
        self.assertEqual(layer.cache_path(row), blob.resolve())
        with self.assertRaises(ValueError):
            layer.cache_path(dict(local_path='../../elsewhere.blob'))

    def test_voice_cleanup_keeps_referenced_audio_outside_the_program_folder(self):
        store = Store(self.outside / 'chats.sqlite3')
        store.import_file(self.export())
        audio = self.outside / 'voice' / 'audio'
        audio.mkdir(parents=True)
        (audio / 'kept.wav').write_bytes(b'k' * 10)
        (audio / 'orphan.wav').write_bytes(b'o' * 7)
        with store.connect() as db:
            mid = db.execute('SELECT max(id) FROM messages').fetchone()[0]
            db.execute('INSERT INTO voice_sources(message_id,locator_json,wav_path) VALUES(?,?,?)',
                       (mid, '{}', config.stored_path(audio / 'kept.wav')))
        self.assertEqual(voice.cleanup(store), 7)
        self.assertTrue((audio / 'kept.wav').is_file())
        self.assertFalse((audio / 'orphan.wav').exists())

    def test_deletion_removes_the_archive_from_the_data_folder(self):
        store = Store(self.outside / 'chats.sqlite3')
        store.import_file(self.export())
        body = dict(platform='qq', conversations=[], start='2026-09-01', end='2026-10-01')
        preview = data_delete.preview(store, body)
        self.assertEqual(preview['messages'], 1)
        result = data_delete.purge(store, body, preview['fingerprint'])
        self.assertEqual(result['deleted'], 1)
        self.assertEqual(list((self.outside / 'sources').iterdir()), [])
        self.assertEqual(sum(s['messages'] for s in store.stats()), 0)

    def test_default_layout_keeps_program_relative_rows(self):
        root = self.outside / 'program'
        data = root / 'data'
        saved = data / 'sources' / 'a.json'
        saved.parent.mkdir(parents=True)
        saved.write_text('{}')
        with patch.multiple(config, ROOT=root, DATA=data):
            self.assertEqual(config.stored_path(saved), 'data/sources/a.json')
            self.assertEqual(config.data_path('data/sources/a.json'), saved.resolve())


class AtomicWriteTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix='fabula-atomic-', dir=SYSTEM_TEMP))
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.target = self.folder / 'media' / 'x.bin'
        self.target.parent.mkdir()

    def test_failed_write_publishes_nothing(self):
        with patch.object(config.os, 'replace', side_effect=OSError('disk')), self.assertRaises(OSError):
            config.write_bytes_atomic(self.target, b'payload')
        self.assertEqual(list(self.target.parent.iterdir()), [])

    def test_complete_write_is_published(self):
        config.write_bytes_atomic(self.target, b'payload')
        self.assertEqual(self.target.read_bytes(), b'payload')
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])


class PreferencesLocationTest(unittest.TestCase):
    def test_preferences_follow_the_data_folder(self):
        outside = Path(tempfile.mkdtemp(prefix='fabula-prefs-', dir=SYSTEM_TEMP))
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        with patch.object(config, 'DATA', outside):
            self.assertEqual(preferences._preferences_path(), outside / 'ui-preferences.json')
            self.assertEqual(preferences.save_theme_character({'theme': 'gpt-glass'})['theme'], 'gpt-glass')
            self.assertEqual(preferences.read()['theme'], 'gpt-glass')
        self.assertTrue((outside / 'ui-preferences.json').is_file())

    def test_an_explicit_root_keeps_its_own_preferences(self):
        root = Path(tempfile.mkdtemp(prefix='fabula-prefs-root-', dir=SYSTEM_TEMP))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self.assertEqual(preferences._preferences_path(root), (root / 'data' / 'ui-preferences.json').resolve())


if __name__ == '__main__':
    unittest.main()
