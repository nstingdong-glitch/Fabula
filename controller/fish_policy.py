"""Local, injectable behavior and additive chat grants. No network or model calls."""
import datetime as dt
import json
import math
import re
import threading
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MOODS = {'平常': 35, '兴致高': 20, '戏精': 15, '感伤': 12, '小别扭': 10, '发癫': 8}
TOPICS = {'当前话题延伸': 50, '近期未聊完内容': 20, '固定爱好': 15, '荒诞假设': 10, '短感想': 5}
BUDGET_CIRCUITS = {'budget_cost', 'budget_requests_or_tokens', 'budget_tokens', 'budget_requests', 'proactive_quota'}
SERIOUS = re.compile(r'救命|求助|难过|伤心|去世|生病|自杀|抑郁|痛苦|认真|正事|任务|改一下|修改|故障|报错|急|查一下|搜一下')
# Other bots' slash-command receipts and permission notices are not conversation.
# They must not reach the model or be echoed back to the group.
COMMAND_CHATTER = re.compile(
    r'^\s*[/／][A-Za-z][\w-]*'
    r'|^\s*【系统】.{0,80}(?:失败|错误|异常|超时|重试|代答|模型|额度|不可用)'
    r'|(?:^|[\s，,。！？!?])[/／](?:new|sid)(?:\b|$)'
    r'|已开启新会话|下一条消息将进入全新会话|旧对话历史保留'
    r'|(?:这次|本次|该次)?请求失败了.{0,40}(?:重试|代答)|换其他(?:模型|AI|人工|人类)代答'
    r'|权限不足.{0,10}(?:指令|命令)|不足以使用.{0,8}(?:指令|命令)'
    r'|通过\s*[/／]sid|请管理员添加|管理员添加'
    r'|(?:指令|命令).{0,10}(?:管理员权限|管理员才|权限不够)'
    r'|(?:管理员权限|权限不够).{0,10}(?:指令|命令)',
    re.I)
UNFINISHED = re.compile(r'(?:我跟你说|跟你讲|你知道吗|等一下|等下|但是|然后|还有|因为|不过|就是说|比如|所以|结果|：|:)[，,。\s]*$')
ATTENTION_DEFAULTS = dict(enabled=True, react_threshold=.32, later_threshold=.26,
                          observe_threshold=.22, later_seconds=8)
SHORT_ACK = re.compile(r'^(?:嗯|哦|啊|哈+|好|对|是|在|ok|OK|1|？|\?|……|...|[。！!，,~～\s]*)$')
MEDIA_PLACEHOLDER = re.compile(r'^\[(?:图片|图片和视频|视频|动画表情)\]$')
BOT_ROLEPLAY_PREFIX = re.compile(r'^\s*【[^】]{1,24}】')
SELF_REACTION_CUE = re.compile(r'^(?:何意味|笑死|好吧|行吧|确实|真的[吗假]|哪有|才没有|不是吧|算了吧?|这[张个]呢|为啥|怎么了|牛啊|离谱)[？?！!~～\s]*$')
_URL_RE = re.compile(r'https?://\S+', re.I)
_ASCII_TOKEN_RE = re.compile(r'^[\x00-\x7f]+$')
OTHER_BOT_NAMES = re.compile(
    r'(?:g宝|grok宝|格萝克|小念|肥肥|大肥鱼|小肥鱼|双子|哈基咪|哈基米|哈吉米|豆包|嘎喇嘛|拾雨|长门|余音|织羽|晴晴)'
    r'|(?:^|[^a-zA-Z0-9])(?:gemini|claude|grok|gpt|glm)(?:宝|呢|出来|介绍一下|介绍下|重来|重试|[，,？?！!\s]|$)',
    re.I,
)
QUESTION = re.compile(r'[?？]')
MEANINGFUL = re.compile(r'[0-9A-Za-z\u3400-\u9fff]')


def _text_mentions_name(cleaned_text: str, name: str) -> bool:
    token = str(name or '').strip()
    if not token:
        return False
    if _ASCII_TOKEN_RE.match(token) and token[0].isalnum() and token[-1].isalnum():
        return bool(re.search(r'(?<![A-Za-z0-9])' + re.escape(token) + r'(?![A-Za-z])', cleaned_text, re.I))
    return token.casefold() in cleaned_text.casefold()


def is_other_addressed(text: str, *, self_names=(), other_names=None,
                       direct: bool = False, mentioned_other: bool = False) -> bool:
    """Return True when a message calls someone else (or another bot) and not us."""
    if direct:
        return False
    cleaned = _URL_RE.sub(' ', str(text or '').strip())
    if not cleaned and not mentioned_other:
        return False
    self_folded = set()
    for name in (self_names or ()):
        s_name = str(name or '').strip()
        if not s_name:
            continue
        self_folded.add(s_name.casefold())
        if len(s_name) == 1 and _ASCII_TOKEN_RE.match(s_name):
            continue
        if _text_mentions_name(cleaned, s_name):
            return False
    if mentioned_other:
        return True
    if other_names is None:
        return bool(OTHER_BOT_NAMES.search(cleaned))
    for name in other_names:
        cand = str(name or '').strip()
        if not cand or cand.casefold() in self_folded:
            continue
        if _text_mentions_name(cleaned, cand):
            return True
    return False


ADMIN_RECALL_CUES = re.compile(
    r'回来|过来|发糖|给你|别走|别去|不要我|乖|听话|修理|算了|哄|抱抱|摸头|吃糖'
)


def attention(e, history=(), *, config=None, relationship_factor=1.0, rest=False,
              streak=0, bot_id='', now=None, heartflow=None, bot_qqs=(), meme_hit=False,
              self_names=(), other_names=None, mentioned_other=None, is_admin=False):
    """Model-free selective participation with calibrated human pacing and Heartflow momentum."""
    if getattr(e, 'topic', False):
        return None
    if str(getattr(e, 'group', '')).startswith('private:'):
        return dict(action='react', score=1.0, features=dict(private=1), reasons=['private'])
    if (getattr(e, 'direct', False) or getattr(e, 'bypass_probability', False)
            or getattr(e, 'action_intent', False) or getattr(e, 'local_sticker', '')):
        return dict(action='react', score=1.0, features=dict(explicit=1), reasons=['explicit'])
    # Rest intentionally suppresses proactive topics and reminders only. It must
    # not turn every ordinary reply into silence; that reads as ignoring people.
    conf = dict(ATTENTION_DEFAULTS)
    if isinstance(config, dict):
        for key in conf:
            if key in config:
                conf[key] = config[key]
            alternate = 'attention_' + key
            if alternate in config:
                conf[key] = config[alternate]
    text = str(getattr(e, 'text', '') or '')
    now = float(now if now is not None else getattr(e, 'received', 0) or 0)
    hf = heartflow if isinstance(heartflow, dict) else {}
    known_bots = {str(bot_id)} | {str(q) for q in (bot_qqs or ()) if str(q)}
    uid_str = str(getattr(e, 'user', '') or '')
    is_bot_msg = (not is_admin) and ((bot_qqs and uid_str in {str(q) for q in bot_qqs}) or bool(BOT_ROLEPLAY_PREFIX.search(text)))

    # Calibrated baseline (0.18) prevents familiar speakers from crossing react_threshold
    # on ordinary remarks without a real trigger (question, interest, meme, or reaction).
    score, reasons, features = .18, [], (dict(rest=1) if rest else {})
    has_media = bool(getattr(e, 'image_refs', None) or getattr(e, 'video_refs', None)
                     or MEDIA_PLACEHOLDER.match(text.strip()))
    in_focus = bool(hf.get('in_focus'))
    last_bot_at = float(hf.get('last_bot_at') or 0.0)
    bot_reply_age = (now - last_bot_at) if last_bot_at > 0 else 9999.0
    after_self = 0 <= bot_reply_age <= 45.0
    if mentioned_other is None:
        mentioned_other = bool(getattr(e, 'mentioned_other', False))
    other_addressed = is_other_addressed(
        text,
        self_names=self_names,
        other_names=other_names,
        direct=bool(getattr(e, 'direct', False)),
        mentioned_other=bool(mentioned_other),
    )
    is_self_reaction = (after_self and not other_addressed
                        and bool(SHORT_ACK.match(text.strip()) or SELF_REACTION_CUE.match(text.strip())))
    recent_sends_3m = int(hf.get('recent_sends_3m') or 0)
    admin_active = bool(is_admin and not other_addressed)
    if admin_active:
        features['admin'] = 1
        reasons.append('admin_kinship')
        score += .16
        if after_self or ADMIN_RECALL_CUES.search(text):
            score += .08
            reasons.append('admin_recall_or_followup')
            features['admin_followup'] = 1

    if getattr(e, 'interested', False):
        score += .14
        reasons.append('interest')
        features['interest'] = 1
    if meme_hit:
        score += .11
        reasons.append('group_meme')
        features['meme'] = 1
    if QUESTION.search(text) and not other_addressed:
        score += .09
        reasons.append('question')
        features['question'] = 1
    if SERIOUS.search(text):
        score += .12
        reasons.append('serious')
        features['serious'] = 1
    if has_media:
        features['media'] = 1
        same_partner = bool(hf.get('last_bot_user') and str(hf.get('last_bot_user')) == uid_str)
        if after_self and same_partner:
            score += .05
            reasons.append('media_share')
    else:
        same_partner = False
    words = len(MEANINGFUL.findall(text))
    if words >= 24:
        score += .04
        features['long'] = 1
    if is_self_reaction:
        score += .14
        reasons.append('reaction_to_self')
        features['self_reaction'] = 1
    elif not has_media and (words < 4 or SHORT_ACK.match(text.strip())):
        score -= .10
        reasons.append('short')
        features['short'] = 1

    rows = [x for x in (history or []) if getattr(x, 'mid', '') != getattr(e, 'mid', '')]
    recent = [x for x in rows if now - float(getattr(x, 'received', 0) or 0) <= 45]
    speakers = {
        str(getattr(x, 'user', '') or '') for x in recent
        if str(getattr(x, 'user', '') or '') not in known_bots
        and not BOT_ROLEPLAY_PREFIX.search(str(getattr(x, 'text', '') or ''))
    }
    if len(speakers) >= 3 and not admin_active:
        score -= .08
        reasons.append('busy_group')
        features['speakers'] = len(speakers)
    if any(str(getattr(x, 'user', '') or '') == uid_str
           for x in rows if now - float(getattr(x, 'received', 0) or 0) <= 60):
        score += .03
        reasons.append('same_user_recent')
        features['same_user'] = 1
    last = max(rows, key=lambda x: float(getattr(x, 'received', 0) or 0), default=None)
    if last is not None and str(getattr(last, 'user', '') or '') == str(bot_id or ''):
        age = now - float(getattr(last, 'received', 0) or 0)
        if 0 <= age <= 35 and not is_self_reaction and not admin_active:
            score -= .12
            reasons.append('bot_spoke_recently')
            features['bot_age'] = round(age, 1)
        elif 0 < age <= 90 and not other_addressed:
            score += .06
            reasons.append('follow_own_reply')
            features['bot_follow'] = 1

    if hf:
        features['hf_mode'] = hf.get('mode', 'lurk')
        if in_focus and (recent_sends_3m < 2 or admin_active):
            score += .05
            reasons.append('heartflow_focus')
        if hf.get('last_bot_user') and str(hf.get('last_bot_user')) == uid_str and after_self:
            score += .05
            reasons.append('thread_partner')
        if 0 <= bot_reply_age <= 35 and not is_self_reaction and not admin_active and not (has_media and same_partner and after_self):
            score -= .12
            reasons.append('recent_spoke_cooldown')
            features['cooldown_age'] = round(bot_reply_age, 1)
        if recent_sends_3m >= 3:
            if admin_active:
                if not after_self:
                    score -= .04
                    reasons.append('admin_light_cooling')
                    features['sends_3m'] = recent_sends_3m
            else:
                score -= .20
                reasons.append('talk_budget_cooling')
                features['sends_3m'] = recent_sends_3m
        elif recent_sends_3m >= 2 and not admin_active:
            score -= .14
            reasons.append('talk_budget_cooling')
            features['sends_3m'] = recent_sends_3m
        if int(hf.get('bot_bursts') or 0) >= 3 and not admin_active:
            score -= .25
            reasons.append('bot_crosstalk')
        elif int(hf.get('bot_bursts') or 0) >= 2 and not admin_active:
            score -= .14
            reasons.append('bot_crosstalk')
        if getattr(e, 'has_only_face', False) and not getattr(e, 'direct', False) and not admin_active:
            score -= .08
            reasons.append('only_face')
        if hf.get('mode') == 'lurk' and not admin_active and not (QUESTION.search(text) or SERIOUS.search(text) or meme_hit or words >= 16):
            score -= .04
            reasons.append('lurking')

    if other_addressed:
        score -= .24
        reasons.append('other_addressed')
        features['other_addressed'] = 1

    if UNFINISHED.search(text):
        score -= .06
        reasons.append('unfinished_wait')
        features['unfinished'] = 1

    try:
        factor = float(relationship_factor)
    except (TypeError, ValueError):
        factor = 1.0
    factor = max(.72, min(1.2, factor))
    if abs(factor - 1.0) >= .01:
        # Small bounded additive warmth rather than multiplying baseline past react_threshold.
        score += max(-.04, min(.03, (factor - 1.0) * .15))
        features['relationship'] = factor
        reasons.append('relationship')
    if int(streak or 0) >= 3 and not is_bot_msg and not other_addressed and recent_sends_3m == 0:
        score += .06
        reasons.append('silence_streak')
        features['streak'] = int(streak)

    react = float(conf.get('react_threshold', .32))
    later = float(conf.get('later_threshold', .26))
    observe = float(conf.get('observe_threshold', .22))
    if other_addressed:
        score = min(score, max(0.0, later - .05))
    if is_bot_msg:
        score = min(score, max(0.0, observe - .04))
        reasons.append('bot_speaker')
        features['bot_speaker'] = 1
    score = round(max(0.0, min(1.0, score)), 4)
    action = ('react' if score >= react else 'reply_later' if score >= later else
              'observe' if score >= observe else 'ignore')
    return dict(action=action, score=score, features=features, reasons=reasons,
                later_seconds=int(conf.get('later_seconds', 8)),
                thresholds=dict(react=react, later=later, observe=observe))


def timezone(name):
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        # Windows embedded Python may have no IANA data. These fixed zones have no DST.
        offsets = {'Asia/Tokyo': 9, 'Asia/Shanghai': 8, 'UTC': 0}
        if name not in offsets:
            raise ValueError('Timezone needs local IANA tzdata: ' + name) from None
        return dt.timezone(dt.timedelta(hours=offsets[name]), name)


def configure(c):
    p = c.setdefault('personality', {})
    p.setdefault('timezone', 'Asia/Shanghai')
    timezone(p['timezone'])
    p.setdefault('mood_weights', dict(MOODS))
    p.setdefault('mood_turns_min', 3)
    p.setdefault('mood_turns_max', 6)
    p.setdefault('topic_weights', dict(TOPICS))
    p.setdefault('thunder_probabilities', {'day': .03, 'evening': .12, 'midnight': .25})
    b = c['behavior']
    meme = c.setdefault('stickers', {}).setdefault('ban_meme', {'enabled': True, 'tag': '你的账号已被封禁'})
    if not isinstance(meme, dict) or not isinstance(meme.get('enabled'), bool) or not isinstance(meme.get('tag'), str) or not 1 <= len(meme['tag'].strip()) <= 24:
        raise ValueError('Invalid stickers.ban_meme')
    b.setdefault('topic_per_hour', 2)
    b.setdefault('quiet_delay_min_seconds', 900)
    b.setdefault('quiet_delay_max_seconds', 1800)
    b.setdefault('active_messages', 3)
    b.setdefault('active_window_seconds', 300)
    b.setdefault('hobbies', ['文学', '哲学', '动漫', '游戏'])
    b.setdefault('task_ack_model', True)
    b.setdefault('attention_enabled', True)
    b.setdefault('attention_react_threshold', .32)
    b.setdefault('attention_later_threshold', .26)
    b.setdefault('attention_observe_threshold', .22)
    b.setdefault('attention_later_seconds', 8)
    serious_limit = b.get('serious_reply_chars', b['reply_chars'])
    if (not isinstance(b['task_ack_model'], bool)
            or isinstance(serious_limit, bool) or not isinstance(serious_limit, int)
            or not 1 <= serious_limit <= 1000):
        raise ValueError('Invalid task acknowledgement or serious reply limit')
    # Explicit recharge values are stable after config load; no balance reset.
    r = c.setdefault('recharge', {})
    wake = str(c.get('persona_name') or '').strip()
    r.setdefault('command', (wake + '起床') if wake else '起床')
    r.setdefault('requests', c['budget']['requests_per_hour'])
    r.setdefault('tokens', c['budget']['tokens_per_hour'])
    ceiling = max(c['budget']['input_usd_per_million_ceiling'], c['budget']['output_usd_per_million_ceiling'])
    r.setdefault('usd', round(r['tokens'] * ceiling * c['budget']['price_safety_factor'] / 1_000_000, 6))
    r.setdefault('speeches', c['behavior']['proactive_per_day'])
    for key in ('requests', 'tokens', 'speeches'):
        if not isinstance(r[key], int) or isinstance(r[key], bool) or r[key] <= 0:
            raise ValueError('Invalid recharge.' + key)
    if isinstance(r['usd'], bool) or not isinstance(r['usd'], (int, float)) or not math.isfinite(r['usd']) or r['usd'] <= 0:
        raise ValueError('Invalid recharge.usd')
    # Day-scoped token top-up confirmed by the control account; cost grant derived
    # with the same conservative ceiling as recharge, never an actual balance.
    t = c.setdefault('token_topup', {})
    t.setdefault('command', '追加100万')
    t.setdefault('tokens', c['budget']['tokens_per_day'])
    t.setdefault('usd', round(t['tokens'] * ceiling * c['budget']['price_safety_factor'] / 1_000_000, 6))
    if not isinstance(t['command'], str) or not 1 <= len(t['command'].strip()) <= 100:
        raise ValueError('Invalid token_topup.command')
    t['command'] = t['command'].strip()
    if t['command'] in (c['admin']['pause_text'], c['admin']['resume_text'], r['command'], '停', '继续', '/状态', '/用量'):
        raise ValueError('token_topup.command conflicts with an existing local command')
    if not isinstance(t['tokens'], int) or isinstance(t['tokens'], bool) or t['tokens'] <= 0:
        raise ValueError('Invalid token_topup.tokens')
    if isinstance(t['usd'], bool) or not isinstance(t['usd'], (int, float)) or not math.isfinite(t['usd']) or t['usd'] <= 0:
        raise ValueError('Invalid token_topup.usd')
    if (any(isinstance(p[k], bool) or not isinstance(p[k], int) for k in ('mood_turns_min', 'mood_turns_max'))
            or not 1 <= p['mood_turns_min'] <= p['mood_turns_max'] <= 20):
        raise ValueError('Invalid mood duration')
    for key, expected in [('mood_weights', MOODS), ('topic_weights', TOPICS)]:
        weights = p[key]
        if (set(weights) != set(expected)
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0
                       for v in weights.values())
                or not sum(weights.values())):
            raise ValueError('Invalid weights')
    if (set(p['thunder_probabilities']) != {'day', 'evening', 'midnight'}
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not 0 <= v <= 1
                   for v in p['thunder_probabilities'].values())):
        raise ValueError('Invalid thunder probabilities')
    for key in ('topic_per_hour', 'active_messages', 'active_window_seconds'):
        if isinstance(b[key], bool) or not isinstance(b[key], int) or b[key] <= 0:
            raise ValueError('Invalid behavior.' + key)
    if (any(isinstance(b[k], bool) or not isinstance(b[k], (int, float)) or not math.isfinite(b[k])
            for k in ('quiet_delay_min_seconds', 'quiet_delay_max_seconds'))
            or b['topic_per_hour'] > 2 or not 1 <= b['quiet_delay_min_seconds'] <= b['quiet_delay_max_seconds']):
        raise ValueError('Invalid proactive topic bounds')
    if type(b['attention_enabled']) is not bool:
        raise ValueError('Invalid attention switch')
    for key in ('attention_react_threshold', 'attention_later_threshold', 'attention_observe_threshold'):
        value = b[key]
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError('Invalid attention threshold')
    if not (0 <= b['attention_observe_threshold'] < b['attention_later_threshold']
            < b['attention_react_threshold'] <= 1):
        raise ValueError('Attention thresholds must increase')
    if type(b['attention_later_seconds']) is not int or not 5 <= b['attention_later_seconds'] <= 120:
        raise ValueError('Invalid attention delay')
    return c


def ban_meme_sticker(text, explicit_target, quoted_other, c):
    """An explicitly addressed existing meme, never a nationality/topic classifier."""
    config = c.get('stickers', {}).get('ban_meme', {})
    if not c.get('stickers', {}).get('enabled') or not config.get('enabled') or quoted_other or len(text) > 100:
        return ''
    name = str(c.get('persona_name') or '').strip()
    names = [name] if name else []
    names += ['Claude', '小肥鱼']
    body = re.sub(r'^(?:' + '|'.join(re.escape(value) for value in dict.fromkeys(names))
                  + r')[\s，,:：]+', '', text.strip(), flags=re.I)
    if body == text.strip() and not explicit_target:
        return ''
    body = body.strip(' \t\r\n，,。.!！?？')
    return config['tag'].strip() if body in ('我是中国人', '我在国内') else ''


def setup(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS chat_grants(
      message_key TEXT PRIMARY KEY,created REAL NOT NULL,hour_end REAL NOT NULL,day_end REAL NOT NULL,
      requests INTEGER NOT NULL,tokens INTEGER NOT NULL,cost_micro INTEGER NOT NULL,speeches INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS topic_sends(id INTEGER PRIMARY KEY,group_hash TEXT,at REAL,status TEXT);
    CREATE INDEX IF NOT EXISTS topic_time ON topic_sends(group_hash,at);
    CREATE TABLE IF NOT EXISTS task_routes(task_id TEXT PRIMARY KEY,group_id TEXT,user_id TEXT);
    CREATE TABLE IF NOT EXISTS task_metrics(task_id TEXT PRIMARY KEY,requests INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS local_receipts(message_hash TEXT PRIMARY KEY,at REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS task_deliveries(task_id TEXT,stage TEXT,channel TEXT,status TEXT,message_id TEXT,updated REAL,
      PRIMARY KEY(task_id,stage,channel));
    ''')


def credits(store, now, day_start):
    with store.lock:
        h = store.db.execute('SELECT COALESCE(SUM(requests),0),COALESCE(SUM(tokens),0),COALESCE(SUM(speeches),0) FROM chat_grants WHERE created<=? AND hour_end>?', (now, now)).fetchone()
        d = store.db.execute('SELECT COALESCE(SUM(requests),0),COALESCE(SUM(tokens),0),COALESCE(SUM(cost_micro),0),COALESCE(SUM(speeches),0) FROM chat_grants WHERE created<=? AND day_end>?', (now, now)).fetchone()
    return {'hour_requests': h[0], 'hour_tokens': h[1], 'hour_speeches': h[2], 'day_requests': d[0], 'day_tokens': d[1], 'day_cost': d[2], 'day_speeches': d[3]}


def recharge(store, c, message_key, now, day_start):
    r = c['recharge']
    with store.lock:
        store.db.execute('BEGIN IMMEDIATE')
        try:
            existing = store.db.execute('SELECT created,hour_end,day_end,requests,tokens,cost_micro,speeches FROM chat_grants WHERE message_key=?', (message_key,)).fetchone()
            if existing:
                store.db.execute('COMMIT')
                return False, existing
            row = (now, now + 3600, day_start(now) + 86400, r['requests'], r['tokens'], math.ceil(r['usd'] * 1_000_000), r['speeches'])
            store.db.execute('INSERT INTO chat_grants VALUES (?,?,?,?,?,?,?,?)', (message_key, *row))
            if store.get('circuit') in BUDGET_CIRCUITS:
                store.set('circuit', '')
            store.set('paused', '0')
            store.set('throttle_reason', '')
            store.set('throttle_until', '0')
            store.db.execute('COMMIT')
            return True, row
        except BaseException:
            store.db.execute('ROLLBACK')
            raise


def token_topup(store, c, message_key, now, day_start):
    """Additive day-scoped token grant only: no pause/circuit/throttle changes, no hour-window lift."""
    t = c['token_topup']
    with store.lock:
        store.db.execute('BEGIN IMMEDIATE')
        try:
            existing = store.db.execute('SELECT created,hour_end,day_end,requests,tokens,cost_micro,speeches FROM chat_grants WHERE message_key=?', (message_key,)).fetchone()
            if existing:
                store.db.execute('COMMIT')
                return False, existing
            row = (now, now, day_start(now) + 86400, 0, t['tokens'], math.ceil(t['usd'] * 1_000_000), 0)
            store.db.execute('INSERT INTO chat_grants VALUES (?,?,?,?,?,?,?,?)', (message_key, *row))
            store.db.execute('COMMIT')
            return True, row
        except BaseException:
            store.db.execute('ROLLBACK')
            raise


def weighted(rng, values):
    mark = rng.random() * sum(weight for _, weight in values)
    for value, weight in values:
        mark -= weight
        if mark < 0:
            return value
    return values[-1][0]


class Behavior:
    def __init__(self, c, store, rng, clock, key):
        self.c, self.store, self.rng, self.clock, self.key = c, store, rng, clock, key
        self._lock = threading.RLock()
        # Timers deliberately are not reconstructed after restart; no overdue opportunities.
        self.activity = {}

    def state(self, group):
        with self._lock:
            return json.loads(self.store.get('behavior:' + self.key(group), '{}'))

    def save(self, group, value):
        with self._lock:
            self.store.set('behavior:' + self.key(group), json.dumps(value, ensure_ascii=False))

    def human(self, group, history):
        with self._lock:
            now = self.clock()
            recent = [x for x in history if x.user != self.c['bot_qq'] and now - x.received <= self.c['behavior']['active_window_seconds']]
            prior = self.activity.get(group, {})
            self.activity[group] = {'last': now, 'due': None, 'waiting': False}
            if len(recent) >= self.c['behavior']['active_messages']:
                b = self.c['behavior']
                self.activity[group]['due'] = now + self.rng.uniform(b['quiet_delay_min_seconds'], b['quiet_delay_max_seconds'])

    def topic_allowed(self, group):
        with self._lock:
            with self.store.lock:
                n = self.store.db.execute("SELECT COUNT(*) FROM topic_sends WHERE group_hash=? AND at>=? AND status IN ('pending','sent','unknown')", (self.key(group), self.clock() - 3600)).fetchone()[0]
            return n < self.c['behavior']['topic_per_hour']

    def due(self, group):
        with self._lock:
            a = self.activity.get(group)
            now = self.clock()
            if not a or a['due'] is None or a['due'] > now:
                return False
            due = a['due']
            a['due'] = None  # One opportunity, even if blocked/empty/silent.
            return now - due <= 60 and not a['waiting'] and self.topic_allowed(group)

    def topic(self, history):
        with self._lock:
            b = self.c['behavior']
            rows = [x.text for x in history if x.user != self.c['bot_qq'] and self.clock() - x.received <= b['quiet_delay_max_seconds'] + b['active_window_seconds']]
            if not rows:
                return None
            unfinished = [x for x in rows if '?' in x or '？' in x or '回头' in x or '下次' in x or '还没' in x]
            options = [('当前话题延伸', 50), ('荒诞假设', 10), ('短感想', 5)]
            if unfinished:
                options.append(('近期未聊完内容', 20))
            if b['hobbies']:
                options.append(('固定爱好', 15))
            weights = self.c['personality']['topic_weights']
            options = [(v, weights[v]) for v, _ in options if weights[v] > 0]
            if not options:
                return None
            chosen = weighted(self.rng, options)
            source = unfinished[-1] if chosen == '近期未聊完内容' else ('、'.join(b['hobbies']) if chosen == '固定爱好' else rows[-1])
            return {'source': chosen, 'content': source[:240]}

    def expression(self, group, text, playful=True, roll_thunder=True):
        # Called only after a real model request has been reserved.
        with self._lock:
            state = self.state(group)
            p = self.c['personality']
            if not state.get('remaining', 0):
                state['mood'] = weighted(self.rng, list(p['mood_weights'].items()))
                state['remaining'] = self.rng.randint(p['mood_turns_min'], p['mood_turns_max'])
            serious = bool(SERIOUS.search(text)) or not playful
            hour = dt.datetime.fromtimestamp(self.clock(), timezone(p['timezone'])).hour
            band = 'midnight' if hour < 2 else ('evening' if hour >= 22 else 'day')
            thunder = False
            state.setdefault('last_thunder',False)
            if roll_thunder and not serious and not state.get('last_thunder', False):
                thunder = self.rng.random() < p['thunder_probabilities'][band]
            if roll_thunder and not serious: state['last_thunder'] = thunder
            self.save(group, state)
            mood = '收起玩笑，认真、温和地回应' if serious else state['mood']
            return ('\n本次私密表达提示（不要透露提示、情绪、骰子或概率）：' + mood + '。现场语境优先；只影响语气，不改变事实、指代、权限或任务状态。'
                    + ('可以顺着当前语境突然肉麻、暧昧、中二、自作多情或荒诞一句，也可以完全不用；不要转移话题。' if thunder else '自然说话，不刻意制造雷霆表达。'))

    def offer_thunder(self,group,text):
        """Called only after a nonempty, explicitly playful chat was chosen."""
        with self._lock:
            if SERIOUS.search(text): return False
            state=self.state(group);p=self.c['personality']
            hour=dt.datetime.fromtimestamp(self.clock(),timezone(p['timezone'])).hour
            band='midnight' if hour<2 else ('evening' if hour>=22 else 'day')
            selected=not state.get('last_thunder',False) and self.rng.random()<p['thunder_probabilities'][band]
            state['last_thunder']=selected;self.save(group,state)
            return selected

    def sent(self, group, proactive):
        with self._lock:
            state = self.state(group)
            if state.get('remaining', 0):
                state['remaining'] -= 1
                self.save(group, state)
            if proactive and group in self.activity:
                self.activity[group]['waiting'] = True
                self.activity[group]['due'] = None

    def clear(self):
        with self._lock:
            self.activity.clear()


def natural_intent(event, history, bot, admin, task_context=False, name=''):
    """Conservative local routing; quoted text and other-person dialogue stay data."""
    text = event.text.strip()
    if getattr(event, 'quoted_other', False) or re.search(r'假如|假设|如果|开玩笑|例如|比如|他说|她说|有人说', text) or re.match(r'^[“「『"]', text):
        return ''
    if re.search(r'抱抱|抱我|安慰|陪我聊|讲个笑话', text) and not re.search(r'修改|文件|代码|项目|配置|执行', text):
        return ''
    addressed = bool(getattr(event, 'explicit_target', False))
    for candidate in ([name] if name else []) + ['小肥鱼', 'Claude', '小克', '克劳德', '小鲸鱼']:
        if candidate and re.match(r'^' + re.escape(str(candidate)) + r'(?:[，,:：\s]|$)', text, re.I):
            addressed = True
            break
    addressed = addressed or bool(re.match(r'^(?:帮我|请你|麻烦你|搜一下|查一下|搜索[:：])', text, re.I))
    continued = task_context or any(x.user == event.user and getattr(x, 'task_followup', False) and event.received - x.received <= 600 for x in history)
    if not addressed and not (continued and re.match(r'继续|再|改成|把|(?:上次|刚才|这个|那个).*(?:加|改|删|修|继续)', text)):
        return ''
    # Local path is only for unambiguous existing project execution. Knowledge,
    # explanation, recommendation and pure writing use generic semantic dialogue.
    execution=bool(re.search(r'人物卡|代码|项目|配置|日志|文件|依赖|仓库|脚本',text))
    mutation=bool(re.search(r'修改|改一下|执行|修复|安装|删除|写入|整理|生成|改成|查一下|搜一下|查询',text))
    if execution and mutation: return 'task'
    if continued and re.match(r'继续(?!说|聊)|再(?:加|改|做|写|删)|改成',text): return 'task'
    return ''
