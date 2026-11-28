"""Default-off native collection policy; durable caps across restarts."""
import time
LIMITS=dict(per_hour=3,total=100,backoff_seconds=600,per_response=1)

def initialize(media):
    with media.access.connect() as db:db.executescript('''
    CREATE TABLE IF NOT EXISTS controller_collection_claims(
      operation_key TEXT PRIMARY KEY,account TEXT NOT NULL,at REAL NOT NULL,
      state TEXT NOT NULL DEFAULT 'EXECUTING',digest TEXT NOT NULL DEFAULT '');
    ''')
    with media.access.connect() as db:
        if 'digest' not in {x['name'] for x in db.execute('PRAGMA table_info(controller_collection_claims)')}:
            db.execute("ALTER TABLE controller_collection_claims ADD COLUMN digest TEXT NOT NULL DEFAULT ''")
        if 'scope' not in {x['name'] for x in db.execute('PRAGMA table_info(controller_collection_claims)')}:
            db.execute("ALTER TABLE controller_collection_claims ADD COLUMN scope TEXT NOT NULL DEFAULT ''")

def claim(media,account,key,now,digest='',scope=''):
    initialize(media)
    with media.access.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        old=db.execute('SELECT state FROM controller_collection_claims WHERE operation_key=?',(key,)).fetchone()
        if old:return False  # The established operation layer returns its same receipt.
        if digest and db.execute("SELECT 1 FROM controller_collection_claims WHERE account=? AND digest=? AND scope=? AND state='SUCCEEDED'",(account,digest,scope)).fetchone():
            raise ValueError('这张原件已在本地表情库，无需重复保存。' if account.startswith('local:') else '这张原件已有本账号QQ收藏成功回执，无需重复收藏。')
        rows=db.execute('SELECT at,state FROM controller_collection_claims WHERE account=?',(account,)).fetchall()
        if any(r['state'] in ('UNKNOWN','EXECUTING') for r in rows):raise ValueError('有未核对的收藏，暂不新增。')
        if len(rows)>=LIMITS['total'] or sum(r['at']>now-3600 for r in rows)>=LIMITS['per_hour']:raise ValueError('已到收藏总量或每小时上限。')
        if any(r['state'] in ('FAILED','PARTIAL') and r['at']>now-LIMITS['backoff_seconds'] for r in rows):raise ValueError('收藏失败退避中。')
        db.execute('INSERT INTO controller_collection_claims(operation_key,account,at,state,digest,scope) VALUES(?,?,?,?,?,?)',(key,account,now,'EXECUTING',digest,scope))
        return True

def settle(media,key,value):
    state=(value.get('result',{}).get('qq') or {}).get('state') or value.get('state','UNKNOWN')
    with media.access.connect() as db:db.execute('UPDATE controller_collection_claims SET state=? WHERE operation_key=?',(state,key))
