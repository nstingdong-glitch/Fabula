"""Offline unit tests for real-world weather, live world context, and group chat sync."""
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'controller'))

from chatlocal import config as cfg  # noqa: E402
from chatlocal.controller_capabilities import ControllerCapabilities, WORLD_TOOL_NAMES  # noqa: E402
from chatlocal.life_schedule import TZ_SHANGHAI  # noqa: E402
from chatlocal.world import World, resolve_world_item  # noqa: E402
from chatlocal.world_autonomy import WorldAutonomy  # noqa: E402
from chatlocal.world_weather import WorldWeather, map_wmo_weather  # noqa: E402


class WorldWeatherAndGroupSyncTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='fabula-weather-')
        self.addCleanup(self.tmp.cleanup)
        self.old_data, self.old_root = cfg.DATA, cfg.ROOT
        cfg.DATA = cfg.ROOT = Path(self.tmp.name)
        self.addCleanup(lambda: setattr(cfg, 'DATA', self.old_data) or setattr(cfg, 'ROOT', self.old_root))
        from chatlocal.store import Store
        self.store = Store(Path(self.tmp.name) / 'test.sqlite3')
        self.now = datetime(2026, 11, 20, 15, 10, tzinfo=TZ_SHANGHAI).timestamp()
        self.world = World(self.store, clock=lambda: self.now)
        self.autonomy = WorldAutonomy(self.store, self.world, clock=lambda: self.now)

    def test_wmo_mapping_and_city_weather_sync(self):
        self.assertEqual(map_wmo_weather(0), ('sunny', '晴朗'))
        self.assertEqual(map_wmo_weather(63), ('rainy', '小到中雨'))
        self.assertEqual(map_wmo_weather(73), ('snowy', '降雪'))
        self.assertEqual(map_wmo_weather(95), ('stormy', '雷雨'))

        calls = []

        def fake_fetcher(kind, params):
            calls.append((kind, params))
            if kind == 'geo':
                return {'results': [{'name': '札幌', 'latitude': 43.0621, 'longitude': 141.3544}]}
            return {
                'current': {
                    'temperature_2m': 4.2,
                    'apparent_temperature': 1.5,
                    'relative_humidity_2m': 78,
                    'wind_speed_10m': 14.0,
                    'weather_code': 63,
                    'is_day': 1,
                }
            }

        weather = WorldWeather(self.store, clock=lambda: self.now,
                               fetcher=fake_fetcher, allow_background=False)
        snap = weather.save_settings({'city_name': '上海', 'enabled': True, 'refresh_now': True})
        self.assertEqual(snap['city_name'], '上海')
        self.assertEqual(snap['condition'], 'rainy')
        self.assertEqual(snap['condition_label'], '小到中雨')
        self.assertAlmostEqual(snap['temperature_c'], 4.2, places=1)
        self.assertEqual(len(calls), 1)

        # Within TTL refresh(force=False) reuses SQLite cache without fetching
        weather.refresh(force=False)
        self.assertEqual(len(calls), 1)

        # Custom city falls back to geocoding
        snap2 = weather.save_settings({'city_name': '札幌'})
        self.assertEqual(snap2['city_name'], '札幌')
        self.assertEqual(len(calls), 3)
        self.assertIn('外面札幌小到中雨4℃', WorldWeather.describe_brief(snap2))

    def test_weather_offline_fallback_never_crashes(self):
        def failing_fetcher(kind, params):
            raise OSError('network unreachable')

        weather = WorldWeather(self.store, clock=lambda: self.now,
                               fetcher=failing_fetcher, allow_background=False)
        snap = weather.refresh(force=True)
        self.assertEqual(snap['condition'], 'sunny')
        self.assertIn('离线', snap['condition_label'])
        self.assertIn('network unreachable', snap['error'])

    def test_group_feed_interact_poke_and_live_context(self):
        self.assertEqual(resolve_world_item('珍珠奶茶'), 'black_tea')
        self.assertEqual(resolve_world_item('抹茶蛋糕'), 'strawberry_cake')

        # Autonomy disabled must NOT blind world_context to live room state
        self.autonomy.save_settings({'enabled': False})
        self.autonomy.today_state('bot1', 'custom', now=self.now)
        with self.store.connect() as db:
            db.execute("UPDATE world_autonomy_state SET craving_item='strawberry_cake',"
                       "craving_until=? WHERE bot_account='bot1' AND persona_id='custom'",
                       (self.now + 3600,))

        from chatlocal.mcp_access import MCPAccess
        capabilities = object.__new__(ControllerCapabilities)
        capabilities.life = self.world.life
        capabilities.base = SimpleNamespace(access=MCPAccess(self.store))
        capabilities.local = __import__('threading').local()
        capabilities._life_scope = lambda e: ('bot1', 'custom', '123', '星糖')
        traces = []
        capabilities.ctrl = SimpleNamespace(
            clock=lambda: self.now, generation_block=lambda e: False, p203={},
            capabilities=capabilities,
            history={'123': []}, mutex=__import__('threading').RLock(),
            group_notices={'123': __import__('collections').deque(maxlen=12)},
            trace=lambda *args, **kwargs: traces.append((args, kwargs)),
            c={'bot_qq': 'bot1', 'admin': {'admin_qq': 'master'},
               'behavior': {'style_mode': 'growth'}})

        # Tools & intent detection cover group feeding, affection, "what are you doing", weather
        for prompt in ('@星糖 给你吃一块草莓蛋糕', '@星糖 摸摸头', '@星糖 你现在在干嘛呀', '@星糖 外面冷不冷'):
            ev = SimpleNamespace(group='123', mid='m1', direct=True, text=prompt, user='friend_1')
            names = {t['function']['name'] for t in capabilities.tools_for_turn(ev, prompt)}
            self.assertEqual(names, WORLD_TOOL_NAMES)

        # Group member feeds craving snack -> syncs into World with 2x bond
        feed_ev = SimpleNamespace(group='123', mid='m2', direct=True,
                                  text='请你吃草莓蛋糕', user='friend_1')
        fed_res, _ = capabilities.execute(feed_ev, 'world_feed',
                                          {'item_id': 'strawberry_cake', 'food_name': '草莓奶油蛋糕'})
        self.assertTrue(fed_res['saved'])
        self.assertTrue(fed_res['accepted'])
        self.assertTrue(fed_res['craving'])
        self.assertEqual(fed_res['bond_gained'], 16)

        # Group member pats head -> syncs into World interact & bond
        pat_ev = SimpleNamespace(group='123', mid='m3', direct=True,
                                 text='摸摸头', user='friend_1')
        pat_res, _ = capabilities.execute(pat_ev, 'world_interact', {'part': 'head'})
        self.assertTrue(pat_res['saved'])
        self.assertEqual(pat_res['bond_gained'], 3)
        self.assertEqual(self.world.snapshot('bot1', 'custom', now=self.now)['stats']['bond_exp'], 19)

        # QQ poke notice updates World after cooldown elapses
        self.now += 20
        poke_res = capabilities.observe_world_poke(group='123', actor_qq='master')
        self.assertIsNotNone(poke_res)
        self.assertEqual(poke_res['interaction']['bond_gained'], 3)
        self.assertEqual(self.world.snapshot('bot1', 'custom', now=self.now)['stats']['bond_exp'], 22)

        # Live world_context reports real derived state even when autonomy auto-tick is off
        weather = WorldWeather(self.store, clock=lambda: self.now,
                               fetcher=lambda kind, p: {'current': {'temperature_2m': 16.0, 'weather_code': 61, 'is_day': 1}},
                               allow_background=False)
        weather.save_settings({'city_name': '杭州', 'enabled': True, 'refresh_now': True})
        ask_ev = SimpleNamespace(group='123', mid='m4', direct=True, text='星糖在干嘛呢', user='friend_1')
        ctx = capabilities.world_context(ask_ev)
        self.assertTrue(ctx.startswith('小房间近况：'))
        self.assertLessEqual(len(ctx), 140)
        self.assertIn('杭州', ctx)
        self.assertTrue('互动' in ctx or '房间' in ctx or '戳' in ctx)

    def test_dialogue_executes_world_tools_without_bad_tool_arguments(self):
        import json as _json
        import research
        from chatlocal.mcp_access import MCPAccess

        capabilities = object.__new__(ControllerCapabilities)
        capabilities.life = self.world.life
        capabilities.base = SimpleNamespace(access=MCPAccess(self.store))
        capabilities.local = __import__('threading').local()
        capabilities._life_scope = lambda e: ('100000000', '做你自己', '100000002', '星糖')
        traces = []

        rounds = []

        def fake_model_call(ev, messages, tools=None, stage='chat', reply_kind=None):
            rounds.append(dict(stage=stage, tool_names=[t['function']['name'] for t in (tools or [])],
                               messages=messages))
            if len(rounds) == 1:
                return dict(
                    attempt=1,
                    text='',
                    calls=[dict(
                        id='call_world_act_1',
                        function=dict(
                            name='world_act',
                            arguments=_json.dumps({
                                'zone_id': 'room_2f_01',
                                'anchor_id': 'skylight',
                                'pose': 'stargazing',
                                'thought': '主人来找我啦，先从天窗边探出头回答',
                            }, ensure_ascii=False),
                        ),
                    )],
                    metrics=dict(assistant_message=dict(role='assistant', content='')),
                )
            return dict(
                attempt=2,
                text=_json.dumps({
                    'kind': 'chat',
                    'text': '我正趴在二楼天窗边看星星呢，听见你叫我啦。',
                    'evidence': 'supported',
                    'playful': True,
                }, ensure_ascii=False),
                calls=[],
                visible_evidence=[],
                metrics=dict(assistant_message=dict(role='assistant', content='')),
            )

        ctrl = SimpleNamespace(
            clock=lambda: self.now,
            generation_block=lambda e: False,
            event_expired=lambda e: False,
            c={
                'bot_qq': '100000000',
                'admin': {'admin_qq': 'master'},
                'behavior': {'style_mode': 'growth'},
                'search': {'enabled': False, 'max_model_rounds': 4, 'max_tool_calls': 4},
                'model': {'max_payload_bytes': 120000, 'max_input_tokens': 32000},
            },
            p203={},
            capabilities=capabilities,
            searcher=None,
            closure=None,
            audit=SimpleNamespace(write=lambda *a, **kw: None),
            trace=lambda *args, **kwargs: traces.append((args, kwargs)),
            persona_display_name=lambda: '星糖',
            prepare_model_messages=lambda ev, msgs, tls=None, stg='chat': msgs,
            _model_call=fake_model_call,
        )
        capabilities.ctrl = ctrl
        ev = SimpleNamespace(group='100000002', user='master', mid='m_ask',
                             text='星糖，你现在在干嘛', direct=True,
                             model_calls_remaining=4)
        dlg = research.Dialogue(ctrl, ev, [
            {'role': 'system', 'content': '你是星糖。\n小房间近况：在二楼卧室的星空天窗看星星'},
            {'role': 'user', 'content': '星糖，你现在在干嘛'},
        ])
        reply = dlg.run()
        self.assertEqual(len(rounds), 2)
        self.assertIn('world_act', rounds[0]['tool_names'])
        self.assertEqual(reply['text'], '我正趴在二楼天窗边看星星呢，听见你叫我啦。')
        self.assertNotEqual(reply.get('reply_origin'), 'local_error')
        tool_msgs = [m for m in rounds[1]['messages'] if m.get('role') == 'tool']
        self.assertTrue(tool_msgs)
        self.assertIn('"saved":true', tool_msgs[0]['content'])


    def test_v4_group_tools_accept_new_zones_and_items(self):
        from chatlocal.mcp_access import MCPAccess
        capabilities = object.__new__(ControllerCapabilities)
        capabilities.life = self.world.life
        capabilities.base = SimpleNamespace(access=MCPAccess(self.store))
        capabilities.local = __import__('threading').local()
        capabilities._life_scope = lambda e: ('bot1', 'custom', '123', '星糖')
        traces = []
        capabilities.ctrl = SimpleNamespace(
            clock=lambda: self.now, generation_block=lambda e: False, p203={},
            trace=lambda *args, **kwargs: traces.append((args, kwargs)),
            c={'bot_qq': 'bot1', 'admin': {'admin_qq': 'master'},
               'behavior': {'style_mode': 'growth'}})
        event = SimpleNamespace(group='123', mid='m9', direct=True,
                                text='去二楼天窗看星星', user='friend_1')
        acted = capabilities.execute(event, 'world_act',
                                     {'zone_id': 'room_2f_01', 'anchor_id': 'skylight',
                                      'pose': 'stargazing', 'thought': '上楼看星星'})
        self.assertTrue(acted[0]['saved'])
        self.assertEqual(acted[0]['zone_id'], 'house_2f')
        with self.store.connect() as db:
            row = db.execute("SELECT zone_id,anchor_id,pose FROM world_pet_state "
                             "WHERE bot_account='bot1' AND persona_id='custom'").fetchone()
        self.assertEqual(row['zone_id'], 'house_2f')
        self.assertEqual(row['anchor_id'], 'skylight')
        self.assertEqual(row['pose'], 'stargazing')
        fed = capabilities.execute(event, 'world_feed',
                                   {'item_id': 'strawberry_pie',
                                    'food_name': '现烤草莓派'})
        self.assertTrue(fed[0]['saved'])
        self.assertTrue(fed[0]['accepted'])
        self.assertEqual(fed[0]['item_id'], 'strawberry_pie')
        tea = capabilities.execute(event, 'world_feed',
                                   {'item_id': '', 'food_name': '桂花乌龙茶'})
        self.assertTrue(tea[0]['saved'])
        self.assertEqual(tea[0]['item_id'], 'osmanthus_tea')


if __name__ == '__main__':
    unittest.main()
