"""Slow personality drift and fast per-group expression adaptation.

The four editable dimensions and the Markdown persona card remain the locked
core. This module only stores a bounded offset beside that core and a small
per-group style state. It never writes ``personality_dimensions``.
"""
import hashlib
import re
import time

from .personality import DEFAULT_VALUE, DIMENSIONS, mapping

DIM_LABELS = dict(warmth='热情', exploration='探索', empathy='共情', orderliness='条理')
MAX_DRIFT = 10.0
DAILY_CAP = .5
DECAY_DAYS = 30.0
EXPRESSION_NEUTRAL = dict(avg_chars=24.0, question_rate=.1, sticker_rate=.05,
                          positive_rate=.1, serious_rate=.1, sample_count=0)
POSITIVE_RE = re.compile('可爱|厉害|喜欢|谢谢|好棒|太棒|真棒|好耶|开心|辛苦|爱你|爱了|真好')
SERIOUS_RE = re.compile('报错|错误|崩溃|失败|救命|求助|急|怎么办|丢失|丢了|删除|诈骗|报警|医院|生病|去世|分手|吵架|事故')

EVIDENCE = {
    'direct_praise': dict(warmth=.30, empathy=.20),
    'apology': dict(empathy=.40, warmth=.20),
    'explanation': dict(empathy=.20),
    'positive_gesture': dict(warmth=.15, empathy=.10),
    'direct_distress': dict(empathy=.30),
    'direct_insult': dict(warmth=-.20, empathy=-.10),
    'repair_success': dict(empathy=.40, warmth=.20),
    'group_positive': dict(warmth=.05),
    'task_success': dict(orderliness=.30),
    'task_failure': dict(orderliness=-.30),
    'curiosity': dict(exploration=.20),
}


def initialize(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS personality_evolution(
      bot_id TEXT NOT NULL,
      persona_id TEXT NOT NULL,
      dimension TEXT NOT NULL,
      offset REAL NOT NULL DEFAULT 0,
      daily_date TEXT NOT NULL DEFAULT '',
      daily_delta REAL NOT NULL DEFAULT 0,
      applied_count INTEGER NOT NULL DEFAULT 0,
      last_applied REAL NOT NULL DEFAULT 0,
      updated REAL NOT NULL,
      PRIMARY KEY(bot_id,persona_id,dimension));
    CREATE TABLE IF NOT EXISTS personality_evidence(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      bot_id TEXT NOT NULL,
      persona_id TEXT NOT NULL,
      dimension TEXT NOT NULL,
      delta REAL NOT NULL,
      rule_id TEXT NOT NULL,
      source_event TEXT NOT NULL,
      message_id TEXT NOT NULL DEFAULT '',
      created REAL NOT NULL,
      applied INTEGER NOT NULL DEFAULT 0,
      UNIQUE(bot_id,persona_id,dimension,source_event));
    CREATE INDEX IF NOT EXISTS personality_evidence_scope
      ON personality_evidence(bot_id,persona_id,dimension,applied,id);
    CREATE TABLE IF NOT EXISTS expression_state(
      bot_id TEXT NOT NULL,
      persona_id TEXT NOT NULL,
      group_id TEXT NOT NULL,
      sample_count INTEGER NOT NULL DEFAULT 0,
      avg_chars REAL NOT NULL DEFAULT 24,
      question_rate REAL NOT NULL DEFAULT .1,
      sticker_rate REAL NOT NULL DEFAULT .05,
      positive_rate REAL NOT NULL DEFAULT .1,
      serious_rate REAL NOT NULL DEFAULT .1,
      updated REAL NOT NULL,
      PRIMARY KEY(bot_id,persona_id,group_id));
    CREATE TABLE IF NOT EXISTS evolution_state(
      bot_id TEXT NOT NULL,
      persona_id TEXT NOT NULL,
      enabled INTEGER NOT NULL DEFAULT 1,
      updated REAL NOT NULL,
      PRIMARY KEY(bot_id,persona_id));
    ''')


def _clamp(value, low, high):
    return max(low, min(high, value))


def _today(now):
    return time.strftime('%Y-%m-%d', time.localtime(now))


class PersonalityEvolution:
    def __init__(self, store, admin, *, clock=time.time, persistent=False, identity=None):
        self.store, self.admin, self.clock = store, admin, clock
        self.persistent,self.identity=persistent,identity
        with store.connect() as db:
            initialize(db)

    def _identity(self, bot_id, persona_id):
        return self.identity(bot_id,persona_id) if self.identity else persona_id or 'custom'

    # ---- core and drift ------------------------------------------------
    def _core(self, persona_id):
        try:
            value = self.admin.snapshot_for(persona_id or None)
            dims = value.get('dimensions') or {}
            if all(name in dims for name in DIMENSIONS):
                return dict(dimensions={name: int(dims[name]) for name in DIMENSIONS},
                            version=int(value.get('version') or 0),
                            source=str(value.get('source') or 'core'))
        except (AttributeError, KeyError, TypeError, ValueError):
            pass
        return dict(dimensions={name: DEFAULT_VALUE for name in DIMENSIONS},
                    version=0, source='unavailable')

    def _enabled(self, bot_id, persona_id):
        with self.store.connect() as db:
            row = db.execute('SELECT enabled FROM evolution_state WHERE bot_id=? AND persona_id=?',
                             (bot_id or '', persona_id or 'custom')).fetchone()
        return True if row is None else bool(row['enabled'])

    def _offsets(self, bot_id, persona_id, now):
        with self.store.connect() as db:
            rows = {row['dimension']: dict(row) for row in db.execute(
                'SELECT * FROM personality_evolution WHERE bot_id=? AND persona_id=?',
                (bot_id or '', persona_id or 'custom')).fetchall()}
        result = {}
        for name in DIMENSIONS:
            row = rows.get(name)
            if not row:
                result[name] = 0.0
                continue
            age_days = max(0.0, (now - float(row['last_applied'] or 0)) / 86400) if row['last_applied'] else 0.0
            value = float(row['offset'] or 0) * (.5 ** (age_days / DECAY_DAYS) if age_days and not self.persistent else 1.0)
            result[name] = round(value, 3)
        return result

    def profile(self, bot_id, persona_id, group_id=''):
        now = float(self.clock())
        core = self._core(persona_id)
        persona_id=self._identity(bot_id,persona_id)
        enabled = self._enabled(bot_id, persona_id)
        drift = self._offsets(bot_id, persona_id, now) if enabled else {name: 0.0 for name in DIMENSIONS}
        effective = {name: int(round(_clamp(core['dimensions'][name] + drift.get(name, 0), 0, 100)))
                     for name in DIMENSIONS}
        value = mapping(effective)
        expression = self.expression(bot_id, persona_id, group_id)
        value = dict(value, reply_style=self._overlay(value['reply_style'], expression))
        directive = ''.join(value['prompt'])
        return dict(bot_id=bot_id or '', persona_id=persona_id or 'custom', group_id=group_id or '',
                    core=core, effective=effective, drift=drift, enabled=enabled,
                    mapping=value, expression=expression, directive=directive,persistent=self.persistent,
                    note=('用户四维保留为起点；学习偏移长期保留，实际维度范围0至100。' if self.persistent else
                          '核心四维只由用户确认保存；这里只返回可逆的外围偏移。'))

    # ---- evidence and slow commit --------------------------------------
    @staticmethod
    def _source(event, message_id):
        kind = str(event.get('kind') or 'event')
        if message_id:
            return (str(message_id) + ':' + kind)[:200]
        text = str(event.get('cause_text') or event.get('text') or '')
        return (kind + ':' + hashlib.sha256(text.encode()).hexdigest()[:16])[:200]

    def observe_event(self, bot_id, persona_id, event, group_id='', contact_id='', message_id=''):
        kind = str((event or {}).get('kind') or '')
        deltas = EVIDENCE.get(kind)
        if not deltas:
            return dict(changed=False, reason='no_evidence')
        persona_id = self._identity(bot_id,persona_id)
        if not self._enabled(bot_id, persona_id):
            return dict(changed=False, reason='disabled')
        now = float(self.clock())
        source = self._source(event, message_id)
        changed = []
        with self.store.connect() as db:
            for dimension, delta in deltas.items():
                cursor = db.execute('''INSERT OR IGNORE INTO personality_evidence(
                    bot_id,persona_id,dimension,delta,rule_id,source_event,message_id,created,applied)
                    VALUES(?,?,?,?,?,?,?,?,0)''',
                    (bot_id or '', persona_id, dimension, float(delta), kind,
                     source, str(message_id or ''), now))
                if cursor.rowcount:
                    changed.append(dimension)
                    self._commit(db, bot_id, persona_id, dimension, now)
        return dict(changed=bool(changed), dimensions=changed, enabled=True)

    def _commit(self, db, bot_id, persona_id, dimension, now):
        rows = db.execute('''SELECT id,delta FROM personality_evidence
                             WHERE bot_id=? AND persona_id=? AND dimension=? AND applied=0
                             ORDER BY id''', (bot_id or '', persona_id, dimension)).fetchall()
        if len(rows) < 3:
            return False
        total = sum(float(row['delta']) for row in rows)
        if abs(total) < 1.0:
            return False
        row = db.execute('''SELECT * FROM personality_evolution
                            WHERE bot_id=? AND persona_id=? AND dimension=?''',
                         (bot_id or '', persona_id, dimension)).fetchone()
        offset = float(row['offset']) if row else 0.0
        if row and row['last_applied'] and not self.persistent:
            age_days = max(0.0, (now - float(row['last_applied'])) / 86400)
            offset *= .5 ** (age_days / DECAY_DAYS)
        today = _today(now)
        daily_date = row['daily_date'] if row else ''
        daily_delta = float(row['daily_delta']) if row and daily_date == today else 0.0
        remaining = DAILY_CAP - abs(daily_delta)
        if remaining <= .01:
            return False
        change = max(-remaining, min(remaining, total))
        bound=100.0 if self.persistent else MAX_DRIFT
        new_offset = _clamp(offset + change, -bound, bound)
        if abs(new_offset - offset) < .01:
            return False
        db.execute('''INSERT INTO personality_evolution(bot_id,persona_id,dimension,offset,
                      daily_date,daily_delta,applied_count,last_applied,updated)
                      VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(bot_id,persona_id,dimension) DO UPDATE SET
                      offset=excluded.offset,daily_date=excluded.daily_date,daily_delta=excluded.daily_delta,
                      applied_count=personality_evolution.applied_count+excluded.applied_count,
                      last_applied=excluded.last_applied,updated=excluded.updated''',
                   (bot_id or '', persona_id, dimension, new_offset, today,
                    daily_delta + change, len(rows), now, now))
        for evidence in rows:
            db.execute('UPDATE personality_evidence SET applied=1 WHERE id=?', (evidence['id'],))
        return True

    def _evidence(self, bot_id, persona_id, limit=8):
        persona_id=self._identity(bot_id,persona_id)
        with self.store.connect() as db:
            rows = db.execute('''SELECT * FROM personality_evidence
                                 WHERE bot_id=? AND persona_id=? ORDER BY id DESC LIMIT ?''',
                              (bot_id or '', persona_id or 'custom', max(1, min(20, int(limit))))).fetchall()
        return [dict(row, dimension_label=DIM_LABELS.get(row['dimension'], row['dimension']))
                for row in rows]

    # ---- fast expression adaptation -----------------------------------
    @staticmethod
    def _features(text, is_sticker=False):
        body = str(text or '')
        sticker = 1.0 if is_sticker or '[表情]' in body else 0.0
        return dict(avg_chars=float(len(body)) if not sticker else 0.0,
                    question_rate=1.0 if ('?' in body or '？' in body) else 0.0,
                    sticker_rate=sticker,
                    positive_rate=1.0 if POSITIVE_RE.search(body) else 0.0,
                    serious_rate=1.0 if SERIOUS_RE.search(body) else 0.0)

    def observe_message(self, bot_id, persona_id, group_id, text, *, message_id='', is_sticker=False):
        if not group_id or str(group_id).startswith('private:'):
            return dict(updated=False, reason='not_group')
        persona_id = self._identity(bot_id,persona_id)
        if not self._enabled(bot_id,persona_id):
            return dict(updated=False,reason='disabled')
        now = float(self.clock())
        features = self._features(text, is_sticker)
        with self.store.connect() as db:
            row = db.execute('''SELECT * FROM expression_state
                                WHERE bot_id=? AND persona_id=? AND group_id=?''',
                             (bot_id or '', persona_id, group_id)).fetchone()
            values = dict(EXPRESSION_NEUTRAL)
            if row:
                age = max(0.0, now - float(row['updated']))
                factor = .5 ** (age / 21600) if age > 21600 else 1.0
                for name in ('avg_chars', 'question_rate', 'sticker_rate', 'positive_rate', 'serious_rate'):
                    values[name] = EXPRESSION_NEUTRAL[name] + (float(row[name]) - EXPRESSION_NEUTRAL[name]) * factor
                values['sample_count'] = int(row['sample_count']) if factor >= 1 else 0
            alpha = .15 if values['sample_count'] else 1.0
            for name, value in features.items():
                values[name] = values[name] * (1 - alpha) + value * alpha
            values['sample_count'] = min(20, int(values['sample_count']) + 1)
            db.execute('''INSERT INTO expression_state(bot_id,persona_id,group_id,sample_count,
                          avg_chars,question_rate,sticker_rate,positive_rate,serious_rate,updated)
                          VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(bot_id,persona_id,group_id) DO UPDATE SET
                          sample_count=excluded.sample_count,avg_chars=excluded.avg_chars,
                          question_rate=excluded.question_rate,sticker_rate=excluded.sticker_rate,
                          positive_rate=excluded.positive_rate,serious_rate=excluded.serious_rate,
                          updated=excluded.updated''',
                       (bot_id or '', persona_id, group_id, values['sample_count'],
                        values['avg_chars'], values['question_rate'], values['sticker_rate'],
                        values['positive_rate'], values['serious_rate'], now))
        return dict(updated=True, sample_count=values['sample_count'])

    def expression(self, bot_id, persona_id, group_id=''):
        persona_id=self._identity(bot_id,persona_id)
        if not self._enabled(bot_id,persona_id):
            return dict(EXPRESSION_NEUTRAL,hint='',active=False)
        now = float(self.clock())
        with self.store.connect() as db:
            row = db.execute('''SELECT * FROM expression_state
                                WHERE bot_id=? AND persona_id=? AND group_id=?''',
                             (bot_id or '', persona_id or 'custom', group_id or '')).fetchone()
        values = dict(EXPRESSION_NEUTRAL)
        if row:
            age = max(0.0, now - float(row['updated']))
            factor = .5 ** (age / 21600) if age > 21600 else 1.0
            for name in ('avg_chars', 'question_rate', 'sticker_rate', 'positive_rate', 'serious_rate'):
                values[name] = round(EXPRESSION_NEUTRAL[name] + (float(row[name]) - EXPRESSION_NEUTRAL[name]) * factor, 3)
            values['sample_count'] = int(row['sample_count']) if factor >= 1 else 0
        hint = self._hint(values)
        return dict(values, hint=hint, active=bool(values['sample_count']))

    @staticmethod
    def _hint(values):
        parts = []
        if values['avg_chars'] < 16:
            parts.append('这个群最近多用短句，你可以更短，别长篇')
        elif values['avg_chars'] > 45:
            parts.append('这个群最近说得比较长，可以多解释一句，但别写成报告')
        if values['sticker_rate'] > .15:
            parts.append('群里常用表情，合适时可以用一张，但别刷')
        if values['serious_rate'] > .2:
            parts.append('群里最近偏严肃，少开玩笑')
        if values['positive_rate'] > .3:
            parts.append('群里气氛偏轻松，可以暖一点')
        return '；'.join(parts) + ('。' if parts else '')

    @staticmethod
    def _overlay(weights, expression):
        value = {name: max(0.0, float(weight)) for name, weight in (weights or {}).items()}
        if not value:
            return {}
        if expression['avg_chars'] < 16:
            value['normal'] = value.get('normal', 0) + .05
            value['warm'] = value.get('warm', 0) + .03
            value['serious'] = value.get('serious', 0) - .03
        elif expression['avg_chars'] > 45:
            value['serious'] = value.get('serious', 0) + .04
            value['normal'] = value.get('normal', 0) + .02
            value['joke'] = value.get('joke', 0) - .02
        if expression['sticker_rate'] > .15:
            value['sticker'] = value.get('sticker', 0) + .08
            value['normal'] = value.get('normal', 0) - .04
        if expression['serious_rate'] > .2:
            value['serious'] = value.get('serious', 0) + .10
            value['joke'] = value.get('joke', 0) - .06
            value['sticker'] = value.get('sticker', 0) - .03
        if expression['positive_rate'] > .3:
            value['warm'] = value.get('warm', 0) + .06
            value['joke'] = value.get('joke', 0) + .03
        value = {name: weight for name, weight in value.items() if weight > 0}
        total = sum(value.values())
        return {name: round(weight / total, 4) for name, weight in value.items()} if total else dict(weights)

    # ---- admin ---------------------------------------------------------
    def summary(self, bot_id, persona_id, group_id=''):
        return dict(profile=self.profile(bot_id, persona_id, group_id),
                    evidence=self._evidence(bot_id, persona_id),
                    labels=DIM_LABELS,
                    note=('用户四维作为起点保留；每天最多变化 ±0.5，已形成的偏移长期保留，不再限制为 ±10 或按时间回落。'
                          if self.persistent else '核心四维只在用户保存时改变；偏移每天最多 ±0.5，总范围 ±10，30 天无证据向 0 回落。'))

    def set_enabled(self, bot_id, persona_id, enabled):
        persona_id=self._identity(bot_id,persona_id)
        if type(enabled) is not bool:
            raise ValueError('演化开关必须是布尔值。')
        with self.store.connect() as db:
            db.execute('''INSERT INTO evolution_state(bot_id,persona_id,enabled,updated)
                          VALUES(?,?,?,?) ON CONFLICT(bot_id,persona_id) DO UPDATE SET
                          enabled=excluded.enabled,updated=excluded.updated''',
                       (bot_id or '', persona_id or 'custom', 1 if enabled else 0, self.clock()))
        return dict(enabled=enabled)

    def reset(self, bot_id, persona_id):
        persona_id=self._identity(bot_id,persona_id)
        with self.store.connect() as db:
            db.execute('DELETE FROM personality_evolution WHERE bot_id=? AND persona_id=?',
                       (bot_id or '', persona_id or 'custom'))
            db.execute('DELETE FROM personality_evidence WHERE bot_id=? AND persona_id=?',
                       (bot_id or '', persona_id or 'custom'))
        return dict(reset=True, note='已回到核心四维；expression 习惯仍保留。')
