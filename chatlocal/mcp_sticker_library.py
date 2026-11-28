"""Scoped sticker knowledge, bounded local originals and receipt-based usage.

No QQ/network access here. A note is not proof of seeing pixels: every reusable
row originates in a successful image read and every reuse verifies the bytes.
"""
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from .mcp_actions import dump

# Group and private conversations now share one sticker library. Group
# original files and notes live under the shared identity so a sticker saved in
# either kind of conversation is available everywhere.
SHARED_GRANT_ID = '__shared_group_stickers__'
SHARED_ACCOUNT = '__shared__'
SHARED_SCOPE_KEY = hashlib.sha256(b'shared-group-sticker-library-v1').hexdigest()


def _format_suffix(image_format, default='.bin'):
    return {'PNG': '.png', 'JPEG': '.jpg', 'GIF': '.gif', 'WEBP': '.webp'}.get(image_format, default)


def local_original_path(access, gid, account, digest, image_format=None):
    if not re.fullmatch('[a-f0-9]{64}',digest):raise ValueError('invalid digest')
    namespace=hashlib.sha256((gid+'\0'+account).encode()).hexdigest()[:32]
    root=access.path.parent/'mcp-chat-library'
    suffix=_format_suffix(image_format,'.bin')
    path=root/namespace/(digest+suffix);legacy=path.with_suffix('.bin')
    if not path.exists() and legacy.exists():path=legacy
    if path.resolve()!=access.path.parent.resolve()/'mcp-chat-library'/namespace/path.name:
        raise ValueError('图库路径已改变，未读取或写入。')
    return path


def local_original_status(access, item, verify=False):
    if not item['local_bytes']:return 'cache'
    try:
        path=local_original_path(access,item['grant_id'],item['account'],item['digest'],
                                 json.loads(item['info']).get('format'))
        if not path.is_file():return 'local_missing'
        if path.stat().st_size!=item['local_bytes']:return 'hash_changed'
        if (verify or dict(item).get('availability')=='hash_changed') and hashlib.sha256(path.read_bytes()).hexdigest()!=item['digest']:return 'hash_changed'
        return 'local'
    except (OSError,ValueError):return 'local_unavailable'


def _conversation_ids(grant):
    values = []
    for item in (grant.get('scope') or {}).get('conversations') or []:
        try:
            value = json.loads(item) if isinstance(item, str) else item
            if isinstance(value, (list, tuple)) and len(value) >= 2:
                values.append(str(value[1]))
        except (TypeError, ValueError):
            continue
    return values


def scope_key(grant):
    if any(':group:' in value for value in _conversation_ids(grant)):
        return SHARED_SCOPE_KEY
    return hashlib.sha256(dump(grant['scope']).encode()).hexdigest()


def terms(text, limit=128):
    """A small inverted index, not a vector model or a full-library scan."""
    out = []
    for word in re.findall(r'[a-z0-9_]+|[\u3400-\u9fff]+', str(text).casefold()[:2000]):
        parts = [word[:32]] if word.isascii() or len(word) < 2 else [word[i:i+2] for i in range(len(word)-1)]
        for part in parts:
            if part not in out:out.append(part)
            if len(out) >= limit:return out
    return out


def tidy(value, limit):
    return ' '.join(str(value).split())[:limit]


def note_fields(args):
    return dict(description=tidy(args.get('description', ''), 200),
                tags=list(dict.fromkeys(tidy(t, 24) for t in args.get('tags', []) if tidy(t, 24)))[:12],
                emotion=tidy(args.get('emotion', ''), 80), usage=tidy(args.get('usage', ''), 160),
                avoid=tidy(args.get('avoid', ''), 160), uncertainty=tidy(args.get('uncertainty', ''), 160))


class StickerLibrary:
    def __init__(self, media):
        self.media, self.access = media, media.access
        self.root = self.access.path.parent / 'mcp-chat-library'
        self.lock = threading.RLock()
        self.legacy_checked = set()
        self.policy = dict(candidate_limit=8, rotation_seconds=1800, cooldown_seconds=10,
                           scope_mib=128, total_mib=256)
        bounds = dict(candidate_limit=(1,20), rotation_seconds=(60,86400), cooldown_seconds=(10,3600),
                      scope_mib=(6,512), total_mib=(6,2048))
        try:
            config = json.loads((self.access.path.parent/'mcp-stickers-policy.json').read_text('utf-8'))
            for key, (low, high) in bounds.items():
                if type(config.get(key)) is int:self.policy[key] = max(low, min(high, config[key]))
        except (OSError, ValueError, AttributeError):pass
        with self.access.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS sticker_library(
                    grant_id TEXT NOT NULL, account TEXT NOT NULL, digest TEXT NOT NULL,
                    scope_key TEXT NOT NULL, source_cid TEXT NOT NULL, source_ref TEXT NOT NULL,
                    origin TEXT NOT NULL, seen_at REAL NOT NULL, info TEXT NOT NULL,
                    semantic TEXT NOT NULL DEFAULT '{}', ready INTEGER NOT NULL DEFAULT 0, local_bytes INTEGER NOT NULL DEFAULT 0,
                    qq_id TEXT NOT NULL DEFAULT '', use_count INTEGER NOT NULL DEFAULT 0,
                    last_used REAL NOT NULL DEFAULT 0, last_state TEXT NOT NULL DEFAULT '',
                    last_attempt REAL NOT NULL DEFAULT 0, availability TEXT NOT NULL DEFAULT 'cache',
                    updated REAL NOT NULL, PRIMARY KEY(grant_id,account,digest));
                CREATE INDEX IF NOT EXISTS sticker_frequent ON sticker_library(grant_id,account,scope_key,use_count DESC,digest);
                CREATE INDEX IF NOT EXISTS sticker_rotation ON sticker_library(grant_id,account,scope_key,digest);
                CREATE TABLE IF NOT EXISTS sticker_terms(
                    grant_id TEXT NOT NULL, account TEXT NOT NULL, term TEXT NOT NULL, digest TEXT NOT NULL,
                    PRIMARY KEY(grant_id,account,term,digest));
                CREATE TABLE IF NOT EXISTS sticker_collections(
                    grant_id TEXT NOT NULL,account TEXT NOT NULL,digest TEXT NOT NULL,operation_id TEXT NOT NULL,
                    PRIMARY KEY(grant_id,account,digest));
                CREATE TABLE IF NOT EXISTS sticker_usage(
                    operation_id TEXT PRIMARY KEY,grant_id TEXT NOT NULL,account TEXT NOT NULL,
                    digest TEXT NOT NULL,at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS sticker_diagnostics(
                    session_id TEXT NOT NULL,code TEXT NOT NULL,count INTEGER NOT NULL DEFAULT 0,
                    at REAL NOT NULL,metrics TEXT NOT NULL DEFAULT '{}',PRIMARY KEY(session_id,code));
                CREATE TABLE IF NOT EXISTS sticker_offers(
                    session_id TEXT PRIMARY KEY,at REAL NOT NULL,count INTEGER NOT NULL,send_attempts INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS sticker_shared_meta(
                    key TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS generated_media_turns(
                    session_id TEXT NOT NULL,event_id TEXT NOT NULL,tool_name TEXT NOT NULL,
                    aid TEXT NOT NULL,state TEXT NOT NULL,result TEXT NOT NULL,created REAL NOT NULL,
                    PRIMARY KEY(session_id,event_id));
            ''')
            if 'ready' not in {r['name'] for r in db.execute('PRAGMA table_info(sticker_library)')}:
                db.execute('ALTER TABLE sticker_library ADD COLUMN ready INTEGER NOT NULL DEFAULT 0')
            db.executescript('''
                CREATE INDEX IF NOT EXISTS sticker_ready_frequent ON sticker_library(grant_id,account,scope_key,ready,use_count DESC,digest);
                CREATE INDEX IF NOT EXISTS sticker_ready_rotation ON sticker_library(grant_id,account,scope_key,ready,digest);
            ''')
        self.migrate_shared()
        self.reconcile_local()

    def reconcile_local(self):
        """Keep visual knowledge; repair originals only from matching local bytes."""
        with self.access.connect() as db:
            rows=[dict(r) for r in db.execute('SELECT * FROM sticker_library WHERE local_bytes>0')]
        result=dict(checked=len(rows),available=0,restored=0,missing=0,changed=0)
        missing=[]
        with self.access.connect() as db:
            for item in rows:
                state=local_original_status(self.access,item,verify=True)
                if state=='local':result['available']+=1
                else:missing.append(item)
                if state!=item['availability']:
                    db.execute('UPDATE sticker_library SET availability=? WHERE grant_id=? AND account=? AND digest=?',
                               (state,item['grant_id'],item['account'],item['digest']))
        # Index folder originals once. Never fetch QQ or the network to repair.
        recoverable={}
        wanted={x['digest'] for x in missing if x['grant_id']==SHARED_GRANT_ID}
        if wanted and self.root.is_dir():
            for current,dirs,names in os.walk(self.root,followlinks=False):
                dirs[:]=[d for d in dirs if not (Path(current)/d).is_symlink()]
                for name in names:
                    path=Path(current)/name
                    try:
                        if path.is_symlink() or path.resolve()!=path or not 0<path.stat().st_size<=6*1024**2:continue
                        raw=path.read_bytes();digest=hashlib.sha256(raw).hexdigest()
                        if digest in wanted:recoverable[digest]=raw
                    except OSError:continue
        for item in missing:
            restored=False
            if item['grant_id']==SHARED_GRANT_ID:
                raw=recoverable.get(item['digest'])
                if raw is None:
                    cache=self.access.path.parent/'mcp-chat-media'/(item['digest']+'.bin')
                    try:
                        if cache.resolve()==cache and cache.is_file() and 0<cache.stat().st_size<=6*1024**2:
                            raw=cache.read_bytes()
                    except OSError:raw=None
                if raw is not None and hashlib.sha256(raw).hexdigest()==item['digest']:
                    try:
                        restored=self.pin({},dict(conversation_id=item['source_cid']),item,raw)['state']=='SAVED'
                    except (OSError,ValueError):pass
            if restored:result['restored']+=1
            elif local_original_status(self.access,item)=='hash_changed':result['changed']+=1
            else:result['missing']+=1
        with self.access.connect() as db:
            result['shared_available']=db.execute("SELECT count(*) FROM sticker_library WHERE grant_id=? AND local_bytes>0 AND availability='local'",(SHARED_GRANT_ID,)).fetchone()[0]
            result['shared_missing']=db.execute("SELECT count(*) FROM sticker_library WHERE grant_id=? AND local_bytes>0 AND availability<>'local'",(SHARED_GRANT_ID,)).fetchone()[0]
        return result

    def identity(self, grant, row):
        return SHARED_GRANT_ID, SHARED_ACCOUNT

    def library_scope_key(self, grant, row):
        return SHARED_SCOPE_KEY

    def find(self, grant, row, digest):
        with self.access.connect() as db:
            found = db.execute('SELECT * FROM sticker_library WHERE grant_id=? AND account=? AND digest=?',
                               (*self.identity(grant,row),digest)).fetchone()
        return dict(found) if found else None

    def valid(self, grant, item):
        if not item:
            return False
        if item['scope_key'] == SHARED_SCOPE_KEY:
            # One shared library for groups and private chats; the current
            # grant's read/send permission is checked by media.guard.
            return True
        if item['scope_key'] != scope_key(grant):return False
        try:self.media.chat.live_target(grant,item['source_cid'])
        except ValueError:return False
        return item['account'] == item['source_cid'].split(':')[0]

    def migrate_shared(self, force=False):
        """One-time consolidation of every sticker into the shared library.

        Group and private rows are merged by digest; per-grant rows/files are
        kept for rollback and the shared copy is what the current code reads.
        The migration is idempotent.
        """
        with self.access.connect() as db:
            done = db.execute("SELECT 1 FROM sticker_shared_meta WHERE key='shared_all_v1'").fetchone()
        if done and not force:
            return 0
        with self.access.connect() as db:
            rows = [dict(r) for r in db.execute(
                "SELECT * FROM sticker_library ORDER BY local_bytes DESC, ready DESC, updated DESC")]
        merged = {}
        for row in rows:
            merged.setdefault(row['digest'], []).append(row)
        migrated = 0
        for digest, items in merged.items():
            best = max(items, key=lambda r: (1 if r['ready'] and json.loads(r['semantic']).get('description') else 0,
                                             r['local_bytes'], r['updated']))
            semantic = json.loads(best['semantic'])
            for row in sorted(items, key=lambda r: r['updated'], reverse=True):
                value = json.loads(row['semantic'])
                if value.get('description') and not value.get('uncertainty'):
                    semantic = value
                    break
            source = None
            for row in sorted(items, key=lambda r: (r['local_bytes'], r['updated']), reverse=True):
                if row['local_bytes'] <= 0:
                    continue
                try:
                    path = self.path(row['grant_id'], row['account'], digest,
                                     image_format=json.loads(row['info']).get('format'))
                    if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == digest:
                        source = (row, path)
                        break
                except (OSError, ValueError, sqlite3.Error):
                    continue
            if source:
                row, path = source
                info = json.loads(row['info'])
                image_format = info.get('format') or {'.jpg':'JPEG','.jpeg':'JPEG','.png':'PNG',
                                                      '.gif':'GIF','.webp':'WEBP'}.get(path.suffix.lower())
                dest = self.path(SHARED_GRANT_ID, SHARED_ACCOUNT, digest, image_format=image_format)
                dest.parent.mkdir(parents=True, exist_ok=True)
                raw = path.read_bytes()
                if not dest.is_file() or hashlib.sha256(dest.read_bytes()).hexdigest() != digest:
                    temp = dest.parent / (uuid.uuid4().hex + '.tmp')
                    temp.write_bytes(raw)
                    os.replace(temp, dest)
                local_bytes = dest.stat().st_size
            else:
                row = best
                info = json.loads(best['info'])
                local_bytes = 0
            ready = 1 if local_bytes > 0 and semantic.get('description') and not semantic.get('uncertainty') else 0
            with self.access.connect() as db:
                db.execute('''INSERT OR REPLACE INTO sticker_library(
                    grant_id,account,digest,scope_key,source_cid,source_ref,origin,seen_at,info,semantic,ready,
                    local_bytes,qq_id,use_count,last_used,last_state,last_attempt,availability,updated)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (SHARED_GRANT_ID, SHARED_ACCOUNT, digest, SHARED_SCOPE_KEY, row['source_cid'],
                     row['source_ref'], row['origin'], row['seen_at'], dump(info), dump(semantic), ready,
                     local_bytes, row['qq_id'], row['use_count'], row['last_used'], row['last_state'],
                     row['last_attempt'], 'local' if local_bytes else row['availability'], time.time()))
                if semantic.get('description'):
                    db.execute('INSERT OR REPLACE INTO chat_sticker_notes VALUES(?,?,?,?,?,?)',
                               (SHARED_GRANT_ID, SHARED_ACCOUNT, digest, semantic.get('description', ''),
                                dump(semantic.get('tags', [])), time.time()))
                    db.execute('DELETE FROM sticker_terms WHERE grant_id=? AND account=? AND digest=?',
                               (SHARED_GRANT_ID, SHARED_ACCOUNT, digest))
                    words = terms(' '.join([semantic.get('description', ''), semantic.get('emotion', ''),
                                            semantic.get('usage', ''), ' '.join(semantic.get('tags', []))]))
                    db.executemany('INSERT OR IGNORE INTO sticker_terms VALUES(?,?,?,?)',
                                   [(SHARED_GRANT_ID, SHARED_ACCOUNT, word, digest) for word in words])
            migrated += 1
        with self.access.connect() as db:
            db.execute("INSERT OR REPLACE INTO sticker_shared_meta VALUES('shared_all_v1',?)",
                       (str(int(time.time())),))
        return migrated

    def path(self, gid, account, digest, *, image_format=None):
        if image_format is None:
            with self.access.connect() as db:
                item=db.execute('SELECT info FROM sticker_library WHERE grant_id=? AND account=? AND digest=?',(gid,account,digest)).fetchone()
            image_format=json.loads(item['info']).get('format') if item else None
        return local_original_path(self.access,gid,account,digest,image_format)

    def remember(self, grant, row, asset, raw, info):
        gid, account = self.identity(grant,row);digest = hashlib.sha256(raw).hexdigest();now = time.time()
        with self.access.connect() as db:
            if not db.execute('SELECT 1 FROM sticker_library WHERE grant_id=? AND account=? AND digest=?',(gid,account,digest)).fetchone():
                count = db.execute('SELECT count(*) FROM sticker_library WHERE grant_id=? AND account=?',(gid,account)).fetchone()[0]
                if count >= 2000:return False  # The image can still be used in this session.
            previous=db.execute('SELECT info,origin FROM sticker_library WHERE grant_id=? AND account=? AND digest=?',(gid,account,digest)).fetchone()
            if previous:
                old_info=json.loads(previous['info'])
                for k,v in info.items():
                    if k in ('manual_filename','manual_filenames') and old_info.get(k):
                        continue
                    old_info[k]=v
                info=old_info
            origin = asset['origin']
            if previous and origin.startswith('workshop:') and not previous['origin'].startswith('workshop:'):
                origin = previous['origin']
            db.execute('''INSERT INTO sticker_library(grant_id,account,digest,scope_key,source_cid,source_ref,origin,seen_at,info,updated)
                VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(grant_id,account,digest) DO UPDATE SET
                scope_key=excluded.scope_key,source_cid=excluded.source_cid,source_ref=excluded.source_ref,
                origin=excluded.origin,seen_at=excluded.seen_at,info=excluded.info,updated=excluded.updated''',
                (gid,account,digest,self.library_scope_key(grant,row),row['conversation_id'],asset['ref'],origin,now,dump(info),now))
        return True

    @staticmethod
    def temporary_generated(item):
        info = json.loads(item['info'])
        return (item['origin'].startswith('workshop:') and not info.get('manual_filename')
                and not info.get('manual_filenames') and not info.get('workshop_saved')
                and item['use_count'] <= 1)

    def keep_generated(self, grant, row, digest):
        with self.lock, self.access.connect() as db:
            item = db.execute('SELECT info FROM sticker_library WHERE grant_id=? AND account=? AND digest=?',
                              (*self.identity(grant, row), digest)).fetchone()
            if item:
                info = json.loads(item['info']); info['workshop_saved'] = True
                db.execute('UPDATE sticker_library SET info=? WHERE grant_id=? AND account=? AND digest=?',
                           (dump(info), *self.identity(grant, row), digest))

    def prune_ephemeral(self, prefix: str, *, keep: int = 40) -> int:
        """Reclaim only disposable workshop output; receipts and saved items survive."""
        if prefix != 'workshop:' or type(keep) is not int or not 0 <= keep <= 2000:
            raise ValueError('临时梗图回收范围无效。')
        removed = 0
        with self.lock, self.access.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            rows = db.execute("SELECT l.* FROM sticker_library l WHERE origin LIKE ? "
                "AND availability='local' AND use_count<=1 AND last_state NOT IN ('UNKNOWN','EXECUTING') "
                "AND NOT EXISTS(SELECT 1 FROM operations o WHERE o.state IN ('UNKNOWN','EXECUTING') "
                "AND json_extract(o.params,'$.sha256')=l.digest) "
                "AND NOT EXISTS(SELECT 1 FROM generated_media_turns t JOIN chat_media_assets a ON a.id=t.aid "
                "WHERE t.state IN ('UNKNOWN','EXECUTING') AND a.digest=l.digest) "
                "ORDER BY last_used DESC,seen_at DESC,digest", (prefix+'%',)).fetchall()
            disposable = [item for item in rows if self.temporary_generated(item)]
            for item in disposable[keep:]:
                path = self.path(item['grant_id'], item['account'], item['digest'],
                                 image_format=json.loads(item['info']).get('format'))
                if path.resolve() != path:
                    continue
                # On Windows a viewer may hold an original open: keep the row to retry later.
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    continue
                identity = (item['grant_id'], item['account'], item['digest'])
                for table in ('sticker_terms', 'chat_sticker_notes', 'sticker_library'):
                    db.execute('DELETE FROM '+table+' WHERE grant_id=? AND account=? AND digest=?', identity)
                # Generated asset handles are disposable too; operations remain as audit evidence.
                db.execute("DELETE FROM chat_media_assets WHERE digest=? AND origin LIKE 'workshop:%'", (item['digest'],))
                other = db.execute('SELECT 1 FROM chat_media_assets WHERE digest=? UNION ALL '
                                   'SELECT 1 FROM sticker_library WHERE digest=? LIMIT 1',
                                   (item['digest'], item['digest'])).fetchone()
                if not other:
                    cache = self.access.path.parent/'mcp-chat-media'/(item['digest']+'.bin')
                    if cache.resolve() == cache:
                        try: cache.unlink(missing_ok=True)
                        except OSError: pass
                removed += 1
        return removed

    def verified_bytes(self, grant, row, item):
        if not item or not self.valid(grant,item):return None,'source_scope_invalid'
        try:
            path = self.path(item['grant_id'],item['account'],item['digest'])
            if item['local_bytes']:
                if not path.is_file():return None,'local_missing'
                if path.stat().st_size > 6*1024*1024:return None,'hash_changed'
                raw = path.read_bytes()
                return (raw,'local') if hashlib.sha256(raw).hexdigest()==item['digest'] else (None,'hash_changed')
            raw = self.media.cached(item['digest'])
            return (raw,'cache') if raw is not None else (None,'cache_missing')
        except (OSError,ValueError):return None,'local_unavailable'

    def present(self, grant, item, image_format=None):
        """Cheap availability check for listing; the send path verifies SHA-256."""
        if not item or not self.valid(grant,item):return 'source_scope_invalid'
        return local_original_status(self.access,item)

    def catalog(self, grant, row, limit=50):
        """All ready originals with a display name, for name-based choice."""
        gid,account=self.identity(grant,row)
        with self.access.connect() as db:
            rows=db.execute('SELECT * FROM sticker_library WHERE grant_id=? AND account=? AND ready=1 AND local_bytes>0 '
                            'ORDER BY digest LIMIT 2000',(gid,account)).fetchall()
        items=[]
        for item in rows:
            if self.temporary_generated(item):continue
            sem=json.loads(item['semantic'])
            if not sem.get('description') or sem.get('uncertainty'):continue
            info=json.loads(item['info'])
            if self.present(grant,item,info.get('format'))!='local':continue
            name=info.get('manual_filename','') or self.path(gid,account,item['digest']).name
            if not isinstance(name,str):continue
            items.append(dict(filename=name,description=sem.get('description','')[:120],
                              emotion=sem.get('emotion','')[:20],tags=list(sem.get('tags') or [])[:3]))
        return dict(items=items[:limit],total=len(items),truncated=len(items)>limit)

    def find_by_name(self, grant, row, name):
        """Resolve one display name among ready, described local originals."""
        if not isinstance(name,str) or not name.strip() or len(name)>120:
            raise ValueError('表情名称无效。')
        value=name.strip().casefold().split('：',1)[0].strip();gid,account=self.identity(grant,row)
        with self.access.connect() as db:
            rows=db.execute('SELECT * FROM sticker_library WHERE grant_id=? AND account=? AND ready=1 AND local_bytes>0 LIMIT 2000',
                            (gid,account)).fetchall()
        exact=[];stems=[];basenames=[]
        for item in rows:
            info=json.loads(item['info'])
            full_name=self.path(gid,account,item['digest'],image_format=info.get('format')).name
            short_name=item['digest'][:12]+_format_suffix(info.get('format'),'.png')
            names=[info.get('manual_filename',''),full_name,short_name]
            aliases=info.get('manual_filenames',[])
            if isinstance(aliases,list):names.extend(aliases)
            for raw in names:
                if not isinstance(raw,str) or not raw.strip():continue
                normalized=raw.strip().casefold()
                if normalized==value:
                    exact.append(dict(item));break
                if os.path.splitext(normalized)[0]==value:
                    stems.append(dict(item));break
                base_norm=os.path.basename(normalized.replace('\\','/'))
                base_stem=os.path.splitext(base_norm)[0]
                stripped_stem=re.sub(r'^\d{1,4}[_-]+','',base_stem)
                if base_norm==value or base_stem==value or (stripped_stem and stripped_stem==value):
                    basenames.append(dict(item));break
        matches=exact or stems or basenames
        if not matches:raise ValueError('本地表情目录没有这个名称。')
        if len(matches)>1:raise ValueError('有多个同名表情，请先改成唯一名称。')
        if self.present(grant,matches[0])!='local':raise ValueError('这张表情的原件缺失或已变化，请恢复原图后再发送。')
        return matches[0]

    def pin(self, grant, row, item, raw):
        if hashlib.sha256(raw).hexdigest()!=item['digest']:raise ValueError('图片内容变化，请重新看图。')
        import io
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as image:image_format=image.format
        if image_format not in ('PNG','JPEG','GIF','WEBP'):raise ValueError('不支持的本地表情格式。')
        gid, account = self.identity(grant,row);path = self.path(gid,account,item['digest'],image_format=image_format)
        # Keep the reservation and filesystem replacement serialized across processes.
        with self.lock, self.access.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT local_bytes FROM sticker_library WHERE grant_id=? AND account=? AND digest=?',(gid,account,item['digest'])).fetchone()
            used = db.execute("SELECT coalesce(sum(local_bytes),0) FROM sticker_library WHERE grant_id=? AND account=? AND availability='local'",(gid,account)).fetchone()[0]
            total = db.execute("SELECT coalesce(sum(local_bytes),0) FROM sticker_library WHERE availability='local'").fetchone()[0]
            extra = len(raw)-(old[0] if old and local_original_status(self.access,item)=='local' else 0)
            if used+extra>self.policy['scope_mib']*1024**2 or total+extra>self.policy['total_mib']*1024**2:
                return dict(state='FAILED',code='local_capacity',note='本地图库已达容量上限；已有原件未被删除。')
            path.parent.mkdir(parents=True,exist_ok=True);temp = path.parent/(uuid.uuid4().hex+'.tmp')
            try:
                temp.write_bytes(raw);os.replace(temp,path)
                raw_info = json.loads(item['info']) if isinstance(item['info'], str) else dict(item['info'])
                info=dict(raw_info,format=image_format)
                db.execute("UPDATE sticker_library SET local_bytes=?,availability='local',info=? WHERE grant_id=? AND account=? AND digest=?",(len(raw),dump(info),gid,account,item['digest']))
            finally:temp.unlink(missing_ok=True)
        return dict(state='SAVED',bytes=len(raw),sha256=item['digest'],relative_path=path.relative_to(self.access.path.parent).as_posix())

    def note(self, grant, row, asset, args):
        item = self.find(grant,row,asset['digest'])
        raw, state = self.verified_bytes(grant,row,item)
        if raw is None:raise ValueError('原件或已看图依据不可用，请重新 read_chat_sticker 后再记笔记。')
        fields = note_fields(args);gid,account = self.identity(grant,row);now = time.time()
        with self.access.connect() as db:
            db.execute('INSERT OR REPLACE INTO chat_sticker_notes VALUES(?,?,?,?,?,?)',(gid,account,asset['digest'],fields['description'],dump(fields['tags']),now))
            db.execute('UPDATE sticker_library SET semantic=?,ready=?,updated=? WHERE grant_id=? AND account=? AND digest=?',(dump(fields),int(bool(fields['description'] and not fields['uncertainty'])),now,gid,account,asset['digest']))
            db.execute('DELETE FROM sticker_terms WHERE grant_id=? AND account=? AND digest=?',(gid,account,asset['digest']))
            db.executemany('INSERT OR IGNORE INTO sticker_terms VALUES(?,?,?,?)',
                           [(gid,account,word,asset['digest']) for word in terms(' '.join([fields['description'],fields['emotion'],fields['usage'],*fields['tags']]))])
        return dict(state='SAVED',reusable=bool(fields['description'] and not fields['uncertainty']),resource=state)

    def hydrate_legacy(self, grant, row):
        """Bounded, one-time adoption of active legacy seen handles; notes alone never qualify."""
        if row['id'] in self.legacy_checked:return
        gid,account=self.identity(grant,row)
        with self.access.connect() as db:
            rows=db.execute('''SELECT a.*,n.description note,n.tags FROM chat_media_assets a
                JOIN chat_sticker_notes n ON n.digest=a.digest AND n.grant_id=? AND n.account=?
                WHERE a.session_id=? AND a.seen=1 AND NOT EXISTS
                (SELECT 1 FROM sticker_library l WHERE l.grant_id=? AND l.account=? AND l.digest=a.digest) LIMIT 8''',
                (gid,account,row['id'],gid,account)).fetchall()
        migrated=0
        for entry in rows:
            raw=self.media.cached(entry['digest'])
            if raw is not None:
                asset=dict(entry)
                if self.remember(grant,row,asset,raw,{}):
                    self.note(grant,row,asset,dict(description=entry['note'],tags=json.loads(entry['tags'])))
                    migrated+=1
        if len(rows)<8 or not migrated:
            if len(self.legacy_checked)>2000:self.legacy_checked.clear()
            self.legacy_checked.add(row['id'])

    @staticmethod
    def handle_id(row, item):
        return hashlib.sha256((row['id']+'\0library:'+item['digest']).encode()).hexdigest()[:32]

    def handle(self, grant, row, item):
        raw,state=self.verified_bytes(grant,row,item)
        if raw is None:return None,state
        semantic=json.loads(item['semantic'])
        aid=self.media.upsert(row['id'],'library:'+item['digest'],{},semantic.get('description',''))
        with self.access.connect() as db:
            db.execute('UPDATE chat_media_assets SET seen=?,digest=? WHERE id=?',
                       (int(bool(semantic.get('description') and not semantic.get('uncertainty'))),item['digest'],aid))
        return aid,state

    def pool(self, grant, row, text, now):
        gid,account=self.identity(grant,row);key=self.library_scope_key(grant,row);pool={}
        def add(rows, reason):
            for r in rows:
                if self.temporary_generated(r):continue
                if r['digest'] not in pool:pool[r['digest']]=(dict(r),reason)
        with self.access.connect() as db:
            for word in terms(text,12):
                add(db.execute('''SELECT l.* FROM sticker_terms t JOIN sticker_library l
                    ON l.grant_id=t.grant_id AND l.account=t.account AND l.digest=t.digest
                    WHERE t.grant_id=? AND t.account=? AND t.term=? AND l.scope_key=? AND l.ready=1 LIMIT 4''',(gid,account,word,key)), 'context')
                if len(pool)>=12:break
            add(db.execute('SELECT * FROM sticker_library WHERE grant_id=? AND account=? AND scope_key=? AND ready=1 ORDER BY use_count DESC,digest LIMIT 8',(gid,account,key)), 'frequent')
            cursor=hashlib.sha256(f'{gid}:{int(now//self.policy["rotation_seconds"])}'.encode()).hexdigest()
            rot=list(db.execute('SELECT * FROM sticker_library WHERE grant_id=? AND account=? AND scope_key=? AND ready=1 AND digest>=? ORDER BY digest LIMIT 8',(gid,account,key,cursor)))
            if len(rot)<8:rot+=list(db.execute('SELECT * FROM sticker_library WHERE grant_id=? AND account=? AND scope_key=? AND ready=1 AND digest<? ORDER BY digest LIMIT ?',(gid,account,key,cursor,8-len(rot))))
            add(rot,'rotation')
            # A user-supplied filename is a search hint, not visual knowledge.
            # Only consider bounded local entries in this exact authorization.
            words=set(terms(text,32));unmatched=[]
            for entry in db.execute('SELECT * FROM sticker_library WHERE grant_id=? AND account=? AND scope_key=? AND ready=0 AND local_bytes>0 ORDER BY updated DESC LIMIT 2000',(gid,account,key)):
                info=json.loads(entry['info']);name=info.get('manual_filename','')
                if not isinstance(name,str) or not name:continue
                stem=os.path.splitext(name)[0]
                if words.intersection(terms(stem,32)):
                    add([entry],'filename_hint')
                    if sum(1 for _,why in pool.values() if why=='filename_hint')>=4:break
                elif len(unmatched)<20:unmatched.append(entry)
            # If nothing matches by name, offer one rotating unknown original;
            # the model decides whether the situation warrants looking at it.
            if unmatched and not any(why=='filename_hint' for _,why in pool.values()):
                index=int(hashlib.sha256(f'{gid}:{int(now//self.policy["rotation_seconds"])}'.encode()).hexdigest(),16)%len(unmatched)
                add([unmatched[index]],'filename_hint')
            # Augment context pool with multimodal CLIP + embedded vector matches.
            if str(text or '').strip():
                try:
                    from .sticker_vision_index import rank_stickers_multimodal
                    vscores=rank_stickers_multimodal(self.access,text,top_k=12)
                    if vscores:
                        ordered=sorted(vscores.items(),key=lambda kv:(-kv[1],kv[0]))[:8]
                        for vd,_ in ordered:
                            vrow=db.execute('SELECT * FROM sticker_library WHERE grant_id=? AND account=? AND scope_key=? AND ready=1 AND digest=?',(gid,account,key,vd)).fetchone()
                            if vrow:add([vrow],'context')
                except Exception:
                    pass
        # Reserve one of the few slots for rotation, even when many matches exist.
        ranked=list(pool.values());limit=self.policy['candidate_limit']
        context=[x for x in ranked if x[1]=='context']
        frequent=[x for x in ranked if x[1]=='frequent']
        rotation=[x for x in ranked if x[1]=='rotation']
        filename=[x for x in ranked if x[1]=='filename_hint']
        take=max(1,limit-2)
        return context[:take]+filename[:1]+frequent[:1]+rotation+context[take:]+filename[1:]+frequent[1:]

    def candidates(self, grant, row, messages):
        began=time.monotonic();now=time.time();items=[];verified=[];reasons={};scanned=0;checked=0
        code='empty';previous='none'
        try:
            self.media.guard(grant,row['id'],'send_chat_sticker',threading.Event())
        except ValueError:
            return [],dict(code='permission_or_session_unavailable',count=0,remote_calls=0)
        status=self.media.chat.receiver.status()
        if status.get('state')!='connected' or status.get('account')!=row['conversation_id'].split(':')[0]:
            return [],dict(code='source_unavailable',count=0,remote_calls=0)
        with self.access.connect() as db:
            limited=db.execute("SELECT count(*) FROM calls WHERE grant_id=? AND tool='send_chat_sticker' AND at>?",(grant['id'],now-60)).fetchone()[0]>=12
        if limited:return [],dict(code='send_rate_limited',count=0,remote_calls=0)
        self.hydrate_legacy(grant,row)
        text=' '.join(str(m.get('content',''))[:250] for m in messages[-8:] if not m.get('is_self'))
        for item,reason in self.pool(grant,row,text,now):
            scanned+=1;sem=json.loads(item['semantic']);info=json.loads(item['info'])
            name=info.get('manual_filename','') if reason=='filename_hint' else ''
            if (not sem.get('description') or sem.get('uncertainty')) and not name:
                reasons['needs_understanding']=reasons.get('needs_understanding',0)+1;continue
            if item['last_state'] in ('UNKNOWN','EXECUTING') or now-item['last_attempt']<self.policy['cooldown_seconds']:
                reasons['recent_or_unknown']=reasons.get('recent_or_unknown',0)+1;continue
            if checked>=12:break
            checked+=1;availability=self.present(grant,item,info.get('format'))
            if availability not in ('local','cache'):
                reasons[availability]=reasons.get(availability,0)+1;continue
            aid=self.handle_id(row,item);verified.append(item)
            understood=bool(sem.get('description') and not sem.get('uncertainty'))
            note=sem.get('description','')[:120] if understood else '文件名：'+name[:100]+'（仅为文件名，尚未理解画面）'
            items.append(dict(sticker_id=aid,model_note=note,tags=sem.get('tags',[])[:6],
                emotion=sem.get('emotion','')[:60],usage=sem.get('usage','')[:100],avoid=sem.get('avoid','')[:100],
                reason=reason,resource=availability,sendable=understood,use_count=item['use_count'],
                next_step='本地原件存在，发送时会再次校验；可直接 send_chat_sticker。' if understood else '文件名只是线索；确有意使用时先 read_chat_sticker 看图，再根据上下文决定是否发送。'))
            if len(items)>=self.policy['candidate_limit']:break
        with self.access.connect() as db:
            # One transaction for the few offered handles, not a connection and
            # fsync per candidate. No image IO occurs while the write lock is held.
            db.executemany('''INSERT INTO chat_media_assets(id,session_id,origin,ref,digest,seen,description,updated)
                VALUES(?,?,?,'{}',?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                digest=excluded.digest,seen=excluded.seen,description=excluded.description,updated=excluded.updated''',
                [(self.handle_id(row,x),row['id'],'library:'+x['digest'],x['digest'],
                  int(bool(json.loads(x['semantic']).get('description') and not json.loads(x['semantic']).get('uncertainty'))),
                  json.loads(x['semantic']).get('description',''),now) for x in verified])
            db.execute('DELETE FROM chat_media_assets WHERE session_id=? AND id NOT IN (SELECT id FROM chat_media_assets WHERE session_id=? ORDER BY updated DESC LIMIT 1500)',(row['id'],row['id']))
            old=db.execute('SELECT * FROM sticker_offers WHERE session_id=?',(row['id'],)).fetchone()
            if old and old['count']:previous='send_called' if old['send_attempts'] else 'no_send_observed'
            db.execute('INSERT OR REPLACE INTO sticker_offers VALUES(?,?,?,0)',(row['id'],now,len(items)))
            db.execute('DELETE FROM sticker_offers WHERE session_id IN (SELECT session_id FROM sticker_offers ORDER BY at DESC LIMIT -1 OFFSET 2000)')
        code='available' if items else 'no_eligible_candidates' if scanned else 'empty'
        if code=='empty':
            with self.access.connect() as db:
                exists=db.execute('SELECT 1 FROM sticker_library WHERE grant_id=? AND account=? AND scope_key=? LIMIT 1',(*self.identity(grant,row),self.library_scope_key(grant,row))).fetchone()
                legacy=db.execute('SELECT 1 FROM chat_sticker_notes WHERE grant_id=? AND account=? LIMIT 1',self.identity(grant,row)).fetchone()
            if exists:code='no_understood_candidates'
            elif legacy:code='legacy_notes_need_view'
        metrics=dict(code=code,count=len(items),examined=scanned,hash_checks=0,remote_calls=0,
                     previous_offer=previous,excluded=reasons,elapsed_ms=round((time.monotonic()-began)*1000,2))
        self.diagnose(row['id'],'candidates_'+code,metrics)
        # A revoked grant may not receive notes after disk verification.
        self.media.guard(grant,row['id'],'send_chat_sticker',threading.Event())
        return items,metrics

    def record_attempt(self, db, grant, row, digest, oid):
        gid,account=self.identity(grant,row)
        db.execute("UPDATE sticker_library SET last_state='EXECUTING',last_attempt=? WHERE grant_id=? AND account=? AND digest=?",(time.time(),gid,account,digest))

    def observe_send(self, grant, sid):
        with self.access.connect() as db:
            db.execute('''UPDATE sticker_offers SET send_attempts=send_attempts+1 WHERE session_id=?
                AND EXISTS(SELECT 1 FROM chat_sessions WHERE id=? AND grant_id=?)''',(sid,sid,grant['id']))

    def record_result(self, db, grant, row, digest, oid, state):
        gid,account=self.identity(grant,row);now=time.time()
        db.execute('UPDATE sticker_library SET last_state=?,last_attempt=? WHERE grant_id=? AND account=? AND digest=?',(state,now,gid,account,digest))
        if state=='SUCCEEDED':
            inserted=db.execute('INSERT OR IGNORE INTO sticker_usage VALUES(?,?,?,?,?)',(oid,gid,account,digest,now)).rowcount
            if inserted:db.execute('UPDATE sticker_library SET use_count=use_count+1,last_used=? WHERE grant_id=? AND account=? AND digest=?',(now,gid,account,digest))

    def diagnose(self, sid, code, metrics=None):
        # Only enumerated codes and numeric/status metrics, never text/URLs/tokens.
        try:
            with self.access.connect() as db:
                db.execute('''INSERT INTO sticker_diagnostics VALUES(?,?,1,?,?)
                    ON CONFLICT(session_id,code) DO UPDATE SET count=count+1,at=excluded.at,metrics=excluded.metrics''',
                    (sid,code,time.time(),dump(metrics or {})))
                db.execute('DELETE FROM sticker_diagnostics WHERE rowid IN (SELECT rowid FROM sticker_diagnostics ORDER BY at DESC LIMIT -1 OFFSET 2000)')
        except (OSError,sqlite3.Error):pass

    def sync_visual_index(self, *, limit=200):
        """Lazily populate pHash/dHash, CLIP vectors and semantic vectors for stickers."""
        from .sticker_vision_index import (
            index_sticker_bytes, initialize_sticker_vision, update_sticker_semantic_vector
        )
        indexed=0
        with self.access.connect() as db:
            initialize_sticker_vision(db)
            rows=db.execute(
                '''SELECT s.digest,s.grant_id,s.account,s.info,s.semantic
                   FROM sticker_library s
                   WHERE s.grant_id=? AND s.local_bytes>0
                   AND NOT EXISTS(SELECT 1 FROM sticker_visual_index v WHERE v.digest=s.digest AND v.phash<>'')
                   ORDER BY s.updated DESC LIMIT ?''',
                (SHARED_GRANT_ID, max(1, int(limit))),
            ).fetchall()
        for r in rows:
            info=json.loads(r['info'])
            sem=json.loads(r['semantic'])
            path=self.path(r['grant_id'],r['account'],r['digest'],image_format=info.get('format'))
            try:
                if not path.is_file():continue
                raw=path.read_bytes()
            except OSError:continue
            name=info.get('manual_filename','') or r['digest'][:12]
            tags=' '.join(str(t) for t in (sem.get('tags') or []) if t)
            sem_text=' | '.join(x for x in (sem.get('description',''), sem.get('emotion',''), tags, sem.get('usage',''), name) if x)
            try:
                index_sticker_bytes(self.access, r['digest'], raw, semantic_text=sem_text)
                indexed+=1
            except Exception:
                continue
        with self.access.connect() as db:
            sem_missing=db.execute(
                '''SELECT s.digest,s.info,s.semantic FROM sticker_library s
                   WHERE s.grant_id=? AND s.ready=1
                   AND NOT EXISTS(SELECT 1 FROM vec_embeddings e WHERE e.namespace='stickers' AND e.item_id=s.digest)
                   LIMIT ?''',
                (SHARED_GRANT_ID, max(1, int(limit))),
            ).fetchall()
            for r in sem_missing:
                info=json.loads(r['info'])
                sem=json.loads(r['semantic'])
                update_sticker_semantic_vector(self.access, r['digest'], sem, filename=info.get('manual_filename',''), db=db)
        return indexed

    def _maybe_sync_visual_index(self, *, cooldown: float = 300.0, limit: int = 80):
        """Sync visual index synchronously only when empty; otherwise refresh asynchronously."""
        state = getattr(self, '_visual_sync_state', None)
        if state is None:
            state = {'at': 0.0, 'running': False, 'lock': threading.Lock()}
            self._visual_sync_state = state
        now = time.time()
        with state['lock']:
            if state['running'] or (now - state['at']) < cooldown:
                return
            state['running'] = True
        try:
            with self.access.connect() as db:
                has_rows = bool(
                    db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sticker_visual_index'").fetchone()
                    and db.execute("SELECT 1 FROM sticker_visual_index LIMIT 1").fetchone()
                )
        except sqlite3.Error:
            has_rows = False
        if not has_rows:
            try:
                res = self.sync_visual_index(limit=limit)
                count = int(res.get('indexed') if isinstance(res, dict) else res or 0)
                if count > 0:
                    with state['lock']:
                        state['at'] = now
            finally:
                with state['lock']:
                    state['running'] = False
            return

        with state['lock']:
            state['at'] = now

        def _bg():
            try:
                self.sync_visual_index(limit=limit)
            except (OSError, ValueError, sqlite3.Error):
                pass
            finally:
                with state['lock']:
                    state['running'] = False

        threading.Thread(target=_bg, name='sticker-visual-sync', daemon=True).start()

    def smart_catalog(self, grant, row, query_text='', *, limit=12, deduplicate_phash=True, max_hamming=5):
        """Return a slimmed Top-K semantic+CLIP+pHash-deduped catalog for LLM prompts."""
        from .sticker_vision_index import (
            hamming_distance, initialize_sticker_vision, rank_stickers_multimodal
        )
        self._maybe_sync_visual_index(cooldown=300.0, limit=80)
        gid, account = self.identity(grant, row)
        key = self.library_scope_key(grant, row)
        with self.access.connect() as db:
            initialize_sticker_vision(db)
            total_ready = int(db.execute(
                'SELECT count(*) FROM sticker_library WHERE grant_id=? AND account=? AND scope_key=? AND ready=1',
                (gid, account, key),
            ).fetchone()[0])
            rows = [
                dict(r)
                for r in db.execute(
                    '''SELECT s.*, COALESCE(v.phash,'') AS phash
                       FROM sticker_library s
                       LEFT JOIN sticker_visual_index v ON v.digest=s.digest
                       WHERE s.grant_id=? AND s.account=? AND s.scope_key=? AND s.ready=1 AND s.local_bytes>0
                       ORDER BY s.use_count DESC, s.updated DESC LIMIT 600''',
                    (gid, account, key),
                ).fetchall()
            ]
        if not rows:
            return dict(items=[], total=total_ready, truncated=False, total_ready=total_ready, limit=limit, slimmed=False)
        by_digest = {r['digest']: r for r in rows}
        scores = {}
        if str(query_text or '').strip():
            scores = rank_stickers_multimodal(
                self.access, query_text, candidate_digests=list(by_digest.keys()), top_k=max(limit * 3, 24)
            )
        ranked_digests = sorted(
            by_digest.keys(),
            key=lambda d: (
                1 if scores.get(d, 0.0) > 0 else 0,
                scores.get(d, 0.0) + (
                    min(0.03, float(by_digest[d].get('use_count') or 0) * 0.003)
                    if scores.get(d, 0.0) > 0
                    else min(0.15, float(by_digest[d].get('use_count') or 0) * 0.02)
                ),
                float(by_digest[d].get('updated') or 0),
                d,
            ),
            reverse=True,
        )
        # Rotate half the non-semantic slots across a fast window + query salt so
        # the same 6 high-use stickers do not monopolize every turn for 30 minutes.
        rotation_slot = []
        if len(rows) > limit:
            rot_count = min(max(2, limit // 2), len(rows))
            bucket = int(time.time() // 90)
            q_salt = int(hashlib.sha256(str(query_text or '').encode('utf-8')).hexdigest()[:8], 16) if str(query_text or '').strip() else 0
            offset = (bucket * 3 + q_salt) % len(rows)
            step = max(1, len(rows) // (rot_count + 1))
            for idx in range(rot_count):
                cand_d = rows[(offset + idx * step) % len(rows)]['digest']
                if cand_d not in rotation_slot:
                    rotation_slot.append(cand_d)
        semantic_hits = [d for d in ranked_digests if scores.get(d, 0.0) > 0]
        ordered = []
        seen_d = set()
        front_keep = max(min(len(semantic_hits), limit - 2), min(2, max(1, limit - len(rotation_slot))))
        for d in ranked_digests[:front_keep] + rotation_slot + ranked_digests:
            if d not in seen_d:
                seen_d.add(d)
                ordered.append(d)

        items = []
        accepted_hashes = []
        skipped_duplicates = 0
        for d in ordered:
            r = by_digest[d]
            sem = json.loads(r['semantic'])
            info = json.loads(r['info'])
            desc = str(sem.get('description') or '').strip()
            if not desc or sem.get('uncertainty'):
                continue
            ph = str(r.get('phash') or '')
            if deduplicate_phash and ph and any(hamming_distance(ph, seen) <= max_hamming for seen in accepted_hashes):
                skipped_duplicates += 1
                continue
            if ph:
                accepted_hashes.append(ph)
            name = str(info.get('manual_filename') or (r['digest'][:12] + _format_suffix(info.get('format'), '.png')))
            items.append(dict(
                digest=r['digest'],
                filename=name,
                description=desc[:120],
                emotion=str(sem.get('emotion') or '')[:60],
                tags=list(sem.get('tags') or [])[:6],
                usage=str(sem.get('usage') or '')[:100],
                avoid=str(sem.get('avoid') or '')[:100],
                use_count=int(r.get('use_count') or 0),
                score=round(float(scores.get(d, 0.0)), 4),
                phash=ph,
                reason='semantic' if scores.get(d, 0.0) > 0 else ('rotation' if d in rotation_slot else 'frequent'),
            ))
            if len(items) >= max(1, int(limit)):
                break
        return dict(
            items=items,
            total=total_ready,
            truncated=total_ready > len(items),
            total_ready=total_ready,
            limit=int(limit),
            slimmed=total_ready > len(items),
            skipped_duplicates=skipped_duplicates,
        )

    def deduplicate_stickers(self, *, apply=False, max_distance=5):
        """Detect (and optionally prune) pHash-duplicate stickers in the shared library."""
        from .sticker_vision_index import scan_duplicate_clusters
        from .vector_store import VectorIndex
        self.sync_visual_index(limit=500)
        clusters = scan_duplicate_clusters(self.access, max_distance=max_distance)
        removed = []
        if apply and clusters:
            vec_index = VectorIndex(self.access, 'stickers')
            with self.access.connect() as db:
                for cluster in clusters:
                    keep = cluster['keep']
                    for item in cluster['items']:
                        d = item['digest']
                        if d == keep:
                            continue
                        row = db.execute(
                            'SELECT grant_id,account,info FROM sticker_library WHERE grant_id=? AND digest=?',
                            (SHARED_GRANT_ID, d),
                        ).fetchone()
                        if not row:
                            continue
                        info = json.loads(row['info'])
                        db.execute('DELETE FROM sticker_library WHERE grant_id=? AND digest=?', (SHARED_GRANT_ID, d))
                        db.execute('DELETE FROM sticker_terms WHERE grant_id=? AND digest=?', (SHARED_GRANT_ID, d))
                        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_sticker_notes'").fetchone():
                            db.execute('DELETE FROM chat_sticker_notes WHERE grant_id=? AND digest=?', (SHARED_GRANT_ID, d))
                        db.execute('DELETE FROM sticker_visual_index WHERE digest=?', (d,))
                        vec_index.delete(d, db=db)
                        path = self.path(row['grant_id'], row['account'], d, image_format=info.get('format'))
                        try:
                            if path.is_file():
                                path.unlink()
                        except OSError:
                            pass
                        removed.append(d)
        return dict(
            clusters=clusters,
            duplicate_groups=len(clusters),
            redundant_count=sum(max(0, c['count'] - 1) for c in clusters),
            applied=bool(apply),
            removed_count=len(removed),
            removed_digests=removed[:100],
        )
