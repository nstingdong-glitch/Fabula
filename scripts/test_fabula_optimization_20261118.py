"""Offline regression tests for the three Fabula optimization batches."""
import datetime
import json
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'controller')]

from fastapi import FastAPI, HTTPException, Request
from chatlocal import loyalty
from chatlocal.admin_routes import install_admin_routes
from chatlocal.closure import Closure
from chatlocal.delivery_check import install
from chatlocal.participation_stats import view as participation
from chatlocal.runtime_logs import RuntimeLogs
from chatlocal.usage_view import UsageView
from smoke_memory_and_delivery import (
    _FakeHTTPResponse, _IsolatedEnv, _model_resp, ctrl_mod,
)


def local_request(path, headers=(), method='GET'):
    return Request({'type': 'http', 'method': method, 'scheme': 'http', 'path': path,
                    'headers': list(headers), 'server': ('localhost', 80),
                    'client': ('127.0.0.1', 50000), 'query_string': b''})


class ModelAuditPrivacy(unittest.TestCase):
    markers = ('BODY_CANARY_Q7V2', 'REASONING_CANARY_Q7V2', 'ARGUMENT_CANARY_Q7V2')

    def setUp(self):
        self.env = _IsolatedEnv('optimization-audit')
        self.addCleanup(self.env.close)

    def event(self):
        now = self.env.clock_val[0]
        event = ctrl_mod.Event('100000002', '100000001', 'test-incoming', '帮我总结昨天群聊',
                               now, now, True, False, 0)
        event.record_id = 'b' * 64
        return event

    def audit_rows(self):
        rows = []
        for path in sorted((self.env.tmp / 'audit').glob('audit.jsonl*')):
            rows.extend(json.loads(s) for s in path.read_text(encoding='utf-8').splitlines())
        for value in self.markers:
            self.assertNotIn(value, json.dumps(rows))
        return [r for r in rows if r['event'] == 'model_complete']

    def test_tool_turn_keeps_protocol_in_memory_and_filters_rotated_audit(self):
        body, reasoning, argument = self.markers
        final_answer = {'kind': 'discussion', 'text': '昨天主要在聊午饭和读书。'+body,
                        'sources': [], 'evidence': 'supported', 'playful': False}

        def handler(payload):
            if not any(m.get('role') == 'tool' for m in payload['messages']):
                self.assertFalse(payload['stream'])
                return _model_resp(payload, '', tool_calls=[{
                    'id': 'history-call', 'type': 'function',
                    'function': {'name': 'search_group_history',
                                 'arguments': json.dumps({'date': '昨天', 'query': argument})},
                }], reasoning=reasoning)
            return _model_resp(payload, final_answer)

        model = self.env.attach_model(handler)
        self.env.audit.log.handlers[0].maxBytes = 550
        event = self.event()
        event.text = '星糖，帮我总结昨天群里发生了什么'
        self.env.ctrl.history[event.group].append(event)
        self.env.ctrl._reply(event)
        self.assertEqual(event.delivery_state, 'sent')
        messages = model.http.requests[1]['messages']
        assistant = next(message for message in messages if message.get('tool_calls'))
        self.assertEqual(assistant['reasoning_content'], reasoning)
        self.assertIn(argument, assistant['tool_calls'][0]['function']['arguments'])
        self.assertTrue((self.env.tmp / 'audit/audit.jsonl.1').is_file())
        rows = self.audit_rows()
        self.assertIn('tool_calls', {r['finish_reason'] for r in rows})
        self.assertIn('stop', {r['finish_reason'] for r in rows})
        for row in rows:
            self.assertGreater(row['input_tokens'], 0)
            self.assertGreaterEqual(row['model_total_ms'], 0)
            self.assertRegex(row['request_id'], r'^b{64}:\d+$')

    def test_streamed_answer_and_blank_repair_use_same_filter(self):
        body, reasoning, _ = self.markers
        calls = []

        def handler(payload):
            self.assertTrue(payload['stream'])
            calls.append(1)
            if len(calls) == 1:
                return _model_resp(payload, '  ')
            result = _model_resp(payload, body)
            private_delta = 'data: ' + json.dumps({
                'choices': [{'delta': {'reasoning_content': reasoning}, 'finish_reason': None}],
            }) + '\n'
            return _FakeHTTPResponse(private_delta.encode() + result.read())

        self.env.attach_model(handler)
        event = self.event()
        result = self.env.ctrl._model_call(event, [{'role': 'user', 'content': event.text}])
        self.assertEqual(result['text'], body)
        self.assertEqual(len(calls), 2)
        rows = self.audit_rows()
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[-1]['blank_repair'])
        self.assertEqual(rows[-1]['stream'], 'sse')
        self.assertEqual(rows[-1]['reasoning_chars'], len(reasoning))

    def test_nested_fields_and_legacy_diagnostic_export(self):
        body, reasoning, argument = self.markers
        self.env.audit.write(
            'model_complete', input_tokens=12, output_tokens=5, model_total_ms=2.3,
            assistant_message={'content': body, 'tool_calls': [{'arguments': argument}]},
            reasoning_content=reasoning, finish_reason=body, payload_fields=[argument],
            usage_coverage={'prompt_tokens': True, 'total_tokens': body, reasoning: True},
            request_meta={'request_id': 'a' * 64 + ':1', 'turn_id': body, 'image_bytes': 88},
            tool_choice_mode={'type': 'function', 'function': {'name': argument}},
        )
        rows = self.audit_rows()
        self.assertEqual(rows[0]['usage_coverage'], {'prompt_tokens': True})
        self.assertEqual(rows[0]['tool_choice_mode'], 'named')
        self.assertEqual(rows[0]['image_bytes'], 88)
        self.assertNotIn('finish_reason', rows[0])

        # Run export against the old and new audit formats together.
        data = self.env.tmp / 'diagnostic-data'
        (data / 'controller').mkdir(parents=True)
        legacy = dict(rows[0], assistant_message={'content': body, 'tool_calls': [argument]},
                      reasoning_content=reasoning)
        (data / 'controller/audit.jsonl').write_text(
            '\n'.join(json.dumps(record) for record in [rows[0], legacy]) + '\n', encoding='utf-8')
        logs = RuntimeLogs(self.env.tmp, data)
        self.addCleanup(logs.close)
        mock_component = SimpleNamespace(status=lambda: {})
        app = SimpleNamespace(state=SimpleNamespace(tulpa_controller=mock_component,
                                                    tulpa_snowluma=mock_component))
        exported = json.dumps(logs.export(app))
        for marker in self.markers:
            self.assertNotIn(marker, exported)
        self.assertIn('legacy_model_complete', exported)


class GrowthUsageProjection(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        self.ledger = self.data / 'mcp-access.sqlite3'
        self.chats = self.data / 'chats.sqlite3'
        self.now = datetime.datetime.now().timestamp() - 1
        self.usage = UsageView(self.data, self.chats)
        with closing(sqlite3.connect(self.ledger)) as db, db:
            db.execute('CREATE TABLE budget_reservations(id TEXT PRIMARY KEY, source TEXT, '
                       'call_id TEXT, state TEXT, created REAL, estimated_tokens INTEGER, '
                       'committed_tokens INTEGER, detail TEXT)')
            self.add_receipt(db, 'settled', committed=14, outcome='reflection_invalid')
            self.add_receipt(db, 'linked', committed=20)
            self.add_receipt(db, 'unknown', committed=40, confirmed=False)
            self.add_receipt(db, 'reserved', state='RESERVED', confirmed=False)
            self.add_receipt(db, 'released', state='RELEASED', confirmed=False)
            self.add_receipt(db, 'ordinary', purpose='', committed=24)
            self.add_receipt(db, 'controller', source='controller', purpose='', committed=45)
        with closing(sqlite3.connect(self.chats)) as db, db:
            db.execute('CREATE TABLE tulpa_history(id INTEGER PRIMARY KEY, scope_id INTEGER, '
                       'kind TEXT, created_at REAL, details TEXT)')
            for key, total in [('linked', 20), ('ordinary', 24)]:
                receipt = {'usage': {'total_tokens': total, 'prompt_tokens': total - 4,
                                     'completion_tokens': 4, '_budget_reservation_id': key}}
                db.execute('INSERT INTO tulpa_history(scope_id,kind,created_at,details) VALUES(?,?,?,?)',
                           (1, 'automatic', self.now, json.dumps(receipt)))

    def add_receipt(self, db, key, *, source='memory', purpose='personal_growth_reflection',
                    state='COMMITTED', committed=0, confirmed=True, outcome='done'):
        detail = {'phase': 'model', 'purpose': purpose, 'outcome': outcome, 'model': 'test-model'}
        if confirmed:
            detail.update(receipt_at=self.now, usage={'prompt_tokens': committed - 4, 'completion_tokens': 4})
        db.execute('INSERT INTO budget_reservations VALUES(?,?,?,?,?,?,?,?)',
                   (key, source, 'call:' + key, state, self.now, 40, committed, json.dumps(detail)))

    def test_central_receipts_count_once_and_never_write_back(self):
        before = self.ledger.read_bytes()
        for _ in range(2):
            records = {r['id']: r for r in self.usage.records()['items']}
            self.assertEqual(len(records), 6)
            self.assertEqual(records['growth-reflection:settled']['total_tokens'], 14)
            self.assertIsNone(records['growth-reflection:unknown']['total_tokens'])
            self.assertEqual(records['growth-reflection:unknown']['pending_unknown_tokens'], 40)
            self.assertIsNone(records['growth-reflection:reserved']['total_tokens'])
            self.assertEqual(records['growth-reflection:reserved']['reserved_tokens'], 40)
            self.assertNotIn('growth-reflection:linked', records)
            self.assertNotIn('growth-reflection:released', records)
        self.assertEqual(self.ledger.read_bytes(), before)

    def test_growth_filter_and_breakdown_through_admin_api(self):
        app = FastAPI()
        install_admin_routes(app, store=object(), access=object(), personas=object(),
                             usage=self.usage, permissions=object())
        routes = {route.path: route.endpoint for route in app.routes}
        summary_path = '/api/admin/usage/summary'
        requests_path = '/api/admin/usage/requests'
        summary = routes[summary_path](local_request(summary_path))
        page = routes[requests_path](local_request(requests_path), component='growth_reflection')
        self.assertEqual(page['total'], 3)
        self.assertEqual(sorted(r['total_tokens'] for r in page['items'] if r['total_tokens'] is not None), [14])
        self.assertIn('成长反思', json.dumps(summary, ensure_ascii=False))


class DirectMentionScheduling(unittest.TestCase):
    group, bot, member = '100000002', '100000000', '20202'

    def setUp(self):
        self.env = _IsolatedEnv('optimization-scheduling')
        self.addCleanup(self.env.close)
        self.ctrl = self.env.ctrl
        self.ctrl.c['admin']['presence_check'] = False
        self.ctrl.c['behavior']['batch_seconds'] = 1.5
        self.ctrl.social.observe_group_master(self.group, True, note='fixture')
        self.model_starts, self.confirmed = [], []

        def reply(event):
            self.model_starts.append(self.ctrl.clock())
            self.env.clock_val[0] += 8
            self.env.clock_val[0] += 4
            self.confirmed.append((event.mid, self.ctrl.clock()))
            event.delivery_state = 'sent'

        self.ctrl._reply = reply

    def raw(self, mid, text='', *, at=True, picture=False):
        parts = [{'type': 'at', 'data': {'qq': self.bot}}] if at else []
        if text:
            parts.append({'type': 'text', 'data': {'text': text}})
        if picture:
            parts.append({'type': 'image', 'data': {'file': 'fixture.png'}})
        return {'post_type': 'message', 'message_type': 'group', 'self_id': int(self.bot),
                'group_id': int(self.group), 'user_id': int(self.member), 'message_id': mid,
                'time': int(self.ctrl.clock()), 'message': parts, 'sender': {'nickname': '测试群友'}}

    def test_complete_native_mention_starts_sooner_for_same_simulated_durations(self):
        with patch.object(self.ctrl, '_immediate_mention', return_value=False):
            baseline = self.ctrl.clock()
            self.assertEqual(self.ctrl.ingest(self.raw('before', '今天的读书会几点？')), 'queued')
            self.assertFalse(self.ctrl.process_one())
            self.env.clock_val[0] += 1.5
            self.assertTrue(self.ctrl.process_one())
        self.assertEqual(self.model_starts[0] - baseline, 1.5)
        self.assertEqual(self.confirmed[0][1] - baseline, 13.5)

        self.env.clock_val[0] += 100
        baseline = self.ctrl.clock()
        raw = self.raw('after', '明天的读书会在哪儿？')
        self.assertEqual(self.ctrl.ingest(raw), 'queued')
        self.assertTrue(self.ctrl.process_one())
        self.assertEqual(self.model_starts[1] - baseline, 0)
        self.assertEqual(self.confirmed[1][1] - baseline, 12)
        self.assertEqual(self.ctrl.ingest(raw), 'duplicate')
        self.assertFalse(self.ctrl.process_one())
        self.assertEqual([mid for mid, _ in self.confirmed], ['before', 'after'])

    def test_pending_room_can_be_advanced_by_new_mention_without_bypassing_cooldown(self):
        now = self.ctrl.clock()
        old = ctrl_mod.Event(self.group, self.member, 'held', '普通聊天', now, now, False, False, 0)
        self.ctrl.pending[self.group] = (old, now + 8)
        self.assertEqual(self.ctrl.ingest(self.raw('priority', '晚上在哪集合？')), 'batch_coalesced')
        event, due = self.ctrl.pending[self.group]
        self.assertEqual((event.mid, due), ('priority', now))

        self.ctrl.pending[self.group] = (old, now + 6)
        with patch.object(self.ctrl.store, 'send_block', return_value=('send_cooldown', 6)):
            self.assertEqual(self.ctrl.ingest(self.raw('cooldown', '准备几点关门？')), 'batch_coalesced')
        self.assertEqual(self.ctrl.pending[self.group][1], now + 6)
        self.assertFalse(self.ctrl.process_one())

    def test_caption_and_unfinished_keep_wait_but_busy_native_text_is_due_now(self):
        now = self.ctrl.clock()
        self.assertEqual(self.ctrl.ingest(self.raw('image', picture=True)), 'queued')
        due = self.ctrl.pending[self.group][1]
        self.assertAlmostEqual(due - now, 2.2, places=5)
        self.assertFalse(self.ctrl.process_one())
        self.assertEqual(self.ctrl.ingest(self.raw('caption', '这是刚拍的云。', at=False)), 'batch_coalesced')
        self.assertEqual(self.ctrl.pending[self.group][1], due)

        self.ctrl.pending.clear()
        self.assertEqual(self.ctrl.ingest(self.raw('unfinished', '我跟你说')), 'queued')
        self.assertEqual(self.ctrl.pending[self.group][1] - now, 2)
        self.ctrl.pending.clear()
        active = ctrl_mod.Event(self.group, self.member, 'in-flight', '最早的问题', now, now, True, False, 0)
        self.ctrl.inflight.add(self.group)
        self.ctrl.active_events[self.group] = active
        self.assertEqual(self.ctrl.ingest(self.raw('correction', '改问一下周六几点？')), 'inflight_queued')
        self.assertTrue(active.superseded)
        self.assertEqual(self.ctrl.pending[self.group][1], now)
        self.assertFalse(self.ctrl.process_one())

    def test_native_quote_of_self_starts_immediately_but_other_quote_stays_observation(self):
        now = self.ctrl.clock()
        sid = self.ctrl.store.new_send('group-fixture', 'user-fixture', False, now - 100)
        self.ctrl.store.sent(sid, 'own-quoted-reply')
        other = self.raw('other', '那下一步怎么弄？', at=False)
        other['message'].insert(0, {'type':'reply', 'data': {'id':'other-quoted-reply'}})
        self.assertEqual(self.ctrl.ingest(other), 'private_or_other_dialogue')
        own = self.raw('own', '那第二步怎么弄？', at=False)
        own['message'].insert(0, {'type':'reply', 'data': {'id':'own-quoted-reply'}})
        self.assertEqual(self.ctrl.ingest(own), 'queued')
        event, due = self.ctrl.pending[self.group]
        self.assertEqual((event.trigger, due), ('native_reply', now))
        self.assertTrue(self.ctrl.process_one())
        self.assertEqual(self.confirmed, [('own', now+12)])

    def test_busy_admin_comment_cannot_replace_native_request_or_preempt_a_direct_send(self):
        now = self.ctrl.clock()
        active = ctrl_mod.Event(self.group, self.member, 'active', '这段怎么改？',
                                now, now, True, False, 0, trigger='native_at')
        active.send_started = True
        self.ctrl.inflight.add(self.group)
        self.ctrl.active_events[self.group] = active
        self.assertEqual(self.ctrl.ingest(self.raw('direct', '晚上几点关门？')), 'inflight_queued')
        note = self.raw('admin', '新的版本太贵了吧', at=False)
        note['user_id'] = int(self.ctrl.c['admin']['admin_qq'])
        self.assertEqual(self.ctrl.ingest(note), 'busy_drop')
        self.assertEqual(self.ctrl.pending[self.group][0].mid, 'direct')
        self.assertFalse(active.superseded)

    def test_native_request_makes_unsent_ordinary_turn_yield(self):
        now = self.ctrl.clock()
        self.env.attach_model(lambda payload: _model_resp(payload, {
            'kind':'chat', 'text':'原来是下周六呀。', 'sources':[], 'evidence':'supported'
        }))
        for started in (False, True):
            with self.subTest(started=started):
                active = ctrl_mod.Event(self.group, '20303', 'active', '今天真晒',
                                        now, now, False, False, 0, trigger='ordinary_batch')
                active.send_started = started
                self.ctrl.inflight.add(self.group)
                self.ctrl.active_events[self.group] = active
                self.assertEqual(self.ctrl.ingest(self.raw(
                    f'native-{started}', f'请问活动是周{3+int(started)}吗？')), 'inflight_queued')
                self.assertEqual(self.ctrl.pending[self.group][1], now)
                self.assertEqual(active.superseded, not started)
                self.assertFalse(self.ctrl.process_one())
                self.ctrl.pending.clear()

    def test_new_human_answer_after_model_started_is_checked_before_send(self):
        now = self.ctrl.clock()
        event = ctrl_mod.Event(self.group, self.member, 'request', '群里有人知道几点关门吗？',
                               now, now, False, False, 0, trigger='ordinary_batch')
        self.ctrl.history[self.group].append(event)
        self.ctrl.trace_local.event = event
        def generate():
            self.ctrl.history[self.group].append(ctrl_mod.Event(
                self.group, '20203', 'answer', '晚上九点', now+1, now+1, False, False, 0))
            self.ctrl.history[self.group].append(ctrl_mod.Event(
                self.group, self.member, 'thanks', '好，谢谢', now+2, now+2, False, False, 0))
            return {'kind':'chat', 'text':'店里下午就关门了。'}
        with patch.object(ctrl_mod.research.Dialogue, 'run', side_effect=generate), \
                patch.object(self.env.sender, 'send') as send:
            self.ctrl._reply_body(event)
            send.assert_not_called()
        self.assertEqual(event.last_reason, 'conversation_moved_on')
        self.assertEqual(event.delivery_state, 'blocked')

    def test_conversation_boundary_replay_matrix(self):
        now = self.ctrl.clock()
        # All messages and member IDs are synthetic. A prefix marks a quote or direct address.
        scenarios = [
            (['A:你那边几点到？','B:七点','A:那我去接你'],2,True),
            (['A:你几点去？','B:大概九点','A:那我等你'],2,True),
            (['A:你那儿近吗？','B:不清楚','A:那我去看看'],2,False),
            (['A:你那边怎么样？','B:七点','A:群友有人知道车次吗？'],2,False),
            (['A:今天怎么全要手操','Bq:对，就是那关','A:这是人设计的？'],2,True),
            (['A:今天怎么全要手操','Bq:对，就是那关','A:另外问一下门票在哪买？'],2,False),
            (['A:有人知道几点关门吗？','B:晚上九点','A:好，谢谢'],0,True),
            (['A:那个文件放哪里？','Bq:在共享盘','A:收到啦'],0,False),
            (['A:那个文件放哪里？','Bq:在共享盘','A:收到'],0,True),
            (['A:几点关门？','B:我也不知道','A:谢谢'],0,False),
            (['A:几点关门？','B:你问的是哪家？','A:谢谢'],0,False),
            (['A:几点关门？','B:晚上九点'],0,False),
            (['A:几点关门？','B:晚上九点','A:那周末呢？'],0,False),
            (['A:几点关门？','B:不确定','C:门口贴了九点','A:明白了'],0,True),
            (['A:几点关门？','A:好，谢谢'],0,False),
            (['Ad:几点关门？','B:晚上九点','A:谢谢'],0,False),
            (['A:几点关门？','Bd:晚上九点','A:谢谢'],0,False),
            (['A:几点关门？','B:晚上九点','C:谢谢'],0,False),
            (['A:群里有人知道几点关门？','B:晚上九点','A:解决了'],0,True),
            (['A:屋里太热了','B:确实','A:我去开窗'],2,False),
        ]
        for number,(messages, target, expected) in enumerate(scenarios):
            with self.subTest(scenario=number):
                ring = self.ctrl.history[self.group]
                ring.clear()
                for i, message in enumerate(messages):
                    speaker, body = message.split(':',1)
                    uid = {'A':'20202','B':'20303','C':'20404'}[speaker[0]]
                    at = now+i
                    ring.append(ctrl_mod.Event(self.group, uid, str(i), body, at, at,
                        'd' in speaker, False, 0, trigger='ordinary_batch',
                        other_dialogue='q' in speaker, reply_ids=('0',) if 'q' in speaker else ()))
                self.assertEqual(self.ctrl._ordinary_reply_overtaken(ring[target]), expected)

    def test_ordinary_observation_and_emergency_stop_do_not_send(self):
        with patch.object(self.ctrl, 'attention', return_value={'action': 'observe', 'score': .3}):
            self.assertEqual(self.ctrl.ingest(self.raw('ordinary', '今天好热', at=False)), 'attention_observe')
        self.ctrl.store.set('emergency_stop', '1')
        self.assertEqual(self.ctrl.ingest(self.raw('stopped', '现在几点了？')), 'emergency_stop')
        self.assertFalse(self.ctrl.process_one())
        self.assertEqual(self.confirmed, [])


class LoyaltyCueScope(unittest.TestCase):
    marker = '【铁杆归属提醒】'

    @staticmethod
    def event(mid, text, user='200', trigger='ordinary_batch', replies=()):
        return SimpleNamespace(mid=mid, text=text, user=user, trigger=trigger,
                               reply_ids=replies, group='123')

    def cue(self, event, *recent):
        return loyalty.directive(event, '300', bot_names=('星糖',), recent=recent)

    def test_work_contract_and_unrelated_messages_are_neutral(self):
        work = self.event('1', '我明天去签合同，要带哪些材料？')
        probation = self.event('2', '实习期结束了。')
        lunch = self.event('3', '午饭吃什么？', user='201')
        addressed_work = self.event('4', '劳动合同一般签几年？', trigger='native_at')
        quoted_work = self.event('5', '那要不要签？', user='201', replies=('1',))
        for row, context in [(work, ()), (lunch, (probation,)),
                             (addressed_work, (work,)), (quoted_work, (work,))]:
            with self.subTest(row=row.mid):
                self.assertNotIn(self.marker, self.cue(row, *context))

    def test_addressed_poach_and_its_quote_remain_scoped(self):
        invite = self.event('1', '跟我走，换个主人吧。', trigger='native_at')
        followup = self.event('2', '要不要签？', replies=('1',))
        unrelated = self.event('3', '要不要签？', user='201')
        admin = self.event('4', '检查一下今天的安排。', user='300')
        self.assertIn(self.marker, self.cue(invite))
        self.assertIn(self.marker, self.cue(followup, invite))
        self.assertNotIn(self.marker, self.cue(unrelated, invite))
        self.assertIn('【主人指令优先】', self.cue(admin))


class ClosureFixture(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / 'mcp-access.sqlite3'
        self.now = 1800000000.0
        self.closure = Closure(SimpleNamespace(connect=self.connect), None, clock=lambda: self.now)
        with self.connect() as db:
            db.execute('CREATE TABLE dispatch_permits(account TEXT, conversation TEXT, state TEXT, '
                       'created REAL, result TEXT)')

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def message(self, mid, state, *, account='999', group='123', action='react', **metadata):
        raw = {'self_id': account, 'group_id': group, 'user_id': '200', 'message_id': mid,
               'message_type': 'group', 'message': []}
        rid, duplicate = self.closure.begin(raw, admin='300', allowed_groups=['123', '321'])
        self.assertFalse(duplicate)
        self.closure.update(rid, state=state, attention={'action': action, 'score': .5} if action else None,
                            **metadata)
        return rid


class ParticipationAndTimeline(ClosureFixture):
    def test_statistics_resolve_merges_once_and_keep_unknown_distinct(self):
        sent = self.message('1', 'sent', segments=[{'state': 'sent', 'message_id': '11'},
                                                   {'state': 'sent', 'message_id': '12'}])
        merge = self.message('2', 'merged', response_record=sent)
        chain = self.message('3', 'merged', response_record=merge)
        self.message('4', 'partial', segments=[{'state': 'sent', 'message_id': '13'}, {'state': 'failed'}])
        self.message('5', 'unknown', segments=[{'state': 'unknown'}])
        foreign = self.message('6', 'sent', account='222', segments=[{'state': 'sent', 'message_id': '14'}])
        self.message('7', 'merged', response_record=foreign)
        loop = self.message('8', 'merged')
        self.closure.update(loop, response_record=loop)
        self.message('9', 'sent', trigger='native_at', segments=[{'state': 'sent', 'message_id': '15'}])
        self.message('10', 'blocked', action='observe')
        self.message('11', 'blocked', action='')
        result = participation(self.closure, None, '999', '', '123', days=1)
        summary = result['summary']
        self.assertEqual((summary['considered'], summary['spoke'], summary['confirmed_turns'],
                          summary['merged_confirmed']), (8, 7, 2, 2))
        self.assertEqual((summary['partial_turns'], summary['unknown_turns'],
                          summary['unresolved_merges'], summary['legacy']), (1, 1, 2, 1))
        self.assertEqual(summary['confirmed_rate'], 25.0)
        row = self.closure.records(record_id=chain)[0]
        self.assertEqual(row['linked_record_id'], sent)
        self.assertEqual(row['linked_state'], 'sent')

    def add_ack(self, mid, at, *, account='999', conversation='qq:group:123', simulated=False):
        result = dict(real_transport=not simulated, simulated=simulated,
                      transport_receipt={'at': at, 'message_id': mid})
        with self.connect() as db:
            db.execute('INSERT INTO dispatch_permits VALUES(?,?,?,?,?)',
                       (account, conversation, 'DONE', at - .1, json.dumps(result)))

    def test_timing_only_matches_confirmed_same_scope_receipts(self):
        origin = self.now
        rid = self.message('1', 'queued')
        self.now += 2
        self.closure.event(rid, 'model_request_started', {'model_call_index': 1, 'stage': 'chat'})
        self.now += 8
        self.closure.event(rid, 'model_result', {'model_call_index': 1, 'stage': 'chat'})
        self.now += 1
        self.closure.event(rid, 'model_request_started', {'model_call_index': 2, 'stage': 'search_answer'})
        self.now += 1
        self.closure.event(rid, 'model_result', {'model_call_index': 2, 'stage': 'search_answer'})
        self.now += 10
        self.closure.update(rid, state='sent', segments=[{'state': 'sent', 'message_id': '11'},
                                                         {'state': 'sent', 'message_id': '12'}])
        self.add_ack(11, origin + 13, account='333')
        self.add_ack(11, origin + 13, conversation='qq:group:321')
        self.add_ack(11, origin + 13, simulated=True)
        self.add_ack(11, origin + 15)
        timing = self.closure.records(record_id=rid, include_timing=True)[0]['timing']
        self.assertEqual(timing['first_ack_at'], origin + 15)
        self.assertIsNone(timing['last_ack_at'])
        self.add_ack(12, origin + 20)
        self.closure.event(rid, 'web_search_result', {'ok': True, 'source_count': 2})
        self.closure.event(rid, 'fetch_attempt', {'ok': True, 'content_chars': 320, 'truncated': True})
        self.closure.event(rid, 'web_answer', {'outcome':'answered', 'evidence_label':'依据：网页正文节选'})
        merged = self.message('2', 'merged', response_record=rid)
        detail = self.closure.records(record_id=merged, include_timing=True)[0]
        self.assertEqual([event['event'] for event in detail['web_lookup_events']],
                         ['web_search_result', 'fetch_attempt', 'web_answer'])
        timing = self.closure.records(record_id=merged, include_timing=True)[0]['timing']
        self.assertEqual(timing['received_at'], origin)
        self.assertEqual(timing['selected_received_at'], self.now)
        self.assertEqual(timing['last_ack_at'], origin + 20)
        self.assertEqual([call['started_at'] - origin for call in timing['model_calls']], [2, 11])


class ReplyReviewWorkflow(ClosureFixture):
    context_path = '/api/evolution/review-context'
    review_path = '/api/evolution/reviews'
    write_headers = ((b'x-chatweave-ui', b'1'), (b'content-type', b'application/json'))

    def setUp(self):
        super().setUp()
        from chatlocal.mcp_access import MCPAccess
        from chatlocal.p203_routes import install_p203_routes
        from chatlocal.store import Store

        self.store = Store(self.path.with_name('fixture-chats.sqlite3'))
        self.app = FastAPI()
        self.app.state.tulpa_closure = self.closure
        cfg = {'enabled': False, 'mode': 'observe', 'style_mode': 'growth',
               'persona_id': '做你自己', 'reply_groups': ['123', '321']}
        self.app.state.tulpa_controller = SimpleNamespace(
            configuration=lambda: cfg, controller=SimpleNamespace(c={'bot_qq': '999'}))
        access = MCPAccess(self.store, path=self.path.with_name('fixture-access.sqlite3'))
        install_p203_routes(self.app, access=access, root=self.path.parent)
        self.growth = self.app.state.tulpa_growth
        self.growth.allowed = lambda account, group: True
        self.routes = {route.path: route.endpoint for route in self.app.routes}
        self.parts = [{'text': text, 'state': 'sent', 'message_id': mid}
                      for (text, mid) in [('已确认首句。', '21'), ('已确认末句。', '22')]]
        self.original = self.message('turn', 'sent', segments=self.parts)
        self.merged = self.message('merge', 'merged', response_record=self.original)
        self.other = self.message('turn', 'sent', group='321', segments=self.parts)
        self.exchange = self.growth.record_reply('999', '123', 'turn', '200', '原消息', self.parts)
        self.other_exchange = self.growth.record_reply('999', '321', 'turn', '200', '另一个群', self.parts)

    def context(self, record_id):
        return json.loads(self.routes[self.context_path](local_request(self.context_path), record_id).body)

    def save(self, overrides=None, *, headers=None):
        body = dict(group='123', exchange_id=self.exchange, rating='unhelpful',
                    comment='【回错人了】认清引用对象。')
        body.update(overrides or {})
        request = local_request(self.review_path, self.write_headers if headers is None else headers, 'POST')
        return json.loads(self.routes[self.review_path](request, body).body)

    def test_same_review_via_two_messages_and_evolution(self):
        self.assertEqual(self.context(self.original)['exchange_id'], self.exchange)
        self.assertEqual(self.context(self.merged)['exchange_id'], self.exchange)
        self.assertEqual(self.context(self.other)['exchange_id'], self.other_exchange)
        result = self.save({'submission_id': 'a' * 32})
        view = self.routes['/api/evolution'](local_request('/api/evolution'), group='123')
        reviews = json.loads(view.body)['growth']['reviews']
        self.assertEqual(reviews[0]['id'], result['id'])
        self.assertEqual(self.context(self.merged)['review']['revision'], result['revision'])
        changed = self.save({'review_id': result['id'], 'revision': result['revision'],
                             'comment': '【插话太早】多等一句。'})
        with self.assertRaisesRegex(HTTPException, '评价已变化'):
            self.save({'review_id': result['id'], 'revision': result['revision']})
        withdrawn = self.save({'review_id': result['id'], 'revision': changed['revision'], 'active': False})
        self.assertEqual(withdrawn['revision'], changed['revision'] + 1)
        self.assertFalse(self.context(self.original)['review']['active'])

    def test_concurrent_duplicate_create_and_conflicting_retry(self):
        body = {'submission_id': 'b' * 32}
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.save, body)
            retry = pool.submit(self.save, body)
            self.assertEqual(first.result(), retry.result())
            result = first.result()
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM growth_reviews').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM growth_review_changes').fetchone()[0], 1)
        with self.assertRaisesRegex(HTTPException, '这次提交已保存'):
            self.save({**body, 'comment': '用同一提交号但改了内容。'})
        with self.assertRaisesRegex(HTTPException, '已有评价'):
            self.save({'submission_id': 'c' * 32})
        latest = self.save({'review_id': result['id'], 'revision': result['revision'], 'active': False})
        self.assertEqual(self.save(body), result)
        self.assertEqual(self.context(self.original)['review']['revision'], latest['revision'])
        self.assertFalse(self.context(self.original)['review']['active'])

    def test_scope_pending_local_and_withdrawn_sources_cannot_map_to_other_replies(self):
        with self.assertRaises(HTTPException) as missing_headers:
            self.save(headers=())
        self.assertEqual(missing_headers.exception.status_code, 403)
        with self.assertRaises(HTTPException) as wrong_origin:
            self.save(headers=(*self.write_headers, (b'origin', b'https://other.test')))
        self.assertEqual(wrong_origin.exception.status_code, 403)
        with self.assertRaises(HTTPException) as mismatched_group:
            self.save({'group': '321'})
        self.assertEqual(mismatched_group.exception.status_code, 400)
        foreign = self.message('turn', 'sent', account='222', segments=self.parts)
        pending = self.message('pending', 'unknown', segments=self.parts)
        local = self.message('local', 'sent', segments=[{'state': 'sent', 'message_id': 'remote',
                                                        'text': '本地状态提示'}])
        ambiguous = self.message('ambiguous', 'sent', segments=[self.parts[0], {
            'state': 'sent', 'message_id': 'new-unlinked', 'text': '没有成长关联的另一段',
        }])
        for rid in (foreign, pending, local, ambiguous):
            self.assertFalse(self.context(rid)['available'])
        self.growth.invalidate_source('999', '123', '21')
        self.assertFalse(self.context(self.original)['available'])
        with self.assertRaisesRegex(HTTPException, '来源已撤回'):
            self.save()

    def test_detail_reads_old_exchange_beyond_recent_history(self):
        saved = self.save({'submission_id': 'd' * 32})
        for index in range(13):
            self.growth.record_reply('999', '123', f'new-turn-{index}', '200', '后续消息',
                                     [{'state': 'sent', 'message_id': f'new-reply-{index}', 'text': '新回复'}])
        recent = {item['id'] for item in self.growth.view('999', '123')['recent_exchanges']}
        self.assertNotIn(self.exchange, recent)
        self.assertEqual(self.context(self.merged)['review']['id'], saved['id'])


if __name__ == '__main__':
    install()
    unittest.main(verbosity=2)
