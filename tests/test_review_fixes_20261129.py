"""Regression tests for Fabula review fixes (#1–#8)."""
import hashlib
import io
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from chatlocal import config as cfg
from chatlocal import artifacts, data_delete, media, onebot, preferences, storage_location, sync, voice, web_reader
from chatlocal.message_sender import QQSender, SendError
from chatlocal.stage_interaction import StageInteraction
from chatlocal.store import Store


class ReviewFixesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='fabula-review-fixes-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_1_stage_interaction_worker_receives_persona_id(self):
        records = []
        annotations = []
        settled = []
        unknowns = []

        class _Ledger:
            def annotate(self, res_id, data):
                annotations.append((res_id, data))

        class _Gate:
            def __init__(self):
                self.ledger = _Ledger()

            def started(self, res_id):
                pass

            def settle(self, res_id, usage):
                settled.append((res_id, usage))

            def unknown(self, res_id):
                unknowns.append(res_id)

        class _FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def post(self, *args, **kwargs):
                return SimpleNamespace(
                    status_code=200,
                    json=lambda: {
                        'choices': [{'message': {'content': '你好呀，今天也要开心。'}}],
                        'usage': {'prompt_tokens': 10, 'completion_tokens': 5},
                    },
                )

            def close(self):
                pass

        si = StageInteraction()
        gate = _Gate()
        with patch('chatlocal.stage_interaction.httpx.Client', _FakeClient), \
             patch('chatlocal.model_provider.connection', return_value={
                 'base_url': 'https://example.com/v1', 'key': 'k', 'model': 'm', 'provider': 'openai'}), \
             patch('chatlocal.thought_traces.record_simple_completion',
                   side_effect=lambda **kw: records.append(kw)):
            si._worker(gate, 'res-1', 'req-1', 'head', 'p-star',
                       {'MODEL': 'm'}, {'messages': []}, 1, {'primary': 'calm'},
                       threading.Event(), {})

        self.assertEqual(len(settled), 1)
        self.assertEqual(unknowns, [])
        self.assertEqual(len(records), 1)
        self.assertIn('p-star', records[0]['input_preview'])
        self.assertEqual(annotations[-1][1]['stage_state'], 'completed')

    def test_1_stage_interaction_worker_records_error_type_on_exception(self):
        annotations = []

        class _Ledger:
            def annotate(self, res_id, data):
                annotations.append(data)

        class _Gate:
            def __init__(self):
                self.ledger = _Ledger()

            def started(self, res_id):
                raise RuntimeError('boom')

            def unknown(self, res_id):
                pass

        si = StageInteraction()
        with patch('chatlocal.model_provider.connection', return_value={
            'base_url': 'https://example.com/v1', 'key': 'k', 'model': 'm', 'provider': 'openai'}):
            si._worker(_Gate(), 'res-2', 'req-2', 'head', 'p-star',
                       {'MODEL': 'm'}, {'messages': []}, 1, {}, threading.Event(), {})

        self.assertEqual(annotations[-1]['stage_state'], 'unknown')
        self.assertEqual(annotations[-1]['error_type'], 'RuntimeError')

    def test_3_onebot_read_cache_isolated_by_token_and_cleared_on_invalidate(self):
        onebot.invalidate_read_cache()
        self.addCleanup(onebot.invalidate_read_cache)

        class _DummyClient:
            def __init__(self, uid):
                self.uid = uid
                self.calls = 0

            def post(self, url, json=None, headers=None):
                self.calls += 1
                data = {'status': 'ok', 'retcode': 0, 'data': {'user_id': self.uid}}
                return SimpleNamespace(
                    content=b'{}',
                    raise_for_status=lambda: None,
                    json=lambda: data,
                )

        c1 = _DummyClient(111111)
        c2 = _DummyClient(222222)
        sender1 = QQSender({'REPLY_ONEBOT_URL': 'http://127.0.0.1:3000', 'REPLY_ONEBOT_TOKEN': 'tok-a'})
        sender2 = QQSender({'REPLY_ONEBOT_URL': 'http://127.0.0.1:3000', 'REPLY_ONEBOT_TOKEN': 'tok-b'})

        with patch('chatlocal.snowluma_managed.guard'):
            with patch('chatlocal.message_sender._pooled_client', return_value=c1):
                r1 = sender1.call('get_login_info', {})
            with patch('chatlocal.message_sender._pooled_client', return_value=c2):
                r2 = sender2.call('get_login_info', {})
                r2_cached = sender2.call('get_login_info', {})

        self.assertEqual(r1['user_id'], 111111)
        self.assertEqual(r2['user_id'], 222222)
        self.assertEqual(r2_cached['user_id'], 222222)
        self.assertEqual(c1.calls, 1)
        self.assertEqual(c2.calls, 1)

        onebot.invalidate_availability()
        with patch('chatlocal.snowluma_managed.guard'), \
             patch('chatlocal.message_sender._pooled_client', return_value=c2):
            sender2.call('get_login_info', {})
        self.assertEqual(c2.calls, 2)

    def test_5_copy_database_rejects_failed_real_sqlite_and_keeps_encrypted_container(self):
        real_db = self.root / 'real.sqlite3'
        con = sqlite3.connect(str(real_db))
        con.execute('CREATE TABLE t(x INT)')
        con.close()

        enc_db = self.root / 'enc.db'
        enc_db.write_bytes(b'SQLite header 3.' + b'\x00' * 32)

        enc_target = self.root / 'enc_copy.db'
        self.assertFalse(storage_location._copy_database(enc_db, enc_target))
        self.assertEqual(enc_target.read_bytes(), enc_db.read_bytes())

        real_target = self.root / 'real_copy.sqlite3'
        with patch('chatlocal.storage_location.sqlite3.connect', side_effect=sqlite3.DatabaseError('locked')):
            with self.assertRaises(storage_location.StorageError) as ctx:
                storage_location._copy_database(real_db, real_target)
            self.assertEqual(ctx.exception.code, 'backup_failed')

    def test_6_media_cache_image_repairs_corrupted_target_atomically(self):
        buf = io.BytesIO()
        Image.new('RGB', (4, 4), color=(12, 34, 56)).save(buf, format='PNG')
        raw = buf.getvalue()

        with patch.multiple(cfg, ROOT=self.root, DATA=self.root / 'data'), \
             patch.multiple(media, ROOT=self.root, DATA=self.root / 'data'):
            first = media.cache_image(raw)
            target = self.root / first['local_path']
            target.write_bytes(b'corrupted-half-file')
            second = media.cache_image(raw)
            self.assertEqual(second['local_path'], first['local_path'])
            self.assertEqual(target.read_bytes(), raw)

    def test_7_ui_preferences_uses_data_dir_not_root_data(self):
        ext_data = self.root / 'external-data'
        ext_data.mkdir(parents=True)
        old_pref = self.root / 'data' / 'ui-preferences.json'
        old_pref.parent.mkdir(parents=True)
        old_pref.write_text(json.dumps({'theme': 'gpt-glass', 'character': 'gpt'}), encoding='utf-8')

        with patch.multiple(cfg, ROOT=self.root, DATA=ext_data), \
             patch.multiple(preferences, ROOT=self.root, DATA=ext_data):
            from chatlocal import desktop_routes
            with patch.multiple(desktop_routes, ROOT=self.root, DATA=ext_data):
                app = FastAPI()
                desktop_routes.install_desktop_routes(app, root=self.root)
                client = TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 1234))
                res = client.put(
                    '/api/ui-preferences',
                    json={'theme': 'deepseek-life'},
                    headers={'x-chatweave-ui': '1', 'content-type': 'application/json'},
                )
                self.assertEqual(res.status_code, 200)
                self.assertTrue((ext_data / 'ui-preferences.json').is_file())
                self.assertEqual(
                    json.loads((ext_data / 'ui-preferences.json').read_text(encoding='utf-8'))['theme'],
                    'deepseek-life',
                )
                # Old ROOT/data file was not overwritten
                self.assertEqual(json.loads(old_pref.read_text(encoding='utf-8'))['theme'], 'gpt-glass')
                got = client.get('/api/ui-preferences').json()
                self.assertEqual(got['theme'], 'deepseek-life')

    def test_2_external_data_dir_import_media_artifacts_voice_and_delete(self):
        outside_parent = Path(os.environ.get('LOCALAPPDATA') or os.environ.get('USERPROFILE') or 'C:/Users/Public')
        outside_tmp = tempfile.TemporaryDirectory(dir=outside_parent, prefix='fabula-outside-test-')
        self.addCleanup(outside_tmp.cleanup)
        ext_data = Path(outside_tmp.name).resolve()
        self.assertFalse(ext_data.is_relative_to(cfg.ROOT.resolve()))

        export_file = ext_data / 'sample.json'
        payload = {
            'reader': 'chatlog-keeper',
            'days': 7,
            'per_chat': 200,
            'messages': [
                {
                    'platform': 'qq',
                    'conversation_id': '10001:group:20002',
                    'conversation': '测试群',
                    'sender_id': '30003',
                    'sender': '小明',
                    'timestamp': 1730000000000,
                    'content': '第一条测试消息',
                    'source_id': 'm1',
                },
                {
                    'platform': 'qq',
                    'conversation_id': '10001:group:20002',
                    'conversation': '测试群',
                    'sender_id': '30003',
                    'sender': '小明',
                    'timestamp': 1730086400000,
                    'content': '第二条保留消息',
                    'source_id': 'm2',
                },
            ],
        }
        export_file.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')

        buf = io.BytesIO()
        Image.new('RGB', (4, 4), color=(100, 150, 200)).save(buf, format='PNG')
        png_bytes = buf.getvalue()

        with patch.object(cfg, 'DATA', ext_data):
            store = Store(ext_data / 'chats.sqlite3')
            imported = store.import_file(export_file)
            self.assertEqual(imported['imported'], 2)
            with store.connect() as db:
                archive_val = db.execute('SELECT archive FROM sources').fetchone()[0]
            self.assertTrue(archive_val.startswith('data/sources/'))
            self.assertTrue(cfg.local_path(archive_val).is_relative_to(ext_data))

            # Media cache & lookup in external DATA
            cached = media.cache_image(png_bytes)
            self.assertTrue(cached['local_path'].startswith('data/media/'))
            resolved_media = media.media_path(cached)
            self.assertIsNotNone(resolved_media)
            self.assertTrue(resolved_media.is_relative_to(ext_data / 'media'))

            # Artifacts materialize & cache_path in external DATA
            arts = artifacts.Artifacts(store)
            src_doc = ext_data / 'sample.txt'
            src_doc.write_text('hello artifact', encoding='utf-8')
            doc_bytes = src_doc.read_bytes()
            with store.connect() as db:
                db.execute(
                    '''INSERT INTO artifact_sources(source_key,platform,source_type,conversation_id,conversation,
                       sender,sender_id,filename,extension,size,timestamp,metadata_json,discovered_at,last_seen_at)
                       VALUES('k1','qq','message','10001:group:20002','测试群','小明','30003','sample.txt','txt',?,?,?,1,1)''',
                    (len(doc_bytes), 1730000000000, json.dumps({'local_path': str(src_doc), 'md5': hashlib.md5(doc_bytes).hexdigest()})),
                )
                sid = db.execute("SELECT id FROM artifact_sources WHERE source_key='k1'").fetchone()[0]
            mat = arts.materialize(sid, remote=False)
            self.assertTrue(mat['local_path'].startswith('data/artifacts/'))
            self.assertTrue(arts.cache_path(mat).is_file())

            # Voice cleanup in external DATA
            audio_dir = ext_data / 'voice' / 'audio'
            audio_dir.mkdir(parents=True, exist_ok=True)
            keep_wav = audio_dir / 'keep.wav'
            drop_wav = audio_dir / 'drop.wav'
            keep_wav.write_bytes(b'RIFFkeep')
            drop_wav.write_bytes(b'RIFFdrop')
            with store.connect() as db:
                mid = db.execute('SELECT id FROM messages ORDER BY id LIMIT 1').fetchone()[0]
                db.execute(
                    "INSERT INTO voice_sources(message_id,locator_json,wav_path) VALUES(?,?,?)",
                    (mid, '{}', cfg.stored_path(keep_wav)),
                )
            freed = voice.cleanup(store)
            self.assertEqual(freed, len(b'RIFFdrop'))
            self.assertTrue(keep_wav.is_file())
            self.assertFalse(drop_wav.exists())

            # Partial deletion rewrites redacted archive inside external DATA
            del_body = {
                'platform': 'qq',
                'conversations': ['10001:group:20002'],
                'start': '2024-10-27',
                'end': '2024-10-27',
            }
            prev = data_delete.preview(store, del_body)
            self.assertEqual(prev['messages'], 1)
            deleted = data_delete.purge(store, del_body, prev['fingerprint'])
            self.assertEqual(deleted['deleted'], 1)

    def test_4_migration_quiesces_and_freezes_old_data_writes(self):
        src_data = self.root / 'old-data'
        src_data.mkdir(parents=True)
        store = Store(src_data / 'chats.sqlite3')
        target_data = self.root / 'new-data'
        pointer = self.root / 'data-location.json'
        quiesced = []
        self.addCleanup(lambda: storage_location._FROZEN_DIRS.discard(src_data.resolve()))

        with patch.multiple(storage_location, DATA=src_data, ROOT=self.root, DATA_POINTER=pointer):
            result = storage_location.migrate(str(target_data), True, quiesce=lambda: quiesced.append(True))
            self.assertTrue(result['ok'])
            self.assertTrue(result['writes_frozen'])
            self.assertEqual(quiesced, [True])
            self.assertTrue(storage_location.is_data_frozen(src_data))
            self.assertFalse(storage_location.is_data_frozen(target_data))

            # Old store imports are blocked after migration
            dummy = self.root / 'x.json'
            dummy.write_text('{"messages":[]}', encoding='utf-8')
            with self.assertRaises(ValueError):
                store.import_file(dummy)

            # Sync commit lock and outgoing QQ sends are blocked after migration
            with self.assertRaises(ValueError):
                with sync.message_commit_lock():
                    pass

            sender = QQSender({'REPLY_ONEBOT_URL': 'http://127.0.0.1:3000', 'REPLY_ONEBOT_TOKEN': 'tok'})
            with self.assertRaises(SendError) as send_exc:
                sender.call('send_group_msg', {'group_id': 1, 'message': 'hi'}, sending=True)
            self.assertEqual(send_exc.exception.code, 'migration_frozen')

            # Second migration on already-migrated directory is rejected
            with self.assertRaises(storage_location.StorageError) as mig_exc:
                storage_location.migrate(str(self.root / 'another-data'), True)
            self.assertEqual(mig_exc.exception.code, 'already_migrated')

    def test_8_web_reader_dns_timeout_and_multi_address_fallback(self):
        # 1. Slow DNS respects timeout instead of hanging
        def slow_dns(*args, **kwargs):
            time.sleep(2.0)
            return [(2, 1, 6, '', ('93.184.216.34', 443))]

        started = time.monotonic()
        with patch.object(web_reader.socket, 'getaddrinfo', side_effect=slow_dns):
            res = web_reader.read_public_page('https://example.com/slow', {'timeout_seconds': 1})
        elapsed = time.monotonic() - started
        self.assertFalse(res['ok'])
        self.assertEqual(res['error'], 'timeout')
        self.assertLess(elapsed, 1.8)

        # 2. First IP unreachable falls back to second IP
        tried = []
        html = b'<html><head><title>Fallback OK</title></head><body><article><p>Fallback content loaded successfully.</p></article></body></html>'

        class _FakeResp:
            status = 200
            headers = SimpleNamespace(get_content_charset=lambda: 'utf-8')

            def __init__(self, body):
                self._buf = io.BytesIO(body)

            def getheader(self, name, default=''):
                return {'Content-Type': 'text/html; charset=utf-8', 'Content-Encoding': ''}.get(name, default)

            def read(self, n):
                return self._buf.read(n)

        class _FallbackConn:
            def __init__(self, host, address, timeout):
                self.address = address
                self.sock = None

            def request(self, method, path, headers=None):
                tried.append(self.address)
                if self.address == '2001:db8::1':
                    raise OSError('Network is unreachable')

            def getresponse(self):
                return _FakeResp(html)

            def close(self):
                pass

        with patch.object(web_reader, 'public_destination',
                          return_value=('https://example.com/ok', 'example.com', ['2001:db8::1', '93.184.216.34'])), \
             patch.object(web_reader, 'PinnedHTTPS', _FallbackConn):
            ok_res = web_reader.read_public_page('https://example.com/ok', {'timeout_seconds': 5})
        self.assertTrue(ok_res['ok'])
        self.assertEqual(tried, ['2001:db8::1', '93.184.216.34'])
        self.assertIn('Fallback content loaded successfully.', ok_res['content'])


if __name__ == '__main__':
    unittest.main()
