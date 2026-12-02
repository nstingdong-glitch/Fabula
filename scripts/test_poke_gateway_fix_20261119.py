"""Regression test for smoke-test poke gateway guard & action error reporting bug."""
from __future__ import annotations

import io
import json
import random
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / 'controller'):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import controller as ctrl_mod
from chatlocal.budget_ledger import BudgetLedger
from chatlocal.closure import Closure
from chatlocal import controller_images
from chatlocal.controller_actions import ActionToolError, PokeGateway
from chatlocal.controller_capabilities import ControllerCapabilities
from chatlocal.controller_managed import ManagedController, complete_gateway_action
from chatlocal.driver_ownership import DriverOwners
from chatlocal.engine_registry import EngineRegistry
from chatlocal.mcp_access import MCPAccess
from chatlocal.mcp_chat_media import ChatMedia
from chatlocal.onebot_transport import OneBotTransport
from chatlocal.runtime_control import RuntimeControl
from chatlocal.store import Store
from chatlocal.transport_gateway import SimulatedTransport, TransportGateway
from unified_runtime import GatewayTransport, RuntimeBlocked, SendFailed, SendUnknown, UnifiedRuntime


def _cfg():
    cfg = json.loads((ROOT / 'controller' / 'config.example.json').read_text('utf-8'))
    cfg['mode'] = 'live'
    cfg['cloud_processing_approved'] = True
    cfg['authorized_groups'] = ['100000002']
    cfg['reply_groups'] = ['100000002']
    cfg['bot_qq'] = '100000000'
    cfg['admin']['admin_qq'] = '100000001'
    cfg['behavior']['send_cooldown_seconds'] = 0
    cfg['behavior']['same_user_cooldown_seconds'] = 0
    cfg['behavior']['batch_window_seconds'] = 0
    cfg['behavior']['batch_quiet_seconds'] = 0
    return cfg


class _FakeModel:
    def __init__(self, script_fn):
        self._fn = script_fn
        self.calls = 0

    def complete(self, messages, tools=None, max_output_tokens=None, reasoning_effort=None):
        self.calls += 1
        return self._fn(self.calls, messages, tools)


class _StubChatService:
    def __init__(self, access):
        with access.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS chat_sessions(
                id TEXT PRIMARY KEY, active INTEGER NOT NULL DEFAULT 1,
                conversation_id TEXT NOT NULL DEFAULT '', persona_preset TEXT NOT NULL DEFAULT '')''')
        self.access = access
        self.actions = SimpleNamespace()
        self.emotion = None
        self.reactions = None
        self.receiver = SimpleNamespace(status=lambda: {'state': 'connected', 'account': '100000000'})
        self.media = ChatMedia(self)


class PokeGatewayFixTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-poke-fix-'))
        self.clock_now = 1_800_000_100.0
        self.store = Store(self.tmp / 'chats.sqlite3')
        self.ctrl_store = ctrl_mod.Store(str(self.tmp / 'ctrl.sqlite3'))
        self.access = MCPAccess(self.store, path=self.tmp / 'mcp-access.sqlite3')
        self.ledger = BudgetLedger(self.access, clock=lambda: self.clock_now)
        self.control = RuntimeControl(self.access, clock=lambda: self.clock_now)
        self.registry = EngineRegistry(self.access, control=self.control, clock=lambda: self.clock_now)
        self.owners = DriverOwners(self.access, clock=lambda: self.clock_now)
        self.closure = Closure(self.access, self.ledger, clock=lambda: self.clock_now)
        self.sim = SimulatedTransport(clock=lambda: self.clock_now)
        self.gateway = TransportGateway(self.registry, transport=self.sim, control=self.control, clock=lambda: self.clock_now)

    def _build_controller(self, script_fn):
        cfg = _cfg()
        audit = ctrl_mod.Audit(self.tmp / 'audit.jsonl')
        holder = SimpleNamespace(controller=None)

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
                return self.registry.register(body)
            if method == 'POST' and sub.startswith('engines/') and sub.endswith('/heartbeat'):
                return self.registry.heartbeat(sub.split('/')[1], body)
            if method == 'POST' and sub == 'leases/acquire':
                return self.registry.acquire_lease(body)
            if method == 'POST' and sub == 'dispatch/reserve':
                return self.registry.reserve(body)
            if method == 'POST' and sub.startswith('dispatch/') and sub.endswith('/permit'):
                return self.registry.permit(sub.split('/')[1], body)
            if method == 'POST' and sub.startswith('dispatch/') and sub.endswith('/transmit'):
                return self.registry.transmit(sub.split('/')[1], body)
            if method == 'POST' and sub.startswith('dispatch/') and sub.endswith('/deliver'):
                pid = sub.split('/')[1]
                # Mirror real controller_managed.deliver callback with check_event + complete_gateway_action.
                res = self.gateway.deliver(pid, body, guard=holder.controller.sender.check_event)
                complete_gateway_action(holder.controller, res)
                return res
            raise AssertionError(f'Unexpected inproc_api call: {method} {path}')

        ur = UnifiedRuntime(inproc_api, name='test-ctrl', instance='inst-1', account='100000000')
        self.owners.claim('100000000:group:100000002', dict(driver='controller', confirm=True, stop_old=True), control=self.control.snapshot())
        p203 = dict(owners=self.owners, control=self.control)
        model = _FakeModel(script_fn)
        ctrl = ctrl_mod.Controller(
            cfg, self.ctrl_store, audit, model=model, runtime=ur,
            clock=lambda: self.clock_now, persona='# 星糖\n你是星糖。',
            p203=p203, personality_id='做你自己', closure=self.closure,
        )
        holder.controller = ctrl
        ctrl.sender.reader = SimpleNamespace(
            member_present=lambda g, q: True,
            master_present=lambda g, q: True,
            read_quote=lambda g, m: None,
        )
        chat_svc = _StubChatService(self.access)
        ctrl.capabilities = ControllerCapabilities(
            SimpleNamespace(receiver=SimpleNamespace(status=lambda: {'state': 'connected', 'account': '100000000'})),
            ctrl, chat_svc, SimpleNamespace(store=self.store, control=lambda: {'enabled': False}),
            vision=False, owned=True, actions=PokeGateway(ctrl, ctrl.sender),
        )
        return ctrl

    def test_quoted_and_recent_forward_are_expanded_for_the_model(self):
        ctrl = self._build_controller(lambda *_: None)
        ctrl.p203 = None  # Inspect model inputs without opening a reply action.
        ctrl.capabilities.image_context = lambda event: ([], {})
        forward_read = Mock(side_effect=lambda action, params: {'messages': [{
            'message': [{'type': 'text', 'data': {'text': 'transcript-' + params['id']}}],
        }]})
        ctrl.onebot_client = SimpleNamespace(action=forward_read)
        group, bot, asker = '100000002', '100000000', '100000001'

        def parse(mid, user, *segments):
            event, reason = ctrl.parse(dict(
                post_type='message', message_type='group', group_id=group,
                self_id=bot, user_id=user, message_id=mid, time=self.clock_now,
                message=list(segments),
            ), self.clock_now)
            self.assertIsNotNone(event, reason)
            return event

        def forward(fid):
            return {'type': 'forward', 'data': {'id': fid}}

        def text(body):
            return {'type': 'text', 'data': {'text': body}}

        at = {'type': 'at', 'data': {'qq': bot}}

        def check(event, expected):
            forward_read.reset_mock()
            messages, _ = ctrl.messages(event)
            ids = [args[1]['id'] for args, _ in forward_read.call_args_list]
            self.assertEqual(ids, expected)
            self.assertEqual('transcript-' in messages[0]['content'], bool(expected))
            for fid in expected:
                self.assertIn('transcript-' + fid, messages[0]['content'])

        old = parse('101', asker, forward('old'))
        ctrl.history[group].append(old)
        self.clock_now += 1
        newest = parse('102', asker, forward('newest'))
        ctrl.history[group].append(newest)
        check(parse('103', asker, at, text('几点开始？')), ['newest'])
        self.clock_now += 1
        ctrl.history[group].append(parse('104', '12345', forward('other-member')))
        self.clock_now += 1
        check(parse('105', asker, at, text('帮我总结刚才发的内容')), ['newest'])
        check(parse('106', asker, at, text('你好呀')), [])
        check(parse('107', asker, at, forward('inline')), ['inline'])

        quote = {'type': 'reply', 'data': {'id': old.mid}}
        check(parse('108', asker, quote, at, text('引用的这条讲了什么？')), ['old'])
        ctrl.history[group].remove(old)
        ctrl.sender.reader.read_quote = Mock(return_value=old)
        check(parse('109', asker, quote, at, text('能讲讲这次引用的吗？')), ['old'])
        ctrl.sender.reader.read_quote.assert_called_once_with(group, old.mid)
        ctrl.history[group].append(ctrl_mod.Event(group, asker, old.mid, '[聊天记录]',
            old.at, old.received, False, False, 0))
        ctrl.sender.reader.read_quote.reset_mock()
        check(parse('110', asker, quote, at, text('再说说引用的这条')), ['old'])
        ctrl.sender.reader.read_quote.assert_called_once_with(group, old.mid)

        self.clock_now += 121
        check(parse('111', asker, at, text('再帮我看看转发')), [])

    def test_forward_images_and_elliptical_followup_reach_model_and_send(self):
        image = io.BytesIO()
        Image.frombytes('RGB', (320, 240), random.Random(77).randbytes(320 * 240 * 3)).save(image, 'PNG')
        calls = []

        def model(_, messages, tools):
            calls.append(messages)
            return (
                json.dumps({'kind': 'chat', 'text': '收到这轮图片问题。', 'evidence': 'supported'}),
                {'prompt_tokens': 120, 'completion_tokens': 12, 'total_tokens': 132},
                {'finish_reason': 'stop', 'http_status': 200}, [],
            )

        ctrl = self._build_controller(model)
        ctrl.c['_central_budget'] = True
        ctrl.c['budget']['tokens_per_hour'] = 42_000
        caps = ctrl.capabilities
        caps.vision = True
        caps.base.control = self.control
        caps.media.bytes = Mock(return_value=image.getvalue())
        group, bot, asker = '100000002', '100000000', '100000001'
        forward = {'type': 'forward', 'data': {'id': 'resource'}}
        at = {'type': 'at', 'data': {'qq': bot}}
        quote = {'type': 'reply', 'data': {'id': '220'}}
        remote_url = 'https://multimedia.nt.qq.com.cn/download?test_fixture=forward'

        def raw(mid, *parts):
            return dict(post_type='message', message_type='group', group_id=group, self_id=bot,
                        user_id=asker, message_id=mid, time=self.clock_now, message=list(parts))

        card = raw('220', forward)
        card_event, _ = ctrl.parse(card, self.clock_now)
        ctrl.history[group].append(card_event)
        caps.media.client = Mock(return_value=SimpleNamespace(call=Mock(return_value=card)))
        ctrl.onebot_client = SimpleNamespace(action=Mock(return_value={'messages': [{
            'message': [{'type': 'text', 'data': {'text': 'fixture-caption'}},
                        {'type': 'image', 'data': {'url': remote_url}},
                        {'type': 'image', 'data': {'url': remote_url + '2'}},
                        {'type': 'image', 'data': {'url': remote_url + '3'}}],
        }]}))

        def ask(mid, body, *parts):
            before = len(calls)
            self.assertEqual(ctrl.ingest(raw(mid, *parts, {'type': 'text', 'data': {'text': body}})), 'queued')
            self.assertTrue(ctrl.process_one(force=True))
            self.assertEqual(len(calls), before + 1)
            self.assertEqual(self.sim.handoffs[-1]['message']['kind'], 'qq_message')
            return [part for msg in calls[-1] if isinstance(msg['content'], list) for part in msg['content']]

        self.clock_now += 8
        for mid, question, parts in (('221', '总结一下里面的内容', (quote, at)),
                                     ('222', '图片内容呢？', (at,))):
            pieces = ask(mid, question, *parts)
            self.assertEqual(sum(x['type'] == 'image_url' for x in pieces), 3, f'input for turn {mid}')
            self.assertIn('合并转发第 3 张图', str(pieces))
            self.assertIn('fixture-caption', calls[-1][0]['content'])
            self.assertNotIn(remote_url, json.dumps(calls[-1]))
            self.assertGreater(len(json.dumps(calls[-1])), ctrl.c['budget']['tokens_per_hour'])
            self.clock_now += 60

        caps.media.bytes.side_effect = ValueError('unavailable test image')
        pieces = ask('223', '这次引用里的图片画了什么？', quote, at)
        self.assertEqual(sum(x['type'] == 'image_url' for x in pieces), 0)
        self.assertIn('unavailable', str(pieces))

    def test_image_budget_repair_settles_tokens_and_preserves_limits(self):
        calls = []

        def model(_, messages, tools):
            calls.append(messages)
            answer = ' ' if len(calls) == 1 else '{"kind":"chat","text":"已读三张图。"}'
            return (answer, {'prompt_tokens': 3300, 'completion_tokens': 30, 'total_tokens': 3330},
                    {'finish_reason': 'stop', 'http_status': 200}, [])

        ctrl = self._build_controller(model)
        ctrl.c['_central_budget'] = True
        ctrl.c['budget']['tokens_per_hour'] = 42_000
        ctrl.c['model']['max_payload_bytes'] = 65_536
        event = ctrl_mod.Event('100000002', '100000001', '91', '看看这三张图', self.clock_now,
                               self.clock_now, True, False, 0)
        messages = [{'role': 'system', 'content': '请回答图片问题。'}, {'role': 'user', 'content': [
            {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + 'A' * 50_000}}
            for _ in range(3)
        ]}]

        # The same oversized body is still rejected outside the existing media allowance.
        self.assertIsNone(ctrl._model_call(event, messages))
        self.assertEqual(calls, [])
        event.media_workflow = True
        result = ctrl._model_call(event, messages)
        self.assertIn('已读三张图', result['text'])
        self.assertEqual(len(calls), 2)
        settled = self.ctrl_store.db.execute(
            'SELECT input_bound,tokens,actual_input,status FROM attempts ORDER BY id').fetchall()
        self.assertEqual(len(settled), 2)
        for reservation, billed, actual, status in settled:
            self.assertGreaterEqual(reservation, 3 * ctrl_mod.IMAGE_TOKENS_PER_FRAME)
            self.assertLess(reservation, 10_000)
            self.assertEqual((billed, actual, status), (3330, 3300, 'complete'))

        self.clock_now += 60
        ctrl.c['budget']['tokens_per_hour'] = 8_000
        self.assertIsNone(ctrl._model_call(event, messages))
        self.assertEqual(self.ctrl_store.get('throttle_reason'), 'local_hour_token_safety_limit')
        self.assertEqual(len(calls), 2)

    def test_old_or_missing_image_evidence_does_not_cancel_a_reply(self):
        calls = []

        def model(_, messages, tools):
            calls.append(messages)
            return (json.dumps({'kind': 'chat', 'text': '我这轮没收到可读的图片。'}),
                    {'prompt_tokens': 90, 'completion_tokens': 12, 'total_tokens': 102},
                    {'finish_reason': 'stop', 'http_status': 200}, [])

        ctrl = self._build_controller(model)
        caps = ctrl.capabilities
        caps.vision = True
        caps.read = Mock(side_effect=ValueError('unreadable test cache'))
        group, bot, asker = '100000002', '100000000', '100000001'
        for mid, age in (('310', 5261), ('311', 60), ('312', 50)):
            event = ctrl_mod.Event(group, '12345', mid, '[图片]', self.clock_now - age,
                                   self.clock_now - age, False, False, 0)
            event.image_refs = [{'file': 'fixture-' + mid}]
            ctrl.history[group].append(event)
            controller_images.observe(caps, event)
        with self.access.connect() as db:
            rows = {r['message_id']: r['asset_id'] for r in db.execute('SELECT message_id,asset_id FROM controller_image_sources')}
            db.execute('DELETE FROM chat_media_assets WHERE id=?', (rows['312'],))
        self.assertEqual(ctrl.ingest(dict(post_type='message', message_type='group', group_id=group,
            self_id=bot, user_id=asker, message_id='313', time=self.clock_now,
            message=[{'type': 'at', 'data': {'qq': bot}},
                     {'type': 'text', 'data': {'text': '这几张图片有什么共同点？'}}])), 'queued')
        event = ctrl.history[group][-1]
        self.assertTrue(ctrl.process_one(force=True))
        self.assertEqual(len(calls), 1)
        self.assertEqual(caps.read.call_args.args[2], rows['311'])
        self.assertEqual(caps.read.call_count, 1)
        self.assertEqual(event.image_sources, [])
        self.assertEqual(self.sim.handoffs[-1]['message']['kind'], 'qq_message')

    def test_busy_group_poke_text_passes_onebot_send_validation(self):
        def model(*_):
            return (
                json.dumps({'kind': 'chat', 'text': '在呢，听到啦。', 'evidence': 'supported'}),
                {'prompt_tokens': 25, 'completion_tokens': 10, 'total_tokens': 35},
                {'finish_reason': 'stop', 'http_status': 200}, [],
            )

        ctrl = self._build_controller(model)
        ctrl.c['behavior'].update(segment_chat_replies=True, _natural_segment_replies=True)
        group, bot = '100000002', '100000000'
        manager = SimpleNamespace(record=Mock())
        self.assertEqual(ManagedController._ingest(manager, ctrl, dict(
            post_type='notice', notice_type='notify', sub_type='poke', group_id=group,
            target_id=bot, self_id=bot, user_id='100000001', time=self.clock_now,
        )), 'queued')
        for mid, user in (('101', '12345'), ('102', '54321')):
            ctrl.ingest(dict(post_type='message', message_type='group', group_id=group,
                             self_id=bot, user_id=user, message_id=mid, time=self.clock_now,
                             message=[{'type': 'text', 'data': {'text': '群聊插入消息 ' + mid}}]))
        self.assertEqual(len(ctrl.history[group]), 3)
        self.assertTrue(ctrl.process_one(force=True))
        message = self.sim.handoffs[-1]['message']
        self.assertNotIn('reply', [s['type'] for s in message['segments']])
        self.assertTrue(any(s['type'] == 'text' for s in message['segments']))

        conn = Mock()
        conn.request.side_effect = lambda method, path, *, body, headers: conn.send(body)
        conn.sock.send.side_effect = len
        conn.getresponse.return_value = SimpleNamespace(
            status=200, read=lambda size: b'{"status":"ok","retcode":0,"data":{"message_id":123456}}',
        )
        transport = OneBotTransport('http://127.0.0.1:1', connection_factory=Mock(return_value=conn))
        context = {'permit': {'account': bot, 'conversation': 'qq:group:' + group}}
        prepared = transport.prepare(message, context)
        handoff = transport.begin(message, dict(context, _prepared=prepared, _write_guard=lambda send: send()))
        result = transport.finish(handoff, context)
        self.assertEqual((result['outcome'], result['receipt']['message_id']), ('done', 123456))

        invalid = {'segments': [{'type': 'reply', 'data': {'id': 'poke:invalid'}}]}
        rejected = transport.prepare(invalid, context)
        self.assertTrue(rejected['refused'])
        self.assertFalse(rejected['attempted'])
        self.assertEqual(transport.finish(rejected, context)['outcome'], 'failed')
        conn.sock.send.assert_called_once()

    def test_consecutive_at_then_poke_turn_passes_gateway_guard_and_completes_both(self):
        # Turn 1: direct @ reply (no tools)
        # Turn 2: poke message -> LLM calls poke_chat_member -> LLM sends text reply
        model_turns = []

        def script(call_idx, messages, tools):
            model_turns.append((call_idx, [t['function']['name'] for t in (tools or [])]))
            if call_idx == 1:
                return (
                    json.dumps({'kind': 'chat', 'text': '在的在的！', 'evidence': 'supported', 'playful': True}, ensure_ascii=False),
                    {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120},
                    {'finish_reason': 'stop', 'http_status': 200},
                    [],
                )
            if call_idx == 2:
                return (
                    '',
                    {'prompt_tokens': 100, 'completion_tokens': 10, 'total_tokens': 110},
                    {'finish_reason': 'tool_calls', 'http_status': 200, 'assistant_message': {'role': 'assistant', 'content': ''}},
                    [{'id': 'call_poke_1', 'type': 'function', 'function': {'name': 'poke_chat_member', 'arguments': '{}'}}],
                )
            # Round 2 after tool execution: verify tool message did NOT error!
            tool_msgs = [m for m in messages if m.get('role') == 'tool']
            self.assertEqual(len(tool_msgs), 1)
            tool_payload = json.loads(tool_msgs[0]['content'])
            self.assertEqual(tool_payload.get('state'), 'SUCCEEDED', f'Unexpected tool payload: {tool_payload}')
            return (
                json.dumps({'kind': 'chat', 'text': '我也戳回去啦～', 'evidence': 'supported', 'playful': True}, ensure_ascii=False),
                {'prompt_tokens': 120, 'completion_tokens': 20, 'total_tokens': 140},
                {'finish_reason': 'stop', 'http_status': 200},
                [],
            )

        ctrl = self._build_controller(script)
        traced = []
        orig_trace = ctrl.trace
        ctrl.trace = lambda e, ev, **kw: (traced.append((ev, kw)), orig_trace(e, ev, **kw))[1]

        # Event 1: native @
        res1 = ctrl.ingest({
            'post_type': 'message', 'message_type': 'group',
            'group_id': 100000002, 'user_id': 100000001, 'self_id': 100000000,
            'message_id': '559071212', 'time': self.clock_now,
            'message': [{'type': 'at', 'data': {'qq': '100000000'}}, {'type': 'text', 'data': {'text': ' 测试'}}],
        })
        self.assertEqual(res1, 'queued')
        self.assertTrue(ctrl.process_one(force=True))
        self.assertEqual(len(self.sim.handoffs), 1)
        self.assertIn('在的在的！', ''.join(s['data'].get('text', '') for s in self.sim.handoffs[0]['message']['segments']))
        # Event context must be cleared after turn finishes so it cannot leak to Turn 2
        self.assertIsNone(getattr(ctrl.sender._event_context, 'guard', None))

        self.clock_now += 60.0
        # Event 2: poke normalized message
        res2 = ctrl.ingest({
            'post_type': 'message', 'message_type': 'group',
            'group_id': 100000002, 'user_id': 100000001, 'self_id': 100000000,
            'message_id': 'poke:100000002:100000001:1795075386', 'time': self.clock_now,
            'message': [{'type': 'at', 'data': {'qq': '100000000'}}, {'type': 'text', 'data': {'text': ' 拍了拍你'}}],
        })
        self.assertEqual(res2, 'queued')
        self.assertTrue(ctrl.process_one(force=True))

        # Verify simulated handoffs: [0]=Turn1 msg, [1]=Turn2 send_poke action, [2]=Turn2 reply msg
        self.assertEqual(len(self.sim.handoffs), 3)
        self.assertEqual(self.sim.handoffs[1]['message'], {'kind': 'qq_action', 'text': '', 'action': 'send_poke', 'action_params': {'group_id': 100000002, 'user_id': 100000001}})
        self.assertEqual(self.sim.handoffs[2]['message']['kind'], 'qq_message')
        self.assertIn('我也戳回去啦', ''.join(s['data'].get('text', '') for s in self.sim.handoffs[2]['message']['segments']))

        with self.access.connect() as db:
            permits = [dict(r) for r in db.execute('SELECT action,state,error FROM dispatch_permits ORDER BY created').fetchall()]
            actions = [dict(r) for r in db.execute('SELECT message_key,status FROM driver_actions ORDER BY created').fetchall()]
        self.assertEqual([(p['action'], p['state']) for p in permits], [
            ('controller_message', 'DONE'),
            ('send_poke', 'DONE'),
            ('controller_message', 'DONE'),
        ])
        self.assertEqual([(a['message_key'], a['status']) for a in actions], [
            ('559071212', 'sent'),
            ('poke:100000002:100000001:1795075386', 'sent'),
        ])
        self.assertIsNone(getattr(ctrl.sender._event_context, 'guard', None))
        poke_traces = [kw for ev, kw in traced if ev == 'self_tool' and kw.get('tool') == 'poke_chat_member']
        self.assertEqual(len(poke_traces), 1)
        self.assertTrue(poke_traces[0]['ok'])

    def test_pre_send_rejection_maps_to_action_not_executed_never_unknown(self):
        captured_tool_msgs = []

        def script(call_idx, messages, tools):
            if call_idx == 1:
                return (
                    '',
                    {'prompt_tokens': 100, 'completion_tokens': 10, 'total_tokens': 110},
                    {'finish_reason': 'tool_calls', 'http_status': 200, 'assistant_message': {'role': 'assistant', 'content': ''}},
                    [{'id': 'call_poke_fail', 'type': 'function', 'function': {'name': 'poke_chat_member', 'arguments': '{}'}}],
                )
            tool_msgs = [json.loads(m['content']) for m in messages if m.get('role') == 'tool']
            captured_tool_msgs.extend(tool_msgs)
            return (
                json.dumps({'kind': 'chat', 'text': '收到主人，这次没戳出去～', 'evidence': 'supported', 'playful': True}, ensure_ascii=False),
                {'prompt_tokens': 120, 'completion_tokens': 20, 'total_tokens': 140},
                {'finish_reason': 'stop', 'http_status': 200},
                [],
            )

        ctrl = self._build_controller(script)
        # Simulate pre-transport rejection (e.g. SendFailed / permit cancelled before transmit)
        ctrl.sender.send_poke = lambda g, u: (_ for _ in ()).throw(SendFailed('send_failed'))
        traced = []
        orig_trace = ctrl.trace
        ctrl.trace = lambda e, ev, **kw: (traced.append((ev, kw)), orig_trace(e, ev, **kw))[1]

        ctrl.ingest({
            'post_type': 'message', 'message_type': 'group',
            'group_id': 100000002, 'user_id': 100000001, 'self_id': 100000000,
            'message_id': 'poke:fail:1', 'time': self.clock_now,
            'message': [{'type': 'at', 'data': {'qq': '100000000'}}, {'type': 'text', 'data': {'text': ' 拍了拍你'}}],
        })
        self.assertTrue(ctrl.process_one(force=True))
        self.assertEqual(len(captured_tool_msgs), 1)
        self.assertEqual(captured_tool_msgs[0].get('error'), 'action_not_executed')
        self.assertIs(captured_tool_msgs[0].get('executed'), False)
        self.assertIn('请勿声称', captured_tool_msgs[0].get('message', ''))
        self.assertIn('明确未向 QQ 执行', captured_tool_msgs[0].get('message', ''))

        self_tools = [kw for ev, kw in traced if ev == 'self_tool' and kw.get('tool') == 'poke_chat_member']
        self.assertEqual(len(self_tools), 1)
        self.assertFalse(self_tools[0]['ok'])
        self.assertEqual(self_tools[0]['error'], 'action_not_executed')

    def test_genuine_unknown_still_maps_to_self_tool_result_unknown_and_other_actions_also_distinguish(self):
        captured = []

        def script(call_idx, messages, tools):
            if call_idx == 1:
                return (
                    '',
                    {'prompt_tokens': 100, 'completion_tokens': 10, 'total_tokens': 110},
                    {'finish_reason': 'tool_calls', 'http_status': 200, 'assistant_message': {'role': 'assistant', 'content': ''}},
                    [{'id': 'call_unk', 'type': 'function', 'function': {'name': 'poke_chat_member', 'arguments': '{}'}}],
                )
            captured.extend(json.loads(m['content']) for m in messages if m.get('role') == 'tool')
            return (
                json.dumps({'kind': 'chat', 'text': '收到～', 'evidence': 'supported', 'playful': True}, ensure_ascii=False),
                {'prompt_tokens': 100, 'completion_tokens': 10, 'total_tokens': 110},
                {'finish_reason': 'stop', 'http_status': 200},
                [],
            )

        ctrl = self._build_controller(script)
        ctrl.sender.send_poke = lambda g, u: (_ for _ in ()).throw(SendUnknown('unknown'))
        ctrl.ingest({
            'post_type': 'message', 'message_type': 'group',
            'group_id': 100000002, 'user_id': 100000001, 'self_id': 100000000,
            'message_id': 'poke:unk:1', 'time': self.clock_now,
            'message': [{'type': 'at', 'data': {'qq': '100000000'}}, {'type': 'text', 'data': {'text': ' 拍了拍你'}}],
        })
        self.assertTrue(ctrl.process_one(force=True))
        self.assertEqual(captured[0].get('error'), 'self_tool_result_unknown')

        # Also check react_to_chat_message pre-send failure -> action_not_executed
        caps = ctrl.capabilities
        fake_ev = ctrl_mod.Event('100000002', '100000001', 'm99', '贴个赞', self.clock_now, self.clock_now, True, False, 0)
        ctrl.sender.send_emoji_reaction = lambda g, m, f, set_flag=True: (_ for _ in ()).throw(RuntimeBlocked('permit_closed'))
        with self.assertRaises(ActionToolError) as ctx:
            caps._exec_react_to_message(fake_ev, {'emoji': '赞'})
        self.assertEqual(ctx.exception.code, 'action_not_executed')

    def test_poke_with_multi_segment_reply_keeps_driver_action_pending_until_last_bubble(self):
        def script(call_idx, messages, tools):
            if call_idx == 1:
                return (
                    '',
                    {'prompt_tokens': 100, 'completion_tokens': 10, 'total_tokens': 110},
                    {'finish_reason': 'tool_calls', 'http_status': 200, 'assistant_message': {'role': 'assistant', 'content': ''}},
                    [{'id': 'call_poke_multi', 'type': 'function', 'function': {'name': 'poke_chat_member', 'arguments': '{}'}}],
                )
            return (
                json.dumps({'kind': 'chat', 'text': '第一句戳回去！\n\n第二句接上话。', 'evidence': 'supported', 'playful': True}, ensure_ascii=False),
                {'prompt_tokens': 110, 'completion_tokens': 25, 'total_tokens': 135},
                {'finish_reason': 'stop', 'http_status': 200},
                [],
            )

        ctrl = self._build_controller(script)
        ctrl.c['behavior']['segment_chat_replies'] = True
        ctrl.c['behavior']['_natural_segment_replies'] = True
        ctrl.c['behavior']['segment_max_parts'] = 3
        ctrl.c['behavior']['segment_delay_seconds'] = 0.0
        ctrl.ingest({
            'post_type': 'message', 'message_type': 'group',
            'group_id': 100000002, 'user_id': 100000001, 'self_id': 100000000,
            'message_id': 'poke:multi:1', 'time': self.clock_now,
            'message': [{'type': 'at', 'data': {'qq': '100000000'}}, {'type': 'text', 'data': {'text': ' 拍了拍你'}}],
        })
        self.assertTrue(ctrl.process_one(force=True))
        # Expect: send_poke + bubble 0 + bubble 1 = 3 DONE permits, driver_action='sent', event_context cleared
        self.assertEqual(len(self.sim.handoffs), 3)
        self.assertEqual([h['message']['action'] if h['message']['kind'] == 'qq_action' else 'msg' for h in self.sim.handoffs], ['send_poke', 'msg', 'msg'])
        with self.access.connect() as db:
            permits = [dict(r) for r in db.execute('SELECT state FROM dispatch_permits ORDER BY created').fetchall()]
            actions = [dict(r) for r in db.execute('SELECT message_key,status FROM driver_actions ORDER BY created').fetchall()]
        self.assertEqual([p['state'] for p in permits], ['DONE', 'DONE', 'DONE'])
        self.assertEqual(actions, [{'message_key': 'poke:multi:1', 'status': 'sent'}])
        self.assertIsNone(getattr(ctrl.sender._event_context, 'guard', None))


if __name__ == '__main__':
    unittest.main()
