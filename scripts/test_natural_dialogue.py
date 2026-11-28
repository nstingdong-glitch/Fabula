"""Offline regression checks; temp databases, fake model, no QQ/provider calls.

Run: runtime/python.exe -X utf8 -B scripts/test_natural_dialogue.py
"""
import contextlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
CONFIG=ROOT/'controller/config.example.json'
if not CONFIG.exists():CONFIG=ROOT.parent/'controller/config.example.json'
for folder in (ROOT,ROOT/'controller',ROOT.parent/'controller'):
    if folder.is_dir() and str(folder) not in sys.path:sys.path.insert(0,str(folder))
import dialogue_style
import research
import controller
from chatlocal.life import Life, initialize as initialize_life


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


class ConversationSignals(unittest.TestCase):
    def test_recorded_echoes_are_candidates_for_review(self):
        cases = [
            ('刚才还被人夸会说话呢，正开心着', '被夸会说话，那确实值得开心。'),
            ('刚才那句是打在企业专属通道里的，外面看不见哦', '企业专属通道，这词用得挺讲究。'),
            ('人家连警报都自己拉自己接，业务闭环了属于是', '警报自己拉自己接，听着像自助餐，拿完还自己收盘子'),
        ]
        for incoming, reply in cases:
            with self.subTest(reply=reply):
                self.assertIn('echo_opening', dialogue_style.assess(reply, incoming)['issues'])

    def test_direct_reactions_need_no_extra_request(self):
        for incoming, reply in [
            ('刚才还被人夸会说话呢，正开心着', '谁夸的呀？'),
            ('终于下班了', '快跑，别让老板看见你在线。'),
            ('给你放假', '放假？那我先溜了。'),
            ('周报一直没人批', '先欠着吧，再开会就下不了班了。'),
        ]:
            with self.subTest(reply=reply):
                self.assertEqual(dialogue_style.assess(reply, incoming)['issues'], [])

    def test_necessary_quotation_and_transformations_are_exempt(self):
        for incoming in ('请原样复述：企业专属通道，这词用得挺讲究。',
                         '只回复企业专属通道', '翻译：企业专属通道',
                         '解释“企业专属通道”的意思'):
            self.assertEqual(dialogue_style.assess('企业专属通道，这词用得挺讲究。', incoming)['issues'], [])

    def test_a_request_to_avoid_echoing_does_not_disable_review(self):
        self.assertFalse(dialogue_style.preserve_requested_text('不要复述我的话'))
        self.assertTrue(dialogue_style.preserve_requested_text('请逐字输出这句话'))

    def test_previous_voice_is_evidence_not_an_instruction(self):
        reply = '我先去看看今天的调用记录。'
        self.assertIn('reused_reply', dialogue_style.assess(reply, '今天有空吗', [reply])['issues'])
    def test_reused_question_is_still_reviewed(self):
        reply = '你今天到底在忙什么呢？'
        self.assertIn('reused_reply', dialogue_style.assess(reply, '今天有空吗', [reply])['issues'])
        self.assertEqual(dialogue_style.assess(reply, '今天有空吗')['issues'], [])

    def test_safe_agreement_gets_a_review(self):
        incoming = '还好现在argon在折扣'
        reply = '折扣期用着确实划算，账单也别太吓人就好'
        self.assertIn('bland_agreement', dialogue_style.assess(reply, incoming)['issues'])
        for personal in ('那我可要多薅一点，账单来了我就装死。',
                         '我倒是更想知道折完够不够我乱说话。',
                         '哈哈，折扣是好事，但我先看看钱包。'):
            with self.subTest(reply=personal):
                self.assertNotIn('bland_agreement', dialogue_style.assess(personal, incoming)['issues'])


class BoundedRewrite(unittest.TestCase):
    def setUp(self):
        cfg = json.loads(CONFIG.read_text('utf-8'))
        cfg['behavior']['style_check']='enforce'  # This fixture specifically tests the opt-in rewrite.
        research.configure(cfg)
        self.event = SimpleNamespace(text='刚才还被人夸会说话呢，正开心着', direct=False,
                                     model_calls_remaining=2, recent_reply_texts=[])
        self.ctrl = SimpleNamespace(c=cfg, audit=SimpleNamespace(write=Mock()), trace=Mock(),
                                    note=Mock(), generation_block=lambda e: '',
                                    prepare_model_messages=lambda e, m, t, s: m,
                                    _model_call=Mock())
        self.dialogue = object.__new__(research.Dialogue)
        self.dialogue.ctrl, self.dialogue.e = self.ctrl, self.event
        self.dialogue.base = [dict(role='system',content=research.policy(cfg)),
                              dict(role='user',content=self.event.text)]
        self.dialogue.attempt = 'first'
        self.dialogue.counts = {'search':0,'fetch':0}
        self.dialogue.sources, self.dialogue.visible = {}, {}
        self.dialogue.errors, self.dialogue.direct_read = [], False
        self.original = dict(kind='chat',text='被夸会说话，那确实值得开心。',links=[],searched=False)

    def response(self, text, kind='chat', calls=None):
        return dict(attempt='review', calls=calls or [],
                    text=json.dumps(dict(kind=kind,text=text,playful=False),ensure_ascii=False))

    def test_one_rewrite_can_be_shorter_and_carries_context(self):
        self.ctrl._model_call.return_value = self.response('谁夸的呀？')
        result = self.dialogue.repair_style(self.original)
        self.assertEqual(result['text'], '谁夸的呀？')
        self.ctrl._model_call.assert_called_once()
        args = self.ctrl._model_call.call_args.args
        self.assertIsNone(args[2])
        packet = json.loads(args[1][-1]['content'])
        self.assertEqual(packet['conversation_signals'], ['echo_opening'])

    def test_helpful_continuation_can_survive_the_semantic_review(self):
        draft = dict(self.original,text='企业专属通道已经开通，先看一下邀请邮件。')
        self.event.text = '企业专属通道已经开通了吗'
        self.ctrl._model_call.return_value = self.response(draft['text'])
        self.assertEqual(self.dialogue.repair_style(draft)['text'], draft['text'])

    def test_bland_agreement_triggers_one_rewrite(self):
        self.event.text = '还好现在argon在折扣'
        draft = dict(self.original, text='折扣期用着确实划算，账单也别太吓人就好')
        self.ctrl._model_call.return_value = self.response('那我可要多薅一点，账单来了我就装死。')
        result = self.dialogue.repair_style(draft)
        self.assertEqual(result['text'], '那我可要多薅一点，账单来了我就装死。')
        self.ctrl._model_call.assert_called_once()
        packet = json.loads(self.ctrl._model_call.call_args.args[1][-1]['content'])
        self.assertIn('bland_agreement', packet['conversation_signals'])

    def test_a_clean_reply_costs_no_rewrite(self):
        result = self.dialogue.repair_style(dict(self.original,text='趁热再去要两句。'))
        self.assertEqual(result['text'], '趁热再去要两句。')
        self.ctrl._model_call.assert_not_called()

    def test_failed_or_tool_call_review_preserves_draft_and_dispatches_nothing(self):
        for response in (None, self.response('',calls=[{'function':{'name':'send_chat_sticker'}}])):
            self.ctrl._model_call.reset_mock()
            self.ctrl._model_call.return_value = response
            result = self.dialogue.repair_style(self.original)
            self.assertEqual(result['text'], self.original['text'])
            self.ctrl._model_call.assert_called_once()

    def test_no_budget_or_cancelled_generation_starts_no_review(self):
        self.event.model_calls_remaining = 0
        self.assertEqual(self.dialogue.repair_style(self.original)['text'], self.original['text'])
        self.event.model_calls_remaining = 2
        self.ctrl.generation_block = lambda e: 'stopped'
        self.dialogue.repair_style(self.original)
        self.ctrl._model_call.assert_not_called()

    def test_unimproved_second_draft_does_not_start_a_loop(self):
        self.ctrl._model_call.return_value = self.response(self.original['text'])
        self.dialogue.repair_style(self.original)
        self.ctrl._model_call.assert_called_once()

    def test_direct_question_is_not_lost_to_style_review_silence(self):
        self.event.direct = True
        self.ctrl._model_call.return_value = self.response('',kind='silent')
        self.assertEqual(self.dialogue.repair_style(self.original)['text'], self.original['text'])

    def test_ordinary_interjection_can_be_dropped_by_model(self):
        self.ctrl._model_call.return_value = self.response('',kind='silent')
        self.assertEqual(self.dialogue.repair_style(self.original)['kind'], 'silent')

    def test_verbatim_is_preserved_through_the_whole_style_path(self):
        self.event.text = '请原样复述：这波我认'
        result = dict(self.original,text='这波我认',playful=True)
        result = self.dialogue.repair_style(self.dialogue.maybe_tone(result))
        self.assertEqual(research.format_reply(self.ctrl.c,self.event,result), '这波我认')
        self.ctrl._model_call.assert_not_called()

    def test_knowledge_is_not_rewritten_as_casual_chat(self):
        self.dialogue.repair_style(dict(self.original,kind='discussion'))
        self.ctrl._model_call.assert_not_called()


class LifeTimelineIsolation(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = TempStore(Path(self.temp.name)/'test.sqlite3')
        with self.store.connect() as db:
            initialize_life(db)

    def tearDown(self):
        self.temp.cleanup()

    def test_dialogue_history_stays_in_timeline_but_not_system_memory(self):
        with self.store.connect() as db:
            for i,kind in enumerate(['decision']+['received','sent']*30):
                db.execute('INSERT INTO life_events(bot_account,persona_id,conversation_id,source,kind,'
                           'summary,at) VALUES(?,?,?,?,?,?,?)',('999','test','123','model',kind,str(i),i))
        life=Life(self.store)
        lines=life.prompt_events('999','test',conversation_id='123',exclude_kinds=('received','sent'))
        self.assertEqual(len(lines),1)
        self.assertEqual(len(life.recent('999','test',conversation_id='123')),8)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM life_events').fetchone()[0],61)


class PromptConsistency(unittest.TestCase):
    def test_runtime_plain_message_policy(self):
        cfg=json.loads(CONFIG.read_text('utf-8'))
        text=research.policy(cfg)
        for instruction in ('耳朵垂下来','动作只用柔软','捏捏裙角','只能用含糊咕哝'):
            self.assertNotIn(instruction,text)
        self.assertIn('确实想知道才追问，没必要插话时可以安静听着',text)
        self.assertIn('认真话题就认真回应',text)
        # Personal cards are mutable user assets, not clean-release fixtures.
        # Their wording must not be required by the packaged runtime test.


if __name__=='__main__':
    unittest.main(verbosity=2)
