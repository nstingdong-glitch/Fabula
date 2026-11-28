"""Authoritative backend kitchen / oven queue and table dish state."""
import sqlite3

from .events import append_event, record_timeline
from .inventory import add_item, count_item, has_cost, spend_items
from .manifest import ALL_ITEMS, RECIPES, WorldError


def ensure_kitchen(db: sqlite3.Connection, account: str, persona: str, now: float) -> dict:
    row = db.execute(
        'SELECT * FROM world_kitchen WHERE bot_account=? AND persona_id=?',
        (account, persona),
    ).fetchone()
    if row is None:
        db.execute(
            'INSERT OR IGNORE INTO world_kitchen('
            'bot_account,persona_id,recipe_id,started_unix,ready_unix,collected,table_dish_id,total_baked,updated_at) '
            "VALUES(?,?,'',0.0,0.0,1,'',0,?)",
            (account, persona, float(now)),
        )
        row = db.execute(
            'SELECT * FROM world_kitchen WHERE bot_account=? AND persona_id=?',
            (account, persona),
        ).fetchone()
    return dict(row)


def _recipe_cost(recipe: dict) -> dict[str, int]:
    cost: dict[str, int] = {}
    for ing in recipe.get('ingredients', []):
        iid = ing['item_id']
        cost[iid] = cost.get(iid, 0) + int(ing['count'])
    return cost


def kitchen_payload(db: sqlite3.Connection, account: str, persona: str, now: float) -> dict:
    k = ensure_kitchen(db, account, persona, now)
    recipe_id = str(k['recipe_id'] or '')
    collected = bool(k['collected'])
    occupied = bool(recipe_id) and not collected
    ready_unix = float(k['ready_unix'] or 0.0)
    ready = occupied and float(now) >= ready_unix
    remaining = max(0.0, ready_unix - float(now)) if occupied else 0.0
    table_dish = str(k['table_dish_id'] or '')
    if table_dish and count_item(db, account, persona, table_dish, now) <= 0:
        table_dish = ''
        db.execute(
            "UPDATE world_kitchen SET table_dish_id='', updated_at=? WHERE bot_account=? AND persona_id=?",
            (float(now), account, persona),
        )
    oven_queue = {}
    if recipe_id:
        oven_queue = {
            'recipe_id': recipe_id,
            'recipe_name': RECIPES.get(recipe_id, {}).get('name', recipe_id),
            'started_unix': float(k['started_unix'] or 0.0),
            'ready_unix': ready_unix,
            'collected': collected,
        }
    return {
        'occupied': occupied,
        'ready_to_collect': ready,
        'remaining_sec': round(remaining, 1),
        'oven_queue': oven_queue,
        'table_dish_id': table_dish,
        'table_dish_name': ALL_ITEMS.get(table_dish, {}).get('name', '') if table_dish else '',
        'total_baked': int(k['total_baked'] or 0),
    }


def advance_kitchen(db: sqlite3.Connection, account: str, persona: str, now: float) -> dict | None:
    """Check if an in-progress bake just became ready."""
    k = ensure_kitchen(db, account, persona, now)
    recipe_id = str(k['recipe_id'] or '')
    if not recipe_id or bool(k['collected']):
        return None
    ready_unix = float(k['ready_unix'] or 0.0)
    prev_updated = float(k['updated_at'] or 0.0)
    if float(now) >= ready_unix and prev_updated < ready_unix:
        db.execute(
            'UPDATE world_kitchen SET updated_at=? WHERE bot_account=? AND persona_id=?',
            (float(now), account, persona),
        )
        recipe = RECIPES.get(recipe_id, {})
        payload = {'recipe_id': recipe_id, 'recipe_name': recipe.get('name', recipe_id)}
        append_event(db, account, persona, 'oven_ready', payload, now)
        record_timeline(db, account, persona, 'kitchen', f'烤箱里的{payload["recipe_name"]}烤好啦', payload, now)
        return payload
    return None


def can_bake_any(db: sqlite3.Connection, account: str, persona: str, now: float) -> str | None:
    k = kitchen_payload(db, account, persona, now)
    if k['occupied']:
        return None
    for rid, recipe in RECIPES.items():
        if has_cost(db, account, persona, _recipe_cost(recipe), now):
            return rid
    return None


def start_baking(db: sqlite3.Connection, account: str, persona: str, recipe_id: str, now: float) -> dict:
    recipe = RECIPES.get(str(recipe_id or ''))
    if recipe is None:
        raise WorldError('invalid_recipe', '食谱里没有这道点心。')
    k = kitchen_payload(db, account, persona, now)
    if k['occupied']:
        raise WorldError('oven_busy', '烤箱里正在烤别的点心呢，等出炉再烤下一炉吧~')
    cost = _recipe_cost(recipe)
    if not spend_items(db, account, persona, cost, now):
        raise WorldError('insufficient_ingredients', f'做{recipe["name"]}的材料还不够哦。')
    ready_unix = float(now) + float(recipe['cook_time_sec'])
    db.execute(
        'UPDATE world_kitchen SET recipe_id=?, started_unix=?, ready_unix=?, collected=0, updated_at=? '
        'WHERE bot_account=? AND persona_id=?',
        (recipe_id, float(now), ready_unix, float(now), account, persona),
    )
    payload = {
        'recipe_id': recipe_id, 'recipe_name': recipe['name'],
        'started_unix': float(now), 'ready_unix': ready_unix,
    }
    append_event(db, account, persona, 'oven_started', payload, now)
    record_timeline(db, account, persona, 'kitchen', f'开始烘焙{recipe["name"]}', payload, now)
    return payload


def collect_dish(db: sqlite3.Connection, account: str, persona: str, now: float) -> dict:
    k = kitchen_payload(db, account, persona, now)
    if not k['occupied']:
        raise WorldError('oven_empty', '烤箱里现在空空的。')
    if not k['ready_to_collect']:
        raise WorldError('oven_not_ready', '点心还在烤呢，再稍等一会儿~')
    recipe_id = k['oven_queue']['recipe_id']
    recipe = RECIPES[recipe_id]
    result_item = recipe['result_item_id']
    result_count = int(recipe.get('result_count', 1))
    new_count = add_item(db, account, persona, result_item, result_count, now)
    db.execute(
        'UPDATE world_kitchen SET collected=1, table_dish_id=?, total_baked=total_baked+?, updated_at=? '
        'WHERE bot_account=? AND persona_id=?',
        (result_item, result_count, float(now), account, persona),
    )
    payload = {
        'recipe_id': recipe_id, 'recipe_name': recipe['name'],
        'result_item_id': result_item, 'result_count': result_count,
        'new_inventory_count': new_count,
    }
    append_event(db, account, persona, 'oven_collected', payload, now)
    record_timeline(db, account, persona, 'kitchen', f'端出了刚烤好的{recipe["name"]} ×{result_count}', payload, now)
    return payload
