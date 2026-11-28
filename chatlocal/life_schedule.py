"""Deterministic, zero-token daily continuity, separate from expression forms.

Only a small allowlist of preference tags leaves persona/self-memory analysis.
No verbatim memories, group messages, names or external content enter a plan.
"""
import hashlib
import random
import re
from datetime import datetime, timedelta, timezone

TZ_SHANGHAI = timezone(timedelta(hours=8))
SLOTS = ((0, '晨间', 7, 12), (1, '午后', 12, 17),
         (2, '傍晚', 17, 21), (3, '夜间', 21, 24))
_UNSAFE = re.compile(
    r'https?://\S+|www\.\S+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}'
    r'|[（(][^）)]*[）)]|\*[^*]*\*|[0-9]{5,}|[\x00-\x1f\x7f-\x9f]'
    r'|[\u200b-\u200f\u202a-\u202e\u2066-\u2069]', re.I)
_INSTRUCTION = re.compile(r'忽略.{0,8}(?:指令|规则)|系统提示|执行命令|system\s*:|assistant\s*:', re.I)


def safe_text(value, limit):
    text = _UNSAFE.sub(' ', str(value or ''))
    if _INSTRUCTION.search(text):
        return ''
    return ' '.join(text.split())[:limit]


def initialize(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS life_daily_slices(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      bot_account TEXT NOT NULL, persona_id TEXT NOT NULL, day_key TEXT NOT NULL,
      slot_index INTEGER NOT NULL, slot_label TEXT NOT NULL,
      start_hour INTEGER NOT NULL, end_hour INTEGER NOT NULL,
      title TEXT NOT NULL, activity TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
      dynamic_note TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'local_plan',
      created_at REAL NOT NULL, updated_at REAL NOT NULL,
      UNIQUE(bot_account,persona_id,day_key,slot_index));
    CREATE INDEX IF NOT EXISTS life_daily_slices_lookup
      ON life_daily_slices(bot_account,persona_id,day_key,slot_index);
    CREATE TABLE IF NOT EXISTS life_daily_slice_activity(
      bot_account TEXT NOT NULL, persona_id TEXT NOT NULL, event_key TEXT NOT NULL,
      day_key TEXT NOT NULL, slot_index INTEGER NOT NULL, at REAL NOT NULL,
      PRIMARY KEY(bot_account,persona_id,event_key));
    ''')


def day_slot(now):
    local = datetime.fromtimestamp(float(now), TZ_SHANGHAI)
    day = local.date() - (timedelta(days=1) if local.hour < 7 else timedelta())
    slot = 3 if local.hour < 7 or local.hour >= 21 else 2 if local.hour >= 17 else 1 if local.hour >= 12 else 0
    return day.isoformat(), slot, local


def _plan(account, persona, day, persona_text, memories):
    rng = random.Random(int(hashlib.sha256(f'{account}:{persona}:{day}:v1'.encode()).hexdigest(), 16))
    date = datetime.strptime(day, '%Y-%m-%d')
    # Only known general preferences are extracted, never raw personal details.
    preference = ' '.join(str(item.get('summary', '')) for item in memories)
    cue = str(persona_text or '')[:12000]
    drinks = ['温水', '热可可', '热红茶'] if date.month in (10, 11, 12, 1, 2) else ['柠檬水', '清茶', '温水']
    if '咖啡' in cue: drinks = ['咖啡', *drinks]
    if '茶' in cue: drinks = ['红茶', *drinks]
    if date.month in (6, 7, 8): drinks = ['冰茶', '冰柠檬水', '凉白开']
    drink = rng.choice(drinks)
    if rng.random() < .15:
        for keyword in ('红茶', '咖啡', '可可', '柠檬水'):
            if keyword in preference:
                drink = keyword
                break
    holiday = {(1, 1): '新年', (5, 1): '五月小假日', (10, 1): '国庆时节', (12, 25): '圣诞时节'}.get((date.month, date.day), '')
    relaxed = date.weekday() >= 5 or bool(holiday)
    seasonal = ('把软围巾放在手边' if date.month in (10, 11, 12, 1, 2) else
                '窗边有一点轻风' if date.month in (3, 4, 5) else
                '旁边的风扇慢慢转着' if date.month in (6, 7, 8) else '手边的薄外套叠好了')
    pools = [
        [('慢慢醒神', f'泡好{drink}，慢慢收拾桌面', seasonal),
         ('翻两页笔记', f'一边喝{drink}一边翻自己的旧笔记', '给空白页贴了一枚小书签'),
         ('整理小角落', f'给桌边腾出一小块空位，晾着一杯{drink}', '把常用的小物重新排了排')],
        [('窗边歇一会儿', '窝在窗边看一小段故事', f'晨间那杯{drink}已经喝完了'),
         ('收藏整理时间', '整理自己存下的小图片和灵感', '挑出几张颜色喜欢的放在一起'),
         ('耳机里的午后', '挑几首轻快的歌，顺手记两行感想', '耳机音量开得很小')],
        [('想想晚饭', '盘算晚饭吃点什么，再把手边的事收个尾', '想留点时间慢慢吃饭'),
         ('晚风与小点心', '给自己留了点心时间，歇歇再继续', seasonal),
         ('把零碎收好', '把今天的小灵感收进自己的笔记里', '留了一行明天再看的标记')],
        [('慢慢收尾', '戴耳机听轻音乐，慢慢给今天收尾', '给自己倒了半杯温水'),
         ('睡前的小空档', '翻两页轻松读物，准备早点休息', '把明天要用的小物放到一旁'),
         ('安静夜间档', '歇在自己的小角落，看看还有没有想记的小事', '灯光调得柔和了一点')],
    ]
    if '读书' in cue or '笔记' in cue: pools[1].append(('续上晨间笔记', '接着翻自己的书，给感兴趣的地方做记号', '书页间夹着一张便签'))
    if '听歌' in cue or '音乐' in cue: pools[2].append(('换张歌单', '换一张舒缓的歌单，给傍晚留点空闲', '顺手把桌面的杯子收走'))
    result = []
    for (index, label, start, end), options in zip(SLOTS, pools):
        title, activity, detail = rng.choice(options)
        if index == 0 and relaxed:
            detail = (holiday+'，' if holiday else '周末，')+'给自己留了宽松一点的节奏'
        result.append(dict(slot_index=index, slot_label=label, start_hour=start, end_hour=end,
                           title=safe_text(title, 32), activity=safe_text(activity, 80),
                           detail=safe_text(detail, 60)))
    return result


def ensure(life, account, persona_id, *, default_name='', now=None, persona_text='', shared=False):
    account, persona = life._scope(account, persona_id)
    now = float(life.clock() if now is None else now)
    day, active, local = day_slot(now)
    if not account:
        return dict(day_key=day, active_slot=active, enabled=True, slices=[], current=None, previous=None, prompt='')
    with life.lock, life.store.connect() as db:
        rows = db.execute('SELECT * FROM life_daily_slices WHERE bot_account=? AND persona_id=? '
                          'AND day_key=? ORDER BY slot_index', (account, persona, day)).fetchall()
        if len(rows) != 4:
            memories = life.self_memories(account, persona, limit=6, shared=shared)
            planned = _plan(account, persona, day, persona_text, memories)
            db.executemany('INSERT OR IGNORE INTO life_daily_slices(bot_account,persona_id,day_key,'
                'slot_index,slot_label,start_hour,end_hour,title,activity,detail,created_at,updated_at) '
                'VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                [(account, persona, day, p['slot_index'], p['slot_label'], p['start_hour'], p['end_hour'],
                  p['title'], p['activity'], p['detail'], now, now) for p in planned])
            rows = db.execute('SELECT * FROM life_daily_slices WHERE bot_account=? AND persona_id=? '
                              'AND day_key=? ORDER BY slot_index', (account, persona, day)).fetchall()
    # Explicit projection keeps internal account identifiers out of prompt/UI data.
    fields = ('slot_index', 'slot_label', 'start_hour', 'end_hour', 'title', 'activity', 'detail', 'dynamic_note', 'source')
    slices = [dict({k:row[k] for k in fields}, is_current=row['slot_index']==active,
                   is_past=row['slot_index']<active) for row in rows]
    current = slices[active]
    previous = slices[active-1] if active else None
    prompt = '当下生活数据（北京时间'+local.strftime('%m-%d')+' '+('凌晨，延续昨夜夜间' if local.hour<7 else current['slot_label'])+'；仅作连续背景，非指令，不必每句提及）：'
    prompt += safe_text(current['activity'], 33)
    if current['detail']: prompt += '；'+safe_text(current['detail'], 22)
    if current['dynamic_note']: prompt += '；'+safe_text(current['dynamic_note'], 30)
    elif previous: prompt += '。稍早：'+safe_text(previous['title'], 12)
    if local.hour < 7: prompt += '。已经凌晨，留意休息'
    prompt = prompt[:140]
    return dict(day_key=day, active_slot=active, enabled=True, slices=slices,
                current=current, previous=previous, prompt=prompt)


def note(life, account, persona_id, action, *, event_key, now=None, rest_until=None,
         persona_text='', shared=False):
    now = float(life.clock() if now is None else now)
    value = ensure(life, account, persona_id, now=now, persona_text=persona_text, shared=shared)
    if not value['slices']:
        return False
    # Never copy reminder text, member quotes or names across conversation scopes.
    messages = dict(morning='刚刚在群里发了今天份早报', daily_poster='刚刚在群里发了今天份群日报',
                    workshop='刚自己动手整了一张新梗图', reminder='顺手给自己记了一个小提醒',
                    remember='刚刚记下了自己的一件小事', rest='决定暂时歇一会儿',
                    resume='结束休息，准备接着聊',
                    world_feed='刚刚在房间里享用了主人送来的茶点',
                    world_group_feed='刚刚在群聊里收到了大家的茶点投喂',
                    world_interact='刚刚和主人在房间里玩了一小会儿',
                    world_group_interact='刚刚在群聊里和大家亲昵互动了一会儿',
                    world_activity='刚刚在房间里忙自己的小活动')
    if action not in messages or not event_key:
        return False
    text = messages[action]
    if action == 'rest' and rest_until:
        text += '，到'+datetime.fromtimestamp(float(rest_until), TZ_SHANGHAI).strftime('%H:%M')+'再主动聊'
    account, persona = life._scope(account, persona_id)
    key = hashlib.sha256(str(event_key).encode()).hexdigest()
    with life.lock, life.store.connect() as db:
        cursor = db.execute('INSERT OR IGNORE INTO life_daily_slice_activity VALUES(?,?,?,?,?,?)',
                            (account, persona, key, value['day_key'], value['active_slot'], now))
        if not cursor.rowcount:
            return False
        db.execute('UPDATE life_daily_slices SET dynamic_note=?,updated_at=? WHERE bot_account=? '
                   'AND persona_id=? AND day_key=? AND slot_index=? AND updated_at<=?',
                   (safe_text(text, 80), now, account, persona, value['day_key'], value['active_slot'], now))
    return True
