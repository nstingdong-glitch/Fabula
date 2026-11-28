"""Own the existing controller inside Tulpa, with no second application or send exit.

The controller keeps its existing durable budget/dedup store. It consumes a
verified OneBot receiver and the same HTTP Runtime API used by the CLI. No
credentials are copied to configuration, no webhook token or fixed port needed.
"""
import contextlib
import hashlib
import importlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time
import httpx

from .config import ROOT, settings, vision_capability
from .message_sender import sender_config
from .onebot_events import EventReceiver
from .snowluma_secure import atomic_json
from . import model_provider


def controller_module():
    folder = ROOT / 'controller'
    if not folder.is_dir():
        folder = ROOT.parent / 'controller'
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
    return importlib.import_module('controller'), folder


def bind_local_heartbeat(runtime, registry, blocked):
    """Use the very same registry without self-HTTP at the locked send boundary."""
    def heartbeat(engine_id, body):
        try:return registry.heartbeat(engine_id,body)
        except ValueError as exc:
            raise blocked(getattr(exc,'code','runtime_unavailable')) from None
    runtime.heartbeat_callback=heartbeat


def complete_gateway_action(obj,result):
    action_id=getattr(obj.sender._event_context,'action_id','')
    if action_id and not getattr(obj.sender._event_context,'defer_driver_completion',False):
        obj.p203['owners'].complete_action(action_id,dict(
            status={'done':'sent','failed':'rejected','unknown':'unknown'}[result['outcome']],
            receipt=result.get('receipt') or {}))

def connection_signature(cfg,binding):
    identity={k:v for k,v in cfg.items() if k not in ('persona_id','daily_life_slices')}
    return hashlib.sha256(json.dumps([identity,binding],sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def controller_context(controller):
    """Effective persona plus the verified account of the actual receiver."""
    cfg=controller.configuration() if controller is not None else {}
    active=getattr(controller,'controller',None)
    account=str((getattr(active,'c',{}) or {}).get('bot_qq') or cfg.get('bot_qq') or '')
    return cfg,account


def managed_input_allowance(template_limit,persona_prompt):
    """Serialized-byte allowance, not the provider's token context length.

    The CLI's 16 KiB bound rejects valid media tool continuations. Managed
    requests retain a finite 64 KiB base plus the complete selected persona;
    normal reservation, output and shared daily budget gates still apply.
    """
    return max(65536,template_limit)+len(persona_prompt.encode('utf-8'))


class ManagedController:
    def __init__(self, app, root=ROOT):
        self.app, self.root = app, Path(root)
        from .config import DATA
        self.directory = DATA / 'controller'
        self.config_path = self.directory / 'settings.json'
        self.lock = threading.RLock()
        self.halt = threading.Event()
        self.worker = None
        self.controller = None
        self.receiver = None
        self.stack = None
        self.signature = None
        self.failed_signature = None
        self.phase, self.note = 'stopped', '控制器尚未启用；在此保存账号、群与运行方式。'
        self.suspended = False
        self.restart_pause = None
        self.logs = getattr(app.state, 'tulpa_runtime_logs', None)

    def record(self, event, **fields):
        if self.logs is not None:
            fields.setdefault('source', 'receiver' if event in ('received', 'decision') else 'managed_controller')
            self.logs.record(event, **fields)

    def _ingest(self, obj, raw):
        if (raw.get('post_type') == 'notice'
                and (raw.get('notice_type') == 'poke'
                     or (raw.get('notice_type') == 'notify' and str(raw.get('sub_type') or '') == 'poke'))):
            target = str(raw.get('target_id') or '')
            user = str(raw.get('user_id') or '')
            group = raw.get('group_id')
            if group and target == str(obj.c['bot_qq']) and user != target:
                raw = dict(post_type='message', message_type='group', self_id=raw.get('self_id'),
                           group_id=group, user_id=user,
                           message_id='poke:%s:%s:%s' % (group, user, raw.get('time') or time.time()),
                           time=raw.get('time') or time.time(), sender=raw.get('sender') or {},
                           message=[dict(type='at', data=dict(qq=obj.c['bot_qq'])),
                                    dict(type='text', data=dict(text=' 拍了拍你'))])
        if raw.get('post_type') == 'notice':
            ntype = str(raw.get('notice_type') or '')
            self_id = str(raw.get('self_id', ''))
            gid = str(raw.get('group_id', ''))
            mid = str(raw.get('message_id', ''))
            if ntype == 'friend_recall' and self_id == obj.c['bot_qq'] and str(raw.get('user_id', '')) == obj.c['admin']['admin_qq'] and obj.capabilities:
                obj.capabilities.invalidate('private:' + str(raw['user_id']), mid)
                from .onebot import invalidate_read_cache
                invalidate_read_cache(mid)
            elif ntype == 'group_recall' and self_id == obj.c['bot_qq'] and gid in obj.c['authorized_groups']:
                if obj.capabilities:
                    obj.capabilities.invalidate(gid, mid)
                from .onebot import invalidate_read_cache
                invalidate_read_cache(mid)
                if callable(getattr(obj, 'on_message_recalled', None)):
                    obj.on_message_recalled(gid, mid, operator_id=str(raw.get('operator_id') or ''), user_id=str(raw.get('user_id') or ''))
            elif ntype == 'group_msg_emoji_like' and self_id == obj.c['bot_qq']:
                mcp = getattr(self.app.state, 'tulpa_mcp', None)
                reactions = getattr(getattr(getattr(mcp, 'tools', None), 'chat', None), 'reactions', None)
                if reactions is not None and callable(getattr(reactions, 'receive', None)):
                    try:
                        reactions.receive(raw)
                    except Exception:
                        pass
                if gid in obj.c['authorized_groups'] and callable(getattr(obj, 'observe_group_notice', None)):
                    obj.observe_group_notice(raw)
            elif ntype in ('group_ban', 'group_increase', 'essence', 'group_upload', 'notify') and self_id == obj.c['bot_qq']:
                if gid in obj.c['authorized_groups'] and callable(getattr(obj, 'observe_group_notice', None)):
                    obj.observe_group_notice(raw)
            self.record('notice', group=gid, notice_type=ntype, sub_type=str(raw.get('sub_type') or ''))
        if raw.get('post_type') == 'message' and raw.get('message_type') == 'group':
            context = dict(group=str(raw.get('group_id', '')), message_id=str(raw.get('message_id', '')),
                           account=str(raw.get('self_id', '')))
            segments = raw.get('message')
            at_bot = isinstance(segments, list) and any(isinstance(s, dict) and s.get('type') == 'at'
                and isinstance(s.get('data'), dict) and str(s['data'].get('qq')) == obj.c['bot_qq'] for s in segments)
            self.record('received', **context, at_bot=at_bot,
                        group_allowed=context['group'] in obj.c['authorized_groups'])
            reason = obj.ingest(raw)
            if reason in ('queued','batch_coalesced','inflight_queued','cooldown_wait') and obj.p203 and obj.p203.get('emotion') and not (obj.capabilities and obj.p203.get('events')):
                event = next((e for e in reversed(obj.history.get(context['group'], [])) if e.mid == context['message_id']),None)
                if event is not None:
                    try:
                        cid=obj.c['bot_qq']+(':'+event.group if event.group.startswith('private:') else ':group:'+event.group)
                        obj.p203['emotion'].observe(dict(conversation_id=cid,
                            persona_preset=obj.personality_id or 'custom'),dict(content=event.text,is_self=False,
                            synthetic=False,onebot_message_id=event.mid,group_id=event.group,
                            contact_id=event.user,direct=bool(event.direct)))
                    except (ValueError,sqlite3.Error):
                        self.record('emotion_unavailable', **context, reason='emotion_observation_unavailable')
            self.record('decision', **context, reason=reason, at_bot=at_bot)
            return reason
        return obj.ingest(raw)

    def _trace(self, event, stage, fields):
        usage = fields.get('usage')
        metrics = dict(fields)
        if getattr(event,'record_id',''):metrics['record_id']=event.record_id
        if stage in ('model_input', 'model_failure'):
            metrics['usage_state'] = 'unknown'
        if stage == 'model_result':
            answer = fields.get('answer') or ''
            metrics.update(response_chars=len(answer), response_shape='empty' if not answer.strip()
                           else 'json_candidate' if answer.lstrip().startswith('{') else 'text')
            actual = isinstance(usage, dict) and all(type(usage.get(k)) is int and usage[k] >= 0
                                                    for k in ('prompt_tokens', 'completion_tokens', 'total_tokens'))
            metrics.update(usage_state='actual' if actual else 'unknown',
                           input_tokens=usage.get('prompt_tokens') if isinstance(usage, dict) else None,
                           output_tokens=usage.get('completion_tokens') if isinstance(usage, dict) else None)
        self.record(stage, group=event.group, message_id=event.mid, **{k: v for k, v in metrics.items()
                    if k not in ('group', 'message_id', 'account')})

    def _recent_admin_message(self, obj, group, qq, seconds=86400):
        """Recent admin speech is usable evidence when the member API is down."""
        try:
            with obj.closure.access.connect() as db:
                return bool(db.execute(
                    "SELECT 1 FROM closure_messages WHERE source=? AND sender=? AND at>=? LIMIT 1",
                    ('group:' + str(group), str(qq), time.time() - seconds)).fetchone())
        except (sqlite3.Error, OSError, ValueError, AttributeError):
            return False

    def activate(self):
        """Only the user's explicit start/resume may clear a local stopped run."""
        with self.lock:
            obj = self.controller
            if obj is None or self.receiver is None or self.receiver.status()['state'] != 'connected':
                raise ValueError('QQ 已连接，群聊事件接收尚未就绪，请稍后重试开始。')
            obj.runtime.assert_resume_allowed()  # Never releases central pause/emergency.
            import httpx
            for group in obj.c['reply_groups']:
                present, error = None, None
                for attempt in range(2):
                    try:
                        present = obj.sender.master_present(group, obj.c['admin']['admin_qq'])
                        error = None
                        break
                    except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
                        error = exc
                        if attempt == 0:
                            time.sleep(1.0)
                            continue
                recent = self._recent_admin_message(obj, group, obj.c['admin']['admin_qq'])
                if (error is not None or present is None) and recent:
                    self.record('decision', group=group, reason='admin_presence_recent_message',
                                exception_type=type(error).__name__ if error is not None else '',
                                detail=str(error)[:120] if error is not None else '')
                    present, error = True, None
                if error is not None:
                    self.record('decision', group=group, reason='admin_presence_unavailable',
                                exception_type=type(error).__name__, detail=str(error)[:120])
                    if isinstance(error, (httpx.HTTPError, OSError)):
                        hint = 'QQ 连接超时或已断开'
                    elif isinstance(error, ValueError):
                        hint = 'QQ 返回内容无法解析；常见原因是机器人账号尚未加入该群，或 OneBot 接口尚未就绪'
                    else:
                        hint = '群成员名单读取失败'
                    raise ValueError('管理 QQ 在群 %s 的状态暂时无法核对：%s。请检查 QQ 连接和机器人是否已加入该群后重试开始；未清除原暂停。' % (group, hint)) from None
                if present is None:
                    self.record('decision', group=group, reason='admin_presence_unknown')
                    raise ValueError('群 %s 的成员名单暂不可用，无法核对管理 QQ。请确认 QQ 已连接后重试开始；未清除原暂停。' % group)
                if present is not True:
                    self.record('decision', group=group, reason='master_left_group')
                    raise ValueError('管理 QQ 不在目标群中。请填写管理者的 QQ 账号（不是群号），再点击连接并开始群聊。')
                if obj.social.group_blocked(group):
                    obj.social.resume_group(group, operator='Fabula 明确开始群聊')
            obj.control('resume')
        return self.status()

    def configuration(self):
        if not self.config_path.exists():
            return dict(enabled=False, mode='observe', groups=[], reply_groups=[], admin_qq='',
                        cloud_approved=False, persona_id='')
        value = self.validate(json.loads(self.config_path.read_text(encoding='utf-8')))
        if value['persona_binding']=='default':
            from .mcp_chat_prompts import default_persona_id
            try:
                selected=default_persona_id(self.directory.parent/'admin.sqlite3')
            except (ValueError,OSError):
                # A missing or locked default-persona database must not make the
                # whole controller status unreadable; the user can still choose
                # a persona explicitly or start without one.
                selected=''
            if selected:value['persona_id']=selected
        return value

    @staticmethod
    def validate(value):
        allowed = {'enabled', 'mode', 'groups', 'reply_groups', 'admin_qq',
                   'cloud_approved', 'persona_id', 'stopped', 'hourly_token_limit',
                   'persona_binding','style_mode','style_check','persona_core','daily_life_slices'}
        if not isinstance(value, dict) or set(value) - allowed:
            raise ValueError('控制器配置字段无效。')
        value = dict(value)
        if type(value.get('enabled')) is not bool or type(value.get('cloud_approved')) is not bool:
            raise ValueError('控制器启用和云处理授权必须为布尔值。')
        if 'stopped' in value and type(value['stopped']) is not bool:
            raise ValueError('手动停止标记必须为布尔值。')
        value['hourly_token_limit'] = value.get('hourly_token_limit', 500000)
        if type(value['hourly_token_limit']) is not int or not 10000 <= value['hourly_token_limit'] <= 1000000:
            raise ValueError('每小时 Token 上限必须是 10,000–1,000,000 的整数。')
        if value.get('mode') not in ('observe', 'live'):
            raise ValueError('请选择观察或实际运行。')
        groups = value.get('groups')
        if not isinstance(groups, list) or len(groups) > 8:
            raise ValueError('最多授权八个群。')
        value['groups'] = list(dict.fromkeys(str(g).strip() for g in groups))
        replies = value.get('reply_groups', value['groups'])
        if not isinstance(replies, list) or len(replies) > 8:
            raise ValueError('回复群最多八个。')
        replies = list(dict.fromkeys(str(g).strip() for g in replies))
        if any(g not in value['groups'] for g in replies):
            raise ValueError('允许回复的群必须同时是读取范围内的群。')
        value['reply_groups'] = replies
        value['admin_qq'] = str(value.get('admin_qq', '')).strip()
        value['persona_id'] = str(value.get('persona_id', '')).strip()
        value['persona_binding']=value.get('persona_binding','default')
        value['style_mode']=value.get('style_mode','growth')
        value['style_check']=value.get('style_check','enforce')
        value['persona_core']=value.get('persona_core','full')
        value['daily_life_slices']=value.get('daily_life_slices', True)
        if type(value['daily_life_slices']) is not bool:
            raise ValueError('今日生活切片开关必须为布尔值。')
        if value['persona_binding'] not in ('default','fixed') or value['style_mode'] not in ('growth','guided'):
            raise ValueError('人格跟随或表达模式无效。')
        if value['style_check'] not in ('off','log','enforce'):
            raise ValueError('表达自检模式无效。')
        if value['persona_core'] not in ('core','full'):
            raise ValueError('人格前缀模式无效。')
        if any(not re.fullmatch(r'[1-9][0-9]{4,11}', g) for g in value['groups']):
            raise ValueError('群号须为 5–12 位数字。')
        if value['admin_qq'] and not re.fullmatch(r'[1-9][0-9]{4,11}', value['admin_qq']):
            raise ValueError('主人 QQ 须为 5–12 位数字。')
        if len(value['persona_id']) > 160 or '/' in value['persona_id'] or '\\' in value['persona_id']:
            raise ValueError('人格编号无效。')
        if value['enabled'] and (not value['groups'] or not value['admin_qq']):
            raise ValueError('启用前请填写主人 QQ 和明确授权的群。')
        if value['enabled'] and value['mode'] == 'live' and not value['cloud_approved']:
            raise ValueError('实际运行需要确认所选群消息交给当前模型服务商处理。')
        return value

    def save(self, body):
        # An explicit save/enable is the user's own recovery action; a manual
        # stop flag is never kept from a previous generation.
        if isinstance(body, dict):
            body = {key: value for key, value in body.items() if key != 'stopped'}
            if 'daily_life_slices' not in body:
                try:
                    body['daily_life_slices'] = self.configuration().get('daily_life_slices', True)
                except (OSError, ValueError):
                    body['daily_life_slices'] = True
        value = self.validate(body)
        with self.lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            atomic_json(self.config_path, value)
            self.failed_signature = None
            self.suspended = False
        self.start()
        return self.status()

    def hourly_limit(self):
        return int(self.configuration().get('hourly_token_limit', 500000))

    def set_daily_life_slices(self, enabled):
        if type(enabled) is not bool:
            raise ValueError('今日生活切片开关必须为布尔值。')
        with self.lock:
            cfg = self.configuration()
            cfg['daily_life_slices'] = enabled
            cfg = self.validate(cfg)
            self.directory.mkdir(parents=True, exist_ok=True)
            atomic_json(self.config_path, cfg)
            active = getattr(self, 'controller', None)
            if active is not None:
                active.c['behavior']['daily_life_slices'] = enabled
        return dict(ok=True, enabled=enabled)

    def set_hourly_limit(self, value):
        if type(value) is not int or not 10000 <= value <= 1000000:
            raise ValueError('每小时 Token 上限必须是 10,000–1,000,000 的整数。')
        with self.lock:
            cfg = self.configuration()
            cfg['hourly_token_limit'] = value
            self.directory.mkdir(parents=True, exist_ok=True)
            atomic_json(self.config_path, cfg)
            self.failed_signature = None
        return value

    def status(self):
        with self.lock:
            try:
                cfg = self.configuration()
                error = ''
            except (OSError, ValueError):
                cfg, error = {}, '控制器配置无法读取，未重置。'
            obj = self.controller
            receiver = self.receiver.status() if self.receiver else None
            blocked = obj.store.blocked() if obj else ''
            if obj and not blocked and any(obj.social.group_blocked(g) for g in cfg.get('groups', [])):
                blocked = 'master_left_group'
            return dict(phase=self.phase, message=error or self.note, settings=cfg,
                        persona_core=cfg.get('persona_core','full'),
                        owned=True, embedded=True, running=bool(obj),
                        thread_alive=bool(obj and obj.thread and obj.thread.is_alive()),
                        receiver=receiver, block_reason=blocked,
                        capabilities=dict(search=dict(configured=bool(settings().get('SEARCH_BASE') and settings().get('SEARCH_API_KEY')),
                            enabled=bool(obj and settings().get('SEARCH_BASE') and settings().get('SEARCH_API_KEY')),
                            note='Tavily 独立密钥；受联网开关、共享预算和限次控制，未配置时不联网。'),
                            vision=vision_capability(),
                            model=model_provider.profile_status(settings())),
                        reply_ready=bool(obj and obj.thread and obj.thread.is_alive() and receiver
                                         and receiver['state'] == 'connected' and not blocked),
                        details=obj.control('status') if obj else None)

    def start(self):
        with self.lock:
            if self.worker and self.worker.is_alive():
                return
            self.halt.clear()
            self.worker = threading.Thread(target=self._loop, name='tulpa-controller-owner', daemon=True)
            self.worker.start()

    def stop(self, *, suspend=True):
        with self.lock:
            if suspend:
                self.suspended = True
            obj = self.controller
            if obj:
                obj.control('shutdown')  # Local stop/pending invalidation before any wait.
                self.phase, self.note = 'stopping', '正在停止控制器并释放本代租约。'
        return self.status()

    def manual_stop(self):
        """Persist a user stop: keep every saved setting, never auto-resume."""
        cfg = self.configuration()
        with self.lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            atomic_json(self.config_path, dict(cfg, stopped=True))
            self.suspended = True
            self.failed_signature = None
            obj = self.controller
            if obj:
                obj.control('shutdown')
                self.phase, self.note = 'stopping', '已手动停止自动回复；配置与 QQ 连接保留，恢复需要明确操作。'
            else:
                self.phase, self.note = 'stopped', '已手动停止自动回复；配置与 QQ 连接保留，恢复需要明确操作。'
        return self.status()

    def resume_manual(self):
        """Explicit recovery from a persisted manual stop."""
        cfg = self.configuration()
        if not cfg.get('enabled'):
            raise ValueError('自动回复未启用，请先保存并启用配置。')
        return self.save(dict(cfg, enabled=True))

    def close(self):
        self.halt.set()
        self.stop()
        if self.worker and self.worker is not threading.current_thread():
            self.worker.join(15)

    def engage_local_stop(self):
        with self.lock:
            obj = self.controller
            if obj:
                try:
                    obj.set_paused(True, notify=False)
                    obj.store.set('emergency_stop', '1')
                except Exception:
                    obj.stopping.set()
                    self.suspended = True
                    raise

    def _dispose(self, *, preserve_pause=False):
        obj, receiver, stack = self.controller, self.receiver, self.stack
        if obj:
            if preserve_pause and self.restart_pause is None:
                self.restart_pause = obj.store.get('paused', '0')
            elif not preserve_pause:
                self.restart_pause = None
            obj.control('shutdown')
        if receiver:
            receiver.stop()
        if obj and obj.thread:
            obj.thread.join(12)
            if obj.thread.is_alive():
                self.phase, self.note = 'stopping', '正在等待当前模型请求结束；不启动第二个控制器。'
                return False  # Do not close its DB or replay work while it is alive.
        with self.lock:
            # Internal rebinding is not a user pause. Preserve the prior local
            # flag only after the old worker has ended; never release central stops.
            if obj and preserve_pause and self.restart_pause is not None and not self.suspended and not self.halt.is_set():
                control = (getattr(self.app.state, 'tulpa_runtime', None) or {}).get('control')
                current = control.snapshot() if control is not None else None
                cfg = self.configuration()
                if current is not None and not current.get('emergency') and not any(
                        p.get('scope_type') == 'global' and p.get('active', True) for p in current.get('pauses', [])) \
                        and cfg.get('enabled') and not cfg.get('stopped') and obj.store.get('emergency_stop') != '1':
                    obj.store.set('paused', self.restart_pause)
            self.restart_pause = None
            if stack:
                stack.close()
            self.controller = self.receiver = self.stack = self.signature = None
            self.phase, self.note = 'stopped', '控制器已停止，QQ 连接保持。'
        return True

    def _connection_note(self):
        """Name the actual missing layer instead of one generic online flag."""
        from .snowluma_managed import manager
        managed = manager(self.root).status()
        label = managed.get('phase_label') or managed.get('phase') or '未知'
        message = managed.get('message') or managed.get('code') or ''
        return f'QQ 连接尚未就绪（{label}：{message}）；就绪后自动用已保存配置启动。'

    def stable_binding(self, binding):
        """Retain one live owner across a temporary empty readiness projection.

        This does not authorize IO: transport callers still require a ready
        current binding. Revocation, generation/account changes and thread death
        retain the existing disposal path.
        """
        previous=getattr(self,'active_binding',None) or {}
        marker=previous.get('_managed')
        if binding.get('REPLY_ONEBOT_URL') or not self.controller or not marker:return binding
        from .snowluma_managed import manager
        owner=manager(self.root)
        try:state=owner._check(marker['generation'])
        except ValueError:return binding
        if (state.get('instance')==marker['instance'] and state.get('account')==marker['account']
                and owner.thread and owner.thread.is_alive()):return previous
        return binding

    def _loop(self):
        try:
            while not self.halt.is_set():
                active = False
                try:
                    cfg = self.configuration()
                    active = cfg.get('enabled') and not self.suspended and not cfg.get('stopped')
                    binding, model = self.stable_binding(sender_config()), settings()
                    from .mcp_chat_prompts import resolve_persona_details
                    persona = resolve_persona_details(preset=cfg.get('persona_id', '')) if cfg.get('enabled') else {}
                    signature = connection_signature(cfg,binding)
                    if self.controller and (not active or signature != self.signature or self.controller.stopping.is_set()):
                        if not self._dispose(preserve_pause=bool(active and (self.restart_pause is not None or not self.controller.stopping.is_set()))):
                            self.halt.wait(3)
                            continue
                    if active and self.controller:
                        self.controller.c['behavior']['daily_life_slices'] = cfg.get('daily_life_slices', True)
                        self.refresh_persona(cfg,persona)
                    if cfg.get('stopped'):
                        self.phase, self.note = 'stopped', '已手动停止自动回复；配置与 QQ 连接保留，恢复需要明确操作。'
                    if active and not self.controller and signature != self.failed_signature:
                        if not binding.get('REPLY_ONEBOT_URL'):
                            self.phase, self.note = 'waiting_connection', self._connection_note()
                        elif (not getattr(self.app.state.tulpa_mcp, 'source_base', '')
                              or not getattr(self.app.state, 'tulpa_desktop_ready', False)):
                            self.phase, self.note = 'waiting_service', '等待 Tulpa 本地服务启动。'
                        else:
                            try:
                                self._launch(cfg, binding, model, persona, signature)
                            except Exception as exc:
                                self.failed_signature = signature
                                self._dispose()
                                self.phase, self.note = 'error', ('控制器启动失败：' + str(exc))[:240]
                                self.record('driver_error', exception_type=type(exc).__name__, reason=self.note)
                except Exception:
                    self._dispose(preserve_pause=bool(active))
                    self.phase, self.note = 'error', '控制器配置、人格或绑定无法读取；请修复后重新保存。'
                    self.record('driver_error', code='configuration_unreadable')
                self.halt.wait(3)
        finally:
            while not self._dispose():
                time.sleep(1)

    def refresh_persona(self,cfg,persona):
        mode=cfg.get('persona_core','full')
        signature=hashlib.sha256(json.dumps([cfg.get('persona_id'),mode,persona],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        previous=getattr(self,'persona_signature',None)
        self.persona_signature=signature
        if previous in (None,signature):return
        obj=self.controller
        with obj.ready:
            # Keep QQ receiver/leases, invalidate old-scope work before swapping.
            obj.generation_epoch+=1
            discarded=list(obj.pending.values());obj.pending.clear()
            for history in obj.history.values():history.clear()
            old_bytes=len(obj.persona.encode('utf-8'))
            prompt=model_provider.persona_core().apply(persona['prompt'],mode)
            obj.persona=prompt;obj.personality_id=cfg.get('persona_id') or None
            obj.persona_original=persona['prompt'];obj.persona_core_mode=mode
            from .persona_identity import name_from_prompt
            from .persona_other_names import get_other_names
            name=name_from_prompt(persona['prompt'],'未命名') or '未命名'
            obj.c['persona_name']=name
            obj.c['behavior']['aliases']=[]
            obj.c['behavior']['other_names']=get_other_names(cfg.get('persona_id') or '', self_name=name)['names']
            obj.c['recharge']['command']=name+'起床'
            obj.c['model']['max_payload_bytes']=max(
                int(obj.c['model'].get('max_payload_bytes') or 0),
                int(obj.c['model'].get('max_input_tokens') or 0))+len(obj.persona.encode('utf-8'))-old_bytes
            obj.ready.notify_all()
        if obj.closure:
            for event,_ in discarded:obj.closure.settle(event.record_id,'cancelled',reason='persona_changed')
        self.record('persona_updated',state='next_generation')

    def _launch(self, cfg, binding, model_settings, persona, signature):
        module, folder = controller_module()
        if self.logs is not None:
            self.logs.protect(model_settings.get('API_KEY'), binding.get('REPLY_ONEBOT_TOKEN'))
        from . import model_provider as _model_provider
        if cfg['mode'] == 'live':
            if os.environ.get('TULPA_DELIVERY_CHECK') == '1':
                raise ValueError('当前为隔离验收，真实模型与发送未开启。')
            if not model_settings['API_KEY']:
                raise ValueError('请先在模型设置保存 API Key。')
            try:
                connection = model_provider.connection(model_settings)
            except ValueError as exc:
                raise ValueError(str(exc)) from None
        else:
            try:
                connection = model_provider.connection(model_settings, require_key=False)
            except ValueError:
                connection = None
        from .onebot import Client
        client = Client(timeout=3)
        account = client.login()
        if account == cfg['admin_qq']:
            raise ValueError('主人 QQ 不能与机器人账号相同。')
        c = json.loads((folder / 'config.example.json').read_text(encoding='utf-8'))
        c['budget']['tokens_per_hour'] = int(cfg.get('hourly_token_limit', 500000))
        c.update(mode=cfg['mode'], bot_qq=account, authorized_groups=cfg['groups'],
                 reply_groups=cfg['reply_groups'],
                 cloud_processing_approved=cfg['cloud_approved'], persona_path='',
                 memory_path=str(self.directory / 'approved-memory.json'),
                 state_directory=str(self.directory))
        c['admin'].update(admin_qq=cfg['admin_qq'], control_qqs=[], projects={})
        c['admin']['tasks']['enabled'] = False
        from .persona_identity import name_from_prompt
        from .persona_other_names import get_other_names
        persona_name = name_from_prompt(persona['prompt'], '未命名') or '未命名'
        # The active card heading is the only wake name. Legacy aliases were a
        # standalone-controller default and must not keep waking old names.
        c['persona_name'] = persona_name
        c['behavior']['aliases'] = []
        c['behavior']['other_names'] = get_other_names(cfg.get('persona_id') or '', self_name=persona_name)['names']
        c['recharge']['command'] = persona_name + '起床'
        # In the managed chat, preserve complete sentences while letting a
        # multi-sentence casual reply appear as natural separate messages.
        c['behavior'].update(segment_chat_replies=True, _natural_segment_replies=True,
                             proactive_cooldown_seconds=35, proactive_per_minute=2,
                             proactive_per_day=80, continuation_seconds=45,
                             sticker_group_window=300, sticker_group_limit=2,
                             sticker_group_cooldown=1200, sticker_min_gap=60)
        c['behavior']['style_mode']=cfg.get('style_mode','growth')
        c['behavior']['daily_life_slices']=cfg.get('daily_life_slices', True)
        c['behavior']['style_check']=cfg.get('style_check','enforce')
        c['stickers']['enabled'] = False
        c['search']['enabled'] = True  # Availability is a per-response service snapshot.
        c['search']['price_usd_per_request'] = .008  # Basic search ceiling; an estimate, never an actual receipt.
        c['search']['max_model_rounds'] = max(4, int(c['search'].get('max_model_rounds') or 4))
        c['search']['max_tool_calls'] = max(4, int(c['search'].get('max_tool_calls') or 4))
        c['search']['max_search_calls'] = max(3, int(c['search'].get('max_search_calls') or 3))
        c['search']['max_fetch_calls'] = max(2, int(c['search'].get('max_fetch_calls') or 2))
        c['search']['max_response_bytes'] = max(2 * 1024 * 1024, int(c['search'].get('max_response_bytes') or 2 * 1024 * 1024))
        c['model'].update(base_url=model_settings['API_BASE'], name=model_settings['MODEL'],
                          provider=(connection['provider'] if connection else model_settings.get('PROVIDER') or ''))
        c['model']['response_format'] = dict(type='json_object')
        if connection:
            c['model']['max_context_tokens'] = int(connection['capabilities'].get('context_tokens') or 64000)
        persona_mode = cfg.get('persona_core', 'full')
        persona_prompt = module.persona_core.apply(persona['prompt'], persona_mode)
        # Managed media continuations need room for tool history and image frames
        # in addition to the selected persona. This is a serialized-byte ceiling;
        # reserve/settle still charge actual requests through the shared ledger.
        c['model']['max_payload_bytes'] = managed_input_allowance(
            c['model'].get('max_payload_bytes') or c['model']['max_input_tokens'], persona_prompt)
        c['behavior']['persona_core_mode'] = persona_mode
        c['onebot']['base_url'] = binding['REPLY_ONEBOT_URL']
        # Existing behavior policy normalization, without CLI-only listener validation.
        module.fp.configure(c)
        module.research.configure(c)
        module.local_trace.configure(c)
        self.directory.mkdir(parents=True, exist_ok=True)
        stack = contextlib.ExitStack()
        self.stack = stack
        stack.enter_context(module.InstanceLock(self.directory / 'instance.lock'))
        for group in sorted(cfg['groups']):
            stack.enter_context(module.InstanceLock(module.group_lock_path(account, group)))
        database, marker = self.directory / 'state.sqlite3', self.directory / 'initialized.json'
        if marker.exists() and not database.exists():
            raise ValueError('预算数据库缺失，请恢复原数据库；未清零预算。')
        store = module.Store(database,latch_send_failures=False)
        # User-authorized Fabula policy: no local hourly/daily web-tool count
        # ceiling. Retain accounting and the shared monetary/token controls.
        c['_search_frequency_unlimited']=True
        if store.get('throttle_reason')=='search_quota':
            store.set('throttle_reason','');store.set('throttle_until',0)
        stack.callback(store.close)
        store.set('accept_after', math.floor(time.time()))
        atomic_json(marker, dict(version=1))
        audit = module.Audit(self.directory)
        stack.callback(audit.close)
        runtime = module.UnifiedRuntime(module.LoopbackAPI(self.app.state.tulpa_mcp.source_base),
            name='xiaofeiyu-controller', instance='tulpa-owned', account=account,
            allow_real_transport=cfg['mode'] == 'live')
        runtime.register()
        bind_local_heartbeat(runtime,self.app.state.tulpa_engines,module.RuntimeBlocked)
        def retire_owned_engine():
            # Teardown also runs after HTTP has stopped accepting requests. The
            # installed registry is the very same owner, so no self-HTTP needed.
            self.app.state.tulpa_engines.retire(runtime.engine['id'],
                operator='Tulpa controller owner', reason='Owned controller exit')
            runtime._token = None
            runtime.leases.clear()
        stack.callback(retire_owned_engine)
        from .controller_model import ModelBinding
        def protect_model_key(key):
            if self.logs is not None:self.logs.protect(key)
            closure=getattr(self.app.state,'tulpa_closure',None)
            if closure and key not in closure.secrets:closure.secrets.append(key)
        model = ModelBinding(module,c,runtime,settings,protect_model_key) if cfg['mode']=='live' else None
        # Resolve active persona in the same catalog as the UI; snapshot per generation.
        c['persona_path'] = ''
        # Existing loader requires a path in live mode; inject the already resolved
        # prompt through an explicit constructor option, not another prompt file.
        obj = module.Controller(c, store, audit, model, runtime=runtime,
                                persona=persona_prompt, p203=self.app.state.tulpa_p203,
                                personality_id=cfg.get('persona_id') or None, diagnostics=self._trace,
                                closure=getattr(self.app.state,'tulpa_closure',None))
        obj.persona_original = persona['prompt']
        obj.persona_core_mode = persona_mode
        obj.search_quota_enabled = True
        if obj.closure:
            obj.closure.secrets.extend([model_settings['API_KEY'],binding.get('REPLY_ONEBOT_TOKEN','')])
            # Daily tokens are authoritative in BudgetLedger. The independent
            # hourly token/request and explicit cost safeguards remain visible.
            c['_central_budget']=True
            c['_budget_window']=obj.closure.ledger.window
        if self.app.state.tulpa_p203:
            obj.p203 = dict(self.app.state.tulpa_p203,
                            emotion=self.app.state.tulpa_mcp.tools.chat.emotion)
        if hasattr(self.app.state.tulpa_mcp, 'tools'):
            from .controller_capabilities import ControllerCapabilities
            from .controller_actions import PokeGateway
            from .life import Life
            from .relationship import RelationshipState
            from .store import Store
            def vision_supported():
                return vision_capability().get('effective', False)
            memory_store = getattr(getattr(self.app.state, 'tulpa', None), 'store', None) or Store()
            life = Life(memory_store)
            relationship = RelationshipState(memory_store)
            obj.capabilities = ControllerCapabilities(self, obj, self.app.state.tulpa_mcp.tools.chat,
                getattr(self.app.state, 'tulpa', None), vision=vision_supported,owned=True,
                life=life,
                relationship=relationship, actions=PokeGateway(obj, obj.sender))
            obj.capabilities.growth=getattr(self.app.state,'tulpa_growth',None)
            if obj.p203:
                events = obj.p203.get('events')
                if events is not None:
                    events.emotion = self.app.state.tulpa_mcp.tools.chat.emotion
                    events.relationship = relationship
                    events.evolution = obj.p203.get('evolution')
        from .controller_search import SearchBinding
        obj.searcher=SearchBinding(module,c['search'],runtime,settings,protect_model_key)
        def deliver(permit_id, body):
            gateway=self.app.state.tulpa_gateway
            try:
                result = gateway.deliver(permit_id, body, guard=obj.sender.check_event)
            except Exception as exc:
                # A cancelled permit with no transport handoff is a known
                # rejection, not a possibly delivered message. Unknowns after
                # handoff continue to use the existing conservative path.
                with gateway.registry._read() as db:
                    permit=db.execute('SELECT state,transmit_at FROM dispatch_permits WHERE id=?',(permit_id,)).fetchone()
                if permit and permit['state']=='CANCELLED' and not permit['transmit_at']:
                    raise module.SendFailed('send_cancelled_before_transport') from exc
                raise
            complete_gateway_action(obj,result)
            return result
        runtime.deliver_callback = deliver
        def read_only_action(name, payload):
            from .onebot import READS, _pooled_client, _drop_pooled_client
            if name not in READS:
                raise ValueError('只读控制器接口不允许发送。')
            if sender_config() != binding:
                raise ValueError('QQ 绑定已变化。')
            from .snowluma_managed import guard
            guard(binding, fresh=False)
            timeout = 6.0 if name in ('fetch_ptt_text', 'get_ptt_text', 'get_record_text', 'get_record') else 5.0
            url = binding['REPLY_ONEBOT_URL'].rstrip('/')
            http = _pooled_client(url, timeout)
            try:
                response = http.post(url + '/' + name, json=payload,
                    headers={'Authorization': 'Bearer ' + binding.get('REPLY_ONEBOT_TOKEN', '')})
            except httpx.TransportError:
                _drop_pooled_client(url, timeout)
                raise
            response.raise_for_status()
            limit_bytes = 524288 if name in ('get_forward_msg', 'get_group_msg_history') else 65536
            if len(response.content) > limit_bytes:
                raise ValueError('QQ 响应过大。')
            value = response.json()
            if value.get('status') != 'ok' or value.get('retcode') != 0:
                raise ValueError('QQ 读取失败。')
            return value.get('data', {})
        obj.sender.reader.client.action = read_only_action
        obj.onebot_client = obj.sender.reader.client
        obj.traces.secrets.extend([model_settings['API_KEY'], binding.get('REPLY_ONEBOT_TOKEN', '')])
        self.controller, self.signature = obj, signature
        self.persona_signature=hashlib.sha256(json.dumps([cfg.get('persona_id'),cfg.get('persona_core','full'),persona],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        self.active_binding=dict(binding)
        self.receiver = EventReceiver(lambda raw: self._ingest(obj, raw),
                                      lambda state: self.record('receiver', state=state,
                                          generation=binding.get('_managed',{}).get('generation'),
                                          error_code=self.receiver.status().get('error_code',''),
                                          exception_type=self.receiver.status().get('error_type', '')))
        obj.start()
        self.receiver.start()
        self.phase, self.note = 'running', '控制器由 Tulpa 托管；使用当前人格、QQ 连接和统一预算/发送网关。'
        audit.write('started', mode=cfg['mode'], groups=len(cfg['groups']))
        self.record('driver_start', mode=cfg['mode'])
