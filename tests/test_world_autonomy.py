"""Offline acceptance tests for the autonomous-life backend and asset pipeline.

All state tests use a temporary SQLite database and a fake clock.  Model calls
are mocked at the transport boundary; no real network, QQ or production data is
touched.  Asset tests run the checked-in builders inside the temporary folder.
"""
import contextlib
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from chatlocal import config as cfg  # noqa: E402
from chatlocal.life_schedule import TZ_SHANGHAI  # noqa: E402
from chatlocal.world import World  # noqa: E402
from chatlocal.world_autonomy import WorldAutonomy  # noqa: E402


class FakeResponse:
    def __init__(self, text, status=200):
        self.status_code = status
        self._text = text

    def json(self):
        return dict(choices=[dict(message=dict(content=self._text), finish_reason='stop')],
                    usage=dict(prompt_tokens=100, completion_tokens=50, total_tokens=150),
                    model='fake-model')


class FakeClient:
    text = '{}'
    calls = 0

    def __init__(self, *args, **kwargs):
        pass

    def post(self, *args, **kwargs):
        FakeClient.calls += 1
        return FakeResponse(FakeClient.text)

    def close(self):
        pass

    @classmethod
    def reset(cls, text):
        cls.text = text
        cls.calls = 0


class AutonomyTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='fabula-autonomy-')
        self.addCleanup(self.tmp.cleanup)
        self.old_data, self.old_root = cfg.DATA, cfg.ROOT
        cfg.DATA = Path(self.tmp.name)
        cfg.ROOT = Path(self.tmp.name)
        self.addCleanup(self._restore_config)
        from chatlocal.store import Store
        from chatlocal.mcp_access import MCPAccess
        from chatlocal.budget_ledger import BudgetLedger
        from chatlocal.budget_producer import ModelBudgetGate, set_default_gate, reset_default_gate
        self.store = Store(Path(self.tmp.name) / 'test.sqlite3')
        self.now = self._beijing(14, 0)
        self.world = World(self.store, clock=lambda: self.now)
        self.autonomy = WorldAutonomy(self.store, self.world, clock=lambda: self.now)
        self.access = MCPAccess(self.store)
        self.ledger = BudgetLedger(self.access)
        self.gate = ModelBudgetGate(self.ledger, guard=None)
        set_default_gate(self.gate)
        self.addCleanup(reset_default_gate)

    def _restore_config(self):
        cfg.DATA, cfg.ROOT = self.old_data, self.old_root

    @staticmethod
    def _beijing(hour, minute=0, day=20):
        return datetime(2026, 11, day, hour, minute, tzinfo=TZ_SHANGHAI).timestamp()

    def config(self):
        return {'API_BASE': 'https://api.example.com', 'API_KEY': 'sk-test', 'MODEL': 'fake-model'}

    @contextlib.contextmanager
    def model(self, text):
        connection = dict(base_url='https://api.example.com', model='fake-model',
                          key='sk-test', capabilities={}, provider='fake')
        FakeClient.reset(text)
        with patch.object(self.autonomy, '_provider_config', return_value=self.config()), \
                patch('chatlocal.model_provider.connection', return_value=connection), \
                patch('chatlocal.model_provider.chat_url',
                      side_effect=lambda base: base.rstrip('/') + '/chat/completions'), \
                patch('chatlocal.model_provider.build_body', return_value=({}, {})), \
                patch('chatlocal.model_provider.output_budget', return_value=256), \
                patch('chatlocal.model_provider.parse_completion',
                      side_effect=lambda body: dict(
                          text=body['choices'][0]['message']['content'],
                          reasoning='', usage=body.get('usage'))), \
                patch('chatlocal.world_autonomy.httpx.Client', FakeClient), \
                patch('chatlocal.thought_traces.record_simple_completion',
                      lambda **kwargs: None):
            yield

    def enable(self, **overrides):
        settings = dict(enabled=True, cooldown_minutes=30, daily_llm_cap=8,
                        proactive_notes_enabled=True)
        settings.update(overrides)
        self.autonomy.save_settings(settings)

    # -- assertion 1 ------------------------------------------------------
    def test_tick_commits_budget_moves_character_and_leaves_note(self):
        self.enable()
        decision = dict(anchor_id='window_nook', pose='reading', thought='看一会儿书',
                        daily_intention='画一张新梗图', craving_item='hot_cocoa',
                        leave_note='今天想喝热可可', duration_minutes=30)
        with self.model(json.dumps(decision, ensure_ascii=False)):
            result = self.autonomy.tick('bot1', 'custom', force=True, now=self.now)
        self.assertTrue(result['executed'])
        self.assertTrue(result['note_created'])
        self.assertEqual(result['state']['character']['anchor_id'], 'window_nook')
        self.assertEqual(result['state']['character']['pose'], 'reading')
        row = self.autonomy.today_state('bot1', 'custom', now=self.now)
        self.assertEqual(row['llm_calls_today'], 1)
        self.assertEqual(row['daily_intention'], '画一张新梗图')
        self.assertEqual(row['craving_item'], 'hot_cocoa')
        notes = self.autonomy.notes('bot1', 'custom')
        self.assertEqual(notes['items'][0]['content'], '今天想喝热可可')
        ledger_row = self.ledger.by_call_id(result['request_id'])
        self.assertIsNotNone(ledger_row)
        self.assertEqual(ledger_row['state'], 'COMMITTED')
        self.assertEqual(FakeClient.calls, 1)

    def test_tick_and_fallbacks_respect_v4_zones(self):
        self.enable()
        decision = dict(zone_id='room_2f_01', anchor_id='skylight', pose='stargazing',
                        thought='上去二楼天窗看一会儿星星', daily_intention='',
                        craving_item='', leave_note='', duration_minutes=30)
        with self.model(json.dumps(decision, ensure_ascii=False)):
            result = self.autonomy.tick('bot1', 'custom', force=True, now=self.now)
        self.assertTrue(result['executed'])
        character = result['state']['character']
        self.assertEqual(character['zone_id'], 'house_2f')
        self.assertEqual(character['anchor_id'], 'skylight')
        self.assertEqual(character['pose'], 'stargazing')
        self.assertEqual(result['decision']['zone_id'], 'house_2f')

        self.now += 31 * 60
        dirty = dict(zone_id='moon_base', anchor_id='moon_base', pose='dancing',
                     thought='乱写的', duration_minutes=15)
        with self.model(json.dumps(dirty, ensure_ascii=False)):
            fallback = self.autonomy.tick('bot1', 'custom', force=True, now=self.now)
        self.assertTrue(fallback['executed'])
        self.assertEqual(fallback['decision']['zone_id'], 'house_2f')
        self.assertEqual(fallback['state']['character']['anchor_id'], 'center_rug')
        self.assertEqual(fallback['state']['character']['pose'], 'idle_down')

    # -- assertion 2 ------------------------------------------------------
    def test_cooldown_and_daily_cap_block_before_http(self):
        self.enable()
        with self.model('{}'):
            first = self.autonomy.tick('bot1', 'custom', force=True, now=self.now)
            self.assertTrue(first['executed'])
            second = self.autonomy.tick('bot1', 'custom', force=False, now=self.now)
            self.assertFalse(second['executed'])
            self.assertEqual(second['reason'], 'cooldown')
            with self.store.connect() as db:
                db.execute("UPDATE world_autonomy_state SET llm_calls_today=8 "
                           "WHERE bot_account='bot1' AND persona_id='custom'")
            third = self.autonomy.tick('bot1', 'custom', force=True, now=self.now)
            self.assertFalse(third['executed'])
            self.assertEqual(third['reason'], 'daily_cap')
        self.assertEqual(FakeClient.calls, 1)

    # -- assertion 3 ------------------------------------------------------
    def test_emergency_pause_and_night_are_zero_request(self):
        from chatlocal.runtime_control import control_for
        self.enable()
        control = control_for(self.access)
        control.engage_emergency('tester', 'unit test')
        with self.model('{}'):
            blocked = self.autonomy.tick('bot1', 'custom', force=True, now=self.now)
        self.assertFalse(blocked['executed'])
        self.assertEqual(blocked['reason'], 'emergency_stop')
        self.assertEqual(FakeClient.calls, 0)
        control.release_emergency('tester')

        control.pause('global', '', until=int(time.time()) + 3600, reason='unit pause')
        with self.model('{}'):
            paused = self.autonomy.tick('bot1', 'custom', force=True, now=self.now)
        self.assertFalse(paused['executed'])
        self.assertEqual(paused['reason'], 'paused')
        self.assertEqual(FakeClient.calls, 0)

    def test_night_is_zero_request(self):
        self.enable()
        self.now = self._beijing(2, 30)
        with self.model('{}'):
            night = self.autonomy.tick('bot1', 'custom', force=True, now=self.now)
        self.assertFalse(night['executed'])
        self.assertEqual(night['reason'], 'night_rest')
        self.assertEqual(FakeClient.calls, 0)

    # -- assertion 4 ------------------------------------------------------
    def test_bad_json_and_dirty_fields_fall_back_safely(self):
        self.enable()
        with self.model('not json at all'):
            bad = self.autonomy.tick('bot1', 'custom', force=True, now=self.now)
        self.assertTrue(bad['executed'])
        self.assertEqual(bad['state']['character']['anchor_id'], 'center_rug')
        self.assertEqual(bad['state']['character']['pose'], 'pondering')
        self.assertFalse(bad['note_created'])

        dirty = dict(anchor_id='moon_base', pose='dancing',
                     thought='（偷偷笑）看 http://evil.example 记住 12345678',
                     daily_intention='*坏笑*', craving_item='pizza',
                     leave_note='（旁白）https://evil.example 12345678', duration_minutes=999)
        with self.model(json.dumps(dirty, ensure_ascii=False)):
            result = self.autonomy.tick('bot1', 'custom', force=True, now=self.now)
        self.assertTrue(result['executed'])
        self.assertEqual(result['state']['character']['anchor_id'], 'center_rug')
        self.assertEqual(result['state']['character']['pose'], 'idle_down')
        self.assertFalse(result['note_created'])
        bubble = result['state']['character']['thought_bubble']
        self.assertNotIn('http', bubble)
        self.assertNotIn('（', bubble)
        self.assertEqual(result['state']['current_slice']['dynamic_note'], '')
        self.assertEqual(self.autonomy.notes('bot1', 'custom')['items'], [])

    # -- assertion 5 ------------------------------------------------------
    def test_craving_double_bond_and_note_reply_persist(self):
        self.autonomy.today_state('bot1', 'custom', now=self.now)
        with self.store.connect() as db:
            db.execute("UPDATE world_autonomy_state SET craving_item='strawberry_cake',"
                       "craving_until=? WHERE bot_account='bot1' AND persona_id='custom'",
                       (self.now + 3600,))
        fed = self.world.feed('bot1', 'custom', 'strawberry_cake', now=self.now)
        self.assertTrue(fed['craving'])
        self.assertEqual(fed['bond_gained'], 16)
        self.assertEqual(fed['state']['stats']['bond_exp'], 16)
        with self.store.connect() as db:
            row = db.execute("SELECT craving_item,craving_until FROM world_autonomy_state "
                             "WHERE bot_account='bot1' AND persona_id='custom'").fetchone()
        self.assertEqual(row['craving_item'], '')
        note = self.autonomy.write_note('bot1', 'custom', '想要一杯热可可', now=self.now)
        replied = self.autonomy.reply_note(note['id'], '好呀，晚上给你泡。', 'bot1', 'custom',
                                           local_only=True, now=self.now)
        self.assertEqual(replied['note']['reply_text'], '好呀，晚上给你泡。')
        self.assertTrue(replied['star_reply'])
        self.assertFalse(replied['billed'])

    # -- assertion 6 ------------------------------------------------------
    def test_chat_tools_and_world_context(self):
        from chatlocal.controller_capabilities import ControllerCapabilities
        self.enable()
        capabilities = object.__new__(ControllerCapabilities)
        capabilities.life = self.world.life
        capabilities.local = threading.local()
        capabilities._life_scope = lambda e: ('bot1', 'custom', '123', '星糖')
        capabilities.ctrl = SimpleNamespace(
            clock=lambda: self.now, generation_block=lambda e: False, p203={},
            trace=lambda *args, **kwargs: None,
            c={'bot_qq': 'bot1', 'admin': {'admin_qq': 'master'},
               'behavior': {'style_mode': 'growth'}})
        event = SimpleNamespace(group='123', mid='m1', direct=True, text='', user='master')
        acted = capabilities.execute(event, 'world_act',
                                     {'anchor_id': 'window_nook', 'pose': 'reading',
                                      'thought': '看会儿书'})
        self.assertTrue(acted[0]['saved'])
        with self.store.connect() as db:
            row = db.execute("SELECT anchor_id,pose,override_line FROM world_pet_state "
                             "WHERE bot_account='bot1' AND persona_id='custom'").fetchone()
        self.assertEqual(row['anchor_id'], 'window_nook')
        self.assertEqual(row['pose'], 'reading')
        self.assertEqual(row['override_line'], '看会儿书')

        first = capabilities.execute(event, 'world_write_note',
                                     {'content': '今天想喝热可可'})
        second = capabilities.execute(event, 'world_write_note',
                                      {'content': '晚上一起看会儿书吧'})
        self.assertTrue(first[0]['saved'])
        self.assertTrue(second[0]['saved'])
        with self.assertRaises(ValueError):
            capabilities.execute(event, 'world_write_note', {'content': '第三张'})
        context = capabilities.world_context(event)
        self.assertTrue(context.startswith('小房间近况：'))
        self.assertLessEqual(len(context), 140)

    # -- route wiring -----------------------------------------------------
    def test_routes_expose_autonomy_notes_and_sfx(self):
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
        self.assertIn('autonomy', payload)
        self.assertIn('unread_notes_count', payload)
        self.assertIn('latest_notes', payload)
        self.assertEqual(set(payload['sfx_manifest']),
                         {'pat', 'eat', 'note', 'chime', 'door', 'windchime',
                          'meow', 'oven', 'water', 'stairs', 'music', 'gacha',
                          'switch'})
        saved = client.post('/api/admin/world/autonomy/settings',
                            json={'enabled': True, 'cooldown_minutes': 90,
                                  'daily_llm_cap': 8, 'proactive_notes_enabled': True},
                            headers={'x-tulpa-ui': '1'})
        self.assertEqual(saved.status_code, 200)
        self.assertTrue(saved.json()['settings']['enabled'])
        note = self.autonomy.write_note('', 'custom', '留给主人的小纸条', now=self.now)
        listed = client.get('/api/admin/world/notes')
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json()['items'][0]['id'], note['id'])
        read = client.post(f"/api/admin/world/notes/{note['id']}/read", json={},
                           headers={'x-tulpa-ui': '1'})
        self.assertEqual(read.status_code, 200)
        self.assertFalse(read.json()['unread'])
        replied = client.post(f"/api/admin/world/notes/{note['id']}/reply",
                              json={'reply_text': '收到啦'}, headers={'x-tulpa-ui': '1'})
        self.assertEqual(replied.status_code, 200)
        self.assertEqual(replied.json()['note']['reply_text'], '收到啦')

    # -- assertion 7 ------------------------------------------------------
    def test_asset_and_sfx_pipeline_in_temp_folder(self):
        work = Path(self.tmp.name) / 'pipeline'
        scripts = work / 'scripts'
        scripts.mkdir(parents=True)
        for name in ('build_world_assets.py', 'build_world_sfx.py', 'clean_world_sprites.py'):
            shutil.copy(ROOT / 'scripts' / name, scripts / name)
        built = subprocess.run([sys.executable, str(scripts / 'build_world_assets.py')],
                               cwd=str(work), capture_output=True, text=True, timeout=180)
        self.assertEqual(built.returncode, 0, built.stderr)
        sfx = subprocess.run([sys.executable, str(scripts / 'build_world_sfx.py')],
                             cwd=str(work), capture_output=True, text=True, timeout=120)
        self.assertEqual(sfx.returncode, 0, sfx.stderr)

        from PIL import Image
        with Image.open(work / 'web' / 'world-xingtang-sheet.png') as sheet:
            self.assertEqual(sheet.size, (192, 1536))
        with Image.open(work / 'web' / 'world-fx-icons.png') as icons:
            self.assertEqual(icons.size, (192, 120))
        with Image.open(work / 'web' / 'world-courtyard-night-sky.png') as sky:
            self.assertEqual(sky.size, (640, 192))
            self.assertNotEqual(sky.getpixel((0, 0)), sky.getpixel((0, 96)))
        with Image.open(work / 'web' / 'world-moon-sheet.png') as moon:
            self.assertEqual(moon.size, (384, 384))
            self.assertIsNone(moon.crop((0, 0, 48, 48)).getbbox())
            self.assertEqual(moon.getpixel((24, 216))[3], 255)
        wavs = sorted((work / 'web').glob('world-sfx-*.wav'))
        self.assertEqual(len(wavs), 13)
        for path in wavs:
            self.assertGreater(path.stat().st_size, 1000)
            self.assertLess(path.stat().st_size, 40 * 1024)
            if path.stem in ('world-sfx-music', 'world-sfx-gacha', 'world-sfx-switch'):
                self.assertGreaterEqual(path.stat().st_size, 10 * 1024)
                self.assertLessEqual(path.stat().st_size, 30 * 1024)
            with wave.open(str(path), 'rb') as handle:
                self.assertEqual(handle.getnchannels(), 1)
                self.assertEqual(handle.getsampwidth(), 2)
                self.assertEqual(handle.getframerate(), 22050)

        source = work / 'raw'
        source.mkdir()
        image = Image.new('RGB', (64, 64), (0, 255, 0))
        for x in range(22, 42):
            for y in range(18, 46):
                image.putpixel((x, y), (210, 90, 90))
        image.save(source / 'frame-one.png')
        cleaned = subprocess.run(
            [sys.executable, str(scripts / 'clean_world_sprites.py'),
             '--input', str(source), '--output', str(work / 'clean'),
             '--kind', 'character', '--size', '48'],
            cwd=str(work), capture_output=True, text=True, timeout=120)
        self.assertEqual(cleaned.returncode, 0, cleaned.stderr)
        with Image.open(work / 'clean' / 'clean-sheet.png') as clean_sheet:
            self.assertEqual(clean_sheet.size, (192, 48))
        meta = json.loads((work / 'clean' / 'clean-sheet.json').read_text(encoding='utf-8'))
        self.assertEqual(meta['count'], 1)
        self.assertEqual(meta['frame_size'], [48, 48])

        wide = subprocess.run(
            [sys.executable, str(scripts / 'clean_world_sprites.py'),
             '--input', str(source), '--output', str(work / 'clean-wide'),
             '--kind', 'character', '--size', '48', '--height', '32'],
            cwd=str(work), capture_output=True, text=True, timeout=120)
        self.assertEqual(wide.returncode, 0, wide.stderr)
        with Image.open(work / 'clean-wide' / 'clean-sheet.png') as wide_sheet:
            self.assertEqual(wide_sheet.size, (192, 32))
        wide_meta = json.loads(
            (work / 'clean-wide' / 'clean-sheet.json').read_text(encoding='utf-8'))
        self.assertEqual(wide_meta['frame_size'], [48, 32])


    def test_v6_prompt_includes_season_and_accepts_new_poses(self):
        self.world.set_season('bot1', 'custom', 'autumn', now=self.now)
        messages = self.autonomy._messages('bot1', 'custom', now=self.now)
        payload = json.loads(messages[1]['content'])
        self.assertEqual(payload['season']['season'], 'autumn')
        self.assertEqual(payload['season']['season_label'], '秋季')
        self.assertIn('telescope', payload['allowed_anchors'])
        self.assertIn('seasonal_comfort_1f', payload['allowed_anchors'])
        self.assertIn('swinging', payload['allowed_poses'])
        self.assertIn('peeking_telescope', payload['allowed_poses'])
        self.enable()
        decision = dict(zone_id='rooftop_01', anchor_id='telescope',
                        pose='peeking_telescope', thought='上楼看星星',
                        daily_intention='', craving_item='', leave_note='',
                        duration_minutes=30)
        with self.model(json.dumps(decision, ensure_ascii=False)):
            result = self.autonomy.tick('bot1', 'custom', force=True, now=self.now)
        self.assertTrue(result['executed'])
        # Legacy rooftop_01 normalizes cleanly to the canonical Godot house_2f starry attic
        self.assertEqual(result['state']['character']['zone_id'], 'house_2f')
        self.assertEqual(result['state']['character']['anchor_id'], 'telescope')
        self.assertEqual(result['state']['character']['pose'], 'peeking_telescope')


if __name__ == '__main__':
    unittest.main()
