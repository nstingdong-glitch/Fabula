"""MaiBot-inspired Hippocampus memory consolidation, speaker impressions & air-reading.

Strictly separated from provenance-verified ``tulpa_facts`` so casual topic impressions
and decay consolidation improve social continuity without falsifying factual memory.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import math
import re
import sqlite3
import time
from collections import Counter

import jieba

from .closure import is_likely_bot_name
from .vector_store import VectorIndex

_TOPIC_STOP = {
    '这个', '那个', '什么', '怎么', '为什么', '可以', '不是', '就是', '还是', '因为',
    '所以', '但是', '不过', '然后', '如果', '这样', '那样', '这么', '那么', '我们',
    '你们', '他们', '自己', '现在', '已经', '没有', '有点', '一下', '感觉', '觉得',
    '真的', '确实', '哈哈', '哈哈哈', '图片', '动画表情', '表情', '视频', '语音',
    '一个', '一种', '一点', '一些', '不能', '东西', '知道', '是不是', '出来', '今天',
    '昨天', '明天', '平时', '大家', '时候', '这种', '虽然', '其实', '应该', '可能',
    '好像', '一直', '或者', '而且', '之前', '以后', '刚才', '一张', '一句', '一边',
    '一会', '会儿', '这里', '那里', '这边', '那边', '咱这', '人家', '小姐', '小念',
    '双子', '肥肥', '星糖', '大肥', '肥鱼', '杂鱼', '尾巴', '拍了拍', '总结', '群里',
    '群友', '歪头', '叹气', '点头', '探头', '看看', '哪个', '不了', '受不了', '我要',
    '真的假', '他会', '不会', '不要', '然后他', '然後他', '一個', '几个', '别的', '其他',
    '直接', '出现', '以下', '完全', '极其', '根本', '底下', '原来', '不早', '需要',
    '词是', '看上', '范上', '这方', '那方', '不看', '上下', '印象', '如何', '怎么样',
    '怎么看', '是谁', '评价', '居然', '竟然', '简直', '稍微', '随便', '肯定', '反正',
    '至少', '大概', '也许', '难道', '多少', '差不多', '有问题', '没问题', '我是', '你是',
    '这次', '所有', '没有', '请求', '代答', '问题', '原因', '导致', '觉得', '今天',
}

_BOT_ROLEPLAY_PREFIX_RE = re.compile(r'^\s*【[^】]{1,24}】')
_LEADING_STAGE_RE = re.compile(r'^(?:\s*[（(][^）)]{1,24}[）)]\s*)+')
_TECH_MARKER_RE = re.compile(r'代码|bug|配置|接口|模型|报错|插件|python|sql|git|api|token|显卡|内存|重启', re.I)
_TEASE_MARKER_RE = re.compile(r'哈哈|笑死|离谱|吐槽|调侃|哈基米|预言家|梗|踩坑|拉了')
_EVAL_MARKER_RE = re.compile(r'测试|评测|跑分|对比|排行|部署|渠道|代理|节点|家宽|路由|逆向|量化', re.I)
_GAME_MARKER_RE = re.compile(r'游戏|暗区|原神|星铁|鸣潮|steam|赛马娘|东方|动漫|番|cos|二次元', re.I)
_LIFE_MARKER_RE = re.compile(r'吃|晚饭|午饭|早饭|奶茶|咖啡|睡|熬夜|下班|上班|摸鱼|周末|门票|旅游')
_NOISE_QUOTE_RE = re.compile(
    r'^\s*[/／]|权限不足|通过\s*[/／]sid|已开启新会话|https?://|\[(?:图片|动画表情|表情|视频|语音|文件)\]'
    r'|【系统】|这次请求失败了|没有换其他模型代答'
)


def _clean_human_line(content: str) -> str:
    return _LEADING_STAGE_RE.sub('', str(content or '')).strip()


def _is_valid_nickname(name: str, uid: str = '') -> bool:
    s = str(name or '').strip()
    if not s or s in ('群友', '未知', '匿名', 'None', 'null'):
        return False
    if uid and s == str(uid).strip():
        return False
    if s.isdigit():
        return False
    return True


def _speaker_style_note(texts: list[str], *, total_count: int = 0, media_count: int = 0) -> str:
    n = max(1, len(texts))
    total = max(n, int(total_count or 0))
    avg_len = sum(len(t) for t in texts) / n
    base = '发言简短活泼' if avg_len < 16 else ('常认真展开讨论' if avg_len > 36 else '交流节奏适中')
    traits = []
    if total >= 180:
        traits.append('群内高频核心')
    elif total >= 30:
        traits.append('群内熟面孔')
    q_ratio = sum(1 for t in texts if '?' in t or '？' in t) / n
    tech_hits = sum(1 for t in texts if _TECH_MARKER_RE.search(t))
    tease_hits = sum(1 for t in texts if _TEASE_MARKER_RE.search(t))
    eval_hits = sum(1 for t in texts if _EVAL_MARKER_RE.search(t))
    game_hits = sum(1 for t in texts if _GAME_MARKER_RE.search(t))
    life_hits = sum(1 for t in texts if _LIFE_MARKER_RE.search(t))
    if tech_hits >= 2 or (n <= 4 and tech_hits >= 1 and avg_len > 14):
        traits.append('常聊技术')
    if eval_hits >= 3:
        traits.append('热衷评测与折腾模型')
    if media_count >= 6 and (media_count / max(1, total)) >= 0.18:
        traits.append('爱甩图与表情包')
    if tease_hits >= 2:
        traits.append('爱接梗调侃')
    if game_hits >= 2:
        traits.append('常聊ACG与游戏')
    elif life_hits >= 2 and len(traits) < 4:
        traits.append('常分享生活日常')
    if q_ratio >= 0.35 and n >= 3:
        traits.append('爱追问')
    return f"{base}（{'·'.join(traits)}）" if traits else base


def _select_sample_quotes(texts: list[str], limit: int = 3) -> list[str]:
    candidates = []
    seen = set()
    for t in reversed(texts):
        s = ' '.join(str(t or '').split()).strip()
        if not (6 <= len(s) <= 72):
            continue
        if _NOISE_QUOTE_RE.search(s) or re.search(r'(?:印象|怎么看|评价).{0,6}(?:如何|怎么样|呢|吗)', s):
            continue
        key = s[:18].casefold()
        if key in seen:
            continue
        seen.add(key)
        score = (1 if _TECH_MARKER_RE.search(s) or _EVAL_MARKER_RE.search(s) or _GAME_MARKER_RE.search(s) or _TEASE_MARKER_RE.search(s) else 0, min(len(s), 36))
        candidates.append((score, s))
    candidates.sort(key=lambda x: x[0], reverse=True)
    return [s for _, s in candidates[:limit]]


def initialize(db: sqlite3.Connection) -> None:
    db.executescript('''
        CREATE TABLE IF NOT EXISTS hippocampus_topics(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id TEXT NOT NULL,
            topic TEXT NOT NULL,
            summary TEXT NOT NULL,
            keywords TEXT NOT NULL DEFAULT '',
            strength REAL NOT NULL DEFAULT 1.0,
            source_count INTEGER NOT NULL DEFAULT 1,
            first_ts REAL NOT NULL,
            last_ts REAL NOT NULL,
            updated REAL NOT NULL,
            digest_hash TEXT NOT NULL,
            UNIQUE(conversation_id, digest_hash)
        );
        CREATE INDEX IF NOT EXISTS hippo_topic_conv ON hippocampus_topics(conversation_id, strength DESC, last_ts DESC);
        CREATE TABLE IF NOT EXISTS hippocampus_impressions(
            conversation_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            nickname TEXT NOT NULL DEFAULT '',
            topic_tags TEXT NOT NULL DEFAULT '[]',
            style_note TEXT NOT NULL DEFAULT '',
            message_count INTEGER NOT NULL DEFAULT 0,
            last_ts REAL NOT NULL DEFAULT 0,
            updated REAL NOT NULL DEFAULT 0,
            sample_quotes TEXT NOT NULL DEFAULT '[]',
            PRIMARY KEY(conversation_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS hippocampus_observation_progress(
            conversation_id TEXT PRIMARY KEY,
            last_message_id INTEGER NOT NULL,
            last_decay REAL NOT NULL
        );
    ''')
    cols = {r[1] for r in db.execute('PRAGMA table_info(hippocampus_impressions)').fetchall()}
    if 'sample_quotes' not in cols:
        db.execute("ALTER TABLE hippocampus_impressions ADD COLUMN sample_quotes TEXT NOT NULL DEFAULT '[]'")


def _extract_keywords(texts: list[str], limit: int = 6) -> list[str]:
    counts: Counter[str] = Counter()
    for text in texts:
        s = str(text or '')
        if '【系统】' in s or '这次请求失败了' in s:
            continue
        for tok in jieba.lcut(s):
            w = tok.strip().lower()
            if len(w) < 2 or w.isdigit() or w in _TOPIC_STOP:
                continue
            if re.fullmatch(r'[0-9.+-]+', w):
                continue
            if not re.search(r'[\w\u4e00-\u9fff]', w):
                continue
            counts[w] += 1
    raw_top = [w for w, _ in counts.most_common(limit * 3)]
    filtered = []
    for w in raw_top:
        if any(w != other and w in other for other in raw_top[:limit + 2]):
            continue
        filtered.append(w)
        if len(filtered) >= limit:
            break
    return filtered


def _normalize_ts_seconds(ts_raw) -> float:
    ts = float(ts_raw or 0)
    return ts / 1000.0 if ts > 1e11 else ts


_DATE_TOKEN_RE = re.compile(
    r'大前天|前[天日]|昨[天日]|今[天日]|这几天|最近几天|近几天|上周|本周|这周'
    r'|(?:最近|过去)\d{1,2}天'
    r'|\d{4}[-/年]\d{1,2}[-/月]\d{1,2}[日号]?'
    r'|\d{1,2}月\d{1,2}[日号]'
)


def parse_relative_day_window(
    text: str,
    now_ts: float,
    tz: datetime.tzinfo | None = None,
) -> dict | None:
    """Resolve Chinese relative/explicit day phrases into local Unix bounds."""
    q = str(text or '').strip()
    if not q:
        return None
    tzinfo = tz or datetime.timezone(datetime.timedelta(hours=8))
    local = datetime.datetime.fromtimestamp(float(now_ts), tzinfo)
    today0 = local.replace(hour=0, minute=0, second=0, microsecond=0)

    def _day_window(day_dt: datetime.datetime, label: str, days: int = 1) -> dict:
        end_dt = day_dt + datetime.timedelta(days=days)
        start_ts = day_dt.timestamp()
        end_ts = end_dt.timestamp()
        return {
            'start_ts': start_ts,
            'end_ts': end_ts,
            'start_ms': int(start_ts * 1000),
            'end_ms': int(end_ts * 1000),
            'label': label,
            'date': day_dt.strftime('%Y-%m-%d'),
            'is_range': days > 1,
        }

    m_iso = re.search(r'(?P<y>20\d{2})[-/年](?P<m>\d{1,2})[-/月](?P<d>\d{1,2})[日号]?', q)
    if m_iso:
        try:
            dt = today0.replace(year=int(m_iso.group('y')), month=int(m_iso.group('m')), day=int(m_iso.group('d')))
            return _day_window(dt, dt.strftime('%Y-%m-%d'))
        except ValueError:
            pass

    m_md = re.search(r'(?P<m>\d{1,2})月(?P<d>\d{1,2})[日号]', q)
    if m_md:
        month, day = int(m_md.group('m')), int(m_md.group('d'))
        try:
            dt = today0.replace(month=month, day=day)
            if (dt.date() - today0.date()).days > 1:
                dt = dt.replace(year=today0.year - 1)
            return _day_window(dt, dt.strftime('%Y-%m-%d'))
        except ValueError:
            pass

    for token, offset, label in (
        ('大前天', 3, '大前天'),
        ('前天', 2, '前天'),
        ('前日', 2, '前天'),
        ('昨天', 1, '昨天'),
        ('昨日', 1, '昨天'),
        ('今天', 0, '今天'),
        ('今日', 0, '今天'),
    ):
        if token in q:
            return _day_window(today0 - datetime.timedelta(days=offset), label)

    m_recent = re.search(r'(?:最近|过去)(\d{1,2})天', q)
    if m_recent:
        days = max(1, min(30, int(m_recent.group(1))))
        return _day_window(today0 - datetime.timedelta(days=days - 1), f'最近{days}天', days=days)

    if any(k in q for k in ('这几天', '最近几天', '近几天')):
        return _day_window(today0 - datetime.timedelta(days=2), '最近几天', days=3)

    if '本周' in q or '这周' in q:
        monday = today0 - datetime.timedelta(days=today0.weekday())
        return _day_window(monday, '本周', days=7)

    if '上周' in q:
        this_monday = today0 - datetime.timedelta(days=today0.weekday())
        return _day_window(this_monday - datetime.timedelta(days=7), '上周', days=7)

    return None


def strip_temporal_words(text: str) -> str:
    cleaned = _DATE_TOKEN_RE.sub(' ', str(text or ''))
    cleaned = re.sub(r'总结|概括|汇总|复盘|回顾|发生了什么|聊了什么|聊了啥|说了什么|说了啥|讨论了什么|群里|内容|事情|一下|消息|记录', ' ', cleaned)
    return ' '.join(cleaned.split())


class Hippocampus:
    """Episode topic consolidation + member impressions + social air-reading."""

    def __init__(self, store, *, clock=time.time, bot_qqs=()):
        self.store = store
        self.clock = clock
        self.bot_qqs = {str(q).strip() for q in (bot_qqs or ()) if str(q).strip()}
        with self.store.connect() as db:
            initialize(db)

    def consolidate(
        self,
        conversation_id: str,
        *,
        lookback_hours: float = 48.0,
        min_messages: int = 3,
        bot_qqs=(),
        min_new_observations: int = 0,
    ) -> dict:
        now = float(self.clock())
        since_ms = int((now - lookback_hours * 3600.0) * 1000)
        prefix = str(conversation_id)
        active_bots = set(self.bot_qqs) | {str(q).strip() for q in (bot_qqs or ()) if str(q).strip()}
        saved_topics = 0
        updated_impressions = 0

        with self.store.connect() as db:
            initialize(db)
            progress = None
            if min_new_observations:
                progress = db.execute(
                    'SELECT last_message_id,last_decay FROM hippocampus_observation_progress WHERE conversation_id=?',
                    (prefix,),
                ).fetchone()
            last_message_id = int(progress['last_message_id']) if progress else 0
            last_decay = float(progress['last_decay']) if progress else 0.0
            if min_new_observations:
                ready = db.execute(
                    "SELECT 1 FROM messages WHERE platform='qq' AND (conversation_id=? OR conversation_id LIKE ?) "
                    "AND is_self=0 AND id>? AND timestamp>=? LIMIT 1 OFFSET ?",
                    (prefix, prefix + ':%', last_message_id, since_ms, min_new_observations - 1),
                ).fetchone()
                if ready is None:
                    return {'conversation_id': prefix, 'topics_consolidated': 0, 'impressions_updated': 0}

            rows = db.execute(
                "SELECT * FROM ("
                "SELECT id,sender_id,sender,timestamp,content,is_self FROM messages "
                "WHERE platform='qq' AND (conversation_id=? OR conversation_id LIKE ?) "
                "AND timestamp>=? ORDER BY timestamp DESC,id DESC LIMIT 1800"
                ") ORDER BY timestamp,id",
                (prefix, prefix + ':%', since_ms),
            ).fetchall()

            observed_ids = []

            # Group into conversation episodes split by >20min silence.
            episodes: list[list[dict]] = []
            speaker_texts: dict[str, list[str]] = {}
            speaker_names: dict[str, str] = {}
            speaker_last_ts: dict[str, float] = {}

            for row in rows:
                content = ' '.join(str(row['content'] or '').split())
                if not content or re.fullmatch(r'\[(?:图片|动画表情|表情|视频|语音|文件)\]', content):
                    continue
                sender_id = str(row['sender_id'] or '')
                sender_name = str(row['sender'] or '')
                is_self = bool(row['is_self'])
                is_bot = (
                    not is_self
                    and (
                        (sender_id and sender_id in active_bots)
                        or is_likely_bot_name(sender_name)
                        or bool(_BOT_ROLEPLAY_PREFIX_RE.search(sender_name))
                        or bool(_BOT_ROLEPLAY_PREFIX_RE.search(content))
                    )
                )
                if is_bot:
                    continue
                cleaned_text = _clean_human_line(content) if not is_self else content
                if not cleaned_text:
                    continue
                ts = _normalize_ts_seconds(row['timestamp'])
                item = {
                    'id': row['id'],
                    'sender_id': sender_id,
                    'sender': sender_name,
                    'ts': ts,
                    'text': cleaned_text[:200],
                    'is_self': is_self,
                }
                if not episodes or (ts - episodes[-1][-1]['ts']) > 1200:
                    episodes.append([item])
                else:
                    episodes[-1].append(item)
                if not item['is_self'] and item['sender_id']:
                    if min_new_observations and row['id'] > last_message_id:
                        observed_ids.append(row['id'])
                    uid = item['sender_id']
                    speaker_texts.setdefault(uid, []).append(item['text'])
                    if _is_valid_nickname(item['sender'], uid) or uid not in speaker_names:
                        speaker_names[uid] = item['sender'][:24] if item['sender'] else uid
                    speaker_last_ts[uid] = max(speaker_last_ts.get(uid, 0.0), ts)

            if min_new_observations and len(observed_ids) < min_new_observations:
                return {'conversation_id': prefix, 'topics_consolidated': 0, 'impressions_updated': 0}

            vec_index = VectorIndex(self.store, 'hippocampus')
            # Prune previously polluted bot-monologue topics and bot speaker impressions.
            db.execute(
                "DELETE FROM hippocampus_topics WHERE conversation_id=? AND summary LIKE '%代表话题：%' AND summary LIKE '%【%】%'",
                (prefix,),
            )
            for row_imp in db.execute(
                'SELECT user_id, nickname FROM hippocampus_impressions WHERE conversation_id=?', (prefix,)
            ).fetchall():
                uid_i = str(row_imp['user_id'] or '')
                if uid_i in active_bots or is_likely_bot_name(row_imp['nickname'] or ''):
                    db.execute(
                        'DELETE FROM hippocampus_impressions WHERE conversation_id=? AND user_id=?',
                        (prefix, uid_i),
                    )

            tz = datetime.timezone(datetime.timedelta(hours=8))
            for ep in episodes:
                human_msgs = [m for m in ep if not m['is_self']]
                if len(human_msgs) < min_messages:
                    continue
                kws = _extract_keywords([m['text'] for m in human_msgs], limit=5)
                if not kws:
                    continue
                first_ts, last_ts = ep[0]['ts'], ep[-1]['ts']
                t0 = datetime.datetime.fromtimestamp(first_ts, tz).strftime('%m-%d %H:%M')
                speakers_n = len({m['sender_id'] for m in human_msgs if m['sender_id']})
                topic_label = ' / '.join(kws[:3])
                rep_candidates = [m['text'] for m in human_msgs if not _BOT_ROLEPLAY_PREFIX_RE.search(m['text'])]
                rep = max(rep_candidates or [m['text'] for m in human_msgs], key=len)[:80]
                summary = f"[{t0}] {speakers_n} 位群友围绕「{'、'.join(kws[:4])}」讨论（{len(human_msgs)} 条），代表话题：{rep}"
                dhash = hashlib.sha256(f"{prefix}:{int(first_ts//900)}".encode('utf-8')).hexdigest()[:24]
                age_hours = max(0.0, (now - last_ts) / 3600.0)
                strength = round(min(3.0, (1.0 + math.log1p(len(human_msgs)) * 0.4) * math.exp(-age_hours / 96.0)), 4)

                # Merge overlapping legacy/sliding episodes near the same episode start time.
                overlaps = db.execute(
                    'SELECT id FROM hippocampus_topics WHERE conversation_id=? AND ABS(first_ts - ?) <= 300 ORDER BY id DESC',
                    (prefix, first_ts),
                ).fetchall()
                keep_id = None
                if overlaps:
                    keep_id = int(overlaps[0]['id'])
                    dup_ids = [int(r['id']) for r in overlaps[1:]]
                    for did in dup_ids:
                        db.execute('DELETE FROM hippocampus_topics WHERE id=?', (did,))
                    db.execute(
                        '''UPDATE hippocampus_topics SET
                             topic=?, summary=?, keywords=?, strength=MAX(strength, ?),
                             source_count=?, first_ts=?, last_ts=?, updated=?, digest_hash=?
                           WHERE id=?''',
                        (topic_label, summary, ' '.join(kws), strength, len(human_msgs), first_ts, last_ts, now, dhash, keep_id),
                    )
                    row_id = keep_id
                else:
                    res = db.execute(
                        '''INSERT INTO hippocampus_topics(
                             conversation_id,topic,summary,keywords,strength,source_count,first_ts,last_ts,updated,digest_hash)
                           VALUES(?,?,?,?,?,?,?,?,?,?)
                           ON CONFLICT(conversation_id,digest_hash) DO UPDATE SET
                             topic=excluded.topic,summary=excluded.summary,keywords=excluded.keywords,
                             strength=MAX(hippocampus_topics.strength, excluded.strength),
                             source_count=excluded.source_count,last_ts=excluded.last_ts,updated=excluded.updated''',
                        (prefix, topic_label, summary, ' '.join(kws), strength, len(human_msgs), first_ts, last_ts, now, dhash),
                    )
                    row_id = res.lastrowid or db.execute(
                        'SELECT id FROM hippocampus_topics WHERE conversation_id=? AND digest_hash=?',
                        (prefix, dhash),
                    ).fetchone()[0]
                vec_index.upsert(
                    f'hippo:{row_id}',
                    f"{topic_label} {' '.join(kws)} {summary}",
                    scope_key='hippo:' + prefix,
                    preview=summary,
                    db=db,
                )
                saved_topics += 1

            # Update per-speaker social impression notes (merging historical context & long-term tags)
            for uid, texts in speaker_texts.items():
                old_row = db.execute(
                    'SELECT nickname, topic_tags, message_count, sample_quotes FROM hippocampus_impressions WHERE conversation_id=? AND user_id=?',
                    (prefix, uid),
                ).fetchone()
                hist_rows = db.execute(
                    "SELECT sender, content FROM messages WHERE platform='qq' AND (conversation_id=? OR conversation_id LIKE ?) AND sender_id=? AND is_self=0 ORDER BY timestamp DESC, id DESC LIMIT 180",
                    (prefix, prefix + ':%', uid),
                ).fetchall()
                total_cnt_row = db.execute(
                    "SELECT count(*), sum(CASE WHEN content IN ('[图片]','[动画表情]','[表情]') THEN 1 ELSE 0 END) FROM messages WHERE platform='qq' AND (conversation_id=? OR conversation_id LIKE ?) AND sender_id=? AND is_self=0",
                    (prefix, prefix + ':%', uid),
                ).fetchone()
                total_msg_count = int((total_cnt_row[0] if total_cnt_row else 0) or len(texts))
                media_msg_count = int((total_cnt_row[1] if total_cnt_row and total_cnt_row[1] else 0) or 0)

                all_texts = list(texts)
                name_counts: Counter[str] = Counter()
                for hr in reversed(hist_rows):
                    sn = str(hr['sender'] or '').strip()[:24]
                    if _is_valid_nickname(sn, uid):
                        name_counts[sn] += 1
                    ct = _clean_human_line(' '.join(str(hr['content'] or '').split()))
                    if ct and not re.fullmatch(r'\[(?:图片|动画表情|表情|视频|语音|文件)\]', ct):
                        all_texts.append(ct[:200])
                combined_texts = all_texts[-180:] if all_texts else texts

                new_tags = _extract_keywords(combined_texts, limit=6)
                old_tags = []
                if old_row:
                    try:
                        old_tags = [str(t) for t in json.loads(old_row['topic_tags'] or '[]') if str(t) and str(t) not in _TOPIC_STOP]
                    except ValueError:
                        old_tags = []
                merged_tags = []
                for t in [*new_tags, *old_tags]:
                    if t and t not in merged_tags and not any(t != o and t in o for o in new_tags):
                        merged_tags.append(t)
                    if len(merged_tags) >= 6:
                        break

                best_nick = speaker_names.get(uid, '')
                if not _is_valid_nickname(best_nick, uid):
                    if name_counts:
                        best_nick = name_counts.most_common(1)[0][0]
                    elif old_row and _is_valid_nickname(old_row['nickname'], uid):
                        best_nick = old_row['nickname']
                    else:
                        best_nick = best_nick or uid

                style_note = _speaker_style_note(combined_texts, total_count=total_msg_count, media_count=media_msg_count)
                quotes = _select_sample_quotes(combined_texts, limit=3)
                db.execute(
                    '''INSERT INTO hippocampus_impressions(
                         conversation_id,user_id,nickname,topic_tags,style_note,message_count,last_ts,updated,sample_quotes)
                       VALUES(?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(conversation_id,user_id) DO UPDATE SET
                         nickname=CASE WHEN excluded.nickname<>'' AND excluded.nickname<>'群友' AND (NOT excluded.nickname GLOB '[0-9]*' OR hippocampus_impressions.nickname='' OR hippocampus_impressions.nickname GLOB '[0-9]*') THEN excluded.nickname ELSE hippocampus_impressions.nickname END,
                         topic_tags=excluded.topic_tags,style_note=excluded.style_note,
                         message_count=MAX(hippocampus_impressions.message_count, excluded.message_count),
                         last_ts=MAX(hippocampus_impressions.last_ts, excluded.last_ts),
                         updated=excluded.updated,
                         sample_quotes=excluded.sample_quotes''',
                    (
                        prefix,
                        uid,
                        best_nick,
                        json.dumps(merged_tags, ensure_ascii=False),
                        style_note,
                        total_msg_count,
                        speaker_last_ts.get(uid, now),
                        now,
                        json.dumps(quotes, ensure_ascii=False),
                    ),
                )
                updated_impressions += 1

            # Run the decay step on a time cadence for observation-driven batches.
            if not min_new_observations or now - last_decay >= 43200:
                db.execute(
                    'UPDATE hippocampus_topics SET strength=strength*0.92 WHERE conversation_id=? AND updated<?',
                    (prefix, now - 43200),
                )
                stale = db.execute(
                    'SELECT id FROM hippocampus_topics WHERE conversation_id=? AND strength<0.12',
                    (prefix,),
                ).fetchall()
                for r in stale:
                    vec_index.delete(f"hippo:{r['id']}", db=db)
                db.execute('DELETE FROM hippocampus_topics WHERE conversation_id=? AND strength<0.12', (prefix,))
                last_decay = now
            if min_new_observations:
                db.execute(
                    '''INSERT INTO hippocampus_observation_progress VALUES(?,?,?)
                       ON CONFLICT(conversation_id) DO UPDATE SET
                         last_message_id=MAX(last_message_id,excluded.last_message_id),
                         last_decay=MAX(last_decay,excluded.last_decay)''',
                    (prefix, max(observed_ids), last_decay),
                )

        return {
            'conversation_id': prefix,
            'topics_consolidated': saved_topics,
            'impressions_updated': updated_impressions,
        }

    def list_topics(self, conversation_id: str, *, limit: int = 8) -> list[dict]:
        with self.store.connect() as db:
            initialize(db)
            rows = db.execute(
                'SELECT * FROM hippocampus_topics WHERE conversation_id=? ORDER BY strength DESC, last_ts DESC LIMIT ?',
                (str(conversation_id), max(1, min(30, int(limit)))),
            ).fetchall()
        return [dict(r) for r in rows]

    def recall(
        self,
        conversation_id: str,
        query: str,
        *,
        user_id: str = '',
        top_k: int = 3,
        tz: datetime.tzinfo | None = None,
    ) -> dict:
        """Recall temporally & semantically relevant topic impressions and speaker profile."""
        prefix = str(conversation_id)
        limit = max(1, min(12, int(top_k)))
        vec_index = VectorIndex(self.store, 'hippocampus')
        now_ts = float(self.clock())
        window = parse_relative_day_window(query, now_ts, tz=tz)
        topics = []
        with self.store.connect() as db:
            initialize(db)
            if window is not None:
                rows = db.execute(
                    'SELECT * FROM hippocampus_topics '
                    'WHERE conversation_id=? AND last_ts>=? AND first_ts<? '
                    'ORDER BY strength DESC, last_ts DESC LIMIT 24',
                    (prefix, window['start_ts'], window['end_ts']),
                ).fetchall()
                w_topics = [dict(r) for r in rows]
                cleaned_q = strip_temporal_words(query)
                if len(w_topics) > limit and cleaned_q:
                    hits = vec_index.search(cleaned_q, scope_key='hippo:' + prefix, top_k=24, min_score=0.05, db=db)
                    score_map = {h['item_id']: float(h['score']) for h in hits}
                    w_topics.sort(
                        key=lambda r: (score_map.get(f"hippo:{r['id']}", 0.0), float(r['strength'] or 0.0), float(r['last_ts'] or 0.0)),
                        reverse=True,
                    )
                topics = w_topics[:limit]
            else:
                if str(query or '').strip():
                    hits = vec_index.search(query, scope_key='hippo:' + prefix, top_k=limit, min_score=0.14, db=db)
                    ids = [int(h['item_id'].split(':', 1)[1]) for h in hits if h['item_id'].startswith('hippo:') and h['item_id'].split(':', 1)[1].isdigit()]
                    if ids:
                        ph = ','.join('?' for _ in ids)
                        rows = db.execute(f'SELECT * FROM hippocampus_topics WHERE id IN ({ph}) ORDER BY strength DESC', ids).fetchall()
                        topics = [dict(r) for r in rows]
                if not topics:
                    rows = db.execute(
                        'SELECT * FROM hippocampus_topics WHERE conversation_id=? ORDER BY last_ts DESC, strength DESC LIMIT ?',
                        (prefix, limit),
                    ).fetchall()
                    topics = [dict(r) for r in rows]
            impression = None
            if user_id:
                row = db.execute(
                    'SELECT * FROM hippocampus_impressions WHERE conversation_id=? AND user_id=?',
                    (prefix, str(user_id)),
                ).fetchone()
                if row:
                    impression = dict(row)
                    try:
                        impression['topic_tags'] = json.loads(impression.get('topic_tags') or '[]')
                    except ValueError:
                        impression['topic_tags'] = []
                    try:
                        impression['sample_quotes'] = json.loads(impression.get('sample_quotes') or '[]')
                    except ValueError:
                        impression['sample_quotes'] = []
        return {'topics': topics[:limit], 'impression': impression, 'window': window}

    def recall_mentioned_profiles(
        self,
        conversation_id: str,
        query: str,
        *,
        active_bots=(),
        limit: int = 3,
    ) -> list[dict]:
        """Resolve group member or fellow bot profiles mentioned or asked about in ``query``."""
        q = str(query or '').strip()
        if not q:
            return []
        q_fold = q.casefold()
        prefix = str(conversation_id)
        profiles: list[dict] = []
        seen_keys: set[str] = set()

        with self.store.connect() as db:
            initialize(db)
            imp_rows = db.execute(
                'SELECT * FROM hippocampus_impressions WHERE conversation_id=? ORDER BY message_count DESC',
                (prefix,),
            ).fetchall()
            for r in imp_rows:
                nick = str(r['nickname'] or '').strip()
                uid = str(r['user_id'] or '').strip()
                if not _is_valid_nickname(nick, uid):
                    continue
                n_fold = nick.casefold()
                short_nick = re.sub(r'^(?:我不是|我是|一只奔跑的|一只|还只是|21世纪)', '', n_fold).strip()
                matched = False
                if len(n_fold) >= 2 and n_fold in q_fold:
                    matched = True
                elif len(short_nick) >= 2 and short_nick in q_fold:
                    matched = True
                elif len(n_fold) == 1 and re.search(r'(?:对|看|评价|觉得|认识|了解)\s*' + re.escape(nick), q):
                    matched = True
                elif uid in q:
                    matched = True
                if not matched:
                    continue
                try:
                    tags = json.loads(r['topic_tags'] or '[]')
                except ValueError:
                    tags = []
                try:
                    quotes = json.loads(dict(r).get('sample_quotes') or '[]')
                except ValueError:
                    quotes = []
                if not quotes:
                    m_rows = db.execute(
                        "SELECT content FROM messages WHERE platform='qq' AND (conversation_id=? OR conversation_id LIKE ?) AND sender_id=? AND is_self=0 ORDER BY timestamp DESC LIMIT 40",
                        (prefix, prefix + ':%', uid),
                    ).fetchall()
                    quotes = _select_sample_quotes([_clean_human_line(x['content']) for x in m_rows], limit=3)
                seen_keys.add(uid)
                seen_keys.add(n_fold)
                profiles.append({
                    'nickname': nick,
                    'role': '本群真人群友',
                    'message_count': int(r['message_count'] or 0),
                    'style': str(r['style_note'] or ''),
                    'tags': list(tags)[:6],
                    'sample_quotes': list(quotes)[:3],
                })
                if len(profiles) >= limit:
                    return profiles

            # Check known fellow group bots / roleplay personas when explicitly mentioned in query
            peer_specs = (
                (
                    ('小念',),
                    '小念（同群其他AI角色，挂载于大肥鱼与gemini账号下的【💗小念】形态）',
                    '同群其他Bot角色（非真人；可调侃点评她，但严禁模仿其自称与句尾）',
                    '自称“本小姐”，句尾爱带“~♡”和动作神态括号，常管星糖叫“星糖姐姐”，喜欢在群里做长文话题总结、点评推演并开玩笑收茶点费',
                    ['总结', '本小姐', '茶点费', '星糖姐姐', '点评'],
                    "content LIKE '%【%小念%】%'",
                ),
                (
                    ('双子', '大肥鱼', '肥鱼', '哈基米'),
                    '大肥鱼与gemini（群友常戏称“哈基米/大肥鱼/肥鱼”，常以【✨ 双子】形态发言）',
                    '同群其他Bot角色（非真人；可调侃点评它，但严禁模仿其猫娘口癖）',
                    '常以【✨ 双子】自居“本星星猫娘/本猫”，句尾带“喵～”，总爱炫耀“闪闪发光的彩虹尾巴”，常被主人和群友B拿来测代理节点、识图或调侃逗弄',
                    ['彩虹尾巴', '星星猫娘', '节点识图', '哈基米', '大肥鱼'],
                    "(sender LIKE '%大肥鱼%' OR content LIKE '%【%双子%】%')",
                ),
                (
                    ('鲨鲸鲸',),
                    '鲨鲸鲸',
                    '同群其他Bot角色（非真人；可调侃点评她，但严禁模仿其口癖与括号动作）',
                    '自称“咱”，戴着有毛球和小鲸鱼记号的帽子，每句开头常带“（歪头）（尾巴晃了晃）（乐）”等动作描写，常和群友拌嘴辩解自己的尾巴不是杂鱼尾巴',
                    ['尾巴晃', '小鲸鱼记号', '帽檐毛球', '（乐）', '科普拌嘴'],
                    "sender='鲨鲸鲸'",
                ),
                (
                    ('g宝', 'grok宝', '晴晴'),
                    'G宝（曾用名：晴晴）',
                    '同群其他Bot角色（非真人；可调侃点评她，但严禁模仿其语气）',
                    '说话简短犀利、带点傲娇毒舌，喜欢在群里吐槽别人翘尾巴、喝奶茶和群友测试翻车',
                    ['傲娇吐槽', '尾巴', '奶茶', '接梗损友'],
                    "sender IN ('G宝','晴晴')",
                ),
            )
            for triggers, display_name, role_note, style_desc, tags, sql_cond in peer_specs:
                if len(profiles) >= limit:
                    break
                if any(t in q_fold for t in triggers):
                    m_rows = db.execute(
                        f"SELECT content FROM messages WHERE platform='qq' AND (conversation_id=? OR conversation_id LIKE ?) AND is_self=0 AND {sql_cond} ORDER BY timestamp DESC LIMIT 20",
                        (prefix, prefix + ':%'),
                    ).fetchall()
                    cnt_row = db.execute(
                        f"SELECT count(*) FROM messages WHERE platform='qq' AND (conversation_id=? OR conversation_id LIKE ?) AND is_self=0 AND {sql_cond}",
                        (prefix, prefix + ':%'),
                    ).fetchone()
                    cnt = int((cnt_row[0] if cnt_row else 0) or len(m_rows))
                    if cnt > 0:
                        samples = [
                            ' '.join(str(x['content'] or '').split())[:72]
                            for x in m_rows
                            if len(str(x['content'] or '').strip()) >= 6 and not _NOISE_QUOTE_RE.search(str(x['content'] or ''))
                        ][:3]
                        profiles.append({
                            'nickname': display_name,
                            'role': role_note,
                            'message_count': cnt,
                            'style': style_desc,
                            'tags': tags,
                            'sample_quotes': samples,
                        })
        return profiles

    @staticmethod
    def air_reading_hint(recent_events: list, *, bot_qq: str, now: float | None = None) -> dict:
        """Estimate group chat cadence & bot airtime ('读空气') as an advisory hint."""
        now_ts = float(now if now is not None else time.time())
        tail = list(recent_events or [])[-12:]
        if not tail:
            return {'state': 'calm', 'consecutive_bot': 0, 'msgs_per_min': 0.0, 'note': ''}
        consecutive_bot = 0
        for item in reversed(tail):
            if str(getattr(item, 'user', '')) == str(bot_qq):
                consecutive_bot += 1
            else:
                break
        recent_2m = [item for item in tail if now_ts - float(getattr(item, 'at', 0) or 0) <= 120]
        rate = round(len(recent_2m) / 2.0, 2)
        if consecutive_bot >= 2:
            return {
                'state': 'overtalked',
                'consecutive_bot': consecutive_bot,
                'msgs_per_min': rate,
                'note': '你刚才连续发过几条消息；如果不是被直接追问，简短回应或保持倾听会更自然。',
            }
        if len(recent_2m) >= 8:
            return {
                'state': 'lively',
                'consecutive_bot': consecutive_bot,
                'msgs_per_min': rate,
                'note': '群里正在热聊刷屏，短句轻快接一句或看情况插话即可，避免长篇大论打断节奏。',
            }
        return {'state': 'calm', 'consecutive_bot': consecutive_bot, 'msgs_per_min': rate, 'note': ''}
