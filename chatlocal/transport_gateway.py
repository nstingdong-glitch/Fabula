"""Final transport gateway: admission, physical handoff and stop share one sequence.

The engine registry alone can prove that an admission was consumed, but an HTTP
client could call ``start`` and then wait arbitrarily long before opening a
socket.  That gap is what ACC-V12 BUG-003 left open.  This module closes it by
making the gateway, not the caller, own the last step:

1. Real adapters prepare/connect outside the sequence lock without writing
   application bytes. ``deliver`` then takes the lock and calls ``registry.start``.
   The admission is consumed only after the same transaction re-checks the
   unified control revision, authorization revision, engine generation and
   lease.
2. Immediately, still under the sequence lock, the configured transport's
   ``begin`` attempts a single nonblocking write (or its simulation). No caller
   code runs between "may_send" and the handoff, so a delay cannot be inserted.
3. The lock is released; remaining nonblocking writes each recheck the control,
   identity, revisions and lease under short guards. ``finish`` waits for the result, then the
   gateway writes a real receipt (done/failed/unknown).  ``unknown`` is never
   retried.
4. Emergency stop latches a process-local rejection before database IO or
   sequence cleanup. Its latch shares only the bounded socket-write boundary,
   never connection, buffering, backpressure or reply waits. ``stop_boundary``
   then cancels unconsumed admissions. A request with bytes already written is
   in flight; cancellation/unknown never promises remote retraction or retries.

``REAL_TRANSPORT_ENABLED`` stays ``False``: production uses simulation.
Explicit constructor opt-in is available for isolated adapter acceptance.
No socket, subprocess, model call or production database is created here.
"""
import json
import threading
import time

from .engine_registry import EngineBlocked

GATEWAY_SCHEMA = 1
REAL_TRANSPORT_ENABLED = False
MAX_PAYLOAD_CHARS = 8000
MAX_SUMMARY_CHARS = 200
OUTCOMES = ('done', 'failed', 'unknown')


class SimulatedTransport:
    """Records handoffs in memory; it never connects to anything."""

    name = 'simulated'
    is_real = False
    simulated = True

    def __init__(self, clock=time.time):
        self.clock = clock
        self.handoffs = []

    def begin(self, message, context):
        outcome = message.get('simulation_outcome', 'done')
        if outcome not in OUTCOMES:
            raise ValueError('Invalid simulated outcome')
        handle = dict(id=f'sim-{len(self.handoffs) + 1}', at=self.clock(), outcome=outcome)
        self.handoffs.append(dict(handle=dict(handle), message=json.loads(json.dumps(message)),
                                  context=dict(context)))
        return handle

    def finish(self, handle, context):
        return dict(outcome=handle['outcome'], simulated=True, transport=self.name,
                    receipt=dict(kind='simulated', at=self.clock()))


class TransportGateway:
    """Owns the executable send protocol and the shared stop sequence."""

    def __init__(self, registry, *, transport=None, control=None, clock=time.time,
                 allow_real=False):
        self.registry = registry
        self.control = control or getattr(registry, 'control', None)
        self.clock = clock
        self.transport = transport or SimulatedTransport(clock)
        # Explicit isolated opt-in only.  The production route never passes it,
        # so a real adapter cannot be wired there while the phase is closed.
        self.allow_real = allow_real is True
        # Runtime commands (including group pause/mode/switch changes) must
        # serialize with this short local handoff, not just global stop_boundary.
        self.sequence_lock = (self.control.command_lock if self.control is not None
                              else threading.RLock())
        self._check_transport()

    def _real(self):
        return bool(getattr(self.transport, 'is_real', True))

    def _check_transport(self):
        transport = self.transport
        real = self._real()
        if real and not (REAL_TRANSPORT_ENABLED or self.allow_real):
            raise ValueError('真实传输在当前阶段关闭：只允许模拟传输适配器。')
        if real and not callable(getattr(transport, 'prepare', None)):
            raise ValueError('真实传输必须提供无外发的 prepare 和非阻塞 begin。')
        if not real and not getattr(transport, 'simulated', False):
            raise ValueError('真实传输在当前阶段关闭：只允许模拟传输适配器。')
        for name in ('begin', 'finish'):
            if not callable(getattr(transport, name, None)):
                raise ValueError(f'传输适配器缺少 {name} 方法。')

    def status(self):
        real = self._real()
        return dict(
            schema=GATEWAY_SCHEMA, gateway='transport_gateway', attached=True,
            transport=str(getattr(self.transport, 'name', 'unknown')),
            simulated=not real,
            real_transport=real,
            deliver_route='/api/admin/dispatch/{permit_id}/deliver',
            sequence='consume admission and transport.begin under one lock; '
                     'stop_boundary takes the same lock before cancelling',
            retry_after_unknown=False,
            note='deliver 是唯一执行发送的入口；start 只消费准入，不能证明消息已发出。')

    def deliver(self, permit_id, body, *, guard=None):
        """Consume the admission and hand the message to the transport once."""
        allowed = {'engine_token', 'generation', 'admission_token', 'payload', 'summary'}
        if not isinstance(body, dict) or set(body) - allowed:
            raise EngineBlocked('invalid_argument', '最终派发字段无效。')
        message = body.get('payload')
        if not isinstance(message, dict) or not message:
            raise EngineBlocked('invalid_argument', 'payload 必须是非空对象。')
        encoded = json.dumps(message, ensure_ascii=False, sort_keys=True,
                             separators=(',', ':'))
        if len(encoded) > MAX_PAYLOAD_CHARS:
            # Original sticker bytes or merged-forward nodes have explicit
            # structural caps separate from ordinary text length.
            from .onebot_transport import MAX_FORWARD_NODES, image_file
            if (message.get('kind') == 'qq_action'
                    and message.get('action') == 'send_group_forward_msg'
                    and len(encoded) <= MAX_PAYLOAD_CHARS * 3
                    and isinstance((message.get('action_params') or {}).get('messages'), list)
                    and 1 <= len(message['action_params']['messages']) <= MAX_FORWARD_NODES):
                images = None
            elif message.get('kind') == 'qq_action' and message.get('action') == 'add_custom_face':
                images = [(message.get('action_params') or {}).get('file')]
            elif message.get('kind') == 'qq_message':
                images = [(s.get('data') or {}).get('file') for s in message.get('segments', [])
                          if isinstance(s, dict) and s.get('type') == 'image']
            else:
                images = []
            if images is not None:
                try:
                    if len(images) != 1:
                        raise ValueError()
                    value = image_file(images[0])
                    if not value.startswith('base64://') or len(encoded) - len(value) > MAX_PAYLOAD_CHARS:
                        raise ValueError()
                except (ValueError, TypeError, AttributeError):
                    raise EngineBlocked('invalid_argument', 'payload 超过最终发送上限或图片无效。') from None
        summary = body.get('summary', '')
        if not isinstance(summary, str) or len(summary) > MAX_SUMMARY_CHARS:
            raise EngineBlocked('invalid_argument', '摘要必须是最多 200 字符的字符串。')
        self._check_transport()
        stage_body = {key: body[key] for key in ('engine_token', 'generation', 'admission_token')
                      if key in body}
        with self.registry._read() as db:
            policy_row=db.execute('SELECT conversation FROM dispatch_permits WHERE id=?',(permit_id,)).fetchone()
        def product_guard():
            from .product_policy import check_private_target
            try:check_private_target(policy_row['conversation'] if policy_row else '')
            except ValueError as exc:
                with self.sequence_lock:self.registry.cancel(permit_id,reason='管理员私聊范围校验未通过')
                raise EngineBlocked('private_scope_denied',str(exc),status=403) from None
        product_guard()
        context = dict(gateway='transport_gateway', schema=GATEWAY_SCHEMA,
                       permit_id=permit_id)
        # Connections and request encoding must finish before taking the
        # sequence lock. A stop during preparation cancels the still-unconsumed
        # admission; no HTTP application bytes have been written yet.
        prepare = getattr(self.transport, 'prepare', None)
        prepared = None;preflight_started_at=None
        if callable(prepare):
            with self.registry._read() as db:
                row = db.execute('SELECT * FROM dispatch_permits WHERE id=?', (permit_id,)).fetchone()
            if row is None:
                raise EngineBlocked('permit_missing', '派发预留不存在。', status=404)
            if row['state'] == 'PERMITTED':
                if self.control is not None:
                    self.control.check(category=row['category'], conversation_id=row['conversation'])
                with self.registry._read() as db:
                    engine = db.execute('SELECT * FROM engines WHERE id=?', (row['engine_id'],)).fetchone()
                self.registry._verify(engine, stage_body.get('engine_token'),
                                      generation=stage_body.get('generation'), require_fresh=True)
                # This server timestamp is never accepted from the caller.
                # An admission valid when read-only preparation began may
                # finish slow identity checks; start still checks its exact
                # token, current generation, authorization, stop and lease.
                preflight_started_at=self.registry.clock()
                try:
                    prepared = prepare(message, dict(context, permit=dict(row)))
                except Exception as exc:
                    # No start/byte boundary has run for this delivery yet.
                    # Close only an unconsumed permit, under the same lock as
                    # start, so the controller can distinguish a definite
                    # refusal from a possibly delivered message. Never rewrite
                    # another concurrent handoff or its real UNKNOWN receipt.
                    with self.sequence_lock:
                        with self.registry._read() as db:
                            current=db.execute('SELECT state,transmit_at FROM dispatch_permits WHERE id=?',
                                               (permit_id,)).fetchone()
                        if current and current['state'] in ('RESERVED','PERMITTED') and not current['transmit_at']:
                            kind=type(exc).__name__
                            self.registry.cancel(permit_id,reason=f'传输准备失败（{kind}），尚未进入传输。')
                            raise EngineBlocked('transport_prepare_failed',
                                '传输准备失败，尚未发送；本条已取消，不自动重放。',
                                exception_type=kind) from None
                    raise

        def write_guard(operation):
            with self.sequence_lock:
                product_guard()
                if guard is not None:
                    guard()
                self.registry.check_inflight(permit_id, stage_body)
                if self.control is not None:
                    with self.control.local_stop.write_boundary():
                        return operation()
                return operation()

        with self.sequence_lock:
            try:product_guard()
            except EngineBlocked:
                if prepared is not None:self.transport.discard(prepared)
                raise
            # Business authorization/target/cancellation checks must run at the
            # actual handoff boundary, not just before creating a reservation.
            if guard is not None:
                try:
                    guard()
                except Exception:
                    self.registry.cancel(permit_id, reason='业务授权或目标检查未通过，取消未开始的派发')
                    if prepared is not None:
                        self.transport.discard(prepared)
                    raise
            try:
                entered = (self.registry.start(permit_id,stage_body) if preflight_started_at is None
                           else self.registry.start(permit_id,stage_body,preflight_started_at=preflight_started_at))
            except EngineBlocked as exc:
                if prepared is not None:
                    self.transport.discard(prepared)
                state = str((exc.extra or {}).get('state') or '')
                if exc.code != 'permit_closed' or state not in (
                        'DONE', 'FAILED', 'UNKNOWN', 'CANCELLED', 'EXPIRED'):
                    raise
                # A finished or stopped permit is an idempotent no-send result,
                # not a new transmission attempt.
                return dict(delivered=False, sent=False, stage='receipt', state=state,
                            permit={}, replayed=True, transport=str(getattr(self.transport, 'name', 'unknown')),
                            real_transport=self._real(), receipt=None,
                            note='派发已结束，本次不发送；真实结果以既有回执为准。')
            except Exception:
                if prepared is not None:
                    self.transport.discard(prepared)
                raise
            if not entered.get('may_send'):
                if prepared is not None:
                    self.transport.discard(prepared)
                return dict(delivered=False, sent=False, stage=entered.get('stage', 'receipt'),
                            permit=entered.get('permit', {}),
                            replayed=bool(entered.get('replayed')),
                            transport=str(getattr(self.transport, 'name', 'unknown')),
                            real_transport=self._real(), receipt=None,
                            note=('准入已消费过，本次不重复发送；真实结果以既有回执为准。'
                                  if entered.get('replayed') else
                                  '准入未在本入口消费，未开始任何发送。'))
            handoff, begin_error = None, ''
            try:
                handoff = self.transport.begin(
                    message, dict(context, permit=entered.get('permit') or {},
                                  summary=summary, at=self.clock(),
                                  _prepared=prepared, _write_guard=write_guard))
            except BaseException as exc:  # noqa: BLE001 - result must stay truthful
                begin_error = f'{type(exc).__name__}: {exc}'[:500]
        # The lock is released before waiting for a remote result.  A stop may
        # now observe TRANSMITTING; that is truthful because begin already ran.
        if handoff is None:
            return self._finish(permit_id, body, 'unknown', encoded, summary, None,
                                dict(begin_error=begin_error, handoff_started=False),
                                note='传输开始握手异常，按 UNKNOWN 记录，不自动重试。')
        try:
            outcome = self.transport.finish(handoff, dict(context, summary=summary))
        except BaseException as exc:  # noqa: BLE001
            outcome = dict(outcome='unknown', error=f'{type(exc).__name__}: {exc}'[:500])
        if not isinstance(outcome, dict) or outcome.get('outcome') not in OUTCOMES:
            outcome = dict(outcome='unknown', error='传输适配器返回了无效结果')
        detail = dict(handoff=(handoff.get('id') if isinstance(handoff, dict) else ''),
                      handoff_started=(handoff.get('attempted', True)
                                       if isinstance(handoff, dict) else True))
        if isinstance(outcome.get('receipt'), dict):
            detail['transport_receipt'] = outcome['receipt']
        return self._finish(permit_id, body, outcome['outcome'], encoded, summary,
                            outcome.get('error', ''), detail)

    def _finish(self, permit_id, body, outcome, encoded, summary, error, detail=None, *, note=''):
        real = self._real()
        result = dict(transport=str(getattr(self.transport, 'name', 'unknown')),
                      simulated=not real, payload_chars=len(encoded),
                      real_transport_started=bool(real and (detail or {}).get('handoff_started')),
                      payload_keys=sorted((body.get('payload') or {}).keys())[:20],
                      summary=summary, real_transport=real)
        result.update(detail or {})
        try:
            recorded = self.registry.receipt(permit_id, dict(
                engine_token=body.get('engine_token'), generation=body.get('generation'),
                outcome=outcome, result=result, error=str(error or '')[:1000]))
            receipt = dict(recorded=True, outcome=outcome, permit=recorded.get('permit'),
                           replay=bool(recorded.get('replayed')))
        except BaseException as exc:  # noqa: BLE001
            receipt = dict(recorded=False, outcome=outcome,
                           error=f'{type(exc).__name__}: {exc}'[:500],
                           note='发送已交接，但回执写入未获确认；请读取派发状态核对，禁止重发。')
        return dict(delivered=True, sent=(outcome == 'done'), stage='receipt',
                    outcome=outcome, receipt=receipt,
                    transport=result['transport'], real_transport=real,
                    note=(receipt.get('note') if not receipt['recorded'] else note) or
                         ('发送完成并已记录回执；不会重复发送。'
                                  if outcome == 'done' else
                                  '发送失败/未知已如实记录；不自动重试。'))

    def stop_boundary(self, *, reason='统一停止', operator=''):
        """Drain unconsumed admissions under the same lock used by deliver."""
        with self.sequence_lock:
            result = dict(self.registry.stop_boundary(reason=reason, operator=operator))
            result.update(schema=GATEWAY_SCHEMA, gateway='transport_gateway',
                          real_transport=self._real(),
                          note='停止与最终发送使用同一序列锁：停止返回后不会再开始新的发送；'
                               '已进入传输的消息如实报告，不声称撤回。')
            return result
