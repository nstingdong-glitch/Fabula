"""Deterministic emotion events and conversation repair.

No model is called here. Every mood change is caused by a bounded local rule
and stored with its source message, so the console and the prompt can explain
why the state changed. The existing EmotionDice still owns the short-term
mood; this module owns the event ledger and the repair state machine.
"""
import hashlib
import re
import time

INSULT_RE = re.compile(
    '你(真|好|太|很)?(烦|讨厌|傻|笨|恶心|废物|多余)|闭嘴|滚开|滚|别烦我|不想理你|'
    '烦死你|讨厌你|你真烦|你好烦')
APOLOGY_RE = re.compile('对不起|抱歉|我错了|是我不好|别生气|原谅我|不是故意|我刚才太急')
EXPLAIN_RE = re.compile('我不是那个意思|听我解释|其实是因为|你误会了|不是你想的那样')
HYPOTHETICAL_RE = re.compile(
    r'(?:要是|如果|假如|假设|万一|倘若|若是|如果说).{0,50}(?:你|您|别人|有人|人家)|'
    r'(?:有人|别人|人家).{0,12}(?:叫你|说你|骂你|对你|问你).{0,30}(?:你会|您会|会不会|怎么办|吗|呢)')
DENIAL_RE = re.compile(
    r'(?:我|俺|本人)?\s*(?:不是|没有|没|并非|并不是|别)\s*(?:在)?\s*(?:说|指|讲|骂|针对|觉得|认为|嫌)\s*(?:你|您)|'
    r'(?:你|您)\s*(?:误会|想多|想错|理解错)了?|'
    r'我\s*(?:没有|没)\s*(?:说|骂|针对|嫌)\s*(?:你|您)')
NAME_APOLOGY_RE = re.compile(
    r'^\s*([\u3400-\u9fffA-Za-z]{1,6})\s*[，,:：]\s*(?:对不起|抱歉|我错了|是我不好|别生气|原谅我)')
REPORTED_RE = re.compile(
    r'(?:他|她|他们|她们|朋友|同事|同学|老板|有人|别人|人家)\s*(?:刚才|之前|刚刚)?\s*'
    r'(?:说|觉得|骂|夸|道歉|叫你|说你|对你)')
PRAISE_RE = re.compile('谢谢|感谢|辛苦了|你好棒|太棒了|真棒|厉害|喜欢你|爱你|可爱')
DISTRESS_RE = re.compile('难受|难过|崩溃|失望|不开心|不高兴|心累|好累|累了|害怕|焦虑')
NEGATIVE_RE = re.compile(
    '难过|生气|好烦|烦死|烦躁|讨厌|滚|吵架|好累|累了|累死|心累|崩溃|失败|失望|难受|不开心|不高兴')
POSITIVE_RE = re.compile('可爱|厉害|喜欢|谢谢|好棒|太棒|真棒|好耶|开心|辛苦|爱你|爱了|真好')
SERIOUS_RE = re.compile('报错|错误|崩溃|失败|救命|求助|急|怎么办|丢失|丢了|删除|诈骗|报警|医院|生病|去世|分手|吵架|事故')

EVENT_RULES = dict(
    apology=dict(primary='平静', delta=-.10, valence=.3, rule='apology'),
    explanation=dict(primary='平静', delta=-.05, valence=.2, rule='explanation'),
    direct_insult=dict(primary='低落', delta=.16, valence=-1.0, rule='direct_insult'),
    direct_praise=dict(primary='开心', delta=.16, valence=1.0, rule='direct_praise'),
    direct_distress=dict(primary='低落', delta=.12, valence=-.6, rule='direct_distress'),
    group_negative=dict(primary='低落', delta=.10, valence=-.4, rule='group_negative'),
    group_positive=dict(primary='开心', delta=.05, valence=.5, rule='group_positive'),
    question=dict(primary='关注', delta=.04, valence=.2, rule='question'),
    task_failure=dict(primary='低落', delta=.12, valence=-.7, rule='task_failure'),
    task_success=dict(primary='开心', delta=.08, valence=.7, rule='task_success'),
    direct_feedback=dict(primary='关注', delta=.04, valence=.1, rule='direct_feedback'),
    third_party=dict(primary='关注', delta=0, valence=0, rule='third_party'),
    hypothetical=dict(primary='关注', delta=0, valence=0, rule='hypothetical'),
)
ACTION_LABELS = {
    'rupture': '发生直接冲突',
    'repair_attempt': '对方在缓和',
    'repair_success': '关系已缓和',
    'cooling': '进入冷却',
    'calm': '恢复平静',
    'hypothetical': '讨论假设',
}


def initialize(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS emotion_events(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      bot_id TEXT NOT NULL,
      persona_id TEXT NOT NULL,
      conversation_id TEXT NOT NULL,
      group_id TEXT NOT NULL DEFAULT '',
      contact_id TEXT NOT NULL DEFAULT '',
      kind TEXT NOT NULL,
      "primary" TEXT NOT NULL,
      valence REAL NOT NULL,
      delta REAL NOT NULL,
      cause_text TEXT NOT NULL DEFAULT '',
      source_message_id TEXT NOT NULL DEFAULT '',
      reply_to_message_id TEXT NOT NULL DEFAULT '',
      rule_id TEXT NOT NULL DEFAULT '',
      created REAL NOT NULL,
      UNIQUE(bot_id,persona_id,conversation_id,source_message_id));
    CREATE INDEX IF NOT EXISTS emotion_event_scope
      ON emotion_events(bot_id,persona_id,group_id,contact_id,id DESC);
    CREATE TABLE IF NOT EXISTS repair_state(
      bot_id TEXT NOT NULL,
      persona_id TEXT NOT NULL,
      group_id TEXT NOT NULL,
      contact_id TEXT NOT NULL,
      state TEXT NOT NULL DEFAULT 'calm',
      severity INTEGER NOT NULL DEFAULT 0,
      attempts INTEGER NOT NULL DEFAULT 0,
      insults INTEGER NOT NULL DEFAULT 0,
      rupture_at REAL NOT NULL DEFAULT 0,
      last_attempt_at REAL NOT NULL DEFAULT 0,
      resolved_at REAL NOT NULL DEFAULT 0,
      cooling_until REAL NOT NULL DEFAULT 0,
      last_message_id TEXT NOT NULL DEFAULT '',
      updated REAL NOT NULL,
      PRIMARY KEY(bot_id,persona_id,group_id,contact_id));
    CREATE TABLE IF NOT EXISTS repair_events(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      bot_id TEXT NOT NULL,
      persona_id TEXT NOT NULL,
      group_id TEXT NOT NULL,
      contact_id TEXT NOT NULL,
      kind TEXT NOT NULL,
      state_before TEXT NOT NULL,
      state_after TEXT NOT NULL,
      cause TEXT NOT NULL DEFAULT '',
      message_id TEXT NOT NULL DEFAULT '',
      created REAL NOT NULL,
      UNIQUE(bot_id,persona_id,group_id,contact_id,message_id,kind));
    CREATE INDEX IF NOT EXISTS repair_event_scope
      ON repair_events(bot_id,persona_id,group_id,contact_id,id DESC);
    ''')


def classify(text, *, direct=False, reply_to_bot=False, self_names=(), other_names=None):
    """Conservative attribution shared by mood, trust and conversation repair.

    Addressing the bot does not make every sentiment in a sentence about it.
    Quoted speech, third-party reports and the speaker's own distress never
    become evidence that the speaker attacked or praised the bot.
    """
    body = str(text or '').strip()[:4000]
    if not body:
        return None
    directed = bool(direct or reply_to_bot)
    try:
        try:
            from fish_policy import is_other_addressed as _is_other_addressed
        except ImportError:
            from controller.fish_policy import is_other_addressed as _is_other_addressed
        if not directed and _is_other_addressed(body, self_names=self_names, other_names=other_names):
            return dict(kind='third_party', primary='平静', delta=0.0,
                        valence=0.0, rule_id='third_party_other_name',
                        cause_text='对方在叫群里其他人或别的机器人，未归因到与你的关系',
                        text=body[:200], direct=False, target='third_party')
    except (ImportError, TypeError, ValueError):
        pass

    def event(kind, cause, target='group'):
        rule = EVENT_RULES[kind]
        return dict(kind=kind, primary=rule['primary'], delta=rule['delta'],
                    valence=rule['valence'], rule_id=rule['rule'],
                    cause_text=cause, text=body[:200], direct=directed, target=target)

    # Inspect unquoted clauses; quoting an insult is not performing that insult.
    plain = re.sub(r'“[^”]*”|「[^」]*」|『[^』]*』|"[^"\n]*"|(?m:^\s*>[^\n]*)', '', body)
    plain = re.sub(r'滚动条|滚动|滚轮|滚屏|滚筒|滚烫|滚雪球|翻滚|打滚', '', plain)
    for name in self_names:
        if name:
            plain=re.sub(r'^\s*@?'+re.escape(str(name))+r'[，,:：\s]+','',plain,flags=re.I)
    # Reject literal substring collisions such as 滚动条、滚轮、滚雪球.
    attack = re.compile(r'你(?:真|好|太|很|怎么这么|就是|这个)?(?:烦|讨厌|傻|笨|恶心|废物|多余)|'
                        r'闭嘴|滚开|(?<![翻打])滚(?!动|轮|屏|筒|烫|雪球|水|石)|别烦我|不想理你|讨厌你')
    complaint = re.compile(r'(?:你|回复|回答|语气|说话).{0,18}(?:复述|复读|机械|人机|重复|敷衍|生硬)|'
                           r'(?:别|不要).{0,10}(?:复述|复读|反问|重复)')

    def negated(prefix):
        return bool(re.search(r'(?:不|没|没有|并非|并不|别|不是|不觉得|谈不上)(?:很|太|那么|这么|再)?$',
                              prefix))

    def asserted(pattern):
        for match in pattern.finditer(plain):
            if not negated(plain[max(0, match.start()-10):match.start()]):
                return True
        return False

    first_attack = next((match for match in attack.finditer(plain)
                         if not negated(plain[max(0, match.start()-10):match.start()])), None)
    # A denial or explanation can contain the attack words while denying them.
    # Ignore attacks inside that clause; only an attack outside it is asserted.
    denial = DENIAL_RE.search(plain)
    if denial and first_attack:
        end = len(plain)
        boundary = re.search(r'[，,。.!！?？；;\n]', plain[denial.start():])
        if boundary:
            end = denial.start() + boundary.start()
        if denial.start() <= first_attack.start() < end:
            outside = next((match for match in attack.finditer(plain)
                            if not denial.start() <= match.start() < end), None)
            if outside is None:
                return event('explanation', '对方在否认或解释，不是直接攻击',
                             'self' if directed else 'unknown')
            first_attack = outside
    # Hypothetical and reported speech describe a possible or third-party act,
    # not a present attack on the bot.
    hypothetical = HYPOTHETICAL_RE.search(plain)
    if (hypothetical and (first_attack or re.search(r'(?:你|您|别人|有人|人家)', hypothetical.group(0)))
            and (first_attack is None or first_attack.start() >= hypothetical.start())):
        item = event('hypothetical', '对方在讨论假设情形，不是现实指责', 'hypothetical')
        item['delta'] = 0.0
        return item
    address = NAME_APOLOGY_RE.match(plain)
    if (address and not re.search(r'[我你他她它不没别的是的了嗯吧呢啊呀哦嘛哈这那个]', address.group(1))
            and address.group(1) not in tuple(self_names)):
        return event('third_party', '对方在向第三者道歉或转述，未归因到与你的关系', 'third_party')
    third = bool(REPORTED_RE.search(plain) or
                 re.search(r'^(?:他|她|他们|她们|朋友|同事|同学).{0,8}(?:很|真|太|好|不)', plain))
    if third:
        return event('third_party', '对方在转述或讨论第三者，未归因到与你的关系', 'third_party')

    if directed and first_attack is not None:
        return event('direct_insult', '对方直接表达不满', 'self')
    if directed and complaint.search(plain):
        return event('direct_feedback', '对方在评价或纠正回复方式', 'self')
    if asserted(APOLOGY_RE):
        return event('apology', '对方在道歉或希望缓和', 'self' if directed else 'unknown')
    if asserted(EXPLAIN_RE):
        return event('explanation', '对方在解释刚才的意思', 'self' if directed else 'unknown')
    tech_discussion = bool(
        re.search(
            r'(?:服务器|接口|API|模型|程序|系统|代码|脚本|网页|页面|路由|前端|后端|网络|节点|云服务|阿里云|Cloudflare|GitHub|OpenAI|Google|谷歌|Claude|Gemini|Grok|GPT|DeepSeek|SnowLuma|OneBot|QQ|老美|美军|股市|大盘|行情|游戏|副本|显卡|驱动|电脑|手机|任务|编译|构建|部署|测试|请求|连接|登录|解析|下载|发送|加载|写入|校验).{0,12}(?:崩溃|崩了|挂了|宕机|炸了|报错|失败|超时|卡死|断了)'
            r'|(?:请求|连接|构建|编译|部署|登录|解析|下载|发送|加载|写入|校验)失败',
            plain,
            re.I,
        )
        and not re.search(r'(?:我|俺|自己).{0,6}(?:难过|伤心|好累|心累|绝望|崩溃|委屈|想哭|焦虑|害怕)', plain)
    )
    if not tech_discussion and (asserted(DISTRESS_RE) or asserted(re.compile(r'失败|失望|焦虑|害怕'))):
        return event('direct_distress' if directed else 'group_negative',
                     '对方在表达自己的难受或压力，不表示对你不满', 'speaker')
    praise_self=bool(re.search(r'你.{0,10}(?:好|棒|厉害|可爱)|(?:喜欢|爱)你|^\s*(?:谢谢你|感谢你|辛苦了|你好棒|好棒|真棒|厉害|可爱|好可爱|太可爱)|^\s*(?:谢谢|感谢)[，。！!\s]*$',plain))
    if directed and praise_self and asserted(PRAISE_RE):
        return event('direct_praise', '对方直接表达感谢或认可', 'self')
    if not tech_discussion and asserted(NEGATIVE_RE):
        return event('group_negative', '群里有人表达负面情绪')
    if asserted(POSITIVE_RE):
        return event('group_positive', '群里气氛偏正面')
    if '?' in body or '？' in body:
        return event('question', '有人在问问题')
    return None


def record(db, *, bot_id, persona_id, conversation_id, group_id='', contact_id='',
           event, message_id='', reply_to_message_id='', now=None):
    """Insert once per source message; returns the row id and whether it is new."""
    now = float(now if now is not None else time.time())
    key = str(message_id or '').strip()
    if not key:
        key = 'auto:' + hashlib.sha256(
            (str(event.get('text', '')) + conversation_id + str(now)).encode()).hexdigest()[:16]
    old = db.execute('''SELECT id FROM emotion_events
                        WHERE bot_id=? AND persona_id=? AND conversation_id=? AND source_message_id=?''',
                     (bot_id, persona_id, conversation_id, key)).fetchone()
    if old:
        return dict(id=old['id'], new=False)
    cursor = db.execute('''INSERT INTO emotion_events(
        bot_id,persona_id,conversation_id,group_id,contact_id,kind,"primary",valence,delta,
        cause_text,source_message_id,reply_to_message_id,rule_id,created)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
        (bot_id, persona_id, conversation_id, group_id or '', contact_id or '',
         event['kind'], event['primary'], event['valence'], event['delta'],
         event.get('cause_text', ''), key, str(reply_to_message_id or ''),
         event.get('rule_id', ''), now))
    return dict(id=cursor.lastrowid, new=True, message_id=key)


def _state(row, now):
    if row is None:
        return dict(state='calm', severity=0, attempts=0, insults=0, rupture_at=0,
                    last_attempt_at=0, resolved_at=0, cooling_until=0, last_message_id='',
                    updated=0, note='没有未解决的冲突。')
    value = dict(row)
    if value['state'] == 'cooling' and value['cooling_until'] and now >= value['cooling_until']:
        value.update(state='calm', severity=0, attempts=0, cooling_until=0)
    elif value['state'] == 'resolved' and value['resolved_at'] and now - value['resolved_at'] > 86400:
        value.update(state='calm', severity=0, attempts=0, resolved_at=0)
    elif value['state'] in ('ruptured', 'repairing') and value['rupture_at'] and now - value['rupture_at'] > 86400:
        value.update(state='calm', severity=0, attempts=0, rupture_at=0, cooling_until=0)
    value['note'] = _note(value['state'])
    return value


def _note(state):
    return {
        'calm': '没有未解决的冲突。',
        'ruptured': '刚才有直接冲突；短句，先接情绪，不讽刺，不给大道理。',
        'repairing': '对方在缓和；可以给台阶，但不必立刻装没事。',
        'resolved': '冲突已缓和；可以恢复正常，但不要反复翻旧账。',
        'cooling': '还在冷却；保持基本礼貌，少展开，不主动开话题。',
    }.get(state, '保持当前语气。')


class EventLog:
    def __init__(self, access, *, clock=time.time, emotion=None, relationship=None, evolution=None):
        self.access, self.clock = access, clock
        self.emotion, self.relationship, self.evolution = emotion, relationship, evolution
        with access.connect() as db:
            initialize(db)

    @staticmethod
    def _repair_key(message_id, kind):
        return (str(message_id or '') + ':' + str(kind))[:200]

    def repair(self, bot_id, persona_id, group_id, contact_id):
        with self.access.connect() as db:
            row = db.execute('''SELECT * FROM repair_state
                                WHERE bot_id=? AND persona_id=? AND group_id=? AND contact_id=?''',
                             (bot_id or '', persona_id or '', group_id or '', contact_id or '')).fetchone()
        value = _state(row, float(self.clock()))
        value['contact_id'] = contact_id or ''
        return value

    def repairs(self, bot_id, persona_id, group_id, *, limit=20):
        with self.access.connect() as db:
            rows = db.execute('''SELECT * FROM repair_state
                                 WHERE bot_id=? AND persona_id=? AND group_id=?
                                 ORDER BY updated DESC LIMIT ?''',
                              (bot_id or '', persona_id or '', group_id or '',
                               max(1, min(50, int(limit))))).fetchall()
        now = float(self.clock())
        result = []
        for row in rows:
            value = _state(row, now)
            value['contact_id'] = row['contact_id']
            result.append(value)
        return result

    def events(self, bot_id, persona_id, group_id='', contact_id='', *, days=7, limit=50):
        days = max(1, min(30, int(days)))
        now = float(self.clock())
        since = max(0.0, now - days * 86400)
        query = ['SELECT * FROM emotion_events WHERE bot_id=? AND persona_id=? AND created>=?']
        args = [bot_id or '', persona_id or '', since]
        if group_id:
            query.append('AND group_id=?')
            args.append(group_id)
        if contact_id:
            query.append('AND contact_id=?')
            args.append(contact_id)
        query.append('ORDER BY id DESC LIMIT ?')
        args.append(max(1, min(200, int(limit))))
        with self.access.connect() as db:
            rows = db.execute(' '.join(query), args).fetchall()
        return [dict(row, label=ACTION_LABELS.get(row['kind'], row['kind'])) for row in rows]

    def observe(self, *, bot_id, persona_id, conversation_id='', group_id='', contact_id='',
                text='', message_id='', direct=False, reply_to_bot=False, event=None):
        now = float(self.clock())
        event = event if event is not None else classify(text, direct=direct, reply_to_bot=reply_to_bot)
        if event and event.get('target')=='unknown' and event['kind'] in ('apology','explanation'):
            previous=self.repair(bot_id,persona_id,group_id,contact_id)
            if previous['state'] in ('ruptured','repairing','cooling') and now-float(previous['updated'])<=180:
                event=dict(event,direct=True,target='self')
        if event and event.get('target')=='unknown':
            event=dict(event,delta=0,cause_text='尚未确定这条话针对谁，不改变情绪或关系。')
        if not conversation_id:
            conversation_id = (str(bot_id) + ':group:' + str(group_id) if group_id
                               else str(bot_id) + ':direct:' + str(contact_id))
        if event is None:
            return dict(changed=False, event=None, repair=self.repair(bot_id, persona_id, group_id, contact_id))
        with self.access.connect() as db:
            record_value = record(db, bot_id=bot_id, persona_id=persona_id,
                                  conversation_id=conversation_id, group_id=group_id,
                                  contact_id=contact_id, event=event, message_id=message_id,
                                  now=now)
        if not record_value['new']:
            return dict(changed=False, event=event, repair=self.repair(bot_id, persona_id, group_id, contact_id))
        attributed=event['kind']!='third_party' and event.get('target')!='unknown'
        if attributed and self.emotion is not None:
            try:
                self.emotion.apply_event(
                    bot_id=bot_id, persona_id=persona_id, conversation_id=conversation_id,
                    primary=event['primary'], delta=event['delta'],
                    source_event=str(message_id or record_value.get('message_id') or ''),
                    cause=event['cause_text'])
            except (TypeError, ValueError, RuntimeError):
                pass
        repair = self._apply_repair(bot_id, persona_id, group_id, contact_id, event,
                                    message_id or record_value.get('message_id', ''), now)
        if attributed and self.evolution is not None:
            try:
                self.evolution.observe_event(bot_id, persona_id, event, group_id, contact_id,
                                             message_id or record_value.get('message_id', ''))
            except (TypeError, ValueError, RuntimeError):
                pass
        return dict(changed=record_value['new'], event=event, repair=repair)

    def _apply_repair(self, bot_id, persona_id, group_id, contact_id, event, message_id, now):
        if not group_id or not contact_id:
            return self.repair(bot_id, persona_id, group_id, contact_id)
        with self.access.connect() as db:
            row = db.execute('''SELECT * FROM repair_state
                                WHERE bot_id=? AND persona_id=? AND group_id=? AND contact_id=?''',
                             (bot_id or '', persona_id or '', group_id, contact_id)).fetchone()
        before = _state(row, now)
        if before.get('last_message_id') == self._repair_key(message_id, event['kind']):
            return dict(before, changed=False)
        state = dict(before)
        action = ''
        tension_delta = 0.0
        trust_delta = 0.0
        kind = event['kind']
        if not event.get('direct') or event.get('target', 'self') != 'self':
            return dict(before, changed=False)
        if kind == 'direct_insult':
            repeated = (state['insults'] >= 2 and now - max(state['rupture_at'], 0) <= 600) or state['state'] in ('repairing', 'cooling')
            state.update(state='cooling' if repeated else 'ruptured',
                         severity=min(3, int(state['severity']) + 1),
                         insults=int(state['insults']) + 1, attempts=0,
                         rupture_at=now, last_attempt_at=0, resolved_at=0)
            if repeated:
                state['cooling_until'] = max(now + 1800, float(state['cooling_until'] or 0))
                action = 'cooling'
            else:
                action = 'rupture'
                state['cooling_until'] = 0
        elif kind in ('apology', 'explanation', 'positive_gesture') and state['state'] in (
                'ruptured', 'repairing', 'cooling'):
            state.update(state='repairing', attempts=int(state['attempts']) + 1,
                         last_attempt_at=now, last_message_id=self._repair_key(message_id, kind))
            tension_delta, trust_delta = -.06, .005
            action = 'repair_attempt'
            if state['attempts'] >= 3:
                state.update(state='cooling', cooling_until=now + 1800)
                action = 'cooling'
        elif state['state'] == 'repairing' and kind == 'direct_praise' \
                and now - max(state['last_attempt_at'], 0) <= 3600:
            state.update(state='resolved', resolved_at=now, last_message_id=self._repair_key(message_id, kind))
            tension_delta, trust_delta = -.08, .01
            action = 'repair_success'
        else:
            return dict(before, changed=False)
        state['updated'] = now
        state['last_message_id'] = self._repair_key(message_id, kind)
        with self.access.connect() as db:
            db.execute('''INSERT INTO repair_state(bot_id,persona_id,group_id,contact_id,state,severity,
                          attempts,insults,rupture_at,last_attempt_at,resolved_at,cooling_until,
                          last_message_id,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                          ON CONFLICT(bot_id,persona_id,group_id,contact_id) DO UPDATE SET
                          state=excluded.state,severity=excluded.severity,attempts=excluded.attempts,
                          insults=excluded.insults,rupture_at=excluded.rupture_at,
                          last_attempt_at=excluded.last_attempt_at,resolved_at=excluded.resolved_at,
                          cooling_until=excluded.cooling_until,last_message_id=excluded.last_message_id,
                          updated=excluded.updated''',
                       (bot_id or '', persona_id or '', group_id, contact_id,
                        state['state'], state['severity'], state['attempts'], state['insults'],
                        state['rupture_at'], state['last_attempt_at'], state['resolved_at'],
                        state['cooling_until'], state['last_message_id'], now))
            if action == 'repair_success':
                # Keep the resolution in the same causal ledger as other events;
                # it has no extra mood delta because the apology already applied.
                record(db, bot_id=bot_id, persona_id=persona_id,
                       conversation_id=str(bot_id or '') + ':group:' + str(group_id),
                       group_id=group_id, contact_id=contact_id,
                       event=dict(kind='repair_success', primary='平静', delta=0.0,
                                  valence=.5, cause_text=event['cause_text'],
                                  rule_id='repair_success', text=''),
                       message_id=self._repair_key(message_id, 'repair_success'), now=now)
            db.execute('''INSERT OR IGNORE INTO repair_events(
                          bot_id,persona_id,group_id,contact_id,kind,state_before,state_after,
                          cause,message_id,created) VALUES(?,?,?,?,?,?,?,?,?,?)''',
                       (bot_id or '', persona_id or '', group_id, contact_id, action,
                        before['state'], state['state'], event['cause_text'],
                        self._repair_key(message_id, kind), now))
        if tension_delta and self.relationship is not None:
            try:
                self.relationship.apply_repair(
                    bot_id, persona_id, group_id, contact_id,
                    tension_delta=tension_delta, trust_delta=trust_delta,
                    message_id=message_id, summary=event['cause_text'])
            except (TypeError, ValueError, RuntimeError):
                pass
        if action == 'repair_success' and self.evolution is not None:
            try:
                self.evolution.observe_event(
                    bot_id, persona_id, dict(kind='repair_success', cause_text=event['cause_text']),
                    group_id, contact_id, message_id)
            except (TypeError, ValueError, RuntimeError):
                pass
        return dict(state, changed=True, action=action, label=ACTION_LABELS.get(action, action),
                    tension_delta=tension_delta, trust_delta=trust_delta)
