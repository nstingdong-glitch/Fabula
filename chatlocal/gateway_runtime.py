"""Process-wide unique transport gateway for every business send.

All approved UI replies, MCP text/segments/actions and the managed controller
use this single ``EngineRegistry`` / ``TransportGateway`` pair: reserve, permit,
transmit, one physical handoff, one receipt.  A second gateway in the same
process would mean a second sequence lock, so ``install`` is idempotent per
database file.

The transport is simulated unless an isolated opt-in is explicitly configured:

    TULPA_GATEWAY_TRANSPORT=onebot
    TULPA_GATEWAY_REAL=1
    TULPA_GATEWAY_ONEBOT_URL=http://127.0.0.1:<port>
    TULPA_GATEWAY_ONEBOT_TOKEN=<optional>

Missing any required item fails closed; no silent fallback to a real account.
"""
import json
import os
import threading
import time
import uuid
from pathlib import Path

from .engine_registry import EngineBlocked, EngineRegistry
from .mcp_access import MCPAccess
from .message_sender import QQSender, SendError, SendUncertain, sender_config
from .runtime_control import control_for
from .store import Store
from .transport_gateway import SimulatedTransport, TransportGateway

ENV_TRANSPORT = 'TULPA_GATEWAY_TRANSPORT'
ENV_REAL = 'TULPA_GATEWAY_REAL'
ENV_URL = 'TULPA_GATEWAY_ONEBOT_URL'
ENV_TOKEN = 'TULPA_GATEWAY_ONEBOT_TOKEN'
ENGINE_NAME = 'tulpa-host'
ENGINE_KIND = 'mcp_host'
ENGINE_INSTANCE = 'tulpa-app'
CONVERSATION_KINDS = ('group', 'direct', 'private')

_instances = {}
_instances_lock = threading.RLock()
# Windows byte-range locks are mandatory.  Lock one byte far past the owner
# metadata so another process can still read who owns the gateway.
LOCK_BYTE = 1 << 20


class GatewayOwnerConflict(SendError):
    """Another process already owns the one transport exit for this database."""

    def __init__(self, path, owner_pid=None):
        self.path = str(path)
        self.owner_pid = owner_pid
        super().__init__('统一发送网关已被另一个进程占用；未启动第二出口，未发送。',
                         code='gateway_owner_conflict')


class OwnerLock:
    """OS file lock held for the lifetime of the one gateway runtime.

    The kernel releases it when the process exits, including a crash, so no
    stale lock cleanup is needed and a new process may take over.
    """

    def __init__(self, path):
        self.path = Path(path)
        self.fd = None
        self.pid = os.getpid()
        self.acquired_at = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if os.name == 'nt':
                import msvcrt
                os.lseek(fd, LOCK_BYTE, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise GatewayOwnerConflict(self.path, self._read_pid()) from None
        try:
            self.acquired_at = time.time()
            payload = json.dumps(dict(pid=self.pid, acquired_at=self.acquired_at,
                                      database=str(self.path)),
                                 ensure_ascii=False).encode('utf-8')
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            os.write(fd, payload)
            os.fsync(fd)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        self.fd = fd
        return self

    def _read_pid(self):
        try:
            value = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        return value.get('pid') if isinstance(value, dict) else None

    def status(self):
        return dict(pid=self.pid, owner_pid=self._read_pid(),
                    acquired_at=self.acquired_at, lock_path=str(self.path))

    def release(self):
        fd, self.fd = self.fd, None
        if fd is None:
            return
        try:
            if os.name == 'nt':
                import msvcrt
                os.lseek(fd, LOCK_BYTE, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            try:
                os.close(fd)
            except OSError:
                pass


def _normalize_conversation(conversation):
    value = str(conversation or '').strip()
    parts = value.split(':')
    if len(parts) != 3 or parts[1] not in CONVERSATION_KINDS:
        raise SendError('目标会话必须形如 账号:group:群号 或 账号:direct:QQ号。')
    return value


def _address(target):
    """Resolve a UI/MCP target locally; remote verification stays in QQSender."""
    conversation = _normalize_conversation(
        (target or {}).get('conversation_id') or (target or {}).get('conversation') or '')
    account, kind, peer = conversation.split(':')
    kind = 'group' if kind == 'group' else 'direct'
    if not (account.isascii() and account.isdigit() and peer.isascii() and peer.isdigit()):
        raise SendError('目标会话缺少可靠的 QQ 账号或会话编号，未发送。')
    return dict(account=account, kind=kind, peer=peer, conversation=conversation,
                name=(target or {}).get('conversation') or conversation)


def configured_transport(clock=time.time):
    """Return (transport, allow_real) from explicit isolated environment only."""
    from .product_profile import installed
    if installed() and ENV_TRANSPORT not in os.environ:
        from .product_transport import ProductTransport
        return ProductTransport(clock), True
    mode = (os.environ.get(ENV_TRANSPORT) or 'simulated').strip().lower()
    real = (os.environ.get(ENV_REAL) or '').strip().lower() in ('1', 'true', 'yes', 'on')
    url = (os.environ.get(ENV_URL) or '').strip()
    token = os.environ.get(ENV_TOKEN) or ''
    if mode == 'simulated':
        if real or url:
            raise ValueError('设置了真实传输环境变量但 TULPA_GATEWAY_TRANSPORT 不是 onebot；拒绝装配。')
        return SimulatedTransport(clock), False
    if mode != 'onebot':
        raise ValueError('TULPA_GATEWAY_TRANSPORT 只能是 simulated 或 onebot。')
    if not real:
        raise ValueError('真实传输必须显式设置 TULPA_GATEWAY_REAL=1。')
    if not url:
        raise ValueError('真实传输必须设置 TULPA_GATEWAY_ONEBOT_URL。')
    from .onebot_transport import OneBotTransport
    return OneBotTransport(url, token, clock=clock), True


class GatewayRuntime:
    """Owns the one registry/gateway pair and the host engine identity."""

    def __init__(self, access, *, control=None, transport=None, allow_real=None,
                 clock=time.time, name=ENGINE_NAME, instance=ENGINE_INSTANCE):
        self.access = access
        self.control = control or control_for(access)
        self.clock = clock
        self.name, self.instance = name, instance
        self.registry = EngineRegistry(access, control=self.control, clock=clock)
        if transport is None:
            transport, real = configured_transport(clock)
            allow_real = real if allow_real is None else allow_real
        self.gateway = TransportGateway(self.registry, control=self.control,
                                        transport=transport,
                                        allow_real=bool(allow_real),
                                        clock=clock)
        self.control.attach_dispatch(self.gateway)
        self._engine = None
        self._lock = threading.RLock()

    def status(self):
        value = self.gateway.status()
        owner = getattr(self, 'owner_lock', None)
        value.update(engine_id=(self._engine or {}).get('id'),
                     engine_generation=(self._engine or {}).get('generation'),
                     owner=owner.status() if owner is not None else None)
        return value

    # ---- host engine identity -------------------------------------------
    def _register(self):
        row = self.registry.register(dict(
            name=self.name, kind=ENGINE_KIND, instance=self.instance,
            capabilities=dict(send=True, media=True, reactions=True, dispatch=True,
                              simulated=not self.gateway.status()['real_transport'])))
        engine = row['engine']
        return dict(id=engine['id'], token=row['engine_token'],
                    generation=engine['generation'], expires_at=engine['expires_at'])

    def ensure_engine(self, *, force=False):
        with self._lock:
            current = self._engine
            if current is not None and not force:
                if current['expires_at'] > self.clock():
                    try:
                        row = self.registry.heartbeat(current['id'], dict(
                            engine_token=current['token'], generation=current['generation']))
                        current.update(generation=row['engine']['generation'],
                                       expires_at=row['engine']['expires_at'])
                        return current
                    except EngineBlocked:
                        pass
                self._engine = None
            self._engine = self._register()
            return self._engine

    # ---- one executable send protocol -----------------------------------
    def dispatch(self, *, conversation, payload, automatic=False, idempotency_key='',
                 account=None, action='send_message', category='send', summary='', guard=None):
        began=time.perf_counter()
        conversation = _normalize_conversation(conversation)
        account = str(account or conversation.split(':')[0])
        if not (account.isascii() and account.isdigit() and int(account) > 0):
            raise SendError('派发缺少有效的发送账号。')
        key = idempotency_key if isinstance(idempotency_key, str) else ''
        if len(key) > 80:
            raise SendError('幂等编号过长，未发送。')
        if not key:
            key = 'send-' + uuid.uuid4().hex
        engine = self.ensure_engine()
        stage = dict(engine_token=engine['token'], generation=engine['generation'])
        if automatic:
            self.registry.acquire_lease(dict(
                engine_id=engine['id'], engine_token=engine['token'],
                generation=engine['generation'], account=account, conversation=conversation))
        reserved = self.registry.reserve(dict(
            engine_id=engine['id'], engine_token=engine['token'], account=account,
            conversation=conversation, action=action, category=category,
            automatic=automatic, idempotency_key=key,
            summary=(summary or '统一网关卡派发')[:200]))
        permit = reserved.get('permit') or {}
        permit_id = permit.get('id')
        if not permit_id or reserved.get('replayed') or permit.get('state') != 'RESERVED':
            return dict(permit_id=permit_id, state=permit.get('state'), outcome=None,
                        delivered=False, sent=False, replayed=True,
                        simulated=not self.gateway.status()['real_transport'],
                        real_transport=self.gateway.status()['real_transport'], receipt=None,
                        note='同一幂等编号已派发过；不重复发送，请核对既有回执。')
        try:
            self.registry.permit(permit_id, stage)
            admission = self.registry.transmit(permit_id, stage)
        except EngineBlocked as exc:
            return dict(permit_id=permit_id, state=str(exc.extra.get('state') or ''),
                        outcome=None, delivered=False, sent=False, replayed=False,
                        simulated=not self.gateway.status()['real_transport'],
                        real_transport=self.gateway.status()['real_transport'], receipt=None,
                        error=str(exc), note='派发在当前控制/授权/租约下未进入传输，未发送。')
        authorized=time.perf_counter()
        delivered = self.gateway.deliver(permit_id, dict(
            stage, admission_token=admission['admission_token'], payload=payload,
            summary=summary[:200]), guard=guard)
        receipt = delivered.get('receipt') or {}
        permit_row = receipt.get('permit') or {}
        return dict(permit_id=permit_id,
                    state=permit_row.get('state') or delivered.get('state'),
                    outcome=delivered.get('outcome'),
                    delivered=bool(delivered.get('delivered')),
                    sent=bool(delivered.get('sent')),
                    replayed=bool(delivered.get('replayed')),
                    simulated=not bool(delivered.get('real_transport')),
                    real_transport=bool(delivered.get('real_transport')),
                    receipt=receipt, timings=dict(authorization_ms=round((authorized-began)*1000),transport_and_receipt_ms=round((time.perf_counter()-authorized)*1000)), note=delivered.get('note', ''))


def _address_conversation(address):
    """Return account:kind:peer even when a remote verifier omitted it."""
    value = (address or {}).get('conversation')
    if value:
        return str(value)
    return '%s:%s:%s' % ((address or {}).get('account', ''),
                         (address or {}).get('kind', 'group'),
                         (address or {}).get('peer', ''))


class GatewaySender:
    """UI/MCP sender adapter: verify the confirmed target, then use the gateway.

    ``QQSender`` is only used for target/quote verification and never for the
    physical send.  When no OneBot endpoint is configured (simulated isolation),
    plain text/segments still pass locally; quote and mention sends require the
    remote identity check and are refused instead of being silently weakened.
    """

    def __init__(self, runtime, *, verifier_factory=QQSender):
        self.runtime = runtime
        self.verifier_factory = verifier_factory
        self._verifier = None
        self._verifier_checked = False
        self._lock = threading.RLock()

    @property
    def verifier(self):
        with self._lock:
            binding = sender_config()
            if not self._verifier_checked or binding != getattr(self, '_binding', None):
                self._verifier_checked = True
                self._binding = dict(binding)
                try:
                    self._verifier = (self.verifier_factory()
                                      if sender_config().get('REPLY_ONEBOT_URL') else None)
                except SendError:
                    self._verifier = None
            return self._verifier

    # ---- compatibility with MessageSender/QQSender callers --------------
    def check_target(self, target):
        verifier = self.verifier
        if verifier is not None:
            return verifier.check_target(target)
        return _address(target)

    def prepare(self, target, quote=False):
        verifier = self.verifier
        if verifier is None:
            if quote:
                raise SendError('引用原消息需要本机 OneBot 核对，当前未配置，未发送。')
            return _address(target)
        return verifier.prepare(target, quote)

    def prepare_chat(self, target, *, response_target=None, quote=False, mention_user_ids=()):
        verifier = self.verifier
        if verifier is None:
            if quote or mention_user_ids:
                raise SendError('引用/@ 需要本机 OneBot 核对，当前未配置，未发送。')
            return dict(_address(target), chat_send=True, response_target=response_target,
                        mention_user_ids=[], quote_id=None)
        return verifier.prepare_chat(target, response_target=response_target, quote=quote,
                                     mention_user_ids=mention_user_ids)

    def chat_targets(self, address, response_target, quote, mentions):
        verifier = self.verifier
        if verifier is None:
            if quote or mentions:
                raise SendError('引用/@ 需要本机 OneBot 核对，当前未配置，未发送。')
            return None
        return verifier.chat_targets(address, response_target, quote, mentions)

    def verify_chat_message(self, address, response_target):
        verifier = self.verifier
        if verifier is None:
            raise SendError('核对原消息需要本机 OneBot，当前未配置，未发送。')
        return verifier.verify_chat_message(address, response_target)

    def send(self, target, text, prepared, *, guard=None):
        prepared = dict(prepared or {})
        verifier = self.verifier
        if verifier is not None:
            plan = verifier.plan(target, text, prepared)
            address, segments = plan['address'], plan['segments']
            quote_id, mentions = plan['quote_id'], plan['mentions']
        else:
            address, quote_id, mentions = self._local_plan(target, prepared)
            if quote_id is not None or mentions:
                raise SendError('引用/@ 需要本机 OneBot 核对，当前未配置，未发送。')
            segments = [dict(type='text', data=dict(text=text))]
        if guard:
            guard()
        # ``text`` is a bounded human preview; the exact body stays in segments.
        result = self._dispatch(address, dict(kind='qq_message', text=text[:200],
                                             segments=segments), guard=guard)
        return self._receipt(target, text, segments, quote_id, prepared, result)

    def send_segments(self, target, segments, prepared=None, *, guard=None, text=''):
        began=time.perf_counter()
        prepared = dict(prepared or {})
        if not isinstance(segments, list) or not segments:
            raise SendError('没有可发送的消息内容，未发送。')
        verifier = self.verifier
        address = verifier.check_target(target) if verifier is not None else _address(target)
        identity_ms=round((time.perf_counter()-began)*1000)
        if all(k in prepared for k in ('account', 'kind', 'peer', 'name')) and any(
                address[k] != prepared[k] for k in ('account', 'kind', 'peer', 'name')):
            raise SendError('目标会话信息已变化，请重新确认，未发送。')
        if guard:
            guard()
        result = self._dispatch(address, dict(kind='qq_message', text=text[:200],
                                             segments=segments), guard=guard)
        receipt=self._receipt(target, text, segments, prepared.get('quote_id'), prepared, result)
        receipt['timings']=dict(result.get('timings') or {},identity_check_ms=identity_ms)
        return receipt

    def send_action(self, target, action, params, prepared=None, *, guard=None):
        verifier = self.verifier
        address = verifier.check_target(target) if verifier is not None else _address(target)
        if guard:
            guard()
        result = self._dispatch(address, dict(kind='qq_action', text='', action=action,
                                             action_params=params), guard=guard)
        self._require_done(result)
        permit = (result.get('receipt') or {}).get('permit') or {}
        transport_receipt = (permit.get('result') or {}).get('transport_receipt') or {}
        simulated = bool(result.get('simulated'))
        return dict(action=action, result=result.get('receipt'), permit_id=result.get('permit_id'),
                    simulated=simulated, real_transport=result.get('real_transport'),
                    transport_receipt=transport_receipt,
                    message_id=transport_receipt.get('message_id'),
                    forward_id=transport_receipt.get('forward_id'),
                    deleted=transport_receipt.get('deleted'),
                    emoji_id=transport_receipt.get('emoji_id'),
                    platform='qq', conversation_id=_address_conversation(address),
                    note=('统一网关模拟动作：未发送到真实 QQ。' if simulated else
                          'OneBot 已接受该动作；是否在客户端显示以实际状态为准。'))

    # ---- helpers --------------------------------------------------------
    @staticmethod
    def _require_done(result):
        if (result.get('delivered') and
                (result.get('receipt') or {}).get('recorded') is not True):
            raise SendUncertain('发送已交接但回执写入未获确认，请读取状态核对，禁止重发。')
        outcome = result.get('outcome')
        if outcome == 'unknown':
            raise SendUncertain('发送结果未知（超时、连接中断或回执无效）。请到 QQ 核对，本条禁止再次发送以免重复。')
        if outcome != 'done' or not result.get('sent'):
            error = (result.get('receipt') or {}).get('error') or result.get('note') or ''
            raise SendError(('发送未确认：' + str(error)) if error else '发送未确认，未重试。')

    def _local_plan(self, target, prepared):
        address = _address(target)
        if all(k in prepared for k in ('account', 'kind', 'peer', 'name')) and any(
                address[k] != prepared[k] for k in ('account', 'kind', 'peer', 'name')):
            raise SendError('目标会话信息已变化，请重新确认，未发送。')
        return address, prepared.get('quote_id'), list(prepared.get('mention_user_ids') or [])

    def _dispatch(self, address, payload, *, guard=None):
        from .onebot_transport import GROUP_ACTIONS
        action = payload.get('action') or 'send_message'
        category = ('group_manage' if action in GROUP_ACTIONS else
                    'sticker_autocollect' if action == 'add_custom_face' else
                    'reactions' if action in ('set_msg_emoji_like', 'set_group_reaction') else 'send')
        try:
            return self.runtime.dispatch(
                conversation=_address_conversation(address), account=address['account'],
                payload=payload, automatic=False, action=action, category=category,
                summary='用户已确认或 MCP 授权发送', guard=guard)
        except EngineBlocked as exc:
            raise SendError(str(exc)) from None
        except SendUncertain:
            raise
        except SendError:
            raise
        except ValueError as exc:
            raise SendError(str(exc)) from None

    def _receipt(self, target, text, segments, quote_id, prepared, result):
        self._require_done(result)
        outcome = result.get('outcome')
        if outcome == 'unknown':
            raise SendUncertain('发送结果未知（超时、连接中断或回执无效）。请到 QQ 核对，本条禁止再次发送以免重复。')
        if outcome != 'done' or not result.get('sent'):
            error = (result.get('receipt') or {}).get('error') or result.get('note') or ''
            raise SendError(('发送未确认：' + str(error)) if error else '发送未确认，未重试。')
        permit = (result.get('receipt') or {}).get('permit') or {}
        body = permit.get('result') or {}
        transport_receipt = body.get('transport_receipt') or {}
        receipt = dict(message_id=transport_receipt.get('message_id'),
                       conversation_id=(target or {}).get('conversation_id')
                       or (prepared or {}).get('conversation') or '',
                       timestamp=time.time(), content=text, quote_message_id=quote_id,
                       platform='qq', permit_id=result.get('permit_id'),
                       simulated=bool(result.get('simulated')),
                       real_transport=bool(result.get('real_transport')),
                       note=('统一网关模拟派发：未发送到真实 QQ。' if result.get('simulated')
                             else 'OneBot 已返回发送成功回执。协议发送可能不写入桌面 QQ 的本地记录；'
                                  '此回执不代表客户端已同步。'))
        if (prepared or {}).get('chat_send'):
            receipt.update(message_segments=segments,
                           mention_user_ids=(prepared or {}).get('mention_user_ids', []),
                           reply_to_event_id=((prepared or {}).get('response_target') or {}).get('event_id'),
                           segment_source='submitted_to_gateway',
                           display_note='以上为程序提交的消息段；引用/@ 的显示以实际客户端为准。')
        return receipt


def install(access=None, *, control=None, transport=None, allow_real=None, clock=time.time):
    """Install (or return) the one cross-process gateway for this database file."""
    access = access or MCPAccess(Store())
    path = Path(access.path).resolve()
    key = str(path).lower()
    with _instances_lock:
        runtime = _instances.get(key)
        if runtime is not None:
            return runtime
        owner = OwnerLock(path.with_suffix('.gateway.lock'))
        owner.acquire()
        try:
            runtime = GatewayRuntime(access, control=control, transport=transport,
                                     allow_real=allow_real, clock=clock)
        except Exception:
            owner.release()
            raise
        runtime.owner_lock = owner
        _instances[key] = runtime
        return runtime


def get(access=None):
    access = access or MCPAccess(Store())
    key = str(Path(access.path).resolve()).lower()
    with _instances_lock:
        return _instances.get(key)


def install_for_app(app, access=None):
    """Attach the singleton to a FastAPI app without creating a second one."""
    runtime = install(access)
    app.state.tulpa_gateway_runtime = runtime
    return runtime


def gateway_sender_for(platform):
    """Default UI/MCP sender factory; refuses when no gateway is installed."""
    if platform != 'qq':
        raise SendError('本版不支持微信发送。')
    runtime = get()
    if runtime is None:
        raise SendError('统一发送网关未初始化，未发送。')
    return GatewaySender(runtime)


def reset(access=None):
    """Test-only teardown; production never calls this."""
    access = access or MCPAccess(Store())
    key = str(Path(access.path).resolve()).lower()
    with _instances_lock:
        runtime = _instances.pop(key, None)
        owner = getattr(runtime, 'owner_lock', None)
        if owner is not None:
            owner.release()
        return runtime
