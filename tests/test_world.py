"""Core offline acceptance tests for the upgraded authoritative 2D World backend."""
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from chatlocal import config as cfg  # noqa: E402
from chatlocal import world as world_module  # noqa: E402


class WorldTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='fabula-world-')
        self.addCleanup(self.tmp.cleanup)
        self.old_data, self.old_root = cfg.DATA, cfg.ROOT
        cfg.DATA = Path(self.tmp.name)
        cfg.ROOT = Path(self.tmp.name)
        self.addCleanup(self._restore_config)
        from chatlocal.store import Store
        self.store = Store(Path(self.tmp.name) / 'test.sqlite3')
        self.now = self._beijing(14, 0)
        self.world = world_module.World(self.store, clock=lambda: self.now)

    def _restore_config(self):
        cfg.DATA, cfg.ROOT = self.old_data, self.old_root

    @staticmethod
    def _beijing(hour, minute=0, day=20):
        return datetime(2026, 11, day, hour, minute,
                        tzinfo=world_module.TZ_SHANGHAI).timestamp()

    def _state(self, now=None, account='bot1', persona='custom'):
        return self.world.state(account, persona, now=self.now if now is None else now)

    def _scenario(self, now, title, activity):
        self.world.state('bot1', 'custom', now=now)
        day, slot, _ = world_module.day_slot(now)
        with self.store.connect() as db:
            db.execute('UPDATE life_daily_slices SET title=?,activity=?,detail=?,dynamic_note=? '
                       'WHERE bot_account=? AND persona_id=? AND day_key=? AND slot_index=?',
                       (title, activity, '', '', 'bot1', 'custom', day, slot))
            db.execute('UPDATE world_pet_state SET satiety=80.0,hydration=80.0,updated_at=? '
                       'WHERE bot_account=? AND persona_id=?', (now, 'bot1', 'custom'))
        return self.world.state('bot1', 'custom', now=now)

    def test_initial_state_uses_godot_canonical_zones_and_zero_model_calls(self):
        with patch('httpx.Client', side_effect=AssertionError('state must not call a model')):
            state = self._state()
        self.assertEqual(state['contract_version'], '2.0')
        self.assertEqual(state['beijing_time'], '14:00')
        self.assertEqual(state['lighting_phase'], 'afternoon')
        self.assertEqual(state['cat_name'], '蜜柑')
        character = state['character']
        self.assertEqual(character['zone_id'], 'house_1f')
        self.assertEqual(character['persona_id'], 'custom')
        stats = state['stats']
        self.assertEqual(stats['satiety'], 80.0)
        self.assertEqual(stats['hydration'], 80.0)
        self.assertEqual(stats['comfort'], 90.0)
        self.assertEqual(stats['bond_level'], 1)
        self.assertEqual(stats['bond_exp'], 0)
        self.assertEqual(stats['bond_next_exp'], 50)
        self.assertTrue({'house_1f', 'house_2f', 'front_yard', 'back_yard',
                         'town_street', 'town_grocery', 'town_bakery', 'town_park', 'town_library'}.issubset(set(state['zones'])))
        self.assertIn('inventory', state)
        self.assertIn('farm', state)
        self.assertIn('kitchen', state)
        self.assertIn('wallet', state)

    def test_daytime_decay_and_floor(self):
        self._state(self._beijing(14, 0))
        state = self._state(self._beijing(18, 0))
        self.assertAlmostEqual(state['stats']['satiety'], 62.0, places=1)
        self.assertAlmostEqual(state['stats']['hydration'], 56.0, places=1)
        night_start = self._beijing(2, 30, day=21)
        self._state(night_start, account='bot_floor')
        long_state = self._state(night_start + 100 * 3600, account='bot_floor')
        self.assertAlmostEqual(long_state['stats']['satiety'], 15.0, places=1)
        self.assertAlmostEqual(long_state['stats']['hydration'], 15.0, places=1)

    def test_lighting_phase_slice_and_late_night_sleeping(self):
        state_book = self._scenario(self._beijing(8, 30), '翻两页书', '窝在窗边看一小段故事')
        self.assertEqual(state_book['lighting_phase'], 'morning')
        self.assertEqual(state_book['character']['zone_id'], 'house_1f')
        self.assertEqual(state_book['character']['anchor_id'], 'bookshelf')
        self.assertEqual(state_book['character']['pose'], 'browsing_books')

        state_night = self._scenario(self._beijing(2, 30), '夜间小活动', '在房间随便待着')
        self.assertEqual(state_night['lighting_phase'], 'late_night')
        self.assertEqual(state_night['character']['zone_id'], 'house_2f')
        self.assertEqual(state_night['character']['anchor_id'], 'bed')
        self.assertEqual(state_night['character']['pose'], 'sleeping')
        self.assertEqual(state_night['character']['expression'], '安睡')

    def test_moon_phase_accuracy(self):
        for instant, label in (('2026-11-09T07:02', '新月'), ('2026-11-24T14:53', '满月')):
            now = datetime.fromisoformat(instant + '+00:00').timestamp()
            self.assertEqual(self._state(now=now)['moon']['label'], label)

    def test_heartflow_and_workshop_priority(self):
        folder = Path(self.tmp.name) / 'controller'
        folder.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(folder / 'state.sqlite3')
        try:
            db.execute('CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT)')
            db.execute('INSERT INTO meta VALUES(?,?)', ('heartflow_state_v1', json.dumps({
                'g1': dict(mode='focus', energy=.8, updated_at=self.now,
                           focus_until=self.now + 30, thought_at=self.now,
                           last_bot_at=self.now, last_thought='正在看群里的新消息')}, ensure_ascii=False)))
            db.commit()
        finally:
            db.close()
        state = self.world.state('bot1', 'custom', group='g1', now=self.now)
        self.assertEqual(state['character']['zone_id'], 'house_1f')
        self.assertEqual(state['character']['anchor_id'], 'computer_desk')
        self.assertEqual(state['character']['pose'], 'typing_chat')
        self.assertEqual(state['character']['bubble_source'], 'heartflow_focus')

    def test_feed_fullness_and_interact_cooldown(self):
        fed = self.world.feed('bot1', 'custom', 'strawberry_cake', now=self.now)
        self.assertTrue(fed['accepted'])
        self.assertEqual(fed['state']['stats']['satiety'], 100.0)
        self.assertEqual(fed['state']['stats']['bond_exp'], 8)
        rejected = self.world.feed('bot1', 'custom', 'strawberry_cake', now=self.now)
        self.assertFalse(rejected['accepted'])
        self.assertIn('圆滚滚', rejected['line'])

        first = self.world.interact('bot1', 'custom', 'hand', now=self.now)
        second = self.world.interact('bot1', 'custom', 'hand', now=self.now)
        self.assertFalse(first['interaction']['cooldown'])
        self.assertTrue(second['interaction']['cooldown'])
        self.assertEqual(second['interaction']['bond_gained'], 0)

    def test_routes_guard_and_legacy_routes_removed(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from chatlocal.world_routes import install_world_routes
        app = FastAPI()
        install_world_routes(app, store=self.store, clock=lambda: self.now, start_ticker=False)
        client = TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 50000))
        self.addCleanup(client.close)

        st = client.get('/api/admin/world/state')
        self.assertEqual(st.status_code, 200)
        self.assertEqual(st.headers.get('cache-control'), 'no-store')
        self.assertEqual(client.post('/api/admin/world/feed', json={'item_id': 'star_candy'}).status_code, 403)
        self.assertEqual(client.post('/api/admin/world/feed', json={'item_id': 'star_candy'},
                                     headers={'x-tulpa-ui': '1'}).status_code, 200)
        # Stage 0.9: retired legacy world-stage routes must return 404
        self.assertEqual(client.post('/api/admin/world/facility', json={'action': 'pet_cat'},
                                     headers={'x-tulpa-ui': '1'}).status_code, 404)
        self.assertEqual(client.post('/api/admin/world/manor/backyard', json={'action': 'water_all'},
                                     headers={'x-tulpa-ui': '1'}).status_code, 404)

    def test_house_1f_sofa_rest_restores_energy_comfort_with_cooldown(self):
        # Lower energy and comfort so recovery deltas are observable
        self._state(self.now)
        with self.store.connect() as db:
            db.execute(
                "UPDATE world_pet_state SET energy=60.0, comfort=70.0, updated_at=? "
                "WHERE bot_account='bot1' AND persona_id='custom'",
                (self.now,),
            )

        # First sofa_rest restores +15 energy and +12 comfort and writes diary/chat context
        first = self.world.submit_command(
            'bot1', 'custom', verb='interact_prop',
            target={'prop_id': 'cozy_sofa', 'zone_id': 'house_1f', 'anchor_id': 'cozy_sofa', 'activity_id': 'sofa_rest'},
            source='guide', now=self.now,
        )
        self.assertEqual(first['status'], 'accepted')
        self.assertTrue(first['result']['restored'])
        self.assertFalse(first['result']['cooldown'])
        self.assertAlmostEqual(first['result']['energy_delta'], 15.0, places=1)
        self.assertAlmostEqual(first['result']['comfort_delta'], 12.0, places=1)
        self.assertAlmostEqual(first['state']['stats']['energy_score'], 75.0, places=1)
        self.assertAlmostEqual(first['state']['stats']['comfort'], 82.0, places=1)
        self.assertEqual(first['state']['character']['anchor_id'], 'cozy_sofa')
        diary = self.world.status_topic('bot1', 'custom', 'diary', now=self.now)
        self.assertIn('暖灯懒人沙发', diary['summary'])

        # Repeating within 30 minutes is blocked from stat farming (cooldown=True)
        second = self.world.submit_command(
            'bot1', 'custom', verb='interact_prop',
            target={'prop_id': 'cozy_sofa', 'zone_id': 'house_1f', 'anchor_id': 'cozy_sofa', 'activity_id': 'sofa_rest'},
            source='guide', now=self.now + 600,
        )
        self.assertEqual(second['status'], 'accepted')
        self.assertFalse(second['result']['restored'])
        self.assertTrue(second['result']['cooldown'])
        self.assertGreater(second['result']['cooldown_remaining_sec'], 0)
        self.assertEqual(second['result']['energy_delta'], 0.0)
        self.assertEqual(second['result']['comfort_delta'], 0.0)

        # After 30-minute cooldown expires, sofa_rest recovers again
        third = self.world.submit_command(
            'bot1', 'custom', verb='interact_prop',
            target={'prop_id': 'cozy_sofa', 'zone_id': 'house_1f', 'anchor_id': 'cozy_sofa', 'activity_id': 'sofa_rest'},
            source='guide', now=self.now + 1850,
        )
        self.assertEqual(third['status'], 'accepted')
        self.assertTrue(third['result']['restored'])
        self.assertFalse(third['result']['cooldown'])
        self.assertGreater(third['result']['energy_delta'], 0.0)
        self.assertGreater(third['result']['comfort_delta'], 0.0)

    def test_house_2f_vanity_mirror_outfit_sync_and_chat_context(self):
        # Default outfit exposed in state & character
        st0 = self._state(self.now)
        self.assertEqual(st0['character']['outfit_color'], 'caramel_classic')
        self.assertEqual(st0['character']['outfit_accessory'], 'acc_star_candy_clip')
        self.assertEqual(st0['outfit']['outfit_color'], 'caramel_classic')

        # Change outfit via unified command API
        changed = self.world.submit_command(
            'bot1', 'custom', verb='change_outfit',
            target={'outfit_color': 'starry_lavender', 'outfit_accessory': 'acc_straw_hat'},
            source='guide', now=self.now,
        )
        self.assertEqual(changed['status'], 'accepted')
        self.assertEqual(changed['result']['outfit_color'], 'starry_lavender')
        self.assertEqual(changed['result']['outfit_accessory'], 'acc_straw_hat')
        self.assertEqual(changed['state']['character']['outfit_color'], 'starry_lavender')
        self.assertEqual(changed['state']['character']['outfit_accessory'], 'acc_straw_hat')
        self.assertEqual(changed['state']['character']['zone_id'], 'house_2f')
        self.assertEqual(changed['state']['character']['anchor_id'], 'vanity_mirror')

        # Event stream records outfit_changed
        evs = self.world.events_since('bot1', 'custom', after_id=0)['events']
        self.assertTrue(any(
            e['kind'] == 'outfit_changed'
            and e['payload'].get('outfit_color') == 'starry_lavender'
            and e['payload'].get('outfit_accessory') == 'acc_straw_hat'
            for e in evs
        ))

        # Chat world_context v2 & world_status(topic='outfit') naturally reflect outfit
        snap = self.world.snapshot('bot1', 'custom', now=self.now)
        ctx = world_module.describe_world_context_v2(snap, max_len=220)
        self.assertIn('星空紫裙子', ctx)
        self.assertIn('编织小草帽', ctx)
        topic = self.world.status_topic('bot1', 'custom', 'outfit', now=self.now)
        self.assertEqual(topic['outfit_color'], 'starry_lavender')
        self.assertEqual(topic['outfit_accessory'], 'acc_straw_hat')
        self.assertIn('星空紫裙子', topic['summary'])

        # Invalid outfit ID rejected cleanly
        with self.assertRaises(world_module.WorldError):
            self.world.submit_command(
                'bot1', 'custom', verb='change_outfit',
                target={'outfit_color': 'nonexistent_color'},
                source='guide', now=self.now,
            )

        # Godot save roundtrip syncs outfit fields back into world_pet_state
        self.world.put_godot_save('bot1', 'custom', '1.0', 0, {
            'current_scene': 'house_2f',
            'outfit_color': 'matcha_lime',
            'outfit_accessory': 'acc_knit_shawl',
        })
        st_after_save = self.world.snapshot('bot1', 'custom', now=self.now)
        self.assertEqual(st_after_save['character']['outfit_color'], 'matcha_lime')
        self.assertEqual(st_after_save['character']['outfit_accessory'], 'acc_knit_shawl')


if __name__ == '__main__':
    unittest.main()
