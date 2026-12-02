"""Explicit one-shot model trial: one reservation, at most one provider call.

The trial is deliberately outside the normal chat path: no retrieval, no
conversation context, no tools and no model iteration. It exists only to prove
that the saved model configuration can complete a real inference request.

Every accepted trial owns exactly one budget reservation whose ``call_id`` is
the caller's ``request_id``. A replay of the same id returns the original
state without sending another request, so double clicks cannot bill twice.
Cancellation is cooperative: the worker checks the flag before sending and the
in-flight async task is cancelled cleanly on its own event loop. Once a request
may have reached the provider, the outcome stays ``unknown`` instead of being
released as zero.
"""
import asyncio
import json
import re
import threading
import time
from urllib.parse import urlparse

import httpx

from . import model_provider
from .budget_ledger import BudgetError
from .budget_producer import begin_required_default, default_gate, estimate_tokens, usage_tokens

MAX_OUTPUT_TOKENS = 64
REQUEST_TIMEOUT = 30.0
CONNECT_TIMEOUT = 10.0
MAX_REPLY_CHARS = 400
PROMPT = ('这是一次连接测试。请只回复“连接正常”四个字，不要解释，'
          '不要引用聊天记录，也不要调用任何工具。')

_runs = {}
_runs_lock = threading.Lock()
ID_PATTERN = re.compile(r'[A-Za-z0-9_-]{8,64}')


class TrialError(ValueError):
    """Pre-flight refusal; nothing was reserved or sent."""

    def __init__(self, code, message, *, status=400, **extra):
        super().__init__(message)
        self.code, self.status, self.extra = code, status, extra


def _valid_id(value):
    return isinstance(value, str) and ID_PATTERN.fullmatch(value) is not None


def _trust_env(url):
    host = (urlparse(str(url or '')).hostname or '').lower()
    return not (host in ('localhost', '::1') or host.startswith('127.'))


async def _send_trial_request(url, payload, headers, trust_env, event, holder):
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(REQUEST_TIMEOUT, connect=CONNECT_TIMEOUT),
        follow_redirects=False,
        trust_env=trust_env,
    ) as client:
        loop = asyncio.get_running_loop()
        task = asyncio.create_task(client.post(url, json=payload, headers=headers))
        with _runs_lock:
            holder['loop'] = loop
            holder['task'] = task
            cancelled = event.is_set()
        if cancelled:
            task.cancel()
        try:
            return await task
        finally:
            with _runs_lock:
                holder.pop('task', None)
                holder.pop('loop', None)


def _payload(config):
    connection = model_provider.connection(config)
    caps = connection['capabilities']
    limit = 512 if (caps.get('thinking') == 'forced' or caps.get('default_thinking')) else MAX_OUTPUT_TOKENS
    payload, _ = model_provider.build_body(
        connection,
        [{'role': 'system', 'content': '你是连接测试端点，只回应用户给定的测试指令。'},
         {'role': 'user', 'content': PROMPT}],
        max_tokens=limit, stream=False)
    return payload


def _body(config, expected_revision, current_revision):
    if expected_revision != current_revision:
        raise TrialError('revision_conflict',
                         '模型设置在启动试聊前已发生变化，未发送任何请求；请重新读取设置后确认。',
                         status=409, current_revision=current_revision)
    if not all(config.get(key) for key in ('API_BASE', 'API_KEY', 'MODEL')):
        raise TrialError('not_configured', '尚未完整配置 API 地址、Key 与模型；未发送任何请求。')
    try:
        payload = _payload(config)
    except ValueError as exc:
        code = getattr(exc, 'code', 'address')
        raise TrialError(code, str(exc), status=400) from None
    return payload


def begin(root, body, config, current_revision, *, source='native_agent'):
    """Validate, reserve once and start the worker; never blocks on the network."""
    if (not isinstance(body, dict)
            or set(body) != {'request_id', 'settings_revision', 'confirm'}
            or body.get('confirm') is not True
            or not _valid_id(body.get('request_id'))
            or not isinstance(body.get('settings_revision'), str)):
        raise TrialError('invalid_request',
                         '试聊请求必须包含 request_id、settings_revision 和 confirm=true。')
    request_id = body['request_id']
    payload = _body(config, body['settings_revision'], current_revision)
    max_output_tokens = payload.get('max_tokens', MAX_OUTPUT_TOKENS)
    estimate = estimate_tokens(len(json.dumps(payload, ensure_ascii=False)), max_output_tokens)
    try:
        gate, reservation = begin_required_default(
            source=source, estimated_tokens=estimate, task_id='model_trial',
            call_id=request_id,
            detail={'model': config['MODEL'], 'path': 'model.trial', 'trial': True,
                    'settings_revision': current_revision, 'max_output_tokens': max_output_tokens})
    except BudgetError as exc:
        raise TrialError(exc.code, str(exc), status=exc.status, **exc.extra) from None
    if reservation.get('replayed'):
        return public(gate.ledger.by_call_id(request_id), replayed=True)
    gate.ledger.annotate(reservation['id'], dict(trial_state='starting', billed=False))
    event = threading.Event()
    holder = {}
    with _runs_lock:
        _runs[request_id] = dict(event=event, holder=holder)
    thread = threading.Thread(target=_worker, name='model-trial-'+request_id,
                              args=(gate, reservation['id'], request_id, config, payload,
                                    event, holder),
                              daemon=True)
    thread.start()
    return public(gate.ledger.by_call_id(request_id))


def _worker(gate, reservation_id, request_id, config, payload, event, holder):
    try:
        connection = model_provider.connection(config)
    except ValueError as exc:
        try:
            gate.release(reservation_id, reason='model_configuration', require_unstarted=True)
        except BudgetError:
            pass
        gate.ledger.annotate(reservation_id, dict(
            trial_state='failed', stage='configuration', billed=False,
            message=str(exc), finished_at=time.time()))
        with _runs_lock:
            _runs.pop(request_id, None)
        return
    base = connection['base_url']
    key = connection['key']
    try:
        if event.is_set():
            gate.release(reservation_id, reason='cancelled_before_send', require_unstarted=True)
            gate.ledger.annotate(reservation_id, dict(
                trial_state='cancelled', stage='cancelled', billed=False,
                message='已取消；模型请求未发送。', finished_at=time.time()))
            return
        gate.started(reservation_id)
        gate.ledger.annotate(reservation_id, dict(
            trial_state='running', stage='running', started_at=time.time()))
        response = asyncio.run(_send_trial_request(
            model_provider.chat_url(base),
            payload,
            model_provider.auth_headers(connection),
            _trust_env(base),
            event,
            holder,
        ))
        if event.is_set():
            # A late body must never be shown as success once the user cancelled.
            gate.unknown(reservation_id)
            gate.ledger.annotate(reservation_id, dict(
                trial_state='cancelled', stage='cancelled', billed=True,
                message='已取消；请求可能已到达供应商，用量标记为待核对。',
                finished_at=time.time()))
            return
        status = response.status_code
        if status in (401, 403):
            gate.unknown(reservation_id)
            gate.ledger.annotate(reservation_id, dict(
                trial_state='failed', stage='auth', billed=True,
                message='API Key 被拒绝；供应商可能已计费，用量标记为待核对。',
                finished_at=time.time()))
            return
        if status == 404:
            gate.unknown(reservation_id)
            gate.ledger.annotate(reservation_id, dict(
                trial_state='failed', stage='model', billed=True,
                message='接口或模型不存在；请检查模型名称与地址。用量标记为待核对。',
                finished_at=time.time()))
            return
        if status != 200:
            gate.unknown(reservation_id)
            gate.ledger.annotate(reservation_id, dict(
                trial_state='failed', stage='provider', status=status, billed=True,
                message=f'接口返回 HTTP {status}；未展示远端正文，用量标记为待核对。',
                finished_at=time.time()))
            return
        try:
            body = response.json()
            parsed = model_provider.parse_completion(body)
            if not parsed.get('protocol_valid'):
                raise ValueError('protocol')
            text = parsed['text']
        except (ValueError, TypeError, KeyError, IndexError):
            gate.unknown(reservation_id)
            gate.ledger.annotate(reservation_id, dict(
                trial_state='failed', stage='protocol', billed=True,
                message='供应商响应不符合约定格式；未展示原始正文，用量标记为待核对。',
                finished_at=time.time()))
            return
        usage = parsed['usage']
        gate.settle(reservation_id, usage)
        from .thought_traces import record_simple_completion
        if (not isinstance(text, str) or not text.strip()) and parsed['reasoning']:
            record_simple_completion(
                component='model_trial', source='model_trial', trigger='model_trial',
                model=connection['model'], parsed=parsed, outcome='incomplete', outcome_reason='reasoning_only',
                input_preview='模型试跑测试',
            )
            gate.ledger.annotate(reservation_id, dict(
                trial_state='failed', stage='response', billed=True,
                message='模型只返回了思考内容，没有可显示的回答；未把思考当成成功回复。',
                finished_at=time.time()))
            return
        if not isinstance(text, str) or not text.strip():
            record_simple_completion(
                component='model_trial', source='model_trial', trigger='model_trial',
                model=connection['model'], parsed=parsed, outcome='failed', outcome_reason='empty_reply',
                input_preview='模型试跑测试',
            )
            gate.ledger.annotate(reservation_id, dict(
                trial_state='failed', stage='response', billed=True,
                message='供应商返回了空内容，未记为成功。',
                finished_at=time.time()))
            return
        reply = text.strip()[:MAX_REPLY_CHARS]
        record_simple_completion(
            component='model_trial', source='model_trial', trigger='model_trial',
            model=connection['model'], parsed=parsed, outcome='replied',
            input_preview='模型试跑测试', output_preview=reply[:240],
        )
        choices = body.get('choices') if isinstance(body, dict) else None
        first_choice = choices[0] if isinstance(choices, list) and choices else {}
        gate.ledger.annotate(reservation_id, dict(
            trial_state='completed', stage='completed', billed=True,
            reply=reply, usage_tokens=usage_tokens(usage),
            truncated=(isinstance(first_choice, dict) and first_choice.get('finish_reason') == 'length'),
            message='试聊完成；该次推理已计入统一预算。',
            finished_at=time.time()))
    except asyncio.CancelledError:
        try:
            gate.unknown(reservation_id)
        except BudgetError:
            pass
        gate.ledger.annotate(reservation_id, dict(
            trial_state='cancelled', stage='cancelled', billed=True,
            message='已取消；请求可能已到达供应商，用量标记为待核对。',
            finished_at=time.time()))
    except httpx.HTTPError as exc:
        if event.is_set():
            try:
                gate.unknown(reservation_id)
            except BudgetError:
                pass
            gate.ledger.annotate(reservation_id, dict(
                trial_state='cancelled', stage='cancelled', billed=True,
                message='已取消；请求可能已到达供应商，用量标记为待核对。',
                finished_at=time.time()))
            return
        if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
            try:
                gate.release(reservation_id, reason='connect_failed')
                billed = False
            except BudgetError:
                billed = True
            gate.ledger.annotate(reservation_id, dict(
                trial_state='failed', stage='network', billed=billed,
                message=('连接失败，请求未发出，未计费。' if not billed
                         else '连接失败，但预留状态未知，请核对用量。'),
                finished_at=time.time()))
            return
        try:
            gate.unknown(reservation_id)
        except BudgetError:
            pass
        gate.ledger.annotate(reservation_id, dict(
            trial_state='unknown', stage='timeout', billed=True,
            message='请求超时或连接中断；供应商可能已计费，用量标记为待核对。',
            finished_at=time.time()))
    except BudgetError as exc:
        try:
            gate.release(reservation_id, reason='start_failed')
        except BudgetError:
            pass
        gate.ledger.annotate(reservation_id, dict(
            trial_state='failed', stage='budget', billed=False,
            message=f'未发送请求：{exc}', finished_at=time.time()))
    except Exception:
        try:
            gate.unknown(reservation_id)
        except BudgetError:
            pass
        gate.ledger.annotate(reservation_id, dict(
            trial_state='unknown', stage='internal', billed=True,
            message='试聊过程异常；用量标记为待核对。', finished_at=time.time()))
    finally:
        with _runs_lock:
            _runs.pop(request_id, None)


def public(row, *, replayed=False):
    if row is None:
        raise TrialError('not_found', '未找到该试聊请求。', status=404)
    detail = json.loads(row.get('detail') or '{}')
    if not detail.get('trial'):
        raise TrialError('not_found', '未找到该试聊请求。', status=404)
    state = detail.get('trial_state')
    ledger_state = row.get('state')
    if ledger_state != 'RESERVED' and state in ('starting', 'running'):
        # A worker that died may have left "running" behind. Once recovery has
        # committed the row as unknown (or released it), that label is stale.
        if detail.get('outcome') not in ('ok', 'usage_unknown'):
            state = None
    if not state:
        # After a restart the worker annotation may be missing; derive the
        # state from the ledger row so a recovered trial still reads back.
        if ledger_state == 'RESERVED':
            state = 'running' if detail.get('started') else 'starting'
        elif ledger_state == 'COMMITTED':
            state = 'completed' if detail.get('outcome') == 'ok' else 'unknown'
        elif ledger_state == 'RELEASED':
            state = ('cancelled' if str(detail.get('release_reason') or '').startswith('cancel')
                     else 'failed')
        else:
            state = 'unknown'
    billed = detail.get('billed')
    if billed is None:
        # A committed reservation may have reached the provider; only a
        # released one is known to be free.
        billed = row.get('state') == 'COMMITTED'
    stage = detail.get('stage') or state
    if stage in ('starting', 'running') and state not in ('starting', 'running'):
        stage = state
    result = dict(request_id=row.get('call_id') or '', state=state,
                  stage=stage, message=detail.get('message') or '',
                  billed=bool(billed), usage_tokens=detail.get('usage_tokens'),
                  model=detail.get('model') or '',
                  settings_revision=detail.get('settings_revision') or '',
                  started_at=detail.get('started_at'), finished_at=detail.get('finished_at'),
                  cancel_supported=row.get('state') == 'RESERVED' and not detail.get('started'),
                  retry_allowed=not bool(billed) and state in ('failed', 'cancelled'),
                  poll_after_ms=700)
    if detail.get('reply'):
        result['reply'] = detail['reply']
    if detail.get('truncated'):
        result['truncated'] = True
    if replayed:
        result['replayed'] = True
    return result


def status(request_id):
    gate = default_gate()
    if gate is None:
        raise TrialError('budget_gate_unavailable', '预算门禁未初始化，无法回读试聊。', status=503)
    if not _valid_id(request_id):
        raise TrialError('invalid_request', '试聊请求编号无效。')
    return public(gate.ledger.by_call_id(request_id))


def cancel(request_id):
    gate = default_gate()
    if gate is None:
        raise TrialError('budget_gate_unavailable', '预算门禁未初始化，无法取消试聊。', status=503)
    if not _valid_id(request_id):
        raise TrialError('invalid_request', '试聊请求编号无效。')
    row = gate.ledger.by_call_id(request_id)
    current = public(row)
    if row['state'] != 'RESERVED':
        return dict(current, cancelled=False)
    with _runs_lock:
        run = _runs.get(request_id)
        if run is not None:
            run['event'].set()
            loop = run['holder'].get('loop')
            task = run['holder'].get('task')
            if loop is not None and task is not None and not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(task.cancel)
                except RuntimeError:
                    pass
    if run is None:
        # The worker may have finished between the read above and this lock;
        # never rewrite a settled trial as cancelled.
        row = gate.ledger.by_call_id(request_id)
        if row is None or row['state'] != 'RESERVED':
            return dict(public(row), cancelled=False)
        # No worker in this process: either the request never left, or the
        # previous process died after sending it.
        detail = json.loads(row.get('detail') or '{}')
        if detail.get('started'):
            try:
                gate.unknown(row['id'])
            except BudgetError:
                pass
            gate.ledger.annotate(row['id'], dict(
                trial_state='unknown', stage='unknown', billed=True,
                message='原进程已结束且请求可能已发出，用量标记为待核对。',
                finished_at=time.time()))
        else:
            try:
                gate.release(row['id'], reason='cancelled_before_send', require_unstarted=True)
            except BudgetError:
                pass
            gate.ledger.annotate(row['id'], dict(
                trial_state='cancelled', stage='cancelled', billed=False,
                message='已取消；模型请求未发送。', finished_at=time.time()))
    return dict(public(gate.ledger.by_call_id(request_id)), cancelled=True)
