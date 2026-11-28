"""Offline acceptance tests for the deterministic 2D world backend.

Every test uses a temporary SQLite database and a fake clock.  No test reads
the production data directory, sends QQ messages or calls a paid model.
"""
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
import json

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

    # -- assertion 1 ------------------------------------------------------
    def test_initial_state_uses_defaults_and_never_calls_a_model(self):
        with patch('httpx.Client', side_effect=AssertionError('state must not call a model')):
            state = self._state()
        self.assertEqual(state['contract_version'], '1.0')
        self.assertEqual(state['beijing_time'], '14:00')
        self.assertEqual(state['lighting_phase'], 'afternoon')
        character = state['character']
        self.assertEqual(character['zone_id'], 'room_home_01')
        self.assertEqual(character['persona_id'], 'custom')
        stats = state['stats']
        self.assertEqual(stats['satiety'], 80.0)
        self.assertEqual(stats['hydration'], 80.0)
        self.assertEqual(stats['comfort'], 90.0)
        self.assertEqual(stats['bond_level'], 1)
        self.assertEqual(stats['bond_exp'], 0)
        self.assertEqual(stats['bond_next_exp'], 50)
        self.assertEqual(set(state['zone']['anchors']),
                         {'bookshelf', 'window_nook', 'wall_poster_slot', 'tea_bar',
                          'kitchen_oven', 'stairs_up', 'computer_desk', 'art_easel',
                          'center_rug', 'door_mat', 'gramophone', 'cozy_sofa',
                          'gacha_machine', 'seasonal_comfort_1f'})
        self.assertEqual(state['zone']['width_tiles'], 16)
        self.assertEqual(state['zone']['height_tiles'], 12)
        self.assertEqual(len(state['items_catalog']), 12)
        self.assertEqual(set(state['zones']),
                         {'room_home_01', 'room_2f_01', 'rooftop_01',
                          'basement_01', 'courtyard_01', 'backyard_01'})
        self.assertIn('features', state)
        self.assertIn('strawberry', state['features'])
        self.assertTrue(state['zone']['portals'][0]['unlocked'])

    # -- assertion 2 ------------------------------------------------------
    def test_four_hours_of_daytime_decay_matches_formula(self):
        self._state(self._beijing(14, 0))
        state = self._state(self._beijing(18, 0))
        self.assertAlmostEqual(state['stats']['satiety'], 62.0, places=1)
        self.assertAlmostEqual(state['stats']['hydration'], 56.0, places=1)

    def test_long_absence_never_drops_below_floor(self):
        start = self._beijing(2, 30)
        self._state(start)
        state = self._state(start + 100 * 3600)
        self.assertGreaterEqual(state['stats']['satiety'], 15.0)
        self.assertGreaterEqual(state['stats']['hydration'], 15.0)
        self.assertAlmostEqual(state['stats']['satiety'], 15.0, places=1)
        self.assertAlmostEqual(state['stats']['hydration'], 15.0, places=1)

    # -- assertion 3 ------------------------------------------------------
    def test_lighting_phase_and_slice_mapping(self):
        cases = (
            (self._beijing(8, 30), '翻两页书', '窝在窗边看一小段故事',
             'morning', 'bookshelf', 'browsing_books'),
            (self._beijing(14, 0), '收藏整理时间', '整理自己存下的小图片，挑几张颜色喜欢的',
             'afternoon', 'art_easel', 'drawing_meme'),
            (self._beijing(18, 30), '晚风与小点心', '泡好热红茶，给自己留点点心时间',
             'evening', 'yard_tea_table', 'gazebo_tea'),
        )
        for now, title, activity, phase, anchor, pose in cases:
            with self.subTest(phase=phase):
                state = self._scenario(now, title, activity)
                self.assertEqual(state['lighting_phase'], phase)
                self.assertEqual(state['character']['anchor_id'], anchor)
                self.assertEqual(state['character']['pose'], pose)

    def test_late_night_always_maps_to_sleeping(self):
        state = self._scenario(self._beijing(2, 30), '夜间小活动', '在房间随便待着')
        self.assertEqual(state['lighting_phase'], 'late_night')
        self.assertEqual(state['character']['zone_id'], 'room_2f_01')
        self.assertEqual(state['character']['anchor_id'], 'bed')
        self.assertEqual(state['character']['pose'], 'sleeping')
        self.assertEqual(state['character']['expression'], '安睡')

    def test_moon_phase_matches_primary_dates_and_waxing_direction(self):
        # USNO primary phases, November–December 2026, in UTC.
        # https://aa.usno.navy.mil/calculated/moon/phases?date=2026-11-01&nump=8&format=p
        dates = (
            ('2026-11-09T07:02', '新月', 0, 0),
            ('2026-11-17T11:48', '上弦月', .25, .5),
            ('2026-11-24T14:53', '满月', .5, 1),
            ('2026-12-01T06:08', '下弦月', .75, .5),
        )
        for instant, label, fraction, illumination in dates:
            with self.subTest(instant=instant):
                now = datetime.fromisoformat(instant + '+00:00').timestamp()
                moon = self._state(now=now)['moon']
                self.assertEqual(moon['label'], label)
                self.assertLess(abs((moon['cycle_fraction'] - fraction + .5) % 1 - .5), .005)
                self.assertAlmostEqual(moon['illumination'], illumination, delta=.02)
        wax = self._state(now=self._beijing(23, day=20))['moon']
        wane = self._state(now=self._beijing(23, day=28))['moon']
        self.assertLess(wax['cycle_fraction'], .5)
        self.assertGreater(wane['cycle_fraction'], .5)
        self.assertGreater(wax['illumination'], .5)
        self.assertGreater(wane['illumination'], .5)

    def test_heartflow_and_workshop_priority(self):
        import json
        import sqlite3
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
        self.assertEqual(state['character']['anchor_id'], 'computer_desk')
        self.assertEqual(state['character']['pose'], 'typing_chat')
        self.assertEqual(state['character']['bubble_source'], 'heartflow_focus')
        self.assertEqual(state['character']['thought_bubble'], '正在看群里的新消息')
        day, slot, _ = world_module.day_slot(self.now)
        with self.store.connect() as db:
            db.execute('UPDATE life_daily_slices SET dynamic_note=?,updated_at=? WHERE '
                       'bot_account=? AND persona_id=? AND day_key=? AND slot_index=?',
                       ('刚自己动手整了一张新梗图', self.now, 'bot1', 'custom', day, slot))
        state = self.world.state('bot1', 'custom', group='g1', now=self.now)
        self.assertEqual(state['character']['anchor_id'], 'art_easel')
        self.assertEqual(state['character']['pose'], 'drawing_meme')
        self.assertEqual(state['character']['bubble_source'], 'workshop')

    # -- assertion 4 ------------------------------------------------------
    def test_feed_updates_stats_pose_and_daily_slice(self):
        result = self.world.feed('bot1', 'custom', 'strawberry_cake', now=self.now)
        self.assertTrue(result['accepted'])
        state = result['state']
        self.assertEqual(state['stats']['satiety'], 100.0)
        self.assertEqual(state['stats']['hydration'], 75.0)
        self.assertEqual(state['stats']['bond_exp'], 8)
        self.assertEqual(state['stats']['bond_level'], 1)
        self.assertEqual(state['character']['anchor_id'], 'tea_bar')
        self.assertEqual(state['character']['pose'], 'eating_snack')
        self.assertGreater(state['character']['override_remaining_sec'], 0)
        self.assertEqual(state['recent_logs'][0]['action_type'], 'feed')
        self.assertIn('草莓奶油小蛋糕', state['recent_logs'][0]['summary'])
        day, slot, _ = world_module.day_slot(self.now)
        with self.store.connect() as db:
            row = db.execute('SELECT dynamic_note FROM life_daily_slices WHERE '
                             'bot_account=? AND persona_id=? AND day_key=? AND slot_index=?',
                             ('bot1', 'custom', day, slot)).fetchone()
        self.assertTrue(row)
        self.assertIn('茶点', row[0])

    # -- assertion 5 ------------------------------------------------------
    def test_full_satiety_rejects_snacks_without_error(self):
        self._state()
        with self.store.connect() as db:
            db.execute("UPDATE world_pet_state SET satiety=99.0,updated_at=? "
                       "WHERE bot_account='bot1' AND persona_id='custom'", (self.now,))
        result = self.world.feed('bot1', 'custom', 'strawberry_cake', now=self.now)
        self.assertFalse(result['accepted'])
        self.assertIn('圆滚滚', result['line'])
        self.assertEqual(result['state']['stats']['bond_exp'], 0)
        self.assertNotEqual(result['state']['character']['pose'], 'eating_snack')

    # -- assertion 6 ------------------------------------------------------
    def test_interact_cooldown_does_not_repeat_bond(self):
        first = self.world.interact('bot1', 'custom', 'hand', now=self.now)
        second = self.world.interact('bot1', 'custom', 'hand', now=self.now)
        self.assertFalse(first['interaction']['cooldown'])
        self.assertEqual(first['interaction']['bond_gained'], 3)
        self.assertTrue(second['interaction']['cooldown'])
        self.assertEqual(second['interaction']['bond_gained'], 0)
        self.assertEqual(second['state']['stats']['bond_exp'], 3)

    def test_loopback_guard_and_write_headers(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from chatlocal.world_routes import install_world_routes
        app = FastAPI()
        install_world_routes(app, store=self.store, clock=lambda: self.now)
        local = TestClient(app, base_url='http://127.0.0.1',
                           client=('127.0.0.1', 50000))
        state = None
        with patch.object(app.state.tulpa_world_autonomy, 'maybe_start_background',
                          return_value=False):
            state = local.get('/api/admin/world/state')
        self.assertEqual(state.status_code, 200)
        self.assertEqual(state.headers.get('cache-control'), 'no-store')
        self.assertEqual(local.post('/api/admin/world/feed',
                                    json={'item_id': 'star_candy'}).status_code, 403)
        accepted = local.post('/api/admin/world/feed', json={'item_id': 'star_candy'},
                              headers={'x-tulpa-ui': '1'})
        self.assertEqual(accepted.status_code, 200)
        self.assertTrue(accepted.json()['accepted'])
        touched = local.post('/api/admin/world/interact', json={'part': 'head'},
                             headers={'x-chatweave-ui': '1'})
        self.assertEqual(touched.status_code, 200)
        self.assertEqual(touched.json()['interaction']['bond_gained'], 3)
        paid_without_id = local.post('/api/admin/world/interact',
                                     json={'part': 'head', 'local_only': False},
                                     headers={'x-tulpa-ui': '1'})
        self.assertEqual(paid_without_id.status_code, 400)
        self.assertEqual(paid_without_id.json()['error_code'], 'invalid_request')
        remote = TestClient(app, base_url='http://127.0.0.1',
                            client=('10.1.2.3', 50000))
        self.assertEqual(remote.get('/api/admin/world/state').status_code, 403)

    def test_portal_loop_and_invalid_item_codes(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from chatlocal.world_routes import install_world_routes
        app = FastAPI()
        install_world_routes(app, store=self.store, clock=lambda: self.now)
        client = TestClient(app, base_url='http://127.0.0.1',
                            client=('127.0.0.1', 50000))
        headers = {'x-tulpa-ui': '1'}
        path = [('portal_to_2f', 'room_2f_01'),
                ('portal_to_rooftop', 'rooftop_01'),
                ('portal_to_2f', 'room_2f_01'),
                ('portal_to_1f', 'room_home_01'),
                ('portal_to_courtyard', 'courtyard_01'),
                ('portal_to_room01', 'room_home_01')]
        for portal_id, zone_id in path:
            moved = client.post('/api/admin/world/portal',
                                json={'portal_id': portal_id}, headers=headers)
            self.assertEqual(moved.status_code, 200, moved.text)
            self.assertTrue(moved.json()['moved'])
            self.assertEqual(moved.json()['state']['character']['zone_id'], zone_id)
        missing = client.post('/api/admin/world/portal',
                              json={'portal_id': 'portal_to_moon'}, headers=headers)
        self.assertEqual(missing.status_code, 400)
        self.assertEqual(missing.json()['error_code'], 'invalid_portal')
        bad = client.post('/api/admin/world/feed', json={'item_id': 'not_a_snack'},
                          headers=headers)
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.json()['error_code'], 'invalid_item')
        wrong_zone = client.post('/api/admin/world/activity',
                                 json={'zone_id': 'rooftop_01', 'anchor_id': 'skylight',
                                       'pose': 'stargazing', 'duration_sec': 60},
                                 headers=headers)
        self.assertEqual(wrong_zone.status_code, 400)
        self.assertEqual(wrong_zone.json()['error_code'], 'invalid_anchor')
        activity = client.post('/api/admin/world/activity',
                               json={'zone_id': 'room_2f_01', 'anchor_id': 'skylight',
                                     'pose': 'stargazing', 'duration_sec': 60,
                                     'group_id': ''},
                               headers=headers)
        self.assertEqual(activity.status_code, 200)
        self.assertEqual(activity.json()['state']['character']['zone_id'], 'room_2f_01')
        self.assertEqual(activity.json()['state']['character']['anchor_id'], 'skylight')
        self.assertEqual(activity.json()['state']['character']['pose'], 'stargazing')


    def _set_weather(self, condition, label='晴朗', at=None):
        at = self.now if at is None else at
        with self.store.connect() as db:
            db.execute("UPDATE world_weather_cache SET condition=?,condition_label=?,"
                       "fetched_at=?,last_attempt_at=?,is_day=1 WHERE id=1",
                       (condition, label, at, at))

    # -- V4 facilities ----------------------------------------------------
    def test_facility_cat_pet_cooldown_and_affection(self):
        first = self.world.facility('bot1', 'custom', 'pet_cat', now=self.now)
        self.assertTrue(first['accepted'])
        self.assertEqual(first['bond_gained'], 3)
        self.assertEqual(first['sfx'], 'meow')
        character = first['state']['character']
        self.assertEqual(character['zone_id'], 'courtyard_01')
        self.assertEqual(character['anchor_id'], 'cat_lawn')
        self.assertEqual(character['pose'], 'petting_cat')
        self.assertEqual(first['state']['features']['cat']['mood'], 'happy')
        self.assertEqual(first['state']['features']['cat']['affection'], 1)
        second = self.world.facility('bot1', 'custom', 'pet_cat', now=self.now)
        self.assertFalse(second['accepted'])
        self.assertEqual(second['bond_gained'], 0)
        self.assertEqual(second['state']['features']['cat']['affection'], 1)
        self.now += 4
        third = self.world.facility('bot1', 'custom', 'pet_cat', now=self.now)
        self.assertTrue(third['accepted'])
        self.assertEqual(third['state']['features']['cat']['affection'], 2)

    def test_strawberry_rain_growth_and_harvest_stock(self):
        self._set_weather('rainy', '小到中雨')
        state = self._state()
        self.assertGreaterEqual(state['features']['strawberry']['stage'], 1)
        self.now += 700
        self._set_weather('rainy', '小到中雨')
        state = self._state()
        self.assertEqual(state['features']['strawberry']['stage'], 2)
        self._set_weather('sunny', '晴朗')
        harvested = self.world.facility('bot1', 'custom', 'harvest_strawberries',
                                        now=self.now)
        self.assertTrue(harvested['accepted'])
        self.assertEqual(harvested['state']['features']['strawberry']['stock'], 1)
        self.assertEqual(harvested['state']['features']['strawberry']['stage'], 0)
        self.assertEqual(harvested['state']['features']['strawberry']['harvested_total'], 1)
        again = self.world.facility('bot1', 'custom', 'harvest_strawberries',
                                    now=self.now)
        self.assertFalse(again['accepted'])
        self.assertEqual(again['state']['features']['strawberry']['stock'], 1)

    def test_quilt_weather_gate_and_auto_collect(self):
        self._set_weather('snowy', '降雪')
        blocked = self.world.facility('bot1', 'custom', 'sun_quilt', now=self.now)
        self.assertFalse(blocked['accepted'])
        self.assertIn('等天晴', blocked['line'])
        self._set_weather('sunny', '晴朗')
        started = self.world.facility('bot1', 'custom', 'sun_quilt', now=self.now)
        self.assertTrue(started['accepted'])
        self.assertTrue(started['state']['features']['quilt']['sunning'])
        self.assertEqual(started['state']['character']['zone_id'], 'rooftop_01')
        early = self.world.facility('bot1', 'custom', 'collect_quilt', now=self.now)
        self.assertFalse(early['accepted'])
        self.now += 70
        self._set_weather('sunny', '晴朗')
        collected = self.world.facility('bot1', 'custom', 'collect_quilt', now=self.now)
        self.assertTrue(collected['accepted'])
        self.assertEqual(collected['bond_gained'], 4)
        self.assertTrue(collected['state']['features']['quilt']['fresh'])
        self.assertEqual(collected['state']['stats']['comfort'], 98.0)
        again = self.world.facility('bot1', 'custom', 'sun_quilt', now=self.now)
        self.assertTrue(again['accepted'])
        self.now += 10
        self._set_weather('rainy', '小到中雨')
        state = self._state()
        self.assertFalse(state['features']['quilt']['sunning'])
        self.assertIn('天色变了', state['recent_logs'][0]['summary'])
        self.now = self._beijing(22, 0, day=21)
        self._set_weather('sunny', '晴朗')
        night = self.world.facility('bot1', 'custom', 'sun_quilt', now=self.now)
        self.assertFalse(night['accepted'])
        self.assertIn('黑', night['line'])

    def test_yard_tea_table_follows_weather_and_lighting(self):
        state = self._state()
        self.assertTrue(state['features']['yard_tea_table_out'])
        tea = self.world.facility('bot1', 'custom', 'yard_tea', now=self.now)
        self.assertTrue(tea['accepted'])
        self.assertEqual(tea['state']['character']['anchor_id'], 'yard_tea_table')
        self.assertEqual(tea['state']['character']['pose'], 'gazebo_tea')
        self.now += 40
        self._set_weather('rainy', '小到中雨')
        state = self._state()
        self.assertFalse(state['features']['yard_tea_table_out'])
        rainy = self.world.facility('bot1', 'custom', 'yard_tea', now=self.now)
        self.assertTrue(rainy['accepted'])
        self.assertIn('凉亭', rainy['line'])
        self.assertEqual(rainy['state']['character']['anchor_id'], 'gazebo')
        self.assertEqual(rainy['state']['character']['pose'], 'gazebo_tea')

    def test_oven_fallback_strawberry_bonus_and_book_pages(self):
        started = self.world.facility('bot1', 'custom', 'bake_start',
                                      item='strawberry_pie', now=self.now)
        self.assertTrue(started['accepted'])
        self.assertFalse(started['state']['features']['oven']['extra'])
        early = self.world.facility('bot1', 'custom', 'bake_collect', now=self.now)
        self.assertFalse(early['accepted'])
        self.assertIn('还要再等', early['line'])
        self.now += 46
        collected = self.world.facility('bot1', 'custom', 'bake_collect', now=self.now)
        self.assertTrue(collected['accepted'])
        self.assertEqual(collected['bond_gained'], 14)
        self.assertEqual(collected['state']['stats']['satiety'], 100.0)
        self.assertEqual(collected['state']['features']['oven']['item'], '')
        with self.store.connect() as db:
            db.execute("UPDATE world_home_features SET strawberries_stock=1 "
                       "WHERE bot_account='bot1' AND persona_id='custom'")
        bonus = self.world.facility('bot1', 'custom', 'bake_start',
                                    item='strawberry_pie', now=self.now)
        self.assertTrue(bonus['accepted'])
        self.assertTrue(bonus['state']['features']['oven']['extra'])
        self.assertEqual(bonus['state']['features']['strawberry']['stock'], 0)
        self.now += 46
        doubled = self.world.facility('bot1', 'custom', 'bake_collect', now=self.now)
        self.assertTrue(doubled['accepted'])
        self.assertEqual(doubled['bond_gained'], 24)

        picked = self.world.facility('bot1', 'custom', 'pick_book',
                                     item='星糖烘焙手记', now=self.now)
        self.assertTrue(picked['accepted'])
        self.assertEqual(picked['state']['features']['book']['title'], '星糖烘焙手记')
        self.assertEqual(picked['state']['features']['book']['page'], 0)
        self.now += 180
        state = self._state()
        self.assertEqual(state['features']['book']['page'], 3)
        self.now = self._beijing(3, 0, day=21)
        state = self._state()
        self.assertEqual(state['features']['book']['page'], 3)
        self.assertEqual(state['features']['book']['title'], '星糖烘焙手记')

    def test_facility_route_and_state_manifest(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from chatlocal.world_routes import install_world_routes
        app = FastAPI()
        install_world_routes(app, store=self.store, clock=lambda: self.now)
        client = TestClient(app, base_url='http://127.0.0.1',
                            client=('127.0.0.1', 50000))
        with patch.object(app.state.tulpa_world_autonomy, 'maybe_start_background',
                          return_value=False):
            state = client.get('/api/admin/world/state')
        self.assertEqual(state.status_code, 200)
        payload = state.json()
        self.assertEqual(set(payload['sfx_manifest']),
                         {'pat', 'eat', 'note', 'chime', 'door', 'windchime',
                          'meow', 'oven', 'water', 'stairs', 'music', 'gacha',
                          'switch'})
        self.assertEqual(set(payload['zones']),
                         {'room_home_01', 'room_2f_01', 'rooftop_01',
                          'basement_01', 'courtyard_01', 'backyard_01'})
        self.assertIn('yard_tea_table_out', payload['features'])
        denied = client.post('/api/admin/world/facility', json={'action': 'pet_cat'})
        self.assertEqual(denied.status_code, 403)
        bad = client.post('/api/admin/world/facility', json={'action': 'dance'},
                          headers={'x-tulpa-ui': '1'})
        self.assertEqual(bad.status_code, 400)
        accepted = client.post('/api/admin/world/facility',
                               json={'action': 'ring_windchime'},
                               headers={'x-tulpa-ui': '1'})
        self.assertEqual(accepted.status_code, 200)
        result = accepted.json()
        self.assertEqual(set(result), {'ok', 'accepted', 'action', 'line',
                                       'bond_gained', 'sfx', 'state'})
        self.assertTrue(result['accepted'])
        self.assertEqual(result['sfx'], 'windchime')
        self.assertEqual(result['state']['character']['anchor_id'], 'wind_chime')


    def test_portal_preserves_target_zone_under_active_daily_slice(self):
        self._scenario(self.now, '写笔记时间', '在电脑桌前把今天的灵感写进笔记')
        moved = self.world.portal('bot1', 'custom', 'portal_to_2f', now=self.now)
        self.assertTrue(moved['moved'])
        self.assertEqual(moved['state']['character']['zone_id'], 'room_2f_01')
        follow = self.world.state('bot1', 'custom', now=self.now)
        self.assertEqual(follow['character']['zone_id'], 'room_2f_01')
        chain = (('portal_to_rooftop', 'rooftop_01'),
                 ('portal_to_2f', 'room_2f_01'),
                 ('portal_to_1f', 'room_home_01'),
                 ('portal_to_courtyard', 'courtyard_01'),
                 ('portal_to_room01', 'room_home_01'))
        for portal_id, zone_id in chain:
            with self.subTest(portal_id=portal_id):
                step = self.world.portal('bot1', 'custom', portal_id, now=self.now)
                self.assertTrue(step['moved'])
                self.assertEqual(step['state']['character']['zone_id'], zone_id)
                self.assertEqual(
                    self.world.state('bot1', 'custom', now=self.now)['character']['zone_id'],
                    zone_id)

    def test_portal_accepts_from_zone_when_character_in_other_room(self):
        self.world.portal('bot1', 'custom', 'portal_to_2f', now=self.now)
        self.assertEqual(self.world.state('bot1', 'custom', now=self.now)['character']['zone_id'],
                         'room_2f_01')
        moved = self.world.portal('bot1', 'custom', 'portal_to_courtyard',
                                  from_zone='room_home_01', now=self.now)
        self.assertTrue(moved['moved'])
        self.assertEqual(moved['state']['character']['zone_id'], 'courtyard_01')
        rooftop = self.world.portal('bot1', 'custom', 'portal_to_2f',
                                    from_zone='rooftop_01', now=self.now)
        self.assertTrue(rooftop['moved'])
        self.assertEqual(rooftop['state']['character']['zone_id'], 'room_2f_01')
        with self.assertRaises(world_module.WorldError):
            self.world.portal('bot1', 'custom', 'portal_to_2f',
                              from_zone='moon_base', now=self.now)
        with self.assertRaises(world_module.WorldError):
            self.world.portal('bot1', 'custom', 'portal_to_moon', now=self.now)

        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from chatlocal.world_routes import install_world_routes
        app = FastAPI()
        install_world_routes(app, store=self.store, clock=lambda: self.now)
        client = TestClient(app, base_url='http://127.0.0.1',
                            client=('127.0.0.1', 50000))
        routed = client.post('/api/admin/world/portal',
                             json={'portal_id': 'portal_to_courtyard',
                                   'from_zone': 'room_home_01'},
                             headers={'x-tulpa-ui': '1'})
        self.assertEqual(routed.status_code, 200)
        self.assertTrue(routed.json()['moved'])
        self.assertEqual(routed.json()['state']['character']['zone_id'], 'courtyard_01')

    def test_guided_portal_validates_source_and_keeps_exact_landing(self):
        world = self.world
        with self.assertRaises(world_module.WorldError) as error:
            world.portal('bot1', 'custom', 'portal_to_2f', from_zone='room_home_01',
                         arrival={'zone_id': 'room_home_01', 'tile': [14, 6]}, now=self.now)
        self.assertEqual(error.exception.code, 'arrival_mismatch')
        for source, portal_id, origin, target, landing in (
            ('room_home_01', 'portal_to_2f', [13, 6], 'room_2f_01', [12, 6]),
            ('room_2f_01', 'portal_to_rooftop', [3, 9], 'rooftop_01', [11, 8]),
            ('rooftop_01', 'portal_to_2f', [12, 8], 'room_2f_01', [4, 9]),
        ):
            with self.subTest(source=source):
                outcome = world.portal('bot1', 'custom', portal_id, from_zone=source,
                                       arrival={'zone_id': source, 'tile': origin}, now=self.now)
                self.assertTrue(outcome['moved'])
                self.assertEqual(outcome['state']['character']['zone_id'], target)
                self.assertEqual(outcome['state']['character']['tile'], landing)
                self.assertEqual(self._state()['character']['tile'], landing)

    def test_guided_facility_checks_live_target_before_any_action(self):
        self._set_weather('sunny', '晴朗')
        sunny = self._state()['facility_targets']['yard_tea']
        self.assertEqual(sunny['anchor_id'], 'yard_tea_table')
        self._set_weather('rainy', '小到中雨')
        with self.assertRaises(world_module.WorldError) as error:
            self.world.facility('bot1', 'custom', 'yard_tea', now=self.now,
                                arrival={'zone_id': sunny['zone_id'], 'tile': sunny['tile']})
        self.assertEqual(error.exception.code, 'arrival_mismatch')
        rainy = self._state()['facility_targets']['yard_tea']
        self.assertEqual(rainy['anchor_id'], 'gazebo')
        result = self.world.facility('bot1', 'custom', 'yard_tea', now=self.now,
                                     arrival={'zone_id': rainy['zone_id'], 'tile': rainy['tile']})
        self.assertTrue(result['accepted'])
        self.assertEqual(result['state']['character']['tile'], rainy['tile'])

    def test_yard_tea_rainy_moves_to_gazebo_accepted_and_book_advances(self):
        self._set_weather('rainy', '小到中雨')
        tea = self.world.facility('bot1', 'custom', 'yard_tea', now=self.now)
        self.assertTrue(tea['accepted'])
        self.assertEqual(tea['state']['character']['anchor_id'], 'gazebo')
        self.assertEqual(tea['state']['character']['pose'], 'gazebo_tea')

        picked = self.world.facility('bot1', 'custom', 'pick_book',
                                     item='星糖烘焙手记', now=self.now)
        self.assertTrue(picked['accepted'])
        self.assertEqual(picked['state']['features']['book']['page'], 0)
        same = self.world.facility('bot1', 'custom', 'pick_book',
                                   item='星糖烘焙手记', now=self.now)
        self.assertEqual(same['state']['features']['book']['page'], 15)
        continued = self.world.facility('bot1', 'custom', 'pick_book', now=self.now)
        self.assertEqual(continued['state']['features']['book']['page'], 30)
        with self.store.connect() as db:
            db.execute("UPDATE world_home_features SET book_page=15,book_total_pages=30 "
                       "WHERE bot_account='bot1' AND persona_id='custom'")
        nxt = self.world.facility('bot1', 'custom', 'pick_book', item='next',
                                  now=self.now)
        self.assertEqual(nxt['state']['features']['book']['title'], '小猫观察日记')
        self.assertEqual(nxt['state']['features']['book']['page'], 0)
        with self.store.connect() as db:
            db.execute("UPDATE world_home_features SET book_title='小猫观察日记',"
                       "book_page=15,book_total_pages=30 "
                       "WHERE bot_account='bot1' AND persona_id='custom'")
        looped = self.world.facility('bot1', 'custom', 'pick_book',
                                     item='小猫观察日记', now=self.now)
        self.assertEqual(looped['state']['features']['book']['page'], 0)
        self._set_weather('sunny', '晴朗')
        self.assertIn('sitting_rest', world_module.POSES)
        ringed = self.world.facility('bot1', 'custom', 'ring_windchime', now=self.now)
        self.assertEqual(ringed['state']['character']['pose'], 'ringing_chime')
        shaken = self.world.facility('bot1', 'custom', 'shake_osmanthus', now=self.now)
        self.assertEqual(shaken['state']['character']['pose'], 'shaking_tree')


    def test_v6_season_auto_resolution_by_month(self):
        for month, expected in ((3, 'spring'), (6, 'summer'),
                                (9, 'autumn'), (12, 'winter')):
            now = datetime(2026, month, 15, 12,
                           tzinfo=world_module.TZ_SHANGHAI).timestamp()
            self.assertEqual(world_module.resolve_season('auto', now),
                             (expected, expected))
        winter = datetime(2026, 12, 15, 12,
                          tzinfo=world_module.TZ_SHANGHAI).timestamp()
        self.assertEqual(world_module.resolve_season('spring', winter),
                         ('spring', 'winter'))
        self.assertEqual(world_module.resolve_season('bogus', winter),
                         ('winter', 'winter'))

    def test_v6_season_route_switch_reset_and_invalid(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from chatlocal.world_routes import install_world_routes
        app = FastAPI()
        install_world_routes(app, store=self.store, clock=lambda: self.now)
        client = TestClient(app, base_url='http://127.0.0.1',
                            client=('127.0.0.1', 50000))
        headers = {'x-tulpa-ui': '1'}
        state = client.get('/api/admin/world/state').json()
        self.assertEqual(state['season']['mode'], 'auto')
        self.assertEqual(state['season']['season'], 'autumn')
        self.assertIn('lamp_2f_on', state['features'])
        self.assertIn('gacha', state['features'])
        switched = client.post('/api/admin/world/season', json={'mode': 'spring'},
                               headers=headers)
        self.assertEqual(switched.status_code, 200)
        payload = switched.json()
        self.assertEqual(payload['season']['mode'], 'spring')
        self.assertEqual(payload['season']['season'], 'spring')
        self.assertEqual(payload['season']['season_label'], '春季')
        self.assertEqual(payload['season']['auto_season'], 'autumn')
        self.assertEqual(payload['season']['theme_hint'], '桃花青团')
        self.assertIn('autonomy', payload)
        self.assertIn('weather', payload)
        self.assertIn('sfx_manifest', payload)
        reset = client.post('/api/admin/world/season', json={'mode': 'auto'},
                            headers=headers)
        self.assertEqual(reset.status_code, 200)
        self.assertEqual(reset.json()['season']['mode'], 'auto')
        self.assertEqual(reset.json()['season']['season'], 'autumn')
        invalid = client.post('/api/admin/world/season', json={'mode': 'monsoon'},
                              headers=headers)
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(invalid.json()['error_code'], 'invalid_season')
        extra = client.post('/api/admin/world/season',
                            json={'mode': 'spring', 'auto': True}, headers=headers)
        self.assertEqual(extra.status_code, 400)
        denied = client.post('/api/admin/world/season', json={'mode': 'spring'})
        self.assertEqual(denied.status_code, 403)

    def test_v6_seasonal_switches_and_gacha_persistence(self):
        self.world.set_season('bot1', 'custom', 'summer', now=self.now)
        fan = self.world.facility('bot1', 'custom', 'toggle_seasonal_1f', now=self.now)
        self.assertTrue(fan['accepted'])
        self.assertTrue(fan['state']['features']['fan_1f_on'])
        self.assertEqual(fan['state']['character']['anchor_id'], 'seasonal_comfort_1f')
        off = self.world.facility('bot1', 'custom', 'toggle_seasonal_1f', now=self.now)
        self.assertFalse(off['state']['features']['fan_1f_on'])
        lamp = self.world.facility('bot1', 'custom', 'toggle_lamp_2f', now=self.now)
        self.assertFalse(lamp['state']['features']['lamp_2f_on'])
        self.assertEqual(lamp['state']['character']['zone_id'], 'room_2f_01')
        self.assertEqual(lamp['state']['character']['anchor_id'], 'bedside_lamp')
        lamp_on = self.world.facility('bot1', 'custom', 'toggle_lamp_2f', now=self.now)
        self.assertTrue(lamp_on['state']['features']['lamp_2f_on'])

        first = self.world.facility('bot1', 'custom', 'spin_gacha', now=self.now)
        self.assertTrue(first['accepted'])
        self.assertEqual(first['bond_gained'], 5)
        self.assertEqual(first['sfx'], 'gacha')
        self.assertEqual(first['state']['features']['gacha']['free_remaining'], 1)
        second = self.world.facility('bot1', 'custom', 'spin_gacha', now=self.now)
        self.assertTrue(second['accepted'])
        self.assertEqual(second['state']['features']['gacha']['free_remaining'], 0)
        self.assertGreaterEqual(
            second['state']['features']['gacha']['collected_count'], 1)
        self.assertTrue(second['state']['features']['gacha']['recent_prizes'])
        third = self.world.facility('bot1', 'custom', 'spin_gacha', now=self.now)
        self.assertFalse(third['accepted'])
        self.assertEqual(third['line'], '今天的硬币用完啦，明天再来扭~')
        with self.store.connect() as db:
            db.execute("UPDATE world_home_features SET gacha_day_key='2000-01-01',"
                       "gacha_count_today=2 WHERE bot_account='bot1' "
                       "AND persona_id='custom'")
        reset = self.world.facility('bot1', 'custom', 'spin_gacha', now=self.now)
        self.assertTrue(reset['accepted'])
        self.assertEqual(reset['state']['features']['gacha']['free_remaining'], 1)

        self.world.set_season('bot1', 'custom', 'winter', now=self.now)
        brazier_off = self.world.facility('bot1', 'custom', 'toggle_seasonal_1f',
                                          now=self.now)
        self.assertTrue(brazier_off['accepted'])
        self.assertFalse(brazier_off['state']['features']['brazier_1f_on'])
        brazier_on = self.world.facility('bot1', 'custom', 'toggle_seasonal_1f',
                                         now=self.now)
        self.assertTrue(brazier_on['state']['features']['brazier_1f_on'])
        self.assertEqual(brazier_on['state']['character']['pose'], 'warming_hands')

    def test_v6_new_facility_actions_and_arrival(self):
        self.world.set_season('bot1', 'custom', 'spring', now=self.now)
        music = self.world.facility(
            'bot1', 'custom', 'play_music', now=self.now,
            arrival={'zone_id': 'room_home_01', 'tile': [2, 4]})
        self.assertTrue(music['accepted'])
        self.assertEqual(music['state']['character']['anchor_id'], 'gramophone')
        self.assertEqual(music['state']['character']['pose'], 'listening_music')
        self.assertEqual(music['sfx'], 'music')
        with self.assertRaises(world_module.WorldError):
            self.world.facility('bot1', 'custom', 'play_music', now=self.now,
                                arrival={'zone_id': 'room_home_01', 'tile': [9, 9]})
        mirror = self.world.facility('bot1', 'custom', 'check_mirror', now=self.now)
        self.assertTrue(mirror['accepted'])
        self.assertEqual(mirror['state']['character']['anchor_id'], 'vanity_mirror')
        self.assertEqual(mirror['state']['character']['pose'], 'primp_mirror')
        self.assertEqual(mirror['bond_gained'], 2)
        swing = self.world.facility('bot1', 'custom', 'ride_swing', now=self.now)
        self.assertEqual(swing['state']['character']['anchor_id'], 'garden_swing')
        self.assertEqual(swing['state']['character']['pose'], 'swinging')
        self.assertEqual(swing['sfx'], 'windchime')
        lotus = self.world.facility('bot1', 'custom', 'watch_lotus_jar', now=self.now)
        self.assertEqual(lotus['state']['character']['anchor_id'], 'lotus_jar')
        self.assertEqual(lotus['sfx'], 'water')
        cat = self.world.facility('bot1', 'custom', 'play_cat_tree', now=self.now)
        self.assertTrue(cat['accepted'])
        self.assertEqual(cat['state']['character']['anchor_id'], 'cat_tree')
        self.assertEqual(cat['state']['character']['pose'], 'petting_cat')
        blocked_cat = self.world.facility('bot1', 'custom', 'play_cat_tree',
                                          now=self.now)
        self.assertFalse(blocked_cat['accepted'])
        self.now += 4
        self.assertTrue(self.world.facility(
            'bot1', 'custom', 'play_cat_tree', now=self.now)['accepted'])

        self._set_weather('sunny', '晴朗')
        telescope = self.world.facility('bot1', 'custom', 'use_telescope',
                                        now=self.now)
        self.assertTrue(telescope['accepted'])
        self.assertEqual(telescope['state']['character']['anchor_id'], 'telescope')
        self.assertEqual(telescope['state']['character']['pose'], 'peeking_telescope')
        self._set_weather('rainy', '小到中雨')
        blocked_scope = self.world.facility('bot1', 'custom', 'use_telescope',
                                            now=self.now)
        self.assertFalse(blocked_scope['accepted'])
        self.assertIn('收好', blocked_scope['line'])
        self.now = self._beijing(22, 0)
        self._set_weather('sunny', '晴朗')
        night_scope = self.world.facility('bot1', 'custom', 'use_telescope',
                                          now=self.now)
        self.assertTrue(night_scope['accepted'])
        self.assertIn('星河', night_scope['line'])

        tea = self.world.facility('bot1', 'custom', 'rooftop_tea', now=self.now)
        self.assertEqual(tea['state']['character']['anchor_id'], 'rooftop_tea_stand')
        self.assertEqual(tea['state']['character']['pose'], 'drinking_tea')
        self.assertEqual(tea['sfx'], 'eat')
        vane = self.world.facility('bot1', 'custom', 'check_wind_vane', now=self.now)
        self.assertEqual(vane['state']['character']['anchor_id'], 'wind_vane')
        self.assertEqual(vane['sfx'], 'windchime')
        spring_snowman = self.world.facility('bot1', 'custom', 'pat_snowman',
                                             now=self.now)
        self.assertFalse(spring_snowman['accepted'])
        self.assertEqual(spring_snowman['line'], '雪人只有在冬天才会堆起来哦')
        self.world.set_season('bot1', 'custom', 'winter', now=self.now)
        winter_snowman = self.world.facility('bot1', 'custom', 'pat_snowman',
                                             now=self.now)
        self.assertTrue(winter_snowman['accepted'])
        self.assertEqual(winter_snowman['state']['character']['anchor_id'],
                         'winter_snowman')
        self.assertEqual(winter_snowman['bond_gained'], 3)

    def test_v6_sfx_files_have_riff_headers(self):
        for name in ('music', 'gacha', 'switch'):
            path = ROOT / 'web' / f'world-sfx-{name}.wav'
            self.assertTrue(path.is_file(), name)
            header = path.read_bytes()[:12]
            self.assertEqual(header[:4], b'RIFF')
            self.assertEqual(header[8:12], b'WAVE')
            self.assertGreaterEqual(path.stat().st_size, 10 * 1024)
            self.assertLessEqual(path.stat().st_size, 30 * 1024)


    # -- 6 区庄园：后院 24 格农耕、地下室地窖与自主循环 ------------------------
    def test_v8_six_zones_backyard_and_basement_portals(self):
        self.assertEqual(len(world_module.ZONE_ORDER), 6)
        self.assertEqual(set(world_module.ZONE_ORDER),
                         {'room_home_01', 'room_2f_01', 'rooftop_01',
                          'basement_01', 'courtyard_01', 'backyard_01'})
        self.assertNotIn('town_millbrook_01', world_module.ZONES)
        state = self._state()
        self.assertEqual(set(state['zones']), set(world_module.ZONE_ORDER))
        self.assertNotIn('town', state['features'])
        self.assertIn('backyard', state['features'])
        self.assertIn('basement', state['features'])

        backyard = self.world.portal(
            'bot1', 'custom', 'portal_to_backyard', from_zone='courtyard_01',
            arrival={'zone_id': 'courtyard_01', 'tile': [1, 8]}, now=self.now)
        self.assertTrue(backyard['moved'])
        self.assertEqual(backyard['state']['character']['zone_id'], 'backyard_01')
        self.assertEqual(backyard['state']['character']['tile'], [18, 8])
        back = self.world.portal(
            'bot1', 'custom', 'portal_backyard_to_courtyard', from_zone='backyard_01',
            arrival={'zone_id': 'backyard_01', 'tile': [19, 8]}, now=self.now)
        self.assertTrue(back['moved'])
        self.assertEqual(back['state']['character']['zone_id'], 'courtyard_01')
        self.assertEqual(back['state']['character']['tile'], [2, 8])

        basement = self.world.portal(
            'bot1', 'custom', 'portal_to_basement', from_zone='room_home_01',
            arrival={'zone_id': 'room_home_01', 'tile': [2, 9]}, now=self.now)
        self.assertTrue(basement['moved'])
        self.assertEqual(basement['state']['character']['zone_id'], 'basement_01')
        self.assertEqual(basement['state']['character']['tile'], [3, 2])
        upstairs = self.world.portal(
            'bot1', 'custom', 'portal_basement_to_1f', from_zone='basement_01',
            arrival={'zone_id': 'basement_01', 'tile': [3, 1]}, now=self.now)
        self.assertTrue(upstairs['moved'])
        self.assertEqual(upstairs['state']['character']['zone_id'], 'room_home_01')
        self.assertEqual(upstairs['state']['character']['tile'], [2, 9])

        self._set_weather('rainy', '小到中雨')
        self.world.apply_action('bot1', 'custom', 'orchard_trees', 'shaking_tree',
                                duration_sec=60, zone_id='backyard_01', now=self.now)
        rainy = self._state()
        self.assertEqual(rainy['character']['zone_id'], 'basement_01')
        self.assertEqual(rainy['character']['anchor_id'], 'center_rug')
        self.assertEqual(rainy['character']['bubble_source'], 'weather_shelter')

    def test_v8_backyard_24_plots_fermentation_and_kitchen_crafting(self):
        state = self._state()
        backyard = state['features']['backyard']
        self.assertEqual(len(backyard['plots']), 24)
        self.assertEqual(backyard['unlocked_count'], 6)
        self.assertFalse(backyard['sprinkler_active'])
        self.assertEqual(backyard['plots'][0]['crop_id'], 'strawberry')
        self.assertEqual(backyard['plots'][0]['stage'], 1)
        self.assertEqual(backyard['plots'][2]['crop_id'], 'wheat')
        self.assertEqual(backyard['plots'][2]['stage'], 2)
        basement = state['features']['basement']
        self.assertEqual(basement['inventory']['seed_strawberry'], 4)
        self.assertEqual(basement['rack_levels']['crop_rack_stage'], 3)
        self.assertEqual(len(basement['ferment_slots']), 4)
        self.assertEqual(len(basement['ferment_recipes']), 3)
        self.assertEqual(len(basement['pastry_recipes']), 6)

        honey = self.world.manor_action('bot1', 'custom', 'collect_honey', now=self.now)
        self.assertGreaterEqual(
            honey['state']['features']['basement']['inventory']['raw_honey'], 4)
        orchard = self.world.manor_action('bot1', 'custom', 'shake_orchard', now=self.now)
        self.assertTrue(any(k.startswith('raw_') for k in orchard['state']['features']['basement']['inventory']))
        restock = self.world.manor_action('bot1', 'custom', 'restock_seeds', now=self.now)
        self.assertGreaterEqual(
            restock['state']['features']['basement']['inventory']['seed_blueberry'], 3)
        self.assertGreaterEqual(
            restock['state']['features']['basement']['inventory']['flour_bag'], 3)

        # 免费开垦第 7 块田垄 + 打开洒水器自动浇水
        tilled = self.world.manor_action('bot1', 'custom', 'till', slot_id=7, now=self.now)
        self.assertEqual(tilled['state']['features']['backyard']['unlocked_count'], 7)
        sp_on = self.world.manor_action('bot1', 'custom', 'toggle_sprinkler', now=self.now)
        self.assertTrue(sp_on['state']['features']['backyard']['sprinkler_active'])
        planted = self.world.manor_action('bot1', 'custom', 'plant', slot_id=7,
                                          crop_id='strawberry', now=self.now)
        self.assertEqual(
            planted['state']['features']['basement']['inventory']['seed_strawberry'], 3)
        slot7 = next(item for item in planted['state']['features']['backyard']['plots']
                     if item['slot_id'] == 7)
        self.assertTrue(slot7['watered'])
        self.world.manor_action('bot1', 'custom', 'compost_boost', now=self.now)

        self.now += 360
        grown = self._state()
        plot = next(item for item in grown['features']['backyard']['plots']
                    if item['slot_id'] == 7)
        self.assertEqual(plot['stage'], 3)
        self.assertEqual(plot['stage_label'], '熟透')

        harvested = self.world.manor_action('bot1', 'custom', 'harvest',
                                            slot_id=7, now=self.now)
        inventory = harvested['state']['features']['basement']['inventory']
        self.assertGreaterEqual(inventory['raw_strawberry'], 6)
        self.assertEqual(inventory['seed_strawberry'], 4)

        # alpine_cheese 纯庄园原料发酵 + oak barrel finish
        started = self.world.manor_action('bot1', 'custom', 'ferment_start',
                                          recipe_id='alpine_cheese', now=self.now)
        self.assertTrue(started['line'])
        self.now += 205
        ready = self._state()
        barrel = ready['features']['basement']['ferment_slots'][0]
        self.assertEqual(barrel['status'], 'ready')
        self.assertGreaterEqual(
            ready['features']['basement']['rack_levels']['ferment_rack_stage'], 1)
        collected = self.world.manor_action('bot1', 'custom', 'ferment_collect',
                                            now=self.now)
        inventory = collected['state']['features']['basement']['inventory']
        self.assertGreaterEqual(inventory['alpine_cheese'], 2)

        # craft_pastry 实际消耗原料并增加成品
        wheat_before = inventory.get('raw_wheat', 0)
        before = inventory.get('star_cookie', 0)
        crafted = self.world.manor_action('bot1', 'custom', 'craft_pastry',
                                          recipe_id='star_cookie', count=2,
                                          now=self.now)
        self.assertTrue(crafted['line'])
        self.assertEqual(crafted['sfx'], 'oven')
        inventory = crafted['state']['features']['basement']['inventory']
        self.assertEqual(inventory['star_cookie'], before + 4)
        self.assertEqual(inventory.get('raw_wheat', 0), wheat_before - 2)

        # serve_treat 直接把成品茶点喂给星糖 + upgrade_basement 持久化扩容
        bond_before = crafted['state']['stats']['bond_exp']
        served = self.world.manor_action('bot1', 'custom', 'serve_treat',
                                         recipe_id='star_cookie', now=self.now)
        self.assertEqual(served['state']['features']['basement']['inventory']['star_cookie'], before + 3)
        self.assertGreater(served['state']['stats']['bond_exp'], bond_before)

        upgraded = self.world.manor_action('bot1', 'custom', 'upgrade_basement', now=self.now)
        self.assertEqual(upgraded['state']['features']['basement']['capacity'], 300)
        reloaded = self._state()
        self.assertEqual(reloaded['features']['basement']['capacity'], 300)

    def test_v8_routes_homestead_backyard_and_retired_town_404(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from chatlocal.world_routes import install_world_routes
        app = FastAPI()
        install_world_routes(app, store=self.store, clock=lambda: self.now)
        client = TestClient(app, base_url='http://127.0.0.1',
                            client=('127.0.0.1', 50000))
        headers = {'x-tulpa-ui': '1'}
        with patch.object(app.state.tulpa_world_autonomy, 'maybe_start_background',
                          return_value=False):
            state = client.get('/api/admin/world/state').json()
        self.assertEqual(set(state['zones']), set(world_module.ZONE_ORDER))
        self.assertIn('backyard', state['features'])
        self.assertIn('basement', state['features'])
        self.assertNotIn('town', state['features'])
        denied = client.post('/api/admin/world/manor/backyard',
                             json={'action': 'water_all'})
        self.assertEqual(denied.status_code, 403)
        watered = client.post('/api/admin/world/manor/backyard',
                              json={'action': 'water_all'}, headers=headers)
        self.assertEqual(watered.status_code, 200)
        self.assertEqual(watered.json()['action'], 'water_all')
        toggled = client.post('/api/admin/world/manor/backyard',
                              json={'action': 'toggle_sprinkler'}, headers=headers)
        self.assertEqual(toggled.status_code, 200)
        self.assertTrue(toggled.json()['state']['features']['backyard']['sprinkler_active'])
        bad_manor = client.post('/api/admin/world/manor/backyard',
                                json={'action': 'dance'}, headers=headers)
        self.assertEqual(bad_manor.status_code, 400)
        for retired_path in (
            '/api/admin/world/town/plot',
            '/api/admin/world/town/exchange',
            '/api/admin/world/town/academy',
            '/api/admin/world/town/campaign',
            '/api/admin/world/town/cart',
            '/api/admin/world/town/dungeon',
            '/api/admin/world/town/mayor/coronate',
        ):
            res = client.post(retired_path, json={}, headers=headers)
            self.assertEqual(res.status_code, 404, retired_path)

if __name__ == '__main__':
    unittest.main()
