"""Authoritative inventory, Star Coins wallet, ledger, town shops, and gacha."""
import json
import random
import sqlite3
from datetime import datetime

from .events import append_event, record_timeline
from .manifest import (
    ALL_ITEMS, ALLOWANCE_BASE, ALLOWANCE_PER_LEVEL, CROPS, DEFAULT_ACTOR,
    GACHA_COST_COINS, GACHA_FREE_DAILY, GACHA_PRIZES, PANTRY_ITEMS,
    PANTRY_LOW_THRESHOLD, PANTRY_REFILL_TARGET, SHOPS, START_COINS,
    START_INVENTORY, TZ_SHANGHAI, WorldError, day_key_for,
)


def ensure_inventory(db: sqlite3.Connection, account: str, persona: str, now: float,
                     *, actor_id: str = DEFAULT_ACTOR) -> dict[str, int]:
    rows = db.execute(
        'SELECT item_id, count FROM world_inventory WHERE bot_account=? AND persona_id=? AND actor_id=?',
        (account, persona, actor_id),
    ).fetchall()
    if not rows:
        for item_id, cnt in START_INVENTORY.items():
            db.execute(
                'INSERT OR IGNORE INTO world_inventory(bot_account,persona_id,actor_id,item_id,count,updated_at) '
                'VALUES(?,?,?,?,?,?)',
                (account, persona, actor_id, item_id, int(cnt), float(now)),
            )
        return dict(START_INVENTORY)
    return {str(r['item_id']): max(0, int(r['count'])) for r in rows}


def get_inventory(db: sqlite3.Connection, account: str, persona: str, now: float,
                  *, actor_id: str = DEFAULT_ACTOR) -> dict[str, int]:
    return ensure_inventory(db, account, persona, now, actor_id=actor_id)


def count_item(db: sqlite3.Connection, account: str, persona: str, item_id: str, now: float,
               *, actor_id: str = DEFAULT_ACTOR) -> int:
    inv = ensure_inventory(db, account, persona, now, actor_id=actor_id)
    return int(inv.get(item_id, 0))


def add_item(db: sqlite3.Connection, account: str, persona: str, item_id: str, amount: int,
             now: float, *, actor_id: str = DEFAULT_ACTOR) -> int:
    if amount <= 0 or item_id not in ALL_ITEMS:
        return count_item(db, account, persona, item_id, now, actor_id=actor_id)
    inv = ensure_inventory(db, account, persona, now, actor_id=actor_id)
    new_count = int(inv.get(item_id, 0)) + int(amount)
    db.execute(
        'INSERT OR REPLACE INTO world_inventory(bot_account,persona_id,actor_id,item_id,count,updated_at) '
        'VALUES(?,?,?,?,?,?)',
        (account, persona, actor_id, item_id, new_count, float(now)),
    )
    return new_count


def has_cost(db: sqlite3.Connection, account: str, persona: str, cost: dict[str, int],
             now: float, *, actor_id: str = DEFAULT_ACTOR) -> bool:
    inv = ensure_inventory(db, account, persona, now, actor_id=actor_id)
    for item_id, need in cost.items():
        if int(need) <= 0 or int(inv.get(item_id, 0)) < int(need):
            return False
    return True


def spend_items(db: sqlite3.Connection, account: str, persona: str, cost: dict[str, int],
                now: float, *, actor_id: str = DEFAULT_ACTOR) -> bool:
    if not has_cost(db, account, persona, cost, now, actor_id=actor_id):
        return False
    inv = ensure_inventory(db, account, persona, now, actor_id=actor_id)
    for item_id, need in cost.items():
        new_count = max(0, int(inv.get(item_id, 0)) - int(need))
        db.execute(
            'INSERT OR REPLACE INTO world_inventory(bot_account,persona_id,actor_id,item_id,count,updated_at) '
            'VALUES(?,?,?,?,?,?)',
            (account, persona, actor_id, item_id, new_count, float(now)),
        )
    return True


def refill_seed(db: sqlite3.Connection, account: str, persona: str, seed_item_id: str, now: float) -> bool:
    seed_to_crop = {c['seed_item_id']: c for c in CROPS.values() if c.get('seed_item_id')}
    crop = seed_to_crop.get(seed_item_id)
    if not seed_item_id or crop is None:
        return False
    if count_item(db, account, persona, seed_item_id, now) > 0:
        return False
    amount = 2 if crop.get('plot_type') == 'orchard_tree' else 3
    add_item(db, account, persona, seed_item_id, amount, now)
    return True


def refill_pantry(db: sqlite3.Connection, account: str, persona: str, now: float) -> bool:
    inv = ensure_inventory(db, account, persona, now)
    if not any(int(inv.get(iid, 0)) < PANTRY_LOW_THRESHOLD for iid in PANTRY_ITEMS):
        return False
    changed = False
    for iid in PANTRY_ITEMS:
        cur = int(inv.get(iid, 0))
        if cur < PANTRY_REFILL_TARGET:
            add_item(db, account, persona, iid, PANTRY_REFILL_TARGET - cur, now)
            changed = True
    return changed


# ---- Star Coins Wallet & Ledger (Stage 5) -------------------------------

def ensure_wallet(db: sqlite3.Connection, account: str, persona: str, now: float) -> dict:
    row = db.execute(
        'SELECT * FROM world_wallet WHERE bot_account=? AND persona_id=?',
        (account, persona),
    ).fetchone()
    if row is None:
        db.execute(
            'INSERT OR IGNORE INTO world_wallet('
            'bot_account,persona_id,star_coins,last_allowance_day,gacha_day_key,'
            'gacha_count_today,gacha_collection_json,updated_at) VALUES(?,?,?,?,?,?,?,?)',
            (account, persona, START_COINS, '', '', 0, '[]', float(now)),
        )
        row = db.execute(
            'SELECT * FROM world_wallet WHERE bot_account=? AND persona_id=?',
            (account, persona),
        ).fetchone()
    return dict(row)


def wallet_payload(db: sqlite3.Connection, account: str, persona: str, now: float) -> dict:
    w = ensure_wallet(db, account, persona, now)
    day = day_key_for(now)
    gacha_used = int(w['gacha_count_today']) if w['gacha_day_key'] == day else 0
    try:
        collection = json.loads(w['gacha_collection_json'] or '[]')
    except ValueError:
        collection = []
    return {
        'star_coins': int(w['star_coins']),
        'last_allowance_day': str(w['last_allowance_day'] or ''),
        'gacha_free_remaining': max(0, GACHA_FREE_DAILY - gacha_used),
        'gacha_cost': GACHA_COST_COINS,
        'gacha_collection': collection if isinstance(collection, list) else [],
    }


def adjust_coins(db: sqlite3.Connection, account: str, persona: str, delta: int,
                 reason: str, now: float, *, ref_id: str = '') -> dict:
    w = ensure_wallet(db, account, persona, now)
    new_balance = int(w['star_coins']) + int(delta)
    if new_balance < 0:
        raise WorldError('insufficient_coins', '星币不够啦，卖点作物或点心攒一攒吧~')
    db.execute(
        'UPDATE world_wallet SET star_coins=?, updated_at=? WHERE bot_account=? AND persona_id=?',
        (new_balance, float(now), account, persona),
    )
    db.execute(
        'INSERT INTO world_ledger(bot_account,persona_id,delta,balance_after,reason,ref_id,created_at) '
        'VALUES(?,?,?,?,?,?,?)',
        (account, persona, int(delta), new_balance, str(reason)[:80], str(ref_id)[:80], float(now)),
    )
    append_event(db, account, persona, 'wallet_changed', {
        'delta': int(delta), 'balance': new_balance, 'reason': reason,
    }, now)
    return {'delta': int(delta), 'star_coins': new_balance, 'reason': reason}


def grant_daily_allowance(db: sqlite3.Connection, account: str, persona: str,
                          bond_level: int, now: float) -> dict | None:
    day = day_key_for(now)
    w = ensure_wallet(db, account, persona, now)
    if str(w['last_allowance_day'] or '') == day:
        return None
    amount = ALLOWANCE_BASE + max(0, int(bond_level) - 1) * ALLOWANCE_PER_LEVEL
    db.execute(
        'UPDATE world_wallet SET last_allowance_day=?, updated_at=? WHERE bot_account=? AND persona_id=?',
        (day, float(now), account, persona),
    )
    res = adjust_coins(db, account, persona, amount, f'主人每日零花钱（羁绊 Lv.{bond_level}）', now, ref_id=f'allowance:{day}')
    record_timeline(db, account, persona, 'economy', f'收到主人每日零花钱 +{amount} 星币', res, now)
    return res


def list_ledger(db: sqlite3.Connection, account: str, persona: str, *, limit: int = 30) -> list[dict]:
    rows = db.execute(
        'SELECT id,delta,balance_after,reason,ref_id,created_at FROM world_ledger '
        'WHERE bot_account=? AND persona_id=? ORDER BY id DESC LIMIT ?',
        (account, persona, max(1, min(int(limit), 100))),
    ).fetchall()
    return [dict(r) for r in rows]


# ---- Town Shops & Gacha -------------------------------------------------

def _ensure_shop_stock(db: sqlite3.Connection, account: str, persona: str, shop_id: str, day: str) -> dict[str, int]:
    shop = SHOPS.get(shop_id)
    if shop is None:
        raise WorldError('invalid_shop', '小镇里没有这家店铺。')
    rows = db.execute(
        'SELECT item_id, stock, restock_day FROM world_shop_stock '
        'WHERE bot_account=? AND persona_id=? AND shop_id=?',
        (account, persona, shop_id),
    ).fetchall()
    by_item = {str(r['item_id']): (int(r['stock']), str(r['restock_day'])) for r in rows}
    result = {}
    for entry in shop['stock']:
        iid = entry['item_id']
        cur = by_item.get(iid)
        if cur is None or cur[1] != day:
            qty = int(entry['daily_stock'])
            db.execute(
                'INSERT OR REPLACE INTO world_shop_stock(bot_account,persona_id,shop_id,item_id,stock,restock_day) '
                'VALUES(?,?,?,?,?,?)',
                (account, persona, shop_id, iid, qty, day),
            )
            result[iid] = qty
        else:
            result[iid] = cur[0]
    return result


def shop_status(db: sqlite3.Connection, account: str, persona: str, now: float,
                *, weather_condition: str = 'sunny') -> list[dict]:
    local = datetime.fromtimestamp(float(now), TZ_SHANGHAI)
    day = local.date().isoformat()
    out = []
    for sid, shop in SHOPS.items():
        stocks = _ensure_shop_stock(db, account, persona, sid, day)
        open_h, close_h = shop['open_hours']
        is_open = (open_h <= local.hour < close_h) and (weather_condition not in (shop.get('closed_weather') or []))
        items = []
        for entry in shop['stock']:
            iid = entry['item_id']
            meta = ALL_ITEMS.get(iid, {})
            items.append({
                'item_id': iid,
                'name': meta.get('name', iid),
                'price': int(entry['price']),
                'stock': int(stocks.get(iid, 0)),
            })
        out.append({
            'shop_id': sid,
            'name': shop['name'],
            'zone': shop['zone'],
            'open_hours': list(shop['open_hours']),
            'is_open': is_open,
            'items': items,
        })
    return out


def buy_from_shop(db: sqlite3.Connection, account: str, persona: str, shop_id: str,
                  item_id: str, count: int, now: float, *, weather_condition: str = 'sunny') -> dict:
    count = int(count or 1)
    if count <= 0 or count > 20:
        raise WorldError('invalid_count', '购买数量需要在 1 到 20 之间。')
    shop = SHOPS.get(shop_id)
    if shop is None:
        raise WorldError('invalid_shop', '小镇里没有这家店铺。')
    local = datetime.fromtimestamp(float(now), TZ_SHANGHAI)
    open_h, close_h = shop['open_hours']
    if not (open_h <= local.hour < close_h):
        raise WorldError('shop_closed', f'{shop["name"]}现在打烊啦（营业时间 {open_h}:00–{close_h}:00）。')
    if weather_condition in (shop.get('closed_weather') or []):
        raise WorldError('shop_closed_weather', f'外面天气太恶劣，{shop["name"]}今天临时歇业啦。')
    day = local.date().isoformat()
    stocks = _ensure_shop_stock(db, account, persona, shop_id, day)
    spec = next((e for e in shop['stock'] if e['item_id'] == item_id), None)
    if spec is None:
        raise WorldError('item_not_sold', f'{shop["name"]}不卖这件物品。')
    available = int(stocks.get(item_id, 0))
    if available < count:
        raise WorldError('out_of_stock', f'店里库存只剩 {available} 份啦。')
    total_cost = int(spec['price']) * count
    item_name = ALL_ITEMS.get(item_id, {}).get('name', item_id)
    adjust_coins(db, account, persona, -total_cost, f'在{shop["name"]}购买 {item_name}×{count}', now, ref_id=f'buy:{shop_id}:{item_id}')
    db.execute(
        'UPDATE world_shop_stock SET stock=? WHERE bot_account=? AND persona_id=? AND shop_id=? AND item_id=?',
        (available - count, account, persona, shop_id, item_id),
    )
    new_qty = add_item(db, account, persona, item_id, count, now)
    ev_payload = {
        'action': 'buy', 'shop_id': shop_id, 'shop_name': shop['name'],
        'item_id': item_id, 'item_name': item_name, 'count': count,
        'total_coins': total_cost, 'new_inventory_count': new_qty,
    }
    append_event(db, account, persona, 'shop_trade', ev_payload, now)
    record_timeline(db, account, persona, 'economy', f'在{shop["name"]}买了 {item_name}×{count}（-{total_cost} 星币）', ev_payload, now)
    return ev_payload


def sell_item(db: sqlite3.Connection, account: str, persona: str, item_id: str,
              count: int, now: float) -> dict:
    count = int(count or 1)
    if count <= 0 or count > 99:
        raise WorldError('invalid_count', '出售数量需要在 1 到 99 之间。')
    meta = ALL_ITEMS.get(item_id)
    if meta is None or int(meta.get('sell_price', 0)) <= 0:
        raise WorldError('cannot_sell', '这件物品不能出售。')
    if not spend_items(db, account, persona, {item_id: count}, now):
        raise WorldError('insufficient_items', f'背包里的{meta["name"]}不够卖这么多份。')
    earned = int(meta['sell_price']) * count
    adjust_coins(db, account, persona, earned, f'出售 {meta["name"]}×{count}', now, ref_id=f'sell:{item_id}')
    ev_payload = {
        'action': 'sell', 'item_id': item_id, 'item_name': meta['name'],
        'count': count, 'total_coins': earned,
    }
    append_event(db, account, persona, 'shop_trade', ev_payload, now)
    record_timeline(db, account, persona, 'economy', f'出售 {meta["name"]}×{count}（+{earned} 星币）', ev_payload, now)
    return ev_payload


def spin_gacha(db: sqlite3.Connection, account: str, persona: str, now: float) -> dict:
    w = ensure_wallet(db, account, persona, now)
    day = day_key_for(now)
    used = int(w['gacha_count_today']) if w['gacha_day_key'] == day else 0
    free = used < GACHA_FREE_DAILY
    cost = 0 if free else GACHA_COST_COINS
    if cost > 0:
        adjust_coins(db, account, persona, -cost, '糖果扭蛋机抽奖', now, ref_id=f'gacha:{day}:{used}')
    rng = random.Random(f'{account}:{persona}:{day}:{used}:{int(now)}')
    prize = rng.choice(GACHA_PRIZES) if GACHA_PRIZES else '星星糖纸'
    try:
        collection = json.loads(w['gacha_collection_json'] or '[]')
        if not isinstance(collection, list):
            collection = []
    except ValueError:
        collection = []
    is_new = prize not in collection
    collection.append(prize)
    collection = collection[-30:]
    db.execute(
        'UPDATE world_wallet SET gacha_day_key=?, gacha_count_today=?, gacha_collection_json=?, updated_at=? '
        'WHERE bot_account=? AND persona_id=?',
        (day, used + 1, json.dumps(collection, ensure_ascii=False), float(now), account, persona),
    )
    payload = {'prize': prize, 'is_new': is_new, 'cost': cost, 'free': free}
    append_event(db, account, persona, 'gacha_spun', payload, now)
    record_timeline(db, account, persona, 'economy', f'扭蛋抽到了「{prize}」', payload, now)
    return payload
