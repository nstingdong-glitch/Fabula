"""One short stage click = at most one bounded provider call.

A click is a tiny inference with no tools, no retrieval and no chat context.
Every refusal (busy, cooldown, no settings, revision conflict, paused, stop,
budget) ends in a deterministic local line with zero HTTP, so the character
still answers without spending anything.  A single budget reservation with the
request id as ``call_id`` makes double clicks and retries idempotent.
"""
import hashlib
import json
import re
import threading
import time
from urllib.parse import urlparse

import httpx

from .budget_ledger import BudgetError
from .budget_producer import begin_required_default, default_gate, estimate_tokens, usage_tokens

PARTS = ('head', 'hand', 'trunk')
EXPRESSIONS = ('常态微笑', '开心', '思考', '害羞', '得意', '困惑')
EMOTION_EXPRESSION = {'开心': '开心', '关注': '思考', '低落': '困惑',
                      '烦躁': '困惑', '平静': '常态微笑'}
LINES = {
    '常态微笑': ('嗯？叫我吗。', '我在呢，先看看你。', '唔……先不聊这个啦。'),
    '开心': ('嘿嘿，被你点到啦。', '今天也来戳我呀。'),
    '思考': ('让我想一下……', '这个得慢慢说。'),
    '害羞': ('别、别一直点啦。', '好啦好啦，知道你在。'),
    '得意': ('怎么样，还不错吧。', '哼哼，早就说了。'),
    '困惑': ('嗯……是有什么事吗？', '这会儿有点没反应过来。'),
}
COOLDOWN = 5.0
MAX_OUTPUT_TOKENS = 128
LINE_LIMIT = 60
REQUEST_TIMEOUT = 15.0
CONNECT_TIMEOUT = 5.0
ID_PATTERN = re.compile(r'[A-Za-z0-9_-]{8,64}')
PROMPT = ('你正在被轻点一下。用一句不超过四十字的中文口语回应，'
          '保持当前人格语气，不解释，不提问超过一次，不调用工具。')

_runs = {}
_runs_lock = threading.Lock()
_fallbacks = {}
_fallback_order = []


class StageError(ValueError):
    def __init__(self, code, message, *, status=400, **extra):
        super().__init__(message)
        self.code, self.status, self.extra = code, status, extra


def _valid_id(value):
    return isinstance(value, str) and ID_PATTERN.fullmatch(value) is not None


def _fallback_line(persona_id, primary, part, seed=''):
    expression = EMOTION_EXPRESSION.get(str(primary or ''), '常态微笑')
    pool = LINES[expression]
    digest = hashlib.sha256(f'{persona_id}|{primary}|{part}|{seed}'.encode('utf-8')).digest()
    line = pool[digest[0] % len(pool)]
    return expression, line


def _remember_fallback(result):
    with _runs_lock:
        _fallbacks[result['request_id']] = result
        _fallback_order.append(result['request_id'])
        while len(_fallback_order) > 200:
            _fallbacks.pop(_fallback_order.pop(0), None)


class StageInteraction:
    def __init__(self, *, clock=time.time):
        self.clock = clock
        self._lock = threading.Lock()
        self.inflight = None
        self.last_dispatch = 0.0

    # ---- shared refusal shape -----------------------------------------
    def _fallback(self, request_id, part, reason, *, persona_id='', persona_version=0,
                  emotion_snapshot=None):
        expression, line = _fallback_line(persona_id, (emotion_snapshot or {}).get('primary', '平静'),
                                          part, seed=request_id)
        result = dict(request_id=request_id, part=part, state='local_fallback', stage=reason,
                      reason=reason, line=line[:LINE_LIMIT], expression=expression,
                      persona_version=persona_version,
                      emotion_snapshot=emotion_snapshot or dict(primary='平静', source='local_default'),
                      billed=False, usage_tokens=None, cancel_supported=False,
                      poll_after_ms=0, model_calls=0,
                      note='本次未调用模型；本地回退台词由人格、情绪与部位确定性生成。')
        if len(line) > LINE_LIMIT:
            result['truncated'] = True
        _remember_fallback(result)
        return result

    def _preflight(self, config, current_revision, body, control):
        if not all(config.get(key) for key in ('API_BASE', 'API_KEY', 'MODEL')):
            return 'not_configured'
        base = str(config['API_BASE']).rstrip('/')
        parsed = urlparse(base)
        if (not parsed.hostname or parsed.username or parsed.password or parsed.query
                or parsed.fragment
                or (parsed.scheme != 'https'
                    and not (parsed.scheme == 'http'
                             and parsed.hostname in ('127.0.0.1', 'localhost', '::1')))):
            return 'address'
        if body.get('settings_revision') != current_revision:
            return 'revision_conflict'
        if control is not None:
            try:
                control.check(conversation_id=body.get('group_id') or None)
            except Exception as exc:
                code = getattr(exc, 'code', '') or ''
                return 'emergency_stop' if code == 'emergency_stop' else 'paused'
        return ''

    # ---- entry points ---------------------------------------------------
    def begin(self, body, config, current_revision, *, control=None, persona_version=0,
              emotion_snapshot=None):
        if (not isinstance(body, dict) or not _valid_id(body.get('request_id'))
                or set(body) - {'request_id', 'settings_revision', 'confirm', 'part',
                                'persona_id', 'expression', 'group_id', 'local_only'}
                or ('local_only' in body and type(body['local_only']) is not bool)
                or body.get('confirm') is not True
                or body.get('part') not in PARTS
                or not isinstance(body.get('settings_revision'), str)):
            raise StageError('invalid_request',
                             '点击互动需要 request_id、settings_revision、confirm=true 和 part。')
        request_id = body['request_id']
        part = body['part']
        persona_id = str(body.get('persona_id') or '')
        if body.get('local_only') is True:
            return self._fallback(request_id, part, 'local_only', persona_id=persona_id,
                                  persona_version=persona_version, emotion_snapshot=emotion_snapshot)
        gate = default_gate()
        if gate is None:
            return self._fallback(request_id, part, 'gate_unavailable', persona_id=persona_id,
                                  persona_version=persona_version, emotion_snapshot=emotion_snapshot)
        existing = gate.ledger.by_call_id(request_id)
        if existing is not None:
            return dict(self.public(existing), replayed=True)
        reason = self._preflight(config, current_revision, body, control)
        if reason:
            return self._fallback(request_id, part, reason, persona_id=persona_id,
                                  persona_version=persona_version, emotion_snapshot=emotion_snapshot)
        now = self.clock()
        payload = self._payload(config, part, persona_id)
        estimate = estimate_tokens(len(json.dumps(payload, ensure_ascii=False)), MAX_OUTPUT_TOKENS)
        detail = {'model': config['MODEL'], 'path': 'stage.interaction', 'trial': False,
                  'part': part, 'persona_version': persona_version,
                  'emotion': emotion_snapshot or {}, 'max_output_tokens': MAX_OUTPUT_TOKENS}
        # One critical section owns busy/cooldown, budget admission and the
        # inflight marker. Two different ids can no longer both reserve.
        with self._lock:
            if self.inflight is not None:
                return self._fallback(request_id, part, 'busy', persona_id=persona_id,
                                      persona_version=persona_version, emotion_snapshot=emotion_snapshot)
            if now - self.last_dispatch < COOLDOWN:
                return self._fallback(request_id, part, 'cooldown', persona_id=persona_id,
                                      persona_version=persona_version, emotion_snapshot=emotion_snapshot)
            try:
                gate, reservation = begin_required_default(
                    source='native_agent', estimated_tokens=estimate, task_id='stage_interaction',
                    call_id=request_id, detail=detail)
            except BudgetError as exc:
                reason = 'budget' if exc.code == 'budget_exceeded' else 'gate_unavailable'
                return self._fallback(request_id, part, reason, persona_id=persona_id,
                                      persona_version=persona_version, emotion_snapshot=emotion_snapshot)
            if reservation.get('replayed'):
                return dict(self.public(gate.ledger.by_call_id(request_id)), replayed=True)
            self.inflight = request_id
            self.last_dispatch = now
        event = threading.Event()
        holder = {}
        try:
            gate.ledger.annotate(reservation['id'], dict(stage_state='starting', billed=False,
                                                         part=part, persona_version=persona_version,
                                                         emotion=emotion_snapshot or {}))
            with _runs_lock:
                _runs[request_id] = dict(event=event, holder=holder)
            thread = threading.Thread(target=self._worker, name='stage-interaction-' + request_id,
                                      args=(gate, reservation['id'], request_id, part, config, payload,
                                            persona_version, emotion_snapshot or {}, event, holder),
                                      kwargs={'persona_id': persona_id},
                                      daemon=True)
            thread.start()
        except Exception:
            try:
                gate.release(reservation['id'], reason='worker_start_failed', require_unstarted=True)
            except Exception:
                pass
            try:
                gate.ledger.annotate(reservation['id'], dict(
                    stage_state='failed', stage='internal', billed=False,
                    message='互动启动失败；未发送模型请求。', finished_at=time.time()))
            except Exception:
                pass
            with self._lock:
                if self.inflight == request_id:
                    self.inflight = None
            with _runs_lock:
                _runs.pop(request_id, None)
            return self._fallback(request_id, part, 'internal', persona_id=persona_id,
                                  persona_version=persona_version, emotion_snapshot=emotion_snapshot)
        return dict(self.public(gate.ledger.by_call_id(request_id)), part=part,
                    persona_version=persona_version, poll_after_ms=700)

    @staticmethod
    def _payload(config, part, persona_id):
        from . import model_provider
        connection = model_provider.connection(config)
        payload, _ = model_provider.build_body(
            connection,
            [{'role': 'system', 'content': '你在扮演当前角色的一句话回应，只输出那一句话。'},
             {'role': 'user', 'content': f'{PROMPT}（部位：{part}；人格：{persona_id or "默认"}）'}],
            max_tokens=model_provider.output_budget(connection, MAX_OUTPUT_TOKENS),
            stream=False)
        return payload

    # ---- worker ---------------------------------------------------------
    def _worker(self, gate, reservation_id, request_id, part, config, payload,
                persona_version, emotion_snapshot, event, holder, persona_id=''):
        from . import model_provider
        try:
            connection = model_provider.connection(config)
        except ValueError:
            gate.release(reservation_id, reason='model_configuration', require_unstarted=True)
            gate.ledger.annotate(reservation_id, dict(
                stage_state='failed', stage='configuration', billed=False,
                message='模型配置无效；未发送请求。', finished_at=time.time()))
            with _runs_lock:
                _runs.pop(request_id, None)
            return
        base = connection['base_url']
        try:
            if event.is_set():
                gate.release(reservation_id, reason='cancelled_before_send', require_unstarted=True)
                gate.ledger.annotate(reservation_id, dict(
                    stage_state='cancelled', stage='cancelled', billed=False,
                    message='已取消；模型请求未发送。', finished_at=time.time()))
                return
            gate.started(reservation_id)
            gate.ledger.annotate(reservation_id, dict(stage_state='running', stage='running',
                                                      started_at=time.time()))
            client = httpx.Client(timeout=httpx.Timeout(REQUEST_TIMEOUT, connect=CONNECT_TIMEOUT),
                                  follow_redirects=False, trust_env=False)
            holder['client'] = client
            try:
                response = client.post(model_provider.chat_url(base), json=payload,
                                       headers={'Authorization': 'Bearer ' + connection['key']})
            finally:
                holder.pop('client', None)
                client.close()
            if event.is_set():
                gate.unknown(reservation_id)
                gate.ledger.annotate(reservation_id, dict(
                    stage_state='cancelled', stage='cancelled', billed=True,
                    message='已取消；请求可能已到达供应商，用量标记为待核对。',
                    finished_at=time.time()))
                return
            if response.status_code != 200:
                gate.unknown(reservation_id)
                gate.ledger.annotate(reservation_id, dict(
                    stage_state='unknown', stage='provider', status=response.status_code, billed=True,
                    message=f'接口返回 HTTP {response.status_code}；未展示远端正文，用量待核对。',
                    finished_at=time.time()))
                return
            try:
                body = response.json()
                parsed = model_provider.parse_completion(body)
                text = parsed['text']
            except (ValueError, TypeError, KeyError, IndexError):
                gate.unknown(reservation_id)
                gate.ledger.annotate(reservation_id, dict(
                    stage_state='unknown', stage='protocol', billed=True,
                    message='响应格式不符合约定；未展示原始正文，用量待核对。',
                    finished_at=time.time()))
                return
            if event.is_set():
                # The body arrived after the user cancelled; never show it.
                gate.unknown(reservation_id)
                gate.ledger.annotate(reservation_id, dict(
                    stage_state='cancelled', stage='cancelled', billed=True,
                    message='已取消；迟到正文已丢弃，用量待核对。',
                    finished_at=time.time()))
                return
            usage = parsed['usage'] if isinstance(body, dict) else None
            gate.settle(reservation_id, usage)
            from .thought_traces import record_simple_completion
            line = re.sub(r'\s+', ' ', str(text or '')).strip()
            if not line and parsed['reasoning']:
                record_simple_completion(
                    component='stage_interaction', source='stage', trigger='stage_tap',
                    model=connection['model'], parsed=parsed, outcome='incomplete', outcome_reason='reasoning_only',
                    input_preview=f'点击立绘：{part}（人格：{persona_id or "默认"}）',
                )
                gate.ledger.annotate(reservation_id, dict(
                    stage_state='failed', stage='response', billed=True,
                    message='模型只返回了思考内容，未当作角色台词。', finished_at=time.time()))
                return
            line = line or '嗯？'
            record_simple_completion(
                component='stage_interaction', source='stage', trigger='stage_tap',
                model=connection['model'], parsed=parsed, outcome='replied',
                input_preview=f'点击立绘：{part}（人格：{persona_id or "默认"}）',
                output_preview=line[:LINE_LIMIT],
            )
            truncated = len(line) > LINE_LIMIT
            expression = EMOTION_EXPRESSION.get(emotion_snapshot.get('primary'), '常态微笑')
            gate.ledger.annotate(reservation_id, dict(
                stage_state='completed', stage='completed', billed=True, line=line[:LINE_LIMIT],
                truncated=truncated, expression=expression, usage_tokens=usage_tokens(usage),
                message='互动完成；已计入统一预算。', finished_at=time.time()))
        except httpx.HTTPError as exc:
            if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
                try:
                    gate.release(reservation_id, reason='connect_failed')
                    billed = False
                except BudgetError:
                    billed = True
                gate.ledger.annotate(reservation_id, dict(
                    stage_state='failed', stage='network', billed=billed,
                    line=self._fallback_line_text(request_id, part, emotion_snapshot),
                    message='连接失败，请求未发出，未计费。' if not billed else '连接失败，用量待核对。',
                    finished_at=time.time()))
                return
            try:
                gate.unknown(reservation_id)
            except BudgetError:
                pass
            gate.ledger.annotate(reservation_id, dict(
                stage_state='unknown', stage='timeout', billed=True,
                message='请求超时或中断；供应商可能已计费。', finished_at=time.time()))
        except Exception as exc:
            try:
                gate.unknown(reservation_id)
            except BudgetError:
                pass
            gate.ledger.annotate(reservation_id, dict(
                stage_state='unknown', stage='internal', billed=True, error_type=type(exc).__name__,
                message='互动过程异常；用量待核对。', finished_at=time.time()))
        finally:
            with self._lock:
                if self.inflight == request_id:
                    self.inflight = None
            with _runs_lock:
                _runs.pop(request_id, None)

    @staticmethod
    def _fallback_line_text(request_id, part, emotion_snapshot):
        expression, line = _fallback_line('', (emotion_snapshot or {}).get('primary', '平静'),
                                          part, seed=request_id)
        return line

    # ---- read / cancel --------------------------------------------------
    def public(self, row, *, replayed=False):
        if row is None:
            raise StageError('not_found', '未找到该互动请求。', status=404)
        detail = json.loads(row.get('detail') or '{}')
        if detail.get('path') != 'stage.interaction':
            raise StageError('not_found', '未找到该互动请求。', status=404)
        state = detail.get('stage_state')
        if row.get('state') != 'RESERVED' and state in ('starting', 'running'):
            state = None
        if not state:
            if row.get('state') == 'RESERVED':
                state = 'running' if detail.get('started') else 'starting'
            elif row.get('state') == 'COMMITTED':
                state = 'completed' if detail.get('outcome') == 'ok' else 'unknown'
            elif row.get('state') == 'RELEASED':
                state = ('cancelled' if str(detail.get('release_reason') or '').startswith('cancel')
                         else 'failed')
            else:
                state = 'unknown'
        billed = detail.get('billed')
        if billed is None:
            billed = row.get('state') == 'COMMITTED'
        result = dict(request_id=row.get('call_id') or '', part=detail.get('part', ''),
                      state=state, stage=detail.get('stage') or state,
                      reason='' if state in ('starting', 'running', 'completed') else (detail.get('stage') or state),
                      line=detail.get('line', ''), expression=detail.get('expression', ''),
                      persona_version=detail.get('persona_version', 0),
                      emotion_snapshot=detail.get('emotion') or {},
                      billed=bool(billed), usage_tokens=detail.get('usage_tokens'),
                      cancel_supported=bool(row.get('state') == 'RESERVED' and not detail.get('started')),
                      poll_after_ms=700, message=detail.get('message') or '')
        if detail.get('truncated'):
            result['truncated'] = True
        if replayed:
            result['replayed'] = True
        return result

    def status(self, request_id):
        if not _valid_id(request_id):
            raise StageError('invalid_request', '互动请求编号无效。')
        with _runs_lock:
            cached = _fallbacks.get(request_id)
        if cached is not None:
            return dict(cached, cached=True)
        gate = default_gate()
        if gate is None:
            raise StageError('gate_unavailable', '预算门禁未初始化，无法回读互动。', status=503)
        return self.public(gate.ledger.by_call_id(request_id))

    def cancel(self, request_id):
        if not _valid_id(request_id):
            raise StageError('invalid_request', '互动请求编号无效。')
        with _runs_lock:
            cached = _fallbacks.get(request_id)
        if cached is not None:
            # A local line owns no reservation, so cancelling is a no-op replay.
            return dict(cached, cancelled=False)
        gate = default_gate()
        if gate is None:
            raise StageError('gate_unavailable', '预算门禁未初始化，无法取消互动。', status=503)
        row = gate.ledger.by_call_id(request_id)
        if row is None:
            with _runs_lock:
                cached = _fallbacks.get(request_id)
            if cached is not None:
                return dict(cached, cancelled=False)
            raise StageError('not_found', '未找到该互动请求。', status=404)
        current = self.public(row)
        if row['state'] != 'RESERVED':
            return dict(current, cancelled=False)
        with _runs_lock:
            run = _runs.get(request_id)
            if run is not None:
                run['event'].set()
                client = run['holder'].get('client')
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
        if run is None:
            row = gate.ledger.by_call_id(request_id)
            if row is None or row['state'] != 'RESERVED':
                return dict(self.public(row), cancelled=False)
            detail = json.loads(row.get('detail') or '{}')
            if detail.get('started'):
                try:
                    gate.unknown(row['id'])
                except BudgetError:
                    pass
                gate.ledger.annotate(row['id'], dict(
                    stage_state='unknown', stage='unknown', billed=True,
                    message='原进程已结束且请求可能已发出，用量待核对。',
                    finished_at=time.time()))
            else:
                try:
                    gate.release(row['id'], reason='cancelled_before_send', require_unstarted=True)
                except BudgetError:
                    pass
                gate.ledger.annotate(row['id'], dict(
                    stage_state='cancelled', stage='cancelled', billed=False,
                    message='已取消；模型请求未发送。', finished_at=time.time()))
        return dict(self.public(gate.ledger.by_call_id(request_id)), cancelled=True)
