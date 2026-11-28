"""One poke action gateway for the managed controller chat.

Only the current speaker can be poked. Every attempt checks authorization,
current membership, per-group/per-user frequency and one-attempt-per-event.
UNKNOWN is reported as unknown and is never retried or counted as success.
"""
import time

GROUP_WINDOW = 600
GROUP_LIMIT = 3
USER_WINDOW = 60
USER_LIMIT = 1


class ActionToolError(ValueError):
    """Structured tool error keeping definite pre-send failures distinct from UNKNOWN."""

    def __init__(self, message, *, code='action_not_executed'):
        super().__init__(message)
        self.code = code


def ensure_gateway_event(ctrl, sender, e):
    """Bind the active event guard to GatewayTransport before pre-reply tool calls."""
    binder = getattr(ctrl, '_bind_gateway_event', None) if ctrl is not None else None
    if callable(binder):
        binder(e, defer=True)
        return
    if callable(getattr(ctrl, 'bind_closure_send_guard', None)):
        ctrl.bind_closure_send_guard(e)
    setter = getattr(sender, 'set_event', None)
    ctx = getattr(sender, '_event_context', None)
    if callable(setter) and ctx is not None:
        target = (str(getattr(e, 'group', '') or ''), str(getattr(e, 'mid', '') or ''))
        if getattr(ctx, 'event', ('', '')) != target or getattr(ctx, 'guard', None) is not getattr(e, 'send_guard', None):
            setter(e)
        ctx.defer_driver_completion = True


class PokeGateway:
    def __init__(self, ctrl, sender=None, clock=None):
        self.ctrl = ctrl
        self.sender = sender if sender is not None else getattr(ctrl, 'sender', None)
        self.clock = clock or getattr(ctrl, 'clock', time.time)
        self.group_times = {}
        self.user_times = {}
        self.keys = set()

    def available(self, e):
        if not e.group or e.group.startswith('private:') or getattr(e, 'topic', False):
            return False
        if str(getattr(e, 'user', '') or '') == str(self.ctrl.c.get('bot_qq') or ''):
            return False
        sender = self.sender
        if not callable(getattr(sender, 'send_poke', None)):
            return False
        can_reply = getattr(sender, 'can_reply', None)
        if callable(can_reply) and not can_reply(e.group):
            return False
        reply_groups = {str(g) for g in (self.ctrl.c.get('reply_groups') or [])}
        return str(e.group) in reply_groups

    @staticmethod
    def tool():
        return dict(type='function', function=dict(
            name='poke_chat_member',
            description=('轻拍当前群里的群友（戳一戳/拍一拍）。不传 user_id 默认拍当前和你说话的群友；'
                         '也可传近期本群说话成员的 QQ 号。只有返回 SUCCEEDED 才算已拍；'
                         '返回失败或 action_not_executed 表示发送前未执行，绝对不要声称已经拍回；UNKNOWN 不要重试。'),
            parameters=dict(
                type='object',
                properties=dict(user_id=dict(type='string', maxLength=20, description='可选，要拍的群友 QQ 号；默认当前发言人')),
                required=[],
                additionalProperties=False,
            )))

    def execute(self, e, args):
        if args is None:
            args = {}
        if not isinstance(args, dict) or set(args) - {'user_id'}:
            raise ActionToolError('拍一拍只接受可选的 user_id 参数。')
        if not self.available(e):
            raise ActionToolError('当前会话没有拍一拍授权。')
        target = str(args.get('user_id') or e.user or '').strip()
        if not target.isdigit():
            raise ActionToolError('目标群友没有可靠的 QQ 号，未拍。')
        if args.get('user_id') and target != str(e.user or ''):
            with self.ctrl.mutex:
                recent_users = {str(getattr(ev, 'user', '') or '') for ev in self.ctrl.history.get(e.group, [])}
            if target not in recent_users:
                raise ActionToolError('只能拍当前群近期有发言记录的群友。')
        if getattr(e, 'poke_attempted', False):
            raise ActionToolError('本轮已经尝试过拍一拍，未重复执行。')
        if self.ctrl.generation_block(e):
            raise ActionToolError('本轮已停止。')
        stopping = getattr(self.ctrl, 'stopping', None)
        if stopping is not None and stopping.is_set():
            raise ActionToolError('当前已停止，未拍。')
        now = float(self.clock())
        group = str(e.group)
        recent_group = [t for t in self.group_times.get(group, []) if now - t < GROUP_WINDOW]
        if len(recent_group) >= GROUP_LIMIT:
            raise ActionToolError('本群最近拍一拍太频繁，暂时不拍。')
        recent_user = [t for t in self.user_times.get(target, []) if now - t < USER_WINDOW]
        if len(recent_user) >= USER_LIMIT:
            raise ActionToolError('刚刚拍过这位群友，暂时不重复。')
        verify = getattr(self.sender, 'member_present', None)
        if not callable(verify):
            raise ActionToolError('无法核对目标仍是当前群成员，未拍。')
        try:
            present = verify(group, target)
        except Exception:
            present = None
        if present is not True:
            raise ActionToolError('无法核对目标仍是当前群成员，未拍。')
        key = 'poke:%s:%s:%s' % (group, str(getattr(e, 'mid', '') or ''), target)
        if key in self.keys:
            raise ActionToolError('这次拍一拍已经请求过，未重复执行。')
        if len(self.keys) > 500:
            self.keys.clear()
        self.keys.add(key)
        e.poke_attempted = True
        ensure_gateway_event(self.ctrl, self.sender, e)
        try:
            result = self.sender.send_poke(group, target)
        except Exception as exc:
            unknown = type(exc).__name__ in ('SendUnknown', 'SendUncertain')
            e.poke_outcome = 'UNKNOWN' if unknown else 'FAILED'
            if unknown:
                self.group_times[group] = recent_group + [now]
                self.user_times[target] = recent_user + [now]
                raise ActionToolError('拍一拍结果未知，请在 QQ 核对；不会自动重试，请不要直接声称已经拍回。',
                                      code='self_tool_result_unknown') from None
            raise ActionToolError('拍一拍在发送前未通过校验或被取消，明确未拍出（没有重发）；请勿声称或暗示已拍回，正常用文字回复即可。',
                                  code='action_not_executed') from None
        if not isinstance(result, dict):
            result = {}
        self.group_times[group] = recent_group + [now]
        self.user_times[target] = recent_user + [now]
        state = str(result.get('state') or 'UNKNOWN').upper()
        trace = getattr(self.ctrl, 'trace', None)
        if callable(trace):
            trace(e, 'poke_action', state=state, permit_id=result.get('permit_id'),
                  simulated=bool(result.get('simulated')))
        if state == 'SUCCEEDED':
            e.poke_outcome = 'SUCCEEDED'
            return dict(state='SUCCEEDED', permit_id=result.get('permit_id'),
                        simulated=bool(result.get('simulated')),
                        retry_allowed=False,
                        note='已提交拍一拍动作；QQ 客户端是否显示以实际状态为准。')
        e.poke_outcome = 'UNKNOWN'
        raise ActionToolError('拍一拍结果未知，请在 QQ 核对；不会自动重试，请不要直接声称已经拍回。',
                              code='self_tool_result_unknown')
