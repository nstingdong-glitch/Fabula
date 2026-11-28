"""Bot-isolated, curated group meme retrieval and lightweight human-only learning.

Reuses the existing ``gl_items`` and ``gl_item_sources`` schema in ``chats.sqlite3``
while stripping bot roleplay, stage directions, first-person AI catchphrases, and
dry technical troubleshooting instructions.
"""
from __future__ import annotations

import difflib
import json
import math
import re
import threading
import time
from collections import Counter, defaultdict

from .closure import is_likely_bot_name
from .store import tokens
from .vector_store import embed_text

_SLOT_RE = re.compile(r'\{[^}]{1,16}\}')
_BOT_PREFIX_RE = re.compile(r'^\s*【[^】]{1,24}】')
_STAGE_ACTION_RE = re.compile(r'[（(][^）)]{1,32}[）)]')

_NOISY_SURFACE_RE = re.compile(
    r'[（(].*[）)]|\.jpg$|^本小姐$|^咱这边|^咱这台|再找咱|尾巴|风车|南瓜浓汤|腾腾的|泡好了没|'
    r'^捏\{|^\{?对象\}?是什么意思嘛$|config\.json|modules\.json|1_Pooling|python\.exe|dir(?:\s|$)|/add|Execute|'
    r'只读|改名或覆盖|裹上引号|根目录|往上退一层|当前\s*CMD|加载日志|报错截图|截图别截一半|'
    r'用服务的同一环境|点完\s*add|身材穿着|参考图|出图自动发|找不到也说一声|先看返回|不一定接受|补逗号|手打的时候|'
    r'按原价算|重传率|不压缩就容易爆炸|数据库记忆|写个SQL|模板一渲染|吃进去|^重开$|关键字|'
    r'^到时候$|^这页就翻过去$|^拉了$|私聊窗口|一年多|搜一下|今日新闻|^dsh$|个开关|不一样|自己画|'
    r'插歪了|传闻档期|对话里|记着你这个习惯|收着点用|这是不是你|表情包|被风控|重启服务|我这边|'
    r'有事说事|单线程|至少活着|这台机器|清缓存|分不出来|大清早|随时可|一边玩去|^502$|^OOM$|'
    r'大肥鱼$'
)

_NOISY_META_RE = re.compile(
    r'叙述动作的写法|括号动作|猫娘(?:设定|系角色)|第一人称替换|特定角色的说话习惯|角色扮演|傲娇系|'
    r'只是普通(?:第一人称|口语|时间词|比较)|不是群内特殊梗|单看无梗'
)

_WEAK_KEYWORDS = frozenset({
    '一个', '这个', '那个', '今天', '昨天', '现在', '的时候', '群里', '大家', '机器人', 'ai',
    '问题', '讨论', '意思', '一下', '调侃', '吐槽', '玩笑', '对话', '自称', '称呼', '状态',
})

_PASSIVE_STOP_RE = re.compile(
    r'^(?:收到|好的|明白|哈哈+|确实|是的|不是|没有|可以|不行|怎么|为什么|什么意思|在吗|晚安|早安|你好|谢谢|ok|1+|6+)$',
    re.I,
)
_PASSIVE_CANDIDATE_RE = re.compile(r'[\u4e00-\u9fffA-Za-z0-9]{3,12}')
_MAX_PASSIVE_TRACKED = 1200
_PASSIVE_WINDOW_SECONDS = 7200.0
_PASSIVE_MIN_USERS = 3

_passive_lock = threading.Lock()
_passive_seen: dict[str, dict[str, dict]] = defaultdict(dict)


def initialize(db) -> None:
    """Idempotently create ``gl_items`` and ``gl_item_sources`` if absent."""
    db.executescript('''
      CREATE TABLE IF NOT EXISTS gl_items(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        group_id TEXT NOT NULL,
        surface TEXT NOT NULL,
        folded TEXT NOT NULL,
        keywords TEXT NOT NULL DEFAULT '[]',
        meaning TEXT NOT NULL DEFAULT '',
        scene TEXT NOT NULL DEFAULT '',
        caution TEXT NOT NULL DEFAULT '',
        samples INTEGER NOT NULL DEFAULT 1,
        last_seen REAL NOT NULL DEFAULT 0,
        enabled INTEGER NOT NULL DEFAULT 1,
        manual INTEGER NOT NULL DEFAULT 0,
        revision INTEGER NOT NULL DEFAULT 1,
        created REAL NOT NULL DEFAULT 0,
        updated REAL NOT NULL DEFAULT 0,
        UNIQUE(group_id, folded)
      );
      CREATE INDEX IF NOT EXISTS gl_items_scope ON gl_items(group_id, enabled, samples DESC);
      CREATE TABLE IF NOT EXISTS gl_item_sources(
        item_id INTEGER NOT NULL REFERENCES gl_items(id) ON DELETE CASCADE,
        sample_id INTEGER NOT NULL DEFAULT 0,
        quote TEXT NOT NULL,
        created REAL NOT NULL DEFAULT 0,
        UNIQUE(item_id, quote)
      );
    ''')


def fold_surface(text: str) -> str:
    """Normalize a meme surface into a matching key."""
    return re.sub(r'\s+', '', str(text or '')).strip().casefold()


def strip_slots(surface: str) -> str:
    """Remove ``{slot}`` placeholders and surrounding punctuation for stem matching."""
    cleaned = _SLOT_RE.sub('', str(surface or '')).strip('“”"\'~～!！?？。 ')
    return cleaned


def is_noise_meme(surface: str, meaning: str = '', scene: str = '', caution: str = '') -> bool:
    """Return True when an item is AI roleplay/stage-action/dry-CLI noise rather than a real group meme."""
    surf = str(surface or '').strip()
    if not surf:
        return True
    if _BOT_PREFIX_RE.search(surf) or _STAGE_ACTION_RE.search(surf):
        return True
    if _NOISY_SURFACE_RE.search(surf):
        return True
    stem = strip_slots(surf)
    if len(stem) <= 1:
        return True
    blob = f'{meaning}\n{scene}\n{caution}'
    return bool(_NOISY_META_RE.search(blob))


def curate_gl_items(store) -> dict:
    """Disable noisy bot-mannerism and dry CLI items in existing ``gl_items`` (preserves ``manual=1``)."""
    if store is None:
        return {'disabled': 0, 'kept': 0}
    now = time.time()
    disabled = 0
    kept = 0
    with store.connect() as db:
        initialize(db)
        rows = db.execute(
            'SELECT id, surface, meaning, scene, caution, enabled, manual FROM gl_items'
        ).fetchall()
        for r in rows:
            if int(r['manual'] or 0) == 1:
                if int(r['enabled'] or 0) == 1:
                    kept += 1
                continue
            noisy = is_noise_meme(
                r['surface'] or '', r['meaning'] or '', r['scene'] or '', r['caution'] or ''
            )
            if not noisy:
                src_rows = db.execute(
                    'SELECT quote FROM gl_item_sources WHERE item_id=?', (r['id'],)
                ).fetchall()
                if src_rows and all(_BOT_PREFIX_RE.search(str(s['quote'] or '')) for s in src_rows):
                    noisy = True
            if noisy and int(r['enabled'] or 0) == 1:
                db.execute(
                    'UPDATE gl_items SET enabled=0, revision=revision+1, updated=? WHERE id=?',
                    (now, r['id']),
                )
                disabled += 1
            elif not noisy and int(r['enabled'] or 0) == 1:
                kept += 1
    return {'disabled': disabled, 'kept': kept}


def add_meme(store, group_id: str, surface: str, *, meaning: str = '', scene: str = '',
             caution: str = '', keywords: list[str] | tuple[str, ...] = (),
             manual: int = 1, quote: str = '', now: float | None = None) -> int | None:
    """Insert or update a curated meme entry cleanly if it passes noise & bot guards."""
    if store is None or not group_id:
        return None
    surf = str(surface or '').strip()[:48]
    if is_noise_meme(surf, meaning, scene, caution):
        return None
    folded = fold_surface(surf)
    if not folded:
        return None
    ts = float(now if now is not None else time.time())
    kw_list = [str(k).strip()[:20] for k in keywords if str(k).strip()]
    if not kw_list:
        kw_list = [w for w in tokens(strip_slots(surf)).split() if len(w) >= 2 and w.casefold() not in _WEAK_KEYWORDS][:4]
    with store.connect() as db:
        initialize(db)
        db.execute(
            '''INSERT INTO gl_items(group_id, surface, folded, keywords, meaning, scene, caution,
                                    samples, last_seen, enabled, manual, revision, created, updated)
               VALUES(?,?,?,?,?,?,?,?,?,1,?,1,?,?)
               ON CONFLICT(group_id, folded) DO UPDATE SET
                 surface=CASE WHEN excluded.manual >= gl_items.manual THEN excluded.surface ELSE gl_items.surface END,
                 keywords=CASE WHEN excluded.keywords <> '[]' THEN excluded.keywords ELSE gl_items.keywords END,
                 meaning=CASE WHEN excluded.meaning <> '' THEN excluded.meaning ELSE gl_items.meaning END,
                 scene=CASE WHEN excluded.scene <> '' THEN excluded.scene ELSE gl_items.scene END,
                 caution=CASE WHEN excluded.caution <> '' THEN excluded.caution ELSE gl_items.caution END,
                 samples=gl_items.samples + 1,
                 last_seen=MAX(gl_items.last_seen, excluded.last_seen),
                 enabled=CASE WHEN gl_items.manual = -1 THEN 0 ELSE 1 END,
                 manual=MAX(gl_items.manual, excluded.manual),
                 revision=gl_items.revision + 1,
                 updated=excluded.updated''',
            (str(group_id), surf, folded, json.dumps(kw_list, ensure_ascii=False),
             str(meaning or '').strip()[:120], str(scene or '').strip()[:100],
             str(caution or '').strip()[:100], 1, ts, int(manual), ts, ts),
        )
        row = db.execute('SELECT id FROM gl_items WHERE group_id=? AND folded=?', (str(group_id), folded)).fetchone()
        item_id = int(row['id']) if row else None
        if item_id and quote and not _BOT_PREFIX_RE.search(quote):
            db.execute(
                'INSERT OR IGNORE INTO gl_item_sources(item_id, sample_id, quote, created) VALUES(?,0,?,?)',
                (item_id, str(quote).strip()[:160], ts),
            )
        return item_id


def observe_human_phrase(store, group_id: str, sender_id: str, sender_name: str, text: str,
                         *, bot_qqs: frozenset[str] | set[str] = (), is_bot: bool = False,
                         now: float | None = None) -> list[str]:
    """Passively spot repeated catchphrases spoken by >=3 distinct humans (never bots)."""
    if store is None or not group_id or is_bot:
        return []
    uid = str(sender_id or '').strip()
    if not uid or uid in bot_qqs or is_likely_bot_name(sender_name):
        return []
    raw = str(text or '').strip()
    if not raw or _BOT_PREFIX_RE.search(raw) or len(raw) > 120:
        return []
    if 'http://' in raw or 'https://' in raw or raw.startswith('/'):
        return []
    ts = float(now if now is not None else time.time())
    # Look for short standalone utterances or quoted catchphrases (3-12 chars)
    chunks = [raw] if 3 <= len(raw) <= 12 else re.findall(r'[「“"『]([^」”"』]{3,12})[」”"』]', raw)
    promoted = []
    with _passive_lock:
        bucket = _passive_seen[str(group_id)]
        cutoff = ts - _PASSIVE_WINDOW_SECONDS
        if len(bucket) > _MAX_PASSIVE_TRACKED:
            for key in [k for k, v in bucket.items() if v['last'] < cutoff][:400]:
                bucket.pop(key, None)
        for chunk in chunks:
            cand = chunk.strip(' ~～!！?？。，,、.')
            if not (3 <= len(cand) <= 12) or _PASSIVE_STOP_RE.match(cand):
                continue
            if not _PASSIVE_CANDIDATE_RE.search(cand) or is_noise_meme(cand):
                continue
            key = fold_surface(cand)
            if not key:
                continue
            rec = bucket.get(key)
            if rec is None or rec['last'] < cutoff:
                rec = {'surface': cand, 'users': set(), 'count': 0, 'last': ts, 'saved': False}
                bucket[key] = rec
            rec['users'].add(uid)
            rec['count'] += 1
            rec['last'] = ts
            if not rec['saved'] and len(rec['users']) >= _PASSIVE_MIN_USERS and rec['count'] >= _PASSIVE_MIN_USERS:
                rec['saved'] = True
                promoted.append(rec['surface'])
    for surf in promoted:
        add_meme(store, str(group_id), surf, meaning='群友近期反复使用的新词或热梗',
                 scene='多人接连玩这个梗时自然接一句', caution='人类自发用语；若不确定具体语境先顺着聊，别生硬刷屏',
                 manual=0, quote=raw, now=ts)
    return promoted


def _short_clause(text: str, limit: int = 44) -> str:
    s = re.sub(r'\s+', ' ', str(text or '')).strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    for sep in ('。', '；', '，', ';', ','):
        idx = cut.rfind(sep)
        if idx >= limit // 2:
            return cut[:idx].strip()
    return cut.rstrip('，、； ') + '…'


_QUICK_CACHE = {}
_QUICK_CACHE_TTL = 30.0


def invalidate_quick_cache(group_id: str | None = None) -> None:
    if group_id is None:
        _QUICK_CACHE.clear()
    else:
        _QUICK_CACHE.pop(str(group_id), None)


def quick_meme_hit(store, group_id: str, query_text: str = '') -> bool:
    """Fast (<1ms) substring/keyword check for admission without running vectors on the hot lock."""
    q = str(query_text or '').strip().casefold()
    if store is None or not group_id or len(q) < 2:
        return False
    gid = str(group_id)
    now_m = time.monotonic()
    db_key = str(getattr(store, 'path', id(store)))
    entry = _QUICK_CACHE.get((db_key, gid))
    if entry is None or entry[0] <= now_m:
        tokens_set = []
        try:
            with store.connect() as db:
                initialize(db)
                rows = db.execute(
                    'SELECT surface, keywords, meaning, scene, caution FROM gl_items '
                    'WHERE group_id=? AND enabled=1 ORDER BY samples DESC LIMIT 120',
                    (gid,),
                ).fetchall()
            for r in rows:
                surf = str(r['surface'] or '').strip()
                if is_noise_meme(surf, str(r['meaning'] or ''), str(r['scene'] or ''), str(r['caution'] or '')):
                    continue
                stem = strip_slots(surf).casefold()
                if len(stem) >= 2:
                    tokens_set.append(stem)
                try:
                    for kw in json.loads(r['keywords'] or '[]'):
                        kl = str(kw).strip().casefold()
                        if len(kl) >= 2 and kl not in _WEAK_KEYWORDS:
                            tokens_set.append(kl)
                except (ValueError, TypeError):
                    pass
        except Exception:
            tokens_set = []
        if len(_QUICK_CACHE) > 64:
            _QUICK_CACHE.clear()
        entry = (now_m + _QUICK_CACHE_TTL, tuple(dict.fromkeys(tokens_set)))
        _QUICK_CACHE[(db_key, gid)] = entry
    return any(tok in q for tok in entry[1])


def relevant_memes(store, group_id: str, query_text: str = '', recent_texts: tuple[str, ...] | list[str] = (),
                   *, recent_bot_texts: tuple[str, ...] | list[str] = (), limit: int = 2,
                   max_chars: int = 230) -> list[dict]:
    """Return 0-2 relevant, bot-isolated memes for this turn within a tight char budget."""
    if store is None or not group_id:
        return []
    q = str(query_text or '').strip()
    ctx_lines = [str(t or '').strip() for t in recent_texts if str(t or '').strip()][-3:]
    if not q and not ctx_lines:
        return []
    q_low = q.casefold()
    ctx_low = '\n'.join(ctx_lines).casefold()
    bot_low = '\n'.join(str(t or '').casefold() for t in recent_bot_texts[-6:] if t)

    with store.connect() as db:
        initialize(db)
        rows = db.execute(
            'SELECT id, surface, keywords, meaning, scene, caution, samples, last_seen '
            'FROM gl_items WHERE group_id=? AND enabled=1 ORDER BY samples DESC, last_seen DESC',
            (str(group_id),),
        ).fetchall()
    if not rows:
        return []

    q_vec = embed_text(q) if len(q) >= 4 else None
    scored: list[tuple[float, dict]] = []
    for r in rows:
        surf = str(r['surface'] or '').strip()
        mean = str(r['meaning'] or '').strip()
        scene = str(r['scene'] or '').strip()
        caution = str(r['caution'] or '').strip()
        if is_noise_meme(surf, mean, scene, caution):
            continue
        stem = strip_slots(surf)
        stem_low = stem.casefold()
        # Cooldown: skip memes already echoed recently by bots in this group.
        if len(stem_low) >= 2 and stem_low in bot_low:
            continue

        score = 0.0
        has_slots = '{' in surf
        if len(stem_low) >= 2 and not (has_slots and len(stem_low) < 2):
            if stem_low in q_low:
                score += 1.25
            elif stem_low in ctx_low:
                score += 0.68

        try:
            kws = [str(k).strip() for k in json.loads(r['keywords'] or '[]') if str(k).strip()]
        except (ValueError, TypeError):
            kws = []
        kw_hits = 0
        for kw in kws:
            kl = kw.casefold()
            if len(kl) < 2 or kl in _WEAK_KEYWORDS:
                continue
            if kl in q_low:
                score += 0.50
                kw_hits += 1
            elif kl in ctx_low:
                score += 0.28
                kw_hits += 1

        if q_vec is not None and score < 0.8:
            blob = f'{stem} {" ".join(kws[:4])} {_short_clause(mean, 48)}'
            sim = float((q_vec * embed_text(blob)).sum())
            if sim >= 0.25:
                score += sim * 0.75

        if score < 0.45:
            continue
        freq_bonus = min(0.15, math.log1p(max(0, int(r['samples'] or 0))) * 0.04)
        scored.append((score + freq_bonus, {
            'id': int(r['id']),
            'surface': surf,
            'meaning': _short_clause(mean or scene, 46),
            'caution': _short_clause(caution, 34) if ('不' in caution or '别' in caution or '仅' in caution) else '',
        }))

    if not scored:
        return []
    scored.sort(key=lambda item: -item[0])

    selected: list[dict] = []
    used_chars = 0
    seen_stems: list[str] = []
    for _score, entry in scored:
        st = fold_surface(strip_slots(entry['surface']))
        if any(st == prev or difflib.SequenceMatcher(None, st, prev).ratio() >= 0.68 for prev in seen_stems):
            continue
        chunk = {k: v for k, v in (('surface', entry['surface']), ('meaning', entry['meaning']), ('caution', entry['caution'])) if v}
        cost = len(json.dumps(chunk, ensure_ascii=False, separators=(',', ':')))
        if selected and used_chars + cost > max_chars:
            continue
        selected.append(chunk)
        seen_stems.append(st)
        used_chars += cost
        if len(selected) >= max(1, int(limit)):
            break
    return selected
