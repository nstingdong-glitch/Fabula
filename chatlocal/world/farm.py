"""Authoritative backend farm plot state, continuous growth, and offline settlement."""
import random
import sqlite3

from .events import append_event, record_timeline
from .inventory import add_item, spend_items
from .manifest import (
    CROPS, ORCHARD_SLOT_IDS, ORCHARD_TREE_IDS, ORCHARD_WATER_DURATION_SEC,
    ORCHARD_WATER_SPEED_MULT, WorldError,
)
from .schema import migrate_legacy_orchard_table

MAX_ADVANCE_SEC = 7.0 * 86400.0
AUTO_WATER_COOLDOWN = 7200.0


def _plot_dict(row) -> dict:
    return {
        'cell_key': str(row['cell_key']),
        'crop_id': str(row['crop_id']),
        'stage_index': int(row['stage_index']),
        'growth_sec': round(float(row['growth_sec']), 2),
        'watered_until_unix': float(row['watered_until_unix']),
        'regrowing': bool(row['regrowing']),
        'updated_at': float(row['updated_at']),
    }


def _stage_duration(crop: dict, stage_index: int, regrowing: bool) -> float:
    stages = crop['growth_stages']
    if stage_index >= len(stages) - 1:
        return 0.0
    seconds = float(stages[stage_index]['stage_seconds'])
    if regrowing and float(crop.get('regrow_sec', 0)) > 0:
        regrow_start = int(crop.get('regrow_stage_index', 0))
        remaining = sum(float(stages[i]['stage_seconds']) for i in range(regrow_start, len(stages) - 1))
        if remaining > 0:
            seconds *= float(crop['regrow_sec']) / remaining
    return max(1.0, seconds)


def is_mature(plot: dict) -> bool:
    crop = CROPS.get(plot.get('crop_id', ''))
    if not crop:
        return False
    return int(plot.get('stage_index', 0)) >= len(crop['growth_stages']) - 1


def get_plots(db: sqlite3.Connection, account: str, persona: str) -> dict[str, dict]:
    rows = db.execute(
        'SELECT * FROM world_farm_plots WHERE bot_account=? AND persona_id=?',
        (account, persona),
    ).fetchall()
    return {str(r['cell_key']): _plot_dict(r) for r in rows}


def get_farm_meta(db: sqlite3.Connection, account: str, persona: str, now: float) -> dict:
    row = db.execute(
        'SELECT * FROM world_farm_meta WHERE bot_account=? AND persona_id=?',
        (account, persona),
    ).fetchone()
    if row is None:
        db.execute(
            'INSERT OR IGNORE INTO world_farm_meta(bot_account,persona_id,total_harvested,last_auto_water_at,updated_at) '
            'VALUES(?,?,0,0.0,?)',
            (account, persona, float(now)),
        )
        return {'total_harvested': 0, 'last_auto_water_at': 0.0, 'updated_at': float(now)}
    return dict(row)


def advance_plots(db: sqlite3.Connection, account: str, persona: str, now: float) -> list[dict]:
    """Advance all planted plots from their last updated_at to now; returns newly matured crops."""
    plots = get_plots(db, account, persona)
    newly_matured = []
    for cell_key, plot in plots.items():
        crop = CROPS.get(plot['crop_id'])
        if not crop:
            continue
        from_unix = float(plot['updated_at'] or now)
        elapsed = max(0.0, min(MAX_ADVANCE_SEC, float(now) - from_unix))
        if elapsed <= 0.0:
            continue
        was_mat = is_mature(plot)
        stage = int(plot['stage_index'])
        growth = float(plot['growth_sec'])
        watered_until = float(plot['watered_until_unix'])
        regrowing = bool(plot['regrowing'])
        if not was_mat:
            wet = max(0.0, min(elapsed, watered_until - from_unix))
            growth += wet + (elapsed - wet) * 0.35
            max_stage = len(crop['growth_stages']) - 1
            while stage < max_stage:
                needed = _stage_duration(crop, stage, regrowing)
                if growth < needed:
                    break
                growth -= needed
                stage += 1
            if stage >= max_stage:
                growth = 0.0
        db.execute(
            'UPDATE world_farm_plots SET stage_index=?, growth_sec=?, updated_at=? '
            'WHERE bot_account=? AND persona_id=? AND cell_key=?',
            (stage, round(growth, 2), float(now), account, persona, cell_key),
        )
        if not was_mat and stage >= len(crop['growth_stages']) - 1:
            newly_matured.append({'cell_key': cell_key, 'crop_id': plot['crop_id'], 'crop_name': crop['name']})
    return newly_matured


def plant_plot(db: sqlite3.Connection, account: str, persona: str, cell_key: str,
               crop_id: str, now: float, *, plot_type: str = '') -> dict:
    crop = CROPS.get(str(crop_id or ''))
    if crop is None:
        raise WorldError('invalid_crop', '目录里没有这种作物。')
    if plot_type and plot_type != crop['plot_type']:
        raise WorldError('wrong_plot_type', f'{crop["name"]}不能种在这种地块上。')
    if crop.get('plot_type') == 'orchard_tree':
        return plant_orchard(db, account, persona, cell_key, crop_id, now)
    if not cell_key:
        raise WorldError('invalid_cell', '缺少地块坐标 cell_key。')
    existing = db.execute(
        'SELECT 1 FROM world_farm_plots WHERE bot_account=? AND persona_id=? AND cell_key=?',
        (account, persona, cell_key),
    ).fetchone()
    if existing is not None:
        raise WorldError('plot_occupied', '这块地已经种着作物啦。')
    if not spend_items(db, account, persona, {crop['seed_item_id']: 1}, now):
        raise WorldError('no_seed', f'{crop["name"]}种子用完啦，可以先补领或在杂货铺买。')
    db.execute(
        'INSERT INTO world_farm_plots('
        'bot_account,persona_id,cell_key,crop_id,stage_index,growth_sec,watered_until_unix,regrowing,updated_at) '
        'VALUES(?,?,?,?,0,0.0,0.0,0,?)',
        (account, persona, cell_key, crop_id, float(now)),
    )
    payload = {'cell_key': cell_key, 'crop_id': crop_id, 'crop_name': crop['name']}
    append_event(db, account, persona, 'farm_planted', payload, now)
    record_timeline(db, account, persona, 'farm', f'种下了{crop["name"]}', payload, now)
    return payload


def water_plot(db: sqlite3.Connection, account: str, persona: str, cell_key: str, now: float) -> dict:
    advance_plots(db, account, persona, now)
    row = db.execute(
        'SELECT * FROM world_farm_plots WHERE bot_account=? AND persona_id=? AND cell_key=?',
        (account, persona, cell_key),
    ).fetchone()
    if row is None:
        raise WorldError('empty_plot', '这块地还没有种作物。')
    plot = _plot_dict(row)
    if is_mature(plot):
        raise WorldError('already_mature', '这株作物已经成熟啦，可以直接收获~')
    crop = CROPS[plot['crop_id']]
    watered_until = float(now) + float(crop.get('water_duration_sec', 7200))
    db.execute(
        'UPDATE world_farm_plots SET watered_until_unix=?, updated_at=? '
        'WHERE bot_account=? AND persona_id=? AND cell_key=?',
        (watered_until, float(now), account, persona, cell_key),
    )
    payload = {'cell_key': cell_key, 'crop_id': plot['crop_id'], 'crop_name': crop['name'],
               'watered_until_unix': watered_until}
    append_event(db, account, persona, 'farm_watered', payload, now)
    record_timeline(db, account, persona, 'farm', f'给{crop["name"]}浇了水', payload, now)
    return payload


def harvest_plot(db: sqlite3.Connection, account: str, persona: str, cell_key: str, now: float) -> dict:
    advance_plots(db, account, persona, now)
    row = db.execute(
        'SELECT * FROM world_farm_plots WHERE bot_account=? AND persona_id=? AND cell_key=?',
        (account, persona, cell_key),
    ).fetchone()
    if row is None:
        raise WorldError('empty_plot', '这块地里没有作物可以收。')
    plot = _plot_dict(row)
    if not is_mature(plot):
        raise WorldError('not_mature', '作物还没完全成熟呢，再等等吧。')
    crop = CROPS[plot['crop_id']]
    rng = random.Random(f'{account}:{persona}:{cell_key}:{int(now)}')
    amount = rng.randint(int(crop['yield_min']), int(crop['yield_max']))
    if float(crop.get('regrow_sec', 0)) > 0:
        db.execute(
            'UPDATE world_farm_plots SET stage_index=?, growth_sec=0.0, regrowing=1, updated_at=? '
            'WHERE bot_account=? AND persona_id=? AND cell_key=?',
            (int(crop.get('regrow_stage_index', 0)), float(now), account, persona, cell_key),
        )
    else:
        db.execute(
            'DELETE FROM world_farm_plots WHERE bot_account=? AND persona_id=? AND cell_key=?',
            (account, persona, cell_key),
        )
    meta = get_farm_meta(db, account, persona, now)
    db.execute(
        'UPDATE world_farm_meta SET total_harvested=?, updated_at=? WHERE bot_account=? AND persona_id=?',
        (int(meta['total_harvested']) + amount, float(now), account, persona),
    )
    new_count = add_item(db, account, persona, crop['harvest_item_id'], amount, now)
    payload = {
        'cell_key': cell_key, 'crop_id': plot['crop_id'], 'crop_name': crop['name'],
        'item_id': crop['harvest_item_id'], 'amount': amount, 'new_inventory_count': new_count,
    }
    append_event(db, account, persona, 'farm_harvested', payload, now)
    record_timeline(db, account, persona, 'farm', f'收获了 {crop["name"]} ×{amount}', payload, now)
    return payload


def auto_water_dry_plot(db: sqlite3.Connection, account: str, persona: str, now: float) -> dict | None:
    """Autonomous helper: water one dry immature crop if cooldown elapsed."""
    meta = get_farm_meta(db, account, persona, now)
    if float(now) - float(meta['last_auto_water_at'] or 0.0) < AUTO_WATER_COOLDOWN:
        return None
    plots = get_plots(db, account, persona)
    dry = [
        p for p in plots.values()
        if not is_mature(p) and float(p['watered_until_unix']) <= float(now)
    ]
    if not dry:
        return None
    dry.sort(key=lambda p: (p['stage_index'], p['cell_key']))
    target = dry[0]
    res = water_plot(db, account, persona, target['cell_key'], now)
    db.execute(
        'UPDATE world_farm_meta SET last_auto_water_at=?, updated_at=? WHERE bot_account=? AND persona_id=?',
        (float(now), float(now), account, persona),
    )
    return res


def _orchard_remaining_sec(crop: dict, stage_index: int, growth_sec: float,
                           watered_until_unix: float = 0.0, now: float = 0.0) -> float:
    stages = crop.get('growth_stages') or []
    max_stage = max(0, len(stages) - 1)
    if stage_index >= max_stage:
        return 0.0
    units_needed = max(0.0, float(stages[stage_index].get('stage_seconds', 0.0)) - float(growth_sec))
    for i in range(stage_index + 1, max_stage):
        units_needed += float(stages[i].get('stage_seconds', 0.0))
    wet_rem = max(0.0, float(watered_until_unix) - float(now)) if now > 0.0 else 0.0
    boosted_units = wet_rem * ORCHARD_WATER_SPEED_MULT
    if units_needed <= boosted_units:
        return round(units_needed / ORCHARD_WATER_SPEED_MULT, 1)
    return round(wet_rem + (units_needed - boosted_units), 1)


def _orchard_slot_dict(row, now: float) -> dict:
    slot_id = str(row['slot_id'])
    crop_id = str(row['crop_id'])
    crop = CROPS.get(crop_id, {})
    stages = crop.get('growth_stages') or []
    max_stage = max(0, len(stages) - 1)
    stage = max(0, min(max_stage, int(row['stage_index'])))
    growth = round(float(row['growth_sec']), 2)
    watered_until = max(0.0, float(row['watered_until_unix'] or 0.0))
    stage_name = str(stages[stage].get('stage_name', '')) if stages else ''
    mature = stage >= max_stage
    return {
        'slot_id': slot_id,
        'tree_id': crop_id,
        'crop_id': crop_id,
        'name': str(crop.get('name', crop_id)),
        'harvest_item_id': str(crop.get('harvest_item_id', '')),
        'stage_index': stage,
        'stage_name': stage_name,
        'growth_sec': growth,
        'watered_until_unix': watered_until,
        'watered': (not mature) and (watered_until > float(now)),
        'mature': mature,
        'remaining_sec': _orchard_remaining_sec(crop, stage, growth, watered_until, now),
        'updated_at': float(row['updated_at']),
    }


def get_orchard_slots(db: sqlite3.Connection, account: str, persona: str, now: float) -> dict[str, dict | None]:
    """Return all 3 backyard orchard slots (None when empty); migrates legacy world_orchard_trees once."""
    migrate_legacy_orchard_table(db, account, persona)
    rows = db.execute(
        'SELECT * FROM world_orchard_slots WHERE bot_account=? AND persona_id=?',
        (account, persona),
    ).fetchall()
    by_slot = {str(r['slot_id']): _orchard_slot_dict(r, now) for r in rows if str(r['slot_id']) in ORCHARD_SLOT_IDS}
    return {sid: by_slot.get(sid) for sid in ORCHARD_SLOT_IDS}


def ensure_orchard_trees(db: sqlite3.Connection, account: str, persona: str, now: float) -> dict[str, dict]:
    """Compatibility helper: return dict of planted orchard slots (empty dict on brand-new worlds)."""
    slots = get_orchard_slots(db, account, persona, now)
    return {sid: entry for sid, entry in slots.items() if entry is not None}


def _resolve_orchard_slot(slots: dict[str, dict | None], slot_or_tree_id: str, *, prefer_mature: bool = False) -> str:
    key = str(slot_or_tree_id or '').strip()
    if key in ORCHARD_SLOT_IDS:
        return key
    matches = [
        sid for sid in ORCHARD_SLOT_IDS
        if isinstance(slots.get(sid), dict) and slots[sid].get('crop_id') == key
    ]
    if not matches:
        return ''
    if prefer_mature:
        for sid in matches:
            if slots[sid].get('mature'):
                return sid
    return matches[0]


def advance_orchard_trees(db: sqlite3.Connection, account: str, persona: str, now: float) -> list[dict]:
    """Advance each planted orchard slot on its 5-stage timer with 1.8x watering speed boost."""
    slots = get_orchard_slots(db, account, persona, now)
    newly_matured = []
    for slot_id, tree in slots.items():
        if not isinstance(tree, dict):
            continue
        crop = CROPS.get(tree['crop_id'])
        if not crop:
            continue
        stages = crop.get('growth_stages') or []
        max_stage = max(0, len(stages) - 1)
        from_unix = float(tree['updated_at'] or now)
        elapsed = max(0.0, min(MAX_ADVANCE_SEC, float(now) - from_unix))
        if elapsed <= 0.0:
            continue
        stage = int(tree['stage_index'])
        was_mat = stage >= max_stage
        growth = float(tree['growth_sec'])
        watered_until = float(tree.get('watered_until_unix', 0.0))
        if not was_mat:
            wet = max(0.0, min(elapsed, watered_until - from_unix))
            dry = max(0.0, elapsed - wet)
            growth += wet * ORCHARD_WATER_SPEED_MULT + dry
            while stage < max_stage:
                needed = max(1.0, float(stages[stage].get('stage_seconds', 3600.0)))
                if growth < needed:
                    break
                growth -= needed
                stage += 1
            if stage >= max_stage:
                growth = 0.0
        db.execute(
            'UPDATE world_orchard_slots SET stage_index=?, growth_sec=?, updated_at=? '
            'WHERE bot_account=? AND persona_id=? AND slot_id=?',
            (stage, round(growth, 2), float(now), account, persona, slot_id),
        )
        if not was_mat and stage >= max_stage:
            newly_matured.append({
                'slot_id': slot_id,
                'tree_id': tree['crop_id'],
                'crop_id': tree['crop_id'],
                'crop_name': crop['name'],
            })
    return newly_matured


def plant_orchard(db: sqlite3.Connection, account: str, persona: str, slot_id: str,
                  crop_id: str, now: float) -> dict:
    """Plant a sapling into an empty backyard orchard slot (starts at stage 0 sapling)."""
    sid = str(slot_id or '').strip()
    if sid not in ORCHARD_SLOT_IDS:
        raise WorldError('invalid_orchard_slot', '后院里没有这个果树坑位哦。')
    cid = str(crop_id or '').strip()
    crop = CROPS.get(cid)
    if crop is None or crop.get('plot_type') != 'orchard_tree':
        raise WorldError('invalid_orchard_tree', '目录里没有这种果树苗哦。')
    advance_orchard_trees(db, account, persona, now)
    existing = db.execute(
        'SELECT 1 FROM world_orchard_slots WHERE bot_account=? AND persona_id=? AND slot_id=?',
        (account, persona, sid),
    ).fetchone()
    if existing is not None:
        raise WorldError('slot_occupied', '这个果树坑已经种着果树啦，想换种可以先铲除哦。')
    seed_id = str(crop.get('seed_item_id') or '')
    if not seed_id or not spend_items(db, account, persona, {seed_id: 1}, now):
        raise WorldError('no_sapling', f'{crop["name"]}树苗用完啦，可以先补领或在阿禾杂货铺购买。')
    db.execute(
        'INSERT INTO world_orchard_slots('
        'bot_account,persona_id,slot_id,crop_id,stage_index,growth_sec,watered_until_unix,updated_at) '
        'VALUES(?,?,?,?,0,0.0,0.0,?)',
        (account, persona, sid, cid, float(now)),
    )
    row = db.execute(
        'SELECT * FROM world_orchard_slots WHERE bot_account=? AND persona_id=? AND slot_id=?',
        (account, persona, sid),
    ).fetchone()
    slot_data = _orchard_slot_dict(row, now)
    line = f'在后院果树坑种下了{crop["name"]}树苗，期待它慢慢长大开花结果~'
    payload = {
        'slot_id': sid,
        'crop_id': cid,
        'crop_name': crop['name'],
        'seed_item_id': seed_id,
        'orchard_slot': slot_data,
        'line': line,
    }
    append_event(db, account, persona, 'orchard_planted', {
        'slot_id': sid, 'crop_id': cid, 'crop_name': crop['name'], 'line': line,
    }, now)
    record_timeline(db, account, persona, 'farm', f'在后院种下了{crop["name"]}树苗', payload, now)
    return payload


def water_orchard(db: sqlite3.Connection, account: str, persona: str, slot_or_tree_id: str,
                  now: float) -> dict:
    """Water a growing orchard tree to accelerate its growth by 1.8x for water_duration_sec."""
    advance_orchard_trees(db, account, persona, now)
    slots = get_orchard_slots(db, account, persona, now)
    sid = _resolve_orchard_slot(slots, slot_or_tree_id)
    if not sid:
        raise WorldError('invalid_orchard_slot', '后院里没有找到这棵果树哦。')
    tree = slots.get(sid)
    if not isinstance(tree, dict):
        raise WorldError('empty_orchard_slot', '这个树坑还是空的呢，先种下树苗吧。')
    if tree['mature']:
        raise WorldError('already_mature', f'{tree["name"]}已经成熟挂果啦，可以直接采摘~')
    crop = CROPS[tree['crop_id']]
    watered_until = float(now) + float(crop.get('water_duration_sec', ORCHARD_WATER_DURATION_SEC))
    db.execute(
        'UPDATE world_orchard_slots SET watered_until_unix=?, updated_at=? '
        'WHERE bot_account=? AND persona_id=? AND slot_id=?',
        (watered_until, float(now), account, persona, sid),
    )
    row = db.execute(
        'SELECT * FROM world_orchard_slots WHERE bot_account=? AND persona_id=? AND slot_id=?',
        (account, persona, sid),
    ).fetchone()
    slot_data = _orchard_slot_dict(row, now)
    line = f'给后院的{crop["name"]}树浇了水，接下来生长速度加快到 1.8 倍啦~'
    payload = {
        'slot_id': sid,
        'crop_id': crop['id'],
        'crop_name': crop['name'],
        'watered_until_unix': watered_until,
        'orchard_slot': slot_data,
        'line': line,
    }
    append_event(db, account, persona, 'orchard_watered', {
        'slot_id': sid, 'crop_id': crop['id'], 'crop_name': crop['name'],
        'watered_until_unix': watered_until, 'line': line,
    }, now)
    record_timeline(db, account, persona, 'farm', f'给后院{crop["name"]}树浇水加速', payload, now)
    return payload


def uproot_orchard(db: sqlite3.Connection, account: str, persona: str, slot_or_tree_id: str,
                   now: float) -> dict:
    """Uproot an orchard slot to make it empty for planting another species."""
    advance_orchard_trees(db, account, persona, now)
    slots = get_orchard_slots(db, account, persona, now)
    sid = _resolve_orchard_slot(slots, slot_or_tree_id)
    if not sid:
        raise WorldError('invalid_orchard_slot', '后院里没有找到这个果树坑位哦。')
    tree = slots.get(sid)
    if not isinstance(tree, dict):
        raise WorldError('empty_orchard_slot', '这个果树坑已经是空的啦。')
    crop_id = tree['crop_id']
    crop_name = tree['name']
    db.execute(
        'DELETE FROM world_orchard_slots WHERE bot_account=? AND persona_id=? AND slot_id=?',
        (account, persona, sid),
    )
    line = f'清理了后院果树坑里的{crop_name}，现在可以重新挑一株新树苗种下啦~'
    payload = {
        'slot_id': sid,
        'crop_id': crop_id,
        'crop_name': crop_name,
        'line': line,
    }
    append_event(db, account, persona, 'orchard_uprooted', payload, now)
    record_timeline(db, account, persona, 'farm', f'清理了果树坑的{crop_name}准备换种', payload, now)
    return payload


def harvest_orchard_tree(db: sqlite3.Connection, account: str, persona: str, slot_or_tree_id: str,
                         now: float) -> dict:
    """Harvest a mature backyard orchard slot and reset it to flowering stage (stage 2)."""
    key = str(slot_or_tree_id or '').strip()
    advance_orchard_trees(db, account, persona, now)
    slots = get_orchard_slots(db, account, persona, now)
    sid = _resolve_orchard_slot(slots, key, prefer_mature=True)
    if not sid:
        if key in ORCHARD_TREE_IDS:
            raise WorldError('empty_orchard_slot', '后院里目前还没有种这棵果树哦。')
        raise WorldError('invalid_orchard_tree', '后院里没有这棵果树哦。')
    tree = slots.get(sid)
    if not isinstance(tree, dict):
        raise WorldError('empty_orchard_slot', '这个果树坑还是空的呢，先种下树苗吧。')
    if not tree['mature']:
        mins = max(1, int(round(float(tree['remaining_sec']) / 60.0)))
        raise WorldError('orchard_not_mature', f'{tree["name"]}还没完全成熟呢，大约还需 {mins} 分钟~')
    crop = CROPS[tree['crop_id']]
    rng = random.Random(f'{account}:{persona}:{sid}:{crop["id"]}:{int(now)}')
    amount = rng.randint(int(crop['yield_min']), int(crop['yield_max']))
    regrow_stage = int(crop.get('regrow_stage_index', 2))
    db.execute(
        'UPDATE world_orchard_slots SET stage_index=?, growth_sec=0.0, updated_at=? '
        'WHERE bot_account=? AND persona_id=? AND slot_id=?',
        (regrow_stage, float(now), account, persona, sid),
    )
    meta = get_farm_meta(db, account, persona, now)
    db.execute(
        'UPDATE world_farm_meta SET total_harvested=?, updated_at=? WHERE bot_account=? AND persona_id=?',
        (int(meta['total_harvested']) + amount, float(now), account, persona),
    )
    new_count = add_item(db, account, persona, crop['harvest_item_id'], amount, now)
    updated_row = db.execute(
        'SELECT * FROM world_orchard_slots WHERE bot_account=? AND persona_id=? AND slot_id=?',
        (account, persona, sid),
    ).fetchone()
    updated_slot = _orchard_slot_dict(updated_row, now)
    line = f'从后院果树摘下了新鲜的{crop["name"]} ×{amount}，放进果篮啦~'
    payload = {
        'slot_id': sid,
        'tree_id': crop['id'],
        'crop_id': crop['id'],
        'crop_name': crop['name'],
        'item_id': crop['harvest_item_id'],
        'amount': amount,
        'new_inventory_count': new_count,
        'orchard_slot': updated_slot,
        'orchard_tree': updated_slot,
        'line': line,
    }
    append_event(db, account, persona, 'orchard_harvested', {
        'slot_id': sid, 'tree_id': crop['id'], 'crop_id': crop['id'], 'crop_name': crop['name'],
        'item_id': crop['harvest_item_id'], 'amount': amount,
        'new_inventory_count': new_count, 'line': line,
    }, now)
    record_timeline(db, account, persona, 'farm', f'在后院采摘了 {crop["name"]} ×{amount}', payload, now)
    return payload


def water_dry_plots_from_rain_barrel(db: sqlite3.Connection, account: str, persona: str,
                                     now: float, *, scene_id: str = 'back_yard') -> dict:
    """Draw water from the rain barrel and bulk-water all dry immature plots in the target scene."""
    advance_plots(db, account, persona, now)
    target_scene = str(scene_id or 'back_yard').strip() or 'back_yard'
    plots = get_plots(db, account, persona)
    prefix = '' if target_scene == 'all' else f'{target_scene}:'
    watered_cells: list[str] = []
    max_until = 0.0
    for cell_key, plot in sorted(plots.items()):
        if prefix and not cell_key.startswith(prefix):
            continue
        if is_mature(plot):
            continue
        if float(plot['watered_until_unix']) > float(now):
            continue
        crop = CROPS.get(plot['crop_id'])
        if not crop:
            continue
        watered_until = float(now) + float(crop.get('water_duration_sec', 7200))
        db.execute(
            'UPDATE world_farm_plots SET watered_until_unix=?, updated_at=? '
            'WHERE bot_account=? AND persona_id=? AND cell_key=?',
            (watered_until, float(now), account, persona, cell_key),
        )
        watered_cells.append(cell_key)
        max_until = max(max_until, watered_until)

    count = len(watered_cells)
    if count > 0:
        line = f'从木质雨水桶舀起清凉雨水，一口气润湿了 {count} 格干燥菜地~'
    else:
        line = '从木质雨水桶舀了一瓢清凉雨水，后院菜地现在都湿润润的呢~'
    payload = {
        'scene': target_scene,
        'watered_count': count,
        'watered_cells': watered_cells,
        'watered_until_unix': max_until,
        'line': line,
    }
    append_event(db, account, persona, 'rain_barrel_watered', payload, now)
    if count > 0:
        record_timeline(db, account, persona, 'farm', f'用后院雨水桶一键润田（润湿 {count} 格）', payload, now)
    else:
        record_timeline(db, account, persona, 'farm', '在后院雨水桶打水巡田', payload, now)
    return payload


def farm_summary(db: sqlite3.Connection, account: str, persona: str, now: float) -> dict:
    plots = get_plots(db, account, persona)
    meta = get_farm_meta(db, account, persona, now)
    orchard_slots = get_orchard_slots(db, account, persona, now)
    orchard_trees = {sid: entry for sid, entry in orchard_slots.items() if entry is not None}
    mature_list = []
    dry_list = []
    growing_list = []
    for p in plots.values():
        crop = CROPS.get(p['crop_id'], {})
        entry = {'cell_key': p['cell_key'], 'crop_id': p['crop_id'], 'name': crop.get('name', p['crop_id']),
                 'stage_index': p['stage_index'], 'watered': float(p['watered_until_unix']) > float(now)}
        if is_mature(p):
            mature_list.append(entry)
        else:
            growing_list.append(entry)
            if not entry['watered']:
                dry_list.append(entry)
    orchard_mature = [t for t in orchard_trees.values() if t.get('mature')]
    return {
        'plots': plots,
        'orchard_slots': orchard_slots,
        'orchard_trees': orchard_trees,
        'orchard_planted_count': len(orchard_trees),
        'orchard_mature_count': len(orchard_mature),
        'total_harvested': int(meta['total_harvested']),
        'mature_count': len(mature_list),
        'dry_count': len(dry_list),
        'growing_count': len(growing_list),
        'mature': mature_list,
    }
