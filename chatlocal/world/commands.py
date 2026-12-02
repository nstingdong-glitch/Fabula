"""Stage 3 & 4 unified command queue with Xingtang's willingness/autonomy model."""
import json
import sqlite3
import uuid
from datetime import datetime

from .events import append_event, get_member_affinity, record_timeline
from .manifest import TZ_SHANGHAI, WorldError
from ..life_schedule import safe_text

VALID_VERBS = frozenset((
    'move_zone', 'move_point', 'interact_prop', 'plant', 'water', 'harvest',
    'bake_start', 'bake_collect', 'feed_dish', 'refill_seed', 'refill_pantry',
    'pet', 'buy_item', 'sell_item', 'spin_gacha', 'activity', 'call_actor',
    'change_outfit', 'claim_mailbox', 'front_yard_afternoon_tea',
    'harvest_orchard', 'plant_orchard', 'water_orchard', 'uproot_orchard',
    'water_rain_barrel',
))
DEFAULT_COMMAND_TTL = 600.0


def _cmd_dict(row) -> dict:
    try:
        target = json.loads(row['target_json'] or '{}')
    except ValueError:
        target = {}
    return {
        'cmd_id': str(row['cmd_id']),
        'actor_id': str(row['actor_id']),
        'verb': str(row['verb']),
        'target': target if isinstance(target, dict) else {},
        'source': str(row['source']),
        'sender_id': str(row['sender_id']),
        'actor_label': str(row['actor_label']),
        'status': str(row['status']),
        'reason': str(row['reason']),
        'line': str(row['line']),
        'created_at': float(row['created_at']),
        'updated_at': float(row['updated_at']),
        'expires_at': float(row['expires_at']),
    }


def evaluate_willingness(db: sqlite3.Connection, account: str, persona: str,
                         row: dict, *, verb: str, source: str, sender_id: str,
                         actor_label: str, is_owner: bool, is_sleeping: bool,
                         current_activity: dict, now: float,
                         target: dict | None = None) -> tuple[str, str, str]:
    """Return (decision: 'accepted'|'queued'|'declined', reason, line)."""
    # Observe-mode helper actions (player directly helping farm/oven/shop) always execute
    if source in ('observe', 'web') and verb in (
        'plant', 'water', 'harvest', 'bake_start', 'bake_collect',
        'refill_seed', 'refill_pantry', 'buy_item', 'sell_item', 'spin_gacha',
        'change_outfit', 'claim_mailbox', 'front_yard_afternoon_tea',
        'harvest_orchard', 'plant_orchard', 'water_orchard', 'uproot_orchard',
        'water_rain_barrel',
    ):
        return 'accepted', '', ''
    if source == 'guide' and verb in (
        'change_outfit', 'claim_mailbox', 'front_yard_afternoon_tea',
        'harvest_orchard', 'plant_orchard', 'water_orchard', 'uproot_orchard',
        'water_rain_barrel',
    ):
        return 'accepted', '', ''

    bond_level = int(row.get('bond_level') or 1)
    energy = float(row.get('energy', 80.0))
    comfort = float(row.get('comfort', 90.0))
    local_hour = datetime.fromtimestamp(float(now), TZ_SHANGHAI).hour
    target = target or {}
    is_sofa_rest = (
        str(target.get('activity_id') or '') == 'sofa_rest'
        or str(target.get('anchor_id') or '') == 'cozy_sofa'
        or str(target.get('prop_id') or '') in ('cozy_sofa', 'house_1f_cozy_sofa')
    )

    # Sleeping protection: refuse chat requests & low-bond wakeups during night sleep
    if is_sleeping or (0 <= local_hour < 7 and verb not in ('pet', 'feed_dish')):
        if source == 'chat' and not is_owner:
            return 'declined', 'sleeping', '唔……星糖正在阁楼呼呼大睡呢，等天亮醒来再去好不好……'
        if source == 'guide' and bond_level < 2 and verb in ('move_zone', 'activity'):
            return 'declined', 'sleeping', '呜……现在好困呀，再让我多睡一会儿嘛……'

    # Severe fatigue refusal for strenuous tasks unless high bond (resting on sofa is always welcome!)
    if not is_sofa_rest and energy < 22.0 and verb in ('plant', 'water', 'harvest', 'bake_start', 'move_zone', 'activity'):
        if bond_level < 4 and not (source == 'guide' and is_owner):
            return 'declined', 'low_energy', '今天有点累啦，让我先歇一小会儿再去帮你做吧~'

    # Chat request acceptance scales by owner > high-affinity > stranger
    if source == 'chat' and not is_owner:
        affinity = get_member_affinity(db, account, persona, sender_id)
        if comfort < 35.0 and affinity < 20:
            return 'declined', 'low_mood', '我现在心情有点蔫蔫的，晚点再去好不好呀……'
        if energy < 40.0 and affinity < 15:
            return 'declined', 'low_energy', '稍微有点犯困呢，等我喝口茶缓一缓再说吧~'

    # Bargain / queue if busy reading/stargazing/baking with significant time left
    act_id = str((current_activity or {}).get('activity_id') or '')
    act_ends = float((current_activity or {}).get('ends_at') or 0.0)
    if (source == 'chat' and act_id in ('read_book', 'stargaze', 'bake_pastry')
            and act_ends > float(now) + 120.0 and verb not in ('pet', 'call_actor')):
        label = str(current_activity.get('label') or '手头这点小事')
        return 'queued', 'busy_bargain', f'我先把{label}收个尾就过去哦~'

    return 'accepted', '', ''


def create_command(db: sqlite3.Connection, account: str, persona: str, *,
                   verb: str, target: dict, source: str, sender_id: str,
                   actor_label: str, status: str, reason: str, line: str,
                   now: float, cmd_id: str = '') -> dict:
    if verb not in VALID_VERBS:
        raise WorldError('invalid_command', f'不支持的命令动作：{verb}')
    cid = str(cmd_id or f'cmd_{uuid.uuid4().hex[:12]}')
    expires = float(now) + DEFAULT_COMMAND_TTL
    db.execute(
        'INSERT OR REPLACE INTO world_commands('
        'cmd_id,bot_account,persona_id,actor_id,verb,target_json,source,sender_id,'
        'actor_label,status,reason,line,created_at,updated_at,expires_at) '
        'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
        (cid, account, persona, 'xingtang', verb,
         json.dumps(target or {}, ensure_ascii=False, separators=(',', ':')),
         str(source or 'guide')[:16], str(sender_id or '')[:64],
         safe_text(actor_label, 24), status, str(reason)[:32],
         safe_text(line, 120), float(now), float(now), expires),
    )
    ev_kind = {
        'accepted': 'command_accepted',
        'queued': 'command_queued',
        'declined': 'command_declined',
    }.get(status, 'command_accepted')
    rec = {
        'cmd_id': cid, 'verb': verb, 'target': target or {}, 'source': source,
        'status': status, 'reason': reason, 'line': line,
        'created_at': float(now), 'expires_at': expires,
    }
    append_event(db, account, persona, ev_kind, rec, now)
    record_timeline(db, account, persona, 'command', f'命令 {verb} ({status})', rec, now)
    return rec


def list_active_commands(db: sqlite3.Connection, account: str, persona: str) -> list[dict]:
    rows = db.execute(
        "SELECT * FROM world_commands WHERE bot_account=? AND persona_id=? "
        "AND status IN ('accepted', 'queued') ORDER BY created_at ASC LIMIT 20",
        (account, persona),
    ).fetchall()
    return [_cmd_dict(r) for r in rows]


def cancel_command(db: sqlite3.Connection, account: str, persona: str, cmd_id: str, now: float) -> dict:
    row = db.execute(
        'SELECT * FROM world_commands WHERE cmd_id=? AND bot_account=? AND persona_id=?',
        (str(cmd_id), account, persona),
    ).fetchone()
    if row is None:
        raise WorldError('command_not_found', '没有找到这条命令。', status=404)
    db.execute(
        "UPDATE world_commands SET status='cancelled', updated_at=? WHERE cmd_id=?",
        (float(now), str(cmd_id)),
    )
    rec = _cmd_dict(row)
    rec['status'] = 'cancelled'
    append_event(db, account, persona, 'command_cancelled', {'cmd_id': str(cmd_id), 'verb': rec['verb']}, now)
    return rec


def complete_command(db: sqlite3.Connection, cmd_id: str, now: float) -> None:
    db.execute(
        "UPDATE world_commands SET status='done', updated_at=? WHERE cmd_id=?",
        (float(now), str(cmd_id)),
    )


def expire_stale_commands(db: sqlite3.Connection, account: str, persona: str, now: float) -> list[dict]:
    rows = db.execute(
        "SELECT * FROM world_commands WHERE bot_account=? AND persona_id=? "
        "AND status IN ('accepted', 'queued') AND expires_at>0 AND expires_at<=?",
        (account, persona, float(now)),
    ).fetchall()
    expired = []
    for r in rows:
        cid = str(r['cmd_id'])
        db.execute("UPDATE world_commands SET status='expired', updated_at=? WHERE cmd_id=?", (float(now), cid))
        rec = _cmd_dict(r)
        rec['status'] = 'expired'
        rec['line'] = '刚才那件事忙岔开啦，下次再一起做好不好~'
        append_event(db, account, persona, 'command_expired', {'cmd_id': cid, 'verb': rec['verb'], 'line': rec['line']}, now)
        expired.append(rec)
    return expired


def pop_next_queued_command(db: sqlite3.Connection, account: str, persona: str, now: float) -> dict | None:
    row = db.execute(
        "SELECT * FROM world_commands WHERE bot_account=? AND persona_id=? "
        "AND status='queued' ORDER BY created_at ASC LIMIT 1",
        (account, persona),
    ).fetchone()
    if row is None:
        return None
    db.execute(
        "UPDATE world_commands SET status='accepted', updated_at=? WHERE cmd_id=?",
        (float(now), str(row['cmd_id'])),
    )
    rec = _cmd_dict(row)
    rec['status'] = 'accepted'
    return rec
