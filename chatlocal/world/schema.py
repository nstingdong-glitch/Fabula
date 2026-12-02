"""SQLite schema and idempotent migrations for the unified World simulation."""
import json
import sqlite3

from .manifest import (
    DEFAULT_ACTOR, DEFAULT_OUTFIT_ACCESSORY, DEFAULT_OUTFIT_COLOR,
    DEFAULT_ZONE, LEGACY_ORCHARD_TO_SLOT, LEGACY_ZONE_MAP, ORCHARD_SLOT_IDS,
    OUTFIT_ACCESSORIES, OUTFIT_COLORS, START_COINS, START_INVENTORY, normalize_zone_id,
)

_CREATE_SQL = '''
CREATE TABLE IF NOT EXISTS world_godot_saves (
    bot_account TEXT NOT NULL, persona_id TEXT NOT NULL,
    schema_version TEXT NOT NULL DEFAULT '1.0', revision INTEGER NOT NULL DEFAULT 1,
    save_json TEXT NOT NULL, updated_at REAL NOT NULL,
    PRIMARY KEY (bot_account, persona_id)
);
CREATE TABLE IF NOT EXISTS world_pet_state (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    zone_id TEXT NOT NULL DEFAULT 'house_1f',
    tile_x INTEGER NOT NULL DEFAULT 8,
    tile_y INTEGER NOT NULL DEFAULT 6,
    anchor_id TEXT NOT NULL DEFAULT 'center_rug',
    pose TEXT NOT NULL DEFAULT 'idle_down',
    satiety REAL NOT NULL DEFAULT 80.0,
    hydration REAL NOT NULL DEFAULT 80.0,
    comfort REAL NOT NULL DEFAULT 90.0,
    energy REAL NOT NULL DEFAULT 80.0,
    social REAL NOT NULL DEFAULT 75.0,
    curiosity REAL NOT NULL DEFAULT 75.0,
    bond_exp INTEGER NOT NULL DEFAULT 0,
    bond_level INTEGER NOT NULL DEFAULT 1,
    override_anchor TEXT NOT NULL DEFAULT '',
    override_pose TEXT NOT NULL DEFAULT '',
    override_line TEXT NOT NULL DEFAULT '',
    override_until REAL NOT NULL DEFAULT 0.0,
    override_zone TEXT NOT NULL DEFAULT '',
    intent_seq INTEGER NOT NULL DEFAULT 0,
    current_activity_json TEXT NOT NULL DEFAULT '{}',
    recent_activities_json TEXT NOT NULL DEFAULT '[]',
    last_fed_at REAL NOT NULL DEFAULT 0.0,
    last_interacted_at REAL NOT NULL DEFAULT 0.0,
    outfit_color TEXT NOT NULL DEFAULT 'caramel_classic',
    outfit_accessory TEXT NOT NULL DEFAULT 'acc_star_candy_clip',
    migrated_save_rev INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (bot_account, persona_id)
);
CREATE TABLE IF NOT EXISTS world_actors (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    actor_kind TEXT NOT NULL DEFAULT 'pet',
    display_name TEXT NOT NULL DEFAULT '星糖',
    zone_id TEXT NOT NULL DEFAULT 'house_1f',
    anchor_id TEXT NOT NULL DEFAULT 'center_rug',
    pose TEXT NOT NULL DEFAULT 'idle_down',
    affinity INTEGER NOT NULL DEFAULT 0,
    meta_json TEXT NOT NULL DEFAULT '{}',
    expires_at REAL NOT NULL DEFAULT 0.0,
    updated_at REAL NOT NULL,
    PRIMARY KEY (bot_account, persona_id, actor_id)
);
CREATE TABLE IF NOT EXISTS world_inventory (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    actor_id TEXT NOT NULL DEFAULT 'xingtang',
    item_id TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0.0,
    PRIMARY KEY (bot_account, persona_id, actor_id, item_id)
);
CREATE TABLE IF NOT EXISTS world_farm_plots (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    cell_key TEXT NOT NULL,
    crop_id TEXT NOT NULL,
    stage_index INTEGER NOT NULL DEFAULT 0,
    growth_sec REAL NOT NULL DEFAULT 0.0,
    watered_until_unix REAL NOT NULL DEFAULT 0.0,
    regrowing INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0.0,
    PRIMARY KEY (bot_account, persona_id, cell_key)
);
CREATE TABLE IF NOT EXISTS world_farm_meta (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    total_harvested INTEGER NOT NULL DEFAULT 0,
    last_auto_water_at REAL NOT NULL DEFAULT 0.0,
    updated_at REAL NOT NULL DEFAULT 0.0,
    PRIMARY KEY (bot_account, persona_id)
);
CREATE TABLE IF NOT EXISTS world_orchard_trees (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    tree_id TEXT NOT NULL,
    crop_id TEXT NOT NULL,
    stage_index INTEGER NOT NULL DEFAULT 2,
    growth_sec REAL NOT NULL DEFAULT 0.0,
    updated_at REAL NOT NULL DEFAULT 0.0,
    PRIMARY KEY (bot_account, persona_id, tree_id)
);
CREATE TABLE IF NOT EXISTS world_orchard_slots (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    slot_id TEXT NOT NULL,
    crop_id TEXT NOT NULL,
    stage_index INTEGER NOT NULL DEFAULT 0,
    growth_sec REAL NOT NULL DEFAULT 0.0,
    watered_until_unix REAL NOT NULL DEFAULT 0.0,
    updated_at REAL NOT NULL DEFAULT 0.0,
    PRIMARY KEY (bot_account, persona_id, slot_id)
);
CREATE TABLE IF NOT EXISTS world_kitchen (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    recipe_id TEXT NOT NULL DEFAULT '',
    started_unix REAL NOT NULL DEFAULT 0.0,
    ready_unix REAL NOT NULL DEFAULT 0.0,
    collected INTEGER NOT NULL DEFAULT 1,
    table_dish_id TEXT NOT NULL DEFAULT '',
    total_baked INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0.0,
    PRIMARY KEY (bot_account, persona_id)
);
CREATE TABLE IF NOT EXISTS world_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    actor_id TEXT NOT NULL DEFAULT 'xingtang',
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_world_events_scope
    ON world_events(bot_account, persona_id, id);
CREATE TABLE IF NOT EXISTS world_commands (
    cmd_id TEXT PRIMARY KEY,
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    actor_id TEXT NOT NULL DEFAULT 'xingtang',
    verb TEXT NOT NULL,
    target_json TEXT NOT NULL DEFAULT '{}',
    source TEXT NOT NULL DEFAULT 'guide',
    sender_id TEXT NOT NULL DEFAULT '',
    actor_label TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'accepted',
    reason TEXT NOT NULL DEFAULT '',
    line TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    expires_at REAL NOT NULL DEFAULT 0.0
);
CREATE INDEX IF NOT EXISTS idx_world_commands_scope
    ON world_commands(bot_account, persona_id, status, created_at);
CREATE TABLE IF NOT EXISTS world_pending_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    food_label TEXT NOT NULL DEFAULT '',
    sender_id TEXT NOT NULL DEFAULT '',
    actor_label TEXT NOT NULL DEFAULT '群友',
    source TEXT NOT NULL DEFAULT 'group',
    bedside INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at REAL NOT NULL,
    consumed_at REAL NOT NULL DEFAULT 0.0
);
CREATE INDEX IF NOT EXISTS idx_world_deliveries_scope
    ON world_pending_deliveries(bot_account, persona_id, status, id);
CREATE TABLE IF NOT EXISTS world_social (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    member_id TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '群友',
    affinity INTEGER NOT NULL DEFAULT 0,
    gift_count INTEGER NOT NULL DEFAULT 0,
    last_gift_item TEXT NOT NULL DEFAULT '',
    last_gift_label TEXT NOT NULL DEFAULT '',
    last_gift_at REAL NOT NULL DEFAULT 0.0,
    PRIMARY KEY (bot_account, persona_id, member_id)
);
CREATE TABLE IF NOT EXISTS world_gift_quota (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    day_key TEXT NOT NULL,
    used_count INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0.0,
    PRIMARY KEY (bot_account, persona_id, day_key)
);
CREATE TABLE IF NOT EXISTS world_mailbox (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    day_key TEXT NOT NULL,
    note_id TEXT NOT NULL,
    sender_id TEXT NOT NULL DEFAULT '',
    sender_name TEXT NOT NULL DEFAULT '',
    sender_role TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    reward_json TEXT NOT NULL DEFAULT '{}',
    claimed INTEGER NOT NULL DEFAULT 0,
    claimed_at REAL NOT NULL DEFAULT 0.0,
    created_at REAL NOT NULL DEFAULT 0.0,
    PRIMARY KEY (bot_account, persona_id, day_key)
);
CREATE TABLE IF NOT EXISTS world_wallet (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    star_coins INTEGER NOT NULL DEFAULT 80,
    last_allowance_day TEXT NOT NULL DEFAULT '',
    gacha_day_key TEXT NOT NULL DEFAULT '',
    gacha_count_today INTEGER NOT NULL DEFAULT 0,
    gacha_collection_json TEXT NOT NULL DEFAULT '[]',
    updated_at REAL NOT NULL DEFAULT 0.0,
    PRIMARY KEY (bot_account, persona_id)
);
CREATE TABLE IF NOT EXISTS world_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    delta INTEGER NOT NULL,
    balance_after INTEGER NOT NULL,
    reason TEXT NOT NULL,
    ref_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_world_ledger_scope
    ON world_ledger(bot_account, persona_id, id DESC);
CREATE TABLE IF NOT EXISTS world_shop_stock (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    shop_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    stock INTEGER NOT NULL DEFAULT 0,
    restock_day TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (bot_account, persona_id, shop_id, item_id)
);
CREATE TABLE IF NOT EXISTS world_daily_plan (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    day_key TEXT NOT NULL,
    blocks_json TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'rule',
    created_at REAL NOT NULL,
    PRIMARY KEY (bot_account, persona_id, day_key)
);
CREATE TABLE IF NOT EXISTS world_timeline (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_world_timeline_scope
    ON world_timeline(bot_account, persona_id, created_at DESC, id DESC);
CREATE TABLE IF NOT EXISTS world_snapshots (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    mime_type TEXT NOT NULL DEFAULT 'image/png',
    image_b64 TEXT NOT NULL DEFAULT '',
    zone_id TEXT NOT NULL DEFAULT 'house_1f',
    caption TEXT NOT NULL DEFAULT '',
    captured_at REAL NOT NULL DEFAULT 0.0,
    PRIMARY KEY (bot_account, persona_id)
);
CREATE TABLE IF NOT EXISTS world_room_decors (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    zone_id TEXT NOT NULL DEFAULT 'house_1f',
    slot_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    ref_type TEXT NOT NULL DEFAULT '',
    ref_id TEXT NOT NULL DEFAULT '',
    preview_text TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    PRIMARY KEY (bot_account, persona_id, zone_id, slot_id)
);
CREATE TABLE IF NOT EXISTS world_activity_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    zone_id TEXT NOT NULL DEFAULT 'house_1f',
    action_type TEXT NOT NULL,
    summary TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_world_activity_scope
    ON world_activity_log(bot_account, persona_id, at DESC, id DESC);
CREATE TABLE IF NOT EXISTS world_season_config (
    id INTEGER PRIMARY KEY CHECK(id=1),
    mode TEXT NOT NULL DEFAULT 'auto',
    updated_at REAL NOT NULL DEFAULT 0.0
);
INSERT OR IGNORE INTO world_season_config(id, mode, updated_at) VALUES(1, 'auto', 0.0);
'''

_PET_STATE_MIGRATIONS = (
    ('override_zone', "TEXT NOT NULL DEFAULT ''"),
    ('energy', 'REAL NOT NULL DEFAULT 80.0'),
    ('social', 'REAL NOT NULL DEFAULT 75.0'),
    ('curiosity', 'REAL NOT NULL DEFAULT 75.0'),
    ('intent_seq', 'INTEGER NOT NULL DEFAULT 0'),
    ('current_activity_json', "TEXT NOT NULL DEFAULT '{}'"),
    ('recent_activities_json', "TEXT NOT NULL DEFAULT '[]'"),
    ('outfit_color', "TEXT NOT NULL DEFAULT 'caramel_classic'"),
    ('outfit_accessory', "TEXT NOT NULL DEFAULT 'acc_star_candy_clip'"),
    ('migrated_save_rev', 'INTEGER NOT NULL DEFAULT 0'),
)


def migrate_legacy_orchard_table(db: sqlite3.Connection, account: str | None = None,
                                 persona: str | None = None) -> int:
    """One-time migration from legacy world_orchard_trees into slot-based world_orchard_slots."""
    if account is not None and persona is not None:
        scopes = [(account, persona)]
    else:
        rows = db.execute('SELECT DISTINCT bot_account, persona_id FROM world_orchard_trees').fetchall()
        scopes = [(str(r[0]), str(r[1])) for r in rows]
    migrated_total = 0
    for acc, per in scopes:
        legacy_rows = db.execute(
            'SELECT tree_id, crop_id, stage_index, growth_sec, updated_at '
            'FROM world_orchard_trees WHERE bot_account=? AND persona_id=? ORDER BY tree_id ASC',
            (acc, per),
        ).fetchall()
        if not legacy_rows:
            continue
        existing_slots = {
            str(r[0]) for r in db.execute(
                'SELECT slot_id FROM world_orchard_slots WHERE bot_account=? AND persona_id=?',
                (acc, per),
            ).fetchall()
        }
        overflow = []
        for lr in legacy_rows:
            tid = str(lr['tree_id'])
            crop_id = str(lr['crop_id'] or tid)
            shifted_stage = max(2, min(4, int(lr['stage_index']) + 2))
            entry = (crop_id, shifted_stage, max(0.0, float(lr['growth_sec'] or 0.0)), float(lr['updated_at'] or 0.0))
            target_slot = LEGACY_ORCHARD_TO_SLOT.get(tid, '')
            if target_slot and target_slot not in existing_slots:
                db.execute(
                    'INSERT OR REPLACE INTO world_orchard_slots('
                    'bot_account,persona_id,slot_id,crop_id,stage_index,growth_sec,watered_until_unix,updated_at) '
                    'VALUES(?,?,?,?,?,?,0.0,?)',
                    (acc, per, target_slot, *entry),
                )
                existing_slots.add(target_slot)
                migrated_total += 1
            else:
                overflow.append(entry)
        for entry in overflow:
            for sid in ORCHARD_SLOT_IDS:
                if sid not in existing_slots:
                    db.execute(
                        'INSERT OR REPLACE INTO world_orchard_slots('
                        'bot_account,persona_id,slot_id,crop_id,stage_index,growth_sec,watered_until_unix,updated_at) '
                        'VALUES(?,?,?,?,?,?,0.0,?)',
                        (acc, per, sid, *entry),
                    )
                    existing_slots.add(sid)
                    migrated_total += 1
                    break
        db.execute('DELETE FROM world_orchard_trees WHERE bot_account=? AND persona_id=?', (acc, per))
    return migrated_total


def initialize(db: sqlite3.Connection) -> None:
    """Create all World tables and migrate legacy columns and zone IDs in place."""
    db.executescript(_CREATE_SQL)
    columns = {row[1] for row in db.execute('PRAGMA table_info(world_pet_state)')}
    for name, ddl in _PET_STATE_MIGRATIONS:
        if name not in columns:
            db.execute(f'ALTER TABLE world_pet_state ADD COLUMN {name} {ddl}')
    # Migrate any legacy zone names in world_pet_state / world_room_decors / world_activity_log
    for old_id, new_id in LEGACY_ZONE_MAP.items():
        db.execute('UPDATE world_pet_state SET zone_id=? WHERE zone_id=?', (new_id, old_id))
        db.execute('UPDATE world_pet_state SET override_zone=? WHERE override_zone=?', (new_id, old_id))
        db.execute('UPDATE world_activity_log SET zone_id=? WHERE zone_id=?', (new_id, old_id))
    migrate_legacy_orchard_table(db)


def migrate_godot_save_if_needed(db: sqlite3.Connection, account: str, persona: str, now: float) -> bool:
    """One-time idempotent migration from world_godot_saves.save_json into structured tables."""
    pet = db.execute(
        'SELECT migrated_save_rev FROM world_pet_state WHERE bot_account=? AND persona_id=?',
        (account, persona),
    ).fetchone()
    if pet is not None and int(pet['migrated_save_rev'] or 0) > 0:
        return False
    save_row = db.execute(
        'SELECT revision, save_json FROM world_godot_saves WHERE bot_account=? AND persona_id=?',
        (account, persona),
    ).fetchone()
    if save_row is None:
        return False
    try:
        data = json.loads(save_row['save_json'] or '{}')
    except (ValueError, TypeError):
        return False
    if not isinstance(data, dict):
        return False

    inv_existing = db.execute(
        'SELECT count(*) FROM world_inventory WHERE bot_account=? AND persona_id=? AND actor_id=?',
        (account, persona, DEFAULT_ACTOR),
    ).fetchone()[0]
    inv = data.get('inventory')
    if inv_existing == 0 and isinstance(inv, dict) and inv:
        for item_id, cnt in inv.items():
            try:
                qty = max(0, int(cnt))
            except (TypeError, ValueError):
                continue
            db.execute(
                'INSERT OR REPLACE INTO world_inventory(bot_account,persona_id,actor_id,item_id,count,updated_at) '
                'VALUES(?,?,?,?,?,?)',
                (account, persona, DEFAULT_ACTOR, str(item_id), qty, now),
            )

    plots_existing = db.execute(
        'SELECT count(*) FROM world_farm_plots WHERE bot_account=? AND persona_id=?',
        (account, persona),
    ).fetchone()[0]
    plots = data.get('farm_plots')
    if plots_existing == 0 and isinstance(plots, dict) and plots:
        for cell_key, plot in plots.items():
            if not isinstance(plot, dict) or not plot.get('crop_id'):
                continue
            db.execute(
                'INSERT OR REPLACE INTO world_farm_plots('
                'bot_account,persona_id,cell_key,crop_id,stage_index,growth_sec,watered_until_unix,regrowing,updated_at) '
                'VALUES(?,?,?,?,?,?,?,?,?)',
                (account, persona, str(cell_key), str(plot['crop_id']),
                 int(plot.get('stage_index', 0)), float(plot.get('growth_sec', 0.0)),
                 float(plot.get('watered_until_unix', 0.0)),
                 1 if plot.get('regrowing') else 0, now),
            )

    stats = data.get('stats') if isinstance(data.get('stats'), dict) else {}
    total_harvested = int(stats.get('total_harvested', 0) or 0)
    db.execute(
        'INSERT OR IGNORE INTO world_farm_meta(bot_account,persona_id,total_harvested,last_auto_water_at,updated_at) '
        'VALUES(?,?,?,0.0,?)',
        (account, persona, total_harvested, now),
    )

    orchard_existing = db.execute(
        'SELECT count(*) FROM world_orchard_slots WHERE bot_account=? AND persona_id=?',
        (account, persona),
    ).fetchone()[0]
    orchard_slots_data = data.get('orchard_slots')
    orchard_data = data.get('orchard_trees')
    if orchard_existing == 0 and isinstance(orchard_slots_data, dict):
        for sid in ORCHARD_SLOT_IDS:
            sstate = orchard_slots_data.get(sid)
            if not isinstance(sstate, dict) or not sstate.get('crop_id'):
                continue
            db.execute(
                'INSERT OR REPLACE INTO world_orchard_slots('
                'bot_account,persona_id,slot_id,crop_id,stage_index,growth_sec,watered_until_unix,updated_at) '
                'VALUES(?,?,?,?,?,?,?,?)',
                (account, persona, sid, str(sstate['crop_id']),
                 max(0, min(4, int(sstate.get('stage_index', 0)))),
                 max(0.0, float(sstate.get('growth_sec', 0.0))),
                 max(0.0, float(sstate.get('watered_until_unix', 0.0))), now),
            )
    elif orchard_existing == 0 and isinstance(orchard_data, dict) and orchard_data:
        used_slots: set[str] = set()
        overflow = []
        for tree_id, tstate in orchard_data.items():
            if not isinstance(tstate, dict):
                continue
            crop_id = str(tstate.get('crop_id') or tree_id)
            shifted_stage = max(2, min(4, int(tstate.get('stage_index', 2)) + 2))
            entry = (crop_id, shifted_stage, max(0.0, float(tstate.get('growth_sec', 0.0))),
                     max(0.0, float(tstate.get('watered_until_unix', 0.0))))
            target_slot = LEGACY_ORCHARD_TO_SLOT.get(str(tree_id), '')
            if target_slot and target_slot not in used_slots:
                db.execute(
                    'INSERT OR REPLACE INTO world_orchard_slots('
                    'bot_account,persona_id,slot_id,crop_id,stage_index,growth_sec,watered_until_unix,updated_at) '
                    'VALUES(?,?,?,?,?,?,?,?)',
                    (account, persona, target_slot, *entry, now),
                )
                used_slots.add(target_slot)
            else:
                overflow.append(entry)
        for entry in overflow:
            for sid in ORCHARD_SLOT_IDS:
                if sid not in used_slots:
                    db.execute(
                        'INSERT OR REPLACE INTO world_orchard_slots('
                        'bot_account,persona_id,slot_id,crop_id,stage_index,growth_sec,watered_until_unix,updated_at) '
                        'VALUES(?,?,?,?,?,?,?,?)',
                        (account, persona, sid, *entry, now),
                    )
                    used_slots.add(sid)
                    break

    kitchen_existing = db.execute(
        'SELECT 1 FROM world_kitchen WHERE bot_account=? AND persona_id=?',
        (account, persona),
    ).fetchone()
    if kitchen_existing is None:
        oven = data.get('oven_queue') if isinstance(data.get('oven_queue'), dict) else {}
        recipe_id = str(oven.get('recipe_id') or '')
        started_unix = float(oven.get('started_unix') or 0.0)
        ready_unix = float(oven.get('ready_unix') or 0.0)
        collected = 1 if (not recipe_id or oven.get('collected', False)) else 0
        table_dish = str(data.get('table_dish_id') or '')
        total_baked = int(stats.get('total_baked', 0) or 0)
        db.execute(
            'INSERT OR REPLACE INTO world_kitchen('
            'bot_account,persona_id,recipe_id,started_unix,ready_unix,collected,table_dish_id,total_baked,updated_at) '
            'VALUES(?,?,?,?,?,?,?,?,?)',
            (account, persona, recipe_id, started_unix, ready_unix, collected, table_dish, total_baked, now),
        )

    saved_zone = normalize_zone_id(
        data.get('xingtang_scene') or (data.get('xingtang') or {}).get('scene') or data.get('current_scene') or DEFAULT_ZONE
    )
    xt = data.get('xingtang') if isinstance(data.get('xingtang'), dict) else {}
    saved_color = str(data.get('outfit_color') or xt.get('outfit_color') or '')
    saved_acc = str(data.get('outfit_accessory') or xt.get('outfit_accessory') or '')
    if saved_color not in OUTFIT_COLORS:
        saved_color = DEFAULT_OUTFIT_COLOR
    if saved_acc not in OUTFIT_ACCESSORIES:
        saved_acc = DEFAULT_OUTFIT_ACCESSORY
    if pet is not None:
        db.execute(
            'UPDATE world_pet_state SET migrated_save_rev=?, zone_id=?, outfit_color=?, outfit_accessory=? '
            'WHERE bot_account=? AND persona_id=?',
            (max(1, int(save_row['revision'] or 1)), saved_zone, saved_color, saved_acc, account, persona),
        )
    return True
