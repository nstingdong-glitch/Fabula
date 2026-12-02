"""Comprehensive verification suite for Fabula World Upgrade Stages 0–6."""
import json
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(REPO_ROOT / 'shared'))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from chatlocal import config as cfg  # noqa: E402
from chatlocal.controller_capabilities import ControllerCapabilities  # noqa: E402
from chatlocal.store import Store  # noqa: E402
from chatlocal.world import (  # noqa: E402
    CAT_DEFAULT_NAME, DAILY_GIFT_QUOTA, POSE_TO_GODOT_ACTION, TZ_SHANGHAI,
    SimTicker, World, get_world, normalize_zone_id, resolve_world_item,
)
from chatlocal.world_autonomy import WorldAutonomy  # noqa: E402
from chatlocal.world_routes import install_world_routes  # noqa: E402
import validate_manifest  # noqa: E402


class WorldUpgradeV2TestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='fabula-world-v2-')
        self.addCleanup(self.tmp.cleanup)
        self.old_data, self.old_root = cfg.DATA, cfg.ROOT
        cfg.DATA = Path(self.tmp.name)
        cfg.ROOT = Path(self.tmp.name)
        self.addCleanup(self._restore)
        self.store = Store(Path(self.tmp.name) / 'chats.sqlite3')
        self.now = self._beijing(14, 0)
        self.world = get_world(self.store, clock=lambda: self.now)

    def _restore(self):
        cfg.DATA, cfg.ROOT = self.old_data, self.old_root

    @staticmethod
    def _beijing(hour, minute=0, day=20):
        return datetime(2026, 11, day, hour, minute, tzinfo=TZ_SHANGHAI).timestamp()

    # ---- Stage 0 --------------------------------------------------------
    def test_stage0_autonomy_prompt_has_leave_note_and_unified_cat_name(self):
        autonomy = WorldAutonomy(self.store, self.world, clock=lambda: self.now)
        msgs = autonomy._messages('bot1', 'custom', now=self.now)
        system_prompt = msgs[0]['content']
        self.assertIn('leave_note', system_prompt)
        self.assertIn(CAT_DEFAULT_NAME, system_prompt)
        self.assertNotIn('小团子', system_prompt)
        self.assertIn('house_1f', system_prompt)

    def test_stage0_intent_seq_prevents_ping_pong(self):
        st0 = self.world.state('bot1', 'custom', now=self.now)
        seq0 = st0['character']['intent_seq']
        # Portal sync from Godot local roam does NOT bump intent_seq
        moved = self.world.portal('bot1', 'custom', 'portal_front_door', from_zone='house_1f', now=self.now)
        self.assertEqual(moved['state']['character']['zone_id'], 'front_yard')
        self.assertEqual(moved['state']['character']['intent_seq'], seq0)
        # Real autonomy / chat intent DOES bump intent_seq
        acted = self.world.apply_action('bot1', 'custom', 'bookshelf', 'reading', now=self.now)
        self.assertEqual(acted['intent_seq'], seq0 + 1)

    def test_stage0_concurrent_feeds_conserve_bond_across_threads(self):
        # Reset satiety to 0 before each feed? Better: feed drinks/snacks with satiety/hydration reset or use interact/feed
        # Stage 0.3 acceptance: two threads each feed 50 times with exact conservation!
        # Give satiety room via resetting satiety to 0 via low-satiety item or direct DB check:
        # Use star_candy (satiety=15) on two threads after keeping satiety below FEED_FULL,
        # OR test 2 threads x 50 concurrent feed calls using a custom lightweight snack check:
        from chatlocal.world.manifest import WORLD_ITEMS
        orig_sat = WORLD_ITEMS['star_candy']['satiety']
        WORLD_ITEMS['star_candy']['satiety'] = 0.0
        self.addCleanup(lambda: WORLD_ITEMS['star_candy'].__setitem__('satiety', orig_sat))
        self.world.state('bot1', 'custom', now=self.now)
        barrier = threading.Barrier(2)

        def worker(tid):
            w = get_world(self.store, clock=lambda: self.now)
            barrier.wait()
            ok = 0
            for i in range(50):
                res = w.feed('bot1', 'custom', 'star_candy', source='web', now=self.now + tid * 0.001 + i * 0.0001)
                if res['accepted']:
                    ok += 1
            return ok

        with ThreadPoolExecutor(max_workers=2) as pool:
            counts = list(pool.map(worker, [0, 1]))
        self.assertEqual(sum(counts), 100)
        final = self.world.state('bot1', 'custom', now=self.now + 1)
        self.assertEqual(final['stats']['bond_exp'], 100 * WORLD_ITEMS['star_candy']['bond_exp'])

    def test_stage0_unknown_food_uses_gift_item_and_preserves_label(self):
        self.assertEqual(resolve_world_item('火锅'), 'gift_snack')
        self.assertEqual(resolve_world_item('杨枝甘露'), 'gift_drink')
        res = self.world.feed('bot1', 'custom', resolve_world_item('火锅'),
                              food_label='火锅', actor_label='小明', sender_id='u1',
                              source='group', now=self.now)
        self.assertTrue(res['accepted'])
        self.assertEqual(res['item']['name'], '火锅')
        self.assertIn('火锅', res['line'])
        self.assertNotIn('流心糖', res['line'])
        self.assertEqual(POSE_TO_GODOT_ACTION['eating_snack'], 'eat')

    def test_stage0_daily_gift_quota_10_and_polite_refusal(self):
        # User decision #3: group chat feeding is virtual gift with 10/day quota, 11th politely refused
        from chatlocal.world.manifest import WORLD_ITEMS
        orig_sat = WORLD_ITEMS['gift_snack']['satiety']
        WORLD_ITEMS['gift_snack']['satiety'] = 0.0
        self.addCleanup(lambda: WORLD_ITEMS['gift_snack'].__setitem__('satiety', orig_sat))

        for idx in range(DAILY_GIFT_QUOTA):
            res = self.world.feed('bot1', 'custom', 'gift_snack', food_label=f'烤串{idx}',
                                  actor_label='群友A', sender_id='u100', source='group',
                                  now=self.now + idx)
            self.assertTrue(res['accepted'], f'Gift #{idx + 1} should succeed')
            self.assertEqual(res['gift_quota']['used'], idx + 1)

        eleventh = self.world.feed('bot1', 'custom', 'gift_snack', food_label='烤串11',
                                   actor_label='群友A', sender_id='u100', source='group',
                                   now=self.now + 20)
        self.assertFalse(eleventh['accepted'])
        self.assertEqual(eleventh['reason'], 'daily_gift_quota')
        self.assertIn('明天', eleventh['line'])

        # Next day resets quota cleanly
        next_day = self._beijing(10, 0, day=21)
        res_next = self.world.feed('bot1', 'custom', 'gift_snack', food_label='早点',
                                   actor_label='群友A', sender_id='u100', source='group',
                                   now=next_day)
        self.assertTrue(res_next['accepted'])
        self.assertEqual(res_next['gift_quota']['used'], 1)

    def test_stage0_sleep_feed_defers_to_bedside_and_consumes_on_wake(self):
        night = self._beijing(2, 30, day=20)
        self.world.state('bot1', 'custom', now=night)
        res = self.world.feed('bot1', 'custom', 'strawberry_cake', food_label='草莓蛋糕',
                              actor_label='阿月', sender_id='u2', source='group', now=night)
        self.assertTrue(res['accepted'])
        self.assertTrue(res['deferred'])
        self.assertEqual(res['reason'], 'sleeping_bedside')
        self.assertIn('床头柜', res['line'])
        # Must NOT teleport to house_1f tea_bar while sleeping!
        self.assertEqual(res['state']['character']['zone_id'], 'house_2f')
        self.assertEqual(res['state']['character']['pose'], 'sleeping')
        self.assertEqual(len(res['state']['pending_deliveries']), 1)

        # Wake up at 08:00 -> advance consumes bedside gift and emits feed_started/feed_done
        morning = self._beijing(8, 0, day=20)
        self.world.advance('bot1', 'custom', now=morning)
        st = self.world.state('bot1', 'custom', now=morning)
        self.assertEqual(len(st['pending_deliveries']), 0)
        self.assertGreater(st['stats']['bond_exp'], 0)
        evs = self.world.events_since('bot1', 'custom', after_id=0)['events']
        kinds = [e['kind'] for e in evs]
        self.assertIn('delivery_arrived', kinds)
        self.assertIn('feed_started', kinds)
        self.assertIn('feed_done', kinds)

    def test_stage0_legacy_assets_archived_and_index_clean(self):
        index_html = (ROOT / 'web' / 'index.html').read_text(encoding='utf-8')
        self.assertNotIn('world-stage.css', index_html)
        self.assertFalse((ROOT / 'web' / 'world-stage.js').exists())
        self.assertTrue((ROOT / 'legacy' / 'world_stage' / 'world-stage.js').exists())
        self.assertEqual(normalize_zone_id('room_home_01'), 'house_1f')
        self.assertEqual(normalize_zone_id('room_2f_01'), 'house_2f')
        self.assertEqual(normalize_zone_id('courtyard_01'), 'front_yard')
        self.assertEqual(normalize_zone_id('backyard_01'), 'back_yard')

    # ---- Stage 1 --------------------------------------------------------
    def test_stage1_manifest_valid_migration_and_event_replay(self):
        manifest_data = json.loads((REPO_ROOT / 'shared' / 'world_manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(validate_manifest.validate_manifest(manifest_data), [])

        # Save legacy Godot blob first, then verify one-time migration into structured tables
        save_data = {
            'current_scene': 'front_yard',
            'xingtang_scene': 'front_yard',
            'inventory': {'item_seed_strawberry': 5, 'item_flour': 9, 'item_butter': 3, 'item_honey': 2},
            'farm_plots': {
                'front_yard:bed_top_0': {
                    'crop_id': 'crop_strawberry', 'stage_index': 2,
                    'growth_sec': 100.0, 'watered_until_unix': self.now + 3600,
                }
            },
            'oven_queue': {
                'recipe_id': 'recipe_strawberry_cookie',
                'started_unix': self.now - 100, 'ready_unix': self.now + 380, 'collected': False,
            },
            'stats': {'total_harvested': 7, 'total_baked': 4},
        }
        self.world.put_godot_save('bot_mig', 'custom', '1.0', 0, save_data)
        st = self.world.state('bot_mig', 'custom', now=self.now)
        self.assertEqual(st['inventory']['item_flour'], 9)
        self.assertIn('front_yard:bed_top_0', st['farm']['plots'])
        self.assertTrue(st['kitchen']['occupied'])
        self.assertEqual(st['kitchen']['total_baked'], 4)
        self.assertEqual(st['farm']['total_harvested'], 7)

        # Event stream replay via after_id
        ev0 = self.world.events_since('bot_mig', 'custom', after_id=0)['last_event_id']
        self.world.feed('bot_mig', 'custom', 'pudding', source='group', actor_label='小星', now=self.now)
        replayed = self.world.events_since('bot_mig', 'custom', after_id=ev0)['events']
        self.assertTrue(any(e['kind'] == 'delivery_arrived' for e in replayed))
        self.assertTrue(any(e['kind'] == 'feed_started' for e in replayed))

    # ---- Stage 2 --------------------------------------------------------
    def test_stage2_24h_headless_simulation_generates_30_plus_activities_and_diary(self):
        start = self._beijing(0, 0, day=20)
        self.world.state('bot_sim', 'custom', now=start)
        ticker = SimTicker(self.world, interval_sec=60.0, clock=lambda: start)
        t = start
        end = start + 24 * 3600
        saw_sleep = False
        while t < end:
            t += 1200  # 20-minute steps across 24 hours (72 ticks)
            res = self.world.advance('bot_sim', 'custom', now=t)
            if res['current_activity'].get('pose') == 'sleeping':
                saw_sleep = True
        self.assertTrue(saw_sleep, 'Must sleep during nighttime hours')
        st = self.world.state('bot_sim', 'custom', now=end)
        tl = self.world.timeline('bot_sim', 'custom', limit=200)['items']
        act_items = [x for x in tl if x['category'] == 'activity']
        self.assertGreaterEqual(len(act_items), 30, f'Expected >=30 activities in 24h, got {len(act_items)}')
        self.assertGreater(len(st['recent_logs']), 10)
        # Verify ticker.tick_once works cleanly
        self.assertGreaterEqual(ticker.tick_once(), 1)

    # ---- Stage 3 --------------------------------------------------------
    def test_stage3_command_queue_willingness_bargain_and_cancel(self):
        app = FastAPI()
        install_world_routes(app, store=self.store, clock=lambda: self.now, start_ticker=False)
        client = TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 50000))
        self.addCleanup(client.close)
        headers = {'x-tulpa-ui': '1'}

        # Plant & water via authoritative /command
        r_plant = client.post('/api/admin/world/command', json={
            'verb': 'plant', 'source': 'guide',
            'target': {'cell_key': 'front_yard:bed_top_0', 'crop_id': 'crop_strawberry', 'plot_type': 'raised_bed'},
        }, headers=headers)
        self.assertEqual(r_plant.status_code, 200)
        self.assertEqual(r_plant.json()['status'], 'accepted')
        self.assertIn('front_yard:bed_top_0', r_plant.json()['state']['farm']['plots'])

        # Chat stranger request while sleeping -> declined politely
        night = self._beijing(2, 0)
        declined = self.world.submit_command(
            'bot1', 'custom', verb='move_zone', target={'zone_id': 'back_yard'},
            source='chat', sender_id='stranger_9', actor_label='路人', is_owner=False, now=night,
        )
        self.assertEqual(declined['status'], 'declined')
        self.assertEqual(declined['reason'], 'sleeping')

        # Chat request while busy reading -> bargained/queued, then cancellable
        self.world.apply_action('bot1', 'custom', 'bookshelf', 'reading', duration_sec=900, now=self.now)
        with self.store.connect() as db:
            act = json.dumps({'activity_id': 'read_book', 'label': '在原木书桌看书',
                              'zone': 'house_1f', 'anchor': 'bookshelf', 'pose': 'reading',
                              'started_at': self.now, 'ends_at': self.now + 600})
            db.execute("UPDATE world_pet_state SET current_activity_json=? WHERE bot_account='bot1'", (act,))
        queued = self.world.submit_command(
            'bot1', 'custom', verb='move_zone', target={'zone_id': 'front_yard'},
            source='chat', sender_id='friend_1', actor_label='朋友', is_owner=False, now=self.now,
        )
        self.assertEqual(queued['status'], 'queued')
        self.assertEqual(queued['reason'], 'busy_bargain')
        cancelled = self.world.cancel_command('bot1', 'custom', queued['command']['cmd_id'], now=self.now)
        self.assertEqual(cancelled['status'], 'cancelled')

    # ---- Stage 4 --------------------------------------------------------
    def test_stage4_chat_tools_world_status_request_context_v2_and_snapshot(self):
        caps = object.__new__(ControllerCapabilities)
        caps.life = self.world.life
        caps.local = threading.local()
        caps._life_scope = lambda e: ('bot1', 'custom', '123', '星糖')
        caps.ctrl = SimpleNamespace(
            clock=lambda: self.now, generation_block=lambda e: False, p203={},
            trace=lambda *a, **k: None,
            c={'bot_qq': 'bot1', 'admin': {'admin_qq': 'master'}, 'behavior': {'style_mode': 'growth'}})

        ev_normal = SimpleNamespace(group='123', mid='m1', direct=True, text='哈喽', user='friend_1')
        ctx_normal = caps.world_context(ev_normal)
        self.assertLessEqual(len(ctx_normal), 140)
        self.assertTrue(ctx_normal.startswith('小房间近况：正在'))

        ev_world = SimpleNamespace(group='123', mid='m2', direct=True, text='星糖在干嘛呢？背包里有什么', user='friend_1')
        ctx_world = caps.world_context(ev_world)
        self.assertLessEqual(len(ctx_world), 220)

        bag_res, _ = caps.execute(ev_world, 'world_status', {'topic': 'bag'})
        self.assertEqual(bag_res['topic'], 'bag')
        self.assertIn('小麦面粉', bag_res['summary'])

        req_res, _ = caps.execute(ev_world, 'world_request', {'verb': 'move_zone', 'target': {'zone_id': 'front_yard'}})
        self.assertTrue(req_res['saved'])
        self.assertIn(req_res['status'], ('accepted', 'queued'))

        # Snapshot image ("看一眼")
        self.world.save_snapshot_image('bot1', 'custom', image_b64='iVBORw0KGgo=', zone_id='front_yard',
                                       caption='在前院喝茶', now=self.now)
        got = self.world.get_snapshot_image('bot1', 'custom', now=self.now + 60)
        self.assertIsNotNone(got)
        self.assertEqual(got['zone_id'], 'front_yard')
        self.assertIsNone(self.world.get_snapshot_image('bot1', 'custom', now=self.now + 700))

    # ---- Stage 5 & 6 ----------------------------------------------------
    def test_stage5_town_economy_shops_npcs_visitors_and_gacha(self):
        self.world.state('bot_town', 'custom', now=self.now)
        # Buy flour from 阿禾杂货铺
        bought = self.world.submit_command(
            'bot_town', 'custom', verb='buy_item',
            target={'shop_id': 'shop_grocery', 'item_id': 'item_flour', 'count': 2},
            source='web', is_owner=True, now=self.now,
        )
        self.assertEqual(bought['status'], 'accepted')
        self.assertEqual(bought['result']['total_coins'], 44)
        self.assertEqual(bought['state']['wallet']['star_coins'], 80 - 44)
        self.assertEqual(bought['state']['inventory']['item_flour'], 8)

        # Sell flour back for Star Coins
        sold = self.world.submit_command(
            'bot_town', 'custom', verb='sell_item',
            target={'item_id': 'item_flour', 'count': 2},
            source='web', is_owner=True, now=self.now,
        )
        self.assertEqual(sold['result']['total_coins'], 30)
        self.assertEqual(sold['state']['wallet']['star_coins'], 80 - 44 + 30)

        # Spin gacha (1st free, 2nd costs 25)
        g1 = self.world.submit_command('bot_town', 'custom', verb='spin_gacha', source='web', is_owner=True, now=self.now)
        self.assertTrue(g1['result']['free'])
        g2 = self.world.submit_command('bot_town', 'custom', verb='spin_gacha', source='web', is_owner=True, now=self.now)
        self.assertFalse(g2['result']['free'])
        self.assertEqual(g2['result']['cost'], 25)

        # Spawn timed group visitor NPC & verify timeline + ledger
        vis = self.world.spawn_visitor('bot_town', 'custom', member_id='u888', display_name='小橙', now=self.now)
        self.assertEqual(vis['name'], '小橙')
        st = self.world.state('bot_town', 'custom', now=self.now)
        self.assertTrue(any(n['name'] == '小橙' and n['kind'] == 'visitor' for n in st['npcs']))
        self.assertTrue(any(n['name'] == '阿禾' and n['zone_id'] == 'town_grocery' for n in st['npcs']))
        tl = self.world.timeline('bot_town', 'custom')
        self.assertGreaterEqual(len(tl['ledger']), 3)

    def test_stage6_shared_contract_fixtures_match_schemas(self):
        fixtures = json.loads((REPO_ROOT / 'shared' / 'fixtures' / 'contract_fixtures.json').read_text(encoding='utf-8'))
        bridge_schema = json.loads((REPO_ROOT / 'shared' / 'contracts' / 'bridge_message.schema.json').read_text(encoding='utf-8'))
        event_schema = json.loads((REPO_ROOT / 'shared' / 'contracts' / 'world_event.schema.json').read_text(encoding='utf-8'))
        cmd_schema = json.loads((REPO_ROOT / 'shared' / 'contracts' / 'world_command.schema.json').read_text(encoding='utf-8'))

        for msg in fixtures['bridge_messages']:
            self.assertEqual(msg['channel'], bridge_schema['properties']['channel']['const'])
            self.assertEqual(msg['v'], bridge_schema['properties']['v']['const'])
            self.assertIn(msg['type'], bridge_schema['properties']['type']['enum'])
            self.assertIsInstance(msg['payload'], dict)
        for ev in fixtures['events']:
            self.assertIn(ev['kind'], event_schema['properties']['kind']['enum'])
            self.assertGreaterEqual(ev['id'], 1)
        for cmd in fixtures['commands']:
            self.assertIn(cmd['verb'], cmd_schema['properties']['verb']['enum'])
            self.assertIn(cmd['source'], cmd_schema['properties']['source']['enum'])

    # ---- Wave 3.4: Front Yard Mailbox & Outdoor Afternoon Tea -----------
    def test_wave34_front_yard_mailbox_daily_refresh_claim_and_idempotency(self):
        st0 = self.world.state('bot_mail', 'custom', now=self.now)
        mb0 = st0['mailbox']
        self.assertEqual(mb0['event_id'], 'front_yard_mailbox')
        self.assertTrue(mb0['has_mail'])
        self.assertFalse(mb0['claimed'])
        self.assertTrue(mb0['title'])
        self.assertTrue(mb0['reward_label'])

        coins_before = st0['wallet']['star_coins']
        inv_before = dict(st0['inventory'])
        with self.store.connect() as db:
            db.execute("UPDATE world_pet_state SET comfort=75.0 WHERE bot_account='bot_mail'")

        res = self.world.submit_command(
            'bot_mail', 'custom', verb='claim_mailbox',
            target={'event_id': 'front_yard_mailbox'},
            source='guide', is_owner=True, now=self.now,
        )
        self.assertEqual(res['status'], 'accepted')
        self.assertTrue(res['result']['claimed'])
        self.assertFalse(res['result']['already_claimed'])
        self.assertFalse(res['state']['mailbox']['has_mail'])
        self.assertTrue(res['state']['mailbox']['claimed'])
        self.assertGreater(res['state']['stats']['comfort'], 75.0)
        reward = mb0['reward']
        if reward['type'] == 'coins':
            self.assertEqual(res['state']['wallet']['star_coins'], coins_before + int(reward['amount']))
        else:
            iid = reward['item_id']
            self.assertEqual(res['state']['inventory'][iid], inv_before.get(iid, 0) + int(reward['count']))

        # Event stream & status topic reflect claim
        evs = self.world.events_since('bot_mail', 'custom', after_id=0)['events']
        self.assertTrue(any(e['kind'] == 'mailbox_claimed' for e in evs))
        topic = self.world.status_topic('bot_mail', 'custom', 'mailbox', now=self.now)
        self.assertIn('已查收', topic['summary'])

        # Second claim on same day is strictly idempotent (no duplicate reward)
        coins_after = res['state']['wallet']['star_coins']
        inv_after = dict(res['state']['inventory'])
        res2 = self.world.submit_command(
            'bot_mail', 'custom', verb='claim_mailbox',
            target={'event_id': 'front_yard_mailbox'},
            source='guide', is_owner=True, now=self.now + 60,
        )
        self.assertEqual(res2['status'], 'accepted')
        self.assertFalse(res2['result']['claimed'])
        self.assertTrue(res2['result']['already_claimed'])
        self.assertEqual(res2['state']['wallet']['star_coins'], coins_after)
        self.assertEqual(res2['state']['inventory'], inv_after)

        # Next day refreshes a brand-new mail with flag raised again
        next_day = self._beijing(9, 0, day=21)
        st_next = self.world.state('bot_mail', 'custom', now=next_day)
        self.assertTrue(st_next['mailbox']['has_mail'])
        self.assertFalse(st_next['mailbox']['claimed'])
        self.assertNotEqual(st_next['mailbox']['day_key'], mb0['day_key'])

    def test_wave34_front_yard_afternoon_tea_restores_mood_and_records_context(self):
        from chatlocal.world.inventory import add_item
        from chatlocal.world.narration import describe_world_context_v2

        self.world.state('bot_tea', 'custom', now=self.now)
        with self.store.connect() as db:
            add_item(db, 'bot_tea', 'custom', 'item_dish_strawberry_cookie', 2, self.now)
            db.execute(
                'INSERT OR REPLACE INTO world_kitchen('
                'bot_account,persona_id,recipe_id,started_unix,ready_unix,collected,table_dish_id,total_baked,updated_at) '
                "VALUES('bot_tea','custom','',0,0,1,'item_dish_strawberry_cookie',1,?)",
                (self.now,),
            )
            db.execute("UPDATE world_pet_state SET comfort=70.0 WHERE bot_account='bot_tea'")

        # Trigger via feed_dish with front_yard afternoon_tea flag
        res = self.world.submit_command(
            'bot_tea', 'custom', verb='feed_dish',
            target={'item_id': 'item_dish_strawberry_cookie', 'scene': 'front_yard', 'afternoon_tea': True},
            source='guide', is_owner=True, now=self.now,
        )
        self.assertEqual(res['status'], 'accepted')
        self.assertTrue(res['result']['afternoon_tea'])
        self.assertGreaterEqual(res['result']['comfort_delta'], 12.0)
        self.assertEqual(res['state']['character']['zone_id'], 'front_yard')
        self.assertEqual(res['state']['character']['anchor_id'], 'yard_tea_table')
        self.assertEqual(res['state']['character']['pose'], 'gazebo_tea')
        self.assertEqual(res['state']['inventory']['item_dish_strawberry_cookie'], 1)

        # Verify daily world context reflects afternoon tea for group chat
        ctx = describe_world_context_v2(res['state'], max_len=200)
        self.assertIn('树下茶桌', ctx)
        self.assertIn('草莓曲奇', ctx)

        # Trigger last serving via dedicated front_yard_afternoon_tea verb -> clears table_dish_id
        res2 = self.world.submit_command(
            'bot_tea', 'custom', verb='front_yard_afternoon_tea',
            target={}, source='guide', is_owner=True, now=self.now + 30,
        )
        self.assertEqual(res2['status'], 'accepted')
        self.assertEqual(res2['state']['inventory']['item_dish_strawberry_cookie'], 0)
        self.assertEqual(res2['state']['kitchen']['table_dish_id'], '')
        evs = self.world.events_since('bot_tea', 'custom', after_id=0)['events']
        self.assertTrue(any(e['kind'] == 'afternoon_tea' for e in evs))

    # ---- Wave 4.3/4.4: Slot-based Orchard (Legacy Migration + Harvest + Baking) ---
    def test_wave44_orchard_three_trees_independent_growth_harvest_and_baking(self):
        from chatlocal.world.manifest import WorldError
        from chatlocal.world.narration import describe_world_context_v2

        # Fresh world starts with 3 empty orchard slots
        st_fresh = self.world.state('bot_orchard_fresh', 'custom', now=self.now)
        self.assertEqual(
            st_fresh['farm']['orchard_slots'],
            {'orchard_slot_0': None, 'orchard_slot_1': None, 'orchard_slot_2': None},
        )
        self.assertEqual(st_fresh['farm']['orchard_planted_count'], 0)

        # Simulate legacy world_orchard_trees DB rows -> auto-migrates to orchard_slot_0..2 at stage 4 (mature)
        self.world.state('bot_orchard', 'custom', now=self.now)
        with self.store.connect() as db:
            for tid in ('orchard_apple', 'orchard_pear', 'orchard_plum'):
                db.execute(
                    'INSERT OR REPLACE INTO world_orchard_trees('
                    'bot_account,persona_id,tree_id,crop_id,stage_index,growth_sec,updated_at) '
                    'VALUES(?,?,?,?,2,0.0,?)',
                    ('bot_orchard', 'custom', tid, tid, self.now),
                )
        st0 = self.world.state('bot_orchard', 'custom', now=self.now)
        slots0 = st0['farm']['orchard_slots']
        self.assertEqual(set(slots0.keys()), {'orchard_slot_0', 'orchard_slot_1', 'orchard_slot_2'})
        self.assertEqual(slots0['orchard_slot_0']['crop_id'], 'orchard_apple')
        self.assertEqual(slots0['orchard_slot_1']['crop_id'], 'orchard_pear')
        self.assertEqual(slots0['orchard_slot_2']['crop_id'], 'orchard_plum')
        for sid in ('orchard_slot_0', 'orchard_slot_1', 'orchard_slot_2'):
            self.assertEqual(slots0[sid]['stage_index'], 4)
            self.assertTrue(slots0[sid]['mature'])

        # Harvest pear tree -> yields >= 2 pears, resets ONLY pear slot to stage 2 (flowering)
        h_pear = self.world.submit_command(
            'bot_orchard', 'custom', verb='harvest_orchard',
            target={'slot_id': 'orchard_slot_1', 'tree_id': 'orchard_pear'},
            source='guide', is_owner=True, now=self.now,
        )
        self.assertEqual(h_pear['status'], 'accepted')
        self.assertGreaterEqual(h_pear['result']['amount'], 2)
        self.assertEqual(h_pear['result']['item_id'], 'item_pear')
        self.assertEqual(h_pear['state']['farm']['orchard_slots']['orchard_slot_1']['stage_index'], 2)
        self.assertEqual(h_pear['state']['farm']['orchard_slots']['orchard_slot_0']['stage_index'], 4)
        self.assertEqual(h_pear['state']['farm']['orchard_slots']['orchard_slot_2']['stage_index'], 4)

        # Re-harvesting immature pear tree raises WorldError(orchard_not_mature)
        with self.assertRaises(WorldError) as ctx_err:
            self.world.submit_command(
                'bot_orchard', 'custom', verb='harvest_orchard',
                target={'slot_id': 'orchard_slot_1'}, source='guide', is_owner=True, now=self.now + 60,
            )
        self.assertEqual(ctx_err.exception.code, 'orchard_not_mature')

        # Harvest plum tree by legacy tree_id 1800s later so pear & plum have staggered independent timers
        h_plum = self.world.submit_command(
            'bot_orchard', 'custom', verb='harvest_orchard',
            target={'tree_id': 'orchard_plum'}, source='guide', is_owner=True, now=self.now + 1800,
        )
        self.assertEqual(h_plum['status'], 'accepted')
        self.assertGreaterEqual(h_plum['result']['amount'], 2)
        self.assertEqual(h_plum['state']['farm']['orchard_slots']['orchard_slot_2']['stage_index'], 2)

        # At now + 4200s: pear (4200s/stage) advances to stage 3 (unripe); plum (2400s elapsed < 4800s) stays at stage 2!
        st_mid = self.world.state('bot_orchard', 'custom', now=self.now + 4200)
        self.assertEqual(st_mid['farm']['orchard_slots']['orchard_slot_1']['stage_index'], 3)
        self.assertEqual(st_mid['farm']['orchard_slots']['orchard_slot_2']['stage_index'], 2)
        self.assertEqual(st_mid['farm']['orchard_slots']['orchard_slot_0']['stage_index'], 4)

        # At now + 8400s: pear matures back to stage 4; plum (6600s elapsed) is at stage 3!
        st_ripe = self.world.state('bot_orchard', 'custom', now=self.now + 8400)
        self.assertEqual(st_ripe['farm']['orchard_slots']['orchard_slot_1']['stage_index'], 4)
        self.assertTrue(st_ripe['farm']['orchard_slots']['orchard_slot_1']['mature'])
        self.assertEqual(st_ripe['farm']['orchard_slots']['orchard_slot_2']['stage_index'], 3)

        # Bake & collect Honey Roasted Pear Pie (recipe_pear_pie)
        t_bake = self.now + 8500
        b1 = self.world.submit_command(
            'bot_orchard', 'custom', verb='bake_start',
            target={'recipe_id': 'recipe_pear_pie'}, source='guide', is_owner=True, now=t_bake,
        )
        self.assertEqual(b1['status'], 'accepted')
        c1 = self.world.submit_command(
            'bot_orchard', 'custom', verb='bake_collect',
            target={}, source='guide', is_owner=True, now=t_bake + 720,
        )
        self.assertEqual(c1['status'], 'accepted')
        self.assertEqual(c1['result']['result_item_id'], 'item_dish_pear_pie')
        self.assertEqual(c1['state']['kitchen']['table_dish_id'], 'item_dish_pear_pie')
        self.assertGreaterEqual(c1['state']['inventory']['item_dish_pear_pie'], 1)

        # Bake & collect Purple Plum Jam Tart (recipe_plum_tart)
        t_bake2 = t_bake + 800
        b2 = self.world.submit_command(
            'bot_orchard', 'custom', verb='bake_start',
            target={'recipe_id': 'recipe_plum_tart'}, source='guide', is_owner=True, now=t_bake2,
        )
        self.assertEqual(b2['status'], 'accepted')
        c2 = self.world.submit_command(
            'bot_orchard', 'custom', verb='bake_collect',
            target={}, source='guide', is_owner=True, now=t_bake2 + 660,
        )
        self.assertEqual(c2['status'], 'accepted')
        self.assertEqual(c2['result']['result_item_id'], 'item_dish_plum_tart')
        self.assertEqual(c2['state']['kitchen']['table_dish_id'], 'item_dish_plum_tart')
        self.assertGreaterEqual(c2['state']['inventory']['item_dish_plum_tart'], 1)

        # Item keyword resolution, status_topic('farm'), and world_context v2 reflect new dishes & orchard
        self.assertEqual(resolve_world_item('蜂蜜烤梨派'), 'item_dish_pear_pie')
        self.assertEqual(resolve_world_item('紫李果酱挞'), 'item_dish_plum_tart')
        farm_topic = self.world.status_topic('bot_orchard', 'custom', 'farm', now=t_bake2 + 660)
        self.assertIn('金蜜梨', farm_topic['summary'])
        self.assertIn('暮星紫李', farm_topic['summary'])
        ctx = describe_world_context_v2(c2['state'], max_len=200)
        self.assertIn('果树', ctx)
        evs = self.world.events_since('bot_orchard', 'custom', after_id=0)['events']
        self.assertTrue(any(e['kind'] == 'orchard_harvested' for e in evs))

    def test_wave44_rain_barrel_bulk_waters_dry_backyard_plots(self):
        self.world.state('bot_barrel', 'custom', now=self.now)
        # Plant 3 backyard plots + 1 front_yard plot; pre-water 1 backyard plot so only 2 backyard plots are dry
        for cell_key, crop_id, ptype in (
            ('back_yard:field_0_0', 'crop_carrot', 'field_plot'),
            ('back_yard:field_0_1', 'crop_tomato', 'field_plot'),
            ('back_yard:field_0_2', 'crop_carrot', 'field_plot'),
            ('front_yard:bed_top_0', 'crop_strawberry', 'raised_bed'),
        ):
            self.world.submit_command(
                'bot_barrel', 'custom', verb='plant',
                target={'cell_key': cell_key, 'crop_id': crop_id, 'plot_type': ptype},
                source='guide', is_owner=True, now=self.now,
            )
        self.world.submit_command(
            'bot_barrel', 'custom', verb='water',
            target={'cell_key': 'back_yard:field_0_2'},
            source='guide', is_owner=True, now=self.now,
        )

        # Trigger rain barrel bulk watering for back_yard
        res = self.world.submit_command(
            'bot_barrel', 'custom', verb='water_rain_barrel',
            target={'scene': 'back_yard'}, source='guide', is_owner=True, now=self.now + 10,
        )
        self.assertEqual(res['status'], 'accepted')
        self.assertEqual(res['result']['watered_count'], 2)
        self.assertEqual(res['result']['watered_cells'], ['back_yard:field_0_0', 'back_yard:field_0_1'])
        plots = res['state']['farm']['plots']
        self.assertGreater(plots['back_yard:field_0_0']['watered_until_unix'], self.now + 10)
        self.assertGreater(plots['back_yard:field_0_1']['watered_until_unix'], self.now + 10)
        # Front yard dry plot remains unaffected by back_yard rain barrel
        self.assertEqual(plots['front_yard:bed_top_0']['watered_until_unix'], 0.0)
        evs = self.world.events_since('bot_barrel', 'custom', after_id=0)['events']
        self.assertTrue(any(e['kind'] == 'rain_barrel_watered' and e['payload'].get('watered_count') == 2 for e in evs))

        # Calling rain barrel again when all backyard plots are already moist returns watered_count=0 cleanly
        res2 = self.world.submit_command(
            'bot_barrel', 'custom', verb='water_rain_barrel',
            target={'scene': 'back_yard'}, source='guide', is_owner=True, now=self.now + 20,
        )
        self.assertEqual(res2['status'], 'accepted')
        self.assertEqual(res2['result']['watered_count'], 0)


if __name__ == '__main__':
    unittest.main()
