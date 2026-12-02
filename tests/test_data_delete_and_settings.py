"""Automated smoke tests for chatlocal/data_delete.py and chatlocal/desktop_routes.py (DK-H6)."""
import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from dotenv import dotenv_values
from fastapi import FastAPI
from fastapi.testclient import TestClient

FABULA_ROOT = Path(__file__).resolve().parents[1]
if str(FABULA_ROOT) not in sys.path:
    sys.path.insert(0, str(FABULA_ROOT))

from chatlocal import config as cfg
from chatlocal import data_delete, desktop_routes
from chatlocal.store import Store


class DataDeleteSafetyBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='fabula-data-delete-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.data_dir = self.base / 'data'
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.outside_dir = self.base / 'outside-protected'
        self.outside_dir.mkdir(parents=True, exist_ok=True)

    def _import_two_messages(self, store):
        export_file = self.data_dir / 'import-sample.json'
        payload = {
            'reader': 'chatlog-keeper',
            'days': 7,
            'per_chat': 200,
            'messages': [
                {
                    'platform': 'qq',
                    'conversation_id': '10001:group:20002',
                    'conversation': '安全边界测试群',
                    'sender_id': '30001',
                    'sender': '甲',
                    'timestamp': 1730000000000,  # 2024-10-27
                    'content': '待删消息一',
                    'source_id': 'msg-del-1',
                },
                {
                    'platform': 'qq',
                    'conversation_id': '10001:group:20002',
                    'conversation': '安全边界测试群',
                    'sender_id': '30002',
                    'sender': '乙',
                    'timestamp': 1730086400000,  # 2024-10-28
                    'content': '保留消息二',
                    'source_id': 'msg-keep-2',
                },
            ],
        }
        export_file.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        imported = store.import_file(export_file)
        self.assertEqual(imported['imported'], 2)

    def test_purge_blocks_source_archive_outside_sources_root_without_deleting_file_or_rows(self):
        # 1) Sibling file inside DATA but outside DATA/sources (hits archive_root boundary check)
        sibling_dir = self.data_dir / 'protected-sibling'
        sibling_dir.mkdir(parents=True, exist_ok=True)
        sibling_secret = sibling_dir / 'outside-sources.json'
        sibling_secret.write_text('{"keep":"sibling"}', encoding='utf-8')

        # 2) File completely outside DATA and ROOT (hits local_path boundary check)
        outside_secret = self.outside_dir / 'outside-archive.json'
        outside_secret.write_text('{"keep":"forever"}', encoding='utf-8')

        with patch.object(cfg, 'DATA', self.data_dir):
            store = Store(self.data_dir / 'chats.sqlite3')
            self._import_two_messages(store)

            body = {
                'platform': 'qq',
                'conversations': ['10001:group:20002'],
                'start': '2024-10-27',
                'end': '2024-10-27',
            }
            prev = data_delete.preview(store, body)
            self.assertEqual(prev['messages'], 1)

            # Case A: archive path escapes data/sources into another data subdir
            for bad_archive in (
                str(sibling_secret),
                'data/sources/../protected-sibling/outside-sources.json',
            ):
                with store.connect() as db:
                    db.execute('UPDATE sources SET archive=?', (bad_archive,))
                with self.assertRaises(ValueError) as ctx:
                    data_delete.purge(store, body, prev['fingerprint'])
                self.assertIn('来源归档路径异常', str(ctx.exception))
                self.assertTrue(sibling_secret.is_file())
                self.assertEqual(sibling_secret.read_text(encoding='utf-8'), '{"keep":"sibling"}')
                with store.connect() as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM messages').fetchone()[0], 2)

            # Case B: archive path escapes DATA entirely
            for escaped_archive in (
                str(outside_secret),
                'data/sources/../../outside-protected/outside-archive.json',
            ):
                with store.connect() as db:
                    db.execute('UPDATE sources SET archive=?', (escaped_archive,))
                with self.assertRaises(ValueError):
                    data_delete.purge(store, body, prev['fingerprint'])
                self.assertTrue(outside_secret.is_file())
                self.assertEqual(outside_secret.read_text(encoding='utf-8'), '{"keep":"forever"}')
                with store.connect() as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM messages').fetchone()[0], 2)

    def test_purge_never_deletes_outside_media_or_shared_media_or_pinned_artifact(self):
        media_dir = self.data_dir / 'media'
        media_dir.mkdir(parents=True, exist_ok=True)
        sibling_dir = self.data_dir / 'protected-sibling'
        sibling_dir.mkdir(parents=True, exist_ok=True)

        inside_only = media_dir / 'inside-disposable.png'
        inside_shared = media_dir / 'inside-shared.png'
        outside_media_abs = sibling_dir / 'outside-media-abs.png'
        outside_media_rel = sibling_dir / 'outside-media-rel.png'

        inside_only.write_bytes(b'PNG-INSIDE-ONLY')
        inside_shared.write_bytes(b'PNG-SHARED')
        outside_media_abs.write_bytes(b'PNG-OUTSIDE-MEDIA-ABS')
        outside_media_rel.write_bytes(b'PNG-OUTSIDE-MEDIA-REL')

        artifacts_dir = self.data_dir / 'artifacts'
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        pinned_file = artifacts_dir / 'pinned.txt'
        pinned_file.write_bytes(b'PINNED-CONTENT')
        pinned_sha = hashlib.sha256(b'PINNED-CONTENT').hexdigest()

        with patch.object(cfg, 'DATA', self.data_dir):
            store = Store(self.data_dir / 'chats.sqlite3')
            self._import_two_messages(store)

            with store.connect() as db:
                del_id = db.execute("SELECT id FROM messages WHERE source_id='msg-del-1'").fetchone()[0]
                keep_id = db.execute("SELECT id FROM messages WHERE source_id='msg-keep-2'").fetchone()[0]

                db.execute(
                    'UPDATE messages SET media_json=? WHERE id=?',
                    (
                        json.dumps([
                            {'local_path': 'data/media/inside-disposable.png'},
                            {'local_path': 'data/media/inside-shared.png'},
                            {'local_path': str(outside_media_abs)},
                            {'local_path': 'data/media/../protected-sibling/outside-media-rel.png'},
                        ]),
                        del_id,
                    ),
                )
                db.execute(
                    'UPDATE messages SET media_json=? WHERE id=?',
                    (json.dumps([{'local_path': 'data/media/inside-shared.png'}]), keep_id),
                )
                db.execute(
                    '''INSERT INTO artifacts(sha256,size,mime_type,local_path,created_at,last_accessed_at,user_pinned,referenced_by_answer)
                       VALUES(?,?,?,?,1,1,1,0)''',
                    (pinned_sha, len(b'PINNED-CONTENT'), 'text/plain', 'data/artifacts/pinned.txt'),
                )
                db.execute(
                    '''INSERT INTO artifact_sources(source_key,platform,source_type,message_id,conversation_id,conversation,
                       sender,sender_id,filename,extension,size,timestamp,sha256,metadata_json,discovered_at,last_seen_at)
                       VALUES('pin-k1','qq','message',?,'10001:group:20002','安全边界测试群','甲','30001',
                              'pinned.txt','txt',14,1730000000000,?,'{}',1,1)''',
                    (del_id, pinned_sha),
                )

            body = {
                'platform': 'qq',
                'conversations': ['10001:group:20002'],
                'start': '2024-10-27',
                'end': '2024-10-27',
            }
            prev = data_delete.preview(store, body)
            self.assertEqual(prev['messages'], 1)

            # Wrong fingerprint must refuse deletion
            with self.assertRaises(ValueError):
                data_delete.purge(store, body, '0' * 64)
            self.assertTrue(inside_only.is_file())

            # Matching fingerprint deletes only unreferenced in-boundary media
            res = data_delete.purge(store, body, prev['fingerprint'])
            self.assertEqual(res['deleted'], 1)
            self.assertFalse(inside_only.exists(), 'Unreferenced in-boundary media should be removed')
            self.assertTrue(inside_shared.is_file(), 'Media still referenced by kept message must remain')
            self.assertTrue(outside_media_abs.is_file(), 'Path outside data/media must never be deleted')
            self.assertTrue(outside_media_rel.is_file(), 'Relative traversal path outside data/media must never be deleted')
            self.assertTrue(pinned_file.is_file(), 'User-pinned artifact must never be deleted')


class DesktopRoutesSettingsAndOriginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='fabula-desktop-routes-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.data_dir = self.root / 'data'
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._saved_env = {k: os.environ.get(k) for k in desktop_routes._fields}
        for k in desktop_routes._fields:
            os.environ.pop(k, None)
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _make_app(self):
        app = FastAPI()
        desktop_routes.install_desktop_routes(app, root=self.root)
        return app

    def test_verify_local_request_blocks_non_local_clients_hosts_origins_and_missing_ui_headers(self):
        with patch.multiple(cfg, ROOT=self.root, DATA=self.data_dir), \
             patch.multiple(desktop_routes, ROOT=self.root, DATA=self.data_dir):
            app = self._make_app()

            # 1. Non-loopback client IP is rejected for both reads and writes
            remote_client = TestClient(app, base_url='http://127.0.0.1', client=('192.168.1.50', 5555))
            self.assertEqual(remote_client.get('/api/desktop/identity').status_code, 403)
            self.assertEqual(
                remote_client.put(
                    '/api/desktop/settings',
                    json={'provider': 'deepseek', 'model': 'deepseek-chat', 'api_key': 'sk-test-123'},
                    headers={'x-chatweave-ui': '1', 'content-type': 'application/json'},
                ).status_code,
                403,
            )

            # 2. Local client with DNS-rebinding Host header is rejected
            local_client = TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 1234))
            self.assertEqual(
                local_client.get('/api/desktop/identity', headers={'host': 'evil.example:8080'}).status_code,
                403,
            )

            # 3. Cross-origin Origin header and cross-site Sec-Fetch-Site are rejected
            self.assertEqual(
                local_client.get('/api/desktop/identity', headers={'origin': 'https://evil.example'}).status_code,
                403,
            )
            self.assertEqual(
                local_client.get('/api/desktop/identity', headers={'sec-fetch-site': 'cross-site'}).status_code,
                403,
            )

            # 4. Write endpoint requires x-chatweave-ui/x-tulpa-ui header AND application/json Content-Type
            payload = {'provider': 'deepseek', 'model': 'deepseek-chat', 'api_key': 'sk-local-secret-999'}
            self.assertEqual(
                local_client.put('/api/desktop/settings', json=payload).status_code,
                403,
            )
            self.assertIn(
                local_client.put(
                    '/api/desktop/settings',
                    content=json.dumps(payload),
                    headers={'x-chatweave-ui': '1', 'content-type': 'text/plain'},
                ).status_code,
                (403, 422),
            )
            # Directly verify verify_local_request enforces application/json with 403
            from fastapi import HTTPException, Request as FastAPIRequest
            @app.post('/api/test-raw-write')
            def _raw_write(request: FastAPIRequest):
                desktop_routes.verify_local_request(request, write=True)
                return {'ok': True}
            self.assertEqual(
                local_client.post(
                    '/api/test-raw-write',
                    content='raw text',
                    headers={'x-chatweave-ui': '1', 'content-type': 'text/plain'},
                ).status_code,
                403,
            )

            # 5. Valid local same-origin request succeeds and never echoes plaintext API key
            ok_res = local_client.put(
                '/api/desktop/settings',
                json=payload,
                headers={
                    'x-chatweave-ui': '1',
                    'content-type': 'application/json',
                    'origin': 'http://127.0.0.1',
                    'sec-fetch-site': 'same-origin',
                },
            )
            self.assertEqual(ok_res.status_code, 200)
            data = ok_res.json()
            self.assertTrue(data['has_api_key'])
            self.assertEqual(data['model'], 'deepseek-chat')
            self.assertNotIn('sk-local-secret-999', ok_res.text)

            # 6. Switching api_base to another host without re-entering api_key is blocked
            host_switch = local_client.put(
                '/api/desktop/settings',
                json={'api_base': 'https://other-custom.example/v1', 'model': 'custom-m'},
                headers={'x-chatweave-ui': '1', 'content-type': 'application/json'},
            )
            self.assertEqual(host_switch.status_code, 400)
            self.assertEqual(dotenv_values(self.root / '.env').get('API_BASE'), 'https://api.deepseek.com')

    def test_concurrent_settings_saves_enforce_optimistic_lock_and_atomic_env_writes(self):
        with patch.multiple(cfg, ROOT=self.root, DATA=self.data_dir), \
             patch.multiple(desktop_routes, ROOT=self.root, DATA=self.data_dir):
            app = self._make_app()
            client = TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 2345))
            headers = {'x-chatweave-ui': '1', 'content-type': 'application/json'}

            # Invalid If-Match format returns 400
            bad_rev = client.put(
                '/api/desktop/settings',
                json={'provider': 'deepseek', 'model': 'deepseek-chat', 'api_key': 'sk-init'},
                headers=headers | {'if-match': 'not-a-sha256'},
            )
            self.assertEqual(bad_rev.status_code, 400)

            # Seed initial configuration and obtain initial revision
            init_res = client.put(
                '/api/desktop/settings',
                json={'provider': 'deepseek', 'model': 'deepseek-chat', 'api_key': 'sk-init-key'},
                headers=headers,
            )
            self.assertEqual(init_res.status_code, 200)
            rev0 = init_res.json()['settings_revision']
            self.assertEqual(len(rev0), 64)

            # 1. Concurrent optimistic-lock race: 8 writers share rev0 -> strictly 1 wins, 7 get 409
            workers = 8
            barrier = threading.Barrier(workers)
            outcomes = []
            outcomes_lock = threading.Lock()

            def _raced_save(idx):
                local_c = TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 3000 + idx))
                barrier.wait(timeout=5.0)
                res = local_c.put(
                    '/api/desktop/settings',
                    json={'model': f'deepseek-race-{idx}'},
                    headers=headers | {'if-match': f'"{rev0}"'},
                )
                with outcomes_lock:
                    outcomes.append((idx, res.status_code, res.json()))

            threads = [threading.Thread(target=_raced_save, args=(i,)) for i in range(workers)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10.0)

            winners = [item for item in outcomes if item[1] == 200]
            conflicts = [item for item in outcomes if item[1] == 409]
            self.assertEqual(len(winners), 1, f'Expected exactly 1 winner, got: {outcomes}')
            self.assertEqual(len(conflicts), workers - 1)

            winner_idx, _, winner_body = winners[0]
            winner_rev = winner_body['settings_revision']
            self.assertNotEqual(winner_rev, rev0)
            for _, _, c_body in conflicts:
                self.assertEqual(c_body['error_code'], 'revision_conflict')
                self.assertEqual(c_body['current_revision'], winner_rev)

            env_after_race = dotenv_values(self.root / '.env')
            self.assertEqual(env_after_race['MODEL'], f'deepseek-race-{winner_idx}')
            self.assertEqual(env_after_race['API_KEY'], 'sk-init-key')

            # 2. Unconditional concurrent saves serialize cleanly via _settings_lock + atomic replace
            barrier2 = threading.Barrier(workers)
            errors = []

            def _serialized_save(idx):
                try:
                    barrier2.wait(timeout=5.0)
                    desktop_routes.save_product_settings(
                        {'model': f'deepseek-serial-{idx}'},
                        root=self.root,
                    )
                except BaseException as exc:  # pragma: no cover
                    errors.append(exc)

            threads2 = [threading.Thread(target=_serialized_save, args=(i,)) for i in range(workers)]
            for t in threads2:
                t.start()
            for t in threads2:
                t.join(timeout=10.0)

            self.assertEqual(errors, [])
            final_env = dotenv_values(self.root / '.env')
            self.assertIn(final_env['MODEL'], {f'deepseek-serial-{i}' for i in range(workers)})
            self.assertEqual(final_env['API_KEY'], 'sk-init-key')
            # No leaked temporary settings files in .tmp
            leftover_temps = list((self.root / '.tmp').glob('settings-*.env'))
            self.assertEqual(leftover_temps, [])


if __name__ == '__main__':
    unittest.main()
