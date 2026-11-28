"""Daily front-yard mailbox event (`front_yard_mailbox`) state & reward claiming."""
import hashlib
import json
import sqlite3

from .events import append_event, record_timeline
from .inventory import add_item, adjust_coins
from .manifest import (
    ALL_ITEMS, MAILBOX_BOND_EXP, MAILBOX_COMFORT_GAIN, MAILBOX_CONFIG,
    MAILBOX_NOTES, STAT_CEILING, ZONES, day_key_for,
)
from ..life_schedule import safe_text


def format_reward_label(reward: dict) -> str:
    if not isinstance(reward, dict):
        return ''
    rtype = str(reward.get('type') or '')
    if rtype == 'coins':
        return f'{int(reward.get("amount") or 0)} 星币'
    if rtype == 'item':
        iid = str(reward.get('item_id') or '')
        cnt = int(reward.get('count') or 1)
        name = str((ALL_ITEMS.get(iid) or {}).get('name') or iid)
        return f'{name} × {cnt}'
    return ''


def pick_daily_mailbox_note(account: str, persona: str, day_key: str) -> dict:
    if not MAILBOX_NOTES:
        return {
            'id': 'mail_fallback',
            'sender_id': 'xingtang',
            'sender_name': '星糖',
            'sender_role': '写给今天的自己',
            'title': '今天也要开心呀',
            'body': '早安！今天也在院子里慢慢度过吧~',
            'reward': {'type': 'coins', 'amount': 15},
        }
    seed = f'{account}:{persona}:{day_key}:front_yard_mailbox'
    digest = hashlib.sha256(seed.encode('utf-8')).digest()
    idx = int.from_bytes(digest[:4], 'big') % len(MAILBOX_NOTES)
    note = dict(MAILBOX_NOTES[idx])
    note['reward'] = dict(note.get('reward') or {})
    return note


def _decorate_reward(reward: dict) -> dict:
    out = dict(reward or {})
    out['label'] = format_reward_label(out)
    if out.get('type') == 'item':
        iid = str(out.get('item_id') or '')
        out['item_name'] = str((ALL_ITEMS.get(iid) or {}).get('name') or iid)
    return out


def _payload_from_fields(day: str, note_id: str, sender_id: str, sender_name: str,
                         sender_role: str, title: str, body: str, reward: dict,
                         claimed: bool, claimed_at: float) -> dict:
    dec_reward = _decorate_reward(reward)
    return {
        'event_id': 'front_yard_mailbox',
        'day_key': day,
        'has_mail': not bool(claimed),
        'claimed': bool(claimed),
        'claimed_at': float(claimed_at or 0.0),
        'note_id': str(note_id),
        'sender_id': str(sender_id),
        'sender_name': str(sender_name),
        'sender_role': str(sender_role),
        'title': str(title),
        'body': str(body),
        'reward': dec_reward,
        'reward_label': dec_reward['label'],
    }


def mailbox_payload(db: sqlite3.Connection, account: str, persona: str, now: float,
                    *, ensure_row: bool = False) -> dict:
    """Return today's mailbox status. When ensure_row=False, safe for read-only snapshot()."""
    day = day_key_for(now)
    stored = db.execute(
        'SELECT * FROM world_mailbox WHERE bot_account=? AND persona_id=? AND day_key=?',
        (account, persona, day),
    ).fetchone()
    if stored is not None:
        try:
            reward = json.loads(stored['reward_json'] or '{}')
        except ValueError:
            reward = {}
        return _payload_from_fields(
            day=day,
            note_id=stored['note_id'],
            sender_id=stored['sender_id'],
            sender_name=stored['sender_name'],
            sender_role=stored['sender_role'],
            title=stored['title'],
            body=stored['body'],
            reward=reward if isinstance(reward, dict) else {},
            claimed=bool(stored['claimed']),
            claimed_at=float(stored['claimed_at'] or 0.0),
        )

    note = pick_daily_mailbox_note(account, persona, day)
    reward = dict(note.get('reward') or {})
    if ensure_row:
        db.execute(
            'INSERT OR IGNORE INTO world_mailbox('
            'bot_account,persona_id,day_key,note_id,sender_id,sender_name,sender_role,'
            'title,body,reward_json,claimed,claimed_at,created_at) '
            'VALUES(?,?,?,?,?,?,?,?,?,?,0,0.0,?)',
            (
                account, persona, day, str(note['id']),
                str(note.get('sender_id') or ''), str(note.get('sender_name') or ''),
                str(note.get('sender_role') or ''), str(note.get('title') or ''),
                str(note.get('body') or ''),
                json.dumps(reward, ensure_ascii=False, separators=(',', ':')),
                float(now),
            ),
        )
    return _payload_from_fields(
        day=day,
        note_id=str(note['id']),
        sender_id=str(note.get('sender_id') or ''),
        sender_name=str(note.get('sender_name') or ''),
        sender_role=str(note.get('sender_role') or ''),
        title=str(note.get('title') or ''),
        body=str(note.get('body') or ''),
        reward=reward,
        claimed=False,
        claimed_at=0.0,
    )


def claim_mailbox(db: sqlite3.Connection, row: dict, account: str, persona: str,
                  now: float) -> dict:
    """Idempotently claim today's front_yard_mailbox note and reward."""
    status = mailbox_payload(db, account, persona, now, ensure_row=True)
    if status['claimed']:
        return {
            'event_id': 'front_yard_mailbox',
            'claimed': False,
            'already_claimed': True,
            'mailbox': status,
            'reward': status['reward'],
            'reward_label': status['reward_label'],
            'comfort_delta': 0.0,
            'bond_gained': 0,
            'line': '今天的庭院小信箱已经查收过啦，小红旗放平咯，明天再来看新纸条吧~',
        }

    day = status['day_key']
    db.execute(
        'UPDATE world_mailbox SET claimed=1, claimed_at=? '
        'WHERE bot_account=? AND persona_id=? AND day_key=?',
        (float(now), account, persona, day),
    )

    reward = dict(status['reward'] or {})
    rtype = str(reward.get('type') or '')
    reward_label = status['reward_label']
    if rtype == 'item':
        iid = str(reward.get('item_id') or '')
        cnt = max(1, int(reward.get('count') or 1))
        add_item(db, account, persona, iid, cnt, now)
    elif rtype == 'coins':
        amt = max(1, int(reward.get('amount') or 10))
        adjust_coins(
            db, account, persona, amt,
            f'庭院小信箱：{status["sender_name"]}的小礼', now,
            ref_id=f'mailbox:{day}',
        )

    comfort_gain = float(MAILBOX_CONFIG.get('comfort_gain', MAILBOX_COMFORT_GAIN))
    bond_gain = int(MAILBOX_CONFIG.get('bond_exp', MAILBOX_BOND_EXP))
    comfort_before = float(row.get('comfort', 90.0))
    row['comfort'] = min(STAT_CEILING, comfort_before + comfort_gain)
    comfort_delta = round(float(row['comfort']) - comfort_before, 1)
    row['bond_exp'] = int(row.get('bond_exp') or 0) + bond_gain

    sender = status['sender_name'] or '小镇邻居'
    line = safe_text(
        f'拆开了{sender}放在信箱里的纸条，还收到{reward_label}，好开心呀~',
        80,
    )
    anchor = ZONES['front_yard']['anchors']['mailbox']
    row['zone_id'] = 'front_yard'
    row['anchor_id'] = 'mailbox'
    row['tile_x'], row['tile_y'] = int(anchor['tile'][0]), int(anchor['tile'][1])
    row['pose'] = 'reading_reply'
    row['override_zone'] = 'front_yard'
    row['override_anchor'] = 'mailbox'
    row['override_pose'] = 'reading_reply'
    row['override_line'] = line
    row['override_until'] = now + 90.0
    row['intent_seq'] = int(row.get('intent_seq') or 0) + 1

    updated = mailbox_payload(db, account, persona, now, ensure_row=False)
    ev_payload = {
        'event_id': 'front_yard_mailbox',
        'day_key': day,
        'note_id': updated['note_id'],
        'sender_name': sender,
        'title': updated['title'],
        'reward': updated['reward'],
        'reward_label': reward_label,
        'comfort_delta': comfort_delta,
        'bond_gained': bond_gain,
        'line': line,
    }
    append_event(db, account, persona, 'mailbox_claimed', ev_payload, now)
    record_timeline(
        db, account, persona, 'mailbox',
        f'庭院小信箱：{updated["title"]}（+{reward_label}）',
        ev_payload, now,
    )
    return {
        'event_id': 'front_yard_mailbox',
        'claimed': True,
        'already_claimed': False,
        'mailbox': updated,
        'reward': updated['reward'],
        'reward_label': reward_label,
        'comfort_delta': comfort_delta,
        'bond_gained': bond_gain,
        'line': line,
    }
