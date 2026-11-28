"""Persistent self style, grounded feedback, and bounded reflective learning.

State belongs to the bot and authorized conversation, not a persona preset.
Only acknowledged model replies enter the journal. Reflections create
revisable style hypotheses, never permissions or facts about other people.
"""
import hashlib
import json
import math
import re
import sqlite3
import threading
import time

from .growth_diagnostics import describe, failure, GrowthFailure
from . import growth_evidence

KINDS = ('style', 'preference', 'interaction', 'interest')
# No-feedback reflection is a low-frequency batch over genuinely new material.
# Real feedback, manual reviews and explicit changes remain immediate triggers.
LIMITS = dict(batch=12, min_exchanges=40, interval=21600, retry=900,
              input_chars=12000, output_tokens=1200, context_chars=1400)
FEEDBACK = re.compile(r'谢谢|感谢|好棒|喜欢.{0,8}(?:说|聊|语气|风格)|说得|说话|自然|人机|复读|重复|'
                      r'复述|机械|生硬|敷衍|不像真人|别.{0,8}(?:说|叫|问)|不要.{0,8}(?:说|叫|问)|不喜欢|讨厌|误会|不是这个意思|纠正|改一下')
STYLE_FEEDBACK = re.compile(r'语气|风格|自然|人机|复读|重复|复述|机械|生硬|敷衍|不像真人|反问|啰嗦|口吻|温柔|体贴')
STYLE_META = re.compile(
    r'(?:什么|啥|是不是|算不算|有没有|所谓|定义|标准|含义|意思|概念|指).{0,12}'
    r'(?:人机感|语言规范|风格|自然|语气|口吻)|'
    r'(?:人机感|语言规范|风格|自然|语气|口吻).{0,12}(?:是什么|什么意思|指什么|怎么定义|怎么理解|算不算|标准|定义|含义|意思|这个词|这种说法|这个概念|这回事|怎么样|怎么看|如何看)|'
    r'(?:提到|说到|谈起|讨论|解释|研究|分析|理解|区分|评价).{0,10}(?:人机感|语言规范|风格)|'
    r'(?:人机感|语言规范|风格).{0,8}(?:的)?(?:机制|原理|方法|方式|技巧|策略)')
STYLE_NEGATIVE = re.compile(r'复述|复读|重复|机械|生硬|敷衍|人机|不像真人|反问|啰嗦|不喜欢|讨厌|纠正|不自然|尴尬|出戏|模板|客服')
STYLE_WEAK_NEGATIVE = re.compile(r'不要|别|改一下|有点|太')
STYLE_POSITIVE = re.compile(r'自然|舒服|喜欢|温柔|体贴|可爱|好棒|真棒|辛苦|谢谢|可以|不错|挺好|具体|真诚')
UNSAFE = re.compile(r'https?://|www\.|sk-[a-z0-9_-]{6,}|\b[0-9]{5,}\b|'
                    r'[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?:密码|验证码|密钥)\s*[:：]', re.I)


def feedback_signal(text, *, attributed=False):
    """Whether a message evaluates the bot's reply, and in which direction.

    Discussing a term such as 人机感, quoting a norm, or asking what a phrase
    means is not evidence that the bot's expression was praised or corrected.
    """
    body = str(text or '').strip()[:800]
    if not body or not FEEDBACK.search(body):
        return None
    if STYLE_META.search(body):
        return dict(category='general', direction='neutral', subject='meta')
    plain = re.sub(r'“[^”]*”|「[^」]*」|『[^』]*』|"[^"\n]*"', '', body)
    if not plain.strip():
        return dict(category='general', direction='neutral', subject='quoted')
    target = bool(re.search(r'你|您|刚才|这条|那条|这句|那句|回复|回答|说话|语气|口吻|风格|表达', plain))
    if STYLE_FEEDBACK.search(plain) and (target or attributed):
        direction = ('correct' if STYLE_NEGATIVE.search(plain) else
                     'praise' if STYLE_POSITIVE.search(plain) else
                     'correct' if STYLE_WEAK_NEGATIVE.search(plain) else 'neutral')
        return dict(category='style', direction=direction, subject='bot_reply')
    return dict(category='general', direction='neutral', subject='general')


def _backfill_feedback(db):
    """Reclassify feedback stored before direction/subject existed.

    The text is never changed; only derived metadata is refreshed. Rows that
    already carry a non-neutral direction or a non-general subject are left
    alone, so this is safe to run on every start.
    """
    for row in db.execute("SELECT id,text FROM growth_feedback "
                          "WHERE coalesce(direction,'neutral')='neutral' "
                          "AND coalesce(subject,'general')='general'"):
        signal = feedback_signal(row['text'], attributed=True)
        if signal:
            db.execute('UPDATE growth_feedback SET category=?,direction=?,subject=? WHERE id=?',
                       (signal['category'], signal['direction'], signal['subject'], row['id']))


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def initialize(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS growth_exchanges(
      id INTEGER PRIMARY KEY,bot TEXT NOT NULL,group_id TEXT NOT NULL,
      turn_id TEXT NOT NULL,speaker TEXT NOT NULL,incoming TEXT NOT NULL,
      reply TEXT NOT NULL,persona TEXT NOT NULL DEFAULT '',created REAL NOT NULL,
      UNIQUE(bot,group_id,turn_id));
    CREATE TABLE IF NOT EXISTS growth_reply_refs(
      bot TEXT NOT NULL,group_id TEXT NOT NULL,reply_id TEXT NOT NULL,
      exchange_id INTEGER NOT NULL,PRIMARY KEY(bot,group_id,reply_id));
    CREATE TABLE IF NOT EXISTS growth_feedback(
      id INTEGER PRIMARY KEY,bot TEXT NOT NULL,group_id TEXT NOT NULL,
      source_id TEXT NOT NULL,exchange_id INTEGER NOT NULL,text TEXT NOT NULL,
      attribution TEXT NOT NULL,created REAL NOT NULL,UNIQUE(bot,group_id,source_id));
    CREATE TABLE IF NOT EXISTS growth_insights(
      id INTEGER PRIMARY KEY,bot TEXT NOT NULL,group_id TEXT NOT NULL,
      kind TEXT NOT NULL,summary TEXT NOT NULL,confidence REAL NOT NULL DEFAULT .4,
      evidence TEXT NOT NULL DEFAULT '[]',origin TEXT NOT NULL DEFAULT 'reflection',
      active INTEGER NOT NULL DEFAULT 1,revision INTEGER NOT NULL DEFAULT 1,
      created REAL NOT NULL,updated REAL NOT NULL,UNIQUE(bot,group_id,kind,summary));
    CREATE TABLE IF NOT EXISTS growth_state(
      bot TEXT NOT NULL,group_id TEXT NOT NULL,last_exchange INTEGER NOT NULL DEFAULT 0,
      last_feedback INTEGER NOT NULL DEFAULT 0,last_reflection REAL NOT NULL DEFAULT 0,
      retry_at REAL NOT NULL DEFAULT 0,revision INTEGER NOT NULL DEFAULT 0,
      PRIMARY KEY(bot,group_id));
    CREATE TABLE IF NOT EXISTS growth_runs(
      id INTEGER PRIMARY KEY,bot TEXT NOT NULL,group_id TEXT NOT NULL,state TEXT NOT NULL,
      exchange_ids TEXT NOT NULL DEFAULT '[]',feedback_ids TEXT NOT NULL DEFAULT '[]',
      insight_ids TEXT NOT NULL DEFAULT '[]',usage TEXT NOT NULL DEFAULT '{}',
      error TEXT NOT NULL DEFAULT '',created REAL NOT NULL);
    CREATE INDEX IF NOT EXISTS growth_exchange_scope ON growth_exchanges(bot,group_id,id);
    CREATE INDEX IF NOT EXISTS growth_feedback_scope ON growth_feedback(bot,group_id,id);
    CREATE INDEX IF NOT EXISTS growth_insight_scope ON growth_insights(bot,group_id,active);
    CREATE TABLE IF NOT EXISTS growth_memory_scopes(
      bot TEXT NOT NULL,source TEXT NOT NULL,conversation_id TEXT NOT NULL,
      PRIMARY KEY(bot,source));
    ''')
    columns = {row[1] for row in db.execute('PRAGMA table_info(growth_runs)')}
    for name, definition in (('error_stage', "TEXT NOT NULL DEFAULT ''"),
                             ('error_type', "TEXT NOT NULL DEFAULT ''"),
                             ('http_status', 'INTEGER NOT NULL DEFAULT 0'),
                             ('usage_state', "TEXT NOT NULL DEFAULT ''")):
        if name not in columns:
            db.execute('ALTER TABLE growth_runs ADD COLUMN ' + name + ' ' + definition)
    growth_evidence.initialize(db)
    db.execute('''CREATE TABLE IF NOT EXISTS growth_review_submissions(
      bot TEXT NOT NULL, group_id TEXT NOT NULL, submission_id TEXT NOT NULL,
      signature TEXT NOT NULL, review_id INTEGER NOT NULL REFERENCES growth_reviews(id) ON DELETE CASCADE,
      PRIMARY KEY(bot,group_id,submission_id))''')
    _backfill_feedback(db)


def _grams(text):
    text=''.join(c for c in str(text or '').casefold() if c.isalnum())
    return {text[i:i+2] for i in range(max(0,len(text)-1))}


class PersonalGrowth:
    def __init__(self, store, *, clock=time.time, allowed=None, provider=None, limits=None,
                 on_reflection=None, availability=None, persona=None):
        self.store,self.clock=store,clock
        self.allowed=allowed or (lambda bot,group:False)
        self.provider=provider
        self.on_reflection=on_reflection
        self.availability=availability
        self.persona=persona
        self._running=set()
        self._worker_failures={}
        self._lock=threading.Lock()
        self.limits=dict(LIMITS,**(limits or {}))
        with store.connect() as db:initialize(db)

    def record_reply(self, bot, group, turn_id, speaker, incoming, segments, *, persona='', origin='model', at=None):
        if (origin!='model' or not str(group).isdigit() or not self.allowed(bot,group)):
            return None
        delivered=[s for s in segments if s.get('state')=='sent' and s.get('text')]
        if not delivered:return None
        text=' '.join(str(s['text']).strip() for s in delivered)[:2400]
        with self.store.connect() as db:
            ids = [str(turn_id), *[str(s['message_id']) for s in delivered if s.get('message_id')]]
            if any(db.execute('SELECT 1 FROM growth_invalid_sources WHERE bot=? AND group_id=? AND source_id=?',
                              (bot,group,mid)).fetchone() for mid in ids):return None
            db.execute('INSERT OR IGNORE INTO growth_exchanges(bot,group_id,turn_id,speaker,incoming,reply,persona,created) '
                       'VALUES(?,?,?,?,?,?,?,?)',(bot,group,str(turn_id),str(speaker),str(incoming)[:1200],text,persona,self.clock() if at is None else at))
            row=db.execute('SELECT id FROM growth_exchanges WHERE bot=? AND group_id=? AND turn_id=?',
                           (bot,group,str(turn_id))).fetchone()
            for segment in delivered:
                if segment.get('message_id'):
                    db.execute('INSERT OR IGNORE INTO growth_reply_refs VALUES(?,?,?,?)',
                               (bot,group,str(segment['message_id']),row['id']))
            return row['id']

    def observe_feedback(self, bot, group, speaker, source_id, text, *, reply_ids=(), direct=False):
        if not self.allowed(bot,group) or not FEEDBACK.search(str(text or '')):return None
        with self.store.connect() as db:
            if db.execute('SELECT 1 FROM growth_invalid_sources WHERE bot=? AND group_id=? AND source_id=?',
                          (bot,group,str(source_id))).fetchone():return None
            row=None;attribution='quoted_reply'
            for reply_id in reply_ids:
                row=db.execute('SELECT e.* FROM growth_reply_refs r JOIN growth_exchanges e ON e.id=r.exchange_id '
                               "WHERE r.bot=? AND r.group_id=? AND r.reply_id=? AND e.valid=1 AND e.origin='model'",
                               (bot,group,str(reply_id))).fetchone()
                if row:break
            if row is None and direct:
                # Same interlocutor, short interval, and the newest turn only.
                # A praise word elsewhere in the group is not feedback for us.
                row=db.execute("SELECT * FROM growth_exchanges WHERE bot=? AND group_id=? AND valid=1 AND origin='model' "
                               'ORDER BY id DESC LIMIT 1',(bot,group)).fetchone()
                if row is not None and (row['speaker']!=str(speaker) or self.clock()-row['created']>180):row=None
                attribution='direct_followup'
            if row is None:return None
            signal=feedback_signal(text,attributed=True) or dict(category='general',direction='neutral',subject='general')
            db.execute('INSERT OR IGNORE INTO growth_feedback(bot,group_id,source_id,exchange_id,text,attribution,created,'
                       'category,direction,subject) VALUES(?,?,?,?,?,?,?,?,?,?)',
                       (bot,group,str(source_id),row['id'],str(text)[:800],attribution,self.clock(),
                        signal['category'],signal['direction'],signal['subject']))
            return row['id']

    def invalidate_source(self, bot, group, source_id):
        with self.store.connect() as db:
            growth_evidence.invalidate(db,bot,group,source_id)

    @staticmethod
    def _latest_exchange_review(db, bot, group, exchange_id):
        return db.execute(
            'SELECT * FROM growth_reviews WHERE bot=? AND group_id=? AND exchange_id=? '
            'ORDER BY updated DESC,id DESC LIMIT 1', (bot, group, exchange_id),
        ).fetchone()

    def review_for_reply_ids(self, bot, group, reply_ids):
        ids = tuple(dict.fromkeys(str(mid) for mid in reply_ids if mid))
        if not ids:
            return None
        placeholders = ','.join('?' for _ in ids)
        with self.store.connect() as db:
            rows = db.execute(
                'SELECT e.id FROM growth_reply_refs r JOIN growth_exchanges e ON e.id=r.exchange_id '
                'AND e.bot=r.bot AND e.group_id=r.group_id '
                f"WHERE r.bot=? AND r.group_id=? AND r.reply_id IN ({placeholders}) AND e.valid=1 AND e.origin='model'",
                (bot, group, *ids),
            ).fetchall()
            exchanges = {row['id'] for row in rows}
            if len(rows) != len(ids) or len(exchanges) != 1:
                return None
            exchange_id = exchanges.pop()
            review = self._latest_exchange_review(db, bot, group, exchange_id)
        return dict(exchange_id=exchange_id, review=dict(review) if review else None)

    def review(self, bot, group, *, rating, comment='', preferred_reply='', exchange_id=None,
               insight_id=None, review_id=None, revision=None, active=True, submission_id=None):
        """Local owner evaluation, editable while generation is paused."""
        if rating not in ('helpful','unhelpful','neutral') or type(active) is not bool:
            raise ValueError('请选择有效评价。')
        if (exchange_id is None) == (insight_id is None):raise ValueError('请选择一条回复或风格记忆。')
        if any(value is not None and (type(value) is not int or value<1) for value in (exchange_id,insight_id,review_id)):
            raise ValueError('评价对象编号无效。')
        if (not isinstance(comment,str) or not isinstance(preferred_reply,str) or len(comment)>400
                or len(preferred_reply)>500 or UNSAFE.search(comment+' '+preferred_reply)):
            raise ValueError('评价最多400字，参考回复最多500字，请勿填写私人标识、网址或凭据。')
        comment, preferred_reply = comment.strip(), preferred_reply.strip()
        signature = None
        if submission_id is not None:
            if (review_id is not None or not isinstance(submission_id, str)
                    or not re.fullmatch(r'[a-f0-9]{32}', submission_id)):
                raise ValueError('新评价的提交编号无效。')
            signature = hashlib.sha256(dump([exchange_id, insight_id, rating, comment, preferred_reply, active]).encode()).hexdigest()
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            table='growth_exchanges' if exchange_id is not None else 'growth_insights'
            target=exchange_id if exchange_id is not None else insight_id
            row=db.execute('SELECT * FROM '+table+' WHERE id=? AND bot=? AND group_id=?',(target,bot,group)).fetchone()
            if not row or (exchange_id is not None and (not row['valid'] or row['origin']!='model')):
                raise ValueError('这条评价的来源已撤回或不属于当前群。')
            if submission_id is not None:
                prior = db.execute(
                    'SELECT r.id,s.signature FROM growth_review_submissions s '
                    'JOIN growth_reviews r ON r.id=s.review_id AND r.bot=s.bot AND r.group_id=s.group_id '
                    'WHERE s.bot=? AND s.group_id=? AND s.submission_id=?', (bot, group, submission_id),
                ).fetchone()
                if prior:
                    if prior['signature'] != signature:
                        raise ValueError('这次提交已保存，请刷新后修改评价。')
                    return dict(saved=True, id=prior['id'], revision=1, active=active)
                if exchange_id is not None and self._latest_exchange_review(db, bot, group, exchange_id):
                    raise ValueError('这条回复已有评价，请刷新后修改。')
            now=self.clock()
            if review_id is not None:
                old=db.execute('SELECT * FROM growth_reviews WHERE id=? AND bot=? AND group_id=?',(review_id,bot,group)).fetchone()
                if (not old or old['revision']!=revision or old['exchange_id']!=exchange_id or old['insight_id']!=insight_id):
                    raise ValueError('评价已变化，请刷新后重试。')
                db.execute('UPDATE growth_reviews SET rating=?,comment=?,preferred_reply=?,active=?,revision=revision+1,updated=? WHERE id=?',
                           (rating,comment,preferred_reply,int(active),now,review_id))
            else:
                review_id=db.execute('INSERT INTO growth_reviews(bot,group_id,exchange_id,insight_id,rating,comment,preferred_reply,active,created,updated) '
                                     'VALUES(?,?,?,?,?,?,?,?,?,?)',(bot,group,exchange_id,insight_id,rating,comment,preferred_reply,int(active),now,now)).lastrowid
                if submission_id is not None:
                    db.execute('INSERT INTO growth_review_submissions VALUES(?,?,?,?,?)',
                               (bot, group, submission_id, signature, review_id))
            current=db.execute('SELECT revision FROM growth_reviews WHERE id=?',(review_id,)).fetchone()[0]
            db.execute('INSERT INTO growth_review_changes(review_id,revision) VALUES(?,?)',(review_id,current))
            db.execute('UPDATE growth_state SET revision=revision+1 WHERE bot=? AND group_id=?',(bot,group))
            return dict(saved=True,id=review_id,revision=current,active=active)

    def remember(self, bot, group, kind, summary, *, insight_id=None, retire=False):
        """Self-authored choices are local and revisable, not admin approvals."""
        if not self.allowed(bot,group):raise ValueError('当前来源未允许学习。')
        if kind not in KINDS:raise ValueError('风格记忆类型无效。')
        text=str(summary or '').strip()
        if not retire and (not text or len(text)>240 or UNSAFE.search(text)):
            raise ValueError('请用240字内记录自己的表达偏好，不包含私人标识、网址或凭据。')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            now=self.clock()
            if insight_id is not None:
                row=db.execute('SELECT * FROM growth_insights WHERE id=? AND bot=? AND group_id=?',
                               (int(insight_id),bot,group)).fetchone()
                if row is None:raise ValueError('这条风格记忆不属于当前来源。')
                if not retire and db.execute('SELECT 1 FROM growth_insights WHERE bot=? AND group_id=? '
                                             'AND kind=? AND summary=? AND id<>?',
                                             (bot,group,row['kind'],text,row['id'])).fetchone():
                    raise GrowthFailure('insight_conflict')
                db.execute('UPDATE growth_insights SET summary=?,active=?,origin=\'self\',evidence=\'[]\',revision=revision+1,updated=? WHERE id=?',
                           (row['summary'] if retire else text,0 if retire else 1,now,row['id']))
                item_id=row['id']
            else:
                db.execute('INSERT INTO growth_insights(bot,group_id,kind,summary,confidence,origin,created,updated) '
                           'VALUES(?,?,?,?,.8,\'self\',?,?) ON CONFLICT(bot,group_id,kind,summary) DO UPDATE SET '
                           'active=1,origin=\'self\',evidence=\'[]\',revision=revision+1,updated=excluded.updated',(bot,group,kind,text,now,now))
                item_id=db.execute('SELECT id FROM growth_insights WHERE bot=? AND group_id=? AND kind=? AND summary=?',
                                   (bot,group,kind,text)).fetchone()[0]
            return dict(saved=True,id=item_id,retired=retire)

    def context(self, bot, group, query='', *, limit=6, include_tentative=False):
        if not self.allowed(bot,group):return []
        with self.store.connect() as db:
            rows=[dict(r) for r in db.execute('SELECT * FROM growth_insights WHERE bot=? AND group_id=? AND active=1 '
                                            'ORDER BY confidence DESC,updated DESC LIMIT 100',(bot,group))]
            # Search old summaries too: recency is not the retention policy.
            terms=sorted(_grams(query))[:16]
            if terms:
                matches=db.execute('SELECT * FROM growth_insights WHERE bot=? AND group_id=? AND active=1 AND ('+
                                   ' OR '.join('instr(summary,?)>0' for _ in terms)+
                                   ') ORDER BY confidence DESC,updated DESC LIMIT 64',(bot,group,*terms))
                rows=list({row['id']:row for row in [*rows,*[dict(r) for r in matches]]}.values())
            rows=[r for r in rows if growth_evidence.valid_insight(db,r)
                  and (include_tentative or growth_evidence.usable_insight(db,r))]
        grams=_grams(query)
        def score(row):
            relevant=len(grams & _grams(row['summary']))
            stable=row['origin']=='self' or row['confidence']>=.7
            return (relevant+int(stable)*3, row['confidence'], row['updated'])
        selected=[];used=0
        for row in sorted(rows,key=score,reverse=True):
            if len(selected)>=limit:break
            if used+len(row['summary'])>self.limits['context_chars']:continue
            selected.append({k:row[k] for k in ('id','kind','summary','confidence','origin','revision')})
            used+=len(row['summary'])
        return selected

    def view(self, bot, group):
        now=self.clock()
        with self.store.connect() as db:
            state=db.execute('SELECT * FROM growth_state WHERE bot=? AND group_id=?',(bot,group)).fetchone()
            insights=[dict(r) for r in db.execute('SELECT * FROM growth_insights WHERE bot=? AND group_id=? AND active=1 '
                                                 'ORDER BY confidence DESC,updated DESC LIMIT 30',(bot,group))]
            for item in insights:
                item['source_valid']=growth_evidence.valid_insight(db,item)
                item['usable']=growth_evidence.usable_insight(db,item)
            recent=[dict(r) for r in db.execute("SELECT id,incoming,reply,created FROM growth_exchanges WHERE bot=? AND group_id=? "
                                               "AND valid=1 AND origin='model' ORDER BY id DESC LIMIT 12",(bot,group))]
            reviews=[dict(r) for r in db.execute('SELECT * FROM growth_reviews WHERE bot=? AND group_id=? ORDER BY updated DESC,id DESC LIMIT 30',(bot,group))]
            reviewed = {row['exchange_id'] for row in reviews}
            for exchange in recent:
                if exchange['id'] not in reviewed:
                    existing = self._latest_exchange_review(db, bot, group, exchange['id'])
                    if existing:
                        reviews.append(dict(existing))
            count=db.execute('SELECT count(*) FROM growth_exchanges WHERE bot=? AND group_id=?',(bot,group)).fetchone()[0]
            feedback=db.execute('SELECT count(*) FROM growth_feedback WHERE bot=? AND group_id=?',(bot,group)).fetchone()[0]
            runs=[dict(r) for r in db.execute('SELECT state,error,error_stage,error_type,http_status,usage,usage_state,created '
                                             'FROM growth_runs WHERE bot=? AND group_id=? ORDER BY id DESC LIMIT 8',
                                             (bot,group))]
            pending=db.execute("SELECT count(*) FROM growth_exchanges WHERE bot=? AND group_id=? AND valid=1 AND origin='model' AND id>?",
                               (bot,group,state['last_exchange'] if state else 0)).fetchone()[0]
            pending_feedback=db.execute('SELECT count(*) FROM growth_feedback WHERE bot=? AND group_id=? AND valid=1 AND id>?',
                                        (bot,group,state['last_feedback'] if state else 0)).fetchone()[0]
            pending_reviews=db.execute('SELECT count(DISTINCT r.id) FROM growth_reviews r JOIN growth_review_changes c ON c.review_id=r.id '
                                       'WHERE r.bot=? AND r.group_id=? AND c.id>?',(bot,group,state['last_review'] if state else 0)).fetchone()[0]
            week_start=now-7*86400
            weekly_tokens=0
            for row in db.execute('SELECT usage FROM growth_runs WHERE bot=? AND group_id=? AND created>=?',
                                  (bot,group,week_start)):
                try:value=json.loads(row['usage'] or '{}')
                except (ValueError,TypeError):value={}
                total=value.get('total_tokens') if isinstance(value,dict) else None
                if type(total) is int and total>=0:weekly_tokens+=total
            weekly_feedback=db.execute('SELECT count(*) FROM growth_feedback WHERE bot=? AND group_id=? AND valid=1 AND created>=?',
                                       (bot,group,week_start)).fetchone()[0]
        history=[self._run_view(row) for row in runs]
        last=history[0] if history else None
        with self._lock:
            running=(bot,group) in self._running
            worker_error=self._worker_failures.get((bot,group))
        if worker_error and (not last or worker_error['created']>last['created']):
            last=worker_error
        try:
            condition=(self.availability(bot,group) if self.availability else
                       dict(allowed=bool(self.allowed(bot,group)),code='scope_unavailable'))
        except (ValueError,OSError,sqlite3.Error):
            condition=dict(allowed=False,code='status_unavailable')
        allowed=bool(condition.get('allowed'))
        last_reflection=state['last_reflection'] if state else 0
        retry_at=max(state['retry_at'] if state else 0,worker_error.get('retry_at',0) if worker_error else 0)
        earliest=max(last_reflection+self.limits['interval'] if last_reflection else 0,retry_at)
        ready=pending>=self.limits['min_exchanges'] or pending_feedback>0 or pending_reviews>0
        if not allowed:
            phase,code='blocked',condition.get('code','scope_unavailable')
        elif running:
            phase,code='running','running'
        elif not ready:
            phase,code='collecting','collecting'
        elif earliest>now:
            phase,code='waiting','retry_wait' if retry_at>now else 'cooldown'
        else:
            phase,code='ready','ready'
        learning=dict(state=phase,**describe(code),allowed=allowed,pending_exchanges=pending,
                       pending_feedback=pending_feedback,pending_reviews=pending_reviews,min_exchanges=self.limits['min_exchanges'],
                      remaining_exchanges=max(0,self.limits['min_exchanges']-pending),
                      interval_seconds=self.limits['interval'],retry_seconds=self.limits['retry'],
                      next_attempt_at=earliest if allowed and not running and earliest>now else 0,
                      wait_seconds=max(0,math.ceil(earliest-now)) if allowed and not running else 0,
                      checked_at=now)
        return dict(insights=insights,exchanges=count,feedback=feedback,recent_exchanges=recent,reviews=reviews,
                    last_reflection=last_reflection,last_run=last,learning=learning,recent_runs=history,
                    weekly=dict(window_days=7,tokens=weekly_tokens,feedback=weekly_feedback,
                                usable_insights=sum(1 for item in insights
                                                    if item.get('source_valid') and item.get('usable'))),
                    note='核心身份、价值与语气保持稳定；成长用于兴趣和相处偏好。无评价支持的总结仅作观察，不参与回复引导。')

    @staticmethod
    def _run_view(row):
        try:usage=json.loads(row.get('usage') or '{}')
        except (ValueError,TypeError):usage={}
        keys=('prompt_tokens','completion_tokens','total_tokens','prompt_cache_hit_tokens','prompt_cache_miss_tokens')
        usage={k:v for k,v in usage.items() if k in keys and type(v) is int and v>=0} if isinstance(usage,dict) else {}
        code=row.get('error') or ''
        diagnostic=describe(code,stage=row.get('error_stage',''),exception_type=row.get('error_type') or code,
                            http_status=row.get('http_status',0)) if code or row['state']=='deferred' else None
        usage_state=row.get('usage_state')
        if usage_state not in ('known','unknown'):
            usage_state='known' if 'total_tokens' in usage or all(k in usage for k in ('prompt_tokens','completion_tokens')) else 'unknown'
        return dict(state=row['state'],created=row['created'],error=diagnostic['code'] if diagnostic else '',
                    diagnostic=diagnostic,usage=usage,usage_state=usage_state)

    def memory_conversation(self, bot, source, preferred):
        """Keep one existing memory namespace; never copy or revive old facts."""
        if not (source.startswith(bot+':group:') or source.startswith(bot+':direct:')):
            raise ValueError('memory_account_mismatch')
        if not preferred.startswith(source+':persona:'):raise ValueError('memory_source_mismatch')
        with self.store.connect() as db:
            row=db.execute('SELECT conversation_id FROM growth_memory_scopes WHERE bot=? AND source=?',(bot,source)).fetchone()
            if row:return row[0]
            prefix=source+':persona:'
            old=db.execute("SELECT conversation_id FROM tulpa_scopes WHERE platform='qq' "
                           "AND substr(conversation_id,1,?)=? AND instr(conversation_id,':member:')=0 "
                           "ORDER BY (manual<>'') DESC,total DESC,id ASC LIMIT 1",(len(prefix),prefix)).fetchone()
            chosen=old[0] if old else preferred
            db.execute('INSERT OR IGNORE INTO growth_memory_scopes VALUES(?,?,?)',(bot,source,chosen))
            return db.execute('SELECT conversation_id FROM growth_memory_scopes WHERE bot=? AND source=?',(bot,source)).fetchone()[0]

    def seed_history(self, bot, group):
        """Import a small set of acknowledged turns; original messages stay intact."""
        if not self.allowed(bot,group):return 0
        with self.store.connect() as db:
            if db.execute('SELECT 1 FROM growth_exchanges WHERE bot=? AND group_id=? LIMIT 1',(bot,group)).fetchone():return 0
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='messages'").fetchone():return 0
            prefix=bot+':group:'+group+':persona:'
            rows=db.execute("SELECT * FROM messages WHERE platform='qq' AND is_self=1 "
                            'AND substr(conversation_id,1,?)=? ORDER BY timestamp DESC LIMIT 40',(len(prefix),prefix)).fetchall()
            pairs=[]
            for reply in reversed(rows):
                try:meta=json.loads(reply['reply_to'] or '{}');source=meta.get('source_id') if isinstance(meta,dict) else None
                except (ValueError,TypeError):continue
                if not isinstance(meta,dict) or meta.get('origin')!='model' or meta.get('delivery_state')!='sent':continue
                incoming=db.execute("SELECT * FROM messages WHERE platform='qq' AND conversation_id=? "
                                    'AND source_id=? AND is_self=0 AND timestamp<=? LIMIT 1',
                                    (reply['conversation_id'],str(source),reply['timestamp'])).fetchone()
                if incoming is not None:pairs.append((dict(incoming),dict(reply)))
        count=0
        for incoming,reply in pairs:
            if self.record_reply(bot,group,incoming['source_id'],incoming['sender_id'],incoming['content'],
                                  [dict(state='sent',message_id=reply['source_id'],text=reply['content'])],persona='history',
                                  origin='model',at=reply['timestamp']/1000):
                count+=1
        return count

    def _persona_snapshot(self, bot, group):
        """The card actually in force this round; absence is not invented."""
        if self.persona is None:return None
        try:value=self.persona(bot,group)
        except (TypeError,ValueError,OSError,sqlite3.Error):return None
        if not isinstance(value,dict):return None
        content=str(value.get('content') or '')
        if not content.strip():return None
        return dict(persona_id=str(value.get('persona_id') or ''),
                    version=int(value.get('version') or 0),
                    digest=str(value.get('digest') or hashlib.sha256(content.encode('utf-8')).hexdigest()),
                    name=str(value.get('name') or ''),content=content[:8000])

    def reflect(self, bot, group):
        if not self.allowed(bot,group):return dict(state='blocked')
        now=self.clock()
        persona_snapshot=self._persona_snapshot(bot,group)
        with self._lock:
            if self._worker_failures.get((bot,group),{}).get('retry_at',0)>now:
                return dict(state='waiting')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR IGNORE INTO growth_state(bot,group_id) VALUES(?,?)',(bot,group))
            state=dict(db.execute('SELECT * FROM growth_state WHERE bot=? AND group_id=?',(bot,group)).fetchone())
            if state['retry_at']>now or now-state['last_reflection']<self.limits['interval']:return dict(state='waiting')
            pending_count=db.execute("SELECT count(*) FROM growth_exchanges WHERE bot=? AND group_id=? AND valid=1 AND origin='model' AND id>?",
                                     (bot,group,state['last_exchange'])).fetchone()[0]
            pending=[dict(r) for r in db.execute("SELECT * FROM growth_exchanges WHERE bot=? AND group_id=? AND valid=1 AND origin='model' AND id>? "
                                                'ORDER BY id LIMIT ?', (bot,group,state['last_exchange'],self.limits['batch']))]
            feedback=[dict(r) for r in db.execute('SELECT * FROM growth_feedback WHERE bot=? AND group_id=? AND valid=1 AND id>? '
                                                  'ORDER BY id LIMIT 2',(bot,group,state['last_feedback']))]
            changes=[dict(r) for r in db.execute('SELECT c.id change_id,r.* FROM growth_review_changes c JOIN growth_reviews r ON r.id=c.review_id '
                                                  'WHERE r.bot=? AND r.group_id=? AND c.id>? ORDER BY c.id LIMIT 2',
                                                  (bot,group,state['last_review']))]
            reviews=list({r['id']:r for r in changes}.values())
            if pending_count<self.limits['min_exchanges'] and not feedback and not reviews:return dict(state='collecting')
            by_id={r['id']:r for r in pending}
            for item in feedback:
                row=db.execute("SELECT * FROM growth_exchanges WHERE id=? AND bot=? AND group_id=? AND valid=1 AND origin='model'",
                               (item['exchange_id'],bot,group)).fetchone()
                if row:by_id[row['id']]=dict(row)
            prior=[dict(r) for r in db.execute('SELECT * FROM growth_insights '
                                               'WHERE bot=? AND group_id=? AND active=1 ORDER BY updated DESC LIMIT 20',(bot,group))]
            for review in reviews:
                if review['exchange_id'] is not None:
                    row=db.execute("SELECT * FROM growth_exchanges WHERE id=? AND bot=? AND group_id=? AND valid=1 AND origin='model'",
                                   (review['exchange_id'],bot,group)).fetchone()
                    if row:by_id[row['id']]=dict(row)
                elif review['insight_id'] is not None:
                    row=db.execute('SELECT * FROM growth_insights WHERE id=? AND bot=? AND group_id=?',
                                   (review['insight_id'],bot,group)).fetchone()
                    if row and growth_evidence.valid_insight(db,row):
                        prior=list({r['id']:r for r in [*prior,dict(row)]}.values())
                        try:refs=json.loads(row['evidence'] or '{}').get('exchange_ids',[])
                        except (ValueError,AttributeError):refs=[]
                        for eid in refs[:2]:
                            original=db.execute("SELECT * FROM growth_exchanges WHERE id=? AND valid=1 AND origin='model'",(eid,)).fetchone()
                            if original:by_id[eid]=dict(original)
            prior=[r for r in prior if growth_evidence.valid_insight(db,r)]
            reviews=[r for r in reviews if (r['exchange_id'] in by_id if r['exchange_id'] is not None
                                            else r['insight_id'] in {p['id'] for p in prior})]
            targets={r['insight_id'] for r in reviews if r['insight_id'] is not None}
            prior=sorted(prior,key=lambda r:r['id'] in targets,reverse=True)
            if pending_count<self.limits['min_exchanges'] and not feedback and not any(r['active'] for r in reviews):
                db.execute('UPDATE growth_state SET last_review=?,revision=revision+1 WHERE bot=? AND group_id=?',
                           (max([state['last_review']]+[r['change_id'] for r in changes]),bot,group))
                return dict(state='collecting')
            db.execute('UPDATE growth_state SET retry_at=? WHERE bot=? AND group_id=?',(now+180,bot,group))
        def guard():
            if not self.allowed(bot,group):raise ValueError('learning_scope_paused_or_revoked')
            if persona_snapshot is not None:
                current=self._persona_snapshot(bot,group)
                if (not current or current['persona_id']!=persona_snapshot['persona_id']
                        or current['version']!=persona_snapshot['version']
                        or current['digest']!=persona_snapshot['digest']):
                    raise ValueError('persona_changed')
            with self.store.connect() as db:
                if any(not db.execute("SELECT 1 FROM growth_exchanges WHERE id=? AND valid=1 AND origin='model'",(eid,)).fetchone() for eid in by_id):
                    raise ValueError('learning_source_invalidated')
        payload=dict(previous=[{k:r[k] for k in ('id','kind','summary','confidence','origin','revision')} for r in prior],
                     exchanges=[dict(id=r['id'],incoming=r['incoming'][:300],reply=r['reply'][:500]) for r in by_id.values()],
                     feedback=[dict(id=r['id'],exchange_id=r['exchange_id'],text=r['text'][:160],attribution=r['attribution'],
                                    category=r['category'],direction=r.get('direction','neutral'),subject=r.get('subject','general'))
                               for r in feedback],
                     reviews=[{k:r[k] for k in ('id','exchange_id','insight_id','rating','comment','preferred_reply','active','revision')} for r in reviews],
                     persona=persona_snapshot)
        # Reduce whole turns, never truncate the JSON or detach feedback.
        if len(dump(payload))>self.limits['input_chars'] and payload.get('persona'):
            payload['persona']=dict(payload['persona'],content=payload['persona']['content'][:2000])
        if len(dump(payload))>self.limits['input_chars']:
            payload['previous']=payload['previous'][:8]
            prior=[r for r in prior if r['id'] in {p['id'] for p in payload['previous']}]
            payload['exchanges']=[dict(r,incoming=r['incoming'][:180],reply=r['reply'][:280]) for r in payload['exchanges']]
        if len(dump(payload))>self.limits['input_chars']:
            # Retain all feedback/target links; reduce optional background first.
            prior=[r for r in prior if r['id'] in targets]
            payload['previous']=[r for r in payload['previous'] if r['id'] in targets]
            payload['exchanges']=[dict(r,incoming=r['incoming'][:120],reply=r['reply'][:180]) for r in payload['exchanges']]
        if len(dump(payload))>self.limits['input_chars']:
            self._failed(bot,group,describe('input_bound'));return dict(state='deferred')
        with self._lock:
            self._running.add((bot,group))
            self._worker_failures.pop((bot,group),None)
        stage='request'
        try:
            from .growth_model import reflect as model_reflect
            guard()
            result=(self.provider or model_reflect)(payload,guard)
            guard()
            stage='validation'
            if not isinstance(result,dict):raise GrowthFailure('invalid_response')
            items=result.get('insights')
            if not isinstance(items,list):raise ValueError('invalid_insights')
            known={r['id'] for r in prior};eids=set(by_id);fids={r['id'] for r in feedback}
            rids={r['id'] for r in reviews if r['active']}
            validated=[]
            for item in items[:6]:
                if not isinstance(item,dict):raise ValueError('invalid_insight')
                refs=item.get('exchange_ids',[]);feedback_refs=item.get('feedback_ids',[]);review_refs=item.get('review_ids',[])
                if (not isinstance(refs,list) or any(type(i)!=int or i not in eids for i in refs)
                        or not isinstance(feedback_refs,list) or any(type(i)!=int or i not in fids for i in feedback_refs)
                        or not isinstance(review_refs,list) or any(type(i)!=int or i not in rids for i in review_refs)):
                    raise ValueError('invalid_evidence')
                if any(next(r['exchange_id'] for r in feedback if r['id']==fid) not in refs for fid in feedback_refs):
                    raise ValueError('feedback_not_for_cited_exchange')
                if len(set(refs))<2 and not feedback_refs and not review_refs:continue
                item_id=item.get('id')
                if item_id is not None and (type(item_id)!=int or item_id not in known):raise ValueError('foreign_insight')
                if not refs and not any(r['id'] in review_refs and r['insight_id']==item_id for r in reviews):
                    raise ValueError('missing_exchange_evidence')
                for review in reviews:
                    if review['id'] in review_refs and ((review['exchange_id'] is not None and review['exchange_id'] not in refs)
                            or (review['insight_id'] is not None and review['insight_id']!=item_id)):
                        raise ValueError('review_not_for_cited_source')
                old=next((r for r in prior if r['id']==item_id),None)
                if old and old['origin'] in ('self','manual') and not any(r['id'] in review_refs and r['insight_id']==item_id for r in reviews):continue
                kind=item.get('kind');text=str(item.get('summary') or '').strip()
                if kind not in KINDS or not text or len(text)>240 or UNSAFE.search(text):raise ValueError('invalid_summary')
                validated.append((item_id,kind,text,refs,feedback_refs,review_refs,item.get('retire') is True))
            stage='persistence'
            if persona_snapshot is not None:
                current=self._persona_snapshot(bot,group)
                if (not current or current['persona_id']!=persona_snapshot['persona_id']
                        or current['version']!=persona_snapshot['version']
                        or current['digest']!=persona_snapshot['digest']):
                    return dict(state='superseded',reason='persona_changed')
            with self.store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                fresh=db.execute('SELECT revision FROM growth_state WHERE bot=? AND group_id=?',(bot,group)).fetchone()
                if fresh['revision']!=state['revision']:return dict(state='superseded')
                # A concurrent self-authored correction wins over stale reflection.
                for old in prior:
                    current=db.execute('SELECT revision FROM growth_insights WHERE id=?',(old['id'],)).fetchone()
                    if not current or current['revision']!=old['revision']:return dict(state='superseded')
                saved=[]
                for item_id,kind,text,refs,feedback_refs,review_refs,retire in validated:
                    confidence=.8 if any(r['id'] in review_refs and r['rating']!='neutral' for r in reviews) or any(r['id'] in feedback_refs and r['category']=='style' and r['direction'] in ('correct','praise') for r in feedback) else .55
                    evidence=dump(dict(exchange_ids=refs,feedback_ids=feedback_refs,review_ids=review_refs,
                                       review_revisions={str(r['id']):r['revision'] for r in reviews if r['id'] in review_refs}))
                    if item_id is None:
                        if retire:continue
                        tombstone=db.execute('SELECT active,origin FROM growth_insights WHERE bot=? AND group_id=? AND kind=? AND summary=?',
                                             (bot,group,kind,text)).fetchone()
                        if tombstone and not tombstone['active'] and tombstone['origin']=='self':continue
                        db.execute('INSERT INTO growth_insights(bot,group_id,kind,summary,confidence,evidence,created,updated) '
                                   'VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(bot,group_id,kind,summary) DO UPDATE SET '
                                   'active=1,evidence=excluded.evidence,confidence=max(confidence,excluded.confidence),'
                                   'revision=revision+1,updated=excluded.updated',(bot,group,kind,text,confidence,evidence,now,now))
                        saved.append(db.execute('SELECT id FROM growth_insights WHERE bot=? AND group_id=? AND kind=? AND summary=?',
                                                (bot,group,kind,text)).fetchone()[0])
                    else:
                        if db.execute('SELECT 1 FROM growth_insights WHERE bot=? AND group_id=? AND kind=? '
                                      'AND summary=? AND id<>?',(bot,group,kind,text,item_id)).fetchone():
                            raise GrowthFailure('insight_conflict')
                        db.execute('UPDATE growth_insights SET summary=?,confidence=?,evidence=?,active=?,revision=revision+1,updated=? WHERE id=?',
                                   (text,confidence,evidence,0 if retire else 1,now,item_id));saved.append(item_id)
                db.execute('UPDATE growth_state SET last_exchange=?,last_feedback=?,last_reflection=?,last_review=?,retry_at=0,revision=revision+1 '
                           'WHERE bot=? AND group_id=?',(max([state['last_exchange']]+[r['id'] for r in pending]),
                            max([state['last_feedback']]+list(fids)),now,max([state['last_review']]+[r['change_id'] for r in changes]),bot,group))
                db.execute('INSERT INTO growth_runs(bot,group_id,state,exchange_ids,feedback_ids,insight_ids,usage,usage_state,created) '
                           'VALUES(?,?,\'complete\',?,?,?,?,?,?)',(bot,group,dump(list(eids)),dump(list(fids)),dump(saved),
                           dump(result.get('usage',{})),result.get('usage_state',''),now))
            if self.on_reflection:
                try:self.on_reflection(bot,group,saved)
                except (OSError,sqlite3.Error,ValueError):pass
            return dict(state='complete',saved=len(saved))
        except Exception as exc:
            diagnostic=failure(exc,getattr(exc,'growth_stage',stage))
            self.worker_failed(bot,group,diagnostic)
            return dict(state='deferred',reason=diagnostic['code'])
        finally:
            with self._lock:self._running.discard((bot,group))

    def _failed(self, bot, group, diagnostic):
        with self.store.connect() as db:
            db.execute('UPDATE growth_state SET retry_at=? WHERE bot=? AND group_id=?',(self.clock()+self.limits['retry'],bot,group))
            db.execute('INSERT INTO growth_runs(bot,group_id,state,error,error_stage,error_type,http_status,created) '
                       'VALUES(?,?,\'deferred\',?,?,?,?,?)',
                       (bot,group,diagnostic['code'],diagnostic['stage'],diagnostic['exception_type'],
                        diagnostic['http_status'],self.clock()))

    def worker_failed(self, bot, group, diagnostic):
        with self._lock:
            self._worker_failures[(bot,group)]=dict(state='deferred',error=diagnostic['code'],diagnostic=diagnostic,
                                                 created=self.clock(),retry_at=self.clock()+self.limits['retry'],
                                                 usage={},usage_state='unknown')
        try:self._failed(bot,group,diagnostic)
        except (sqlite3.Error,OSError):pass  # Keep a bounded, redacted in-memory diagnostic until storage recovers.


class GrowthWorker:
    def __init__(self, layer, scopes):
        self.layer,self.scopes=layer,scopes
        self.halt=threading.Event();self.thread=None

    def start(self):
        self.thread=threading.Thread(target=self.run,name='fabula-personal-growth',daemon=True);self.thread.start()

    def run(self):
        while not self.halt.wait(30):
            for bot,group in self.scopes():
                if self.halt.is_set():return
                try:
                    self.layer.seed_history(bot,group)
                    self.layer.reflect(bot,group)
                except Exception as exc:
                    self.layer.worker_failed(bot,group,failure(exc,'worker'))

    def stop(self):
        self.halt.set()
        if self.thread:self.thread.join(timeout=2)
