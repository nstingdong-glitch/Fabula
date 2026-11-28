"""Scoped, source-backed facts inside the existing Tulpa SQLite store."""
import hashlib,json,re,time
from .mcp_access import _runtime_sequence

def dump(v):return json.dumps(v,ensure_ascii=False,separators=(',',':'))
def fingerprint(text):return hashlib.sha256(text.encode()).hexdigest()

def initialize(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS tulpa_facts(
      id INTEGER PRIMARY KEY,scope_id INTEGER NOT NULL REFERENCES tulpa_scopes(id),
      source_key TEXT NOT NULL,proposer TEXT NOT NULL,nature TEXT NOT NULL,
      summary TEXT NOT NULL,keywords TEXT NOT NULL,event_time TEXT,
      valid INTEGER NOT NULL DEFAULT 1,revision INTEGER NOT NULL DEFAULT 1,
      created REAL NOT NULL,updated REAL NOT NULL,UNIQUE(scope_id,source_key));
    CREATE TABLE IF NOT EXISTS tulpa_fact_sources(
      fact_id INTEGER NOT NULL REFERENCES tulpa_facts(id),message_id INTEGER,
      legacy_scope_id INTEGER,fingerprint TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS tulpa_fact_scope ON tulpa_facts(scope_id,valid,id);
    CREATE INDEX IF NOT EXISTS tulpa_fact_source ON tulpa_fact_sources(message_id);
    CREATE TABLE IF NOT EXISTS tulpa_reply_facts(
      message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
      fact_id INTEGER NOT NULL REFERENCES tulpa_facts(id) ON DELETE CASCADE,
      revision INTEGER NOT NULL, PRIMARY KEY(message_id,fact_id));
    CREATE INDEX IF NOT EXISTS tulpa_reply_fact_dependency ON tulpa_reply_facts(fact_id);
    CREATE VIEW IF NOT EXISTS tulpa_retired_fact_sources AS
      SELECT f.scope_id, s.message_id, m.source_id, m.platform, m.conversation_id
      FROM tulpa_facts f JOIN tulpa_fact_sources s ON s.fact_id=f.id
      JOIN messages m ON m.id=s.message_id
      WHERE f.valid=0 OR f.revision>1;
    CREATE VIEW IF NOT EXISTS tulpa_retired_memory_messages AS
      SELECT scope_id, message_id, source_id FROM tulpa_retired_fact_sources
      UNION
      SELECT s.scope_id, m.id, m.source_id
      FROM tulpa_retired_fact_sources s JOIN messages m USING (platform, conversation_id)
      WHERE m.is_self=1 AND s.source_id=json_extract(
        CASE WHEN json_valid(m.reply_to) THEN m.reply_to END,'$.source_id')
      UNION
      SELECT f.scope_id, m.id, m.source_id
      FROM tulpa_reply_facts used JOIN tulpa_facts f ON f.id=used.fact_id
      JOIN messages m ON m.id=used.message_id
      WHERE f.valid=0 OR f.revision<>used.revision;
    CREATE VIRTUAL TABLE IF NOT EXISTS tulpa_fact_fts USING fts5(terms,tokenize='unicode61');
    CREATE TRIGGER IF NOT EXISTS tulpa_fact_insert AFTER INSERT ON tulpa_facts BEGIN
      INSERT INTO tulpa_fact_fts(rowid,terms) SELECT NEW.id,NEW.keywords WHERE NEW.valid=1;
      UPDATE tulpa_scopes SET revision=revision+1 WHERE id=NEW.scope_id;
    END;
    CREATE TRIGGER IF NOT EXISTS tulpa_fact_update AFTER UPDATE ON tulpa_facts BEGIN
      DELETE FROM tulpa_fact_fts WHERE rowid=OLD.id;
      INSERT INTO tulpa_fact_fts(rowid,terms) SELECT NEW.id,NEW.keywords WHERE NEW.valid=1;
      UPDATE tulpa_scopes SET revision=revision+1 WHERE id=NEW.scope_id;
    END;
    CREATE TRIGGER IF NOT EXISTS tulpa_fact_source_delete BEFORE DELETE ON messages BEGIN
      UPDATE tulpa_facts SET valid=0,revision=revision+1 WHERE id IN
        (SELECT fact_id FROM tulpa_fact_sources WHERE message_id=OLD.id);
    END;
    CREATE TRIGGER IF NOT EXISTS tulpa_fact_source_edit BEFORE UPDATE OF content,sender_id,conversation_id,platform ON messages
    WHEN OLD.content IS NOT NEW.content OR OLD.sender_id IS NOT NEW.sender_id
      OR OLD.conversation_id IS NOT NEW.conversation_id OR OLD.platform IS NOT NEW.platform BEGIN
      UPDATE tulpa_facts SET valid=0,revision=revision+1 WHERE id IN
        (SELECT fact_id FROM tulpa_fact_sources WHERE message_id=OLD.id);
    END;
    CREATE TRIGGER IF NOT EXISTS tulpa_fact_legacy_edit BEFORE UPDATE OF manual ON tulpa_scopes
    WHEN OLD.manual IS NOT NEW.manual BEGIN
      UPDATE tulpa_facts SET valid=0,revision=revision+1 WHERE id IN
        (SELECT fact_id FROM tulpa_fact_sources WHERE legacy_scope_id=OLD.id);
    END;
    ''')
    # Old per-member explicit entries were never meant to be a private channel
    # within a group. Project them into the exact same group/persona namespace;
    # retain the old scope as the source instead of inventing missing QQ ids.
    from .store import tokens
    for row in db.execute("SELECT * FROM tulpa_scopes WHERE instr(conversation_id,':member:')>0 AND manual<>''").fetchall():
        cid=row['conversation_id'].rsplit(':member:',1)[0]
        db.execute("INSERT OR IGNORE INTO tulpa_scopes(platform,conversation_id,kind) VALUES(?,?,?)",(row['platform'],cid,'direct' if ':direct:' in cid else 'group'))
        sid=db.execute('SELECT id FROM tulpa_scopes WHERE platform=? AND conversation_id=?',(row['platform'],cid)).fetchone()[0]
        key='legacy-explicit:'+str(row['id'])
        cursor=db.execute('INSERT OR IGNORE INTO tulpa_facts(scope_id,source_key,proposer,nature,summary,keywords,created,updated) VALUES(?,?,?,?,?,?,?,?)',
            (sid,key,'legacy:'+row['conversation_id'].rsplit(':member:',1)[1],'explicit',row['manual'],tokens(row['manual']),time.time(),time.time()))
        if cursor.rowcount:db.execute('INSERT INTO tulpa_fact_sources VALUES(?,NULL,?,?)',(cursor.lastrowid,row['id'],fingerprint(row['manual'])))

class Facts:
    def __init__(self,layer):self.layer=layer;self.store=layer.store
    def scope(self,db,target):
        db.execute('INSERT OR IGNORE INTO tulpa_scopes(platform,conversation_id,kind) VALUES(?,?,?)',
            (target['platform'],target['conversation_id'],target.get('kind','group')))
        return db.execute('SELECT * FROM tulpa_scopes WHERE platform=? AND conversation_id=?',(target['platform'],target['conversation_id'])).fetchone()
    def save(self,target,*,source_id,text,proposer,nature='explicit',summary=None,event_time=None):
        if not self.layer.control()['enabled']:raise ValueError('长期记忆已关闭，没有保存。')
        if nature not in ('explicit','preference','agreement','relationship','experience','reported','joke','unverified'):raise ValueError('记忆性质无效。')
        summary=(summary or text).strip()
        if not summary or len(summary)>800:raise ValueError('记忆梗概须为1至800字。')
        from .store import tokens
        from .tulpa import fingerprint as source_fingerprint
        with _runtime_sequence(),self.store.connect() as db:
            scope=self.scope(db,target)
            row=db.execute('SELECT * FROM messages WHERE platform=? AND conversation_id=? AND source_id=? AND is_self=0',
                (target['platform'],target['conversation_id'],str(source_id))).fetchone()
            if not row:raise ValueError('记忆缺少当前来源的原消息依据。')
            cursor=db.execute('INSERT OR IGNORE INTO tulpa_facts(scope_id,source_key,proposer,nature,summary,keywords,event_time,created,updated) VALUES(?,?,?,?,?,?,?,?,?)',
                (scope['id'],'message:'+str(source_id),str(proposer),nature,summary,tokens(summary),event_time,time.time(),time.time()))
            if cursor.rowcount:
                fid=cursor.lastrowid
                db.execute('INSERT INTO tulpa_fact_sources VALUES(?,?,NULL,?)',(fid,row['id'],source_fingerprint(row)))
            else:fid=db.execute('SELECT id FROM tulpa_facts WHERE scope_id=? AND source_key=?',(scope['id'],'message:'+str(source_id))).fetchone()[0]
            return dict(saved=bool(cursor.rowcount),id=fid,scope_id=scope['id'])
    def retrieve(self,target,*,limit=4,max_chars=1800):
        if not self.layer.control()['enabled']:return []
        from .store import tokens
        from .tulpa import fingerprint as source_fingerprint
        from .vector_store import VectorIndex
        query_text=str(target.get('content','') or '')
        words=list(dict.fromkeys(tokens(query_text).split()))[:24]
        vec_index=VectorIndex(self.store,'facts')
        with _runtime_sequence(),self.store.connect() as db:
            scope=db.execute('SELECT id FROM tulpa_scopes WHERE platform=? AND conversation_id=?',(target['platform'],target['conversation_id'])).fetchone()
            if not scope:return []
            scope_key='fact:'+str(scope['id'])
            # Lazily index valid facts for this scope so pre-existing rows also benefit from vector recall.
            missing=db.execute(
                '''SELECT f.id,f.summary,f.keywords FROM tulpa_facts f
                   WHERE f.scope_id=? AND f.valid=1
                   AND NOT EXISTS(SELECT 1 FROM vec_embeddings v WHERE v.namespace='facts' AND v.item_id='fact:'||f.id)
                   LIMIT 200''',
                (scope['id'],),
            ).fetchall()
            for r in missing:
                vec_index.upsert('fact:'+str(r['id']), r['summary'], scope_key=scope_key, preview=r['summary'], db=db)

            candidates={}
            if words:
                match=' OR '.join('"'+w.replace('"','""')+'"' for w in words)
                fts_rows=db.execute('''SELECT f.*,bm25(tulpa_fact_fts) rank FROM tulpa_facts f JOIN tulpa_fact_fts ON f.id=tulpa_fact_fts.rowid
                  WHERE f.scope_id=? AND f.valid=1 AND tulpa_fact_fts MATCH ? ORDER BY rank,f.updated DESC LIMIT 12''',(scope['id'],match)).fetchall()
                for idx,row in enumerate(fts_rows):
                    candidates[row['id']]=(row, 1.0 - idx * 0.04)

            if query_text.strip():
                vec_hits=vec_index.search(query_text, scope_key=scope_key, top_k=12, min_score=0.06, db=db)
                hit_ids=[int(h['item_id'].split(':',1)[1]) for h in vec_hits if h['item_id'].startswith('fact:') and h['item_id'].split(':',1)[1].isdigit()]
                vec_scores={int(h['item_id'].split(':',1)[1]):float(h['score']) for h in vec_hits if h['item_id'].startswith('fact:') and h['item_id'].split(':',1)[1].isdigit()}
                if hit_ids:
                    placeholders=','.join('?' for _ in hit_ids)
                    v_rows=db.execute(f'SELECT * FROM tulpa_facts WHERE scope_id=? AND valid=1 AND id IN ({placeholders})',(scope['id'],*hit_ids)).fetchall()
                    for row in v_rows:
                        base_score=candidates[row['id']][1] if row['id'] in candidates else 0.0
                        candidates[row['id']]=(row, base_score + vec_scores.get(row['id'],0.0) * 1.15)

            if not candidates:
                return []
            rows=[pair[0] for pair in sorted(candidates.values(), key=lambda x: (-x[1], -float(x[0]['updated'] or 0)))]
            result=[];used=0
            for row in rows:
                refs=[];valid=True
                for source in db.execute('SELECT * FROM tulpa_fact_sources WHERE fact_id=?',(row['id'],)):
                    if source['message_id'] is not None:
                        original=db.execute('SELECT * FROM messages WHERE id=? AND platform=? AND conversation_id=?',
                            (source['message_id'],target['platform'],target['conversation_id'])).fetchone()
                        valid=bool(original and source_fingerprint(original)==source['fingerprint'])
                        if valid:refs.append(dict(message_id=original['source_id'],sender=original['sender_id'],timestamp=original['timestamp']))
                    else:
                        original=db.execute('SELECT manual FROM tulpa_scopes WHERE id=?',(source['legacy_scope_id'],)).fetchone()
                        valid=bool(original and fingerprint(original[0])==source['fingerprint'])
                        if valid:refs.append(dict(legacy_scope_id=source['legacy_scope_id']))
                    if not valid:break
                if not valid or not refs:continue
                item=dict(id=row['id'],revision=row['revision'],valid=True,summary=row['summary'],keywords=row['keywords'],proposer=row['proposer'],nature=row['nature'],event_time=row['event_time'],sources=refs)
                size=len(dump(item))
                if used+size>max_chars:continue
                result.append(item);used+=size
                if len(result)>=min(8,limit):break
            return result
    def version(self,target):
        with _runtime_sequence(),self.store.connect() as db:
            row=db.execute('SELECT id,manual FROM tulpa_scopes WHERE platform=? AND conversation_id=?',(target['platform'],target['conversation_id'])).fetchone()
            control=db.execute('SELECT enabled,epoch FROM tulpa_control WHERE id=1').fetchone()
            if not row:
                return tuple(control)+(-1,)
            # Track explicit manual memory and durable facts (not background automatic
            # summary consolidations on tulpa_scopes.revision) so routine automatic
            # batch updates never invalidate in-flight replies or filter history.
            fact_sig=db.execute(
                'SELECT count(*),coalesce(sum(revision),0),coalesce(sum(valid),0),coalesce(max(updated),0) '
                'FROM tulpa_facts WHERE scope_id=?',(row['id'],)
            ).fetchone()
            manual_sig=fingerprint(row['manual'] or '')[:16]
            return tuple(control)+(manual_sig,tuple(fact_sig))
    def listing(self,sid):
        with _runtime_sequence(),self.store.connect() as db:
            result=[]
            for row in db.execute('SELECT * FROM tulpa_facts WHERE scope_id=? ORDER BY updated DESC,id DESC LIMIT 100',(sid,)):
                item=dict(row);item['sources']=[dict(r) for r in db.execute('SELECT * FROM tulpa_fact_sources WHERE fact_id=?',(row['id'],))];result.append(item)
            return result
    def update(self,fid,summary,revision,*,delete=False,source_id=None,target=None,operator=None):
        if not delete and (not isinstance(summary,str) or not 1<=len(summary.strip())<=800):raise ValueError('梗概须为1至800字。')
        from .store import tokens
        from .vector_store import VectorIndex
        vec_index=VectorIndex(self.store,'facts')
        with _runtime_sequence(),self.store.connect() as db:
            old=db.execute('SELECT * FROM tulpa_facts WHERE id=?',(fid,)).fetchone()
            if not old or old['revision']!=revision:raise ValueError('记忆版本已变化，请刷新。')
            if not delete and not old['valid']:raise ValueError('这条记忆已失效，请通过新的原消息重新记住。')
            source=None
            if source_id is not None:
                scope=db.execute('SELECT platform,conversation_id FROM tulpa_scopes WHERE id=?',(old['scope_id'],)).fetchone()
                if not target or (scope['platform'],scope['conversation_id'])!=(target['platform'],target['conversation_id']):raise ValueError('纠删依据不属于当前来源。')
                source=db.execute('SELECT * FROM messages WHERE platform=? AND conversation_id=? AND source_id=? AND is_self=0 AND sender_id=?',
                    (scope['platform'],scope['conversation_id'],str(source_id),str(operator))).fetchone()
                if not source:raise ValueError('纠删操作缺少当前发言者的真实原消息依据。')
            text=old['summary'] if delete else summary.strip()
            db.execute('UPDATE tulpa_facts SET summary=?,keywords=?,valid=?,revision=revision+1,updated=? WHERE id=?',
                (text,tokens(text),0 if delete else 1,time.time(),fid))
            if delete:
                vec_index.delete('fact:'+str(fid), db=db)
            else:
                vec_index.upsert('fact:'+str(fid), text, scope_key='fact:'+str(old['scope_id']), preview=text, db=db)
            if source is not None:
                from .tulpa import fingerprint as source_fingerprint
                if not db.execute('SELECT 1 FROM tulpa_fact_sources WHERE fact_id=? AND message_id=?',(fid,source['id'])).fetchone():
                    db.execute('INSERT INTO tulpa_fact_sources VALUES(?,?,NULL,?)',(fid,source['id'],source_fingerprint(source)))
            db.execute('''UPDATE tulpa_scopes SET valid=0 WHERE id=? AND EXISTS (
              SELECT 1 FROM tulpa_memory_sources s JOIN tulpa_retired_memory_messages r
              ON s.scope_id=r.scope_id AND s.message_id=r.message_id WHERE s.scope_id=?)''',
              (old['scope_id'], old['scope_id']))
            from .growth_evidence import retire_memory_exchanges
            retire_memory_exchanges(db, old['scope_id'])
            db.execute('INSERT INTO tulpa_history(scope_id,kind,body,created_at,details) VALUES(?,?,?,?,?)',
                (old['scope_id'],'fact_delete' if delete else 'fact_edit','',time.time(),dump(dict(fact_id=fid,revision=revision,source_id=source_id,operator=operator))))
            return dict(id=fid,valid=not delete,revision=revision+1)

_NOISY_FACT_RE = re.compile(
    r'```|https?://|^\s*【[^】]{1,24}】|'
    r'(?:改成|替换成|标点先别动|role\s*和\s*content|字段格式|测试用例|示例[:：])'
)
_INTERROGATIVE_END_RE = re.compile(r'[?？]\s*$')
_DURABLE_IDENTITY_RE = re.compile(
    r'我(?:叫|名叫|是|来自|在[^，。！？\n]{1,12}(?:工作|上班|上学|读书|读研|生活|住))|'
    r'大家叫我|其实我养了|我家(?:猫|狗|宠物)叫|我换了新(?:电脑|手机|显卡|键盘|显示器)|我用的是'
)
_DURABLE_PREF_RE = re.compile(
    r'我(?:平时|一般|向来|比较|超|最|一直|长期|通常|确实|实在)?'
    r'(?:喜欢|爱吃|爱喝|偏好|习惯|不吃|不能吃|忌口|过敏|讨厌|不喜欢)'
)
_DURABLE_PLAN_RE = re.compile(
    r'我们(?:约定|说好|决定)|大家(?:约定|决定)|'
    r'(?:以后|每周|每天|每月|下周|这周)[^，。！？\n]{0,16}(?:一起|说好|记得|打游戏|开黑)|'
    r'一起(?:经历|参加|完成)'
)


def stable(text):
    """Conservative local extraction; no model per inbound, no bot self-facts."""
    raw = str(text or '').strip()
    if not raw or len(raw) > 500 or _NOISY_FACT_RE.search(raw):
        return None
    explicit_remember = bool(re.match(r'^(?:请|帮我)?记住[，,：:\s]*', raw))
    if _INTERROGATIVE_END_RE.search(raw) and not explicit_remember:
        return None
    relationship = re.search(
        r'我和[^，。！？\n]{1,24}是(?:同学|同事|朋友|室友|兄弟|姐妹)|'
        r'[^，。！？\n]{1,24}是我的(?:同学|同事|朋友|室友|哥哥|姐姐|弟弟|妹妹|老师|学生)',
        raw,
    )
    identity = _DURABLE_IDENTITY_RE.search(raw)
    pref = _DURABLE_PREF_RE.search(raw)
    plan = _DURABLE_PLAN_RE.search(raw)
    if not (relationship or identity or pref or plan or explicit_remember):
        return None
    if not (relationship or plan) and re.search(r'(?:吗|呢|是不是|好不好)\s*$', raw) and not explicit_remember:
        return None
    if re.search(r'开玩笑|玩笑|说笑|哈哈', raw):
        nature = 'joke'
    elif re.search(r'听说|据说|转述|别人说', raw):
        nature = 'reported'
    elif re.search(r'可能|猜测|也许|待确认', raw):
        nature = 'unverified'
    elif relationship:
        nature = 'relationship'
    elif re.search(r'约定|说好|决定|以后|每周|下周|这周', raw):
        nature = 'agreement'
    elif '一起' in raw:
        nature = 'experience'
    elif pref:
        nature = 'preference'
    else:
        nature = 'explicit'
    return dict(nature=nature, summary=' '.join(raw.split())[:220])
