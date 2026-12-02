"""Regression & smoke tests for @, poke, and name-call reply paths and clock-skew tolerance."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

FABULA_ROOT = Path(__file__).resolve().parents[1]
if str(FABULA_ROOT) not in sys.path:
    sys.path.insert(0, str(FABULA_ROOT))
CONTROLLER_ROOT = FABULA_ROOT / 'controller'
if str(CONTROLLER_ROOT) not in sys.path:
    sys.path.insert(0, str(CONTROLLER_ROOT))

import controller as ctrl_mod
from chatlocal import controller_managed as cm_mod

BOT_QQ = '100000000'
ADMIN_QQ = '100000001'
GROUP_ID = '100000002'


class _MockSender:
    def __init__(self):
        self.sent = []

    def can_reply(self, group):
        return True

    def verify_identity(self):
        return True

    def group_presence_present(self, group):
        return True

    def send(self, group, text, **kwargs):
        mid = f'mock-{len(self.sent) + 1}'
        self.sent.append(dict(method='send', group=str(group), text=text, mid=mid))
        return mid

    def send_mention(self, group, text, users, **kwargs):
        mid = f'mock-{len(self.sent) + 1}'
        self.sent.append(dict(method='send_mention', group=str(group), text=text, users=list(users), mid=mid))
        return mid

    def send_reply(self, group, text, reply_id, mention=None, **kwargs):
        mid = f'mock-{len(self.sent) + 1}'
        self.sent.append(dict(method='send_reply', group=str(group), text=text, reply_id=str(reply_id), mid=mid))
        return mid

    def send_private_text(self, user, text, **kwargs):
        mid = f'mock-priv-{len(self.sent) + 1}'
        self.sent.append(dict(method='send_private_text', user=str(user), text=text, mid=mid))
        return mid

    def check_event(self):
        return True


class _MockModel:
    def __init__(self, reply_text='在呢，收到啦！'):
        self.reply_text = reply_text
        self.calls = 0
        self.provider = 'vertex'
        self.capabilities = {'source': 'exact', 'tool_choice': 'full', 'json_mode': True}
        self.timeout_seconds = 30
        self.sampling = {}
        self.purpose = ''
        self.turn_id = ''
        self.request_id = ''
        self.attempt_no = 0
        self.retry_reason = ''
        self.tool_schema_bytes = 0
        self.image_bytes = 0
        self.image_digests = []

    def request_meta(self):
        return dict(provider=self.provider, model='google/gemini-3.8-flash', purpose=self.purpose or 'chat')

    def complete(self, messages, tools=None, max_output_tokens=None, reasoning_effort=None):
        self.calls += 1
        answer = json.dumps({'kind': 'chat', 'text': self.reply_text, 'playful': True}, ensure_ascii=False)
        usage = {'prompt_tokens': 120, 'completion_tokens': 18, 'total_tokens': 138}
        meta = {
            'model_ttft_ms': 10.0, 'model_total_ms': 10.0, 'streaming': False,
            'finish_reason': 'stop', 'http_status': 200, 'stream': 'json',
            'request_meta': self.request_meta(), 'response_format': 'json_object',
            'tool_choice_mode': 'auto', 'dropped_fields': [],
        }
        return answer, usage, meta, []


class _MockCaps:
    def self_names(self):
        return ['星糖']

    def other_names(self):
        return []

    def character_name(self, e):
        return '星糖'

    def memory_valid(self, e):
        return True

    def memory_guard_digest(self, e):
        return ''

    def filter_context(self, e, rows):
        return rows

    def context(self, *args, **kwargs):
        return {}

    def recall(self, *args, **kwargs):
        return []

    def recent_replies(self, *args, **kwargs):
        return []

    def record_reply(self, *args, **kwargs):
        return None

    def collect(self, *args, **kwargs):
        return None

    def media_command(self, *args, **kwargs):
        return None

    def memory_command(self, *args, **kwargs):
        return None

    def rest_active(self, *args, **kwargs):
        return False

    def relationship_bias(self, *args, **kwargs):
        return {}

    def relationship_context(self, *args, **kwargs):
        return ''

    def repair_context(self, *args, **kwargs):
        return ''

    def life_context(self, *args, **kwargs):
        return ''

    def life_reminders(self, *args, **kwargs):
        return []

    def world_context(self, *args, **kwargs):
        return ''

    def world_sync_hint(self, *args, **kwargs):
        return ''

    def group_memes_hints(self, *args, **kwargs):
        return ''

    def today_digest(self, *args, **kwargs):
        return None

    def image_context(self, *args, **kwargs):
        return '', {}

    def priority_group_history(self, *args, **kwargs):
        return []

    def tools(self, *args, **kwargs):
        return []


class ThreeReplyTriggersTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='fabula-three-replies-')
        self.root = Path(self.tmp.name)
        c = json.loads((FABULA_ROOT / 'controller' / 'config.example.json').read_text(encoding='utf-8'))
        c.update(
            mode='live',
            bot_qq=BOT_QQ,
            authorized_groups=[GROUP_ID],
            reply_groups=[GROUP_ID],
            cloud_processing_approved=True,
            persona_path='',
            memory_path=str(self.root / 'approved-memory.json'),
            state_directory=str(self.root),
            persona_name='星糖',
        )
        c['admin'].update(admin_qq=ADMIN_QQ, control_qqs=[], projects={})
        c['admin']['tasks']['enabled'] = False
        c['behavior'].update(
            aliases=[],
            other_names=[],
            batch_seconds=0.0,
            send_cooldown_seconds=0.01,
            user_cooldown_seconds=0.01,
            request_gap_seconds=0.01,
            proactive_cooldown_seconds=0.01,
            attention_enabled=False,
            segment_chat_replies=False,
        )
        c['stickers']['enabled'] = False
        c['search']['enabled'] = False
        ctrl_mod.fp.configure(c)
        ctrl_mod.research.configure(c)
        ctrl_mod.local_trace.configure(c)

        self.store = ctrl_mod.Store(self.root / 'state.sqlite3', latch_send_failures=False)
        self.audit = ctrl_mod.Audit(self.root)
        self.model = _MockModel()
        self.now = time.time()
        self.ctrl = ctrl_mod.Controller(
            c, self.store, self.audit, self.model,
            persona='# 星糖\n你是星糖。',
            personality_id='做你自己',
            clock=lambda: self.now,
        )
        self.ctrl.persona_original = '# 星糖\n你是星糖。'
        self.ctrl.sender = _MockSender()
        self.ctrl.capabilities = _MockCaps()
        self.ctrl._group_presence_block = lambda group, now: None
        self.mc = cm_mod.ManagedController(
            SimpleNamespace(state=SimpleNamespace(tulpa_runtime_logs=None)),
            root=FABULA_ROOT,
        )

    def tearDown(self):
        self.audit.close()
        self.store.close()
        self.tmp.cleanup()

    def _msg(self, mid, segments, *, at=None):
        return {
            'post_type': 'message', 'message_type': 'group',
            'self_id': int(BOT_QQ), 'group_id': int(GROUP_ID), 'user_id': int(ADMIN_QQ),
            'message_id': str(mid), 'time': self.now if at is None else at,
            'sender': {'nickname': '新进小叮当'},
            'message': segments,
        }

    def _poke(self, *, at=None):
        return {
            'post_type': 'notice', 'notice_type': 'notify', 'sub_type': 'poke',
            'self_id': int(BOT_QQ), 'group_id': int(GROUP_ID), 'user_id': int(ADMIN_QQ),
            'target_id': int(BOT_QQ), 'time': self.now if at is None else at,
            'sender': {'nickname': '新进小叮当'},
        }

    def test_three_reply_triggers_succeed_under_5_6s_clock_skew(self):
        # Local PC clock 5.6s behind QQ server time must no longer drop events as stale_event.
        skewed_at = self.now + 5.6

        # 1. @ mention
        r_at = self.mc._ingest(self.ctrl, self._msg(
            'm-at-1', [{'type': 'at', 'data': {'qq': BOT_QQ}}, {'type': 'text', 'data': {'text': ' ？？？'}}],
            at=skewed_at,
        ))
        self.assertEqual(r_at, 'queued')
        self.assertTrue(self.ctrl.process_one(force=True))
        self.assertEqual(len(self.ctrl.sender.sent), 1)

        # 2. Poke notice
        self.now += 1.0
        r_poke = self.mc._ingest(self.ctrl, self._poke(at=self.now + 5.6))
        self.assertEqual(r_poke, 'queued')
        self.assertTrue(self.ctrl.process_one(force=True))
        self.assertEqual(len(self.ctrl.sender.sent), 2)

        # 3a. Name call (prefix)
        self.now += 1.0
        r_name_prefix = self.mc._ingest(self.ctrl, self._msg(
            'm-name-1', [{'type': 'text', 'data': {'text': '星糖在？'}}],
            at=self.now + 5.6,
        ))
        self.assertEqual(r_name_prefix, 'queued')
        self.assertTrue(self.ctrl.process_one(force=True))
        self.assertEqual(len(self.ctrl.sender.sent), 3)

        # 3b. Name call (mid-sentence via attention name_call)
        self.now += 1.0
        r_name_mid = self.mc._ingest(self.ctrl, self._msg(
            'm-name-2', [{'type': 'text', 'data': {'text': '请问星糖在不在呀'}}],
            at=self.now + 5.6,
        ))
        self.assertEqual(r_name_mid, 'queued')
        self.assertTrue(self.ctrl.process_one(force=True))
        self.assertEqual(len(self.ctrl.sender.sent), 4)

    def test_far_future_and_expired_events_still_rejected_as_stale(self):
        # Within 30s future tolerance -> accepted
        r_ok = self.mc._ingest(self.ctrl, self._msg(
            'm-skew-25', [{'type': 'text', 'data': {'text': '星糖'}}],
            at=self.now + 25.0,
        ))
        self.assertEqual(r_ok, 'queued')

        # Beyond 30s future tolerance -> rejected
        r_far = self.mc._ingest(self.ctrl, self._msg(
            'm-skew-45', [{'type': 'text', 'data': {'text': '星糖'}}],
            at=self.now + 45.0,
        ))
        self.assertEqual(r_far, 'stale_event')

        # Older than max_event_age_seconds (30s) -> rejected
        r_old = self.mc._ingest(self.ctrl, self._msg(
            'm-old-60', [{'type': 'text', 'data': {'text': '星糖'}}],
            at=self.now - 60.0,
        ))
        self.assertEqual(r_old, 'stale_event')

        # Private admin message & local control also tolerate -5.6s local skew
        priv_raw = {
            'post_type': 'message', 'message_type': 'private',
            'self_id': int(BOT_QQ), 'user_id': int(ADMIN_QQ),
            'message_id': 'priv-skew-1', 'time': self.now + 5.6,
            'sender': {'nickname': '新进小叮当'},
            'message': [{'type': 'text', 'data': {'text': '在吗'}}],
        }
        self.assertEqual(self.ctrl.ingest(priv_raw), 'queued')

        ctrl_raw = {
            'post_type': 'message', 'message_type': 'group',
            'self_id': int(BOT_QQ), 'group_id': int(GROUP_ID), 'user_id': int(ADMIN_QQ),
            'message_id': 'ctrl-skew-1', 'time': self.now + 5.6,
            'sender': {'nickname': '新进小叮当'},
            'message': [{'type': 'text', 'data': {'text': '/状态'}}],
        }
        self.assertEqual(self.ctrl.ingest(ctrl_raw), 'admin_status')

    def test_distinct_pokes_within_content_dedup_window_not_dropped_as_duplicate(self):
        t1 = self.now
        self.assertEqual(self.mc._ingest(self.ctrl, self._poke(at=t1)), 'queued')
        self.assertTrue(self.ctrl.process_one(force=True))
        self.assertEqual(len(self.ctrl.sender.sent), 1)

        # Exact replay of the same poke event -> duplicate
        self.assertEqual(self.mc._ingest(self.ctrl, self._poke(at=t1)), 'duplicate')

        # New poke 5s later (still inside 60s content_dedup_seconds) -> accepted
        self.now += 5.0
        self.assertEqual(self.mc._ingest(self.ctrl, self._poke(at=self.now)), 'queued')
        self.assertTrue(self.ctrl.process_one(force=True))
        self.assertEqual(len(self.ctrl.sender.sent), 2)


if __name__ == '__main__':
    unittest.main()
