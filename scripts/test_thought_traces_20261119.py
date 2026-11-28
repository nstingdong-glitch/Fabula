"""Regression tests for unified model thought-chain & tool-call traces."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / 'controller'):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from fastapi import FastAPI
import httpx

import controller as ctrl_mod
from chatlocal import config as cfg_mod
from chatlocal import daily_routes
from chatlocal import growth_model, llm, model_trial, stage_interaction, tulpa_model, vision
from chatlocal.agent_sessions import Sessions
from chatlocal.budget_ledger import BudgetLedger
from chatlocal.closure import Closure
from chatlocal.controller_actions import PokeGateway
from chatlocal.controller_capabilities import ControllerCapabilities
from chatlocal.controller_managed import complete_gateway_action
from chatlocal.driver_ownership import DriverOwners
from chatlocal.engine_registry import EngineRegistry
from chatlocal.mcp_access import MCPAccess
from chatlocal.mcp_chat_media import ChatMedia
from chatlocal.runtime_control import RuntimeControl
from chatlocal.store import Store
from chatlocal.thought_traces import (
    ThoughtTraces,
    reset_default_traces,
    set_default_traces,
)
from chatlocal.transport_gateway import SimulatedTransport, TransportGateway
from unified_runtime import GatewayTransport, SendFailed, UnifiedRuntime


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
        self.last_reasoning_text = ''

    def complete(self, messages, tools=None, max_output_tokens=None, reasoning_effort=None):
        self.calls += 1
        out = self._fn(self, self.calls, messages, tools)
        if len(out) == 4:
            return out
        return out


class _StubChatService:
    def __init__(self, access):
        with access.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS chat_sessions(id TEXT PRIMARY KEY, active INTEGER NOT NULL DEFAULT 1)')
        self.access = access
        self.actions = SimpleNamespace()
        self.emotion = None
        self.reactions = None
        self.receiver = SimpleNamespace(status=lambda: {'state': 'connected', 'account': '100000000'})
        self.media = ChatMedia(self)


def _route_endpoint(app, path, method):
    for r in app.routes:
        if getattr(r, 'path', None) == path and method.upper() in (getattr(r, 'methods', None) or ()):
            return r.endpoint
    raise AssertionError(f'Route not found: {method} {path}')


def _fake_request(app, *, headers=None, client_host='127.0.0.1', base_url='http://127.0.0.1:7860/'):
    hdrs = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    return SimpleNamespace(
        app=app,
        headers=hdrs,
        client=SimpleNamespace(host=client_host),
        base_url=base_url,
    )


class ThoughtTracesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-thoughts-'))
        self.clock_now = 1_800_000_200.0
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
        set_default_traces(self.closure.thoughts)

    def tearDown(self):
        reset_default_traces()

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
                res = self.gateway.deliver(pid, body, guard=holder.controller.sender.check_event)
                complete_gateway_action(holder.controller, res)
                return res
            raise AssertionError(f'Unexpected {method} {path}')

        runtime = UnifiedRuntime(inproc_api, name='test-ctrl', instance='inst-1', account='100000000')
        runtime.register()
        self.owners.claim('100000000:group:100000002', dict(driver='controller', confirm=True, stop_old=True), control=self.control.snapshot())

        model = _FakeModel(script_fn)
        ctrl = ctrl_mod.Controller(
            cfg, self.ctrl_store, audit, model, runtime=runtime,
            persona='# 星糖\n你是星糖。',
            p203=dict(control=self.control, owners=self.owners),
            closure=self.closure,
            clock=lambda: self.clock_now,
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
            ctrl,
            chat_svc,
            SimpleNamespace(store=self.store, control=lambda: {'enabled': False}),
            vision=False,
            owned=True,
            actions=PokeGateway(ctrl, ctrl.sender),
        )
        return ctrl

    def test_deepseek_sse_generate_captures_reasoning_and_reasoning_only_text(self):
        cfg = _cfg()
        ds = ctrl_mod.DeepSeek(cfg)
        ds.key = 'test-key'
        ds._budget_begin = lambda *a, **kw: None

        sse_ok = (
            b'data: {"choices":[{"delta":{"reasoning_content":"First think about cat memes. "}}]}\n'
            b'data: {"choices":[{"delta":{"content":"{\\"kind\\":\\"chat\\",\\"text\\":\\"hi\\"}"}}]}\n'
            b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":10,"completion_tokens":15,"total_tokens":25,"completion_tokens_details":{"reasoning_tokens":8}}}\n'
            b'data: [DONE]\n'
        )
        class _FakeResp:
            status = 200
            def __init__(self, raw):
                self._lines = raw.splitlines(keepends=True)
                self._idx = 0
                self.fp = None
            def readline(self, n=-1):
                if self._idx >= len(self._lines):
                    return b''
                ln = self._lines[self._idx]
                self._idx += 1
                return ln
            def __enter__(self): return self
            def __exit__(self, *a): return False

        ds.http = SimpleNamespace(open=lambda req, timeout=None: _FakeResp(sse_ok))
        text, usage, metrics = ds.generate([{'role': 'user', 'content': 'hi'}])
        self.assertIn('"kind":"chat"', text)
        self.assertEqual(metrics['reasoning_content'], 'First think about cat memes. ')
        self.assertEqual(metrics['reasoning_chars'], len('First think about cat memes. '))

        sse_only = (
            b'data: {"choices":[{"delta":{"reasoning_content":"Thinking forever without answer"}}]}\n'
            b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n'
            b'data: [DONE]\n'
        )
        ds.http = SimpleNamespace(open=lambda req, timeout=None: _FakeResp(sse_only))
        with self.assertRaises(ctrl_mod.ModelFailure) as ctx:
            ds.generate([{'role': 'user', 'content': 'hi'}])
        self.assertEqual(ctx.exception.kind, 'reasoning_only')
        self.assertEqual(ds.last_reasoning_text, 'Thinking forever without answer')

    def test_group_controller_records_replied_poke_silent_blocked_and_reasoning_only(self):
        mode_state = {'case': 'poke_reply'}

        def script(model_obj, idx, messages, tools):
            case = mode_state['case']
            if case == 'poke_reply':
                if idx == 1:
                    return (
                        '',
                        {'prompt_tokens': 120, 'completion_tokens': 30, 'total_tokens': 150, 'completion_tokens_details': {'reasoning_tokens': 20}},
                        {
                            'finish_reason': 'tool_calls',
                            'http_status': 200,
                            'reasoning_content': '对方拍了拍我，携带秘钥 api_key=TEST_ONLY_REDACTION_VALUE 测试脱敏。决定调用 poke_chat_member 回拍。',
                            'assistant_message': {'role': 'assistant', 'content': '', 'reasoning_content': '对方拍了拍我，携带秘钥 api_key=TEST_ONLY_REDACTION_VALUE'},
                        },
                        [{'id': 'c1', 'type': 'function', 'function': {'name': 'poke_chat_member', 'arguments': '{}'}}],
                    )
                return (
                    json.dumps({'kind': 'chat', 'text': '我也拍回去啦！', 'evidence': 'supported', 'playful': True}, ensure_ascii=False),
                    {'prompt_tokens': 140, 'completion_tokens': 25, 'total_tokens': 165},
                    {'finish_reason': 'stop', 'http_status': 200, 'reasoning_content': '回拍成功后给出轻松一句回复。'},
                    [],
                )
            if case == 'silent':
                return (
                    json.dumps({'kind': 'silent', 'text': ''}, ensure_ascii=False),
                    {'prompt_tokens': 90, 'completion_tokens': 12, 'total_tokens': 102},
                    {'finish_reason': 'stop', 'http_status': 200, 'reasoning_content': '群友自己聊得正欢，这句不用插嘴，输出 silent。'},
                    [],
                )
            if case == 'reasoning_only':
                model_obj.last_reasoning_text = '纯内部推理卡死，还没来得及输出 JSON。'
                raise ctrl_mod.ModelFailure('reasoning_only')
            if case == 'command_chatter':
                return (
                    json.dumps({'kind': 'chat', 'text': '权限不足，管理员命令禁止执行。'}, ensure_ascii=False),
                    {'prompt_tokens': 85, 'completion_tokens': 16, 'total_tokens': 101},
                    {'finish_reason': 'stop', 'http_status': 200, 'reasoning_content': '误复述了一句内部命令提示。'},
                    [],
                )
            if case == 'blocked_poke':
                if getattr(model_obj, '_round', 0) == 0:
                    model_obj._round = 1
                    return (
                        '',
                        {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120},
                        {'finish_reason': 'tool_calls', 'http_status': 200, 'reasoning_content': '尝试再次拍回去'},
                        [{'id': 'c2', 'type': 'function', 'function': {'name': 'poke_chat_member', 'arguments': '{}'}}],
                    )
                model_obj._round = 0
                return (
                    json.dumps({'kind': 'chat', 'text': '哎呀刚刚没拍到，直接回你一句～'}, ensure_ascii=False),
                    {'prompt_tokens': 115, 'completion_tokens': 20, 'total_tokens': 135},
                    {'finish_reason': 'stop', 'http_status': 200, 'reasoning_content': '工具提示 action_not_executed，老实回答。'},
                    [],
                )
            return (json.dumps({'kind': 'silent', 'text': ''}), {'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2}, {'finish_reason': 'stop'}, [])

        ctrl = self._build_controller(script)

        # 1) Poke + reply turn
        ctrl.ingest({
            'post_type': 'message', 'message_type': 'group',
            'group_id': 100000002, 'user_id': 100000001, 'self_id': 100000000,
            'message_id': 'm_poke_1', 'time': self.clock_now,
            'message': [{'type': 'at', 'data': {'qq': '100000000'}}, {'type': 'text', 'data': {'text': ' 拍了拍你'}}],
        })
        self.assertTrue(ctrl.process_one(force=True))

        # 2) Silent turn (direct with no reply)
        self.clock_now += 60
        mode_state['case'] = 'silent'
        res2 = ctrl.ingest({
            'post_type': 'message', 'message_type': 'group',
            'group_id': 100000002, 'user_id': 100000001, 'self_id': 100000000,
            'message_id': 'm_silent_2', 'time': self.clock_now,
            'message': [{'type': 'at', 'data': {'qq': '100000000'}}, {'type': 'text', 'data': {'text': ' 这句你听听就好'}}],
        })
        self.assertEqual(res2, 'queued')
        self.assertTrue(ctrl.process_one(force=True))

        # 3) Reasoning-only failure (captures reasoning_content even when falling back)
        self.clock_now += 60
        mode_state['case'] = 'reasoning_only'
        res3 = ctrl.ingest({
            'post_type': 'message', 'message_type': 'group',
            'group_id': 100000002, 'user_id': 100000001, 'self_id': 100000000,
            'message_id': 'm_ro_3', 'time': self.clock_now,
            'message': [{'type': 'at', 'data': {'qq': '100000000'}}, {'type': 'text', 'data': {'text': ' 测试纯思考'}}],
        })
        self.assertEqual(res3, 'queued')
        self.assertTrue(ctrl.process_one(force=True))

        # 4) Blocked before sending (no reply sent)
        self.clock_now += 60
        mode_state['case'] = 'command_chatter'
        res4 = ctrl.ingest({
            'post_type': 'message', 'message_type': 'group',
            'group_id': 100000002, 'user_id': 100000001, 'self_id': 100000000,
            'message_id': 'm_blk_4', 'time': self.clock_now,
            'message': [{'type': 'at', 'data': {'qq': '100000000'}}, {'type': 'text', 'data': {'text': ' 怎么没权限'}}],
        })
        self.assertEqual(res4, 'queued')
        self.assertTrue(ctrl.process_one(force=True))

        listed = self.closure.thoughts.list_traces()
        self.assertEqual(listed['stats']['total'], 4)
        self.assertEqual(listed['stats']['no_reply_count'], 2)
        self.assertEqual(listed['stats']['with_tools'], 1)

        # Verify scrubbing & ordering (newest first)
        outcomes = [x['outcome'] for x in listed['items']]
        self.assertEqual(outcomes, ['blocked', 'replied', 'silent', 'replied'])

        blk_detail = self.closure.thoughts.get_trace(listed['items'][0]['id'])
        self.assertFalse(blk_detail['has_reply'])
        self.assertEqual(blk_detail['outcome_reason'], 'command_chatter_reply')
        self.assertIn('误复述了一句内部命令提示', blk_detail['steps'][0]['reasoning_content'])

        ro_detail = self.closure.thoughts.get_trace(listed['items'][1]['id'])
        self.assertEqual(ro_detail['steps'][0]['error'], 'reasoning_only')
        self.assertIn('纯内部推理卡死', ro_detail['steps'][0]['reasoning_content'])
        self.assertEqual(ro_detail['steps'][-1]['stage'], 'local_fallback')

        silent_detail = self.closure.thoughts.get_trace(listed['items'][2]['id'])
        self.assertFalse(silent_detail['has_reply'])
        self.assertIn('silent', silent_detail['why_summary'])

        poke_detail = self.closure.thoughts.get_trace(listed['items'][3]['id'])
        self.assertTrue(poke_detail['has_reply'])
        self.assertIn('拍一拍对方', poke_detail['why_summary'])
        self.assertNotIn('api_key=TEST_ONLY_REDACTION_VALUE', json.dumps(poke_detail, ensure_ascii=False))
        self.assertIn('[已脱敏]', poke_detail['steps'][0]['reasoning_content'])
        self.assertEqual([s['kind'] for s in poke_detail['steps'][:3]], ['model', 'tool', 'model'])

        # Linked message closure record knows thought_trace_id
        msg_rows = self.closure.records(record_id=poke_detail['rid'], since=0, limit=1)
        self.assertEqual(msg_rows[0]['data']['thought_trace_id'], poke_detail['id'])

    def test_merged_components_and_http_routes_and_clear_bodies(self):
        # Record representative calls from other components + native agent session
        from chatlocal.thought_traces import record_simple_completion
        record_simple_completion(
            component='growth_reflection', source='reflection', trigger='personal_growth_reflection',
            model='glm-test',
            parsed={'reasoning': '复盘了3轮对话，Bearer tok12345 应脱敏。', 'text': '{"insights":[]}', 'usage': {'prompt_tokens': 50, 'completion_tokens': 20}},
            outcome='completed', input_preview='复盘 3 轮对话', output_preview='生成 0 条反思',
        )
        record_simple_completion(
            component='vision', source='vision', trigger='vision_inspect',
            model='vision-test',
            parsed={'reasoning': '看清了图里的文字', 'text': '{"ocr":"早安"}', 'usage': {'prompt_tokens': 20, 'completion_tokens': 10}},
            outcome='completed', input_preview='识图理解（1 帧）', output_preview='早安',
        )
        # Seed legacy native_agent session DB
        sessions_path = self.tmp / 'agent-sessions.sqlite3'
        sess = Sessions(sessions_path)
        sid = sess.create()
        tid = sess.start(sid, '昨天群里谁发了梗图？', {})
        sess.finish(tid, 'completed', {
            'model': 'ds-agent',
            'reasoning': [{'request': 1, 'text': '先搜索昨天带图片的聊天记录'}],
            'events': [{'type': 'tool_end', 'name': 'search_messages', 'arguments': {'query': '梗图'}, 'result': {'hit_ids': [9]}}],
            'result': {'claims': [{'text': '群友甲发了猫咪梗图', 'evidence_ids': [9]}]},
            'usage': {'prompt_tokens': 80, 'completion_tokens': 30},
        })

        app = FastAPI()
        app.state.tulpa_closure = self.closure
        app.state.tulpa_traces = self.closure.thoughts
        app.state.tulpa_runtime_logs = SimpleNamespace(secrets=[])
        app.state.tulpa_controller = SimpleNamespace(status=lambda: {'receiver': {}, 'settings': {}, 'block_reason': ''})
        app.state.tulpa_snowluma = SimpleNamespace(status=lambda: {})
        app.state.tulpa_runtime = {'control': SimpleNamespace(snapshot=lambda: {})}
        app.state.tulpa_mcp = SimpleNamespace(tools=SimpleNamespace(chat=SimpleNamespace()))

        with patch.object(daily_routes, 'DATA', self.tmp):
            with patch('chatlocal.auto_sticker_import.AutoStickerImport', side_effect=lambda *a, **kw: SimpleNamespace(start=lambda: None, stop=lambda: None)):
                daily_routes.install(app)

            list_ep = _route_endpoint(app, '/api/admin/thoughts', 'GET')
            get_ep = _route_endpoint(app, '/api/admin/thoughts/{trace_pk}', 'GET')
            clear_ep = _route_endpoint(app, '/api/admin/thoughts/clear', 'POST')

            req_get = _fake_request(app)
            res = list_ep(req_get)
            comps = {item['component'] for item in res['items']}
            self.assertTrue({'growth_reflection', 'vision', 'native_agent'}.issubset(comps))
            self.assertNotIn('tok12345', json.dumps(res, ensure_ascii=False))

            # Test no-reply filter includes silent / non-reply items cleanly
            res_growth = list_ep(req_get, outcome='no_reply')
            self.assertTrue(all(not x['has_reply'] for x in res_growth['items']))

            # Detail endpoint on both DB trace and agent-turn trace
            growth_id = next(x['id'] for x in res['items'] if x['component'] == 'growth_reflection')
            detail = get_ep(req_get, growth_id)
            self.assertIn('[已脱敏]', detail['steps'][0]['reasoning_content'])
            agent_detail = get_ep(req_get, 'agent-turn:' + tid)
            self.assertEqual(agent_detail['component'], 'native_agent')
            self.assertEqual(agent_detail['steps'][1]['tool'], 'search_messages')

            # Write route auth boundary (missing x-tulpa-ui header -> 403)
            with self.assertRaises(daily_routes.HTTPException) as ctx403:
                clear_ep(_fake_request(app, headers={'content-type': 'application/json'}), {})
            self.assertEqual(ctx403.exception.status_code, 403)

            # Authorized clear wipes steps/inputs/outputs while preserving counts & timestamps
            cleared = clear_ep(_fake_request(app, headers={'content-type': 'application/json', 'x-tulpa-ui': '1'}), {})
            self.assertTrue(cleared['ok'])
            self.assertEqual(cleared['cleared_rows'], 2)
            after_detail = get_ep(req_get, growth_id)
            self.assertTrue(after_detail['body_cleared'])
            self.assertEqual(after_detail['steps'], [])
            self.assertEqual(after_detail['input_preview'], '')
            self.assertEqual(after_detail['output_preview'], '')
            self.assertIn('一键清空', after_detail['why_summary'])

    def test_frontend_left_nav_and_ui_wiring(self):
        html = (ROOT / 'web' / 'index.html').read_text('utf-8')
        admin_js = (ROOT / 'web' / 'admin-home.js').read_text('utf-8')
        thoughts_js = (ROOT / 'web' / 'thoughts.js').read_text('utf-8')
        thoughts_css = (ROOT / 'web' / 'thoughts.css').read_text('utf-8')
        daily_js = (ROOT / 'web' / 'daily-management.js').read_text('utf-8')

        self.assertIn('/ui/thoughts.css', html)
        self.assertIn('/ui/thoughts.js', html)
        self.assertIn("id: 'thoughts', title: '思维链'", admin_js)
        self.assertIn('openThoughts', admin_js)
        self.assertIn('/api/admin/thoughts/clear', thoughts_js)
        self.assertNotIn('innerHTML', thoughts_js)
        self.assertIn('data-page="thoughts"', thoughts_css)
        self.assertIn('openThoughts', daily_js)


if __name__ == '__main__':
    unittest.main(verbosity=2)
