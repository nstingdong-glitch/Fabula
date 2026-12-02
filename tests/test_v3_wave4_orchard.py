"""Wave 4.3 verification suite: 3 orchard slots, 6 tree species, 5-stage growth, watering boost, uproot, migration, 3 new recipes & Web host sync."""
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(REPO_ROOT / 'shared'))

from chatlocal import config as cfg  # noqa: E402
from chatlocal.store import Store  # noqa: E402
from chatlocal.world import (  # noqa: E402
    TZ_SHANGHAI, World, get_world, resolve_world_item,
)
from chatlocal.world.manifest import (  # noqa: E402
    ALL_ITEMS, CROPS, ORCHARD_SLOT_IDS, ORCHARD_TREE_IDS, RECIPES, SHOPS,
    START_INVENTORY, WorldError,
)
import validate_manifest  # noqa: E402


class Wave4OrchardTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='fabula-wave4-orchard-')
        self.addCleanup(self.tmp.cleanup)
        self.old_data, self.old_root = cfg.DATA, cfg.ROOT
        cfg.DATA = Path(self.tmp.name)
        cfg.ROOT = Path(self.tmp.name)
        self.addCleanup(self._restore)
        self.store = Store(Path(self.tmp.name) / 'chats.sqlite3')
        self.now = datetime(2026, 11, 20, 14, 0, tzinfo=TZ_SHANGHAI).timestamp()
        self.world = get_world(self.store, clock=lambda: self.now)

    def _restore(self):
        cfg.DATA, cfg.ROOT = self.old_data, self.old_root

    def test_manifest_and_sync_contracts_for_six_orchard_species_and_three_new_recipes(self):
        shared_manifest = json.loads((REPO_ROOT / 'shared' / 'world_manifest.json').read_text(encoding='utf-8'))
        godot_manifest = json.loads((REPO_ROOT / 'Godot' / 'data' / 'world_manifest.json').read_text(encoding='utf-8'))
        fabula_manifest = json.loads((ROOT / 'chatlocal' / 'world' / 'world_manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(validate_manifest.validate_manifest(shared_manifest), [])
        self.assertEqual(shared_manifest, godot_manifest)
        self.assertEqual(shared_manifest, fabula_manifest)

        expected_trees = (
            'orchard_apple', 'orchard_pear', 'orchard_plum',
            'orchard_peach', 'orchard_cherry', 'orchard_orange',
        )
        self.assertEqual(ORCHARD_TREE_IDS, expected_trees)
        for cid in expected_trees:
            crop = CROPS[cid]
            self.assertEqual(len(crop['growth_stages']), 5)
            self.assertEqual(crop['regrow_stage_index'], 2)
            self.assertIn(crop['seed_item_id'], ALL_ITEMS)
            self.assertIn(crop['harvest_item_id'], ALL_ITEMS)

        grocery_stock = {e['item_id']: e for e in SHOPS['shop_grocery']['stock']}
        for sid in (
            'item_sapling_apple', 'item_sapling_pear', 'item_sapling_plum',
            'item_sapling_peach', 'item_sapling_cherry', 'item_sapling_orange',
        ):
            self.assertIn(sid, grocery_stock)

        for rid in ('recipe_peach_tart', 'recipe_cherry_pie', 'recipe_orange_tea'):
            self.assertIn(rid, RECIPES)
            self.assertIn(RECIPES[rid]['result_item_id'], ALL_ITEMS)

        self.assertEqual(START_INVENTORY.get('item_sapling_apple'), 2)
        self.assertEqual(START_INVENTORY.get('item_sapling_peach'), 2)
        self.assertEqual(START_INVENTORY.get('item_sapling_cherry'), 1)

        # Verify world-godot-host.js has all 3 new dish names and orchard activity mappings
        host_js = (ROOT / 'web' / 'world-godot-host.js').read_text(encoding='utf-8')
        for token in (
            'item_dish_peach_tart', 'item_dish_cherry_pie', 'item_dish_orange_tea',
            'plant_orchard:', 'water_orchard:', 'uproot_orchard:',
        ):
            self.assertIn(token, host_js)

    def test_fresh_orchard_lifecycle_plant_water_boost_five_stages_harvest_and_uproot(self):
        st0 = self.world.state('bot_w4', 'custom', now=self.now)
        self.assertEqual(
            st0['farm']['orchard_slots'],
            {sid: None for sid in ORCHARD_SLOT_IDS},
        )
        self.assertEqual(st0['inventory']['item_sapling_peach'], 2)
        self.assertEqual(st0['inventory']['item_sapling_cherry'], 1)

        # Plant peach in slot0 via plant_orchard
        p0 = self.world.submit_command(
            'bot_w4', 'custom', verb='plant_orchard',
            target={'slot_id': 'orchard_slot_0', 'crop_id': 'orchard_peach'},
            source='guide', is_owner=True, now=self.now,
        )
        self.assertEqual(p0['status'], 'accepted')
        self.assertEqual(p0['state']['inventory']['item_sapling_peach'], 1)
        self.assertEqual(p0['state']['farm']['orchard_slots']['orchard_slot_0']['stage_index'], 0)
        self.assertEqual(p0['state']['farm']['orchard_slots']['orchard_slot_0']['stage_name'], 'sapling')

        # Planting cherry in slot1 via unified verb='plant' with plot_type='orchard_tree' also works (no blanket ban!)
        p1 = self.world.submit_command(
            'bot_w4', 'custom', verb='plant',
            target={'cell_key': 'orchard_slot_1', 'crop_id': 'orchard_cherry', 'plot_type': 'orchard_tree'},
            source='guide', is_owner=True, now=self.now,
        )
        self.assertEqual(p1['status'], 'accepted')
        self.assertEqual(p1['state']['farm']['orchard_slots']['orchard_slot_1']['crop_id'], 'orchard_cherry')

        # Planting an orchard crop into a field_plot cell is still rejected cleanly
        with self.assertRaises(WorldError) as wrong_ctx:
            self.world.submit_command(
                'bot_w4', 'custom', verb='plant',
                target={'cell_key': 'back_yard:field_0_0', 'crop_id': 'orchard_apple', 'plot_type': 'field_plot'},
                source='guide', is_owner=True, now=self.now,
            )
        self.assertEqual(wrong_ctx.exception.code, 'wrong_plot_type')

        # Refill orange sapling (count 0 -> grants +2) and buy pear sapling from 阿禾杂货铺
        rf = self.world.submit_command(
            'bot_w4', 'custom', verb='refill_seed',
            target={'seed_item_id': 'item_sapling_orange'},
            source='observe', is_owner=True, now=self.now,
        )
        self.assertTrue(rf['result']['refilled'])
        self.assertEqual(rf['state']['inventory']['item_sapling_orange'], 2)

        buy = self.world.submit_command(
            'bot_w4', 'custom', verb='buy_item',
            target={'shop_id': 'shop_grocery', 'item_id': 'item_sapling_pear', 'count': 1},
            source='web', is_owner=True, now=self.now,
        )
        self.assertEqual(buy['status'], 'accepted')
        self.assertEqual(buy['state']['inventory']['item_sapling_pear'], 1)

        # Plant orange in slot2 and water ONLY slot0 (peach) to verify 1.8x watering speed boost
        self.world.submit_command(
            'bot_w4', 'custom', verb='plant_orchard',
            target={'slot_id': 'orchard_slot_2', 'crop_id': 'orchard_orange'},
            source='guide', is_owner=True, now=self.now,
        )
        w0 = self.world.submit_command(
            'bot_w4', 'custom', verb='water_orchard',
            target={'slot_id': 'orchard_slot_0'},
            source='guide', is_owner=True, now=self.now,
        )
        self.assertEqual(w0['status'], 'accepted')
        self.assertTrue(w0['state']['farm']['orchard_slots']['orchard_slot_0']['watered'])

        # After 2000s: watered peach gains 2000 * 1.8 = 3600s -> stage 1 (young)!
        # Dry cherry & orange gain only 2000s -> stay stage 0 (sapling)!
        st_2000 = self.world.state('bot_w4', 'custom', now=self.now + 2000)
        self.assertEqual(st_2000['farm']['orchard_slots']['orchard_slot_0']['stage_index'], 1)
        self.assertEqual(st_2000['farm']['orchard_slots']['orchard_slot_1']['stage_index'], 0)
        self.assertEqual(st_2000['farm']['orchard_slots']['orchard_slot_2']['stage_index'], 0)

        # Advance all 3 trees to mature stage 4 (peach needs 15600 total units; cherry 16800; orange 16200)
        st_mature = self.world.state('bot_w4', 'custom', now=self.now + 20000)
        for sid in ORCHARD_SLOT_IDS:
            self.assertEqual(st_mature['farm']['orchard_slots'][sid]['stage_index'], 4)
            self.assertTrue(st_mature['farm']['orchard_slots'][sid]['mature'])
        self.assertEqual(st_mature['farm']['orchard_mature_count'], 3)

        # Harvest all 3 -> resets each to stage 2 (flowering) and yields peach/cherry/orange
        t_h = self.now + 20010
        h0 = self.world.submit_command(
            'bot_w4', 'custom', verb='harvest_orchard',
            target={'slot_id': 'orchard_slot_0'}, source='guide', is_owner=True, now=t_h,
        )
        h1 = self.world.submit_command(
            'bot_w4', 'custom', verb='harvest_orchard',
            target={'slot_id': 'orchard_slot_1'}, source='guide', is_owner=True, now=t_h + 1,
        )
        h2 = self.world.submit_command(
            'bot_w4', 'custom', verb='harvest_orchard',
            target={'slot_id': 'orchard_slot_2'}, source='guide', is_owner=True, now=t_h + 2,
        )
        self.assertEqual(h0['result']['item_id'], 'item_peach')
        self.assertEqual(h1['result']['item_id'], 'item_cherry')
        self.assertEqual(h2['result']['item_id'], 'item_orange')
        for sid in ORCHARD_SLOT_IDS:
            self.assertEqual(h2['state']['farm']['orchard_slots'][sid]['stage_index'], 2)

        # Bake & collect all 3 new fruit recipes
        t_b = t_h + 20
        for rid, dish_id, cook_sec in (
            ('recipe_peach_tart', 'item_dish_peach_tart', 720),
            ('recipe_cherry_pie', 'item_dish_cherry_pie', 720),
            ('recipe_orange_tea', 'item_dish_orange_tea', 360),
        ):
            sb = self.world.submit_command(
                'bot_w4', 'custom', verb='bake_start',
                target={'recipe_id': rid}, source='guide', is_owner=True, now=t_b,
            )
            self.assertEqual(sb['status'], 'accepted')
            t_b += cook_sec
            cb = self.world.submit_command(
                'bot_w4', 'custom', verb='bake_collect',
                target={}, source='guide', is_owner=True, now=t_b,
            )
            self.assertEqual(cb['status'], 'accepted')
            self.assertEqual(cb['result']['result_item_id'], dish_id)
            self.assertEqual(cb['state']['kitchen']['table_dish_id'], dish_id)
            t_b += 10

        # Keyword resolution for all 3 new fruits & 3 new dishes
        self.assertEqual(resolve_world_item('蜜桃奶油塔'), 'item_dish_peach_tart')
        self.assertEqual(resolve_world_item('樱桃果酱派'), 'item_dish_cherry_pie')
        self.assertEqual(resolve_world_item('香橙蜂蜜茶'), 'item_dish_orange_tea')
        self.assertEqual(resolve_world_item('水蜜桃'), 'item_peach')
        self.assertEqual(resolve_world_item('星露樱桃'), 'item_cherry')
        self.assertEqual(resolve_world_item('金桔香橙'), 'item_orange')

        # Uproot slot0 -> empty -> replant pear sapling
        up = self.world.submit_command(
            'bot_w4', 'custom', verb='uproot_orchard',
            target={'slot_id': 'orchard_slot_0'}, source='guide', is_owner=True, now=t_b,
        )
        self.assertEqual(up['status'], 'accepted')
        self.assertIsNone(up['state']['farm']['orchard_slots']['orchard_slot_0'])

        replant = self.world.submit_command(
            'bot_w4', 'custom', verb='plant_orchard',
            target={'slot_id': 'orchard_slot_0', 'crop_id': 'orchard_pear'},
            source='guide', is_owner=True, now=t_b + 5,
        )
        self.assertEqual(replant['status'], 'accepted')
        self.assertEqual(replant['state']['farm']['orchard_slots']['orchard_slot_0']['crop_id'], 'orchard_pear')

        # Verify all 4 orchard event kinds recorded in stream + status_topic('farm')
        evs = self.world.events_since('bot_w4', 'custom', after_id=0)['events']
        kinds = {e['kind'] for e in evs}
        self.assertTrue({'orchard_planted', 'orchard_watered', 'orchard_harvested', 'orchard_uprooted'}.issubset(kinds))
        topic = self.world.status_topic('bot_w4', 'custom', 'farm', now=t_b + 5)
        self.assertIn('金蜜梨(树苗期)', topic['summary'])
        self.assertIn('星露樱桃(开花期)', topic['summary'])

    def test_legacy_migration_from_table_and_save_is_one_time_after_uproot(self):
        # 1. Legacy world_orchard_trees table rows migrate cleanly with stage shift (+2) and never resurrect after uproot
        self.world.state('bot_leg_db', 'custom', now=self.now)
        with self.store.connect() as db:
            db.execute(
                'INSERT OR REPLACE INTO world_orchard_trees('
                'bot_account,persona_id,tree_id,crop_id,stage_index,growth_sec,updated_at) '
                "VALUES('bot_leg_db','custom','orchard_apple','orchard_apple',0,100.0,?)",
                (self.now,),
            )
            db.execute(
                'INSERT OR REPLACE INTO world_orchard_trees('
                'bot_account,persona_id,tree_id,crop_id,stage_index,growth_sec,updated_at) '
                "VALUES('bot_leg_db','custom','orchard_pear','orchard_pear',1,200.0,?)",
                (self.now,),
            )
            db.execute(
                'INSERT OR REPLACE INTO world_orchard_trees('
                'bot_account,persona_id,tree_id,crop_id,stage_index,growth_sec,updated_at) '
                "VALUES('bot_leg_db','custom','orchard_plum','orchard_plum',2,0.0,?)",
                (self.now,),
            )
        st = self.world.state('bot_leg_db', 'custom', now=self.now)
        slots = st['farm']['orchard_slots']
        self.assertEqual(slots['orchard_slot_0']['crop_id'], 'orchard_apple')
        self.assertEqual(slots['orchard_slot_0']['stage_index'], 2)
        self.assertEqual(slots['orchard_slot_1']['crop_id'], 'orchard_pear')
        self.assertEqual(slots['orchard_slot_1']['stage_index'], 3)
        self.assertEqual(slots['orchard_slot_2']['crop_id'], 'orchard_plum')
        self.assertEqual(slots['orchard_slot_2']['stage_index'], 4)

        # Uproot all 3 slots -> must stay empty, legacy rows must NOT resurrect
        for sid in ORCHARD_SLOT_IDS:
            self.world.submit_command(
                'bot_leg_db', 'custom', verb='uproot_orchard',
                target={'slot_id': sid}, source='guide', is_owner=True, now=self.now + 5,
            )
        st_empty = self.world.state('bot_leg_db', 'custom', now=self.now + 10)
        self.assertEqual(st_empty['farm']['orchard_slots'], {sid: None for sid in ORCHARD_SLOT_IDS})

        # 2. Legacy Godot save JSON blob with orchard_trees migrates into world_orchard_slots
        self.world.put_godot_save('bot_leg_save', 'custom', '1.0', 0, {
            'current_scene': 'back_yard',
            'xingtang_scene': 'back_yard',
            'orchard_trees': {
                'orchard_apple': {'crop_id': 'orchard_apple', 'stage_index': 2, 'growth_sec': 0.0},
                'orchard_plum': {'crop_id': 'orchard_plum', 'stage_index': 1, 'growth_sec': 50.0},
            },
        })
        st_save = self.world.state('bot_leg_save', 'custom', now=self.now)
        self.assertEqual(st_save['farm']['orchard_slots']['orchard_slot_0']['crop_id'], 'orchard_apple')
        self.assertEqual(st_save['farm']['orchard_slots']['orchard_slot_0']['stage_index'], 4)
        self.assertIsNone(st_save['farm']['orchard_slots']['orchard_slot_1'])
        self.assertEqual(st_save['farm']['orchard_slots']['orchard_slot_2']['crop_id'], 'orchard_plum')
        self.assertEqual(st_save['farm']['orchard_slots']['orchard_slot_2']['stage_index'], 3)


if __name__ == '__main__':
    unittest.main()
