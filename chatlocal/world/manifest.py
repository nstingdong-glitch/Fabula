"""Unified manifest loader, canonical Godot zone IDs, and shared world constants."""
import hashlib
import json
import math
import re
from datetime import datetime, time as dtime, timedelta
from pathlib import Path

from ..life_schedule import SLOTS, TZ_SHANGHAI, day_slot, safe_text

CONTRACT_VERSION = '2.0'
DEFAULT_ZONE = 'house_1f'
DEFAULT_PERSONA = 'custom'
DEFAULT_NAME = '星糖'
DEFAULT_ACTOR = 'xingtang'
CAT_DEFAULT_NAME = '蜜柑'

DAILY_GIFT_QUOTA = 10
SATIETY_DECAY_PER_HOUR = 4.5
HYDRATION_DECAY_PER_HOUR = 6.0
ENERGY_DECAY_PER_HOUR = 3.5
SOCIAL_DECAY_PER_HOUR = 3.0
CURIOSITY_DECAY_PER_HOUR = 3.5
STAT_FLOOR = 15.0
STAT_CEILING = 100.0
SLEEP_DECAY_FACTOR = 0.5
SELF_CARE_THRESHOLD = 50.0
SELF_CARE_RESTORE = 20.0
SELF_CARE_PREFIX = '星糖自己'
FEED_FULL = 98.0
FEED_SECONDS = 30.0
INTERACT_SECONDS = 15.0
INTERACT_COOLDOWN = 2.0
INTERACT_BOND = 3
SOFA_REST_COOLDOWN = 1800.0
SOFA_REST_ENERGY_GAIN = 15.0
SOFA_REST_COMFORT_GAIN = 12.0
SOFA_REST_COOLDOWN_LINE = '刚在暖灯沙发上歇过不久呢，先靠着抱枕再发一会儿呆吧~'
SOFA_REST_LINE = '窝在暖灯懒人沙发上抱着小星星抱枕小憩了一会儿，体力与心情都满血恢复啦~'
AFTERNOON_TEA_COMFORT_GAIN = 12.0
MAILBOX_COMFORT_GAIN = 6.0
MAILBOX_BOND_EXP = 3
PORTAL_SECONDS = 90.0
ACTIVITY_MIN_SECONDS = 15
ACTIVITY_MAX_SECONDS = 3600
BOND_STEP = 50
LOG_KEEP = 500
EVENT_KEEP = 1000
TIMELINE_KEEP = 400
EMOTION_STEP = 0.03
GACHA_COST_COINS = 25
GACHA_FREE_DAILY = 1
START_COINS = 80
ALLOWANCE_BASE = 30
ALLOWANCE_PER_LEVEL = 10

SEASON_MODES = ('auto', 'spring', 'summer', 'autumn', 'winter')
SEASONS = ('spring', 'summer', 'autumn', 'winter')
SEASON_LABELS = {'spring': '春季', 'summer': '夏季', 'autumn': '秋季', 'winter': '冬季'}
SEASON_THEME_HINTS = {'spring': '桃花青团', 'summer': '竹帘荷花',
                      'autumn': '金桂红枫', 'winter': '红泥暖炉'}

START_INVENTORY = {
    'item_seed_strawberry': 6,
    'item_seed_carrot': 6,
    'item_seed_tomato': 4,
    'item_seed_lavender': 4,
    'item_flour': 6,
    'item_butter': 6,
    'item_honey': 4,
    'item_sapling_apple': 2,
    'item_sapling_peach': 2,
    'item_sapling_cherry': 1,
}
ORCHARD_SLOT_IDS = ('orchard_slot_0', 'orchard_slot_1', 'orchard_slot_2')
LEGACY_ORCHARD_TO_SLOT = {
    'orchard_apple': 'orchard_slot_0',
    'orchard_pear': 'orchard_slot_1',
    'orchard_plum': 'orchard_slot_2',
}
ORCHARD_WATER_SPEED_MULT = 1.8
ORCHARD_WATER_DURATION_SEC = 7200.0
PANTRY_ITEMS = ('item_flour', 'item_butter', 'item_honey')
PANTRY_LOW_THRESHOLD = 2
PANTRY_REFILL_TARGET = 4

POSES = (
    'idle_down', 'idle_up', 'idle_left', 'idle_right',
    'walk_down', 'walk_up', 'walk_left', 'walk_right',
    'sleeping', 'reading', 'listening_music', 'drinking_tea', 'eating_snack',
    'typing_chat', 'lurking_phone', 'drawing_meme', 'writing_note',
    'react_happy', 'react_shy', 'react_smug', 'react_confused',
    'idle_stretch', 'craving_snack', 'reading_reply', 'pondering',
    'leave_note', 'browsing_books', 'baking', 'stargazing', 'sunning_quilt',
    'watering_plants', 'harvesting_crops', 'petting_cat', 'gazebo_tea',
    'ringing_chime', 'shaking_tree', 'sitting_rest',
    'swinging', 'warming_hands', 'peeking_telescope', 'primp_mirror',
)
EXPRESSIONS = ('常态微笑', '开心', '思考', '害羞', '得意', '困惑', '安睡')
POSE_EXPRESSION = {
    'sleeping': '安睡', 'react_happy': '开心', 'react_shy': '害羞',
    'react_smug': '得意', 'react_confused': '困惑', 'lurking_phone': '思考',
    'typing_chat': '常态微笑', 'reading': '常态微笑', 'listening_music': '常态微笑',
    'drinking_tea': '开心', 'eating_snack': '开心', 'drawing_meme': '开心',
    'writing_note': '常态微笑', 'idle_stretch': '常态微笑',
    'craving_snack': '开心', 'reading_reply': '常态微笑', 'pondering': '思考',
    'leave_note': '常态微笑', 'browsing_books': '常态微笑', 'baking': '开心',
    'stargazing': '开心', 'sunning_quilt': '常态微笑', 'watering_plants': '开心',
    'harvesting_crops': '开心', 'petting_cat': '开心', 'gazebo_tea': '开心',
    'ringing_chime': '开心', 'shaking_tree': '开心', 'sitting_rest': '常态微笑',
    'swinging': '开心', 'warming_hands': '开心',
    'peeking_telescope': '开心', 'primp_mirror': '常态微笑',
}
POSE_BUBBLE = {
    'reading': '翻到有意思的一页，先夹个书签。',
    'listening_music': '耳机里的歌正好听到喜欢的那一段。',
    'writing_note': '把刚刚冒出来的小灵感记进手账里。',
    'drawing_meme': '正在画一张新梗图，配色再改一改。',
    'drinking_tea': '手边有热饮，慢慢待一会儿。',
    'eating_snack': '小口小口吃完，再去忙别的。',
    'typing_chat': '在电脑前看看群里有没有好玩的事。',
    'lurking_phone': '先安静听着，没硬插话。',
    'sleeping': '呼……正在做甜甜的梦（休息中）',
    'idle_stretch': '伸个懒腰，再慢慢做自己的事。',
    'craving_snack': '有点想吃甜的了，先记在小纸条上。',
    'reading_reply': '读一读主人留下的回复。',
    'pondering': '正在想一件小事，先不急着说。',
    'leave_note': '把想说的话写在小纸条上。',
    'browsing_books': '书墙上的书挑一本，慢慢翻几页。',
    'baking': '烤箱里正暖乎乎地烤着点心，等一会儿就好。',
    'stargazing': '趴在二楼天窗边，看今天的星星一颗颗亮起来。',
    'sunning_quilt': '把星星被子摊开晒得蓬蓬的。',
    'watering_plants': '给院子里的花草浇一点水，叶子上都是亮晶晶的。',
    'harvesting_crops': '把成熟的作物收进篮子里啦，沉甸甸的真开心~',
    'petting_cat': '蜜柑在脚边打滚，伸手揉揉它软乎乎的脑袋。',
    'gazebo_tea': '在庭院茶桌捧着热茶，慢慢听风穿过树梢。',
    'ringing_chime': '屋檐下的小风铃叮铃作响，风都变轻啦。',
    'shaking_tree': '轻轻晃一晃树枝，叶子沙沙地响。',
    'sitting_rest': '坐在这里歇一会儿，吹吹风也挺好的。',
    'swinging': '坐在秋千上轻轻晃呀晃，风从耳边吹过去真舒服~',
    'warming_hands': '伸手烤一烤暖炉，手心一下子就热乎乎的啦~',
    'peeking_telescope': '顺着望远镜往夜空看，好像找到一颗特别亮的星~',
    'primp_mirror': '对镜子理理今天的发卡和碎发，精神满满~',
}
POSE_LABELS = {
    'reading': '看书', 'listening_music': '听歌', 'drinking_tea': '喝茶',
    'eating_snack': '吃点心', 'typing_chat': '用电脑', 'lurking_phone': '看手机',
    'drawing_meme': '画梗图', 'writing_note': '写手账', 'sleeping': '睡觉',
    'idle_stretch': '伸懒腰', 'craving_snack': '想吃甜的', 'reading_reply': '读回复',
    'pondering': '想事情', 'leave_note': '留纸条', 'idle_down': '待着',
    'idle_up': '待着', 'idle_left': '待着', 'idle_right': '待着',
    'browsing_books': '翻书', 'baking': '烤点心', 'stargazing': '看星星',
    'sunning_quilt': '晒被子', 'watering_plants': '浇水', 'harvesting_crops': '收获',
    'petting_cat': '陪蜜柑玩', 'gazebo_tea': '在院子喝茶', 'ringing_chime': '听风铃',
    'shaking_tree': '摇果树', 'sitting_rest': '坐着歇会儿', 'swinging': '荡秋千',
    'warming_hands': '烘手取暖', 'peeking_telescope': '望远镜眺望', 'primp_mirror': '照镜子整理',
}
POSE_TO_GODOT_ACTION = {
    'reading': 'read',
    'browsing_books': 'read',
    'listening_music': 'read',
    'drinking_tea': 'tea',
    'eating_snack': 'eat',
    'baking': 'bake',
    'gazebo_tea': 'front_yard_tea',
    'petting_cat': 'pet',
    'stargazing': 'stargaze',
    'peeking_telescope': 'stargaze',
    'sleeping': 'sleep',
    'watering_plants': 'front_yard_garden_watch',
    'sitting_rest': 'front_yard_tea',
}

CRAVING_LINE = '诶？这就是我刚才偷偷想着的{name}……你怎么知道的呀，那我就不客气啦！'
CRAVING_BOND_MULTIPLIER = 2
INTERACT_LINES = {
    'head': ('嘿嘿，被主人摸头啦，发型都要被你揉乱咯。',
             '唔……再摸两下也可以，反正只给主人一个人摸。'),
    'hand': ('拉住啦，今天有什么好玩的事要带我一起看吗？',
             '手心暖暖的，我就知道主人这会儿在看我。'),
    'trunk': ('嗯？戳我干嘛呀，我刚刚可没在偷偷走神哦。',
              '被你抓到啦，刚刚正想事情呢。'),
}
INTERACT_POSE = {'head': ('react_shy', '害羞'),
                 'hand': ('react_happy', '开心'),
                 'trunk': ('react_smug', '得意')}
INTERACT_COOLDOWN_LINE = '刚刚才互动过啦，让我缓一小口气嘛。'
FULL_SNACK_LINE = '肚子已经圆滚滚啦，再吃就装不下咯，等会儿再吃嘛。'
FULL_DRINK_LINE = '已经喝得饱饱的啦，等我缓一缓，再陪你喝茶好不好？'
GIFT_QUOTA_LINE = '今天收到的投喂礼物已经满满当当啦（每日最多 10 次），再收就放不下咯，明天再送好不好~'
SLEEP_FEED_LINE = '星糖已经睡着啦，{actor}送的{name}先悄悄放在床头柜上，等她醒来再慢慢享用~'
NEED_LINE = '肚子有点小空，想吃点甜的或者喝杯热茶啦~'
IDLE_LINE = '在自己的小屋里安静待一会儿。'

DEFAULT_DECORS = (
    dict(slot_id='wall_poster_slot', title='今日群日报画框',
         preview_text='点击查看最近生成的群日报海报'),
    dict(slot_id='easel_meme_slot', title='星糖的梗图画架',
         preview_text='记录星糖亲手制作的新梗图'),
    dict(slot_id='desk_notebook_slot', title='星糖的手账本',
         preview_text='记录星糖自己的决定与长期记忆'),
)
MOOD_VALENCE = {'开心': 0.9, '关注': 0.65, '低落': 0.15, '烦躁': 0.1, '平静': 0.5}
STAGE_ID_RE = re.compile(r'[A-Za-z0-9_-]{8,64}')


class WorldError(ValueError):
    def __init__(self, code, message, *, status=400):
        super().__init__(message)
        self.code, self.status = code, status


def _load_manifest_data() -> dict:
    here = Path(__file__).resolve()
    candidates = [
        here.parents[3] / 'shared' / 'world_manifest.json',
        here.parent / 'world_manifest.json',
    ]
    for path in candidates:
        if path.is_file():
            return json.loads(path.read_text(encoding='utf-8'))
    raise FileNotFoundError('world_manifest.json not found in shared/ or chatlocal/world/')


MANIFEST = _load_manifest_data()
LEGACY_ZONE_MAP: dict[str, str] = dict(MANIFEST.get('legacy_zone_aliases') or {})

ZONES: dict[str, dict] = {}
for _z in MANIFEST.get('zones', []):
    zid = _z['id']
    portals = []
    for _p in _z.get('portals', []):
        portals.append({
            'portal_id': _p['portal_id'],
            'legacy_ids': list(_p.get('legacy_ids') or []),
            'from_zone': zid,
            'tile': list(_p.get('tile') or [8, 6]),
            'target_zone': _p.get('target_zone') or _p.get('target_scene'),
            'target_tile': list(_p.get('target_tile') or [8, 6]),
            'label': _p.get('label', ''),
            'unlocked': bool(_p.get('unlocked', True)),
        })
    ZONES[zid] = {
        'zone_id': zid,
        'id': zid,
        'name': _z.get('name', zid),
        'title': _z.get('title', _z.get('name', zid)),
        'is_outdoor': bool(_z.get('is_outdoor', False)),
        'is_town': bool(_z.get('is_town', False)),
        'width_tiles': int(_z.get('width_tiles', 16)),
        'height_tiles': int(_z.get('height_tiles', 12)),
        'tile_size': int(_z.get('tile_size', 32)),
        'spawn_tile': list(_z.get('spawn_tile') or [8, 6]),
        'scene_path': str(_z.get('scene_path') or ''),
        'anchors': {k: dict(v) for k, v in (_z.get('anchors') or {}).items()},
        'portals': portals,
    }

ZONE_ORDER = tuple(ZONES.keys())
HOME_ZONES = tuple(zid for zid, z in ZONES.items() if not z['is_town'])
TOWN_ZONES = tuple(zid for zid, z in ZONES.items() if z['is_town'])
ACTIVE_ZONES = ZONE_ORDER
OUTDOOR_ZONES = frozenset(zid for zid, z in ZONES.items() if z['is_outdoor'])

ALL_ITEMS: dict[str, dict] = {}
WORLD_ITEMS: dict[str, dict] = {}
for _item in MANIFEST.get('items', []):
    iid = _item['id']
    entry = dict(_item)
    entry['item_id'] = iid
    ALL_ITEMS[iid] = entry
    if 'satiety' in entry and 'hydration' in entry:
        feed_cat = entry.get('feed_category') or (
            'drink' if entry.get('category') == 'drink' else 'snack'
        )
        WORLD_ITEMS[iid] = {
            'item_id': iid,
            'name': entry['name'],
            'category': feed_cat,
            'raw_category': entry.get('category', feed_cat),
            'satiety': float(entry.get('satiety', 15)),
            'hydration': float(entry.get('hydration', 0)),
            'mood_boost': float(entry.get('mood_boost', 0.08)),
            'energy_boost': float(entry.get('energy_boost', 0.08)),
            'bond_exp': int(entry.get('bond_exp', 5)),
            'pose': entry.get('pose', 'eating_snack'),
            'anchor_id': entry.get('anchor_id', 'tea_bar'),
            'line': entry.get('line', '好香呀，我这就慢慢品尝~'),
        }

CROPS: dict[str, dict] = {c['id']: dict(c) for c in MANIFEST.get('crops', [])}
ORCHARD_TREE_IDS: tuple[str, ...] = tuple(
    c['id'] for c in MANIFEST.get('crops', []) if c.get('plot_type') == 'orchard_tree'
)
RECIPES: dict[str, dict] = {r['id']: dict(r) for r in MANIFEST.get('recipes', [])}
ACTIVITIES: dict[str, dict] = {a['id']: dict(a) for a in MANIFEST.get('activities', [])}
SHOPS: dict[str, dict] = {s['id']: dict(s) for s in MANIFEST.get('shops', [])}
NPCS: dict[str, dict] = {n['id']: dict(n) for n in MANIFEST.get('npcs', [])}
GACHA_PRIZES: tuple[str, ...] = tuple(MANIFEST.get('gacha_prizes') or ())
DAILY_EVENTS: dict[str, dict] = {
    str(k): dict(v) for k, v in (MANIFEST.get('daily_events') or {}).items()
    if isinstance(v, dict)
}
MAILBOX_CONFIG: dict = dict(DAILY_EVENTS.get('front_yard_mailbox') or {})
MAILBOX_NOTES: tuple[dict, ...] = tuple(
    dict(n) for n in (MAILBOX_CONFIG.get('notes') or []) if isinstance(n, dict) and n.get('id')
)
_OUTFITS_BLOCK = MANIFEST.get('outfits') if isinstance(MANIFEST.get('outfits'), dict) else {}
OUTFIT_COLORS: dict[str, dict] = {
    str(c['id']): dict(c) for c in (_OUTFITS_BLOCK.get('colors') or [])
    if isinstance(c, dict) and c.get('id')
}
OUTFIT_ACCESSORIES: dict[str, dict] = {
    str(a['id']): dict(a) for a in (_OUTFITS_BLOCK.get('accessories') or [])
    if isinstance(a, dict) and a.get('id')
}
DEFAULT_OUTFIT_COLOR: str = str(_OUTFITS_BLOCK.get('default_color') or 'caramel_classic')
DEFAULT_OUTFIT_ACCESSORY: str = str(_OUTFITS_BLOCK.get('default_accessory') or 'acc_star_candy_clip')


def normalize_outfit(color_id: str | None, accessory_id: str | None) -> tuple[str, str]:
    c = str(color_id or '').strip()
    a = str(accessory_id or '').strip()
    if c not in OUTFIT_COLORS:
        c = DEFAULT_OUTFIT_COLOR
    if a not in OUTFIT_ACCESSORIES:
        a = DEFAULT_OUTFIT_ACCESSORY
    return c, a


def describe_outfit_brief(color_id: str | None, accessory_id: str | None) -> str:
    c, a = normalize_outfit(color_id, accessory_id)
    c_spec = OUTFIT_COLORS.get(c) or {}
    a_spec = OUTFIT_ACCESSORIES.get(a) or {}
    c_label = str(c_spec.get('chat_label') or c_spec.get('name') or c)
    a_label = str(a_spec.get('chat_label') or '')
    if a == 'none' or not a_label:
        return c_label
    return f'{c_label}配{a_label}'

_ITEM_KEYWORD_MAP = (
    (('可可', '巧克力', 'cocoa'), 'hot_cocoa'),
    (('桂花',), 'osmanthus_tea'),
    (('薰衣草花茶', '薰衣草茶'), 'item_dish_lavender_tea'),
    (('奶茶', '红茶', '乌龙', '绿茶', '花茶', '茶饮', 'tea'), 'black_tea'),
    (('柠檬', '气泡', '汽水', '可乐', '雪碧', '果汁', '冰水', '白开水', 'lemon'), 'lemon_water'),
    (('咖啡', '拿铁', '美式', '摩卡', 'coffee'), 'coffee'),
    (('草莓派', '草莓馅饼', 'pie'), 'strawberry_pie'),
    (('蜂蜜烤梨派', '烤梨派', '梨派', 'pear_pie'), 'item_dish_pear_pie'),
    (('紫李果酱挞', '紫李挞', '果酱挞', '李子挞', 'plum_tart'), 'item_dish_plum_tart'),
    (('蜜桃奶油塔', '水蜜桃塔', '蜜桃塔', 'peach_tart'), 'item_dish_peach_tart'),
    (('樱桃果酱派', '樱桃派', 'cherry_pie'), 'item_dish_cherry_pie'),
    (('香橙蜂蜜茶', '香橙茶', '金桔茶', 'orange_tea'), 'item_dish_orange_tea'),
    (('金蜜梨', '雪梨', '鸭梨', '梨子', 'pear'), 'item_pear'),
    (('暮星紫李', '紫李', '李子', 'plum'), 'item_plum'),
    (('暮园红苹果', '红苹果', '苹果', 'apple'), 'item_apple'),
    (('水蜜桃', '蜜桃', '桃子', 'peach'), 'item_peach'),
    (('星露樱桃', '樱桃', '车厘子', 'cherry'), 'item_cherry'),
    (('金桔香橙', '香橙', '橙子', '金桔', 'orange'), 'item_orange'),
    (('番茄浓汤', '番茄汤'), 'item_dish_tomato_soup'),
    (('胡萝卜小蛋糕', '胡萝卜蛋糕'), 'item_dish_carrot_cake'),
    (('现摘草莓', '鲜草莓', '新鲜草莓', '摘草莓'), 'fresh_strawberry'),
    (('草莓曲奇',), 'item_dish_strawberry_cookie'),
    (('草莓', '蛋糕', '奶油', '慕斯', 'cake'), 'strawberry_cake'),
    (('星糖', '流心糖', '糖果', '奶糖', 'candy'), 'star_candy'),
    (('曲奇', '黄油曲奇', '饼干'), 'star_cookie'),
    (('马卡龙', '泡芙', '甜甜圈', '面包', 'macaron'), 'macaron'),
    (('布丁', '果冻', '酸奶', '冰淇淋', '雪糕', 'pudding'), 'pudding'),
)
_DRINK_HINTS = ('喝', '饮', '水', '茶', '奶', '汁', '酒', '汤', '露', '冰沙', '可乐', '汽水', '苏打')


def normalize_zone_id(zone_id: str, fallback: str = DEFAULT_ZONE) -> str:
    """Normalize Godot or legacy Fabula zone IDs into canonical Godot names."""
    key = str(zone_id or '').strip()
    if not key:
        return fallback
    key = LEGACY_ZONE_MAP.get(key, key)
    return key if key in ZONES else fallback


def resolve_world_item(hint: str) -> str:
    """Map free-form food/drink text to a WORLD_ITEMS key; unknown items become gift_snack/gift_drink."""
    text = str(hint or '').strip()
    if text in WORLD_ITEMS:
        return text
    lower = text.lower()
    for item_id, item in WORLD_ITEMS.items():
        if item_id in ('gift_snack', 'gift_drink'):
            continue
        if item['name'] == text or (item['name'] in text):
            return item_id
    for keywords, item_id in _ITEM_KEYWORD_MAP:
        if any(word in lower for word in keywords):
            return item_id
    for item_id, item in WORLD_ITEMS.items():
        if item_id in ('gift_snack', 'gift_drink'):
            continue
        if text and len(text) >= 2 and text in item['name']:
            return item_id
    if any(word in lower for word in _DRINK_HINTS):
        return 'gift_drink'
    return 'gift_snack'


def effective_hours(start: float, end: float) -> float:
    """Hours weighted by the Beijing night factor, integrating across days."""
    start, end = float(start), float(end)
    if end <= start:
        return 0.0
    total = 0.0
    cursor = start
    for _ in range(10000):
        if cursor >= end:
            break
        local = datetime.fromtimestamp(cursor, TZ_SHANGHAI)
        if 0 <= local.hour < 7:
            boundary = local.replace(hour=7, minute=0, second=0, microsecond=0)
            factor = SLEEP_DECAY_FACTOR
        else:
            boundary = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            factor = 1.0
        stop = min(end, boundary.timestamp())
        if stop <= cursor:
            break
        total += (stop - cursor) / 3600.0 * factor
        cursor = stop
    return total


def lighting_phase(hour: int) -> str:
    if 7 <= hour < 12:
        return 'morning'
    if 12 <= hour < 17:
        return 'afternoon'
    if 17 <= hour < 21:
        return 'evening'
    if 21 <= hour < 24:
        return 'night'
    return 'late_night'


def resolve_season(mode: str, now: float) -> tuple[str, str]:
    local = datetime.fromtimestamp(float(now), TZ_SHANGHAI)
    month = local.month
    if month in (3, 4, 5):
        auto = 'spring'
    elif month in (6, 7, 8):
        auto = 'summer'
    elif month in (9, 10, 11):
        auto = 'autumn'
    else:
        auto = 'winter'
    chosen = str(mode or 'auto')
    season = chosen if chosen in SEASONS else auto
    return season, auto


def moon_phase(timestamp: float) -> dict:
    days = (timestamp - 946728000) / 86400
    centuries = days / 36525
    solar_anomaly = math.radians(357.528 + 0.9856003 * days)
    sun = (280.460 + 0.9856474 * days + 1.915 * math.sin(solar_anomaly)
           + 0.020 * math.sin(2 * solar_anomaly))
    moon = 218.32 + 481267.833 * centuries
    for amplitude, origin, speed in (
        (6.29, 134.9, 477198.85), (-1.27, 259.2, -413335.38),
        (0.66, 235.7, 890534.23), (0.21, 269.9, 954397.70),
        (-0.19, 357.5, 35999.05), (-0.11, 186.6, 966404.05),
    ):
        moon += amplitude * math.sin(math.radians(origin + speed * centuries))
    fraction = ((moon - sun) % 360) / 360
    labels = ('新月', '娥眉月', '上弦月', '盈凸月', '满月', '亏凸月', '下弦月', '残月')
    return dict(cycle_fraction=round(fraction, 6) % 1,
                illumination=round((1 - math.cos(math.tau * fraction)) / 2, 4),
                label=labels[int(fraction * len(labels) + 0.5) % len(labels)])


def bond_info(value) -> dict:
    exp = max(0, int(value or 0))
    level = 1 + exp // BOND_STEP
    return dict(bond_exp=exp, bond_level=level, bond_next_exp=level * BOND_STEP)


def pick_line(pool, seed) -> str:
    digest = hashlib.sha256(str(seed).encode('utf-8')).digest()
    return pool[digest[0] % len(pool)]


def day_key_for(now: float) -> str:
    return datetime.fromtimestamp(float(now), TZ_SHANGHAI).date().isoformat()


def slot_start(now: float):
    day_key, slot, local = day_slot(now)
    day = datetime.strptime(day_key, '%Y-%m-%d').date()
    start_hour = SLOTS[slot][2]
    start = datetime.combine(day, dtime(hour=start_hour), tzinfo=TZ_SHANGHAI).timestamp()
    return day_key, slot, local, start
