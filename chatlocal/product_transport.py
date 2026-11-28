"""Real product transport follows the current UI/managed OneBot binding.

Connections/identity probes happen outside the dispatch lock. Each nonblocking
write rechecks the pinned local binding inside the existing stop boundary.
Secrets and the private adapter remain in memory, never in a receipt.
"""
import time
from .message_sender import sender_config, QQSender, SendError
from .onebot_transport import OneBotTransport
from .snowluma_managed import guard


class ProductTransport:
    name = 'managed-onebot-http'
    is_real = True
    simulated = False

    def __init__(self, clock=time.time, config_factory=sender_config,
                 adapter_factory=OneBotTransport, verifier_factory=QQSender,
                 binding_wait_seconds=8, wait=time.sleep, monotonic=time.monotonic):
        self.clock = clock
        self.config_factory = config_factory
        self.adapter_factory = adapter_factory
        self.verifier_factory = verifier_factory
        self.binding_wait_seconds = binding_wait_seconds
        self.wait, self.monotonic = wait, monotonic

    def prepare(self, message, context):
        config = self.config_factory()
        try:
            # Managed connection() deliberately hides an endpoint while its
            # identity probe is pending. Reacquire before any handoff instead
            # of dropping an already generated reply on that transient empty
            # snapshot. Fresh identity and exact target checks still follow;
            # gateway start rechecks cancellation/stop after this read-only wait.
            deadline = self.monotonic() + self.binding_wait_seconds
            while not config.get('REPLY_ONEBOT_URL'):
                remaining = deadline - self.monotonic()
                if remaining <= 0:
                    break
                self.wait(min(.2, remaining))
                config = self.config_factory()
            if not config.get('REPLY_ONEBOT_URL'):
                raise SendError('QQ 接口未就绪；请在连接设置中连接 SnowLuma。未发送。')
            guard(config)  # Fresh remote identity verification outside every control lock.
            target = OneBotTransport._target(context)
            conversation = f"{target['account']}:{target['kind']}:{target['peer']}"
            self.verifier_factory(config=config).check_target(dict(
                platform='qq', conversation_id=conversation, conversation=conversation))
            adapter = self.adapter_factory(config['REPLY_ONEBOT_URL'],
                                           config.get('REPLY_ONEBOT_TOKEN', ''), clock=self.clock)
            handle = adapter.prepare(message, context)
            return dict(adapter=adapter, handle=handle, binding=dict(config),
                        id=handle.get('id'), attempted=False)
        except ValueError as exc:
            return dict(refused=True, attempted=False, error=str(exc)[:300])

    def discard(self, prepared):
        if prepared and not prepared.get('refused'):
            prepared['adapter'].discard(prepared['handle'])

    def begin(self, message, context):
        prepared = context['_prepared']
        if prepared.get('refused'):
            return prepared
        boundary = context['_write_guard']

        def pinned_write(operation):
            def check_and_write():
                if self.config_factory() != prepared['binding']:
                    raise SendError('QQ 连接或账号已变化，本次发送停止；结果需核对，不重试。')
                guard(prepared['binding'], fresh=False)  # Local only; never network under the lock.
                return operation()
            return boundary(check_and_write)

        prepared['adapter'].begin(message, dict(context, _prepared=prepared['handle'],
                                                _write_guard=pinned_write))
        prepared['attempted'] = bool(prepared['handle'].get('attempted'))
        return prepared

    def finish(self, prepared, context):
        if prepared.get('refused'):
            return dict(outcome='failed', simulated=False, transport=self.name,
                        error=prepared['error'], receipt=dict(refused=True, at=self.clock()))
        result = prepared['adapter'].finish(prepared['handle'], context)
        prepared['attempted'] = bool(prepared['handle'].get('attempted'))
        return result
