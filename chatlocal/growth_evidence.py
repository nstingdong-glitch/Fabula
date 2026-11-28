"""Source validity for reflective learning; no model or transport access."""
import json


def initialize(db):
    additions = {
        'growth_exchanges': [('valid', 'INTEGER NOT NULL DEFAULT 1'),
                             ('origin', "TEXT NOT NULL DEFAULT 'model'")],
        'growth_feedback': [('valid', 'INTEGER NOT NULL DEFAULT 1'),
                            ('category', "TEXT NOT NULL DEFAULT 'general'"),
                            ('direction', "TEXT NOT NULL DEFAULT 'neutral'"),
                            ('subject', "TEXT NOT NULL DEFAULT 'general'")],
        'growth_state': [('last_review', 'INTEGER NOT NULL DEFAULT 0')],
    }
    for table, fields in additions.items():
        columns = {r[1] for r in db.execute('PRAGMA table_info(' + table + ')')}
        for name, definition in fields:
            if name in columns:
                continue
            db.execute('ALTER TABLE ' + table + ' ADD COLUMN ' + name + ' ' + definition)
            if table == 'growth_exchanges' and name == 'origin':
                # Old history imports have no provider/delivery provenance.
                db.execute("UPDATE growth_exchanges SET origin='legacy_unknown' WHERE persona='history'")
    db.executescript('''
    CREATE TABLE IF NOT EXISTS growth_invalid_sources(
      bot TEXT NOT NULL,group_id TEXT NOT NULL,source_id TEXT NOT NULL,
      PRIMARY KEY(bot,group_id,source_id));
    CREATE TABLE IF NOT EXISTS growth_reviews(
      id INTEGER PRIMARY KEY,bot TEXT NOT NULL,group_id TEXT NOT NULL,
      exchange_id INTEGER,insight_id INTEGER,rating TEXT NOT NULL,
      comment TEXT NOT NULL DEFAULT '',preferred_reply TEXT NOT NULL DEFAULT '',
      active INTEGER NOT NULL DEFAULT 1,revision INTEGER NOT NULL DEFAULT 1,
      created REAL NOT NULL,updated REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS growth_review_changes(
      id INTEGER PRIMARY KEY,review_id INTEGER NOT NULL,revision INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS growth_review_scope ON growth_reviews(bot,group_id,id);
    ''')
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='messages'").fetchone():
        return
    scope = "OLD.platform='qq' AND substr(OLD.conversation_id,1,length(bot||':group:'||group_id||':persona:'))=bot||':group:'||group_id||':persona:'"
    affected = "(turn_id=OLD.source_id OR id IN (SELECT exchange_id FROM growth_reply_refs WHERE reply_id=OLD.source_id))"
    body = f'''
      INSERT OR IGNORE INTO growth_invalid_sources
        SELECT bot,group_id,OLD.source_id FROM growth_exchanges WHERE {scope} AND {affected};
      INSERT OR IGNORE INTO growth_invalid_sources
        SELECT bot,group_id,OLD.source_id FROM growth_feedback WHERE {scope} AND source_id=OLD.source_id;
      UPDATE growth_exchanges SET valid=0,
        incoming=CASE WHEN turn_id=OLD.source_id THEN '' ELSE incoming END,
        reply=CASE WHEN id IN (SELECT exchange_id FROM growth_reply_refs WHERE reply_id=OLD.source_id) THEN '' ELSE reply END
        WHERE {scope} AND {affected};
      UPDATE growth_feedback SET valid=0,text='' WHERE {scope} AND source_id=OLD.source_id;
      UPDATE growth_feedback SET valid=0 WHERE exchange_id IN (SELECT id FROM growth_exchanges WHERE valid=0);
      UPDATE growth_state SET revision=revision+1 WHERE {scope};
    '''
    db.executescript('CREATE TRIGGER IF NOT EXISTS growth_source_delete BEFORE DELETE ON messages BEGIN ' + body + ' END;')
    db.executescript('''CREATE TRIGGER IF NOT EXISTS growth_source_edit
      BEFORE UPDATE OF content,sender_id,conversation_id,platform,is_self ON messages
      WHEN OLD.content IS NOT NEW.content OR OLD.sender_id IS NOT NEW.sender_id
        OR OLD.conversation_id IS NOT NEW.conversation_id OR OLD.platform IS NOT NEW.platform
        OR OLD.is_self IS NOT NEW.is_self BEGIN ''' + body + ' END;')
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='tulpa_retired_memory_messages'").fetchone():
        for row in db.execute('SELECT DISTINCT scope_id FROM tulpa_facts WHERE valid=0 OR revision>1').fetchall():
            retire_memory_exchanges(db, row[0])


def invalidate(db, bot, group, source_id):
    """Also handles recalls before the source was copied into messages."""
    db.execute('INSERT OR IGNORE INTO growth_invalid_sources VALUES(?,?,?)', (bot, group, str(source_id)))
    db.execute("UPDATE growth_exchanges SET valid=0,incoming=CASE WHEN turn_id=? THEN '' ELSE incoming END,"
               "reply=CASE WHEN id IN (SELECT exchange_id FROM growth_reply_refs WHERE bot=? AND group_id=? AND reply_id=?) THEN '' ELSE reply END "
               'WHERE bot=? AND group_id=? AND (turn_id=? OR id IN '
               '(SELECT exchange_id FROM growth_reply_refs WHERE bot=? AND group_id=? AND reply_id=?))',
               (str(source_id),bot,group,str(source_id),bot,group,str(source_id),bot,group,str(source_id)))
    db.execute("UPDATE growth_feedback SET valid=0,text='' WHERE bot=? AND group_id=? AND source_id=?",
               (bot,group,str(source_id)))
    db.execute('UPDATE growth_feedback SET valid=0 WHERE exchange_id IN (SELECT id FROM growth_exchanges WHERE valid=0)')
    db.execute('UPDATE growth_state SET revision=revision+1 WHERE bot=? AND group_id=?', (bot,group))


def retire_memory_exchanges(db, scope_id):
    """Keep exchange records for review while excluding superseded evidence from learning."""
    scope = db.execute("SELECT conversation_id FROM tulpa_scopes WHERE id=? AND platform='qq'",
                       (scope_id,)).fetchone()
    if scope is None or ':group:' not in scope[0] or ':persona:' not in scope[0]:
        return
    bot, _, target = scope[0].partition(':group:')
    group, _, persona = target.partition(':persona:')
    shared = db.execute('SELECT 1 FROM growth_memory_scopes WHERE bot=? AND source=? AND conversation_id=?',
                        (bot, f'{bot}:group:{group}', scope[0])).fetchone()
    db.execute('''WITH retired AS (
        SELECT source_id FROM tulpa_retired_memory_messages WHERE scope_id=?
      )
      UPDATE growth_exchanges SET valid=0
      WHERE valid=1 AND bot=? AND group_id=? AND (persona=? OR ?)
        AND (turn_id IN retired OR id IN (
          SELECT exchange_id FROM growth_reply_refs WHERE bot=? AND group_id=? AND reply_id IN retired
        ))''', (scope_id, bot, group, persona, bool(shared), bot, group))
    # An in-flight reflection must re-read its inputs after a memory correction.
    if db.execute('SELECT changes()').fetchone()[0]:
        db.execute('''UPDATE growth_feedback SET valid=0 WHERE bot=? AND group_id=? AND valid=1
          AND exchange_id IN (SELECT id FROM growth_exchanges WHERE bot=? AND group_id=? AND valid=0)''',
          (bot, group, bot, group))
        db.execute('UPDATE growth_state SET revision=revision+1 WHERE bot=? AND group_id=?', (bot, group))


def valid_insight(db, row):
    """Check current sources, including the exact revision of an owner's review."""
    try:
        evidence = json.loads(row['evidence'] or '{}')
        if row['origin'] in ('self', 'manual') and not evidence:
            return True
        if not isinstance(evidence, dict):
            return False
        ids = evidence.get('exchange_ids') or []
        review_ids=evidence.get('review_ids') or []
        if (not ids and not review_ids) or any(type(i) is not int for i in ids):
            return False
        for item in ids:
            source = db.execute('SELECT valid,origin FROM growth_exchanges WHERE id=? AND bot=? AND group_id=?',
                                (item,row['bot'],row['group_id'])).fetchone()
            if not source or not source['valid'] or source['origin'] != 'model':
                return False
        for item in evidence.get('feedback_ids', []):
            if not db.execute('SELECT 1 FROM growth_feedback WHERE id=? AND bot=? AND group_id=? AND valid=1',
                              (item,row['bot'],row['group_id'])).fetchone():
                return False
        for item in review_ids:
            review = db.execute('SELECT active,revision,exchange_id,insight_id FROM growth_reviews WHERE id=? AND bot=? AND group_id=?',
                                (item,row['bot'],row['group_id'])).fetchone()
            revision = evidence.get('review_revisions', {}).get(str(item))
            if not review or not review['active'] or review['revision'] != revision:
                return False
            if not ids and review['insight_id']!=row['id']:return False
        return True
    except (ValueError, TypeError, KeyError):
        return False


def usable_insight(db, row):
    if not valid_insight(db,row):return False
    if row['origin'] in ('self','manual'):return True
    if row['confidence']<.7:return False
    evidence=json.loads(row['evidence'])
    return (any(db.execute("SELECT 1 FROM growth_feedback WHERE id=? AND valid=1 AND category='style' "
                           "AND direction IN ('correct','praise')",(fid,)).fetchone()
                for fid in evidence.get('feedback_ids',[]))
            or any(db.execute("SELECT 1 FROM growth_reviews WHERE id=? AND active=1 AND rating IN ('helpful','unhelpful')",(rid,)).fetchone()
                   for rid in evidence.get('review_ids',[])))
