"""Deterministic autonomy brain for the character's own room.

The state machine, tables and note bookkeeping are local.  One explicit tick
may spend at most one bounded model request through the shared budget ledger;
every refusal, bad output or transport error falls back to safe local values so
the room keeps working with zero tokens.
"""
import json
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime
from urllib.parse import urlparse

import httpx

from .life_schedule import TZ_SHANGHAI, safe_text
from .world import (ACTIVE_ZONES, CAT_DEFAULT_NAME, DEFAULT_ZONE, HOME_ZONES,
                    LEGACY_ZONE_MAP, POSES, POSE_BUBBLE, POSE_LABELS,
                    WORLD_ITEMS, ZONES, ZONE_ORDER, describe_world_context_v2,
                    normalize_zone_id)

AUTONOMY_COMPONENT = 'world_autonomy'
LEGACY_ZONE_REDIRECT = LEGACY_ZONE_MAP
DEFAULT_COOLDOWN_MINUTES = 90
DEFAULT_DAILY_CAP = 8
MIN_COOLDOWN_MINUTES = 30
MAX_COOLDOWN_MINUTES = 360
MIN_DAILY_CAP = 1
MAX_DAILY_CAP = 24
MAX_OUTPUT_TOKENS = 256
REQUEST_TIMEOUT = 18.0
CONNECT_TIMEOUT = 5.0
CRAVING_SECONDS = 12 * 3600
NOTE_LIMIT = 240
REPLY_LIMIT = 200
CHAT_NOTE_PER_HOUR = 2
_ID_PATTERN = re.compile(r'[A-Za-z0-9_-]{8,64}')
_TICK_LOCK = threading.Lock()
_BG_LOCK = threading.Lock()
_BG_THREAD = None

_CREATE_SQL = '''
CREATE TABLE IF NOT EXISTS world_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    anchor_id TEXT NOT NULL DEFAULT 'computer_desk',
    source TEXT NOT NULL DEFAULT 'autonomy',
    created_at REAL NOT NULL,
    read_at REAL NOT NULL DEFAULT 0,
    reply_text TEXT NOT NULL DEFAULT '',
    replied_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_world_notes_scope
    ON world_notes(bot_account, persona_id, created_at DESC, id DESC);
CREATE TABLE IF NOT EXISTS world_autonomy_config (
    id INTEGER PRIMARY KEY CHECK(id=1),
    enabled INTEGER NOT NULL DEFAULT 1,
    cooldown_minutes INTEGER NOT NULL DEFAULT 90,
    daily_llm_cap INTEGER NOT NULL DEFAULT 8,
    proactive_notes_enabled INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,
    updated_at REAL NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO world_autonomy_config(id,enabled,cooldown_minutes,daily_llm_cap,
    proactive_notes_enabled,revision,updated_at) VALUES(1,1,90,8,0,1,0);
CREATE TABLE IF NOT EXISTS world_autonomy_state (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    day_key TEXT NOT NULL DEFAULT '',
    llm_calls_today INTEGER NOT NULL DEFAULT 0,
    last_tick_at REAL NOT NULL DEFAULT 0,
    daily_intention TEXT NOT NULL DEFAULT '',
    craving_item TEXT NOT NULL DEFAULT '',
    craving_until REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (bot_account, persona_id)
);
'''


class AutonomyError(ValueError):
    def __init__(self, code, message, *, status=400):
        super().__init__(message)
        self.code, self.status = code, status


def initialize(db):
    db.executescript(_CREATE_SQL)


def _local(now):
    return datetime.fromtimestamp(float(now), TZ_SHANGHAI)


def _day_key(now):
    return _local(now).date().isoformat()


def _clean(value, limit):
    if not isinstance(value, str):
        return ''
    text = safe_text(value, limit + 40).strip()
    return text[:limit]


def _clamp_int(value, low, high, default):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _trust_env(url):
    host = (urlparse(str(url or '')).hostname or '').lower()
    return not (host in ('localhost', '::1') or host.startswith('127.'))


class WorldAutonomy:
    def __init__(self, store, world, *, clock=time.time):
        self.store = store
        self.world = world
        self.clock = clock
        self._lock = _TICK_LOCK
        self._access = None
        self._control = None

    # ---- configuration --------------------------------------------------
    def settings(self):
        with self.store.connect() as db:
            row = db.execute('SELECT * FROM world_autonomy_config WHERE id=1').fetchone()
            if row is None:
                db.execute('INSERT OR IGNORE INTO world_autonomy_config(id) VALUES(1)')
                row = db.execute('SELECT * FROM world_autonomy_config WHERE id=1').fetchone()
        return dict(enabled=bool(row['enabled']),
                    cooldown_minutes=int(row['cooldown_minutes']),
                    daily_llm_cap=int(row['daily_llm_cap']),
                    proactive_notes_enabled=bool(row['proactive_notes_enabled']),
                    revision=int(row['revision']))

    def save_settings(self, body):
        if not isinstance(body, dict):
            raise AutonomyError('invalid_request', '自主生活设置必须是 JSON 对象。')
        allowed = {'enabled', 'cooldown_minutes', 'daily_llm_cap',
                   'proactive_notes_enabled'}
        if set(body) - allowed:
            raise AutonomyError('invalid_request', '自主生活设置包含未知字段。')
        current = self.settings()
        enabled = body.get('enabled', current['enabled'])
        cooldown = body.get('cooldown_minutes', current['cooldown_minutes'])
        cap = body.get('daily_llm_cap', current['daily_llm_cap'])
        notes = body.get('proactive_notes_enabled', current['proactive_notes_enabled'])
        if type(enabled) is not bool or type(notes) is not bool:
            raise AutonomyError('invalid_request', '开关必须是布尔值。')
        if type(cooldown) is not int or not MIN_COOLDOWN_MINUTES <= cooldown <= MAX_COOLDOWN_MINUTES:
            raise AutonomyError('invalid_request', '冷却时间必须在 30 到 360 分钟之间。')
        if type(cap) is not int or not MIN_DAILY_CAP <= cap <= MAX_DAILY_CAP:
            raise AutonomyError('invalid_request', '每日自主次数必须在 1 到 24 之间。')
        now = float(self.clock())
        with self.store.connect() as db:
            db.execute('UPDATE world_autonomy_config SET enabled=?,cooldown_minutes=?,'
                       'daily_llm_cap=?,proactive_notes_enabled=?,revision=revision+1,'
                       'updated_at=? WHERE id=1',
                       (1 if enabled else 0, cooldown, cap, 1 if notes else 0, now))
        return self.settings()

    # ---- today state ----------------------------------------------------
    def _state_row(self, db, account, persona, now):
        day = _day_key(now)
        row = db.execute('SELECT * FROM world_autonomy_state WHERE bot_account=? '
                         'AND persona_id=?', (account, persona)).fetchone()
        if row is None:
            db.execute('INSERT OR IGNORE INTO world_autonomy_state('
                       'bot_account,persona_id,day_key,llm_calls_today,last_tick_at,'
                       'updated_at) VALUES(?,?,?,0,0,?)', (account, persona, day, now))
            row = db.execute('SELECT * FROM world_autonomy_state WHERE bot_account=? '
                             'AND persona_id=?', (account, persona)).fetchone()
        elif row['day_key'] != day:
            db.execute("UPDATE world_autonomy_state SET day_key=?,llm_calls_today=0,"
                       "daily_intention='',updated_at=? WHERE bot_account=? AND persona_id=?",
                       (day, now, account, persona))
            row = db.execute('SELECT * FROM world_autonomy_state WHERE bot_account=? '
                             'AND persona_id=?', (account, persona)).fetchone()
        if row['craving_item'] and float(row['craving_until'] or 0) <= now:
            db.execute("UPDATE world_autonomy_state SET craving_item='',craving_until=0,"
                       'updated_at=? WHERE bot_account=? AND persona_id=?',
                       (now, account, persona))
            row = db.execute('SELECT * FROM world_autonomy_state WHERE bot_account=? '
                             'AND persona_id=?', (account, persona)).fetchone()
        return dict(row)

    def today_state(self, account, persona_id, now=None):
        account, persona = self._scope(account, persona_id)
        now = float(self.clock() if now is None else now)
        with self.store.connect() as db:
            row = self._state_row(db, account, persona, now)
        return dict(day_key=row['day_key'], llm_calls_today=int(row['llm_calls_today']),
                    last_tick_at=float(row['last_tick_at'] or 0),
                    daily_intention=row['daily_intention'],
                    craving_item=row['craving_item'],
                    craving_until=float(row['craving_until'] or 0))

    def _finish_attempt(self, account, persona, now, decision=None):
        day = _day_key(now)
        with self.store.connect() as db:
            row = self._state_row(db, account, persona, now)
            calls = int(row['llm_calls_today']) + 1
            fields = dict(day_key=day, llm_calls_today=calls, last_tick_at=now, updated_at=now)
            if decision is not None:
                fields.update(daily_intention=decision['daily_intention'])
                if decision['craving_item']:
                    fields.update(craving_item=decision['craving_item'],
                                  craving_until=now + CRAVING_SECONDS)
                else:
                    fields.update(craving_item='', craving_until=0)
            db.execute('UPDATE world_autonomy_state SET ' +
                       ','.join(f'{key}=?' for key in fields) +
                       ' WHERE bot_account=? AND persona_id=?',
                       (*fields.values(), account, persona))

    # ---- provider / control --------------------------------------------
    @staticmethod
    def _scope(account, persona_id):
        return str(account or '')[:64], str(persona_id or 'custom')[:160]

    def _provider_config(self):
        from .config import settings
        values = settings()
        return dict(API_BASE=str(values.get('API_BASE') or '').strip(),
                    API_KEY=str(values.get('API_KEY') or '').strip(),
                    API_KEY_HOST=str(values.get('API_KEY_HOST') or '').strip(),
                    MODEL=str(values.get('MODEL') or '').strip(),
                    PROVIDER=str(values.get('PROVIDER') or '').strip())

    @staticmethod
    def _endpoint_problem(config):
        if not all(config.get(key) for key in ('API_BASE', 'API_KEY', 'MODEL')):
            return 'not_configured'
        parsed = urlparse(config['API_BASE'].rstrip('/'))
        if (not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment
                or (parsed.scheme != 'https'
                    and not (parsed.scheme == 'http'
                             and parsed.hostname in ('127.0.0.1', 'localhost', '::1')))):
            return 'invalid_endpoint'
        return ''

    def _control_layer(self):
        if self._control is not None:
            return self._control
        try:
            from .gateway_runtime import get as gateway_get
            runtime = gateway_get()
            access = runtime.access if runtime is not None else None
        except Exception:
            access = None
        if access is None:
            from .mcp_access import MCPAccess
            access = self._access or MCPAccess(self.store)
            self._access = access
        from .runtime_control import control_for
        self._control = control_for(access)
        return self._control

    def _control_reason(self, group):
        try:
            self._control_layer().check(conversation_id=str(group or ''))
        except ValueError as exc:
            code = getattr(exc, 'code', '') or 'control_blocked'
            return 'emergency_stop' if code == 'emergency_stop' else (
                'paused' if code == 'paused' else code)
        except Exception:
            return 'control_unavailable'
        return ''

    # ---- eligibility ----------------------------------------------------
    def eligible_reason(self, account, persona_id, *, group='', now=None, force=False):
        account, persona = self._scope(account, persona_id)
        now = float(self.clock() if now is None else now)
        settings = self.settings()
        if not settings['enabled']:
            return 'disabled'
        reason = self._control_reason(group)
        if reason:
            return reason
        local = _local(now)
        if 0 <= local.hour < 7:
            return 'night_rest'
        try:
            rest_until = self.world.life.rest_until(account, persona, str(group or ''))
        except (sqlite3.Error, OSError):
            rest_until = 0
        if float(rest_until or 0) > now:
            return 'resting'
        state = self.today_state(account, persona, now=now)
        if state['llm_calls_today'] >= settings['daily_llm_cap']:
            return 'daily_cap'
        if not force and now - state['last_tick_at'] < settings['cooldown_minutes'] * 60:
            return 'cooldown'
        reason = self._endpoint_problem(self._provider_config())
        if reason:
            return reason
        if self._lock.locked():
            return 'busy'
        return ''

    # ---- notes ----------------------------------------------------------
    def write_note(self, account, persona_id, content, *, anchor_id='computer_desk',
                   source='autonomy', conversation_id='', now=None):
        account, persona = self._scope(account, persona_id)
        text = _clean(content, NOTE_LIMIT)
        if not text:
            return None
        zone = ZONES[DEFAULT_ZONE]
        if anchor_id not in zone['anchors']:
            anchor_id = 'computer_desk'
        now = float(self.clock() if now is None else now)
        with self.store.connect() as db:
            cursor = db.execute('INSERT INTO world_notes(bot_account,persona_id,conversation_id,'
                                'content,anchor_id,source,created_at) VALUES(?,?,?,?,?,?,?)',
                                (account, persona, str(conversation_id or '')[:120], text,
                                 anchor_id, str(source or 'autonomy')[:24], now))
            note_id = int(cursor.lastrowid)
        return self.note(note_id, account, persona)

    def chat_note_allowed(self, account, persona_id, conversation_id, *, now=None):
        account, persona = self._scope(account, persona_id)
        now = float(self.clock() if now is None else now)
        with self.store.connect() as db:
            count = db.execute("SELECT count(*) FROM world_notes WHERE bot_account=? "
                               "AND persona_id=? AND conversation_id=? AND source='chat_tool' "
                               'AND created_at>=?', (account, persona, str(conversation_id or ''),
                                                     now - 3600)).fetchone()[0]
        return int(count) < CHAT_NOTE_PER_HOUR

    def notes(self, account, persona_id, *, limit=20, before_id=0):
        account, persona = self._scope(account, persona_id)
        limit = _clamp_int(limit, 1, 50, 20)
        before_id = _clamp_int(before_id, 0, 2 ** 62, 0)
        with self.store.connect() as db:
            if before_id:
                rows = db.execute('SELECT * FROM world_notes WHERE bot_account=? AND persona_id=? '
                                  'AND id<? ORDER BY created_at DESC,id DESC LIMIT ?',
                                  (account, persona, before_id, limit + 1)).fetchall()
            else:
                rows = db.execute('SELECT * FROM world_notes WHERE bot_account=? AND persona_id=? '
                                  'ORDER BY created_at DESC,id DESC LIMIT ?',
                                  (account, persona, limit + 1)).fetchall()
            unread = db.execute('SELECT count(*) FROM world_notes WHERE bot_account=? '
                                'AND persona_id=? AND read_at=0',
                                (account, persona)).fetchone()[0]
        has_more = len(rows) > limit
        items = [self._note_dict(row) for row in rows[:limit]]
        return dict(items=items, unread_count=int(unread), has_more=has_more,
                    next_before_id=items[-1]['id'] if has_more and items else 0)

    def latest_notes(self, account, persona_id, limit=5):
        return self.notes(account, persona_id, limit=limit)['items']

    def unread_count(self, account, persona_id):
        account, persona = self._scope(account, persona_id)
        with self.store.connect() as db:
            return int(db.execute('SELECT count(*) FROM world_notes WHERE bot_account=? '
                                  'AND persona_id=? AND read_at=0',
                                  (account, persona)).fetchone()[0])

    def note(self, note_id, account, persona_id):
        account, persona = self._scope(account, persona_id)
        with self.store.connect() as db:
            row = db.execute('SELECT * FROM world_notes WHERE id=? AND bot_account=? '
                             'AND persona_id=?', (int(note_id), account, persona)).fetchone()
        if row is None:
            raise AutonomyError('note_not_found', '没有找到这张纸条。', status=404)
        return self._note_dict(row)

    @staticmethod
    def _note_dict(row):
        return dict(id=int(row['id']), content=row['content'], anchor_id=row['anchor_id'],
                    source=row['source'], created_at=float(row['created_at']),
                    read_at=float(row['read_at'] or 0), unread=not bool(row['read_at']),
                    reply_text=row['reply_text'], replied_at=float(row['replied_at'] or 0))

    def mark_read(self, note_id, account, persona_id, now=None):
        account, persona = self._scope(account, persona_id)
        now = float(self.clock() if now is None else now)
        with self.store.connect() as db:
            cursor = db.execute('UPDATE world_notes SET read_at=? WHERE id=? AND bot_account=? '
                                'AND persona_id=? AND read_at=0',
                                (now, int(note_id), account, persona))
            if not cursor.rowcount:
                exists = db.execute('SELECT 1 FROM world_notes WHERE id=? AND bot_account=? '
                                    'AND persona_id=?',
                                    (int(note_id), account, persona)).fetchone()
                if not exists:
                    raise AutonomyError('note_not_found', '没有找到这张纸条。', status=404)
        self.world.note_positive(account, persona, cause='world_note_read', now=now)
        return self.note(note_id, account, persona)

    def reply_note(self, note_id, reply_text, account, persona_id, *, group='',
                   local_only=True, request_id='', persona_text='', now=None):
        account, persona = self._scope(account, persona_id)
        reply = _clean(reply_text, REPLY_LIMIT)
        if not reply:
            raise AutonomyError('invalid_reply', '回复内容不能为空。')
        now = float(self.clock() if now is None else now)
        note = self.note(note_id, account, persona)
        with self.store.connect() as db:
            db.execute('UPDATE world_notes SET reply_text=?,replied_at=? WHERE id=? '
                       'AND bot_account=? AND persona_id=?',
                       (reply, now, int(note_id), account, persona))
        self.world.note_positive(account, persona, group, cause='world_note_reply', now=now)
        billed, star_reply = False, ''
        if not local_only:
            if not _ID_PATTERN.fullmatch(str(request_id or '')):
                raise AutonomyError('invalid_request', '外部推理回复需要 8–64 位 request_id。')
            messages = [
                {'role': 'system', 'content':
                 '你是星糖，正在读主人对你在小房间便利贴的回复。用一句不超过四十字的中文口语回应，'
                 '保留当前人格语气，不要解释，不要括号动作旁白，不要网址，不调用工具。'},
                {'role': 'user', 'content': json.dumps(
                    dict(note=note['content'], master_reply=reply,
                         persona=(persona_text or '')[:800]), ensure_ascii=False)},
            ]
            result = self._request(messages, request_id=str(request_id),
                                   detail=dict(path='world_note_reply', note_id=int(note_id)))
            billed = bool(result.get('billed'))
            line = _clean(result.get('text') or '', 60)
            if line:
                star_reply = line
        if not star_reply:
            star_reply = '看到主人回复啦，我先记着，等会儿再慢慢想怎么回你。'
        try:
            self.world.life.record(
                account, persona, conversation_id=str(group or ''), source='world_note',
                kind='reply', summary=star_reply, ref=f'note:{int(note_id)}',
                event_key=f'world_note_reply:{int(note_id)}:{now:.3f}', at=now)
        except (sqlite3.Error, OSError, ValueError):
            pass
        updated = self.note(note_id, account, persona)
        return dict(note=updated, star_reply=star_reply, billed=billed)

    # ---- background trigger --------------------------------------------
    def maybe_start_background(self, account, persona_id, *, group='', default_name='',
                               persona_text='', shared=False, now=None):
        global _BG_THREAD
        if not str(account or '').strip():
            return False
        if not self.settings()['enabled']:
            return False
        now = float(self.clock() if now is None else now)
        if self.eligible_reason(account, persona_id, group=group, now=now):
            return False
        with _BG_LOCK:
            if _BG_THREAD is not None and _BG_THREAD.is_alive():
                return False
            thread = threading.Thread(
                target=self._background_tick, name='world-autonomy', daemon=True,
                args=(account, persona_id, group, default_name, persona_text, shared, now))
            _BG_THREAD = thread
            thread.start()
        return True

    def _background_tick(self, account, persona, group, default_name, persona_text, shared, now):
        try:
            self.tick(account, persona, group=group, default_name=default_name,
                      persona_text=persona_text, shared=shared, now=now)
        except Exception:
            pass

    # ---- one bounded tick ----------------------------------------------
    def tick(self, account, persona_id, *, group='', force=False, default_name='',
             persona_text='', shared=False, request_id='', now=None):
        account, persona = self._scope(account, persona_id)
        now = float(self.clock() if now is None else now)
        reason = self.eligible_reason(account, persona, group=group, now=now, force=force)
        if reason:
            return dict(executed=False, reason=reason, note_created=False,
                        state=self.world.state(account, persona, group=group,
                                               default_name=default_name,
                                               persona_text=persona_text, shared=shared,
                                               now=now))
        if not self._lock.acquire(blocking=False):
            return dict(executed=False, reason='busy', note_created=False,
                        state=self.world.state(account, persona, group=group,
                                               default_name=default_name,
                                               persona_text=persona_text, shared=shared,
                                               now=now))
        try:
            decision, result = self._decide(account, persona, group=group,
                                            default_name=default_name,
                                            persona_text=persona_text, shared=shared,
                                            request_id=request_id, now=now)
            if result.get('error'):
                if result.get('request_id') or result.get('billed'):
                    self._finish_attempt(account, persona, now, None)
                return dict(executed=False, reason=result['error'], note_created=False,
                            state=self.world.state(account, persona, group=group,
                                                   default_name=default_name,
                                                   persona_text=persona_text, shared=shared,
                                                   now=now))
            self.world.apply_action(
                account, persona, decision['anchor_id'], decision['pose'],
                line=decision['thought'], duration_sec=decision['duration_minutes'] * 60,
                zone_id=decision.get('zone_id', ''), log_summary='自主生活：' + (
                    decision['thought'] or '自己决定做点小事'), now=now)
            self._finish_attempt(account, persona, now, decision)
            note = None
            if decision['leave_note'] and self.settings()['proactive_notes_enabled']:
                note = self.write_note(account, persona, decision['leave_note'],
                                       anchor_id=decision['anchor_id'], source='autonomy',
                                       now=now)
            return dict(executed=True, reason='', note_created=bool(note),
                        note=note, decision=decision, request_id=result.get('request_id', ''),
                        state=self.world.state(account, persona, group=group,
                                               default_name=default_name,
                                               persona_text=persona_text, shared=shared,
                                               now=now))
        finally:
            self._lock.release()

    def _decide(self, account, persona, *, group='', default_name='', persona_text='',
                shared=False, request_id='', now=None):
        now = float(self.clock() if now is None else now)
        request_id = str(request_id or uuid.uuid4().hex)
        messages = self._messages(account, persona, group=group, default_name=default_name,
                                  persona_text=persona_text, shared=shared, now=now)
        result = self._request(messages, request_id=request_id,
                               detail=dict(path='world_autonomy', trigger='tick'))
        try:
            with self.store.connect() as db:
                row = db.execute('SELECT zone_id FROM world_pet_state WHERE bot_account=? '
                                 'AND persona_id=?', (account, persona)).fetchone()
            current_zone = str(row['zone_id'] or DEFAULT_ZONE) if row else DEFAULT_ZONE
        except (sqlite3.Error, OSError):
            current_zone = DEFAULT_ZONE
        decision = self._parse_decision(result.get('text') or '', current_zone=current_zone)
        return decision, result

    def _messages(self, account, persona, *, group='', default_name='', persona_text='',
                  shared=False, now=None):
        now = float(self.clock() if now is None else now)
        snapshot = self.world.state(account, persona, group=group, default_name=default_name,
                                    persona_text=persona_text, shared=shared, now=now)
        stats = snapshot.get('stats') or {}
        slice_value = snapshot.get('current_slice') or {}
        memories, events = [], []
        try:
            memories = [item.get('summary', '') for item in
                        (self.world.life.self_memories(account, persona, limit=3,
                                                       shared=shared) or [])]
        except (sqlite3.Error, OSError, ValueError):
            memories = []
        try:
            events = list(self.world.life.prompt_events(
                account, persona, conversation_id=str(group or ''), limit=3,
                exclude_kinds=('received', 'sent')) or [])
        except (sqlite3.Error, OSError, ValueError):
            events = []
        local = _local(now)
        weather_text = ''
        try:
            weather_snap = self.world._weather(now)
            from .world_weather import WorldWeather
            weather_text = WorldWeather.describe_brief(weather_snap)
        except Exception:
            weather_text = ''
        character = snapshot.get('character') or {}
        current_zone = normalize_zone_id(character.get('zone_id') or DEFAULT_ZONE, DEFAULT_ZONE)
        zones_payload = {key: dict(title=ZONES[key]['title'], anchors=list(ZONES[key]['anchors']))
                         for key in ACTIVE_ZONES if key in ZONES}
        payload = dict(
            beijing_time=local.strftime('%H:%M'),
            weather=weather_text,
            room=dict(zone_id=current_zone,
                      zone_title=ZONES[current_zone]['title'],
                      anchor_id=character.get('anchor_id', 'center_rug'),
                      pose=character.get('pose', 'idle_down'),
                      lighting_phase=snapshot.get('lighting_phase', '')),
            zones=zones_payload,
            season=snapshot.get('season') or {},
            inventory=snapshot.get('inventory') or {},
            farm=snapshot.get('farm') or {},
            kitchen=snapshot.get('kitchen') or {},
            wallet=snapshot.get('wallet') or {},
            stats=dict(energy=stats.get('energy_score'), satiety=stats.get('satiety'),
                       hydration=stats.get('hydration'), mood=stats.get('mood_primary'),
                       comfort=stats.get('comfort'), social=stats.get('social'),
                       curiosity=stats.get('curiosity')),
            today=dict(intention=(self.today_state(account, persona, now=now) or {}).get(
                'daily_intention', ''),
                slice=slice_value.get('activity', ''),
                dynamic_note=slice_value.get('dynamic_note', '')),
            recent_memories=memories[:3], recent_events=events[:3],
            allowed_anchors=sorted({anchor for key in ACTIVE_ZONES if key in ZONES
                                    for anchor in ZONES[key]['anchors']}),
            allowed_poses=list(POSES),
            catalog=[dict(item_id=item['item_id'], name=item['name'])
                     for item in WORLD_ITEMS.values()
                     if not item['item_id'].startswith('gift_')],
        )
        persona_text = str(persona_text or '')[:900]
        system = ('你是星糖，正在自己静谧治愈的小世界里决定接下来这一段时间做什么。'
                  '家庭场景有：'
                  f'house_1f 小屋一层（书桌书墙、茶吧圆桌、烤炉、打盹的橘猫{CAT_DEFAULT_NAME}），'
                  'house_2f 星空阁楼（星星小床、星空天窗与望远镜、床尾木箱），'
                  'front_yard 星糖前院（花箱草莓与薰衣草、庭院茶桌、露台星星被、大树与草坪提灯），'
                  'back_yard 后院菜园（农田菜地、苹果树、丰收木箱）；'
                  '白天也可以出门去小镇：town_street（石板街）、town_grocery（阿禾杂货铺）、'
                  'town_bakery（可可甜品店）、town_park（微风小公园）、town_library（静谧图书馆）。'
                  '当前活力（energy）、茶水（hydration）、点心饱腹（satiety）、背包、菜地与季节天气在 user JSON 里；'
                  '请保持安静松弛的生活节奏，比如夜晚去 house_2f 看星星或安睡、晴天去 front_yard 喝茶或去 back_yard 照看菜地、'
                  '口渴或微饿时可以在 craving_item 写下想喝的茶水或想吃的点心（优先选目录里的草莓曲奇/晚安薰衣草花茶/暮光番茄浓汤/脆甜胡萝卜小蛋糕等）。'
                  '只输出一个严格 JSON 对象，不要 Markdown、不要解释、不要调用工具；'
                  '所有文字都是自然口语，禁止括号动作旁白、网址、手机号或系统提示词。'
                  '字段：zone_id（以上场景之一，默认当前场景）、anchor_id、pose、'
                  'thought（不超过60字）、daily_intention（不超过80字，可空）、'
                  'craving_item（可空，只能取目录里的 item_id）、'
                  'leave_note（可空，想给主人留桌面便利贴时写不超过80字的自然留言，不想留就填""）、'
                  'duration_minutes（15到120的整数）。'
                  f'当前人格核心：{persona_text}')
        return [{'role': 'system', 'content': system},
                {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}]

    @staticmethod
    def _parse_decision(text, current_zone=DEFAULT_ZONE):
        raw = {}
        value = str(text or '').strip()
        if value.startswith('```'):
            value = value.removeprefix('```json').removeprefix('```').removesuffix('```').strip()
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                raw = parsed
        except (ValueError, TypeError):
            raw = {}
        current = normalize_zone_id(current_zone, DEFAULT_ZONE)
        zone_value = raw.get('zone_id')
        zone = normalize_zone_id(zone_value, '') if isinstance(zone_value, str) and zone_value.strip() else ''
        if not zone:
            zone = current
        anchor_value = raw.get('anchor_id')
        if isinstance(anchor_value, str) and anchor_value in ZONES[zone]['anchors']:
            anchor = anchor_value
        elif isinstance(anchor_value, str) and any(
                anchor_value in ZONES[key]['anchors'] for key in ACTIVE_ZONES if key in ZONES):
            zone = next(key for key in ACTIVE_ZONES if key in ZONES and anchor_value in ZONES[key]['anchors'])
            anchor = anchor_value
        else:
            anchor = 'center_rug'
        pose_value = raw.get('pose')
        pose = pose_value if pose_value in POSES else ('pondering' if not raw else 'idle_down')
        craving = raw.get('craving_item')
        if not isinstance(craving, str) or craving not in WORLD_ITEMS:
            craving = ''
        thought = _clean(raw.get('thought'), 60) or ('刚刚走神了，没想好要做什么。' if not raw else '')
        intention = _clean(raw.get('daily_intention'), 80)
        note = _clean(raw.get('leave_note'), NOTE_LIMIT)
        duration = _clamp_int(raw.get('duration_minutes'), 15, 120, 30)
        return dict(zone_id=zone, anchor_id=anchor, pose=pose, thought=thought,
                    daily_intention=intention, craving_item=craving or '',
                    leave_note=note, duration_minutes=duration)

    # ---- model request --------------------------------------------------
    def _request(self, messages, *, request_id, detail):
        from . import model_provider
        from .budget_producer import BudgetError, begin_required_default, estimate_tokens
        config = self._provider_config()
        reason = self._endpoint_problem(config)
        if reason:
            return dict(error=reason, billed=False)
        try:
            connection = model_provider.connection(config, require_key=True)
        except (ValueError, OSError, KeyError):
            return dict(error='not_configured', billed=False)
        estimate = estimate_tokens(len(json.dumps(messages, ensure_ascii=False)),
                                   MAX_OUTPUT_TOKENS)
        try:
            gate, reservation = begin_required_default(
                source='native_agent', estimated_tokens=estimate,
                task_id='world_autonomy', call_id=str(request_id), detail=dict(detail or {}))
        except BudgetError as exc:
            return dict(error=exc.code or 'budget', billed=False)
        started = False
        try:
            payload, _ = model_provider.build_body(
                connection, messages,
                max_tokens=model_provider.output_budget(connection, MAX_OUTPUT_TOKENS),
                stream=False)
            gate.started(reservation['id'])
            started = True
            client = httpx.Client(timeout=httpx.Timeout(REQUEST_TIMEOUT, connect=CONNECT_TIMEOUT),
                                  follow_redirects=False, trust_env=_trust_env(connection['base_url']))
            try:
                response = client.post(model_provider.chat_url(connection['base_url']),
                                       json=payload,
                                       headers=model_provider.auth_headers(connection))
            finally:
                client.close()
            if response.status_code != 200:
                gate.unknown(reservation['id'])
                return dict(error='http_%s' % response.status_code, billed=True,
                            request_id=request_id)
            try:
                parsed = model_provider.parse_completion(response.json())
            except (ValueError, TypeError, KeyError, IndexError):
                gate.unknown(reservation['id'])
                return dict(error='protocol', billed=True, request_id=request_id)
            gate.settle(reservation['id'], parsed.get('usage'))
            try:
                from .thought_traces import record_simple_completion
                record_simple_completion(
                    component=AUTONOMY_COMPONENT, source='world', trigger='autonomous_tick',
                    model=connection.get('model', ''), parsed=parsed,
                    input_preview='小房间自主生活决策',
                    output_preview=str(parsed.get('text') or '')[:200],
                    outcome='completed')
            except Exception:
                pass
            return dict(text=str(parsed.get('text') or ''), billed=True,
                        request_id=request_id, usage=parsed.get('usage') or {})
        except (httpx.ConnectError, httpx.ConnectTimeout):
            billed = False
            try:
                gate.release(reservation['id'], reason='connect_failed')
            except BudgetError:
                billed = True
                try:
                    gate.unknown(reservation['id'])
                except BudgetError:
                    pass
            return dict(error='connect_failed', billed=billed, request_id=request_id)
        except httpx.HTTPError:
            try:
                gate.unknown(reservation['id'])
            except BudgetError:
                pass
            return dict(error='request_failed', billed=True, request_id=request_id)
        except Exception:
            if started:
                try:
                    gate.unknown(reservation['id'])
                except BudgetError:
                    pass
            else:
                try:
                    gate.release(reservation['id'], reason='pre_request_failed')
                except BudgetError:
                    pass
            return dict(error='internal', billed=started, request_id=request_id)

    # ---- context for the group prompt ----------------------------------
    def brief(self, account, persona_id, *, group='', now=None):
        account, persona = self._scope(account, persona_id)
        now = float(self.clock() if now is None else now)
        settings = self.settings()
        try:
            live = self.world.snapshot(account, persona, group=group, use_slices=True, now=now)
            with self.store.connect() as db:
                state = self._state_row(db, account, persona, now)
                unread = db.execute('SELECT count(*) FROM world_notes WHERE bot_account=? '
                                    'AND persona_id=? AND read_at=0',
                                    (account, persona)).fetchone()[0]
                latest = db.execute('SELECT content FROM world_notes WHERE bot_account=? '
                                    'AND persona_id=? AND read_at=0 '
                                    'ORDER BY created_at DESC,id DESC LIMIT 1',
                                    (account, persona)).fetchone()
        except (sqlite3.Error, OSError, ValueError):
            return {}
        weather = self.world._weather(now)
        return dict(settings=settings, live=live, state=state, weather=weather,
                    unread=int(unread), latest_note=(latest['content'] if latest else ''))

    @staticmethod
    def describe_brief(brief, *, reading=False, max_len=140):
        """Compact structured world_context v2 (<=140 normal, <=220 on WORLD_INTENT)."""
        if not brief:
            return ''
        live = brief.get('live') or {}
        if not live and brief.get('row'):
            live = dict(character=brief['row'], stats=brief['row'], recent_logs=[])
        return describe_world_context_v2(
            live,
            autonomy_state=brief.get('state') or {},
            weather=brief.get('weather') or {},
            unread_notes=int(brief.get('unread') or 0),
            latest_note=str(brief.get('latest_note') or ''),
            max_len=int(max_len or 140),
        )
