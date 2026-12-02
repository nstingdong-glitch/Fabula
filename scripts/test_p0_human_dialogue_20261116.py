"""Regression & behavior verification for Fabula P0 human-dialogue upgrade."""
import collections
import contextlib
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / 'controller'):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import controller as ctrl_mod
import dialogue_style
import research
import style_guard
from chatlocal.closure import BOT_CHAIN_LIMIT, BOT_DIRECT_TRIGGERS, Closure, is_likely_bot_name
from chatlocal.controller_capabilities import ControllerCapabilities
from chatlocal.controller_managed import ManagedController
from chatlocal.personal_growth import PersonalGrowth, initialize as init_growth_schema


class TempStore:
    def __init__(self, path):
        self.path = path

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()


class DummyLedger:
    def window(self, *_args, **_kw):
        return {}


class FakeAccess:
    def __init__(self, path):
        self.path = path

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()


class P0BotIsolationAndThrottleTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.now = 1800000000.0
        self.access = FakeAccess(self.root / 'access.sqlite3')
        self.closure = Closure(self.access, DummyLedger(), clock=lambda: self.now)
        self.closure.save_bot_target({'group_id': '100000002', 'qq': '100000006', 'enabled': True, 'revision': 0})

    def tearDown(self):
        self.temp.cleanup()

    def test_native_reply_throttled_and_chain_capped_for_bots(self):
        self.assertIn('native_reply', BOT_DIRECT_TRIGGERS)
        self.assertEqual(BOT_CHAIN_LIMIT, 3)

        def decide_bot(mid, trigger, *, direct=True):
            raw = {
                'post_type': 'message', 'message_type': 'group', 'group_id': 100000002,
                'user_id': 100000006, 'self_id': 100000000, 'message_id': mid,
                'sender': {'nickname': '大肥鱼与gemini'}, 'message': [{'type': 'text', 'data': {'text': 'hello'}}],
            }
            rid, dup = self.closure.begin(raw, admin='100000001', allowed_groups=['100000002'])
            self.assertFalse(dup)
            ev = SimpleNamespace(
                record_id=rid, group='100000002', user='100000006', mid=mid,
                direct=direct, bypass_probability=False, topic=False, trigger=trigger,
            )
            res = self.closure.decide(ev, ctrl_mod.random.Random(1))
            if res['allowed']:
                self.closure.settle(rid, 'sent', segments=[{'state': 'sent', 'text': '短吐槽一句'}], response='短吐槽一句')
            return res

        first = decide_bot('m1', 'native_reply', direct=True)
        self.assertTrue(first['allowed'])
        self.now += 15
        second = decide_bot('m2', 'native_reply', direct=True)
        self.assertFalse(second['allowed'])
        self.assertEqual(second['decision_reason'], 'bot_direct_throttle')

    def test_bot_name_heuristic_avoids_english_false_positives(self):
        self.assertTrue(is_likely_bot_name('AI长门九曜'))
        self.assertTrue(is_likely_bot_name('AI 想启动的大肥鱼'))
        self.assertTrue(is_likely_bot_name('[AI] 测试'))
        self.assertTrue(is_likely_bot_name('AIBot'))
        self.assertFalse(is_likely_bot_name('Alice'))
        self.assertFalse(is_likely_bot_name('Aiden'))
        self.assertFalse(is_likely_bot_name('新进小叮当'))

    def test_growth_feedback_excludes_bots_but_accepts_humans(self):
        chat_store = TempStore(self.root / 'chats.sqlite3')
        with chat_store.connect() as db:
            init_growth_schema(db)
        growth = PersonalGrowth(chat_store, clock=lambda: self.now, allowed=lambda b, g: True)
        growth.record_reply(
            '100000000', '100000002', 'turn1', '111', '测试',
            [{'state': 'sent', 'message_id': 'bot_msg_1', 'text': '好呀'}], persona='做你自己',
        )
        fake_ctrl = SimpleNamespace(
            c={'bot_qq': '100000000', 'behavior': {'style_mode': 'growth'}, 'admin': {'admin_qq': '100000001'}},
            closure=self.closure,
            personality_id='做你自己',
            clock=lambda: self.now,
            p203={},
        )
        fake_chat = SimpleNamespace(media=SimpleNamespace(library=SimpleNamespace()), access=None, actions=None)
        cap = ControllerCapabilities(None, fake_ctrl, fake_chat, None)
        cap.growth = growth
        cap.validate_media = lambda *_a, **_k: None
        cap.live_target = lambda *_a, **_k: None
        cap.guard = lambda *_a, **_k: None

        bot_event = ctrl_mod.Event('100000002', '100000006', 'b1', '太会说了喵，确实厉害', self.now, self.now, True, False, 0.0, reply_ids=('bot_msg_1',))
        bot_event.nickname = '大肥鱼与gemini'
        cap.observe(bot_event)

        ai_named_event = ctrl_mod.Event('100000002', '999888777', 'b2', '这句不错谢谢', self.now, self.now, True, False, 0.0, reply_ids=('bot_msg_1',))
        ai_named_event.nickname = 'AI小念'
        cap.observe(ai_named_event)

        human_event = ctrl_mod.Event('100000002', '100000001', 'h1', '这句挺自然的，不错', self.now, self.now, True, False, 0.0, reply_ids=('bot_msg_1',))
        human_event.nickname = '新进小叮当'
        cap.observe(human_event)

        with chat_store.connect() as db:
            rows = db.execute('SELECT source_id, text FROM growth_feedback').fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['source_id'], 'h1')


class P0StyleAndNaturalnessTest(unittest.TestCase):
    def test_cat_particle_and_role_hijack_and_referee_cleanup(self):
        a1 = style_guard.analyze('不是我摆烂喵')
        self.assertEqual(a1['text'], '不是我摆烂')
        self.assertIn('cat_particle', a1['local_labels'])

        a2 = style_guard.analyze('小猫喵喵叫可可爱爱')
        self.assertEqual(a2['text'], '小猫喵喵叫可可爱爱')

        a3 = style_guard.analyze('本小姐才没有认输，小念这波总结我盖章！喵～')
        self.assertIn('role_hijack_miss', a3['hard'])
        self.assertIn('referee_stamp', a3['hard'])

        final = style_guard.finalize('本蜗牛真的不是偷懒喵～')
        self.assertNotIn('本蜗牛', final)
        self.assertFalse(final.endswith('喵'))

    def test_repeated_clarify_and_meta_ai_leak_detected(self):
        single = dialogue_style.assess('你们说的是哪个平台呀？', '有人用了也秒封', [])
        self.assertEqual(single['issues'], [])

        repeated = dialogue_style.assess(
            '先告诉我到底是哪个平台嘛？',
            '环境太差怎么都没招',
            ['群友B你俩先说下是哪个平台呀', '不告诉我平台名我可没法查'],
        )
        self.assertIn('repeated_clarify', repeated['issues'])

        leak = dialogue_style.assess('所以是GLM内味儿，原来是一个厂里出来的同款芯片！', '小念也是glm啊', [])
        self.assertIn('meta_ai_leak', leak['issues'])

    def test_growth_enforce_strips_actions_and_naturalizes_errors(self):
        cfg = json.loads((ROOT / 'controller/config.example.json').read_text(encoding='utf-8'))
        cfg['behavior']['style_mode'] = 'growth'
        cfg['behavior']['style_check'] = 'enforce'
        event = ctrl_mod.Event('100000002', '100000001', 'm1', '你好', 1.0, 1.0, True, False, 0.0)
        formatted = research.format_reply(cfg, event, {'kind': 'chat', 'text': '（抱紧靠垫）才没有偷吃喵～'})
        self.assertNotIn('抱紧靠垫', formatted)
        self.assertFalse(formatted.endswith('喵'))
        self.assertNotIn('这次没查成', research.user_error_text('invalid_response'))

    def test_repair_style_enforces_clarify_and_strips_bot_contagion(self):
        cfg = json.loads((ROOT / 'controller/config.example.json').read_text(encoding='utf-8'))
        cfg['behavior']['style_mode'] = 'growth'
        cfg['behavior']['style_check'] = 'enforce'
        rewrites = []
        fake_ctrl = SimpleNamespace(
            c=cfg,
            audit=SimpleNamespace(write=lambda *a, **k: None),
            trace=lambda *a, **k: None,
            generation_block=lambda _e: False,
            prepare_model_messages=lambda _e, msgs, _t, _s: msgs,
            _model_call=lambda _e, msgs, _t, _s: (
                rewrites.append(msgs[-1]['content'])
                or {
                    'attempt': 2,
                    'text': json.dumps({'kind': 'chat', 'text': '算了不问平台啦，先听你们接着吐槽~', 'sources': [], 'evidence': 'insufficient', 'playful': True}, ensure_ascii=False),
                }
            ),
            persona_display_name=lambda: '星糖',
            history={},
        )
        ev = ctrl_mod.Event('100000002', '100000004', 'm9', '环境太差怎么都没招', 1.0, 1.0, False, False, 0.0)
        ev.model_calls_remaining = 1
        ev.recent_reply_texts = ['你们倒是先说下是哪个平台嘛？']
        dlg = research.Dialogue(fake_ctrl, ev, [{'role': 'system', 'content': 'sys'}, {'role': 'user', 'content': 'usr'}])
        out = dlg.repair_style({'kind': 'clarify', 'text': '先说一下是哪个平台呀喵～', 'attempt': 1})
        self.assertEqual(len(rewrites), 1)
        self.assertEqual(out['text'], '算了不问平台啦，先听你们接着吐槽~')


class P0ControllerHydrationAndTaggingTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.now = 1800000000.0
        self.cfg = json.loads((ROOT / 'controller/config.example.json').read_text(encoding='utf-8'))
        self.cfg.update(mode='observe', bot_qq='100000000', authorized_groups=['100000002'], reply_groups=['100000002'])
        self.cfg['admin']['admin_qq'] = '100000001'
        self.cfg['persona_path'] = ''

    def tearDown(self):
        self.temp.cleanup()

    def test_hydrate_history_restores_recent_group_messages_across_restart(self):
        chat_store = TempStore(self.root / 'chats.sqlite3')
        with chat_store.connect() as db:
            db.execute('''CREATE TABLE messages(
                id INTEGER PRIMARY KEY, dedup_key TEXT NOT NULL UNIQUE,
                platform TEXT NOT NULL, conversation_id TEXT NOT NULL, conversation TEXT NOT NULL,
                sender_id TEXT NOT NULL, sender TEXT NOT NULL, timestamp INTEGER NOT NULL,
                content TEXT NOT NULL, is_self INTEGER, source_id TEXT NOT NULL,
                conversation_type TEXT NOT NULL DEFAULT 'group', media_json TEXT NOT NULL DEFAULT '[]',
                reply_to TEXT, original_content TEXT)''')
            db.execute(
                'INSERT INTO messages(dedup_key,platform,conversation_id,conversation,sender_id,sender,timestamp,content,is_self,source_id,reply_to) '
                'VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                ('d1', 'qq', '100000000:group:100000002:persona:dragon_girl', 'g', '100000006', '大肥鱼与gemini',
                 int((self.now - 120) * 1000), '【💗小念】茶点费九五折', 0, 'm_bot', None),
            )
            db.execute(
                'INSERT INTO messages(dedup_key,platform,conversation_id,conversation,sender_id,sender,timestamp,content,is_self,source_id,reply_to) '
                'VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                ('d2', 'qq', '100000000:group:100000002:persona:dragon_girl', 'g', '100000001', '新进小叮当',
                 int((self.now - 60) * 1000), '刚聊到哪儿了？', 0, 'm_human', None),
            )

        store = ctrl_mod.Store(self.root / 'ctrl.sqlite3')
        audit = ctrl_mod.Audit(self.root)
        try:
            access = FakeAccess(self.root / 'access.sqlite3')
            closure = Closure(access, DummyLedger(), clock=lambda: self.now)
            closure.save_bot_target({'group_id': '100000002', 'qq': '100000006', 'enabled': True, 'revision': 0})

            c = ctrl_mod.Controller(
                self.cfg, store, audit, clock=lambda: self.now, persona='# 星糖\n你是星糖。', closure=closure,
            )
            c.capabilities = SimpleNamespace(
                memory=SimpleNamespace(store=chat_store, control=lambda: {'enabled': True}),
                context=lambda _e: {'sticker_opportunity': {}},
                recall=lambda _e: '',
                life_context=lambda _e: None,
                relationship_context=lambda _e: None,
                repair_context=lambda _e: None,
                memory_valid=lambda _e: True,
                filter_context=lambda _e, items: items,
            )
            loaded = c.hydrate_history()
            self.assertEqual(loaded, 2)
            self.assertEqual([x.mid for x in c.history['100000002']], ['m_bot', 'm_human'])

            ev = ctrl_mod.Event('100000002', '100000001', 'm_cur', '接上文聊聊', self.now, self.now, True, False, 0.0)
            ev.nickname = '新进小叮当'
            msgs, _ = c.messages(ev)
            user_payload = json.loads(msgs[1]['content'])
            by_id = {r['id']: r for r in user_payload['recent_messages']}
            self.assertTrue(by_id['m_bot'].get('is_bot'))
            self.assertFalse(bool(by_id['m_human'].get('is_bot')))
            self.assertIn('is_bot=true', msgs[0]['content'])
        finally:
            store.close()
            audit.close()

    def test_persona_card_and_settings_defaults_survive_persistence(self):
        card = (ROOT / 'chatlocal/prompts/mcp_chat/做你自己.md').read_text(encoding='utf-8')
        for keep in ('星糖', '腹黑', '少女伙伴', '绝不写括号动作', '绝不学群里其他 AI 的口癖'):
            self.assertIn(keep, card)
        for conflict in ('抱紧靠垫', '捏捏裙角', '呆毛晃了晃', '耳朵垂下来', '鼓起脸'):
            self.assertNotIn(conflict, card)
        body = dict(enabled=False, mode='observe', groups=[], reply_groups=[],
                    admin_qq='', cloud_approved=False, persona_id='', persona_binding='fixed')
        defaults = ManagedController.validate(body)
        self.assertEqual(defaults['style_check'], 'enforce')
        self.assertEqual(defaults['persona_core'], 'full')
        managed = object.__new__(ManagedController)
        managed.directory = self.root / 'managed'
        managed.config_path = managed.directory / 'settings.json'
        import threading
        managed.lock = threading.RLock()
        managed.start = Mock()
        managed.status = managed.configuration
        managed.save(body)
        managed.start.assert_called_once()
        persisted = json.loads(managed.config_path.read_text(encoding='utf-8'))
        for settings in (persisted, managed.configuration()):
            self.assertEqual(settings['style_check'], 'enforce')
            self.assertEqual(settings['persona_core'], 'full')
        selected = managed.save(dict(body, style_check='log', persona_core='core'))
        self.assertEqual(selected['style_check'], 'log')
        self.assertEqual(selected['persona_core'], 'core')


if __name__ == '__main__':
    unittest.main(verbosity=2)
