"""Per-contact emotion beside the persona-wide state.

One person's mood is its own row: a contact is never moved by another contact's
message, and reading never writes.  Only explicit operator actions or a
received message in an unlocked, updates-enabled row change it.  Natural
recovery uses the same half-life parameter as the existing emotion system and
is computed from ``updated``, so a refresh or restart never subtracts twice.
No memory, authorization or persona binding is stored here.
"""
import json
import sqlite3
import time

from .emotion import BASELINE, PARAM_DEFAULTS
from .emotion_events import classify

FACTOR_LIMIT = 50
FACTOR_LIST = 20
SIGNALS = dict(
    negative=('难过', '生气', '烦', '讨厌', '滚', '吵', '累', '崩溃', '失败', '失望', '难受'),
    positive=('可爱', '厉害', '喜欢', '谢谢', '棒', '好耶', '开心', '辛苦', '爱'),
    question=('?', '？'))
SIGNAL_DELTA = {'低落': .18, '开心': .14, '关注': .14}


def signal(text, *, direct=False, event=None):
    """Deterministic, model-free contact signal; empty means no change."""
    value = event if event is not None else classify(text, direct=direct)
    if (value or {}).get('target')=='unknown':return ''
    mapped={'direct_insult': '低落', 'direct_praise': '开心',
            'direct_distress': '关注', 'direct_feedback': '关注',
            'apology': '平静', 'explanation': '平静', 'question': '关注'}.get((value or {}).get('kind'), '')
    if mapped:
        return mapped
    # The classifier already assigns a bounded primary for group atmosphere
    # and speaker distress; use it instead of dropping those signals.
    if (value or {}).get('target') in ('speaker','group'):
        return str((value or {}).get('primary') or '')
    return ''


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


class InterpersonalError(ValueError):
    def __init__(self, message, *, status=400, code='invalid_request', **extra):
        super().__init__(message)
        self.status, self.code, self.extra = status, code, extra


class InterpersonalState:
    def __init__(self, access, *, clock=time.time):
        self.access, self.clock = access, clock
        with access.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS interpersonal_state(
                    bot_id TEXT NOT NULL, persona_id TEXT NOT NULL, contact_id TEXT NOT NULL,
                    "primary" TEXT NOT NULL, intensity REAL NOT NULL,
                    locked INTEGER NOT NULL DEFAULT 0, updates_enabled INTEGER NOT NULL DEFAULT 1,
                    override_primary TEXT NOT NULL DEFAULT '', override_intensity REAL NOT NULL DEFAULT 0,
                    override_until REAL NOT NULL DEFAULT 0, operator TEXT NOT NULL DEFAULT '',
                    updated REAL NOT NULL, version INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY(bot_id,persona_id,contact_id));
                CREATE TABLE IF NOT EXISTS interpersonal_factors(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id TEXT NOT NULL,
                    persona_id TEXT NOT NULL, contact_id TEXT NOT NULL, kind TEXT NOT NULL,
                    factor TEXT NOT NULL DEFAULT '', value TEXT NOT NULL DEFAULT '',
                    decision TEXT NOT NULL DEFAULT '', created REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS interpersonal_factor_scope
                    ON interpersonal_factors(bot_id,persona_id,contact_id,id);
            ''')

    # ---- helpers -------------------------------------------------------
    @staticmethod
    def _contact(contact_id):
        contact_id = str(contact_id or '').strip()
        if not contact_id:
            raise InterpersonalError('请提供联系人 ID。')
        return contact_id

    def _row(self, db, bot_id, persona_id, contact_id):
        return db.execute('SELECT * FROM interpersonal_state WHERE bot_id=? AND persona_id=? AND contact_id=?',
                          (bot_id or '', persona_id or '', contact_id)).fetchone()

    def _half_life(self):
        try:
            with self.access.connect() as db:
                row = db.execute('SELECT value FROM emotion_params WHERE id=1').fetchone()
            value = dict(PARAM_DEFAULTS, **json.loads(row['value'])) if row else dict(PARAM_DEFAULTS)
            return float(value['decay_half_life_minutes'])
        except (sqlite3.Error, KeyError, TypeError, ValueError, OSError):
            return float(PARAM_DEFAULTS['decay_half_life_minutes'])

    def _decayed(self, row, now):
        minutes = max(0.0, (now - row['updated']) / 60)
        factor = .5 ** (minutes / max(1e-6, self._half_life()))
        intensity = BASELINE['intensity'] + (row['intensity'] - BASELINE['intensity']) * factor
        intensity = min(1.0, max(0.0, intensity))
        primary = (row['primary'] if (intensity >= .3 or (row['primary'] == '关注' and intensity >= .22)) else BASELINE['primary'])
        return primary, intensity

    def _factors(self, db, bot_id, persona_id, contact_id, limit=FACTOR_LIST):
        rows = db.execute('''SELECT kind,factor,value,decision,created FROM interpersonal_factors
                             WHERE bot_id=? AND persona_id=? AND contact_id=?
                             ORDER BY id DESC LIMIT ?''',
                          (bot_id or '', persona_id or '', contact_id, limit)).fetchall()
        return [dict(row) for row in rows]

    # ---- read ----------------------------------------------------------
    def status(self, contact_id, *, bot_id='', persona_id=''):
        contact_id = self._contact(contact_id)
        now = self.clock()
        with self.access.connect() as db:
            row = self._row(db, bot_id, persona_id, contact_id)
            factors = self._factors(db, bot_id, persona_id, contact_id)
        if not row:
            return dict(contact_id=contact_id, bot_id=bot_id, persona_id=persona_id,
                        primary=BASELINE['primary'], intensity=BASELINE['intensity'],
                        raw_intensity=BASELINE['intensity'], locked=False, updates_enabled=True,
                        override=None, override_active=False, factors=factors,
                        updated=0, version=0, source='baseline',
                        note='该联系人有独立记录前取中性基线；其他联系人的情绪不会迁移到这里。')
        primary, intensity = self._decayed(row, now)
        override_active = bool(row['override_primary']
                               and (row['override_until'] == 0 or row['override_until'] > now))
        if override_active:
            primary, intensity = row['override_primary'], row['override_intensity']
        return dict(contact_id=contact_id, bot_id=bot_id, persona_id=persona_id,
                    primary=primary, intensity=round(intensity, 3),
                    raw_intensity=round(row['intensity'], 3),
                    locked=bool(row['locked']), updates_enabled=bool(row['updates_enabled']),
                    override=None if not override_active else dict(
                        primary=row['override_primary'], intensity=row['override_intensity'],
                        until=row['override_until'], operator=row['operator']),
                    override_active=override_active, factors=factors,
                    updated=row['updated'], version=row['version'],
                    source='override' if override_active else 'event' if row['updated'] else 'baseline',
                    note='逐人情绪只影响这一位对象；解除只回落基线，不删记忆、不加权限。')

    def factors(self, contact_id, *, bot_id='', persona_id='', limit=FACTOR_LIST):
        contact_id = self._contact(contact_id)
        with self.access.connect() as db:
            return self._factors(db, bot_id, persona_id, contact_id, limit=max(1, min(FACTOR_LIMIT, int(limit))))

    # ---- automatic update ----------------------------------------------
    def observe(self, contact_id, *, bot_id='', persona_id='', primary, intensity=None,
                kind='message', factor='', value='', decision=''):
        """Push one received event; never writes while locked or updates are off."""
        contact_id = self._contact(contact_id)
        primary = str(primary or '').strip()
        if primary not in ('开心', '关注', '低落', '烦躁', '平静'):
            raise InterpersonalError('情绪值无效。')
        strength = BASELINE['intensity'] if intensity is None else float(intensity)
        if not 0 <= strength <= 1:
            raise InterpersonalError('情绪强度必须是 0~1 的数值。')
        now = self.clock()
        with self.access.connect() as db:
            row = self._row(db, bot_id, persona_id, contact_id)
            if row and (row['locked'] or not row['updates_enabled']):
                return dict(contact_id=contact_id, updated=False,
                            reason='locked' if row['locked'] else 'updates_disabled',
                            note='锁定或关闭自动更新时，只记录阅读不改变情绪。')
            db.execute('''INSERT INTO interpersonal_state(bot_id,persona_id,contact_id,"primary",
                          intensity,updated,version) VALUES(?,?,?,?,?,?,1)
                          ON CONFLICT(bot_id,persona_id,contact_id) DO UPDATE SET
                          "primary"=excluded."primary",intensity=excluded.intensity,
                          updated=excluded.updated,version=version+1''',
                       (bot_id or '', persona_id or '', contact_id, primary, min(1.0, strength), now))
            db.execute('''INSERT INTO interpersonal_factors(bot_id,persona_id,contact_id,kind,factor,value,decision,created)
                          VALUES(?,?,?,?,?,?,?,?)''',
                       (bot_id or '', persona_id or '', contact_id, str(kind)[:32], str(factor)[:32],
                        str(value)[:200], str(decision)[:32], now))
            db.execute('''DELETE FROM interpersonal_factors WHERE bot_id=? AND persona_id=? AND contact_id=?
                          AND id NOT IN (SELECT id FROM interpersonal_factors WHERE bot_id=? AND persona_id=?
                          AND contact_id=? ORDER BY id DESC LIMIT ?)''',
                       (bot_id or '', persona_id or '', contact_id,
                        bot_id or '', persona_id or '', contact_id, FACTOR_LIMIT))
        return dict(contact_id=contact_id, updated=True, primary=primary,
                    intensity=round(min(1.0, strength), 3), note='只更新该联系人自己的记录。')

    def observe_text(self, contact_id, text, *, bot_id='', persona_id='', message_id='',
                     kind='message', direct=False, event=None):
        """Real inbound message -> stable contact row; deterministic, never random."""
        primary = signal(text, direct=direct, event=event)
        if not primary:
            return dict(contact_id=str(contact_id or ''), updated=False, reason='no_signal',
                        note='本条没有可确定识别的情绪信号，不改变该联系人状态。')
        strength = min(1.0, BASELINE['intensity'] + SIGNAL_DELTA.get(primary, 0))
        return self.observe(contact_id, bot_id=bot_id, persona_id=persona_id, primary=primary,
                            intensity=strength, kind=kind,
                            factor='message:' + str(message_id or '')[:24],
                            value=str(text or '')[:120], decision=primary)

    def contact_bias(self, contact_id, *, bot_id='', persona_id=''):
        """Bounded participation factor for this contact only; no capability fields."""
        state = self.status(contact_id, bot_id=bot_id, persona_id=persona_id)
        valence = {'开心': .9, '关注': .65, '低落': .15, '烦躁': .1, '平静': .5}
        signed = 2 * (valence.get(state['primary'], .5) - .5)
        factor = max(.5, min(1.5, 1 + signed * state['intensity'] * .5))
        return dict(contact_id=state['contact_id'], primary=state['primary'],
                    intensity=state['intensity'], factor=round(factor, 4),
                    warm=round(max(0.0, factor - 1.0), 4), locked=state['locked'],
                    updates_enabled=state['updates_enabled'],
                    note='逐人因子只影响这一位对象；不改变群内其他成员、权限、预算或停止规则。')

    # ---- operator actions ----------------------------------------------
    def override(self, contact_id, body, *, bot_id='', persona_id=''):
        contact_id = self._contact(contact_id)
        if not isinstance(body, dict):
            raise InterpersonalError('请求体必须是 JSON 对象。')
        primary = str(body.get('primary') or '').strip()
        if primary not in ('开心', '关注', '低落', '烦躁', '平静'):
            raise InterpersonalError('primary 无效。')
        intensity = body.get('intensity', BASELINE['intensity'])
        if type(intensity) not in (int, float) or not 0 <= intensity <= 1:
            raise InterpersonalError('intensity 必须是 0~1 的数值。')
        until = body.get('until', 0)
        if type(until) not in (int, float) or until < 0:
            raise InterpersonalError('until 必须是非负时间戳，0 表示不自动过期。')
        locked = body.get('locked')
        if locked is not None and type(locked) is not bool:
            raise InterpersonalError('locked 必须是布尔值。')
        operator = str(body.get('operator') or '')[:64]
        now = self.clock()
        with self.access.connect() as db:
            row = self._row(db, bot_id, persona_id, contact_id)
            db.execute('''INSERT INTO interpersonal_state(bot_id,persona_id,contact_id,"primary",intensity,
                          override_primary,override_intensity,override_until,operator,locked,updated,version)
                          VALUES(?,?,?,?,?,?,?,?,?,?,?,1)
                          ON CONFLICT(bot_id,persona_id,contact_id) DO UPDATE SET
                          "primary"=excluded."primary",intensity=excluded.intensity,
                          override_primary=excluded.override_primary,override_intensity=excluded.override_intensity,
                          override_until=excluded.override_until,operator=excluded.operator,
                          locked=excluded.locked,updated=excluded.updated,version=version+1''',
                       (bot_id or '', persona_id or '', contact_id, primary, float(intensity),
                        primary, float(intensity), float(until), operator,
                        1 if (locked if locked is not None else (row['locked'] if row else 0)) else 0, now))
        return self.status(contact_id, bot_id=bot_id, persona_id=persona_id)

    def lock(self, contact_id, *, bot_id='', persona_id='', locked=True):
        contact_id = self._contact(contact_id)
        if type(locked) is not bool:
            raise InterpersonalError('locked 必须是布尔值。')
        with self.access.connect() as db:
            self._ensure(db, bot_id, persona_id, contact_id)
            db.execute('''UPDATE interpersonal_state SET locked=?,updated=?,version=version+1
                          WHERE bot_id=? AND persona_id=? AND contact_id=?''',
                       (1 if locked else 0, self.clock(), bot_id or '', persona_id or '', contact_id))
        return self.status(contact_id, bot_id=bot_id, persona_id=persona_id)

    def disable_updates(self, contact_id, *, bot_id='', persona_id='', enabled=False):
        contact_id = self._contact(contact_id)
        if type(enabled) is not bool:
            raise InterpersonalError('updates_enabled 必须是布尔值。')
        with self.access.connect() as db:
            self._ensure(db, bot_id, persona_id, contact_id)
            db.execute('''UPDATE interpersonal_state SET updates_enabled=?,updated=?,version=version+1
                          WHERE bot_id=? AND persona_id=? AND contact_id=?''',
                       (1 if enabled else 0, self.clock(), bot_id or '', persona_id or '', contact_id))
        return self.status(contact_id, bot_id=bot_id, persona_id=persona_id)

    def release(self, contact_id, *, bot_id='', persona_id=''):
        """Drop to baseline; keeps history and never grants anything."""
        contact_id = self._contact(contact_id)
        now = self.clock()
        with self.access.connect() as db:
            self._ensure(db, bot_id, persona_id, contact_id)
            db.execute('''UPDATE interpersonal_state SET "primary"=?,intensity=?,override_primary='',
                          override_intensity=0,override_until=0,operator='',updated=?,version=version+1
                          WHERE bot_id=? AND persona_id=? AND contact_id=?''',
                       (BASELINE['primary'], BASELINE['intensity'], now,
                        bot_id or '', persona_id or '', contact_id))
            db.execute('''INSERT INTO interpersonal_factors(bot_id,persona_id,contact_id,kind,factor,value,decision,created)
                          VALUES(?,?,?,?,?,?,?,?)''',
                       (bot_id or '', persona_id or '', contact_id, 'release', '', '', 'released', now))
        return dict(self.status(contact_id, bot_id=bot_id, persona_id=persona_id),
                    memory_deleted=False, permission_added=False,
                    note='已回落基线；历史因素保留，未删除记忆，未新增任何授权。')

    def _ensure(self, db, bot_id, persona_id, contact_id):
        db.execute('''INSERT OR IGNORE INTO interpersonal_state(bot_id,persona_id,contact_id,"primary",
                      intensity,updated,version) VALUES(?,?,?,?,?,?,1)''',
                   (bot_id or '', persona_id or '', contact_id, BASELINE['primary'],
                    BASELINE['intensity'], self.clock()))
