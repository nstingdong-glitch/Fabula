import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from chatlocal.store import Store
from chatlocal.world import resolve_world_item
from chatlocal.world_routes import install_world_routes


class M31FeedTest(unittest.TestCase):
    now = 1_700_000_000.0
    path = '/api/admin/world/feed'
    headers = {'x-tulpa-ui': '1'}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / 'chats.sqlite3')
        app = FastAPI()
        install_world_routes(app, store=self.store, clock=lambda: self.now)
        self.client = TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 4321))
        self.addCleanup(self.client.close)
        self.assertEqual(self.client.get('/api/admin/world/state').status_code, 200)

    def reset_stats(self, *, satiety=50.0, hydration=50.0):
        with self.store.connect() as db:
            db.execute('UPDATE world_pet_state SET satiety=?, hydration=?, comfort=50, '
                       'bond_exp=0, bond_level=1, updated_at=?', (satiety, hydration, self.now))

    def test_all_four_godot_dishes_change_stats(self):
        cases = {
            'item_dish_strawberry_cookie': (22, -4, 2.0, 7, 'snack', 'eating_snack'),
            'item_dish_lavender_tea': (5, 36, 2.0, 7, 'drink', 'drinking_tea'),
            'item_dish_tomato_soup': (32, 18, 2.0, 8, 'snack', 'eating_snack'),
            'item_dish_carrot_cake': (28, -3, 2.3, 9, 'snack', 'eating_snack'),
        }
        for item_id, (satiety, hydration, comfort, bond, category, pose) in cases.items():
            with self.subTest(item_id=item_id):
                self.reset_stats()
                response = self.client.post(self.path, json={'item_id': item_id}, headers=self.headers)
                self.assertEqual(response.status_code, 200, response.text)
                body = response.json()
                self.assertTrue(body['accepted'])
                self.assertTrue(body['line'])
                self.assertEqual(body['item']['item_id'], item_id)
                self.assertEqual(body['item']['category'], category)
                self.assertEqual(body['item']['pose'], pose)
                self.assertEqual(body['item']['anchor_id'], 'tea_bar')
                stats = body['state']['stats']
                self.assertEqual(stats['satiety'], 50 + satiety)
                self.assertEqual(stats['hydration'], 50 + hydration)
                self.assertAlmostEqual(stats['comfort'], 50 + comfort)
                self.assertEqual(stats['bond_exp'], bond)
                self.assertEqual(body['bond_gained'], bond)

    def test_soup_obeys_snack_fullness_and_legacy_cookie_resolves(self):
        self.reset_stats(satiety=99.0)
        response = self.client.post(self.path, json={'item_id': 'item_dish_tomato_soup'}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()['accepted'])
        self.assertEqual(response.json()['bond_gained'], 0)
        self.assertEqual(resolve_world_item('曲奇'), 'star_cookie')


if __name__ == '__main__':
    unittest.main()
