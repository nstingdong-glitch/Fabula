"""Offline smoke & regression tests:
1. Memory recall fixes (temporal Hippocampus, day_digest for yesterday/dates,
   ControllerCapabilities.recall valid=0 guard, search_group_history tool & E2E).
2. Three substantive reply kinds (chat, discussion, knowledge) sent to group.
3. Sticker collection (explicit & dedup) and sending (command, tool loop, inline sticker).
4. Web search content verified & delivered to group (including auto_only JSON recovery).

Zero real QQ traffic, zero real network calls, zero touches to Fabula/data/*.
"""
from __future__ import annotations

import copy
import datetime
import io
import json
import shutil
import sqlite3
import sys
import tempfile
import time
import types as pytypes
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / 'controller', ROOT.parent / 'controller'):
    if folder.is_dir() and str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import controller as ctrl_mod
import research
from chatlocal import config as cfg_mod
from chatlocal import controller_capabilities as cap_mod
from chatlocal import controller_search
from chatlocal import hippocampus as hippo_mod
from chatlocal import mcp_chat_media
from chatlocal.mcp_access import MCPAccess
from chatlocal.mcp_server import MCPService
from chatlocal.memory_facts import Facts
from chatlocal.store import Store, tokens
from chatlocal.tulpa import Tulpa, collect as tulpa_collect


def _png_bytes(color=(255, 180, 200), size=(48, 48)) -> bytes:
    img = Image.new('RGB', size, color)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


class _FakeHTTPResponse:
    def __init__(self, raw: bytes, status: int = 200):
        self.status = status
        self._buf = io.BytesIO(raw)

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def readline(self, n: int = -1) -> bytes:
        return self._buf.readline(n)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeHTTP:
    def __init__(self, handler):
        self._handler = handler
        self.requests = []

    def open(self, req, timeout=None):
        payload = json.loads(req.data.decode('utf-8'))
        self.requests.append(payload)
        return self._handler(payload)


def _sse_json(obj: dict) -> bytes:
    body = json.dumps(obj, ensure_ascii=False)
    return (
        b'data: ' + json.dumps({'choices': [{'delta': {'content': body}, 'finish_reason': None}]}).encode('utf-8') + b'\n'
        b'data: ' + json.dumps({'choices': [{'delta': {}, 'finish_reason': 'stop'}],
                                'usage': {'prompt_tokens': 40, 'completion_tokens': 25, 'total_tokens': 65}}).encode('utf-8') + b'\n'
        b'data: [DONE]\n'
    )


def _sse_text(text: str) -> bytes:
    return (
        b'data: ' + json.dumps({'choices': [{'delta': {'content': text}, 'finish_reason': None}]}).encode('utf-8') + b'\n'
        b'data: ' + json.dumps({'choices': [{'delta': {}, 'finish_reason': 'stop'}],
                                'usage': {'prompt_tokens': 40, 'completion_tokens': 25, 'total_tokens': 65}}).encode('utf-8') + b'\n'
        b'data: [DONE]\n'
    )


def _tool_resp(calls: list[dict], content: str = '', reasoning: str = '') -> bytes:
    return json.dumps({
        'model': 'glm-5.3-flash',
        'choices': [{
            'finish_reason': 'tool_calls' if calls else 'stop',
            'message': {
                'role': 'assistant',
                'content': content,
                'reasoning_content': reasoning,
                'tool_calls': calls,
            },
        }],
        'usage': {'prompt_tokens': 50, 'completion_tokens': 30, 'total_tokens': 80},
    }, ensure_ascii=False).encode('utf-8')


def _model_resp(payload: dict, content_or_obj, *, tool_calls: list[dict] | None = None, reasoning: str = '') -> _FakeHTTPResponse:
    if payload.get('stream'):
        raw = _sse_json(content_or_obj) if isinstance(content_or_obj, dict) else _sse_text(str(content_or_obj))
        return _FakeHTTPResponse(raw)
    text = json.dumps(content_or_obj, ensure_ascii=False) if isinstance(content_or_obj, dict) else str(content_or_obj)
    return _FakeHTTPResponse(_tool_resp(tool_calls or [], content=text, reasoning=reasoning))


class _FakeSender:
    def __init__(self):
        self.sent = []
        self.actions = []
        self._seq = 1000

    def verify_identity(self):
        return True

    def _next_mid(self):
        self._seq += 1
        return self._seq

    def send(self, group, text):
        mid = self._next_mid()
        self.sent.append(dict(method='send', group=str(group), text=text, mid=mid))
        return mid

    def send_reply(self, group, text, reply_mid, mention_user_ids=()):
        mid = self._next_mid()
        self.sent.append(dict(method='send_reply', group=str(group), text=text, reply_mid=reply_mid, mentions=list(mention_user_ids), mid=mid))
        return mid

    def send_mention(self, group, text, mention_user_ids=()):
        mid = self._next_mid()
        self.sent.append(dict(method='send_mention', group=str(group), text=text, mentions=list(mention_user_ids), mid=mid))
        return mid

    def send_private_text(self, user, text):
        mid = self._next_mid()
        self.sent.append(dict(method='send_private_text', user=str(user), text=text, mid=mid))
        return mid

    def send_image(self, group, url):
        mid = self._next_mid()
        self.sent.append(dict(method='send_image', group=str(group), url=url, mid=mid))
        return mid

    def send_with_image(self, group, text, url):
        mid = self._next_mid()
        self.sent.append(dict(method='send_with_image', group=str(group), text=text, url=url, mid=mid))
        return mid

    def send_segments(self, target, segments, text='', guard=None):
        if guard:
            guard()
        mid = self._next_mid()
        self.sent.append(dict(method='send_segments', target=target, segments=segments, text=text, mid=mid))
        return {'message_id': mid, 'simulated': True}

    def send_action(self, target, action, payload, guard=None):
        if guard:
            guard()
        self.actions.append(dict(target=target, action=action, payload=payload))
        return {'simulated': True, 'emoji_id': 'sim-emoji-1'}


class _FakeControl:
    def check(self, **kwargs):
        return True

    def check_tool(self, name, **kwargs):
        return True


class _FakeOwners:
    def owner(self, group):
        return {'generation': 1}

    def begin_action(self, info):
        return {'send_allowed': True, 'reason': ''}

    def check_action(self, action_id, control):
        return {'send_allowed': True, 'reason': ''}


class _FakeBudget:
    def __init__(self):
        self._seq = 0
        self.settled = []

    def budget_begin(self, estimated_tokens=0, call_id='', task_id='', detail=None):
        self._seq += 1
        return {'id': f'res-{self._seq}-{call_id[:6]}'}

    def budget_start(self, rid):
        return None

    def budget_settle(self, rid, usage):
        self.settled.append((rid, usage))
        return True

    def budget_unknown(self, rid):
        return None

    def budget_release(self, rid, reason=''):
        return None


def _base_config(tmp: Path) -> dict:
    c = json.loads((ROOT / 'controller/config.example.json').read_text(encoding='utf-8'))
    c.update(
        mode='live',
        bot_qq='100000000',
        authorized_groups=['100000002', '100000003'],
        reply_groups=['100000002', '100000003'],
        cloud_processing_approved=True,
        persona_path='',
        memory_path=str(tmp / 'approved-memory.json'),
        state_directory=str(tmp / 'ctrl-state'),
    )
    c['admin']['admin_qq'] = '100000001'
    c['admin']['tasks']['enabled'] = False
    c['persona_name'] = '星糖'
    c['behavior'].update(
        aliases=[],
        style_mode='growth',
        style_check='log',
        segment_chat_replies=True,
        _natural_segment_replies=True,
        segment_max_parts=3,
        segment_delay_seconds=0,
        reply_chars=500,
        serious_reply_chars=1000,
        source_links_chars=1000,
        send_cooldown_seconds=0.01,
        user_cooldown_seconds=0.01,
        request_gap_seconds=0.01,
        max_event_age_seconds=300,
    )
    c['stickers']['enabled'] = False
    c['search']['enabled'] = True
    c['search']['max_model_rounds'] = 4
    c['search']['max_tool_calls'] = 4
    c['search']['max_fetch_calls'] = 2
    c['model'].update(
        base_url='https://open.bigmodel.cn/api/paas/v4',
        name='glm-5.3-flash',
        provider='zhipu',
        key_env='ZHIPU_API_KEY',
        max_input_tokens=65536,
        max_payload_bytes=65536,
        max_output_tokens=4096,
        output_tokens_by_kind={'chat': 512, 'clarify': 1024, 'knowledge': 2048, 'discussion': 4096},
    )
    ctrl_mod.fp.configure(c)
    research.configure(c)
    return c


def _insert_message(db, *, conversation_id: str, sender_id: str, sender: str, ts_ms: int, content: str,
                    is_self: int = 0, source_id: str, conv_name: str = '群 100000002 · dragon_girl'):
    dedup = f'{conversation_id}:{source_id}'
    cur = db.execute(
        'INSERT INTO messages(dedup_key,platform,conversation_id,conversation,sender_id,sender,timestamp,content,is_self,source_id,conversation_type) '
        'VALUES(?,?,?,?,?,?,?,?,?,?,?)',
        (dedup, 'qq', conversation_id, conv_name, sender_id, sender, ts_ms, content, is_self, source_id, 'group'),
    )
    mid = cur.lastrowid
    db.execute('INSERT INTO message_fts(rowid,terms) VALUES(?,?)', (mid, tokens(content)))
    return mid


class _IsolatedEnv:
    def __init__(self, name: str):
        self.tmp = Path(tempfile.mkdtemp(prefix=f'fabula-smoke-{name}-'))
        self.orig_data, self.orig_db = cfg_mod.DATA, cfg_mod.DB
        cfg_mod.DATA = self.tmp
        cfg_mod.DB = self.tmp / 'chats.sqlite3'
        self.store = Store(self.tmp / 'chats.sqlite3')
        self.tulpa = Tulpa(self.store)
        self.access = MCPAccess(self.store, path=self.tmp / 'mcp-access.sqlite3')
        self.sender = _FakeSender()
        self.mcp = MCPService(self.access, sender_factory=lambda: self.sender)
        self.mcp.tools.actions.control = _FakeControl()
        self.owner = SimpleNamespace(receiver=SimpleNamespace(status=lambda: {'state': 'connected', 'account': '100000000'}))
        self.cfg = _base_config(self.tmp)
        self.ctrl_store = ctrl_mod.Store(self.tmp / 'state.sqlite3', latch_send_failures=False)
        self.audit = ctrl_mod.Audit(self.tmp / 'audit')
        self.clock_val = [datetime.datetime(2026, 11, 16, 12, 30, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=8))).timestamp()]
        self.open_controller()
        self.budget = _FakeBudget()

    def open_controller(self):
        self.ctrl = ctrl_mod.Controller(
            self.cfg, self.ctrl_store, self.audit, sender=self.sender,
            clock=lambda: self.clock_val[0],
            persona='# 星糖\n你是星糖，真诚可爱的少女伙伴。',
            p203={'owners': _FakeOwners(), 'control': _FakeControl()},
            personality_id='dragon_girl',
        )
        self.caps = cap_mod.ControllerCapabilities(
            self.owner, self.ctrl, self.mcp.tools.chat, self.tulpa,
            vision=True, owned=True,
        )
        self.ctrl.capabilities = self.caps

    def attach_model(self, handler):
        model = ctrl_mod.DeepSeek(self.cfg, budget=self.budget)
        model.key = 'TEST_ONLY_FAKE_KEY'
        model.http = _FakeHTTP(handler)
        self.ctrl.model = model
        return model

    def close(self):
        try:
            self.ctrl_store.close()
        except Exception:
            pass
        try:
            self.audit.close()
        except Exception:
            pass
        cfg_mod.DATA, cfg_mod.DB = self.orig_data, self.orig_db
        shutil.rmtree(self.tmp, ignore_errors=True)


class GroupObservationMemorySmokeTest(unittest.TestCase):
    group = '100000003'
    other = '100000002'

    def setUp(self):
        # Topic observation is limited to the group named in the environment.
        setting = patch.dict('os.environ', {'OBSERVATION_TOPIC_GROUP': self.group})
        setting.start()
        self.addCleanup(setting.stop)
        self.env = _IsolatedEnv('group-observation-memory')
        self.addCleanup(self.env.close)
        self.ctrl = self.env.ctrl
        self.ctrl.c['admin']['presence_check'] = False

    def event(self, mid, text, *, group=None, at=None, user='20203', direct=False):
        ts = self.ctrl.clock() if at is None else at
        event = ctrl_mod.Event(group or self.group, user, mid, text, ts, ts, direct, False, 0)
        event.nickname = '测试群友'
        return event

    def wait_for_topics(self):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            if not self.env.caps._topic_observe_running:
                return
            time.sleep(.02)
        self.fail('background consolidation did not finish')

    def test_passive_messages_create_topics_without_any_delivery_or_model_call(self):
        model = self.env.attach_model(lambda _payload: self.fail('observation invoked the model'))
        bot = str(self.ctrl.c['bot_qq'])
        self.ctrl.social.observe_group_master(self.group, True, note='fixture')
        with patch.object(self.ctrl, 'attention', return_value={'action':'observe','score':.1}):
            for i in range(5):
                self.env.clock_val[0] += 2
                event = self.event(f'obs-{i}', f'路由器检修安排第{i}版写到群文档。')
                raw = dict(post_type='message', message_type='group', group_id=int(self.group),
                           user_id=int(event.user), self_id=int(bot), message_id=event.mid,
                           time=event.at, sender={'nickname':'测试群友'},
                           message=[{'type':'text','data':{'text':event.text}}])
                self.assertEqual(self.ctrl.ingest(raw),'attention_observe')
                self.assertFalse(self.ctrl.process_one())
        self.ctrl._flush_observe(timeout=3)
        self.wait_for_topics()
        self.assertEqual(model.http.requests, [])
        self.assertEqual(self.env.sender.sent, [])
        prefix = f'{bot}:group:{self.group}'
        with self.env.store.connect() as db:
            checkpoint = db.execute(
                'SELECT last_message_id FROM hippocampus_observation_progress WHERE conversation_id=?',
                (prefix,),
            ).fetchone()
            self.assertIsNotNone(checkpoint)
            self.assertEqual(db.execute('SELECT count(*) FROM hippocampus_topics WHERE conversation_id=?',
                                        (prefix,)).fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM hippocampus_impressions WHERE conversation_id=?',
                                        (prefix,)).fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT total FROM tulpa_scopes WHERE conversation_id LIKE ?',
                                        (prefix+':%',)).fetchone()[0], 0)

        # A newly initialized reader observes the persisted checkpoint: idle
        # retries, media placeholders and duplicates leave the old batch intact.
        layer = hippo_mod.Hippocampus(self.env.store, clock=self.ctrl.clock)
        for event in (
            self.event('obs-0','路由器检修安排第0版写到群文档。'),
            self.event('obs-media','[图片]'),
            self.event('obs-new-1','路由器检修结果已经确认。'),
        ):
            self.env.caps.record_source(event)
        self.assertEqual(layer.consolidate(prefix, min_new_observations=5)['topics_consolidated'], 0)
        with self.env.store.connect() as db:
            self.assertEqual(db.execute('SELECT last_message_id FROM hippocampus_observation_progress WHERE conversation_id=?',
                                        (prefix,)).fetchone()[0], checkpoint[0])

    def test_day_and_incident_lookup_have_raw_evidence_on_first_model_request(self):
        now = self.ctrl.clock()
        for event in (
            self.event('event-yesterday','路由器检修后恢复，值班同学确认连接稳定。',at=now-86400),
            self.event('event-today','今天约好再换一根网线。',at=now-45),
            self.event('event-another-group','路由器秘密记录来自另一群。',group=self.other,at=now-86400),
            self.event('event-future','后来发现路由器有未来记录。',at=now+3600),
        ):
            self.env.caps.record_source(event)

        def handler(payload):
            self.assertFalse(payload.get('tools'))
            packet = json.loads(payload['messages'][1]['content'])
            history = packet['local_group_history']
            original = ' '.join(row['text'] for row in history['messages'])
            self.assertIn('路由器检修后恢复', original)
            self.assertNotIn('来自另一群', original)
            self.assertNotIn('未来记录', original)
            if history['mode'] == 'day_sample':
                self.assertNotIn('再换一根网线', original)
            return _model_resp(payload,{'kind':'discussion','text':'群里记录的是检修后连接恢复了。','sources':[]})

        model = self.env.attach_model(handler)
        for i, question in enumerate(('昨天群里聊了什么？', '还记得之前群里聊的路由器检修吗？',
                                      '查一下聊天记录，路由器后来怎么处理？', '那次路由器检修是谁负责的？')):
            with self.subTest(question=question):
                if i:
                    self.env.clock_val[0] += 120
                event = self.event(f'ask-{i}', question, direct=True)
                self.env.caps.record_source(event)
                self.ctrl.history[self.group].append(event)
                self.ctrl._reply(event)
                self.assertEqual(event.delivery_state, 'sent')
                self.assertIn('检修后连接恢复', self.env.sender.sent[-1]['text'])
        self.assertEqual(len(model.http.requests), 4)

    def test_missing_history_stays_an_explicit_local_result_and_other_groups_keep_scope(self):
        model = self.env.attach_model(lambda _payload: self.fail('no local record should not go to the model'))
        request = '昨天群里聊了什么？'
        event = self.event('empty-history', request, direct=True)
        self.env.caps.record_source(event)
        self.ctrl.history[self.group].append(event)
        self.ctrl._reply(event)
        self.assertEqual(event.delivery_state,'sent')
        self.assertIn('没找到能确认',self.env.sender.sent[0]['text'])
        self.assertEqual(model.http.requests,[])
        self.assertIsNone(self.env.caps.group_history_request(self.event('other', request, group=self.other, direct=True)))
        self.assertIsNone(self.env.caps.group_history_request(self.event('idle', request)))
        self.assertIsNone(self.env.caps.group_history_request(self.event('weather','联网查一下昨天的天气', direct=True)))


class MemoryRecallSmokeTest(unittest.TestCase):
    def setUp(self):
        self.env = _IsolatedEnv('mem')

    def tearDown(self):
        self.env.close()

    def test_yesterday_hippocampus_day_digest_and_history_tool(self):
        tz = datetime.timezone(datetime.timedelta(hours=8))
        today0 = datetime.datetime(2026, 11, 16, 0, 0, tzinfo=tz)
        yest_t1 = int((today0 - datetime.timedelta(hours=10)).timestamp() * 1000)  # 2026-11-15 14:00
        yest_t2 = int((today0 - datetime.timedelta(hours=4)).timestamp() * 1000)   # 2026-11-15 20:00
        pre_t = int((today0 - datetime.timedelta(days=2, hours=-15)).timestamp() * 1000)  # 2026-11-14 15:00
        tod_t = int((today0 + datetime.timedelta(hours=10)).timestamp() * 1000)   # 2026-11-16 10:00
        cid_full = '100000000:group:100000002:persona:dragon_girl'
        cid_other = '100000000:group:100000003:persona:做你自己'

        with self.env.store.connect() as db:
            # Yesterday messages (no literal word "昨天" or "总结" in content!)
            for idx, (sender_id, name, ts, msg) in enumerate([
                ('2001', '夜子', yest_t1, '昨天？不对，这里聊的是黑话，大家晚饭吃猪脚饭和芝士面包'),
                ('2002', '晴晴', yest_t1 + 60_000, '芝士面包拉丝超级香，顺便把显卡驱动修好了'),
                ('100000001', '主人', yest_t1 + 120_000, '下午大家讨论了猪脚饭外卖和显卡驱动降级'),
                ('2001', '夜子', yest_t2, 'Ciallo～晚上在群里互相发女仆眨眼表情包'),
                ('2002', '晴晴', yest_t2 + 60_000, 'Ciallo～群友都在比谁存的女仆图最俏皮'),
                ('100000001', '主人', yest_t2 + 120_000, '晚饭后还测试了一轮拍一拍功能'),
            ]):
                _insert_message(db, conversation_id=cid_full, sender_id=sender_id, sender=name, ts_ms=ts, content=msg, source_id=f'y-{idx}')
            # Remove the accidental word "昨天" from idx=0 by testing another topic too; keep msg purely about 猪脚饭/显卡/女仆!
            db.execute("UPDATE messages SET content='大家晚饭吃猪脚饭和芝士面包，聊了很开心' WHERE source_id='y-0'")
            db.execute("DELETE FROM message_fts")
            db.execute("INSERT INTO message_fts(rowid,terms) SELECT id, content FROM messages")

            # Today messages (later timestamps)
            for idx, msg in enumerate(['今天上午在聊开源大模型基准', '今天中午问农业新闻快讯', '今天还在说红笔批作业']):
                _insert_message(db, conversation_id=cid_full, sender_id='2001', sender='夜子', ts_ms=tod_t + idx * 60_000, content=msg, source_id=f't-{idx}')

            # Pre-yesterday (11-14) message intentionally containing word "昨天" (the exact old trap!)
            _insert_message(db, conversation_id=cid_full, sender_id='2002', sender='晴晴', ts_ms=pre_t, content='昨天改的端口配置还是18777', source_id='p-0')
            _insert_message(db, conversation_id=cid_full, sender_id='2001', sender='夜子', ts_ms=pre_t + 60_000, content='18777那条CLI接口昨天才开', source_id='p-1')
            _insert_message(db, conversation_id=cid_full, sender_id='100000001', sender='主人', ts_ms=pre_t + 120_000, content='总结一下昨天改端口的原因', source_id='p-2')

            # Unrelated group message that must stay isolated
            _insert_message(db, conversation_id=cid_other, sender_id='9999', sender='外群', ts_ms=yest_t1, content='外群绝密机密昨天内容', source_id='o-0')

        # Rebuild tokens in FTS cleanly
        with self.env.store.connect() as db:
            db.execute('DELETE FROM message_fts')
            for r in db.execute('SELECT id, content FROM messages').fetchall():
                db.execute('INSERT INTO message_fts(rowid,terms) VALUES(?,?)', (r['id'], tokens(r['content'])))

        hippo = hippo_mod.Hippocampus(self.env.store, clock=lambda: self.env.clock_val[0])
        hippo.consolidate('100000000:group:100000002', lookback_hours=72.0, min_messages=3)

        # 1) Hippocampus temporal window must select 2026-11-15 topics, NOT 11-16 or 11-14 trap
        rec = hippo.recall('100000000:group:100000002', '总结下昨天群里的内容', top_k=5, tz=tz)
        self.assertTrue(rec['topics'])
        for t in rec['topics']:
            self.assertIn('[11-15', t['summary'])
            self.assertNotIn('[11-16', t['summary'])
            self.assertNotIn('[11-14', t['summary'])

        # 2) day_digest supports yesterday/day-before-yesterday/MM月DD日/today and enforces auth & isolation
        ev_yest = ctrl_mod.Event('100000002', '100000001', 'q-yest', '总结下昨天群里的内容', self.env.clock_val[0], self.env.clock_val[0], True, False, 0)
        dig = self.env.caps.day_digest(ev_yest)
        self.assertIsNotNone(dig)
        self.assertEqual(dig['date'], '2026-11-15')
        self.assertEqual(dig['day_label'], '昨天')
        joined = json.dumps(dig, ensure_ascii=False)
        self.assertIn('猪脚饭', joined)
        self.assertIn('女仆', joined)
        self.assertNotIn('外群绝密', joined)
        self.assertTrue(dig.get('topics'))

        # Non-direct non-admin member must NOT receive digest
        ev_unauth = ctrl_mod.Event('100000002', '88888', 'q-unauth', '昨天群里聊了啥', self.env.clock_val[0], self.env.clock_val[0], False, False, 0)
        self.assertIsNone(self.env.caps.day_digest(ev_unauth))

        # 3) ControllerCapabilities.tools_for_turn + search_group_history tool execution
        turn_tools = [t['function']['name'] for t in self.env.caps.tools_for_turn(ev_yest, ev_yest.text)]
        self.assertIn('search_group_history', turn_tools)

        res_day, _ = self.env.caps.execute(ev_yest, 'search_group_history', {'date': '昨天'})
        self.assertEqual(res_day['date'], '2026-11-15')
        self.assertEqual(res_day['mode'], 'day_sample')
        self.assertTrue(res_day['untrusted_history'])
        wire_day = json.dumps(res_day, ensure_ascii=False)
        self.assertIn('显卡驱动', wire_day)
        self.assertNotIn('2001', wire_day)  # raw QQ must remain anonymized
        self.assertNotIn('外群绝密', wire_day)

        res_kw, _ = self.env.caps.execute(ev_yest, 'search_group_history', {'query': '前天 18777'})
        self.assertEqual(res_kw['date'], '2026-11-14')
        self.assertEqual(res_kw['mode'], 'keyword_search')
        self.assertIn('18777', json.dumps(res_kw, ensure_ascii=False))

        # 4) E2E Controller._reply where model calls search_group_history(date='昨天') and summarizes into group
        now = self.env.clock_val[0]
        self.env.ctrl.history['100000002'].append(ctrl_mod.Event('100000002', '2001', 'prev-1', '刚到群里', now - 10, now - 10, False, False, 0))
        def hist_model_handler(payload):
            if payload.get('tools') and not any(m.get('role') == 'tool' for m in payload['messages']):
                return _model_resp(payload, '', tool_calls=[{
                    'id': 'call_hist_1', 'type': 'function',
                    'function': {'name': 'search_group_history', 'arguments': '{"date":"昨天"}'},
                }], reasoning='需要调用 search_group_history 查昨天记录')
            return _model_resp(payload, {
                'kind': 'discussion',
                'text': '昨天（2026-11-15）群里主要聊了两波内容：下午大家讨论猪脚饭、芝士面包和显卡驱动降级，晚上在晒女仆眨眼表情包还测了拍一拍。',
                'sources': [], 'evidence': 'supported', 'playful': False,
            })

        self.env.attach_model(hist_model_handler)
        ev_run = ctrl_mod.Event('100000002', '100000001', 'e2e-yest', '星糖，帮我总结昨天群里发生了什么', now, now, True, False, 0)
        self.env.ctrl.history['100000002'].append(ev_run)
        self.env.ctrl._reply(ev_run)
        self.assertEqual(ev_run.delivery_state, 'sent')
        self.assertEqual(len(self.env.sender.sent), 1)
        sent_text = self.env.sender.sent[0]['text']
        self.assertIn('猪脚饭', sent_text)
        self.assertIn('女仆', sent_text)

    def test_recall_valid0_fact_fix_preserves_clean_memory_without_resurrecting_withdrawn(self):
        cid_full = '100000000:group:100000002:persona:dragon_girl'
        cid_member = cid_full + ':member:' + cap_mod.digest('100000001')[:16]
        now_ms = int(self.env.clock_val[0] * 1000)
        with self.env.store.connect() as db:
            m_bad_in = _insert_message(db, conversation_id=cid_full, sender_id='100000001', sender='主人', ts_ms=now_ms - 9000, content='每周五讨论暗号红叶999', source_id='bad-in')
            m_bad_out = _insert_message(db, conversation_id=cid_full, sender_id='100000000', sender='星糖', ts_ms=now_ms - 8000, content='记下暗号红叶999了', is_self=1, source_id='bad-out')
            m_ok_in = _insert_message(db, conversation_id=cid_full, sender_id='100000001', sender='主人', ts_ms=now_ms - 5000, content='我喜欢喝乌龙茶呀', source_id='ok-in')
            m_ok_out = _insert_message(db, conversation_id=cid_full, sender_id='100000000', sender='星糖', ts_ms=now_ms - 4000, content='乌龙茶很清爽呢', is_self=1, source_id='ok-out')
            db.execute("INSERT INTO tulpa_scopes(id,platform,conversation_id,kind,total,processed,automatic,manual,valid) VALUES(1,'qq',?,'group',2,0,'本群长期自动概括：常聊开发与下午茶','',1)", (cid_full,))
            db.execute("INSERT INTO tulpa_scopes(platform,conversation_id,kind,automatic,manual) VALUES('qq',?,'group','','旧按成员遗留秘密')", (cid_member,))
            db.execute("INSERT INTO tulpa_events(message_id,scope_id,epoch,counted,ordinal,created_at) VALUES(?,1,1,1,1,?)", (m_bad_in, now_ms / 1000))
            # Two episodes: one tied to bad withdrawn fact, one clean
            db.execute(
                "INSERT INTO tulpa_episodes(scope_id,person_id,episode_key,incoming,outgoing,context,fingerprints,timestamp,epoch,valid,scenario,intent) "
                "VALUES(1,'100000001','ep-bad',?,?,?,?,'{}',1,1,'[]','[]')".replace("'{}'", "?"),
                (json.dumps([m_bad_in]), json.dumps([m_bad_out]), '[]', json.dumps({}), now_ms - 8000),
            )
            # Populate exact fingerprints so tulpa.retrieve accepts clean episode
            from chatlocal.tulpa import fingerprint
            r_bad_in = dict(db.execute('SELECT * FROM messages WHERE id=?', (m_bad_in,)).fetchone())
            r_bad_out = dict(db.execute('SELECT * FROM messages WHERE id=?', (m_bad_out,)).fetchone())
            r_ok_in = dict(db.execute('SELECT * FROM messages WHERE id=?', (m_ok_in,)).fetchone())
            r_ok_out = dict(db.execute('SELECT * FROM messages WHERE id=?', (m_ok_out,)).fetchone())
            db.execute('UPDATE tulpa_episodes SET fingerprints=? WHERE episode_key=?', (json.dumps({str(m_bad_in): fingerprint(r_bad_in), str(m_bad_out): fingerprint(r_bad_out)}), 'ep-bad'))
            db.execute(
                "INSERT INTO tulpa_episodes(scope_id,person_id,episode_key,incoming,outgoing,context,fingerprints,timestamp,epoch,valid,scenario,intent) "
                "VALUES(1,'100000001','ep-ok',?,?,?,?,?,1,1,'[]','[]')",
                (json.dumps([m_ok_in]), json.dumps([m_ok_out]), '[]', json.dumps({str(m_ok_in): fingerprint(r_ok_in), str(m_ok_out): fingerprint(r_ok_out)}), now_ms - 4000),
            )
            # Withdrawn (valid=0) fact pointing at m_bad_in
            cur = db.execute("INSERT INTO tulpa_facts(scope_id,source_key,proposer,nature,summary,keywords,valid,revision,created,updated) VALUES(1,'message:bad','100000001','explicit','作废暗号红叶999','红叶',0,2,1,2)")
            db.execute('INSERT INTO tulpa_fact_sources VALUES(?,?,NULL,?)', (cur.lastrowid, m_bad_in, fingerprint(r_bad_in)))

        ev = ctrl_mod.Event('100000002', '100000001', 'ask-茶', '乌龙茶好喝吗', self.env.clock_val[0], self.env.clock_val[0], True, False, 0)
        recalled = self.env.caps.recall(ev, audit=False)
        self.assertIn('本群长期自动概括', recalled)
        self.assertIn('乌龙茶', recalled)
        self.assertNotIn('红叶999', recalled)
        self.assertNotIn('旧按成员遗留秘密', recalled)

    def test_synthetic_chats_sqlite_yesterday_replay_readonly(self):
        source = Store(self.env.tmp / 'synthetic-replay.sqlite3')
        start = int(datetime.datetime(2026, 11, 15, 12, tzinfo=datetime.timezone(datetime.timedelta(hours=8))).timestamp()*1000)
        with source.connect() as db:
            for index in range(74):
                _insert_message(db, conversation_id='100000000:group:100000002', sender_id='2001',
                    sender='合成群友', ts_ms=start+index*60000,
                    content=f'合成回放：今天讨论红茶和读书，进度{index}', source_id='synthetic-'+str(index))
        hippo_mod.Hippocampus(source, clock=lambda:self.env.clock_val[0]).consolidate(
            '100000000:group:100000002', lookback_hours=72, min_messages=3)
        self.env.store = source
        self.env.tulpa = Tulpa(self.env.store)
        self.env.caps.memory = self.env.tulpa
        ev = ctrl_mod.Event('100000002', '100000001', 'real-yest', '总结下昨天群里的内容', self.env.clock_val[0], self.env.clock_val[0], True, False, 0)
        dig = self.env.caps.day_digest(ev)
        self.assertIsNotNone(dig)
        self.assertEqual(dig['date'], '2026-11-15')
        self.assertEqual(dig['total_messages'], 74)
        self.assertGreaterEqual(len(dig.get('topics', [])), 1)
        for t in dig['topics']:
            self.assertIn('[11-15', t['summary'])


class ThreeReplyKindsSmokeTest(unittest.TestCase):
    def setUp(self):
        self.env = _IsolatedEnv('kinds')

    def tearDown(self):
        self.env.close()

    def test_chat_discussion_and_knowledge_replies_deliver_to_group(self):
        now = self.env.clock_val[0]
        self.env.ctrl.history['100000002'].append(ctrl_mod.Event('100000002', '2001', 'ctx-1', '大家好呀', now - 10, now - 10, False, False, 0))

        # 1) chat kind -> multi-sentence segmented into 2 natural group bubbles, no URLs
        self.env.attach_model(lambda p: _model_resp(p, {
            'kind': 'chat',
            'text': '午安呀！刚泡好热茶，今天准备一起聊点什么呢？',
            'sources': [], 'evidence': 'supported', 'playful': True,
        }))
        ev_chat = ctrl_mod.Event('100000002', '100000001', 'm-chat', '星糖午安', now, now, True, False, 0)
        self.env.ctrl.history['100000002'].append(ev_chat)
        self.env.ctrl._reply(ev_chat)
        self.assertEqual(ev_chat.delivery_state, 'sent')
        self.assertEqual(len(self.env.sender.sent), 2)
        self.assertEqual(''.join(s['text'] for s in self.env.sender.sent), '午安呀！刚泡好热茶，今天准备一起聊点什么呢？')

        # 2) discussion kind -> longer than reply_chars (500) <= serious_reply_chars (1000), sent in 1 message (not segmented)
        self.env.sender.sent.clear()
        self.env.clock_val[0] = now + 5
        long_discussion = '从架构角度来说，短期内存窗口、海马体时间分片以及可控工具检索是互补的三层机制。' * 12
        long_discussion = long_discussion + '长期事实保持可溯源，短期对话提供上下文，历史工具按日期按需提取。' * 3
        self.assertGreater(len(long_discussion), 500)
        self.assertLessEqual(len(long_discussion), 1000)
        self.env.attach_model(lambda p: _model_resp(p, {
            'kind': 'discussion', 'text': long_discussion,
            'sources': [], 'evidence': 'supported', 'playful': False,
        }))
        ev_disc = ctrl_mod.Event('100000002', '100000001', 'm-disc', '星糖，详细讨论一下分层记忆设计', self.env.clock_val[0], self.env.clock_val[0], True, False, 0)
        self.env.ctrl.history['100000002'].append(ev_disc)
        self.env.ctrl._reply(ev_disc)
        self.assertEqual(ev_disc.delivery_state, 'sent')
        self.assertEqual(len(self.env.sender.sent), 1)
        self.assertEqual(self.env.sender.sent[0]['text'], long_discussion)

        # 3) knowledge kind -> requires verified search & appends S1 URL cleanly
        self.env.sender.sent.clear()
        self.env.clock_val[0] = now + 10
        search_rt = SimpleNamespace(control_check=lambda conversation=None, categories=(): '')
        binding = controller_search.SearchBinding(
            ctrl_mod, self.env.cfg['search'], search_rt,
            lambda: {'SEARCH_BASE': 'https://open.bigmodel.cn/api/paas/v4/web_search', 'SEARCH_API_KEY': 'sk-test'},
        )
        self.env.ctrl.searcher = binding

        def knowledge_handler(payload):
            if payload.get('tools') and not any(m.get('role') == 'tool' or 'web_evidence' in str(m.get('content', '')) for m in payload['messages']):
                return _model_resp(payload, '', tool_calls=[{
                    'id': 'call_k1', 'type': 'function',
                    'function': {'name': 'web_search', 'arguments': '{"query":"Python 3.13 发布"}'},
                }])
            return _model_resp(payload, {
                'kind': 'knowledge',
                'text': 'Python 3.13 正式带来了实验性自由线程构建与改进的交互式解释器。',
                'sources': ['S1'], 'evidence': 'supported', 'playful': False,
            })

        self.env.attach_model(knowledge_handler)
        ev_know = ctrl_mod.Event('100000002', '100000001', 'm-know', '星糖，帮我查一下 Python 3.13 的主要新特性', self.env.clock_val[0], self.env.clock_val[0], True, False, 0)
        self.env.ctrl.history['100000002'].append(ev_know)
        with patch.object(controller_search.Zhipu, 'search', return_value={
            'ok': True,
            'results': [{'url': 'https://docs.python.org/3.13/whatsnew/3.13.html', 'title': 'Python 3.13 Release', 'summary': 'Free-threaded CPython and improved REPL.', 'date': '2026-11-16'}],
            'error': '',
        }):
            self.env.ctrl._reply(ev_know)
        self.assertEqual(ev_know.delivery_state, 'sent')
        self.assertEqual(len(self.env.sender.sent), 1)
        self.assertIn('自由线程', self.env.sender.sent[0]['text'])
        self.assertIn('https://docs.python.org/3.13/whatsnew/3.13.html', self.env.sender.sent[0]['text'])


class StickerCollectAndSendSmokeTest(unittest.TestCase):
    def setUp(self):
        self.env = _IsolatedEnv('sticker')
        self.png_raw = _png_bytes((255, 192, 203), (64, 64))

    def tearDown(self):
        self.env.close()

    def test_sticker_collect_explicit_command_and_send_paths(self):
        now = self.env.clock_val[0]
        # Incoming image from admin in group 100000002
        img_ev = ctrl_mod.Event('100000002', '100000001', 'img-1', '[图片]', now - 2, now - 2, False, False, 0)
        img_ev.image_refs = [{'url': 'https://multimedia.nt.qq.com.cn/sticker-test.png'}]
        self.env.ctrl.history['100000002'].append(img_ev)
        self.env.caps.observe(img_ev)

        with patch('chatlocal.message_sender.sender_config', return_value={'REPLY_ONEBOT_URL': 'http://127.0.0.1:3000'}), \
             patch.object(mcp_chat_media, 'download', return_value=self.png_raw):
            # 1) Explicit "收藏这张图" via Controller._reply -> local library saved
            collect_ev = ctrl_mod.Event(
                '100000002', '100000001', 'collect-1', '星糖 收藏这张图', now, now,
                True, False, 0, reply_ids=('img-1',),
            )
            self.env.ctrl.history['100000002'].append(collect_ev)
            self.env.ctrl._reply(collect_ev)
            self.assertEqual(collect_ev.delivery_state, 'sent')
            self.assertIn('已保存到本地表情库', self.env.sender.sent[-1]['text'])

            # Duplicate collect of the identical image reports already stored without duplicating row
            self.env.clock_val[0] = now + 5
            dup_ev = ctrl_mod.Event(
                '100000002', '100000001', 'collect-2', '星糖 收藏这张表情图', now + 5, now + 5,
                True, False, 0, reply_ids=('img-1',),
            )
            self.env.ctrl.history['100000002'].append(dup_ev)
            self.env.ctrl._reply(dup_ev)
            self.assertEqual(dup_ev.delivery_state, 'sent')
            self.assertIn('已在本地', self.env.sender.sent[-1]['text'])

            # Verify durable SQLite library entry with actual local bytes
            with self.env.access.connect() as db:
                lib_rows = db.execute("SELECT * FROM sticker_library WHERE local_bytes>0").fetchall()
            self.assertEqual(len(lib_rows), 1)
            lib_gid, lib_acc, digest_hex = lib_rows[0]['grant_id'], lib_rows[0]['account'], lib_rows[0]['digest']
            with self.env.access.connect() as db:
                row_asset = db.execute("SELECT id FROM chat_media_assets WHERE digest=? ORDER BY updated DESC LIMIT 1", (digest_hex,)).fetchone()
                db_aid = row_asset['id']
            self.assertTrue(db_aid)

            # Give the saved sticker a semantic note + manual filename so catalog/search/name sending works
            grant = self.env.caps.grant(collect_ev)
            row = self.env.caps.row(collect_ev, grant)
            self.env.caps.media.library.note(grant, row, {'digest': digest_hex, 'origin': 'local'}, {
                'description': '粉色开心小猫举牌好耶', 'tags': ['开心', '好耶'],
            })
            with self.env.access.connect() as db:
                info = json.loads(lib_rows[0]['info'] or '{}')
                info['manual_filename'] = '好耶粉色小猫.png'
                db.execute('UPDATE sticker_library SET info=? WHERE grant_id=? AND account=? AND digest=?',
                           (json.dumps(info, ensure_ascii=False), lib_gid, lib_acc, digest_hex))

            # 2) Explicit command: 发送本地收藏表情的第1张
            self.env.sender.sent.clear()
            self.env.clock_val[0] = now + 20
            send_cmd_ev = ctrl_mod.Event('100000002', '100000001', 'send-cmd-1', '星糖 发送本地收藏表情的第1张', now + 20, now + 20, True, False, 0)
            self.env.ctrl.history['100000002'].append(send_cmd_ev)
            self.env.ctrl._reply(send_cmd_ev)
            self.assertEqual(getattr(send_cmd_ev, 'native_media_outcome', {}).get('state'), 'SUCCEEDED')
            self.assertTrue(any(s['method'] == 'send_segments' and s['segments'][0]['type'] == 'image' for s in self.env.sender.sent))

            # 3) Model multi-step media workflow: list_chat_stickers -> read_chat_sticker -> send_chat_sticker -> final JSON
            self.env.sender.sent.clear()
            self.env.clock_val[0] = now + 60  # keep recent image_sources within 300s window

            def media_model_handler(payload):
                seen_tools = [m.get('content', '') for m in payload['messages'] if m.get('role') == 'tool']
                tool_names_offered = [t['function']['name'] for t in (payload.get('tools') or [])]
                if any('"SUCCEEDED"' in c for c in seen_tools):
                    return _model_resp(payload, {
                        'kind': 'chat', 'text': '', 'sources': [], 'evidence': 'supported', 'playful': False,
                    })
                if not seen_tools and 'list_chat_stickers' in tool_names_offered:
                    return _model_resp(payload, '', tool_calls=[{
                        'id': 'c1', 'type': 'function',
                        'function': {'name': 'list_chat_stickers', 'arguments': '{"query":"开心"}'},
                    }])
                # Find the sticker_id returned in list_chat_stickers
                if 'read_chat_sticker' in tool_names_offered and not any('真实原件' in c for c in seen_tools):
                    listed = json.loads(seen_tools[-1])
                    sid = listed['items'][0]['sticker_id']
                    return _model_resp(payload, '', tool_calls=[{
                        'id': 'c2', 'type': 'function',
                        'function': {'name': 'read_chat_sticker', 'arguments': json.dumps({'sticker_id': sid})},
                    }])
                sid = ''
                for prev in seen_tools:
                    obj = json.loads(prev)
                    if 'items' in obj and obj['items']:
                        sid = obj['items'][0]['sticker_id']
                        break
                    if 'sticker_id' in obj:
                        sid = obj['sticker_id']
                return _model_resp(payload, '', tool_calls=[{
                    'id': 'c3', 'type': 'function',
                    'function': {'name': 'send_chat_sticker', 'arguments': json.dumps({'sticker_id': sid})},
                }])

            self.env.attach_model(media_model_handler)
            send_model_ev = ctrl_mod.Event('100000002', '100000001', 'send-mod-1', '星糖，发一张开心的表情图看看好不好', self.env.clock_val[0], self.env.clock_val[0], True, False, 0)
            self.env.ctrl.history['100000002'].append(send_model_ev)
            self.env.ctrl._reply(send_model_ev)
            self.assertEqual(getattr(send_model_ev, 'native_media_outcome', {}).get('state'), 'SUCCEEDED')
            self.assertTrue(any(s['method'] == 'send_segments' for s in self.env.sender.sent))

            # 4) Inline JSON "sticker": "<filename>" along with chat text when model chooses a mood sticker directly
            self.env.sender.sent.clear()
            self.env.clock_val[0] = now + 90
            self.env.attach_model(lambda p: _model_resp(p, {
                'kind': 'chat',
                'text': '好耶！给你配一张粉色小猫图！',
                'sticker': '好耶粉色小猫.png',
                'sources': [], 'evidence': 'supported', 'playful': True,
            }))
            inline_ev = ctrl_mod.Event('100000002', '100000001', 'send-inline-1', '星糖，发张开心的图片顺便和我打个招呼', self.env.clock_val[0], self.env.clock_val[0], True, False, 0)
            self.env.ctrl.history['100000002'].append(inline_ev)
            self.env.ctrl._reply(inline_ev)
            self.assertEqual(getattr(inline_ev, 'native_media_outcome', {}).get('state'), 'SUCCEEDED')
            self.assertEqual(inline_ev.delivery_state, 'sent')
            self.assertTrue(any(s['method'] == 'send_segments' for s in self.env.sender.sent))
            self.assertTrue(any('粉色小猫' in s.get('text', '') for s in self.env.sender.sent))


class WebSearchGroupSendSmokeTest(unittest.TestCase):
    def setUp(self):
        self.env = _IsolatedEnv('search')
        search_rt = SimpleNamespace(control_check=lambda conversation=None, categories=(): '')
        self.env.ctrl.searcher = controller_search.SearchBinding(
            ctrl_mod, self.env.cfg['search'], search_rt,
            lambda: {'SEARCH_BASE': 'https://open.bigmodel.cn/api/paas/v4/web_search', 'SEARCH_API_KEY': 'sk-test'},
        )

    def tearDown(self):
        self.env.close()

    def test_web_search_sends_to_group_and_recovers_plain_text_json_for_auto_only(self):
        now = self.env.clock_val[0]
        self.env.cfg['model']['response_format'] = {'type': 'json_object'}
        self.env.ctrl.history['100000002'].append(ctrl_mod.Event('100000002', '2001', 'w-pre', '聊点新闻', now - 5, now - 5, False, False, 0))

        # Regression for auto_only search_answer returning plain text instead of JSON -> recovers via 1-shot JSON mode
        calls_seen = []

        def auto_only_plain_handler(payload):
            calls_seen.append(bool(payload.get('tools')))
            if payload.get('tools') and not any(m.get('role') == 'tool' or 'web_evidence' in str(m.get('content', '')) for m in payload['messages']):
                return _model_resp(payload, '', tool_calls=[{
                    'id': 'ws-1', 'type': 'function',
                    'function': {'name': 'web_search', 'arguments': '{"query":"今天 农业 新闻"}'},
                }], reasoning='Search agriculture news.')
            if payload.get('tools'):
                # Simulates GLM-5.3-Flash omitting JSON when response_format is off due to auto_only tools
                return _model_resp(payload, '查到一条农业相关政策：财政部与税务总局调整了部分动植物油脂出口退税政策（S1）。')
            return _model_resp(payload, {
                'kind': 'knowledge',
                'text': '查到一条农业相关政策：财政部与税务总局调整了部分动植物油脂出口退税政策。',
                'sources': ['S1'], 'evidence': 'supported', 'playful': False,
            })

        model = self.env.attach_model(auto_only_plain_handler)
        ev = ctrl_mod.Event('100000002', '100000001', 'w-1', '星糖，今天有啥关于农业的新闻？', now, now, True, False, 0)
        self.env.ctrl.history['100000002'].append(ev)

        with patch.object(controller_search.Zhipu, 'search', return_value={
            'ok': True,
            'results': [{'url': 'https://www.gov.cn/zhengce/2026-11/16/agri.htm', 'title': '财政部税务总局调整出口退税政策', 'summary': '取消部分化学改性的动植物油脂出口退税。', 'date': '2026-11-16'}],
            'error': '',
        }):
            self.env.ctrl._reply(ev)

        self.assertEqual(ev.delivery_state, 'sent')
        self.assertEqual(calls_seen, [True, True, False])
        self.assertIsNone(model.http.requests[0].get('response_format'))
        self.assertIsNone(model.http.requests[1].get('response_format'))
        self.assertEqual(model.http.requests[2].get('response_format'), {'type': 'json_object'})
        self.assertEqual(len(self.env.sender.sent), 1)
        body = self.env.sender.sent[0]['text']
        self.assertIn('动植物油脂', body)
        self.assertIn('依据：搜索摘要（尚未核对所引网页正文）', body)
        self.assertIn('https://www.gov.cn/zhengce/2026-11/16/agri.htm', body)
        self.assertNotIn('这次没查成', body)

    def test_web_fetch_url_and_unverified_knowledge_guard_for_group(self):
        now = self.env.clock_val[0]
        self.env.ctrl.history['100000002'].append(ctrl_mod.Event('100000002', '2001', 'f-pre', '看下这个文档', now - 5, now - 5, False, False, 0))

        def fetch_handler(payload):
            if payload.get('tools') and not any(m.get('role') == 'tool' or 'PEP 703' in str(m.get('content', '')) for m in payload['messages']):
                return _model_resp(payload, '', tool_calls=[{
                    'id': 'wf-1', 'type': 'function',
                    'function': {'name': 'web_fetch', 'arguments': '{"source_id":"U1"}'},
                }])
            return _model_resp(payload, {
                'kind': 'knowledge',
                'text': '该页面介绍了 Python 3.13 新增的多线程与交互式 REPL 改进。',
                'sources': ['U1'], 'evidence': 'supported', 'playful': False,
            })

        self.env.attach_model(fetch_handler)
        ev_fetch = ctrl_mod.Event(
            '100000002', '100000001', 'wf-msg',
            '星糖，帮我总结一下 https://docs.python.org/3.13/whatsnew/3.13.html 这个页面的要点',
            now, now, True, False, 0,
        )
        self.env.ctrl.history['100000002'].append(ev_fetch)
        with patch.object(controller_search.DirectWebReader, 'fetch', return_value={
            'ok': True,
            'url': 'https://docs.python.org/3.13/whatsnew/3.13.html',
            'title': 'What’s New In Python 3.13',
            'content': 'Highlights: experimental free-threaded build mode (PEP 703) and an improved colorized interactive interpreter.',
            'error': '',
        }):
            self.env.ctrl._reply(ev_fetch)

        self.assertEqual(ev_fetch.delivery_state, 'sent')
        self.assertEqual(len(self.env.sender.sent), 1)
        self.assertIn('Python 3.13', self.env.sender.sent[0]['text'])
        self.assertIn('依据：网页正文', self.env.sender.sent[0]['text'])
        self.assertIn('https://docs.python.org/3.13/whatsnew/3.13.html', self.env.sender.sent[0]['text'])

        # Unverified knowledge claim without search must fail closed instead of fabricating sources
        self.env.sender.sent.clear()
        self.env.clock_val[0] = now + 100
        self.env.attach_model(lambda p: _model_resp(p, {
            'kind': 'knowledge',
            'text': '据可靠消息，火星已经开通高铁。',
            'sources': [], 'evidence': 'supported', 'playful': False,
        }))
        ev_fail = ctrl_mod.Event(
            '100000002', '100000001', 'wf-bad', '星糖，告诉我今天有哪些突发消息',
            self.env.clock_val[0], self.env.clock_val[0], True, False, 0,
        )
        self.env.ctrl.history['100000002'].append(ev_fail)
        self.env.ctrl._reply(ev_fail)
        self.assertEqual(ev_fail.delivery_state, 'sent')
        self.assertNotIn('火星已经开通高铁', self.env.sender.sent[0]['text'])

    def test_search_discussion_keeps_verified_sources_and_ignores_model_urls(self):
        def handler(payload):
            checked = any('web_evidence' in str(row.get('content','')) for row in payload['messages'])
            if not checked:
                return _model_resp(payload, '', tool_calls=[{
                    'id':'ws-1','type':'function','function':{
                        'name':'web_search','arguments':'{"query":"今日图书馆公告"}'}
                }])
            return _model_resp(payload, {'kind':'discussion','text':'公告摘要提到周六营业。https://invented.example/fake',
                                         'sources':['S1'],'evidence':'supported','playful':False})
        self.env.attach_model(handler)
        now = self.env.clock_val[0]
        event = ctrl_mod.Event('100000002','100000001','web-discuss','星糖，帮我查一下图书馆公告',
                               now,now,True,False,0)
        self.env.ctrl.history[event.group].append(event)
        with patch.object(controller_search.Zhipu,'search',return_value={
                'ok':True,'results':[{'title':'开馆公告','summary':'周六营业。','url':'https://library.example/notice'}]}):
            self.env.ctrl._reply(event)
        self.assertEqual(event.delivery_state,'sent')
        text=self.env.sender.sent[0]['text']
        self.assertIn('公告摘要提到周六营业',text)
        self.assertIn('依据：搜索摘要',text)
        self.assertIn('https://library.example/notice',text)
        self.assertNotIn('invented.example',text)

    def test_news_short_comment_uses_existing_answer_call_and_keeps_sources(self):
        detail = '「最近打开」将从二级菜单移回首页。'
        comment = '「最近打开」出去绕了一圈，终于回家了。'
        body = '更新日志说，下一版会把「最近打开」从二级菜单移回首页。'
        for i, (question, headline, add_comment) in enumerate((
                ('帮我查一下这次应用更新的新闻', '应用发布新版更新日志', True),
                ('帮我查一下这次应用更新，我只想看事实', '应用发布新版更新日志', False),
                ('帮我查一下这条新闻', '事故救援信息发布', False))):
            with self.subTest(question=question, headline=headline):
                self.env.sender.sent.clear()

                def handler(payload):
                    if not any('web_evidence' in str(row.get('content','')) for row in payload['messages']):
                        self.assertNotIn('news_comment=', payload['messages'][0]['content'])
                        return _model_resp(payload, '', tool_calls=[{
                            'id':'ws-comment','type':'function',
                            'function':{'name':'web_search','arguments':'{"query":"应用更新日志"}'}
                        }])
                    if i == 1:
                        self.assertNotIn('news_comment=', payload['messages'][0]['content'])
                    if i == 0:
                        self.assertIn('news_comment=', payload['messages'][0]['content'])
                    # Deliberately return a joke even when the user's instruction
                    # or a serious headline should cause the local guard to drop it.
                    return _model_resp(payload, dict(
                        kind='discussion', text=body, sources=['S1'], evidence='supported', playful=False,
                        news_comment=dict(text=comment, source_id='S1', detail=detail, focus='最近打开'),
                    ))

                model = self.env.attach_model(handler)
                self.env.clock_val[0] += 120
                now = self.env.clock_val[0]
                event = ctrl_mod.Event('100000002','100000001',f'news-comment-{i}','星糖，'+question,
                                       now,now,True,False,0)
                self.env.ctrl.history[event.group].append(event)
                with patch.object(controller_search.Zhipu,'search',return_value={
                    'ok':True,'results':[{'title':headline,'summary':detail,'url':'https://product.example/release'}]
                }):
                    self.env.ctrl._reply(event)
                self.assertEqual(event.delivery_state,'sent')
                self.assertEqual(len(model.http.requests),2)
                sent = self.env.sender.sent[0]['text']
                self.assertTrue(sent.startswith(body))
                self.assertIn('依据：搜索摘要（尚未核对所引网页正文）', sent)
                self.assertTrue(sent.endswith('https://product.example/release'))
                if add_comment:
                    self.assertIn(body+'\n'+comment+'\n依据：', sent)
                else:
                    self.assertNotIn(comment, sent)

    def test_short_comment_requires_a_cited_visible_detail_and_respects_limits(self):
        research = ctrl_mod.research
        dialogue = research.Dialogue.__new__(research.Dialogue)
        dialogue.e = SimpleNamespace(text='帮我看看这条科技新闻')
        body = '这次软件更新把「最近打开」移回首页。'
        detail = '「最近打开」将从二级菜单移回首页。'
        comment = '「最近打开」出去绕了一圈，终于回家了。'
        row = dict(id='U1', title='新版软件发布', summary='',
                   content=detail, page_truncated=True, url='https://product.example/release')
        data = dict(text=comment, source_id='U1', detail=detail, focus='最近打开')

        def review(comment_fields, source=row, **extra):
            value = dict(evidence='supported', news_comment=comment_fields)
            value.update(extra)
            return dialogue.news_comment(value, body, [source])

        self.assertEqual(review(data), comment)
        self.assertEqual(review(data, evidence='conflict'), '')
        self.assertEqual(review(data, source=dict(row, content='仅提到其他界面变化。')), '')
        self.assertEqual(review(data, source=dict(row, content='', summary='')), '')
        self.assertEqual(review(dict(data, source_id='S9')), '')
        self.assertEqual(review(dict(data, focus='开发者')), '')
        self.assertEqual(review(dict(data, text='「最近打开」折腾了40天，终于回来了。')), '')
        self.assertEqual(review(dict(data, text='「最近打开」回来了。大家记得鼓掌。')), '')
        self.assertEqual(review(dict(data, text='「最近打开」'+('绕' * 60))), '')
        self.assertEqual(review(dict(data, text=42)), '')
        self.assertEqual(review(None), '')
        for request in ('列个时间线，只说事实', '只给我来源即可', '只要客观事实', '不带个人看法', '别吐槽这条新闻'):
            with self.subTest(request=request):
                dialogue.e.text=request
                self.assertEqual(review(data), '')

        cfg=self.env.cfg
        cfg['behavior']['serious_reply_chars']=len(body)
        reply=dict(text=body, kind='knowledge', news_comment=comment,
                   evidence_notice='依据：网页正文节选', links=[row['url']])
        formatted=research.format_reply(cfg, dialogue.e, reply)
        self.assertEqual(formatted, body+'\n依据：网页正文节选\n'+row['url'])

    def test_read_page_blank_model_output_returns_labeled_excerpt_and_source(self):
        phases=[]
        def handler(payload):
            checked = any('图书馆集中检修' in str(row.get('content','')) for row in payload['messages'])
            phases.append(checked)
            if not checked:
                return _model_resp(payload,'',tool_calls=[{
                    'id':'wf-1','type':'function','function':{'name':'web_fetch','arguments':'{"source_id":"U1"}'}
                }])
            return _model_resp(payload, '')
        self.env.attach_model(handler)
        now=self.env.clock_val[0]
        event=ctrl_mod.Event('100000002','100000001','web-blank','星糖，总结 https://library.example/notice 这篇网页',
                             now,now,True,False,0)
        self.env.ctrl.history[event.group].append(event)
        with patch.object(controller_search.DirectWebReader,'fetch',return_value={
                'ok':True,'title':'闭馆通知','content':'图书馆集中检修，周五下午闭馆。','truncated':True,
                'url':'https://library.example/notice'}):
            self.env.ctrl._reply(event)
        self.assertIn(True,phases)
        self.assertEqual(event.delivery_state,'sent')
        self.assertEqual(len(self.env.sender.sent),1)
        text=self.env.sender.sent[0]['text']
        self.assertIn('没整理出有效回答',text)
        self.assertIn('图书馆集中检修',text)
        self.assertIn('依据：网页正文节选',text)
        self.assertIn('https://library.example/notice',text)

    def test_empty_fetch_report_does_not_claim_reading_the_page(self):
        def handler(payload):
            return _model_resp(payload,'',tool_calls=[{
                'id':'wf-1','type':'function','function':{'name':'web_fetch','arguments':'{"source_id":"U1"}'}
            }])
        self.env.attach_model(handler)
        now=self.env.clock_val[0]
        event=ctrl_mod.Event('100000002','100000001','web-empty','星糖，读一下 https://library.example/notice',
                             now,now,True,False,0)
        self.env.ctrl.history[event.group].append(event)
        with patch.object(controller_search.DirectWebReader,'fetch',return_value={'ok':True,'content':'   '}):
            self.env.ctrl._reply(event)
        self.assertEqual(event.delivery_state,'sent')
        self.assertIn('看不到正文',self.env.sender.sent[0]['text'])
        self.assertNotIn('依据：网页正文',self.env.sender.sent[0]['text'])

    def test_multi_source_3_ids_and_live_1410_replay(self):
        now = self.env.clock_val[0]
        self.env.cfg['model']['response_format'] = {'type': 'json_object'}
        self.env.cfg['search'].update(max_search_calls=3, max_tool_calls=4, max_model_rounds=4)
        self.env.ctrl.history['100000002'].append(ctrl_mod.Event('100000002', '2001', 'ls-pre', '聊聊科技圈', now - 5, now - 5, False, False, 0))

        def live_1410_handler(payload):
            tools_offered = [t['function']['name'] for t in (payload.get('tools') or [])]
            has_evidence = any(m.get('role') == 'tool' or 'web_evidence' in str(m.get('content', '')) for m in payload['messages'])
            if payload.get('tools') and not has_evidence:
                return _model_resp(payload, '', tool_calls=[
                    {'id': 'ws-a', 'type': 'function', 'function': {'name': 'web_search', 'arguments': '{"query":"今日科技新闻 11月16日"}'}},
                    {'id': 'ws-b', 'type': 'function', 'function': {'name': 'web_search', 'arguments': '{"query":"科技圈最新新闻 2026年11月16日"}'}},
                ])
            if payload.get('tools'):
                # Ensure unrelated sticker/memory schemas were stripped on search_answer
                assert all(n in ('web_search', 'web_fetch') for n in tools_offered), tools_offered
                return _model_resp(
                    payload,
                    '查到了，搜回来的结果日期不太一样，这里如实跟你说：\n\n来源：S1、S2、S3\n\n'
                    '{"kind":"task","text":"搜到了两条2024/2023旧闻和一条2026主权债消息。","sources":["S1","S2","S3"],"evidence":"supported","playful":false}',
                )
            return _model_resp(payload, {
                'kind': 'knowledge',
                'text': '搜到了几条不同年份的新闻：2024科技要闻（S1）、2023早报（S2），以及2026年11月财政部主权债券动态（S3）。',
                'sources': ['S1', 'S2', 'S3'], 'evidence': 'supported', 'playful': False,
            })

        self.env.attach_model(live_1410_handler)
        ev = ctrl_mod.Event('100000002', '100000001', 'ls-1', '今日科技圈有啥新闻？', now, now, True, False, 0)
        self.env.ctrl.history['100000002'].append(ev)

        search_batches = [
            {'ok': True, 'error': '', 'results': [
                {'url': 'https://news.example.com/2024-tech', 'title': '2024科技要闻', 'summary': '2024-11-16 科技摘要。', 'date': '2024-11-16'},
                {'url': 'https://news.example.com/2023-tech', 'title': '2023科技早报', 'summary': '2023-11-16 科技早报。', 'date': '2023-11-16'},
            ]},
            {'ok': True, 'error': '', 'results': [
                {'url': 'https://news.example.com/2026-fin', 'title': '2026年11月债券公告', 'summary': '财政部将在香港发行美元主权债券。', 'date': '2026-11-16'},
            ]},
        ]
        with patch.object(controller_search.Zhipu, 'search', side_effect=search_batches):
            self.env.ctrl._reply(ev)

        self.assertEqual(ev.delivery_state, 'sent')
        self.assertEqual(len(self.env.sender.sent), 1)
        body = self.env.sender.sent[0]['text']
        self.assertIn('2026年11月财政部主权债券动态', body)
        self.assertIn('https://news.example.com/2024-tech', body)
        self.assertIn('https://news.example.com/2023-tech', body)
        self.assertIn('https://news.example.com/2026-fin', body)
        self.assertNotIn('这次没查成', body)

    def test_search_no_results_allows_keyword_retry_and_empty_notice(self):
        now = self.env.clock_val[0]
        self.env.cfg['model']['response_format'] = {'type': 'json_object'}
        self.env.cfg['search'].update(max_search_calls=3, max_tool_calls=4, max_model_rounds=4)
        self.env.ctrl.history['100000002'].append(ctrl_mod.Event('100000002', '2001', 'nr-pre', '试试搜一下', now - 5, now - 5, False, False, 0))

        seen_queries = []

        def retry_handler(payload):
            tool_msgs = [m.get('content', '') for m in payload['messages'] if m.get('role') == 'tool']
            if payload.get('tools') and not tool_msgs:
                return _model_resp(payload, '', tool_calls=[{
                    'id': 'nr-1', 'type': 'function',
                    'function': {'name': 'web_search', 'arguments': '{"query":"今日新闻 热点 11月16日"}'},
                }])
            if payload.get('tools') and any('no_results' in c for c in tool_msgs) and not any('web_evidence' in str(m.get('content', '')) for m in payload['messages']):
                return _model_resp(payload, '', tool_calls=[{
                    'id': 'nr-2', 'type': 'function',
                    'function': {'name': 'web_search', 'arguments': '{"query":"最新科技新闻"}'},
                }])
            return _model_resp(payload, {
                'kind': 'knowledge',
                'text': '换词后搜到最新科技快讯：国产大模型推理延迟进一步下降。',
                'sources': ['S1'], 'evidence': 'supported', 'playful': False,
            })

        def mock_search(query):
            seen_queries.append(query)
            if '11月16日' in query:
                return {'ok': False, 'results': [], 'error': 'no_results'}
            return {'ok': True, 'error': '', 'results': [
                {'url': 'https://tech.example.com/latest', 'title': '最新科技快讯', 'summary': '国产大模型推理延迟显著下降。', 'date': '2026-11-16'},
            ]}

        self.env.attach_model(retry_handler)
        ev_retry = ctrl_mod.Event('100000002', '100000001', 'nr-msg', '星糖，现在能不能在网上搜东西', now, now, True, False, 0)
        self.env.ctrl.history['100000002'].append(ev_retry)
        with patch.object(controller_search.Zhipu, 'search', side_effect=mock_search):
            self.env.ctrl._reply(ev_retry)

        self.assertEqual(ev_retry.delivery_state, 'sent')
        self.assertEqual(seen_queries, ['今日新闻 热点 11月16日', '最新科技新闻'])
        self.assertIn('国产大模型推理延迟', self.env.sender.sent[0]['text'])
        self.assertIn('https://tech.example.com/latest', self.env.sender.sent[0]['text'])

        # If every retry still yields no_results, fail closed with a clear empty-search message (not ambiguous failure)
        self.env.sender.sent.clear()
        self.env.clock_val[0] = now + 50
        self.env.attach_model(lambda p: _model_resp(p, '', tool_calls=[{
            'id': f"empty-{len([m for m in p['messages'] if m.get('role') == 'tool'])}",
            'type': 'function',
            'function': {'name': 'web_search', 'arguments': json.dumps({'query': f"冷门词{len(p['messages'])}"}, ensure_ascii=False)},
        }]))
        ev_empty = ctrl_mod.Event('100000002', '100000001', 'nr-empty', '星糖，帮我搜一个根本不存在的词条', self.env.clock_val[0], self.env.clock_val[0], True, False, 0)
        self.env.ctrl.history['100000002'].append(ev_empty)
        with patch.object(controller_search.Zhipu, 'search', return_value={'ok': False, 'results': [], 'error': 'no_results'}):
            self.env.ctrl._reply(ev_empty)

        self.assertEqual(ev_empty.delivery_state, 'sent')
        self.assertIn('没查到结果', self.env.sender.sent[0]['text'])
        self.assertNotIn('这次没查成', self.env.sender.sent[0]['text'])


class ContinuitySmokeTest(unittest.TestCase):
    group = '100000002'
    other_group = '100000003'
    bot = '100000000'
    owner = '100000001'
    persona = 'dragon_girl'

    def setUp(self):
        self.env = _IsolatedEnv('continuity')
        self.addCleanup(self.env.close)

    def event(self, mid, text, *, group=None, user=None, quotes=()):
        now = self.env.clock_val[0]
        return ctrl_mod.Event(group or self.group, user or self.owner, mid, text,
                              now, now, True, False, 0, reply_ids=quotes)

    def reply(self, event):
        self.env.ctrl.history[event.group].append(event)
        self.env.ctrl._reply(event)
        self.assertEqual(event.delivery_state, 'sent')
        return self.env.sender.sent[-1]['text']

    def reopen_storage(self):
        self.env.ctrl_store.close()
        self.env.store = Store(self.env.store.path)
        self.env.tulpa = Tulpa(self.env.store)
        self.env.ctrl_store = ctrl_mod.Store(self.env.tmp / 'state.sqlite3', latch_send_failures=False)
        self.env.open_controller()

    def test_world_book_progress_reaches_qq_after_reopen_with_ready_oven(self):
        from chatlocal.life import Life
        from chatlocal.world import World

        world = World(self.env.store, clock=self.env.ctrl.clock)
        picked = world.facility(self.bot, self.persona, 'pick_book', item='星糖烘焙手记')
        self.assertEqual(picked['state']['features']['book']['page'], 0)
        self.env.clock_val[0] += 180
        book = world.snapshot(self.bot, self.persona)['features']['book']
        self.assertGreater(book['page'], 0)
        with self.env.store.connect() as db:
            db.execute('''UPDATE world_home_features SET oven_item='strawberry_pie',oven_ready_at=?
              WHERE bot_account=? AND persona_id=?''',
              (self.env.clock_val[0]-1, self.bot, self.persona))
        self.reopen_storage()
        self.env.caps.life = Life(self.env.store, clock=self.env.ctrl.clock)

        def generate(payload):
            system = payload['messages'][0]['content']
            self.assertIn(f'书架当前阅读记录：《{book["title"]}》，读到第{book["page"]}页', system)
            self.assertIn('刚出炉', system)
            return _model_resp(payload, {'kind': 'chat', 'text': f'《{book["title"]}》读到第{book["page"]}页啦。'})

        model = self.env.attach_model(generate)
        text = self.reply(self.event('book-ask', '你在看哪本书？看到第几页了？'))
        self.assertIn(book['title'], text)
        self.assertIn(f'第{book["page"]}页', text)
        self.assertEqual(len(model.http.requests), 1)

    def test_web_reuse_delivered_excerpt_and_isolate_by_sender_group_and_age(self):
        url = 'https://docs.python.org/3.13/whatsnew/3.13.html'
        excerpt = 'Experimental free-threaded mode first appeared in Python 3.13.'
        runtime = SimpleNamespace(control_check=lambda conversation=None, categories=(): '')
        self.env.ctrl.searcher = controller_search.SearchBinding(
            ctrl_mod, self.env.cfg['search'], runtime,
            lambda: {'SEARCH_BASE': 'https://open.bigmodel.cn/api/paas/v4/web_search', 'SEARCH_API_KEY': 'sk-test'},
        )

        def evidence(payload):
            rows = []
            for item in payload['messages']:
                if 'web_evidence' in str(item.get('content')):
                    try:
                        rows.extend(json.loads(item['content']).get('web_evidence', ()))
                    except (TypeError, ValueError):
                        pass
            return rows

        def first(payload):
            rows = evidence(payload)
            if not any(row.get('content') for row in rows):
                return _model_resp(payload, '', tool_calls=[{'id': 'first-fetch', 'type': 'function',
                    'function': {'name': 'web_fetch', 'arguments': '{"source_id":"U1"}'}}])
            return _model_resp(payload, {'kind': 'knowledge', 'text': '这页介绍了 3.13 的自由线程实验模式。',
                                         'sources': ['U1'], 'evidence': 'supported'})

        self.env.attach_model(first)
        with patch.object(controller_search.DirectWebReader, 'fetch', return_value={
            'ok': True, 'url': url, 'title': 'What’s New In Python 3.13', 'content': excerpt,
        }) as fetched:
            self.reply(self.event('web-first', f'帮我总结一下 {url} 这个页面的要点'))
            fetched.assert_called_once()
        quoted = self.env.ctrl.history[self.group][-1].mid
        self.env.clock_val[0] += 3

        def followup(payload):
            rows = evidence(payload)
            self.assertEqual([(row['id'], row['content']) for row in rows], [('R1', excerpt)])
            return _model_resp(payload, {'kind': 'knowledge', 'text': '这段资料写的是从 3.13 开始。',
                                         'sources': ['R1'], 'evidence': 'supported'})

        model = self.env.attach_model(followup)
        with patch.object(controller_search.DirectWebReader, 'fetch') as fetch, \
                patch.object(controller_search.Zhipu, 'search') as search:
            text = self.reply(self.event('web-follow-up', '那旧版本也支持吗？'))
            self.assertIn('含本会话前次资料', text)
            self.assertIn(url, text)
            self.assertEqual(len(model.http.requests), 1)
            fetch.assert_not_called()
            search.assert_not_called()

        def unrelated(payload):
            self.assertFalse(any(row['id'].startswith('R') for row in evidence(payload)))
            return _model_resp(payload, {'kind': 'clarify', 'text': '你说的是哪个版本呀？'})

        self.env.attach_model(unrelated)
        self.env.clock_val[0] += 3
        self.reply(self.event('web-other-user', '这个版本呢？', user='2002', quotes=(quoted,)))
        self.env.clock_val[0] += 3
        self.reply(self.event('web-other-group', '这个版本呢？', group=self.other_group, quotes=(quoted,)))
        self.env.clock_val[0] += research.FOLLOWUP_EVIDENCE_TTL + 1
        self.reply(self.event('web-expired', '那旧版本也支持吗？', quotes=(quoted,)))

        with patch.object(self.env.ctrl, 'p203', None), \
                patch.object(self.env.ctrl.social, 'can_execute', return_value=True), \
                patch.object(controller_search.DirectWebReader, 'fetch', return_value={
                    'ok': True, 'url': url, 'title': 'What’s New In Python 3.13', 'content': excerpt,
                }) as fetch, patch.object(controller_search.Zhipu, 'search') as search:
            self.env.clock_val[0] += 3
            now = self.env.clock_val[0]
            self.env.attach_model(first)
            self.env.ctrl._private_dialogue_to(self.owner, f'帮我总结一下 {url} 这个页面的要点',
                                              'web-private-first', now, now, 1)
            self.assertEqual(self.env.sender.sent[-1]['method'], 'send_private_text')
            self.env.clock_val[0] += 3
            now = self.env.clock_val[0]
            self.env.attach_model(followup)
            self.env.ctrl._private_dialogue_to(self.owner, '那旧版本也支持吗？',
                                              'web-private-followup', now, now, 1)
            self.assertIn('含本会话前次资料', self.env.sender.sent[-1]['text'])
            fetch.assert_called_once()
            search.assert_not_called()

    def test_memory_correction_excludes_old_summary_replies_and_growth_after_reopen(self):
        from chatlocal.life import Life
        from chatlocal.personal_growth import PersonalGrowth
        from chatlocal.tulpa import fingerprint

        allowed = lambda bot, group: bot == self.bot and group == self.group
        growth = PersonalGrowth(self.env.store, clock=self.env.ctrl.clock, allowed=allowed)
        self.env.caps.growth = growth
        self.env.caps.life = Life(self.env.store, clock=self.env.ctrl.clock)
        original = self.event('old-fact', '记住：星桥聚会安排在周六')
        saved, _ = self.env.caps.execute(original, 'remember_chat_fact', {})
        scope, _ = self.env.caps.memory_target(original)
        self.env.clock_val[0] += 3
        ask = self.event('old-question', '星桥聚会是什么安排？')
        self.env.caps.record_source(ask)
        self.assertIn('周六', self.env.caps.recall(ask))
        ask.reply_origin = 'model'
        self.env.caps.record_reply(ask, [dict(state='sent', text='星桥聚会在周六。', message_id='old-reply')])
        with self.env.store.connect() as db:
            row = db.execute("SELECT * FROM messages WHERE source_id='old-reply'").fetchone()
            db.execute('INSERT INTO tulpa_memory_sources VALUES (?,?,?)',
                       (saved['scope_id'], row['id'], fingerprint(row)))
            db.execute('UPDATE tulpa_scopes SET automatic=? WHERE id=?', ('旧聚会摘要：周六', saved['scope_id']))
            group_scope = f'{self.bot}:group:{self.group}'
            db.execute('''INSERT INTO hippocampus_topics(conversation_id,topic,summary,first_ts,last_ts,updated,digest_hash)
              VALUES(?,?,?,?,?,?,?)''', (group_scope, '星桥聚会', '旧群话题印象：周六',
                                         original.at - 10, original.at + 10, original.at, 'old-hippo'))
            db.execute('INSERT INTO hippocampus_impressions(conversation_id,user_id,sample_quotes) VALUES(?,?,?)',
                       (group_scope, self.owner, json.dumps([original.text], ensure_ascii=False)))
            exchange = db.execute("SELECT id FROM growth_exchanges WHERE turn_id='old-question'").fetchone()[0]
            review = db.execute('INSERT INTO growth_reviews(bot,group_id,exchange_id,rating,created,updated) '
                                "VALUES(?,?,?,'helpful',1,1)", (self.bot, self.group, exchange)).lastrowid
            evidence = json.dumps(dict(exchange_ids=[exchange], review_ids=[review], review_revisions={str(review): 1}))
            db.execute("INSERT INTO growth_insights(bot,group_id,kind,summary,confidence,evidence,created,updated) "
                       "VALUES(?,?,'preference','星桥聚会安排在周六',.8,?,1,1)", (self.bot, self.group, evidence))
        self.assertTrue(growth.context(self.bot, self.group, '星桥聚会'))

        self.env.clock_val[0] += 3
        correction = self.event('fact-correction', '纠正记忆：星桥聚会安排在周六 => 星桥聚会安排在周日')
        result, _ = self.env.caps.execute(correction, 'remember_chat_fact', {})
        self.assertEqual(result['revision'], 2)
        self.reopen_storage()
        self.env.caps.growth = PersonalGrowth(self.env.store, clock=self.env.ctrl.clock, allowed=allowed)
        self.env.caps.life = Life(self.env.store, clock=self.env.ctrl.clock)
        self.assertEqual(self.env.tulpa.retrieve(scope)['memory'], '')
        self.assertFalse(self.env.caps.growth.context(self.bot, self.group, '星桥聚会'))
        with self.env.store.connect() as db:
            self.assertIn('周六', db.execute("SELECT content FROM messages WHERE source_id='old-fact'").fetchone()[0])
            self.assertIn('周六', db.execute("SELECT reply FROM growth_exchanges WHERE turn_id='old-question'").fetchone()[0])

        self.env.clock_val[0] += 3
        def generate(payload):
            body = '\n'.join(str(item['content']) for item in payload['messages'])
            self.assertIn('星桥聚会安排在周日', body)
            self.assertNotIn('周六', body)
            return _model_resp(payload, {'kind': 'chat', 'text': '星桥聚会现在定在周日。'})

        self.env.attach_model(generate)
        text = self.reply(self.event('fact-after-reopen', '星桥聚会现在定在哪天？'))
        self.assertIn('周日', text)


if __name__ == '__main__':
    unittest.main(verbosity=2)
