"""Four-dimension persona tendency, its version and real behaviour mapping.

The dimensions are an incremental table beside the existing persona catalog;
the Markdown card and its snapshot semantics stay unchanged.  A dimension
value is only ever written by an explicit user confirmation, never by a model
or a background job.  One mapping function feeds prompt organisation, group
participation dice, reply style and tool willingness so the four labels cannot
drift apart from actual decisions.
"""
import hashlib
import json
import math
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .config import DATA

DIMENSIONS = ('warmth', 'exploration', 'empathy', 'orderliness')
LABELS = {
    'warmth': ('安静内敛', '热情外向'),
    'exploration': ('具体务实', '联想探索'),
    'empathy': ('分析推理', '情感关照'),
    'orderliness': ('计划有序', '即兴灵活'),
}
DEFAULT_VALUE = 50
LOCK = threading.RLock()


class PersonalityError(ValueError):
    def __init__(self, message, *, status=400, code='invalid_request', **extra):
        super().__init__(message)
        self.status, self.code, self.extra = status, code, extra


def _number(value, name):
    if type(value) is not int or not 0 <= value <= 100:
        raise PersonalityError(f'{name} 必须是 0—100 的整数。')
    return value


def normalize(dimensions):
    """Accept only complete integer dimensions; missing keys mean neutral 50."""
    if not isinstance(dimensions, dict) or set(dimensions) - set(DIMENSIONS):
        raise PersonalityError('人格四维字段无效。')
    return {name: _number(dimensions.get(name, DEFAULT_VALUE), name) for name in DIMENSIONS}


def _clamp(value, low, high):
    return max(low, min(high, value))


def _unit(value):
    return (value - DEFAULT_VALUE) / 50.0


def explain(dimensions):
    dimensions = normalize(dimensions)
    result = []
    for name in DIMENSIONS:
        value = dimensions[name]
        low, high = LABELS[name]
        if value == DEFAULT_VALUE:
            text = f'{name} 中性（{low}—{high}）'
        elif value < DEFAULT_VALUE:
            text = f'{name} 偏{low}（{value}/100）'
        else:
            text = f'{name} 偏{high}（{value}/100）'
        result.append(dict(key=name, value=value, low=low, high=high, text=text))
    return result


def mapping(dimensions):
    """One deterministic mapping from dimensions to every behaviour surface."""
    dims = normalize(dimensions)
    w, e = _unit(dims['warmth']), _unit(dims['exploration'])
    m, o = _unit(dims['empathy']), _unit(dims['orderliness'])
    participation = dict(
        join=round(_clamp(1 + .50 * w + .20 * e, .5, 1.5), 3),
        topic=round(_clamp(1 + .40 * w + .50 * e, .5, 1.5), 3),
        silence=round(_clamp(1 - .35 * w - .15 * o, .5, 1.5), 3),
    )
    raw_style = dict(
        normal=.45,
        warm=.20 * (1 + .50 * m),
        joke=.15 * (1 + .50 * e),
        serious=.10 * (1 + .40 * o),
        sticker=.10 * (1 + .20 * w),
    )
    total = sum(raw_style.values())
    reply_style = {key: round(value / total, 4) for key, value in raw_style.items()}
    tool_willingness = round(_clamp(.50 + .25 * o + .15 * e, 0, 1), 3)
    # The four labels only help a model when they name concrete speech choices.
    # These are tendencies, not hard rules, and never touch permissions or facts.
    voice = dict(
        sentence=('句子更短，少主动展开' if w < 0 else '可以多说几句，但一句能说清就一句'),
        particles=('少用语气词，不句句带语气' if w <= 0 else '可少量语气词，但不句句带'),
        initiative=('多听少说，先接点名和正在与你的来回' if w < 0 else '愿意主动接话，但不抢话'),
        comfort=('先接对方的具体情绪，再给判断' if m > 0 else '先给判断，再补一句人情' if m < 0 else '分析与关照并重'),
        tangent=('先答眼前，少发散' if e < 0 else '可以联想一句，但别跑题'),
        structure=('顺着当下说，不列条目' if o > 0 else '有先后但不写成报告'),
        sticker=('合适时可用表情代替一句' if w > 0 else '表情少用，优先把话说清'),
    )
    voice_text = '；'.join(voice[key] for key in ('sentence', 'particles', 'initiative', 'comfort', 'tangent', 'structure'))
    prompt = [
        '语气%s；' % ('安静克制、少主动抢话' if w < 0 else '热情外向、愿意接话' if w > 0 else '中性自然'),
        '表达%s；' % ('具体务实、少发散' if e < 0 else '联想探索、可适度发散' if e > 0 else '具体与联想均衡'),
        '判断%s；' % ('以分析推理为主' if m < 0 else '以情感关照为主' if m > 0 else '分析与关照并重'),
        '节奏%s；' % ('偏计划有序' if o < 0 else '偏即兴灵活' if o > 0 else '计划与即兴兼顾'),
        '说话时：%s。' % voice_text,
    ]
    return dict(
        dimensions=dims, participation=participation, reply_style=reply_style,
        tool_willingness=tool_willingness, voice=voice, voice_text=voice_text, prompt=prompt,
        guards=dict(direct_commands=True, permission_questions=True, reliable=True),
        note='明确命令与权限询问进入可靠回应，不被随机沉默丢弃；永久滑块只能由用户显式确认修改。',
    )


def directive(dimensions):
    return ''.join(mapping(dimensions)['prompt'])


def dump_snapshot(value):
    """Single canonical serialisation so snapshot identity cannot drift."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _round_id(value, dims):
    return hashlib.sha256(dump_snapshot([
        str(value.get('persona_id') or ''), int(value.get('version') or 0),
        str(value.get('source') or ''), dims]).encode('utf-8')).hexdigest()[:16]


def _public_snapshot(value):
    """Add every derived surface once; fixed_missing is the only unavailable source."""
    dims = normalize(value.get('dimensions') or {})
    profile = mapping(dims)
    result = dict(value)
    result.update(dimensions=dims, mapping=profile, directive=''.join(profile['prompt']),
                  round_id=_round_id(value, dims), next_round=True,
                  available=value.get('snapshot_available',
                                      value.get('source') != 'fixed_missing'))
    return result


def _neutral_snapshot(persona_id='', *, note=''):
    dims = {name: DEFAULT_VALUE for name in DIMENSIONS}
    profile = mapping(dims)
    return dict(persona_id=str(persona_id or ''), version=0, source='unavailable', dimensions=dims,
                mapping=profile, directive=''.join(profile['prompt']), next_round=True,
                available=False,
                round_id=_round_id(dict(persona_id=persona_id, version=0, source='unavailable'), dims),
                note=note or '人格快照存储不可用；本轮按中性四维工作，权限、预算与停止规则不受影响。')


def preview(dimensions, *, scene='group_question', seed='fixed'):
    """Same mapping, fixed seed, no model and no budget."""
    dims = normalize(dimensions)
    profile = mapping(dims)
    digest = hashlib.sha256((str(seed) + '|' + str(scene)).encode('utf-8')).digest()
    roll = int.from_bytes(digest[:4], 'big') / 0xFFFFFFFF
    style_roll = int.from_bytes(digest[4:8], 'big') / 0xFFFFFFFF
    weight = profile['participation']
    probability = _clamp(.30 * weight['join'] + .20 * weight['topic'] - .10 * (weight['silence'] - 1), .05, .95)
    decision = 'reply' if roll <= probability else 'silent'
    cumulative, style = 0.0, 'normal'
    for name, value in profile['reply_style'].items():
        cumulative += value
        style = name
        if style_roll <= cumulative:
            break
    factors = explain(dims)
    factors.append(dict(key='tool', value=profile['tool_willingness'],
                        text='工具意愿 %.2f（受计划性与探索度影响）' % profile['tool_willingness']))
    return dict(decision=decision, probability=round(probability, 4), roll=round(roll, 4),
                style=style, tool_willingness=profile['tool_willingness'], factors=factors,
                scene=str(scene), seed=str(seed), model_calls=0)


class PersonalityAdmin:
    def __init__(self, db_path=None, *, clock=time.time):
        self.db_path = Path(db_path or DATA / 'admin.sqlite3')
        self.clock = clock
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS personality_dimensions(
                    persona_id TEXT PRIMARY KEY, warmth INTEGER NOT NULL DEFAULT 50,
                    exploration INTEGER NOT NULL DEFAULT 50, empathy INTEGER NOT NULL DEFAULT 50,
                    orderliness INTEGER NOT NULL DEFAULT 50, version INTEGER NOT NULL DEFAULT 1,
                    updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS personality_default(
                    id INTEGER PRIMARY KEY CHECK(id=1), persona_id TEXT NOT NULL DEFAULT '',
                    updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS personality_sessions(
                    session_id TEXT PRIMARY KEY, persona_id TEXT NOT NULL,
                    version INTEGER NOT NULL, pinned INTEGER NOT NULL, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS personality_dimension_versions(
                    persona_id TEXT NOT NULL, version INTEGER NOT NULL,
                    warmth INTEGER NOT NULL, exploration INTEGER NOT NULL,
                    empathy INTEGER NOT NULL, orderliness INTEGER NOT NULL,
                    created REAL NOT NULL, PRIMARY KEY(persona_id,version));
                CREATE TABLE IF NOT EXISTS personality_rounds(
                    session_id TEXT PRIMARY KEY, page_key TEXT NOT NULL,
                    persona_id TEXT NOT NULL, snapshot TEXT NOT NULL, updated REAL NOT NULL);
            ''')
            # A pre-upgrade database has only the live row. Capturing that head
            # once keeps the current version readable; overwritten older
            # versions are reported as unavailable instead of being invented.
            for row in db.execute('SELECT * FROM personality_dimensions').fetchall():
                db.execute('''INSERT OR IGNORE INTO personality_dimension_versions(persona_id,version,
                              warmth,exploration,empathy,orderliness,created) VALUES(?,?,?,?,?,?,?)''',
                           (row['persona_id'], int(row['version']), int(row['warmth']),
                            int(row['exploration']), int(row['empathy']), int(row['orderliness']),
                            float(row['updated'])))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def _row(self, db, persona_id):
        return db.execute('SELECT * FROM personality_dimensions WHERE persona_id=?',
                          (persona_id,)).fetchone()

    def default_persona_id(self):
        with self.connect() as db:
            row = db.execute('SELECT persona_id FROM personality_default WHERE id=1').fetchone()
        return row['persona_id'] if row and row['persona_id'] else ''

    def get(self, persona_id):
        persona_id = str(persona_id or '').strip()
        if not persona_id:
            raise PersonalityError('请提供人格 ID。')
        with self.connect() as db:
            row = self._row(db, persona_id)
        if row:
            dims = {name: int(row[name]) for name in DIMENSIONS}
            version, source = int(row['version']), 'saved'
        else:
            dims, version, source = {name: DEFAULT_VALUE for name in DIMENSIONS}, 0, 'default'
        return dict(persona_id=persona_id, dimensions=dims, version=version, source=source,
                    default_persona_id=self.default_persona_id(),
                    mapping=mapping(dims), explain=explain(dims), sessions=self.sessions_for(persona_id),
                    labels={name: dict(low=LABELS[name][0], high=LABELS[name][1]) for name in DIMENSIONS},
                    note='旧数据没有四维时取 50，旧 traits 与人格卡内容不被反推或覆盖。')

    def save(self, persona_id, body):
        persona_id = str(persona_id or '').strip()
        if not persona_id:
            raise PersonalityError('请提供人格 ID。')
        if (not isinstance(body, dict) or set(body) - {'dimensions', 'base_version', 'confirm', 'note'}
                or body.get('confirm') is not True):
            raise PersonalityError('保存四维需要 dimensions、base_version 和 confirm=true。')
        dims = normalize(body.get('dimensions'))
        note = body.get('note', '')
        if note is not None and (not isinstance(note, str) or len(note) > 500):
            raise PersonalityError('修改说明需要文本，且不能超过 500 字。')
        with LOCK, self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._row(db, persona_id)
            current = int(row['version']) if row else 0
            if body.get('base_version') != current:
                raise PersonalityError('人格四维已被其他操作修改，请刷新后重试。', status=409,
                                       code='personality_conflict', current_version=current)
            version = current + 1
            now = self.clock()
            db.execute('''INSERT INTO personality_dimensions(persona_id,warmth,exploration,empathy,orderliness,version,updated)
                          VALUES(?,?,?,?,?,?,?) ON CONFLICT(persona_id) DO UPDATE SET
                          warmth=excluded.warmth,exploration=excluded.exploration,empathy=excluded.empathy,
                          orderliness=excluded.orderliness,version=excluded.version,updated=excluded.updated''',
                       (persona_id, dims['warmth'], dims['exploration'], dims['empathy'],
                        dims['orderliness'], version, now))
            # Each saved version keeps its own immutable four values. Fixed
            # sessions read this row, never the live head.
            db.execute('''INSERT OR IGNORE INTO personality_dimension_versions(persona_id,version,
                          warmth,exploration,empathy,orderliness,created) VALUES(?,?,?,?,?,?,?)''',
                       (persona_id, version, dims['warmth'], dims['exploration'],
                        dims['empathy'], dims['orderliness'], now))
        result = self.get(persona_id)
        result['note'] = '已保存；跟随默认的请求从下一轮使用新版本，在途轮次保持旧快照。'
        result['saved_note'] = note or ''
        return result

    def set_default(self, persona_id):
        persona_id = str(persona_id or '').strip()
        if not persona_id:
            raise PersonalityError('请提供默认人格 ID。')
        with LOCK, self.connect() as db:
            db.execute('INSERT INTO personality_default(id,persona_id,updated) VALUES(1,?,?) '
                       'ON CONFLICT(id) DO UPDATE SET persona_id=excluded.persona_id,updated=excluded.updated',
                       (persona_id, self.clock()))
        return dict(default_persona_id=persona_id,
                    note='只改变新会话默认来源；显式固定绑定与运行中快照保持不变。')

    def clear_default(self):
        with LOCK, self.connect() as db:
            db.execute('UPDATE personality_default SET persona_id=?,updated=? WHERE id=1',
                       ('', self.clock()))
        return dict(default_persona_id='', note='已清除实例默认人格来源。')

    def _version_exists(self, db, persona_id, version):
        table = db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='persona_versions'").fetchone()
        if not table:
            return isinstance(version, int) and version >= 1
        return db.execute('SELECT 1 FROM persona_versions WHERE persona_id=? AND version=?',
                          (persona_id, version)).fetchone() is not None

    def _snapshot_row(self, db, persona_id, version):
        return db.execute('SELECT * FROM personality_dimension_versions WHERE persona_id=? AND version=?',
                          (persona_id, version)).fetchone()

    def _ensure_version_snapshot(self, db, persona_id, version, now, *, code='personality_snapshot_missing'):
        """Bind-time capture: only the live head can be copied verbatim."""
        row = self._snapshot_row(db, persona_id, version)
        if row:
            return True
        live = self._row(db, persona_id)
        if live and int(live['version']) == version:
            db.execute('''INSERT OR IGNORE INTO personality_dimension_versions(persona_id,version,
                          warmth,exploration,empathy,orderliness,created) VALUES(?,?,?,?,?,?,?)''',
                       (persona_id, version, int(live['warmth']), int(live['exploration']),
                        int(live['empathy']), int(live['orderliness']), now))
            return True
        raise PersonalityError('该版本的不可变四维快照不存在，无法固定到它；请重新保存一次后再固定。',
                               status=409, code=code, available=False)

    def bind(self, session_id, body):
        session_id = str(session_id or '').strip()
        if not session_id:
            raise PersonalityError('请提供会话 ID。')
        if not isinstance(body, dict) or body.get('confirm') is not True:
            raise PersonalityError('切换人格绑定需要 confirm=true。')
        mode = body.get('mode')
        if mode == 'default':
            with LOCK, self.connect() as db:
                db.execute('DELETE FROM personality_sessions WHERE session_id=?', (session_id,))
            return dict(session_id=session_id, mode='default', persona_id=self.default_persona_id(),
                        note='该会话跟随实例默认人格；下一轮起生效。')
        if mode != 'fixed':
            raise PersonalityError('mode 只能是 default 或 fixed。')
        persona_id = str(body.get('persona_id') or '').strip()
        version = body.get('version')
        if not persona_id or type(version) is not int or version < 1:
            raise PersonalityError('固定绑定需要 persona_id 和正整数 version。')
        with LOCK, self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not self._version_exists(db, persona_id, version):
                raise PersonalityError('指定的固定人格版本不存在。', status=409,
                                       code='personality_version_missing')
            self._ensure_version_snapshot(db, persona_id, version, self.clock())
            db.execute('''INSERT INTO personality_sessions(session_id,persona_id,version,pinned,updated)
                          VALUES(?,?,?,1,?) ON CONFLICT(session_id) DO UPDATE SET
                          persona_id=excluded.persona_id,version=excluded.version,pinned=1,updated=excluded.updated''',
                       (session_id, persona_id, version, self.clock()))
        return dict(session_id=session_id, mode='fixed', persona_id=persona_id, version=version,
                    note='该会话固定使用所选版本；实例默认与主题切换不改变它。')

    def sessions_for(self, persona_id):
        with self.connect() as db:
            rows = db.execute('SELECT * FROM personality_sessions WHERE persona_id=? ORDER BY updated DESC',
                              (persona_id,)).fetchall()
        return [dict(session_id=row['session_id'], persona_id=row['persona_id'],
                     version=int(row['version']), mode='fixed') for row in rows]

    def effective(self, persona_id=None, session_id=None):
        if session_id:
            with self.connect() as db:
                bound = db.execute('SELECT * FROM personality_sessions WHERE session_id=?',
                                   (session_id,)).fetchone()
            if bound:
                return self._effective_fixed(bound['persona_id'], int(bound['version']), session_id)
        persona_id = str(persona_id or self.default_persona_id() or '').strip()
        if not persona_id:
            return dict(persona_id='', version=0, dimensions={name: DEFAULT_VALUE for name in DIMENSIONS},
                        source='unset', next_round=True,
                        note='尚未设置默认人格；四维取中性值，不影响已固定会话。')
        card = self.get(persona_id)
        return dict(persona_id=persona_id, version=card['version'], dimensions=card['dimensions'],
                    source=card['source'], next_round=True,
                    note='轮次开始时取此快照；在途轮次不切换。')

    def _effective_fixed(self, persona_id, version, session_id):
        with self.connect() as db:
            snap = self._snapshot_row(db, persona_id, version)
            live = self._row(db, persona_id)
        if snap:
            dims = {name: int(snap[name]) for name in DIMENSIONS}
            return dict(persona_id=persona_id, version=version, dimensions=dims, source='fixed',
                        session_id=session_id, next_round=True, snapshot_available=True,
                        note='固定会话只读该版本的不可变四维快照；实例默认与后续保存不影响它。')
        if live and int(live['version']) == version:
            # Upgrade compatibility: the live head still is that version, so
            # its values are the only faithful copy left. No older overwritten
            # version is ever reconstructed.
            dims = {name: int(live[name]) for name in DIMENSIONS}
            return dict(persona_id=persona_id, version=version, dimensions=dims, source='fixed_legacy',
                        session_id=session_id, next_round=True, snapshot_available=True,
                        note='该固定版本仅有升级时捕获的当前值；历史未保存的旧版本不会被伪造。')
        dims = {name: DEFAULT_VALUE for name in DIMENSIONS}
        return dict(persona_id=persona_id, version=version, dimensions=dims, source='fixed_missing',
                    session_id=session_id, next_round=True, snapshot_available=False,
                    note='该版本的不可变四维快照已缺失；本轮按中性值工作并标记不可用，未伪造历史。')

    def round(self, persona_id=None, *, session_id=None, page_key=''):
        """Reuse one immutable snapshot per (session, page); only the current round is kept."""
        session_id = str(session_id or '').strip()
        page_key = str(page_key or '').strip()
        if len(session_id) > 160 or len(page_key) > 120:
            raise PersonalityError('轮次快照键过长。', code='round_key_too_long')
        if not session_id or not page_key:
            return self.snapshot_for(persona_id, session_id=session_id or None)
        with self.connect() as db:
            row = db.execute('SELECT * FROM personality_rounds WHERE session_id=?',
                             (session_id,)).fetchone()
        cached = self._cached_round(row, page_key)
        if cached is not None:
            return cached
        snapshot = self.snapshot_for(persona_id, session_id=session_id)
        with LOCK, self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM personality_rounds WHERE session_id=?',
                             (session_id,)).fetchone()
            cached = self._cached_round(row, page_key)
            if cached is not None:
                return cached
            db.execute('''INSERT INTO personality_rounds(session_id,page_key,persona_id,snapshot,updated)
                          VALUES(?,?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET
                          page_key=excluded.page_key,persona_id=excluded.persona_id,
                          snapshot=excluded.snapshot,updated=excluded.updated''',
                       (session_id, page_key, snapshot.get('persona_id', ''),
                        dump_snapshot(snapshot), self.clock()))
        return snapshot

    @staticmethod
    def _cached_round(row, page_key):
        if not row or row['page_key'] != page_key:
            return None
        try:
            value = json.loads(row['snapshot'])
        except (ValueError, TypeError):
            return None
        return value if isinstance(value, dict) and value.get('mapping') else None

    def snapshot_for(self, persona_id=None, session_id=None):
        """One immutable round snapshot: dimensions and every derived surface."""
        return _public_snapshot(self.effective(persona_id, session_id=session_id))


_instances = {}
_instances_lock = threading.Lock()


def admin(db_path=None):
    """One instance per database file so call sites cannot drift apart."""
    path = str(Path(db_path) if db_path is not None else DATA / 'admin.sqlite3')
    with _instances_lock:
        instance = _instances.get(path)
        if instance is None:
            instance = _instances[path] = PersonalityAdmin(path)
        return instance


def round_snapshot(persona_id=None, *, session_id=None, page_key='', db_path=None):
    """The only round-level entry: one snapshot per page, never a live re-read."""
    try:
        store = admin(db_path)
        if session_id and page_key:
            return store.round(persona_id, session_id=session_id, page_key=page_key)
        return store.snapshot_for(persona_id, session_id=session_id)
    except (sqlite3.Error, OSError, PersonalityError):
        return _neutral_snapshot(persona_id)


def mapping_for(persona_id, *, session_id=None, db_path=None):
    """Behaviour bias for call sites; neutral mapping on any storage error."""
    try:
        return round_snapshot(persona_id, session_id=session_id, db_path=db_path)['mapping']
    except (sqlite3.Error, OSError, PersonalityError, KeyError, TypeError):
        return mapping({name: DEFAULT_VALUE for name in DIMENSIONS})


def effective_for(persona_id, *, session_id=None, page_key='', db_path=None):
    """Prompt-facing snapshot: the same dimensions the bias is computed from."""
    value = round_snapshot(persona_id, session_id=session_id, page_key=page_key, db_path=db_path)
    return dict(persona_id=value.get('persona_id', ''), version=value.get('version', 0),
                source=value.get('source', 'unset'), dimensions=value['dimensions'],
                directive=value['directive'], round_id=value['round_id'],
                available=value.get('available', True), next_round=True,
                note=value.get('note', '四维由用户确认保存；本轮开始时的快照，不随在途消息变化。'))
