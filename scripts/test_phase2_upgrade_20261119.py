"""Phase 2 upgrade tests: SnowLuma QQ permissions, bidirectional notices/PTT/faces/steal/WebP, L0-L4 human-likeness."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / 'controller'):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from PIL import Image

import controller as ctrl_mod
import dialogue_style
from chatlocal import (
    link_parser,
    onebot,
    persona_forms,
    qq_faces,
    sticker_packs,
)
from chatlocal.controller_actions import PokeGateway
from chatlocal.controller_capabilities import ControllerCapabilities
from chatlocal.engine_registry import EngineRegistry
from chatlocal.mcp_access import MCPAccess
from chatlocal.mcp_sticker_library import StickerLibrary
from chatlocal.onebot_transport import OneBotTransport
from chatlocal.runtime_control import RuntimeControl
from chatlocal.store import Store
from chatlocal.transport_gateway import SimulatedTransport, TransportGateway
from unified_runtime import GatewayTransport, UnifiedRuntime


def _cfg():
    cfg = json.loads((ROOT / 'controller' / 'config.example.json').read_text('utf-8'))
    cfg['mode'] = 'live'
    cfg['cloud_processing_approved'] = True
    cfg['authorized_groups'] = ['100000002']
    cfg['reply_groups'] = ['100000002']
    cfg['bot_qq'] = '100000000'
    cfg['admin']['admin_qq'] = '100000001'
    cfg['behavior'].update(_natural_segment_replies=True, segment_chat_replies=True)
    return cfg


def _make_static_png_bytes(size=(240, 240)) -> bytes:
    """Create a synthetic compressible PNG (>120 KiB) where WebP compresses >15% smaller."""
    im = Image.new('RGBA', size)
    px = im.load()
    w, h = size
    for y in range(h):
        for x in range(w):
            px[x, y] = ((x * 2 + (y & 7) * 5) & 0xFF, (y * 2 + (x & 7) * 3) & 0xFF, ((x ^ y) + x // 3) & 0xFF, 255)
    buf = io.BytesIO()
    im.save(buf, format='PNG', compress_level=0)
    return buf.getvalue()


def _make_animated_gif_bytes() -> bytes:
    frames = [Image.new('RGBA', (64, 64), c) for c in ((255, 80, 80, 255), (80, 255, 80, 255))]
    buf = io.BytesIO()
    frames[0].save(buf, format='GIF', save_all=True, append_images=frames[1:], duration=100, loop=0)
    return buf.getvalue()


class Phase2UpgradeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-p2-upg-'))

    def test_onebot_transport_and_gateway_unlock_all_interactions(self):
        self.assertTrue({'fetch_ptt_text', 'get_ptt_text', 'get_record_text', 'get_record', 'fetch_emoji_like', 'fetch_custom_face'} <= onebot.READS)
        self.assertTrue({'delete_msg', 'send_group_forward_msg', 'send_poke', 'set_input_status', 'send_like', 'set_essence_msg', 'delete_essence_msg', 'set_group_reaction'} <= onebot.WRITES)

        target_grp = {'account': '100000000', 'kind': 'group', 'peer': '100000002', 'conversation': '100000000:group:100000002'}
        target_dm = {'account': '100000000', 'kind': 'direct', 'peer': '100000001', 'conversation': '100000000:direct:100000001'}

        # Face + sub_type=1 sticker image segments pass validation
        act, body, _ = OneBotTransport._frame(target_grp, {
            'segments': [
                {'type': 'text', 'data': {'text': '早呀'}},
                {'type': 'face', 'data': {'id': '277'}},
                {'type': 'image', 'data': {'file': 'https://example.com/a.png', 'sub_type': 1, 'summary': '[动画表情]'}},
            ],
        })
        self.assertEqual(act, 'send_group_msg')
        self.assertEqual(body['message'][1], {'type': 'face', 'data': {'id': '277'}})
        self.assertEqual(body['message'][2]['data']['sub_type'], 1)

        # Forward nodes & interactions validate cleanly
        nodes = [{'type': 'node', 'data': {'user_id': '100000000', 'nickname': '星糖', 'content': '第一条整理' * 8}}] * 3
        act_f, body_f, _ = OneBotTransport._frame(target_grp, {'action': 'send_group_forward_msg', 'action_params': {'group_id': 100000002, 'messages': nodes}})
        self.assertEqual(act_f, 'send_group_forward_msg')
        self.assertEqual(len(body_f['messages']), 3)

        # Nested node recursion inside node must be rejected
        with self.assertRaises(ValueError):
            OneBotTransport._frame(target_grp, {
                'action': 'send_group_forward_msg',
                'action_params': {'group_id': 100000002, 'messages': [{'type': 'node', 'data': {'content': [{'type': 'node', 'data': {'id': '1'}}]}}]},
            })

        # delete_msg, send_like, set_input_status, set_essence_msg
        self.assertEqual(OneBotTransport._frame(target_grp, {'action': 'delete_msg', 'action_params': {'message_id': 12345}})[:2], ('delete_msg', {'message_id': 12345}))
        self.assertEqual(OneBotTransport._frame(target_dm, {'action': 'send_like', 'action_params': {'user_id': 100000001, 'times': 10}})[:2], ('send_like', {'user_id': 100000001, 'times': 10}))
        self.assertEqual(OneBotTransport._frame(target_dm, {'action': 'set_input_status', 'action_params': {'user_id': 100000001, 'event_type': 1}})[:2], ('set_input_status', {'user_id': 100000001, 'event_type': 1}))
        self.assertEqual(OneBotTransport._frame(target_grp, {'action': 'set_essence_msg', 'action_params': {'message_id': 98765}})[:2], ('set_essence_msg', {'message_id': 98765}))

        # End-to-end SimulatedTransport + TransportGateway + UnifiedRuntime + GatewayTransport
        store = Store(self.tmp / 'store.sqlite3')
        access = MCPAccess(store, path=self.tmp / 'mcp.sqlite3')
        control = RuntimeControl(access)
        registry = EngineRegistry(access, control=control)
        sim = SimulatedTransport()
        gateway = TransportGateway(registry, transport=sim, control=control)

        def inproc_api(method, path, body=None):
            sub = path.split('/api/admin/', 1)[-1]
            if method == 'GET' and sub == 'contract':
                return dict(
                    contract_version='1.2',
                    baseline='B0-20261021-cbef025abc6d',
                    capabilities=dict(
                        engine_registry=True, dispatch_permits=True, dispatch_admission=True,
                        activity_leases=True, simulated_transport=True, transport_gateway=True,
                        real_transport=False,
                    ),
                )
            if method == 'POST' and sub == 'engines/register':
                return registry.register(body)
            if method == 'POST' and sub.startswith('engines/') and sub.endswith('/heartbeat'):
                eid = sub.split('/')[1]
                return registry.heartbeat(eid, body)
            if method == 'POST' and sub == 'leases/acquire':
                return registry.acquire_lease(body)
            if method == 'POST' and sub == 'dispatch/reserve':
                return registry.reserve(body)
            if method == 'POST' and sub.startswith('dispatch/') and sub.endswith('/permit'):
                return registry.permit(sub.split('/')[1], body)
            if method == 'POST' and sub.startswith('dispatch/') and sub.endswith('/transmit'):
                return registry.transmit(sub.split('/')[1], body)
            if method == 'POST' and sub.startswith('dispatch/') and sub.endswith('/deliver'):
                return gateway.deliver(sub.split('/')[1], body)
            raise AssertionError(f'Unexpected inproc_api call: {method} {path}')

        ur = UnifiedRuntime(inproc_api, name='test-ctrl', instance='inst-1', account='100000000')
        ur.register()
        ur.maintain(['qq:group:100000002', 'qq:private:100000001'])
        gt = GatewayTransport(ur, account='100000000', reply_groups=('100000002',),
                              reader=SimpleNamespace(member_present=lambda g, q: True, read_quote=lambda g, m: None))

        # Face splitting in deliver_message
        gt.send('100000002', '哈哈确实[狗头]')
        self.assertEqual(sim.handoffs[-1]['message']['segments'], [
            {'type': 'text', 'data': {'text': '哈哈确实'}},
            {'type': 'face', 'data': {'id': '277'}},
        ])

        # All new interaction helpers dispatch through unified gateway cleanly
        self.assertEqual(gt.send_emoji_reaction('100000002', '1001', '76')['state'], 'SUCCEEDED')
        self.assertEqual(gt.delete_msg('100000002', '1002')['state'], 'SUCCEEDED')
        self.assertEqual(gt.send_like('100000001', 5, group='100000002')['state'], 'SUCCEEDED')
        with patch('chatlocal.product_policy.installed', return_value=False):
            self.assertEqual(gt.set_input_status('100000001', 1)['state'], 'SUCCEEDED')
        self.assertEqual(gt.set_essence_msg('100000002', '1003')['state'], 'SUCCEEDED')

        # Large forward (>8 KiB <= 24 KiB) passes TransportGateway!
        big_nodes = [{'type': 'node', 'data': {'user_id': '100000000', 'nickname': '星糖', 'content': f'条目{i}: ' + '内容测试数据' * 120}} for i in range(12)]
        self.assertGreater(len(json.dumps(big_nodes, ensure_ascii=False)), 8000)
        self.assertEqual(gt.send_forward('100000002', big_nodes)['state'], 'SUCCEEDED')

    def test_parse_face_ptt_notices_recall_mute_and_smart_quote(self):
        cfg = _cfg()
        now = 1_800_000_100.0
        store = ctrl_mod.Store(str(self.tmp / 'ctrl.sqlite3'))
        audit = ctrl_mod.Audit(self.tmp / 'audit.jsonl')
        fake_reader = SimpleNamespace(
            member_present=lambda g, q: True,
            read_quote=lambda g, m: None,
            client=object(),
            fetch_ptt_text=lambda mid: '晚上吃火锅吧',
        )
        sent_calls = []

        class _StubSender:
            def __init__(self):
                self.reader = fake_reader
            def verify_identity(self):
                return True
            def can_reply(self, group):
                return True
            def fetch_ptt_text(self, mid):
                return '晚上吃火锅吧'
            def send(self, group, text):
                sent_calls.append(('send', group, text, None, ()))
                return '9001'
            def send_reply(self, group, text, mid, mention_user_ids=()):
                sent_calls.append(('send_reply', group, text, mid, tuple(mention_user_ids)))
                return '9002'
            def send_mention(self, group, text, user_ids):
                sent_calls.append(('send_mention', group, text, None, tuple(user_ids)))
                return '9003'
            def send_emoji_reaction(self, group, mid, emoji_id, *, set_flag=True):
                sent_calls.append(('reaction', group, mid, emoji_id, set_flag))
                return dict(state='SUCCEEDED', emoji_id=str(emoji_id))
            def delete_msg(self, target, mid):
                sent_calls.append(('delete_msg', target, mid))
                return dict(state='SUCCEEDED', deleted=True)
            def send_forward(self, group, nodes):
                sent_calls.append(('send_forward', group, len(nodes)))
                return dict(state='SUCCEEDED')
            def send_poke(self, group, uid):
                sent_calls.append(('send_poke', group, uid))
                return dict(state='SUCCEEDED')

        sender = _StubSender()
        clock_box = [now]
        ctrl = ctrl_mod.Controller(cfg, store, audit, sender=sender, clock=lambda: clock_box[0], persona='# 星糖\n你是星糖。')

        # 1) Pure QQ face segment -> parsed with label & has_only_face=True, never dropped empty
        ev_face, reason = ctrl.parse({
            'post_type': 'message', 'message_type': 'group',
            'group_id': 100000002, 'user_id': 111222, 'self_id': 100000000,
            'message_id': 5001, 'time': now,
            'message': [{'type': 'face', 'data': {'id': '277'}}],
        }, now)
        self.assertEqual(reason, '')
        self.assertIn('[QQ表情:', ev_face.text)
        self.assertEqual(qq_faces.resolve_face_id('狗头'), '277')
        self.assertTrue(ev_face.has_only_face)

        # 2) Voice record without pre-filled text -> fetch_ptt_text resolves transcript
        ev_ptt, reason = ctrl.parse({
            'post_type': 'message', 'message_type': 'group',
            'group_id': 100000002, 'user_id': 111222, 'self_id': 100000000,
            'message_id': 5002, 'time': now,
            'message': [{'type': 'record', 'data': {'file': 'abc.amr'}}],
        }, now)
        self.assertEqual(reason, '')
        self.assertIn('[语音]晚上吃火锅吧', ev_ptt.text)

        # 3) Group ban pauses bot automatically; lift_ban resumes immediately
        ctrl.observe_group_notice({
            'post_type': 'notice', 'notice_type': 'group_ban', 'sub_type': 'ban',
            'group_id': 100000002, 'user_id': 100000000, 'self_id': 100000000, 'duration': 600,
        })
        self.assertEqual(ctrl.generation_block(ev_face), 'bot_group_muted')
        ctrl.observe_group_notice({
            'post_type': 'notice', 'notice_type': 'group_ban', 'sub_type': 'lift_ban',
            'group_id': 100000002, 'user_id': 100000000, 'self_id': 100000000, 'duration': 0,
        })
        self.assertEqual(ctrl.generation_block(ev_face), '')

        # 4) Group recall cancels pending & marks unsent active event as target_recalled
        ctrl.pending['100000002'] = (ev_ptt, now)
        ctrl.active_events['100000002'] = ev_face
        ev_face.send_started = False
        ctrl.on_message_recalled('100000002', '5002')
        self.assertNotIn('100000002', ctrl.pending)
        ctrl.on_message_recalled('100000002', '5001')
        self.assertTrue(ev_face.recalled_target)
        self.assertEqual(ctrl.generation_block(ev_face), 'target_recalled')

        # 5) Smart quote: quiet group uses send(); busy group (2+ msgs after target) uses send_reply()
        sent_calls.clear()
        ev_q = ctrl_mod.Event('100000002', '100000001', 'm-quiet', '星糖早', now, now, True, False, 0)
        ctrl.history['100000002'].append(ev_q)
        ctrl.attach_model_reply_test = None
        ctrl.model = SimpleNamespace(
            supports_tools=True,
            complete=lambda msgs, tools=None, max_output_tokens=512: (
                json.dumps({'kind': 'chat', 'text': '早呀', 'sources': [], 'evidence': 'supported', 'playful': False}),
                {'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15},
                {'finish_reason': 'stop'},
                [],
            ),
        )
        ctrl._reply(ev_q)
        self.assertEqual(sent_calls[-1][0], 'send')

        sent_calls.clear()
        clock_box[0] += 15.0
        t_busy = clock_box[0]
        ev_busy = ctrl_mod.Event('100000002', '100000001', 'm-busy', '星糖晚饭吃啥', t_busy, t_busy, True, False, 0)
        ev_busy.trigger = 'native_at'
        ev_busy.mention_candidate = '100000001'
        ctrl.history['100000002'].append(ev_busy)
        ctrl.history['100000002'].append(ctrl_mod.Event('100000002', '222', 'm-i1', '插嘴1', t_busy, t_busy, False, False, 0))
        ctrl.history['100000002'].append(ctrl_mod.Event('100000002', '333', 'm-i2', '插嘴2', t_busy, t_busy, False, False, 0))
        ctrl._reply(ev_busy)
        self.assertEqual(sent_calls[-1][0], 'send_reply')
        self.assertEqual(sent_calls[-1][3], 'm-busy')
        self.assertEqual(sent_calls[-1][4], ())  # omit redundant @ when native quote already used

        # 6) L1 emoji reaction only (text='' with reaction='赞') does not fall back to generic error text
        sent_calls.clear()
        clock_box[0] += 15.0
        t_l1 = clock_box[0]
        caps = ControllerCapabilities.__new__(ControllerCapabilities)
        caps.ctrl = ctrl
        caps.local = SimpleNamespace()
        caps.life = None
        caps.growth = None
        caps.memory = None
        caps.actions_gateway = PokeGateway(ctrl, sender=sender, clock=lambda: clock_box[0])
        caps.grant = lambda _e: {'id': 'g1', 'scope': {'send': True, 'chat': True, 'chat_images': False, 'chat_reactions': True}}
        caps.remember_text = lambda _e: False
        ctrl.capabilities = caps
        ev_l1 = ctrl_mod.Event('100000002', '100000001', '6001', '我刚抽中SSR了', t_l1, t_l1, True, False, 0)
        ctrl.history['100000002'].append(ev_l1)
        ctrl.model = SimpleNamespace(
            supports_tools=True,
            complete=lambda msgs, tools=None, max_output_tokens=512: (
                json.dumps({'kind': 'chat', 'text': '', 'reaction': '赞', 'sources': [], 'evidence': 'supported', 'playful': False}),
                {'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15},
                {'finish_reason': 'stop'},
                [],
            ),
        )
        ctrl._reply(ev_l1)
        self.assertEqual(ev_l1.delivery_reason, 'l1_reaction')
        self.assertEqual(sent_calls, [('reaction', '100000002', '6001', '76', True)])

        # 7) PokeGateway optional recent member + interactive tools execution
        ev_cur = ctrl_mod.Event('100000002', '100000001', '6002', '贴个表情并撤回上句', now, now, True, False, 0)
        ev_self = ctrl_mod.Event('100000002', '100000000', '9005', '说错啦', now, now, False, True, 0)
        ctrl.history['100000002'].extend([ev_self, ev_cur])
        tool_names = [t['function']['name'] for t in caps.tools(ev_cur)]
        self.assertTrue({'poke_chat_member', 'react_to_chat_message', 'recall_own_message', 'send_group_forward_msg', 'send_morning_briefing'} <= set(tool_names))

        sent_calls.clear()
        caps.execute(ev_cur, 'recall_own_message', {})
        self.assertEqual(sent_calls[-1], ('delete_msg', '100000002', '9005'))
        self.assertEqual(ev_self.text, '[已撤回]')

        # Plain casual chat still returns zero tools
        self.assertEqual(caps.tools_for_turn(ctrl_mod.Event('100000002', '100000001', '6003', '哈哈确实', now, now, False, False, 0), '哈哈确实'), [])

        # Owned grant enables voice, onebot, chat_reactions
        caps.owned = True
        caps.grant = ControllerCapabilities.grant.__get__(caps, ControllerCapabilities)
        caps.live_target = lambda grant, cid: {'platform': 'qq', 'conversation_id': cid}
        g = caps.grant(ev_cur)
        self.assertTrue(g['scope']['voice'] and g['scope']['onebot'] and g['scope']['chat_reactions'])

    def test_webp_compression_autosteal_link_parser_and_anti_echo(self):
        # 1) Static large PNG -> losslessly/smaller WebP; animated GIF -> untouched
        png_raw = _make_static_png_bytes((280, 280))
        self.assertGreater(len(png_raw), 120 * 1024)
        webp_raw, ext = sticker_packs.compress_static_sticker_to_webp(png_raw)
        self.assertEqual(ext, 'webp')
        self.assertLess(len(webp_raw), len(png_raw) * 0.85)

        gif_raw = _make_animated_gif_bytes()
        gif_out, gif_ext = sticker_packs.compress_static_sticker_to_webp(gif_raw, min_bytes=1)
        self.assertEqual((gif_out, gif_ext), (gif_raw, ''))

        # 2) steal_inbound_sticker imports unique meme & blocks duplicate
        store = Store(self.tmp / 's.sqlite3')
        access = MCPAccess(store, path=self.tmp / 'm.sqlite3')
        library = StickerLibrary(SimpleNamespace(access=access))
        res1 = sticker_packs.steal_inbound_sticker(library, png_raw, is_mface=True, context_text='笑死太真实了', source_id='100000002')
        self.assertTrue(res1.get('imported'))
        res2 = sticker_packs.steal_inbound_sticker(library, png_raw, is_mface=True, context_text='笑死太真实了', source_id='100000002')
        self.assertFalse(res2.get('imported'))

        # 3) Link parser platforms
        def fake_fetcher(url):
            if 'api.vc.bilibili.com' in url:
                return json.dumps({'code': 0, 'data': {'card': {'desc': {'user_profile': {'info': {'uname': 'UP主'}}}, 'card': json.dumps({'item': {'description': '今天更新了！'}})}}}), url, 200
            return '<html><head><title>小红书笔记测试</title><meta property="og:description" content="超实用的攻略分享"></head><body><script>window.__DATA__={}</script></body></html>', url, 200

        dyn = link_parser.parse_link('https://bilibili.com/opus/123456', use_cache=False, fetcher=fake_fetcher)
        self.assertTrue(dyn['ok'])
        self.assertEqual((dyn['platform'], dyn['kind']), ('bilibili', 'dynamic'))
        xhs = link_parser.parse_link('https://www.xiaohongshu.com/explore/abcdef', use_cache=False, fetcher=fake_fetcher)
        self.assertTrue(xhs['ok'])
        self.assertEqual(xhs['platform'], 'xiaohongshu')

        # 4) Anti-echo throttle & tempo nudge & persona_forms unchanged cadence
        nudge = dialogue_style.anti_echo_throttle(['好呀～', '主人这事我知道～'])
        self.assertIn('波浪号', nudge)
        self.assertIn('主人这', nudge)
        self.assertEqual(dialogue_style.anti_echo_throttle(['今天好热', '晚上吃面吧']), '')

        # Optionally compare against a live checkout when FABULA_LIVE_ROOT is set.
        staged_pf = ROOT / 'chatlocal' / 'persona_forms.py'
        live_root = os.environ.get('FABULA_LIVE_ROOT', '').strip()
        if live_root:
            live_pf = Path(live_root) / 'chatlocal' / 'persona_forms.py'
            if live_pf.is_file():
                self.assertEqual(staged_pf.read_bytes(), live_pf.read_bytes())
        self.assertGreaterEqual(len(persona_forms.FORMS), 15)


if __name__ == '__main__':
    unittest.main()
