"""First closure policy and durable message projection in the existing access DB.

This is not a consumer, sender or budget implementation. The owned controller
calls it; topups use its existing BudgetLedger and physical sends stay in Gateway.
"""
import hashlib
import json
import math
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager

from .sqlite_schema import table_exists
from .thought_traces import ThoughtTraces

VERSION='closure-1'
DEFAULTS=dict(ordinary_probability=.2,topic_probability=.1,default_topup=100000,
              prompt_ttl=1800,retention_days=30,attention_enabled=True,
              attention_preset='natural',
              attention_react_threshold=.32,attention_later_threshold=.26,
              attention_observe_threshold=.22,attention_later_seconds=8)
ATTENTION_PRESETS=dict(
    quiet=dict(attention_react_threshold=.42,attention_later_threshold=.34,
               attention_observe_threshold=.24,attention_later_seconds=12),
    natural=dict(attention_react_threshold=.32,attention_later_threshold=.26,
                 attention_observe_threshold=.22,attention_later_seconds=8),
    active=dict(attention_react_threshold=.24,attention_later_threshold=.18,
                attention_observe_threshold=.12,attention_later_seconds=5))
GROUP_FIELDS=('ordinary_probability','topic_probability','attention_enabled','attention_preset',
              'attention_react_threshold','attention_later_threshold',
              'attention_observe_threshold','attention_later_seconds')
TERMINAL=('sent','partial','failed','unknown','cancelled','blocked','merged','ignored')
DECISION_FIELDS=('allowed','rolled','rng','threshold','base_probability','final_probability','weight','object_policy','object_state','trigger','decision_reason','policy_version','attention')
# Other bots in a group can call us with poke/@/name indefinitely. Direct
# interactions are throttled to one reply per window; a run of replies to the
# same bot pauses it entirely. Both counters are per group and per bot QQ, so
# ordinary members keep their own limits.
BOT_DIRECT_TRIGGERS=('native_at','called','native_reply')
BOT_DIRECT_WINDOW=600
BOT_CHAIN_LIMIT=3
BOT_COOLDOWN=600
BOT_NAME_RE=re.compile(r'^(?:\[\s*(?:AI|ai|Bot|BOT)\s*\]|AI(?:[\s_\-:：]|(?![a-z]))|ai(?:[\s_\-:：]|[\u4e00-\u9fff]))')

def is_likely_bot_name(name):
    return bool(BOT_NAME_RE.match(str(name or '').strip()))

def dump(value):return json.dumps(value,ensure_ascii=False,separators=(',',':'))
def key(*values):return hashlib.sha256(':'.join(map(str,values)).encode()).hexdigest()
def source(raw):return ('group:'+str(raw.get('group_id','')) if raw.get('message_type')=='group'
                        else 'private:'+str(raw.get('user_id','')))


def confirmed_segments(segments):
    return [part for part in (segments or ()) if isinstance(part, dict)
            and part.get('state') == 'sent' and part.get('message_id')]


class ClosureUnavailable(RuntimeError):pass

class Closure:
    def __init__(self,access,ledger,*,clock=time.time,logs=None,initial=None,forms=None,loyalty=None):
        self.access,self.ledger,self.clock,self.logs=access,ledger,clock,logs
        self.forms=forms
        self.loyalty=loyalty
        self.admin_qq=''
        from .mcp_access import _runtime_sequence
        self.sequence=_runtime_sequence
        self.error='';self.secrets=[]
        self.thoughts=ThoughtTraces(access,secrets=lambda:self.secrets,clock=clock,logs=logs,
                                    retention_days_fn=lambda:self.settings()['retention_days'])
        with access.connect() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS closure_settings(id INTEGER PRIMARY KEY CHECK(id=1),value TEXT NOT NULL,revision INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS closure_group_settings(
              group_id TEXT PRIMARY KEY,value TEXT NOT NULL,revision INTEGER NOT NULL,updated REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS closure_messages(
              id TEXT PRIMARY KEY,account TEXT NOT NULL,source TEXT NOT NULL,sender TEXT NOT NULL,nickname TEXT NOT NULL,
              message_id TEXT NOT NULL,at REAL NOT NULL,updated REAL NOT NULL,state TEXT NOT NULL,reason TEXT NOT NULL,
              original TEXT NOT NULL,data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS closure_messages_filter ON closure_messages(source,sender,at,state);
            CREATE TABLE IF NOT EXISTS closure_objects(
              group_id TEXT NOT NULL,qq TEXT NOT NULL,enabled INTEGER NOT NULL,weight INTEGER NOT NULL,
              reply_limit INTEGER NOT NULL,cooldown INTEGER NOT NULL,revision INTEGER NOT NULL,
              PRIMARY KEY(group_id,qq));
            CREATE TABLE IF NOT EXISTS closure_object_state(
              group_id TEXT NOT NULL,qq TEXT NOT NULL,count INTEGER NOT NULL DEFAULT 0,cooldown_until REAL NOT NULL DEFAULT 0,
              PRIMARY KEY(group_id,qq));
            CREATE TABLE IF NOT EXISTS closure_bot_targets(
              group_id TEXT NOT NULL,qq TEXT NOT NULL,enabled INTEGER NOT NULL,revision INTEGER NOT NULL,
              PRIMARY KEY(group_id,qq));
            CREATE TABLE IF NOT EXISTS closure_bot_state(
              group_id TEXT NOT NULL,qq TEXT NOT NULL,chain INTEGER NOT NULL DEFAULT 0,
              direct_last_at REAL NOT NULL DEFAULT 0,cooldown_until REAL NOT NULL DEFAULT 0,
              PRIMARY KEY(group_id,qq));
            CREATE TABLE IF NOT EXISTS closure_claims(
              record_id TEXT PRIMARY KEY,group_id TEXT NOT NULL,qq TEXT NOT NULL,state TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS closure_prompts(
              id TEXT PRIMARY KEY,admin TEXT NOT NULL,source TEXT NOT NULL,origin TEXT NOT NULL,
              window_start REAL NOT NULL,created REAL NOT NULL,expires REAL NOT NULL,state TEXT NOT NULL,
              message_id TEXT NOT NULL DEFAULT '',consumed_by TEXT NOT NULL DEFAULT '',amount INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS closure_prompt_scope ON closure_prompts(admin,source,window_start,created);
            ''')
            settings=dict(DEFAULTS)
            if initial is not None:
                for name in ('ordinary_probability','topic_probability'):
                    if name in initial:settings[name]=initial[name]
            db.execute('INSERT OR IGNORE INTO closure_settings VALUES(1,?,1)',(dump(settings),))
            # Existing installations created before the three presets still
            # carry the old conservative defaults. Move only that exact legacy
            # tuple once; custom thresholds and explicitly saved presets stay.
            row=db.execute('SELECT value FROM closure_settings WHERE id=1').fetchone()
            try:stored=json.loads(row[0])
            except (TypeError,ValueError):stored={}
            if ('attention_preset' not in stored
                    and stored.get('attention_react_threshold') == .42
                    and stored.get('attention_later_threshold') == .38
                    and stored.get('attention_observe_threshold') == .24):
                stored.update(ATTENTION_PRESETS['natural'],attention_preset='natural')
                db.execute('UPDATE closure_settings SET value=?,revision=revision+1 WHERE id=1',
                           (dump(stored),))
        self.recover()

    @contextmanager
    def write(self):
        try:
            with self.access.connect() as db:
                db.execute('BEGIN IMMEDIATE');yield db
        except (sqlite3.Error,OSError) as exc:
            self.error='persistent_log_unavailable'
            if self.logs:
                try:self.logs.record('driver_error',reason=self.error,exception_type=type(exc).__name__)
                except Exception:pass
            raise ClosureUnavailable(self.error) from None

    def clean(self,value):
        if isinstance(value,dict):return {str(k):self.clean(v) for k,v in value.items() if not re.search('key|token|authorization|password|cookie|secret',str(k),re.I) or k in ('input_tokens','output_tokens','total_tokens','reserved_tokens')}
        if isinstance(value,(list,tuple)):return [self.clean(x) for x in value[:100]]
        if not isinstance(value,str):return value
        if value.startswith('data:image/'):
            return '[image payload sha256:'+hashlib.sha256(value.encode()).hexdigest()+']'
        for secret in self.secrets+list(getattr(self.logs,'secrets',())):
            if secret and len(secret)>3:value=value.replace(secret,'[REDACTED]')
        value=re.sub(r'(?i)Bearer\s+[^\s,;]+|sk-[a-zA-Z0-9_-]+','[REDACTED]',value)
        value=re.sub(r'https?://[^\s"<>]+',lambda m:m[0].split('?',1)[0]+'?[REDACTED]' if re.search(r'(?i)[?&](?:rkey|token|access_token|signature|sign|auth|key)=',m[0]) else m[0],value)
        value=re.sub(r'(?i)((?:api[_-]?key|access[_-]?token|token|password|secret|cookie)\s*[=:]\s*)[^\s,;"}&]+',r'\1[REDACTED]',value)
        return value[:12000]

    def settings(self,group=None):
        with self.access.connect() as db:
            row=db.execute('SELECT * FROM closure_settings WHERE id=1').fetchone()
            group_row=(db.execute('SELECT * FROM closure_group_settings WHERE group_id=?',(str(group),)).fetchone()
                       if group else None)
        value=dict(DEFAULTS,**json.loads(row['value']))
        value.update(revision=int(row['revision']),global_revision=int(row['revision']),
                     group_id='',group_revision=0,scope='global',inherits=False)
        if group:
            value.update(group_id=str(group),scope='group')
            if group_row:
                stored=json.loads(group_row['value'])
                value.update({k:stored[k] for k in GROUP_FIELDS if k in stored})
                value.update(revision=int(group_row['revision']),group_revision=int(group_row['revision']),
                             inherits=False)
            else:
                value.update(revision=0,group_revision=0,inherits=True)
        return value

    def _participation(self,body,current):
        value={k:body.get(k,current[k]) for k in GROUP_FIELDS}
        if not isinstance(value['attention_preset'],str) or value['attention_preset'] not in (*ATTENTION_PRESETS,'custom'):
            raise ValueError('接话档位无效。')
        # A preset explicitly selected by the UI defines the three thresholds;
        # an older client that sends only thresholds keeps its custom values.
        if body.get('attention_preset') in ATTENTION_PRESETS:
            value.update(ATTENTION_PRESETS[body['attention_preset']])
        for name in ('ordinary_probability','topic_probability'):
            if type(value[name]) not in (float,int) or not math.isfinite(value[name]) or not 0<=value[name]<=1:
                raise ValueError('参与概率必须在0到1之间。')
        if type(value['attention_enabled']) is not bool:
            raise ValueError('选择性参与开关必须是布尔值。')
        for name in ('attention_react_threshold','attention_later_threshold','attention_observe_threshold'):
            if type(value[name]) not in (float,int) or not math.isfinite(value[name]) or not 0<=value[name]<=1:
                raise ValueError('注意力阈值必须在0到1之间。')
        if not (0<=value['attention_observe_threshold']<value['attention_later_threshold']<value['attention_react_threshold']<=1):
            raise ValueError('注意力阈值必须从低到高递增。')
        if type(value['attention_later_seconds']) is not int or not 5<=value['attention_later_seconds']<=120:
            raise ValueError('延迟回复秒数必须在5到120之间。')
        return value

    def save_settings(self,body):
        allowed=set(DEFAULTS)|{'revision','timezone'}
        if not isinstance(body,dict) or set(body)-allowed:raise ValueError('未知设置字段。')
        current=self.settings();new={k:body.get(k,current[k]) for k in DEFAULTS}
        new.update(self._participation(body,current))
        for name,lo,hi in [('default_topup',1,1000000000),('prompt_ttl',60,86400),('retention_days',1,365)]:
            if type(new[name]) is not int or not lo<=new[name]<=hi:raise ValueError(name+' 超出有效范围。')
        # Calendar changes and UI settings commit together in the same storage.
        with self.ledger._write() as db:
            row=db.execute('SELECT revision FROM closure_settings WHERE id=1').fetchone()
            if body.get('revision')!=row[0]:raise ValueError('设置已变化，请刷新。')
            if 'timezone' in body:
                from .budget_time import change
                change(db,self.clock(),body['timezone'])
                db.execute('UPDATE budget_policy SET timezone=?,revision=revision+1,updated_at=? WHERE id=1',(body['timezone'],self.clock()))
            db.execute('UPDATE closure_settings SET value=?,revision=revision+1 WHERE id=1',(dump({k:new[k] for k in DEFAULTS},),))
        return self.settings()

    def save_group_settings(self,group_id,body):
        group=str(group_id or '')
        if not re.fullmatch('[1-9][0-9]{0,19}',group):raise ValueError('群号必须为数字标识。')
        if not isinstance(body,dict) or set(body)-set(GROUP_FIELDS)-{'revision'}:
            raise ValueError('未知的群接话字段。')
        current=self.settings(group)
        value=self._participation(body,current)
        with self.write() as db:
            row=db.execute('SELECT revision FROM closure_group_settings WHERE group_id=?',(group,)).fetchone()
            if row:
                if body.get('revision')!=row[0]:raise ValueError('设置已变化，请刷新。')
                revision=int(row[0])+1
            else:
                if body.get('revision',0)!=0:raise ValueError('设置已变化，请刷新。')
                revision=1
            db.execute('''INSERT INTO closure_group_settings(group_id,value,revision,updated)
                          VALUES(?,?,?,?) ON CONFLICT(group_id) DO UPDATE SET
                          value=excluded.value,revision=excluded.revision,updated=excluded.updated''',
                       (group,dump(value),revision,self.clock()))
        return self.settings(group)

    def clear_group_settings(self,group_id):
        group=str(group_id or '')
        if not re.fullmatch('[1-9][0-9]{0,19}',group):raise ValueError('群号必须为数字标识。')
        with self.write() as db:db.execute('DELETE FROM closure_group_settings WHERE group_id=?',(group,))
        return self.settings(group)

    def object(self,group,qq,db=None):
        if db is None:
            with self.access.connect() as db:return self.object(group,qq,db)
        row=db.execute('SELECT * FROM closure_objects WHERE group_id=? AND qq=?',(group,qq)).fetchone()
        return dict(row) if row else dict(group_id=group,qq=qq,enabled=0,weight=100,reply_limit=0,cooldown=0,revision=0)

    def save_object(self,body):
        if not isinstance(body,dict) or set(body)-{'group_id','qq','enabled','weight','reply_limit','cooldown','revision'}:raise ValueError('未知对象字段。')
        group,qq=str(body.get('group_id','')),str(body.get('qq',''))
        if not re.fullmatch('[1-9][0-9]{0,19}',group) or not re.fullmatch('[1-9][0-9]{0,19}',qq):raise ValueError('群与QQ必须为数字标识。')
        enabled=body.get('enabled',True)
        if type(enabled) is not bool:raise ValueError('enabled 必须为布尔值。')
        new=dict(weight=body.get('weight',100),reply_limit=body.get('reply_limit',3),cooldown=body.get('cooldown',120))
        for n,lo,hi in [('weight',0,100),('reply_limit',1,100),('cooldown',1,86400)]:
            if type(new[n]) is not int or not lo<=new[n]<=hi:raise ValueError(n+' 超出有效范围。')
        with self.sequence(),self.write() as db:
            old=self.object(group,qq,db)
            if body.get('revision',0)!=old['revision']:raise ValueError('对象设置已变化，请刷新。')
            db.execute('INSERT OR REPLACE INTO closure_objects VALUES(?,?,?,?,?,?,?)',
                       (group,qq,int(enabled),new['weight'],new['reply_limit'],new['cooldown'],old['revision']+1))
            # Enabling/disabling or changing the weight must not erase the
            # object's reply history. Only a changed limit/cooldown starts a
            # clean count so an old limit cannot silently apply.
            if (new['reply_limit'] != old['reply_limit']
                    or new['cooldown'] != old['cooldown']):
                db.execute('DELETE FROM closure_object_state WHERE group_id=? AND qq=?',(group,qq))
        return self.object(group,qq)

    def objects(self):
        with self.access.connect() as db:return [dict(r) for r in db.execute('SELECT o.*,COALESCE(s.count,0) count,COALESCE(s.cooldown_until,0) cooldown_until FROM closure_objects o LEFT JOIN closure_object_state s USING(group_id,qq) ORDER BY group_id,qq')]

    def bot_target(self,group,qq,db=None):
        if db is None:
            with self.access.connect() as db:return self.bot_target(group,qq,db)
        row=db.execute('SELECT * FROM closure_bot_targets WHERE group_id=? AND qq=?',(group,qq)).fetchone()
        return dict(row) if row else dict(group_id=group,qq=qq,enabled=0,revision=0)

    def is_bot_sender(self,group,qq,nickname='',db=None):
        group=str(group or '')
        if not group or group.startswith('private:'):return False
        if self.bot_target(group,str(qq or ''),db)['enabled']:return True
        return is_likely_bot_name(nickname)

    def enabled_bot_qqs(self,group):
        group=str(group or '')
        if not group or group.startswith('private:'):return set()
        with self.access.connect() as db:
            rows=db.execute('SELECT qq FROM closure_bot_targets WHERE group_id=? AND enabled=1',(group,)).fetchall()
        return {str(r[0]) for r in rows}

    def bot_targets(self):
        with self.access.connect() as db:return [dict(r) for r in db.execute(
            'SELECT t.*,COALESCE(s.chain,0) chain,COALESCE(s.direct_last_at,0) direct_last_at,'
            'COALESCE(s.cooldown_until,0) cooldown_until FROM closure_bot_targets t '
            'LEFT JOIN closure_bot_state s USING(group_id,qq) ORDER BY group_id,qq')]

    def save_bot_target(self,body):
        if not isinstance(body,dict) or set(body)-{'group_id','qq','enabled','revision'}:
            raise ValueError('未知机器人限制字段。')
        group,qq=str(body.get('group_id','')),str(body.get('qq',''))
        if not re.fullmatch('[1-9][0-9]{0,19}',group) or not re.fullmatch('[1-9][0-9]{0,19}',qq):
            raise ValueError('群与机器人QQ必须为数字标识。')
        enabled=body.get('enabled',True)
        if type(enabled) is not bool:raise ValueError('enabled 必须为布尔值。')
        with self.sequence(),self.write() as db:
            old=self.bot_target(group,qq,db)
            if body.get('revision',0)!=old['revision']:raise ValueError('机器人限制已变化，请刷新。')
            db.execute('INSERT OR REPLACE INTO closure_bot_targets VALUES(?,?,?,?)',
                       (group,qq,int(enabled),old['revision']+1))
            # Re-enabling starts a clean run; a stale count must not block it.
            if bool(old['enabled'])!=bool(enabled):
                db.execute('DELETE FROM closure_bot_state WHERE group_id=? AND qq=?',(group,qq))
        return self.bot_target(group,qq)

    def _bot_state(self,db,group,qq):
        db.execute('INSERT OR IGNORE INTO closure_bot_state(group_id,qq) VALUES(?,?)',(group,qq))
        row=dict(db.execute('SELECT * FROM closure_bot_state WHERE group_id=? AND qq=?',(group,qq)).fetchone())
        if row['cooldown_until'] and row['cooldown_until']<=self.clock():
            db.execute('UPDATE closure_bot_state SET chain=0,cooldown_until=0 WHERE group_id=? AND qq=?',(group,qq))
            row.update(chain=0,cooldown_until=0)
        return row

    def _bot_block(self,db,group,qq,trigger):
        if not self.bot_target(group,qq,db)['enabled']:return ''
        state=self._bot_state(db,group,qq);now=self.clock()
        if state['cooldown_until']>now:return 'bot_cooldown'
        if state['chain']>=BOT_CHAIN_LIMIT:
            db.execute('UPDATE closure_bot_state SET cooldown_until=? WHERE group_id=? AND qq=?',
                       (now+BOT_COOLDOWN,group,qq))
            return 'bot_reply_limit'
        if trigger in BOT_DIRECT_TRIGGERS and state['direct_last_at'] and now-state['direct_last_at']<BOT_DIRECT_WINDOW:
            return 'bot_direct_throttle'
        return ''

    def _bot_sent(self,db,source,qq,trigger):
        if not source.startswith('group:'):return
        group=source.split(':',1)[1]
        if self.bot_target(group,qq,db)['enabled']:
            state=self._bot_state(db,group,qq)
            direct=trigger in BOT_DIRECT_TRIGGERS
            db.execute('UPDATE closure_bot_state SET chain=?,direct_last_at=? WHERE group_id=? AND qq=?',
                       (state['chain']+1,self.clock() if direct else state['direct_last_at'],group,qq))
        # Replying to anyone else breaks the consecutive run for other bots.
        db.execute('UPDATE closure_bot_state SET chain=0 WHERE group_id=? AND qq<>?',(group,qq))

    def begin(self,raw,*,admin,allowed_groups):
        src=source(raw);account=str(raw.get('self_id',''));sender=str(raw.get('user_id',''))
        self.admin_qq=str(admin or self.admin_qq or '')
        mid=str(raw.get('message_id',''));rid=key(account,src,mid or dump(raw))
        private=raw.get('message_type')=='private';allowed=(sender==admin if private else str(raw.get('group_id','')) in allowed_groups)
        content=raw.get('message',[]) if allowed else []
        sender_info=raw.get('sender') if isinstance(raw.get('sender'),dict) else {}
        nickname=str(sender_info.get('card') or sender_info.get('nickname') or '') if allowed else ''
        now=self.clock()
        with self.write() as db:
            exists=db.execute('SELECT 1 FROM closure_messages WHERE id=?',(rid,)).fetchone()
            if exists:return rid,True
            db.execute('INSERT INTO closure_messages VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                (rid,account,src,sender,self.clean(nickname),mid,now,now,'received','',dump(self.clean(content)),dump(dict(policy_version=VERSION,model_called=False,rolled=False,rng=None,threshold=None,events=[],segments=[]))))
            self.error=''
        return rid,False

    def update(self,rid,*,state=None,reason=None,**fields):
        if not rid:return
        with self.write() as db:
            row=db.execute('SELECT state,reason,data FROM closure_messages WHERE id=?',(rid,)).fetchone()
            if row is None:raise ClosureUnavailable('message_record_missing')
            data=json.loads(row['data']);data.update(self.clean(fields))
            db.execute('UPDATE closure_messages SET state=?,reason=?,updated=?,data=? WHERE id=?',
                (state or row['state'],reason if reason is not None else row['reason'],self.clock(),dump(data),rid))

    def event(self,rid,event,fields):
        if not rid:return
        safe={k:v for k,v in fields.items() if k not in ('messages','tools','tool_calls','argument','result')}
        with self.write() as db:
            row=db.execute('SELECT data FROM closure_messages WHERE id=?',(rid,)).fetchone()
            if row is None:raise ClosureUnavailable('message_record_missing')
            data=json.loads(row['data']);events=data.get('events',[])
            events.append(dict(at=self.clock(),event=event,fields=self.clean(safe)))
            data['events']=events[-100:]
            if event=='model_input':data['model_invocation_attempted']=True
            if event=='model_request_started':
                data['model_called']=True;data['budget_reservation_id']=fields.get('budget_reservation_id')
            if event=='model_result':
                data['model_called']=True
                data['generated']=self.clean(fields.get('answer',''));data['usage']=self.clean(fields.get('usage'))
                data['budget_reservation_id']=fields.get('budget_reservation_id')
            if event=='send_attempt':data['send_started']=True
            if event=='discarded':data['cancel_reason']=fields.get('reason')
            db.execute('UPDATE closure_messages SET updated=?,data=? WHERE id=?',(self.clock(),dump(data),rid))

    def _state(self,db,group,qq):
        db.execute('INSERT OR IGNORE INTO closure_object_state(group_id,qq) VALUES(?,?)',(group,qq))
        row=dict(db.execute('SELECT * FROM closure_object_state WHERE group_id=? AND qq=?',(group,qq)).fetchone())
        if row['cooldown_until'] and row['cooldown_until']<=self.clock():
            db.execute('UPDATE closure_object_state SET count=0,cooldown_until=0 WHERE group_id=? AND qq=?',(group,qq));row.update(count=0,cooldown_until=0)
        return row

    def object_block(self,group,qq,*,record_id='',db=None):
        if db is None:
            with self.write() as db:return self.object_block(group,qq,record_id=record_id,db=db)
        obj=self.object(group,qq,db)
        if not obj['enabled']:return '',obj,dict(count=0,cooldown_until=0,held=0)
        state=self._state(db,group,qq)
        state['held']=db.execute("SELECT count(*) FROM closure_claims WHERE group_id=? AND qq=? AND state='RESERVED'",(group,qq)).fetchone()[0]
        if obj['weight']==0:return 'object_disabled',obj,state
        if state['cooldown_until']>self.clock():return 'object_cooldown',obj,state
        own=db.execute("SELECT 1 FROM closure_claims WHERE record_id=? AND state='RESERVED'",(record_id,)).fetchone()
        if not own and state['count']+state['held']>=obj['reply_limit']:
            if state['count']>=obj['reply_limit']:
                state['cooldown_until']=self.clock()+obj['cooldown']
                db.execute('UPDATE closure_object_state SET cooldown_until=? WHERE group_id=? AND qq=?',(state['cooldown_until'],group,qq))
            return 'object_reply_limit',obj,state
        return '',obj,state

    def decide(self,e,rng,attention=None):
        settings=self.settings(e.group);rid=e.record_id;direct=bool(e.direct or e.bypass_probability)
        with self.write() as db:
            row=db.execute('SELECT data FROM closure_messages WHERE id=?',(rid,)).fetchone();data=json.loads(row[0])
            if 'allowed' in data:return {k:data[k] for k in DECISION_FIELDS if k in data}
            reason,obj,state=self.object_block(e.group,e.user,db=db) if not e.topic else ('',dict(weight=100,enabled=0),{})
            if not e.topic:reason=reason or self._bot_block(db,e.group,e.user,e.trigger)
            base=settings['topic_probability' if e.topic else 'ordinary_probability']
            weight=obj['weight'] if obj['enabled'] else 100
            if attention and not e.topic and not direct:
                action=str(attention.get('action') or 'observe')
                allowed=action in ('react','reply_later') and not reason
                probability=float(attention.get('score',0) or 0)*(weight/100 if obj['enabled'] else 1)
                rolled=False
                value=None
                reason=reason or 'attention_'+action
            else:
                probability=0.0 if reason else 1.0 if direct else base*weight/100
                rolled=not direct and not reason
                value=rng.random() if rolled else None
                allowed=not reason and (direct or value<probability)
                reason=reason or (e.trigger if direct else 'roll_pass' if allowed else 'probability_skip')
            if allowed and self.forms is not None:
                try:
                    is_admin=bool(self.admin_qq and str(e.user)==self.admin_qq)
                    form,text=self.forms.select(getattr(e,'personality_id','') or '',e.group,
                                                direct,rng,self.clock(),is_admin=is_admin)
                    if text:
                        e.persona_form_id=form;e.persona_form_text=text
                except (ValueError,OSError,sqlite3.Error,AttributeError,TypeError):
                    pass
            if allowed and self.loyalty is not None:
                try:
                    text=self.loyalty(e)
                    if text:
                        e.persona_form_text=text+(getattr(e,'persona_form_text','') or '')
                except (ValueError,OSError,sqlite3.Error,AttributeError,TypeError):
                    pass
            if allowed and not e.topic:
                # Only an admitted candidate from another person resets a chain.
                db.execute('UPDATE closure_object_state SET count=0 WHERE group_id=? AND qq<>? AND cooldown_until<=?',(e.group,e.user,self.clock()))
                if obj['enabled']:
                    db.execute("INSERT OR IGNORE INTO closure_claims VALUES(?,?,?,'RESERVED')",(rid,e.group,e.user))
            data.update(allowed=bool(allowed),rolled=rolled,rng=value,threshold=probability if rolled else None,
                base_probability=base,final_probability=probability,weight=weight,object_policy=obj,
                object_state=state,trigger=e.trigger or ('topic' if e.topic else 'ordinary'),decision_reason=reason,
                persona_form=getattr(e,'persona_form_id',''),
                attention=attention if isinstance(attention,dict) else None,policy_version=VERSION)
            db.execute('UPDATE closure_messages SET data=?,state=?,reason=?,updated=? WHERE id=?',
                (dump(data),'processing' if allowed else 'blocked',reason,self.clock(),rid))
            return {k:data[k] for k in DECISION_FIELDS if k in data}

    def settle(self,rid,state,*,reason='',segments=None,response=''):
        with self.write() as db:
            row=db.execute('SELECT source,sender,data FROM closure_messages WHERE id=?',(rid,)).fetchone()
            data=json.loads(row['data']) if row else {}
            used=state in ('sent','partial','unknown')
            claim=db.execute('SELECT * FROM closure_claims WHERE record_id=?',(rid,)).fetchone()
            if claim and claim['state']=='RESERVED':
                db.execute('UPDATE closure_claims SET state=? WHERE record_id=?',('USED' if used else 'RELEASED',rid))
                if used:
                    obj=self.object(claim['group_id'],claim['qq'],db);current=self._state(db,claim['group_id'],claim['qq'])
                    count=current['count']+1
                    until=(self.clock()+obj['cooldown'] if obj['enabled'] and count>=obj['reply_limit'] else current['cooldown_until'])
                    db.execute('UPDATE closure_object_state SET count=?,cooldown_until=? WHERE group_id=? AND qq=?',(count,until,claim['group_id'],claim['qq']))
            if used and row is not None:
                self._bot_sent(db,row['source'],str(row['sender']),str(data.get('trigger') or ''))
            if row:
                data.update(segments=self.clean(segments or []),response=self.clean(response))
                db.execute('UPDATE closure_messages SET state=?,reason=?,updated=?,data=? WHERE id=?',(state,reason,self.clock(),dump(data),rid))

    def recover(self):
        with self.access.connect() as db:rows=[dict(r) for r in db.execute("SELECT id,data FROM closure_messages WHERE state IN ('received','queued','processing')")]
        for row in rows:
            data=json.loads(row['data']);self.settle(row['id'],'unknown' if data.get('send_started') else 'cancelled',reason='restart_no_replay',segments=data.get('segments',[]),response=data.get('response',''))
        self.prune()

    def prune(self):
        cutoff=self.clock()-self.settings()['retention_days']*86400
        with self.write() as db:
            # Retain primary rows for outstanding sends; never delete memory.
            ids=[r[0] for r in db.execute("SELECT id FROM closure_messages WHERE at<? AND state NOT IN ('received','queued','processing','unknown') LIMIT 1000",(cutoff,))]
            for rid in ids:
                db.execute('DELETE FROM closure_claims WHERE record_id=?',(rid,));db.execute('DELETE FROM closure_messages WHERE id=?',(rid,))
            # Ambiguous sends keep audit identities and accounting, but not
            # unlimited old message bodies / model content.
            for row in db.execute("SELECT id,data FROM closure_messages WHERE at<? AND state='unknown' AND COALESCE(json_extract(data,'$.content_expired'),0)=0 LIMIT 1000",(cutoff,)).fetchall():
                data=json.loads(row['data'])
                minimal={k:data[k] for k in ('policy_version','segments','budget_reservation_id','decision_reason') if k in data}
                minimal['content_expired']=True
                if 'segments' in minimal:minimal['segments']=[{k:v for k,v in x.items() if k not in ('text','sticker')} for x in minimal['segments']]
                db.execute("UPDATE closure_messages SET original='[]',data=? WHERE id=?",(dump(minimal),row['id']))
            db.execute("DELETE FROM closure_prompts WHERE expires<? AND state NOT IN ('PENDING','UNKNOWN')",(cutoff,))
        if getattr(self,'thoughts',None) is not None:
            self.thoughts.prune(cutoff=cutoff)

    @staticmethod
    def _reply_record(db, item, cache):
        """Follow merged messages within the original account and conversation."""
        seen = {item['id']}
        current = item
        while current['data'].get('response_record'):
            target_id = current['data']['response_record']
            if not isinstance(target_id, str) or target_id in seen:
                return None
            seen.add(target_id)
            scope = (target_id, item['account'], item['source'])
            if scope not in cache:
                row = db.execute(
                    'SELECT id,account,source,at,updated,state,data FROM closure_messages '
                    'WHERE id=? AND account=? AND source=?', scope,
                ).fetchone()
                cache[scope] = dict(row, data=json.loads(row['data'])) if row else None
            current = cache[scope]
            if not current:
                return None
        return current if current['state'] != 'merged' else None

    @staticmethod
    def _timing(db, record):
        calls = {}
        for event in record['data'].get('events') or ():
            name = event.get('event')
            if name not in ('model_request_started', 'model_result', 'model_failure'):
                continue
            fields = event.get('fields') or {}
            index = fields.get('model_call_index')
            at = event.get('at')
            if type(index) is not int or index < 1 or type(at) not in (int, float) or not math.isfinite(at):
                continue
            call = calls.setdefault(index, dict(index=index, stage=fields.get('stage', ''),
                                               started_at=None, returned_at=None, failed_at=None))
            key = {'model_request_started': 'started_at', 'model_result': 'returned_at',
                   'model_failure': 'failed_at'}[name]
            if call[key] is None:
                call[key] = at

        parts = confirmed_segments(record['data'].get('segments'))
        message_ids = {str(part['message_id']) for part in parts}
        acknowledgements = {}
        if message_ids and table_exists(db, 'dispatch_permits'):
            permits = db.execute(
                "SELECT result FROM dispatch_permits WHERE state='DONE' AND account=? AND conversation=? "
                'AND created>=? AND created<=?',
                (record['account'], 'qq:' + record['source'], record['at'], record['updated']),
            )
            for permit in permits:
                try:
                    result = json.loads(permit['result'] or '{}')
                except ValueError:
                    continue
                if not isinstance(result, dict) or result.get('real_transport') is not True or result.get('simulated'):
                    continue
                receipt = result.get('transport_receipt')
                if not isinstance(receipt, dict):
                    continue
                message_id, at = str(receipt.get('message_id', '')), receipt.get('at')
                if (message_id in message_ids and type(at) in (int, float)
                        and record['at'] <= at <= record['updated']):
                    acknowledgements[message_id] = min(at, acknowledgements.get(message_id, at))
        times = [acknowledgements.get(str(part['message_id'])) for part in parts]
        first_ack = times[0] if times else None
        last_ack = times[-1] if times and None not in times and record['state'] == 'sent' else None
        return dict(record_id=record['id'], received_at=record['at'],
                    model_calls=[calls[index] for index in sorted(calls)],
                    first_ack_at=first_ack, last_ack_at=last_ack)

    def records(self,*,source='',sender='',state='',since=0,until=None,limit=100,cursor='',record_id='',
                account='',include_timing=False):
        limit=max(1,min(201,int(limit)));where=['at>=?','at<=?'];args=[float(since),float(until if until is not None else self.clock())]
        if cursor:
            import base64
            try:
                at,rid=json.loads(base64.urlsafe_b64decode(cursor+'='*((-len(cursor))%4)))
                if not isinstance(rid,str) or len(rid)>100 or not math.isfinite(float(at)):raise ValueError()
            except (ValueError,TypeError,UnicodeError):raise ValueError('分页位置无效，请重新查询。') from None
            where.append('(at<? OR (at=? AND id>?))');args.extend((float(at),float(at),rid))
        for name,value in [('source',source),('sender',sender),('state',state),('account',account)]:
            if value:where.append(name+'=?');args.append(str(value))
        if record_id:where.append('id=?');args.append(record_id)
        with self.access.connect() as db:
            rows=db.execute('SELECT * FROM closure_messages WHERE '+' AND '.join(where)+' ORDER BY at DESC,id LIMIT ?',(*args,limit)).fetchall()
            result=[]
            linked_cache={}
            for row in rows:
                item=dict(dict(row),original=json.loads(row['original']),data=json.loads(row['data']))
                target=self._reply_record(db,item,linked_cache)
                if target and target['id'] != item['id']:
                    linked=target['data']
                    item.update(linked_record_id=target['id'], linked_state=target['state'], linked_updated=target['updated'],
                                linked_response=linked.get('response',''), linked_segments=linked.get('segments',[]),
                                linked_media_operations=linked.get('media_operations',[]))
                elif target is None:
                    item['linked_state']='unavailable'
                if include_timing:
                    evidence_record = target or item
                    item['timing']=dict(self._timing(db,evidence_record), selected_received_at=item['at'])
                    item['web_lookup_events'] = [
                        event for event in evidence_record['data'].get('events', ())
                        if event.get('event') in ('web_search_result', 'fetch_attempt', 'web_answer')
                        or (event.get('event') == 'tool' and
                            (event.get('fields') or {}).get('name') in ('web_search', 'web_fetch'))
                    ]
                result.append(item)
        return result

    def prompt(self,admin,origin):
        now=self.clock();start,end=self.ledger.window();src='private:'+admin
        with self.write() as db:
            old=db.execute('SELECT * FROM closure_prompts WHERE admin=? AND source=? ORDER BY created DESC LIMIT 1',(admin,src)).fetchone()
            if old and ((old['expires']>now and old['state'] in ('PENDING','SENT','UNKNOWN')) or now-old['created']<60):return None
            pid=uuid.uuid4().hex;expires=min(now+self.settings()['prompt_ttl'],end)
            db.execute("INSERT INTO closure_prompts(id,admin,source,origin,window_start,created,expires,state) VALUES(?,?,?,?,?,?,?,'PENDING')",(pid,admin,src,origin,start,now,expires))
        return dict(id=pid,source=src,text='今日可用 Token 额度不足，已停止新的模型调用。回复“确定追加额度”追加默认 '+str(self.settings()['default_topup'])+' Token，或回复“追加额度 20万”。本提示有效至 '+self.ledger.iso(expires)+'，仅增加本账期额度，不解除手动暂停或急停。')

    def prompt_receipt(self,pid,mid):
        with self.write() as db:db.execute('UPDATE closure_prompts SET state=?,message_id=? WHERE id=?',('SENT' if mid else 'UNKNOWN',str(mid or ''),pid))

    def confirm(self,admin,raw,text):
        if str(raw.get('user_id'))!=admin:return dict(ok=False,reason='not_admin',text='只有目标管理员可追加额度。')
        if text=='确定追加额度':amount=self.settings()['default_topup']
        else:
            match=re.fullmatch(r'追加额度\s*([1-9][0-9]{0,9})(万)?',text)
            if not match:return dict(ok=False,reason='invalid_amount',text='请输入“确定追加额度”或“追加额度 20万”，数量须为有限正整数。')
            amount=int(match[1])*(10000 if match[2] else 1)
        if not 1<=amount<=1000000000:return dict(ok=False,reason='invalid_amount',text='追加数量须为1至1,000,000,000 Token。')
        now=self.clock();start,_=self.ledger.window();src=source(raw)
        refs=[str(s.get('data',{}).get('id','')) for s in raw.get('message',[]) if isinstance(s,dict) and s.get('type')=='reply']
        with self.ledger._write() as db:
            prompts=db.execute("SELECT * FROM closure_prompts WHERE admin=? AND source=? AND state='SENT' AND expires>? AND window_start=? ORDER BY created DESC",(admin,src,now,start)).fetchall()
            if len(prompts)!=1:return dict(ok=False,reason='no_valid_prompt',text='没有当前来源唯一且未消费的有效额度提示；未追加。')
            prompt=prompts[0]
            if refs and (len(refs)!=1 or refs[0]!=prompt['message_id']):return dict(ok=False,reason='wrong_reference',text='引用的不是当前有效额度提示；未追加。')
            result=self.ledger.topup(dict(amount_tokens=amount,expected_revision=self.ledger._policy(db)['revision'],
                idempotency_key='qq-prompt:'+prompt['id'],reason='Target administrator bound confirmation'),transaction=db)
            db.execute("UPDATE closure_prompts SET state='CONSUMED',consumed_by=?,amount=? WHERE id=?",(str(raw.get('message_id','')),amount,prompt['id']))
        return dict(ok=True,reason='topup_applied',amount=amount,text='已追加当前账期 '+str(amount)+' Token；历史消耗与基础额度不变，手动暂停／急停不解除。',result=result)
