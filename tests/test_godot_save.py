import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from chatlocal import storage_location
from chatlocal.store import Store
from chatlocal.world import World, WorldError
from chatlocal.world_routes import install_world_routes


class GodotSaveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root / 'data' / 'chats.sqlite3')
        app = FastAPI()
        self.world = install_world_routes(app, store=self.store)
        self.client = TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 1234))
        self.path = '/api/admin/world/godot-save'
        self.headers = {'x-tulpa-ui': '1'}
        self.body = dict(base_revision=0, schema_version='1.0', data={'current_scene': '前院'})

    def test_guard_size_revision_and_conflict_envelope(self):
        first = self.client.get(self.path).json()
        self.assertFalse(first['exists'])
        self.assertEqual(first['revision'], 0)
        self.assertEqual(self.client.put(self.path, json=self.body).status_code, 403)
        for changes, expected in [({'base_revision': False}, 400), ({'data': []}, 400),
                                  ({'schema_version': '2.0'}, 400), ({'data': {'x': '茶' * 90000}}, 413)]:
            self.assertEqual(self.client.put(self.path, json=self.body | changes,
                                             headers=self.headers).status_code, expected)
        wrong_scope = self.headers | {'x-fabula-world-scope': 'previous-persona'}
        self.assertEqual(self.client.put(self.path, json=self.body, headers=wrong_scope).status_code, 409)
        self.assertEqual(self.client.put(self.path, json=self.body, headers=self.headers).json()['revision'], 1)
        stale = self.client.put(self.path, json=self.body, headers=self.headers)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()['error_code'], 'save_revision_conflict')
        self.assertEqual(stale.json()['latest']['data'], self.body['data'])
        self.assertFalse(self.world.get_godot_save('other', 'custom')['exists'])
        self.assertFalse(self.world.get_godot_save('', 'other')['exists'])

    def test_parallel_writers_from_separate_world_instances(self):
        barrier = Barrier(2)
        def put(value):
            world = World(self.store)
            barrier.wait()
            try:
                return world.put_godot_save('a', 'p', '1.0', 0, {'v': value})['revision']
            except WorldError as exc:
                return exc.code
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(put, [1, 2]), [1, 'save_revision_conflict'])
        saved = self.world.get_godot_save('a', 'p')
        mirror = self.store.path.parent / 'world_saves' / (saved['scope'] + '.json')
        self.assertEqual(json.loads(mirror.read_text(encoding='utf-8'))['data'], saved['data'])

    def test_mirror_failure_and_migration(self):
        with patch('chatlocal.world.os.replace', side_effect=PermissionError), self.assertLogs(level='WARNING'):
            self.world.put_godot_save('a', 'p', '1.0', 0, {'name': '星糖'})
        self.world.put_godot_save('a', 'p', '1.0', 1, self.body['data'])
        with patch.multiple(storage_location, DATA=self.store.path.parent, ROOT=self.root,
                            DATA_POINTER=self.root / 'data-location.json'):
            target = self.root / 'moved'
            storage_location.migrate(str(target), True)
        restored = World(Store(target / 'chats.sqlite3')).get_godot_save('a', 'p')
        self.assertEqual(restored['revision'], 2)
        self.assertEqual(restored['data'], self.body['data'])
        mirror = target / 'world_saves' / (restored['scope'] + '.json')
        self.assertEqual(json.loads(mirror.read_text(encoding='utf-8'))['data'], restored['data'])

