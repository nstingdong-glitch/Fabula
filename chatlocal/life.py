"""Bounded self identity, self memory, recent life events, rest and reminders.

The layer is local and read-only from the admin UI. Only the character itself
may rename herself, remember her own decisions or choose to rest; the admin
surface can observe but cannot silently rewrite those records.
"""
import re
import threading
import time
from datetime import datetime
from .life_schedule import TZ_SHANGHAI

SELF_KINDS = ('decision', 'experience', 'preference', 'relationship')
SOURCE_LABELS = {
    'message': '群聊消息',
    'reply': '你的回复',
    'memory': '长期记忆',
    'identity': '你的名字',
    'self': '你自己的决定',
    'reminder': '提醒',
}
VISIBILITIES = ('group', 'self', 'global')
LIMITS = dict(name_chars=24, reason_chars=160, memory_chars=300,
              event_chars=400, timeline_items=8, timeline_chars=900,
              reminders=3, rest_minutes=120, history=20)
ADMIN_RENAME_NOTE = '管理员改名'
_CONTROL = re.compile(r'[\x00-\x1f\x7f]+')
_UNSAFE = re.compile(
    r'(?:https?://|www\.|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'
    r'|(?:密码|验证码|身份证|银行卡|手机号|住址)\s*[:：]?\s*\S{4,})',
    re.I,
)


class LifeError(ValueError):
    pass


def clean(value, limit):
    text = _CONTROL.sub(' ', str(value or ''))
    text = re.sub(r'\s+', ' ', text).strip()
    return text[:limit]


def initialize(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS life_identity(
      bot_account TEXT NOT NULL,
      persona_id TEXT NOT NULL,
      name TEXT NOT NULL,
      source TEXT NOT NULL DEFAULT 'persona',
      reason TEXT NOT NULL DEFAULT '',
      revision INTEGER NOT NULL DEFAULT 1,
      updated REAL NOT NULL,
      PRIMARY KEY(bot_account,persona_id));
    CREATE TABLE IF NOT EXISTS life_identity_history(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      bot_account TEXT NOT NULL,
      persona_id TEXT NOT NULL,
      name TEXT NOT NULL,
      previous TEXT NOT NULL DEFAULT '',
      source TEXT NOT NULL DEFAULT 'self',
      reason TEXT NOT NULL DEFAULT '',
      at REAL NOT NULL);
    CREATE INDEX IF NOT EXISTS life_identity_history_scope
      ON life_identity_history(bot_account,persona_id,id DESC);
    CREATE TABLE IF NOT EXISTS life_self_memories(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      bot_account TEXT NOT NULL,
      persona_id TEXT NOT NULL,
      kind TEXT NOT NULL,
      summary TEXT NOT NULL,
      conversation_id TEXT NOT NULL DEFAULT '',
      source_id TEXT NOT NULL DEFAULT '',
      created REAL NOT NULL,
      updated REAL NOT NULL,
      valid INTEGER NOT NULL DEFAULT 1);
    CREATE INDEX IF NOT EXISTS life_self_memory_scope
      ON life_self_memories(bot_account,persona_id,valid,id DESC);
    CREATE TABLE IF NOT EXISTS life_events(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      bot_account TEXT NOT NULL,
      persona_id TEXT NOT NULL,
      conversation_id TEXT NOT NULL DEFAULT '',
      source TEXT NOT NULL,
      kind TEXT NOT NULL,
      summary TEXT NOT NULL,
      ref TEXT NOT NULL DEFAULT '',
      visibility TEXT NOT NULL DEFAULT 'group',
      event_key TEXT,
      at REAL NOT NULL);
    CREATE INDEX IF NOT EXISTS life_event_scope
      ON life_events(bot_account,persona_id,conversation_id,at DESC,id DESC);
    CREATE INDEX IF NOT EXISTS life_event_global
      ON life_events(bot_account,persona_id,visibility,at DESC,id DESC);
    CREATE UNIQUE INDEX IF NOT EXISTS life_event_key
      ON life_events(bot_account,event_key);
    CREATE TABLE IF NOT EXISTS life_state(
      bot_account TEXT NOT NULL,
      persona_id TEXT NOT NULL,
      conversation_id TEXT NOT NULL,
      rest_until REAL NOT NULL DEFAULT 0,
      updated REAL NOT NULL,
      PRIMARY KEY(bot_account,persona_id,conversation_id));
    CREATE TABLE IF NOT EXISTS life_reminders(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      bot_account TEXT NOT NULL,
      persona_id TEXT NOT NULL,
      conversation_id TEXT NOT NULL,
      text TEXT NOT NULL,
      due_at REAL NOT NULL,
      state TEXT NOT NULL DEFAULT 'pending',
      created REAL NOT NULL,
      fired_at REAL NOT NULL DEFAULT 0);
    CREATE INDEX IF NOT EXISTS life_reminder_due
      ON life_reminders(state,due_at,id);
    ''')
    from .life_schedule import initialize as initialize_slices
    initialize_slices(db)


def persona_name(prompt, fallback='未命名'):
    from .persona_identity import name_from_prompt
    return name_from_prompt(prompt, fallback)


def _valid_name(value):
    text = clean(value, LIMITS['name_chars'] + 1).strip('"\'“”‘’「」')
    if not text or len(text) > LIMITS['name_chars'] or _UNSAFE.search(text):
        return ''
    return text


def _label(source):
    return SOURCE_LABELS.get(str(source or ''), str(source or '经历'))


def _clock_text(ts):
    try:
        value = datetime.fromtimestamp(float(ts), TZ_SHANGHAI)
    except (OSError, OverflowError, ValueError):
        return '—'
    today = datetime.now(TZ_SHANGHAI).date()
    return value.strftime('%H:%M') if value.date() == today else value.strftime('%m-%d %H:%M')


class Life:
    def __init__(self, store, *, clock=time.time):
        self.store = store
        self.clock = clock
        self.lock = threading.RLock()

    def ensure_today_slices(self, account, persona_id, *, default_name='', now=None,
                            persona_text='', shared=False):
        from .life_schedule import ensure
        return ensure(self, account, persona_id, default_name=default_name, now=now,
                      persona_text=persona_text, shared=shared)

    def note_daily_slice_activity(self, account, persona_id, action, *, event_key,
                                  now=None, rest_until=None, persona_text='', shared=False):
        from .life_schedule import note
        return note(self, account, persona_id, action, event_key=event_key, now=now,
                    rest_until=rest_until, persona_text=persona_text, shared=shared)

    @staticmethod
    def _scope(account, persona_id):
        return str(account or '')[:64], str(persona_id or 'custom')[:160]

    def ensure_identity(self, account, persona_id, default_name=''):
        account, persona = self._scope(account, persona_id)
        with self.lock, self.store.connect() as db:
            row = db.execute('SELECT * FROM life_identity WHERE bot_account=? AND persona_id=?',
                             (account, persona)).fetchone()
            if row:
                return dict(row)
            name = _valid_name(default_name) or '未命名'
            now = float(self.clock())
            db.execute('INSERT INTO life_identity(bot_account,persona_id,name,source,reason,revision,updated) '
                       'VALUES(?,?,?,?,?,?,?)', (account, persona, name, 'persona', '', 1, now))
            db.execute('INSERT INTO life_identity_history(bot_account,persona_id,name,previous,source,reason,at) '
                       'VALUES(?,?,?,?,?,?,?)', (account, persona, name, '', 'persona', '', now))
            return dict(bot_account=account, persona_id=persona, name=name, source='persona',
                        reason='', revision=1, updated=now)

    def rename(self, account, persona_id, name, reason='', *, default_name=''):
        account, persona = self._scope(account, persona_id)
        value = _valid_name(name)
        if not value:
            raise LifeError('名字需为 1–24 个字符，且不能包含网址、联系方式或换行。')
        note = clean(reason, LIMITS['reason_chars'])
        now = float(self.clock())
        with self.lock, self.store.connect() as db:
            row = db.execute('SELECT * FROM life_identity WHERE bot_account=? AND persona_id=?',
                             (account, persona)).fetchone()
            if row is None:
                base = _valid_name(default_name) or '未命名'
                db.execute('INSERT INTO life_identity(bot_account,persona_id,name,source,reason,revision,updated) '
                           'VALUES(?,?,?,?,?,?,?)', (account, persona, base, 'persona', '', 1, now))
                db.execute('INSERT INTO life_identity_history(bot_account,persona_id,name,previous,source,reason,at) '
                           'VALUES(?,?,?,?,?,?,?)', (account, persona, base, '', 'persona', '', now))
                row = db.execute('SELECT * FROM life_identity WHERE bot_account=? AND persona_id=?',
                                 (account, persona)).fetchone()
            previous = row['name']
            if previous == value:
                return dict(saved=False, name=value, previous=previous,
                            revision=int(row['revision']), message='这已经是你现在的名字。')
            revision = int(row['revision']) + 1
            db.execute('UPDATE life_identity SET name=?,source=?,reason=?,revision=?,updated=? '
                       'WHERE bot_account=? AND persona_id=?',
                       (value, 'self', note, revision, now, account, persona))
            db.execute('INSERT INTO life_identity_history(bot_account,persona_id,name,previous,source,reason,at) '
                       'VALUES(?,?,?,?,?,?,?)', (account, persona, value, previous, 'self', note, now))
            summary = '我给自己取名为“' + value + '”。' + ('原因：' + note if note else '')
            self._add_self_memory(db, account, persona, 'decision', summary, '', '', now)
            self._insert_event(db, account, persona, conversation_id='', source='identity',
                               kind='renamed', summary='把名字从“' + previous + '”改为“' + value + '”',
                               visibility='global', event_key='identity:%s:%s:%s' % (account, persona, revision),
                               at=now)
        return dict(saved=True, name=value, previous=previous, revision=revision,
                    message='已把你的名字更新为“' + value + '”；之后会以这个名字继续。')

    def rename_persona(self, persona_id, name, reason=''):
        """Apply an administrator card rename to every identity row of this persona."""
        persona = self._scope('', persona_id)[1]
        value = _valid_name(name)
        if not value:
            raise LifeError('名字需为 1–24 个字符，且不能包含网址、联系方式或换行。')
        note = clean(reason, LIMITS['reason_chars'])
        note = clean(ADMIN_RENAME_NOTE + (('：' + note) if note else ''), LIMITS['reason_chars'])
        now = float(self.clock())
        changed = 0
        with self.lock, self.store.connect() as db:
            rows = db.execute('SELECT * FROM life_identity WHERE persona_id=?', (persona,)).fetchall()
            for row in rows:
                previous = row['name']
                if previous == value and row['source'] == 'persona':
                    continue
                revision = int(row['revision']) + 1
                db.execute('UPDATE life_identity SET name=?,source=?,reason=?,revision=?,updated=? '
                           'WHERE bot_account=? AND persona_id=?',
                           (value, 'persona', note, revision, now, row['bot_account'], persona))
                db.execute('INSERT INTO life_identity_history(bot_account,persona_id,name,previous,source,reason,at) '
                           'VALUES(?,?,?,?,?,?,?)',
                           (row['bot_account'], persona, value, previous, 'persona', note, now))
                changed += 1
        from .persona_identity import invalidate
        invalidate()
        return changed

    def identity(self, account, persona_id, default_name='', *, shared=False):
        account, persona = self._scope(account, persona_id)
        with self.lock, self.store.connect() as db:
            if shared:
                own=db.execute("SELECT * FROM life_identity WHERE bot_account=? AND source='self' ORDER BY updated DESC LIMIT 1",(account,)).fetchone()
                if own:return dict(own)
            row = db.execute('SELECT * FROM life_identity WHERE bot_account=? AND persona_id=?',
                             (account, persona)).fetchone()
            if row:
                # A card-derived name follows persona edits; an explicit
                # self-chosen name (source='self') is never overwritten here.
                value=_valid_name(default_name)
                if (row['source']!='self' and value and value!=row['name']
                        and not str(row['reason'] or '').startswith(ADMIN_RENAME_NOTE)):
                    now=float(self.clock())
                    db.execute('UPDATE life_identity SET name=?,source=?,revision=revision+1,updated=? '
                               'WHERE bot_account=? AND persona_id=?',
                               (value,'persona',now,account,persona))
                    row=db.execute('SELECT * FROM life_identity WHERE bot_account=? AND persona_id=?',
                                   (account,persona)).fetchone()
                return dict(row)
        return self.ensure_identity(account, persona, default_name)

    def identity_history(self, account, persona_id):
        account, persona = self._scope(account, persona_id)
        with self.lock, self.store.connect() as db:
            rows = db.execute('SELECT * FROM life_identity_history WHERE bot_account=? AND persona_id=? '
                              'ORDER BY id DESC LIMIT ?', (account, persona, LIMITS['history'])).fetchall()
        return [dict(row) for row in rows]

    def add_self_memory(self, account, persona_id, kind, summary, *,
                        conversation_id='', source_id='', default_name=''):
        account, persona = self._scope(account, persona_id)
        kind = str(kind or '').strip()
        if kind not in SELF_KINDS:
            raise LifeError('自我记忆类型必须是 decision、experience、preference 或 relationship。')
        text = clean(summary, LIMITS['memory_chars'])
        if not text:
            raise LifeError('自我记忆不能为空。')
        now = float(self.clock())
        with self.lock, self.store.connect() as db:
            row = db.execute('SELECT * FROM life_identity WHERE bot_account=? AND persona_id=?',
                             (account, persona)).fetchone()
            if row is None:
                base = _valid_name(default_name) or '未命名'
                db.execute('INSERT INTO life_identity(bot_account,persona_id,name,source,reason,revision,updated) '
                           'VALUES(?,?,?,?,?,?,?)', (account, persona, base, 'persona', '', 1, now))
                db.execute('INSERT INTO life_identity_history(bot_account,persona_id,name,previous,source,reason,at) '
                           'VALUES(?,?,?,?,?,?,?)', (account, persona, base, '', 'persona', '', now))
            item_id = self._add_self_memory(db, account, persona, kind, text,
                                            str(conversation_id or ''), str(source_id or ''), now)
            self._insert_event(db, account, persona, conversation_id='', source='self', kind='memory',
                               summary=text, visibility='global',
                               event_key='self-memory:%s:%s:%s' % (account, persona, item_id), at=now)
        return dict(saved=True, id=item_id, kind=kind, summary=text,
                    message='已记入你自己的长期记忆。')

    @staticmethod
    def _add_self_memory(db, account, persona, kind, summary, conversation_id, source_id, at):
        cursor = db.execute('INSERT INTO life_self_memories(bot_account,persona_id,kind,summary,'
                            'conversation_id,source_id,created,updated,valid) VALUES(?,?,?,?,?,?,?,?,1)',
                            (account, persona, kind, summary, conversation_id, source_id, at, at))
        return cursor.lastrowid

    def update_self_memory(self, account, persona_id, memory_id, summary=None, *, delete=False, shared=False):
        account, persona = self._scope(account, persona_id)
        try:
            memory_id = int(memory_id)
        except (TypeError, ValueError):
            raise LifeError('自我记忆编号无效。') from None
        text = clean(summary, LIMITS['memory_chars'])
        if not delete and not text:
            raise LifeError('修正后的自我记忆不能为空。')
        now = float(self.clock())
        with self.lock, self.store.connect() as db:
            row = db.execute('SELECT * FROM life_self_memories WHERE id=? AND bot_account=?'+('' if shared else ' AND persona_id=?'),
                             (memory_id,account) if shared else (memory_id, account, persona)).fetchone()
            if row is None:
                raise LifeError('这条自我记忆不存在或已撤回。')
            if delete:
                db.execute('UPDATE life_self_memories SET valid=0,updated=? WHERE id=?', (now, memory_id))
                summary_text = '撤回自我记忆：' + row['summary']
                kind = 'memory_delete'
            else:
                db.execute('UPDATE life_self_memories SET summary=?,updated=?,valid=1 WHERE id=?',
                           (text, now, memory_id))
                summary_text = '修正自我记忆 #' + str(memory_id) + '：' + text
                kind = 'memory_edit'
            self._insert_event(db, account, persona, conversation_id='', source='self', kind=kind,
                               summary=summary_text, visibility='global',
                               event_key='self-memory-%s:%s:%s:%s' % (kind, account, persona, now), at=now)
        return dict(saved=True, id=memory_id, deleted=bool(delete),
                    summary='' if delete else text,
                    message=('已撤回这条自我记忆。' if delete else '已修正这条自我记忆。'))

    def self_memories(self, account, persona_id, limit=5, *, query='', shared=False):
        account, persona = self._scope(account, persona_id)
        with self.lock, self.store.connect() as db:
            rows = list(db.execute('SELECT * FROM life_self_memories WHERE bot_account=? '+('' if shared else 'AND persona_id=? ')+
                              'AND valid=1 ORDER BY id DESC LIMIT 200',
                              (account,) if shared else (account,persona)).fetchall())
            from .personal_growth import _grams
            terms=sorted(_grams(query))[:16]
            if terms:
                older=db.execute('SELECT * FROM life_self_memories WHERE bot_account=? '+('' if shared else 'AND persona_id=? ')+
                                 'AND valid=1 AND ('+' OR '.join('instr(summary,?)>0' for _ in terms)+') ORDER BY updated DESC LIMIT 64',
                                 (*( (account,) if shared else (account,persona)),*terms)).fetchall()
                rows=list({row['id']:row for row in [*rows,*older]}.values())
        from .personal_growth import _grams
        grams=_grams(query)
        rows=sorted(rows,key=lambda row:(len(grams & _grams(row['summary']))*3+
                    int(row['kind'] in ('preference','decision')),row['updated']),reverse=True)
        return [dict(row) for row in rows[:max(1,int(limit))]]

    def record(self, account, persona_id, *, conversation_id='', source, kind,
               summary, ref='', visibility='group', event_key='', at=None):
        account, persona = self._scope(account, persona_id)
        if visibility not in VISIBILITIES:
            visibility = 'group'
        with self.lock, self.store.connect() as db:
            return self._insert_event(db, account, persona, conversation_id=conversation_id,
                                      source=source, kind=kind, summary=summary, ref=ref,
                                      visibility=visibility, event_key=event_key, at=at)

    def _insert_event(self, db, account, persona, *, conversation_id='', source, kind,
                      summary, ref='', visibility='group', event_key='', at=None):
        text = clean(summary, LIMITS['event_chars'])
        if not text:
            return None
        now = float(self.clock() if at is None else at)
        key = str(event_key or '') or None
        cursor = db.execute('INSERT OR IGNORE INTO life_events(bot_account,persona_id,conversation_id,'
                            'source,kind,summary,ref,visibility,event_key,at) VALUES(?,?,?,?,?,?,?,?,?,?)',
                            (account, persona, str(conversation_id or ''), str(source or 'event'),
                             str(kind or 'event'), text, str(ref or ''), visibility, key, now))
        if not cursor.rowcount:
            return None
        db.execute('DELETE FROM life_events WHERE bot_account=? AND persona_id=? AND id NOT IN '
                   '(SELECT id FROM life_events WHERE bot_account=? AND persona_id=? '
                   'ORDER BY at DESC,id DESC LIMIT 1000)',
                   (account, persona, account, persona))
        return cursor.lastrowid

    def recent(self, account, persona_id, *, conversation_id='', limit=8, exclude_kinds=(), exclude_memory=False):
        account, persona = self._scope(account, persona_id)
        limit = max(1, min(50, int(limit)))
        with self.lock, self.store.connect() as db:
            where='bot_account=? AND persona_id=?'
            params=[account,persona]
            if conversation_id:
                where+=" AND (conversation_id=? OR visibility='global')"
                params.append(str(conversation_id))
            if exclude_kinds:
                where+=' AND kind NOT IN ('+','.join('?' for _ in exclude_kinds)+')'
                params.extend(exclude_kinds)
            if exclude_memory:
                where += " AND source<>'memory'"
            rows = db.execute('SELECT * FROM life_events WHERE '+where+
                              ' ORDER BY at DESC,id DESC LIMIT ?',(*params,limit)).fetchall()
        return [dict(row) for row in rows]

    def prompt_events(self, account, persona_id, *, conversation_id='', limit=8, exclude_kinds=()):
        # The timeline is an audit of memory actions. Current facts are
        # retrieved separately with their applicable revision and scope.
        rows = self.recent(account, persona_id, conversation_id=conversation_id,
                           limit=limit,exclude_kinds=exclude_kinds,exclude_memory=True)
        lines, used = [], 0
        for row in reversed(rows):
            line = '%s · %s：%s' % (_clock_text(row['at']), _label(row['source']), row['summary'])
            if used + len(line) > LIMITS['timeline_chars']:
                continue
            lines.append(line)
            used += len(line)
        return lines

    def rest_until(self, account, persona_id, conversation_id):
        account, persona = self._scope(account, persona_id)
        with self.lock, self.store.connect() as db:
            row = db.execute('SELECT rest_until FROM life_state WHERE bot_account=? AND persona_id=? '
                             'AND conversation_id=?', (account, persona, str(conversation_id))).fetchone()
        return float(row[0] or 0) if row else 0.0

    def rest_active(self, account, persona_id, conversation_id):
        return self.rest_until(account, persona_id, conversation_id) > float(self.clock())

    def set_rest(self, account, persona_id, conversation_id, minutes, reason=''):
        account, persona = self._scope(account, persona_id)
        conversation = str(conversation_id)
        try:
            minutes = int(minutes)
        except (TypeError, ValueError):
            raise LifeError('休息时长必须是整数分钟。') from None
        if minutes != 0 and not 5 <= minutes <= LIMITS['rest_minutes']:
            raise LifeError('休息时长需为 5–%d 分钟；填 0 可取消。' % LIMITS['rest_minutes'])
        note = clean(reason, LIMITS['reason_chars'])
        now = float(self.clock())
        until = 0.0 if minutes == 0 else now + minutes * 60
        with self.lock, self.store.connect() as db:
            db.execute('INSERT INTO life_state(bot_account,persona_id,conversation_id,rest_until,updated) '
                       'VALUES(?,?,?,?,?) ON CONFLICT(bot_account,persona_id,conversation_id) '
                       'DO UPDATE SET rest_until=excluded.rest_until,updated=excluded.updated',
                       (account, persona, conversation, until, now))
            summary = ('取消休息，恢复主动接话' if minutes == 0 else
                       '决定休息到 ' + _clock_text(until) + ('（' + note + '）' if note else '') +
                       '，期间不主动发起话题')
            self._insert_event(db, account, persona, conversation_id=conversation, source='self',
                               kind='rest', summary=summary, visibility='group',
                               event_key='rest:%s:%s:%s' % (account, persona, now), at=now)
        return dict(saved=True, rest_until=until, minutes=minutes,
                    message=('已取消休息。' if minutes == 0 else
                             '已休息到 ' + _clock_text(until) + '；期间仍可正常回应，只是不主动起话题。'))

    def add_reminder(self, account, persona_id, conversation_id, text, minutes):
        account, persona = self._scope(account, persona_id)
        body = clean(text, 200)
        if not body:
            raise LifeError('提醒内容不能为空。')
        try:
            minutes = int(minutes)
        except (TypeError, ValueError):
            raise LifeError('提醒时间必须是整数分钟。') from None
        if not 5 <= minutes <= 1440:
            raise LifeError('提醒时间需为 5–1440 分钟。')
        now = float(self.clock())
        due = now + minutes * 60
        with self.lock, self.store.connect() as db:
            pending = db.execute("SELECT COUNT(*) FROM life_reminders WHERE bot_account=? AND persona_id=? "
                                 "AND conversation_id=? AND state='pending'",
                                 (account, persona, str(conversation_id))).fetchone()[0]
            if pending >= LIMITS['reminders']:
                raise LifeError('当前会话已有 %d 条待提醒；请等触发后再设新的。' % LIMITS['reminders'])
            cursor = db.execute('INSERT INTO life_reminders(bot_account,persona_id,conversation_id,text,due_at,'
                                'state,created,fired_at) VALUES(?,?,?,?,?,?,?,0)',
                                (account, persona, str(conversation_id), body, due, 'pending', now))
            reminder_id = cursor.lastrowid
            self._insert_event(db, account, persona, conversation_id=str(conversation_id),
                               source='reminder', kind='set',
                               summary='提醒：' + body + '（' + _clock_text(due) + '）',
                               visibility='group',
                               event_key='reminder:%s:%s:%s' % (account, persona, reminder_id), at=now)
        return dict(saved=True, id=reminder_id, due_at=due, text=body,
                    message='已记下提醒：' + body + '；到 ' + _clock_text(due) + ' 会主动想起。')

    def due_reminders(self, account, persona_id, conversation_id, *, limit=3):
        account, persona = self._scope(account, persona_id)
        now = float(self.clock())
        with self.lock, self.store.connect() as db:
            rows = db.execute("SELECT * FROM life_reminders WHERE bot_account=? AND persona_id=? "
                              "AND conversation_id=? AND state='pending' AND due_at<=? "
                              'ORDER BY due_at,id LIMIT ?',
                              (account, persona, str(conversation_id), now, max(1, int(limit)))).fetchall()
            result = []
            for row in rows:
                db.execute("UPDATE life_reminders SET state='fired',fired_at=? WHERE id=?", (now, row['id']))
                self._insert_event(db, account, persona, conversation_id=str(conversation_id),
                                   source='reminder', kind='fired', summary=row['text'],
                                   visibility='group',
                                   event_key='reminder:%s:%s:%s:fired' % (account, persona, row['id']),
                                   at=now)
                result.append(dict(row))
        return result

    def pending_reminders(self, account, persona_id, conversation_id):
        account, persona = self._scope(account, persona_id)
        with self.lock, self.store.connect() as db:
            rows = db.execute("SELECT * FROM life_reminders WHERE bot_account=? AND persona_id=? "
                              "AND conversation_id=? AND state='pending' ORDER BY due_at,id",
                              (account, persona, str(conversation_id))).fetchall()
        return [dict(row) for row in rows]

    def view(self, account, persona_id, default_name='', *, group=None, limit=50, shared=False):
        account, persona = self._scope(account, persona_id)
        if not account:
            return dict(identity=None, history=[], self_memories=[], events=[], rest=None,
                        reminders=[], groups=[], note='控制器尚未连接，暂时没有她的生活记录。')
        identity = self.identity(account, persona, default_name,shared=shared)
        history = self.identity_history(account, persona)
        memories = self.self_memories(account, persona, limit=8,shared=shared)
        events = self.recent(account, persona, conversation_id=str(group or ''),
                             limit=max(1, min(100, int(limit))))
        rest = None
        reminders = []
        if group:
            until = self.rest_until(account, persona, group)
            rest = dict(until=until, active=until > float(self.clock()),
                        text=('休息中，到 ' + _clock_text(until) if until > float(self.clock()) else '未休息'))
            reminders = self.pending_reminders(account, persona, group)
        groups = sorted({row['conversation_id'] for row in self.recent(account, persona, limit=200)
                         if row['conversation_id']})
        return dict(identity=identity, history=history, self_memories=memories, events=events,
                    rest=rest, reminders=reminders, groups=groups,
                    note='她的名字、自我记忆、休息和提醒由她自己决定；这里只读展示，管理页面不能代改。')
