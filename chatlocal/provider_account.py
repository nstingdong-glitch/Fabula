"""Supplier-side account balance and sampled spend, kept apart from the token ledger.

This is deliberately not a second budget. The local token ledger answers "how
many tokens did Tulpa call and what would they cost at the local price list".
This module answers a different question: "what does the provider account say
right now, and how much did the balance drop during the sampling windows".

Balance deltas are evidence, not a bill. A closed app misses samples, grant
expiry is not usage, and a currency or key change resets the baseline without
inventing a spend. Failures keep the last successful reading and never turn an
unknown balance into zero. The API key is only used for the HTTPS request; the
ledger stores a short hash so two keys can be told apart without storing either.
"""
import hashlib
import json
import math
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .config import DATA, settings
from .normalize import TZ

TTL_SECONDS = 60
MIN_REFRESH_SECONDS = 5
FAILURE_RETRY_SECONDS = 60
REQUEST_TIMEOUT_SECONDS = 10.0
CONNECT_TIMEOUT_SECONDS = 4.0
USAGE_JUMP_LIMIT = 20.0
USAGE_JUMP_RATE = 5.0
MAX_AMOUNT = 10_000_000.0
PROVIDER_LABELS = {'deepseek': 'DeepSeek 开放平台', 'openrouter': 'OpenRouter'}
PROVIDER_URLS = {
    'deepseek': 'https://api.deepseek.com/user/balance',
    'openrouter': 'https://openrouter.ai/api/v1/credits',
}
LOW_BALANCE_DEFAULT = {'deepseek': 10.0, 'openrouter': 5.0}
LEDGER_VERSION = 1
LOCK = threading.RLock()
REFRESHING = set()
ATTEMPTS = {}


def safe_error(value):
    text=str(value or '')
    if re.fullmatch(r'HTTP [45][0-9]{2}',text):return text
    allowed=('该服务不提供余额接口','余额返回内容不是 JSON','余额返回结构异常','额度返回结构异常',
             '余额查询超时，请稍后刷新。','余额服务暂时无法连接，请稍后刷新。','余额查询暂时失败，请稍后刷新。')
    return text if text in allowed else '余额查询暂时失败，请稍后刷新。'


def request_error(exc):
    if isinstance(exc,(httpx.TimeoutException,TimeoutError)):
        return dict(ok=False,error='余额查询超时，请稍后刷新。',error_code='request_timeout')
    if isinstance(exc,httpx.TransportError):
        return dict(ok=False,error='余额服务暂时无法连接，请稍后刷新。',error_code='connect_failed')
    return dict(ok=False,error='余额查询暂时失败，请稍后刷新。',error_code='request_failed')


class ProviderAccountError(ValueError):
    def __init__(self, message, *, status=400):
        super().__init__(message)
        self.status = status


def iso(ts):
    return datetime.fromtimestamp(ts, TZ).isoformat(timespec='seconds')


def parse_time(value):
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=TZ)
    try:
        return parsed.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


def number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def provider_for(base):
    try:
        host = (urlparse(str(base or '')).hostname or '').lower()
    except ValueError:
        return ''
    if host == 'api.deepseek.com':
        return 'deepseek'
    if host in ('openrouter.ai', 'www.openrouter.ai'):
        return 'openrouter'
    return ''


def key_id_for(key):
    return hashlib.sha256(str(key).encode('utf-8')).hexdigest()[:16]


def _pick_deepseek(info):
    items = []
    for item in info if isinstance(info, list) else []:
        if not isinstance(item, dict):
            continue
        total = number(item.get('total_balance'))
        currency = str(item.get('currency') or '').strip().upper()
        if total is None or not currency:
            continue
        items.append(dict(total=total, currency=currency,
                          granted=number(item.get('granted_balance')),
                          topped_up=number(item.get('topped_up_balance'))))
    if not items:
        return None
    cny = [row for row in items if row['currency'] == 'CNY']
    positive = [row for row in items if row['total'] > 0]
    return ((cny and next((row for row in cny if row['total'] > 0), None))
            or (positive and positive[0])
            or (cny and cny[0])
            or items[0])


def query_balance(provider, key):
    """Return {ok, total, currency, granted, topped_up} or {ok: False, error}."""
    url = PROVIDER_URLS.get(provider)
    if not url:
        return dict(ok=False, error='该服务不提供余额接口')
    try:
        response = httpx.get(
            url,
            headers={'Authorization': 'Bearer ' + str(key), 'Accept': 'application/json'},
            timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
            follow_redirects=False,
        )
    except Exception as exc:  # never retain remote exception text
        return request_error(exc)
    if response.status_code != 200:
        return dict(ok=False, error='HTTP ' + str(response.status_code))
    try:
        data = response.json()
    except ValueError:
        return dict(ok=False, error='余额返回内容不是 JSON')
    if not isinstance(data, dict):
        return dict(ok=False, error='余额返回结构异常')
    if provider == 'deepseek':
        chosen = _pick_deepseek(data.get('balance_infos'))
        if chosen is None:
            return dict(ok=False, error='余额返回结构异常')
        return dict(ok=True, total=round(chosen['total'], 6), currency=chosen['currency'],
                    granted=(None if chosen['granted'] is None else round(chosen['granted'], 6)),
                    topped_up=(None if chosen['topped_up'] is None else round(chosen['topped_up'], 6)))
    body = data.get('data') if isinstance(data.get('data'), dict) else {}
    total = number(body.get('total_credits'))
    used = number(body.get('total_usage'))
    if total is None or used is None:
        return dict(ok=False, error='额度返回结构异常')
    return dict(ok=True, total=round(total - used, 6), currency='USD',
                granted=None, topped_up=None)


class ProviderAccount:
    def __init__(self, *, data_dir=None, config=None, query=None, clock=time.time):
        self.path = Path(data_dir or DATA) / 'provider-account.json'
        self._config = config or settings
        self._query = query or query_balance
        self.clock = clock

    # ---- ledger file ------------------------------------------------------
    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return dict(version=LEDGER_VERSION, sources={})
        if not isinstance(data, dict) or not isinstance(data.get('sources'), dict):
            return dict(version=LEDGER_VERSION, sources={})
        data['version'] = LEDGER_VERSION
        return data

    def _save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(self.path.name + '.%s.tmp' % os.getpid())
        try:
            temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(temp, self.path)
        finally:
            try:
                temp.unlink()
            except OSError:
                pass

    def _context(self):
        config = self._config() or {}
        provider = provider_for(config.get('API_BASE'))
        key = str(config.get('API_KEY') or '')
        source_id = provider + ':' + key_id_for(key) if provider and key else ''
        return provider, key, source_id

    # ---- read -------------------------------------------------------------
    def status(self):
        with LOCK:
            provider, key, source_id = self._context()
            source = self._load()['sources'].get(source_id, {}) if source_id else {}
            now = float(self.clock())
            today = datetime.fromtimestamp(now, TZ).strftime('%Y-%m-%d')
            sampled = parse_time(source.get('lastSampleAt'))
            age = None if sampled is None else max(0.0, now - sampled)
            balance = None
            if source.get('lastBalance') is not None and source.get('lastCurrency'):
                balance = dict(total=number(source.get('lastBalance')),
                               currency=source.get('lastCurrency'),
                               granted=number(source.get('lastGranted')),
                               topped_up=number(source.get('lastToppedUp')),
                               at=source.get('lastSampleAt'))
            same_day = source.get('date') == today
            threshold = number(source.get('lowThreshold'))
            if threshold is None:
                threshold = LOW_BALANCE_DEFAULT.get(provider, 10.0)
            low = bool(balance and balance['total'] is not None and threshold and threshold > 0 and balance['total'] <= threshold)
            if not provider:
                state = 'unsupported'
            elif not key:
                state = 'not_configured'
            elif balance is None:
                state = 'never_sampled'
            else:
                state = 'ok'
            error = safe_error(source['lastError']) if source.get('lastError') else ''
            history = source.get('history') if isinstance(source.get('history'), dict) else {}
            adjustments = source.get('adjustLog') if isinstance(source.get('adjustLog'), list) else []
            return dict(
                contract_version=LEDGER_VERSION,
                generated_at=iso(now),
                configured=bool(key),
                provider=provider or None,
                provider_label=PROVIDER_LABELS.get(provider, ''),
                supported=bool(provider),
                source_id=source_id or None,
                state=state,
                error=error,
                error_at=source.get('lastErrorAt') or None,
                balance=balance,
                today=dict(
                    date=today,
                    spent=(number(source.get('todayUsage')) or 0.0) if same_day else None,
                    adjusted=(number(source.get('todayAdjust')) or 0.0) if same_day else None,
                    reason=(source.get('lastAdjustWhy') or '') if same_day else '',
                    adjusted_at=(source.get('lastAdjustAt') or '') if same_day else '',
                ),
                history=[dict(date=day, amount=number(amount),currency=(source.get('historyCurrencies') or {}).get(day))
                         for day, amount in sorted(history.items())[-30:]],
                currency_history=source.get('currencyHistory') or [],
                last_sample_at=source.get('lastSampleAt') or None,
                age_seconds=age,
                ttl_seconds=TTL_SECONDS,
                stale=bool(sampled is None or age > TTL_SECONDS),
                should_refresh=bool(provider and key and (sampled is None or age >= TTL_SECONDS)),
                low=low,
                low_threshold=threshold,
            )

    def summary(self):
        """Small cached projection for the budget status; never performs I/O."""
        current = self.status()
        balance = current.get('balance') or {}
        return dict(
            configured=current['configured'],
            provider=current['provider'],
            provider_label=current['provider_label'],
            supported=current['supported'],
            state=current['state'],
            total=balance.get('total'),
            currency=balance.get('currency'),
            granted=balance.get('granted'),
            topped_up=balance.get('topped_up'),
            today_spent=(current.get('today') or {}).get('spent'),
            low=current['low'],
            low_threshold=current['low_threshold'],
            sampled_at=current.get('last_sample_at'),
            stale=current['stale'],
            error=current.get('error') or '',
        )

    # ---- refresh ----------------------------------------------------------
    def refresh(self):
        with LOCK:
            provider, key, source_id = self._context()
            if not provider or not key:
                return self.status()
            now = float(self.clock())
            data = self._load()
            source = data['sources'].get(source_id) or {}
            identity=(str(self.path.resolve()),source_id)
            if identity in REFRESHING:
                return dict(self.status(),refreshing=True)
            attempted=ATTEMPTS.get(identity,parse_time(source.get('lastAttemptAt')))
            if attempted is None:attempted=parse_time(source.get('lastSampleAt'))
            interval=FAILURE_RETRY_SECONDS if source.get('lastError') else MIN_REFRESH_SECONDS
            if attempted is not None and 0 <= now-attempted < interval:
                current = self.status()
                current['throttled'] = True
                current['retry_after_seconds']=max(1,int(interval-(now-attempted)))
                return current
            REFRESHING.add(identity)
            ATTEMPTS[identity]=now
            if len(ATTEMPTS)>256:
                for item in list(ATTEMPTS):
                    if item not in REFRESHING:
                        ATTEMPTS.pop(item,None)
                        if len(ATTEMPTS)<=128:break
        # Network I/O never holds the ledger lock: cached reads and local
        # threshold/calibration writes remain available during a slow refresh.
        try:
            try:result=self._query(provider,key)
            except Exception as exc:result=request_error(exc)
            if not isinstance(result,dict):result=dict(ok=False,error='余额返回结构异常')
            with LOCK:
                if self._context()!=(provider,key,source_id):
                    return dict(self.status(),discarded=True)
                data=self._load()
                source=dict(data['sources'].get(source_id) or {})
                source['lastAttemptAt']=iso(now)
                data['sources'][source_id]=source
                if not result.get('ok'):
                    source['lastError']=safe_error(result.get('error'))
                    source['lastErrorAt']=iso(now)
                    try:self._save(data)
                    except OSError:pass
                    return dict(self.status(),error=source['lastError'],error_at=source['lastErrorAt'])
                self._record(data,source_id,provider,key,result,float(self.clock()))
                self._save(data)
                return dict(self.status(),refreshed=True)
        finally:
            with LOCK:REFRESHING.discard(identity)

    def _record(self, data, source_id, provider, key, result, now):
        source = dict(data['sources'].get(source_id) or {})
        current_day = datetime.fromtimestamp(now, TZ).strftime('%Y-%m-%d')
        history = dict(source.get('history') or {})
        history_currencies=dict(source.get('historyCurrencies') or {})
        currency_history=list(source.get('currencyHistory') or [])[-60:]
        log = list(source.get('adjustLog') or [])[-20:]
        today_usage = number(source.get('todayUsage')) or 0.0
        today_adjust = number(source.get('todayAdjust')) or 0.0
        last_why = str(source.get('lastAdjustWhy') or '')
        last_at = str(source.get('lastAdjustAt') or '')
        if source.get('date') != current_day:
            if source.get('date') and today_usage:
                history[source['date']] = round(today_usage, 4)
                history_currencies[source['date']]=source.get('lastCurrency')
            history = dict(sorted(history.items())[-30:])
            today_usage = today_adjust = 0.0
            log = []
            last_why = last_at = ''
        total = number(result.get('total'))
        currency = str(result.get('currency') or '').upper()
        granted = number(result.get('granted'))
        topped_up = number(result.get('topped_up'))
        if total is None or not currency:
            raise ProviderAccountError('余额返回结构异常')
        previous = number(source.get('lastBalance'))
        previous_currency = source.get('lastCurrency')
        previous_key = str(source.get('lastKeyId') or '')
        current_key = key_id_for(key)
        skip_delta = (bool(source.get('skipNextDelta'))
                      and source.get('skipNextDeltaDate') == current_day)
        if previous_currency and previous_currency != currency:
            if source.get('date')==current_day and (today_usage or today_adjust):
                currency_history.append(dict(date=current_day,currency=previous_currency,
                                             amount=today_usage,adjusted=today_adjust))
            # The same source changed currency; old samples cannot be shown
            # under the new unit, so clear today's sample instead of relabelling.
            today_usage = today_adjust = 0.0
            log = []
            last_why = last_at = ''
        if (previous is not None and previous_currency == currency and not skip_delta
                and (not previous_key or previous_key == current_key)):
            delta = round(previous - total, 6)
            if delta > 0:
                previous_at = parse_time(source.get('lastSampleAt')) or now
                previous_day=datetime.fromtimestamp(previous_at,TZ).strftime('%Y-%m-%d')
                reason = ('跨日未观测的余额下降，无法归属到今天' if previous_day!=current_day else
                          balance_drop_reason(source, delta, granted, max(0.0, now - previous_at)))
                if reason:
                    today_adjust = round(today_adjust + delta, 4)
                    last_why = reason
                    last_at = iso(now)
                    log.append(dict(at=last_at, amount=round(delta, 4), why=reason))
                    log = log[-20:]
                else:
                    today_usage = round(today_usage + delta, 4)
        source.update(
            date=current_day,
            lastBalance=round(total, 6),
            lastCurrency=currency,
            lastGranted=(None if granted is None else round(granted, 6)),
            lastToppedUp=(None if topped_up is None else round(topped_up, 6)),
            lastKeyId=current_key,
            lastSampleAt=iso(now),
            todayUsage=round(today_usage, 4),
            todayAdjust=round(today_adjust, 4),
            history=history,
            historyCurrencies={day:history_currencies.get(day) for day in history},
            currencyHistory=currency_history[-60:],
            adjustLog=log,
            lastAdjustWhy=last_why,
            lastAdjustAt=last_at,
            updatedAt=iso(now),
            lastError='',
            lastErrorAt='',
            skipNextDelta=False,
            skipNextDeltaDate='',
        )
        if source.get('lowThreshold') is None:
            source['lowThreshold'] = LOW_BALANCE_DEFAULT.get(provider, 10.0)
        data['sources'][source_id] = source

    # ---- manual calibration and alert threshold ---------------------------
    def calibrate(self, body):
        if not isinstance(body, dict) or set(body) != {'amount'}:
            raise ProviderAccountError('校准只接受 amount。')
        amount = number(body.get('amount'))
        if amount is None or amount < 0 or amount > MAX_AMOUNT:
            raise ProviderAccountError('校准金额必须是 0 到 10,000,000 之间的数字。')
        with LOCK:
            provider, key, source_id = self._context()
            if not provider:
                raise ProviderAccountError('当前 API 地址不提供余额接口，无法校准。')
            if not key:
                raise ProviderAccountError('尚未配置 API Key，无法校准。')
            now = float(self.clock())
            today = datetime.fromtimestamp(now, TZ).strftime('%Y-%m-%d')
            data = self._load()
            source = dict(data['sources'].get(source_id) or {})
            if source.get('date') != today:
                history = dict(source.get('history') or {})
                if source.get('date') and number(source.get('todayUsage')):
                    history[source['date']] = round(number(source['todayUsage']), 4)
                source.update(date=today, todayUsage=0.0, todayAdjust=0.0, history=history,
                              adjustLog=[], lastAdjustWhy='', lastAdjustAt='',
                              skipNextDelta=True, skipNextDeltaDate=today)
            was = number(source.get('todayUsage')) or 0.0
            source['todayUsage'] = round(amount, 4)
            log = list(source.get('calibrateLog') or [])[-29:]
            log.append(dict(at=iso(now), was=round(was, 4), now=round(amount, 4)))
            source['calibrateLog'] = log
            source['updatedAt'] = iso(now)
            if source.get('lowThreshold') is None:
                source['lowThreshold'] = LOW_BALANCE_DEFAULT.get(provider, 10.0)
            data['sources'][source_id] = source
            self._save(data)
            current = self.status()
            current['calibrated'] = dict(was=round(was, 4), now=round(amount, 4))
            return current

    def set_threshold(self, body):
        if not isinstance(body, dict) or set(body) != {'threshold'}:
            raise ProviderAccountError('阈值只接受 threshold。')
        threshold = number(body.get('threshold'))
        if threshold is None or threshold < 0 or threshold > MAX_AMOUNT:
            raise ProviderAccountError('阈值必须是 0 到 10,000,000 之间的数字；0 表示关闭提醒。')
        with LOCK:
            provider, key, source_id = self._context()
            if not provider:
                raise ProviderAccountError('当前 API 地址不提供余额接口，无法保存阈值。')
            if not key:
                raise ProviderAccountError('尚未配置 API Key，无法保存阈值。')
            data = self._load()
            source = dict(data['sources'].get(source_id) or {})
            source['lowThreshold'] = round(threshold, 4)
            source['updatedAt'] = iso(float(self.clock()))
            data['sources'][source_id] = source
            self._save(data)
            return self.status()


def balance_drop_reason(source, delta, granted, gap_seconds):
    """Return '' when the drop can be counted as usage, or a human reason."""
    previous_granted = number(source.get('lastGranted'))
    if previous_granted and granted is not None and delta >= 0.5:
        gone = previous_granted - granted
        if (gone > 0 and gone >= delta - 0.05
                and granted <= max(0.05, previous_granted * 0.02)):
            return '赠送额度到期或被收回'
    limit = max(USAGE_JUMP_LIMIT, USAGE_JUMP_RATE * max(0.0, float(gap_seconds or 0.0)) / 3600.0)
    if delta > limit:
        return '一次下降 %.2f，超过 %.2f 的可信上限' % (delta, limit)
    return ''
