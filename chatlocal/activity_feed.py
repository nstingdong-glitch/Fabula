"""Stable, redacted activity cursor over already-persisted local records.

Four sources are merged: runtime actions/events, usage records, chat session
metadata and component exit receipts. Items never include message bodies,
prompts, secrets, API keys or raw error details. Reading is side-effect free.
"""
import base64
import hashlib
import json
import math
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from .component_exit import shell_receipts
from .config import DATA, DB
from .normalize import TZ
from .usage_view import UsageView

CONTRACT_VERSION = '1.2'
MAX_LIMIT = 200
SOURCES = ('runtime', 'usage', 'chat', 'component')
LEVELS = ('info', 'warn', 'error')
RESULTS = ('ok', 'failed', 'unknown', 'cancelled')
RETENTION_DAYS = 30
MAX_RUNTIME_ROWS = 50000
_CONTROL = re.compile(r'[\x00-\x1f\x7f]+')


class ActivityError(ValueError):
    def __init__(self, code, message, *, status=400, **extra):
        super().__init__(message)
        self.code, self.status, self.extra = code, status, extra


def iso(ts):
    return datetime.fromtimestamp(float(ts), TZ).isoformat(timespec='seconds')


def _parse_iso(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if math.isfinite(value) else None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=TZ)
    return parsed.timestamp()


def _summary(value, limit=240):
    text = _CONTROL.sub(' ', str(value or '')).strip()
    text = re.sub(r'\s+', ' ', text)
    return text[:limit]


def _result(state):
    value = str(state or '').strip().lower()
    if value in ('completed', 'done', 'ok', 'success', 'succeeded'):
        return 'ok'
    if value in ('failed', 'error', 'rejected'):
        return 'failed'
    if value in ('cancelled', 'canceled', 'revoked', 'stopped'):
        return 'cancelled'
    return 'unknown'


def _level(result, error=''):
    if result == 'failed' or str(error or '').strip():
        return 'error'
    if result in ('cancelled', 'unknown'):
        return 'warn'
    return 'info'


class ActivityFeed:
    def __init__(self, access, *, usage=None, chats_db=None, data_dir=None,
                 exit_report_path=None, shell_root=None, clock=time.time,
                 retain_days=RETENTION_DAYS, max_rows=MAX_RUNTIME_ROWS,
                 prune_interval=3600):
        self.access = access
        self.usage = usage or UsageView()
        self.data_dir = Path(data_dir or Path(access.path).parent)
        self.chats_db = Path(chats_db or DB)
        self.exit_report_path = Path(exit_report_path or self.data_dir / 'component-exit-report.json')
        self.shell_root = Path(shell_root) if shell_root else self.data_dir
        self.clock = clock
        self.retain_days = max(1, int(retain_days))
        self.max_rows = max(1, int(max_rows))
        self.prune_interval = max(0, int(prune_interval))
        self.last_prune = float(self.clock())
        self._lock = None

    def prune(self):
        """Bounded retention for runtime activity only.

        Messages, grants, operations, budget rows and chats are never touched;
        trimming the activity read model cannot restore revoked authority or
        rewrite a ledger.
        """
        cutoff = float(self.clock()) - self.retain_days * 86400
        deleted = {}
        try:
            with self.access.connect() as db:
                tables = self._tables(db)
                for table, at_expr in (
                        ('runtime_events', 'at'),
                        ('runtime_actions',
                         'COALESCE(NULLIF(updated,0),NULLIF(finished,0),created)')):
                    if table not in tables:
                        continue
                    # Actions are authoritative control state, not only a feed.
                    # Keep pending/running/cancel-requested/UNKNOWN work and its
                    # events, even when their number exceeds the history cap.
                    closed = "('SUCCEEDED','FAILED','CANCELLED','completed','failed','cancelled')"
                    eligible = (f'state IN {closed}' if table == 'runtime_actions' else
                                f'NOT EXISTS (SELECT 1 FROM runtime_actions a '
                                f'WHERE a.id=runtime_events.action_id AND a.state NOT IN {closed})'
                                if 'runtime_actions' in tables else '1=1')
                    expired = db.execute(
                        f'DELETE FROM {table} WHERE {eligible} AND {at_expr} < ?', (cutoff,)).rowcount
                    total = db.execute(f'SELECT count(*) FROM {table} WHERE {eligible}').fetchone()[0]
                    trimmed = 0
                    if total > self.max_rows:
                        trimmed = db.execute(
                            f'DELETE FROM {table} WHERE rowid IN ('
                            f'SELECT rowid FROM {table} WHERE {eligible} ORDER BY {at_expr} DESC, rowid DESC '
                            f'LIMIT -1 OFFSET ?)', (self.max_rows,)).rowcount
                    deleted[table] = dict(expired=max(0, expired), trimmed=max(0, trimmed))
        except sqlite3.Error:
            return dict(error='activity_prune_unavailable', deleted={})
        return dict(cutoff=cutoff, retain_days=self.retain_days,
                    max_rows=self.max_rows, deleted=deleted)

    def maybe_prune(self):
        """Run bounded retention at most once per interval for long-lived servers."""
        now = float(self.clock())
        if not self.prune_interval or now - self.last_prune < self.prune_interval:
            return None
        self.last_prune = now
        return self.prune()

    def retention(self):
        return dict(retain_days=self.retain_days, max_rows=self.max_rows,
                    prune_interval=self.prune_interval, last_prune=self.last_prune)

    # ---- cursor ----------------------------------------------------------
    @staticmethod
    def encode_cursor(at, item_id):
        raw = json.dumps(dict(at=float(at), id=str(item_id)),
                         ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        return base64.urlsafe_b64encode(raw.encode()).decode().rstrip('=')

    @staticmethod
    def decode_cursor(cursor):
        if cursor in (None, ''):
            return None
        if not isinstance(cursor, str) or len(cursor) > 512:
            raise ActivityError('invalid_cursor', '游标无效，请从第一页重新读取。')
        try:
            padded = cursor + '=' * (-len(cursor) % 4)
            data = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
            at = float(data['at'])
            item_id = str(data['id'])
            if not math.isfinite(at) or not item_id:
                raise ValueError()
        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
            raise ActivityError('invalid_cursor', '游标无效，请从第一页重新读取。') from None
        return dict(at=at, id=item_id)

    # ---- source reads ----------------------------------------------------
    def _tables(self, db):
        return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def _runtime(self, since, limit, match=lambda item: True):
        items = []
        try:
            with self.access.connect() as db:
                tables = self._tables(db)
                # A small pre-filter LIMIT silently loses older matching rows.
                # Scan keyset batches until each table supplies limit+1 matches.
                # SQL and the public cursor use the same prefixed TEXT id order.
                for kind, table, at_expr in (
                        ('action', 'runtime_actions', 'COALESCE(NULLIF(updated,0),NULLIF(finished,0),created)'),
                        ('event', 'runtime_events', 'at')):
                    if table not in tables:
                        continue
                    point, collected = dict(since), 0
                    id_expr = f"('{kind}:'||id)"
                    while True:
                        rows = db.execute(
                            f'SELECT *, {at_expr} AS activity_at FROM {table} '
                            f'WHERE {at_expr} < ? OR ({at_expr} = ? AND {id_expr} < ?) '
                            f'ORDER BY {at_expr} DESC, {id_expr} DESC LIMIT 128',
                            (point['at'], point['at'], point['id'])).fetchall()
                        for row in rows:
                            at = float(row['activity_at'] or 0)
                            if kind == 'action':
                                result = _result(row['state'])
                                item = dict(id='action:' + str(row['id']), at=at,
                                    source='runtime', level=_level(result, row['error']), result=result,
                                    event_id='', task_id=str(row['trace_id'] or ''), call_id='',
                                    # Free-form action summaries may contain message text or secrets.
                                    summary=_summary(f"{row['category'] or '动作'}：{row['state']}"),
                                    detail=dict(kind='action', category=str(row['category'] or ''),
                                                state=str(row['state'] or ''), has_error=bool(row['error'])))
                            else:
                                item = dict(id='event:' + str(row['id']), at=at,
                                    source='runtime', level='info', result='ok',
                                    event_id=str(row['id']), task_id=str(row['trace_id'] or ''), call_id='',
                                    summary=_summary(f"事件：{row['kind']}"),
                                    detail=dict(kind='event', event=str(row['kind'] or ''),
                                                action_id=str(row['action_id'] or '')))
                            if match(item):
                                items.append(item)
                                collected += 1
                                if collected >= limit + 1:
                                    break
                        if collected >= limit + 1 or len(rows) < 128:
                            break
                        point = dict(at=float(rows[-1]['activity_at']), id=kind + ':' + str(rows[-1]['id']))
        except sqlite3.Error:
            pass
        return items

    def _usage(self, since, limit, match=lambda item: True):
        items = []
        try:
            data = self.usage.records()
            rows = data.get('items') if isinstance(data, dict) else []
        except Exception:
            return items
        rows = sorted((row for row in (rows or []) if row.get('at') is not None),
                      key=lambda row: (float(row['at']), 'usage:' + str(row.get('id') or '')), reverse=True)
        for row in rows:
            at = row.get('at')
            if at is None:
                continue
            if (float(at), 'usage:' + str(row.get('id') or '')) >= (since['at'], since['id']):
                continue
            state = str(row.get('usage_state') or 'unknown')
            if row.get('pending'):
                result = 'unknown'
            elif row.get('failed'):
                result = 'failed'
            elif state in ('confirmed', 'partial', 'none'):
                result = 'ok'
            else:
                result = 'unknown'
            total = row.get('total_tokens')
            token_text = '未上报' if total is None else str(total)
            item = dict(
                id='usage:' + str(row.get('id') or ''),
                at=float(at), source='usage',
                level=_level(result), result=result, event_id='', task_id='', call_id='',
                summary=_summary(f"{row.get('component') or '未知组件'} / "
                                 f"{row.get('model') or '未记录模型'} / {token_text} tokens"),
                detail=dict(kind='usage', component=str(row.get('component') or ''),
                            model=str(row.get('model') or ''), usage_state=state,
                            requests=row.get('requests'), total_tokens=total,
                            input_tokens=row.get('input_tokens'),
                            output_tokens=row.get('output_tokens')))
            if match(item):
                items.append(item)
                if len(items) >= limit + 1:
                    break
        return items

    def _chat(self, limit):
        items = []
        if not self.chats_db.exists():
            return items
        try:
            db = sqlite3.connect(self.chats_db.resolve().as_uri() + '?mode=ro', uri=True, timeout=3)
            db.row_factory = sqlite3.Row
            try:
                tables = self._tables(db)
                if 'messages' not in tables:
                    return items
                rows = db.execute(
                    'SELECT conversation_id, COUNT(*) AS n, MAX(timestamp) AS at '
                    'FROM messages GROUP BY conversation_id ORDER BY at DESC').fetchall()
            finally:
                db.close()
        except sqlite3.Error:
            return items
        for row in rows:
            conversation = str(row['conversation_id'] or '')
            masked = hashlib.sha256(conversation.encode()).hexdigest()[:16]
            at = float(row['at'] or 0)
            items.append(dict(
                id='chat:' + masked, at=at, source='chat', level='info', result='ok',
                event_id='', task_id='', call_id='',
                summary=_summary(f"会话 {masked}：{int(row['n'] or 0)} 条已导入消息"),
                detail=dict(kind='chat_session', session=masked,
                            messages=int(row['n'] or 0), platform='unknown')))
        return items

    def _component(self, now):
        items = []
        if self.exit_report_path.exists():
            try:
                report = json.loads(self.exit_report_path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                report = None
            if isinstance(report, dict):
                state = str(report.get('state') or 'unknown')
                result = _result(state)
                managed = report.get('managed') if isinstance(report.get('managed'), dict) else {}
                at = float(report.get('finished_at') or report.get('started_at') or 0)
                items.append(dict(
                    id='component:exit', at=at, source='component',
                    level=_level(result), result=result, event_id='', task_id='', call_id='',
                    summary=_summary(f"组件退出：{state}"),
                    detail=dict(kind='component_exit', state=state,
                                stopped=bool(managed.get('stopped')),
                                residual=bool(managed.get('residual')),
                                written=bool(report.get('written')))))
        try:
            receipts = shell_receipts(self.shell_root)
        except Exception:
            receipts = {}
        exit_value = receipts.get('exit') if isinstance(receipts, dict) else None
        if isinstance(exit_value, dict):
            at = _parse_iso(exit_value.get('written_at'))
            if at is not None:
                verified = bool(exit_value.get('verified'))
                items.append(dict(
                    id='component:native_exit', at=at, source='component',
                    level='info' if verified else 'warn',
                    result='ok' if verified else 'unknown',
                    event_id='', task_id='', call_id='',
                    summary=_summary(f"原生壳退出回执：{'已验证' if verified else '未验证'}"),
                    detail=dict(kind='native_shell_exit', verified=verified,
                                mode=str(exit_value.get('mode') or ''),
                                coordinator_state=str(exit_value.get('coordinator_state') or ''))))
        return items

    # ---- merge -----------------------------------------------------------
    def items(self, *, cursor=None, limit=50, source='', level='', result='',
              event_id='', task_id='', call_id=''):
        if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
            raise ActivityError('invalid_argument', f'limit 必须是 1–{MAX_LIMIT} 的整数。')
        for name, value, allowed in (('source', source, SOURCES),
                                     ('level', level, LEVELS),
                                     ('result', result, RESULTS)):
            if value and value not in allowed:
                raise ActivityError('invalid_argument', f'{name} 只接受：{", ".join(allowed)}。')
        for name, value in (('event_id', event_id), ('task_id', task_id), ('call_id', call_id)):
            if value and (not isinstance(value, str) or len(value) > 200):
                raise ActivityError('invalid_argument', f'{name} 无效。')
        point = self.decode_cursor(cursor)
        if point is None:
            point = dict(at=float('inf'), id='\uffff')
        now = float(self.clock())
        self.maybe_prune()
        def match(item):
            return (item['at'] <= now + 300
                    and (item['at'], item['id']) < (point['at'], point['id'])
                    and (not level or item['level'] == level)
                    and (not result or item['result'] == result)
                    and (not event_id or item['event_id'] == event_id)
                    and (not task_id or item['task_id'] == task_id)
                    and (not call_id or item['call_id'] == call_id))
        rows = []
        if not source or source == 'runtime':
            rows.extend(self._runtime(point, limit, match))
            from .runtime_logs import records, summary
            recent, _ = records(self.data_dir/'runtime-logs', until=point['at'])
            for record in recent:
                reason = record.get('reason', '')
                failed = record.get('event') in ('model_failure', 'send_failed', 'driver_error')
                unknown = reason == 'send_unknown'
                result_state = 'unknown' if unknown else 'failed' if failed else 'ok'
                rows.append(dict(id='groupchat:'+record['id'], at=record['time'], source='runtime',
                    level='error' if failed else 'info', result=result_state,
                    event_id=record.get('trace_id', ''), task_id='', call_id='',
                    summary=summary(record), detail=dict(kind='group_chat', stage=record['event'], reason=reason)))
        if not source or source == 'usage':
            rows.extend(self._usage(point, limit, match))
        if not source or source == 'chat':
            rows.extend(self._chat(limit))
        if not source or source == 'component':
            rows.extend(self._component(now))
        merged = []
        for item in rows:
            if item['at'] > now + 300:
                # Future timestamps are not evidence of activity.
                continue
            if (item['at'], item['id']) >= (point['at'], point['id']):
                continue
            if level and item['level'] != level:
                continue
            if result and item['result'] != result:
                continue
            if event_id and item['event_id'] != event_id:
                continue
            if task_id and item['task_id'] != task_id:
                continue
            if call_id and item['call_id'] != call_id:
                continue
            merged.append(item)
        merged.sort(key=lambda row: (row['at'], row['id']), reverse=True)
        page = merged[:limit]
        has_more = len(merged) > limit
        for item in page:
            item['at_iso'] = iso(item['at'])
        next_cursor = self.encode_cursor(page[-1]['at'], page[-1]['id']) if (has_more and page) else None
        return dict(items=page, next_cursor=next_cursor, has_more=has_more,
                    count=len(page), contract_version=CONTRACT_VERSION,
                    generated_at=iso(now), retention=self.retention(),
                    filters=dict(source=source or None, level=level or None,
                                 result=result or None, event_id=event_id or None,
                                 task_id=task_id or None, call_id=call_id or None, limit=limit),
                    note='游标按 (时间, id) 倒序稳定分页；消息正文、提示词、密钥与完整错误详情不返回。')
