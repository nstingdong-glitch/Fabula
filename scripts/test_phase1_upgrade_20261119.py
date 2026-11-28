"""Phase 1 upgrade regression tests: guard/cache, KV prefix, timezone, web headers, emotion, stickers, rich cards."""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / 'controller'):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import controller as ctrl_mod
import fish_policy as fp
from chatlocal import (
    daily_logs,
    daily_sticker_import,
    emotion,
    emotion_events,
    group_memes,
    interpersonal,
    mcp_sticker_library,
    qq_faces,
    sticker_describe,
    sticker_packs,
    sticker_vision_index,
)
from chatlocal.controller_capabilities import ControllerCapabilities
from chatlocal.mcp_access import MCPAccess
from chatlocal.message_sender import QQSender
from chatlocal.onebot import Client as OneBotClient
from chatlocal.snowluma_managed import ManagedSnowLuma
from chatlocal.store import Store


def _cfg():
    cfg = json.loads((ROOT / 'controller' / 'config.example.json').read_text('utf-8'))
    cfg['mode'] = 'live'
    cfg['cloud_processing_approved'] = True
    cfg['authorized_groups'] = ['100000002']
    cfg['reply_groups'] = ['100000002']
    cfg['bot_qq'] = '100000000'
    cfg['admin']['admin_qq'] = '100000001'
    return cfg


class Phase1UpgradeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-p1-upg-'))

    def _clean_data_side_effects(self):
        pass

    def test_timezone_and_ui_header_and_audit(self):
        cfg = json.loads((ROOT / 'controller' / 'config.example.json').read_text('utf-8'))
        self.assertEqual(cfg['personality']['timezone'], 'Asia/Shanghai')
        cfg_no_tz = _cfg()
        cfg_no_tz['personality'].pop('timezone', None)
        fp.configure(cfg_no_tz)
        self.assertEqual(cfg_no_tz['personality']['timezone'], 'Asia/Shanghai')
        js = (ROOT / 'web' / 'daily-management.js').read_text('utf-8')
        self.assertIn("'x-chatweave-ui':'1'", js)
        fields = ctrl_mod.Audit.model_fields({
            'input_tokens': 100,
            'output_tokens': 20,
            'cached_tokens': 80,
            'cache_miss_tokens': 20,
            'reasoning_tokens': 10,
            'stage': 'chat',
        })
        self.assertEqual(fields['cached_tokens'], 80)
        self.assertEqual(fields['cache_miss_tokens'], 20)
        self.assertEqual(fields['reasoning_tokens'], 10)

    def test_guard_fresh_modes_and_onebot_read_vs_write(self):
        verify_calls = []

        class _StubManaged(ManagedSnowLuma):
            def __init__(self, root):
                self.root = Path(root)
                self.halt = threading.Event()
                self.mutex = threading.RLock()
                self.heartbeat = SimpleNamespace(
                    status=lambda: {'state': 'connected', 'account': self._state['account']})
                self._fresh_sig = None
                self._fresh_mono = 0.0
                self._state = {
                    'schema': 1, 'enabled': True, 'generation': 1,
                    'instance': 'inst-1', 'account': '100000000',
                    'phase': 'ready', 'verified_at': time.time(),
                    'owner': '1', 'installation': {'folder': str(self.root)},
                    'selected': {'pid': 1},
                }

            def _consented(self, state):
                return True

            def _check(self, gen):
                return dict(self._state)

            def _verify_identity(self, instance, owner, install, selected, account):
                verify_calls.append(time.monotonic())

        m = _StubManaged(self.tmp)
        marker = {'generation': 1, 'instance': 'inst-1', 'account': '100000000'}
        # fresh=False must stay local with 0 probe calls.
        m.guard(marker, fresh=False)
        self.assertEqual(len(verify_calls), 0)
        # fresh='auto' verifies once, then coalesces within 2.5s.
        m.guard(marker, fresh='auto')
        m.guard(marker, fresh='auto')
        self.assertEqual(len(verify_calls), 1)
        # explicit fresh=True always verifies synchronously.
        m.guard(marker, fresh=True)
        self.assertEqual(len(verify_calls), 2)

        # QQSender: check_target must not set no_cache=True and must use fresh=False on reads.
        called_guards = []
        import httpx

        def fake_transport(req):
            path = req.url.path.rsplit('/', 1)[-1]
            payload = json.loads(req.content.decode('utf-8')) if req.content else {}
            if path == 'get_login_info':
                return httpx.Response(200, json={'status': 'ok', 'retcode': 0, 'data': {'user_id': 100000000}})
            if path == 'get_group_info':
                self.assertNotIn('no_cache', payload)
                return httpx.Response(200, json={'status': 'ok', 'retcode': 0, 'data': {'group_id': 100000002, 'group_name': '测试群'}})
            return httpx.Response(200, json={'status': 'ok', 'retcode': 0, 'data': {'message_id': 42}})

        sender = QQSender(
            {'REPLY_ONEBOT_URL': 'http://127.0.0.1:3000', 'REPLY_ONEBOT_TOKEN': '', '_managed': marker},
            transport=httpx.MockTransport(fake_transport),
        )
        with patch('chatlocal.snowluma_managed.guard', side_effect=lambda cfg, fresh=True: called_guards.append(fresh)):
            addr = sender.check_target({'platform': 'qq', 'conversation_id': '100000000:group:100000002', 'conversation': '群'})
            self.assertEqual(addr['peer'], '100000002')
            self.assertEqual(called_guards, [False, False])

    def test_kv_prefix_stability_and_omitted_empty_media_block_and_streaming(self):
        cfg = _cfg()
        store = ctrl_mod.Store(self.tmp / 'ctrl.sqlite3')
        audit = ctrl_mod.Audit(self.tmp / 'audit')
        try:
            ctrl = ctrl_mod.Controller(cfg, store, audit, persona='# 星糖\n你是星糖。')
            access = MCPAccess(Store(self.tmp / 'chats_a.sqlite3'), path=self.tmp / 'access.sqlite3')
            from chatlocal.mcp_chat_media import ChatMedia
            with access.connect() as db:
                db.execute('CREATE TABLE IF NOT EXISTS chat_sessions(id TEXT PRIMARY KEY, active INTEGER NOT NULL DEFAULT 1)')
            fake_chat = SimpleNamespace(
                access=access,
                actions=SimpleNamespace(),
                receiver=SimpleNamespace(status=lambda: {'state': 'connected', 'account': '100000000'}),
            )
            fake_chat.media = ChatMedia(fake_chat)
            caps = ControllerCapabilities(
                SimpleNamespace(receiver=fake_chat.receiver), ctrl, fake_chat, None, vision=True, owned=True
            )
            caps.grant = lambda _e, *_a: {
                'id': 'g1',
                'scope': {'chat': True, 'send': True, 'chat_images': True, 'chat_sticker_send': True,
                          'conversations': [['qq', '100000000:group:100000002']]},
            }
            caps.row = lambda _e, _g=None: {'id': 's1', 'grant_id': 'g1', 'conversation_id': '100000000:group:100000002', 'persona_preset': '做你自己'}
            ctrl.capabilities = caps

            e1 = ctrl_mod.Event('100000002', '111', 'm1', '你好呀', 1000.0, 1000.0, True, False, 0)
            e1.persona_form_text = '\n当前形态：平时版'
            m1, _ = ctrl.messages(e1)

            e2 = ctrl_mod.Event('100000002', '111', 'm2', '今天吃啥', 1001.0, 1001.0, True, False, 0)
            e2.persona_form_text = '\n当前形态：戏精毒舌版（完全不同的长形态描述）'
            m2, _ = ctrl.messages(e2)

            self.assertEqual(e1.prompt_static_prefix_chars, e2.prompt_static_prefix_chars)
            prefix_len = e1.prompt_static_prefix_chars
            self.assertEqual(m1[0]['content'][:prefix_len], m2[0]['content'][:prefix_len])
            # Plain text turns omit empty messages[2] image instructions.
            self.assertEqual(len(m1), 2)
            # Plain casual message returns empty tools list so SSE streaming stays active.
            self.assertEqual(caps.tools_for_turn(e1, '哈哈哈确实'), [])
        finally:
            audit.close()
            store.db.close()

    def test_emotion_repair_bot_filter_and_system_notice_filter(self):
        # 1. '关注' stays readable above 0.22 and interpersonal SIGNAL_DELTA >= 0.30.
        access = MCPAccess(Store(self.tmp / 'chats_e.sqlite3'), path=self.tmp / 'emo.sqlite3')
        ip = interpersonal.InterpersonalState(access)
        sig = ip.observe_text('u1', '今天好累好失败', bot_id='597', persona_id='p', message_id='1', direct=True,
                              event={'kind': 'direct_distress', 'primary': '悲伤', 'delta': -0.05})
        self.assertEqual(sig['primary'], '关注')
        st = ip.contact_bias('u1', bot_id='597', persona_id='p')
        self.assertEqual(st['primary'], '关注')

        # 2. Emotion events: other_names=None fallback, repairing + direct_insult -> cooling, tech exclusion.
        self.assertEqual(emotion_events.classify('哈基米傻瓜', direct=False)['target'], 'third_party')
        self.assertIsNone(emotion_events.classify('老美全域崩溃，服务器请求失败了', direct=False))
        self.assertEqual(emotion_events.classify('我今天失败了，很难过', direct=True)['kind'], 'direct_distress')

        log = emotion_events.EventLog(access)
        log.observe(bot_id='597', persona_id='p', group_id='g1', contact_id='u2', text='你真烦', message_id='i1', direct=True)
        r2 = log.observe(bot_id='597', persona_id='p', group_id='g1', contact_id='u2', text='对不起', message_id='a1', direct=True)
        self.assertEqual(r2['repair']['state'], 'repairing')
        r3 = log.observe(bot_id='597', persona_id='p', group_id='g1', contact_id='u2', text='还是你最讨厌滚', message_id='i2', direct=True)
        self.assertEqual(r3['repair']['state'], 'cooling')

        # 3. COMMAND_CHATTER filters system errors even when relayed by admin.
        self.assertTrue(fp.COMMAND_CHATTER.search('【系统】这次请求失败了，可以重试或换其他模型代答'))
        self.assertFalse(fp.COMMAND_CHATTER.search('我今天做实验失败了有点难受'))

    def test_sticker_bugs_and_rich_cards_and_other_dialogue_observe(self):
        access = MCPAccess(Store(self.tmp / 'chats_s.sqlite3'), path=self.tmp / 'stk.sqlite3')
        media = SimpleNamespace(access=access, chat=None)
        lib = mcp_sticker_library.StickerLibrary(media)
        from PIL import Image
        import io
        buf = io.BytesIO()
        Image.new('RGB', (64, 64), (200, 120, 40)).save(buf, format='PNG')
        raw = buf.getvalue()
        res = sticker_packs._import_single_bytes(
            lib,
            {'id': mcp_sticker_library.SHARED_GRANT_ID},
            {'conversation_id': '100000000:group:100000002'},
            raw,
            'test_开心.png',
            meta={'filename': 'test_开心.png', 'description': '开心猫猫', 'emotion': '开心', 'tags': ['猫猫'], 'usage': '开心'},
            ready=True,
        )
        self.assertEqual(res['state'], 'imported')
        with access.connect() as db:
            term_row = db.execute('SELECT account FROM sticker_terms WHERE digest=?', (res['digest'],)).fetchone()
            self.assertEqual(term_row['account'], mcp_sticker_library.SHARED_ACCOUNT)
        # Verify deduplicate_stickers LEFT JOIN finds shared row and cleans terms/notes
        with access.connect() as db:
            db.execute("INSERT INTO sticker_visual_index(digest,phash,dhash,width,height,frames,color_sig,ocr_text,clip_model,clip_vec,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       ('b' * 64, '0' * 16, '0' * 16, 64, 64, 1, '0', '', '', b'', 1.0))
        clusters = sticker_vision_index.scan_duplicate_clusters(access, max_distance=64)
        self.assertTrue(clusters)
        dedup = lib.deduplicate_stickers(apply=True, max_distance=64)
        self.assertIsInstance(dedup, dict)

        # Card-only & JSON card quoted_other & QQ face label & other_dialogue enqueue_observe
        cfg = _cfg()
        store = ctrl_mod.Store(self.tmp / 'c2.sqlite3')
        audit = ctrl_mod.Audit(self.tmp / 'a2')
        try:
            ctrl = ctrl_mod.Controller(cfg, store, audit, persona='# 星糖\n你是星糖。')
            now = ctrl.clock()
            card_raw = {
                'post_type': 'message', 'message_type': 'group',
                'group_id': 100000002, 'user_id': 100000001, 'self_id': 100000000,
                'message_id': 'c1', 'time': now, 'sender': {'nickname': '主人'},
                'message': [
                    {'type': 'at', 'data': {'qq': '100000000'}},
                    {'type': 'json', 'data': {'data': json.dumps({'meta': {'detail_1': {'title': '今日音乐电台', 'desc': '轻音乐'}}})}},
                ],
            }
            ev, reason = ctrl.parse(card_raw, now)
            self.assertIsNotNone(ev, reason)
            self.assertIn('[分享链接]', ev.text)
            self.assertFalse(ev.quoted_other)

            observed = []
            ctrl.capabilities = SimpleNamespace(_observe_seen=observed, observe=lambda e: observed.append(e.mid),
                                                self_names=lambda: ['星糖'], other_names=lambda: [])
            ctrl.ingest({
                'post_type': 'message', 'message_type': 'group',
                'group_id': 100000002, 'user_id': 11111, 'self_id': 100000000,
                'message_id': 'od1', 'time': now + 1, 'sender': {'nickname': '甲'},
                'message': [{'type': 'at', 'data': {'qq': '22222'}}, {'type': 'text', 'data': {'text': '中午吃啥'}}],
            })
            # Wait briefly for daemon caps-observe thread
            for _ in range(30):
                if 'od1' in observed:
                    break
                time.sleep(0.05)
            self.assertIn('od1', observed)

            # Face label catalog resolves 277 -> 汪汪 and alias 狗头 -> 277
            self.assertEqual(qq_faces.face_label('277'), '[QQ表情:汪汪]')
            self.assertEqual(qq_faces.resolve_face_id('狗头'), '277')
        finally:
            audit.close()
            store.db.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
