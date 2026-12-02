"""Lightweight per-group Heartflow rhythm and internal Thoughts continuity.

Inspired by MaiBot's Heartflow/Focus loop and MaiSaka's lightweight internal thoughts:
maintains continuous conversation momentum, lurking observations, and compact intent
continuity across turns and restarts with zero extra LLM calls on the hot path.
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time

META_KEY = 'heartflow_state_v1'
BASE_ENERGY = 0.16
HALF_LIFE_SECONDS = 90.0
FOCUS_DURATION_SECONDS = 50.0
THOUGHT_TTL_SECONDS = 300.0
MAX_LURK_NOTES = 5
MAX_GROUPS = 32

_LOG = logging.getLogger(__name__)

_SPACE_RE = re.compile(r'\s+')
_HAS_MEDIA_RE = re.compile(r'\[(?:图片|图片和视频|视频|动画表情)\]')
_HAS_QUESTION_RE = re.compile(r'[?？]')
_CHINESE_RE = re.compile(r'[\u4e00-\u9fff]')


def compact_text(text: str, limit: int = 56) -> str:
    """Collapse whitespace and trim cleanly near sentence punctuation."""
    s = _SPACE_RE.sub(' ', str(text or '')).strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    for sep in ('。', '！', '？', '；', '，', '.', ';', ','):
        idx = cut.rfind(sep)
        if idx >= limit // 2:
            return cut[:idx].strip()
    return cut.rstrip('，、； ') + '…'


def summarize_thought(reasoning: str = '', reply_text: str = '', kind: str = 'chat') -> str:
    """Extract a crisp <=72 char inner thought from existing model output (0 extra tokens)."""
    if kind == 'silent':
        return '先安静听着，没硬插话'
    raw = str(reasoning or '').strip()
    if raw:
        # Prefer concise Chinese reasoning clauses when available.
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        zh_lines = [ln for ln in lines if _CHINESE_RE.search(ln)]
        chosen = zh_lines[-1] if zh_lines else lines[0]
        cleaned = re.sub(r'^(?:思考|意图|Thinking|Thought|Reply)[:：]\s*', '', chosen, flags=re.I)
        if cleaned:
            return compact_text(cleaned, 72)
    return compact_text(reply_text, 64)


class HeartflowTracker:
    """Thread-safe, restart-persistent per-group Heartflow and Thoughts tracker."""

    def __init__(self, store=None, *, clock=time.time, audit=None):
        self.store = store
        self.clock = clock
        self.audit = audit
        self._lock = threading.RLock()
        self._groups: dict[str, dict] = {}
        self._last_saved_at = 0.0
        self._load()

    def _audit_error(self, event: str, exc: Exception) -> None:
        audit = self.audit or getattr(self.store, 'audit', None)
        write = getattr(audit, 'write', None)
        if callable(write):
            try:
                write(event, exception_type=type(exc).__name__)
            except Exception:
                pass
        _LOG.warning('%s: %s: %s', event, type(exc).__name__, str(exc)[:160])

    @staticmethod
    def _activity_ts(row: dict) -> float:
        return max(
            float(row.get('updated_at') or 0.0),
            float(row.get('last_bot_at') or 0.0),
            float(row.get('thought_at') or 0.0),
        )

    def _trim_groups(self) -> None:
        if len(self._groups) <= MAX_GROUPS:
            return
        ranked = sorted(
            self._groups.items(),
            key=lambda item: self._activity_ts(item[1]),
            reverse=True,
        )[:MAX_GROUPS]
        self._groups = dict(ranked)

    def _load(self) -> None:
        if self.store is None:
            return
        try:
            raw = self.store.get(META_KEY, '')
            if not raw:
                return
            data = json.loads(raw)
            if isinstance(data, dict):
                for gid, row in data.items():
                    if isinstance(row, dict):
                        self._groups[str(gid)] = self._normalize_row(row)
                self._trim_groups()
        except Exception as exc:
            self._audit_error('heartflow_load_failed', exc)

    @staticmethod
    def _normalize_row(row: dict | None = None) -> dict:
        row = row or {}
        notes = []
        for item in (row.get('lurk_notes') or [])[-MAX_LURK_NOTES:]:
            if isinstance(item, dict) and item.get('text'):
                notes.append({
                    'ts': float(item.get('ts') or 0),
                    'sender': str(item.get('sender') or '')[:20],
                    'text': str(item.get('text') or '')[:56],
                    'mid': str(item.get('mid') or ''),
                })
        return {
            'energy': float(row.get('energy', BASE_ENERGY)),
            'mode': str(row.get('mode') or 'lurk'),
            'updated_at': float(row.get('updated_at') or 0.0),
            'focus_until': float(row.get('focus_until') or 0.0),
            'last_bot_at': float(row.get('last_bot_at') or 0.0),
            'last_bot_user': str(row.get('last_bot_user') or ''),
            'last_bot_text': str(row.get('last_bot_text') or '')[:90],
            'last_thought': str(row.get('last_thought') or '')[:80],
            'thought_at': float(row.get('thought_at') or 0.0),
            'active_topic': str(row.get('active_topic') or '')[:48],
            'superseded_note': str(row.get('superseded_note') or '')[:72],
            'consecutive_bot_bursts': int(row.get('consecutive_bot_bursts') or 0),
            'recent_sends': [float(t) for t in (row.get('recent_sends') or [])[-8:]],
            'lurk_notes': notes,
        }

    def _decay(self, st: dict, now: float) -> dict:
        prev = float(st.get('updated_at') or 0.0)
        if prev > 0 and now > prev:
            dt = now - prev
            st['energy'] = BASE_ENERGY + (float(st['energy']) - BASE_ENERGY) * math.exp(-dt / HALF_LIFE_SECONDS)
        st['energy'] = round(max(0.05, min(1.0, float(st['energy']))), 4)
        st['updated_at'] = now
        in_focus = now <= float(st.get('focus_until') or 0.0)
        if in_focus or st['energy'] >= 0.62:
            st['mode'] = 'focus'
        elif st['energy'] >= 0.30:
            st['mode'] = 'casual'
        else:
            st['mode'] = 'lurk'
        return st

    def _save(self, now: float, *, force: bool = False) -> None:
        if self.store is None:
            return
        if not force and (now - self._last_saved_at) < 8.0:
            return
        try:
            self._trim_groups()
            payload = {gid: self._normalize_row(row) for gid, row in self._groups.items()}
            self.store.set(META_KEY, json.dumps(payload, ensure_ascii=False, separators=(',', ':')))
            self._last_saved_at = now
        except Exception as exc:
            self._audit_error('heartflow_save_failed', exc)

    def _entry(self, group: str, now: float) -> dict:
        gid = str(group)
        st = self._groups.get(gid)
        if st is None:
            st = self._normalize_row({'updated_at': now})
            self._groups[gid] = st
        st = self._decay(st, now)
        self._trim_groups()
        return st

    def observe_event(
        self,
        e,
        *,
        is_bot: bool = False,
        bot_qq: str = '',
        meme_hit: bool = False,
        two_person: bool = False,
    ) -> dict:
        """Update per-group Heartflow energy and mode from an incoming event."""
        now = float(self.clock())
        gid = str(getattr(e, 'group', '') or '')
        if not gid or getattr(e, 'topic', False):
            return self.attention_context(gid, now=now)
        text = str(getattr(e, 'text', '') or '').strip()
        uid = str(getattr(e, 'user', '') or '')
        with self._lock:
            st = self._entry(gid, now)
            prev_mode = st['mode']
            if is_bot or (bot_qq and uid == str(bot_qq)):
                st['consecutive_bot_bursts'] = min(10, int(st['consecutive_bot_bursts']) + 1)
                st['energy'] = max(0.06, st['energy'] - 0.06)
            else:
                st['consecutive_bot_bursts'] = 0
                has_media = bool(getattr(e, 'image_refs', None) or getattr(e, 'video_refs', None) or _HAS_MEDIA_RE.search(text))
                if getattr(e, 'direct', False) or getattr(e, 'bypass_probability', False):
                    st['energy'] = min(1.0, max(st['energy'], 0.54) + 0.28)
                    st['focus_until'] = max(float(st['focus_until']), now + FOCUS_DURATION_SECONDS)
                elif two_person:
                    st['energy'] = max(0.08, st['energy'] - 0.12)
                else:
                    delta = 0.06
                    if now <= float(st['focus_until'] or 0.0) or (now - float(st['last_bot_at'] or 0.0)) <= 75.0:
                        delta += 0.08
                    if _HAS_QUESTION_RE.search(text):
                        delta += 0.06
                    if meme_hit:
                        delta += 0.10
                    if has_media:
                        delta += 0.07
                    st['energy'] = min(0.95, st['energy'] + delta)
                if text and not _HAS_MEDIA_RE.fullmatch(text):
                    st['active_topic'] = compact_text(text, 36)
            self._decay(st, now)
            self._save(now, force=(st['mode'] != prev_mode))
            return self._snapshot(st, now)

    def record_skip(self, e, reason: str, *, sender_label: str = '') -> None:
        """Record a non-reply observation so later context stays continuous."""
        now = float(self.clock())
        gid = str(getattr(e, 'group', '') or '')
        if not gid or gid.startswith('private:'):
            return
        text = str(getattr(e, 'text', '') or '').strip()
        if not text:
            return
        label = str(sender_label or getattr(e, 'nickname', '') or getattr(e, 'user', '') or '群友')[:16]
        with self._lock:
            st = self._entry(gid, now)
            notes = st['lurk_notes']
            mid = str(getattr(e, 'mid', '') or '')
            if not (mid and any(n.get('mid') == mid for n in notes)):
                notes.append({
                    'ts': now,
                    'sender': label,
                    'text': compact_text(text, 44),
                    'mid': mid,
                })
                if len(notes) > MAX_LURK_NOTES:
                    del notes[:len(notes) - MAX_LURK_NOTES]
            if reason == 'two_person_dialogue':
                st['last_thought'] = '看那两位在单独对聊，先安静旁听不打断'
                st['thought_at'] = now
            elif reason in ('model_silent', 'private_silent'):
                st['last_thought'] = '刚才那轮选择安静听着，没硬插话'
                st['thought_at'] = now
            elif reason in ('attention_observe', 'attention_ignore') and not st['last_thought']:
                st['last_thought'] = '先在群里看大家聊着，遇到有意思的再接'
                st['thought_at'] = now
            self._save(now)

    def record_reply(self, e, delivered_parts, *, thought: str = '', truncated: bool = False,
                     target_is_bot: bool = False) -> None:
        """Record StarCandy's sent reply and internal thought to anchor the next turn."""
        now = float(self.clock())
        gid = str(getattr(e, 'group', '') or '')
        if not gid:
            return
        joined = ' '.join(str(p or '').strip() for _, p in (delivered_parts or ()) if str(p or '').strip())
        if not joined and thought:
            joined = thought
        with self._lock:
            st = self._entry(gid, now)
            sends = [float(t) for t in (st.get('recent_sends') or []) if 0 <= (now - float(t)) <= 240.0]
            sends.append(now)
            st['recent_sends'] = sends[-8:]
            if target_is_bot:
                # Never enter sustained focus chasing another bot's conversation.
                st['focus_until'] = min(float(st.get('focus_until') or 0.0), now)
                st['energy'] = min(float(st['energy']), 0.24)
            else:
                st['focus_until'] = now + FOCUS_DURATION_SECONDS
                st['energy'] = max(float(st['energy']), 0.68)
                st['mode'] = 'focus'
                st['last_bot_user'] = str(getattr(e, 'user', '') or '')
            st['last_bot_at'] = now
            st['last_bot_text'] = compact_text(joined, 84)
            st['last_thought'] = summarize_thought(thought, joined, kind='chat')
            st['thought_at'] = now
            st['superseded_note'] = f'上条话没说完被新消息打断（已发出：{compact_text(joined, 32)}）' if truncated else ''
            floor = float(getattr(e, 'received', 0.0) or now)
            st['lurk_notes'] = [n for n in st['lurk_notes'] if float(n.get('ts') or 0) > floor][-MAX_LURK_NOTES:]
            self._decay(st, now)
            self._save(now, force=True)

    @staticmethod
    def _snapshot(st: dict, now: float) -> dict:
        focus_left = max(0.0, float(st.get('focus_until') or 0.0) - now)
        recent_3m = sum(1 for t in (st.get('recent_sends') or ()) if 0 <= (now - float(t)) <= 180.0)
        return {
            'mode': st['mode'],
            'energy': st['energy'],
            'in_focus': st['mode'] == 'focus',
            'focus_seconds_left': round(focus_left, 1),
            'last_bot_at': float(st.get('last_bot_at') or 0.0),
            'last_bot_user': str(st.get('last_bot_user') or ''),
            'bot_bursts': int(st.get('consecutive_bot_bursts') or 0),
            'recent_sends_3m': recent_3m,
            'lurk_count': len(st.get('lurk_notes') or ()),
        }

    def attention_context(self, group: str, *, now: float | None = None) -> dict:
        """Return lightweight metrics for fp.attention without creating stale entries."""
        ts = float(now if now is not None else self.clock())
        gid = str(group or '')
        with self._lock:
            st = self._groups.get(gid)
            if st is None:
                return {
                    'mode': 'lurk', 'energy': BASE_ENERGY, 'in_focus': False,
                    'focus_seconds_left': 0.0, 'last_bot_at': 0.0, 'last_bot_user': '',
                    'bot_bursts': 0, 'recent_sends_3m': 0, 'lurk_count': 0,
                }
            self._decay(st, ts)
            return self._snapshot(st, ts)

    def thoughts_prompt(self, e, context_events=()) -> str:
        """Build a concise <=220 char Heartflow+Thoughts anchor for Controller.messages()."""
        gid = str(getattr(e, 'group', '') or '')
        if not gid or gid.startswith('private:'):
            return ''
        now = float(self.clock())
        with self._lock:
            st = self._groups.get(gid)
            if st is None:
                return ''
            self._decay(st, now)
            lines = []
            ctx_mids = {str(getattr(x, 'mid', '') or '') for x in (context_events or ()) if getattr(x, 'mid', '')}
            # Include only unseen/skipped observations (e.g., dropped or pre-gap turns).
            unseen = [
                f"{n['sender']}:{n['text']}"
                for n in (st.get('lurk_notes') or [])[-2:]
                if (now - float(n.get('ts') or 0)) <= 240.0 and (not n.get('mid') or n['mid'] not in ctx_mids)
            ]
            if unseen:
                lines.append('未完整进入上下文的旁听记录：' + '；'.join(unseen))
            if st.get('superseded_note'):
                lines.append(st['superseded_note'])
            thought = str(st.get('last_thought') or '').strip()
            thought_age = now - float(st.get('thought_at') or 0.0)
            if thought and 0 <= thought_age <= THOUGHT_TTL_SECONDS:
                mode_label = '专注接话中' if st['mode'] == 'focus' else ('随聊氛围' if st['mode'] == 'casual' else '刚潜水回来')
                lines.append(f'{mode_label}｜刚才的想法：{thought}')
            elif st['mode'] == 'focus':
                lines.append('专注接话中（刚才刚聊到这里，顺着上下文自然接，别重复或突然断片）')
            if not lines:
                return ''
            return compact_text('；'.join(lines), 220)
