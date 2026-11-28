"""P2 regression tests: Heartflow rhythm, internal Thoughts continuity,
anti-cutoff/anti-busy_drop pacing, image caption debounce, and soft media recovery.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / 'controller') not in sys.path:
    sys.path.insert(0, str(ROOT / 'controller'))

import controller as ctrl_mod
import fish_policy as fp
import heartflow
from chatlocal.closure import Closure


def _base_cfg(bot_qq='100000000', group='100000002', admin_qq='100000001'):
    cfg = json.loads((ROOT / 'controller' / 'config.example.json').read_text('utf-8'))
    cfg['mode'] = 'live'
    cfg['cloud_processing_approved'] = True
    cfg['authorized_groups'] = [group]
    cfg['reply_groups'] = [group]
    cfg['bot_qq'] = bot_qq
    cfg['known_bot_ids'] = ['100000005']
    cfg['admin']['admin_qq'] = admin_qq
    cfg['admin']['presence_check'] = False
    cfg['admin']['tasks']['enabled'] = False
    cfg['stickers']['enabled'] = False
    cfg['disable_link_network'] = True
    cfg['behavior']['send_cooldown_seconds'] = 0.001
    cfg['behavior']['user_cooldown_seconds'] = 0.001
    cfg['behavior']['request_gap_seconds'] = 0.001
    cfg['behavior']['batch_seconds'] = 0.2
    cfg['behavior']['context_messages'] = 6
    cfg['behavior']['context_extended_messages'] = 14
    return cfg


class HeartflowAndThoughtsUnitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-p2-hf-'))
        self.store = ctrl_mod.Store(self.tmp / 'ctrl.sqlite3')
        self.now = [1_800_000_000.0]

    def tearDown(self):
        try:
            self.store.db.close()
        except Exception:
            pass

    def test_heartflow_momentum_decay_bot_dampening_and_restart_persistence(self):
        hf = heartflow.HeartflowTracker(self.store, clock=lambda: self.now[0])
        ev = SimpleNamespace(group='100000002', user='11111', nickname='阿明', mid='m1', text='今天群里真热闹呀', received=self.now[0], direct=False)
        snap0 = hf.observe_event(ev, is_bot=False, bot_qq='100000000', meme_hit=True)
        self.assertGreater(snap0['energy'], 0.25)

        # Reply lifts into focus mode + saves compact Chinese thought.
        ev.received = self.now[0]
        hf.record_reply(ev, [('msg1', '是呀，今天聊了好几轮了')],
                        thought='Admin tested upgrade.\n阿明吐槽群里很热闹，顺着打趣接一句')
        snap1 = hf.attention_context('100000002', now=self.now[0])
        self.assertEqual(snap1['mode'], 'focus')
        self.assertTrue(snap1['in_focus'])

        # Restart loads state cleanly.
        hf2 = heartflow.HeartflowTracker(self.store, clock=lambda: self.now[0] + 10.0)
        prompt = hf2.thoughts_prompt(SimpleNamespace(group='100000002', mid='m2'))
        self.assertIn('专注接话中', prompt)
        self.assertIn('阿明吐槽群里很热闹', prompt)
        self.assertLessEqual(len(prompt), 220)

        # Repeated bot chatter must dampen bursts and not keep energy elevated once focus expires.
        self.now[0] += 360.0
        for i in range(3):
            bot_ev = SimpleNamespace(group='100000002', user='100000005', nickname='晴晴', mid=f'b{i}', text='【✨ 双子】喵~？', received=self.now[0], direct=False)
            hf2.observe_event(bot_ev, is_bot=True, bot_qq='100000000')
        snap_bot = hf2.attention_context('100000002', now=self.now[0])
        self.assertEqual(snap_bot['mode'], 'lurk')
        self.assertGreaterEqual(snap_bot['bot_bursts'], 3)

    def test_lurk_notes_surface_only_unseen_skipped_events(self):
        hf = heartflow.HeartflowTracker(self.store, clock=lambda: self.now[0])
        skipped1 = SimpleNamespace(group='100000002', user='11111', nickname='群友B', mid='sk-1', text='[图片]', received=self.now[0])
        seen_in_ctx = SimpleNamespace(group='100000002', user='22222', nickname='夜子', mid='seen-1', text='这条已经在上下文里了', received=self.now[0] + 1)
        hf.record_skip(skipped1, 'busy_drop')
        hf.record_skip(seen_in_ctx, 'attention_observe')
        prompt = hf.thoughts_prompt(SimpleNamespace(group='100000002', mid='q1'), context_events=[seen_in_ctx])
        self.assertIn('群友B:[图片]', prompt)
        self.assertNotIn('这条已经在上下文里了', prompt)


class FishPolicyAttentionUpgradesTest(unittest.TestCase):
    def test_media_and_self_reaction_and_bot_exclusion(self):
        now = 1_800_000_000.0
        bot_qq = '100000000'
        known_bot = '100000005'

        # 1) Bare [图片] must not suffer 'short' -0.10 penalty; in focus mode gets media_share boost.
        img_ev = SimpleNamespace(
            group='100000002', user='11111', mid='img1', text='[图片]', received=now,
            image_refs=[{'url': 'https://example.com/a.png'}],
        )
        res_img = fp.attention(
            img_ev, [], bot_id=bot_qq, now=now,
            heartflow={'mode': 'focus', 'in_focus': True, 'last_bot_at': now - 15, 'last_bot_user': '11111', 'bot_bursts': 0},
        )
        self.assertNotIn('short', res_img['reasons'])
        self.assertIn('media_share', res_img['reasons'])
        self.assertEqual(res_img['action'], 'react')

        # 2) Short reaction right after bot reply triggers reaction_to_self instead of short skip.
        react_ev = SimpleNamespace(group='100000002', user='11111', mid='r1', text='何意味', received=now)
        res_react = fp.attention(
            react_ev, [], bot_id=bot_qq, now=now,
            heartflow={'mode': 'focus', 'in_focus': True, 'last_bot_at': now - 25, 'last_bot_user': '11111', 'bot_bursts': 0},
        )
        self.assertIn('reaction_to_self', res_react['reasons'])
        self.assertEqual(res_react['action'], 'react')

        # 3) Known bots don't inflate busy_group speaker count and get bot_speaker penalty.
        bot_hist = [SimpleNamespace(user=known_bot, mid=f'hb{i}', text='【✨ 双子】哈哈', received=now - 5) for i in range(4)]
        human_ev = SimpleNamespace(group='100000002', user='11111', mid='h1', text='这个插件好像挺顺滑的呀', received=now)
        res_hum = fp.attention(human_ev, bot_hist, bot_id=bot_qq, now=now, bot_qqs={known_bot}, meme_hit=True)
        self.assertNotIn('busy_group', res_hum['reasons'])
        self.assertIn('group_meme', res_hum['reasons'])

        bot_msg = SimpleNamespace(group='100000002', user=known_bot, mid='bm1', text='【✨ 双子】今天也是元气满满的一天呀！', received=now)
        res_bot = fp.attention(bot_msg, [], bot_id=bot_qq, now=now, bot_qqs={known_bot})
        self.assertIn('bot_speaker', res_bot['reasons'])
        self.assertIn(res_bot['action'], ('observe', 'ignore'))

        # 4) Calibrated anti-spam pacing: familiar users calling another bot, ordinary remarks,
        # bare lurk images, and 3-in-3m fatigue must stay quiet instead of replying every turn.
        other_call = SimpleNamespace(group='100000002', user='100000007', mid='oc1', text='介绍下你自己吧g宝', received=now)
        res_other = fp.attention(other_call, [], bot_id=bot_qq, now=now, relationship_factor=1.185)
        self.assertIn('other_addressed', res_other['reasons'])
        self.assertEqual(res_other['action'], 'ignore')

        ordinary_remark = SimpleNamespace(group='100000002', user='100000004', mid='or1', text='还有人用机翻看着就头疼', received=now)
        res_ord = fp.attention(ordinary_remark, [], bot_id=bot_qq, now=now, relationship_factor=1.185)
        self.assertIn(res_ord['action'], ('observe', 'ignore'))

        lurk_img = SimpleNamespace(group='100000002', user='100000007', mid='li1', text='[图片]', received=now,
                                   image_refs=[{'url': 'https://example.com/b.png'}])
        res_lurk_img = fp.attention(lurk_img, [], bot_id=bot_qq, now=now, relationship_factor=1.185,
                                    heartflow={'mode': 'lurk', 'in_focus': False, 'last_bot_at': 0, 'last_bot_user': '', 'bot_bursts': 0, 'recent_sends_3m': 0})
        self.assertIn(res_lurk_img['action'], ('observe', 'ignore'))

        fatigued = fp.attention(
            SimpleNamespace(group='100000002', user='100000007', mid='ft1', text='你们觉得这代显卡怎么样？', received=now),
            [], bot_id=bot_qq, now=now, relationship_factor=1.185,
            heartflow={'mode': 'focus', 'in_focus': True, 'last_bot_at': now - 20, 'last_bot_user': '100000004', 'bot_bursts': 0, 'recent_sends_3m': 3},
        )
        self.assertIn('talk_budget_cooling', fatigued['reasons'])
        self.assertIn(fatigued['action'], ('observe', 'ignore'))


class ControllerContinuityAndSoftMediaTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-p2-ctrl-'))
        self.store = ctrl_mod.Store(self.tmp / 'ctrl.sqlite3')
        self.audit = ctrl_mod.Audit(self.tmp / 'audit')

    def tearDown(self):
        try:
            self.store.db.close()
        except Exception:
            pass
        self.audit.close()

    def test_inflight_followup_image_not_busy_dropped_and_sent_segments_not_chopped(self):
        cfg = _base_cfg()
        now = [1_800_000_000.0]
        ctrl = ctrl_mod.Controller(cfg, self.store, self.audit, persona='# 角色\n你是星糖。', clock=lambda: now[0])
        ctrl.social.observe_group_master('100000002', True, note='ok')

        # Active pre-send generation: same user's image is queued (not busy_drop) and cancels pre-send active.
        active = ctrl_mod.Event('100000002', '11111', 'act-1', '好吧', now[0] - 3, now[0] - 3, True, False, 0)
        active.send_started = False
        ctrl.inflight.add('100000002')
        ctrl.active_events['100000002'] = active

        raw_img = {
            'post_type': 'message', 'message_type': 'group', 'group_id': 100000002,
            'user_id': 11111, 'self_id': 100000000, 'message_id': 'img-fu-1',
            'time': int(now[0]), 'sender': {'nickname': '小明'},
            'message': [{'type': 'image', 'data': {'url': 'https://example.com/meme.png'}}],
        }
        res = ctrl._ingest_impl(raw_img)
        self.assertEqual(res, 'inflight_queued')
        self.assertTrue(active.superseded)
        self.assertGreaterEqual(ctrl._batch_delay(ctrl.pending['100000002'][0]), 2.2)

        # Already-sending active event: follow-up must NOT chop remaining reply segments!
        active2 = ctrl_mod.Event('100000002', '11111', 'act-2', '那这个呢', now[0] - 2, now[0] - 2, True, False, 0)
        active2.send_started = True
        ctrl.active_events['100000002'] = active2
        raw_txt = {
            'post_type': 'message', 'message_type': 'group', 'group_id': 100000002,
            'user_id': 11111, 'self_id': 100000000, 'message_id': 'txt-fu-2',
            'time': int(now[0] + 1), 'sender': {'nickname': '小明'},
            'message': [{'type': 'text', 'data': {'text': '星糖，这张呢？'}}],
        }
        now[0] += 1.0
        res2 = ctrl._ingest_impl(raw_txt)
        self.assertEqual(res2, 'inflight_queued')
        self.assertFalse(active2.superseded)

    def test_continuation_accepts_human_reaction_but_not_bots(self):
        cfg = _base_cfg()
        now = [1_800_000_000.0]
        ctrl = ctrl_mod.Controller(cfg, self.store, self.audit, persona='# 角色\n你是星糖。', clock=lambda: now[0])
        ctrl.social.observe_group_master('100000002', True, note='ok')
        # Record a recent send by StarCandy to user 11111 (human) and 100000005 (known bot)
        sid_h = ctrl.store.new_send(ctrl_mod.digest('100000002'), ctrl_mod.digest('100000002:11111'), False, now[0] - 20)
        ctrl.store.sent(sid_h, 'bot-m1')
        sid_b = ctrl.store.new_send(ctrl_mod.digest('100000002'), ctrl_mod.digest('100000002:100000005'), False, now[0] - 20)
        ctrl.store.sent(sid_b, 'bot-m2')

        res_h = ctrl._ingest_impl({
            'post_type': 'message', 'message_type': 'group', 'group_id': 100000002,
            'user_id': 11111, 'self_id': 100000000, 'message_id': 'hm-react',
            'time': int(now[0]), 'sender': {'nickname': '小明'},
            'message': [{'type': 'text', 'data': {'text': '何意味'}}],
        })
        self.assertEqual(res_h, 'queued')
        self.assertEqual(ctrl.pending['100000002'][0].trigger, 'continuation')

        sid_ai = ctrl.store.new_send(ctrl_mod.digest('100000002'), ctrl_mod.digest('100000002:99887766'), False, now[0] - 20)
        ctrl.store.sent(sid_ai, 'b2')

        ctrl.pending.clear()
        res_known = ctrl._ingest_impl({
            'post_type': 'message', 'message_type': 'group', 'group_id': 100000002,
            'user_id': 100000005, 'self_id': 100000000, 'message_id': 'bt-react-1',
            'time': int(now[0] + 1), 'sender': {'nickname': '晴晴'},
            'message': [{'type': 'text', 'data': {'text': '何意味'}}],
        })
        self.assertEqual(res_known, 'self_or_known_bot')

        res_ai = ctrl._ingest_impl({
            'post_type': 'message', 'message_type': 'group', 'group_id': 100000002,
            'user_id': 99887766, 'self_id': 100000000, 'message_id': 'bt-react-2',
            'time': int(now[0] + 2), 'sender': {'nickname': 'AI小助手'},
            'message': [{'type': 'text', 'data': {'text': '何意味'}}],
        })
        self.assertNotEqual(ctrl.history['100000002'][-1].trigger, 'continuation')

        # Human addressing another bot ("G宝") within 35s of StarCandy's reply must not force continuation.
        res_other_bot = ctrl._ingest_impl({
            'post_type': 'message', 'message_type': 'group', 'group_id': 100000002,
            'user_id': 11111, 'self_id': 100000000, 'message_id': 'hm-other-bot',
            'time': int(now[0] + 3), 'sender': {'nickname': '小明'},
            'message': [{'type': 'text', 'data': {'text': '对，G宝怎么又报错了'}}],
        })
        self.assertNotEqual(ctrl.history['100000002'][-1].trigger, 'continuation')

        # Known bot while inflight must NOT enter inflight_queued.
        ctrl.inflight.add('100000002')
        ctrl.active_events['100000002'] = ctrl_mod.Event('100000002', '99887766', 'act-b', '你好', now[0], now[0], True, False, 0)
        res_b_in = ctrl._ingest_impl({
            'post_type': 'message', 'message_type': 'group', 'group_id': 100000002,
            'user_id': 99887766, 'self_id': 100000000, 'message_id': 'bt-inf',
            'time': int(now[0] + 4), 'sender': {'nickname': 'AI小助手'},
            'message': [{'type': 'text', 'data': {'text': '继续聊'}}],
        })
        self.assertEqual(res_b_in, 'busy_drop')

    def test_optional_read_chat_sticker_error_recovers_instead_of_aborting_reply(self):
        cfg = _base_cfg()
        calls = []

        class _FakeModel:
            def __call__(self, *args, **kwargs):
                calls.append(args)
                if len(calls) == 1:
                    return {
                        'ok': True, 'attempt': 1, 'text': '', 'incomplete': '',
                        'calls': [{'id': 'c1', 'type': 'function', 'function': {'name': 'read_chat_sticker', 'arguments': json.dumps({'sticker_id': 'a' * 32})}}],
                        'metrics': {'assistant_message': {'role': 'assistant', 'content': ''}},
                    }
                return {
                    'ok': True, 'attempt': 2,
                    'text': json.dumps({'kind': 'chat', 'text': '看清楚啦，上面写着咖啡果是因，咖啡因是果！', 'sources': [], 'evidence': 'supported', 'playful': True}, ensure_ascii=False),
                    'incomplete': '', 'calls': [],
                    'metrics': {'assistant_message': {'role': 'assistant', 'content': 'ok', 'reasoning_content': '直接认出咖啡梗图文字并接一句'}},
                }

        ctrl = ctrl_mod.Controller(cfg, self.store, self.audit, model=_FakeModel(), persona='# 角色\n你是星糖。')
        ctrl.model = _FakeModel()
        ctrl.model_call = lambda e, messages, tools, stage, **kw: ctrl.model(messages, tools)
        # Stub _model_call cleanly via wrapper matching Controller._model_call return shape
        ctrl._model_call = lambda e, messages, tools, stage: ctrl.model(messages, tools)

        class _FailingCaps:
            def tools(self, _e):
                return []
            def tools_for_turn(self, _e, _t=''):
                return []
            def execute(self, _e, _name, _args):
                raise TypeError('simulated optional sticker read mismatch')
            def recall(self, _e):
                return ''
            def memory_valid(self, _e):
                return True

        ctrl.capabilities = _FailingCaps()
        ev = ctrl_mod.Event('100000002', '11111', 'm-opt', '星糖，这张呢？', time.time(), time.time(), True, False, 0)
        ev.context_events = [ev]
        ev.unresolved_reply_ids = []
        ev.media_lookup_required = False
        ev.model_calls_remaining = 4
        import research
        out = research.Dialogue(ctrl, ev, [{'role': 'system', 'content': '你是星糖。'}, {'role': 'user', 'content': '这张呢'}]).run()
        self.assertIsNotNone(out)
        self.assertIn('咖啡果是因', out['text'])
        self.assertIn('咖啡梗图', out.get('thought', ''))

    def test_optional_read_reply_image_error_recovers_and_hides_without_reply_ids(self):
        cfg = _base_cfg()
        calls = []

        class _FakeModel:
            def __call__(self, *args, **kwargs):
                calls.append(args)
                if len(calls) == 1:
                    return {
                        'ok': True, 'attempt': 1, 'text': '', 'incomplete': '',
                        'calls': [{'id': 'c1', 'type': 'function', 'function': {'name': 'read_reply_image', 'arguments': '{}'}}],
                        'metrics': {'assistant_message': {'role': 'assistant', 'content': ''}},
                    }
                return {
                    'ok': True, 'attempt': 2,
                    'text': json.dumps({'kind': 'chat', 'text': '唔，被摸头拍拍还挺舒服的嘛～', 'sources': [], 'evidence': 'supported', 'playful': True}, ensure_ascii=False),
                    'incomplete': '', 'calls': [],
                    'metrics': {'assistant_message': {'role': 'assistant', 'content': 'ok'}},
                }

        ctrl = ctrl_mod.Controller(cfg, self.store, self.audit, model=_FakeModel(), persona='# 角色\n你是星糖。')
        ctrl.model = _FakeModel()
        ctrl._model_call = lambda e, messages, tools, stage: ctrl.model(messages, tools)

        class _ReplyImgFailCaps:
            def tools(self, _e):
                return []
            def tools_for_turn(self, _e, _t=''):
                return []
            def execute(self, _e, _name, _args):
                raise ValueError('需要真实引用图片和已确认支持视觉的模型。')
            def recall(self, _e):
                return ''
            def memory_valid(self, _e):
                return True

        ctrl.capabilities = _ReplyImgFailCaps()
        ev = ctrl_mod.Event('100000002', '100000001', 'm-pat', ' 拍了拍你', time.time(), time.time(), True, False, 0)
        ev.context_events = [ev]
        ev.unresolved_reply_ids = []
        ev.media_lookup_required = False
        ev.model_calls_remaining = 4
        import research
        out = research.Dialogue(ctrl, ev, [{'role': 'system', 'content': '你是星糖。'}, {'role': 'user', 'content': '拍了拍你'}]).run()
        self.assertIsNotNone(out)
        self.assertNotIn('刚刚没接顺', out['text'])
        self.assertIn('摸头', out['text'])

        from chatlocal.controller_capabilities import ControllerCapabilities
        import threading
        cap = ControllerCapabilities.__new__(ControllerCapabilities)
        cap.ctrl = ctrl
        cap.local = threading.local()
        cap.life = None
        cap.growth = None
        cap.memory = None
        cap.can_vision = lambda: True
        cap.grant = lambda _e: {'scope': {'chat_images': True}}
        cap.remember_text = lambda _e: False
        cap.actions_gateway = None
        cap.collection_forbidden = lambda _e: False
        cap.auto_collect = lambda: False
        cap.explicit_collection = lambda _e: False
        ev_no_reply = ctrl_mod.Event('100000002', '100000001', 'm-pat2', ' 拍了拍你', time.time(), time.time(), True, False, 0)
        ev_no_reply.image_pixels_provided = True
        ev_no_reply.reply_ids = ()
        tool_names = [t['function']['name'] for t in cap.tools(ev_no_reply)]
        self.assertNotIn('read_reply_image', tool_names)
        self.assertEqual(cap._intent_groups(ev_no_reply, ' 拍了拍你'), {'image', 'actions'})

    def test_messages_injects_thoughts_and_extends_focus_context(self):
        cfg = _base_cfg()
        now = 1_800_000_000.0
        ctrl = ctrl_mod.Controller(cfg, self.store, self.audit, persona='# 星糖\n你是星糖。', clock=lambda: now)
        for i in range(12):
            ev_i = ctrl_mod.Event('100000002', '11111', f'h-{i}', f'群聊历史第{i}句', now - 100 + i, now - 100 + i, False, False, 0)
            ctrl.history['100000002'].append(ev_i)
        cur = ctrl_mod.Event('100000002', '11111', 'cur-1', '星糖怎么说', now, now, True, False, 0)
        ctrl.history['100000002'].append(cur)

        skip_ev = ctrl_mod.Event('100000002', '22222', 'skip-img', '[图片]', now - 5, now - 5, False, False, 0)
        skip_ev.nickname = '老王'
        ctrl._heartflow().record_skip(skip_ev, 'busy_drop')
        ctrl._heartflow().record_reply(cur, [('m0', '刚刚接了一句')], thought='聊到群聊测试，准备听下文')
        cur.context_events = ctrl.context_events(cur)
        self.assertGreater(len(cur.context_events), 6)
        msgs, _ = ctrl.messages(cur)
        self.assertIn('心流与当前想法', msgs[0]['content'])
        self.assertIn('专注接话中', msgs[0]['content'])
        self.assertIn('聊到群聊测试', msgs[0]['content'])

    def test_isolated_group_attention_settings_enabled(self):
        from chatlocal.mcp_access import MCPAccess
        from chatlocal.store import Store
        from chatlocal.closure import Closure
        from chatlocal.budget_ledger import BudgetLedger
        fixture = Path(tempfile.mkdtemp(prefix='p2-attention-', dir=ROOT / '.tmp'))
        access = MCPAccess(Store(fixture / 'chats.sqlite3'), path=fixture / 'mcp-access.sqlite3')
        closure = Closure(access, BudgetLedger(access))
        for gid in ('100000002', '100000003'):
            closure.save_group_settings(gid, dict(attention_enabled=True))
        acc_db = access.path
        db = sqlite3.connect(f'file:{acc_db.as_posix()}?mode=ro', uri=True)
        for gid in ('100000002', '100000003'):
            row = db.execute('SELECT value FROM closure_group_settings WHERE group_id=?', (gid,)).fetchone()
            self.assertIsNotNone(row)
            cfg = json.loads(row[0])
            self.assertTrue(cfg.get('attention_enabled'), gid)
        db.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
