"""V1.2 controller client using the gateway-owned transport and receipts.

No model/QQ/DSH imports, retry loop, heartbeat thread, or token persistence.
Text dispatch can exercise the default simulated gateway. Actual transport
requires explicit opt-in and a server declaring real_transport.
"""
import collections
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid

BASELINE = 'B0-20261021-cbef025abc6d'
CONTRACT = '1.2'
PREFIX = '/api/admin/'


class RuntimeBlocked(RuntimeError):
    def __init__(self, code):
        self.code = str(code)
        super().__init__(self.code)


class SendUnknown(RuntimeBlocked):
    """The transport may have sent the message; never retry this event."""


class SendFailed(RuntimeBlocked):
    """The transport refused before sending; the message did not leave."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


class LoopbackAPI:
    def __init__(self, base_url, timeout=2):
        parsed = urllib.parse.urlsplit(base_url)
        if (parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', '::1')
                or parsed.username or parsed.password or parsed.query or parsed.fragment
                or parsed.path not in ('', '/')):
            raise ValueError('Runtime must use a literal loopback HTTP origin')
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def __call__(self, method, path, body=None):
        if not path.startswith(PREFIX) or '..' in path or '?' in path or '#' in path:
            raise ValueError('Invalid Runtime route')
        data = None if body is None else json.dumps(body).encode('utf-8')
        request = urllib.request.Request(self.base_url + path, data=data, method=method,
                                        headers={'Content-Type': 'application/json',
                                                 'X-Tulpa-UI': '1', 'X-ChatWeave-UI': '1'})
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                content = response.read(1024 * 1024 + 1)
                if len(content) > 1024 * 1024:
                    raise RuntimeBlocked('runtime_response_too_large')
                result = json.loads(content)
        except urllib.error.HTTPError as exc:
            try:
                code = json.loads(exc.read(8192)).get('error_code', 'runtime_rejected')
            except (ValueError, AttributeError):
                code = 'runtime_rejected'
            # Never expose request bodies, tokens, response detail, or retry a POST.
            raise RuntimeBlocked(code) from None
        except (OSError, ValueError):
            raise RuntimeBlocked('runtime_unavailable') from None
        if not isinstance(result, dict):
            raise RuntimeBlocked('runtime_invalid_response')
        return result


class DisabledTransport:
    """All old model/QQ/search entrypoints terminate here in managed mode."""
    def __getattr__(self, name):
        if name.startswith('_'):
            raise AttributeError(name)
        def blocked(*_args, **_kwargs):
            raise RuntimeBlocked('atomic_transport_gateway_required')
        return blocked


class UnifiedRuntime:
    def __init__(self, api, *, name, instance, account, allow_real_transport=False):
        self.api, self.name, self.instance, self.account = api, name, instance, str(account)
        self.deliver_callback = None
        self.engine = None
        self._token = None
        self.authz = ''
        self.runtime_revision = None
        self.leases = {}
        self._lock = threading.RLock()
        self._simulation_keys = collections.OrderedDict()
        self._pending_receipts = {}
        self.last_error = ''
        self.heartbeat_callback = None  # Embedded owner may use the same registry in process.
        self.allow_real_transport = allow_real_transport is True

    def _call(self, method, suffix, body=None):
        try:
            return self.api(method, PREFIX + suffix, body)
        except RuntimeBlocked as exc:
            self.last_error = exc.code
            raise
        except Exception:
            self.last_error = 'runtime_unavailable'
            raise RuntimeBlocked(self.last_error) from None

    def register(self):
        with self._lock:
            if self.engine is not None:
                raise RuntimeBlocked('already_registered')
            contract = self._call('GET', 'contract')
            caps = contract.get('capabilities', {})
            if (contract.get('contract_version') != CONTRACT or contract.get('baseline') != BASELINE
                    or not all(caps.get(k) is True for k in
                               ('engine_registry', 'dispatch_permits', 'dispatch_admission',
                                'activity_leases', 'simulated_transport', 'transport_gateway'))):
                raise RuntimeBlocked('contract_mismatch')
            if self.allow_real_transport and caps.get('real_transport') is not True:
                raise RuntimeBlocked('real_transport_not_enabled')
            row = self._call('POST', 'engines/register', dict(
                name=self.name, instance=self.instance, kind='controller', ttl_seconds=15,
                capabilities=dict(registration=True, activity_leases=True,
                                  simulated_dispatch=True, real_transport=self.allow_real_transport,
                                  model_requests=False, dsh_dispatch=False),
                metadata=dict(baseline=BASELINE, contract_version=CONTRACT,
                              coverage='partial; gateway wired, external acceptance pending')))
            self.engine, self._token = row['engine'], row['engine_token']
            self.authz = row['authorization_revision']
            self.runtime_revision = row['runtime_revision']
            return self.status()

    def _auth(self):
        if self.engine is None or not self._token:
            raise RuntimeBlocked('engine_not_registered')
        return dict(engine_token=self._token, generation=self.engine['generation'])

    def heartbeat(self):
        with self._lock:
            body = dict(self._auth(), authorization_revision=self.authz)
            callback = self.heartbeat_callback
            row = (callback(self.engine['id'],body) if callable(callback) else
                   self._call('POST', 'engines/' + self.engine['id'] + '/heartbeat', body))
            self.engine = row['engine']
            self.authz, self.runtime_revision = row['authorization_revision'], row['runtime_revision']
            return row

    def acquire(self, conversation):
        with self._lock:
            row = self._call('POST', 'leases/acquire', dict(
                self._auth(), engine_id=self.engine['id'], account=self.account,
                conversation=conversation, ttl_seconds=20))
            self.leases[conversation] = row['fencing_token']
            return row

    def release(self, conversation):
        with self._lock:
            fencing = self.leases.get(conversation)
            if not fencing:
                return dict(released=False, state='absent')
            row = self._call('POST', 'leases/release', dict(
                self._auth(), engine_id=self.engine['id'], account=self.account,
                conversation=conversation, fencing_token=fencing))
            self.leases.pop(conversation, None)
            return row

    def maintain(self, conversations):
        """Caller-owned lifecycle tick; no background thread is created here."""
        self.heartbeat()
        for conversation in conversations:
            self.acquire(conversation)

    def simulate(self, conversation, *, key, outcome='done'):
        """Exercise real backend stages with synthetic metadata, zero actual IO.

        Keys are one-use, including ambiguous failures. Never replay dispatch.
        The gateway alone owns receipts, including ambiguous acknowledgements.
        """
        if not isinstance(key, str) or not key or len(key) > 80:
            raise ValueError('A stable event key of 1..80 characters is required')
        if outcome not in ('done', 'failed', 'unknown'):
            raise ValueError('Invalid simulation outcome')
        if self.allow_real_transport:
            raise RuntimeBlocked('simulation_requires_simulated_gateway')
        return self._dispatch(conversation, key=key, payload=dict(
            kind='controller_simulation', simulation_outcome=outcome), expected_outcome=outcome)

    def deliver_text(self, conversation, *, key, text):
        """Gateway-only text dispatch; no local sender or caller-side receipt.

        The response is a real gateway receipt.  ``simulated`` is true whenever
        the server declares a simulated transport, so callers must not present
        it as a delivered QQ message.
        """
        from chatlocal.qq_faces import split_text_and_faces
        if not isinstance(text, str) or not text.strip() or len(text) > 8000:
            raise ValueError('Text must contain 1..8000 characters')
        if not isinstance(key, str) or not key or len(key) > 80:
            raise ValueError('A stable event key of 1..80 characters is required')
        payload = dict(kind='qq_message', text=text[:200],
                       segments=split_text_and_faces(text))
        return self._dispatch(conversation, key=key, payload=payload)

    def deliver_message(self, conversation, *, key, text='', image_url=None, reply_id=None,
                        mention_user_ids=(), image_sub_type=None, image_summary=None,
                        segments=None):
        """One QQ message with optional reply/mention/face/image/custom segments."""
        from chatlocal.qq_faces import split_text_and_faces
        if not isinstance(key, str) or not key or len(key) > 80:
            raise ValueError('A stable event key of 1..80 characters is required')
        if text and (not isinstance(text, str) or len(text) > 8000):
            raise ValueError('Text must contain at most 8000 characters')
        mentions = []
        if mention_user_ids is not None:
            if not isinstance(mention_user_ids, (list, tuple)):
                raise ValueError('mention_user_ids must be a list of QQ ids')
            for value in mention_user_ids:
                qq = str(value).strip()
                if (not qq.isascii() or not qq.isdigit()
                        or not 0 < int(qq) <= 10 ** 12):
                    raise ValueError('Mention targets must be numeric QQ ids')
                if qq not in mentions:
                    mentions.append(qq)
            if len(mentions) > 2:
                raise ValueError('At most two mention targets are allowed')
        if segments is not None:
            out_segments = list(segments)
        else:
            out_segments = []
            if reply_id is not None:
                out_segments.append(dict(type='reply', data=dict(id=str(reply_id))))
            out_segments.extend(dict(type='at', data=dict(qq=qq)) for qq in mentions)
            if text:
                out_segments.extend(split_text_and_faces(text))
            if image_url:
                if not isinstance(image_url, str) or not image_url.startswith(('http://', 'https://', 'base64://')):
                    raise ValueError('Image must be an http(s) or base64 URL')
                img_data = dict(file=image_url)
                if image_sub_type is not None:
                    img_data['sub_type'] = image_sub_type
                if image_summary is not None:
                    img_data['summary'] = image_summary
                out_segments.append(dict(type='image', data=img_data))
        if not out_segments:
            raise ValueError('A message needs text, an image, a mention or a reply target')
        return self._dispatch(conversation, key=key, payload=dict(
            kind='qq_message', text=(text or '')[:200] or None, segments=out_segments))

    @staticmethod
    def _normalize_action(action, params):
        """Validate and normalize safe QQ OneBot actions mapped to gateway categories."""
        if not isinstance(params, dict):
            raise ValueError('Action params must be an object')
        categories = {
            'send_poke': 'send',
            'set_msg_emoji_like': 'reactions',
            'set_group_reaction': 'reactions',
            'delete_msg': 'send',
            'send_group_forward_msg': 'send',
            'set_input_status': 'send',
            'send_like': 'send',
            'set_essence_msg': 'group_manage',
            'delete_essence_msg': 'group_manage',
            'add_custom_face': 'sticker_autocollect',
        }
        if action not in categories:
            raise ValueError('Unsupported QQ action')

        def check_id(val):
            s = str(val).strip()
            if not s.isascii() or not s.isdigit() or not 0 < int(s) <= 10 ** 12:
                raise ValueError('Action ids must be numeric QQ ids')
            return int(s)

        def check_mid(val):
            s = str(val).strip()
            digits = s[1:] if s.startswith('-') else s
            if not digits.isascii() or not digits.isdigit() or int(s) == 0 or abs(int(s)) > 2 ** 63:
                raise ValueError('Invalid message_id')
            return int(s)

        clean = {}
        if action == 'send_poke':
            if set(params) - {'user_id', 'group_id'} or 'user_id' not in params:
                raise ValueError('Invalid action params')
            clean['user_id'] = check_id(params['user_id'])
            if 'group_id' in params:
                clean['group_id'] = check_id(params['group_id'])
        elif action == 'set_msg_emoji_like':
            if set(params) - {'message_id', 'emoji_id', 'set'} or not {'message_id', 'emoji_id'} <= set(params):
                raise ValueError('Invalid action params')
            clean['message_id'] = check_mid(params['message_id'])
            eid = str(params['emoji_id']).strip()
            if not eid.isascii() or not eid.isdigit() or not 0 < len(eid) <= 16:
                raise ValueError('Invalid emoji_id')
            clean['emoji_id'] = eid
            toggled = params.get('set', True)
            if type(toggled) is not bool:
                raise ValueError('set must be bool')
            clean['set'] = toggled
        elif action == 'delete_msg':
            if set(params) - {'message_id', 'group_id'} or 'message_id' not in params:
                raise ValueError('Invalid action params')
            clean['message_id'] = check_mid(params['message_id'])
            if 'group_id' in params:
                clean['group_id'] = check_id(params['group_id'])
        elif action in ('set_essence_msg', 'delete_essence_msg'):
            if set(params) - {'message_id', 'group_id'} or 'message_id' not in params:
                raise ValueError('Invalid action params')
            clean['message_id'] = check_mid(params['message_id'])
            if 'group_id' in params:
                clean['group_id'] = check_id(params['group_id'])
        elif action == 'send_like':
            if set(params) - {'user_id', 'times'} or 'user_id' not in params:
                raise ValueError('Invalid action params')
            clean['user_id'] = check_id(params['user_id'])
            raw_times = params.get('times', 1)
            if isinstance(raw_times, bool) or not isinstance(raw_times, int):
                raise ValueError('times must be an integer')
            if not 1 <= raw_times <= 20:
                raise ValueError('times must be 1..20')
            clean['times'] = raw_times
        elif action == 'set_input_status':
            if set(params) - {'user_id', 'event_type'} or 'user_id' not in params:
                raise ValueError('Invalid action params')
            clean['user_id'] = check_id(params['user_id'])
            raw_ev = params.get('event_type', 1)
            if isinstance(raw_ev, bool) or not isinstance(raw_ev, int):
                raise ValueError('event_type must be an integer')
            if not 0 <= raw_ev <= 10:
                raise ValueError('event_type must be 0..10')
            clean['event_type'] = raw_ev
        elif action == 'send_group_forward_msg':
            if set(params) - {'group_id', 'messages'} or not {'group_id', 'messages'} <= set(params):
                raise ValueError('Invalid action params')
            clean['group_id'] = check_id(params['group_id'])
            nodes = params['messages']
            if not isinstance(nodes, list) or not 1 <= len(nodes) <= 25:
                raise ValueError('messages must contain 1..25 forward nodes')
            clean['messages'] = nodes
        elif action == 'set_group_reaction':
            if set(params) - {'group_id', 'message_id', 'code', 'is_add'} or not {'group_id', 'message_id', 'code'} <= set(params):
                raise ValueError('Invalid action params')
            clean['group_id'] = check_id(params['group_id'])
            clean['message_id'] = check_mid(params['message_id'])
            code = str(params['code']).strip()
            if not code.isascii() or not code.isdigit() or not 0 < len(code) <= 16:
                raise ValueError('Invalid reaction code')
            clean['code'] = code
            is_add = params.get('is_add', True)
            if type(is_add) is not bool:
                raise ValueError('is_add must be bool')
            clean['is_add'] = is_add
        elif action == 'add_custom_face':
            if set(params) != {'file'} or not isinstance(params.get('file'), str):
                raise ValueError('Invalid action params')
            file_val = params['file'].strip()
            if (not file_val
                    or any(ord(c) < 32 or ord(c) == 127 for c in file_val)
                    or not file_val.startswith(('http://', 'https://', 'base64://'))
                    or not file_val.split('://', 1)[1]):
                raise ValueError('file must be an http(s) or base64 URL')
            clean['file'] = file_val
        return categories[action], clean

    def deliver_action(self, conversation, *, key, action, params):
        """One non-message QQ action through the same permit and receipt path."""
        if not isinstance(key, str) or not key or len(key) > 80:
            raise ValueError('A stable event key of 1..80 characters is required')
        category, clean = self._normalize_action(action, params)
        return self._dispatch(
            conversation, key=key,
            payload=dict(kind='qq_action', text='', action=action,
                         action_params=clean),
            action=action, category=category,
            summary='Controller QQ action via managed gateway')

    def budget_begin(self, *, estimated_tokens, call_id='', task_id='', detail=None,
                     source='controller'):
        """Reserve controller/DSH model tokens in the shared ledger before a request."""
        if type(estimated_tokens) is not int or estimated_tokens < 1:
            raise ValueError('estimated_tokens must be a positive integer')
        if source not in ('controller', 'dsh_controller'):
            raise ValueError('unsupported budget source')
        return self._call('POST', 'usage/budget/model/begin', dict(
            estimated_tokens=estimated_tokens, call_id=call_id, task_id=task_id,
            source=source, detail=detail if isinstance(detail, dict) else {}))

    def _reservation(self, reservation_id):
        if (not isinstance(reservation_id, str) or not reservation_id
                or len(reservation_id) > 64 or '/' in reservation_id or '..' in reservation_id):
            raise ValueError('Invalid reservation id')
        return reservation_id

    def budget_start(self, reservation_id):
        rid = self._reservation(reservation_id)
        return self._call('POST', 'usage/budget/model/' + rid + '/start', {})

    def budget_settle(self, reservation_id, usage):
        rid = self._reservation(reservation_id)
        return self._call('POST', 'usage/budget/model/' + rid + '/settle',
                          dict(usage=usage if isinstance(usage, dict) else None))

    def budget_unknown(self, reservation_id):
        rid = self._reservation(reservation_id)
        return self._call('POST', 'usage/budget/model/' + rid + '/unknown', {})

    def budget_release(self, reservation_id, reason=''):
        rid = self._reservation(reservation_id)
        return self._call('POST', 'usage/budget/model/' + rid + '/release',
                          dict(reason=str(reason or 'request_not_started')))

    def _dispatch(self, conversation, *, key, payload, expected_outcome=None,
                  action=None, category='send', summary=None):
        with self._lock:
            # Mark before any POST: network loss must never trigger a new dispatch.
            if key in self._simulation_keys:
                raise RuntimeBlocked('dispatch_replay_blocked' if self.allow_real_transport
                                     else 'simulation_replay_blocked')
            while len(self._simulation_keys) >= 2048:
                self._simulation_keys.popitem(last=False)
            self._simulation_keys[key] = True
            self.heartbeat()
            self.acquire(conversation)
            if action is None:
                action = ('controller_simulation'
                          if payload.get('kind') == 'controller_simulation'
                          else 'controller_message')
            if summary is None:
                summary = ('Controller text via managed gateway'
                           if payload.get('kind') != 'controller_simulation'
                           else 'ISOLATED SIMULATION; no model, QQ or DSH transport')
            created = self._call('POST', 'dispatch/reserve', dict(
                engine_id=self.engine['id'], engine_token=self._token, account=self.account,
                conversation=conversation, action=action, category=category,
                automatic=True, idempotency_key=key, authorization_revision=self.authz,
                summary=summary))
            permit = created['permit']
            # A backend replay after process restart must not retransmit either.
            if created.get('replayed') or permit['state'] != 'RESERVED':
                raise RuntimeBlocked('dispatch_replay_requires_inspection')
            pid = permit['id']
            self._call('POST', 'dispatch/' + pid + '/permit', self._auth())
            admission = self._call('POST', 'dispatch/' + pid + '/transmit', self._auth())
            if (admission.get('stage') != 'admission' or admission.get('may_send') is not False
                    or admission.get('admission_granted') is not True
                    or not isinstance(admission.get('admission_token'), str)):
                raise RuntimeBlocked('invalid_admission_response')
            body = dict(self._auth(), admission_token=admission['admission_token'], payload=payload)
            delivered = (self.deliver_callback(pid, body) if self.deliver_callback
                         else self._call('POST', 'dispatch/' + pid + '/deliver', body))
            if delivered.get('delivered') is not True or delivered.get('replayed') is True:
                if delivered.get('state') in ('CANCELLED', 'EXPIRED'):
                    raise RuntimeBlocked('permit_closed')
                raise RuntimeBlocked('dispatch_replay_requires_inspection')
            receipt = delivered.get('receipt') or {}
            if receipt.get('recorded') is not True:
                raise RuntimeBlocked('dispatch_receipt_unconfirmed')
            permit = receipt.get('permit') or {}
            outcome = receipt.get('outcome')
            result = permit.get('result') or {}
            if (delivered.get('real_transport') is not self.allow_real_transport or
                    outcome not in ('done', 'failed', 'unknown') or
                    delivered.get('outcome') != outcome or
                    (expected_outcome is not None and outcome != expected_outcome) or
                    permit.get('state') != outcome.upper() or
                    result.get('simulated') is not (not self.allow_real_transport) or
                    result.get('real_transport') is not self.allow_real_transport or
                    (self.allow_real_transport and outcome == 'done' and
                     result.get('real_transport_started') is not True)):
                raise RuntimeBlocked('invalid_gateway_response')
            return dict(permit=permit, replayed=bool(receipt.get('replay')),
                        retry_allowed=False, real_transport=self.allow_real_transport,
                        simulated=not self.allow_real_transport,
                        outcome=outcome, state=permit.get('state'),
                        message_id=result.get('transport_receipt', {}).get('message_id'),
                        gateway='transport_gateway')

    def flush_receipt(self, permit_id):
        # The gateway now owns receipts. A controller must not manufacture one
        # after a lost deliver response or bypass the one-use send operation.
        raise RuntimeBlocked('gateway_owns_receipts')

    def engage_stop(self):
        # Do not serialize urgent stop behind lifecycle/dispatch network waits.
        return self._call('POST', 'runtime/emergency', dict(
            action='engage', operator='controller local administrator',
            reason='Controller emergency stop', idempotency_key=uuid.uuid4().hex))

    def assert_resume_allowed(self):
        # Controller cannot release a global stop or another component's pause.
        row = self.heartbeat()
        control = row['control']
        if control.get('emergency') or control.get('global_paused') or control.get('mode') != 'auto':
            raise RuntimeBlocked('central_control_blocks_resume')
        return row

    def ready_reason(self):
        """Empty when this controller may send; otherwise a machine-readable block."""
        try:
            row = self.heartbeat()
        except RuntimeBlocked as exc:
            return exc.code
        control = row.get('control') or {}
        if control.get('emergency'):
            return 'central_emergency_stop'
        if control.get('global_paused'):
            return 'central_global_pause'
        if control.get('mode') != 'auto':
            return 'central_mode_not_auto'
        return ''

    def control_check(self, *, conversation=None, categories=()):
        """Full pre-request gate for managed tools; empty means allowed.

        ``ready_reason`` only covers process-wide state. A managed search also
        needs its conversation pause, behavior switches and the authorization
        revision observed by this heartbeat. Without a conversation scope a
        caller cannot prove a group pause does not apply, so any active group
        pause refuses the request instead of searching for every group.
        """
        try:
            row = self.heartbeat()
        except RuntimeBlocked as exc:
            return exc.code
        except Exception:
            return 'runtime_unavailable'
        control = row.get('control') or {}
        if control.get('emergency'):
            return 'central_emergency_stop'
        if control.get('global_paused'):
            return 'central_global_pause'
        if control.get('mode') != 'auto':
            return 'central_mode_not_auto'
        if row.get('authorization_changed'):
            return 'authorization_changed'
        paused = tuple(control.get('paused_conversations') or ())
        if conversation:
            if conversation in paused:
                return 'central_conversation_pause'
            for item in control.get('scoped_switches') or ():
                if (item.get('scope_type') == 'group' and item.get('scope_id') == conversation
                        and item.get('category') in categories
                        and item.get('enabled') is False):
                    return 'behavior_disabled:' + str(item.get('category'))
        elif paused:
            return 'central_conversation_pause'
        switches = control.get('switches') or {}
        for category in categories:
            if switches.get(category) is False:
                return 'behavior_disabled:' + str(category)
        return ''

    def pause_global(self):
        return self._call('POST', 'runtime/pause', dict(
            scope_type='global', scope_id='', operator='controller local administrator',
            reason='Controller pause; release centrally before local resume',
            idempotency_key=uuid.uuid4().hex))

    def retire(self):
        with self._lock:
            if self.engine is None:
                return dict(changed=False)
            row = self._call('POST', 'engines/' + self.engine['id'] + '/retire',
                             dict(operator='controller', reason='Controller exit'))
            self._token = None
            self.leases.clear()
            return row

    def status(self):
        return dict(contract=CONTRACT, baseline=BASELINE,
                    engine_id=self.engine['id'] if self.engine else None,
                    generation=self.engine['generation'] if self.engine else None,
                    registered=bool(self._token), coverage='partial',
                    real_transport=bool(self._token and self.allow_real_transport),
                    lease_count=len(self.leases),
                    pending_receipts=len(self._pending_receipts), last_error=self.last_error,
                    gateway='transport_gateway', blocker='real_transport_not_accepted')


class GatewayTransport:
    """Controller sender facade over UnifiedRuntime; it never opens QQ itself.

    The controller keeps its existing call shape (``send``/``send_reply``/
    ``send_private_text``/``send_with_image``) so response decisions do not
    change, while every physical write is owned by the unified gateway.
    """

    def __init__(self, runtime, *, account, clock=None, reader=None, reply_groups=None):
        import time as _time
        self.runtime = runtime
        self.account = str(account)
        self.clock = clock or _time.time
        self.reader = reader
        self.reply_groups = None if reply_groups is None else {str(g) for g in reply_groups}
        self._event_context = threading.local()

    def can_reply(self, group):
        return self.reply_groups is None or str(group) in self.reply_groups

    def _require_reply(self, group):
        if not self.can_reply(group):
            raise SendFailed('group_read_only')

    def set_event(self, event):
        self._event_context.guard = getattr(event, 'send_guard', None)
        self._event_context.action_id = getattr(event, 'driver_action', '')
        self._event_context.event = (str(getattr(event, 'group', '') or ''),
                                     str(getattr(event, 'mid', '') or ''))
        self._event_context.attempt = 0
        self._event_context.defer_driver_completion = False

    def clear_event(self):
        self._event_context.guard = None
        self._event_context.action_id = ''
        self._event_context.event = ('', '')
        self._event_context.attempt = 0
        self._event_context.defer_driver_completion = False

    def check_event(self):
        check = getattr(self._event_context, 'guard', None)
        if check:
            check()

    def _key(self, purpose):
        group, mid = getattr(self._event_context, 'event', ('', ''))
        if not group or not mid:
            return (purpose + '-' + uuid.uuid4().hex)[:80]
        self._event_context.attempt += 1
        return (f'event:{group}:{mid}:{purpose}:{self._event_context.attempt}')[:80]

    def verify_identity(self):
        reason = self.runtime.ready_reason()
        if reason:
            raise RuntimeBlocked(reason)
        return True

    def _result(self, row):
        outcome = row.get('outcome') if isinstance(row, dict) else None
        if outcome == 'unknown':
            raise SendUnknown('send_unknown')
        if outcome != 'done':
            raise SendFailed('send_failed')
        return row.get('message_id') or row.get('permit', {}).get('id')

    def send(self, group, text):
        self._require_reply(group)
        return self._result(self.runtime.deliver_text(
            f'qq:group:{group}', key=self._key('send'), text=text))

    def send_reply(self, group, text, mid, mention_user_ids=()):
        self._require_reply(group)
        return self._result(self.runtime.deliver_message(
            f'qq:group:{group}', key=self._key('reply'), text=text, reply_id=mid,
            mention_user_ids=mention_user_ids))

    def send_mention(self, group, text, user_ids):
        self._require_reply(group)
        return self._result(self.runtime.deliver_message(
            f'qq:group:{group}', key=self._key('mention'), text=text,
            mention_user_ids=user_ids))

    @staticmethod
    def _action_receipt(row, *, extra=None):
        outcome = row.get('outcome') if isinstance(row, dict) else None
        permit_id = (row.get('permit') or {}).get('id') if isinstance(row, dict) else None
        receipt = ((row.get('permit') or {}).get('result') or {}).get('transport_receipt') if isinstance(row, dict) else None
        result = dict(
            permit_id=permit_id,
            simulated=bool(row.get('simulated')) if isinstance(row, dict) else False,
            retry_allowed=False,
        )
        if isinstance(receipt, dict):
            for k in ('message_id', 'forward_id', 'deleted'):
                if k in receipt and receipt[k] is not None:
                    result[k] = receipt[k]
        if extra:
            result.update(extra)
        if outcome == 'unknown':
            result.update(state='UNKNOWN', note='结果未知，请在 QQ 核对；不会自动重试。')
            return result
        if outcome != 'done':
            raise SendFailed('send_failed')
        result.update(state='SUCCEEDED')
        return result

    def send_poke(self, group, user_id):
        """Poke one current member; an UNKNOWN result is never success."""
        self._require_reply(group)
        uid = str(user_id).strip()
        if (not uid.isascii() or not uid.isdigit()
                or not 0 < int(uid) <= 10 ** 12):
            raise SendFailed('invalid_target')
        if self.member_present(group, uid) is not True:
            raise SendFailed('member_unverified')
        row = self.runtime.deliver_action(
            f'qq:group:{group}', key=self._key('poke'), action='send_poke',
            params=dict(group_id=int(group), user_id=int(uid)))
        return self._action_receipt(row)

    def send_emoji_reaction(self, group, mid, emoji_id, *, set_flag=True):
        """React to one verified message with a QQ system emoji ID; UNKNOWN never retries."""
        self._require_reply(group)
        m_str = str(mid).strip()
        digits = m_str[1:] if m_str.startswith('-') else m_str
        e_str = str(emoji_id).strip()
        if (not digits.isascii() or not digits.isdigit() or int(m_str) == 0
                or not e_str.isascii() or not e_str.isdigit() or not 0 < len(e_str) <= 16):
            raise SendFailed('invalid_target')
        row = self.runtime.deliver_action(
            f'qq:group:{group}', key=self._key('react'), action='set_msg_emoji_like',
            params=dict(message_id=int(m_str), emoji_id=e_str, set=bool(set_flag)))
        return self._action_receipt(row, extra=dict(emoji_id=e_str, set=bool(set_flag)))

    def delete_msg(self, target, mid):
        """Recall one own message in group or private conversation; UNKNOWN never retries."""
        t = str(target).strip()
        if t.startswith('private:'):
            uid = t.split(':', 1)[1]
            conv = f'qq:private:{uid}'
        else:
            self._require_reply(t)
            conv = f'qq:group:{t}'
        m_str = str(mid).strip()
        digits = m_str[1:] if m_str.startswith('-') else m_str
        if not digits.isascii() or not digits.isdigit() or int(m_str) == 0:
            raise SendFailed('invalid_target')
        params = dict(message_id=int(m_str))
        if not t.startswith('private:') and t.isdigit():
            params['group_id'] = int(t)
        row = self.runtime.deliver_action(
            conv, key=self._key('del'), action='delete_msg', params=params)
        return self._action_receipt(row)

    def send_forward(self, group, nodes):
        """Send one merged-forward message batch into a reply-enabled group."""
        self._require_reply(group)
        if not isinstance(nodes, list) or not 1 <= len(nodes) <= 25:
            raise SendFailed('invalid_forward')
        row = self.runtime.deliver_action(
            f'qq:group:{group}', key=self._key('fwd'), action='send_group_forward_msg',
            params=dict(group_id=int(group), messages=nodes))
        return self._action_receipt(row)

    def send_like(self, user_id, times=1, *, group=None):
        """Send QQ profile likes via the managed gateway."""
        uid = str(user_id).strip()
        if not uid.isascii() or not uid.isdigit() or not 0 < int(uid) <= 10 ** 12:
            raise SendFailed('invalid_target')
        if isinstance(times, bool) or not isinstance(times, int):
            raise SendFailed('invalid_target')
        t = max(1, min(times, 20))
        if group is not None and not str(group).startswith('private:'):
            self._require_reply(str(group))
            conv = f'qq:group:{group}'
        else:
            conv = f'qq:private:{uid}'
        row = self.runtime.deliver_action(
            conv, key=self._key('like'), action='send_like',
            params=dict(user_id=int(uid), times=t))
        return self._action_receipt(row)

    def set_input_status(self, user_id, event_type=1):
        """Signal private-chat typing status."""
        uid = str(user_id).strip()
        if not uid.isascii() or not uid.isdigit() or not 0 < int(uid) <= 10 ** 12:
            raise SendFailed('invalid_target')
        if isinstance(event_type, bool) or not isinstance(event_type, int):
            raise SendFailed('invalid_target')
        row = self.runtime.deliver_action(
            f'qq:private:{uid}', key=self._key('typing'), action='set_input_status',
            params=dict(user_id=int(uid), event_type=max(0, min(event_type, 10))))
        return self._action_receipt(row)

    def set_essence_msg(self, group, mid, *, remove=False):
        """Pin or unpin one group essence message."""
        self._require_reply(group)
        m_str = str(mid).strip()
        digits = m_str[1:] if m_str.startswith('-') else m_str
        if not digits.isascii() or not digits.isdigit() or int(m_str) == 0:
            raise SendFailed('invalid_target')
        action = 'delete_essence_msg' if remove else 'set_essence_msg'
        row = self.runtime.deliver_action(
            f'qq:group:{group}', key=self._key('ess'), action=action,
            params=dict(group_id=int(group), message_id=int(m_str)))
        return self._action_receipt(row)

    def fetch_ptt_text(self, mid):
        """Read-only speech-to-text transcript for one voice message ID."""
        reader = self.reader
        method = getattr(reader, 'fetch_ptt_text', None) if reader is not None else None
        if callable(method):
            try:
                return method(mid)
            except Exception:
                return None
        return None

    def send_image(self, group, url):
        self._require_reply(group)
        return self._result(self.runtime.deliver_message(
            f'qq:group:{group}', key=self._key('image'), image_url=url))

    def send_with_image(self, group, text, url):
        self._require_reply(group)
        return self._result(self.runtime.deliver_message(
            f'qq:group:{group}', key=self._key('image'), text=text, image_url=url))

    def send_private_text(self, qq, text):
        return self._result(self.runtime.deliver_text(
            f'qq:private:{qq}', key=self._key('private'), text=text))

    def read_quote(self, group, mid):
        """Read-only quote fetch; never a send and never fabricated."""
        reader = self.reader
        return reader.read_quote(group, mid) if reader is not None else None

    def member_present(self, group, qq):
        """Read-only current-member check; None means unavailable, never True."""
        reader = self.reader
        method = getattr(reader, 'member_present', None) if reader is not None else None
        if not callable(method):
            return None
        try:
            return method(group, qq)
        except Exception:
            return None

    def group_member_names(self, group):
        reader = self.reader
        if reader is None:raise ValueError('当前群成员名单不可用。')
        return reader.group_member_names(group)

    def fetch_face_details(self, limit):
        """Read-only sticker catalogue refresh; never a send."""
        reader = self.reader
        return reader.fetch_face_details(limit) if reader is not None else []

    def master_present(self, group, qq):
        """Read-only master membership check; None means unavailable/unknown."""
        reader = self.reader
        method = getattr(reader, 'master_present', None) if reader is not None else None
        return method(group, qq) if method is not None else None
