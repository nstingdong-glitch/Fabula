"""Deterministic 2D world state for the Fabula character.

Every read, movement and stat change here is local SQLite plus rule
derivation: polling the room never calls a model.  Only an explicit
``local_only=false`` interaction may ask the existing stage budget gate for
one bounded inference; every refusal falls back to a local line with zero
tokens.  Zone data is a registry so more maps can be added without changing
the tables or the HTTP contract.
"""
import hashlib
import json
import logging
import math
import os
import random
import re
import sqlite3
import threading
import tempfile
import time
from datetime import datetime, time as dtime, timedelta
from urllib.parse import urlencode

from . import config as config_module
from .life_schedule import SLOTS, TZ_SHANGHAI, day_slot, safe_text

CONTRACT_VERSION = '1.0'
DEFAULT_ZONE = 'room_home_01'
DEFAULT_PERSONA = 'custom'
DEFAULT_NAME = '星糖'

SATIETY_DECAY_PER_HOUR = 4.5
HYDRATION_DECAY_PER_HOUR = 6.0
STAT_FLOOR = 15.0
STAT_CEILING = 100.0
SLEEP_DECAY_FACTOR = .5
SELF_CARE_THRESHOLD = 50.0
SELF_CARE_RESTORE = 20.0
SELF_CARE_PREFIX = '星糖自己'
FEED_FULL = 98.0
FEED_SECONDS = 25.0
INTERACT_SECONDS = 15.0
INTERACT_COOLDOWN = 2.0
INTERACT_BOND = 3
PORTAL_SECONDS = 90.0
ACTIVITY_MIN_SECONDS = 15
ACTIVITY_MAX_SECONDS = 1800
BOND_STEP = 50
LOG_KEEP = 500

CAT_DEFAULT_NAME = '小团子'
CAT_PET_COOLDOWN = 3.0
CAT_HAPPY_SECONDS = 20.0
STRAWBERRY_GROW_SECONDS = 600.0
STRAWBERRY_STOCK_MAX = 9
OSMANTHUS_COOLDOWN = 60.0
OSMANTHUS_STOCK_MAX = 9
QUILT_MIN_SECONDS = 60.0
QUILT_FRESH_SECONDS = 24 * 3600
OVEN_BAKE_SECONDS = 45.0
BOOK_PAGE_SECONDS = 60.0
BOOK_TITLES = ('屋檐下的风铃集', '星糖烘焙手记', '小猫观察日记', '晴天喝茶指南')
DEFAULT_BOOK = BOOK_TITLES[0]
ZONE_ORDER = ('room_home_01', 'room_2f_01', 'rooftop_01', 'basement_01',
              'courtyard_01', 'backyard_01')
OUTDOOR_ANCHORS = ('quilt_rack', 'yard_tea_table', 'cat_lawn', 'osmanthus_tree',
                   'strawberry_patch', 'wind_chime', 'garden_swing', 'winter_snowman',
                   'rooftop_tea_stand', 'telescope', 'rooftop_bench')
BACKYARD_OUTDOOR_ANCHORS = ('farm_well', 'farm_patch_center', 'orchard_trees', 'beehives',
                            'tool_shed', 'compost_bin')
FACILITY_ACTIONS = frozenset((
    'pet_cat', 'water_strawberries', 'harvest_strawberries', 'shake_osmanthus',
    'sun_quilt', 'collect_quilt', 'bake_start', 'bake_collect', 'pick_book',
    'ring_windchime', 'yard_tea',
    'play_music', 'spin_gacha', 'toggle_seasonal_1f', 'toggle_lamp_2f',
    'check_mirror', 'ride_swing', 'play_cat_tree', 'watch_lotus_jar',
    'pat_snowman', 'use_telescope', 'rooftop_tea', 'check_wind_vane',
))

FACILITY_TARGETS = {
    'pet_cat': ('courtyard_01', 'cat_lawn'),
    'water_strawberries': ('courtyard_01', 'strawberry_patch'),
    'harvest_strawberries': ('courtyard_01', 'strawberry_patch'),
    'shake_osmanthus': ('courtyard_01', 'osmanthus_tree'),
    'sun_quilt': ('rooftop_01', 'quilt_rack'),
    'collect_quilt': ('rooftop_01', 'quilt_rack'),
    'bake_start': (DEFAULT_ZONE, 'kitchen_oven'),
    'bake_collect': (DEFAULT_ZONE, 'kitchen_oven'),
    'pick_book': (DEFAULT_ZONE, 'bookshelf'),
    'ring_windchime': ('courtyard_01', 'wind_chime'),
    'play_music': (DEFAULT_ZONE, 'gramophone'),
    'spin_gacha': (DEFAULT_ZONE, 'gacha_machine'),
    'toggle_seasonal_1f': (DEFAULT_ZONE, 'seasonal_comfort_1f'),
    'toggle_lamp_2f': ('room_2f_01', 'bedside_lamp'),
    'check_mirror': ('room_2f_01', 'vanity_mirror'),
    'ride_swing': ('courtyard_01', 'garden_swing'),
    'play_cat_tree': ('courtyard_01', 'cat_tree'),
    'watch_lotus_jar': ('courtyard_01', 'lotus_jar'),
    'pat_snowman': ('courtyard_01', 'winter_snowman'),
    'use_telescope': ('rooftop_01', 'telescope'),
    'rooftop_tea': ('rooftop_01', 'rooftop_tea_stand'),
    'check_wind_vane': ('rooftop_01', 'wind_vane'),
}

SEASON_MODES = ('auto', 'spring', 'summer', 'autumn', 'winter')
SEASONS = ('spring', 'summer', 'autumn', 'winter')
SEASON_LABELS = {'spring': '春季', 'summer': '夏季', 'autumn': '秋季', 'winter': '冬季'}
SEASON_THEME_HINTS = {'spring': '桃花青团', 'summer': '竹帘荷花',
                      'autumn': '金桂红枫', 'winter': '红泥暖炉'}
GACHA_PRIZES = (
    '桃花酥书签', '金桂玻璃瓶', '小团子橡皮擦', '糖葫芦发绳',
    '荷花小瓷碟', '红枫叶书夹', '星星糖纸', '暖炉小火柴',
    '小风铃挂饰', '青团抱枕扣', '月光玻璃珠', '草莓玻璃弹珠',
)
GACHA_FREE_DAILY = 2
GACHA_KEEP = 30

# ---- V8 庄园农耕与城池建造沙盒 ------------------------------------------
BASEMENT_ZONE = 'basement_01'
BACKYARD_ZONE = 'backyard_01'
BACKYARD_PLOT_COUNT = 24
# Row-major slot geometry in world-map-backyard01.json.
BACKYARD_PLOT_TILES = tuple((7 + slot % 6, 6 + slot // 6)
                            for slot in range(BACKYARD_PLOT_COUNT))
BASEMENT_CAPACITY = 200
BASEMENT_CAPACITY_MAX = 1000
SEED_ITEMS = ('seed_strawberry', 'seed_wheat', 'seed_blueberry', 'seed_pumpkin')
RAW_ITEMS = ('raw_strawberry', 'raw_wheat', 'raw_blueberry', 'raw_pumpkin',
             'raw_honey', 'raw_herb', 'fresh_milk', 'flour_bag')
PASTRY_ITEMS = ('star_cookie', 'strawberry_pie', 'honey_pancake',
                'blueberry_tart', 'osmanthus_roll', 'royal_tea_box')
FERMENTED_ITEMS = ('fermented_jam', 'alpine_cheese', 'osmanthus_wine')
CROP_RACK_ITEMS = SEED_ITEMS + ('raw_strawberry', 'raw_wheat', 'raw_blueberry',
                                'raw_pumpkin', 'raw_honey', 'raw_herb')
PANTRY_RACK_ITEMS = ('flour_bag', 'fresh_milk', 'raw_herb', 'raw_honey') + FERMENTED_ITEMS
PASTRY_RACK_ITEMS = PASTRY_ITEMS

HOMESTEAD_ITEM_NAMES = {
    'seed_strawberry': '草莓种子',
    'seed_wheat': '金麦种子',
    'seed_blueberry': '蓝莓种子',
    'seed_pumpkin': '南瓜种子',
    'raw_strawberry': '鲜草莓',
    'raw_wheat': '金麦穗',
    'raw_blueberry': '高山蓝莓',
    'raw_pumpkin': '蜜糖南瓜',
    'raw_honey': '百花蜂蜜',
    'raw_herb': '花园香草',
    'fresh_milk': '温鲜奶',
    'flour_bag': '精磨面粉',
    'fermented_jam': '陈年莓果酱',
    'alpine_cheese': '香草芝士',
    'osmanthus_wine': '桂花蜜酿',
    'star_cookie': '星星黄油曲奇',
    'strawberry_pie': '现烤草莓派',
    'honey_pancake': '金麦蜂蜜松饼',
    'blueberry_tart': '蓝莓芝士挞',
    'osmanthus_roll': '桂花奶油卷',
    'royal_tea_box': '午后三层甜点礼盒',
}

HOMESTEAD_TREAT_STATS = {
    'star_cookie': dict(name='星星黄油曲奇', category='snack', satiety=20, hydration=0,
                        comfort=8, bond_exp=7, pose='eating_snack', anchor_id='tea_bar',
                        line='自己后院麦粉烤出来的星星曲奇，咬一口酥得掉渣~'),
    'strawberry_pie': dict(name='现烤草莓派', category='snack', satiety=26, hydration=4,
                           comfort=10, bond_exp=9, pose='eating_snack', anchor_id='tea_bar',
                           line='后院刚摘的草莓烤成热派，酸酸甜甜超幸福~'),
    'honey_pancake': dict(name='金麦蜂蜜松饼', category='snack', satiety=28, hydration=4,
                          comfort=10, bond_exp=9, pose='eating_snack', anchor_id='tea_bar',
                          line='淋满蜂箱新取的百花蜜，松饼软乎乎地化在嘴里~'),
    'blueberry_tart': dict(name='蓝莓芝士挞', category='snack', satiety=24, hydration=4,
                           comfort=12, bond_exp=11, pose='eating_snack', anchor_id='tea_bar',
                           line='地下室熟成的芝士配上冰凉蓝莓，一口气能吃两个~'),
    'osmanthus_roll': dict(name='桂花奶油卷', category='snack', satiety=26, hydration=6,
                           comfort=12, bond_exp=11, pose='eating_snack', anchor_id='tea_bar',
                           line='揉进桂花蜜酿的奶油卷，软棉棉的还带着桂花香~'),
    'royal_tea_box': dict(name='午后三层甜点礼盒', category='snack', satiety=36, hydration=16,
                          comfort=16, bond_exp=15, pose='drinking_tea', anchor_id='tea_bar',
                          line='把一整套甜点礼盒和热茶搬上桌，今天要和主人慢慢享用下午茶~'),
    'fermented_jam': dict(name='陈年莓果酱', category='snack', satiety=18, hydration=10,
                          comfort=9, bond_exp=8, pose='eating_snack', anchor_id='tea_bar',
                          line='用小银勺舀一勺地窖草莓酱，甜味一下在舌尖炸开~'),
    'alpine_cheese': dict(name='香草芝士', category='snack', satiety=24, hydration=0,
                          comfort=9, bond_exp=8, pose='eating_snack', anchor_id='tea_bar',
                          line='切了一小块陈年香草芝士，奶香味越嚼越浓~'),
    'osmanthus_wine': dict(name='桂花蜜酿', category='drink', satiety=6, hydration=32,
                           comfort=12, bond_exp=10, pose='drinking_tea', anchor_id='tea_bar',
                           line='倒一小杯温润的桂花蜜饮，甜甜暖暖的真惬意~'),
    'raw_strawberry': dict(name='鲜草莓', category='snack', satiety=12, hydration=10,
                           comfort=6, bond_exp=5, pose='eating_snack', anchor_id='tea_bar',
                           line='洗了一把刚收的鲜草莓，水灵灵的清甜又多汁~'),
    'raw_blueberry': dict(name='高山蓝莓', category='snack', satiety=12, hydration=10,
                          comfort=6, bond_exp=5, pose='eating_snack', anchor_id='tea_bar',
                          line='一颗接一颗往嘴里扔冰凉蓝莓，眼睛都亮起来啦~'),
    'raw_honey': dict(name='百花蜂蜜', category='drink', satiety=10, hydration=22,
                      comfort=8, bond_exp=6, pose='drinking_tea', anchor_id='tea_bar',
                      line='冲了一杯温温的蜂蜜水，嗓子和小肚子都暖暖的~'),
}

BACKYARD_CROPS = {
    'strawberry': dict(
        crop_id='strawberry', name='四季甜草莓', seed_id='seed_strawberry',
        grow_seconds=120, stages=3,
        yields={'raw_strawberry': 3}, stage_labels=('种子', '嫩苗', '开花', '熟透'),
        desc='四季都能结果的甜草莓，成熟后能直接烤草莓派、喂小星糖或酿果酱。'),
    'wheat': dict(
        crop_id='wheat', name='金黄香麦', seed_id='seed_wheat',
        grow_seconds=90, stages=3,
        yields={'raw_wheat': 4}, stage_labels=('种子', '嫩苗', '抽穗', '金黄成熟'),
        desc='松软的金麦穗，烤曲奇、做松饼、酿蜜饮都少不了它。'),
    'blueberry': dict(
        crop_id='blueberry', name='高山蓝莓', seed_id='seed_blueberry',
        grow_seconds=150, stages=3,
        yields={'raw_blueberry': 3}, stage_labels=('种子', '嫩苗', '开花', '熟透'),
        desc='带着冷冽果香的小蓝莓，和香草芝士最搭，也能直接当茶点吃。'),
    'pumpkin': dict(
        crop_id='pumpkin', name='蜜糖金南瓜', seed_id='seed_pumpkin',
        grow_seconds=180, stages=3,
        yields={'raw_pumpkin': 2}, stage_labels=('种子', '嫩苗', '开花', '金黄熟透'),
        desc='沉甸甸的蜜糖南瓜，成熟后抱着抱不动，收进地窖格外有成就感。'),
}

BASEMENT_DEFAULT_INVENTORY = {
    'seed_strawberry': 4, 'seed_wheat': 4, 'seed_blueberry': 2, 'seed_pumpkin': 2,
    'raw_strawberry': 3, 'raw_wheat': 4, 'raw_honey': 2,
    'raw_herb': 2, 'fresh_milk': 2, 'flour_bag': 2, 'star_cookie': 2,
}

FERMENT_RECIPES = {
    'fermented_jam': dict(
        recipe_id='fermented_jam', name='陈年莓果酱', duration_sec=180,
        input_options=({'raw_strawberry': 2}, {'raw_blueberry': 2}),
        outputs={'fermented_jam': 2},
        line='把莓果装进橡木桶慢慢发酵，空气里都是酸甜的香气~'),
    'alpine_cheese': dict(
        recipe_id='alpine_cheese', name='香草芝士', duration_sec=200,
        input_options=({'fresh_milk': 1, 'raw_herb': 1}, {'raw_wheat': 2, 'raw_honey': 1}),
        outputs={'alpine_cheese': 2},
        line='鲜奶和花园香草在芝士架上慢慢凝成金黄的一大块~'),
    'osmanthus_wine': dict(
        recipe_id='osmanthus_wine', name='桂花蜜酿', duration_sec=240,
        input_options=({'raw_honey': 2, 'raw_wheat': 2},),
        outputs={'osmanthus_wine': 2},
        line='蜂蜜和金麦装进陶坛，桂花香会随着时间一点点变浓~'),
}

CRAFT_RECIPES = {
    'star_cookie': dict(
        recipe_id='star_cookie', name='星星黄油曲奇', duration_sec=0,
        input_options=({'raw_wheat': 1}, {'flour_bag': 1}),
        outputs={'star_cookie': 2},
        line='星星曲奇刚出炉，黄油香在厨房里转圈圈~'),
    'strawberry_pie': dict(
        recipe_id='strawberry_pie', name='现烤草莓派', duration_sec=0,
        input_options=({'raw_strawberry': 2, 'raw_wheat': 1},),
        outputs={'strawberry_pie': 2},
        line='现烤草莓派鼓鼓的，酸甜果香一下飘满整层~'),
    'honey_pancake': dict(
        recipe_id='honey_pancake', name='金麦蜂蜜松饼', duration_sec=0,
        input_options=({'raw_wheat': 2, 'raw_honey': 1},),
        outputs={'honey_pancake': 2},
        line='蜂蜜顺着松饼边慢慢流下来，看着就软乎乎的~'),
    'blueberry_tart': dict(
        recipe_id='blueberry_tart', name='蓝莓芝士挞', duration_sec=0,
        input_options=({'raw_blueberry': 2, 'alpine_cheese': 1},),
        outputs={'blueberry_tart': 2},
        line='蓝莓芝士挞出炉啦，冷冽果香配浓浓芝士~'),
    'osmanthus_roll': dict(
        recipe_id='osmanthus_roll', name='桂花奶油卷', duration_sec=0,
        input_options=({'raw_wheat': 2, 'osmanthus_wine': 1},),
        outputs={'osmanthus_roll': 1},
        line='桂花蜜酿揉进奶油卷，切开时满屋都是秋天的甜香~'),
    'royal_tea_box': dict(
        recipe_id='royal_tea_box', name='午后三层甜点礼盒', duration_sec=0,
        input_options=({'fermented_jam': 1, 'strawberry_pie': 1, 'star_cookie': 1},),
        outputs={'royal_tea_box': 1},
        line='三层甜点礼盒摆盘好，系上金桂缎带准备开一场悠闲下午茶~'),
}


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
    'harvesting_crops': '开心',
    'petting_cat': '开心', 'gazebo_tea': '开心',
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
    'sunning_quilt': '把星星被子摊在晒架上，让太阳晒得蓬蓬的。',
    'watering_plants': '给院子里的花草浇一点水，叶子上都是亮晶晶的。',
    'harvesting_crops': '把成熟的作物收进篮子里啦，沉甸甸的真开心~',
    'petting_cat': '小团子在脚边打滚，伸手揉揉它软乎乎的脑袋。',
    'gazebo_tea': '在凉亭里捧着热茶，慢慢听风穿过桂花树。',
    'ringing_chime': '屋檐下的小风铃叮铃作响，风都变轻啦。',
    'shaking_tree': '轻轻晃一晃桂花树枝，掉下好多香喷喷的小金花。',
    'sitting_rest': '坐在这里歇一会儿，吹吹风也挺好的。',
    'swinging': '坐在秋千上轻轻晃呀晃，风从耳边吹过去真舒服~',
    'warming_hands': '伸手烤一烤暖炉，手心一下子就热乎乎的啦~',
    'peeking_telescope': '顺着望远镜往远处和夜空看，好像找到一颗特别亮的星~',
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
    'sunning_quilt': '晒被子', 'watering_plants': '浇水', 'harvesting_crops': '收获', 'petting_cat': '逗小猫',
    'gazebo_tea': '在凉亭喝茶', 'ringing_chime': '摇风铃',
    'shaking_tree': '晃桂花树', 'sitting_rest': '坐着歇会儿',
    'swinging': '荡秋千', 'warming_hands': '烘手取暖',
    'peeking_telescope': '望远镜眺望', 'primp_mirror': '照镜子整理',
}
CRAVING_LINE = '诶？这就是我刚才偷偷想着的{name}……主人怎么知道的呀，那我就不客气啦！'
CRAVING_BOND_MULTIPLIER = 2
EMOTION_STEP = .03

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
FULL_DRINK_LINE = '已经喝得饱饱的啦，等我缓一缓，再陪主人喝茶好不好？'
NEED_LINE = '肚子有点小空，想吃点甜的或者喝杯热茶啦~'
IDLE_LINE = '在自己的小房间里待一会儿。'

ZONES = {
    DEFAULT_ZONE: dict(
        zone_id=DEFAULT_ZONE,
        title='星糖的一楼客厅',
        width_tiles=16,
        height_tiles=12,
        tile_size=32,
        map_asset='/ui/world-map-room01.json',
        spawn_tile=[8, 6],
        anchors={
            'bookshelf': dict(tile=[3, 3], facing='up', label='原木书墙'),
            'window_nook': dict(tile=[8, 3], facing='down', label='落地窗软垫'),
            'wall_poster_slot': dict(tile=[10, 3], facing='up', label='群日报纪念画框'),
            'tea_bar': dict(tile=[11, 3], facing='down', label='糖果茶吧台'),
            'kitchen_oven': dict(tile=[13, 3], facing='up', label='小厨房和烤箱'),
            'stairs_up': dict(tile=[12, 6], facing='right', label='上二楼木梯'),
            'computer_desk': dict(tile=[4, 8], facing='up', label='星糖的电脑桌'),
            'art_easel': dict(tile=[12, 8], facing='up', label='梗图画架'),
            'center_rug': dict(tile=[8, 6], facing='down', label='星星地毯'),
            'door_mat': dict(tile=[8, 10], facing='down', label='玄关门垫'),
            'gramophone': dict(tile=[2, 4], facing='left', label='黑胶唱片机',
                               default_pose='listening_music'),
            'cozy_sofa': dict(tile=[2, 5], facing='right', label='软木棉沙发',
                              default_pose='sitting_rest'),
            'gacha_machine': dict(tile=[13, 7], facing='right', label='糖果扭蛋机',
                                  default_pose='react_happy'),
            'seasonal_comfort_1f': dict(tile=[2, 7], facing='up', label='四季居家摆件',
                                        default_pose='warming_hands'),
        },
        portals=[
            dict(portal_id='portal_to_courtyard', from_zone=DEFAULT_ZONE,
                 tile=[8, 11], target_zone='courtyard_01', target_tile=[9, 5],
                 label='推门去小庭院', unlocked=True),
            dict(portal_id='portal_to_2f', from_zone=DEFAULT_ZONE,
                 tile=[13, 6], target_zone='room_2f_01', target_tile=[12, 6],
                 label='上二楼卧室', unlocked=True),
            dict(portal_id='portal_to_basement', from_zone=DEFAULT_ZONE,
                 tile=[2, 9], target_zone=BASEMENT_ZONE, target_tile=[3, 2],
                 label='下地下室地窖', unlocked=True),
        ],
    ),
    'room_2f_01': dict(
        zone_id='room_2f_01',
        title='星糖的二楼卧室',
        width_tiles=16,
        height_tiles=12,
        tile_size=32,
        map_asset='/ui/world-map-room02.json',
        spawn_tile=[8, 6],
        anchors={
            'bed': dict(tile=[3, 3], facing='down', label='柔软小床'),
            'skylight': dict(tile=[6, 3], facing='up', label='星空天窗'),
            'attic_corner': dict(tile=[11, 3], facing='down', label='奶白窗与毛绒角落',
                                 default_pose='sitting_rest'),
            'ladder_up': dict(tile=[4, 9], facing='left', label='屋顶木梯'),
            'center_rug': dict(tile=[8, 6], facing='down', label='星星地毯'),
            'door_mat': dict(tile=[13, 6], facing='down', label='一楼楼梯口'),
            'vanity_mirror': dict(tile=[2, 5], facing='left', label='原木梳妆镜',
                                  default_pose='primp_mirror'),
            'bedside_lamp': dict(tile=[2, 4], facing='left', label='床头暖光夜灯',
                                 default_pose='idle_left'),
            'plush_beanbag': dict(tile=[11, 9], facing='down', label='毛绒豆袋角落',
                                  default_pose='sitting_rest'),
            'telescope': dict(tile=[12, 4], facing='right', label='星空望远镜',
                              default_pose='peeking_telescope'),
        },
        portals=[
            dict(portal_id='portal_to_1f', from_zone='room_2f_01',
                 tile=[13, 6], target_zone=DEFAULT_ZONE, target_tile=[12, 6],
                 label='下楼回一楼', unlocked=True),
            dict(portal_id='portal_to_rooftop', from_zone='room_2f_01',
                 tile=[3, 9], target_zone='rooftop_01', target_tile=[11, 8],
                 label='爬木梯上屋顶', unlocked=True),
        ],
    ),
    'rooftop_01': dict(
        zone_id='rooftop_01',
        title='暖木屋顶晒台',
        width_tiles=16,
        height_tiles=12,
        tile_size=32,
        map_asset='/ui/world-map-rooftop01.json',
        spawn_tile=[8, 7],
        anchors={
            'quilt_rack': dict(tile=[8, 7], facing='up', label='星星棉被晒架'),
            'rooftop_bench': dict(tile=[5, 7], facing='left', label='暖木长凳',
                                  default_pose='sitting_rest'),
            'center_rug': dict(tile=[8, 8], facing='down', label='晒台中心'),
            'door_mat': dict(tile=[12, 8], facing='down', label='下楼木梯口'),
            'telescope': dict(tile=[3, 4], facing='left', label='露台天文望远镜',
                              default_pose='peeking_telescope'),
            'rooftop_tea_stand': dict(tile=[10, 4], facing='right', label='露台四季茶桌',
                                     default_pose='drinking_tea'),
            'wind_vane': dict(tile=[12, 4], facing='right', label='屋顶风向标',
                              default_pose='idle_right'),
        },
        portals=[
            dict(portal_id='portal_to_2f', from_zone='rooftop_01',
                 tile=[12, 8], target_zone='room_2f_01', target_tile=[4, 9],
                 label='顺着木梯回二楼', unlocked=True),
        ],
    ),
    BASEMENT_ZONE: dict(
        zone_id=BASEMENT_ZONE,
        title='地下室地窖与发酵坊',
        width_tiles=16,
        height_tiles=12,
        tile_size=32,
        map_asset='/ui/world-map-basement01.json',
        spawn_tile=[8, 6],
        anchors={
            'stairs_up': dict(tile=[3, 2], facing='up', label='上楼的木梯',
                              default_pose='idle_up'),
            'door_mat': dict(tile=[3, 2], facing='down', label='地下室门口'),
            'crop_rack': dict(tile=[6, 4], facing='up', label='种子与鲜果木架',
                              default_pose='idle_up'),
            'material_rack': dict(tile=[10, 4], facing='up', label='烘焙与罐装架',
                                  default_pose='idle_up'),
            'pastry_rack': dict(tile=[13, 4], facing='up', label='点心陈列柜',
                                default_pose='idle_up'),
            'ferment_barrels': dict(tile=[6, 8], facing='down', label='橡木发酵桶',
                                    default_pose='pondering'),
            'cheese_rack': dict(tile=[11, 8], facing='down', label='芝士熟成架',
                                default_pose='pondering'),
            'ledger': dict(tile=[3, 7], facing='left', label='地窖记账木桌',
                           default_pose='writing_note'),
            'center_rug': dict(tile=[8, 6], facing='down', label='地窖中央',
                               default_pose='idle_down'),
        },
        portals=[
            dict(portal_id='portal_basement_to_1f', from_zone=BASEMENT_ZONE,
                 tile=[3, 1], target_zone=DEFAULT_ZONE, target_tile=[2, 9],
                 label='顺着木梯回一楼', unlocked=True),
        ],
    ),
    'courtyard_01': dict(
        zone_id='courtyard_01',
        title='星糖之家与小庭院',
        width_tiles=20,
        height_tiles=15,
        tile_size=32,
        map_asset='/ui/world-map-courtyard01.json',
        spawn_tile=[9, 6],
        anchors={
            'house_sign': dict(tile=[8, 5], facing='up', label='星糖之家'),
            'wind_chime': dict(tile=[11, 4], facing='up', label='屋檐小风铃'),
            'osmanthus_tree': dict(tile=[4, 5], facing='left', label='金桂树'),
            'gazebo': dict(tile=[3, 10], facing='up', label='暖木小凉亭'),
            'yard_tea_table': dict(tile=[9, 6], facing='left', label='晴天小茶桌'),
            'cat_lawn': dict(tile=[9, 10], facing='down', label='小团子的草坪'),
            'strawberry_patch': dict(tile=[14, 9], facing='right', label='草莓种植圃'),
            'mailbox': dict(tile=[12, 5], facing='up', label='庭院木信箱',
                            default_pose='idle_up'),
            'garden_swing': dict(tile=[15, 6], facing='down', label='花园秋千',
                                 default_pose='swinging'),
            'cat_tree': dict(tile=[15, 12], facing='right', label='三层猫爬架',
                             default_pose='petting_cat'),
            'lotus_jar': dict(tile=[13, 6], facing='up', label='青花荷花缸',
                              default_pose='idle_up'),
            'winter_snowman': dict(tile=[4, 12], facing='left', label='红围巾小雪人',
                                   default_pose='warming_hands'),
            'center_rug': dict(tile=[9, 8], facing='down', label='庭院中央草坪'),
            'door_mat': dict(tile=[9, 5], facing='down', label='家门外'),
            'south_gate': dict(tile=[9, 13], facing='down', label='暖木藤蔓院门',
                               default_pose='idle_down'),
            'west_gate': dict(tile=[1, 8], facing='left', label='通往庄园后院的木门',
                              default_pose='idle_left'),
        },
        portals=[
            dict(portal_id='portal_to_room01', from_zone='courtyard_01',
                 tile=[9, 3], target_zone=DEFAULT_ZONE, target_tile=[8, 10],
                 label='推门回一楼客厅', unlocked=True),
            dict(portal_id='portal_to_backyard', from_zone='courtyard_01',
                 tile=[1, 8], target_zone=BACKYARD_ZONE, target_tile=[18, 8],
                 label='绕到后院农耕园', unlocked=True),
        ],
    ),
    BACKYARD_ZONE: dict(
        zone_id=BACKYARD_ZONE,
        title='后院·星露谷农耕园',
        width_tiles=20,
        height_tiles=15,
        tile_size=32,
        map_asset='/ui/world-map-backyard01.json',
        spawn_tile=[10, 8],
        anchors={
            'east_gate': dict(tile=[18, 8], facing='right', label='回前院的东侧木门',
                              default_pose='idle_right'),
            'door_mat': dict(tile=[18, 8], facing='down', label='后院木门'),
            'farm_well': dict(tile=[4, 4], facing='down', label='石砌手摇水井',
                              default_pose='watering_plants'),
            'tool_shed': dict(tile=[9, 4], facing='up', label='农具木棚',
                              default_pose='idle_up'),
            'farm_patch_center': dict(tile=[10, 8], facing='down', label='二十四格田垄',
                                      default_pose='watering_plants'),
            'orchard_trees': dict(tile=[4, 11], facing='right', label='四季果树',
                                  default_pose='shaking_tree'),
            'beehives': dict(tile=[15, 4], facing='left', label='三座木蜂箱',
                             default_pose='sitting_rest'),
            'compost_bin': dict(tile=[15, 11], facing='down', label='堆肥木箱',
                                default_pose='watering_plants'),
            'center_rug': dict(tile=[10, 8], facing='down', label='田埂中央',
                               default_pose='idle_down'),
        },
        portals=[
            dict(portal_id='portal_backyard_to_courtyard', from_zone=BACKYARD_ZONE,
                 tile=[19, 8], target_zone='courtyard_01', target_tile=[2, 8],
                 label='从东门回前院', unlocked=True),
        ],
    ),
}

WORLD_ITEMS = {
    'hot_cocoa': dict(item_id='hot_cocoa', name='棉花糖热可可', category='drink',
                      satiety=10, hydration=30, mood_boost=.08, energy_boost=.10, bond_exp=5,
                      pose='drinking_tea', anchor_id='tea_bar',
                      line='哇，是热可可！闻着就暖乎乎的，第一口先分你一半~'),
    'black_tea': dict(item_id='black_tea', name='蜜桃热红茶', category='drink',
                      satiety=5, hydration=35, mood_boost=.06, energy_boost=.08, bond_exp=5,
                      pose='drinking_tea', anchor_id='tea_bar',
                      line='蜜桃红茶呀，甜甜的香气刚好，我慢慢喝给你看。'),
    'lemon_water': dict(item_id='lemon_water', name='薄荷冰柠檬水', category='drink',
                        satiety=5, hydration=40, mood_boost=.06, energy_boost=.06, bond_exp=4,
                        pose='drinking_tea', anchor_id='tea_bar',
                        line='薄荷柠檬水好清爽，刚好把脑袋里的小迷糊吹散啦。'),
    'coffee': dict(item_id='coffee', name='手冲拿铁咖啡', category='drink',
                   satiety=5, hydration=25, mood_boost=.05, energy_boost=.18, bond_exp=5,
                   pose='drinking_tea', anchor_id='tea_bar',
                   line='手冲拿铁！今天也能打起精神陪主人多聊一会儿了。'),
    'strawberry_cake': dict(item_id='strawberry_cake', name='草莓奶油小蛋糕', category='snack',
                            satiety=35, hydration=-5, mood_boost=.12, energy_boost=.10, bond_exp=8,
                            pose='eating_snack', anchor_id='tea_bar',
                            line='是草莓奶油小蛋糕！还是主人最懂我，第一口先替你尝尝甜不甜~'),
    'star_candy': dict(item_id='star_candy', name='星糖专属流心糖', category='snack',
                       satiety=15, hydration=0, mood_boost=.15, energy_boost=.08, bond_exp=10,
                       pose='eating_snack', anchor_id='center_rug',
                       line='星糖专属的流心糖……我要小口小口地吃，才不辜负它。'),
    'macaron': dict(item_id='macaron', name='蓝白海盐马卡龙', category='snack',
                    satiety=25, hydration=-5, mood_boost=.10, energy_boost=.08, bond_exp=6,
                    pose='eating_snack', anchor_id='tea_bar',
                    line='蓝白海盐马卡龙，颜色好适合今天，配茶刚刚好。'),
    'pudding': dict(item_id='pudding', name='焦糖布丁', category='snack',
                    satiety=25, hydration=10, mood_boost=.09, energy_boost=.07, bond_exp=6,
                    pose='eating_snack', anchor_id='tea_bar',
                    line='焦糖布丁晃悠悠的，我先替它稳住，再稳稳吃掉。'),
    'osmanthus_tea': dict(item_id='osmanthus_tea', name='桂花乌龙热茶', category='drink',
                          satiety=5, hydration=35, mood_boost=.09, energy_boost=.07, bond_exp=6,
                          pose='gazebo_tea', anchor_id='tea_bar',
                          line='桂花乌龙热茶呀，香气先从鼻尖甜到心里，我慢慢喝给你看~'),
    'strawberry_pie': dict(item_id='strawberry_pie', name='现烤草莓派', category='snack',
                           satiety=40, hydration=-5, mood_boost=.14, energy_boost=.12, bond_exp=10,
                           pose='eating_snack', anchor_id='tea_bar',
                           line='刚出炉的草莓派！我先吹一吹，再分你一大口~'),
    'star_cookie': dict(item_id='star_cookie', name='星星黄油曲奇', category='snack',
                        satiety=20, hydration=-5, mood_boost=.10, energy_boost=.08, bond_exp=7,
                        pose='eating_snack', anchor_id='center_rug',
                        line='星星黄油曲奇酥酥的，配热茶刚刚好。'),
    'fresh_strawberry': dict(item_id='fresh_strawberry', name='庭院现摘鲜草莓', category='snack',
                             satiety=15, hydration=15, mood_boost=.11, energy_boost=.08, bond_exp=7,
                             pose='eating_snack', anchor_id='center_rug',
                             line='自己院里摘的草莓，酸酸甜甜，最新鲜啦~'),
    'item_dish_strawberry_cookie': dict(
        item_id='item_dish_strawberry_cookie', name='草莓曲奇', category='snack',
        satiety=22, hydration=-4, mood_boost=.11, energy_boost=.09, bond_exp=7,
        pose='eating_snack', anchor_id='tea_bar',
        line='刚烤好的草莓曲奇，酥得掉渣，第一块先分你~'),
    'item_dish_lavender_tea': dict(
        item_id='item_dish_lavender_tea', name='晚安薰衣草花茶', category='drink',
        satiety=5, hydration=36, mood_boost=.10, energy_boost=.10, bond_exp=7,
        pose='drinking_tea', anchor_id='tea_bar',
        line='薰衣草花茶温温的，喝下去肩膀都松啦~'),
    'item_dish_tomato_soup': dict(
        item_id='item_dish_tomato_soup', name='暮光番茄浓汤', category='snack',
        satiety=32, hydration=18, mood_boost=.09, energy_boost=.11, bond_exp=8,
        pose='eating_snack', anchor_id='tea_bar',
        line='番茄汤熬到起沙，酸酸暖暖的，喝完手心都热了~'),
    'item_dish_carrot_cake': dict(
        item_id='item_dish_carrot_cake', name='脆甜胡萝卜小蛋糕', category='snack',
        satiety=28, hydration=-3, mood_boost=.13, energy_boost=.10, bond_exp=9,
        pose='eating_snack', anchor_id='tea_bar',
        line='胡萝卜小蛋糕软乎乎的，甜得很温柔，一点也不硬~'),
}

_ITEM_KEYWORD_MAP = (
    (('可可', '巧克力', 'cocoa'), 'hot_cocoa'),
    (('桂花',), 'osmanthus_tea'),
    (('奶茶', '红茶', '乌龙', '绿茶', '花茶', '茶饮', 'tea'), 'black_tea'),
    (('柠檬', '气泡', '汽水', '可乐', '雪碧', '果汁', '冰水', '白开水', 'lemon'), 'lemon_water'),
    (('咖啡', '拿铁', '美式', '摩卡', 'coffee'), 'coffee'),
    (('草莓派', '草莓馅饼', 'pie'), 'strawberry_pie'),
    (('现摘草莓', '鲜草莓', '新鲜草莓', '摘草莓'), 'fresh_strawberry'),
    (('草莓', '蛋糕', '奶油', '慕斯', 'cake'), 'strawberry_cake'),
    (('星糖', '流心糖', '糖果', '奶糖', 'candy'), 'star_candy'),
    (('曲奇', '黄油曲奇', '饼干'), 'star_cookie'),
    (('马卡龙', '泡芙', '甜甜圈', '面包', 'macaron'), 'macaron'),
    (('布丁', '果冻', '酸奶', '冰淇淋', '雪糕', 'pudding'), 'pudding'),
)


def resolve_world_item(hint):
    """Map free-form food/drink text to the closest WORLD_ITEMS key."""
    text = str(hint or '').strip()
    if text in WORLD_ITEMS:
        return text
    lower = text.lower()
    for item_id, item in WORLD_ITEMS.items():
        if item['name'] in text or (text and text in item['name']):
            return item_id
    for keywords, item_id in _ITEM_KEYWORD_MAP:
        if any(word in lower for word in keywords):
            return item_id
    if any(word in lower for word in ('喝', '饮', '水', '茶', '奶', '汁')):
        return 'black_tea'
    return 'star_candy'

DEFAULT_DECORS = (
    dict(slot_id='wall_poster_slot', title='今日群日报画框',
         preview_text='点击查看最近生成的群日报海报'),
    dict(slot_id='easel_meme_slot', title='星糖的梗图画架',
         preview_text='记录星糖亲手制作的新梗图'),
    dict(slot_id='desk_notebook_slot', title='星糖的手账本',
         preview_text='记录星糖自己的决定与长期记忆'),
)

MOOD_VALENCE = {'开心': .9, '关注': .65, '低落': .15, '烦躁': .1, '平静': .5}
_STAGE_ID = re.compile(r'[A-Za-z0-9_-]{8,64}')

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
    zone_id TEXT NOT NULL DEFAULT 'room_home_01',
    tile_x INTEGER NOT NULL DEFAULT 8,
    tile_y INTEGER NOT NULL DEFAULT 6,
    anchor_id TEXT NOT NULL DEFAULT 'center_rug',
    pose TEXT NOT NULL DEFAULT 'idle_down',
    satiety REAL NOT NULL DEFAULT 80.0,
    hydration REAL NOT NULL DEFAULT 80.0,
    comfort REAL NOT NULL DEFAULT 90.0,
    bond_exp INTEGER NOT NULL DEFAULT 0,
    bond_level INTEGER NOT NULL DEFAULT 1,
    override_anchor TEXT NOT NULL DEFAULT '',
    override_pose TEXT NOT NULL DEFAULT '',
    override_line TEXT NOT NULL DEFAULT '',
    override_until REAL NOT NULL DEFAULT 0.0,
    override_zone TEXT NOT NULL DEFAULT '',
    last_fed_at REAL NOT NULL DEFAULT 0.0,
    last_interacted_at REAL NOT NULL DEFAULT 0.0,
    updated_at REAL NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (bot_account, persona_id)
);
CREATE TABLE IF NOT EXISTS world_home_features (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    cat_name TEXT NOT NULL DEFAULT '小团子',
    cat_mood TEXT NOT NULL DEFAULT 'rolling',
    cat_affection INTEGER NOT NULL DEFAULT 0,
    last_cat_pet_at REAL NOT NULL DEFAULT 0.0,
    strawberry_stage INTEGER NOT NULL DEFAULT 0,
    strawberry_watered_at REAL NOT NULL DEFAULT 0.0,
    strawberry_next_at REAL NOT NULL DEFAULT 0.0,
    strawberry_harvested_total INTEGER NOT NULL DEFAULT 0,
    strawberries_stock INTEGER NOT NULL DEFAULT 0,
    osmanthus_stock INTEGER NOT NULL DEFAULT 0,
    last_osmanthus_at REAL NOT NULL DEFAULT 0.0,
    quilt_sunning INTEGER NOT NULL DEFAULT 0,
    quilt_started_at REAL NOT NULL DEFAULT 0.0,
    quilt_fresh_until REAL NOT NULL DEFAULT 0.0,
    oven_item TEXT NOT NULL DEFAULT '',
    oven_ready_at REAL NOT NULL DEFAULT 0.0,
    oven_extra INTEGER NOT NULL DEFAULT 0,
    book_title TEXT NOT NULL DEFAULT '',
    book_page INTEGER NOT NULL DEFAULT 0,
    book_total_pages INTEGER NOT NULL DEFAULT 120,
    last_book_read_at REAL NOT NULL DEFAULT 0.0,
    lamp_2f_on INTEGER NOT NULL DEFAULT 1,
    fan_1f_on INTEGER NOT NULL DEFAULT 0,
    brazier_1f_on INTEGER NOT NULL DEFAULT 1,
    gacha_day_key TEXT NOT NULL DEFAULT '',
    gacha_count_today INTEGER NOT NULL DEFAULT 0,
    gacha_collection_json TEXT NOT NULL DEFAULT '[]',
    last_snowman_at REAL NOT NULL DEFAULT 0.0,
    last_swing_at REAL NOT NULL DEFAULT 0.0,
    updated_at REAL NOT NULL,
    PRIMARY KEY (bot_account, persona_id)
);
CREATE TABLE IF NOT EXISTS world_season_config (
    id INTEGER PRIMARY KEY CHECK (id=1),
    mode TEXT NOT NULL DEFAULT 'auto',
    updated_at REAL NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO world_season_config(id,mode,updated_at) VALUES(1,'auto',0);
CREATE TABLE IF NOT EXISTS world_room_decors (
    bot_account TEXT NOT NULL,
    persona_id TEXT NOT NULL,
    zone_id TEXT NOT NULL DEFAULT 'room_home_01',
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
    zone_id TEXT NOT NULL,
    action_type TEXT NOT NULL,
    summary TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_world_activity_scope
    ON world_activity_log(bot_account, persona_id, at DESC, id DESC);
'''

_FEATURE_MIGRATIONS = (
    ('lamp_2f_on', 'INTEGER NOT NULL DEFAULT 1'),
    ('fan_1f_on', 'INTEGER NOT NULL DEFAULT 0'),
    ('brazier_1f_on', 'INTEGER NOT NULL DEFAULT 1'),
    ('gacha_day_key', "TEXT NOT NULL DEFAULT ''"),
    ('gacha_count_today', 'INTEGER NOT NULL DEFAULT 0'),
    ('gacha_collection_json', "TEXT NOT NULL DEFAULT '[]'"),
    ('last_snowman_at', 'REAL NOT NULL DEFAULT 0.0'),
    ('last_swing_at', 'REAL NOT NULL DEFAULT 0.0'),
    ('coins', 'INTEGER NOT NULL DEFAULT 45'),
    ('growth_policy', "TEXT NOT NULL DEFAULT 'business'"),
    ('wisdom_exp', 'INTEGER NOT NULL DEFAULT 0'),
    ('commerce_exp', 'INTEGER NOT NULL DEFAULT 0'),
    ('craft_exp', 'INTEGER NOT NULL DEFAULT 0'),
    ('command_exp', 'INTEGER NOT NULL DEFAULT 0'),
    ('owned_properties_json', "TEXT NOT NULL DEFAULT '[]'"),
    ('unlocked_equip_json',
     'TEXT NOT NULL DEFAULT \'["tool_wooden_spoon","bag_rattan_basket","badge_millbrook_pin"]\''),
    ('equipped_json',
     'TEXT NOT NULL DEFAULT \'{"tool":"tool_wooden_spoon","bag":"bag_rattan_basket",'
     '"badge":"badge_millbrook_pin","bento":"star_cookie"}\''),
    ('pending_encounters_json', "TEXT NOT NULL DEFAULT '[]'"),
    ('visitor_log_json', "TEXT NOT NULL DEFAULT '[]'"),
    ('idle_summary_json', "TEXT NOT NULL DEFAULT '{}'"),
    ('last_town_tick_at', 'REAL NOT NULL DEFAULT 0'),
    ('food', 'INTEGER NOT NULL DEFAULT 60'),
    ('wood', 'INTEGER NOT NULL DEFAULT 30'),
    ('ore', 'INTEGER NOT NULL DEFAULT 15'),
    ('reputation', 'INTEGER NOT NULL DEFAULT 10'),
    ('town_center_level', 'INTEGER NOT NULL DEFAULT 1'),
    ('town_decree', "TEXT NOT NULL DEFAULT 'balanced'"),
    ('inventory_json', "TEXT NOT NULL DEFAULT '{}'"),
    ('backyard_plots_json', "TEXT NOT NULL DEFAULT '[]'"),
    ('ferment_slots_json', "TEXT NOT NULL DEFAULT '[]'"),
    ('town_plots_json', "TEXT NOT NULL DEFAULT '[]'"),
    ('build_queue_json', "TEXT NOT NULL DEFAULT '[]'"),
    ('talents_json', "TEXT NOT NULL DEFAULT '[]'"),
    ('tech_tree_json', "TEXT NOT NULL DEFAULT '{}'"),
    ('market_state_json', "TEXT NOT NULL DEFAULT '{}'"),
    ('campaigns_json', "TEXT NOT NULL DEFAULT '[]'"),
    ('lifetime_pastry_sold', 'INTEGER NOT NULL DEFAULT 0'),
    ('dungeons_json', "TEXT NOT NULL DEFAULT '{}'"),
    ('army_squads_json', "TEXT NOT NULL DEFAULT '{}'"),
    ('mayor_coronation_at', 'REAL NOT NULL DEFAULT 0'),
    ('mayor_outfit_unlocked', 'INTEGER NOT NULL DEFAULT 0'),
)


class WorldError(ValueError):
    def __init__(self, code, message, *, status=400):
        super().__init__(message)
        self.code, self.status = code, status


def initialize(db):
    """Create the world tables and migrate older V1–V5 databases in place."""
    db.executescript(_CREATE_SQL)
    columns = {row[1] for row in db.execute('PRAGMA table_info(world_pet_state)')}
    if 'override_zone' not in columns:
        db.execute("ALTER TABLE world_pet_state ADD COLUMN override_zone TEXT NOT NULL DEFAULT ''")
    feature_columns = {row[1] for row in db.execute('PRAGMA table_info(world_home_features)')}
    for name, ddl in _FEATURE_MIGRATIONS:
        if name not in feature_columns:
            db.execute(f'ALTER TABLE world_home_features ADD COLUMN {name} {ddl}')


def _effective_hours(start, end):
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


def _lighting_phase(hour):
    if 7 <= hour < 12:
        return 'morning'
    if 12 <= hour < 17:
        return 'afternoon'
    if 17 <= hour < 21:
        return 'evening'
    if 21 <= hour < 24:
        return 'night'
    return 'late_night'


def resolve_season(mode, now):
    """Return (effective season, real-month season) for a Beijing timestamp."""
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


def _moon_phase(timestamp):
    # NOAA NESDIS Atlas 6, Appendix B.3–B.5, low-precision ecliptic longitudes.
    # Timestamp is UTC Unix time. The phase is independent of the display timezone.
    days = (timestamp - 946728000) / 86400  # J2000.0, 2000-01-01 12:00 UTC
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


def _bond(value):
    exp = max(0, int(value or 0))
    level = 1 + exp // BOND_STEP
    return dict(bond_exp=exp, bond_level=level, bond_next_exp=level * BOND_STEP)


def _pick_line(pool, seed):
    digest = hashlib.sha256(str(seed).encode('utf-8')).digest()
    return pool[digest[0] % len(pool)]


def _load_json_list(value, limit=64):
    try:
        values = json.loads(value or '[]')
    except (TypeError, ValueError):
        return []
    if not isinstance(values, list):
        return []
    return values[:limit]


def _load_json_dict(value):
    try:
        values = json.loads(value or '{}')
    except (TypeError, ValueError):
        return {}
    return values if isinstance(values, dict) else {}


class World:
    def __init__(self, store, *, clock=time.time, access=None):
        self.store = store
        self.clock = clock
        self._access = access
        self._lock = threading.RLock()
        self._life = None
        self._emotion_layer = None
        self._emotion_boost_lock = threading.Lock()
        self._emotion_boost_at = {}

    # ---- shared helpers -------------------------------------------------
    @property
    def life(self):
        if self._life is None:
            from .life import Life
            self._life = Life(self.store, clock=self.clock)
        return self._life

    def _now(self, now):
        return float(self.clock() if now is None else now)

    @staticmethod
    def _scope(account, persona_id):
        return str(account or '')[:64], str(persona_id or DEFAULT_PERSONA)[:160]

    def godot_scope(self, account, persona_id):
        key = ':'.join(self._scope(account, persona_id)).encode('utf-8')
        return hashlib.sha256(key).hexdigest()[:16]

    def get_godot_save(self, account, persona_id):
        scope = self._scope(account, persona_id)
        with self.store.connect() as db:
            row = db.execute('SELECT * FROM world_godot_saves WHERE bot_account=? AND persona_id=?',
                             scope).fetchone()
        return dict(exists=bool(row), schema_version=row['schema_version'] if row else '1.0',
                    revision=row['revision'] if row else 0, updated_at=row['updated_at'] if row else 0,
                    server_time=self.clock(), scope=self.godot_scope(*scope),
                    data=json.loads(row['save_json']) if row else None)

    def put_godot_save(self, account, persona_id, schema_version, base_revision, data,
                       *, supersede_revision=None):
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
        now = self.clock()
        with self.store.connect() as db:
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
        try:
            # Serialize mirrors across writers too. A superseded writer must never replace a newer mirror.
            with self.store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                current = db.execute('SELECT revision FROM world_godot_saves WHERE bot_account=? AND persona_id=?',
                                     scope).fetchone()
                if current[0] == revision:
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

    @staticmethod
    def _rest_conversation(group):
        # Controller capabilities key rest state by the raw group id.
        return str(group or '')

    @staticmethod
    def _emotion_conversation(account, group):
        return f'{account}:group:{group}' if account and group else ''

    @staticmethod
    def _zone(zone_id):
        return ZONES.get(str(zone_id or '')) or ZONES[DEFAULT_ZONE]

    def _zone_payload(self, zone_id):
        zone = self._zone(zone_id)
        return dict(
            zone_id=zone['zone_id'], title=zone['title'],
            width_tiles=zone['width_tiles'], height_tiles=zone['height_tiles'],
            tile_size=zone['tile_size'], map_asset=zone['map_asset'],
            anchors={key: dict(tile=list(value['tile']), facing=value['facing'],
                               label=value['label'],
                               **({'default_pose': value['default_pose']}
                                  if value.get('default_pose') else {}))
                     for key, value in zone['anchors'].items()},
            portals=[dict(portal) for portal in zone['portals']],
        )

    @staticmethod
    def _slot_start(now):
        day_key, slot, local = day_slot(now)
        day = datetime.strptime(day_key, '%Y-%m-%d').date()
        start_hour = SLOTS[slot][2]
        start = datetime.combine(day, dtime(hour=start_hour), tzinfo=TZ_SHANGHAI).timestamp()
        return day_key, slot, local, start

    # ---- persistence ----------------------------------------------------
    def _ensure_row(self, db, account, persona, now):
        row = db.execute('SELECT * FROM world_pet_state WHERE bot_account=? AND persona_id=?',
                         (account, persona)).fetchone()
        if row is None:
            zone = self._zone(DEFAULT_ZONE)
            spawn = zone['spawn_tile']
            with db:
                db.execute(
                    'INSERT OR IGNORE INTO world_pet_state('
                    'bot_account,persona_id,zone_id,tile_x,tile_y,anchor_id,pose,'
                    'satiety,hydration,comfort,bond_exp,bond_level,updated_at,created_at) '
                    'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (account, persona, zone['zone_id'], spawn[0], spawn[1],
                     'center_rug', 'idle_down', 80.0, 80.0, 90.0, 0, 1, now, now))
            row = db.execute('SELECT * FROM world_pet_state WHERE bot_account=? AND persona_id=?',
                             (account, persona)).fetchone()
        return dict(row)

    def _save(self, db, row, now):
        bond = _bond(row.get('bond_exp'))
        row['bond_level'] = bond['bond_level']
        row['updated_at'] = now
        with db:
            db.execute(
                'UPDATE world_pet_state SET zone_id=?,tile_x=?,tile_y=?,anchor_id=?,pose=?,'
                'satiety=?,hydration=?,comfort=?,bond_exp=?,bond_level=?,'
                'override_anchor=?,override_pose=?,override_line=?,override_until=?,'
                'override_zone=?,last_fed_at=?,last_interacted_at=?,updated_at=? '
                'WHERE bot_account=? AND persona_id=?',
                (row['zone_id'], int(row['tile_x']), int(row['tile_y']), row['anchor_id'], row['pose'],
                 float(row['satiety']), float(row['hydration']), float(row['comfort']),
                 int(row['bond_exp']), int(row['bond_level']),
                 row.get('override_anchor') or '', row.get('override_pose') or '',
                 row.get('override_line') or '', float(row.get('override_until') or 0),
                 row.get('override_zone') or '',
                 float(row.get('last_fed_at') or 0), float(row.get('last_interacted_at') or 0), now,
                 row['bot_account'], row['persona_id']))

    def _log(self, db, account, persona, zone_id, action, summary, now):
        with db:
            db.execute('INSERT INTO world_activity_log('
                       'bot_account,persona_id,zone_id,action_type,summary,at) VALUES(?,?,?,?,?,?)',
                       (account, persona, zone_id, action, safe_text(summary, 160), now))
            db.execute(
                'DELETE FROM world_activity_log WHERE bot_account=? AND persona_id=? AND id NOT IN '
                '(SELECT id FROM world_activity_log WHERE bot_account=? AND persona_id=? '
                'ORDER BY at DESC,id DESC LIMIT ?)',
                (account, persona, account, persona, LOG_KEEP))

    def _decay(self, db, row, now):
        account, persona = row['bot_account'], row['persona_id']
        hours = _effective_hours(row.get('updated_at') or now, now)
        if hours > 0:
            row['satiety'] = min(STAT_CEILING, max(STAT_FLOOR,
                                 float(row['satiety']) - SATIETY_DECAY_PER_HOUR * hours))
            row['hydration'] = min(STAT_CEILING, max(STAT_FLOOR,
                                   float(row['hydration']) - HYDRATION_DECAY_PER_HOUR * hours))
        local = datetime.fromtimestamp(now, TZ_SHANGHAI)
        low_satiety = float(row['satiety']) < SELF_CARE_THRESHOLD
        low_hydration = float(row['hydration']) < SELF_CARE_THRESHOLD
        if local.hour >= 7 and (low_satiety or low_hydration):
            _, _, _, slot_start = self._slot_start(now)
            crossed = float(row.get('updated_at') or 0) < slot_start
            done = db.execute(
                "SELECT 1 FROM world_activity_log WHERE bot_account=? AND persona_id=? "
                "AND action_type='activity' AND summary LIKE ? AND at>=? LIMIT 1",
                (account, persona, SELF_CARE_PREFIX + '%', slot_start)).fetchone()
            if crossed and not done:
                if low_satiety:
                    row['satiety'] = min(STAT_CEILING, float(row['satiety']) + SELF_CARE_RESTORE)
                if low_hydration:
                    row['hydration'] = min(STAT_CEILING, float(row['hydration']) + SELF_CARE_RESTORE)
                if low_satiety and low_hydration:
                    summary = '星糖自己泡了杯茶，又吃了点小饼干'
                elif low_satiety:
                    summary = '星糖自己吃了点小饼干'
                else:
                    summary = '星糖自己泡了杯茶'
                self._log(db, account, persona, row['zone_id'], 'activity', summary, now)
        if float(row.get('override_until') or 0) <= now:
            row['override_anchor'] = ''
            row['override_pose'] = ''
            row['override_line'] = ''
            row['override_until'] = 0.0
            row['override_zone'] = ''
        row['updated_at'] = now
        return row

    # ---- read-only context ----------------------------------------------
    def _slice(self, account, persona, now, *, default_name='', persona_text='',
               shared=False, use_slices=True):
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
        day, slot, _, _ = self._slot_start(now)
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

    def _heartflow(self, group, now):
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

    def _emotion(self, account, persona, group):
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

    def _emotion_provider(self):
        if self._access is None:
            try:
                from .gateway_runtime import get as gateway_get
                runtime = gateway_get()
                self._access = runtime.access if runtime is not None else None
            except Exception:
                self._access = None
        if self._access is None:
            try:
                from .mcp_access import MCPAccess
                self._access = MCPAccess(self.store)
            except Exception:
                return None
        if self._emotion_layer is None:
            try:
                from .emotion import EmotionDice
                self._emotion_layer = EmotionDice(self._access, clock=self.clock)
            except Exception:
                return None
        return self._emotion_layer

    def note_positive(self, account, persona_id, group='', *, cause='world', now=None,
                      delta=EMOTION_STEP):
        """One small, capped positive emotion nudge; never raises into callers."""
        account, persona = self._scope(account, persona_id)
        if not account:
            return False
        layer = self._emotion_provider()
        if layer is None:
            return False
        now = self._now(now)
        key = (account, persona, self._emotion_conversation(account, group), str(cause)[:80])
        with self._emotion_boost_lock:
            last = self._emotion_boost_at.get(key, 0.0)
            if last and now - last < 300.0:
                return False
            self._emotion_boost_at[key] = now
            if len(self._emotion_boost_at) > 256:
                for item in sorted(self._emotion_boost_at, key=self._emotion_boost_at.get)[:64]:
                    self._emotion_boost_at.pop(item, None)
        try:
            layer.apply_event(bot_id=account, persona_id=persona,
                              conversation_id=self._emotion_conversation(account, group),
                              primary='开心', delta=float(delta),
                              source_event=str(cause)[:80], cause=str(cause)[:200])
            return True
        except Exception:
            return False

    # ---- derivation -----------------------------------------------------
    def _weather(self, now):
        """Read the cached weather only; never triggers a network request."""
        try:
            from .world_weather import WorldWeather
            snap = WorldWeather(self.store, clock=self.clock,
                                allow_background=False).snapshot(trigger_refresh=False)
            return dict(condition=str(snap.get('condition') or 'sunny'),
                        condition_label=str(snap.get('condition_label') or ''),
                        wind_kmh=snap.get('wind_kmh'),
                        temperature_c=snap.get('temperature_c'))
        except Exception:
            return dict(condition='sunny', condition_label='', wind_kmh=None,
                        temperature_c=None)

    def _resolve_anchor(self, anchor_id, zone_id='', current_zone=DEFAULT_ZONE):
        """Resolve an anchor to its zone, preferring the current room on ties."""
        anchor_id = str(anchor_id or '')
        zone_key = str(zone_id or '')
        if zone_key:
            zone = ZONES.get(zone_key)
            if zone is None:
                raise WorldError('invalid_zone', '这个区域不在小世界的地图里。')
            if anchor_id not in zone['anchors']:
                raise WorldError('invalid_anchor', '这个家具不在指定区域里。')
            return zone_key, anchor_id
        current = current_zone if current_zone in ZONES else DEFAULT_ZONE
        if anchor_id in ZONES[current]['anchors']:
            return current, anchor_id
        for key in ZONE_ORDER:
            if anchor_id in ZONES[key]['anchors']:
                return key, anchor_id
        raise WorldError('invalid_anchor', '这个家具不在小世界的地图里。')

    def _derive(self, row, now, account, persona, group, current_slice, heartflow,
                weather=None):
        local = datetime.fromtimestamp(now, TZ_SHANGHAI)
        phase = _lighting_phase(local.hour)
        weather = weather or self._weather(now)
        condition = str(weather.get('condition') or 'sunny')
        stored_zone = row['zone_id'] if row.get('zone_id') in ZONES else DEFAULT_ZONE
        remaining = max(0.0, float(row.get('override_until') or 0) - now)
        override_anchor = str(row.get('override_anchor') or '')
        override_pose = str(row.get('override_pose') or '')
        derived = None
        if remaining > 0 and override_anchor:
            candidate = str(row.get('override_zone') or '')
            if candidate not in ZONES:
                candidate = stored_zone
            if override_anchor in ZONES[candidate]['anchors']:
                zone_id = candidate
            elif override_anchor in ZONES[stored_zone]['anchors']:
                zone_id = stored_zone
            else:
                zone_id = next((key for key in ZONE_ORDER
                                if override_anchor in ZONES[key]['anchors']), '')
            if zone_id:
                pose = override_pose if override_pose in POSES else 'idle_down'
                bubble = str(row.get('override_line') or POSE_BUBBLE.get(pose, ''))
                derived = (zone_id, override_anchor, pose, bubble, 'override')
        if derived is None:
            until = 0.0
            try:
                until = self.life.rest_until(account, persona, self._rest_conversation(group))
            except (sqlite3.Error, OSError):
                until = 0.0
            if until > now or 0 <= local.hour < 7:
                derived = ('room_2f_01', 'bed', 'sleeping',
                           POSE_BUBBLE['sleeping'], 'rest')
            else:
                note = str(current_slice.get('dynamic_note') or '')
                note_at = float(current_slice.get('note_updated_at') or 0)
                hf = heartflow or {}
                if '梗图' in note and note_at and now - note_at <= 180:
                    derived = (DEFAULT_ZONE, 'art_easel', 'drawing_meme', note, 'workshop')
                elif hf.get('recent') and hf.get('mode') == 'focus':
                    derived = (DEFAULT_ZONE, 'computer_desk', 'typing_chat',
                               hf.get('last_thought') or '正在专注看着群里的聊天。',
                               'heartflow_focus')
                elif hf.get('recent') and hf.get('mode') in ('casual', 'lurk'):
                    derived = (DEFAULT_ZONE, 'computer_desk', 'lurking_phone',
                               hf.get('last_thought') or '先安静听着，没硬插话。',
                               'heartflow_lurk')
                elif float(row['satiety']) < 35 or float(row['hydration']) < 35:
                    derived = (DEFAULT_ZONE, 'tea_bar', 'idle_down', NEED_LINE, 'need')
                else:
                    derived = self._slice_pose(current_slice, weather, stored_zone)
        zone_id, anchor_id, pose, bubble, source = derived
        if condition in ('rainy', 'stormy', 'snowy') and anchor_id in OUTDOOR_ANCHORS:
            if zone_id == 'rooftop_01':
                zone_id, anchor_id, pose = DEFAULT_ZONE, 'window_nook', 'drinking_tea'
                bubble, source = '外面下雨了，回到一楼落地窗边听雨。', 'weather_shelter'
            elif zone_id == 'courtyard_01':
                zone_id, anchor_id, pose = 'courtyard_01', 'gazebo', 'gazebo_tea'
                bubble, source = '躲进小凉亭里听雨，桂花香混着雨气。', 'weather_shelter'
        elif (condition in ('rainy', 'stormy', 'snowy') and zone_id == BACKYARD_ZONE
              and anchor_id in BACKYARD_OUTDOOR_ANCHORS):
            zone_id, anchor_id, pose = BASEMENT_ZONE, 'center_rug', 'sitting_rest'
            bubble = '雨点落在田垄上，星糖抱着小竹篓躲进地下室避雨~'
            source = 'weather_shelter'
        if zone_id not in ZONES:
            zone_id = DEFAULT_ZONE
        anchors = ZONES[zone_id]['anchors']
        if anchor_id not in anchors:
            anchor_id = 'center_rug'
        anchor = anchors[anchor_id]
        tile = anchor['tile']
        # A portal can land one tile beside the destination's named anchor.
        # Keep the explicit coordinate of a matching active movement override.
        if (source == 'override' and zone_id == stored_zone
                and row['anchor_id'] == anchor_id and row['pose'] == pose):
            tile = (row['tile_x'], row['tile_y'])
        expression = '困惑' if source == 'need' else POSE_EXPRESSION.get(pose, '常态微笑')
        bubble = safe_text(bubble, 80)
        return dict(zone_id=zone_id, anchor_id=anchor_id, tile=list(tile),
                    facing=anchor['facing'], pose=pose, expression=expression,
                    thought_bubble=bubble, bubble_source=source,
                    override_remaining_sec=int(round(remaining)))

    @staticmethod
    def _slice_pose(current_slice, weather=None, current_zone=DEFAULT_ZONE):
        text = ' '.join(str(current_slice.get(key) or '') for key in
                        ('title', 'activity', 'detail', 'dynamic_note'))
        condition = str((weather or {}).get('condition') or 'sunny')
        if any(word in text for word in ('星星', '夜空', '看星', '晚星')):
            zone, anchor, pose = 'room_2f_01', 'skylight', 'stargazing'
        elif any(word in text for word in ('小猫', '猫咪', '小团子')):
            zone, anchor, pose = 'courtyard_01', 'cat_lawn', 'petting_cat'
        elif any(word in text for word in ('晒被', '被子', '晒一晒')):
            zone, anchor, pose = 'rooftop_01', 'quilt_rack', 'sunning_quilt'
        elif any(word in text for word in ('庭院', '院子', '凉亭')):
            zone = 'courtyard_01'
            anchor = 'gazebo' if condition in ('rainy', 'stormy', 'snowy') else 'yard_tea_table'
            pose = 'gazebo_tea'
        elif any(word in text for word in ('桂花', '浇花', '花圃')):
            zone, anchor, pose = 'courtyard_01', 'osmanthus_tree', 'watering_plants'
        elif any(word in text for word in ('晒太阳', '太阳', '晒台')):
            zone, anchor, pose = 'courtyard_01', 'center_rug', 'idle_down'
        elif any(word in text for word in ('茶', '茶桌')):
            zone = 'courtyard_01'
            anchor = 'gazebo' if condition in ('rainy', 'stormy', 'snowy') else 'yard_tea_table'
            pose = 'gazebo_tea'
        elif any(word in text for word in ('书', '故事', '读物', '书墙')):
            zone, anchor, pose = DEFAULT_ZONE, 'bookshelf', 'browsing_books'
        elif any(word in text for word in ('歌', '音乐', '耳机')):
            zone, anchor, pose = DEFAULT_ZONE, 'window_nook', 'listening_music'
        elif any(word in text for word in ('笔记', '灵感', '书签')):
            zone, anchor, pose = DEFAULT_ZONE, 'computer_desk', 'writing_note'
        elif any(word in text for word in ('烤', '烘焙', '点心', '饼干', '曲奇', '草莓派', '烤箱')):
            zone, anchor, pose = DEFAULT_ZONE, 'kitchen_oven', 'baking'
        elif any(word in text for word in ('图片', '收藏')):
            zone, anchor, pose = DEFAULT_ZONE, 'art_easel', 'drawing_meme'
        elif any(word in text for word in ('泡', '可可', '红茶', '咖啡', '柠檬水', '温水', '晚饭')):
            zone, anchor, pose = DEFAULT_ZONE, 'tea_bar', 'drinking_tea'
        else:
            zone = current_zone if current_zone in ZONES else DEFAULT_ZONE
            anchor, pose = 'center_rug', 'idle_down'
        bubble = (current_slice.get('dynamic_note') or current_slice.get('activity')
                  or POSE_BUBBLE.get(pose) or IDLE_LINE)
        return zone, anchor, pose, bubble, 'daily_slice' if current_slice.get('activity') else 'idle'

    # ---- home facilities ------------------------------------------------
    @staticmethod
    def _yard_tea_table_out(condition, phase):
        return (condition in ('sunny', 'partly_cloudy', 'default')
                and phase in ('morning', 'afternoon', 'evening'))

    def _feature_row(self, db, account, persona, now):
        row = db.execute('SELECT * FROM world_home_features WHERE bot_account=? '
                         'AND persona_id=?', (account, persona)).fetchone()
        if row is None:
            with db:
                db.execute('INSERT OR IGNORE INTO world_home_features('
                           'bot_account,persona_id,cat_name,book_title,book_total_pages,'
                           'updated_at) VALUES(?,?,?,?,?,?)',
                           (account, persona, CAT_DEFAULT_NAME, DEFAULT_BOOK, 120, now))
            row = db.execute('SELECT * FROM world_home_features WHERE bot_account=? '
                             'AND persona_id=?', (account, persona)).fetchone()
        return dict(row)

    @staticmethod
    def _save_features(db, feat, now):
        fields = ('cat_name', 'cat_mood', 'cat_affection', 'last_cat_pet_at',
                  'strawberry_stage', 'strawberry_watered_at', 'strawberry_next_at',
                  'strawberry_harvested_total', 'strawberries_stock', 'osmanthus_stock',
                  'last_osmanthus_at', 'quilt_sunning', 'quilt_started_at',
                  'quilt_fresh_until', 'oven_item', 'oven_ready_at', 'oven_extra',
                  'book_title', 'book_page', 'book_total_pages', 'last_book_read_at',
                  'lamp_2f_on', 'fan_1f_on', 'brazier_1f_on', 'gacha_day_key',
                  'gacha_count_today', 'gacha_collection_json', 'last_snowman_at',
                  'last_swing_at', 'coins', 'growth_policy', 'wisdom_exp',
                  'commerce_exp', 'craft_exp', 'command_exp', 'owned_properties_json',
                  'unlocked_equip_json', 'equipped_json', 'pending_encounters_json',
                  'visitor_log_json', 'idle_summary_json', 'last_town_tick_at',
                  'food', 'wood', 'ore', 'reputation', 'town_center_level',
                  'town_decree', 'inventory_json', 'backyard_plots_json',
                  'ferment_slots_json', 'town_plots_json', 'build_queue_json',
                  'talents_json', 'tech_tree_json', 'market_state_json',
                  'campaigns_json', 'lifetime_pastry_sold', 'dungeons_json',
                  'army_squads_json', 'mayor_coronation_at',
                  'mayor_outfit_unlocked')
        with db:
            db.execute('UPDATE world_home_features SET ' +
                       ','.join(f'{key}=?' for key in fields) + ',updated_at=? '
                       'WHERE bot_account=? AND persona_id=?',
                       (*(feat.get(key) for key in fields), now,
                        feat['bot_account'], feat['persona_id']))

    def _advance_features(self, db, feat, now, condition, phase, pose, account, persona):
        changed = False
        stage = int(feat.get('strawberry_stage') or 0)
        watered = float(feat.get('strawberry_watered_at') or 0)
        next_at = float(feat.get('strawberry_next_at') or 0)
        rainy = condition in ('rainy', 'stormy')
        if stage < 2:
            if watered > 0 and next_at > 0 and now >= next_at:
                stage += 1
                watered, next_at = now, now + STRAWBERRY_GROW_SECONDS
                changed = True
            elif rainy and (watered <= 0 or now - watered >= STRAWBERRY_GROW_SECONDS):
                stage += 1
                watered, next_at = now, now + STRAWBERRY_GROW_SECONDS
                changed = True
                self._log(db, account, persona, 'courtyard_01', 'facility',
                          '雨水把草莓圃浇得透透的，小苗悄悄长了一截', now)
        if stage != int(feat.get('strawberry_stage') or 0):
            feat['strawberry_stage'] = stage
        if watered != float(feat.get('strawberry_watered_at') or 0):
            feat['strawberry_watered_at'] = watered
        if next_at != float(feat.get('strawberry_next_at') or 0):
            feat['strawberry_next_at'] = next_at

        if pose in ('reading', 'browsing_books'):
            last = float(feat.get('last_book_read_at') or 0)
            if last <= 0:
                feat['last_book_read_at'] = now
                changed = True
            elif now - last >= BOOK_PAGE_SECONDS:
                total = max(1, int(feat.get('book_total_pages') or 120))
                pages = max(1, int((now - last) // BOOK_PAGE_SECONDS))
                feat['book_page'] = min(total, int(feat.get('book_page') or 0) + pages)
                feat['last_book_read_at'] = now
                changed = True

        if int(feat.get('quilt_sunning') or 0):
            bad = condition in ('rainy', 'stormy', 'snowy') or phase in ('night', 'late_night')
            if bad:
                feat['quilt_sunning'] = 0
                feat['quilt_started_at'] = 0.0
                changed = True
                self._log(db, account, persona, 'rooftop_01', 'facility',
                          '天色变了，星糖赶紧上屋顶把星星被子抱回二楼啦', now)

        hour = datetime.fromtimestamp(now, TZ_SHANGHAI).hour
        if now - float(feat.get('last_cat_pet_at') or 0) < CAT_HAPPY_SECONDS:
            mood = 'happy'
        elif condition in ('rainy', 'stormy', 'snowy') or phase in ('night', 'late_night'):
            mood = 'sleeping'
        elif condition in ('sunny', 'partly_cloudy', 'default') and 7 <= hour < 18:
            mood = 'rolling'
        else:
            mood = 'idle'
        if mood != feat.get('cat_mood'):
            feat['cat_mood'] = mood
            changed = True
        return changed

    @staticmethod
    def _gacha_collection(feat):
        try:
            values = json.loads(feat.get('gacha_collection_json') or '[]')
        except (TypeError, ValueError):
            values = []
        if not isinstance(values, list):
            return []
        return [str(item)[:40] for item in values if isinstance(item, str)][:GACHA_KEEP]

    @staticmethod
    def _unread_notes(db, account, persona):
        try:
            row = db.execute('SELECT count(*) FROM world_notes WHERE bot_account=? '
                             'AND persona_id=? AND read_at=0', (account, persona)).fetchone()
            return int(row[0]) if row else 0
        except sqlite3.Error:
            return 0

    @staticmethod
    def _backyard_meta(feat):
        raw = _load_json_dict(feat.get('market_state_json'))
        cap = int(raw.get('basement_capacity') or BASEMENT_CAPACITY)
        return dict(
            sprinkler_active=bool(raw.get('sprinkler_active')),
            honey_ready_at=float(raw.get('honey_ready_at') or 0.0),
            orchard_ready_at=float(raw.get('orchard_ready_at') or 0.0),
            compost_ready_at=float(raw.get('compost_ready_at') or 0.0),
            restock_ready_at=float(raw.get('restock_ready_at') or 0.0),
            basement_capacity=max(BASEMENT_CAPACITY, min(BASEMENT_CAPACITY_MAX, cap)),
        )

    @staticmethod
    def _save_backyard_meta(feat, meta):
        feat['market_state_json'] = json.dumps(meta, ensure_ascii=False)

    def _ensure_v8_state(self, feat, now):
        changed = False
        plots = _load_json_list(feat.get('backyard_plots_json'), 48)
        if len(plots) != BACKYARD_PLOT_COUNT:
            plots = []
            for slot in range(1, BACKYARD_PLOT_COUNT + 1):
                crop_id = ('strawberry' if slot in (1, 2)
                           else 'wheat' if slot in (3, 4) else '')
                crop = BACKYARD_CROPS.get(crop_id)
                stage = 1 if slot in (1, 2) else 2 if slot in (3, 4) else 0
                plots.append(dict(
                    slot_id=slot, unlocked=slot <= 6, crop_id=crop_id, stage=stage,
                    planted_at=now if crop_id else 0,
                    watered_at=now if crop_id else 0,
                    next_stage_at=(now + self._crop_grow_seconds(crop))
                    if crop_id else 0,
                    harvest_count=0, tile=list(BACKYARD_PLOT_TILES[slot - 1])))
            feat['backyard_plots_json'] = json.dumps(plots, ensure_ascii=False)
            changed = True
        if not _load_json_dict(feat.get('inventory_json')):
            feat['inventory_json'] = json.dumps(BASEMENT_DEFAULT_INVENTORY,
                                                ensure_ascii=False)
            changed = True
        barrels = _load_json_list(feat.get('ferment_slots_json'), 8)
        if len(barrels) != 4:
            feat['ferment_slots_json'] = json.dumps(
                [dict(barrel_id=index, recipe_id='', status='empty',
                      started_at=0, finish_at=0) for index in range(1, 5)],
                ensure_ascii=False)
            changed = True
        return changed

    @staticmethod
    def _inventory(feat):
        return _load_json_dict(feat.get('inventory_json'))

    @staticmethod
    def _set_inventory(feat, inventory):
        feat['inventory_json'] = json.dumps(
            {str(key): max(0, int(value or 0)) for key, value in inventory.items()},
            ensure_ascii=False)

    @staticmethod
    def _add_inventory(feat, item_id, count):
        inventory = _load_json_dict(feat.get('inventory_json'))
        inventory[item_id] = max(0, int(inventory.get(item_id) or 0) + int(count))
        World._set_inventory(feat, inventory)
        return inventory[item_id]

    @staticmethod
    def _take_inventory(feat, item_id, count):
        inventory = _load_json_dict(feat.get('inventory_json'))
        current = int(inventory.get(item_id) or 0)
        if current < int(count):
            return False
        inventory[item_id] = current - int(count)
        World._set_inventory(feat, inventory)
        return True

    @staticmethod
    def _crop_grow_seconds(crop):
        if not crop:
            return 60
        return max(15, int(crop['grow_seconds']))

    def _advance_backyard(self, feat, now, condition):
        changed = self._ensure_v8_state(feat, now)
        plots = _load_json_list(feat.get('backyard_plots_json'), 48)
        sprinkler = self._backyard_meta(feat)['sprinkler_active']
        for plot in plots:
            crop = BACKYARD_CROPS.get(str(plot.get('crop_id') or ''))
            if crop is None or int(plot.get('stage') or 0) >= 3:
                continue
            watered = float(plot.get('watered_at') or 0)
            grow = self._crop_grow_seconds(crop)
            if not watered and (sprinkler or condition in ('rainy', 'stormy')):
                watered = now
                plot['watered_at'] = now
                plot['next_stage_at'] = now + grow
                changed = True
            if not watered:
                continue
            next_at = float(plot.get('next_stage_at') or 0)
            if next_at <= 0:
                next_at = watered + grow
                plot['next_stage_at'] = next_at
                changed = True
            stage = int(plot.get('stage') or 0)
            guard = 0
            while stage < 3 and now >= next_at and guard < 96:
                stage += 1
                next_at += grow
                guard += 1
                changed = True
            if stage != int(plot.get('stage') or 0):
                plot['stage'] = stage
            plot['next_stage_at'] = next_at
        if changed:
            feat['backyard_plots_json'] = json.dumps(plots, ensure_ascii=False)
        return changed

    def _harvest_plot(self, feat, plot, now):
        crop = BACKYARD_CROPS.get(str(plot.get('crop_id') or ''))
        if crop is None or int(plot.get('stage') or 0) < 3:
            return {}
        gained = {}
        for item_id, amount in crop['yields'].items():
            count = max(1, int(amount))
            self._add_inventory(feat, item_id, count)
            gained[item_id] = gained.get(item_id, 0) + count
        seed_id = str(crop.get('seed_id') or '')
        if seed_id:
            self._add_inventory(feat, seed_id, 1)
            gained[seed_id] = gained.get(seed_id, 0) + 1
        plot['crop_id'] = ''
        plot['stage'] = 0
        plot['planted_at'] = 0
        plot['watered_at'] = 0
        plot['next_stage_at'] = 0
        plot['harvest_count'] = int(plot.get('harvest_count') or 0) + 1
        return gained

    def _backyard_payload(self, feat, now):
        plots = _load_json_list(feat.get('backyard_plots_json'), 48)
        meta = self._backyard_meta(feat)
        result = []
        for plot in plots:
            crop = BACKYARD_CROPS.get(str(plot.get('crop_id') or ''))
            stage = int(plot.get('stage') or 0)
            watered = float(plot.get('watered_at') or 0) > 0
            next_at = float(plot.get('next_stage_at') or 0)
            slot_id = int(plot.get('slot_id') or 0)
            tile = (BACKYARD_PLOT_TILES[slot_id - 1] if 1 <= slot_id <= BACKYARD_PLOT_COUNT
                    else plot.get('tile') or ())
            result.append(dict(
                slot_id=slot_id,
                unlocked=bool(plot.get('unlocked')),
                crop_id=str(plot.get('crop_id') or ''),
                crop_name=crop['name'] if crop else '空地',
                stage=stage,
                stage_label=(crop['stage_labels'][min(stage, 3)] if crop else '空地'),
                watered=watered,
                mature=bool(crop and stage >= 3),
                planted_at=float(plot.get('planted_at') or 0),
                next_stage_at=next_at,
                remaining_sec=(int(max(0, math.ceil(next_at - now)))
                               if crop and stage < 3 and watered else 0),
                harvest_count=int(plot.get('harvest_count') or 0),
                tile=list(tile)))
        crops = [dict(crop_id=item['crop_id'], name=item['name'],
                      seed_id=item['seed_id'], grow_seconds=item['grow_seconds'],
                      yields=dict(item['yields']), stage_labels=list(item['stage_labels']),
                      desc=item['desc']) for item in BACKYARD_CROPS.values()]
        return dict(
            plots=result, crops=crops,
            unlocked_count=sum(1 for item in result if item['unlocked']),
            planted_count=sum(1 for item in result if item['crop_id']),
            watered_count=sum(1 for item in result if item['crop_id'] and item['watered'] and not item['mature']),
            mature_count=sum(1 for item in result if item['stage'] >= 3),
            sprinkler_active=meta['sprinkler_active'],
            honey_cooldown_sec=int(max(0, math.ceil(meta['honey_ready_at'] - now))),
            orchard_cooldown_sec=int(max(0, math.ceil(meta['orchard_ready_at'] - now))),
            compost_cooldown_sec=int(max(0, math.ceil(meta['compost_ready_at'] - now))),
            restock_cooldown_sec=int(max(0, math.ceil(meta['restock_ready_at'] - now))),
        )

    @staticmethod
    def _rack_stage(count):
        count = int(count or 0)
        if count <= 0:
            return 0
        if count <= 8:
            return 1
        if count <= 20:
            return 2
        return 3

    def _basement_payload(self, feat, now):
        inventory = self._inventory(feat)
        crop_count = sum(int(inventory.get(item) or 0) for item in CROP_RACK_ITEMS)
        pantry_count = sum(int(inventory.get(item) or 0) for item in PANTRY_RACK_ITEMS)
        pastry_count = sum(int(inventory.get(item) or 0) for item in PASTRY_RACK_ITEMS)
        used = sum(max(0, int(val or 0)) for val in inventory.values())
        capacity = self._backyard_meta(feat)['basement_capacity']
        barrels = []
        active = 0
        for raw in _load_json_list(feat.get('ferment_slots_json'), 8):
            recipe = FERMENT_RECIPES.get(str(raw.get('recipe_id') or ''))
            status = str(raw.get('status') or 'empty')
            if recipe and status in ('fermenting', 'ready'):
                active += 1
            finish_at = float(raw.get('finish_at') or 0)
            barrels.append(dict(
                barrel_id=int(raw.get('barrel_id') or 0),
                recipe_id=recipe['recipe_id'] if recipe else '',
                recipe_name=recipe['name'] if recipe else '',
                status=status,
                started_at=float(raw.get('started_at') or 0),
                finish_at=finish_at,
                remaining_sec=(int(max(0, math.ceil(finish_at - now)))
                               if status == 'fermenting' else 0),
                outputs=dict(recipe['outputs']) if recipe else {}))
        treats = [
            dict(item_id=item_id, name=spec['name'], count=int(inventory.get(item_id) or 0),
                 category=spec['category'], satiety=spec['satiety'],
                 hydration=spec['hydration'], bond_exp=spec['bond_exp'])
            for item_id, spec in HOMESTEAD_TREAT_STATS.items()
            if int(inventory.get(item_id) or 0) > 0
        ]
        return dict(
            inventory=inventory, used=used, capacity=capacity,
            capacity_max=BASEMENT_CAPACITY_MAX,
            item_names=dict(HOMESTEAD_ITEM_NAMES),
            treats=treats,
            rack_levels=dict(crop_rack_stage=self._rack_stage(crop_count),
                             material_rack_stage=self._rack_stage(pantry_count),
                             pastry_rack_stage=self._rack_stage(pastry_count),
                             ferment_rack_stage=self._rack_stage(active)),
            rack_counts=dict(crop=crop_count, material=pantry_count,
                             pastry=pastry_count, ferment=active),
            ferment_slots=barrels,
            ferment_recipes=[dict(recipe_id=item['recipe_id'], name=item['name'],
                                  duration_sec=item['duration_sec'],
                                  input_options=[dict(option) for option in
                                                 item['input_options']],
                                  outputs=dict(item['outputs']), line=item['line'])
                             for item in FERMENT_RECIPES.values()],
            pastry_recipes=[dict(recipe_id=item['recipe_id'], name=item['name'],
                                 duration_sec=item['duration_sec'],
                                 input_options=[dict(option) for option in
                                                item['input_options']],
                                 outputs=dict(item['outputs']), line=item['line'])
                            for item in CRAFT_RECIPES.values()],
        )

    def _features_payload(self, db, account, persona, now, *, position=None,
                          weather=None, group=''):
        weather = weather or self._weather(now)
        condition = str(weather.get('condition') or 'sunny')
        phase = _lighting_phase(datetime.fromtimestamp(now, TZ_SHANGHAI).hour)
        pose = (position or {}).get('pose') or 'idle_down'
        feat = self._feature_row(db, account, persona, now)
        changed = self._advance_features(db, feat, now, condition, phase, pose, account, persona)
        if self._advance_backyard(feat, now, condition):
            changed = True
        if self._advance_ferment(feat, now):
            changed = True
        if changed:
            self._save_features(db, feat, now)
        stage = int(feat.get('strawberry_stage') or 0)
        oven_item = str(feat.get('oven_item') or '')
        oven_ready_at = float(feat.get('oven_ready_at') or 0)
        oven_ready = bool(oven_item) and now >= oven_ready_at
        started = float(feat.get('quilt_started_at') or 0)
        sunning = bool(int(feat.get('quilt_sunning') or 0))
        collection = self._gacha_collection(feat)
        today = datetime.fromtimestamp(now, TZ_SHANGHAI).date().isoformat()
        gacha_count = (int(feat.get('gacha_count_today') or 0)
                       if feat.get('gacha_day_key') == today else 0)
        return dict(
            cat=dict(name=feat.get('cat_name') or CAT_DEFAULT_NAME,
                     mood=feat.get('cat_mood') or 'rolling',
                     affection=int(feat.get('cat_affection') or 0),
                     last_pet_at=float(feat.get('last_cat_pet_at') or 0),
                     cooldown_remaining_sec=int(max(
                         0, math.ceil(CAT_PET_COOLDOWN - (now - float(
                             feat.get('last_cat_pet_at') or 0)))))),
            strawberry=dict(stage=stage,
                            stage_label=('嫩苗', '开花', '熟透的红草莓')[min(stage, 2)],
                            watered_at=float(feat.get('strawberry_watered_at') or 0),
                            next_at=float(feat.get('strawberry_next_at') or 0),
                            harvested_total=int(feat.get('strawberry_harvested_total') or 0),
                            stock=int(feat.get('strawberries_stock') or 0),
                            rainy_watering=condition in ('rainy', 'stormy')),
            osmanthus=dict(stock=int(feat.get('osmanthus_stock') or 0),
                           last_shaken_at=float(feat.get('last_osmanthus_at') or 0),
                           cooldown_remaining_sec=int(max(
                               0, math.ceil(OSMANTHUS_COOLDOWN - (now - float(
                                   feat.get('last_osmanthus_at') or 0)))))),
            quilt=dict(sunning=sunning, started_at=started,
                       fresh_until=float(feat.get('quilt_fresh_until') or 0),
                       fresh=now < float(feat.get('quilt_fresh_until') or 0),
                       remaining_sec=(int(max(0, math.ceil(
                           QUILT_MIN_SECONDS - (now - started)))) if sunning else 0)),
            oven=dict(item=oven_item, ready=oven_ready,
                      ready_at=oven_ready_at,
                      remaining_sec=(int(max(0, math.ceil(oven_ready_at - now)))
                                     if oven_item and not oven_ready else 0),
                      extra=bool(int(feat.get('oven_extra') or 0))),
            book=dict(title=feat.get('book_title') or DEFAULT_BOOK,
                      page=int(feat.get('book_page') or 0),
                      total_pages=max(1, int(feat.get('book_total_pages') or 120)),
                      last_read_at=float(feat.get('last_book_read_at') or 0)),
            yard_tea_table_out=self._yard_tea_table_out(condition, phase),
            lamp_2f_on=bool(int(feat.get('lamp_2f_on') or 0)),
            fan_1f_on=bool(int(feat.get('fan_1f_on') or 0)),
            brazier_1f_on=bool(int(feat.get('brazier_1f_on') or 0)),
            gacha=dict(free_remaining=max(0, GACHA_FREE_DAILY - gacha_count),
                       collected_count=len(collection),
                       recent_prizes=collection[-5:]),
            mailbox_unread=self._unread_notes(db, account, persona),
            backyard=self._backyard_payload(feat, now),
            basement=self._basement_payload(feat, now),
        )

    def features(self, account='', persona_id=DEFAULT_PERSONA, *, now=None, group=''):
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        with self._lock, self.store.connect() as db:
            row = db.execute('SELECT pose,anchor_id,zone_id FROM world_pet_state '
                             'WHERE bot_account=? AND persona_id=?',
                             (account, persona)).fetchone()
            position = dict(row) if row is not None else dict(
                pose='idle_down', anchor_id='center_rug', zone_id=DEFAULT_ZONE)
            return self._features_payload(db, account, persona, now,
                                          position=position, group=group)


    @staticmethod
    def _facility_move(row, zone_id, anchor_id, pose, line, now, seconds=INTERACT_SECONDS):
        anchor = ZONES[zone_id]['anchors'][anchor_id]
        row['zone_id'] = zone_id
        row['tile_x'], row['tile_y'] = int(anchor['tile'][0]), int(anchor['tile'][1])
        row['anchor_id'] = anchor_id
        row['pose'] = pose
        row['override_anchor'] = anchor_id
        row['override_pose'] = pose
        row['override_line'] = line
        row['override_until'] = now + seconds
        row['override_zone'] = zone_id

    @staticmethod
    def _check_arrival(arrival, zone_id, tile):
        if arrival is None:
            return
        if (not isinstance(arrival, dict) or set(arrival) != {'zone_id', 'tile'}
                or not isinstance(arrival['zone_id'], str)
                or not isinstance(arrival['tile'], list) or len(arrival['tile']) != 2
                or any(type(value) is not int for value in arrival['tile'])):
            raise WorldError('invalid_arrival', '到达坐标需要区域和两个整数网格坐标。')
        if arrival['zone_id'] != zone_id or arrival['tile'] != list(tile):
            raise WorldError('arrival_mismatch', '互动位置已变化，请重新选择目标。', status=409)

    def _facility_targets(self, condition, phase):
        tea_anchor = 'yard_tea_table' if self._yard_tea_table_out(condition, phase) else 'gazebo'
        targets = dict(FACILITY_TARGETS, yard_tea=('courtyard_01', tea_anchor))
        return {action: dict(zone_id=zone_id, anchor_id=anchor_id,
                             tile=list(ZONES[zone_id]['anchors'][anchor_id]['tile']))
                for action, (zone_id, anchor_id) in targets.items()}

    @staticmethod
    def _season_config(db):
        try:
            row = db.execute('SELECT mode FROM world_season_config WHERE id=1').fetchone()
        except sqlite3.Error:
            return 'auto'
        mode = str(row['mode'] or 'auto') if row else 'auto'
        return mode if mode in SEASON_MODES else 'auto'

    def _run_facility(self, db, row, feat, action, item, now, condition, phase,
                      account, persona, season, wind_kmh, *, arrived=False):
        text = safe_text(item, 40)
        if action == 'pet_cat':
            if now - float(feat.get('last_cat_pet_at') or 0) < CAT_PET_COOLDOWN:
                return False, '小团子刚被揉过，先让它缓一小会儿再摸~', 0, ''
            feat['last_cat_pet_at'] = now
            feat['cat_affection'] = int(feat.get('cat_affection') or 0) + 1
            feat['cat_mood'] = 'happy'
            line = '小团子咕噜咕噜地蹭过来，还翻了个肚皮给你看~'
            self._facility_move(row, 'courtyard_01', 'cat_lawn', 'petting_cat', line, now)
            self._log(db, account, persona, 'courtyard_01', 'facility',
                      '在庭院逗小团子，小猫开心地打了个滚', now)
            return True, line, 3, 'meow'
        if action == 'water_strawberries':
            if int(feat.get('strawberry_stage') or 0) >= 2:
                return False, '草莓已经红透啦，先去摘下来吧~', 0, ''
            if now - float(feat.get('strawberry_watered_at') or 0) < 5:
                return False, '刚浇过水，土还湿着呢，让草莓慢慢喝~', 0, ''
            stage = min(2, int(feat.get('strawberry_stage') or 0) + 1)
            feat['strawberry_stage'] = stage
            feat['strawberry_watered_at'] = now
            feat['strawberry_next_at'] = now + STRAWBERRY_GROW_SECONDS
            line = ('给草莓圃浇了水，嫩苗喝饱啦~' if stage == 1
                    else '草莓开花啦，再过一阵就能吃到红红的果子了~')
            self._facility_move(row, 'courtyard_01', 'strawberry_patch',
                                'watering_plants', line, now)
            self._log(db, account, persona, 'courtyard_01', 'facility',
                      '在院子给草莓圃浇水', now)
            return True, line, 0, 'water'
        if action == 'harvest_strawberries':
            if int(feat.get('strawberry_stage') or 0) != 2:
                return False, '草莓还没熟透，再等一小会儿~', 0, ''
            stock = min(STRAWBERRY_STOCK_MAX,
                        int(feat.get('strawberries_stock') or 0) + 1)
            feat['strawberries_stock'] = stock
            feat['strawberry_harvested_total'] = int(
                feat.get('strawberry_harvested_total') or 0) + 1
            feat['strawberry_stage'] = 0
            feat['strawberry_watered_at'] = 0.0
            feat['strawberry_next_at'] = 0.0
            line = '摘下一颗红透的草莓，小篮子里又多了一颗~'
            self._facility_move(row, 'courtyard_01', 'strawberry_patch',
                                'watering_plants', line, now)
            self._log(db, account, persona, 'courtyard_01', 'facility',
                      f'在院子摘了草莓，小篮子里共有{stock}颗', now)
            return True, line, 0, 'eat'
        if action == 'shake_osmanthus':
            if now - float(feat.get('last_osmanthus_at') or 0) < OSMANTHUS_COOLDOWN:
                return False, '桂花刚摇过，等香气缓一缓再摇~', 0, ''
            feat['last_osmanthus_at'] = now
            feat['osmanthus_stock'] = min(OSMANTHUS_STOCK_MAX,
                                          int(feat.get('osmanthus_stock') or 0) + 1)
            line = '桂花落了一肩香香的~'
            self._facility_move(row, 'courtyard_01', 'osmanthus_tree',
                                'shaking_tree', line, now)
            self._log(db, account, persona, 'courtyard_01', 'facility',
                      '在桂花树下摇了摇，落了一肩桂花', now)
            return True, line, 0, 'windchime'
        if action == 'sun_quilt':
            if condition in ('rainy', 'stormy', 'snowy'):
                return False, '外面在下雨，被子会淋湿的，等天晴再晒吧~', 0, ''
            if phase in ('night', 'late_night'):
                return False, '天已经黑啦，星星被子该回二楼睡觉了~', 0, ''
            if int(feat.get('quilt_sunning') or 0):
                return False, '被子已经在晒啦，再晒一会儿会更蓬松~', 0, ''
            feat['quilt_sunning'] = 1
            feat['quilt_started_at'] = now
            line = '把星星被子铺在晒架上，阳光一点一点钻进去~'
            self._facility_move(row, 'rooftop_01', 'quilt_rack',
                                'sunning_quilt', line, now)
            self._log(db, account, persona, 'rooftop_01', 'facility',
                      '抱着星星被子上了屋顶晒台', now)
            return True, line, 0, 'stairs'
        if action == 'collect_quilt':
            if not int(feat.get('quilt_sunning') or 0):
                return False, '现在没有在晒被子哦，先把被子抱上屋顶吧~', 0, ''
            elapsed = now - float(feat.get('quilt_started_at') or now)
            if elapsed < QUILT_MIN_SECONDS:
                remain = int(math.ceil(QUILT_MIN_SECONDS - elapsed))
                return False, f'再晒 {remain} 秒，被子会更蓬松一点~', 0, ''
            feat['quilt_sunning'] = 0
            feat['quilt_started_at'] = 0.0
            feat['quilt_fresh_until'] = now + QUILT_FRESH_SECONDS
            row['comfort'] = min(STAT_CEILING, float(row['comfort']) + 8)
            line = '被子晒得蓬蓬的，抱着都是太阳的味道~'
            self._facility_move(row, 'rooftop_01', 'quilt_rack',
                                'idle_up', line, now)
            self._log(db, account, persona, 'rooftop_01', 'facility',
                      '收下晒得蓬松的星星被子，抱回二楼', now)
            return True, line, 4, 'pat'
        if action == 'bake_start':
            wanted = text if text in ('strawberry_pie', 'star_cookie') else 'strawberry_pie'
            if feat.get('oven_item') and float(feat.get('oven_ready_at') or 0) > now:
                return False, '烤箱里正烤着东西呢，等这一炉出炉吧~', 0, ''
            extra = 0
            if wanted == 'strawberry_pie' and int(feat.get('strawberries_stock') or 0) > 0:
                feat['strawberries_stock'] = int(feat['strawberries_stock']) - 1
                extra = 1
            feat['oven_item'] = wanted
            feat['oven_ready_at'] = now + OVEN_BAKE_SECONDS
            feat['oven_extra'] = extra
            if wanted == 'star_cookie':
                line = '把星星曲奇放进烤箱，等黄油香飘出来~'
            elif extra:
                line = '把现摘草莓铺进派皮，放进烤箱慢慢烤~'
            else:
                line = '把草莓派放进烤箱，等它慢慢鼓起来~'
            self._facility_move(row, DEFAULT_ZONE, 'kitchen_oven', 'baking', line, now)
            self._log(db, account, persona, DEFAULT_ZONE, 'facility',
                      f'在烤箱里烤{"草莓派" if wanted == "strawberry_pie" else "星星曲奇"}', now)
            return True, line, 0, 'oven'
        if action == 'bake_collect':
            baked = str(feat.get('oven_item') or '')
            if baked not in WORLD_ITEMS:
                return False, '烤箱里现在是空的，先烤点什么吧~', 0, ''
            ready_at = float(feat.get('oven_ready_at') or 0)
            if now < ready_at:
                remain = int(math.ceil(ready_at - now))
                return False, f'还要再等 {remain} 秒，香味已经快飘出来啦~', 0, ''
            baked_item = WORLD_ITEMS[baked]
            mult = 2 if int(feat.get('oven_extra') or 0) else 1
            row['satiety'] = min(STAT_CEILING,
                                 float(row['satiety']) + baked_item['satiety'] * mult)
            row['hydration'] = min(STAT_CEILING, max(
                0.0, float(row['hydration']) + baked_item['hydration'] * mult))
            row['comfort'] = min(STAT_CEILING, float(row['comfort']) + (
                baked_item['mood_boost'] + baked_item['energy_boost']) * 10 * mult)
            gain = int(baked_item['bond_exp']) * mult + 4
            row['bond_exp'] = int(row['bond_exp']) + gain
            line = ('现烤草莓特制派出炉啦！酸酸甜甜，第一口先分你~' if mult == 2
                    else f'{baked_item["name"]}出炉啦，热乎乎的正好享用~')
            self._facility_move(row, DEFAULT_ZONE, 'kitchen_oven' if arrived else 'tea_bar', 'eating_snack',
                                line, now, seconds=FEED_SECONDS)
            feat['oven_item'] = ''
            feat['oven_ready_at'] = 0.0
            feat['oven_extra'] = 0
            self._log(db, account, persona, DEFAULT_ZONE, 'facility',
                      f'烤箱出炉，享用了{baked_item["name"]}', now)
            return True, line, gain, 'eat'
        if action == 'pick_book':
            current = str(feat.get('book_title') or DEFAULT_BOOK)
            if current not in BOOK_TITLES:
                current = DEFAULT_BOOK
            total = max(1, int(feat.get('book_total_pages') or 120))
            page = max(0, int(feat.get('book_page') or 0))
            if not text or text == 'next':
                if page + 15 >= total:
                    previous = current
                    index = BOOK_TITLES.index(current)
                    current = BOOK_TITLES[(index + 1) % len(BOOK_TITLES)]
                    page = 0
                    line = f'《{previous}》读到最后啦，换下一本《{current}》~'
                else:
                    page += 15
                    line = f'接着往下读《{current}》，翻到第{page}页~'
            elif text == current:
                page += 15
                if page >= total:
                    page = 0
                    line = f'《{current}》又翻回开头啦，再看一遍也很有意思~'
                else:
                    line = f'继续读《{current}》，翻到第{page}页~'
            elif text in BOOK_TITLES:
                current = text
                page = 0
                line = f'从书墙上抽出《{current}》，翻到第一页~'
            else:
                return False, ('书墙上有《屋檐下的风铃集》《星糖烘焙手记》'
                               '《小猫观察日记》《晴天喝茶指南》，挑一本吧~'), 0, ''
            feat['book_title'] = current
            feat['book_page'] = page
            feat['last_book_read_at'] = now
            self._facility_move(row, DEFAULT_ZONE, 'bookshelf',
                                'browsing_books', line, now, seconds=900)
            self._log(db, account, persona, DEFAULT_ZONE, 'facility',
                      f'翻书《{current}》第{page}页', now)
            return True, line, 0, 'note'
        if action == 'ring_windchime':
            line = '风铃叮咚叮咚，风里都是甜甜的木头香~'
            self._facility_move(row, 'courtyard_01', 'wind_chime',
                                'ringing_chime', line, now)
            self._log(db, account, persona, 'courtyard_01', 'facility',
                      '在屋檐下轻轻碰响了小风铃', now)
            return True, line, 0, 'windchime'
        if action == 'yard_tea':
            if self._yard_tea_table_out(condition, phase):
                line = '在晴天小茶桌边坐下，热茶配桂花香，刚刚好~'
                self._facility_move(row, 'courtyard_01', 'yard_tea_table',
                                    'gazebo_tea', line, now)
                self._log(db, account, persona, 'courtyard_01', 'facility',
                          '在庭院的小茶桌边喝茶', now)
                return True, line, 0, 'chime'
            line = '今天院子里的茶桌收起来啦，去小凉亭喝茶也能听风看雨~'
            self._facility_move(row, 'courtyard_01', 'gazebo', 'gazebo_tea', line, now)
            self._log(db, account, persona, 'courtyard_01', 'facility',
                      '院子里的茶桌收了，转去小凉亭喝茶', now)
            return True, line, 0, 'chime'
        if action == 'play_music':
            line = {
                'spring': '放一张像春风一样轻的唱片，桃花味的旋律慢慢转~',
                'summer': '竹帘外的蝉声配一张清清凉凉的唱片，午后也没那么热啦~',
                'autumn': '唱片里飘出金桂和红枫的味道，秋天就该慢慢听~',
                'winter': '把唱片机调得暖暖的，红泥暖炉边听歌最舒服~',
            }[season]
            self._facility_move(row, DEFAULT_ZONE, 'gramophone',
                                'listening_music', line, now)
            self._log(db, account, persona, DEFAULT_ZONE, 'facility',
                      f'在唱片机边听{SEASON_LABELS[season]}的歌单', now)
            return True, line, 0, 'music'
        if action == 'spin_gacha':
            day = datetime.fromtimestamp(now, TZ_SHANGHAI).date().isoformat()
            if str(feat.get('gacha_day_key') or '') != day:
                feat['gacha_day_key'] = day
                feat['gacha_count_today'] = 0
            count = int(feat.get('gacha_count_today') or 0)
            if count >= GACHA_FREE_DAILY:
                return False, '今天的硬币用完啦，明天再来扭~', 0, ''
            collection = self._gacha_collection(feat)
            digest = hashlib.sha256(
                f'{account}|{persona}|{day}|{count}'.encode('utf-8')).digest()
            prize = GACHA_PRIZES[digest[0] % len(GACHA_PRIZES)]
            if prize not in collection:
                collection.append(prize)
            feat['gacha_collection_json'] = json.dumps(
                collection[:GACHA_KEEP], ensure_ascii=False)
            feat['gacha_count_today'] = count + 1
            line = f'硬币转了一圈，掉出一枚「{prize}」，收藏里又多了一件小宝贝~'
            self._facility_move(row, DEFAULT_ZONE, 'gacha_machine',
                                'react_happy', line, now)
            self._log(db, account, persona, DEFAULT_ZONE, 'facility',
                      f'扭蛋抽到了{prize}', now)
            return True, line, 5, 'gacha'
        if action == 'toggle_seasonal_1f':
            if season == 'summer':
                enabled = not bool(int(feat.get('fan_1f_on') or 0))
                feat['fan_1f_on'] = 1 if enabled else 0
                line = ('打开竹帘边的小电扇，凉风转起来，整个人都松快啦~'
                        if enabled else '关掉小电扇，让屋子安静一会儿~')
                pose = 'sitting_rest' if enabled else 'idle_stretch'
                sfx = 'switch'
            elif season == 'winter':
                enabled = not bool(int(feat.get('brazier_1f_on') or 0))
                feat['brazier_1f_on'] = 1 if enabled else 0
                line = ('把红泥暖炉拨得更旺一点，顺手温一杯热红茶，再烤个橘子~'
                        if enabled else '把暖炉调小一点，屋里留着一点温温的暖气~')
                pose = 'warming_hands'
                sfx = 'switch'
            elif season == 'spring':
                line = '凑近花瓶闻了闻樱桃花，春天的香气轻轻落在肩头~'
                pose = 'sitting_rest'
                sfx = 'chime'
            else:
                line = '拨了拨金桂香炉里的香灰，秋天的甜香慢慢散开~'
                pose = 'sitting_rest'
                sfx = 'chime'
            self._facility_move(row, DEFAULT_ZONE, 'seasonal_comfort_1f',
                                pose, line, now)
            self._log(db, account, persona, DEFAULT_ZONE, 'facility',
                      f'在四季摆件边待了一会儿（{SEASON_LABELS[season]}）', now)
            return True, line, 0, sfx
        if action == 'toggle_lamp_2f':
            enabled = not bool(int(feat.get('lamp_2f_on') or 0))
            feat['lamp_2f_on'] = 1 if enabled else 0
            line = ('打开床头暖光夜灯，二楼一下子变得软乎乎的~'
                    if enabled else '关掉床头灯，留一点窗外的星光就够啦~')
            self._facility_move(row, 'room_2f_01', 'bedside_lamp',
                                'idle_left', line, now)
            self._log(db, account, persona, 'room_2f_01', 'facility',
                      '打开了二楼床头夜灯' if enabled else '关掉了二楼床头夜灯', now)
            return True, line, 0, 'switch'
        if action == 'check_mirror':
            line = {
                'spring': '对着镜子别好小桃花发卡，碎发也乖乖听话啦~',
                'summer': '把碎发别到耳后，编织发饰清清爽爽，夏风都变凉啦~',
                'autumn': '理了理衣领，金桂色的发绳很衬今天的光线~',
                'winter': '把毛线帽和红围巾理理好，二楼暖光里的自己精神满满~',
            }[season]
            self._facility_move(row, 'room_2f_01', 'vanity_mirror',
                                'primp_mirror', line, now)
            self._log(db, account, persona, 'room_2f_01', 'facility',
                      '在梳妆镜前整理今天的发饰', now)
            return True, line, 2, 'chime'
        if action == 'ride_swing':
            line = {
                'spring': '坐在秋千上轻轻晃，春风把纸鸢的影子送到脚边~',
                'summer': '秋千慢慢荡过树影，蝉声在头顶一层一层地响~',
                'autumn': '秋千晃起来的时候，几片红枫从眼前轻轻飞过去~',
                'winter': '裹好围巾坐在秋千上，冬日的阳光落在膝盖上暖融融的~',
            }[season]
            feat['last_swing_at'] = now
            self._facility_move(row, 'courtyard_01', 'garden_swing',
                                'swinging', line, now, seconds=120)
            self._log(db, account, persona, 'courtyard_01', 'facility',
                      '在花园秋千上慢慢荡了一会儿', now)
            return True, line, 0, 'windchime'
        if action == 'play_cat_tree':
            if now - float(feat.get('last_cat_pet_at') or 0) < CAT_PET_COOLDOWN:
                return False, '小团子刚被揉过，先让它缓一小会儿再摸~', 0, ''
            feat['last_cat_pet_at'] = now
            feat['cat_affection'] = int(feat.get('cat_affection') or 0) + 1
            feat['cat_mood'] = 'happy'
            line = '小团子从三层猫爬架上探出脑袋，伸爪和你碰了碰~'
            self._facility_move(row, 'courtyard_01', 'cat_tree',
                                'petting_cat', line, now)
            self._log(db, account, persona, 'courtyard_01', 'facility',
                      '在猫爬架边和小团子玩了一会儿', now)
            return True, line, 2, 'meow'
        if action == 'watch_lotus_jar':
            line = {
                'spring': '青花缸里冒出几枝嫩嫩的荷尖，春天真的来啦~',
                'summer': '满缸荷花开得正好，风一吹，水面都是粉白色的影子~',
                'autumn': '荷梗慢慢枯了，听风穿过残叶，也有另一种安静的美~',
                'winter': '缸面结了一层薄冰，底下的荷根正悄悄等着春天~',
            }[season]
            self._facility_move(row, 'courtyard_01', 'lotus_jar', 'idle_up', line, now)
            self._log(db, account, persona, 'courtyard_01', 'facility',
                      '在荷花缸边看了一会儿水', now)
            return True, line, 0, 'water'
        if action == 'pat_snowman':
            if season != 'winter':
                return False, '雪人只有在冬天才会堆起来哦', 0, ''
            feat['last_snowman_at'] = now
            line = '伸手替小雪人把红围巾理正，它好像也笑得更开心啦~'
            self._facility_move(row, 'courtyard_01', 'winter_snowman',
                                'warming_hands', line, now)
            self._log(db, account, persona, 'courtyard_01', 'facility',
                      '在院子里陪红围巾小雪人待了一会儿', now)
            return True, line, 3, 'pat'
        if action == 'use_telescope':
            if condition in ('rainy', 'stormy', 'snowy'):
                return False, '下雨啦，先把望远镜收好，等天晴再去看星星~', 0, ''
            night = phase in ('night', 'late_night') or datetime.fromtimestamp(
                now, TZ_SHANGHAI).hour >= 19
            if night:
                line = ('顺着望远镜往夜空看，二十八宿像撒开的碎钻，'
                        f'{SEASON_LABELS[season]}的星河真亮~')
            else:
                line = '白天从望远镜里看远处的山和屋瓦，云慢慢飘过去，心也静下来啦~'
            self._facility_move(row, 'rooftop_01', 'telescope',
                                'peeking_telescope', line, now)
            self._log(db, account, persona, 'rooftop_01', 'facility',
                      '在露台用望远镜看了一会儿远处', now)
            return True, line, 0, 'chime'
        if action == 'rooftop_tea':
            line = {
                'spring': '露台茶桌上摆着青团和清茶，春风把茶香吹得软软的~',
                'summer': '倒一杯冰梅汤，配着竹帘外的风，暑气一下退远啦~',
                'autumn': '剥一颗糖栗，配热茶看红枫，秋天的午后刚刚好~',
                'winter': '捧着姜枣茶坐在露台，热气把围巾都熏得暖暖的~',
            }[season]
            self._facility_move(row, 'rooftop_01', 'rooftop_tea_stand',
                                'drinking_tea', line, now)
            self._log(db, account, persona, 'rooftop_01', 'facility',
                      f'在露台四季茶桌边享用了{SEASON_LABELS[season]}茶点', now)
            return True, line, 0, 'eat'
        if action == 'check_wind_vane':
            try:
                wind = float(wind_kmh) if wind_kmh is not None else 0.0
            except (TypeError, ValueError):
                wind = 0.0
            if wind >= 20:
                line = f'风向标转得飞快，{SEASON_LABELS[season]}的风有点大，晾着的被子要看好啦~'
            elif wind > 0:
                line = f'风向标慢慢指着风来的方向，{SEASON_LABELS[season]}的风轻轻的，正好发呆~'
            else:
                line = f'风向标安静地立着，{SEASON_LABELS[season]}的空气像停住了一样~'
            self._facility_move(row, 'rooftop_01', 'wind_vane',
                                'idle_right', line, now)
            self._log(db, account, persona, 'rooftop_01', 'facility',
                      '在屋顶看了看风向标', now)
            return True, line, 0, 'windchime'
        return False, '这个设施现在还不能互动。', 0, ''

    def facility(self, account='', persona_id=DEFAULT_PERSONA, action='', *,
                 item='', group='', default_name='', persona_text='', shared=False,
                 use_slices=True, now=None, arrival=None):
        action = str(action or '')
        if action not in FACILITY_ACTIONS:
            raise WorldError('invalid_action', '这个设施动作不在小世界的清单里。')
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        with self._lock, self.store.connect() as db:
            row = self._ensure_row(db, account, persona, now)
            row = self._decay(db, row, now)
            feat = self._feature_row(db, account, persona, now)
            weather = self._weather(now)
            condition = str(weather.get('condition') or 'sunny')
            phase = _lighting_phase(datetime.fromtimestamp(now, TZ_SHANGHAI).hour)
            season, _auto = resolve_season(self._season_config(db), now)
            if arrival is not None:
                target = self._facility_targets(condition, phase)[action]
                self._check_arrival(arrival, target['zone_id'], target['tile'])
            self._advance_features(db, feat, now, condition, phase, row['pose'],
                                   account, persona)
            accepted, line, bond, sfx = self._run_facility(
                db, row, feat, action, item, now, condition, phase, account, persona,
                season, weather.get('wind_kmh'), arrived=arrival is not None)
            self._save(db, row, now)
            self._save_features(db, feat, now)
        if bond:
            self.note_positive(account, persona, group, cause='world_' + action, now=now)
        if accepted and action == 'pick_book':
            self._note(account, persona, 'world_activity', f'world_book:{now:.3f}',
                       now=now, persona_text=persona_text, shared=shared)
        return dict(ok=True, accepted=accepted, action=action, line=line,
                    bond_gained=bond, sfx=sfx,
                    state=self.state(account, persona, group=group,
                                     default_name=default_name,
                                     persona_text=persona_text, shared=shared,
                                     use_slices=use_slices, now=now))

    def set_season(self, account='', persona_id=DEFAULT_PERSONA, mode='auto', *,
                   group='', default_name='', persona_text='', shared=False,
                   use_slices=True, now=None):
        mode = str(mode or '')
        if mode not in SEASON_MODES:
            raise WorldError('invalid_season',
                             '季节只能选择 auto、spring、summer、autumn 或 winter。')
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        with self._lock, self.store.connect() as db:
            with db:
                db.execute('UPDATE world_season_config SET mode=?,updated_at=? WHERE id=1',
                           (mode, now))
            summary = ('恢复跟随现实季节' if mode == 'auto'
                       else f'主人把小世界切换到了{SEASON_LABELS[mode]}预览')
            self._log(db, account, persona, DEFAULT_ZONE, 'season', summary, now)
        return self.state(account, persona, group=group, default_name=default_name,
                          persona_text=persona_text, shared=shared,
                          use_slices=use_slices, now=now)

    @staticmethod
    def _stats(row, emotion):
        primary = str(emotion.get('primary') or '平静')
        intensity = float(emotion.get('intensity') or .2)
        energy = float(emotion.get('energy') or .6)
        valence = MOOD_VALENCE.get(primary, .5)
        mood_score = int(round(50 + (valence - .5) * 60 + intensity * 20))
        bond = _bond(row.get('bond_exp'))
        return dict(
            mood_primary=primary, mood_intensity=round(intensity, 3),
            mood_score=max(0, min(100, mood_score)),
            energy=round(energy, 3), energy_score=int(round(max(0.0, min(1.0, energy)) * 100)),
            satiety=round(float(row['satiety']), 1), hydration=round(float(row['hydration']), 1),
            comfort=round(float(row['comfort']), 1),
            bond_level=bond['bond_level'], bond_exp=bond['bond_exp'],
            bond_next_exp=bond['bond_next_exp'])

    @staticmethod
    def _items_catalog():
        keys = ('item_id', 'name', 'category', 'satiety', 'hydration',
                'mood_boost', 'energy_boost', 'bond_exp', 'pose', 'anchor_id')
        # Crafted dishes enter through the Godot inventory and bridge instead of the web menu.
        return [
            {key: item[key] for key in keys}
            for item in WORLD_ITEMS.values()
            if not item['item_id'].startswith('item_dish_')
        ]

    def _decors(self, db, account, persona, zone_id):
        rows = db.execute('SELECT * FROM world_room_decors WHERE bot_account=? AND persona_id=? '
                          'AND zone_id=?', (account, persona, zone_id)).fetchall()
        stored = {row['slot_id']: dict(row) for row in rows}
        result = []
        for item in DEFAULT_DECORS:
            value = stored.pop(item['slot_id'], None)
            result.append(dict(slot_id=item['slot_id'],
                               title=(value or {}).get('title') or item['title'],
                               ref_type=(value or {}).get('ref_type', ''),
                               ref_id=(value or {}).get('ref_id', ''),
                               preview_text=(value or {}).get('preview_text') or item['preview_text']))
        for slot_id, value in stored.items():
            result.append(dict(slot_id=slot_id, title=value.get('title', ''),
                               ref_type=value.get('ref_type', ''), ref_id=value.get('ref_id', ''),
                               preview_text=value.get('preview_text', '')))
        return result

    def _decor_previews(self, account, group):
        if not account or not re.fullmatch(r'[0-9]+', str(group)):
            return {}
        from .daily_poster import POSTERS_DIR

        previews = {}
        # The poster filename contains the selected group's identifier.
        pattern = re.compile(rf'group_{group}-(\d+)-[0-9a-f]+\.png')
        posters = [p.name for p in POSTERS_DIR.glob(f'group_{group}-*.png') if pattern.fullmatch(p.name)]
        if posters:
            newest = max(posters, key=lambda name: int(pattern.fullmatch(name)[1]))
            previews['wall_poster_slot'] = '/api/admin/daily/poster-image/' + newest
        if self._access is not None:
            try:
                with self._access.connect() as db:
                    item = db.execute(
                        "SELECT grant_id,account,digest FROM sticker_library "
                        "WHERE source_cid=? AND origin LIKE 'workshop:%' AND local_bytes>0 "
                        "ORDER BY updated DESC LIMIT 1",
                        (self._emotion_conversation(account, group),),
                    ).fetchone()
            except sqlite3.OperationalError:
                item = None
            if item:
                query = urlencode(dict(grant_id=item['grant_id'], account=item['account'], sha256=item['digest']))
                previews['easel_meme_slot'] = '/api/admin/daily/sticker-original?' + query
        return previews

    def _recent_logs(self, db, account, persona, limit=20):
        rows = db.execute('SELECT id,action_type,summary,at FROM world_activity_log '
                          'WHERE bot_account=? AND persona_id=? ORDER BY at DESC,id DESC LIMIT ?',
                          (account, persona, max(1, min(int(limit), 50)))).fetchall()
        return [dict(row) for row in rows]

    def _snapshot(self, row, now, *, group='', default_name='', persona_text='',
                  shared=False, use_slices=True):
        account, persona = row['bot_account'], row['persona_id']
        current = self._slice(account, persona, now, default_name=default_name,
                              persona_text=persona_text, shared=shared, use_slices=use_slices)
        heartflow = self._heartflow(group, now)
        weather = self._weather(now)
        position = self._derive(row, now, account, persona, group, current, heartflow,
                                weather=weather)
        emotion = self._emotion(account, persona, group)
        local = datetime.fromtimestamp(now, TZ_SHANGHAI)
        with self.store.connect() as db:
            decors = self._decors(db, account, persona, position['zone_id'])
            features = self._features_payload(db, account, persona, now,
                                              position=position, weather=weather,
                                              group=group)
            recent_logs = self._recent_logs(db, account, persona)
            season_mode = self._season_config(db)
        season, auto_season = resolve_season(season_mode, now)
        season_payload = dict(season=season, season_label=SEASON_LABELS[season],
                              mode=season_mode, auto_season=auto_season,
                              auto_season_label=SEASON_LABELS[auto_season],
                              theme_hint=SEASON_THEME_HINTS[season])
        try:
            from .life import persona_name
            name = persona_name(persona_text, fallback=default_name or DEFAULT_NAME) if persona_text else (default_name or DEFAULT_NAME)
        except Exception:
            name = default_name or DEFAULT_NAME
        zones = {key: dict(zone_id=zone['zone_id'], title=zone['title'],
                           width_tiles=zone['width_tiles'],
                           height_tiles=zone['height_tiles'],
                           map_asset=zone['map_asset'])
                 for key, zone in ZONES.items()}
        preview_urls = self._decor_previews(account, group)
        return dict(
            contract_version=CONTRACT_VERSION,
            server_time=now,
            beijing_time=local.strftime('%H:%M'),
            lighting_phase=_lighting_phase(local.hour),
            season=season_payload,
            moon=_moon_phase(now),
            character=dict(name=name or DEFAULT_NAME, persona_id=persona,
                           zone_id=position['zone_id'], anchor_id=position['anchor_id'],
                           tile=position['tile'], facing=position['facing'],
                           pose=position['pose'], expression=position['expression'],
                           thought_bubble=position['thought_bubble'],
                           bubble_source=position['bubble_source'],
                           override_remaining_sec=position['override_remaining_sec']),
            stats=self._stats(row, emotion),
            current_slice=dict(day_key=current['day_key'],
                               slot_index=current['active_slot'],
                               slot_label=current['slot_label'], title=current['title'],
                               activity=current['activity'], detail=current['detail'],
                               dynamic_note=current['dynamic_note']),
            zone=self._zone_payload(position['zone_id']),
            zones=zones,
            features=features,
            facility_targets=self._facility_targets(
                str(weather.get('condition') or 'sunny'),
                _lighting_phase(local.hour)),
            items_catalog=self._items_catalog(),
            decors=[{**decor, 'preview_url': preview_urls.get(decor['slot_id'], '')} for decor in decors],
            recent_logs=recent_logs)

    # ---- public read ----------------------------------------------------
    def state(self, account='', persona_id=DEFAULT_PERSONA, *, group='', default_name='',
              persona_text='', shared=False, use_slices=True, now=None):
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        with self._lock, self.store.connect() as db:
            row = self._ensure_row(db, account, persona, now)
            row = self._decay(db, row, now)
            self._save(db, row, now)
        return self._snapshot(row, now, group=group, default_name=default_name,
                              persona_text=persona_text, shared=shared,
                              use_slices=use_slices)

    def snapshot(self, account='', persona_id=DEFAULT_PERSONA, *, group='', default_name='',
                 persona_text='', shared=False, use_slices=True, now=None):
        """Read-only projection with decay & live activity derived without DB writes."""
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
                       satiety=80.0, hydration=80.0, comfort=90.0, bond_exp=0, bond_level=1,
                       override_anchor='', override_pose='', override_line='', override_until=0.0,
                       override_zone='', last_fed_at=0.0, last_interacted_at=0.0,
                       updated_at=now, created_at=now)
        else:
            row = dict(stored)
            hours = _effective_hours(row.get('updated_at') or now, now)
            if hours > 0:
                row['satiety'] = min(STAT_CEILING, max(STAT_FLOOR,
                                     float(row['satiety']) - SATIETY_DECAY_PER_HOUR * hours))
                row['hydration'] = min(STAT_CEILING, max(STAT_FLOOR,
                                       float(row['hydration']) - HYDRATION_DECAY_PER_HOUR * hours))
            if float(row.get('override_until') or 0) <= now:
                row['override_anchor'] = ''
                row['override_pose'] = ''
                row['override_line'] = ''
                row['override_until'] = 0.0
                row['override_zone'] = ''
        return self._snapshot(row, now, group=group, default_name=default_name,
                              persona_text=persona_text, shared=shared,
                              use_slices=use_slices)

    # ---- public writes --------------------------------------------------
    def apply_action(self, account, persona_id, anchor_id, pose, *, line='',
                     duration_sec=900, log_summary='', zone_id='', now=None):
        """Set one cross-zone override without sending anything to the group."""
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
            self._save(db, row, now)
            summary = log_summary or ('自己决定去' + anchor['label'] +
                                      ('：' + POSE_LABELS[pose] if pose in POSE_LABELS else ''))
            self._log(db, account, persona, target_zone, 'activity', summary, now)
        return dict(anchor_id=anchor_id, pose=pose, zone_id=target_zone,
                    line=text, until=now + duration)

    def feed(self, account, persona_id, item_id, *, group='', default_name='',
             persona_text='', shared=False, use_slices=True, actor_label='',
             food_label='', source='web', now=None, arrival=None):
        item = WORLD_ITEMS.get(str(item_id or ''))
        if item is None:
            raise WorldError('invalid_item', '没有这种茶点或饮品。')
        self._check_arrival(arrival, DEFAULT_ZONE, ZONES[DEFAULT_ZONE]['anchors'][item['anchor_id']]['tile'])
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        actor = safe_text(actor_label, 20) or ('群友' if source == 'group' else '主人')
        extra_food = safe_text(food_label, 24)
        display_name = (f'{extra_food}（{item["name"]}）'
                        if extra_food and extra_food != item['name'] else item['name'])
        craving = False
        gained = 0
        with self._lock, self.store.connect() as db:
            row = self._ensure_row(db, account, persona, now)
            row = self._decay(db, row, now)
            try:
                wanted = db.execute(
                    'SELECT craving_item,craving_until FROM world_autonomy_state '
                    'WHERE bot_account=? AND persona_id=?', (account, persona)).fetchone()
                craving = bool(wanted and wanted['craving_item'] == item_id
                               and float(wanted['craving_until'] or 0) > now)
            except sqlite3.OperationalError:
                craving = False
            if item['category'] == 'snack' and float(row['satiety']) >= FEED_FULL:
                accepted, line = False, FULL_SNACK_LINE
            elif item['category'] == 'drink' and float(row['hydration']) >= FEED_FULL:
                accepted, line = False, FULL_DRINK_LINE
            else:
                accepted, line = True, item['line']
                gain = int(item['bond_exp']) * (CRAVING_BOND_MULTIPLIER if craving else 1)
                row['satiety'] = min(STAT_CEILING, max(0.0, float(row['satiety']) + item['satiety']))
                row['hydration'] = min(STAT_CEILING, max(0.0, float(row['hydration']) + item['hydration']))
                row['comfort'] = min(STAT_CEILING, float(row['comfort']) +
                                     (item['mood_boost'] + item['energy_boost']) * 10)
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
            self._save(db, row, now)
            if accepted:
                if craving:
                    with db:
                        db.execute("UPDATE world_autonomy_state SET craving_item='',"
                                   'craving_until=0,updated_at=? WHERE bot_account=? AND persona_id=?',
                                   (now, account, persona))
                    self._log(db, account, persona, row['zone_id'], 'feed',
                              f'心想事成：{actor}投喂了心心念念的{display_name}', now)
                else:
                    prefix = '在群聊里享用了' if source == 'group' else '享用了'
                    self._log(db, account, persona, row['zone_id'], 'feed',
                              f'{prefix}{actor}投喂的{display_name}', now)
        if accepted:
            slice_action = 'world_group_feed' if source == 'group' else 'world_feed'
            self._note(account, persona, slice_action, f'world_feed:{now:.3f}:{item_id}',
                       now=now, persona_text=persona_text, shared=shared)
            self.note_positive(account, persona, group, cause='world_feed', now=now)
        return dict(accepted=accepted, line=line, craving=craving, bond_gained=gained,
                    item=dict(item_id=item['item_id'], name=display_name,
                              category=item['category'], pose=item['pose'],
                              anchor_id=item['anchor_id']),
                    state=self.state(account, persona, group=group, default_name=default_name,
                                     persona_text=persona_text, shared=shared,
                                     use_slices=use_slices, now=now))

    def interact(self, account, persona_id, part, *, local_only=True, group='',
                 request_id='', paid_call=None, default_name='', persona_text='',
                 shared=False, use_slices=True, actor_label='', source='web', now=None):
        if part not in INTERACT_LINES:
            raise WorldError('invalid_part', '只能摸摸头、碰碰手或戳戳脸。')
        if not local_only and not _STAGE_ID.fullmatch(str(request_id or '')):
            raise WorldError('invalid_request', '外部推理互动需要 8–64 位 request_id。')
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        actor = safe_text(actor_label, 20) or ('群友' if source == 'group' else '主人')
        part_cn = {'head': '摸摸头', 'hand': '牵牵手', 'trunk': '戳戳脸'}.get(part, part)
        with self._lock, self.store.connect() as db:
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
        line, billed, paid_state = self._local_line(part, persona, now), False, 'local'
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
            row = self._ensure_row(db, account, persona, now)
            row = self._decay(db, row, now)
            if now - float(row.get('last_interacted_at') or 0) < INTERACT_COOLDOWN:
                raced = True
                self._save(db, row, now)
            else:
                row['bond_exp'] = int(row['bond_exp']) + INTERACT_BOND
                row['last_interacted_at'] = now
                row['override_anchor'] = row['anchor_id']
                row['override_pose'] = pose
                row['override_line'] = line
                row['override_until'] = now + INTERACT_SECONDS
                row['override_zone'] = row['zone_id']
                self._save(db, row, now)
                log_text = (f'在群聊里和{actor}互动：{part_cn}'
                            if source == 'group' else f'和主人在房间里互动：{part}')
                self._log(db, account, persona, row['zone_id'], 'interact', log_text, now)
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
                 zone_id='', now=None, arrival=None, detail=''):
        if pose not in POSES:
            raise WorldError('invalid_pose', '这个动作不在小世界的动作表里。')
        try:
            duration = int(duration_sec)
        except (TypeError, ValueError):
            raise WorldError('invalid_duration', '活动时长必须是整数秒。') from None
        if not ACTIVITY_MIN_SECONDS <= duration <= ACTIVITY_MAX_SECONDS:
            raise WorldError('invalid_duration', '活动时长需要在 15 到 1800 秒之间。')
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        clean_detail = safe_text(detail, 60) if isinstance(detail, str) and detail.strip() else ''
        with self._lock, self.store.connect() as db:
            row = self._ensure_row(db, account, persona, now)
            row = self._decay(db, row, now)
            target_zone, anchor_id = self._resolve_anchor(anchor_id, zone_id, row['zone_id'])
            anchor = ZONES[target_zone]['anchors'][anchor_id]
            self._check_arrival(arrival, target_zone, anchor['tile'])
            row['zone_id'] = target_zone
            row['anchor_id'] = anchor_id
            row['tile_x'], row['tile_y'] = int(anchor['tile'][0]), int(anchor['tile'][1])
            row['override_anchor'] = anchor_id
            row['override_pose'] = pose
            row['override_line'] = POSE_BUBBLE.get(pose, '')
            row['override_until'] = now + duration
            row['override_zone'] = target_zone
            row['comfort'] = min(STAT_CEILING, float(row['comfort']) + 2.0)
            self._save(db, row, now)
            if pose == 'harvesting_crops':
                summary = f'在{anchor["label"]}收获：{clean_detail}' if clean_detail else f'在{anchor["label"]}收获作物'
            elif pose == 'watering_plants':
                summary = f'在{anchor["label"]}浇水（{clean_detail}）' if clean_detail else f'在{anchor["label"]}浇水'
            else:
                summary = f'在{anchor["label"]}活动：{POSE_LABELS.get(pose, pose)}'
            self._log(db, account, persona, target_zone, 'activity', summary, now)
        self._note(account, persona, 'world_activity', f'world_activity:{now:.3f}:{anchor_id}',
                   now=now, persona_text=persona_text, shared=shared)
        return dict(ok=True, state=self.state(account, persona, group=group, default_name=default_name,
                                              persona_text=persona_text, shared=shared,
                                              use_slices=use_slices, now=now))

    def portal(self, account, persona_id, portal_id, *, from_zone='', group='',
               default_name='', persona_text='', shared=False, use_slices=True,
               now=None, arrival=None):
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        requested = str(from_zone or '')
        if requested and requested not in ZONES:
            raise WorldError('invalid_portal', '这个区域没有可用的传送门。')
        portal_id = str(portal_id or '')
        with self._lock, self.store.connect() as db:
            row = self._ensure_row(db, account, persona, now)
            row = self._decay(db, row, now)
            self._save(db, row, now)
            current_zone = self._zone(row['zone_id'])
            portal = None
            if requested:
                portal = next((item for item in ZONES[requested]['portals']
                               if item['portal_id'] == portal_id), None)
            if portal is None and arrival is None:
                portal = next((item for item in current_zone['portals']
                               if item['portal_id'] == portal_id), None)
            if portal is None and arrival is None:
                portal = next((item for key in ZONE_ORDER
                               for item in ZONES[key]['portals']
                               if item['portal_id'] == portal_id), None)
        if portal is None:
            raise WorldError('invalid_portal', '当前房间没有这个传送门。')
        self._check_arrival(arrival, portal['from_zone'], portal['tile'])
        if not portal.get('unlocked'):
            return dict(moved=False, reason='locked', message=portal.get('unlock_hint', ''),
                        state=self.state(account, persona, group=group, default_name=default_name,
                                         persona_text=persona_text, shared=shared,
                                         use_slices=use_slices, now=now))
        target = self._zone(portal['target_zone'])
        tile = portal.get('target_tile') or target['spawn_tile']
        tile_xy = [int(tile[0]), int(tile[1])]
        anchor = next(
            (name for name, spec in target['anchors'].items()
             if list(spec['tile']) == tile_xy),
            'door_mat' if 'door_mat' in target['anchors'] else next(iter(target['anchors']), ''),
        )
        line = f'来到{target["title"]}啦~'
        with self._lock, self.store.connect() as db:
            row = self._ensure_row(db, account, persona, now)
            row['zone_id'] = target['zone_id']
            row['tile_x'], row['tile_y'] = int(tile[0]), int(tile[1])
            row['anchor_id'] = anchor or 'center_rug'
            row['pose'] = 'idle_down'
            row['override_anchor'] = anchor or 'center_rug'
            row['override_pose'] = 'idle_down'
            row['override_line'] = line
            row['override_until'] = now + PORTAL_SECONDS
            row['override_zone'] = target['zone_id']
            self._save(db, row, now)
            self._log(db, account, persona, target['zone_id'], 'activity',
                      f'推门去了{target["title"]}', now)
        return dict(moved=True, state=self.state(account, persona, group=group,
                                                 default_name=default_name, persona_text=persona_text,
                                                 shared=shared, use_slices=use_slices, now=now))

    @staticmethod
    def _input_available(feat, inventory, inputs):
        for item_id, count in inputs.items():
            if int(inventory.get(item_id) or 0) < int(count):
                return False
        return True

    @staticmethod
    def _consume_inputs(feat, inventory, inputs):
        for item_id, count in inputs.items():
            inventory[item_id] = int(inventory.get(item_id) or 0) - int(count)

    def manor_action(self, account='', persona_id=DEFAULT_PERSONA, action='', *,
                     slot_id=0, crop_id='', recipe_id='', count=1, group='',
                     default_name='', persona_text='', shared=False,
                     use_slices=True, now=None):
        action = str(action or '')
        allowed = (
            'till', 'unlock_all_starter', 'plant', 'water', 'water_all',
            'harvest', 'harvest_all', 'toggle_sprinkler', 'collect_honey',
            'shake_orchard', 'restock_seeds', 'compost_boost',
            'ferment_start', 'ferment_collect', 'craft_pastry',
            'serve_treat', 'upgrade_basement',
        )
        if action not in allowed:
            raise WorldError('invalid_action', '后院/地下室动作不在清单里。')
        now = self._now(now)
        account, persona = self._scope(account, persona_id)
        slot_id = int(slot_id or 0)
        try:
            count = max(1, min(24, int(count or 1)))
        except (TypeError, ValueError):
            count = 1
        note_feed = False
        treated_item = ''
        with self._lock, self.store.connect() as db:
            row = self._ensure_row(db, account, persona, now)
            row = self._decay(db, row, now)
            feat = self._feature_row(db, account, persona, now)
            self._ensure_v8_state(feat, now)
            condition = str(self._weather(now).get('condition') or 'sunny')
            season, _ = resolve_season(self._season_config(db), now)
            self._advance_backyard(feat, now, condition)
            self._advance_ferment(feat, now)
            plots = _load_json_list(feat.get('backyard_plots_json'), 48)
            inventory = self._inventory(feat)
            meta = self._backyard_meta(feat)
            accepted = True
            cooldown_sec = 0
            line, sfx = '', 'chime'
            if action == 'till':
                plot = next((item for item in plots
                             if int(item.get('slot_id') or 0) == slot_id), None)
                if plot is None:
                    raise WorldError('invalid_slot', '后院没有这个编号的田垄。')
                if plot.get('unlocked'):
                    raise WorldError('already_unlocked', '这块田垄已经开垦过啦。')
                plot['unlocked'] = True
                line = f'挥起小锄头把第 {slot_id} 块田垄翻松，泥土香一下冒出来啦~'
                sfx = 'water'
                self._facility_move(row, BACKYARD_ZONE, 'farm_patch_center', 'watering_plants', line, now)
            elif action == 'unlock_all_starter':
                unlocked = 0
                for item in plots:
                    if not item.get('unlocked'):
                        item['unlocked'] = True
                        unlocked += 1
                line = (f'一口气把剩余 {unlocked} 块后院田垄也全翻整好啦，随时都能大片播种~'
                        if unlocked else '后院 24 块田垄已经全部开垦完毕啦~')
                sfx = 'water'
                self._facility_move(row, BACKYARD_ZONE, 'farm_patch_center', 'watering_plants', line, now)
            elif action == 'plant':
                crop = BACKYARD_CROPS.get(str(crop_id or ''))
                if crop is None:
                    raise WorldError('invalid_crop', '小园子里没有这种作物。')
                targets = []
                if slot_id:
                    target = next((item for item in plots
                                   if int(item.get('slot_id') or 0) == slot_id), None)
                    if target is None:
                        raise WorldError('invalid_slot', '后院没有这个编号的田垄。')
                    if not target.get('unlocked'):
                        raise WorldError('locked_plot', '这块田垄还没开垦，先翻土吧。')
                    if target.get('crop_id'):
                        raise WorldError('occupied_plot', '这块田垄已经种着作物啦。')
                    targets = [target]
                else:
                    targets = [item for item in plots
                               if item.get('unlocked') and not item.get('crop_id')][:count]
                if not targets:
                    raise WorldError('no_empty_plot', '没有空着的已开垦田垄可以播种。')
                seed = crop['seed_id']
                if int(inventory.get(seed) or 0) < len(targets):
                    raise WorldError('insufficient_seeds',
                                     f'{crop["name"]}种子不够啦，点一下农具木棚可以免费补充种子~')
                inventory[seed] -= len(targets)
                auto_water = meta['sprinkler_active'] or condition in ('rainy', 'stormy')
                grow = self._crop_grow_seconds(crop)
                for target in targets:
                    target['crop_id'] = crop['crop_id']
                    target['stage'] = 0
                    target['planted_at'] = now
                    target['watered_at'] = now if auto_water else 0
                    target['next_stage_at'] = (now + grow) if auto_water else 0
                line = (f'把{crop["name"]}种子播进 {len(targets)} 块田垄，洒水器正细细淋水呢~'
                        if auto_water else f'把{crop["name"]}种子播进 {len(targets)} 块田垄，记得去水井浇水~')
                sfx = 'note'
                self._facility_move(row, BACKYARD_ZONE, 'farm_patch_center', 'watering_plants', line, now)
            elif action in ('water', 'water_all'):
                targets = []
                if action == 'water_all':
                    targets = [item for item in plots
                               if item.get('crop_id') and int(item.get('stage') or 0) < 3]
                else:
                    target = next((item for item in plots
                                   if int(item.get('slot_id') or 0) == slot_id), None)
                    if target is None:
                        raise WorldError('invalid_slot', '后院没有这个编号的田垄。')
                    if not target.get('crop_id'):
                        raise WorldError('empty_plot', '这块田垄还没有种作物。')
                    targets = [target]
                if not targets:
                    accepted = False
                    line = '现在田垄都湿润润的，暂不需要浇水，顺手打一桶清凉井水润润嗓子~'
                    row['hydration'] = min(STAT_CEILING, float(row['hydration']) + 6.0)
                    sfx = 'water'
                else:
                    for target in targets:
                        crop = BACKYARD_CROPS.get(str(target.get('crop_id') or ''))
                        target['watered_at'] = now
                        target['next_stage_at'] = now + self._crop_grow_seconds(crop)
                    line = f'从石砌水井提来清冽山泉浇了 {len(targets)} 块田垄，叶子都亮晶晶的~'
                    sfx = 'water'
                self._facility_move(row, BACKYARD_ZONE,
                                    'farm_well' if action == 'water_all' else 'farm_patch_center',
                                    'watering_plants', line, now)
            elif action == 'toggle_sprinkler':
                meta['sprinkler_active'] = not meta['sprinkler_active']
                self._save_backyard_meta(feat, meta)
                if meta['sprinkler_active']:
                    watered = 0
                    for target in plots:
                        if target.get('crop_id') and int(target.get('stage') or 0) < 3 and not float(target.get('watered_at') or 0):
                            crop = BACKYARD_CROPS.get(str(target.get('crop_id') or ''))
                            target['watered_at'] = now
                            target['next_stage_at'] = now + self._crop_grow_seconds(crop)
                            watered += 1
                    line = (f'咔哒！发条洒水器转起来了，水花洒向田垄并顺便润湿了 {watered} 块作物~'
                            if watered else '咔哒！发条洒水器开启自动转圈洒水，以后新播的种子也会自动浇水~')
                    sfx = 'water'
                else:
                    line = '轻轻拧紧发条开关，发条洒水器先停下歇一歇啦~'
                    sfx = 'switch'
                self._facility_move(row, BACKYARD_ZONE, 'farm_patch_center', 'watering_plants', line, now)
            elif action in ('harvest', 'harvest_all'):
                targets = []
                if action == 'harvest_all':
                    targets = [item for item in plots
                               if int(item.get('stage') or 0) >= 3]
                else:
                    target = next((item for item in plots
                                   if int(item.get('slot_id') or 0) == slot_id), None)
                    if target is None:
                        raise WorldError('invalid_slot', '后院没有这个编号的田垄。')
                    if int(target.get('stage') or 0) < 3:
                        raise WorldError('not_mature', '这块田垄的作物还没熟透。')
                    targets = [target]
                if not targets:
                    raise WorldError('nothing_to_harvest', '现在没有成熟的作物。')
                gained = {}
                for target in targets:
                    for key, value in self._harvest_plot(feat, target, now).items():
                        gained[key] = gained.get(key, 0) + int(value)
                summary = '、'.join(f'{HOMESTEAD_ITEM_NAMES.get(key, key)}+{value}'
                                    for key, value in gained.items())
                line = f'收获了 {len(targets)} 块田垄：{summary}，全部送进地下室地窖啦~'
                sfx = 'eat'
                inventory = self._inventory(feat)
                self._facility_move(row, BACKYARD_ZONE, 'farm_patch_center', 'watering_plants', line, now)
            elif action == 'collect_honey':
                remain = int(max(0, math.ceil(meta['honey_ready_at'] - now)))
                if remain > 0:
                    accepted = False
                    cooldown_sec = remain
                    line = f'三座木蜂箱的小蜜蜂还在忙着酿蜜呀，等 {remain} 秒再来取~'
                    sfx = 'chime'
                else:
                    honey_gain = 3 if season in ('spring', 'summer') else 2
                    inventory['raw_honey'] = int(inventory.get('raw_honey') or 0) + honey_gain
                    meta['honey_ready_at'] = now + 90.0
                    self._save_backyard_meta(feat, meta)
                    line = f'戴着小草帽从三座木蜂箱采出一大罐金灿灿的百花蜂蜜（蜂蜜 +{honey_gain}）~'
                    sfx = 'gacha'
                self._facility_move(row, BACKYARD_ZONE, 'beehives', 'sitting_rest', line, now)
            elif action == 'shake_orchard':
                remain = int(max(0, math.ceil(meta['orchard_ready_at'] - now)))
                if remain > 0:
                    accepted = False
                    cooldown_sec = remain
                    line = f'苹果树和梨树刚晃过一轮，等 {remain} 秒再摇一次吧~'
                    sfx = 'windchime'
                else:
                    inventory['raw_strawberry'] = int(inventory.get('raw_strawberry') or 0) + 2
                    inventory['raw_blueberry'] = int(inventory.get('raw_blueberry') or 0) + 1
                    inventory['raw_herb'] = int(inventory.get('raw_herb') or 0) + 2
                    inventory['fresh_milk'] = int(inventory.get('fresh_milk') or 0) + 1
                    meta['orchard_ready_at'] = now + 90.0
                    self._save_backyard_meta(feat, meta)
                    line = '啪嗒啪嗒摇晃四季果树，篮子里落满鲜果、香草与清晨送来的温鲜奶~'
                    sfx = 'windchime'
                self._facility_move(row, BACKYARD_ZONE, 'orchard_trees', 'shaking_tree', line, now)
            elif action == 'restock_seeds':
                remain = int(max(0, math.ceil(meta['restock_ready_at'] - now)))
                any_empty_seed = any(int(inventory.get(s) or 0) <= 0 for s in SEED_ITEMS)
                if remain > 0 and not any_empty_seed:
                    accepted = False
                    cooldown_sec = remain
                    line = f'农具木棚里种子和面粉都还满满当当的，{remain} 秒后再整理也不迟~'
                    sfx = 'note'
                else:
                    added = []
                    mins = dict(seed_strawberry=4, seed_wheat=4, seed_blueberry=3,
                                seed_pumpkin=3, flour_bag=3, fresh_milk=2, raw_herb=2)
                    for key, floor in mins.items():
                        cur = int(inventory.get(key) or 0)
                        if cur < floor:
                            diff = floor - cur
                            inventory[key] = floor
                            added.append(f'{HOMESTEAD_ITEM_NAMES.get(key, key)}+{diff}')
                    meta['restock_ready_at'] = now + 120.0
                    self._save_backyard_meta(feat, meta)
                    line = (f'打开农具木棚的小木抽屉补齐了种子与干粮：{"、".join(added)}~'
                            if added else '整理了一遍农具木棚，每一袋种子和面粉都排得整整齐齐~')
                    sfx = 'note'
                self._facility_move(row, BACKYARD_ZONE, 'tool_shed', 'idle_up', line, now)
            elif action == 'compost_boost':
                remain = int(max(0, math.ceil(meta['compost_ready_at'] - now)))
                growing = [item for item in plots
                           if item.get('crop_id') and int(item.get('stage') or 0) < 3]
                if remain > 0:
                    accepted = False
                    cooldown_sec = remain
                    line = f'堆肥木箱里的暖肥正在发酵中，等 {remain} 秒后又能撒一遍啦~'
                    sfx = 'chime'
                elif not growing:
                    accepted = False
                    line = '田垄里还没有正在生长的作物，等播好种子浇了水再来施生态有机肥~'
                    sfx = 'chime'
                else:
                    for item in growing:
                        crop = BACKYARD_CROPS.get(str(item.get('crop_id') or ''))
                        if not float(item.get('watered_at') or 0):
                            item['watered_at'] = now
                            item['next_stage_at'] = now + self._crop_grow_seconds(crop)
                        item['next_stage_at'] = float(item.get('next_stage_at') or now) - 75.0
                    meta['compost_ready_at'] = now + 60.0
                    self._save_backyard_meta(feat, meta)
                    line = f'从堆肥木箱挖出暖融融的果皮腐殖肥撒向 {len(growing)} 块作物，嫩芽蹭蹭往上蹿~'
                    sfx = 'water'
                self._facility_move(row, BACKYARD_ZONE, 'compost_bin', 'watering_plants', line, now)
            elif action == 'ferment_start':
                recipe = FERMENT_RECIPES.get(str(recipe_id or ''))
                if recipe is None:
                    raise WorldError('invalid_recipe', '发酵坊没有这个配方。')
                barrels = _load_json_list(feat.get('ferment_slots_json'), 8)
                barrel = None
                if slot_id:
                    barrel = next((item for item in barrels
                                   if int(item.get('barrel_id') or 0) == slot_id), None)
                if barrel is None or barrel.get('status') != 'empty':
                    barrel = next((item for item in barrels
                                   if item.get('status') == 'empty'), None)
                if barrel is None:
                    raise WorldError('no_empty_barrel', '四座发酵桶都在忙，先收一批吧。')
                option = next((inputs for inputs in recipe['input_options']
                               if self._input_available(feat, inventory, inputs)), None)
                if option is None:
                    raise WorldError('insufficient_ingredients', '发酵原料还不够，先回后院收点作物或晃一晃果树吧。')
                self._consume_inputs(feat, inventory, option)
                barrel['recipe_id'] = recipe['recipe_id']
                barrel['status'] = 'fermenting'
                barrel['started_at'] = now
                barrel['finish_at'] = now + recipe['duration_sec']
                feat['ferment_slots_json'] = json.dumps(barrels, ensure_ascii=False)
                line = recipe['line']
                sfx = 'chime'
                self._facility_move(row, BASEMENT_ZONE, 'ferment_barrels', 'pondering', line, now)
            elif action == 'ferment_collect':
                barrels = _load_json_list(feat.get('ferment_slots_json'), 8)
                targets = []
                for barrel in barrels:
                    if barrel.get('status') != 'ready':
                        continue
                    if slot_id and int(barrel.get('barrel_id') or 0) != slot_id:
                        continue
                    targets.append(barrel)
                if not targets:
                    raise WorldError('nothing_to_collect', '还没有发酵完成的橡木桶。')
                gained = {}
                for barrel in targets:
                    recipe = FERMENT_RECIPES.get(str(barrel.get('recipe_id') or ''))
                    if recipe:
                        for key, value in recipe['outputs'].items():
                            inventory[key] = int(inventory.get(key) or 0) + int(value)
                            gained[key] = gained.get(key, 0) + int(value)
                    barrel['recipe_id'] = ''
                    barrel['status'] = 'empty'
                    barrel['started_at'] = 0
                    barrel['finish_at'] = 0
                feat['ferment_slots_json'] = json.dumps(barrels, ensure_ascii=False)
                summary = '、'.join(f'{HOMESTEAD_ITEM_NAMES.get(key, key)}+{value}'
                                    for key, value in gained.items())
                line = f'打开橡木桶，收获了{summary}，整间地窖都香香的~'
                sfx = 'eat'
                self._facility_move(row, BASEMENT_ZONE, 'ferment_barrels', 'react_happy', line, now)
            elif action == 'craft_pastry':
                recipe = CRAFT_RECIPES.get(str(recipe_id or ''))
                if recipe is None:
                    raise WorldError('invalid_recipe', '厨房没有这个点心配方。')
                made = 0
                for _ in range(count):
                    option = next((inputs for inputs in recipe['input_options']
                                   if self._input_available(feat, inventory, inputs)), None)
                    if option is None:
                        break
                    self._consume_inputs(feat, inventory, option)
                    for key, value in recipe['outputs'].items():
                        inventory[key] = int(inventory.get(key) or 0) + int(value)
                    made += 1
                if made <= 0:
                    raise WorldError('insufficient_ingredients', '厨房原料还不够，先去后院收点作物或从木棚补给吧。')
                line = f'照着食谱做了 {made} 盘{recipe["name"]}，热乎乎的香气飘满一楼~'
                sfx = 'oven'
                self._facility_move(row, DEFAULT_ZONE, 'kitchen_oven', 'baking', line, now)
            elif action == 'serve_treat':
                treat_id = str(recipe_id or crop_id or '')
                spec = HOMESTEAD_TREAT_STATS.get(treat_id)
                if spec is None:
                    raise WorldError('invalid_treat', '食谱柜里没有这种手作茶点。')
                if int(inventory.get(treat_id) or 0) <= 0:
                    raise WorldError('insufficient_items', f'地窖里还没有 {spec["name"]}，先烤一盘或去后院摘吧~')
                if spec['category'] == 'snack' and float(row['satiety']) >= FEED_FULL:
                    accepted = False
                    line = FULL_SNACK_LINE
                    sfx = 'chime'
                elif spec['category'] == 'drink' and float(row['hydration']) >= FEED_FULL:
                    accepted = False
                    line = FULL_DRINK_LINE
                    sfx = 'chime'
                else:
                    craving = False
                    try:
                        wanted = db.execute(
                            'SELECT craving_item,craving_until FROM world_autonomy_state '
                            'WHERE bot_account=? AND persona_id=?', (account, persona)).fetchone()
                        craving = bool(wanted and wanted['craving_item'] == treat_id
                                       and float(wanted['craving_until'] or 0) > now)
                    except sqlite3.OperationalError:
                        craving = False
                    inventory[treat_id] = int(inventory.get(treat_id) or 0) - 1
                    gain = int(spec['bond_exp']) * (CRAVING_BOND_MULTIPLIER if craving else 1)
                    row['satiety'] = min(STAT_CEILING, float(row['satiety']) + spec['satiety'])
                    row['hydration'] = min(STAT_CEILING, float(row['hydration']) + spec['hydration'])
                    row['comfort'] = min(STAT_CEILING, float(row['comfort']) + spec['comfort'])
                    row['bond_exp'] = int(row['bond_exp']) + gain
                    row['last_fed_at'] = now
                    line = CRAVING_LINE.format(name=spec['name']) if craving else spec['line']
                    sfx = 'eat'
                    note_feed = True
                    treated_item = treat_id
                    if craving:
                        with db:
                            db.execute("UPDATE world_autonomy_state SET craving_item='',"
                                       'craving_until=0,updated_at=? WHERE bot_account=? AND persona_id=?',
                                       (now, account, persona))
                    self._facility_move(row, DEFAULT_ZONE, spec['anchor_id'], spec['pose'], line, now, seconds=FEED_SECONDS)
            elif action == 'upgrade_basement':
                current_cap = meta['basement_capacity']
                if current_cap >= BASEMENT_CAPACITY_MAX:
                    accepted = False
                    line = f'地下室地窖已经扩建到最大容量 {BASEMENT_CAPACITY_MAX} 格，整齐又宽敞~'
                else:
                    next_cap = min(BASEMENT_CAPACITY_MAX, current_cap + 100)
                    meta['basement_capacity'] = next_cap
                    self._save_backyard_meta(feat, meta)
                    line = f'把地下室墙角也加装了原木货架，地窖扩容到 {next_cap} 格啦~'
                    sfx = 'gacha'
                self._facility_move(row, BASEMENT_ZONE, 'crop_rack', 'react_happy', line, now)

            feat['backyard_plots_json'] = json.dumps(plots, ensure_ascii=False)
            self._set_inventory(feat, inventory)
            if action.startswith('water') or action in ('compost_boost', 'toggle_sprinkler'):
                self._advance_backyard(feat, now, condition)
            if action in ('ferment_start', 'ferment_collect'):
                self._advance_ferment(feat, now)
            self._save(db, row, now)
            self._save_features(db, feat, now)
            self._log(db, account, persona, row['zone_id'], 'manor', line, now)
        if note_feed:
            self._note(account, persona, 'world_feed', f'world_treat:{now:.3f}:{treated_item}',
                       now=now, persona_text=persona_text, shared=shared)
            self.note_positive(account, persona, group, cause='world_feed', now=now)
        return dict(ok=True, accepted=accepted, action=action, line=line, sfx=sfx,
                    cooldown_sec=cooldown_sec,
                    state=self.state(account, persona, group=group,
                                     default_name=default_name, persona_text=persona_text,
                                     shared=shared, use_slices=use_slices, now=now))

    def _advance_ferment(self, feat, now):
        barrels = _load_json_list(feat.get('ferment_slots_json'), 8)
        changed = False
        for barrel in barrels:
            if (barrel.get('status') == 'fermenting'
                    and now >= float(barrel.get('finish_at') or 0)):
                barrel['status'] = 'ready'
                changed = True
        if changed:
            feat['ferment_slots_json'] = json.dumps(barrels, ensure_ascii=False)
        return changed

    # ---- internals ------------------------------------------------------
    @staticmethod
    def _local_line(part, persona, now):
        return _pick_line(INTERACT_LINES[part], f'{persona}|{part}|{int(now // 60)}')

    def _note(self, account, persona, action, event_key, *, now, persona_text='', shared=False):
        if not account:
            return False
        try:
            return self.life.note_daily_slice_activity(
                account, persona, action, event_key=event_key, now=now,
                persona_text=persona_text, shared=shared)
        except (sqlite3.Error, OSError, ValueError):
            return False
