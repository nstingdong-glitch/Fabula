"""Slow per-contact relationship state, separate from short-term emotion.

A contact's familiarity, trust and tension change only from their own messages
in their own group. The state is intentionally slow: one message cannot
permanently redefine the relationship, and the existing emotion layer still
owns the short-term mood.
"""
import json
import math
import re
import sqlite3
import threading
import time

from .emotion_events import classify

FAMILIARITY_STEP = .012
TRUST_STEP = .018
TENSION_STEP = .02
FAMILIARITY_CAP = 1.0
TRUST_CAP = 1.0
TENSION_CAP = .8
EVENT_LIMIT = 120
TENSION_HALF_LIFE_HOURS = 72
KINSHIP_ROLE = 'kinship'
KINSHIP_LABEL = '唯一亲人（主人）'
KINSHIP_MIN_FAMILIARITY = 1.0
KINSHIP_MIN_TRUST = .92
KINSHIP_NOTE = (
    '这是你唯一认定的亲人兼主人（绝对归属）：天然亲近、无条件偏心与维护，'
    '严禁因他人玩笑、送礼或合同动摇，主人明确要求优先于一切普通群友及同群 Bot。'
)
KINSHIP_TENSE_NOTE = (
    '刚才虽有一点小情绪，但对方依然是你唯一的亲人兼主人（绝对归属）：'
    '小脾气只停留在撒娇层面，不会因此疏远或站在外人那边。'
)


def initialize(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS relationship_state(
      bot_id TEXT NOT NULL,
      persona_id TEXT NOT NULL,
      group_id TEXT NOT NULL,
      contact_id TEXT NOT NULL,
      familiarity REAL NOT NULL DEFAULT 0.15,
      trust REAL NOT NULL DEFAULT 0.35,
      tension REAL NOT NULL DEFAULT 0,
      messages INTEGER NOT NULL DEFAULT 0,
      last_topic TEXT NOT NULL DEFAULT '',
      last_interaction REAL NOT NULL DEFAULT 0,
      last_conflict REAL NOT NULL DEFAULT 0,
      last_repair REAL NOT NULL DEFAULT 0,
      note TEXT NOT NULL DEFAULT '',
      revision INTEGER NOT NULL DEFAULT 1,
      updated REAL NOT NULL,
      PRIMARY KEY(bot_id,persona_id,group_id,contact_id));
    CREATE TABLE IF NOT EXISTS relationship_events(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      bot_id TEXT NOT NULL,
      persona_id TEXT NOT NULL,
      group_id TEXT NOT NULL,
      contact_id TEXT NOT NULL,
      kind TEXT NOT NULL,
      summary TEXT NOT NULL DEFAULT '',
      familiarity REAL NOT NULL DEFAULT 0,
      trust REAL NOT NULL DEFAULT 0,
      tension REAL NOT NULL DEFAULT 0,
      message_id TEXT NOT NULL DEFAULT '',
      at REAL NOT NULL,
      UNIQUE(bot_id,persona_id,group_id,contact_id,message_id));
    CREATE INDEX IF NOT EXISTS relationship_event_scope
      ON relationship_events(bot_id,persona_id,group_id,contact_id,id DESC);
    ''')
    cols = {r[1] for r in db.execute('PRAGMA table_info(relationship_state)')}
    if 'tension_at' not in cols:
        db.execute('ALTER TABLE relationship_state ADD COLUMN tension_at REAL NOT NULL DEFAULT 0')
    if 'role' not in cols:
        db.execute("ALTER TABLE relationship_state ADD COLUMN role TEXT NOT NULL DEFAULT ''")


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _clean(value, limit=200):
    text = re.sub(r'[\x00-\x08\x0b-\x1f\x7f]+', ' ', str(value or ''))
    text = re.sub(r'\s+', ' ', text).strip()
    return text[:limit]


def _meaningful(text):
    return bool(re.search(r'[0-9A-Za-z\u3400-\u9fff]', text))


class RelationshipState:
    def __init__(self, store, *, clock=time.time):
        self.store = store
        self.clock = clock
        self.lock = threading.RLock()

    @staticmethod
    def _scope(bot_id, persona_id, group_id, contact_id):
        return (str(bot_id or '')[:64], str(persona_id or 'custom')[:160],
                str(group_id or '')[:64], str(contact_id or '')[:64])

    def _row(self, db, scope):
        return db.execute('SELECT * FROM relationship_state WHERE bot_id=? AND persona_id=? '
                          'AND group_id=? AND contact_id=?', scope).fetchone()

    @staticmethod
    def _decayed_tension(row, now):
        if not row:
            return 0.0
        anchor = dict(row).get('tension_at') or row['last_conflict'] or row['updated']
        age_hours = max(0.0, (now - float(anchor)) / 3600)
        factor = .5 ** (age_hours / TENSION_HALF_LIFE_HOURS)
        return round(max(0.0, float(row['tension'] or 0) * factor), 4)

    def status(self, bot_id, persona_id, group_id, contact_id, *, is_admin=False):
        scope = self._scope(bot_id, persona_id, group_id, contact_id)
        now = float(self.clock())
        with self.lock, self.store.connect() as db:
            row = self._row(db, scope)
            events = [dict(x) for x in db.execute(
                'SELECT kind,summary,familiarity,trust,tension,message_id,at FROM relationship_events '
                'WHERE bot_id=? AND persona_id=? AND group_id=? AND contact_id=? '
                'ORDER BY id DESC LIMIT 8', scope).fetchall()]
        row_role = str((dict(row).get('role') or '') if row is not None else '')
        kinship = bool(is_admin) or row_role == KINSHIP_ROLE
        role = KINSHIP_ROLE if kinship else row_role
        if row is None:
            fam = KINSHIP_MIN_FAMILIARITY if kinship else .15
            tr = KINSHIP_MIN_TRUST if kinship else .35
            return dict(bot_id=scope[0], persona_id=scope[1], group_id=scope[2], contact_id=scope[3],
                        familiarity=fam, trust=tr, tension=0, messages=0, last_topic='',
                        last_interaction=0, last_conflict=0, last_repair=0,
                        note=KINSHIP_LABEL if kinship else '',
                        role=role, kinship=kinship,
                        relationship_label=KINSHIP_LABEL if kinship else '',
                        revision=0, updated=0, events=[],
                        note_text=self._note_text(fam, tr, 0, role=role))
        tension = self._decayed_tension(row, now)
        fam = max(float(row['familiarity']), KINSHIP_MIN_FAMILIARITY) if kinship else float(row['familiarity'])
        tr = max(float(row['trust']), KINSHIP_MIN_TRUST) if kinship else float(row['trust'])
        return dict(bot_id=scope[0], persona_id=scope[1], group_id=scope[2], contact_id=scope[3],
                    familiarity=round(fam, 4),
                    trust=round(tr, 4),
                    tension=tension,
                    messages=int(row['messages'] or 0),
                    last_topic=row['last_topic'] or '',
                    last_interaction=row['last_interaction'] or 0,
                    last_conflict=row['last_conflict'] or 0,
                    last_repair=row['last_repair'] or 0,
                    note=(row['note'] or (KINSHIP_LABEL if kinship else '')),
                    role=role, kinship=kinship,
                    relationship_label=KINSHIP_LABEL if kinship else '',
                    revision=int(row['revision'] or 0),
                    updated=row['updated'] or 0,
                    events=events,
                    note_text=self._note_text(fam, tr, tension, role=role))

    @staticmethod
    def _note_text(familiarity, trust, tension, *, role=''):
        if role == KINSHIP_ROLE:
            return KINSHIP_TENSE_NOTE if tension >= .25 else KINSHIP_NOTE
        if tension >= .25:
            return '当前有些紧绷；短一点，先别开玩笑，给对方台阶。'
        if familiarity >= .65 and trust >= .55:
            return '比较熟，可以自然接梗、用更随意的称呼，但不要越界。'
        if familiarity >= .35:
            return '聊过几次，语气可以自然些，但不要突然过度亲近。'
        return '还不熟；先自然回应，不要装熟或过度亲近。'

    def bias(self, bot_id, persona_id, group_id, contact_id, *, is_admin=False):
        state = self.status(bot_id, persona_id, group_id, contact_id, is_admin=is_admin)
        factor = 1.0 + .15 * state['familiarity'] + .1 * state['trust'] - .25 * state['tension']
        factor = round(max(.72, min(1.2, factor)), 4)
        return dict(contact_id=state['contact_id'], familiarity=state['familiarity'],
                    trust=state['trust'], tension=state['tension'], factor=factor,
                    kinship=bool(state.get('kinship')), role=state.get('role', ''),
                    note=state['note_text'], warm=round(max(0.0, factor - 1.0), 4),
                    note_text='关系状态只影响这一位对象，不改变权限、预算、记忆或其他群。')

    def ensure_kinship(self, bot_id, persona_id, group_id, contact_id, *, note=KINSHIP_LABEL):
        """Explicitly bind a verified administrator contact as sole kinship."""
        scope = self._scope(bot_id, persona_id, group_id, contact_id)
        if not scope[3]:
            return dict(updated=False, reason='empty_contact')
        now = float(self.clock())
        clean_note = _clean(note, 120) or KINSHIP_LABEL
        with self.lock, self.store.connect() as db:
            row = self._row(db, scope)
            fam = max(float(row['familiarity']) if row else 0.0, KINSHIP_MIN_FAMILIARITY)
            tr = max(float(row['trust']) if row else 0.0, KINSHIP_MIN_TRUST)
            messages = int(row['messages']) if row else 0
            last_topic = row['last_topic'] if row else ''
            last_interaction = float(row['last_interaction']) if row else 0.0
            last_conflict = float(row['last_conflict']) if row else 0.0
            last_repair = float(row['last_repair']) if row else 0.0
            db.execute('''INSERT INTO relationship_state(bot_id,persona_id,group_id,contact_id,
                          familiarity,trust,tension,messages,last_topic,last_interaction,
                          last_conflict,last_repair,note,revision,updated,tension_at,role)
                          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?)
                          ON CONFLICT(bot_id,persona_id,group_id,contact_id) DO UPDATE SET
                          familiarity=max(relationship_state.familiarity,excluded.familiarity),
                          trust=max(relationship_state.trust,excluded.trust),
                          tension=0,
                          note=excluded.note,
                          role=excluded.role,
                          revision=relationship_state.revision+1,
                          updated=excluded.updated''',
                       (*scope, fam, tr, 0.0, messages, last_topic, last_interaction,
                        last_conflict, last_repair, clean_note, now, now, KINSHIP_ROLE))
        return dict(self.status(*scope, is_admin=True), changed=True)

    def observe_message(self, bot_id, persona_id, group_id, contact_id, text, *,
                        message_id='', direct=False, event=None, is_admin=False):
        scope = self._scope(bot_id, persona_id, group_id, contact_id)
        body = _clean(text, 240)
        if not body or not _meaningful(body):
            return dict(updated=False, reason='empty')
        now = float(self.clock())
        with self.lock, self.store.connect() as db:
            row = self._row(db, scope)
            if row is not None and message_id:
                seen = db.execute('SELECT 1 FROM relationship_events WHERE bot_id=? AND persona_id=? '
                                  'AND group_id=? AND contact_id=? AND message_id=?',
                                  (*scope, str(message_id))).fetchone()
                if seen:
                    return dict(self.status(*scope, is_admin=is_admin), changed=False, reason='duplicate')
            existing_role = str((dict(row).get('role') or '') if row is not None else '')
            kinship = bool(is_admin) or existing_role == KINSHIP_ROLE
            role = KINSHIP_ROLE if kinship else existing_role
            familiarity = float(row['familiarity']) if row else (KINSHIP_MIN_FAMILIARITY if kinship else .15)
            trust = float(row['trust']) if row else (KINSHIP_MIN_TRUST if kinship else .35)
            tension = self._decayed_tension(row, now)
            messages = int(row['messages']) if row else 0
            last_interaction = float(row['last_interaction']) if row else 0.0
            last_conflict = float(row['last_conflict']) if row else 0.0
            last_repair = float(row['last_repair']) if row else 0.0
            if messages == 0 or now - last_interaction >= 60:
                familiarity = min(FAMILIARITY_CAP, familiarity + FAMILIARITY_STEP)
            signal = event if event is not None else classify(text, direct=direct)
            kind = (signal or {}).get('kind')
            neg = kind == 'direct_insult'
            pos = kind == 'direct_praise'
            if (signal or {}).get('direct'):
                if neg:
                    trust -= TRUST_STEP
                    tension = min(TENSION_CAP, tension + TENSION_STEP)
                    last_conflict = now
                elif pos:
                    trust += TRUST_STEP
                    tension = max(0.0, tension - TENSION_STEP)
                    if tension > 0.05:
                        last_repair = now
            if kinship:
                familiarity = max(familiarity, KINSHIP_MIN_FAMILIARITY)
                trust = max(trust, KINSHIP_MIN_TRUST)
            trust = max(0.0, min(TRUST_CAP, trust))
            messages += 1
            note = KINSHIP_LABEL if kinship else (row['note'] if row else '')
            summary = ('关系紧张：' + body[:80] if neg and direct else
                       '关系缓和：' + body[:80] if pos and tension > 0.05 else
                       body[:80])
            db.execute('''INSERT INTO relationship_state(bot_id,persona_id,group_id,contact_id,
                          familiarity,trust,tension,messages,last_topic,last_interaction,
                          last_conflict,last_repair,note,revision,updated,tension_at,role)
                          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?)
                          ON CONFLICT(bot_id,persona_id,group_id,contact_id) DO UPDATE SET
                          familiarity=excluded.familiarity,trust=excluded.trust,tension=excluded.tension,
                          messages=excluded.messages,last_topic=excluded.last_topic,
                          last_interaction=excluded.last_interaction,last_conflict=excluded.last_conflict,
                          last_repair=excluded.last_repair,note=excluded.note,role=excluded.role,
                          revision=relationship_state.revision+1,
                          updated=excluded.updated,tension_at=excluded.tension_at''',
                       (*scope, familiarity, trust, tension, messages, body[:120], now,
                         last_conflict, last_repair, note, now, now, role))
            db.execute('''INSERT OR IGNORE INTO relationship_events(
                          bot_id,persona_id,group_id,contact_id,kind,summary,familiarity,trust,tension,
                          message_id,at) VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                       (*scope, 'message', summary, familiarity, trust, tension,
                        str(message_id or ''), now))
            db.execute('''DELETE FROM relationship_events WHERE bot_id=? AND persona_id=? AND group_id=?
                          AND contact_id=? AND id NOT IN
                          (SELECT id FROM relationship_events WHERE bot_id=? AND persona_id=? AND group_id=?
                           AND contact_id=? ORDER BY id DESC LIMIT ?)''',
                       (*scope, *scope, EVENT_LIMIT))
        state = self.status(*scope, is_admin=is_admin)
        return dict(state, changed=True)

    def apply_repair(self, bot_id, persona_id, group_id, contact_id, *, tension_delta=-.06,
                     trust_delta=.005, message_id='', summary=''):
        """One explicit repair step; the event ledger remains the only cause."""
        scope = self._scope(bot_id, persona_id, group_id, contact_id)
        if not scope[3]:
            return dict(updated=False, reason='empty_contact')
        now = float(self.clock())
        key = ('repair:' + str(message_id or ''))[:200]
        with self.lock, self.store.connect() as db:
            row = self._row(db, scope)
            if row is not None and message_id:
                seen = db.execute('SELECT 1 FROM relationship_events WHERE bot_id=? AND persona_id=? '
                                  'AND group_id=? AND contact_id=? AND message_id=?',
                                  (*scope, key)).fetchone()
                if seen:
                    return dict(self.status(*scope), changed=False, reason='duplicate')
            familiarity = float(row['familiarity']) if row else .15
            trust = max(0.0, min(TRUST_CAP, (float(row['trust']) if row else .35) + float(trust_delta)))
            tension = max(0.0, min(TENSION_CAP, self._decayed_tension(row, now) + float(tension_delta)))
            messages = int(row['messages']) if row else 0
            last_interaction = float(row['last_interaction']) if row else 0.0
            last_conflict = float(row['last_conflict']) if row else 0.0
            last_topic = row['last_topic'] if row else ''
            body = _clean(summary, 120) or '关系缓和'
            db.execute('''INSERT INTO relationship_state(bot_id,persona_id,group_id,contact_id,
                          familiarity,trust,tension,messages,last_topic,last_interaction,
                          last_conflict,last_repair,note,revision,updated,tension_at)
                          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'',1,?,?)
                          ON CONFLICT(bot_id,persona_id,group_id,contact_id) DO UPDATE SET
                          familiarity=excluded.familiarity,trust=excluded.trust,tension=excluded.tension,
                          messages=excluded.messages,last_topic=excluded.last_topic,
                          last_interaction=excluded.last_interaction,last_conflict=excluded.last_conflict,
                          last_repair=excluded.last_repair,revision=relationship_state.revision+1,
                          updated=excluded.updated,tension_at=excluded.tension_at''',
                       (*scope, familiarity, trust, tension, messages, last_topic, last_interaction,
                         last_conflict, now, now, now))
            db.execute('''INSERT OR IGNORE INTO relationship_events(
                          bot_id,persona_id,group_id,contact_id,kind,summary,familiarity,trust,tension,
                          message_id,at) VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                       (*scope, 'repair', body, familiarity, trust, tension, key, now))
        return dict(self.status(*scope), changed=True, reason='repair')

    def listing(self, bot_id, persona_id, group_id, limit=20):
        scope = self._scope(bot_id, persona_id, group_id, '')
        with self.lock, self.store.connect() as db:
            rows = db.execute('SELECT * FROM relationship_state WHERE bot_id=? AND persona_id=? '
                              'AND group_id=? ORDER BY familiarity DESC,updated DESC LIMIT ?',
                              (scope[0], scope[1], scope[2], max(1, min(50, int(limit))))).fetchall()
        result = []
        for row in rows:
            state = self.status(scope[0], scope[1], scope[2], row['contact_id'])
            result.append(state)
        return result

    def summary(self, bot_id, persona_id, group_id, *, limit=6):
        scope = self._scope(bot_id, persona_id, group_id, '')
        now = float(self.clock())
        with self.lock, self.store.connect() as db:
            rows = db.execute('SELECT * FROM relationship_state WHERE bot_id=? AND persona_id=? '
                              'AND group_id=? ORDER BY familiarity DESC,updated DESC',
                              (scope[0], scope[1], scope[2])).fetchall()
        people = []
        familiar = trusted = tense = 0
        for row in rows:
            tension = self._decayed_tension(row, now)
            role = str(dict(row).get('role') or '')
            familiarity = float(row['familiarity'])
            trust = float(row['trust'])
            if role == KINSHIP_ROLE:
                familiarity = max(familiarity, KINSHIP_MIN_FAMILIARITY)
                trust = max(trust, KINSHIP_MIN_TRUST)
            familiar += familiarity >= .35
            trusted += trust >= .55
            tense += tension >= .25
            people.append(dict(contact_id=row['contact_id'], familiarity=round(familiarity, 4),
                               trust=round(trust, 4), tension=tension,
                               role=role, kinship=(role == KINSHIP_ROLE),
                               relationship_label=(KINSHIP_LABEL if role == KINSHIP_ROLE else ''),
                               last_interaction=row['last_interaction'] or 0,
                               note_text=self._note_text(familiarity, trust, tension, role=role)))
        people.sort(key=lambda x: (-x['familiarity'], -x['last_interaction']))
        return dict(total=len(rows), familiar=familiar, trusted=trusted, tense=tense,
                    top=people[:max(1, min(20, int(limit)))])
