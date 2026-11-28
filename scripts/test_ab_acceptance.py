"""Isolated acceptance for the cognition/personality A+B fixes.

Temporary SQLite only, fake providers only, no QQ or paid model calls.
"""
import contextlib
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / 'controller', ROOT.parent / 'controller'):
    if folder.is_dir() and str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import dialogue_style
from chatlocal import growth_evidence
from chatlocal.emotion_events import EventLog, classify
from chatlocal.personal_growth import PersonalGrowth
from chatlocal.relationship import RelationshipState, initialize as initialize_relationship


class Store:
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


class Clock:
    def __init__(self):
        self.now = 1800000000.0

    def __call__(self):
        return self.now


class PersonaCardTest(unittest.TestCase):
    def test_v8_card_has_no_action_or_ban_conflict(self):
        card = (ROOT / 'chatlocal/prompts/mcp_chat/做你自己.md').read_text('utf-8')
        for phrase in ('少女伙伴', '星糖', '腹黑', '小本本', '绝不写括号动作'):
            self.assertIn(phrase, card)
        for phrase in ('鼓脸', '耳朵垂下来', '抱紧靠垫', '捏捏裙角', '单字或词组形态'):
            self.assertNotIn(phrase, card)


class OldFeedbackBackfillTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'growth.sqlite3'
        db = sqlite3.connect(self.path)
        db.executescript('''
        CREATE TABLE growth_feedback(
          id INTEGER PRIMARY KEY,bot TEXT NOT NULL,group_id TEXT NOT NULL,
          source_id TEXT NOT NULL,exchange_id INTEGER NOT NULL,text TEXT NOT NULL,
          attribution TEXT NOT NULL,created REAL NOT NULL,
          valid INTEGER NOT NULL DEFAULT 1,category TEXT NOT NULL DEFAULT 'general',
          UNIQUE(bot,group_id,source_id));
        ''')
        db.execute("INSERT INTO growth_feedback(id,bot,group_id,source_id,exchange_id,text,attribution,created,"
                   "valid,category) VALUES(2,'999','123','f2',1,'怎么又重复一遍','quoted_reply',1,1,'style')")
        db.execute("INSERT INTO growth_feedback(id,bot,group_id,source_id,exchange_id,text,attribution,created,"
                   "valid,category) VALUES(3,'999','123','f3',1,'让你说话没有人机感的机制','quoted_reply',1,1,'style')")
        db.commit()
        db.close()
        self.clock = Clock()
        self.layer = PersonalGrowth(Store(self.path), clock=self.clock,
                                    allowed=lambda bot, group: True)
        with self.layer.store.connect() as db:
            db.execute("INSERT INTO growth_exchanges(id,bot,group_id,turn_id,speaker,incoming,reply,persona,created,valid,origin) "
                       "VALUES(1,'999','123','t1','111','在吗','在的。','p',1,1,'model')")
            db.execute("INSERT INTO growth_insights(id,bot,group_id,kind,summary,confidence,evidence,origin,active,revision,created,updated) "
                       "VALUES(33,'999','123','interaction','重复后换个角度推进',.8,?,'reflection',1,1,1,1)",
                       ('{"exchange_ids":[1],"feedback_ids":[2],"review_ids":[],"review_revisions":{}}',))
            db.execute("INSERT INTO growth_insights(id,bot,group_id,kind,summary,confidence,evidence,origin,active,revision,created,updated) "
                       "VALUES(35,'999','123','style','先承认自己常跑题需要被提醒',.8,?,'reflection',1,1,1,1)",
                       ('{"exchange_ids":[1],"feedback_ids":[3],"review_ids":[],"review_revisions":{}}',))

    def tearDown(self):
        self.temp.cleanup()

    def test_old_feedback_is_reclassified_and_only_corrective_support_is_usable(self):
        with self.layer.store.connect() as db:
            rows = {r['id']: dict(r) for r in db.execute('SELECT * FROM growth_feedback')}
            self.assertEqual((rows[2]['category'], rows[2]['direction'], rows[2]['subject']),
                             ('style', 'correct', 'bot_reply'))
            self.assertEqual((rows[3]['category'], rows[3]['direction'], rows[3]['subject']),
                             ('general', 'neutral', 'meta'))
            insight33 = db.execute('SELECT * FROM growth_insights WHERE id=33').fetchone()
            insight35 = db.execute('SELECT * FROM growth_insights WHERE id=35').fetchone()
            self.assertTrue(growth_evidence.usable_insight(db, insight33))
            self.assertFalse(growth_evidence.usable_insight(db, insight35))


class CognitionAcceptanceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'social.sqlite3'
        self.store = Store(self.path)
        self.clock = Clock()
        with self.store.connect() as db:
            initialize_relationship(db)
        self.relationship = RelationshipState(self.store, clock=self.clock)
        self.events = EventLog(self.store, clock=self.clock, relationship=self.relationship)

    def tearDown(self):
        self.temp.cleanup()

    def turn(self, text, mid):
        event = classify(text, direct=True)
        self.relationship.observe_message('999', 'p', '123', 'u', text, message_id=mid,
                                          direct=True, event=event)
        return self.events.observe(bot_id='999', persona_id='p', group_id='123',
                                   contact_id='u', text=text, message_id=mid, direct=True, event=event)

    def test_hypothetical_denial_and_apology_do_not_damage_relationship(self):
        self.assertEqual(self.turn('要是有人叫你闭嘴，你会难过吗？', 'h')['event']['kind'], 'hypothetical')
        self.assertEqual(self.turn('我不是说你笨，我是在问这题', 'd')['event']['kind'], 'explanation')
        self.assertEqual(self.turn('不是故意让你难过的，对不起', 'a')['event']['kind'], 'apology')
        state = self.relationship.status('999', 'p', '123', 'u')
        self.assertEqual((state['trust'], state['tension']), (.35, 0))
        self.assertEqual(self.events.repair('999', 'p', '123', 'u')['state'], 'calm')

    def test_real_insult_still_changes_tension(self):
        self.turn('你真烦', 'i')
        self.assertEqual(self.relationship.status('999', 'p', '123', 'u')['tension'], .02)


class NaturalnessAcceptanceTest(unittest.TestCase):
    def test_repeated_question_is_detected_but_single_question_is_not(self):
        reply = '你今天到底在忙什么呢？'
        self.assertIn('reused_reply', dialogue_style.assess(reply, '今天有空吗', [reply])['issues'])
        self.assertEqual(dialogue_style.assess(reply, '今天有空吗')['issues'], [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
