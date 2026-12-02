"""Core World simulation orchestrator (Single Source of Truth backend)."""
import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

from .. import config as config_module
from ..life_schedule import TZ_SHANGHAI, day_slot, safe_text
from .activities import (
    apply_activity_completion_effects, current_plan_block, ensure_daily_plan,
    save_llm_daily_plan, select_next_activity, spawn_visitor, sync_npcs,
)
from .commands import (
    cancel_command, complete_command, create_command, evaluate_willingness,
    expire_stale_commands, list_active_commands, pop_next_queued_command,
)
from .events import (
    append_event, consume_gift_quota, enqueue_delivery, get_snapshot_image,
    gift_quota_status, latest_event_id, list_events, list_pending_deliveries,
    list_social, list_timeline, mark_delivery_consumed, record_social_gift,
    record_timeline, save_snapshot_image,
)
from .farm import (
    advance_orchard_trees, advance_plots, auto_water_dry_plot, farm_summary,
    harvest_orchard_tree, harvest_plot, plant_orchard, plant_plot, uproot_orchard,
    water_dry_plots_from_rain_barrel, water_orchard, water_plot,
)
from .inventory import (
    adjust_coins, buy_from_shop, count_item, get_inventory, grant_daily_allowance,
    list_ledger, refill_pantry, refill_seed, sell_item, shop_status,
    spend_items, spin_gacha, wallet_payload,
)
from .kitchen import (
    advance_kitchen, collect_dish, kitchen_payload, start_baking,
)
from .mailbox import claim_mailbox, mailbox_payload
from .manifest import (
    ACTIVITIES, ACTIVITY_MAX_SECONDS, ACTIVITY_MIN_SECONDS, AFTERNOON_TEA_COMFORT_GAIN, ALL_ITEMS,
    CAT_DEFAULT_NAME, CONTRACT_VERSION, CRAVING_BOND_MULTIPLIER, CRAVING_LINE,
    CURIOSITY_DECAY_PER_HOUR, DAILY_GIFT_QUOTA, DEFAULT_ACTOR, DEFAULT_DECORS,
    DEFAULT_NAME, DEFAULT_OUTFIT_ACCESSORY, DEFAULT_OUTFIT_COLOR, DEFAULT_PERSONA, DEFAULT_ZONE, EMOTION_STEP,
    ENERGY_DECAY_PER_HOUR, FEED_FULL, FEED_SECONDS, FULL_DRINK_LINE,
    FULL_SNACK_LINE, GIFT_QUOTA_LINE, HYDRATION_DECAY_PER_HOUR, IDLE_LINE,
    INTERACT_BOND, INTERACT_COOLDOWN, INTERACT_COOLDOWN_LINE, INTERACT_LINES,
    INTERACT_POSE, INTERACT_SECONDS, LOG_KEEP, MOOD_VALENCE, NEED_LINE,
    OUTFIT_ACCESSORIES, OUTFIT_COLORS, OUTDOOR_ZONES, POSE_BUBBLE, POSE_EXPRESSION, POSE_LABELS,
    POSE_TO_GODOT_ACTION, POSES, PORTAL_SECONDS, SATIETY_DECAY_PER_HOUR,
    SEASON_LABELS, SEASON_MODES, SEASON_THEME_HINTS, SELF_CARE_PREFIX,
    SELF_CARE_RESTORE, SELF_CARE_THRESHOLD, SLEEP_FEED_LINE,
    SOFA_REST_COMFORT_GAIN, SOFA_REST_COOLDOWN, SOFA_REST_COOLDOWN_LINE,
    SOFA_REST_ENERGY_GAIN, SOFA_REST_LINE,
    SOCIAL_DECAY_PER_HOUR, STAGE_ID_RE, STAT_CEILING, STAT_FLOOR,
    WORLD_ITEMS, ZONE_ORDER, ZONES, WorldError, bond_info, describe_outfit_brief, effective_hours,
    lighting_phase, moon_phase, normalize_outfit, normalize_zone_id, pick_line, resolve_season,
    resolve_world_item, slot_start,
)
from .narration import describe_world_context_v2, format_status_topic
from .schema import migrate_godot_save_if_needed

_REGISTRY_LOCK = threading.RLock()
_STORE_LOCKS: dict[str, threading.RLock] = {}
_WORLD_CACHE: dict[str, 'World'] = {}
_EMOTION_BOOST_LOCK = threading.Lock()
_EMOTION_BOOST_AT: dict[tuple, float] = {}


def _store_key(store) -> str:
    try:
        return str(Path(store.path).resolve())
    except Exception:
        return str(id(store))


def _lock_for_store(store) -> threading.RLock:
    key = _store_key(store)
    with _REGISTRY_LOCK:
        lock = _STORE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _STORE_LOCKS[key] = lock
        return lock


def get_world(store, *, clock=time.time, access=None) -> 'World':
    """Return a cached singleton World instance per SQLite store."""
    key = _store_key(store)
    with _REGISTRY_LOCK:
        cached = _WORLD_CACHE.get(key)
        if cached is not None and cached.store is store:
            if clock is not time.time:
                cached.clock = clock
            if access is not None and cached._access is None:
                cached._access = access
            return cached
        world = World(store, clock=clock, access=access)
        _WORLD_CACHE[key] = world
        return world


def _load_json_dict(value) -> dict:
    try:
        parsed = json.loads(value or '{}')
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _load_json_list(value, limit: int = 20) -> list:
    try:
        parsed = json.loads(value or '[]')
    except (TypeError, ValueError):
        return []
    return parsed[-limit:] if isinstance(parsed, list) else []


class World:
    def __init__(self, store, *, clock=time.time, access=None):
        self.store = store
        self.clock = clock
        self._access = access
        # Process-wide RLock per store path prevents lost updates across threads & instances
        self._lock = _lock_for_store(store)
        self._life = None
        self._emotion_layer = None
        self._weather_layer = None

    @property
    def life(self):
        if self._life is None:
            from ..life import Life
            self._life = Life(self.store, clock=self.clock)
        return self._life

    def _now(self, now) -> float:
        return float(self.clock() if now is None else now)

    @staticmethod
    def _scope(account, persona_id) -> tuple[str, str]:
        return str(account or '')[:64], str(persona_id or DEFAULT_PERSONA)[:160]

    def godot_scope(self, account, persona_id) -> str:
        key = ':'.join(self._scope(account, persona_id)).encode('utf-8')
        return hashlib.sha256(key).hexdigest()[:16]

    # ---- Godot UI preference / legacy save envelope ---------------------
    def get_godot_save(self, account, persona_id) -> dict:
        scope = self._scope(account, persona_id)
        with self.store.connect() as db:
            row = db.execute('SELECT * FROM world_godot_saves WHERE bot_account=? AND persona_id=?',
                             scope).fetchone()
        return dict(exists=bool(row), schema_version=row['schema_version'] if row else '1.0',
                    revision=row['revision'] if row else 0, updated_at=row['updated_at'] if row else 0,
                    server_time=self.clock(), scope=self.godot_scope(*scope),
                    data=json.loads(row['save_json']) if row else None)

    def put_godot_save(self, account, persona_id, schema_version, base_revision, data,
                       *, supersede_revision=None) -> dict:
        if schema_version != '1.0' or not isinstance(data, dict):
            raise WorldError('invalid_save', '需要 1.0 版本的对象存档。')
        if type(base_revision) is not int or base_revision < 0:
            raise WorldError('invalid_revision', '需要非负整数存档版本。')
        try:
            raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
            size = len(raw.encode('utf-8'))
        except (ValueError, TypeError, RecursionError) as exc:
            raise WorldError('invalid_save', '存档必须是有效的 UTF-8 JSON。') from exc
        if size > 262144:
            raise WorldError('save_too_large', '存档超过 256 KB。', status=413)
        scope = self._scope(account, persona_id)
        now = float(self.clock())
        with self._lock, self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT revision FROM world_godot_saves WHERE bot_account=? AND persona_id=?',
                             scope).fetchone()
            current_rev = row[0] if row else 0
            if base_revision == current_rev:
                revision = base_revision + 1
            elif (type(supersede_revision) is int and supersede_revision == base_revision
                  and current_rev == supersede_revision + 1):
                revision = current_rev + 1
            else:
                raise WorldError('save_revision_conflict', '存档已有新版本。', status=409)
            db.execute('INSERT OR REPLACE INTO world_godot_saves VALUES(?,?,?,?,?,?)',
                       (*scope, schema_version, revision, raw, now))
            migrate_godot_save_if_needed(db, scope[0], scope[1], now)
            xt = data.get('xingtang') if isinstance(data.get('xingtang'), dict) else {}
            save_color = str(data.get('outfit_color') or xt.get('outfit_color') or '').strip()
            save_acc = str(data.get('outfit_accessory') or xt.get('outfit_accessory') or '').strip()
            if save_color in OUTFIT_COLORS or save_acc in OUTFIT_ACCESSORIES:
                pet_row = db.execute(
                    'SELECT outfit_color, outfit_accessory FROM world_pet_state WHERE bot_account=? AND persona_id=?',
                    scope,
                ).fetchone()
                if pet_row is not None:
                    new_c = save_color if save_color in OUTFIT_COLORS else str(pet_row['outfit_color'] or DEFAULT_OUTFIT_COLOR)
                    new_a = save_acc if save_acc in OUTFIT_ACCESSORIES else str(pet_row['outfit_accessory'] or DEFAULT_OUTFIT_ACCESSORY)
                    db.execute(
                        'UPDATE world_pet_state SET outfit_color=?, outfit_accessory=? WHERE bot_account=? AND persona_id=?',
                        (new_c, new_a, scope[0], scope[1]),
                    )
        try:
            with self.store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                current = db.execute('SELECT revision FROM world_godot_saves WHERE bot_account=? AND persona_id=?',
                                     scope).fetchone()
                if current and current[0] == revision:
                    folder = self.store.path.parent / 'world_saves'
                    folder.mkdir(exist_ok=True)
                    target = folder / (self.godot_scope(*scope) + '.json')
                    with tempfile.NamedTemporaryFile(dir=folder, suffix='.tmp', delete=False) as temp:
                        temporary = temp.name
                    try:
                        with open(temporary, 'w', encoding='utf-8') as stream:
                            json.dump(dict(schema_version=schema_version, revision=revision, updated_at=now,
                                           data=data), stream, ensure_ascii=False, indent=2)
                        os.replace(temporary, target)
                    finally:
                        if os.path.exists(temporary):
                            os.unlink(temporary)
        except (OSError, sqlite3.Error):
            logging.getLogger(__name__).warning('Godot 存档镜像写入失败', exc_info=True)
        return dict(ok=True, revision=revision, updated_at=now, server_time=self.clock())

    # ---- low-level state helpers ----------------------------------------
    @staticmethod
    def _rest_conversation(group) -> str:
        return str(group or '')

    @staticmethod
    def _emotion_conversation(account, group) -> str:
        return f'{account}:group:{group}' if account and group else ''

    @staticmethod
    def _zone(zone_id) -> dict:
        return ZONES[normalize_zone_id(zone_id, DEFAULT_ZONE)]

    def _zone_payload(self, zone_id) -> dict:
        zone = self._zone(zone_id)
        return dict(
            zone_id=zone['zone_id'], name=zone['name'], title=zone['title'],
            is_outdoor=zone['is_outdoor'], is_town=zone['is_town'],
            width_tiles=zone['width_tiles'], height_tiles=zone['height_tiles'],
            tile_size=zone['tile_size'],
            anchors={key: dict(tile=list(val['tile']), facing=val['facing'], label=val['label'],
                               **({'default_pose': val['default_pose']} if val.get('default_pose') else {}))
                     for key, val in zone['anchors'].items()},
            portals=[dict(p) for p in zone['portals']],
        )

    def _ensure_row(self, db: sqlite3.Connection, account: str, persona: str, now: float) -> dict:
        row = db.execute('SELECT * FROM world_pet_state WHERE bot_account=? AND persona_id=?',
                         (account, persona)).fetchone()
        if row is None:
            zone = self._zone(DEFAULT_ZONE)
            spawn = zone['spawn_tile']
            db.execute(
                'INSERT OR IGNORE INTO world_pet_state('
                'bot_account,persona_id,zone_id,tile_x,tile_y,anchor_id,pose,'
                'satiety,hydration,comfort,energy,social,curiosity,bond_exp,bond_level,'
                'intent_seq,current_activity_json,recent_activities_json,updated_at,created_at) '
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,'{}','[]',?,?)",
                (account, persona, zone['zone_id'], spawn[0], spawn[1],
                 'center_rug', 'idle_down', 80.0, 80.0, 90.0, 80.0, 75.0, 75.0, 0, 1, now, now),
            )
            migrate_godot_save_if_needed(db, account, persona, now)
            row = db.execute('SELECT * FROM world_pet_state WHERE bot_account=? AND persona_id=?',
                             (account, persona)).fetchone()
        d = dict(row)
        d['zone_id'] = normalize_zone_id(d.get('zone_id'), DEFAULT_ZONE)
        if d.get('override_zone'):
            d['override_zone'] = normalize_zone_id(d.get('override_zone'), DEFAULT_ZONE)
        d['outfit_color'], d['outfit_accessory'] = normalize_outfit(
            d.get('outfit_color'), d.get('outfit_accessory')
        )
        return d

    def _save(self, db: sqlite3.Connection, row: dict, now: float) -> None:
        bond = bond_info(row.get('bond_exp'))
        row['bond_level'] = bond['bond_level']
        row['updated_at'] = now
        row['zone_id'] = normalize_zone_id(row.get('zone_id'), DEFAULT_ZONE)
        row['outfit_color'], row['outfit_accessory'] = normalize_outfit(
            row.get('outfit_color'), row.get('outfit_accessory')
        )
        db.execute(
            'UPDATE world_pet_state SET zone_id=?,tile_x=?,tile_y=?,anchor_id=?,pose=?,'
            'satiety=?,hydration=?,comfort=?,energy=?,social=?,curiosity=?,'
            'bond_exp=?,bond_level=?,override_anchor=?,override_pose=?,override_line=?,'
            'override_until=?,override_zone=?,intent_seq=?,current_activity_json=?,'
            'recent_activities_json=?,last_fed_at=?,last_interacted_at=?,'
            'outfit_color=?,outfit_accessory=?,updated_at=? '
            'WHERE bot_account=? AND persona_id=?',
            (row['zone_id'], int(row['tile_x']), int(row['tile_y']), row['anchor_id'], row['pose'],
             float(row['satiety']), float(row['hydration']), float(row['comfort']),
             float(row.get('energy', 80.0)), float(row.get('social', 75.0)),
             float(row.get('curiosity', 75.0)),
             int(row['bond_exp']), int(row['bond_level']),
             row.get('override_anchor') or '', row.get('override_pose') or '',
             row.get('override_line') or '', float(row.get('override_until') or 0),
             row.get('override_zone') or '', int(row.get('intent_seq') or 0),
             row.get('current_activity_json') or '{}',
             row.get('recent_activities_json') or '[]',
             float(row.get('last_fed_at') or 0), float(row.get('last_interacted_at') or 0),
             row['outfit_color'], row['outfit_accessory'], now,
             row['bot_account'], row['persona_id']),
        )
        # Keep primary actor mirrored in world_actors
        db.execute(
            'INSERT OR REPLACE INTO world_actors('
            'bot_account,persona_id,actor_id,actor_kind,display_name,zone_id,anchor_id,pose,affinity,meta_json,expires_at,updated_at) '
            "VALUES(?,?,?,'pet',?,?,?,?,?, '{}', 0.0, ?)",
            (row['bot_account'], row['persona_id'], DEFAULT_ACTOR, DEFAULT_NAME,
             row['zone_id'], row['anchor_id'], row['pose'], int(row['bond_exp']), now),
        )

    def _log(self, db: sqlite3.Connection, account: str, persona: str, zone_id: str,
             action: str, summary: str, now: float) -> None:
        db.execute(
            'INSERT INTO world_activity_log(bot_account,persona_id,zone_id,action_type,summary,at) '
            'VALUES(?,?,?,?,?,?)',
            (account, persona, normalize_zone_id(zone_id), action, safe_text(summary, 160), now),
        )
        db.execute(
            'DELETE FROM world_activity_log WHERE bot_account=? AND persona_id=? AND id NOT IN '
            '(SELECT id FROM world_activity_log WHERE bot_account=? AND persona_id=? '
            'ORDER BY at DESC,id DESC LIMIT ?)',
            (account, persona, account, persona, LOG_KEEP),
        )

    def _decay(self, db: sqlite3.Connection, row: dict, now: float) -> dict:
        account, persona = row['bot_account'], row['persona_id']
        hours = effective_hours(row.get('updated_at') or now, now)
        if hours > 0:
            row['satiety'] = min(STAT_CEILING, max(STAT_FLOOR, float(row['satiety']) - SATIETY_DECAY_PER_HOUR * hours))
            row['hydration'] = min(STAT_CEILING, max(STAT_FLOOR, float(row['hydration']) - HYDRATION_DECAY_PER_HOUR * hours))
            row['energy'] = min(STAT_CEILING, max(STAT_FLOOR, float(row.get('energy', 80.0)) - ENERGY_DECAY_PER_HOUR * hours))
            row['social'] = min(STAT_CEILING, max(STAT_FLOOR, float(row.get('social', 75.0)) - SOCIAL_DECAY_PER_HOUR * hours))
            row['curiosity'] = min(STAT_CEILING, max(STAT_FLOOR, float(row.get('curiosity', 75.0)) - CURIOSITY_DECAY_PER_HOUR * hours))
        local = datetime.fromtimestamp(now, TZ_SHANGHAI)
        low_satiety = float(row['satiety']) < SELF_CARE_THRESHOLD
        low_hydration = float(row['hydration']) < SELF_CARE_THRESHOLD
        if local.hour >= 7 and (low_satiety or low_hydration):
            _, _, _, start_ts = slot_start(now)
            crossed = float(row.get('updated_at') or 0) < start_ts
            done = db.execute(
                "SELECT 1 FROM world_activity_log WHERE bot_account=? AND persona_id=? "
                "AND action_type='activity' AND summary LIKE ? AND at>=? LIMIT 1",
                (account, persona, SELF_CARE_PREFIX + '%', start_ts),
            ).fetchone()
            if crossed and not done:
                if low_satiety:
                    row['satiety'] = min(STAT_CEILING, float(row['satiety']) + SELF_CARE_RESTORE)
                if low_hydration:
                    row['hydration'] = min(STAT_CEILING, float(row['hydration']) + SELF_CARE_RESTORE)
                summary = ('星糖自己泡了杯茶，又吃了点小饼干' if (low_satiety and low_hydration)
                           else ('星糖自己吃了点小饼干' if low_satiety else '星糖自己泡了杯茶'))
                self._log(db, account, persona, row['zone_id'], 'activity', summary, now)
        if float(row.get('override_until') or 0) <= now:
            row['override_anchor'] = ''
            row['override_pose'] = ''
            row['override_line'] = ''
            row['override_until'] = 0.0
            row['override_zone'] = ''
        row['updated_at'] = now
        return row

    def _is_sleeping(self, row: dict, account: str, persona: str, group: str, now: float,
                     *, db: sqlite3.Connection | None = None) -> bool:
        local = datetime.fromtimestamp(now, TZ_SHANGHAI)
        if 0 <= local.hour < 7:
            return True
        if float(row.get('override_until') or 0) > now and row.get('override_pose') == 'sleeping':
            return True
        act = _load_json_dict(row.get('current_activity_json'))
        if act and act.get('pose') == 'sleeping' and float(act.get('ends_at') or 0) > now:
            return True
        if db is not None:
            try:
                r = db.execute(
                    'SELECT rest_until FROM life_rest WHERE bot_account=? AND persona_id=? AND conversation_id=?',
                    (account, persona, self._rest_conversation(group)),
                ).fetchone()
                if r and float(r['rest_until'] or 0) > now:
                    return True
            except sqlite3.OperationalError:
                pass
            return False
        try:
            if float(self.life.rest_until(account, persona, self._rest_conversation(group)) or 0) > now:
                return True
        except (sqlite3.Error, OSError):
            pass
        return False

    # ---- read-only external context helpers -----------------------------
    def _slice(self, account, persona, now, *, default_name='', persona_text='',
               shared=False, use_slices=True) -> dict:
        empty = dict(day_key='', active_slot=None, slot_label='', title='', activity='',
                     detail='', dynamic_note='', note_updated_at=0.0)
        if not use_slices or not account:
            return empty
        try:
            value = self.life.ensure_today_slices(
                account, persona, default_name=default_name, now=now,
                persona_text=persona_text, shared=shared)
        except (sqlite3.Error, OSError, ValueError):
            return empty
        current = dict(value.get('current') or {})
        day, slot, _, _ = slot_start(now)
        try:
            with self.store.connect() as db:
                row = db.execute(
                    'SELECT dynamic_note,updated_at FROM life_daily_slices WHERE '
                    'bot_account=? AND persona_id=? AND day_key=? AND slot_index=?',
                    (account, persona, day, slot)).fetchone()
        except (sqlite3.Error, OSError):
            row = None
        if row is not None:
            current['dynamic_note'] = row['dynamic_note']
            current['note_updated_at'] = float(row['updated_at'] or 0)
        else:
            current.setdefault('dynamic_note', '')
            current['note_updated_at'] = 0.0
        return dict(day_key=value.get('day_key') or day, active_slot=value.get('active_slot', slot),
                    slot_label=current.get('slot_label', ''), title=current.get('title', ''),
                    activity=current.get('activity', ''), detail=current.get('detail', ''),
                    dynamic_note=current.get('dynamic_note', ''),
                    note_updated_at=current.get('note_updated_at', 0.0))

    def _heartflow(self, group, now) -> dict:
        if not group:
            return {}
        path = config_module.DATA / 'controller' / 'state.sqlite3'
        if not path.is_file():
            return {}
        try:
            db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2)
            try:
                row = db.execute("SELECT value FROM meta WHERE key='heartflow_state_v1'").fetchone()
            finally:
                db.close()
            data = json.loads(row[0]) if row and row[0] else {}
            value = data.get(str(group)) if isinstance(data, dict) else None
            if not isinstance(value, dict):
                return {}
            energy = float(value.get('energy') or .16)
            updated = float(value.get('updated_at') or 0)
            if updated and now > updated:
                energy = .16 + (energy - .16) * math.exp(-(now - updated) / 90.0)
            focus_until = float(value.get('focus_until') or 0)
            thought_at = float(value.get('thought_at') or 0)
            last_bot_at = float(value.get('last_bot_at') or 0)
            mode = 'focus' if now <= focus_until else ('casual' if energy >= .30 else 'lurk')
            recent = now <= focus_until or now - max(thought_at, last_bot_at) <= 180.0
            return dict(mode=mode, energy=round(max(.05, min(1.0, energy)), 4),
                        last_thought=str(value.get('last_thought') or '')[:80],
                        focus_until=focus_until, thought_at=thought_at, recent=recent)
        except (OSError, ValueError, sqlite3.Error):
            return {}

    def _emotion_provider(self):
        if self._access is None:
            try:
                from ..gateway_runtime import get as gateway_get
                runtime = gateway_get()
                self._access = runtime.access if runtime is not None else None
            except Exception:
                self._access = None
        if self._access is None:
            try:
                from ..mcp_access import MCPAccess
                self._access = MCPAccess(self.store)
            except Exception:
                return None
        if self._emotion_layer is None:
            try:
                from ..emotion import EmotionDice
                self._emotion_layer = EmotionDice(self._access, clock=self.clock)
            except Exception:
                return None
        return self._emotion_layer

    def _emotion(self, account, persona, group) -> dict:
        baseline = dict(primary='平静', intensity=.2, energy=.6, source='baseline')
        if not account:
            return baseline
        layer = self._emotion_provider()
        if layer is None:
            return baseline
        try:
            value = layer.status(account, persona, self._emotion_conversation(account, group))
            return dict(primary=value.get('primary', '平静'),
                        intensity=float(value.get('intensity', .2)),
                        energy=float(value.get('energy', .6)),
                        source=value.get('source', 'baseline'))
        except Exception:
            return baseline

    def note_positive(self, account, persona_id, group='', *, cause='world', now=None,
                      delta=EMOTION_STEP) -> bool:
        """Process-wide throttled positive emotion nudge (once per 5 minutes)."""
        account, persona = self._scope(account, persona_id)
        if not account:
            return False
        layer = self._emotion_provider()
        if layer is None:
            return False
        now = self._now(now)
        key = (_store_key(self.store), account, persona, self._emotion_conversation(account, group), str(cause)[:80])
        with _EMOTION_BOOST_LOCK:
            last = _EMOTION_BOOST_AT.get(key, 0.0)
            if last and now - last < 300.0:
                return False
            _EMOTION_BOOST_AT[key] = now
            if len(_EMOTION_BOOST_AT) > 512:
                for item in sorted(_EMOTION_BOOST_AT, key=_EMOTION_BOOST_AT.get)[:128]:
                    _EMOTION_BOOST_AT.pop(item, None)
        try:
            layer.apply_event(bot_id=account, persona_id=persona,
                              conversation_id=self._emotion_conversation(account, group),
                              primary='开心', delta=float(delta),
                              source_event=str(cause)[:80], cause=str(cause)[:200])
            return True
        except Exception:
            return False

    def _weather(self, now) -> dict:
        try:
            if self._weather_layer is None:
                from ..world_weather import WorldWeather
                self._weather_layer = WorldWeather(self.store, clock=self.clock, allow_background=False)
            snap = self._weather_layer.snapshot(trigger_refresh=False)
            return dict(snap)
        except Exception:
            return dict(condition='sunny', condition_label='', wind_kmh=None, temperature_c=None)

    def _resolve_anchor(self, anchor_id, zone_id='', current_zone=DEFAULT_ZONE) -> tuple[str, str]:
        anchor_id = str(anchor_id or '')
        if zone_id:
            zkey = normalize_zone_id(zone_id, '')
            if not zkey or zkey not in ZONES:
                raise WorldError('invalid_zone', '这个区域不在小世界的地图里。')
            if anchor_id not in ZONES[zkey]['anchors']:
                raise WorldError('invalid_anchor', '这个家具不在指定区域里。')
            return zkey, anchor_id
        current = normalize_zone_id(current_zone, DEFAULT_ZONE)
        if anchor_id in ZONES[current]['anchors']:
            return current, anchor_id
        for key in ZONE_ORDER:
            if anchor_id in ZONES[key]['anchors']:
                return key, anchor_id
        raise WorldError('invalid_anchor', '这个家具不在小世界的地图里。')

    # ---- position derivation (first-class activity aware) ---------------
    def _derive(self, row, now, account, persona, group, current_slice, heartflow,
                weather=None) -> dict:
        local = datetime.fromtimestamp(now, TZ_SHANGHAI)
        weather = weather or self._weather(now)
        condition = str(weather.get('condition') or 'sunny')
        stored_zone = normalize_zone_id(row.get('zone_id'), DEFAULT_ZONE)
        remaining = max(0.0, float(row.get('override_until') or 0) - now)
        override_anchor = str(row.get('override_anchor') or '')
        override_pose = str(row.get('override_pose') or '')
        derived = None

        if remaining > 0 and override_anchor:
            cand = normalize_zone_id(row.get('override_zone'), stored_zone)
            if override_anchor in ZONES[cand]['anchors']:
                zid = cand
            elif override_anchor in ZONES[stored_zone]['anchors']:
                zid = stored_zone
            else:
                zid = next((k for k in ZONE_ORDER if override_anchor in ZONES[k]['anchors']), '')
            if zid:
                pose = override_pose if override_pose in POSES else 'idle_down'
                bubble = str(row.get('override_line') or POSE_BUBBLE.get(pose, ''))
                derived = (zid, override_anchor, pose, bubble, 'override')

        if derived is None:
            until = 0.0
            try:
                until = float(self.life.rest_until(account, persona, self._rest_conversation(group)) or 0)
            except (sqlite3.Error, OSError):
                until = 0.0
            if until > now or 0 <= local.hour < 7:
                derived = ('house_2f', 'bed', 'sleeping', POSE_BUBBLE['sleeping'], 'rest')
            else:
                act = _load_json_dict(row.get('current_activity_json'))
                note = str(current_slice.get('dynamic_note') or '')
                note_at = float(current_slice.get('note_updated_at') or 0)
                hf = heartflow or {}
                if '梗图' in note and note_at and now - note_at <= 180:
                    derived = ('house_1f', 'art_easel', 'drawing_meme', note, 'workshop')
                elif hf.get('recent') and hf.get('mode') == 'focus':
                    derived = ('house_1f', 'computer_desk', 'typing_chat',
                               hf.get('last_thought') or '正在专注看着群里的聊天。', 'heartflow_focus')
                elif hf.get('recent') and hf.get('mode') in ('casual', 'lurk'):
                    derived = ('house_1f', 'computer_desk', 'lurking_phone',
                               hf.get('last_thought') or '先安静听着，没硬插话。', 'heartflow_lurk')
                elif act and float(act.get('ends_at') or 0) > now and act.get('zone'):
                    az = normalize_zone_id(act['zone'], DEFAULT_ZONE)
                    aa = str(act.get('anchor') or 'center_rug')
                    ap = str(act.get('pose') or 'idle_down')
                    al = str(act.get('line') or POSE_BUBBLE.get(ap, IDLE_LINE))
                    derived = (az, aa, ap, al, str(act.get('source') or 'utility'))
                elif float(row['satiety']) < 35 or float(row['hydration']) < 35:
                    derived = ('house_1f', 'tea_bar', 'idle_down', NEED_LINE, 'need')
                else:
                    derived = self._slice_pose(current_slice, weather, stored_zone)

        zone_id, anchor_id, pose, bubble, source = derived
        if condition in ('rainy', 'stormy', 'snowy') and zone_id in OUTDOOR_ZONES:
            if zone_id == 'front_yard':
                zone_id, anchor_id, pose = 'front_yard', 'gazebo', 'gazebo_tea'
                bubble, source = '躲进小凉亭里听雨，树叶沙沙作响。', 'weather_shelter'
            else:
                zone_id, anchor_id, pose = 'house_1f', 'window_nook', 'listening_music'
                bubble, source = '外面下雨啦，回小屋一层落地窗边听雨。', 'weather_shelter'

        zone_id = normalize_zone_id(zone_id, DEFAULT_ZONE)
        anchors = ZONES[zone_id]['anchors']
        if anchor_id not in anchors:
            anchor_id = 'center_rug'
        anchor = anchors[anchor_id]
        tile = anchor['tile']
        if (source == 'override' and zone_id == stored_zone
                and row['anchor_id'] == anchor_id and row['pose'] == pose):
            tile = (row['tile_x'], row['tile_y'])
        expression = '困惑' if source == 'need' else POSE_EXPRESSION.get(pose, '常态微笑')
        return dict(zone_id=zone_id, anchor_id=anchor_id, tile=list(tile),
                    facing=anchor['facing'], pose=pose, expression=expression,
                    thought_bubble=safe_text(bubble, 80), bubble_source=source,
                    override_remaining_sec=int(round(remaining)),
                    intent_seq=int(row.get('intent_seq') or 0))

    @staticmethod
    def _slice_pose(current_slice, weather=None, current_zone=DEFAULT_ZONE):
        text = ' '.join(str(current_slice.get(k) or '') for k in ('title', 'activity', 'detail', 'dynamic_note'))
        condition = str((weather or {}).get('condition') or 'sunny')
        if any(w in text for w in ('星星', '夜空', '看星', '晚星')):
            zone, anchor, pose = 'house_2f', 'skylight', 'stargazing'
        elif any(w in text for w in ('小猫', '猫咪', '蜜柑', '小团子')):
            zone, anchor, pose = 'house_1f', 'cat_cushion', 'petting_cat'
        elif any(w in text for w in ('庭院', '院子', '凉亭', '茶桌')):
            zone = 'front_yard'
            anchor = 'gazebo' if condition in ('rainy', 'stormy', 'snowy') else 'yard_tea_table'
            pose = 'gazebo_tea'
        elif any(w in text for w in ('浇花', '花圃', '草莓', '菜地')):
            zone, anchor, pose = 'front_yard', 'strawberry_patch', 'watering_plants'
        elif any(w in text for w in ('书', '故事', '读物', '书墙')):
            zone, anchor, pose = 'house_1f', 'bookshelf', 'browsing_books'
        elif any(w in text for w in ('歌', '音乐', '耳机')):
            zone, anchor, pose = 'house_1f', 'window_nook', 'listening_music'
        elif any(w in text for w in ('笔记', '灵感', '书签')):
            zone, anchor, pose = 'house_1f', 'computer_desk', 'writing_note'
        elif any(w in text for w in ('烤', '烘焙', '点心', '饼干', '曲奇', '草莓派', '烤箱')):
            zone, anchor, pose = 'house_1f', 'kitchen_oven', 'baking'
        elif any(w in text for w in ('图片', '收藏')):
            zone, anchor, pose = 'house_1f', 'art_easel', 'drawing_meme'
        elif any(w in text for w in ('泡', '可可', '红茶', '咖啡', '柠檬水', '温水', '茶')):
            zone, anchor, pose = 'house_1f', 'tea_bar', 'drinking_tea'
        else:
            zone = normalize_zone_id(current_zone, DEFAULT_ZONE)
            anchor, pose = 'center_rug', 'idle_down'
        bubble = (current_slice.get('dynamic_note') or current_slice.get('activity')
                  or POSE_BUBBLE.get(pose) or IDLE_LINE)
        return zone, anchor, pose, bubble, 'daily_slice' if current_slice.get('activity') else 'idle'

    # ---- Stage 2 continuous advance(now) --------------------------------
    def _consume_bedside_deliveries(self, db: sqlite3.Connection, row: dict,
                                    account: str, persona: str, now: float) -> list[dict]:
        deliveries = list_pending_deliveries(db, account, persona)
        consumed = []
        for d in deliveries:
            item = WORLD_ITEMS.get(d['item_id']) or WORLD_ITEMS['gift_snack']
            label = d['food_label'] or item['name']
            row['satiety'] = min(STAT_CEILING, max(0.0, float(row['satiety']) + item['satiety']))
            row['hydration'] = min(STAT_CEILING, max(0.0, float(row['hydration']) + item['hydration']))
            row['comfort'] = min(STAT_CEILING, float(row['comfort']) + (item['mood_boost'] + item['energy_boost']) * 10)
            row['bond_exp'] = int(row['bond_exp']) + int(item['bond_exp'])
            row['last_fed_at'] = now
            row['intent_seq'] = int(row.get('intent_seq') or 0) + 1
            line = f'醒来发现床头柜上有{d["actor_label"]}留的{label}，慢慢吃掉啦，好幸福~'
            mark_delivery_consumed(db, d['id'], now)
            self._log(db, account, persona, row['zone_id'], 'feed',
                      f'醒来享用了{d["actor_label"]}留在床头的{label}', now)
            append_event(db, account, persona, 'feed_started', {
                'item_id': d['item_id'], 'food_label': label, 'actor_label': d['actor_label'],
                'bedside': True, 'line': line, 'action': 'eat' if item['category'] == 'snack' else 'tea',
            }, now)
            append_event(db, account, persona, 'feed_done', {
                'item_id': d['item_id'], 'food_label': label, 'actor_label': d['actor_label'],
                'satiety': round(float(row['satiety']), 1), 'hydration': round(float(row['hydration']), 1),
            }, now)
            record_timeline(db, account, persona, 'feed', f'醒来吃掉了{d["actor_label"]}送的{label}', d, now)
            consumed.append(d)
        return consumed

    def advance(self, account='', persona_id=DEFAULT_PERSONA, *, now=None, group='',
                allow_town=True) -> dict:
        """Advance simulation state for one actor up to `now` (called by SimTicker and offline catch-up)."""
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        weather = self._weather(now)
        condition = str(weather.get('condition') or 'sunny')
        diary_entries: list[str] = []

        with self._lock, self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._ensure_row(db, account, persona, now)
            row = self._decay(db, row, now)

            # Settle farm, orchard, kitchen, allowance, NPCs, commands
            matured = advance_plots(db, account, persona, now)
            if matured:
                names = '、'.join(m['crop_name'] for m in matured[:3])
                self._log(db, account, persona, 'front_yard', 'activity', f'花园里的{names}成熟啦', now)
            orchard_matured = advance_orchard_trees(db, account, persona, now)
            if orchard_matured:
                names = '、'.join(m['crop_name'] for m in orchard_matured[:3])
                self._log(db, account, persona, 'back_yard', 'activity', f'后院果树上的{names}成熟啦', now)
            auto_watered = auto_water_dry_plot(db, account, persona, now)
            if auto_watered:
                self._log(db, account, persona, 'front_yard', 'activity',
                          f'顺手给{auto_watered["crop_name"]}浇了水', now)
            advance_kitchen(db, account, persona, now)
            grant_daily_allowance(db, account, persona, int(row.get('bond_level') or 1), now)
            expire_stale_commands(db, account, persona, now)
            sync_npcs(db, account, persona, now)

            sleeping = self._is_sleeping(row, account, persona, group, now, db=db)
            if not sleeping:
                self._consume_bedside_deliveries(db, row, account, persona, now)

            # Activity lifecycle + Utility AI
            cur_act = _load_json_dict(row.get('current_activity_json'))
            recent = _load_json_list(row.get('recent_activities_json'), limit=10)
            has_override = float(row.get('override_until') or 0) > now

            if not has_override and (not cur_act or float(cur_act.get('ends_at') or 0) <= now):
                if cur_act and cur_act.get('activity_id'):
                    diary = apply_activity_completion_effects(
                        db, account, persona, row, cur_act, now, weather_condition=condition)
                    diary_entries.append(diary)
                    self._log(db, account, persona, cur_act.get('zone', row['zone_id']), 'activity', diary, now)
                    record_timeline(db, account, persona, 'activity', diary, cur_act, now)
                    recent.append(str(cur_act['activity_id']))
                    recent = recent[-10:]

                # Check queued command first before Utility AI
                queued = pop_next_queued_command(db, account, persona, now)
                if queued is not None:
                    new_act = self._activity_from_command(queued, row, now)
                    complete_command(db, queued['cmd_id'], now)
                else:
                    new_act = select_next_activity(
                        db, account, persona, row, now,
                        weather_condition=condition, recent_ids=recent,
                        allow_town=allow_town,
                    )

                row['zone_id'] = new_act['zone']
                row['anchor_id'] = new_act['anchor']
                tile = ZONES[new_act['zone']]['anchors'][new_act['anchor']]['tile']
                row['tile_x'], row['tile_y'] = int(tile[0]), int(tile[1])
                row['pose'] = new_act['pose']
                row['intent_seq'] = int(new_act['intent_seq'])
                row['current_activity_json'] = json.dumps(new_act, ensure_ascii=False, separators=(',', ':'))
                row['recent_activities_json'] = json.dumps(recent, ensure_ascii=False, separators=(',', ':'))
                append_event(db, account, persona, 'activity_changed', new_act, now)
                record_timeline(db, account, persona, 'activity', f'开始：{new_act["label"]}', new_act, now)
                cur_act = new_act

            self._save(db, row, now)

        # Write completed activity diary to life.record outside SQLite lock
        for entry in diary_entries:
            if account:
                try:
                    self.life.record(
                        account, persona, conversation_id=str(group or ''),
                        source='world_diary', kind='activity', summary=entry,
                        event_key=f'world_diary:{now:.3f}:{hashlib.sha1(entry.encode()).hexdigest()[:8]}',
                        at=now,
                    )
                except Exception:
                    pass
        return {'account': account, 'persona': persona, 'current_activity': cur_act, 'diary': diary_entries}

    def advance_all(self, *, now=None) -> list[tuple[str, str]]:
        """Advance every known actor scope in world_pet_state."""
        now = self._now(now)
        with self.store.connect() as db:
            rows = db.execute('SELECT bot_account, persona_id FROM world_pet_state').fetchall()
        scopes = [(str(r['bot_account']), str(r['persona_id'])) for r in rows]
        for account, persona in scopes:
            self.advance(account, persona, now=now)
        return scopes

    def _activity_from_command(self, cmd: dict, row: dict, now: float) -> dict:
        verb = cmd['verb']
        target = cmd.get('target') or {}
        zid = normalize_zone_id(target.get('zone_id') or target.get('scene') or row.get('zone_id'), DEFAULT_ZONE)
        anchor = str(target.get('anchor_id') or 'center_rug')
        if anchor not in ZONES[zid]['anchors']:
            anchor = 'center_rug'
        pose = str(target.get('pose') or 'idle_down')
        if pose not in POSES:
            pose = 'idle_down'
        label = str(target.get('label') or f'执行{verb}')
        next_seq = int(row.get('intent_seq') or 0) + 1
        return {
            'activity_id': f'cmd_{verb}',
            'label': label,
            'zone': zid,
            'anchor': anchor,
            'pose': pose,
            'godot_action': POSE_TO_GODOT_ACTION.get(pose, ''),
            'started_at': float(now),
            'ends_at': float(now) + 300.0,
            'duration_sec': 300,
            'intent_seq': next_seq,
            'source': cmd.get('source', 'command'),
            'line': cmd.get('line') or POSE_BUBBLE.get(pose, label),
        }

    # ---- snapshot assembly ----------------------------------------------
    @staticmethod
    def _stats(row, emotion) -> dict:
        primary = str(emotion.get('primary') or '平静')
        intensity = float(emotion.get('intensity') or .2)
        energy_ratio = max(0.0, min(1.0, float(row.get('energy', 80.0)) / 100.0))
        valence = MOOD_VALENCE.get(primary, .5)
        mood_score = int(round(50 + (valence - .5) * 60 + intensity * 20))
        bond = bond_info(row.get('bond_exp'))
        return dict(
            mood_primary=primary, mood_intensity=round(intensity, 3),
            mood_score=max(0, min(100, mood_score)),
            energy=round(energy_ratio, 3),
            energy_score=int(round(max(0.0, min(100.0, float(row.get('energy', 80.0)))))),
            satiety=round(float(row['satiety']), 1),
            hydration=round(float(row['hydration']), 1),
            comfort=round(float(row['comfort']), 1),
            social=round(float(row.get('social', 75.0)), 1),
            curiosity=round(float(row.get('curiosity', 75.0)), 1),
            bond_level=bond['bond_level'], bond_exp=bond['bond_exp'],
            bond_next_exp=bond['bond_next_exp'])

    @staticmethod
    def _items_catalog() -> list[dict]:
        keys = ('item_id', 'name', 'category', 'satiety', 'hydration',
                'mood_boost', 'energy_boost', 'bond_exp', 'pose', 'anchor_id')
        return [
            {k: item[k] for k in keys}
            for item in WORLD_ITEMS.values()
            if not item['item_id'].startswith('item_dish_') and not item['item_id'].startswith('gift_')
        ]

    def _decors(self, db, account, persona, zone_id) -> list[dict]:
        rows = db.execute('SELECT * FROM world_room_decors WHERE bot_account=? AND persona_id=? AND zone_id=?',
                          (account, persona, zone_id)).fetchall()
        stored = {row['slot_id']: dict(row) for row in rows}
        result = []
        for item in DEFAULT_DECORS:
            val = stored.pop(item['slot_id'], None)
            result.append(dict(slot_id=item['slot_id'],
                               title=(val or {}).get('title') or item['title'],
                               ref_type=(val or {}).get('ref_type', ''),
                               ref_id=(val or {}).get('ref_id', ''),
                               preview_text=(val or {}).get('preview_text') or item['preview_text']))
        for slot_id, val in stored.items():
            result.append(dict(slot_id=slot_id, title=val.get('title', ''),
                               ref_type=val.get('ref_type', ''), ref_id=val.get('ref_id', ''),
                               preview_text=val.get('preview_text', '')))
        return result

    def _decor_previews(self, account, group) -> dict:
        if not account or not re.fullmatch(r'[0-9]+', str(group)):
            return {}
        from ..daily_poster import POSTERS_DIR
        previews = {}
        pattern = re.compile(rf'group_{group}-(\d+)-[0-9a-f]+\.png')
        posters = [p.name for p in POSTERS_DIR.glob(f'group_{group}-*.png') if pattern.fullmatch(p.name)]
        if posters:
            newest = max(posters, key=lambda n: int(pattern.fullmatch(n)[1]))
            previews['wall_poster_slot'] = '/api/admin/daily/poster-image/' + newest
        return previews

    def _recent_logs(self, db, account, persona, limit=20) -> list[dict]:
        rows = db.execute('SELECT id,action_type,summary,at FROM world_activity_log '
                          'WHERE bot_account=? AND persona_id=? ORDER BY at DESC,id DESC LIMIT ?',
                          (account, persona, max(1, min(int(limit), 50)))).fetchall()
        return [dict(r) for r in rows]

    def _season_config(self, db) -> str:
        row = db.execute('SELECT mode FROM world_season_config WHERE id=1').fetchone()
        return str(row['mode']) if row else 'auto'

    def _snapshot(self, row, now, *, group='', default_name='', persona_text='',
                  shared=False, use_slices=True) -> dict:
        account, persona = row['bot_account'], row['persona_id']
        current = self._slice(account, persona, now, default_name=default_name,
                              persona_text=persona_text, shared=shared, use_slices=use_slices)
        heartflow = self._heartflow(group, now)
        weather = self._weather(now)
        position = self._derive(row, now, account, persona, group, current, heartflow, weather=weather)
        emotion = self._emotion(account, persona, group)
        local = datetime.fromtimestamp(now, TZ_SHANGHAI)
        condition = str(weather.get('condition') or 'sunny')

        with self.store.connect() as db:
            decors = self._decors(db, account, persona, position['zone_id'])
            recent_logs = self._recent_logs(db, account, persona)
            season_mode = self._season_config(db)
            inv = get_inventory(db, account, persona, now)
            farm = farm_summary(db, account, persona, now)
            kitchen = kitchen_payload(db, account, persona, now)
            wallet = wallet_payload(db, account, persona, now)
            shops = shop_status(db, account, persona, now, weather_condition=condition)
            npcs = sync_npcs(db, account, persona, now)
            commands = list_active_commands(db, account, persona)
            social = list_social(db, account, persona, limit=10)
            quota = gift_quota_status(db, account, persona, now)
            mailbox = mailbox_payload(db, account, persona, now, ensure_row=False)
            plan = ensure_daily_plan(db, account, persona, now)
            plan_block = current_plan_block(plan, local.hour)
            last_eid = latest_event_id(db, account, persona)
            pending_deliv = list_pending_deliveries(db, account, persona)

        season, auto_season = resolve_season(season_mode, now)
        season_payload = dict(season=season, season_label=SEASON_LABELS[season],
                              mode=season_mode, auto_season=auto_season,
                              auto_season_label=SEASON_LABELS[auto_season],
                              theme_hint=SEASON_THEME_HINTS[season])
        try:
            from ..life import persona_name
            name = persona_name(persona_text, fallback=default_name or DEFAULT_NAME) if persona_text else (default_name or DEFAULT_NAME)
        except Exception:
            name = default_name or DEFAULT_NAME
        zones = {key: dict(zone_id=z['zone_id'], name=z['name'], title=z['title'],
                           is_outdoor=z['is_outdoor'], is_town=z['is_town'],
                           width_tiles=z['width_tiles'], height_tiles=z['height_tiles'])
                 for key, z in ZONES.items()}
        preview_urls = self._decor_previews(account, group)
        cur_act = _load_json_dict(row.get('current_activity_json'))
        outfit_color, outfit_accessory = normalize_outfit(
            row.get('outfit_color'), row.get('outfit_accessory')
        )
        color_spec = OUTFIT_COLORS.get(outfit_color) or {}
        acc_spec = OUTFIT_ACCESSORIES.get(outfit_accessory) or {}
        outfit_summary = describe_outfit_brief(outfit_color, outfit_accessory)
        outfit_payload = dict(
            outfit_color=outfit_color,
            outfit_accessory=outfit_accessory,
            color_name=str(color_spec.get('name') or outfit_color),
            accessory_name=str(acc_spec.get('name') or outfit_accessory),
            summary=outfit_summary,
        )

        return dict(
            contract_version=CONTRACT_VERSION,
            server_time=now,
            beijing_time=local.strftime('%H:%M'),
            lighting_phase=lighting_phase(local.hour),
            cat_name=CAT_DEFAULT_NAME,
            season=season_payload,
            moon=moon_phase(now),
            outfit=outfit_payload,
            character=dict(name=name or DEFAULT_NAME, persona_id=persona,
                           zone_id=position['zone_id'], anchor_id=position['anchor_id'],
                           tile=position['tile'], facing=position['facing'],
                           pose=position['pose'], expression=position['expression'],
                           thought_bubble=position['thought_bubble'],
                           bubble_source=position['bubble_source'],
                           override_remaining_sec=position['override_remaining_sec'],
                           intent_seq=position['intent_seq'],
                           outfit_color=outfit_color,
                           outfit_accessory=outfit_accessory,
                           outfit_summary=outfit_summary),
            current_activity=cur_act,
            stats=self._stats(row, emotion),
            current_slice=dict(day_key=current['day_key'], slot_index=current['active_slot'],
                               slot_label=current['slot_label'], title=current['title'],
                               activity=current['activity'], detail=current['detail'],
                               dynamic_note=current['dynamic_note']),
            daily_plan=dict(day_key=plan['day_key'], source=plan['source'],
                            current_block_label=plan_block.get('label', ''),
                            blocks=plan['blocks']),
            zone=self._zone_payload(position['zone_id']),
            zones=zones,
            inventory=inv,
            farm=farm,
            kitchen=kitchen,
            wallet=wallet,
            shops=shops,
            npcs=npcs,
            commands=commands,
            social=social,
            gift_quota=quota,
            mailbox=mailbox,
            pending_deliveries=pending_deliv,
            last_event_id=last_eid,
            items_catalog=self._items_catalog(),
            decors=[{**d, 'preview_url': preview_urls.get(d['slot_id'], '')} for d in decors],
            recent_logs=recent_logs)

    # ---- public read ----------------------------------------------------
    def state(self, account='', persona_id=DEFAULT_PERSONA, *, group='', default_name='',
              persona_text='', shared=False, use_slices=True, now=None) -> dict:
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        with self._lock, self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._ensure_row(db, account, persona, now)
            row = self._decay(db, row, now)
            advance_plots(db, account, persona, now)
            advance_orchard_trees(db, account, persona, now)
            advance_kitchen(db, account, persona, now)
            if not self._is_sleeping(row, account, persona, group, now, db=db):
                self._consume_bedside_deliveries(db, row, account, persona, now)
            self._save(db, row, now)
        return self._snapshot(row, now, group=group, default_name=default_name,
                              persona_text=persona_text, shared=shared, use_slices=use_slices)

    def snapshot(self, account='', persona_id=DEFAULT_PERSONA, *, group='', default_name='',
                 persona_text='', shared=False, use_slices=True, now=None) -> dict:
        """Read-only projection with decay derived without writing world_pet_state."""
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        with self.store.connect() as db:
            stored = db.execute('SELECT * FROM world_pet_state WHERE bot_account=? AND persona_id=?',
                                (account, persona)).fetchone()
        if stored is None:
            zone = self._zone(DEFAULT_ZONE)
            spawn = zone['spawn_tile']
            row = dict(bot_account=account, persona_id=persona, zone_id=zone['zone_id'],
                       tile_x=spawn[0], tile_y=spawn[1], anchor_id='center_rug', pose='idle_down',
                       satiety=80.0, hydration=80.0, comfort=90.0, energy=80.0, social=75.0, curiosity=75.0,
                       bond_exp=0, bond_level=1, override_anchor='', override_pose='', override_line='',
                       override_until=0.0, override_zone='', intent_seq=0,
                       current_activity_json='{}', recent_activities_json='[]',
                       outfit_color=DEFAULT_OUTFIT_COLOR, outfit_accessory=DEFAULT_OUTFIT_ACCESSORY,
                       last_fed_at=0.0, last_interacted_at=0.0, updated_at=now, created_at=now)
        else:
            row = dict(stored)
            row['zone_id'] = normalize_zone_id(row.get('zone_id'), DEFAULT_ZONE)
            hours = effective_hours(row.get('updated_at') or now, now)
            if hours > 0:
                row['satiety'] = min(STAT_CEILING, max(STAT_FLOOR, float(row['satiety']) - SATIETY_DECAY_PER_HOUR * hours))
                row['hydration'] = min(STAT_CEILING, max(STAT_FLOOR, float(row['hydration']) - HYDRATION_DECAY_PER_HOUR * hours))
                row['energy'] = min(STAT_CEILING, max(STAT_FLOOR, float(row.get('energy', 80.0)) - ENERGY_DECAY_PER_HOUR * hours))
            if float(row.get('override_until') or 0) <= now:
                row['override_anchor'] = ''
                row['override_pose'] = ''
                row['override_line'] = ''
                row['override_until'] = 0.0
                row['override_zone'] = ''
        return self._snapshot(row, now, group=group, default_name=default_name,
                              persona_text=persona_text, shared=shared, use_slices=use_slices)

    # ---- public writes --------------------------------------------------
    def set_season(self, account='', persona_id=DEFAULT_PERSONA, mode='auto', *,
                   group='', default_name='', persona_text='', shared=False,
                   use_slices=True, now=None) -> dict:
        if mode not in SEASON_MODES:
            raise WorldError('invalid_season', '季节模式只能是 auto/spring/summer/autumn/winter。')
        now = self._now(now)
        with self._lock, self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE world_season_config SET mode=?, updated_at=? WHERE id=1', (mode, now))
        return self.state(account, persona_id, group=group, default_name=default_name,
                          persona_text=persona_text, shared=shared, use_slices=use_slices, now=now)

    def apply_action(self, account, persona_id, anchor_id, pose, *, line='',
                     duration_sec=900, log_summary='', zone_id='', source='autonomy', now=None) -> dict:
        if pose not in POSES:
            raise WorldError('invalid_pose', '这个动作不在小世界的动作表里。')
        try:
            duration = int(duration_sec)
        except (TypeError, ValueError):
            raise WorldError('invalid_duration', '活动时长必须是整数秒。') from None
        duration = max(15, min(duration, 7200))
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        with self._lock, self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._ensure_row(db, account, persona, now)
            row = self._decay(db, row, now)
            target_zone, anchor_id = self._resolve_anchor(anchor_id, zone_id, row['zone_id'])
            anchor = ZONES[target_zone]['anchors'][anchor_id]
            text = safe_text(line, 60) if line else POSE_BUBBLE.get(pose, '')
            row['zone_id'] = target_zone
            row['anchor_id'] = anchor_id
            row['tile_x'], row['tile_y'] = int(anchor['tile'][0]), int(anchor['tile'][1])
            row['pose'] = pose
            row['override_anchor'] = anchor_id
            row['override_pose'] = pose
            row['override_line'] = text
            row['override_until'] = now + duration
            row['override_zone'] = target_zone
            row['intent_seq'] = int(row.get('intent_seq') or 0) + 1
            act_rec = {
                'activity_id': f'action_{pose}',
                'label': f'在{ZONES[target_zone]["name"]}{POSE_LABELS.get(pose, pose)}',
                'zone': target_zone, 'anchor': anchor_id, 'pose': pose,
                'godot_action': POSE_TO_GODOT_ACTION.get(pose, ''),
                'started_at': now, 'ends_at': now + duration, 'duration_sec': duration,
                'intent_seq': row['intent_seq'], 'source': source, 'line': text,
            }
            row['current_activity_json'] = json.dumps(act_rec, ensure_ascii=False, separators=(',', ':'))
            self._save(db, row, now)
            summary = log_summary or ('自己决定去' + anchor['label'] +
                                      ('：' + POSE_LABELS[pose] if pose in POSE_LABELS else ''))
            self._log(db, account, persona, target_zone, 'activity', summary, now)
            append_event(db, account, persona, 'activity_changed', act_rec, now)
            record_timeline(db, account, persona, source, summary, act_rec, now)
        return dict(anchor_id=anchor_id, pose=pose, zone_id=target_zone,
                    line=text, until=now + duration, intent_seq=row['intent_seq'])

    def feed(self, account, persona_id, item_id, *, group='', default_name='',
             persona_text='', shared=False, use_slices=True, actor_label='',
             food_label='', sender_id='', source='web', feed_source='',
             now=None, arrival=None) -> dict:
        """Feed Xingtang.
        - Group chat (`source='group'` or `feed_source='gift'`) uses the daily 10-gift quota
          (virtual gifts without touching pantry), defers to bedside while sleeping, and tracks social affinity.
        - `feed_source='pantry'` consumes 1 dish from Xingtang's inventory.
        - Unknown food labels map cleanly to `gift_snack`/`gift_drink` preserving `food_label`.
        """
        raw_id = str(item_id or '').strip()
        item = WORLD_ITEMS.get(raw_id)
        if item is None:
            raise WorldError('invalid_item', '没有这种茶点或饮品。')
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        actor = safe_text(actor_label, 20) or ('群友' if source == 'group' else '主人')
        extra_food = safe_text(food_label, 24)
        if raw_id in ('gift_snack', 'gift_drink') and extra_food:
            display_name = extra_food
        elif extra_food and extra_food != item['name']:
            display_name = f'{extra_food}（{item["name"]}）'
        else:
            display_name = item['name']

        effective_feed_source = feed_source or ('gift' if source == 'group' else 'web')
        craving = False
        gained = 0
        deferred = False
        reason = ''
        quota_info = None

        with self._lock, self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._ensure_row(db, account, persona, now)
            row = self._decay(db, row, now)

            # 1. Group gift daily quota check (10 times / day)
            if effective_feed_source == 'gift':
                quota_info = gift_quota_status(db, account, persona, now)
                if quota_info['remaining'] <= 0:
                    accepted, line, reason = False, GIFT_QUOTA_LINE, 'daily_gift_quota'
                    self._save(db, row, now)
                    early_return = dict(accepted=False, deferred=False, reason=reason, line=line,
                                        craving=False, bond_gained=0, gift_quota=quota_info,
                                        item=dict(item_id=item['item_id'], name=display_name,
                                                  category=item['category'], pose=item['pose'],
                                                  anchor_id=item['anchor_id']))
                else:
                    early_return = None
            else:
                early_return = None

            # 2. Sleeping rule: defer group gift to bedside instead of teleporting!
            if early_return is None:
                sleeping = self._is_sleeping(row, account, persona, group, now, db=db)
                if sleeping and effective_feed_source == 'gift':
                    ok_q, quota_info = consume_gift_quota(db, account, persona, now)
                    if not ok_q:
                        accepted, line, reason = False, GIFT_QUOTA_LINE, 'daily_gift_quota'
                        self._save(db, row, now)
                    else:
                        deferred = True
                        accepted = True
                        reason = 'sleeping_bedside'
                        line = SLEEP_FEED_LINE.format(actor=actor, name=display_name)
                        deliv = enqueue_delivery(
                            db, account, persona, item_id=item['item_id'], food_label=display_name,
                            sender_id=sender_id or actor, actor_label=actor, source=source, bedside=True, now=now,
                        )
                        record_social_gift(
                            db, account, persona, member_id=sender_id or actor, display_name=actor,
                            item_id=item['item_id'], food_label=display_name, now=now, affinity_delta=3,
                        )
                        append_event(db, account, persona, 'delivery_arrived', {
                            'delivery_id': deliv['id'], 'item_id': item['item_id'],
                            'food_label': display_name, 'actor_label': actor, 'bedside': True, 'line': line,
                        }, now)
                        self._log(db, account, persona, row['zone_id'], 'feed',
                                  f'{actor}把{display_name}悄悄放到了床头柜上（安睡中）', now)
                        record_timeline(db, account, persona, 'feed', f'床头待领：{actor}送的{display_name}', deliv, now)
                        self._save(db, row, now)
                    early_return = dict(accepted=accepted, deferred=deferred, bedside=deferred, reason=reason,
                                        line=line, craving=False, bond_gained=0, gift_quota=quota_info,
                                        item=dict(item_id=item['item_id'], name=display_name,
                                                  category=item['category'], pose=item['pose'],
                                                  anchor_id=item['anchor_id']))

            # 3. Pantry consumption if explicitly requested
            if early_return is None and effective_feed_source == 'pantry':
                if not spend_items(db, account, persona, {item['item_id']: 1}, now):
                    raise WorldError('insufficient_items', f'储藏柜里没有{display_name}啦。')

            # 4. Craving & fullness check
            if early_return is None:
                try:
                    wanted = db.execute(
                        'SELECT craving_item,craving_until FROM world_autonomy_state '
                        'WHERE bot_account=? AND persona_id=?', (account, persona)).fetchone()
                    craving = bool(wanted and wanted['craving_item'] == item['item_id']
                                   and float(wanted['craving_until'] or 0) > now)
                except sqlite3.OperationalError:
                    craving = False

                if item['category'] == 'snack' and float(row['satiety']) >= FEED_FULL:
                    accepted, line, reason = False, FULL_SNACK_LINE, 'full_satiety'
                elif item['category'] == 'drink' and float(row['hydration']) >= FEED_FULL:
                    accepted, line, reason = False, FULL_DRINK_LINE, 'full_hydration'
                else:
                    if effective_feed_source == 'gift':
                        _, quota_info = consume_gift_quota(db, account, persona, now)
                    accepted, line = True, item['line']
                    gain = int(item['bond_exp']) * (CRAVING_BOND_MULTIPLIER if craving else 1)
                    row['satiety'] = min(STAT_CEILING, max(0.0, float(row['satiety']) + item['satiety']))
                    row['hydration'] = min(STAT_CEILING, max(0.0, float(row['hydration']) + item['hydration']))
                    row['comfort'] = min(STAT_CEILING, float(row['comfort']) +
                                         (item['mood_boost'] + item['energy_boost']) * 10)
                    row['energy'] = min(STAT_CEILING, float(row.get('energy', 80.0)) + item['energy_boost'] * 20)
                    row['bond_exp'] = int(row['bond_exp']) + gain
                    if craving:
                        line = CRAVING_LINE.format(name=display_name)
                    elif source == 'group':
                        line = f'收到{actor}投喂的{display_name}，超开心~'
                    gained = gain
                    row['override_anchor'] = item['anchor_id']
                    row['override_pose'] = item['pose']
                    row['override_line'] = line
                    row['override_until'] = now + FEED_SECONDS
                    row['override_zone'] = DEFAULT_ZONE
                    row['last_fed_at'] = now
                    row['intent_seq'] = int(row.get('intent_seq') or 0) + 1

                    if source == 'group':
                        record_social_gift(
                            db, account, persona, member_id=sender_id or actor, display_name=actor,
                            item_id=item['item_id'], food_label=display_name, now=now,
                            affinity_delta=8 if craving else 5,
                        )
                        append_event(db, account, persona, 'delivery_arrived', {
                            'item_id': item['item_id'], 'food_label': display_name,
                            'actor_label': actor, 'bedside': False, 'line': line,
                        }, now)
                    append_event(db, account, persona, 'feed_started', {
                        'item_id': item['item_id'], 'food_label': display_name,
                        'actor_label': actor, 'pose': item['pose'],
                        'action': POSE_TO_GODOT_ACTION.get(item['pose'], 'eat'),
                        'scene': DEFAULT_ZONE, 'anchor_id': item['anchor_id'],
                        'line': line, 'intent_seq': row['intent_seq'],
                    }, now)
                    append_event(db, account, persona, 'feed_done', {
                        'item_id': item['item_id'], 'food_label': display_name,
                        'actor_label': actor, 'satiety': round(float(row['satiety']), 1),
                        'hydration': round(float(row['hydration']), 1),
                        'bond_gained': gained,
                    }, now)

                self._save(db, row, now)
                if accepted:
                    if craving:
                        db.execute("UPDATE world_autonomy_state SET craving_item='',"
                                   'craving_until=0,updated_at=? WHERE bot_account=? AND persona_id=?',
                                   (now, account, persona))
                        self._log(db, account, persona, row['zone_id'], 'feed',
                                  f'心想事成：{actor}投喂了心心念念的{display_name}', now)
                    else:
                        prefix = '在群聊里享用了' if source == 'group' else '享用了'
                        self._log(db, account, persona, row['zone_id'], 'feed',
                                  f'{prefix}{actor}投喂的{display_name}', now)
                    record_timeline(db, account, persona, 'feed', f'{actor}投喂了{display_name}', {
                        'item_id': item['item_id'], 'food_label': display_name, 'bond_gained': gained,
                    }, now)

        if early_return is not None:
            early_return['state'] = self._snapshot(row, now, group=group, default_name=default_name,
                                                   persona_text=persona_text, shared=shared, use_slices=use_slices)
            return early_return

        if accepted:
            slice_action = 'world_group_feed' if source == 'group' else 'world_feed'
            self._note(account, persona, slice_action, f'world_feed:{now:.3f}:{item["item_id"]}',
                       now=now, persona_text=persona_text, shared=shared)
            self.note_positive(account, persona, group, cause='world_feed', now=now)
        return dict(accepted=accepted, deferred=False, reason=reason, line=line,
                    craving=craving, bond_gained=gained, gift_quota=quota_info,
                    item=dict(item_id=item['item_id'], name=display_name,
                              category=item['category'], pose=item['pose'],
                              anchor_id=item['anchor_id']),
                    state=self.state(account, persona, group=group, default_name=default_name,
                                     persona_text=persona_text, shared=shared,
                                     use_slices=use_slices, now=now))

    def interact(self, account, persona_id, part, *, local_only=True, group='',
                 request_id='', paid_call=None, default_name='', persona_text='',
                 shared=False, use_slices=True, actor_label='', source='web', now=None) -> dict:
        if part not in INTERACT_LINES:
            raise WorldError('invalid_part', '只能摸摸头、碰碰手或戳戳脸。')
        if not local_only and not STAGE_ID_RE.fullmatch(str(request_id or '')):
            raise WorldError('invalid_request', '外部推理互动需要 8–64 位 request_id。')
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        actor = safe_text(actor_label, 20) or ('群友' if source == 'group' else '主人')
        part_cn = {'head': '摸摸头', 'hand': '牵牵手', 'trunk': '戳戳脸'}.get(part, part)
        with self._lock, self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._ensure_row(db, account, persona, now)
            row = self._decay(db, row, now)
            self._save(db, row, now)
            cooldown = now - float(row.get('last_interacted_at') or 0) < INTERACT_COOLDOWN
        if cooldown:
            pose, expression = INTERACT_POSE[part]
            return dict(interaction=dict(part=part, pose=pose, expression=expression,
                                         line=INTERACT_COOLDOWN_LINE, bond_gained=0,
                                         billed=False, cooldown=True),
                        state=self.state(account, persona, group=group, default_name=default_name,
                                         persona_text=persona_text, shared=shared,
                                         use_slices=use_slices, now=now))
        line, billed, paid_state = pick_line(INTERACT_LINES[part], f'{persona}:{part}:{int(now // 5)}'), False, 'local'
        if source == 'group' and actor != '主人':
            line = {'head': f'唔，被{actor}摸了摸头，头发都要乱掉啦~',
                    'hand': f'拉住{actor}的手啦，欢迎来我的小房间玩呀~',
                    'trunk': f'被{actor}轻轻戳了一下，我正在房间里忙自己的事呢~'}[part]
        if not local_only and callable(paid_call):
            paid = paid_call(part, str(request_id), group, persona) or {}
            if paid.get('line'):
                line = str(paid['line'])[:80]
                billed = bool(paid.get('billed'))
                paid_state = str(paid.get('state') or 'completed')
        pose, expression = INTERACT_POSE[part]
        raced = False
        with self._lock, self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._ensure_row(db, account, persona, now)
            row = self._decay(db, row, now)
            if now - float(row.get('last_interacted_at') or 0) < INTERACT_COOLDOWN:
                raced = True
                self._save(db, row, now)
            else:
                row['bond_exp'] = int(row['bond_exp']) + INTERACT_BOND
                row['social'] = min(STAT_CEILING, float(row.get('social', 75.0)) + 6.0)
                row['last_interacted_at'] = now
                row['override_anchor'] = row['anchor_id']
                row['override_pose'] = pose
                row['override_line'] = line
                row['override_until'] = now + INTERACT_SECONDS
                row['override_zone'] = row['zone_id']
                row['intent_seq'] = int(row.get('intent_seq') or 0) + 1
                self._save(db, row, now)
                log_text = (f'在群聊里和{actor}互动：{part_cn}'
                            if source == 'group' else f'和主人在房间里互动：{part}')
                self._log(db, account, persona, row['zone_id'], 'interact', log_text, now)
                append_event(db, account, persona, 'interact', {
                    'part': part, 'actor_label': actor, 'pose': pose, 'line': line,
                    'bond_gained': INTERACT_BOND, 'intent_seq': row['intent_seq'],
                }, now)
        if raced:
            return dict(interaction=dict(part=part, pose=pose, expression=expression,
                                         line=INTERACT_COOLDOWN_LINE, bond_gained=0,
                                         billed=False, cooldown=True),
                        state=self.state(account, persona, group=group, default_name=default_name,
                                         persona_text=persona_text, shared=shared,
                                         use_slices=use_slices, now=now))
        slice_action = 'world_group_interact' if source == 'group' else 'world_interact'
        self._note(account, persona, slice_action, f'world_interact:{now:.3f}:{part}',
                   now=now, persona_text=persona_text, shared=shared)
        if source == 'group':
            self.note_positive(account, persona, group, cause='world_interact', now=now)
        return dict(interaction=dict(part=part, pose=pose, expression=expression, line=line,
                                     bond_gained=INTERACT_BOND, billed=billed,
                                     cooldown=False, source=paid_state),
                    state=self.state(account, persona, group=group, default_name=default_name,
                                     persona_text=persona_text, shared=shared,
                                     use_slices=use_slices, now=now))

    def activity(self, account, persona_id, anchor_id, pose, duration_sec, *, group='',
                 default_name='', persona_text='', shared=False, use_slices=True,
                 zone_id='', now=None, arrival=None, detail='') -> dict:
        if pose not in POSES:
            raise WorldError('invalid_pose', '这个动作不在小世界的动作表里。')
        try:
            duration = int(duration_sec)
        except (TypeError, ValueError):
            raise WorldError('invalid_duration', '活动时长必须是整数秒。') from None
        if not ACTIVITY_MIN_SECONDS <= duration <= ACTIVITY_MAX_SECONDS:
            raise WorldError('invalid_duration', '活动时长需要在 15 到 3600 秒之间。')
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        clean_detail = safe_text(detail, 60) if isinstance(detail, str) and detail.strip() else ''
        with self._lock, self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._ensure_row(db, account, persona, now)
            row = self._decay(db, row, now)
            target_zone, anchor_id = self._resolve_anchor(anchor_id, zone_id, row['zone_id'])
            anchor = ZONES[target_zone]['anchors'][anchor_id]
            row['zone_id'] = target_zone
            row['anchor_id'] = anchor_id
            row['tile_x'], row['tile_y'] = int(anchor['tile'][0]), int(anchor['tile'][1])
            row['override_anchor'] = anchor_id
            row['override_pose'] = pose
            row['override_line'] = POSE_BUBBLE.get(pose, '')
            row['override_until'] = now + duration
            row['override_zone'] = target_zone
            sofa_res = None
            if target_zone == 'house_1f' and anchor_id == 'cozy_sofa' and pose == 'sitting_rest':
                sofa_res = self._apply_sofa_rest_locked(db, row, account, persona, now, duration=duration, source='activity')
                row['override_line'] = sofa_res['line']
            else:
                row['comfort'] = min(STAT_CEILING, float(row['comfort']) + 2.0)
                if pose == 'harvesting_crops':
                    summary = f'在{anchor["label"]}收获：{clean_detail}' if clean_detail else f'在{anchor["label"]}收获作物'
                elif pose == 'watering_plants':
                    summary = f'在{anchor["label"]}浇水（{clean_detail}）' if clean_detail else f'在{anchor["label"]}浇水'
                else:
                    summary = f'在{anchor["label"]}活动：{POSE_LABELS.get(pose, pose)}'
                self._log(db, account, persona, target_zone, 'activity', summary, now)
            self._save(db, row, now)
        self._note(account, persona, 'world_activity', f'world_activity:{now:.3f}:{anchor_id}',
                   now=now, persona_text=persona_text, shared=shared)
        if sofa_res and sofa_res.get('restored'):
            self.note_positive(account, persona, group, cause='sofa_rest', now=now)
        resp = dict(ok=True, state=self.state(account, persona, group=group, default_name=default_name,
                                              persona_text=persona_text, shared=shared,
                                              use_slices=use_slices, now=now))
        if sofa_res is not None:
            resp.update(line=sofa_res['line'], sofa_rest=sofa_res)
        return resp

    def portal(self, account, persona_id, portal_id, *, from_zone='', group='',
               default_name='', persona_text='', shared=False, use_slices=True,
               now=None, arrival=None) -> dict:
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        requested = normalize_zone_id(from_zone, '') if from_zone else ''
        if from_zone and not requested:
            raise WorldError('invalid_portal', '这个区域没有可用的传送门。')
        portal_id = str(portal_id or '')

        def _match(zone_key):
            for p in ZONES[zone_key]['portals']:
                if p['portal_id'] == portal_id or portal_id in (p.get('legacy_ids') or []):
                    return p
            return None

        with self._lock, self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._ensure_row(db, account, persona, now)
            row = self._decay(db, row, now)
            portal = _match(requested) if requested else None
            if portal is None:
                portal = _match(row['zone_id'])
            if portal is None:
                for key in ZONE_ORDER:
                    portal = _match(key)
                    if portal is not None:
                        break
            if portal is None:
                raise WorldError('invalid_portal', '当前房间没有这个传送门。')
            target = self._zone(portal['target_zone'])
            tile = portal.get('target_tile') or target['spawn_tile']
            anchor = 'door_mat' if 'door_mat' in target['anchors'] else 'center_rug'
            line = f'来到{target["title"]}啦~'
            row['zone_id'] = target['zone_id']
            row['tile_x'], row['tile_y'] = int(tile[0]), int(tile[1])
            row['anchor_id'] = anchor
            row['pose'] = 'idle_down'
            row['override_anchor'] = anchor
            row['override_pose'] = 'idle_down'
            row['override_line'] = line
            row['override_until'] = now + PORTAL_SECONDS
            row['override_zone'] = target['zone_id']
            # NOTE: portal from Godot local move does NOT bump intent_seq, preventing ping-pong!
            self._save(db, row, now)
            self._log(db, account, persona, target['zone_id'], 'activity', f'推门去了{target["title"]}', now)
        return dict(moved=True, state=self.state(account, persona, group=group,
                                                 default_name=default_name, persona_text=persona_text,
                                                 shared=shared, use_slices=use_slices, now=now))

    # ---- Stage 1 / 3 / 4 / 5 Unified Command API ------------------------
    def submit_command(self, account, persona_id, *, verb: str, target: dict | None = None,
                       source: str = 'guide', sender_id: str = '', actor_label: str = '',
                       is_owner: bool = False, cmd_id: str = '', group: str = '',
                       now=None) -> dict:
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        target = dict(target or {})
        weather = self._weather(now)
        condition = str(weather.get('condition') or 'sunny')

        already_done_cmd = None
        with self._lock, self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._ensure_row(db, account, persona, now)
            row = self._decay(db, row, now)
            if cmd_id:
                existing_cmd = db.execute(
                    'SELECT * FROM world_commands WHERE cmd_id=? AND bot_account=? AND persona_id=?',
                    (str(cmd_id), account, persona),
                ).fetchone()
                if existing_cmd is not None and str(existing_cmd['status']) == 'done':
                    existing_target = _load_json_dict(existing_cmd['target_json'])
                    already_done_cmd = {
                        'cmd_id': str(existing_cmd['cmd_id']),
                        'verb': str(existing_cmd['verb']),
                        'target': existing_target,
                        'source': str(existing_cmd['source']),
                        'status': 'done',
                        'reason': str(existing_cmd['reason']),
                        'line': str(existing_cmd['line']),
                        'created_at': float(existing_cmd['created_at']),
                        'expires_at': float(existing_cmd['expires_at']),
                    }
                    self._save(db, row, now)
            if already_done_cmd is None:
                sleeping = self._is_sleeping(row, account, persona, group, now, db=db)
                cur_act = _load_json_dict(row.get('current_activity_json'))

                status, reason, line = evaluate_willingness(
                    db, account, persona, row, verb=verb, source=source, sender_id=sender_id,
                    actor_label=actor_label, is_owner=is_owner, is_sleeping=sleeping,
                    current_activity=cur_act, now=now, target=target,
                )
                cmd = create_command(
                    db, account, persona, verb=verb, target=target, source=source,
                    sender_id=sender_id, actor_label=actor_label, status=status,
                    reason=reason, line=line, now=now, cmd_id=cmd_id,
                )
                result_data = {}
                if status == 'accepted':
                    result_data = self._execute_command_locked(
                        db, row, account, persona, verb, target, source, actor_label, condition, now
                    )
                    complete_command(db, cmd['cmd_id'], now)
                    cmd['status'] = 'done'
                self._save(db, row, now)

        if already_done_cmd is not None:
            return {
                'command': already_done_cmd,
                'status': 'accepted',
                'reason': 'already_processed',
                'line': already_done_cmd['line'],
                'result': {'already_processed': True},
                'state': self.state(account, persona, group=group, now=now),
            }

        if result_data.get('activity_id') == 'sofa_rest' and result_data.get('restored'):
            self._note(account, persona, 'world_activity', f'sofa_rest:{now:.3f}', now=now)
            self.note_positive(account, persona, group, cause='sofa_rest', now=now)
        elif verb == 'change_outfit' and status == 'accepted':
            self._note(account, persona, 'world_activity', f'change_outfit:{now:.3f}', now=now)
            self.note_positive(account, persona, group, cause='change_outfit', now=now)
        elif verb == 'claim_mailbox' and result_data.get('claimed'):
            self._note(account, persona, 'world_activity', f'front_yard_mailbox:{now:.3f}', now=now)
            self.note_positive(account, persona, group, cause='front_yard_mailbox', now=now)
        elif result_data.get('afternoon_tea'):
            self._note(account, persona, 'world_activity', f'front_yard_afternoon_tea:{now:.3f}', now=now)
            self.note_positive(account, persona, group, cause='front_yard_afternoon_tea', now=now)
        elif verb == 'harvest_orchard' and status == 'accepted' and int(result_data.get('amount') or 0) > 0:
            self._note(account, persona, 'world_activity', f'harvest_orchard:{now:.3f}', now=now)
            self.note_positive(account, persona, group, cause='harvest_orchard', now=now)
        elif verb == 'plant_orchard' and status == 'accepted':
            self._note(account, persona, 'world_activity', f'plant_orchard:{now:.3f}', now=now)
            self.note_positive(account, persona, group, cause='plant_orchard', now=now)
        elif verb == 'water_rain_barrel' and status == 'accepted' and int(result_data.get('watered_count') or 0) > 0:
            self._note(account, persona, 'world_activity', f'water_rain_barrel:{now:.3f}', now=now)
            self.note_positive(account, persona, group, cause='water_rain_barrel', now=now)

        return {
            'command': cmd,
            'status': status,
            'reason': reason,
            'line': line or result_data.get('line', ''),
            'result': result_data,
            'state': self.state(account, persona, group=group, now=now),
        }

    def _apply_sofa_rest_locked(self, db: sqlite3.Connection, row: dict, account: str,
                                persona: str, now: float, *, duration: int = 600,
                                source: str = 'guide', custom_line: str = '') -> dict:
        last_row = db.execute(
            "SELECT MAX(at) AS last_at FROM world_activity_log "
            "WHERE bot_account=? AND persona_id=? AND action_type='sofa_rest'",
            (account, persona),
        ).fetchone()
        last_at = float(last_row['last_at'] or 0.0) if last_row and last_row['last_at'] is not None else 0.0
        elapsed = now - last_at if last_at > 0.0 else SOFA_REST_COOLDOWN
        on_cooldown = last_at > 0.0 and elapsed < SOFA_REST_COOLDOWN
        energy_before = float(row.get('energy', 80.0))
        comfort_before = float(row.get('comfort', 90.0))
        if on_cooldown:
            remaining = max(1, int(round(SOFA_REST_COOLDOWN - elapsed)))
            restored = False
            energy_delta = 0.0
            comfort_delta = 0.0
            line = safe_text(custom_line, 60) if custom_line else SOFA_REST_COOLDOWN_LINE
        else:
            remaining = 0
            restored = True
            row['energy'] = min(STAT_CEILING, energy_before + SOFA_REST_ENERGY_GAIN)
            row['comfort'] = min(STAT_CEILING, comfort_before + SOFA_REST_COMFORT_GAIN)
            energy_delta = round(float(row['energy']) - energy_before, 1)
            comfort_delta = round(float(row['comfort']) - comfort_before, 1)
            line = safe_text(custom_line, 60) if custom_line else SOFA_REST_LINE

        anchor = ZONES['house_1f']['anchors']['cozy_sofa']
        row['zone_id'] = 'house_1f'
        row['anchor_id'] = 'cozy_sofa'
        row['tile_x'], row['tile_y'] = int(anchor['tile'][0]), int(anchor['tile'][1])
        row['pose'] = 'sitting_rest'
        row['override_zone'] = 'house_1f'
        row['override_anchor'] = 'cozy_sofa'
        row['override_pose'] = 'sitting_rest'
        row['override_line'] = line
        row['override_until'] = now + duration
        row['intent_seq'] = int(row.get('intent_seq') or 0) + 1
        act_rec = {
            'activity_id': 'sofa_rest',
            'label': '在暖灯懒人沙发角小憩',
            'zone': 'house_1f',
            'anchor': 'cozy_sofa',
            'pose': 'sitting_rest',
            'godot_action': 'sofa_rest',
            'started_at': now,
            'ends_at': now + duration,
            'duration_sec': duration,
            'intent_seq': row['intent_seq'],
            'source': source,
            'line': line,
            'restored': restored,
            'cooldown': on_cooldown,
            'cooldown_remaining_sec': remaining,
            'energy_delta': energy_delta,
            'comfort_delta': comfort_delta,
            'energy': round(float(row['energy']), 1),
            'comfort': round(float(row['comfort']), 1),
        }
        row['current_activity_json'] = json.dumps(act_rec, ensure_ascii=False, separators=(',', ':'))
        append_event(db, account, persona, 'activity_changed', act_rec, now)
        if restored:
            summary = '在暖灯懒人沙发角窝着小憩了一会儿，体力与心情都恢复啦'
            self._log(db, account, persona, 'house_1f', 'sofa_rest', summary, now)
            record_timeline(db, account, persona, 'rest', summary, {
                'activity_id': 'sofa_rest', 'energy_delta': energy_delta, 'comfort_delta': comfort_delta,
            }, now)
        else:
            self._log(db, account, persona, 'house_1f', 'activity', '在暖灯懒人沙发角靠着抱枕发了会儿呆', now)
        return act_rec

    def _apply_afternoon_tea_locked(self, db: sqlite3.Connection, row: dict, account: str,
                                    persona: str, item_id: str, actor_label: str,
                                    now: float, *, source: str = 'guide',
                                    custom_line: str = '') -> dict:
        iid = str(item_id or '').strip()
        if not iid:
            krow = db.execute(
                'SELECT table_dish_id FROM world_kitchen WHERE bot_account=? AND persona_id=?',
                (account, persona),
            ).fetchone()
            if krow and krow['table_dish_id']:
                iid = str(krow['table_dish_id'])
        if not iid:
            raise WorldError('no_table_dish', '茶桌上还没有摆好点心或花茶呢，先去厨房烤一份吧~')
        item = WORLD_ITEMS.get(iid)
        if item is None:
            raise WorldError('invalid_item', '没有这种点心或茶饮。')
        if not spend_items(db, account, persona, {iid: 1}, now):
            raise WorldError('insufficient_items', f'茶桌上的{item["name"]}已经享用完啦。')
        if count_item(db, account, persona, iid, now) <= 0:
            db.execute(
                "UPDATE world_kitchen SET table_dish_id='', updated_at=? "
                'WHERE bot_account=? AND persona_id=? AND table_dish_id=?',
                (float(now), account, persona, iid),
            )

        comfort_before = float(row.get('comfort', 90.0))
        energy_before = float(row.get('energy', 80.0))
        comfort_gain = max(AFTERNOON_TEA_COMFORT_GAIN, (item['mood_boost'] + item['energy_boost']) * 10.0 + 6.0)
        energy_gain = max(6.0, item['energy_boost'] * 20.0)
        row['satiety'] = min(STAT_CEILING, max(0.0, float(row['satiety']) + item['satiety']))
        row['hydration'] = min(STAT_CEILING, max(0.0, float(row['hydration']) + max(8.0, item['hydration'])))
        row['comfort'] = min(STAT_CEILING, comfort_before + comfort_gain)
        row['energy'] = min(STAT_CEILING, energy_before + energy_gain)
        comfort_delta = round(float(row['comfort']) - comfort_before, 1)
        energy_delta = round(float(row['energy']) - energy_before, 1)
        bond_gain = int(item['bond_exp']) + 2
        row['bond_exp'] = int(row['bond_exp']) + bond_gain
        row['last_fed_at'] = now
        row['intent_seq'] = int(row.get('intent_seq') or 0) + 1

        line = safe_text(custom_line, 80) if custom_line else f'在树下茶桌吹着微风享用{item["name"]}，心情一下子亮起来啦~'
        anchor = ZONES['front_yard']['anchors']['yard_tea_table']
        row['zone_id'] = 'front_yard'
        row['anchor_id'] = 'yard_tea_table'
        row['tile_x'], row['tile_y'] = int(anchor['tile'][0]), int(anchor['tile'][1])
        row['pose'] = 'gazebo_tea'
        row['override_zone'] = 'front_yard'
        row['override_anchor'] = 'yard_tea_table'
        row['override_pose'] = 'gazebo_tea'
        row['override_line'] = line
        row['override_until'] = now + 180.0

        act_rec = {
            'activity_id': 'front_yard_afternoon_tea',
            'label': f'在树下茶桌享用{item["name"]}下午茶',
            'zone': 'front_yard',
            'anchor': 'yard_tea_table',
            'pose': 'gazebo_tea',
            'godot_action': 'front_yard_tea',
            'started_at': now,
            'ends_at': now + 180.0,
            'duration_sec': 180,
            'intent_seq': row['intent_seq'],
            'source': source,
            'line': line,
            'afternoon_tea': True,
            'item_id': iid,
            'dish_name': item['name'],
            'comfort_delta': comfort_delta,
            'energy_delta': energy_delta,
            'bond_gained': bond_gain,
            'comfort': round(float(row['comfort']), 1),
            'energy': round(float(row['energy']), 1),
        }
        row['current_activity_json'] = json.dumps(act_rec, ensure_ascii=False, separators=(',', ':'))
        summary = f'在树下茶桌享用了{item["name"]}下午茶，吹着微风心情好好'
        self._log(db, account, persona, 'front_yard', 'afternoon_tea', summary, now)
        append_event(db, account, persona, 'afternoon_tea', act_rec, now)
        append_event(db, account, persona, 'feed_started', {
            'item_id': iid, 'food_label': item['name'], 'actor_label': actor_label or '主人',
            'pose': 'gazebo_tea', 'action': 'front_yard_tea', 'scene': 'front_yard',
            'anchor_id': 'yard_tea_table', 'afternoon_tea': True,
            'line': line, 'intent_seq': row['intent_seq'],
        }, now)
        record_timeline(db, account, persona, 'tea', f'树下下午茶：{item["name"]}', {
            'item_id': iid, 'dish_name': item['name'], 'comfort_delta': comfort_delta,
            'energy_delta': energy_delta, 'bond_gained': bond_gain,
        }, now)
        return act_rec

    @staticmethod
    def _farm_anchor_for_cell(cell_key: str, scene_hint: str = '') -> tuple[str, str]:
        prefix = cell_key.split(':', 1)[0] if ':' in cell_key else ''
        raw_zone = scene_hint or prefix
        zone_id = normalize_zone_id(raw_zone, 'front_yard')
        if zone_id == 'back_yard':
            return 'back_yard', 'farm_patch_center'
        return 'front_yard', 'strawberry_patch'

    def _log_farm_exit_flush(self, db: sqlite3.Connection, row: dict, account: str, persona: str,
                             verb: str, cell_key: str, target: dict, res: dict, now: float) -> None:
        if not target.get('exit_flush'):
            return
        zone_id, anchor_id = self._farm_anchor_for_cell(cell_key, str(target.get('scene') or ''))
        anchor = ZONES[zone_id]['anchors'][anchor_id]
        row['zone_id'] = zone_id
        row['anchor_id'] = anchor_id
        row['tile_x'], row['tile_y'] = int(anchor['tile'][0]), int(anchor['tile'][1])
        if verb == 'harvest':
            row['pose'] = 'harvesting_crops'
            summary = f'在{anchor["label"]}收获：{res["crop_name"]} ×{res["amount"]}'
        elif verb == 'water':
            row['pose'] = 'watering_plants'
            summary = f'在{anchor["label"]}浇水'
        else:
            row['pose'] = 'watering_plants'
            summary = f'在{anchor["label"]}种下了{res["crop_name"]}'
        self._log(db, account, persona, zone_id, 'activity', summary, now)

    def _execute_command_locked(self, db, row, account, persona, verb, target,
                                source, actor_label, weather_condition, now) -> dict:
        if verb == 'plant':
            cell_key = str(target.get('cell_key') or '')
            res = plant_plot(db, account, persona, cell_key,
                             str(target.get('crop_id') or ''), now,
                             plot_type=str(target.get('plot_type') or ''))
            self._log_farm_exit_flush(db, row, account, persona, verb, cell_key, target, res, now)
            return res
        if verb == 'water':
            cell_key = str(target.get('cell_key') or '')
            res = water_plot(db, account, persona, cell_key, now)
            self._log_farm_exit_flush(db, row, account, persona, verb, cell_key, target, res, now)
            return res
        if verb == 'harvest':
            cell_key = str(target.get('cell_key') or '')
            res = harvest_plot(db, account, persona, cell_key, now)
            self._log_farm_exit_flush(db, row, account, persona, verb, cell_key, target, res, now)
            return res
        if verb == 'plant_orchard':
            sid = str(target.get('slot_id') or target.get('cell_key') or '')
            cid = str(target.get('crop_id') or target.get('tree_id') or '')
            res = plant_orchard(db, account, persona, sid, cid, now)
            anchor_id = res['slot_id'] if res['slot_id'] in ZONES['back_yard']['anchors'] else 'orchard_trees'
            anchor = ZONES['back_yard']['anchors'][anchor_id]
            row['zone_id'] = 'back_yard'
            row['anchor_id'] = anchor_id
            row['tile_x'], row['tile_y'] = int(anchor['tile'][0]), int(anchor['tile'][1])
            row['pose'] = 'watering_plants'
            row['comfort'] = min(STAT_CEILING, float(row.get('comfort', 90.0)) + 3.0)
            self._log(db, account, persona, 'back_yard', 'orchard',
                      f'在后院{anchor["label"]}种下了{res["crop_name"]}树苗', now)
            return res
        if verb == 'water_orchard':
            sid = str(target.get('slot_id') or target.get('tree_id') or target.get('crop_id') or '')
            res = water_orchard(db, account, persona, sid, now)
            anchor_id = res['slot_id'] if res['slot_id'] in ZONES['back_yard']['anchors'] else 'orchard_trees'
            anchor = ZONES['back_yard']['anchors'][anchor_id]
            row['zone_id'] = 'back_yard'
            row['anchor_id'] = anchor_id
            row['tile_x'], row['tile_y'] = int(anchor['tile'][0]), int(anchor['tile'][1])
            row['pose'] = 'watering_plants'
            row['comfort'] = min(STAT_CEILING, float(row.get('comfort', 90.0)) + 2.0)
            self._log(db, account, persona, 'back_yard', 'orchard',
                      f'给后院{anchor["label"]}的{res["crop_name"]}树浇了水', now)
            return res
        if verb == 'uproot_orchard':
            sid = str(target.get('slot_id') or target.get('tree_id') or target.get('crop_id') or '')
            res = uproot_orchard(db, account, persona, sid, now)
            anchor_id = res['slot_id'] if res['slot_id'] in ZONES['back_yard']['anchors'] else 'orchard_trees'
            anchor = ZONES['back_yard']['anchors'][anchor_id]
            row['zone_id'] = 'back_yard'
            row['anchor_id'] = anchor_id
            row['tile_x'], row['tile_y'] = int(anchor['tile'][0]), int(anchor['tile'][1])
            row['pose'] = 'watering_plants'
            self._log(db, account, persona, 'back_yard', 'orchard',
                      f'清理了后院{anchor["label"]}里的{res["crop_name"]}准备换种', now)
            return res
        if verb == 'harvest_orchard':
            tid = str(target.get('slot_id') or target.get('tree_id') or target.get('crop_id') or '')
            res = harvest_orchard_tree(db, account, persona, tid, now)
            anchor_id = (
                res['slot_id'] if res.get('slot_id') in ZONES['back_yard']['anchors']
                else (res['crop_id'] if res.get('crop_id') in ZONES['back_yard']['anchors'] else 'orchard_trees')
            )
            anchor = ZONES['back_yard']['anchors'][anchor_id]
            row['zone_id'] = 'back_yard'
            row['anchor_id'] = anchor_id
            row['tile_x'], row['tile_y'] = int(anchor['tile'][0]), int(anchor['tile'][1])
            row['pose'] = 'harvesting_crops'
            row['comfort'] = min(STAT_CEILING, float(row.get('comfort', 90.0)) + 4.0)
            self._log(db, account, persona, 'back_yard', 'orchard',
                      f'在后院{anchor["label"]}采摘了{res["crop_name"]} ×{res["amount"]}', now)
            return res
        if verb == 'water_rain_barrel':
            scene_id = str(target.get('scene') or 'back_yard')
            res = water_dry_plots_from_rain_barrel(db, account, persona, now, scene_id=scene_id)
            anchor = ZONES['back_yard']['anchors'].get('rain_barrel') or ZONES['back_yard']['anchors']['farm_patch_center']
            row['zone_id'] = 'back_yard'
            row['anchor_id'] = 'rain_barrel' if 'rain_barrel' in ZONES['back_yard']['anchors'] else 'farm_patch_center'
            row['tile_x'], row['tile_y'] = int(anchor['tile'][0]), int(anchor['tile'][1])
            row['pose'] = 'watering_plants'
            if int(res.get('watered_count') or 0) > 0:
                row['comfort'] = min(STAT_CEILING, float(row.get('comfort', 90.0)) + 3.0)
                self._log(db, account, persona, 'back_yard', 'farm',
                          f'从木质雨水桶打水，一口气润湿了 {res["watered_count"]} 格菜地', now)
            else:
                self._log(db, account, persona, 'back_yard', 'farm', '在后院木质雨水桶舀水巡视菜地', now)
            return res
        if verb == 'bake_start':
            return start_baking(db, account, persona, str(target.get('recipe_id') or ''), now)
        if verb == 'bake_collect':
            return collect_dish(db, account, persona, now)
        if verb == 'refill_seed':
            ok = refill_seed(db, account, persona, str(target.get('seed_item_id') or target.get('item_id') or ''), now)
            return {'refilled': ok}
        if verb == 'refill_pantry':
            ok = refill_pantry(db, account, persona, now)
            return {'refilled': ok}
        if verb == 'claim_mailbox':
            res = claim_mailbox(db, row, account, persona, now)
            if res.get('claimed'):
                mb = res.get('mailbox') or {}
                sender = mb.get('sender_name') or '小镇邻居'
                self._log(
                    db, account, persona, 'front_yard', 'mailbox',
                    f'拆开了庭院小信箱里{sender}的纸条，收到{res.get("reward_label", "小礼物")}',
                    now,
                )
            return res
        if verb == 'front_yard_afternoon_tea':
            return self._apply_afternoon_tea_locked(
                db, row, account, persona, str(target.get('item_id') or ''),
                actor_label, now, source=source, custom_line=str(target.get('line') or ''),
            )
        if verb == 'feed_dish':
            if str(target.get('scene') or '') == 'front_yard' or bool(target.get('afternoon_tea')):
                return self._apply_afternoon_tea_locked(
                    db, row, account, persona, str(target.get('item_id') or ''),
                    actor_label, now, source=source, custom_line=str(target.get('line') or ''),
                )
            iid = str(target.get('item_id') or '')
            item = WORLD_ITEMS.get(iid)
            if item is None:
                raise WorldError('invalid_item', '没有这种点心。')
            if not spend_items(db, account, persona, {iid: 1}, now):
                raise WorldError('insufficient_items', '背包里没有这道点心了。')
            if count_item(db, account, persona, iid, now) <= 0:
                db.execute(
                    "UPDATE world_kitchen SET table_dish_id='', updated_at=? "
                    'WHERE bot_account=? AND persona_id=? AND table_dish_id=?',
                    (float(now), account, persona, iid),
                )
            row['satiety'] = min(STAT_CEILING, max(0.0, float(row['satiety']) + item['satiety']))
            row['hydration'] = min(STAT_CEILING, max(0.0, float(row['hydration']) + item['hydration']))
            row['comfort'] = min(STAT_CEILING, float(row['comfort']) + (item['mood_boost'] + item['energy_boost']) * 10)
            row['bond_exp'] = int(row['bond_exp']) + int(item['bond_exp'])
            row['last_fed_at'] = now
            row['intent_seq'] = int(row.get('intent_seq') or 0) + 1
            append_event(db, account, persona, 'feed_started', {
                'item_id': iid, 'food_label': item['name'], 'actor_label': actor_label or '主人',
                'pose': item['pose'], 'action': POSE_TO_GODOT_ACTION.get(item['pose'], 'eat'),
                'line': item['line'], 'intent_seq': row['intent_seq'],
            }, now)
            self._log(db, account, persona, row['zone_id'], 'feed', f'品尝了刚做好的{item["name"]}', now)
            return {'item_id': iid, 'line': item['line']}
        if verb == 'buy_item':
            return buy_from_shop(db, account, persona, str(target.get('shop_id') or 'shop_grocery'),
                                 str(target.get('item_id') or ''), int(target.get('count') or 1),
                                 now, weather_condition=weather_condition)
        if verb == 'sell_item':
            return sell_item(db, account, persona, str(target.get('item_id') or ''),
                             int(target.get('count') or 1), now)
        if verb == 'spin_gacha':
            return spin_gacha(db, account, persona, now)
        if verb in ('move_zone', 'call_actor', 'activity', 'interact_prop', 'move_point'):
            is_sofa_rest = (
                str(target.get('activity_id') or '') == 'sofa_rest'
                or str(target.get('prop_id') or '') in ('cozy_sofa', 'house_1f_cozy_sofa')
                or (str(target.get('anchor_id') or '') == 'cozy_sofa' and verb in ('interact_prop', 'activity'))
            )
            if is_sofa_rest:
                dur = max(15, min(int(target.get('duration_sec') or 600), 1800))
                return self._apply_sofa_rest_locked(
                    db, row, account, persona, now, duration=dur, source=source,
                    custom_line=str(target.get('line') or ''),
                )
            zid = normalize_zone_id(target.get('zone_id') or target.get('scene') or row['zone_id'], DEFAULT_ZONE)
            anchor = str(target.get('anchor_id') or 'center_rug')
            if anchor not in ZONES[zid]['anchors']:
                anchor = 'center_rug'
            pose = str(target.get('pose') or ZONES[zid]['anchors'][anchor].get('default_pose') or 'idle_down')
            if pose not in POSES:
                pose = 'idle_down'
            dur = int(target.get('duration_sec') or 300)
            dur = max(15, min(dur, 1800))
            line = safe_text(str(target.get('line') or POSE_BUBBLE.get(pose, '好呀，我这就过去~')), 60)
            row['zone_id'] = zid
            row['anchor_id'] = anchor
            row['pose'] = pose
            row['override_zone'] = zid
            row['override_anchor'] = anchor
            row['override_pose'] = pose
            row['override_line'] = line
            row['override_until'] = now + dur
            row['intent_seq'] = int(row.get('intent_seq') or 0) + 1
            act_rec = {
                'activity_id': str(target.get('activity_id') or f'cmd_{verb}'),
                'label': str(target.get('label') or f'去{ZONES[zid]["name"]}{POSE_LABELS.get(pose, "待着")}'),
                'zone': zid, 'anchor': anchor, 'pose': pose,
                'godot_action': str(target.get('godot_action') or POSE_TO_GODOT_ACTION.get(pose, '')),
                'started_at': now, 'ends_at': now + dur, 'duration_sec': dur,
                'intent_seq': row['intent_seq'], 'source': source, 'line': line,
            }
            row['current_activity_json'] = json.dumps(act_rec, ensure_ascii=False, separators=(',', ':'))
            append_event(db, account, persona, 'activity_changed', act_rec, now)
            self._log(db, account, persona, zid, 'activity', act_rec['label'], now)
            return act_rec
        if verb == 'change_outfit':
            cur_c, cur_a = normalize_outfit(row.get('outfit_color'), row.get('outfit_accessory'))
            req_c = target.get('outfit_color')
            req_a = target.get('outfit_accessory')
            if req_c is not None and str(req_c).strip() != '':
                cand_c = str(req_c).strip()
                if cand_c not in OUTFIT_COLORS:
                    raise WorldError('invalid_outfit', f'没有这款裙装配色：{cand_c}')
                cur_c = cand_c
            if req_a is not None and str(req_a).strip() != '':
                cand_a = str(req_a).strip()
                if cand_a not in OUTFIT_ACCESSORIES:
                    raise WorldError('invalid_outfit', f'没有这件穿搭配饰：{cand_a}')
                cur_a = cand_a
            row['outfit_color'] = cur_c
            row['outfit_accessory'] = cur_a
            c_spec = OUTFIT_COLORS[cur_c]
            a_spec = OUTFIT_ACCESSORIES[cur_a]
            summary = describe_outfit_brief(cur_c, cur_a)
            custom_line = safe_text(str(target.get('line') or ''), 80)
            line = custom_line or f'在穿衣镜前换上了{summary}，心情都亮起来啦~'
            row['zone_id'] = 'house_2f'
            row['anchor_id'] = 'vanity_mirror'
            tile = ZONES['house_2f']['anchors']['vanity_mirror']['tile']
            row['tile_x'], row['tile_y'] = int(tile[0]), int(tile[1])
            row['pose'] = 'primp_mirror'
            row['override_zone'] = 'house_2f'
            row['override_anchor'] = 'vanity_mirror'
            row['override_pose'] = 'primp_mirror'
            row['override_line'] = line
            row['override_until'] = now + 90.0
            row['comfort'] = min(STAT_CEILING, float(row.get('comfort', 90.0)) + 4.0)
            res_payload = {
                'outfit_color': cur_c,
                'outfit_accessory': cur_a,
                'color_name': str(c_spec.get('name') or cur_c),
                'accessory_name': str(a_spec.get('name') or cur_a),
                'summary': summary,
                'line': line,
            }
            append_event(db, account, persona, 'outfit_changed', res_payload, now)
            self._log(db, account, persona, 'house_2f', 'outfit', f'在穿衣镜前换上了{summary}', now)
            record_timeline(db, account, persona, 'outfit', f'换装：{summary}', res_payload, now)
            return res_payload
        if verb == 'pet':
            row['bond_exp'] = int(row['bond_exp']) + INTERACT_BOND
            row['last_interacted_at'] = now
            row['intent_seq'] = int(row.get('intent_seq') or 0) + 1
            line = pick_line(INTERACT_LINES['head'], f'{persona}:pet:{int(now)}')
            append_event(db, account, persona, 'interact', {'part': 'head', 'line': line}, now)
            return {'bond_gained': INTERACT_BOND, 'line': line}
        return {}

    def cancel_command(self, account, persona_id, cmd_id: str, *, now=None) -> dict:
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        with self._lock, self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            return cancel_command(db, account, persona, cmd_id, now)

    def events_since(self, account, persona_id, *, after_id: int = 0, limit: int = 50) -> dict:
        account, persona = self._scope(account, persona_id)
        with self.store.connect() as db:
            items = list_events(db, account, persona, after_id=after_id, limit=limit)
            last = items[-1]['id'] if items else max(int(after_id or 0), latest_event_id(db, account, persona))
        return {'events': items, 'last_event_id': last}

    def timeline(self, account, persona_id, *, limit: int = 60) -> dict:
        account, persona = self._scope(account, persona_id)
        with self.store.connect() as db:
            items = list_timeline(db, account, persona, limit=limit)
            ledger = list_ledger(db, account, persona, limit=20)
            commands = list_active_commands(db, account, persona)
        return {'items': items, 'ledger': ledger, 'active_commands': commands}

    def status_topic(self, account, persona_id, topic: str, *, now=None) -> dict:
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        return format_status_topic(self, account, persona, topic, now)

    def spawn_visitor(self, account, persona_id, *, member_id: str, display_name: str,
                      zone_id: str = 'front_yard', duration_sec: float = 1800.0, now=None) -> dict:
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        with self._lock, self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            return spawn_visitor(db, account, persona, member_id=member_id,
                                 display_name=display_name, zone_id=zone_id,
                                 duration_sec=duration_sec, now=now)

    def save_snapshot_image(self, account, persona_id, *, image_b64: str,
                            mime_type: str = 'image/png', zone_id: str = 'house_1f',
                            caption: str = '', now=None) -> dict:
        if not isinstance(image_b64, str) or len(image_b64) > 2_000_000:
            raise WorldError('invalid_snapshot', '截图数据无效或过大。')
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        with self._lock, self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            return save_snapshot_image(db, account, persona, image_b64=image_b64,
                                       mime_type=mime_type, zone_id=normalize_zone_id(zone_id),
                                       caption=caption, now=now)

    def get_snapshot_image(self, account, persona_id, *, now=None, max_age_sec: float = 600.0) -> dict | None:
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        with self.store.connect() as db:
            return get_snapshot_image(db, account, persona, now, max_age_sec=max_age_sec)

    def save_daily_plan(self, account, persona_id, blocks: list[dict], *, now=None) -> dict:
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        with self._lock, self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            return save_llm_daily_plan(db, account, persona, now, blocks)

    def _note(self, account, persona, action, event_key, *, now, persona_text='', shared=False):
        if not account:
            return
        try:
            self.life.note_daily_slice_activity(
                account, persona, action, event_key=event_key, now=now,
                persona_text=persona_text, shared=shared)
        except (sqlite3.Error, OSError, ValueError):
            pass
