"""Read-only aggregation of the token usage already persisted by Tulpa.

There is no second ledger here. Existing run records remain the source of
truth. External Agent/DSH calls that Tulpa cannot observe are reported as
unsupported instead of guessed, and priced amounts are estimates only.
"""
import json
import math
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from .config import DATA, DB
from .normalize import TZ
from .usage_tracking import TOKEN_KEYS, clean_usage

ZERO = 0
WINDOWS = ('today', 'month', 'all')
LOCK = threading.RLock()
COMPONENT_LABELS = {
    'native_agent': 'Tulpa 原生对话 Agent',
    'reply_copilot': '回复副驾驶',
    'group_controller': '内置群聊控制器',
    'workspace': '工作区任务',
    'memory': 'Tulpa 记忆整理',
    'growth_reflection': '成长反思',
    'vision': '视觉识图',
}
RANGE_WINDOWS = (('today', 1), ('7d', 7), ('30d', 30), ('90d', 90))
DAILY_DAYS = 90


def iso(ts):
    return datetime.fromtimestamp(ts, TZ).isoformat(timespec='seconds')


def parse_time(value):
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return float(value) if math.isfinite(value) and datetime.fromtimestamp(value, TZ) else None
        except (ValueError, OverflowError, OSError):
            return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=TZ)
    try:
        return parsed.timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def number(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, float) and math.isfinite(value) and value >= 0 and value.is_integer():
        return int(value)
    return None


def token_fields(usage):
    usage = clean_usage(usage)
    prompt = number(usage.get('prompt_tokens'))
    completion = number(usage.get('completion_tokens'))
    total = number(usage.get('total_tokens'))
    if total is None and prompt is not None and completion is not None:
        total = prompt + completion
    return dict(input_tokens=prompt, output_tokens=completion, total_tokens=total,
                cache_hit_tokens=number(usage.get('prompt_cache_hit_tokens')),
                cache_miss_tokens=number(usage.get('prompt_cache_miss_tokens')))


def record_model(record):
    result = record.get('result')
    model = record.get('model') or (result.get('model') if isinstance(result, dict) else None)
    return model if isinstance(model, str) and len(model) <= 200 else None


def public_record(item):
    keys = ('id', 'component', 'source', 'at', 'at_iso', 'status', 'requests', 'model', 'api_config',
            'input_tokens', 'output_tokens', 'cache_hit_tokens', 'cache_miss_tokens',
            'total_tokens', 'usage_state', 'pending', 'failed', 'error', 'tokens_partial', 'cache_partial')
    result = {key: item.get(key) for key in keys}
    result['priced'] = item.get('estimated_cost') is not None
    result['estimated_cost'] = item.get('estimated_cost')
    result['currency'] = item.get('currency')
    result['pricing_revision'] = item.get('pricing_revision')
    result['cache_basis'] = item.get('cache_basis')
    result['reserved_tokens'] = item.get('reserved_tokens', 0)
    result['pending_unknown_tokens'] = item.get('pending_unknown_tokens', 0)
    return result


class UsageView:
    def __init__(self, data_dir=None, chats_db=None, sessions_db=None, pricing_path=None):
        self.data_dir = Path(data_dir or DATA)
        self.chats_db = Path(chats_db or DB)
        self.sessions_db = Path(sessions_db or self.data_dir / 'agent-sessions.sqlite3')
        self.pricing_path = Path(pricing_path or self.data_dir / 'usage-prices.json')

    # ---- pricing ---------------------------------------------------------
    @contextmanager
    def _file_lock(self):
        with LOCK:
            yield

    def pricing(self):
        empty = dict(version=1, currency='CNY', updated_at=None, revisions=[],
                     note='尚未配置价格；只统计 token，不估算金额。')
        if not self.pricing_path.exists():
            return empty
        try:
            data = json.loads(self.pricing_path.read_text(encoding='utf-8'))
            if not isinstance(data, dict) or not isinstance(data.get('revisions'), list):
                raise ValueError()
            currency = str(data.get('currency') or 'CNY').upper()
            if len(currency) != 3 or not currency.isascii() or not currency.isalpha():
                raise ValueError()
            revisions = []
            for item in data['revisions']:
                if not isinstance(item, dict):
                    raise ValueError()
                ts = parse_time(item.get('effective_from_ts'))
                if ts is None:
                    ts = parse_time(item.get('effective_from'))
                models = item.get('models')
                if ts is None or not isinstance(models, list) or not 1 <= len(models) <= 50 \
                        or any(not isinstance(m, str) or not m.strip() or len(m) > 200 for m in models):
                    raise ValueError()
                for key in ('input_per_million','output_per_million','cache_hit_per_million','cache_miss_per_million'):
                    value = item.get(key)
                    if value is None and key.startswith('cache_'):
                        continue
                    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 100000:
                        raise ValueError()
                if (item.get('cache_hit_per_million') is None) != (item.get('cache_miss_per_million') is None):
                    raise ValueError()
                if parse_time(item.get('created_at')) is None or not isinstance(item.get('id'), str):
                    raise ValueError()
                revisions.append(dict(item, effective_from_ts=float(ts), created_at=parse_time(item['created_at']),
                                      models=[m.strip() for m in models]))
            return dict(version=1, currency=currency, updated_at=data.get('updated_at'),
                        revisions=sorted(revisions, key=lambda row: (row['effective_from_ts'], row.get('created_at', 0))),
                        note=data.get('note') or empty['note'])
        except (OSError, ValueError):
            return dict(empty, error='价格配置无法读取；金额不会估算。')

    def price_for(self, at, model, pricing=None):
        pricing = pricing or self.pricing()
        if at is None or not model or pricing.get('error'):
            return None
        candidates = []
        for revision in pricing.get('revisions', []):
            if revision['effective_from_ts'] > at:
                continue
            models = revision.get('models') or []
            wildcard = '*' in models
            matched = model is not None and any(str(model).casefold() == str(name).casefold() for name in models)
            if wildcard or matched:
                candidates.append(revision)
        exact = [row for row in candidates if any(model.casefold() == name.casefold() for name in row['models'])]
        return (exact or candidates)[-1] if candidates else None

    def save_pricing(self, body):
        if not isinstance(body, dict) or set(body) - {
                'currency', 'effective_from', 'models', 'input_per_million', 'output_per_million',
                'cache_hit_per_million', 'cache_miss_per_million', 'note'}:
            raise ValueError('价格配置字段无效。')
        with self._file_lock():
            current = self.pricing()
            if current.get('error'):
                raise ValueError(current['error'])
            currency = str(body.get('currency') or current.get('currency') or 'CNY').strip().upper()
            if len(currency) != 3 or not currency.isascii() or not currency.isalpha():
                raise ValueError('币种必须是三位字母代码，例如 CNY。')
            if current.get('revisions') and currency != current.get('currency'):
                raise ValueError('已有历史价格时不能更换币种；请保留原币种口径。')
            models = body.get('models', ['*'])
            if not isinstance(models, list) or not 1 <= len(models) <= 50:
                raise ValueError('适用模型需要一个到五十个条目。')
            cleaned = []
            for model in models:
                if not isinstance(model, str) or not model.strip() or len(model.strip()) > 200:
                    raise ValueError('模型名称无效。')
                cleaned.append(model.strip())
            def price(key, required=False):
                value = body.get(key)
                if value is None and not required:
                    return None
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 or value > 100000:
                    raise ValueError('价格必须是 0–100000 之间的数字（每百万 token）。')
                return float(value)
            input_price = price('input_per_million', True)
            output_price = price('output_per_million', True)
            hit = price('cache_hit_per_million')
            miss = price('cache_miss_per_million')
            if (hit is None) != (miss is None):
                raise ValueError('缓存命中价与未命中价需要同时填写或同时留空。')
            effective = parse_time(body.get('effective_from'))
            if effective is None:
                if body.get('effective_from') not in (None, ''):
                    raise ValueError('生效时间无效。')
                effective = time.time()
            if effective > time.time() + 86400:
                raise ValueError('生效时间不能晚于一天之后。')
            note = body.get('note') or ''
            if not isinstance(note, str) or len(note) > 500:
                raise ValueError('备注不能超过 500 字。')
            revision = dict(id=uuid.uuid4().hex, effective_from=iso(effective),
                            effective_from_ts=effective, models=cleaned,
                            input_per_million=input_price, output_per_million=output_price,
                            cache_hit_per_million=hit, cache_miss_per_million=miss,
                            note=note, created_at=time.time())
            revisions = list(current.get('revisions', [])) + [revision]
            payload = dict(version=1, currency=currency, updated_at=iso(time.time()),
                           revisions=revisions,
                           note='价格为本地估算口径，不是账户账单或余额；历史版本保留。')
            self.pricing_path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.pricing_path.with_name(self.pricing_path.name + '.tmp')
            temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
            temp.replace(self.pricing_path)
            return dict(currency=currency, revision=revision, revisions=len(revisions),
                        note=payload['note'])

    # ---- source records --------------------------------------------------
    def _read_db(self, path, sql, args=()):
        if not path.exists():
            return [], 'missing'
        db = None
        try:
            # Read-only URI: aggregation must never write to the live ledgers.
            try:
                db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=3)
            except sqlite3.Error:
                # Windows WAL/-shm contention can block ?mode=ro while another writer is active;
                # fall back to query_only on the existing file without creating a new DB.
                db = sqlite3.connect(str(path), timeout=3)
                db.execute('PRAGMA query_only = ON')
            db.row_factory = sqlite3.Row
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            needed = sql.split(' FROM ', 1)[1].split(' ', 1)[0].strip()
            if needed not in tables:
                return [], 'missing'
            return [dict(row) for row in db.execute(sql, args)], 'available'
        except sqlite3.Error:
            return [], 'error'
        finally:
            if db is not None:
                db.close()

    @staticmethod
    def _record(row, component, source, at, status, usage, requests, *, model=None,
                api_config=None, record_id=None, error=None, inspections=None):
        tokens = token_fields(usage)
        requests = number(requests)
        # Earlier bridges initialized counters to zero before receiving usage.
        # Those zeros cannot establish a free request retrospectively.
        if row.get('usage_version') != 2 and requests != 0 and tokens['total_tokens'] == 0 \
                and not any(tokens.get(k) for k in ('input_tokens','output_tokens')):
            tokens = {key: None for key in tokens}
        coverage = row.get('usage_reported_requests')
        fields_partial = isinstance(coverage, dict) and requests is not None and any(
            number(coverage.get(key)) != requests for key in TOKEN_KEYS[:3])
        cache_partial = isinstance(coverage, dict) and requests is not None and any(
            number(coverage.get(key)) != requests for key in TOKEN_KEYS[3:])
        state = 'confirmed'
        if status in ('running', 'pending', 'queued'):
            state = 'pending'
        elif requests == 0 and all(tokens[key] is None for key in ('input_tokens','output_tokens','total_tokens')):
            state = 'none'
        elif tokens['total_tokens'] is None and tokens['input_tokens'] is None and tokens['output_tokens'] is None:
            state = 'unknown'
        elif tokens['input_tokens'] is None or tokens['output_tokens'] is None or fields_partial:
            state = 'partial'
        if state == 'none':
            tokens.update(input_tokens=0, output_tokens=0, total_tokens=0)
        item = dict(id=record_id or uuid.uuid4().hex, component=component, source=source,
                    at=at, status=status, requests=requests,
                    model=model if isinstance(model, str) and len(model) <= 200 else None,
                    api_config=api_config if isinstance(api_config, str) and len(api_config) <= 200 else None,
                    usage_state=state, pending=state == 'pending',
                    failed=status not in ('completed', 'done', 'ok', 'success'),
                    error=('该调用失败；仅展示用量，原始错误详情不在此接口返回。' if error else None),
                    tokens_partial=state in ('unknown','partial','pending'), cache_partial=cache_partial, **tokens)
        item.update(estimated_cost=None, currency=None, pricing_revision=None, cache_basis=None)
        linked = row.get('budget_reservation_ids') or []
        linked = linked if isinstance(linked, list) else []
        direct = usage.get('_budget_reservation_id') if isinstance(usage, dict) else None
        item['budget_reservation_ids'] = sorted({v for v in linked + [direct]
                                                if isinstance(v, str) and len(v) <= 64})
        item['_inspections'] = inspections or []
        return item

    def _inspection_records(self, parent, record, at, model=None):
        bundle = record.get('bundle') if isinstance(record, dict) else None
        inspections = bundle.get('inspections') if isinstance(bundle, dict) else None
        if inspections is None:
            inspections = record.get('vision_usage')
        if not isinstance(inspections, dict):
            return []
        items = []
        for key, result in inspections.items():
            if not isinstance(result, dict) or result.get('cached'):
                continue
            usage = result.get('usage') if isinstance(result.get('usage'), dict) else {}
            attempted = result.get('image_uploaded') is True or result.get('upload_attempted') is True
            if not usage and not attempted:
                continue
            items.append(self._record(dict(), 'vision', parent, at,
                                      'error' if result.get('error') else 'completed', usage, 1,
                                      model=result.get('model'),
                                      record_id=f'{parent}:{key}',
                                      error=result.get('error')))
        return items

    def records(self):
        items, warnings, components = [], [], []

        def load(path, sql, component, label):
            rows, state = self._read_db(path, sql)
            components.append(dict(id=component, label=label, source=path.name, state=state,
                                   note='' if state == 'available' else
                                   ('数据库尚不存在；该组件没有可统计记录。' if state == 'missing'
                                    else '数据库暂时无法读取；未猜测其用量。')))
            if state == 'error':
                warnings.append(dict(component=component, reason='数据库暂时无法读取，统计可能不完整。'))
            return rows

        rows = load(self.sessions_db,
                    'SELECT id,session_id,status,created,record FROM turns ORDER BY created DESC',
                    'native_agent', 'Tulpa 原生对话 Agent')
        for row in rows:
            try:
                loaded = json.loads(row.get('record') or '{}')
            except ValueError:
                loaded = {}
            record = loaded if isinstance(loaded, dict) else {}
            at = parse_time(row.get('created'))
            usage = record.get('usage') if isinstance(record.get('usage'), dict) else {}
            items.append(self._record(record, 'native_agent', self.sessions_db.name, at,
                                      row.get('status') or 'unknown', usage,
                                      record.get('requests'),
                                      model=record_model(record),
                                      api_config=record.get('api_config'),
                                      record_id='agent:' + str(row.get('id'))))
            items.extend(self._inspection_records('agent:' + str(row.get('id')), record, at,
                                                  record.get('model')))

        rows = load(self.chats_db,
                    'SELECT id,draft_id,status,created_at,finished_at,record_json FROM reply_generations ORDER BY created_at DESC',
                    'reply_copilot', '回复副驾驶')
        for row in rows:
            try:
                loaded = json.loads(row.get('record_json') or '{}')
            except ValueError:
                loaded = {}
            record = loaded if isinstance(loaded, dict) else {}
            at = parse_time(row.get('created_at'))
            items.append(self._record(record, 'reply_copilot', self.chats_db.name, at,
                                      row.get('status') or 'unknown',
                                      record.get('usage', {}), record.get('requests'),
                                      model=record_model(record),
                                      api_config=record.get('api_config'),
                                      record_id='reply:' + str(row.get('id'))))
            items.extend(self._inspection_records('reply:' + str(row.get('id')), record, at,
                                                  record.get('model')))

        rows = load(self.chats_db,
                    'SELECT id,workspace_id,state,created_at,finished_at,record_json FROM workspace_tasks ORDER BY created_at DESC',
                    'workspace', '工作区任务')
        for row in rows:
            try:
                loaded = json.loads(row.get('record_json') or '{}')
            except ValueError:
                loaded = {}
            record = loaded if isinstance(loaded, dict) else {}
            at = parse_time(row.get('created_at'))
            items.append(self._record(record, 'workspace', self.chats_db.name, at,
                                      row.get('state') or 'unknown',
                                      record.get('usage', {}), record.get('requests'),
                                      model=record_model(record),
                                      api_config=record.get('api_config'),
                                      record_id='workspace:' + str(row.get('id'))))
            items.extend(self._inspection_records('workspace:' + str(row.get('id')), record, at))

        rows = load(self.chats_db,
                    "SELECT id,scope_id,kind,created_at,details FROM tulpa_history WHERE kind='automatic' ORDER BY created_at DESC",
                    'memory', 'Tulpa 记忆整理')
        for row in rows:
            try:
                loaded = json.loads(row.get('details') or '{}')
            except ValueError:
                loaded = {}
            details = loaded if isinstance(loaded, dict) else {}
            at = parse_time(row.get('created_at'))
            usage = details.get('usage') if isinstance(details.get('usage'), dict) else {}
            items.append(self._record(details, 'memory', self.chats_db.name, at, 'completed',
                                      usage, 1, model=details.get('model'), record_id='memory:' + str(row.get('id'))))

        # Use actual central receipts for calls without a linked local record.
        linked = {rid for item in items for rid in item['budget_reservation_ids']}
        ledger_path = self.data_dir / 'mcp-access.sqlite3'
        sources = (
            ('group_controller', "source IN ('controller','dsh_controller')", None, 'controller:'),
            ('growth_reflection', "source='memory'", 'personal_growth_reflection', 'growth-reflection:'),
        )
        for component, source_filter, purpose, record_prefix in sources:
            rows = load(ledger_path,
                        f'SELECT * FROM budget_reservations WHERE {source_filter} ORDER BY created DESC',
                        component, COMPONENT_LABELS[component] + '（中央结算）')
            for row in rows:
                rid = row['id']
                state = row['state']
                if rid in linked or state in ('RELEASED', 'EXPIRED'):
                    continue
                try:
                    detail = json.loads(row.get('detail') or '{}')
                except ValueError:
                    continue
                if not isinstance(detail, dict) or detail.get('phase') != 'model':
                    continue
                if purpose and detail.get('purpose') != purpose:
                    continue
                actual = state == 'COMMITTED' and bool(detail.get('receipt_at'))
                usage = clean_usage(detail.get('usage')) if actual else {}
                if actual:
                    usage['total_tokens'] = row['committed_tokens']
                usage['_budget_reservation_id'] = rid
                status = 'completed' if actual else 'pending'
                item = self._record(dict(usage_version=2), component, ledger_path.name,
                                    row['created'], status, usage, 1,
                                    model=detail.get('model'), record_id=record_prefix + rid)
                item['reserved_tokens'] = row['estimated_tokens'] if state == 'RESERVED' else 0
                item['pending_unknown_tokens'] = row['committed_tokens'] if state == 'COMMITTED' and not actual else 0
                items.append(item)

        pricing = self.pricing()
        for item in items:
            item['at_iso'] = iso(item['at']) if item['at'] is not None else None
            revision = self.price_for(item['at'], item.get('model'), pricing)
            if revision and not item['tokens_partial']:
                input_tokens = item.get('input_tokens')
                output_tokens = item.get('output_tokens')
                cost = 0.0
                priced = False
                if input_tokens is not None:
                    if item.get('cache_hit_tokens') is not None and item.get('cache_miss_tokens') is not None \
                            and not item['cache_partial'] \
                            and item['cache_hit_tokens'] + item['cache_miss_tokens'] == input_tokens \
                            and revision.get('cache_hit_per_million') is not None:
                        cost += (item['cache_hit_tokens'] * revision['cache_hit_per_million'] +
                                 item['cache_miss_tokens'] * revision['cache_miss_per_million']) / 1_000_000
                        item['cache_basis'] = 'split'
                    else:
                        cost += input_tokens * revision['input_per_million'] / 1_000_000
                        item['cache_basis'] = ('unsplit_conservative' if revision.get('cache_hit_per_million') is not None
                                               else 'input_rate')
                    priced = True
                if output_tokens is not None:
                    cost += output_tokens * revision['output_per_million'] / 1_000_000
                    priced = True
                if priced:
                    item['estimated_cost'] = cost
                    item['currency'] = pricing.get('currency') or 'CNY'
                    item['pricing_revision'] = revision.get('id')
        items.sort(key=lambda row: (row['at'] if row['at'] is not None else -1, row['id']), reverse=True)
        unsupported = [
            dict(id='external_agent', label='DSH / Codex / Claude 等外部 Agent',
                 state='unsupported', reason='外部进程直接调用模型，token 不经过 Tulpa，无法采集。'),
            dict(id='mcp_client_calls', label='外部 Agent 的 MCP 调用',
                 state='partial', reason='只记录调用次数与字符数，不记录模型 token。'),
            dict(id='historical_gaps', label='历史运行记录的采集缺口', state='partial',
                 reason='旧工作区、记忆等任务可能缺少独立用量回执；界面按已保存的回执展示。'),
        ]
        return dict(items=items, warnings=warnings, components=components,
                    unsupported=unsupported, pricing=pricing, generated_at=time.time())

    # ---- summary ---------------------------------------------------------
    def summary(self):
        data = self.records()
        now = time.time()
        local = datetime.fromtimestamp(now, TZ)
        today = local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        month = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()
        buckets = {name: self._blank() for name in WINDOWS}
        for item in data['items']:
            for name, start in (('today', today), ('month', month), ('all', 0)):
                if name == 'all' or (item['at'] is not None and start <= item['at'] <= now):
                    self._add(buckets[name], item)
        for name in WINDOWS:
            self._finish(buckets[name], data['pricing'].get('currency') or 'CNY')
        all_items = data['items']
        failures = [item for item in all_items if item['failed'] and not item['pending']]
        pending = [item for item in all_items if item['pending']]
        starts = [item['at'] for item in all_items if item['at'] is not None]
        currency = data['pricing'].get('currency') or 'CNY'
        ranges = {'today': buckets['today']}
        breakdowns = {}
        for name, days in RANGE_WINDOWS:
            start = today - (days - 1) * 86400
            if name != 'today':
                ranges[name] = self._window_bucket(all_items, start, now, currency)
            breakdowns[name] = dict(
                components=self._breakdown(
                    all_items, start, now, currency,
                    lambda item: item['component'] or 'unknown',
                    lambda key: COMPONENT_LABELS.get(key, key)),
                models=self._breakdown(
                    all_items, start, now, currency,
                    lambda item: item.get('model') or '',
                    lambda key: key or '未记录模型', limit=20))
        daily = self._daily_series(all_items, today, currency)
        return dict(
            generated_at=iso(now), timezone='Asia/Shanghai',
            currency=currency,
            coverage=dict(
                start=iso(min(starts)) if starts else None,
                records=len(all_items),
                components=data['components'],
                unsupported=data['unsupported'],
                failed_requests=sum(item['requests'] or 0 for item in failures),
                pending_requests=sum(item['requests'] or 0 for item in pending),
                unknown_time_records=sum(item['at'] is None for item in all_items),
                unknown_request_records=sum(item['requests'] is None for item in all_items),
                unknown_usage_records=sum(1 for item in all_items if item['usage_state'] == 'unknown'),
                reserved_tokens=sum(item.get('reserved_tokens', 0) for item in all_items),
                pending_unknown_tokens=sum(item.get('pending_unknown_tokens', 0) for item in all_items),
                note='仅聚合 Tulpa 已落盘的运行记录；不是账户账单、余额或完整供应商用量。'),
            summary=buckets,
            ranges=ranges,
            daily=daily,
            breakdowns=breakdowns,
            pricing=dict(configured=bool(data['pricing'].get('revisions')),
                         revisions=len(data['pricing'].get('revisions', [])),
                         currency=data['pricing'].get('currency') or 'CNY',
                         updated_at=data['pricing'].get('updated_at'),
                         note=data['pricing'].get('note'),
                         error=data['pricing'].get('error')),
            warnings=data['warnings'],
            notes=[
                'total_tokens 优先使用 API 实报值；缺失时仅在输入/输出都已知时相加，不重复累计缓存字段。',
                '未知用量保持 null，不显示为 0；缓存命中未上报时同样为 null。',
                '汇总为已知字段的小计；含部分上报或进行中记录时标记不完整。未知时间仅列入累计；未知模型不估价。',
                '金额是按本地价格配置估算，不能冒充账户实际账单或余额。',
            ])

    @staticmethod
    def _blank():
        return dict(records=0, requests=0, input_tokens=0, output_tokens=0,
                    cache_hit_tokens=0, cache_miss_tokens=0, total_tokens=0,
                    known_token_records=0, unknown_records=0, pending_records=0,
                    failed_records=0, cache_hit_known_records=0, cache_miss_known_records=0,
                    priced_records=0, unpriced_records=0, partial_cost_records=0,
                    partial_records=0, incomplete_records=0, unknown_request_records=0,
                    input_known_records=0, output_known_records=0, total_known_records=0,
                    estimated_cost=0.0)

    @staticmethod
    def _add(bucket, item):
        bucket['records'] += 1
        if item['requests'] is None:
            bucket['unknown_request_records'] += 1
        else:
            bucket['requests'] += item['requests']
        token_known = any(item.get(key) is not None for key in ('input_tokens', 'output_tokens', 'total_tokens'))
        if token_known:
            bucket['known_token_records'] += 1
            for key in ('input_tokens', 'output_tokens', 'total_tokens'):
                if item.get(key) is not None:
                    bucket[key] += item[key]
                    bucket[{'input_tokens':'input_known_records','output_tokens':'output_known_records',
                            'total_tokens':'total_known_records'}[key]] += 1
        if item['usage_state'] == 'unknown':
            bucket['unknown_records'] += 1
        if item['usage_state'] == 'partial':
            bucket['partial_records'] += 1
        if item['tokens_partial']:
            bucket['incomplete_records'] += 1
        if item['pending']:
            bucket['pending_records'] += 1
        if item['failed'] and not item['pending']:
            bucket['failed_records'] += 1
        for key, count in (('cache_hit_tokens', 'cache_hit_known_records'),
                           ('cache_miss_tokens', 'cache_miss_known_records')):
            if item.get(key) is not None:
                bucket[key] += item[key]
                bucket[count] += 1
        if item.get('estimated_cost') is not None:
            bucket['priced_records'] += 1
            bucket['estimated_cost'] += item['estimated_cost']
            if item.get('cache_basis') == 'unsplit_conservative':
                bucket['partial_cost_records'] += 1
        elif item['usage_state'] not in ('none', 'pending'):
            bucket['unpriced_records'] += 1

    @staticmethod
    def _finish(bucket, currency):
        for key, count in (('input_tokens','input_known_records'),('output_tokens','output_known_records'),
                           ('total_tokens','total_known_records')):
            if bucket[count] == 0:
                bucket[key] = None
            bucket.pop(count)
        if bucket['unknown_request_records'] == bucket['records'] and bucket['records']:
            bucket['requests'] = None
        if bucket['cache_hit_known_records'] == 0:
            bucket['cache_hit_tokens'] = None
        if bucket['cache_miss_known_records'] == 0:
            bucket['cache_miss_tokens'] = None
        bucket['tokens_partial'] = bucket['incomplete_records'] > 0
        bucket['cost_complete'] = (bucket['priced_records'] > 0 and bucket['unpriced_records'] == 0
                                   and bucket['partial_cost_records'] == 0 and not bucket['tokens_partial'])
        if bucket['priced_records'] == 0:
            bucket['estimated_cost'] = None
        else:
            bucket['estimated_cost'] = round(bucket['estimated_cost'], 12)
        bucket['currency'] = currency
        bucket.pop('cache_hit_known_records', None)
        bucket.pop('cache_miss_known_records', None)

    def _window_bucket(self, items, start, end, currency):
        bucket = self._blank()
        for item in items:
            at = item['at']
            if at is not None and start <= at <= end:
                self._add(bucket, item)
        self._finish(bucket, currency)
        return bucket

    def _daily_series(self, items, today_start, currency):
        days = {}
        earliest = today_start - (DAILY_DAYS - 1) * 86400
        for item in items:
            at = item['at']
            if at is None or at < earliest or at > today_start + 86400:
                continue
            day_start = datetime.fromtimestamp(at, TZ).replace(
                hour=0, minute=0, second=0, microsecond=0).timestamp()
            key = datetime.fromtimestamp(day_start, TZ).strftime('%Y-%m-%d')
            bucket = days.get(key)
            if bucket is None:
                bucket = days[key] = self._blank()
            self._add(bucket, item)
        output = []
        for offset in range(DAILY_DAYS - 1, -1, -1):
            start = today_start - offset * 86400
            date = datetime.fromtimestamp(start, TZ).strftime('%Y-%m-%d')
            bucket = days.get(date) or self._blank()
            self._finish(bucket, currency)
            output.append(dict(
                date=date, records=bucket['records'], requests=bucket['requests'],
                input_tokens=bucket['input_tokens'], output_tokens=bucket['output_tokens'],
                total_tokens=bucket['total_tokens'],
                cache_hit_tokens=bucket['cache_hit_tokens'],
                cache_miss_tokens=bucket['cache_miss_tokens'],
                estimated_cost=bucket['estimated_cost'],
                tokens_partial=bucket['tokens_partial']))
        return output

    def _breakdown(self, items, start, end, currency, key_func, label_func, limit=None):
        groups = {}
        for item in items:
            at = item['at']
            if at is None or not start <= at <= end:
                continue
            key = key_func(item)
            bucket = groups.get(key)
            if bucket is None:
                bucket = groups[key] = self._blank()
            self._add(bucket, item)
        rows = []
        for key, bucket in groups.items():
            self._finish(bucket, currency)
            rows.append(dict(
                id=key, label=label_func(key),
                records=bucket['records'], requests=bucket['requests'],
                input_tokens=bucket['input_tokens'], output_tokens=bucket['output_tokens'],
                total_tokens=bucket['total_tokens'],
                cache_hit_tokens=bucket['cache_hit_tokens'],
                cache_miss_tokens=bucket['cache_miss_tokens'],
                estimated_cost=bucket['estimated_cost'],
                tokens_partial=bucket['tokens_partial'],
                unpriced_records=bucket['unpriced_records'],
                partial_cost_records=bucket['partial_cost_records']))
        rows.sort(key=lambda row: (
            row['estimated_cost'] is None,
            -(row['estimated_cost'] or 0),
            row['total_tokens'] is None,
            -(row['total_tokens'] or 0),
            -row['records']))
        return rows[:limit] if limit else rows

    def requests_page(self, *, component='', model='', api_config='', source='', status='',
                      usage_state='', start=None, end=None, limit=50, offset=0):
        data = self.records()
        start_ts = parse_time(start)
        end_ts = parse_time(end)
        if (start not in (None, '') and start_ts is None) or (end not in (None, '') and end_ts is None):
            raise ValueError('筛选时间无效。')
        if start_ts is not None and end_ts is not None and start_ts > end_ts:
            raise ValueError('开始时间不能晚于结束时间。')
        rows = []
        for item in data['items']:
            if component and item['component'] != component:
                continue
            if source and item['source'] != source:
                continue
            if status and item['status'] != status:
                continue
            if usage_state and item['usage_state'] != usage_state:
                continue
            if model:
                if model == 'unknown' and item.get('model'):
                    continue
                if model != 'unknown' and (item.get('model') or '').casefold() != model.casefold():
                    continue
            if api_config:
                if api_config == 'unknown' and item.get('api_config'):
                    continue
                if api_config != 'unknown' and (item.get('api_config') or '').casefold() != api_config.casefold():
                    continue
            if start_ts is not None and (item['at'] is None or item['at'] < start_ts):
                continue
            if end_ts is not None and (item['at'] is None or item['at'] > end_ts):
                continue
            rows.append(public_record(item))
        total = len(rows)
        page = rows[offset:offset + limit]
        return dict(items=page, total=total, limit=limit, offset=offset,
                    has_more=offset + limit < total,
                    filters=dict(component=component or None, model=model or None,
                                 api_config=api_config or None, source=source or None,
                                 status=status or None, usage_state=usage_state or None,
                                 start=start, end=end),
                    note='历史记录没有保存模型/API 配置时，model 与 api_config 为 null；筛选不会根据当前配置猜测。')
