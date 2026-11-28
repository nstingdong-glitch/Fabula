"""Perceptual image hashing (pHash/dHash), deduplication & Chinese-CLIP matching.

Provides:
- Pure Pillow + NumPy 64-bit pHash (32x32 DCT-II) and dHash (9x8 gradient),
  delegating to ``imagehash`` automatically when that optional package exists.
- ``ChineseClipEngine`` via bundled ``onnxruntime`` when ONNX weights are placed
  under ``.cache/clip-models/`` (``vision.onnx`` + ``text.onnx`` + ``vocab.txt``),
  with a deterministic offline multimodal hybrid fallback (metadata + OCR +
  vector similarity + color mood) when external CLIP weights are absent.
"""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from .config import ROOT
from .vector_store import VectorIndex, embed_text, normalize_vector, pack_vector, unpack_vector

CLIP_CACHE_DIR = ROOT / '.cache' / 'clip-models'

# Precompute orthogonal 32x32 DCT-II transform matrix for pHash.
_DCT_N = 32
_K = np.arange(_DCT_N, dtype=np.float32)[:, None]
_N = np.arange(_DCT_N, dtype=np.float32)[None, :]
_DCT_MATRIX = np.cos(np.pi * (2.0 * _N + 1.0) * _K / (2.0 * _DCT_N)).astype(np.float32)
_DCT_MATRIX[0, :] *= 1.0 / np.sqrt(float(_DCT_N))
_DCT_MATRIX[1:, :] *= np.sqrt(2.0 / float(_DCT_N))


def _bits_to_hex(bits: np.ndarray) -> str:
    flat = [1 if bool(v) else 0 for v in bits.reshape(-1)[:64]]
    value = 0
    for b in flat:
        value = (value << 1) | b
    return f'{value:016x}'


def hamming_distance(hex_a: str, hex_b: str) -> int:
    """Bit-level Hamming distance between two 64-bit hex perceptual hashes."""
    if not hex_a or not hex_b:
        return 64
    try:
        diff = int(hex_a, 16) ^ int(hex_b, 16)
        return diff.bit_count()
    except ValueError:
        return 64


def compute_hashes(raw: bytes) -> dict:
    """Compute pHash, dHash, dimensions, frame count and lightweight color mood."""
    with Image.open(io.BytesIO(raw)) as img:
        frames = int(getattr(img, 'n_frames', 1) or 1)
        width, height = img.size
        base = ImageOps.exif_transpose(img.convert('RGB'))

    phash_hex = ''
    dhash_hex = ''
    try:
        import imagehash  # type: ignore
        phash_hex = str(imagehash.phash(base))
        dhash_hex = str(imagehash.dhash(base))
    except ImportError:
        gray32 = np.asarray(base.resize((32, 32), Image.Resampling.BILINEAR).convert('L'), dtype=np.float32)
        dct = _DCT_MATRIX @ gray32 @ _DCT_MATRIX.T
        low_freq = dct[:8, :8]
        # Exclude DC coefficient (0,0) when taking median, matching imagehash.phash.
        ac = np.concatenate([low_freq.reshape(-1)[1:]])
        med = float(np.median(ac))
        phash_hex = _bits_to_hex(low_freq > med)

        gray9x8 = np.asarray(base.resize((9, 8), Image.Resampling.BILINEAR).convert('L'), dtype=np.float32)
        diff = gray9x8[:, 1:] > gray9x8[:, :-1]
        dhash_hex = _bits_to_hex(diff)

    # Compact 16-bin RGB + brightness signature for visual variety scoring.
    small = np.asarray(base.resize((16, 16), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
    means = small.mean(axis=(0, 1))
    stds = small.std(axis=(0, 1))
    color_sig = json.dumps([round(float(x), 3) for x in (*means, *stds)], separators=(',', ':'))
    return {
        'phash': phash_hex,
        'dhash': dhash_hex,
        'width': int(width),
        'height': int(height),
        'frames': frames,
        'color_sig': color_sig,
    }


def is_sticker_like_dimensions(width: int, height: int, frames: int = 1) -> tuple[bool, str]:
    """Filter out obvious long screenshots / HD photos during auto-steal observation."""
    if width <= 0 or height <= 0:
        return False, 'invalid_dimensions'
    if frames > 1:
        return True, 'animated'
    area = width * height
    ratio = max(width, height) / max(1, min(width, height))
    if ratio >= 2.2 or (max(width, height) > 520 and ratio >= 1.35):
        return False, 'extreme_aspect_ratio'
    if area >= 520_000 or max(width, height) > 720:
        return False, 'large_screenshot_or_photo'
    return True, 'compact_image'


class ChineseClipEngine:
    """Optional OFA-Sys/Chinese-CLIP ONNX runtime wrapper with graceful fallback."""

    MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32).reshape(1, 3, 1, 1)
    STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32).reshape(1, 3, 1, 1)

    def __init__(self, model_dir: Path = CLIP_CACHE_DIR):
        self.model_dir = Path(model_dir)
        self._lock = threading.Lock()
        self._loaded = False
        self._vision = None
        self._text = None
        self._vocab = None
        self._dim = 512
        self._image_size = 224
        self._error = ''

    def status(self) -> dict:
        vision_path = self.model_dir / 'vision.onnx'
        text_path = self.model_dir / 'text.onnx'
        vocab_path = self.model_dir / 'vocab.txt'
        has_weights = vision_path.is_file() and text_path.is_file() and vocab_path.is_file()
        try:
            import onnxruntime  # noqa: F401
            has_ort = True
        except ImportError:
            has_ort = False
        return {
            'onnxruntime': has_ort,
            'weights_present': has_weights,
            'active_backend': 'chinese-clip-onnx' if (has_ort and has_weights and not self._error) else 'hybrid-local-semantic',
            'model_dir': str(self.model_dir),
            'dim': self._dim if (has_ort and has_weights) else 256,
            'error': self._error,
        }

    def _ensure_loaded(self) -> bool:
        if self._loaded:
            return self._vision is not None and self._text is not None
        with self._lock:
            if self._loaded:
                return self._vision is not None and self._text is not None
            self._loaded = True
            vision_path = self.model_dir / 'vision.onnx'
            text_path = self.model_dir / 'text.onnx'
            vocab_path = self.model_dir / 'vocab.txt'
            if not (vision_path.is_file() and text_path.is_file() and vocab_path.is_file()):
                return False
            try:
                import onnxruntime as ort  # type: ignore
                opts = ort.SessionOptions()
                opts.inter_op_num_threads = 1
                opts.intra_op_num_threads = 2
                providers = ['CPUExecutionProvider']
                self._vision = ort.InferenceSession(str(vision_path), opts, providers=providers)
                self._text = ort.InferenceSession(str(text_path), opts, providers=providers)
                vocab = {}
                for idx, line in enumerate(vocab_path.read_text('utf-8', errors='ignore').splitlines()):
                    tok = line.strip()
                    if tok:
                        vocab[tok] = idx
                self._vocab = vocab
                out_shape = self._vision.get_outputs()[0].shape
                if out_shape and isinstance(out_shape[-1], int) and out_shape[-1] > 0:
                    self._dim = int(out_shape[-1])
                in_shape = self._vision.get_inputs()[0].shape
                if in_shape and len(in_shape) == 4 and isinstance(in_shape[2], int) and in_shape[2] > 0:
                    self._image_size = int(in_shape[2])
                return True
            except Exception as exc:
                self._error = f'{type(exc).__name__}: {exc}'[:160]
                self._vision = None
                self._text = None
                return False

    def encode_image(self, raw: bytes) -> tuple[np.ndarray | None, str]:
        if not self._ensure_loaded():
            return None, 'hybrid-local-semantic'
        try:
            with Image.open(io.BytesIO(raw)) as img:
                rgb = ImageOps.exif_transpose(img.convert('RGB')).resize(
                    (self._image_size, self._image_size), Image.Resampling.BICUBIC
                )
            arr = (np.asarray(rgb, dtype=np.float32) / 255.0).transpose(2, 0, 1)[None, ...]
            tensor = (arr - self.MEAN) / self.STD
            in_name = self._vision.get_inputs()[0].name
            vec = self._vision.run(None, {in_name: tensor.astype(np.float32)})[0][0]
            return normalize_vector(vec), 'chinese-clip-onnx'
        except Exception as exc:
            self._error = f'{type(exc).__name__}: {exc}'[:160]
            return None, 'hybrid-local-semantic'

    def encode_text(self, text: str, *, context_len: int = 52) -> tuple[np.ndarray, str]:
        if self._ensure_loaded() and self._vocab is not None:
            try:
                cls_id = self._vocab.get('[CLS]', 101)
                sep_id = self._vocab.get('[SEP]', 102)
                unk_id = self._vocab.get('[UNK]', 100)
                ids = [cls_id]
                for ch in str(text or '').strip().lower():
                    if not ch.strip():
                        continue
                    ids.append(self._vocab.get(ch, unk_id))
                    if len(ids) >= context_len - 1:
                        break
                ids.append(sep_id)
                while len(ids) < context_len:
                    ids.append(0)
                arr = np.asarray([ids], dtype=np.int64)
                in_name = self._text.get_inputs()[0].name
                vec = self._text.run(None, {in_name: arr})[0][0]
                return normalize_vector(vec), 'chinese-clip-onnx'
            except Exception as exc:
                self._error = f'{type(exc).__name__}: {exc}'[:160]
        return embed_text(text), 'hybrid-local-semantic'


_DEFAULT_CLIP = ChineseClipEngine()


def get_clip_engine() -> ChineseClipEngine:
    return _DEFAULT_CLIP


def initialize_sticker_vision(db: sqlite3.Connection) -> None:
    db.executescript('''
        CREATE TABLE IF NOT EXISTS sticker_visual_index(
            digest TEXT PRIMARY KEY,
            phash TEXT NOT NULL DEFAULT '',
            dhash TEXT NOT NULL DEFAULT '',
            width INTEGER NOT NULL DEFAULT 0,
            height INTEGER NOT NULL DEFAULT 0,
            frames INTEGER NOT NULL DEFAULT 1,
            color_sig TEXT NOT NULL DEFAULT '[]',
            ocr_text TEXT NOT NULL DEFAULT '',
            clip_model TEXT NOT NULL DEFAULT '',
            clip_vec BLOB,
            updated REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS sticker_visual_phash ON sticker_visual_index(phash);
    ''')
    from .vector_store import initialize as initialize_vector_store
    initialize_vector_store(db)


def index_sticker_bytes(
    access,
    digest: str,
    raw: bytes,
    *,
    semantic_text: str = '',
    ocr_text: str = '',
    clip_engine: ChineseClipEngine | None = None,
    db: sqlite3.Connection | None = None,
) -> dict:
    """Compute perceptual hash & semantic/CLIP embedding for a sticker digest."""
    hashes = compute_hashes(raw)
    engine = clip_engine or _DEFAULT_CLIP
    clip_vec, clip_model = engine.encode_image(raw)
    clip_blob = pack_vector(clip_vec) if clip_vec is not None else b''
    now = time.time()

    def _write(conn: sqlite3.Connection):
        initialize_sticker_vision(conn)
        conn.execute(
            '''INSERT INTO sticker_visual_index(
                 digest,phash,dhash,width,height,frames,color_sig,ocr_text,clip_model,clip_vec,updated)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(digest) DO UPDATE SET
                 phash=excluded.phash,dhash=excluded.dhash,width=excluded.width,
                 height=excluded.height,frames=excluded.frames,color_sig=excluded.color_sig,
                 ocr_text=CASE WHEN excluded.ocr_text<>'' THEN excluded.ocr_text ELSE sticker_visual_index.ocr_text END,
                 clip_model=CASE WHEN excluded.clip_model<>'' THEN excluded.clip_model ELSE sticker_visual_index.clip_model END,
                 clip_vec=CASE WHEN length(excluded.clip_vec)>0 THEN excluded.clip_vec ELSE sticker_visual_index.clip_vec END,
                 updated=excluded.updated''',
            (
                digest,
                hashes['phash'],
                hashes['dhash'],
                hashes['width'],
                hashes['height'],
                hashes['frames'],
                hashes['color_sig'],
                str(ocr_text or '')[:300],
                clip_model if clip_vec is not None else '',
                clip_blob,
                now,
            ),
        )
        if semantic_text or ocr_text:
            combined = ' '.join(x for x in (semantic_text, ocr_text) if x).strip()
            VectorIndex(conn, 'stickers').upsert(digest, combined, db=conn)

    if db is not None:
        _write(db)
    else:
        with access.connect() as conn:
            _write(conn)
    return {**hashes, 'clip_model': clip_model if clip_vec is not None else 'local-cjk-256'}


def update_sticker_semantic_vector(access, digest: str, semantic: dict, *, filename: str = '', db: sqlite3.Connection | None = None) -> None:
    tags = ' '.join(str(t) for t in (semantic.get('tags') or []) if t)
    combined = ' | '.join(
        str(x).strip()
        for x in (
            semantic.get('description', ''),
            semantic.get('emotion', ''),
            tags,
            semantic.get('usage', ''),
            filename,
        )
        if str(x or '').strip()
    )
    if not combined:
        return
    if db is not None:
        VectorIndex(db, 'stickers').upsert(digest, combined, db=db)
    else:
        VectorIndex(access, 'stickers').upsert(digest, combined)


def find_near_duplicates(access, target_phash: str, *, max_distance: int = 5, exclude_digest: str = '') -> list[dict]:
    if not target_phash:
        return []
    with access.connect() as db:
        initialize_sticker_vision(db)
        rows = db.execute('SELECT digest,phash,dhash,width,height,frames FROM sticker_visual_index WHERE phash<>""').fetchall()
    hits = []
    for row in rows:
        if row['digest'] == exclude_digest:
            continue
        dist = hamming_distance(target_phash, row['phash'])
        if dist <= max_distance:
            hits.append({'digest': row['digest'], 'distance': dist, 'phash': row['phash']})
    hits.sort(key=lambda x: (x['distance'], x['digest']))
    return hits


def scan_duplicate_clusters(access, *, max_distance: int = 5) -> list[dict]:
    """Group visually near-duplicate stickers using pHash distance."""
    with access.connect() as db:
        initialize_sticker_vision(db)
        rows = [
            dict(r)
            for r in db.execute(
                '''SELECT v.digest,v.phash,v.width,v.height,v.frames,
                          COALESCE(s.use_count,0) AS use_count,
                          COALESCE(s.local_bytes,0) AS local_bytes,
                          COALESCE(s.info,'{}') AS info
                   FROM sticker_visual_index v
                   LEFT JOIN sticker_library s ON s.digest=v.digest AND s.grant_id='__shared_group_stickers__'
                   WHERE v.phash<>""
                   ORDER BY use_count DESC, local_bytes DESC, v.digest'''
            ).fetchall()
        ]
    visited = set()
    clusters = []
    for i, base in enumerate(rows):
        if base['digest'] in visited:
            continue
        group = [base]
        visited.add(base['digest'])
        for other in rows[i + 1:]:
            if other['digest'] in visited:
                continue
            if hamming_distance(base['phash'], other['phash']) <= max_distance:
                group.append(other)
                visited.add(other['digest'])
        if len(group) > 1:
            items = []
            for item in group:
                info = {}
                try:
                    info = json.loads(item.get('info') or '{}')
                except ValueError:
                    pass
                items.append({
                    'digest': item['digest'],
                    'phash': item['phash'],
                    'use_count': int(item.get('use_count') or 0),
                    'local_bytes': int(item.get('local_bytes') or 0),
                    'filename': info.get('manual_filename', ''),
                    'distance': 0 if item['digest'] == base['digest'] else hamming_distance(base['phash'], item['phash']),
                })
            clusters.append({'keep': items[0]['digest'], 'count': len(items), 'items': items})
    return clusters


def rank_stickers_multimodal(
    access,
    query: str,
    candidate_digests: list[str] | None = None,
    *,
    top_k: int = 12,
    clip_engine: ChineseClipEngine | None = None,
) -> dict[str, float]:
    """Return digest -> similarity score fusing CLIP ONNX (if ready) and semantic vectors."""
    if not str(query or '').strip():
        return {}
    scores: dict[str, float] = {}
    vec_hits = VectorIndex(access, 'stickers').search(
        query, item_ids=candidate_digests, top_k=max(top_k * 2, 24), min_score=0.06
    )
    for hit in vec_hits:
        scores[hit['item_id']] = max(scores.get(hit['item_id'], 0.0), float(hit['score']))

    engine = clip_engine or _DEFAULT_CLIP
    if engine.status().get('active_backend') == 'chinese-clip-onnx':
        qvec, _ = engine.encode_text(query)
        with access.connect() as db:
            initialize_sticker_vision(db)
            if candidate_digests:
                placeholders = ','.join('?' for _ in candidate_digests)
                rows = db.execute(
                    f"SELECT digest,clip_vec FROM sticker_visual_index WHERE clip_vec IS NOT NULL AND length(clip_vec)>0 AND digest IN ({placeholders})",
                    list(candidate_digests),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT digest,clip_vec FROM sticker_visual_index WHERE clip_vec IS NOT NULL AND length(clip_vec)>0 LIMIT 3000"
                ).fetchall()
        vecs, dgs = [], []
        for r in rows:
            arr = unpack_vector(r['clip_vec'])
            if arr.size == qvec.size:
                vecs.append(arr)
                dgs.append(r['digest'])
        if vecs:
            sims = np.vstack(vecs) @ qvec
            for d, s in zip(dgs, sims.tolist()):
                scores[d] = max(scores.get(d, 0.0), float(s) * 1.25)
    return scores
