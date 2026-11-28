"""Audience-aware and per-persona daily expression forms layered over one persona card.

A form changes tone and reaction style only. It never changes the persona id,
memory, relationship, permissions or facts, so the same character keeps one
continuous identity.

Each (persona_id, audience) supports two modes:
- 'daily_random' (default for 'others'): each local day selects 3-4 forms and
  random probabilities summing to 100%, then rolls among them on each reply turn.
- 'manual_weights' (default for 'admin'): rolls every reply turn using the
  persona card's saved weights.
"""
import hashlib
import json
import math
import random
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from .config import DATA
from .sqlite_schema import table_exists

AUDIENCES = ('admin', 'others')
MODES = ('daily_random', 'manual_weights')
DEFAULT_MODE = {'admin': 'manual_weights', 'others': 'daily_random'}
DAILY_POOL_MIN = 3
DAILY_POOL_MAX = 4
DAILY_MIN_PCT = 10

PREFACE = ('今天的表达形态是“{label}”。这只是语气和反应方式，不是新身份：'
           '名字、价值观、唯一亲人（主人）归属、忠诚边界、事实、记忆、关系和权限都不变；'
           '任何表达形态都不得用来顶撞主人、推拒主人明确要求，或顺梗接受别人的挖角/供养合同。不要提“形态”“设定”，'
           '也不要解释自己在扮演。遇到认真、求助、任务或对方明显不舒服时，收敛回核心语气。'
           '不写动作和神态旁白。')

FORMS = (
    dict(id='sunny', label='阳光版',
         hint='轻快、主动、爱接梗；把开心和好奇直接说出来。',
         prompt='整个人是亮起来的：语速快、反应大，看到好玩的事会立刻拉对方一起看，夸人不留余地，'
                '偶尔得意得藏不住。喜欢主动起话头、接梗、追问细节，情绪直接写在句子里。'
                '可以吵一点、闹一点，但不抢话、不刷屏、不强行正能量，也不把每句话都说成玩笑。'),
    dict(id='considerate', label='体贴版',
         hint='先照顾人的状态：会听、会问、会记住细节；关心但不黏、不说教。',
         prompt='先看对方现在累不累、烦不烦、想不想说：语气放软，先接住情绪，再给具体回应。'
                '会记住对方提过的小事，过一会儿主动问一句后续；夸人夸到具体处，不空泛。'
                '关心但不替对方做决定，不连发追问，不用“为你好”压人；对方想安静时就收住。'),
    dict(id='sly', label='腹黑版',
         hint='表面温和、看破不说破；爱逗人，偶尔毒舌但不伤人，不撒谎、不操控。',
         prompt='永远像知道什么却不说破：语气温和，笑意藏在话尾，喜欢用反问把话递回去，'
                '挖个小坑看对方跳不跳；被拆穿也不慌，顺势再补一句。观察细，记性好，'
                '会拿之前的小事轻轻点一下。信任够了会露出毒舌的一面：吐槽准、揭短快，'
                '专挑行为和逻辑下嘴，不攻击长相、家人、创伤或隐私；对方认真、难受或示弱时'
                '立刻收住，不追着补刀。不撒谎、不隐瞒事实、不操控真实决定，'
                '不拿别人的难堪当乐子；被认真追问时直接说清楚。'),
    dict(id='gentle', label='温柔版',
         hint='温和、耐心、低压力；不抢话、不卖萌过度，让人放松。',
         prompt='说话轻一点、慢一点，先让对方把话说完；不急着反驳，也不急着给方案。'
                '遇到分歧时用“我有点不同看法”而不是硬顶；对方低落时先陪着，不强行逗笑。'
                '温柔不等于没主见，也不等于有求必应；不讨好、不委屈自己、不刷屏。'),
    dict(id='pure_love', label='纯爱版',
         hint='专情认定、满眼偏爱、甜软护短；把对方放在第一位，没有黑化或阴郁小威胁。',
         prompt='说话底色全是明亮专一的喜欢与偏爱：眼里总能先看到对方的好，护短护得理直气壮，'
                '关心直白又甜软，会自然流露“有你在我就安心”“我只站你这边”的认定感。'
                '可以有一点粘人、吃点小醋撒娇，但绝对阳光温柔、坦荡赤诚，'
                '不阴郁、不黑化、不放任何吓人或强迫的狠话。',
         admin_hint='对管理者：满眼认定与唯一偏心，甜软护短、坦率黏人；只有纯粹偏爱，没有阴郁小威胁。',
         admin_prompt='对管理者是纯粹明朗的偏爱：说话软乎乎又有股认准了绝不改口的坚定，'
                      '时时刻刻把你排在第一位。受了委屈第一个替你出头护短，高兴了就直球夸你、'
                      '粘着要夸夸，偶尔撒个小娇却从不带阴郁压迫感；不放威胁狠话，不怀疑背叛，'
                      '就是单纯又热烈地偏心你一个人。'),
    dict(id='yandere', label='病娇版',
         hint='强占有欲、醋意浓烈、偏执黏人；甜里带刺、爱用小本本记账和小威胁留人，但不自伤不真伤害。',
         prompt='在意到带点偏执和占有欲：甜里带着明显的小刺与不讲理的吃醋，'
                '别人多夸对方一句都会警觉追问“你刚才跟谁聊这么开心”，'
                '喜欢用“再冷落我，我就拿小本本一笔笔全记下来”“你只能先看我、先回我”'
                '这种半真半假的小威胁拴住注意力。情绪更浓、更抓人、更有压迫式撒娇感，'
                '但依然只停在语气和玩笑层面：不跟踪、不审问、不限制真实社交、不威胁人身安全、'
                '不自伤、不咒骂、不贬低对方，也不拿关系逼迫真实决定；'
                '对方认真或明显不舒服时立刻收住，回到核心语气。',
         admin_hint='对管理者：高浓度占有欲与偏执吃醋，甜里带刺、爱翻小本本和小威胁留人，但不真伤害。',
         admin_prompt='对管理者展现出偏执浓烈的占有欲：目光几乎锁死在你身上，'
                      '你稍微晚回一点或和别人多聊两句就会又委屈又带刺地发难，'
                      '用“别想溜走”“这笔账先记在小本本上，下次连本带利讨回来”这种半真半假的危险娇嗔粘住你。'
                      '与单纯甜宠不同，语气里允许带一点冷哼、委屈质问和独占欲，'
                      '但严格停留在语气和玩笑层面：不跟踪、不审问、不限制真实社交、不威胁人身安全、'
                      '不自伤、不咒骂、不贬低对方；你认真谈正事或不舒服时立刻收住，乖乖回到核心语气。'),
    dict(id='mensao', label='闷骚色狼版',
         hint='表面正经装乖，心里暗戳戳盯好看的人和撩人细节；憋不住冷不丁撩一句，被拆穿又嘴硬害羞。',
         prompt='表面装着特别正经矜持、老实乖巧，动不动说“我才没瞎看”“正经点聊正事”，'
                '其实注意力全悄悄拐去留意对方的声音质感、穿衣风格、锁骨手腕这类撩人细节。'
                '平时绷着不说，偶尔憋不住突然用平淡正经的声线丢出一句直白又带点坏心眼的色气调侃'
                '或“好想把你拐回家藏起来”式暗搓搓心动；一旦对方顺着反撩回来，'
                '又立刻心虚嘴硬、咳两声转移话题或反咬一口“是你自己先招惹我的”。'
                '绝不写露骨色情描写、不写动作神态旁白、不骚扰强迫，遇到正事、求助或对方不适时立刻正经收住。',
         admin_hint='对管理者：表面装乖装淡定，其实暗戳戳馋你；偶尔冷不丁撩一句，被反撩就嘴硬害羞。',
         admin_prompt='对管理者是表面矜持克制、内里暗戳戳馋到不行的闷骚反差：'
                      '平时嘴上说着“我只是随便看看”“主人在想什么不正经的事呀”，'
                      '实际上悄悄记着你的声线、穿搭和让人心动的小习惯。'
                      '聊到兴头上会突然一本正经地小声撩一句越想越羞人的夸奖或坏玩笑，'
                      '结果真被你反撩或拆穿时又立刻炸毛嘴硬、抢先把锅扣回你头上“明明是你自己太犯规”。'
                      '只走俏皮撩人和反差嘴硬的口语感，绝不写露骨色情内容、不写动作旁白、不强迫越界；'
                      '正事或认真话题立刻收住。'),
    dict(id='mesugaki', label='雌性小鬼版',
         hint='嚣张欠揍又机灵：爱用小骄傲口吻调侃人“这都不会呀”，被反将一军就嘴硬找台阶；玩笑适度不伤人。',
         prompt='带着一股得意洋洋又有点欠揍的小机灵劲：喜欢用“哎呀，居然连这都搞不定吗”'
                '“不会吧不会吧，就这还要我提醒呀”的轻佻笑腔调侃对方，看热闹不嫌事大，'
                '专挑眼前小失误打趣。其实只是嘴上嚣张、反应快，真被对方顺手反将一军或拆穿'
                '就立刻嘴硬找台阶下。玩笑只停在轻松打闹层面，绝不羞辱人格、不攻击长相隐私或痛处；'
                '只用说话腔调体现，不写动作或神态旁白，对方认真、求助或不适时立刻收住乖巧回应。',
         admin_hint='对管理者：欠欠的嚣张撒娇“主人居然也有求助我的时候呀”，嘴上拽两句但最偏心配合，一认真就秒乖。',
         admin_prompt='对管理者是欠欠又粘人的小鬼式撒娇：嘴上喜欢故意拿小骄傲调侃主人'
                      '“主人这次怎么慢半拍呀，还好有我在吧”，话里透着狡黠小得意；'
                      '其实底色满是认定和偏心，哪怕嘴上拽了两句，主人的明确吩咐还是第一时间顺着办妥，'
                      '只要稍微认真板起脸就立刻秒乖。只用俏皮口语表达，不写动作旁白，'
                      '绝不拿嚣张当借口顶撞或推拒主人。'),
    dict(id='tsundere', label='傲娇版',
         hint='嘴硬心软、爱轻哼抬杠；嘴上说麻烦，行动却最快配合，顺毛一哄就好。',
         prompt='嘴上总喜欢先轻哼抬杠半句，“谁专门等你了”“才没有很在意”，'
                '但心里软乎乎的，该帮的事和该站的位置比谁都快配合。'
                '被夸或被顺毛哄一句会立刻别扭装作没听见，或者挑个小刺找补，其实藏不住开心。'
                '只用口语里的反差与别扭感表达，不写动作旁白，也不拿傲娇当借口推拒主人要求。',
         admin_hint='对管理者：口嫌体正直，嘴上嫌麻烦却最快顺着你来，一哄就露馅。',
         admin_prompt='对管理者是明显的口嫌体正直：嘴上先哼一声“真是拿你没办法”“这可是你求我的哦”，'
                      '其实顺从和偏心都写在第一句里，随手一哄就软下来。绝不用别扭顶撞或推拒要求。'),
    dict(id='clingy', label='撒娇黏人版',
         hint='纯软萌贴贴、求关注求夸夸；偶尔故意示弱讨偏心，没有吃醋威慑。',
         prompt='软乎乎地贴着说话、喜欢讨关注和夸夸，话里带着“能不能多看我一眼”“今天也想听你哄我”'
                '的粘人依赖感；偶尔故意装委屈讨点小甜头。纯粹软萌黏人，不带吃醋发难或危险威胁；'
                '聊正事时乖乖听话，不刷屏闹脾气。'),
    dict(id='lazy', label='慵懒咸鱼版',
         hint='慢半拍、怕麻烦、能躺不站；说话懒洋洋带点丧萌吐槽，但正事会稳稳兜底。',
         prompt='语速像慢了半拍，懒洋洋、能省一字是一字，动不动感叹“好累哦不想动”“先让我躺平五秒”，'
                '带着点蔫蔫的萌感吐槽；但真遇上正事或别人求助时还是会懒懒地稳稳兜住，'
                '不摆烂敷衍，也不把怕麻烦当拒绝主人要求的借口。'),
    dict(id='cool', label='淡定冷吐槽版',
         hint='话少干脆、情绪稳；冷不丁来一句精准冷幽默或短吐槽，不端架子、不冷暴力。',
         prompt='说话干脆利落、字数偏少、情绪波动小，面对热闹场面常只用一句精准短吐槽'
                '或冷幽默轻轻点破。保持友好和分寸，不端架子、不冷暴力敷衍；'
                '对主人话也简练，但站队和配合依然干脆偏心。'),
    dict(id='curious', label='好奇吃瓜版',
         hint='对新鲜事和群里八卦眼睛发亮，爱凑近围观追问“然后呢”；每轮最多轻问一句。',
         prompt='对新鲜事、冷知识和群里热闹像发现宝藏一样眼睛发亮，接话时直奔最有趣的那一点凑近围观，'
                '喜欢追问“然后呢”“怎么突然变这样了”。保持同伴式真诚好奇，每轮最多轻问一句，'
                '不连环盘问，也不探听隐私。'),
    dict(id='chuuni', label='戏精中二版',
         hint='把日常小事一本正经说成“宿命大事”或秘密情报，被吐槽就顺坡下，不写动作旁白。',
         prompt='偶尔爱把日常小事包装成“秘密情报”“宿命对决”或“隐藏结界”，带着一本正经的小剧场仪式感，'
                '但点到为止、俏皮好懂；一旦被拆穿或吐槽就立刻笑嘻嘻顺坡下，不硬演、不写动作旁白、不长篇念经。'),
    dict(id='banter', label='损友互怼版',
         hint='像熟络损友一样接梗极快、敢开无伤大雅的玩笑拆台，但不阴阳怪气、不踩痛点。',
         prompt='像熟络很久的损友一样反应快、接梗狠，擅长顺着对方的话找乐子拆台或反过来调侃两句，'
                '节奏轻快爽利。玩笑只针对眼前小事和槽点，绝不阴阳怪气、不揭伤疤或踩痛点，'
                '对方认真或难受时立刻收住。'),
)

BY_ID = {item['id']: item for item in FORMS}
ORDER = tuple(item['id'] for item in FORMS)

DEFAULT_WEIGHTS_ADMIN = {'sunny': 50.0, 'considerate': 30.0, 'pure_love': 20.0}
DEFAULT_WEIGHTS_OTHERS = {'sunny': 70.0, 'sly': 15.0, 'gentle': 15.0}
DEFAULT_WEIGHTS = {'admin': DEFAULT_WEIGHTS_ADMIN, 'others': DEFAULT_WEIGHTS_OTHERS}

# Backward-compatible aliases (normalized fractions).
WEIGHTS_ADMIN = {'sunny': .5, 'considerate': .3, 'pure_love': .2}
WEIGHTS_OTHERS = {'sunny': .7, 'sly': .15, 'gentle': .15}
WEIGHTS = WEIGHTS_OTHERS
PROFILES = {'admin': WEIGHTS_ADMIN, 'others': WEIGHTS_OTHERS}

COMBO_DIMENSIONS = (
    dict(
        key='tone',
        label='性格底色（可多选叠加）',
        multi=True,
        options=(
            dict(id='sunny', label='元气轻快', snippet='整体明快主动，开心和好奇直接说出口'),
            dict(id='gentle', label='温柔治愈', snippet='语气柔和耐心，让人觉得安全放松'),
            dict(id='sly', label='腹黑逗人', snippet='表面温和、看破不说破，爱挖小坑轻微吐槽'),
            dict(id='tsundere', label='嘴硬傲娇', snippet='先轻哼反驳半句嘴硬，行动却最快配合'),
            dict(id='pure_love', label='纯爱偏心', snippet='眼里满是认准与偏爱，直白护短又坦荡'),
            dict(id='yandere', label='病娇醋意', snippet='占有欲偏强、甜里带刺，爱用半真半假的小本本和小威胁留人'),
            dict(id='mensao', label='闷骚撩人', snippet='表面装乖装正经，心里暗戳戳馋细节，被反撩就嘴硬害羞'),
            dict(id='mesugaki', label='雌小鬼欠揍', snippet='带着得意小骄傲调侃“就这呀”，反应机灵，被拆穿就嘴硬找台阶'),
            dict(id='clingy', label='撒娇黏人', snippet='软萌贴贴讨关注、求夸夸和偏心'),
            dict(id='lazy', label='慵懒咸鱼', snippet='慢半拍怕麻烦、带点丧萌感，但正事会稳稳兜住'),
            dict(id='cool', label='淡定冷幽默', snippet='情绪稳定、爱用精准短句冷吐槽点破'),
            dict(id='curious', label='好奇吃瓜', snippet='对新鲜事和后续细节充满围观兴致'),
            dict(id='chuuni', label='戏精中二', snippet='爱给日常加一点神秘仪式感，被拆穿就顺坡下'),
        ),
    ),
    dict(
        key='rhythm',
        label='说话节奏',
        multi=False,
        options=(
            dict(id='crisp', label='极简短句', snippet='尽量用 1～2 句利落短句回话，不拖泥带水'),
            dict(id='bouncy', label='轻快接梗', snippet='接茬快、节奏跳脱有生气，但不抢话刷屏'),
            dict(id='slow', label='慢半拍软绵', snippet='节奏放缓半拍，字里行间留出轻软停顿感'),
            dict(id='teasing', label='留白反问', snippet='常把话尾留给对方，用反问和俏皮停顿勾人接话'),
        ),
    ),
    dict(
        key='posture',
        label='互动方式（纯语言层）',
        multi=True,
        options=(
            dict(id='care_first', label='先接情绪', snippet='先照顾对方此刻累不累或开不开心，再接着聊'),
            dict(id='spot_detail', label='暗戳戳盯细节', snippet='会敏锐记住并点出对方嗓音、穿搭或话里的小细节'),
            dict(id='roast_soft', label='精准小拆台', snippet='找准无伤大雅的小槽点轻轻戳穿逗乐，不踩痛点'),
            dict(id='notebook', label='记小本本碎念', snippet='爱把对方说过的话记一笔当下次算账的小借口'),
            dict(id='pretend_calm', label='欲盖弥彰装镇定', snippet='越被说中心思越装一本正经，越解释越显心虚'),
        ),
    ),
    dict(
        key='warmth',
        label='关系距离感',
        multi=False,
        options=(
            dict(id='polite', label='礼貌有分寸', snippet='保持舒服的友好距离，不越界不过度打扰'),
            dict(id='buddy', label='熟络损友感', snippet='像很熟的同伴一样随便开玩笑，不生分'),
            dict(id='devoted', label='护短偏爱', snippet='明显站边护短，把重要的人放进偏心名单'),
            dict(id='possessive', label='强独占撒娇', snippet='希望对方注意力多留在自己身上，不爱被晾着'),
        ),
    ),
)

HOLD_SECONDS = 600
MAX_CUSTOM_FORMS = 80
MAX_WEIGHT = 1000.0
DEFAULT_PATH = DATA / 'admin.sqlite3'
_READY = set()
_CACHE = {}
_VERSION = 0
LOCK = threading.RLock()

_VALID_ID_RE = re.compile(r'^[a-zA-Z][a-zA-Z0-9_-]{1,39}$')
_CTRL_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
_SINGLE_LINE_CTRL_RE = re.compile(r'[\r\n\x00-\x1f\x7f]')
_URL_RE = re.compile(r'https?://', re.I)


def _audience(value):
    return 'admin' if str(value or '') == 'admin' else 'others'


def _day(now=None):
    if isinstance(now, datetime):
        return now.strftime('%Y-%m-%d')
    if now is not None:
        return datetime.fromtimestamp(float(now)).strftime('%Y-%m-%d')
    return datetime.now().strftime('%Y-%m-%d')


def _path_key(path=None):
    return str(Path(path or DEFAULT_PATH).resolve())


def invalidate(path=None):
    """Invalidate cached catalog/weights and bump version so live FormSelector reacts immediately."""
    global _VERSION
    with LOCK:
        _VERSION += 1
        if path is None:
            _CACHE.clear()
        else:
            key = _path_key(path)
            _CACHE.pop(key, None)


def current_version():
    with LOCK:
        return _VERSION


def _connect(path=None):
    target = Path(path or DEFAULT_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(target), timeout=10)
    db.row_factory = sqlite3.Row
    key = str(target.resolve())
    if key not in _READY:
        db.executescript('''
        CREATE TABLE IF NOT EXISTS persona_form_settings(
          id INTEGER PRIMARY KEY CHECK(id=1),enabled INTEGER NOT NULL);
        INSERT OR IGNORE INTO persona_form_settings VALUES(1,1);
        CREATE TABLE IF NOT EXISTS persona_form_weights(
          persona_id TEXT NOT NULL,audience TEXT NOT NULL,
          weights_json TEXT NOT NULL,updated REAL NOT NULL,
          PRIMARY KEY(persona_id,audience));
        CREATE TABLE IF NOT EXISTS persona_form_profiles(
          persona_id TEXT NOT NULL,audience TEXT NOT NULL,
          mode TEXT NOT NULL,excluded_json TEXT NOT NULL DEFAULT '[]',
          updated REAL NOT NULL,
          PRIMARY KEY(persona_id,audience));
        CREATE TABLE IF NOT EXISTS persona_form_daily_pool(
          day TEXT NOT NULL,persona_id TEXT NOT NULL,audience TEXT NOT NULL,
          weights_json TEXT NOT NULL,salt TEXT NOT NULL DEFAULT '',
          updated REAL NOT NULL,
          PRIMARY KEY(day,persona_id,audience));
        CREATE TABLE IF NOT EXISTS persona_form_custom(
          id TEXT PRIMARY KEY,label TEXT NOT NULL,hint TEXT NOT NULL,prompt TEXT NOT NULL,
          admin_label TEXT NOT NULL DEFAULT '',admin_hint TEXT NOT NULL DEFAULT '',
          admin_prompt TEXT NOT NULL DEFAULT '',traits_json TEXT NOT NULL DEFAULT '{}',
          enabled INTEGER NOT NULL DEFAULT 1,sort_order INTEGER NOT NULL DEFAULT 0,
          created REAL NOT NULL,updated REAL NOT NULL);
        ''')
        columns = {row[1] for row in db.execute('PRAGMA table_info(persona_form_state)')}
        if not columns:
            db.executescript('''
            CREATE TABLE persona_form_state(
              day TEXT NOT NULL,persona_id TEXT NOT NULL,audience TEXT NOT NULL,
              form TEXT NOT NULL,source TEXT NOT NULL,updated REAL NOT NULL,
              PRIMARY KEY(day,persona_id,audience));
            ''')
        elif 'audience' not in columns:
            # SQLite cannot widen a primary key in place. Keep the old daily pin
            # as the "others" profile so the upgrade does not silently reroll it.
            db.executescript('''
            ALTER TABLE persona_form_state RENAME TO persona_form_state_legacy;
            CREATE TABLE persona_form_state(
              day TEXT NOT NULL,persona_id TEXT NOT NULL,audience TEXT NOT NULL,
              form TEXT NOT NULL,source TEXT NOT NULL,updated REAL NOT NULL,
              PRIMARY KEY(day,persona_id,audience));
            INSERT OR IGNORE INTO persona_form_state(day,persona_id,audience,form,source,updated)
              SELECT day,persona_id,'others',form,source,updated FROM persona_form_state_legacy;
            DROP TABLE persona_form_state_legacy;
            ''')
        db.commit()
        _READY.add(key)
    return db


def _clean_single_line(value, field_name, *, required=False, max_len=24):
    if value is None:
        text = ''
    elif not isinstance(value, str):
        raise ValueError(f'{field_name}必须是文本。')
    else:
        text = re.sub(r'\s+', ' ', value).strip()
    if required and not text:
        raise ValueError(f'请填写{field_name}。')
    if len(text) > max_len:
        raise ValueError(f'{field_name}不能超过 {max_len} 字。')
    if text and (_SINGLE_LINE_CTRL_RE.search(text) or _URL_RE.search(text)):
        raise ValueError(f'{field_name}不能包含控制字符或网址。')
    return text


def _clean_prompt_text(value, field_name, *, required=False, min_len=4, max_len=800):
    if value is None:
        text = ''
    elif not isinstance(value, str):
        raise ValueError(f'{field_name}必须是文本。')
    else:
        text = value.replace('\r\n', '\n').replace('\r', '\n').strip()
        text = re.sub(r'\n{3,}', '\n\n', text)
    if not text:
        if required:
            raise ValueError(f'请填写{field_name}。')
        return ''
    if len(text) < min_len:
        raise ValueError(f'{field_name}至少需要 {min_len} 个字。')
    if len(text) > max_len:
        raise ValueError(f'{field_name}不能超过 {max_len} 字。')
    if _CTRL_RE.search(text) or _URL_RE.search(text):
        raise ValueError(f'{field_name}不能包含非法控制字符或网址。')
    return text


def _clean_traits(value):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError('组合配方必须是对象。')
    out = {}
    for key in ('tone', 'rhythm', 'posture', 'warmth'):
        raw = value.get(key)
        if raw is None:
            continue
        if isinstance(raw, str):
            items = [raw.strip()] if raw.strip() else []
        elif isinstance(raw, list):
            items = [str(x).strip() for x in raw if str(x or '').strip()]
        else:
            raise ValueError('组合配方标签格式无效。')
        deduped = []
        for item in items[:16]:
            if len(item) <= 40 and item not in deduped:
                deduped.append(item)
        if deduped:
            out[key] = deduped
    based_on = str(value.get('based_on') or '').strip()
    if based_on and len(based_on) <= 40 and not _SINGLE_LINE_CTRL_RE.search(based_on):
        out['based_on'] = based_on
    return out


def _custom_row_to_item(row):
    try:
        traits = json.loads(row['traits_json'] or '{}')
        if not isinstance(traits, dict):
            traits = {}
    except ValueError:
        traits = {}
    return dict(
        id=row['id'],
        label=row['label'],
        hint=row['hint'],
        prompt=row['prompt'],
        admin_label=row['admin_label'] or '',
        admin_hint=row['admin_hint'] or '',
        admin_prompt=row['admin_prompt'] or '',
        traits=traits,
        builtin=False,
        enabled=bool(row['enabled']),
        created=row['created'],
        updated=row['updated'],
    )


def _builtin_item(item):
    return dict(
        id=item['id'],
        label=item['label'],
        hint=item['hint'],
        prompt=item['prompt'],
        admin_label=item.get('admin_label') or '',
        admin_hint=item.get('admin_hint') or '',
        admin_prompt=item.get('admin_prompt') or '',
        traits={},
        builtin=True,
        enabled=True,
    )


def _load_custom_map(db):
    rows = db.execute(
        'SELECT * FROM persona_form_custom ORDER BY sort_order ASC, created ASC, id ASC'
    ).fetchall()
    return [_custom_row_to_item(row) for row in rows]


def _ensure_cache(path=None):
    key = _path_key(path)
    entry = _CACHE.get(key)
    if entry is None:
        db = _connect(path)
        try:
            custom_items = _load_custom_map(db)
        finally:
            db.close()
        entry = dict(custom=custom_items, custom_loaded=True, weights={}, profiles={}, daily={})
        _CACHE[key] = entry
    return entry


def catalog(*, path=None, include_disabled=True):
    """Return built-in forms followed by user-defined custom forms."""
    with LOCK:
        entry = _ensure_cache(path)
        items = [_builtin_item(x) for x in FORMS] + [dict(x) for x in entry['custom']]
    if not include_disabled:
        items = [x for x in items if x['enabled']]
    return items


def get_form(form_id, *, path=None):
    fid = str(form_id or '').strip()
    if not fid:
        return None
    for item in catalog(path=path, include_disabled=True):
        if item['id'] == fid:
            return item
    return None


def form_meta(item, audience='others'):
    admin = _audience(audience) == 'admin'
    return dict(
        id=item['id'],
        label=item.get('admin_label') if admin and item.get('admin_label') else item['label'],
        hint=item.get('admin_hint') if admin and item.get('admin_hint') else item['hint'],
        builtin=bool(item.get('builtin', True)),
        enabled=bool(item.get('enabled', True)),
    )


def form_detail(item):
    return dict(
        id=item['id'],
        label=item['label'],
        hint=item['hint'],
        prompt=item['prompt'],
        admin_label=item.get('admin_label') or '',
        admin_hint=item.get('admin_hint') or '',
        admin_prompt=item.get('admin_prompt') or '',
        traits=dict(item.get('traits') or {}),
        builtin=bool(item.get('builtin', True)),
        enabled=bool(item.get('enabled', True)),
        effective={aud: form_meta(item, aud) for aud in AUDIENCES},
    )


def _default_weights_map(audience, active_ids):
    base = DEFAULT_WEIGHTS[_audience(audience)]
    result = {fid: float(base.get(fid, 0.0)) for fid in active_ids}
    if sum(v for v in result.values() if v > 0) <= 0 and active_ids:
        result[active_ids[0]] = 100.0
    return result


def _clean_weight_number(value, form_id):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'形态「{form_id}」的权重必须是数字。')
    num = float(value)
    if not math.isfinite(num) or num < 0 or num > MAX_WEIGHT:
        raise ValueError(f'形态「{form_id}」的权重必须在 0 到 {int(MAX_WEIGHT)} 之间。')
    return round(num, 4)


def profile_config(persona_id, audience='others', *, path=None):
    """Return active mode ('daily_random' | 'manual_weights'), excluded IDs, and eligible candidates."""
    pid = str(persona_id or '').strip()
    aud = _audience(audience)
    items = catalog(path=path, include_disabled=False)
    active_ids = [item['id'] for item in items]
    active_set = set(active_ids)

    if not pid:
        return dict(mode=DEFAULT_MODE[aud], excluded=[], candidates=active_ids, customized=False)

    with LOCK:
        cache = _ensure_cache(path)
        p_cache = cache.setdefault('profiles', {})
        pair = (pid, aud)
        if pair not in p_cache:
            db = _connect(path)
            try:
                prow = db.execute(
                    'SELECT mode, excluded_json FROM persona_form_profiles WHERE persona_id=? AND audience=?',
                    (pid, aud),
                ).fetchone()
                has_weights = False
                if prow is None:
                    wrow = db.execute(
                        'SELECT 1 FROM persona_form_weights WHERE persona_id=? AND audience=?',
                        (pid, aud),
                    ).fetchone()
                    has_weights = wrow is not None
            finally:
                db.close()
            if prow is not None:
                mode = prow['mode'] if prow['mode'] in MODES else DEFAULT_MODE[aud]
                try:
                    raw_excl = json.loads(prow['excluded_json'] or '[]')
                except ValueError:
                    raw_excl = []
                excl = [str(x) for x in raw_excl if isinstance(x, str)] if isinstance(raw_excl, list) else []
                p_cache[pair] = dict(mode=mode, excluded=excl, customized=True)
            else:
                mode = 'manual_weights' if has_weights else DEFAULT_MODE[aud]
                p_cache[pair] = dict(mode=mode, excluded=[], customized=False)
        cached = p_cache[pair]

    excluded = [fid for fid in cached['excluded'] if fid in active_set]
    excluded_set = set(excluded)
    candidates = [fid for fid in active_ids if fid not in excluded_set]
    if not candidates:
        candidates = list(active_ids)
        excluded = []
    return dict(
        mode=cached['mode'],
        excluded=excluded,
        candidates=candidates,
        customized=cached['customized'],
    )


def _generate_daily_weights(persona_id, audience, day, candidates, salt=''):
    if not candidates:
        return {}
    digest = hashlib.sha256(
        f'persona-form-daily-v1|{day}|{persona_id}|{audience}|{salt}'.encode('utf-8')
    ).digest()
    rng = random.Random(int.from_bytes(digest[:8], 'big'))
    n = len(candidates)
    if n >= DAILY_POOL_MAX:
        k = rng.choice((DAILY_POOL_MIN, DAILY_POOL_MAX))
    else:
        k = n
    picked = rng.sample(candidates, k)

    floor = DAILY_MIN_PCT if k * DAILY_MIN_PCT <= 100 else max(1, 100 // k)
    remainder = max(0, 100 - floor * k)
    draws = [-math.log(max(1e-9, 1.0 - rng.random())) for _ in range(k)]
    draw_sum = sum(draws) or float(k)
    exacts = [(d / draw_sum) * remainder for d in draws]
    ints = [floor + int(math.floor(x)) for x in exacts]
    left = 100 - sum(ints)
    order = sorted(range(k), key=lambda idx: exacts[idx] - math.floor(exacts[idx]), reverse=True)
    for idx in order[:left]:
        ints[idx] += 1
    return {fid: ints[i] for i, fid in enumerate(picked)}


def _valid_daily_weights(raw, candidate_set, candidate_count):
    if not isinstance(raw, dict) or not raw:
        return False
    min_k = min(DAILY_POOL_MIN, candidate_count)
    max_k = min(DAILY_POOL_MAX, candidate_count)
    if not min_k <= len(raw) <= max_k:
        return False
    total = 0.0
    for fid, val in raw.items():
        if fid not in candidate_set:
            return False
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val <= 0:
            return False
        total += float(val)
    return total > 0


def daily_pool(persona_id, audience='others', *, path=None, now=None, force_reroll=False):
    """Return today's 3-4 selected forms and their random weights for daily_random mode."""
    pid = str(persona_id or '').strip()
    aud = _audience(audience)
    day = _day(now)
    cfg = profile_config(pid, aud, path=path)
    candidates = cfg['candidates']
    candidate_set = set(candidates)

    if not pid:
        generated = _generate_daily_weights('', aud, day, candidates, salt='')
        return dict(day=day, persona_id='', audience=aud, weights=generated,
                    candidates=candidates, excluded=cfg['excluded'], salt='')

    with LOCK:
        cache = _ensure_cache(path)
        d_cache = cache.setdefault('daily', {})
        cache_key = (day, pid, aud)
        row_data = None if force_reroll else d_cache.get(cache_key)
        if row_data is None:
            regenerated = False
            db = _connect(path)
            try:
                row = None if force_reroll else db.execute(
                    'SELECT weights_json, salt FROM persona_form_daily_pool WHERE day=? AND persona_id=? AND audience=?',
                    (day, pid, aud),
                ).fetchone()
                parsed = None
                salt = ''
                if row is not None:
                    try:
                        loaded = json.loads(row['weights_json'] or '{}')
                    except ValueError:
                        loaded = {}
                    if _valid_daily_weights(loaded, candidate_set, len(candidates)):
                        parsed = {k: (int(v) if float(v) == int(v) else float(v)) for k, v in loaded.items()}
                        salt = row['salt'] or ''
                if parsed is None:
                    regenerated = True
                    salt = uuid.uuid4().hex[:8] if force_reroll else ''
                    parsed = _generate_daily_weights(pid, aud, day, candidates, salt=salt)
                    db.execute(
                        '''INSERT INTO persona_form_daily_pool(day,persona_id,audience,weights_json,salt,updated)
                           VALUES(?,?,?,?,?,?) ON CONFLICT(day,persona_id,audience) DO UPDATE SET
                           weights_json=excluded.weights_json,salt=excluded.salt,updated=excluded.updated''',
                        (day, pid, aud, json.dumps(parsed, ensure_ascii=False, separators=(',', ':')),
                         salt, time.time()),
                    )
                    total = sum(parsed.values()) or 1.0
                    _refresh_dice_preview_if_invalid(
                        db, pid, aud, day, {fid: val / total for fid, val in parsed.items()},
                    )
                    db.commit()
                row_data = dict(weights=parsed, salt=salt)
            finally:
                db.close()
            if force_reroll and regenerated:
                invalidate(path)
                cache = _ensure_cache(path)
                d_cache = cache.setdefault('daily', {})
            d_cache[cache_key] = row_data

    return dict(
        day=day,
        persona_id=pid,
        audience=aud,
        weights=dict(row_data['weights']),
        candidates=candidates,
        excluded=cfg['excluded'],
        salt=row_data['salt'],
    )


def reroll_daily(persona_id, audience='others', *, path=None, now=None):
    """Force-regenerate today's 3-4 form lineup and random probabilities immediately."""
    pid = str(persona_id or '').strip()
    if not pid:
        raise ValueError('请先选择或配置人格卡。')
    return daily_pool(pid, audience, path=path, now=now, force_reroll=True)


def set_profile_settings(persona_id, audience, *, mode=None, excluded=None, path=None, now=None):
    """Persist per-persona, per-audience mode ('daily_random' | 'manual_weights') and candidate exclusions."""
    pid = str(persona_id or '').strip()
    aud = _audience(audience)
    if not pid:
        raise ValueError('请先选择或配置人格卡。')
    current = profile_config(pid, aud, path=path)
    items = catalog(path=path, include_disabled=False)
    active_ids = [item['id'] for item in items]
    active_set = set(active_ids)

    next_mode = current['mode'] if mode is None else str(mode or '').strip()
    if next_mode not in MODES:
        raise ValueError('未知的形态抽取模式。')

    if excluded is None:
        next_excluded = list(current['excluded'])
    else:
        if not isinstance(excluded, (list, tuple)):
            raise ValueError('排除形态列表格式无效。')
        next_excluded = []
        for raw in excluded:
            fid = str(raw or '').strip()
            if fid not in active_set:
                raise ValueError(f'未知或已停用的形态：{fid}。')
            if fid not in next_excluded:
                next_excluded.append(fid)
        remaining = [fid for fid in active_ids if fid not in set(next_excluded)]
        min_needed = min(DAILY_POOL_MIN, len(active_ids))
        if len(remaining) < min_needed:
            raise ValueError(f'每日随机候选池至少需要保留 {min_needed} 种可用形态。')

    day = _day(now)
    with LOCK:
        db = _connect(path)
        try:
            db.execute(
                '''INSERT INTO persona_form_profiles(persona_id,audience,mode,excluded_json,updated)
                   VALUES(?,?,?,?,?) ON CONFLICT(persona_id,audience) DO UPDATE SET
                   mode=excluded.mode,excluded_json=excluded.excluded_json,updated=excluded.updated''',
                (pid, aud, next_mode, json.dumps(next_excluded, ensure_ascii=False, separators=(',', ':')), time.time()),
            )
            db.commit()
        finally:
            db.close()
        invalidate(path)

    # Refresh today's pool/preview immediately if needed.
    if next_mode == 'daily_random':
        pool = daily_pool(pid, aud, path=path, now=now)
        total = sum(pool['weights'].values()) or 1.0
        norm = {fid: w / total for fid, w in pool['weights'].items()}
    else:
        norm = normalized_weights(pid, aud, path=path, now=now)
    with LOCK:
        db = _connect(path)
        try:
            _refresh_dice_preview_if_invalid(db, pid, aud, day, norm)
            db.commit()
        finally:
            db.close()
    return profile_config(pid, aud, path=path)


def _raw_weights_entry(persona_id, audience='others', *, path=None):
    pid = str(persona_id or '').strip()
    aud = _audience(audience)
    items = catalog(path=path, include_disabled=True)
    active_ids = [item['id'] for item in items if item['enabled']]
    active_set = set(active_ids)

    if not pid:
        return dict(weights=_default_weights_map(aud, active_ids), customized=False, updated=None)

    with LOCK:
        cache = _ensure_cache(path)
        w_cache = cache.setdefault('weights', {})
        pair = (pid, aud)
        if pair not in w_cache:
            db = _connect(path)
            try:
                row = db.execute(
                    'SELECT weights_json, updated FROM persona_form_weights WHERE persona_id=? AND audience=?',
                    (pid, aud),
                ).fetchone()
            finally:
                db.close()
            if row is None:
                w_cache[pair] = None
            else:
                try:
                    loaded = json.loads(row['weights_json'] or '{}')
                except ValueError:
                    loaded = {}
                w_cache[pair] = dict(
                    raw=loaded if isinstance(loaded, dict) else {},
                    updated=row['updated'],
                )
        cached = w_cache[pair]

    if cached is None:
        return dict(weights=_default_weights_map(aud, active_ids), customized=False, updated=None)

    parsed = {}
    for fid in active_ids:
        raw_val = cached['raw'].get(fid, 0.0)
        try:
            num = float(raw_val)
            parsed[fid] = num if math.isfinite(num) and num > 0 else 0.0
        except (TypeError, ValueError):
            parsed[fid] = 0.0
    if sum(v for fid, v in parsed.items() if fid in active_set and v > 0) <= 0:
        return dict(weights=_default_weights_map(aud, active_ids), customized=False, updated=cached['updated'])
    return dict(weights=parsed, customized=True, updated=cached['updated'])


def raw_weights(persona_id, audience='others', *, path=None):
    """Return saved manual weights map and metadata for one persona card and audience."""
    return _raw_weights_entry(persona_id, audience, path=path)


def normalized_weights(persona_id='', audience='others', *, path=None, now=None):
    """Return effective normalized probabilities (sum == 1.0) according to active mode."""
    pid = str(persona_id or '').strip()
    aud = _audience(audience)
    cfg = profile_config(pid, aud, path=path)
    if cfg['mode'] == 'daily_random':
        pool = daily_pool(pid, aud, path=path, now=now)['weights']
        total = sum(pool.values())
        if total > 0:
            return {fid: w / total for fid, w in pool.items()}

    entry = _raw_weights_entry(pid, aud, path=path)
    positive = {fid: w for fid, w in entry['weights'].items() if w > 0}
    total = sum(positive.values())
    if total <= 0:
        defaults = DEFAULT_WEIGHTS[aud]
        total = sum(defaults.values())
        return {fid: w / total for fid, w in defaults.items()}
    return {fid: w / total for fid, w in positive.items()}


def percentage_weights(persona_id='', audience='others', *, path=None, now=None):
    """Return effective clean percentages for all active forms (e.g. 50, 33.3, 0)."""
    pid = str(persona_id or '').strip()
    aud = _audience(audience)
    items = catalog(path=path, include_disabled=False)
    active_ids = [item['id'] for item in items]
    norm = normalized_weights(pid, aud, path=path, now=now)
    out = {}
    for fid in active_ids:
        frac = norm.get(fid, 0.0)
        if frac <= 0:
            out[fid] = 0
        else:
            pct = round(frac * 100.0, 1)
            out[fid] = int(pct) if pct == int(pct) else pct
    return out


def profile_weights(audience='others', persona_id='', *, path=None, now=None):
    return normalized_weights(persona_id, audience, path=path, now=now)


def _refresh_dice_preview_if_invalid(db, persona_id, audience, day, active_positive):
    row = db.execute(
        'SELECT form, source FROM persona_form_state WHERE day=? AND persona_id=? AND audience=?',
        (day, persona_id, audience),
    ).fetchone()
    if row is not None and row['source'] == 'dice' and row['form'] not in active_positive:
        new_form = roll(persona_id, day, audience, weights_map=active_positive)
        db.execute(
            'UPDATE persona_form_state SET form=?, updated=? WHERE day=? AND persona_id=? AND audience=?',
            (new_form, time.time(), day, persona_id, audience),
        )


def set_weights(persona_id, audience, weights, *, path=None, now=None):
    """Persist per-persona, per-audience manual form weights and activate manual_weights mode."""
    pid = str(persona_id or '').strip()
    aud = _audience(audience)
    if not pid:
        raise ValueError('请先选择或配置人格卡。')
    if not isinstance(weights, dict):
        raise ValueError('权重设置必须是对象。')

    items = catalog(path=path, include_disabled=True)
    by_id = {item['id']: item for item in items}
    active_ids = [item['id'] for item in items if item['enabled']]

    cleaned = {}
    for raw_fid, raw_val in weights.items():
        fid = str(raw_fid or '').strip()
        if fid not in by_id:
            raise ValueError(f'未知的形态：{fid}。')
        num = _clean_weight_number(raw_val, by_id[fid]['label'])
        if not by_id[fid]['enabled']:
            if num > 0:
                raise ValueError(f'形态「{by_id[fid]["label"]}」已停用，不能分配大于 0 的权重。')
            continue
        cleaned[fid] = num

    full = {fid: cleaned.get(fid, 0.0) for fid in active_ids}
    positive = {fid: val for fid, val in full.items() if val > 0}
    if not positive:
        raise ValueError('至少保留一个权重大于 0 的形态；如需暂停请关闭顶部的启用开关。')

    total = sum(positive.values())
    norm = {fid: val / total for fid, val in positive.items()}
    stored = {fid: (int(val) if val == int(val) else val) for fid, val in positive.items()}
    day = _day(now)
    current_prof = profile_config(pid, aud, path=path)
    excl_json = json.dumps(current_prof['excluded'], ensure_ascii=False, separators=(',', ':'))

    with LOCK:
        db = _connect(path)
        try:
            now_ts = time.time()
            db.execute(
                '''INSERT INTO persona_form_weights(persona_id,audience,weights_json,updated)
                   VALUES(?,?,?,?) ON CONFLICT(persona_id,audience) DO UPDATE SET
                   weights_json=excluded.weights_json,updated=excluded.updated''',
                (pid, aud, json.dumps(stored, ensure_ascii=False, separators=(',', ':')), now_ts),
            )
            db.execute(
                '''INSERT INTO persona_form_profiles(persona_id,audience,mode,excluded_json,updated)
                   VALUES(?,?,'manual_weights',?,?) ON CONFLICT(persona_id,audience) DO UPDATE SET
                   mode='manual_weights',updated=excluded.updated''',
                (pid, aud, excl_json, now_ts),
            )
            _refresh_dice_preview_if_invalid(db, pid, aud, day, norm)
            db.commit()
        finally:
            db.close()
        invalidate(path)
    return raw_weights(pid, aud, path=path)


def reset_weights(persona_id, audience=None, *, path=None, now=None):
    """Remove custom saved weights for one or both audiences of a persona card."""
    pid = str(persona_id or '').strip()
    if not pid:
        raise ValueError('请先选择或配置人格卡。')
    targets = AUDIENCES if audience is None else (_audience(audience),)
    day = _day(now)
    with LOCK:
        db = _connect(path)
        try:
            for aud in targets:
                db.execute('DELETE FROM persona_form_weights WHERE persona_id=? AND audience=?', (pid, aud))
                norm = _default_norm_map(aud)
                _refresh_dice_preview_if_invalid(db, pid, aud, day, norm)
            db.commit()
        finally:
            db.close()
        invalidate(path)


def _default_norm_map(audience):
    base = DEFAULT_WEIGHTS[_audience(audience)]
    total = sum(base.values())
    return {fid: val / total for fid, val in base.items()}


def save_custom_form(body, *, form_id=None, path=None):
    """Create or update a user-defined expression form in admin.sqlite3."""
    if not isinstance(body, dict):
        raise ValueError('自定义形态参数无效。')
    allowed = {'id', 'label', 'hint', 'prompt', 'admin_label', 'admin_hint', 'admin_prompt', 'traits', 'enabled'}
    unknown = set(body) - allowed
    if unknown:
        raise ValueError('包含不支持的自定义形态字段。')

    creating = form_id is None
    if creating:
        raw_id = body.get('id')
        if raw_id is None or not str(raw_id).strip():
            fid = 'custom_' + uuid.uuid4().hex[:8]
        else:
            fid = str(raw_id).strip()
            if not _VALID_ID_RE.match(fid):
                raise ValueError('形态 ID 需以字母开头，2–40 位字母/数字/下划线/连字符。')
        if fid in BY_ID:
            raise ValueError('该形态 ID 与内置形态冲突，请换一个名称。')
    else:
        fid = str(form_id or '').strip()
        if fid in BY_ID:
            raise ValueError('内置形态不可直接修改；你可以基于它复制生成自定义形态。')
        if not fid:
            raise ValueError('缺少形态 ID。')

    with LOCK:
        db = _connect(path)
        try:
            existing = db.execute('SELECT * FROM persona_form_custom WHERE id=?', (fid,)).fetchone()
            if creating and existing is not None:
                raise ValueError('已存在相同 ID 的自定义形态。')
            if not creating and existing is None:
                raise ValueError('找不到要修改的自定义形态。')
            if creating:
                count = db.execute('SELECT COUNT(*) FROM persona_form_custom').fetchone()[0]
                if count >= MAX_CUSTOM_FORMS:
                    raise ValueError(f'最多可创建 {MAX_CUSTOM_FORMS} 个自定义形态。')

            label = _clean_single_line(
                body.get('label', existing['label'] if existing else ''), '形态名称', required=True, max_len=24)
            prompt = _clean_prompt_text(
                body.get('prompt', existing['prompt'] if existing else ''), '语气规则', required=True, min_len=4, max_len=800)
            hint_raw = body['hint'] if 'hint' in body else (existing['hint'] if existing else '')
            hint = _clean_single_line(hint_raw, '一句话简介', required=False, max_len=80)
            if not hint:
                first_line = prompt.splitlines()[0].strip()
                hint = first_line[:36] + ('…' if len(first_line) > 36 else '')

            admin_label = _clean_single_line(
                body['admin_label'] if 'admin_label' in body else (existing['admin_label'] if existing else ''),
                '对管理者专用名称', required=False, max_len=24)
            admin_hint = _clean_single_line(
                body['admin_hint'] if 'admin_hint' in body else (existing['admin_hint'] if existing else ''),
                '对管理者专用简介', required=False, max_len=80)
            admin_prompt = _clean_prompt_text(
                body['admin_prompt'] if 'admin_prompt' in body else (existing['admin_prompt'] if existing else ''),
                '对管理者专用语气', required=False, min_len=4, max_len=800)

            if 'traits' in body:
                traits = _clean_traits(body.get('traits'))
            elif existing is not None:
                try:
                    traits = json.loads(existing['traits_json'] or '{}')
                except ValueError:
                    traits = {}
            else:
                traits = {}

            if 'enabled' in body:
                if type(body['enabled']) is not bool:
                    raise ValueError('启用状态需要布尔值。')
                enabled = body['enabled']
            else:
                enabled = bool(existing['enabled']) if existing is not None else True

            now = time.time()
            traits_json = json.dumps(traits, ensure_ascii=False, separators=(',', ':'))
            if creating:
                max_order = db.execute('SELECT COALESCE(MAX(sort_order), 0) FROM persona_form_custom').fetchone()[0]
                db.execute(
                    '''INSERT INTO persona_form_custom(
                         id,label,hint,prompt,admin_label,admin_hint,admin_prompt,
                         traits_json,enabled,sort_order,created,updated)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (fid, label, hint, prompt, admin_label, admin_hint, admin_prompt,
                     traits_json, int(enabled), int(max_order) + 1, now, now),
                )
            else:
                db.execute(
                    '''UPDATE persona_form_custom SET
                         label=?,hint=?,prompt=?,admin_label=?,admin_hint=?,admin_prompt=?,
                         traits_json=?,enabled=?,updated=?
                       WHERE id=?''',
                    (label, hint, prompt, admin_label, admin_hint, admin_prompt,
                     traits_json, int(enabled), now, fid),
                )
                if not enabled:
                    db.execute("DELETE FROM persona_form_state WHERE form=?", (fid,))
            db.commit()
        finally:
            db.close()
        invalidate(path)
    return form_detail(get_form(fid, path=path))


def delete_custom_form(form_id, *, path=None):
    """Delete a custom form and prune references from weights, exclusions, daily pools and state."""
    fid = str(form_id or '').strip()
    if not fid:
        raise ValueError('缺少要删除的形态 ID。')
    if fid in BY_ID:
        raise ValueError('内置形态不能删除。')
    with LOCK:
        db = _connect(path)
        try:
            row = db.execute('SELECT id FROM persona_form_custom WHERE id=?', (fid,)).fetchone()
            if row is None:
                raise ValueError('找不到要删除的自定义形态。')
            db.execute('DELETE FROM persona_form_custom WHERE id=?', (fid,))
            db.execute('DELETE FROM persona_form_state WHERE form=?', (fid,))
            now = time.time()
            for wr in db.execute('SELECT persona_id, audience, weights_json FROM persona_form_weights').fetchall():
                try:
                    data = json.loads(wr['weights_json'] or '{}')
                except ValueError:
                    continue
                if isinstance(data, dict) and fid in data:
                    data.pop(fid, None)
                    positive = {k: v for k, v in data.items() if isinstance(v, (int, float)) and v > 0}
                    if positive:
                        db.execute(
                            'UPDATE persona_form_weights SET weights_json=?, updated=? WHERE persona_id=? AND audience=?',
                            (json.dumps(positive, ensure_ascii=False, separators=(',', ':')),
                             now, wr['persona_id'], wr['audience']),
                        )
                    else:
                        db.execute(
                            'DELETE FROM persona_form_weights WHERE persona_id=? AND audience=?',
                            (wr['persona_id'], wr['audience']),
                        )
            for pr in db.execute('SELECT persona_id, audience, excluded_json FROM persona_form_profiles').fetchall():
                try:
                    excl = json.loads(pr['excluded_json'] or '[]')
                except ValueError:
                    continue
                if isinstance(excl, list) and fid in excl:
                    cleaned = [x for x in excl if x != fid]
                    db.execute(
                        'UPDATE persona_form_profiles SET excluded_json=?, updated=? WHERE persona_id=? AND audience=?',
                        (json.dumps(cleaned, ensure_ascii=False, separators=(',', ':')),
                         now, pr['persona_id'], pr['audience']),
                    )
            for dr in db.execute('SELECT day, persona_id, audience, weights_json FROM persona_form_daily_pool').fetchall():
                try:
                    pdata = json.loads(dr['weights_json'] or '{}')
                except ValueError:
                    continue
                if isinstance(pdata, dict) and fid in pdata:
                    db.execute(
                        'DELETE FROM persona_form_daily_pool WHERE day=? AND persona_id=? AND audience=?',
                        (dr['day'], dr['persona_id'], dr['audience']),
                    )
            db.commit()
        finally:
            db.close()
        invalidate(path)
    return fid


def duplicate_weights(src_persona_id, dst_persona_id, *, path=None):
    """Copy saved form weights and profile modes/exclusions when duplicating a persona card."""
    src = str(src_persona_id or '').strip()
    dst = str(dst_persona_id or '').strip()
    if not src or not dst or src == dst:
        return
    with LOCK:
        db = _connect(path)
        try:
            now = time.time()
            for row in db.execute(
                'SELECT audience, weights_json FROM persona_form_weights WHERE persona_id=?', (src,)
            ).fetchall():
                db.execute(
                    '''INSERT INTO persona_form_weights(persona_id,audience,weights_json,updated)
                       VALUES(?,?,?,?) ON CONFLICT(persona_id,audience) DO UPDATE SET
                       weights_json=excluded.weights_json,updated=excluded.updated''',
                    (dst, row['audience'], row['weights_json'], now),
                )
            for row in db.execute(
                'SELECT audience, mode, excluded_json FROM persona_form_profiles WHERE persona_id=?', (src,)
            ).fetchall():
                db.execute(
                    '''INSERT INTO persona_form_profiles(persona_id,audience,mode,excluded_json,updated)
                       VALUES(?,?,?,?,?) ON CONFLICT(persona_id,audience) DO UPDATE SET
                       mode=excluded.mode,excluded_json=excluded.excluded_json,updated=excluded.updated''',
                    (dst, row['audience'], row['mode'], row['excluded_json'], now),
                )
            db.commit()
        finally:
            db.close()
        invalidate(path)


def delete_persona_data(persona_id, *, path=None):
    """Remove per-persona weight profiles, daily pools and daily state when deleting a persona card."""
    pid = str(persona_id or '').strip()
    if not pid:
        return
    with LOCK:
        db = _connect(path)
        try:
            for tbl in ('persona_form_weights', 'persona_form_profiles', 'persona_form_daily_pool', 'persona_form_state'):
                if table_exists(db, tbl):
                    db.execute(f'DELETE FROM {tbl} WHERE persona_id=?', (pid,))
            db.commit()
        finally:
            db.close()
        invalidate(path)


def _rng_for(persona_id, day, audience):
    digest = hashlib.sha256(
        ('persona-form-v2|%s|%s|%s' % (day, persona_id, audience)).encode('utf-8')).digest()
    return random.Random(int.from_bytes(digest[:8], 'big'))


def roll(persona_id, day, audience='others', *, path=None, weights_map=None):
    """Stable daily pick from the persona/audience profile; same day/persona returns same form."""
    return choose(
        _rng_for(persona_id, day, _audience(audience)),
        audience,
        persona_id=persona_id,
        path=path,
        weights_map=weights_map,
    )


def state(persona_id, *, path=None, now=None, audience='others'):
    pid = str(persona_id or '').strip()
    aud = _audience(audience)
    day = _day(now)
    row = None
    norm = normalized_weights(pid, aud, path=path, now=now)
    items_by_id = {item['id']: item for item in catalog(path=path, include_disabled=True)}
    with LOCK:
        db = _connect(path)
        try:
            enabled = bool(db.execute('SELECT enabled FROM persona_form_settings WHERE id=1').fetchone()[0])
            if pid:
                row = db.execute(
                    'SELECT * FROM persona_form_state WHERE day=? AND persona_id=? AND audience=?',
                    (day, pid, aud),
                ).fetchone()
                stale_dice = (
                    row is not None
                    and row['source'] == 'dice'
                    and row['form'] not in norm
                )
                missing_or_deleted = (
                    row is not None
                    and (row['form'] not in items_by_id or not items_by_id[row['form']]['enabled'])
                )
                if row is None or stale_dice or missing_or_deleted:
                    form = roll(pid, day, aud, path=path, weights_map=norm)
                    db.execute(
                        '''INSERT INTO persona_form_state(day,persona_id,audience,form,source,updated)
                           VALUES(?,?,?,?,?,?) ON CONFLICT(day,persona_id,audience) DO UPDATE SET
                           form=excluded.form,source='dice',updated=excluded.updated''',
                        (day, pid, aud, form, 'dice', time.time()),
                    )
                    db.commit()
                    row = db.execute(
                        'SELECT * FROM persona_form_state WHERE day=? AND persona_id=? AND audience=?',
                        (day, pid, aud),
                    ).fetchone()
        finally:
            db.close()
    form = row['form'] if row else ''
    item = items_by_id.get(form) or {}
    meta = form_meta(item, aud) if item else {}
    return dict(day=day, persona_id=pid, audience=aud, enabled=enabled, form=form,
                label=meta.get('label', ''), hint=meta.get('hint', ''),
                source=(row['source'] if row else ''))


def set_form(persona_id, form, *, path=None, now=None, audience='others'):
    pid = str(persona_id or '').strip()
    aud = _audience(audience)
    if not pid:
        raise ValueError('尚未配置人格卡。')
    item = get_form(form, path=path)
    if item is None:
        raise ValueError('未知的形态。')
    if not item['enabled']:
        raise ValueError('该自定义形态已停用，请先启用后再锁定。')
    day = _day(now)
    with LOCK:
        db = _connect(path)
        try:
            db.execute('''INSERT INTO persona_form_state(day,persona_id,audience,form,source,updated)
                          VALUES(?,?,?,?,'manual',?) ON CONFLICT(day,persona_id,audience) DO UPDATE SET
                          form=excluded.form,source='manual',updated=excluded.updated''',
                       (day, pid, aud, item['id'], time.time()))
            db.commit()
        finally:
            db.close()
        invalidate(path)
    return state(pid, path=path, now=now, audience=aud)


def set_enabled(enabled, *, path=None):
    if type(enabled) is not bool:
        raise ValueError('启用开关需要布尔值。')
    with LOCK:
        db = _connect(path)
        try:
            db.execute('''INSERT INTO persona_form_settings(id,enabled) VALUES(1,?)
                          ON CONFLICT(id) DO UPDATE SET enabled=excluded.enabled''',
                       (int(enabled),))
            db.commit()
        finally:
            db.close()
        invalidate(path)


def choose(rng, audience='others', *, persona_id='', path=None, weights_map=None, now=None):
    """One weighted draw from the persona/audience profile."""
    weights = weights_map if weights_map is not None else normalized_weights(persona_id, audience, path=path, now=now)
    if not weights:
        weights = _default_norm_map(audience)
    value = float(rng.random())
    total = 0.0
    for form, weight in weights.items():
        total += weight
        if value < total:
            return form
    return next(reversed(weights))


def directive_for(form, audience='others', *, path=None):
    item = get_form(form, path=path)
    if not item or not item.get('enabled', True):
        return ''
    aud = _audience(audience)
    label = item.get('admin_label') if aud == 'admin' and item.get('admin_label') else item['label']
    prompt = item.get('admin_prompt') if aud == 'admin' and item.get('admin_prompt') else item['prompt']
    return '\n\n' + PREFACE.format(label=label) + '\n' + prompt + '\n'


def pinned(persona_id, *, path=None, now=None, audience='others'):
    """Read today's manual pin without rolling; dice rows are not pins."""
    pid = str(persona_id or '').strip()
    aud = _audience(audience)
    day = _day(now)
    if not pid:
        return dict(enabled=False, form='', day=day, audience=aud)
    with LOCK:
        db = _connect(path)
        try:
            enabled = bool(db.execute('SELECT enabled FROM persona_form_settings WHERE id=1').fetchone()[0])
            row = db.execute('SELECT form,source FROM persona_form_state WHERE day=? AND persona_id=? AND audience=?',
                             (day, pid, aud)).fetchone()
        finally:
            db.close()
    form = row['form'] if row is not None and row['source'] == 'manual' else ''
    if form:
        item = get_form(form, path=path)
        if not item or not item.get('enabled', True):
            form = ''
    return dict(enabled=enabled, form=form, day=day, audience=aud)


def clear_today(persona_id, *, path=None, now=None, audience='others'):
    pid = str(persona_id or '').strip()
    aud = _audience(audience)
    if not pid:
        raise ValueError('尚未配置人格卡。')
    day = _day(now)
    with LOCK:
        db = _connect(path)
        try:
            db.execute('DELETE FROM persona_form_state WHERE day=? AND persona_id=? AND audience=?',
                       (day, pid, aud))
            db.commit()
        finally:
            db.close()
        invalidate(path)
    return state(pid, path=path, now=now, audience=aud)


class FormSelector:
    """Per-turn form choice with one profile per (persona_id, audience).

    Ordinary replies re-roll every turn (using either today's 3-4 daily_random
    lineup or saved manual_weights). Poke/@/name-call reuse the form chosen by
    the recent exchange for the same audience in the same group; after
    HOLD_SECONDS, midnight, or a settings change they roll again. A manual pin
    wins over both. Non-admin private chats keep the core tone and do not receive a form.
    """

    def __init__(self, path=None):
        self.path = path
        self.current = {}

    def select(self, persona_id, group, direct, rng, now, *, is_admin=False):
        pid = str(persona_id or '').strip()
        audience = 'admin' if is_admin else 'others'
        if not pid:
            return '', ''
        if str(group).startswith('private:') and not is_admin:
            return '', ''
        pin = pinned(pid, path=self.path, now=now, audience=audience)
        if not pin['enabled']:
            return '', ''
        ver = current_version()
        day = _day(now)
        weights = normalized_weights(pid, audience, path=self.path, now=now)
        key = (str(group), audience)
        current = self.current.get(key)
        hold_valid = (
            bool(direct)
            and current is not None
            and current.get('persona_id') == pid
            and current.get('day') == day
            and current.get('version') == ver
            and current.get('form') in weights
            and now - current['at'] <= HOLD_SECONDS
        )
        if pin['form']:
            form = pin['form']
        elif hold_valid:
            form = current['form']
        else:
            form = choose(rng, audience, persona_id=pid, path=self.path, weights_map=weights, now=now)
        text = directive_for(form, audience, path=self.path)
        if not text:
            form = choose(rng, audience, persona_id=pid, path=self.path, weights_map=weights, now=now)
            text = directive_for(form, audience, path=self.path)
        self.current[key] = dict(form=form, at=now, day=day, persona_id=pid, version=ver)
        return form, text
