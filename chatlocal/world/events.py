"""Replayable event stream, timeline observability, bedside deliveries, social & gift quota."""
import json
import sqlite3

from .manifest import (
    DAILY_GIFT_QUOTA, DEFAULT_ACTOR, EVENT_KEEP, TIMELINE_KEEP, day_key_for,
)
from ..life_schedule import safe_text


def append_event(db: sqlite3.Connection, account: str, persona: str, kind: str,
                 payload: dict, now: float, *, actor_id: str = DEFAULT_ACTOR) -> dict:
    raw = json.dumps(payload or {}, ensure_ascii=False, separators=(',', ':'))
    cur = db.execute(
        'INSERT INTO world_events(bot_account,persona_id,actor_id,kind,payload_json,created_at) '
        'VALUES(?,?,?,?,?,?)',
        (account, persona, actor_id, str(kind), raw, float(now)),
    )
    eid = int(cur.lastrowid)
    db.execute(
        'DELETE FROM world_events WHERE bot_account=? AND persona_id=? AND id NOT IN '
        '(SELECT id FROM world_events WHERE bot_account=? AND persona_id=? ORDER BY id DESC LIMIT ?)',
        (account, persona, account, persona, EVENT_KEEP),
    )
    return {
        'id': eid,
        'actor_id': actor_id,
        'kind': str(kind),
        'payload': dict(payload or {}),
        'created_at': float(now),
    }


def list_events(db: sqlite3.Connection, account: str, persona: str, *,
                after_id: int = 0, limit: int = 50) -> list[dict]:
    limit = max(1, min(int(limit or 50), 200))
    after_id = max(0, int(after_id or 0))
    rows = db.execute(
        'SELECT id,actor_id,kind,payload_json,created_at FROM world_events '
        'WHERE bot_account=? AND persona_id=? AND id>? ORDER BY id ASC LIMIT ?',
        (account, persona, after_id, limit),
    ).fetchall()
    result = []
    for row in rows:
        try:
            payload = json.loads(row['payload_json'] or '{}')
        except ValueError:
            payload = {}
        result.append({
            'id': int(row['id']),
            'actor_id': str(row['actor_id']),
            'kind': str(row['kind']),
            'payload': payload if isinstance(payload, dict) else {},
            'created_at': float(row['created_at']),
        })
    return result


def latest_event_id(db: sqlite3.Connection, account: str, persona: str) -> int:
    row = db.execute(
        'SELECT MAX(id) FROM world_events WHERE bot_account=? AND persona_id=?',
        (account, persona),
    ).fetchone()
    return int(row[0] or 0) if row else 0


def record_timeline(db: sqlite3.Connection, account: str, persona: str,
                    category: str, title: str, detail: dict | None, now: float) -> None:
    raw = json.dumps(detail or {}, ensure_ascii=False, separators=(',', ':'))
    db.execute(
        'INSERT INTO world_timeline(bot_account,persona_id,category,title,detail_json,created_at) '
        'VALUES(?,?,?,?,?,?)',
        (account, persona, str(category)[:32], safe_text(title, 140), raw, float(now)),
    )
    db.execute(
        'DELETE FROM world_timeline WHERE bot_account=? AND persona_id=? AND id NOT IN '
        '(SELECT id FROM world_timeline WHERE bot_account=? AND persona_id=? ORDER BY id DESC LIMIT ?)',
        (account, persona, account, persona, TIMELINE_KEEP),
    )


def list_timeline(db: sqlite3.Connection, account: str, persona: str, *, limit: int = 60) -> list[dict]:
    limit = max(1, min(int(limit or 60), 200))
    rows = db.execute(
        'SELECT id,category,title,detail_json,created_at FROM world_timeline '
        'WHERE bot_account=? AND persona_id=? ORDER BY created_at DESC, id DESC LIMIT ?',
        (account, persona, limit),
    ).fetchall()
    items = []
    for row in rows:
        try:
            detail = json.loads(row['detail_json'] or '{}')
        except ValueError:
            detail = {}
        items.append({
            'id': int(row['id']),
            'category': str(row['category']),
            'title': str(row['title']),
            'detail': detail if isinstance(detail, dict) else {},
            'created_at': float(row['created_at']),
        })
    return items


def gift_quota_status(db: sqlite3.Connection, account: str, persona: str, now: float) -> dict:
    day = day_key_for(now)
    row = db.execute(
        'SELECT used_count FROM world_gift_quota WHERE bot_account=? AND persona_id=? AND day_key=?',
        (account, persona, day),
    ).fetchone()
    used = int(row['used_count']) if row else 0
    return {
        'day_key': day,
        'used': used,
        'limit': DAILY_GIFT_QUOTA,
        'remaining': max(0, DAILY_GIFT_QUOTA - used),
    }


def consume_gift_quota(db: sqlite3.Connection, account: str, persona: str, now: float) -> tuple[bool, dict]:
    day = day_key_for(now)
    row = db.execute(
        'SELECT used_count FROM world_gift_quota WHERE bot_account=? AND persona_id=? AND day_key=?',
        (account, persona, day),
    ).fetchone()
    used = int(row['used_count']) if row else 0
    if used >= DAILY_GIFT_QUOTA:
        return False, {'day_key': day, 'used': used, 'limit': DAILY_GIFT_QUOTA, 'remaining': 0}
    new_used = used + 1
    db.execute(
        'INSERT OR REPLACE INTO world_gift_quota(bot_account,persona_id,day_key,used_count,updated_at) '
        'VALUES(?,?,?,?,?)',
        (account, persona, day, new_used, float(now)),
    )
    return True, {
        'day_key': day,
        'used': new_used,
        'limit': DAILY_GIFT_QUOTA,
        'remaining': max(0, DAILY_GIFT_QUOTA - new_used),
    }


def record_social_gift(db: sqlite3.Connection, account: str, persona: str, *,
                       member_id: str, display_name: str, item_id: str,
                       food_label: str, now: float, affinity_delta: int = 5) -> dict:
    mid = str(member_id or display_name or 'group_member')[:64]
    name = safe_text(display_name, 24) or '群友'
    row = db.execute(
        'SELECT * FROM world_social WHERE bot_account=? AND persona_id=? AND member_id=?',
        (account, persona, mid),
    ).fetchone()
    if row is None:
        affinity = affinity_delta
        gifts = 1
    else:
        affinity = int(row['affinity']) + affinity_delta
        gifts = int(row['gift_count']) + 1
    db.execute(
        'INSERT OR REPLACE INTO world_social('
        'bot_account,persona_id,member_id,display_name,affinity,gift_count,'
        'last_gift_item,last_gift_label,last_gift_at) VALUES(?,?,?,?,?,?,?,?,?)',
        (account, persona, mid, name, affinity, gifts, item_id, safe_text(food_label, 30), float(now)),
    )
    return {
        'member_id': mid,
        'display_name': name,
        'affinity': affinity,
        'gift_count': gifts,
        'last_gift_item': item_id,
        'last_gift_label': safe_text(food_label, 30),
    }


def get_member_affinity(db: sqlite3.Connection, account: str, persona: str, member_id: str) -> int:
    if not member_id:
        return 0
    row = db.execute(
        'SELECT affinity FROM world_social WHERE bot_account=? AND persona_id=? AND member_id=?',
        (account, persona, str(member_id)[:64]),
    ).fetchone()
    return int(row['affinity']) if row else 0


def list_social(db: sqlite3.Connection, account: str, persona: str, *, limit: int = 20) -> list[dict]:
    rows = db.execute(
        'SELECT member_id,display_name,affinity,gift_count,last_gift_item,last_gift_label,last_gift_at '
        'FROM world_social WHERE bot_account=? AND persona_id=? '
        'ORDER BY affinity DESC, last_gift_at DESC LIMIT ?',
        (account, persona, max(1, min(int(limit), 50))),
    ).fetchall()
    return [dict(r) for r in rows]


def enqueue_delivery(db: sqlite3.Connection, account: str, persona: str, *,
                     item_id: str, food_label: str, sender_id: str,
                     actor_label: str, source: str, bedside: bool, now: float) -> dict:
    cur = db.execute(
        'INSERT INTO world_pending_deliveries('
        'bot_account,persona_id,item_id,food_label,sender_id,actor_label,source,bedside,status,created_at) '
        'VALUES(?,?,?,?,?,?,?,?,\'pending\',?)',
        (account, persona, item_id, safe_text(food_label, 30), str(sender_id or '')[:64],
         safe_text(actor_label, 24) or '群友', str(source or 'group')[:16],
         1 if bedside else 0, float(now)),
    )
    return {
        'id': int(cur.lastrowid),
        'item_id': item_id,
        'food_label': safe_text(food_label, 30),
        'sender_id': str(sender_id or '')[:64],
        'actor_label': safe_text(actor_label, 24) or '群友',
        'source': str(source or 'group')[:16],
        'bedside': bool(bedside),
        'status': 'pending',
        'created_at': float(now),
    }


def list_pending_deliveries(db: sqlite3.Connection, account: str, persona: str) -> list[dict]:
    rows = db.execute(
        "SELECT * FROM world_pending_deliveries WHERE bot_account=? AND persona_id=? "
        "AND status='pending' ORDER BY id ASC",
        (account, persona),
    ).fetchall()
    return [dict(r) for r in rows]


def mark_delivery_consumed(db: sqlite3.Connection, delivery_id: int, now: float) -> None:
    db.execute(
        "UPDATE world_pending_deliveries SET status='consumed', consumed_at=? WHERE id=?",
        (float(now), int(delivery_id)),
    )


def save_snapshot_image(db: sqlite3.Connection, account: str, persona: str, *,
                        image_b64: str, mime_type: str = 'image/png',
                        zone_id: str = 'house_1f', caption: str = '', now: float) -> dict:
    db.execute(
        'INSERT OR REPLACE INTO world_snapshots('
        'bot_account,persona_id,mime_type,image_b64,zone_id,caption,captured_at) '
        'VALUES(?,?,?,?,?,?,?)',
        (account, persona, str(mime_type or 'image/png')[:32], str(image_b64),
         str(zone_id), safe_text(caption, 120), float(now)),
    )
    return {'ok': True, 'zone_id': zone_id, 'captured_at': float(now)}


def get_snapshot_image(db: sqlite3.Connection, account: str, persona: str,
                       now: float, *, max_age_sec: float = 600.0) -> dict | None:
    row = db.execute(
        'SELECT mime_type,image_b64,zone_id,caption,captured_at FROM world_snapshots '
        'WHERE bot_account=? AND persona_id=?',
        (account, persona),
    ).fetchone()
    if row is None or not row['image_b64']:
        return None
    age = float(now) - float(row['captured_at'] or 0.0)
    if age > max_age_sec:
        return None
    return {
        'mime_type': str(row['mime_type']),
        'image_b64': str(row['image_b64']),
        'zone_id': str(row['zone_id']),
        'caption': str(row['caption']),
        'captured_at': float(row['captured_at']),
        'age_sec': round(max(0.0, age), 1),
    }
