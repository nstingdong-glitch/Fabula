"""Embedded SQLite vector search with optional sqlite-vec and NumPy fallback.

Works cleanly offline on Python 3.13 + NumPy with zero mandatory binary extensions,
while automatically enabling sqlite-vec ``vec0`` acceleration when ``sqlite_vec``
or a local ``vec0`` shared library is installed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

import jieba
import numpy as np

from .config import ROOT

VECTOR_DIM = 256
_EXT_DIR = ROOT / '.cache' / 'extensions'

# Compact local CJK concept/mood buckets so offline embeddings match close paraphrases.
_SYNONYM_GROUPS = (
    ('开心', '高兴', '快乐', '哈哈', '笑死', '撒花', '愉快', 'happy', 'lol'),
    ('难过', '伤心', '委屈', '哭', '难受', '流泪', 'emo', 'sad'),
    ('震惊', '惊讶', '离谱', '吓死', '惊呆', 'wc', '惊了', 'shock'),
    ('无语', '沉默', '懵', '啊这', '摊手', '发呆', 'blank'),
    ('摸鱼', '打工', '上班', '加班', '下班', '工位', '打工人'),
    ('困', '睡觉', '熬夜', '晚安', '早安', '困了', '睡了', '哈欠'),
    ('点赞', '认可', '厉害', '强', '收到', 'ok', '没问题', '赞'),
    ('偷看', '观察', '暗中观察', '盯', '吃瓜', '围观'),
    ('甜食', '甜点', '甜品', '蛋糕', '草莓', '奶茶', '咖啡', '巧克力', '糖果', '吃货'),
    ('猫', '猫咪', '猫猫', '小猫', '喵', 'cat'),
    ('狗', '狗狗', '小狗', '汪', 'dog'),
    ('编程', '代码', 'bug', '报错', '调试', 'github', 'python', '开源'),
    ('游戏', '开黑', '上分', '抽卡', '通关', '二次元', '番剧', '漫画'),
)
_CONCEPT_MAP = {}
for idx, group in enumerate(_SYNONYM_GROUPS):
    tag = f'__concept_{idx}'
    for term in group:
        _CONCEPT_MAP[term.casefold()] = tag

_LOADED_EXT_CACHE = {}


def pack_vector(vec) -> bytes:
    arr = np.asarray(vec, dtype='<f4').reshape(-1)
    return arr.tobytes()


def unpack_vector(blob: bytes) -> np.ndarray:
    if not blob:
        return np.zeros((0,), dtype=np.float32)
    return np.frombuffer(blob, dtype='<f4').astype(np.float32, copy=False)


def normalize_vector(vec) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return arr
    norm = float(np.linalg.norm(arr))
    if norm > 1e-8:
        arr = arr / norm
    return arr


def try_enable_sqlite_vec(db: sqlite3.Connection) -> dict:
    """Attempt to load sqlite-vec into ``db`` without raising on missing binary."""
    info = {'available': False, 'mode': 'sqlite-blob-numpy', 'detail': ''}
    if not hasattr(db, 'enable_load_extension'):
        info['detail'] = 'enable_load_extension_unsupported'
        return info
    try:
        db.enable_load_extension(True)
    except (sqlite3.Error, AttributeError) as exc:
        info['detail'] = f'enable_failed:{type(exc).__name__}'
        return info

    try:
        try:
            import sqlite_vec  # type: ignore
            sqlite_vec.load(db)
            version = db.execute('SELECT vec_version()').fetchone()[0]
            return {'available': True, 'mode': 'sqlite-vec', 'detail': str(version)}
        except ImportError:
            pass
        for candidate in ('vec0.dll', 'vec0.pyd', 'sqlite_vec.dll', 'vec0.so'):
            path = _EXT_DIR / candidate
            if path.is_file():
                try:
                    db.load_extension(str(path))
                    version = db.execute('SELECT vec_version()').fetchone()[0]
                    return {'available': True, 'mode': 'sqlite-vec', 'detail': str(version)}
                except sqlite3.Error as exc:
                    info['detail'] = f'{candidate}:{exc}'
    except (sqlite3.Error, OSError) as exc:
        info['detail'] = str(exc)[:120]
    finally:
        try:
            db.enable_load_extension(False)
        except sqlite3.Error:
            pass
    return info


def _hash_feature(feature: str, dim: int, weight: float, out: np.ndarray) -> None:
    digest = hashlib.blake2b(feature.encode('utf-8'), digest_size=8).digest()
    raw = int.from_bytes(digest, 'little')
    bucket = raw % dim
    sign = 1.0 if ((raw >> 31) & 1) == 0 else -1.0
    out[bucket] += weight * sign


def embed_text(text: str, *, dim: int = VECTOR_DIM) -> np.ndarray:
    """Build an L2-normalized dense vector for Chinese/English short texts."""
    vec = np.zeros((dim,), dtype=np.float32)
    clean = re.sub(r'\s+', ' ', str(text or '').strip())
    if not clean:
        return vec

    words = [w.strip().casefold() for w in jieba.cut_for_search(clean) if w.strip()]
    seen_concepts = set()
    for word in words:
        if len(word) == 1 and not ('\u4e00' <= word <= '\u9fff' or word.isalnum()):
            continue
        weight = 1.5 if len(word) >= 2 else 0.7
        _hash_feature('w:' + word, dim, weight, vec)
        concept = _CONCEPT_MAP.get(word)
        if concept and concept not in seen_concepts:
            seen_concepts.add(concept)
            _hash_feature(concept, dim, 1.8, vec)

    compact = re.sub(r'\s+', '', clean.casefold())
    # Character bigrams/trigrams preserve CJK substring & fuzzy phrase overlap.
    for n, weight in ((2, 0.8), (3, 0.55)):
        if len(compact) >= n:
            for i in range(len(compact) - n + 1):
                gram = compact[i:i + n]
                _hash_feature(f'g{n}:' + gram, dim, weight, vec)

    # Also catch compound concept substrings in continuous CJK sentences.
    for term, concept in _CONCEPT_MAP.items():
        if len(term) >= 2 and term in compact and concept not in seen_concepts:
            seen_concepts.add(concept)
            _hash_feature(concept, dim, 1.8, vec)

    return normalize_vector(vec)


def initialize(db: sqlite3.Connection) -> None:
    db.executescript('''
        CREATE TABLE IF NOT EXISTS vec_embeddings(
            namespace TEXT NOT NULL,
            item_id TEXT NOT NULL,
            scope_key TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL DEFAULT 'local-cjk-256',
            dim INTEGER NOT NULL DEFAULT 256,
            vec BLOB NOT NULL,
            preview TEXT NOT NULL DEFAULT '',
            updated REAL NOT NULL,
            PRIMARY KEY(namespace, item_id)
        );
        CREATE INDEX IF NOT EXISTS vec_emb_ns_scope ON vec_embeddings(namespace, scope_key, updated DESC);
    ''')


def _vec0_table(namespace: str) -> str:
    safe = re.sub(r'[^a-z0-9_]', '_', namespace.lower()).strip('_') or 'default'
    return f'vec0_{safe[:40]}'


class VectorIndex:
    """Scoped embedded vector index backed by SQLite + sqlite-vec / NumPy."""

    def __init__(self, db_or_store, namespace: str, *, dim: int = VECTOR_DIM):
        self._source = db_or_store
        self.namespace = str(namespace)
        self.dim = int(dim)
        self._vec_info = None
        with self._connect() as db:
            initialize(db)
            self._vec_info = try_enable_sqlite_vec(db)
            if self._vec_info.get('available'):
                self._ensure_vec0(db)

    @contextmanager
    def _connect(self):
        if isinstance(self._source, sqlite3.Connection):
            yield self._source
            return
        connect_fn = getattr(self._source, 'connect', None)
        if callable(connect_fn):
            with connect_fn() as db:
                yield db
            return
        path = Path(self._source)
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA synchronous=NORMAL')
            with db:
                yield db
        finally:
            db.close()

    def _ensure_vec0(self, db: sqlite3.Connection) -> bool:
        table = _vec0_table(self.namespace)
        try:
            db.execute(
                f'CREATE VIRTUAL TABLE IF NOT EXISTS {table} '
                f'USING vec0(embedding float[{self.dim}])'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS vec0_map('
                'namespace TEXT NOT NULL, item_id TEXT NOT NULL, rowid_ref INTEGER NOT NULL, '
                'PRIMARY KEY(namespace, item_id))'
            )
            return True
        except sqlite3.Error:
            return False

    def backend_status(self) -> dict:
        with self._connect() as db:
            initialize(db)
            count = db.execute(
                'SELECT count(*) FROM vec_embeddings WHERE namespace=?',
                (self.namespace,),
            ).fetchone()[0]
        info = dict(self._vec_info or {'available': False, 'mode': 'sqlite-blob-numpy', 'detail': ''})
        info.update(namespace=self.namespace, dim=self.dim, count=int(count))
        return info

    def upsert(
        self,
        item_id: str,
        text: str = '',
        *,
        scope_key: str = '',
        vector=None,
        model: str = 'local-cjk-256',
        preview: str = '',
        db: sqlite3.Connection | None = None,
    ) -> np.ndarray:
        vec = normalize_vector(vector) if vector is not None else embed_text(text, dim=self.dim)
        if vec.size != self.dim:
            raise ValueError(f'Vector dimension {vec.size} != {self.dim}')
        blob = pack_vector(vec)
        now = time.time()
        snippet = (preview or text or '')[:240]

        def _write(conn: sqlite3.Connection):
            initialize(conn)
            conn.execute(
                '''INSERT INTO vec_embeddings(namespace,item_id,scope_key,model,dim,vec,preview,updated)
                   VALUES(?,?,?,?,?,?,?,?)
                   ON CONFLICT(namespace,item_id) DO UPDATE SET
                     scope_key=excluded.scope_key,model=excluded.model,dim=excluded.dim,
                     vec=excluded.vec,preview=excluded.preview,updated=excluded.updated''',
                (self.namespace, str(item_id), str(scope_key), str(model), self.dim, blob, snippet, now),
            )
            if (self._vec_info or {}).get('available') and try_enable_sqlite_vec(conn).get('available'):
                self._sync_vec0_row(conn, str(item_id), blob)

        if db is not None:
            _write(db)
        else:
            with self._connect() as conn:
                _write(conn)
        return vec

    def _sync_vec0_row(self, conn: sqlite3.Connection, item_id: str, blob: bytes) -> None:
        table = _vec0_table(self.namespace)
        if not self._ensure_vec0(conn):
            return
        try:
            old = conn.execute(
                'SELECT rowid_ref FROM vec0_map WHERE namespace=? AND item_id=?',
                (self.namespace, item_id),
            ).fetchone()
            if old:
                conn.execute(f'DELETE FROM {table} WHERE rowid=?', (old[0],))
                conn.execute(f'INSERT INTO {table}(rowid, embedding) VALUES(?, ?)', (old[0], blob))
            else:
                cur = conn.execute(f'INSERT INTO {table}(embedding) VALUES(?)', (blob,))
                conn.execute(
                    'INSERT OR REPLACE INTO vec0_map(namespace, item_id, rowid_ref) VALUES(?,?,?)',
                    (self.namespace, item_id, cur.lastrowid),
                )
        except sqlite3.Error:
            pass

    def delete(self, item_id: str, *, db: sqlite3.Connection | None = None) -> None:
        def _del(conn: sqlite3.Connection):
            initialize(conn)
            conn.execute(
                'DELETE FROM vec_embeddings WHERE namespace=? AND item_id=?',
                (self.namespace, str(item_id)),
            )
            if (self._vec_info or {}).get('available') and try_enable_sqlite_vec(conn).get('available'):
                table = _vec0_table(self.namespace)
                try:
                    row = conn.execute(
                        'SELECT rowid_ref FROM vec0_map WHERE namespace=? AND item_id=?',
                        (self.namespace, str(item_id)),
                    ).fetchone()
                    if row:
                        conn.execute(f'DELETE FROM {table} WHERE rowid=?', (row[0],))
                        conn.execute(
                            'DELETE FROM vec0_map WHERE namespace=? AND item_id=?',
                            (self.namespace, str(item_id)),
                        )
                except sqlite3.Error:
                    pass

        if db is not None:
            _del(db)
        else:
            with self._connect() as conn:
                _del(conn)

    def search(
        self,
        query: str = '',
        *,
        query_vector=None,
        scope_key: str | None = None,
        item_ids: list[str] | tuple[str, ...] | None = None,
        top_k: int = 12,
        min_score: float = 0.08,
        model: str | None = None,
        db: sqlite3.Connection | None = None,
    ) -> list[dict]:
        qvec = normalize_vector(query_vector) if query_vector is not None else embed_text(query, dim=self.dim)
        if qvec.size != self.dim or float(np.linalg.norm(qvec)) <= 1e-8:
            return []

        clauses = ['namespace=?', 'dim=?']
        params: list = [self.namespace, self.dim]
        if scope_key is not None:
            clauses.append('scope_key=?')
            params.append(str(scope_key))
        if model is not None:
            clauses.append('model=?')
            params.append(str(model))
        if item_ids is not None:
            clean_ids = [str(x) for x in item_ids if x is not None]
            if not clean_ids:
                return []
            clauses.append('item_id IN (' + ','.join('?' for _ in clean_ids) + ')')
            params.extend(clean_ids)

        sql = (
            'SELECT item_id,scope_key,model,vec,preview,updated FROM vec_embeddings '
            f'WHERE {" AND ".join(clauses)} ORDER BY updated DESC LIMIT 5000'
        )
        if db is not None:
            rows = db.execute(sql, params).fetchall()
        else:
            with self._connect() as conn:
                initialize(conn)
                rows = conn.execute(sql, params).fetchall()

        if not rows:
            return []

        valid_rows = []
        vecs = []
        for row in rows:
            arr = unpack_vector(row['vec'])
            if arr.size == self.dim:
                valid_rows.append(row)
                vecs.append(arr)
        if not vecs:
            return []

        matrix = np.vstack(vecs)
        scores = matrix @ qvec
        k = max(1, min(int(top_k), len(valid_rows)))
        order = np.argsort(-scores)[:k]
        hits = []
        for idx in order:
            score = float(scores[int(idx)])
            if score < min_score:
                continue
            r = valid_rows[int(idx)]
            hits.append({
                'item_id': r['item_id'],
                'scope_key': r['scope_key'],
                'score': round(score, 4),
                'model': r['model'],
                'preview': r['preview'],
                'updated': r['updated'],
            })
        return hits
