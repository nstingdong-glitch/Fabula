"""Stage 2 & 5 Utility AI activity selector, daily plan blocks, and Town NPCs."""
import hashlib
import json
import sqlite3
from datetime import datetime

from .events import append_event, record_timeline
from .farm import farm_summary
from .inventory import buy_from_shop, count_item, get_inventory
from .kitchen import can_bake_any, kitchen_payload
from .manifest import (
    ACTIVITIES, ALL_ITEMS, DEFAULT_ZONE, NPCS, POSE_BUBBLE,
    POSE_TO_GODOT_ACTION, SHOPS, TZ_SHANGHAI, ZONES, day_key_for,
    normalize_zone_id, pick_line,
)


def _deterministic_jitter(seed_str: str) -> float:
    h = hashlib.sha256(seed_str.encode('utf-8')).digest()
    return ((h[0] / 255.0) - 0.5) * 6.0


def ensure_daily_plan(db: sqlite3.Connection, account: str, persona: str, now: float,
                      *, slices: list[dict] | None = None) -> dict:
    """Create or fetch today's 4-6 time-block activity tendency plan (zero-token default)."""
    day = day_key_for(now)
    row = db.execute(
        'SELECT blocks_json, source, created_at FROM world_daily_plan '
        'WHERE bot_account=? AND persona_id=? AND day_key=?',
        (account, persona, day),
    ).fetchone()
    if row is not None:
        try:
            blocks = json.loads(row['blocks_json'] or '[]')
        except ValueError:
            blocks = []
        return {'day_key': day, 'blocks': blocks, 'source': str(row['source']),
                'created_at': float(row['created_at'])}

    blocks = [
        {'hours': [7, 10], 'tags': ['farm', 'hydration'], 'label': '清晨照看花圃与喝茶'},
        {'hours': [10, 13], 'tags': ['cooking', 'town', 'grocery'], 'label': '上午准备烘焙或去小镇逛逛'},
        {'hours': [13, 17], 'tags': ['study', 'relax', 'social', 'town'], 'label': '午后读书、散步或找朋友聊天'},
        {'hours': [17, 21], 'tags': ['food', 'pet', 'relax'], 'label': '傍晚享用点心、陪蜜柑与吹风'},
        {'hours': [21, 24], 'tags': ['night', 'quiet', 'rest'], 'label': '夜晚在星空阁楼看星星休息'},
        {'hours': [0, 7], 'tags': ['sleep'], 'label': '夜间安睡'},
    ]
    if slices:
        for sl in slices:
            text = str(sl.get('activity') or '') + str(sl.get('title') or '')
            if '书' in text:
                blocks[2]['tags'].append('study')
            elif '烤' in text or '点心' in text:
                blocks[1]['tags'].append('cooking')
    db.execute(
        'INSERT OR REPLACE INTO world_daily_plan(bot_account,persona_id,day_key,blocks_json,source,created_at) '
        'VALUES(?,?,?,?,?,?)',
        (account, persona, day, json.dumps(blocks, ensure_ascii=False), 'rule', float(now)),
    )
    return {'day_key': day, 'blocks': blocks, 'source': 'rule', 'created_at': float(now)}


def save_llm_daily_plan(db: sqlite3.Connection, account: str, persona: str, now: float,
                        blocks: list[dict]) -> dict:
    day = day_key_for(now)
    db.execute(
        'INSERT OR REPLACE INTO world_daily_plan(bot_account,persona_id,day_key,blocks_json,source,created_at) '
        'VALUES(?,?,?,?,?,?)',
        (account, persona, day, json.dumps(blocks, ensure_ascii=False), 'llm', float(now)),
    )
    return {'day_key': day, 'blocks': blocks, 'source': 'llm', 'created_at': float(now)}


def current_plan_block(plan: dict, hour: int) -> dict:
    for block in plan.get('blocks', []):
        h0, h1 = block.get('hours', [0, 24])
        if h0 <= hour < h1:
            return block
    return {'hours': [0, 24], 'tags': [], 'label': '随心安排'}


def select_next_activity(db: sqlite3.Connection, account: str, persona: str,
                         row: dict, now: float, *, weather_condition: str = 'sunny',
                         recent_ids: list[str] | None = None,
                         allow_town: bool = True) -> dict:
    """Zero-token Utility AI scorer picking the best next first-class activity."""
    local = datetime.fromtimestamp(float(now), TZ_SHANGHAI)
    hour = local.hour
    recent = list(recent_ids or [])

    # Night sleep rule: 00:00-07:00 always sleeps in attic
    if 0 <= hour < 7:
        return _build_activity_record(ACTIVITIES['sleep_attic'], row, now, source='utility_night')

    plan = ensure_daily_plan(db, account, persona, now)
    block = current_plan_block(plan, hour)
    plan_tags = set(block.get('tags') or [])

    inv = get_inventory(db, account, persona, now)
    has_dish = any(
        int(cnt) > 0 and ALL_ITEMS.get(iid, {}).get('category') == 'dish'
        for iid, cnt in inv.items()
    )
    bakeable_recipe = can_bake_any(db, account, persona, now)
    needs_flour = int(inv.get('item_flour', 0)) < 2 or int(inv.get('item_butter', 0)) < 2
    farm = farm_summary(db, account, persona, now)
    kitchen = kitchen_payload(db, account, persona, now)

    deficits = {
        'satiety': max(0.0, 85.0 - float(row.get('satiety', 80.0))),
        'hydration': max(0.0, 85.0 - float(row.get('hydration', 80.0))),
        'energy': max(0.0, 80.0 - float(row.get('energy', 80.0))),
        'comfort': max(0.0, 85.0 - float(row.get('comfort', 90.0))),
        'social': max(0.0, 80.0 - float(row.get('social', 75.0))),
        'curiosity': max(0.0, 80.0 - float(row.get('curiosity', 75.0))),
    }

    best_act = None
    best_score = -1e9
    for aid, act in ACTIVITIES.items():
        if aid == 'sleep_attic':
            continue
        tags = set(act.get('tags') or [])
        if not allow_town and 'town' in tags:
            continue
        req = act.get('requires') or {}
        hours_req = req.get('hours')
        if hours_req and not (int(hours_req[0]) <= hour < int(hours_req[1])):
            continue
        if weather_condition in (req.get('weather_not') or []):
            continue
        if req.get('any_dish') and not has_dish:
            continue
        if req.get('can_bake') and not bakeable_recipe:
            continue

        score = 10.0
        for need_key, eff in (act.get('needs_effect') or {}).items():
            if eff > 0:
                score += deficits.get(need_key, 0.0) * (eff / 10.0)
            elif eff < 0 and deficits.get(need_key, 0.0) > 45.0:
                score += eff * 1.2

        # Plan tendency bonus
        overlap = len(tags & plan_tags)
        score += overlap * 12.0

        # Contextual situational boosts
        if aid == 'eat_pantry_snack' and deficits['satiety'] > 25.0:
            score += 35.0
        if aid == 'bake_pastry' and not has_dish and deficits['satiety'] > 20.0:
            score += 28.0
        if aid == 'shop_grocery_run' and needs_flour:
            score += 38.0
        if aid in ('tend_front_garden', 'tend_backyard_farm') and (
                farm['dry_count'] > 0 or farm['mature_count'] > 0 or farm.get('orchard_mature_count', 0) > 0):
            score += 26.0
        if aid == 'walk_town_park' and deficits['comfort'] > 25.0:
            score += 24.0
        if aid == 'visit_town_bakery' and deficits['social'] > 25.0:
            score += 24.0
        if aid == 'listen_music' and weather_condition in ('rainy', 'stormy', 'snowy'):
            score += 20.0
        if aid == 'sofa_rest' and (deficits['energy'] > 18.0 or deficits['comfort'] > 18.0):
            score += 22.0
        if aid == 'bake_pastry' and kitchen['occupied']:
            score -= 50.0

        # Repetition penalty
        if recent and recent[-1] == aid:
            score -= 42.0
        elif aid in recent[-3:]:
            score -= 18.0

        score += _deterministic_jitter(f'{account}:{persona}:{aid}:{int(now // 300)}')
        if score > best_score:
            best_score = score
            best_act = act

    chosen = best_act or ACTIVITIES['read_book']
    return _build_activity_record(chosen, row, now, source='utility')


def _build_activity_record(act: dict, row: dict, now: float, *, source: str) -> dict:
    dmin, dmax = act.get('duration', [600, 1200])
    h = hashlib.sha256(f"{act['id']}:{int(now)}".encode('utf-8')).digest()
    dur = int(dmin + (dmax - dmin) * (h[0] / 255.0))
    next_seq = int(row.get('intent_seq') or 0) + 1
    return {
        'activity_id': act['id'],
        'label': act['label'],
        'zone': normalize_zone_id(act['zone'], DEFAULT_ZONE),
        'anchor': act['anchor'],
        'pose': act['pose'],
        'godot_action': act.get('godot_action') or POSE_TO_GODOT_ACTION.get(act['pose'], ''),
        'started_at': float(now),
        'ends_at': float(now) + dur,
        'duration_sec': dur,
        'intent_seq': next_seq,
        'source': source,
        'line': POSE_BUBBLE.get(act['pose'], act['label']),
    }


def apply_activity_completion_effects(db: sqlite3.Connection, account: str, persona: str,
                                      row: dict, act_record: dict, now: float,
                                      *, weather_condition: str = 'sunny') -> str:
    """Apply needs effects + town errand side-effects when an activity finishes; returns diary line."""
    aid = str(act_record.get('activity_id') or '')
    spec = ACTIVITIES.get(aid)
    diary = f'完成了「{act_record.get("label") or aid}」'
    if spec:
        for k, delta in (spec.get('needs_effect') or {}).items():
            if k in ('satiety', 'hydration', 'comfort', 'energy', 'social', 'curiosity'):
                row[k] = max(15.0, min(100.0, float(row.get(k, 75.0)) + float(delta)))

    # Autonomous grocery purchase when finishing a grocery run
    if aid == 'shop_grocery_run':
        bought = []
        for iid in ('item_flour', 'item_butter', 'item_honey'):
            if count_item(db, account, persona, iid, now) < 2:
                try:
                    res = buy_from_shop(db, account, persona, 'shop_grocery', iid, 2, now,
                                        weather_condition=weather_condition)
                    bought.append(f'{res["item_name"]}×2')
                except Exception:
                    break
        if bought:
            diary = f'去阿禾杂货铺买了{"、".join(bought)}放进背包'
        else:
            diary = '去阿禾杂货铺逛了一圈，和阿禾聊了聊今天的菜价'

    # Check if an NPC is in the same zone for a friendly town encounter
    zone_id = normalize_zone_id(act_record.get('zone', ''), DEFAULT_ZONE)
    enc = check_npc_encounter(db, account, persona, zone_id, now)
    if enc:
        diary += f'，还遇见了{enc["npc_name"]}（{enc["dialogue"]}）'
    return diary


# ---- Stage 5: NPCs & Visitors in world_actors ---------------------------

def sync_npcs(db: sqlite3.Connection, account: str, persona: str, now: float) -> list[dict]:
    """Deterministically position all manifest NPCs by Beijing hour; expire timed visitors."""
    local = datetime.fromtimestamp(float(now), TZ_SHANGHAI)
    hour = local.hour
    db.execute(
        "DELETE FROM world_actors WHERE bot_account=? AND persona_id=? "
        "AND actor_kind='visitor' AND expires_at>0 AND expires_at<=?",
        (account, persona, float(now)),
    )
    npcs_out = []
    for nid, spec in NPCS.items():
        slot = next(
            (s for s in spec.get('schedule', []) if int(s['hours'][0]) <= hour < int(s['hours'][1])),
            None,
        )
        zone_id = slot['zone'] if slot else ''
        anchor_id = slot['anchor'] if slot else 'center_rug'
        pose = slot['pose'] if slot else 'idle_down'
        existing = db.execute(
            'SELECT affinity, meta_json FROM world_actors WHERE bot_account=? AND persona_id=? AND actor_id=?',
            (account, persona, nid),
        ).fetchone()
        affinity = int(existing['affinity']) if existing else 10
        meta = existing['meta_json'] if existing else json.dumps({'role': spec['role']}, ensure_ascii=False)
        db.execute(
            'INSERT OR REPLACE INTO world_actors('
            'bot_account,persona_id,actor_id,actor_kind,display_name,zone_id,anchor_id,pose,affinity,meta_json,expires_at,updated_at) '
            "VALUES(?,?,?,'npc',?,?,?,?,?,?,0.0,?)",
            (account, persona, nid, spec['name'], zone_id, anchor_id, pose, affinity, meta, float(now)),
        )
        npcs_out.append({
            'actor_id': nid, 'kind': 'npc', 'name': spec['name'], 'role': spec['role'],
            'zone_id': zone_id, 'anchor_id': anchor_id, 'pose': pose,
            'affinity': affinity, 'present': bool(zone_id),
        })

    visitors = db.execute(
        "SELECT actor_id,display_name,zone_id,anchor_id,pose,affinity,expires_at FROM world_actors "
        "WHERE bot_account=? AND persona_id=? AND actor_kind='visitor'",
        (account, persona),
    ).fetchall()
    for v in visitors:
        npcs_out.append({
            'actor_id': str(v['actor_id']), 'kind': 'visitor', 'name': str(v['display_name']),
            'role': '群友访客', 'zone_id': str(v['zone_id']), 'anchor_id': str(v['anchor_id']),
            'pose': str(v['pose']), 'affinity': int(v['affinity']),
            'expires_at': float(v['expires_at']), 'present': True,
        })
    return npcs_out


def check_npc_encounter(db: sqlite3.Connection, account: str, persona: str,
                        zone_id: str, now: float) -> dict | None:
    """Trigger a friendly zero-token NPC greeting & affinity bump when Xingtang visits an NPC's zone."""
    actors = sync_npcs(db, account, persona, now)
    present = [a for a in actors if a['kind'] == 'npc' and a['zone_id'] == zone_id]
    if not present:
        return None
    npc = present[0]
    nid = npc['actor_id']
    spec = NPCS.get(nid)
    if not spec:
        return None
    line = pick_line(spec.get('greetings') or ['你好呀星糖~'], f'{nid}:{day_key_for(now)}:{int(now // 1800)}')
    new_aff = int(npc['affinity']) + 2
    db.execute(
        'UPDATE world_actors SET affinity=?, updated_at=? WHERE bot_account=? AND persona_id=? AND actor_id=?',
        (new_aff, float(now), account, persona, nid),
    )
    payload = {
        'npc_id': nid, 'npc_name': spec['name'], 'zone_id': zone_id,
        'dialogue': line, 'affinity': new_aff,
    }
    append_event(db, account, persona, 'npc_encounter', payload, now)
    record_timeline(db, account, persona, 'npc', f'在{ZONES.get(zone_id, {}).get("name", zone_id)}遇见了{spec["name"]}', payload, now)
    return payload


def spawn_visitor(db: sqlite3.Connection, account: str, persona: str, *,
                  member_id: str, display_name: str, zone_id: str = 'front_yard',
                  duration_sec: float = 1800.0, now: float) -> dict:
    """Spawn a timed group-member visitor NPC in Xingtang's yard or town."""
    zid = normalize_zone_id(zone_id, 'front_yard')
    actor_id = f'visitor_{str(member_id or display_name)[:32]}'
    expires = float(now) + max(300.0, min(float(duration_sec), 7200.0))
    db.execute(
        'INSERT OR REPLACE INTO world_actors('
        'bot_account,persona_id,actor_id,actor_kind,display_name,zone_id,anchor_id,pose,affinity,meta_json,expires_at,updated_at) '
        "VALUES(?,?,?,'visitor',?,?,'center_rug','idle_down',10,'{}',?,?)",
        (account, persona, actor_id, str(display_name or '群友')[:24], zid, expires, float(now)),
    )
    payload = {'actor_id': actor_id, 'name': str(display_name or '群友')[:24],
               'zone_id': zid, 'expires_at': expires}
    append_event(db, account, persona, 'visitor_arrived', payload, now)
    record_timeline(db, account, persona, 'npc', f'群友访客「{payload["name"]}」来串门啦', payload, now)
    return payload
