"""Persona emotion state, participation dice and expression dice.

Emotion is a character state, not a model call: events push it, time pulls it
back to the persona baseline, and the console can override it explicitly.
A batch candidate is drawn once; retries and page refreshes reuse that draw.
"""
import hashlib
import json
import math
import re
import time

from .emotion_events import classify, record

BASELINE = dict(primary='平静', intensity=.2, energy=.6)
NEGATIVE = ('难过', '生气', '烦', '讨厌', '滚', '吵', '累', '崩溃', '失败', '失望', '难受')
POSITIVE = ('可爱', '厉害', '喜欢', '谢谢', '棒', '好耶', '开心', '辛苦', '爱')
# Substring matching treated "爱好" as affection and "积累" as exhaustion.
# These patterns keep the local signal while avoiding the two common false
# positives that pushed the shared mood toward a permanent high.
NEGATIVE_RE = re.compile('难过|生气|好烦|烦死|烦躁|讨厌|滚|吵架|好累|累了|累死|心累|崩溃|失败|失望|难受|不开心|不高兴')
POSITIVE_RE = re.compile('可爱|厉害|喜欢|谢谢|好棒|太棒|真棒|好耶|开心|辛苦|爱你|爱了|真好')
TARGET_INTENSITY = {'低落': .62, '开心': .55, '关注': .40}
TARGET_ENERGY = {'低落': .52, '开心': .65}
SERIOUS = ('报错', '错误', '崩溃', '失败', '救命', '求助', '急', '怎么办', '丢失', '丢了',
           '删除', '诈骗', '报警', '医院', '生病', '去世', '分手', '吵架', '事故')
VALENCE = {'开心': .9, '关注': .65, '低落': .15, '烦躁': .1, '平静': .5}
STYLE_WEIGHTS = {'normal': .45, 'warm': .2, 'joke': .15, 'serious': .1, 'sticker': .1}
PARAM_DEFAULTS = dict(
    enabled=True, base_willingness=.45, interest_weight=.2, affect_weight=.2,
    continuity_weight=.1, recency_weight=.05, min_probability=.05, max_probability=.9,
    decay_half_life_minutes=30, jitter=.015, recent_window_seconds=600)


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


class EmotionDice:
    def __init__(self, access, *, clock=time.time, rng=None):
        self.access, self.clock = access, clock
        self.rng = rng
        with access.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS emotion_state(
                    bot_id TEXT NOT NULL, persona_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
                    "primary" TEXT NOT NULL, intensity REAL NOT NULL, energy REAL NOT NULL,
                    source_event TEXT NOT NULL DEFAULT '', cause TEXT NOT NULL DEFAULT '',
                    updated REAL NOT NULL, version INTEGER NOT NULL DEFAULT 1,
                    override_primary TEXT NOT NULL DEFAULT '', override_intensity REAL NOT NULL DEFAULT 0,
                    override_energy REAL NOT NULL DEFAULT 0, override_until REAL NOT NULL DEFAULT 0,
                    operator TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY(bot_id,persona_id,conversation_id));
                CREATE TABLE IF NOT EXISTS emotion_draws(
                    candidate_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, probability REAL NOT NULL,
                    rng REAL NOT NULL, decision TEXT NOT NULL, components TEXT NOT NULL,
                    style TEXT NOT NULL DEFAULT '', style_components TEXT NOT NULL DEFAULT '{}',
                    scene TEXT NOT NULL DEFAULT '', direct INTEGER NOT NULL DEFAULT 0,
                    created REAL NOT NULL, version INTEGER NOT NULL DEFAULT 1);
                CREATE TABLE IF NOT EXISTS emotion_traits(
                    persona_id TEXT PRIMARY KEY, interest REAL NOT NULL, expressiveness REAL NOT NULL,
                    emotion_sensitivity REAL NOT NULL, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS emotion_params(
                    id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL, updated REAL NOT NULL);
            ''')
            columns = {row[1] for row in db.execute('PRAGMA table_info(emotion_state)')}
            if 'cause' not in columns:
                db.execute("ALTER TABLE emotion_state ADD COLUMN cause TEXT NOT NULL DEFAULT ''")
            from .emotion_events import initialize as initialize_events
            initialize_events(db)
            db.execute('INSERT OR IGNORE INTO emotion_params(id,value,updated) VALUES(1,?,?)',
                       (dump(PARAM_DEFAULTS), self.clock()))

    # ---- configuration -------------------------------------------------
    def params(self):
        with self.access.connect() as db:
            row = db.execute('SELECT value,updated FROM emotion_params WHERE id=1').fetchone()
        value = dict(PARAM_DEFAULTS, **json.loads(row['value']))
        return dict(value, updated=row['updated'], source='config')

    def set_params(self, body):
        current = self.params()
        value = dict(current)
        for key in PARAM_DEFAULTS:
            if key in body:
                value[key] = body[key]
        for key in ('base_willingness', 'interest_weight', 'affect_weight', 'continuity_weight',
                    'recency_weight', 'min_probability', 'max_probability'):
            number = value[key]
            if type(number) not in (int, float) or not 0 <= number <= 1:
                raise ValueError(f'{key} 必须是 0~1 的数值。')
        if value['min_probability'] > value['max_probability']:
            raise ValueError('最小概率不能大于最大概率。')
        if sum(value[key] for key in ('interest_weight', 'affect_weight', 'continuity_weight', 'recency_weight')) > 1:
            raise ValueError('参与权重之和不能超过 1，基础权重不能为负。')
        for key in ('decay_half_life_minutes', 'recent_window_seconds'):
            if type(value[key]) not in (int, float) or not math.isfinite(value[key]) or value[key] <= 0:
                raise ValueError(f'{key} 必须是有限正数。')
        if type(value['jitter']) not in (int, float) or not math.isfinite(value['jitter']) or not 0 <= value['jitter'] <= 1:
            raise ValueError('jitter 必须是 0~1 的有限数值。')
        if type(value['enabled']) is not bool:
            raise ValueError('enabled 必须是布尔值。')
        value.pop('updated', None); value.pop('source', None)
        with self.access.connect() as db:
            db.execute('UPDATE emotion_params SET value=?,updated=? WHERE id=1', (dump(value), self.clock()))
        return self.params()

    def traits(self, persona_id):
        with self.access.connect() as db:
            row = db.execute('SELECT * FROM emotion_traits WHERE persona_id=?', (persona_id or '',)).fetchone()
        if row:
            return dict(interest=row['interest'], expressiveness=row['expressiveness'],
                        emotion_sensitivity=row['emotion_sensitivity'], source='config')
        # Cards without structured traits keep neutral values; no per-message
        # model parsing of the persona text.
        return dict(interest=.5, expressiveness=.5, emotion_sensitivity=.5, source='default')

    def set_traits(self, persona_id, body):
        if not persona_id:
            raise ValueError('请提供人格 ID。')
        values = []
        for key in ('interest', 'expressiveness', 'emotion_sensitivity'):
            number = body.get(key, .5)
            if type(number) not in (int, float) or not 0 <= number <= 1:
                raise ValueError(f'{key} 必须是 0~1 的数值。')
            values.append(number)
        with self.access.connect() as db:
            db.execute('INSERT INTO emotion_traits(persona_id,interest,expressiveness,emotion_sensitivity,updated) '
                       'VALUES(?,?,?,?,?) ON CONFLICT(persona_id) DO UPDATE SET interest=excluded.interest,'
                       'expressiveness=excluded.expressiveness,emotion_sensitivity=excluded.emotion_sensitivity,'
                       'updated=excluded.updated', (persona_id, *values, self.clock()))
        return self.traits(persona_id)

    # ---- emotion state -------------------------------------------------
    def status(self, bot_id, persona_id, conversation_id):
        now = self.clock()
        with self.access.connect() as db:
            row = db.execute('SELECT * FROM emotion_state WHERE bot_id=? AND persona_id=? AND conversation_id=?',
                             (bot_id or '', persona_id or '', conversation_id or '')).fetchone()
        if not row:
            return dict(bot_id=bot_id, persona_id=persona_id, conversation_id=conversation_id,
                        primary=BASELINE['primary'], intensity=BASELINE['intensity'],
                        energy=BASELINE['energy'], source='baseline', source_event='',
                        updated=0, version=0, override=None, override_active=False,
                        baseline=dict(BASELINE))
        value = self._decayed(dict(row), now)
        override_active = bool(row['override_primary'] and (row['override_until'] == 0 or row['override_until'] > now))
        if override_active:
            value.update(primary=row['override_primary'], intensity=row['override_intensity'],
                         energy=row['override_energy'], source='override')
        return dict(bot_id=bot_id, persona_id=persona_id, conversation_id=conversation_id,
                    primary=value['primary'], intensity=round(value['intensity'], 3),
                    energy=round(value['energy'], 3), source=value['source'],
                    source_event=row['source_event'], cause=row['cause'] or '',
                    updated=row['updated'], version=row['version'],
                    override=None if not override_active else dict(
                        primary=row['override_primary'], intensity=row['override_intensity'],
                        energy=row['override_energy'], until=row['override_until'], operator=row['operator']),
                    override_active=override_active, baseline=dict(BASELINE))

    def _decayed(self, row, now):
        params = self.params()
        minutes = max(0.0, (now - row['updated']) / 60)
        factor = .5 ** (minutes / max(1e-6, params['decay_half_life_minutes']))
        intensity = BASELINE['intensity'] + (row['intensity'] - BASELINE['intensity']) * factor
        energy = BASELINE['energy'] + (row['energy'] - BASELINE['energy']) * factor
        primary = (row['primary'] if (intensity >= .3 or (row['primary'] == '关注' and intensity >= .22)) else BASELINE['primary'])
        return dict(primary=primary, intensity=min(1.0, max(0.0, intensity)),
                    energy=min(1.0, max(0.0, energy)),
                    source='event' if row['source_event'] else 'baseline')

    def observe(self, row, payload):
        """Event push from a real received message; never calls a model."""
        if payload.get('is_self') or payload.get('synthetic'):
            return None
        conversation = row['conversation_id']
        parts = str(conversation).split(':')
        bot = parts[0]
        persona = row['persona_preset'] or 'custom'
        group_id = str(payload.get('group_id') or '')
        contact_id = str(payload.get('contact_id') or '')
        if len(parts) >= 3 and parts[1] == 'group':
            group_id = group_id or parts[2]
        elif len(parts) >= 3 and parts[1] == 'direct':
            contact_id = contact_id or parts[2]
        text = str(payload.get('content', ''))[:4000]
        now = self.clock()
        event = classify(text, direct=bool(payload.get('direct')),
                         reply_to_bot=bool(payload.get('reply_to_bot')))
        if event is None:
            with self.access.connect() as db:
                current = db.execute('SELECT * FROM emotion_state WHERE bot_id=? AND persona_id=? AND conversation_id=?',
                                     (bot, persona, conversation)).fetchone()
            if current:
                return self.status(bot, persona, conversation)
            # A brand new conversation still gets one baseline row so readers can
            # tell "observed, neutral" apart from "never observed".
            with self.access.connect() as db:
                db.execute('INSERT OR IGNORE INTO emotion_state(bot_id,persona_id,conversation_id,'
                           '"primary",intensity,energy,source_event,cause,updated,version) '
                           'VALUES(?,?,?,?,?,?,?,?,?,1)',
                           (bot, persona, conversation, BASELINE['primary'], BASELINE['intensity'],
                            BASELINE['energy'], '', '', now))
            return self.status(bot, persona, conversation)
        if event['kind']=='third_party' or event.get('target')=='unknown':
            return self.status(bot, persona, conversation)
        with self.access.connect() as db:
            saved = record(db, bot_id=bot, persona_id=persona, conversation_id=conversation,
                           group_id=group_id, contact_id=contact_id, event=event,
                           message_id=payload.get('onebot_message_id', ''), now=now)
        if not saved['new']:
            return self.status(bot, persona, conversation)
        return self.apply_event(
            bot_id=bot, persona_id=persona, conversation_id=conversation,
            primary=event['primary'], delta=event['delta'],
            source_event=str(payload.get('onebot_message_id', '') or saved.get('message_id', '')),
            cause=event['cause_text'])

    def apply_event(self, *, bot_id, persona_id, conversation_id, primary, delta,
                    source_event='', cause=''):
        """Apply one deterministic event to the materialized mood state."""
        now = self.clock()
        with self.access.connect() as db:
            current = db.execute('SELECT * FROM emotion_state WHERE bot_id=? AND persona_id=? AND conversation_id=?',
                                 (bot_id or '', persona_id or '', conversation_id or '')).fetchone()
        base = self._decayed(dict(current), now) if current else dict(
            primary=BASELINE['primary'], intensity=BASELINE['intensity'], energy=BASELINE['energy'])
        intensity = min(1.0, max(0.0, float(base['intensity']) + float(delta)))
        chosen = str(primary) if float(delta) > 0 and str(primary) in ('低落', '开心', '关注') else str(base['primary'])
        if intensity < .3 and chosen != '关注':
            chosen = BASELINE['primary']
        energy = float(base['energy'])
        if chosen == '低落':
            energy = .5 * energy + .5 * TARGET_ENERGY['低落']
        elif chosen == '开心':
            energy = .5 * energy + .5 * TARGET_ENERGY['开心']
        energy = min(1.0, max(0.0, energy))
        with self.access.connect() as db:
            db.execute('INSERT INTO emotion_state(bot_id,persona_id,conversation_id,"primary",intensity,energy,'
                       'source_event,cause,updated,version) VALUES(?,?,?,?,?,?,?,?,?,1) '
                       'ON CONFLICT(bot_id,persona_id,conversation_id) DO UPDATE SET '
                       '"primary"=excluded."primary",intensity=excluded.intensity,energy=excluded.energy,'
                       'source_event=excluded.source_event,cause=excluded.cause,updated=excluded.updated,'
                       'version=emotion_state.version+1',
                       (bot_id or '', persona_id or '', conversation_id or '', chosen, intensity, energy,
                        str(source_event or ''), str(cause or '')[:200], now))
        return self.status(bot_id, persona_id, conversation_id)

    def override(self, *, bot_id, persona_id, conversation_id, primary=None, intensity=None, energy=None,
                 until=0, operator='', reason=''):
        if intensity is not None and (type(intensity) not in (int, float) or not 0 <= intensity <= 1):
            raise ValueError('情绪强度必须是 0~1 的数值。')
        if energy is not None and (type(energy) not in (int, float) or not 0 <= energy <= 1):
            raise ValueError('精力必须是 0~1 的数值。')
        now = self.clock()
        base = self.status(bot_id, persona_id, conversation_id)
        primary = primary or base['primary']
        intensity = base['intensity'] if intensity is None else intensity
        energy = base['energy'] if energy is None else energy
        until = float(until or 0)
        if not math.isfinite(until) or (until and until < now):
            raise ValueError('覆盖到期时间必须晚于当前时间。')
        with self.access.connect() as db:
            db.execute('INSERT INTO emotion_state(bot_id,persona_id,conversation_id,"primary",intensity,energy,'
                       'source_event,updated,version,override_primary,override_intensity,override_energy,'
                       'override_until,operator) VALUES(?,?,?,?,?,?,?,?,1,?,?,?,?,?) '
                       'ON CONFLICT(bot_id,persona_id,conversation_id) DO UPDATE SET '
                       'override_primary=excluded.override_primary,override_intensity=excluded.override_intensity,'
                       'override_energy=excluded.override_energy,override_until=excluded.override_until,'
                       'operator=excluded.operator,updated=excluded.updated,version=emotion_state.version+1',
                       (bot_id or '', persona_id or '', conversation_id or '', base['primary'], base['intensity'],
                        base['energy'], str(reason)[:300] or 'override', now, primary, intensity, energy, until,
                        str(operator)[:80]))
        return self.status(bot_id, persona_id, conversation_id)

    def clear_override(self, *, bot_id, persona_id, conversation_id):
        with self.access.connect() as db:
            db.execute('UPDATE emotion_state SET override_primary=\'\',override_intensity=0,override_energy=0,'
                       'override_until=0,operator=\'\',updated=?,version=version+1 '
                       'WHERE bot_id=? AND persona_id=? AND conversation_id=?',
                       (self.clock(), bot_id or '', persona_id or '', conversation_id or ''))
        return self.status(bot_id, persona_id, conversation_id)

    # ---- participation dice -------------------------------------------
    @staticmethod
    def is_direct(items, account, self_message_ids=()):
        """Native @ to the bot or a reply to its own message is a direct call."""
        for item in items or []:
            if item.get('is_self'):
                continue
            for seg in item.get('segments', []):
                if seg.get('type') == 'at' and str(seg.get('qq')) == str(account):
                    return True
                if seg.get('type') == 'reply' and str(seg.get('onebot_message_id')) in {str(x) for x in self_message_ids}:
                    return True
        return False

    @staticmethod
    def scene(items):
        text = ''.join(str(item.get('content', '')) for item in items or [] if not item.get('is_self'))
        return 'serious' if any(word in text for word in SERIOUS) else 'casual'

    def decide(self, *, candidate_id, session_id, bot_id, persona_id, conversation_id,
               items, target=None, direct=False, last_reply_at=None, persist=True, bias=None):
        with self.access.connect() as db:
            if persist:
                db.execute('BEGIN IMMEDIATE')
            return self._decide(db, candidate_id=candidate_id, session_id=session_id,
                                bot_id=bot_id, persona_id=persona_id, conversation_id=conversation_id,
                                items=items, target=target, direct=direct,
                                last_reply_at=last_reply_at, persist=persist, bias=bias)

    def _decide(self, db, *, candidate_id, session_id, bot_id, persona_id, conversation_id,
                items, target=None, direct=False, last_reply_at=None, persist=True, bias=None):
        old = db.execute('SELECT * FROM emotion_draws WHERE candidate_id=?', (candidate_id,)).fetchone()
        if old:
            if old['session_id'] != session_id:
                raise ValueError('候选编号不属于此会话。')
            return self._public(old, cached=True)
        params = self.params()
        traits = self.traits(persona_id)
        emotion = self.status(bot_id, persona_id, conversation_id)
        now = self.clock()
        if direct or not params['enabled']:
            probability, decision, value = 1.0, ('direct' if direct else 'disabled'), 0.0
            components = dict(base=1.0, interest=traits['interest'], affect=.5, continuity=1.0,
                              recency=1.0, note='direct_bypass' if direct else 'gate_disabled')
        else:
            affect = .5 * emotion['energy'] + .5 * VALENCE.get(emotion['primary'], .5)
            continuity = 1.0 if target else .35
            recency = 1.0 if not last_reply_at else min(1.0, max(0.0, (now - last_reply_at) / params['recent_window_seconds']))
            parts = dict(base=params['base_willingness'], interest=traits['interest'],
                         affect=affect, continuity=continuity, recency=recency)
            weights = dict(base=1 - params['interest_weight'] - params['affect_weight'] - params['continuity_weight'] - params['recency_weight'],
                           interest=params['interest_weight'], affect=params['affect_weight'],
                           continuity=params['continuity_weight'], recency=params['recency_weight'])
            raw = sum(parts[key] * weights[key] for key in parts)
            personality = {}
            contact_component = None
            if isinstance(bias, dict):
                dominant = bias.get('participation') or {}
                join = float(dominant.get('join', 1.0))
                topic = float(dominant.get('topic', 1.0))
                silence = float(dominant.get('silence', 1.0))
                factor = min(2.0, max(0.4, (0.6 * join + 0.4 * topic) / max(0.05, silence)))
                raw = raw * factor
                personality = dict(factor=round(factor, 4), join=join, topic=topic,
                                   silence=silence, tool_willingness=bias.get('tool_willingness'))
                contact = bias.get('contact')
                if isinstance(contact, dict) and contact.get('applied'):
                    try:
                        contact_factor = float(contact.get('factor', 1.0))
                    except (TypeError, ValueError):
                        contact_factor = 1.0
                    if math.isfinite(contact_factor):
                        contact_factor = min(1.5, max(.5, contact_factor))
                        raw = raw * contact_factor
                        contact_component = dict(
                            contact_id=contact.get('contact_id', ''),
                            primary=contact.get('primary', ''),
                            intensity=contact.get('intensity'),
                            factor=round(contact_factor, 4))
            probability = min(params['max_probability'], max(params['min_probability'], raw))
            value = self._random(candidate_id)
            decision = 'reply' if value < probability else 'silent'
            components = dict(parts, weights=weights, normalized=round(probability, 4))
            if personality:
                components['personality'] = personality
            if contact_component is not None:
                components['contact'] = contact_component
        scene = self.scene(items)
        style, style_components = self._style(candidate_id, scene, traits, emotion, bias)
        if persist:
            db.execute('INSERT INTO emotion_draws(candidate_id,session_id,probability,rng,decision,'
                       'components,style,style_components,scene,direct,created) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                       (candidate_id, session_id, probability, value, decision, dump(components),
                        style, dump(style_components), scene, 1 if direct else 0, now))
            row = db.execute('SELECT * FROM emotion_draws WHERE candidate_id=?', (candidate_id,)).fetchone()
        else:
            row = dict(candidate_id=candidate_id, session_id=session_id, probability=probability, rng=value,
                       decision=decision, components=dump(components), style=style,
                       style_components=dump(style_components), scene=scene, direct=1 if direct else 0,
                       created=now, version=0)
        return self._public(row, cached=False)

    def _random(self, candidate_id):
        if callable(self.rng):
            return float(self.rng())
        # A process-wide random source; candidates keep the first draw anyway.
        import random
        return random.random()

    def _style(self, candidate_id, scene, traits, emotion, bias=None):
        if scene == 'serious':
            weights = {'normal': .6, 'serious': .4}
        elif emotion['primary'] in ('低落', '烦躁'):
            weights = {'normal': .6, 'serious': .25, 'warm': .15}
        else:
            weights = dict(STYLE_WEIGHTS)
            weights['warm'] = min(1.0, weights['warm'] + traits['expressiveness'] * .2)
        if isinstance(bias, dict) and isinstance(bias.get('reply_style'), dict):
            # Blend the four-dimension tendency with the existing scene/trait
            # weights instead of replacing the established emotion system.
            for name, value in bias['reply_style'].items():
                if name in STYLE_WEIGHTS and isinstance(value, (int, float)):
                    weights[name] = (weights.get(name, 0.0) + max(0.0, float(value))) / 2
        total = sum(weights.values())
        weights = {name: weight / total for name, weight in weights.items()}
        roll = self._random(candidate_id + ':style')
        cumulative, chosen = 0.0, 'normal'
        for name, weight in weights.items():
            cumulative += weight
            chosen = name
            if roll <= cumulative:
                break
        return chosen, dict(weights=weights, roll=round(roll, 4), scene=scene)

    def _public(self, row, *, cached):
        data = dict(row)
        data['components'] = json.loads(data['components'])
        data['style_components'] = json.loads(data.get('style_components') or '{}')
        data['direct'] = bool(data.get('direct'))
        data['allowed'] = data['decision'] in ('reply', 'direct', 'disabled')
        data['cached'] = cached
        return data

    def draw(self, candidate_id):
        with self.access.connect() as db:
            row = db.execute('SELECT * FROM emotion_draws WHERE candidate_id=?', (candidate_id,)).fetchone()
        if not row:
            raise ValueError('该候选尚无投骰记录。')
        return self._public(row, cached=True)
