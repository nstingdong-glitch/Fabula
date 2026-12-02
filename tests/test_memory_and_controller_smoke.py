"""Automated smoke tests for controller.py, hippocampus.py, and memory_facts.py (DK-H6)."""
import datetime
import json
import math
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

FABULA_ROOT = Path(__file__).resolve().parents[1]
if str(FABULA_ROOT) not in sys.path:
    sys.path.insert(0, str(FABULA_ROOT))
CONTROLLER_ROOT = FABULA_ROOT / 'controller'
if str(CONTROLLER_ROOT) not in sys.path:
    sys.path.insert(0, str(CONTROLLER_ROOT))

import controller as ctrl
import provider_profiles
import research
from chatlocal import config as cfg
from chatlocal import controller_model, memory_facts
from chatlocal.hippocampus import Hippocampus, parse_relative_day_window
from chatlocal.store import Store as ChatStore


def _base_controller_cfg(*, base_url='https://generativelanguage.googleapis.com/v1beta/openai',
                         model_name='gemini-3.8-flash', provider='gemini'):
    return {
        'mode': 'live',
        'model': {
            'base_url': base_url,
            'name': model_name,
            'provider': provider,
            'key_env': 'TEST_MODEL_KEY',
            'timeout_seconds': 30,
            'max_input_tokens': 32000,
            'max_output_tokens': 4096,
            'max_payload_bytes': 65536,
        },
        'budget': {
            'requests_per_hour': 100,
            'tokens_per_hour': 500000,
            'requests_per_day': 1000,
            'tokens_per_day': 5000000,
            'daily_usd': 50.0,
            'input_usd_per_million_ceiling': 1.0,
            'output_usd_per_million_ceiling': 2.0,
            'price_safety_factor': 1.0,
        },
        'behavior': {'request_gap_seconds': 0},
        'search': {'per_hour': 10, 'per_day': 50, 'price_usd_per_request': 0.01},
    }


class ControllerSmokeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='fabula-ctrl-smoke-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.store = ctrl.Store(str(self.root / 'ctrl.sqlite3'))
        self.addCleanup(self.store.close)

    def test_gemini_thinking_budget_settlement_and_cap_warning(self):
        gemini_cfg = _base_controller_cfg(
            base_url='https://generativelanguage.googleapis.com/v1beta/openai',
            model_name='gemini-3.8-flash',
            provider='gemini',
        )

        # 1. Hidden thinking tokens within Gemini's 24576 thinking_cap settle cleanly with no warning
        attempt1, reason1, _ = self.store.reserve(
            gemini_cfg, 10000, 1000.0, allow_immediate=True, output_bound=2048, input_token_bound=10000
        )
        self.assertIsNotNone(attempt1, reason1)
        ok1 = self.store.finish(
            gemini_cfg,
            attempt1,
            {'prompt_tokens': 2000, 'completion_tokens': 150, 'total_tokens': 10000},
            'complete',
        )
        self.assertTrue(ok1)
        self.assertEqual(self.store.get('circuit'), '')
        self.assertIsNone(self.store.last_finish_warning)
        row1 = self.store.db.execute(
            'SELECT status, tokens, cost_micro, actual_input, actual_output FROM attempts WHERE id=?',
            (attempt1,),
        ).fetchone()
        expected_cost1 = math.ceil((2000 * 1.0 + 8000 * 2.0) * 1.0)
        self.assertEqual(row1, ('complete', 10000, expected_cost1, 2000, 8000))

        # 2. Hidden thinking tokens exceeding 24576 still bill actual consumption and emit warning without tripping circuit
        attempt2, reason2, _ = self.store.reserve(
            gemini_cfg, 10000, 1010.0, allow_immediate=True, output_bound=2048, input_token_bound=10000
        )
        self.assertIsNotNone(attempt2, reason2)
        ok2 = self.store.finish(
            gemini_cfg,
            attempt2,
            {'prompt_tokens': 1000, 'completion_tokens': 120, 'total_tokens': 27000},
            'complete',
        )
        self.assertTrue(ok2)
        self.assertEqual(self.store.get('circuit'), '')
        self.assertIsNotNone(self.store.last_finish_warning)
        self.assertEqual(self.store.last_finish_warning['reason'], 'usage_exceeds_reservation')
        self.assertEqual(self.store.last_finish_warning['thinking_cap'], 24576)
        self.assertEqual(self.store.last_finish_warning['billed_output'], 26000)

        # 3. Non-default-thinking custom model uses tighter 4096 thinking_cap
        custom_cfg = _base_controller_cfg(
            base_url='https://gateway.custom.example/v1',
            model_name='custom-chat',
            provider='custom',
        )
        attempt3, reason3, _ = self.store.reserve(
            custom_cfg, 10000, 1020.0, allow_immediate=True, output_bound=2048, input_token_bound=10000
        )
        self.assertIsNotNone(attempt3, reason3)
        ok3 = self.store.finish(
            custom_cfg,
            attempt3,
            {'prompt_tokens': 1000, 'completion_tokens': 100, 'total_tokens': 9000},
            'complete',
        )
        self.assertTrue(ok3)
        self.assertIsNotNone(self.store.last_finish_warning)
        self.assertEqual(self.store.last_finish_warning['reason'], 'usage_exceeds_reservation')
        self.assertEqual(self.store.last_finish_warning['thinking_cap'], 4096)

        # 4. Custom gateway omitting usage falls back to conservative reservation estimate without tripping circuit
        attempt4, reason4, _ = self.store.reserve(
            custom_cfg, 10000, 1030.0, allow_immediate=True, output_bound=2048, input_token_bound=10000
        )
        self.assertIsNotNone(attempt4, reason4)
        self.assertTrue(self.store.finish(custom_cfg, attempt4, None, 'complete'))
        self.assertEqual(self.store.get('circuit'), '')
        self.assertEqual(self.store.last_finish_warning['reason'], 'usage_missing_estimated')

        # 5. Underreported total_tokens < prompt + completion fails and trips usage_invalid circuit
        attempt5, reason5, _ = self.store.reserve(
            gemini_cfg, 10000, 1040.0, allow_immediate=True, output_bound=2048, input_token_bound=10000
        )
        self.assertIsNotNone(attempt5, reason5)
        self.assertFalse(
            self.store.finish(
                gemini_cfg,
                attempt5,
                {'prompt_tokens': 2000, 'completion_tokens': 300, 'total_tokens': 2100},
                'complete',
            )
        )
        self.assertEqual(self.store.get('circuit'), 'usage_invalid')

    def test_custom_host_isolation_and_url_boundaries(self):
        # 1. model_url / local_url(https_only=True) allows HTTPS custom hosts and loopback HTTP,
        #    while blocking plaintext remote HTTP, embedded credentials, query/fragment, and non-loopback OneBot
        self.assertEqual(
            ctrl.model_url('https://custom-llm.example.com/v1/'),
            'https://custom-llm.example.com/v1',
        )
        self.assertEqual(
            ctrl.model_url('http://127.0.0.1:11434/v1'),
            'http://127.0.0.1:11434/v1',
        )
        for bad_model_url in (
            'http://custom-llm.example.com/v1',
            'http://10.0.0.8:8000/v1',
            'https://user:pass@custom-llm.example.com/v1',
            'https://custom-llm.example.com/v1?api_key=leak',
            'https://custom-llm.example.com/v1#frag',
        ):
            with self.assertRaises(provider_profiles.ProviderConfigError) as ctx:
                ctrl.model_url(bad_model_url)
            self.assertEqual(ctx.exception.code, 'address')

        # OneBot endpoint stays strictly loopback HTTP
        self.assertEqual(ctrl.local_url('http://127.0.0.1:3000/'), 'http://127.0.0.1:3000')
        for bad_onebot in ('http://192.168.1.9:3000', 'https://127.0.0.1:3000', 'http://example.com:3000'):
            with self.assertRaises(ValueError):
                ctrl.local_url(bad_onebot)

        # 2. Cross-host API key isolation: a key saved for host A must never be sent to custom host B
        mismatched_settings = {
            'API_BASE': 'https://evil-custom.example.com/v1',
            'MODEL': 'custom-model-1',
            'API_KEY': 'sk-bound-to-original-host',
            'API_KEY_HOST': 'api.deepseek.com',
            'PROVIDER': 'custom',
        }
        with self.assertRaises(provider_profiles.ProviderConfigError) as resolve_exc:
            provider_profiles.resolve(mismatched_settings)
        self.assertEqual(resolve_exc.exception.code, 'key_host_mismatch')

        binding = controller_model.ModelBinding(
            ctrl,
            _base_controller_cfg(base_url='https://api.deepseek.com', model_name='deepseek-chat', provider='deepseek'),
            runtime=SimpleNamespace(),
            load=lambda: mismatched_settings,
        )
        with self.assertRaises(ctrl.ModelFailure) as snap_exc:
            binding.snapshot()
        self.assertEqual(snap_exc.exception.kind, 'key_host_mismatch')

        # Matching host succeeds as custom provider with conservative defaults
        matched_settings = dict(mismatched_settings, API_KEY_HOST='evil-custom.example.com')
        binding_ok = controller_model.ModelBinding(
            ctrl,
            _base_controller_cfg(base_url='https://evil-custom.example.com/v1', model_name='custom-model-1', provider='custom'),
            runtime=SimpleNamespace(),
            load=lambda: matched_settings,
        )
        client = binding_ok.snapshot()
        self.assertEqual(client.provider, 'custom')
        self.assertFalse(client.capabilities['json_mode'])
        self.assertEqual(client.capabilities['tool_choice'], 'auto_only')

        # 3. research.public_url blocks loopback, private LAN, and internal/non-HTTPS hosts
        for blocked_url in (
            'http://example.com/page',
            'https://127.0.0.1/secret',
            'https://10.0.0.1/admin',
            'https://192.168.1.1/router',
            'https://localhost/internal',
            'https://printer.local/status',
            'https://meta.internal/keys',
        ):
            self.assertFalse(research.public_url(blocked_url), f'URL should be blocked: {blocked_url}')

    def test_task_manager_preserves_final_result_and_tokens_past_400_log_lines(self):
        project_dir = self.root / 'project'
        project_dir.mkdir(parents=True, exist_ok=True)
        emitter_py = self.root / 'emit_500_lines.py'
        emitter_py.write_text(
            'import json, sys\n'
            '_ = sys.stdin.read()\n'
            'print(json.dumps({"type": "step", "totalTokens": 120}), flush=True)\n'
            'print(json.dumps({"type": "final", "text": "FINAL_MARKER_SURVIVED_OVER_400_LINES"}), flush=True)\n'
            'for i in range(460):\n'
            '    print(json.dumps({"type": "log", "seq": i, "msg": "verbose step output"}), flush=True)\n'
            'print(json.dumps({"type": "status", "phase": "step_end", "usage": {"totalTokens": 80}}), flush=True)\n',
            encoding='utf-8',
        )
        dsh_cmd = self.root / 'fake_dsh.cmd'
        dsh_cmd.write_text(
            f'@echo off\r\n"{sys.executable}" "{emitter_py}"\r\n',
            encoding='utf-8',
        )

        task_cfg = {
            'mode': 'live',
            'state_directory': str(self.root),
            'budget': {
                'daily_usd': 50.0,
                'input_usd_per_million_ceiling': 1.0,
                'output_usd_per_million_ceiling': 2.0,
                'price_safety_factor': 1.0,
            },
            'admin': {
                'admin_qq': '100001',
                'tasks': {
                    'enabled': True,
                    'dsh_cmd': str(dsh_cmd),
                    'guard_required': False,
                    'timeout_seconds': 30,
                    'max_requests': 10,
                    'max_tokens': 10000,
                    'max_usd_per_task': 1.0,
                    'queue_limit': 3,
                    'max_output_bytes': 262144,
                },
            },
        }

        audit_events = []

        class _StubAudit:
            def write(self, event, **fields):
                audit_events.append((event, fields))

        class _StubSender:
            def __init__(self):
                self.private_messages = []
                self.counter = 0

            def send_private_text(self, user_id, text):
                self.counter += 1
                self.private_messages.append((user_id, text))
                return f'pm-{self.counter}'

        sender = _StubSender()
        tm = ctrl.TaskManager(task_cfg, self.store, _StubAudit(), sender)
        task_id, submit_state = tm.submit(str(project_dir), '运行长日志任务检查', 'msg-400-lines')
        self.assertEqual(submit_state, 'queued')
        task = self.store.task_get(task_id)
        self.assertIsNotNone(task)

        tm._run(task)

        finished = self.store.task_get(task_id)
        self.assertEqual(finished['status'], 'done')
        self.assertEqual(finished['tokens'], 200)
        self.assertIn('FINAL_MARKER_SURVIVED_OVER_400_LINES', finished['output'])
        self.assertTrue(
            any('FINAL_MARKER_SURVIVED_OVER_400_LINES' in msg for _, msg in sender.private_messages),
            f'Final result missing from private notifications: {sender.private_messages}',
        )


class MemoryFactsAndHippocampusSmokeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='fabula-memory-smoke-')
        self.addCleanup(self.tmp.cleanup)
        self.data_dir = Path(self.tmp.name).resolve() / 'data'
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def _insert_message(self, store, *, conv_id, sender_id, sender, ts_ms, content, source_id, is_self=0):
        with store.connect() as db:
            db.execute(
                '''INSERT INTO messages(dedup_key,platform,conversation_id,conversation,sender_id,sender,
                   timestamp,content,is_self,source_id,conversation_type)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    f'dedup:{conv_id}:{source_id}',
                    'qq',
                    conv_id,
                    '记忆冒烟测试群',
                    sender_id,
                    sender,
                    ts_ms,
                    content,
                    is_self,
                    source_id,
                    'group',
                ),
            )

    def test_memory_facts_save_retrieve_update_delete_and_source_invalidation(self):
        # Verify conservative local fact extraction helper
        extracted_pref = memory_facts.stable('我平时爱吃辣火锅，不能吃香菜')
        self.assertIsNotNone(extracted_pref)
        self.assertEqual(extracted_pref['nature'], 'preference')
        self.assertIsNone(memory_facts.stable('你平时喜欢吃什么？'))
        self.assertIsNone(memory_facts.stable('我喜欢看 https://example.com/a'))

        with patch.object(cfg, 'DATA', self.data_dir):
            store = ChatStore(self.data_dir / 'chats.sqlite3')
            enabled = {'enabled': True}
            layer = SimpleNamespace(store=store, control=lambda: dict(enabled))
            facts = memory_facts.Facts(layer)

            conv_id = '10001:group:20002'
            now_ms = int(time.time() * 1000)
            self._insert_message(
                store,
                conv_id=conv_id,
                sender_id='30001',
                sender='阿明',
                ts_ms=now_ms - 5000,
                content='请记住我平时最爱喝冰美式，不加糖。',
                source_id='fact-src-1',
            )
            self._insert_message(
                store,
                conv_id=conv_id,
                sender_id='30001',
                sender='阿明',
                ts_ms=now_ms - 2000,
                content='纠正一下，我最近改喝热拿铁了。',
                source_id='fact-src-2',
            )
            self._insert_message(
                store,
                conv_id=conv_id,
                sender_id='30002',
                sender='小红',
                ts_ms=now_ms - 1000,
                content='请记住我家猫咪叫糯米。',
                source_id='fact-src-3',
            )

            target = {'platform': 'qq', 'conversation_id': conv_id, 'kind': 'group'}

            # Save fact backed by a real source message
            saved = facts.save(
                target,
                source_id='fact-src-1',
                text='阿明最爱喝冰美式，不加糖',
                proposer='30001',
                nature='preference',
            )
            self.assertTrue(saved['saved'])
            fid = saved['id']
            scope_id = saved['scope_id']

            # Duplicate save for the same source_id is idempotent
            dup = facts.save(
                target,
                source_id='fact-src-1',
                text='阿明最爱喝冰美式，不加糖',
                proposer='30001',
                nature='preference',
            )
            self.assertFalse(dup['saved'])
            self.assertEqual(dup['id'], fid)

            # Retrieve via query finds the fact with source attribution
            hits = facts.retrieve(dict(target, content='阿明平时爱喝什么冰美式'))
            self.assertTrue(any(item['id'] == fid and '冰美式' in item['summary'] for item in hits))
            self.assertEqual(hits[0]['sources'][0]['message_id'], 'fact-src-1')

            # Listing returns stored facts with source records
            listed = facts.listing(scope_id)
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]['id'], fid)

            # Update increments revision and updates retrieval content; stale revision is rejected
            with self.assertRaises(ValueError):
                facts.update(fid, '错误版本号更新', revision=99)

            edited = facts.update(
                fid,
                '阿明现在改喝热拿铁，不喝冰美式了',
                revision=1,
                source_id='fact-src-2',
                target=target,
                operator='30001',
            )
            self.assertEqual(edited['revision'], 2)
            self.assertTrue(edited['valid'])
            hits_after_edit = facts.retrieve(dict(target, content='热拿铁'))
            self.assertTrue(any(item['id'] == fid and '热拿铁' in item['summary'] for item in hits_after_edit))

            # Soft-delete marks fact invalid and hides it from retrieve
            deleted = facts.update(fid, '', revision=2, delete=True)
            self.assertFalse(deleted['valid'])
            self.assertEqual(facts.retrieve(dict(target, content='热拿铁')), [])

            # Source-message deletion trigger automatically invalidates backed fact
            saved2 = facts.save(
                target,
                source_id='fact-src-3',
                text='小红家猫咪叫糯米',
                proposer='30002',
                nature='explicit',
            )
            self.assertTrue(saved2['saved'])
            self.assertTrue(any(item['id'] == saved2['id'] for item in facts.retrieve(dict(target, content='猫咪糯米'))))
            with store.connect() as db:
                db.execute("DELETE FROM messages WHERE source_id='fact-src-3'")
            self.assertEqual(facts.retrieve(dict(target, content='猫咪糯米')), [])

            # Disabling long-term memory blocks saves and returns empty retrieval
            enabled['enabled'] = False
            self.assertEqual(facts.retrieve(dict(target, content='冰美式')), [])
            with self.assertRaises(ValueError):
                facts.save(target, source_id='fact-src-1', text='关闭时不可保存', proposer='30001')

    def test_hippocampus_consolidate_recall_profiles_and_air_reading(self):
        tz8 = datetime.timezone(datetime.timedelta(hours=8))
        now_dt = datetime.datetime(2026, 12, 2, 15, 0, 0, tzinfo=tz8)
        now_ts = now_dt.timestamp()

        # Temporal parser smoke check
        win_yesterday = parse_relative_day_window('昨天群里聊了啥', now_ts, tz=tz8)
        self.assertIsNotNone(win_yesterday)
        self.assertEqual(win_yesterday['label'], '昨天')
        self.assertEqual(win_yesterday['date'], '2026-12-01')

        with patch.object(cfg, 'DATA', self.data_dir):
            store = ChatStore(self.data_dir / 'chats.sqlite3')
            conv_id = '10001:group:50005'
            base_ms = int((now_ts - 600) * 1000)

            human_msgs = [
                ('30001', '阿明', base_ms, '今天晚上一起去吃成都牛油火锅吧，毛肚鸭肠必点', 'h1'),
                ('30002', '小林', base_ms + 30_000, '好呀，顺便聊聊新显卡超频和Python接口报错怎么调', 'h2'),
                ('30001', '阿明', base_ms + 60_000, '我刚改完Python配置代码，顺手订了火锅包间位置', 'h3'),
                ('30002', '小林', base_ms + 90_000, '太棒了，火锅配冰可乐最舒服，代码bug晚上现场看', 'h4'),
            ]
            for uid, nick, ts_ms, text, sid in human_msgs:
                self._insert_message(
                    store,
                    conv_id=conv_id,
                    sender_id=uid,
                    sender=nick,
                    ts_ms=ts_ms,
                    content=text,
                    source_id=sid,
                )
            # Bot roleplay noise must be ignored during consolidation
            self._insert_message(
                store,
                conv_id=conv_id,
                sender_id='99999',
                sender='【💗小念】',
                ts_ms=base_ms + 120_000,
                content='【💗小念】本小姐来总结一下今天的话题~♡',
                source_id='h-bot',
            )

            hippo = Hippocampus(store, clock=lambda: now_ts, bot_qqs={'99999'})
            summary = hippo.consolidate(conv_id, lookback_hours=48.0, min_messages=3)
            self.assertGreaterEqual(summary['topics_consolidated'], 1)
            self.assertEqual(summary['impressions_updated'], 2)

            topics = hippo.list_topics(conv_id)
            self.assertGreaterEqual(len(topics), 1)
            self.assertNotIn('本小姐', topics[0]['summary'])

            recalled = hippo.recall(conv_id, '今天群里聊了什么火锅', user_id='30001', tz=tz8)
            self.assertIsNotNone(recalled['window'])
            self.assertEqual(recalled['window']['label'], '今天')
            self.assertTrue(recalled['topics'])
            self.assertIsNotNone(recalled['impression'])
            self.assertEqual(recalled['impression']['nickname'], '阿明')
            self.assertGreaterEqual(recalled['impression']['message_count'], 2)

            profiles = hippo.recall_mentioned_profiles(conv_id, '你觉得阿明平时怎么样')
            self.assertTrue(any(p['nickname'] == '阿明' and p['role'] == '本群真人群友' for p in profiles))

            # Air-reading hint detects consecutive bot replies
            hint = Hippocampus.air_reading_hint(
                [
                    SimpleNamespace(user='30001', at=now_ts - 30),
                    SimpleNamespace(user='10001', at=now_ts - 20),
                    SimpleNamespace(user='10001', at=now_ts - 10),
                ],
                bot_qq='10001',
                now=now_ts,
            )
            self.assertEqual(hint['consecutive_bot'], 2)
            self.assertTrue(hint['note'])


if __name__ == '__main__':
    unittest.main()
