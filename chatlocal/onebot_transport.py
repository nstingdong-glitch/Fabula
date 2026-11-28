"""Executable OneBot v11 HTTP adapter for the final transport gateway.

This is the real-transport path behind ``TransportGateway``.  It is constructed
only by an explicit, isolated opt-in; the production runtime route keeps the
simulated adapter and ``REAL_TRANSPORT_ENABLED`` stays ``False``.

``prepare`` buffers HTTP bytes and connects outside control locks without
writing application bytes. ``begin`` attempts one nonblocking socket write at
the guarded send boundary. ``finish`` checks the same guards before each
remaining nonblocking write, waits outside control locks, and maps
the OneBot response to ``done``/``failed``/``unknown``.  Nothing is ever
retried: after a request was attempted, every transport error, timeout, non-2xx
response, non-zero ``retcode`` or missing ``message_id`` is ``unknown``.
"""
import base64
import binascii
import http.client
import json
import math
import re
import ssl
import threading
import time
from urllib.parse import urlparse

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_TEXT_CHARS = 8000
MAX_IMAGE_BYTES = 6 * 1024 * 1024


def image_file(value):
    """Bounded original bytes or the existing bounded remote reference."""
    if not isinstance(value, str):
        raise ValueError('图片地址无效。')
    if value.startswith('base64://'):
        data = value[9:]
        if not data or len(data) > 4 * ((MAX_IMAGE_BYTES + 2) // 3):
            raise ValueError('图片超过单张 6 MiB 上限。')
        try:
            raw = base64.b64decode(data, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError('图片 base64 格式无效。') from None
        if not raw or len(raw) > MAX_IMAGE_BYTES:
            raise ValueError('图片为空或超过单张 6 MiB 上限。')
    elif len(value) > 4000 or not value.startswith(('http://', 'https://')):
        raise ValueError('图片只接受 http(s) 或 base64 地址。')
    return value
MAX_SEGMENTS = 100
MAX_FORWARD_NODES = 25
SEND_ACTIONS = ('send_group_msg', 'send_private_msg')
GROUP_ACTIONS = ('set_group_kick', 'set_group_ban', 'set_group_name',
                 'set_group_add_request', 'set_essence_msg', 'delete_essence_msg')
POKE_ACTIONS = ('send_poke',)
INTERACTION_ACTIONS = ('delete_msg', 'send_group_forward_msg', 'set_input_status',
                       'send_like', 'set_group_reaction')
ACTION_ACTIONS = GROUP_ACTIONS + ('add_custom_face',) + POKE_ACTIONS + INTERACTION_ACTIONS
ACTIONS = SEND_ACTIONS + ('set_msg_emoji_like',) + ACTION_ACTIONS
SEGMENT_TYPES = ('text', 'at', 'reply', 'image', 'face', 'node')
NODE_NESTED_SEGMENT_TYPES = ('text', 'at', 'reply', 'image', 'face')


class OneBotTransport:
    """OneBot v11 text sends with a single, non-retried physical handoff."""

    name = 'onebot-http'
    is_real = True
    simulated = False

    def __init__(self, url, token='', *, connection_factory=None, request_timeout=20.0,
                 connect_timeout=4.0, result_timeout=30.0, clock=time.time):
        self.url = str(url or '').rstrip('/')
        parsed = urlparse(self.url)
        if (parsed.scheme not in ('http', 'https')
                or parsed.hostname not in ('127.0.0.1', 'localhost', '::1')
                or parsed.username or parsed.password
                or parsed.query or parsed.fragment):
            raise ValueError('发送接口必须是不含凭据参数的 localhost HTTP(S) 地址。')
        if not isinstance(token, str):
            raise ValueError('发送令牌必须是字符串。')
        if '\r' in token or '\n' in token:
            raise ValueError('发送令牌不能含换行。')
        self.token = token
        self.parsed = parsed
        self.connection_factory = connection_factory
        self.request_timeout = float(request_timeout)
        self.connect_timeout = float(connect_timeout)
        self.result_timeout = float(result_timeout)
        if not all(math.isfinite(v) and v > 0 for v in
                   (self.request_timeout, self.connect_timeout, self.result_timeout)):
            raise ValueError('传输超时必须为有限正数。')
        self.clock = clock
        self.handoffs = []
        self._jobs = {}
        self._jobs_lock = threading.Lock()
        self._sequence = 0

    def prepare(self, message, context):
        """Build HTTP bytes and connect OUTSIDE all dispatch/control locks.

        HTTPConnection.send is replaced by an in-memory encoder during request
        construction. No HTTP application bytes can escape from this phase.
        """
        with self._jobs_lock:
            self._sequence += 1
            handle_id = f'ob-{self._sequence}'
        now = self.clock()
        handle = dict(id=handle_id, at=now, attempted=False)
        try:
            target = self._target(context)
            action, payload, text_chars = self._frame(target, message)
        except ValueError as exc:
            handle.update(refused=True, outcome='failed', error=str(exc)[:300])
            self.handoffs.append(dict(handle=dict(handle), attempted=False, at=now))
            if len(self.handoffs) > 256:
                del self.handoffs[:-256]
            return handle
        job = dict(id=handle_id, target=target, done=threading.Event(), result=None,
                   connection=None, offset=0, payload=b'', action=action)
        handle.update(target=dict(target), text_chars=text_chars, action=action)
        with self._jobs_lock:
            self._jobs[handle_id] = job
        try:
            factory = self.connection_factory or (http.client.HTTPSConnection
                if self.parsed.scheme == 'https' else http.client.HTTPConnection)
            connection = factory(self.parsed.hostname, self.parsed.port,
                                 timeout=self.connect_timeout)
            job['connection'] = connection
            chunks = []
            # Only the stdlib-compatible encoder is supported. Injected test
            # connections must honor send; arbitrary external writers are not a
            # trusted final transport.
            connection.send = lambda data: chunks.append(bytes(data))
            headers = {'Content-Type': 'application/json', 'Connection': 'close'}
            if self.token:
                headers['Authorization'] = 'Bearer ' + self.token
            connection.request('POST', self.parsed.path.rstrip('/') + '/' + action,
                               body=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                               headers=headers)
            job['payload'] = b''.join(chunks)
            if not job['payload']:
                raise ValueError('HTTP encoder did not provide buffered bytes')
            connection.connect()
            connection.sock.setblocking(False)
        except Exception as exc:
            job['result'] = self._write_failure(exc, job, handle)
            job['done'].set()
            self._close(job)
        return handle

    def discard(self, handle):
        with self._jobs_lock:
            job = self._jobs.pop(handle.get('id'), None)
        if job is not None:
            self._close(job)

    def begin(self, message, context):
        """One NONBLOCKING send at the final guarded byte boundary."""
        handle = context.get('_prepared')
        if not isinstance(handle, dict):
            raise ValueError('OneBot requires gateway prepare before admission')
        if handle.get('refused'):
            return handle
        job = self._jobs[handle['id']]
        job['write_guard'] = context['_write_guard']
        if not job['done'].is_set():
            try:
                self._write_once(job, handle)
            except Exception as exc:
                job['result'] = self._write_failure(exc, job, handle)
                job['done'].set()
                self._close(job)
        self.handoffs.append(dict(handle=dict(handle), attempted=handle['attempted'], at=self.clock()))
        if len(self.handoffs) > 256:
            del self.handoffs[:-256]
        return handle

    def _write_once(self, job, handle):
        def write():
            # A syscall may fail without a reliable byte count. Once entered,
            # remain conservative even if no positive count was returned.
            job['write_started'] = True
            handle['attempted'] = True
            count = job['connection'].sock.send(memoryview(job['payload'])[job['offset']:])
            if not isinstance(count, int) or count <= 0:
                raise OSError('No bytes accepted')
            job['offset'] += count
            handle['attempted'] = True
        # The guard serializes stop and a nonblocking send syscall, not a
        # connection, sendall, timeout, TLS handshake or remote receipt.
        job['write_guard'](write)

    def finish(self, handle, context):
        if not isinstance(handle, dict) or not handle.get('id'):
            return dict(outcome='unknown', simulated=False, transport=self.name,
                        error='传输句柄无效', receipt=dict(kind='onebot', uncertain=True,
                                                          at=self.clock()))
        if handle.get('refused'):
            return dict(outcome='failed', simulated=False, transport=self.name,
                        error=str(handle.get('error') or ''),
                        receipt=dict(kind='onebot', refused=True, at=self.clock()))
        with self._jobs_lock:
            job = self._jobs.get(handle['id'])
        if job is None:
            return dict(outcome='unknown', simulated=False, transport=self.name,
                        error='发送任务已不存在，结果未知',
                        receipt=dict(kind='onebot', uncertain=True, at=self.clock()))
        if not job['done'].is_set():
            deadline = time.monotonic() + self.request_timeout
            try:
                while job['offset'] < len(job['payload']):
                    if time.monotonic() >= deadline:
                        raise TimeoutError('HTTP write deadline exceeded')
                    try:
                        self._write_once(job, handle)
                    except (BlockingIOError, ssl.SSLWantReadError, ssl.SSLWantWriteError):
                        # This is continuation of one attempt, never a new
                        # request. Wait outside every control/dispatch lock.
                        time.sleep(0.005)
                job['connection'].sock.settimeout(self.request_timeout)
            except Exception as exc:
                job['result'] = self._write_failure(exc, job, handle)
                job['done'].set()
                self._close(job)
        if not job['done'].is_set():
            threading.Thread(target=self._receive, args=(job,), daemon=True,
                             name='onebot-receipt').start()
        if not job['done'].wait(self.result_timeout):
            with self._jobs_lock:
                self._jobs.pop(handle['id'], None)
            self._close(job)
            return dict(outcome='unknown', simulated=False, transport=self.name,
                        error=f'等待 OneBot 回执超过 {self.result_timeout:g} 秒，结果未知，不重试。',
                        receipt=dict(kind='onebot', uncertain=True, timed_out=True,
                                     at=self.clock()))
        result = job['result'] or dict(outcome='unknown', error='传输未返回结果',
                                       receipt=dict(kind='onebot', uncertain=True,
                                                    at=self.clock()))
        with self._jobs_lock:
            self._jobs.pop(handle['id'], None)
        return dict(outcome=result['outcome'], simulated=False, transport=self.name,
                    error=result.get('error', ''), receipt=result.get('receipt') or {})

    def _receive(self, job):
        action = job['action']
        outcome, error = 'unknown', ''
        receipt = dict(kind='onebot', action=action, uncertain=True, at=self.clock())
        try:
            response = job['connection'].getresponse()
            if not 200 <= response.status < 300:
                raise ValueError('OneBot HTTP 未确认成功')
            content = response.read(MAX_RESPONSE_BYTES + 1)
            if len(content) > MAX_RESPONSE_BYTES:
                raise ValueError('响应体过大')
            value = json.loads(content)
            if not isinstance(value, dict):
                raise ValueError('OneBot 响应不是对象')
            if value.get('status') != 'ok' or value.get('retcode') != 0:
                raise ValueError(f'OneBot 未返回成功结果（retcode={value.get("retcode")!r}）')
            data = value.get('data')
            message_id = data.get('message_id') if isinstance(data, dict) else None
            emoji_id = data.get('emoji_id') if isinstance(data, dict) else None
            forward_id = (data if isinstance(data, str) else
                          (data.get('forward_id') or data.get('res_id') if isinstance(data, dict) else None))
            if action in SEND_ACTIONS and type(message_id) is not int:
                raise ValueError('OneBot 回执缺少可靠消息编号')
            if action == 'add_custom_face' and (
                    isinstance(emoji_id, bool) or not isinstance(emoji_id, (str, int))
                    or not str(emoji_id).strip()):
                raise ValueError('OneBot 回执缺少可靠表情编号')
            outcome = 'done'
            receipt = dict(kind='onebot', action=action, at=self.clock())
            if action in SEND_ACTIONS:
                receipt['message_id'] = message_id
            elif action == 'send_group_forward_msg':
                if type(message_id) is int:
                    receipt['message_id'] = message_id
                if isinstance(forward_id, (str, int)) and str(forward_id).strip():
                    receipt['forward_id'] = str(forward_id).strip()
            elif action == 'add_custom_face':
                receipt['emoji_id'] = str(emoji_id)
            elif action == 'send_poke':
                receipt['poked'] = True
            elif action == 'delete_msg':
                receipt['deleted'] = True
            elif action == 'send_like':
                receipt['liked'] = True
            elif action == 'set_input_status':
                receipt['typing'] = True
            elif action in ('set_essence_msg', 'delete_essence_msg'):
                receipt['essence'] = (action == 'set_essence_msg')
            elif action in ('set_msg_emoji_like', 'set_group_reaction'):
                receipt['reacted'] = True
        except BaseException as exc:  # noqa: BLE001 - the result must stay truthful
            unknown = self._unknown(exc)
            error, receipt = unknown['error'], unknown['receipt']
            receipt['action'] = action
        finally:
            self._close(job)
        job['result'] = dict(outcome=outcome, error=error, receipt=receipt)
        job['done'].set()

    def _write_failure(self, exc, job, handle):
        if job.get('write_started') or job.get('offset') or handle.get('attempted'):
            return self._unknown(exc)
        # prepare only buffers/connects, and a rejected write guard never calls
        # the socket. Such failures are definite zero-send outcomes, not an
        # UNKNOWN incident that should latch the controller circuit.
        error = f'OneBot 写入前检查/连接失败（{type(exc).__name__}），未发送。'
        receipt = dict(kind='onebot', prewrite=True, uncertain=False,
                       error=error, at=self.clock())
        for attr, key in (('code', 'error_code'), ('stage', 'error_stage')):
            value = getattr(exc, attr, '')
            if isinstance(value, str) and re.fullmatch(r'[a-z][a-z0-9_]{0,79}', value):
                receipt[key] = value
        return dict(outcome='failed', error=error, receipt=receipt)

    def _unknown(self, exc):
        # Exception strings may include headers or private response content.
        error = f'OneBot 请求/回执异常（{type(exc).__name__}），结果未知，不重试。'
        return dict(outcome='unknown', error=error,
                    receipt=dict(kind='onebot', uncertain=True, error=error, at=self.clock()))

    @staticmethod
    def _close(job):
        if job.get('connection') is not None:
            try:
                job['connection'].close()
            except Exception:
                pass

    @classmethod
    def _validate_node(cls, data):
        """Validate one OneBot merged-forward node payload without recursion into nested nodes."""
        allowed = {'id', 'user_id', 'uin', 'nickname', 'name', 'content', 'time'}
        if not isinstance(data, dict) or not data or set(data) - allowed:
            raise ValueError('合并转发节点格式无效。')
        if 'id' in data and set(data) <= {'id'}:
            rid = str(data['id'])
            digits = rid[1:] if rid.startswith('-') else rid
            if not digits.isascii() or not digits.isdigit() or len(rid) > 20 or int(rid) == 0:
                raise ValueError('合并转发节点消息编号无效。')
            return dict(id=rid), 0
        if 'content' not in data:
            raise ValueError('合并转发节点缺少 content 或 id。')
        clean = {}
        uid = data.get('user_id', data.get('uin'))
        if uid is not None:
            clean['user_id'] = str(cls._action_id(uid, '转发发送者 QQ 号'))
        nick = data.get('nickname', data.get('name'))
        if nick is not None:
            if not isinstance(nick, str) or not nick.strip() or len(nick) > 80:
                raise ValueError('合并转发节点昵称无效。')
            clean['nickname'] = nick.strip()
        content = data['content']
        chars = 0
        if isinstance(content, str):
            if not content.strip() or len(content) > 4000:
                raise ValueError('合并转发节点文本无效或过长。')
            chars = len(content)
            clean['content'] = content
        elif isinstance(content, list):
            nested = cls._segments({'segments': content}, _allowed_types=NODE_NESTED_SEGMENT_TYPES)
            if not nested:
                raise ValueError('合并转发节点内容不能为空。')
            chars = sum(len(s['data']['text']) for s in nested if s['type'] == 'text')
            clean['content'] = nested
        else:
            raise ValueError('合并转发节点 content 格式无效。')
        return clean, chars

    @classmethod
    def _segments(cls, message, *, _allowed_types=SEGMENT_TYPES):
        """Validate and normalize optional OneBot message segments."""
        value = message.get('segments') if isinstance(message, dict) else None
        if value is None:
            return None
        if not isinstance(value, list) or not 1 <= len(value) <= MAX_SEGMENTS:
            raise ValueError(f'payload 消息段必须是 1–{MAX_SEGMENTS} 项列表。')
        out, total = [], 0
        for segment in value:
            data = segment.get('data') if isinstance(segment, dict) else None
            kind = segment.get('type') if isinstance(segment, dict) else None
            if not isinstance(data, dict) or kind not in _allowed_types:
                raise ValueError('payload 消息段类型不受支持。')
            if kind == 'text':
                if set(data) != {'text'} or not isinstance(data['text'], str):
                    raise ValueError('文本消息段格式无效。')
                total += len(data['text'])
                out.append(dict(type='text', data=dict(text=data['text'])))
            elif kind == 'at':
                qq = str(data.get('qq', ''))
                if (set(data) != {'qq'} or not qq.isascii() or not qq.isdigit()
                        or not 0 < int(qq) <= 10**12):
                    raise ValueError('@ 消息段缺少有效 QQ 号。')
                out.append(dict(type='at', data=dict(qq=qq)))
            elif kind == 'reply':
                rid = str(data.get('id', ''))
                digits = rid[1:] if rid.startswith('-') else rid
                if (set(data) != {'id'} or not digits.isascii() or not digits.isdigit()
                        or len(rid) > 20 or int(rid) == 0):
                    raise ValueError('引用消息段缺少有效消息编号。')
                out.append(dict(type='reply', data=dict(id=rid)))
            elif kind == 'face':
                fid = str(data.get('id', ''))
                if (set(data) != {'id'} or not fid.isascii() or not fid.isdigit()
                        or not 0 <= int(fid) <= 9999):
                    raise ValueError('系统表情消息段缺少有效编号。')
                out.append(dict(type='face', data=dict(id=fid)))
            elif kind == 'node':
                node_data, node_chars = cls._validate_node(data)
                total += node_chars
                out.append(dict(type='node', data=node_data))
            else:
                file = data.get('file')
                if 'file' not in data or set(data) - {'file', 'sub_type', 'summary'}:
                    raise ValueError('图片消息段字段无效。')
                image_file(file)
                seg_data = dict(file=file)
                if 'sub_type' in data and data['sub_type'] is not None:
                    sub = data['sub_type']
                    if (isinstance(sub, bool) or not isinstance(sub, (int, str))
                            or not str(sub).isdigit() or not 0 <= int(sub) <= 99):
                        raise ValueError('图片消息段 sub_type 无效。')
                    seg_data['sub_type'] = int(sub) if isinstance(sub, int) else str(sub)
                if 'summary' in data and data['summary'] is not None:
                    summary = data['summary']
                    if not isinstance(summary, str) or len(summary) > 80:
                        raise ValueError('图片消息段 summary 无效。')
                    seg_data['summary'] = summary
                out.append(dict(type='image', data=seg_data))
        if total > MAX_TEXT_CHARS:
            raise ValueError('payload 文本超过最终发送上限。')
        return out

    @classmethod
    def _text_preview(cls, message, segments):
        preview = message.get('text') if isinstance(message, dict) else None
        if isinstance(preview, str) and preview.strip():
            if len(preview) > MAX_TEXT_CHARS:
                raise ValueError('payload 文本超过最终发送上限。')
            return preview
        if segments is None:
            raise ValueError('payload 缺少可发送的 text 或 segments。')
        joined = ''.join(seg['data']['text'] for seg in segments if seg['type'] == 'text')
        if not joined.strip() and all(seg['type'] == 'text' for seg in segments):
            raise ValueError('payload 缺少可发送的文本内容。')
        return joined

    @staticmethod
    def _action_id(value, label):
        if isinstance(value, str) and value.isascii() and value.isdigit():
            value = int(value)
        if type(value) is not int or not 0 < value <= 10**12:
            raise ValueError(f'{label}无效。')
        return value

    @classmethod
    def _action_frame(cls, target, action, params):
        """Validate one non-message action; every failure happens before a request."""
        if not isinstance(params, dict):
            raise ValueError('动作参数必须是对象。')
        if action == 'add_custom_face':
            if set(params) != {'file'}:
                raise ValueError('收藏表情参数无效。')
            file = params['file']
            image_file(file)
            return action, dict(file=file), 0
        if action == 'send_poke':
            allowed = {'user_id', 'group_id'}
            if not {'user_id'} <= set(params) or set(params) - allowed:
                raise ValueError('拍一拍参数无效。')
            user_id = cls._action_id(params['user_id'], 'QQ 号')
            if target.get('kind') == 'group':
                if 'group_id' not in params:
                    raise ValueError('群拍一拍缺少群号。')
                group_id = cls._action_id(params['group_id'], '群号')
                if str(group_id) != str(target['peer']):
                    raise ValueError('动作群号与目标群不一致。')
                return action, dict(group_id=group_id, user_id=user_id), 0
            if 'group_id' in params:
                raise ValueError('私聊拍一拍不能携带群号。')
            return action, dict(user_id=user_id), 0
        if action == 'delete_msg':
            allowed = {'message_id', 'group_id'}
            if 'message_id' not in params or set(params) - allowed:
                raise ValueError('撤回消息参数无效。')
            if 'group_id' in params and target.get('kind') == 'group':
                group_id = cls._action_id(params['group_id'], '群号')
                if str(group_id) != str(target['peer']):
                    raise ValueError('动作群号与目标群不一致。')
            mid = params['message_id']
            if isinstance(mid, str) and mid.lstrip('-').isdigit():
                mid = int(mid)
            if type(mid) is not int or mid == 0 or abs(mid) > 2**63:
                raise ValueError('撤回消息缺少有效消息编号。')
            return action, dict(message_id=mid), 0
        if action == 'send_like':
            allowed = {'user_id', 'times'}
            if 'user_id' not in params or set(params) - allowed:
                raise ValueError('资料卡点赞参数无效。')
            user_id = cls._action_id(params['user_id'], 'QQ 号')
            times = params.get('times', 1)
            if type(times) is not int or not 1 <= times <= 20:
                raise ValueError('点赞次数必须是 1–20 的整数。')
            return action, dict(user_id=user_id, times=times), 0
        if action == 'set_input_status':
            allowed = {'user_id', 'event_type'}
            if 'user_id' not in params or set(params) - allowed:
                raise ValueError('输入状态参数无效。')
            user_id = cls._action_id(params['user_id'], 'QQ 号')
            event_type = params.get('event_type', 1)
            if type(event_type) is not int or not 0 <= event_type <= 10:
                raise ValueError('输入状态 event_type 无效。')
            return action, dict(user_id=user_id, event_type=event_type), 0
        if target.get('kind') != 'group':
            raise ValueError('群管理动作只能用于群会话目标。')
        if action in ('set_essence_msg', 'delete_essence_msg'):
            allowed = {'message_id', 'group_id'}
            if 'message_id' not in params or set(params) - allowed:
                raise ValueError('群精华消息参数无效。')
            if 'group_id' in params:
                group_id = cls._action_id(params['group_id'], '群号')
                if str(group_id) != str(target['peer']):
                    raise ValueError('动作群号与目标群不一致。')
            mid = params['message_id']
            if isinstance(mid, str) and mid.lstrip('-').isdigit():
                mid = int(mid)
            if type(mid) is not int or mid == 0 or abs(mid) > 2**63:
                raise ValueError('群精华消息缺少有效消息编号。')
            return action, dict(message_id=mid), 0
        if action == 'send_group_forward_msg':
            allowed = {'messages', 'group_id'}
            if 'messages' not in params or set(params) - allowed:
                raise ValueError('合并转发参数无效。')
            group_id = cls._action_id(params.get('group_id', target['peer']), '群号')
            if str(group_id) != str(target['peer']):
                raise ValueError('动作群号与目标群不一致。')
            raw_nodes = params['messages']
            if not isinstance(raw_nodes, list) or not 1 <= len(raw_nodes) <= MAX_FORWARD_NODES:
                raise ValueError(f'合并转发节点必须是 1–{MAX_FORWARD_NODES} 项列表。')
            out_nodes, total_chars = [], 0
            for item in raw_nodes:
                if not isinstance(item, dict) or item.get('type') != 'node':
                    raise ValueError('合并转发节点类型必须是 node。')
                clean_node, chars = cls._validate_node(item.get('data'))
                total_chars += chars
                out_nodes.append(dict(type='node', data=clean_node))
            if total_chars > MAX_TEXT_CHARS:
                raise ValueError('合并转发总文本超过上限。')
            return action, dict(group_id=group_id, messages=out_nodes), total_chars
        if action == 'set_group_reaction':
            allowed = {'group_id', 'message_id', 'code', 'is_add'}
            if not {'group_id', 'message_id', 'code'} <= set(params) or set(params) - allowed:
                raise ValueError('群表情回应参数无效。')
            group_id = cls._action_id(params['group_id'], '群号')
            if str(group_id) != str(target['peer']):
                raise ValueError('动作群号与目标群不一致。')
            mid = params['message_id']
            if isinstance(mid, str) and mid.lstrip('-').isdigit():
                mid = int(mid)
            if type(mid) is not int or mid == 0 or abs(mid) > 2**63:
                raise ValueError('群表情回应缺少有效消息编号。')
            code = str(params['code'])
            if not code.isascii() or not code.isdigit() or not 0 < len(code) <= 16:
                raise ValueError('群表情回应 code 无效。')
            is_add = params.get('is_add', True)
            if type(is_add) is not bool:
                raise ValueError('群表情回应 is_add 必须是布尔值。')
            return action, dict(group_id=group_id, message_id=mid, code=code, is_add=is_add), 0
        if action == 'set_group_add_request':
            allowed = {'flag', 'sub_type', 'approve', 'reason', 'group_id'}
            if (not {'flag', 'sub_type', 'approve'} <= set(params)
                    or set(params) - allowed):
                raise ValueError('入群请求参数无效。')
            if 'group_id' in params:
                group_id = cls._action_id(params['group_id'], '群号')
                if str(group_id) != str(target['peer']):
                    raise ValueError('动作群号与目标群不一致。')
            flag = params['flag']
            if (not isinstance(flag, str) or not flag.strip() or len(flag) > 1024
                    or any(ch in flag for ch in '\r\n\0')):
                raise ValueError('入群请求缺少有效 flag。')
            if params['sub_type'] not in ('add', 'invite'):
                raise ValueError('入群请求 sub_type 无效。')
            if type(params['approve']) is not bool:
                raise ValueError('入群请求 approve 必须是布尔值。')
            body = dict(flag=flag, sub_type=params['sub_type'],
                        approve=params['approve'])
            if 'reason' in params:
                reason = params['reason']
                if not isinstance(reason, str) or len(reason) > 500:
                    raise ValueError('入群请求 reason 无效。')
                body['reason'] = reason
            return action, body, 0
        group_id = cls._action_id(params.get('group_id'), '群号')
        if str(group_id) != str(target['peer']):
            raise ValueError('动作群号与目标群不一致。')
        if action == 'set_group_kick':
            allowed = {'group_id', 'user_id', 'reject_add_request'}
            if not {'group_id', 'user_id'} <= set(params) or set(params) - allowed:
                raise ValueError('踢人参数无效。')
            body = dict(group_id=group_id,
                        user_id=cls._action_id(params['user_id'], 'QQ 号'))
            if 'reject_add_request' in params:
                if type(params['reject_add_request']) is not bool:
                    raise ValueError('踢人 reject_add_request 必须是布尔值。')
                body['reject_add_request'] = params['reject_add_request']
            return action, body, 0
        if action == 'set_group_ban':
            if set(params) != {'group_id', 'user_id', 'duration'}:
                raise ValueError('禁言参数无效。')
            duration = params['duration']
            if type(duration) is not int or not 0 <= duration <= 2592000:
                raise ValueError('禁言时长必须是 0–2592000 秒的整数。')
            return action, dict(group_id=group_id,
                                user_id=cls._action_id(params['user_id'], 'QQ 号'),
                                duration=duration), 0
        if action == 'set_group_name':
            if set(params) != {'group_id', 'group_name'}:
                raise ValueError('群名参数无效。')
            name = params['group_name']
            if not isinstance(name, str) or not name.strip() or len(name) > 200:
                raise ValueError('群名必须是 1–200 字符。')
            return action, dict(group_id=group_id, group_name=name), 0
        raise ValueError('payload action 不受支持。')

    @classmethod
    def _frame(cls, target, message):
        """Return (action, request body, text chars) or fail with zero request."""
        if not isinstance(message, dict):
            raise ValueError('payload 必须是对象。')
        action = message.get('action') or None
        if action is not None and (not isinstance(action, str) or action not in ACTIONS):
            raise ValueError('payload action 不受支持。')
        if action in ACTION_ACTIONS:
            return cls._action_frame(target, action, message.get('action_params'))
        if action == 'set_msg_emoji_like' or (action is None
                                             and message.get('action_params') is not None):
            params = message.get('action_params')
            if not isinstance(params, dict) or set(params) != {'message_id', 'emoji_id', 'set'}:
                raise ValueError('表情回应参数无效。')
            message_id, emoji_id, toggled = params['message_id'], params['emoji_id'], params['set']
            if type(toggled) is not bool:
                raise ValueError('表情回应 set 必须是布尔值。')
            if isinstance(message_id, str) and message_id.lstrip('-').isdigit():
                message_id = int(message_id)
            if type(message_id) is not int or message_id == 0 or abs(message_id) > 2**63:
                raise ValueError('表情回应缺少有效消息编号。')
            if (not isinstance(emoji_id, str) or not emoji_id.isascii() or not emoji_id.isdigit()
                    or not 0 < len(emoji_id) <= 16):
                raise ValueError('表情回应缺少有效表情编号。')
            body = dict(message_id=message_id, emoji_id=emoji_id, set=toggled)
            return 'set_msg_emoji_like', body, 0
        segments = cls._segments(message)
        preview = cls._text_preview(message, segments)
        expected = 'send_group_msg' if target['kind'] == 'group' else 'send_private_msg'
        action = action or expected
        if action != expected:
            raise ValueError('payload action 与目标会话类型不一致。')
        if segments is None:
            segments = [dict(type='text', data=dict(text=preview))]
        key = 'group_id' if target['kind'] == 'group' else 'user_id'
        body = {key: int(target['peer']), 'message': segments}
        return action, body, sum(len(seg['data']['text']) for seg in segments
                                 if seg['type'] == 'text')

    @staticmethod
    def _target(context):
        permit = context.get('permit') if isinstance(context, dict) else None
        if not isinstance(permit, dict):
            raise ValueError('派发上下文缺少 permit，不能解析发送目标。')
        conversation = str(permit.get('conversation') or '')
        parts = conversation.split(':')
        if len(parts) != 3 or parts[1] not in ('group', 'direct', 'private'):
            raise ValueError('派发缺少可解析的 QQ 群/私聊会话编号。')
        kind = 'group' if parts[1] == 'group' else 'direct'
        peer = parts[2]
        account = str(permit.get('account') or parts[0] or '')
        for value, label in ((peer, '会话编号'), (account, 'QQ 账号')):
            if not value.isascii() or not value.isdigit() or int(value) <= 0:
                raise ValueError(f'派发的{label}无效。')
        return dict(account=account, kind=kind, peer=peer,
                    conversation=conversation)
