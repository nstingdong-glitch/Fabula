import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import app as fabula_app
from chatlocal import config as chat_config
from chatlocal.store import Store


class M23EndToEndRegressionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.tmp_data = Path(cls._tmp.name) / 'data'
        cls.tmp_data.mkdir(parents=True, exist_ok=True)
        cls.store = Store(cls.tmp_data / 'chats.sqlite3')

        orig_store = Store

        def isolated_store(*args, **kwargs):
            if not args and not kwargs:
                return cls.store
            return orig_store(*args, **kwargs)

        cls._patches = [
            patch.object(chat_config, 'DATA', cls.tmp_data),
            patch('chatlocal.store.Store', side_effect=isolated_store),
            patch('chatlocal.world_routes.Store', side_effect=isolated_store),
        ]
        for p in cls._patches:
            p.start()

        app = fabula_app._create_app(lease='test-lease')
        cls.client = TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 4321))
        cls.headers = {'x-tulpa-ui': '1'}

    @classmethod
    def tearDownClass(cls):
        for p in reversed(cls._patches):
            p.stop()
        cls._tmp.cleanup()

    def test_coop_coep_corp_headers_and_godot_runtime_assets(self):
        runtime = self.client.get('/api/admin/world/godot-runtime')
        self.assertEqual(runtime.status_code, 200)
        info = runtime.json()
        self.assertTrue(info['available'], 'Exported Godot web files must be present in Fabula/web/world-godot/')
        self.assertEqual(info['entry_url'], '/world-godot/index.html')

        for path in ('/', '/world-godot/index.html'):
            res = self.client.get(path)
            self.assertEqual(res.status_code, 200, path)
            self.assertEqual(res.headers.get('cross-origin-opener-policy'), 'same-origin', path)
            self.assertEqual(res.headers.get('cross-origin-embedder-policy'), 'require-corp', path)
            if path.startswith('/world-godot/'):
                self.assertEqual(res.headers.get('cross-origin-resource-policy'), 'same-origin', path)
                self.assertIn('wasm-unsafe-eval', res.headers.get('content-security-policy', ''))

        for asset in ('/world-godot/index.js', '/world-godot/index.worker.js', '/world-godot/index.wasm', '/world-godot/index.pck'):
            res = self.client.get(asset)
            self.assertEqual(res.status_code, 200, asset)
            self.assertGreater(len(res.content), 0, asset)
            self.assertEqual(res.headers.get('cross-origin-opener-policy'), 'same-origin', asset)
            self.assertEqual(res.headers.get('cross-origin-embedder-policy'), 'require-corp', asset)
            self.assertEqual(res.headers.get('cross-origin-resource-policy'), 'same-origin', asset)

    def test_sqlite_godot_save_roundtrip_and_server_time(self):
        before = time.time() - 1.0
        initial = self.client.get('/api/admin/world/godot-save')
        self.assertEqual(initial.status_code, 200)
        self.assertEqual(initial.headers.get('cross-origin-resource-policy'), 'same-origin')
        self.assertEqual(initial.headers.get('cache-control'), 'no-store')
        env0 = initial.json()
        self.assertFalse(env0['exists'])
        self.assertEqual(env0['revision'], 0)
        self.assertGreaterEqual(env0['server_time'], before)

        saved_unix = int(env0['server_time']) - 10800
        save_payload = {
            'schema_version': '1.0',
            'current_scene': 'front_yard',
            'last_saved_unix': saved_unix,
            'inventory': {'item_flour': 4, 'item_butter': 4, 'item_honey': 4},
            'farm_plots': {
                'front_yard:bed_top_0': {
                    'crop_id': 'crop_lavender',
                    'stage_index': 0,
                    'growth_sec': 0.0,
                    'watered_until_unix': saved_unix + 7200,
                }
            },
            'oven_queue': {
                'recipe_id': 'recipe_strawberry_cookie',
                'started_unix': saved_unix,
                'ready_unix': saved_unix + 480,
                'collected': False,
            },
            'stats': {'total_harvested': 2, 'total_baked': 1},
        }
        put_res = self.client.put(
            '/api/admin/world/godot-save',
            json={'schema_version': '1.0', 'base_revision': 0, 'data': save_payload},
            headers=self.headers | {'x-fabula-world-scope': env0['scope']},
        )
        self.assertEqual(put_res.status_code, 200)
        ack = put_res.json()
        self.assertTrue(ack['ok'])
        self.assertEqual(ack['revision'], 1)
        self.assertGreaterEqual(ack['server_time'], before)

        reloaded = self.client.get('/api/admin/world/godot-save').json()
        self.assertTrue(reloaded['exists'])
        self.assertEqual(reloaded['revision'], 1)
        self.assertEqual(reloaded['data'], save_payload)
        self.assertGreaterEqual(reloaded['server_time'], before)

        state = self.client.get('/api/admin/world/state').json()
        self.assertEqual(state['godot_scope'], reloaded['scope'])
        self.assertGreaterEqual(state['server_time'], before)


if __name__ == '__main__':
    unittest.main()
