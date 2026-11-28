"""Wire real model calls to the budget ledger (reserve, settle, unknown).

The ledger owns rows; this module owns the call lifecycle:

    begin -> start (immediately before the network request) -> settle/release
                 \\-> crash: recover() counts started rows as pending unknown

No model path may treat a reservation as a charge: only ``settle`` records a
usage receipt. A request whose outcome is unknown is committed without a
receipt, so its estimate keeps counting and cannot be re-reserved under the
same call identity.
"""
import threading

from .budget_ledger import BudgetError

MODEL_CALL_TTL = 900
DEFAULT_ESTIMATE = 2048
_lock = threading.Lock()
_default = None
_managed = False


def estimate_tokens(payload_chars, max_tokens=None):
    """Conservative pre-request estimate; it is released or corrected on settle."""
    try:
        chars = max(0, int(payload_chars))
    except (TypeError, ValueError):
        chars = 0
    # Reserve the full requested output, with a conservative text bound.
    # Chinese is about one token per character; 2x avoids false rejection.
    estimate = max(1, chars * 2)
    try:
        cap = max(0, int(max_tokens or 0))
    except (TypeError, ValueError):
        cap = 0
    return estimate + (cap or DEFAULT_ESTIMATE)


def usage_tokens(usage):
    """Total tokens from a provider usage object, or None when unreported."""
    if not isinstance(usage, dict):
        return None
    total = usage.get('total_tokens')
    if type(total) is int and total >= 0:
        return total
    prompt = usage.get('prompt_tokens')
    completion = usage.get('completion_tokens')
    if type(prompt) is int and type(completion) is int and prompt >= 0 and completion >= 0:
        return prompt + completion
    return None


class ModelBudgetGate:
    def __init__(self, ledger, *, guard=None):
        self.ledger = ledger
        self.guard = guard

    def _check_control(self):
        """Run the runtime-control gate before any reservation or network call.

        ControlBlocked is a ValueError with a machine-readable ``code``. It is
        converted here so every caller only needs to handle BudgetError.
        """
        if self.guard is None:
            return
        try:
            self.guard()
        except BudgetError:
            raise
        except ValueError as exc:
            code = getattr(exc, 'code', None)
            if not code:
                raise
            extra = {}
            for name in ('revision', 'scope'):
                value = getattr(exc, name, None)
                if value is not None:
                    extra[name] = value
            raise BudgetError(code, str(exc), status=409, **extra) from None

    def begin(self, *, source, estimated_tokens, task_id='', call_id='', detail=None):
        """Check runtime control, then reserve before the request."""
        self._check_control()
        payload = dict(detail or {})
        payload['phase'] = 'model'
        return self.ledger.reserve_checked(
            source, estimated_tokens, task_id=task_id, call_id=call_id,
            ttl_seconds=MODEL_CALL_TTL, detail=payload,
            enforce_policy=True)

    def started(self, reservation_id):
        return self.ledger.start(reservation_id)

    def settle(self, reservation_id, usage):
        total = usage_tokens(usage)
        if total is None:
            return self.ledger.commit(reservation_id, outcome='usage_unknown')
        result = self.ledger.commit(reservation_id, total,
                                    receipt_at=float(self.ledger.clock()), outcome='ok')
        if isinstance(usage, dict):
            # Keep only provider counters, never text or request payloads.
            fields = {k: usage[k] for k in ('prompt_tokens', 'completion_tokens', 'total_tokens',
                      'prompt_cache_hit_tokens', 'prompt_cache_miss_tokens')
                      if type(usage.get(k)) is int and usage[k] >= 0}
            self.ledger.annotate(reservation_id, dict(usage=fields))
            usage['_budget_reservation_id'] = reservation_id
        return result

    def unknown(self, reservation_id):
        return self.ledger.commit(reservation_id, outcome='unknown')

    def release(self, reservation_id, reason='', *, require_unstarted=False):
        return self.ledger.release(reservation_id, reason=reason,
                                   require_unstarted=require_unstarted)

    def recover(self):
        return self.ledger.recover()


def set_default_gate(gate):
    global _default
    with _lock:
        _default = gate
    return gate


def default_gate():
    with _lock:
        return _default


def reset_default_gate():
    global _managed
    set_default_gate(None)
    with _lock:
        _managed = False


def set_managed_mode(value=True):
    """Mark this process as a managed runtime.

    Once marked, a missing gate is a hard error for every model producer:
    ``begin_default`` must not silently allow a request outside the ledger.
    """
    global _managed
    with _lock:
        _managed = bool(value)
    return _managed


def managed_mode():
    with _lock:
        return _managed


def begin_default(*, source, estimated_tokens, task_id='', call_id='', detail=None):
    """Reserve via the process gate; returns (gate, reservation) or (None, None).

    In a managed process a missing gate raises ``budget_gate_unavailable``
    (503) instead of letting the caller continue unledgered.
    """
    gate = default_gate()
    if gate is None:
        if managed_mode():
            raise BudgetError('budget_gate_unavailable', '预算门禁未初始化，已拒绝模型请求。',
                              status=503)
        return None, None
    return gate, gate.begin(source=source, estimated_tokens=estimated_tokens,
                            task_id=task_id, call_id=call_id, detail=detail)


def begin_required_default(*, source, estimated_tokens, task_id='', call_id='', detail=None):
    """Fail-closed reservation for CLI/standalone entries without a gate."""
    gate = default_gate()
    if gate is None:
        raise BudgetError('budget_gate_unavailable', '预算门禁未初始化，已拒绝模型请求。',
                          status=503)
    return gate, gate.begin(source=source, estimated_tokens=estimated_tokens,
                            task_id=task_id, call_id=call_id, detail=detail)


__all__ = ['BudgetError', 'ModelBudgetGate', 'begin_default', 'begin_required_default',
           'default_gate', 'estimate_tokens', 'managed_mode', 'reset_default_gate',
           'set_default_gate', 'set_managed_mode', 'usage_tokens']
