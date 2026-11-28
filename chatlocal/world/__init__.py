"""Fabula World simulation package (Single Source of Truth backend)."""
import os
from ..life_schedule import TZ_SHANGHAI, day_slot, safe_text
from .engine import World, get_world
from .manifest import (
    ACTIVITIES, ACTIVE_ZONES, ALL_ITEMS, CAT_DEFAULT_NAME, CONTRACT_VERSION,
    CROPS, DAILY_GIFT_QUOTA, DEFAULT_ACTOR, DEFAULT_DECORS, DEFAULT_NAME,
    DEFAULT_OUTFIT_ACCESSORY, DEFAULT_OUTFIT_COLOR,
    DEFAULT_PERSONA, DEFAULT_ZONE, EXPRESSIONS, FEED_FULL, FEED_SECONDS,
    GACHA_PRIZES, HOME_ZONES, INTERACT_BOND, INTERACT_COOLDOWN,
    INTERACT_LINES, INTERACT_POSE, LEGACY_ZONE_MAP, MANIFEST, NPCS,
    OUTFIT_ACCESSORIES, OUTFIT_COLORS,
    POSE_BUBBLE, POSE_EXPRESSION, POSE_LABELS, POSE_TO_GODOT_ACTION, POSES,
    RECIPES, SEASON_LABELS, SEASON_MODES, SEASONS, SHOPS, START_COINS,
    START_INVENTORY, TOWN_ZONES, WORLD_ITEMS, ZONE_ORDER, ZONES, WorldError,
    bond_info, describe_outfit_brief, effective_hours, lighting_phase, moon_phase,
    normalize_outfit, normalize_zone_id, resolve_season, resolve_world_item,
)
from .narration import describe_world_context_v2, format_status_topic
from .schema import initialize, migrate_godot_save_if_needed
from .ticker import SimTicker

__all__ = [
    'ACTIVITIES', 'ACTIVE_ZONES', 'ALL_ITEMS', 'CAT_DEFAULT_NAME', 'CONTRACT_VERSION',
    'CROPS', 'DAILY_GIFT_QUOTA', 'DEFAULT_ACTOR', 'DEFAULT_DECORS', 'DEFAULT_NAME',
    'DEFAULT_OUTFIT_ACCESSORY', 'DEFAULT_OUTFIT_COLOR',
    'DEFAULT_PERSONA', 'DEFAULT_ZONE', 'EXPRESSIONS', 'FEED_FULL', 'FEED_SECONDS',
    'GACHA_PRIZES', 'HOME_ZONES', 'INTERACT_BOND', 'INTERACT_COOLDOWN',
    'INTERACT_LINES', 'INTERACT_POSE', 'LEGACY_ZONE_MAP', 'MANIFEST', 'NPCS',
    'OUTFIT_ACCESSORIES', 'OUTFIT_COLORS',
    'POSE_BUBBLE', 'POSE_EXPRESSION', 'POSE_LABELS', 'POSE_TO_GODOT_ACTION', 'POSES',
    'RECIPES', 'SEASON_LABELS', 'SEASON_MODES', 'SEASONS', 'SHOPS', 'SimTicker',
    'START_COINS', 'START_INVENTORY', 'TOWN_ZONES', 'TZ_SHANGHAI', 'WORLD_ITEMS',
    'World', 'WorldError', 'ZONE_ORDER', 'ZONES', 'bond_info', 'day_slot',
    'describe_outfit_brief', 'describe_world_context_v2', 'effective_hours', 'format_status_topic',
    'get_world', 'initialize', 'lighting_phase', 'migrate_godot_save_if_needed',
    'moon_phase', 'normalize_outfit', 'normalize_zone_id', 'resolve_season', 'resolve_world_item',
    'safe_text',
]
