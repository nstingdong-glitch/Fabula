"""One-click first run: compose existing settings, component, grant and driver.

No second configuration file and no general workflow engine. Every step writes
to the component/system that already owns that decision; a failed run keeps what
is already saved and can be retried from the failing step.
"""
import json
import re
import threading
import time

from .config import ROOT
from .desktop_routes import read_product_settings, save_product_settings
from .driver_ownership import DriverError
from .snowluma_secure import ManagedError
from .runtime_logs import REASONS

STEPS = (('settings', '检查模型设置'), ('component', '准备 SnowLuma 组件'),
         ('qq', '确认 QQ 登录'), ('authorization', '应用群授权'), ('driver', '启动群聊'))
WAIT_PHASES = {'detecting', 'starting', 'initializing', 'choosing', 'waiting_qq',
               'waiting_login', 'configuring', 'verifying', 'reconnecting', 'identity_pending'}
STOP_PHASES = {'error', 'cancelled', 'revoked', 'stopped'}
FIELDS = {'api_base', 'api_key', 'model', 'provider', 'bot_qq', 'admin_qq', 'groups', 'reply_groups',
          'mode', 'cloud_approved', 'persona_id', 'accept_terms', 'model_vision', 'auto_collect_stickers'}
QQ = re.compile(r'[1-9][0-9]{4,11}')
ACTIONS = dict(
    retry='重试；已保存的输入和配置会保留', wait='等待当前步骤',
    reuse_component='点击“重试组件”复用并恢复原 SnowLuma；凭据、QQ、群权限与人格保持不变',
    fill_settings='填写模型 API 地址、Key 与模型名称后重试',
    accept_terms='勾选 SnowLuma 协议与自动配置授权后重试',
    import_existing='在组件页导入已有 SnowLuma 连接（不会重置密码）',
    place_component='把匹配的 SnowLuma 运行包放到 Fabula 的 components/snowluma 或与 Fabula 同级的 SnowLuma 目录',
    open_qq='打开桌面 QQ 并按提示登录或扫码；同一账号会自动继续',
    select_qq='选择要绑定的 QQ 进程',
    fix_account='用原先绑定的 QQ 账号登录后重试；不会自动换号',
    confirm_bot_qq='核对机器人 QQ，或重新登录正确账号',
    fix_admin_qq='修改管理 QQ（不能与机器人 QQ 相同）',
    fill_admin_qq='填写管理 QQ',
    fill_groups='填写至少一个目标群号',
    choose_mode='选择观察或实际自动聊天',
    approve_cloud='确认所选群消息交给当前模型处理的授权（可能产生费用）',
    check_group_membership='确认机器人已在该群后重试',
    reset_emergency='在运行控制台明确解除急停',
    resume_pause='在运行控制台明确恢复暂停',
    stop_mcp_session='停止该群的外部 Agent 会话后重试',
    fix_config='修复控制器配置后重试',
    resume='明确恢复自动回复',
)


class Cancelled(Exception):
    pass


class StepError(Exception):
    def __init__(self, code, message, *, action='retry', retryable=True, **extra):
        super().__init__(message)
        self.code, self.message, self.action = code, message, action
        self.retryable, self.extra = retryable, extra


class Onboarding:
    component_wait = 1800
    controller_wait = 120
    poll = .5

    def __init__(self, app, root=ROOT):
        self.app, self.root = app, root
        self.controller = app.state.tulpa_controller
        self.lock = threading.RLock()
        self.halt = threading.Event()
        self.thread = None
        self.state = None
        self.current = ''

    @property
    def managed(self):
        value = getattr(self.app.state, 'tulpa_snowluma', None)
        if value is None:
            raise StepError('component_unavailable', 'SnowLuma 托管器尚未初始化。', action='retry')
        return value

    # ---- public ---------------------------------------------------------
    def begin(self, body):
        self._validate(body)
        with self.lock:
            if self.thread and self.thread.is_alive():
                value = self.status()
                value['reused'] = True
                return value
            if self._unchanged(body):
                value = self.status()
                value['reused'] = True
                return value
            self.halt.clear()
            self.state = dict(
                id='start-' + time.strftime('%Y%m%d%H%M%S', time.localtime()),
                phase='running', failure=None, blockers=[], reused=False,
                next_action=dict(action='wait', label=ACTIONS['wait']),
                steps=[dict(id=i, label=label, state='pending', message='', next_action=None)
                       for i, label in STEPS],
                started=time.time(), updated=time.time())
            self.thread = threading.Thread(target=self._run, args=(dict(body),),
                                           name='tulpa-onboarding', daemon=True)
            self.thread.start()
            return self.status()

    def status(self):
        with self.lock:
            value = (dict(self.state, steps=[dict(s) for s in self.state['steps']])
                     if self.state else None)
        managed = self.managed.status()
        controller = self.controller.status()
        settings = read_product_settings(self.root)
        cfg = controller.get('settings') or {}
        if value is None:
            if cfg.get('stopped'):
                phase, next_action = 'stopped', dict(action='resume', label=ACTIONS['resume'],
                                                    method='POST', path='/api/desktop/start/resume')
            elif controller.get('phase') == 'running':
                phase, next_action = 'ready', None
            else:
                phase, next_action = 'idle', dict(action='start', label='连接并开始群聊',
                                                  method='POST', path='/api/desktop/start')
            value = dict(id=None, phase=phase, failure=None, blockers=[], reused=False,
                         next_action=next_action, started=0, updated=0,
                         steps=[dict(id=i, label=label, state='pending', message='', next_action=None)
                                for i, label in STEPS])
        if value.get('phase') in ('ready', 'blocked') and cfg.get('stopped'):
            value.update(phase='stopped',
                         next_action=dict(action='resume', label=ACTIONS['resume'],
                                          method='POST', path='/api/desktop/start/resume'))
        value.update(
            managed=dict(phase=managed.get('phase'), phase_label=managed.get('phase_label'),
                         code=managed.get('code'), message=managed.get('message'),
                         account=managed.get('account'), enabled=managed.get('enabled'),
                         folder=managed.get('folder'), consent_current=bool(managed.get('consent_current')),
                         candidate=managed.get('candidate'), retryable=managed.get('retryable'),
                         selection_required=managed.get('selection_required'),
                         choices=managed.get('choices') or []),
            controller=dict(phase=controller.get('phase'), message=controller.get('message'),
                            running=controller.get('running')),
            settings=settings,
            existing=dict(admin_qq=cfg.get('admin_qq', ''), groups=cfg.get('groups', []),
                          reply_groups=cfg.get('reply_groups', []),
                          mode=cfg.get('mode', ''), cloud_approved=bool(cfg.get('cloud_approved')),
                          persona_id=cfg.get('persona_id', ''), stopped=bool(cfg.get('stopped'))),
            bot_qq=str(managed.get('account') or ''))
        snapshot = self._control_snapshot()
        paused = bool(self._pauses(snapshot, cfg.get('groups') or [], str(managed.get('account') or '')))
        if managed.get('phase') == 'ready':
            connected = 'running' if controller.get('reply_ready') and not cfg.get('stopped') and not paused and not snapshot.get('emergency') else 'connected'
            if connected == 'running' and cfg.get('mode') == 'observe':
                connected = 'observing'
            if controller.get('running') and (controller.get('receiver') or {}).get('state') != 'connected':
                connected = 'receive_unavailable'
            elif controller.get('block_reason'):
                connected = 'blocked'
        elif managed.get('phase') in ('choosing', 'waiting_qq', 'waiting_login'):
            connected = 'waiting_login'
        else:
            connected = 'connecting' if managed.get('phase') in WAIT_PHASES else 'disconnected'
        value.update(connection_state=connected, connection_message={
            'running': '群聊运行中', 'connected': '已连接，尚未开始群聊',
            'observing': '群聊观察中（不调用模型）',
            'receive_unavailable': 'QQ 已连接，群聊接收未就绪',
            'blocked': 'QQ 已连接，群聊受阻：' + REASONS.get(controller.get('block_reason'), controller.get('block_reason', '')),
            'waiting_login': '等待登录 QQ', 'connecting': '正在连接',
            'disconnected': 'QQ 连接未就绪'}.get(connected),
            connection_conflict=managed.get('conflict'))
        return value

    def repair_connection(self, action, *, accepted=False, target_account=''):
        # Connection maintenance never enables/resumes group automation.
        if target_account:
            try:
                self.managed.check_account(target_account)
            except ManagedError as exc:
                if exc.code != 'scope_mismatch':
                    raise
                raise ManagedError('scope_mismatch', '新机器人 QQ 与已导入资料或 MCP 授权不一致，请先调整对应的资料来源和授权。') from None
        if self.thread and self.thread.is_alive():
            self.halt.set()
            self.thread.join(5)
            if self.thread.is_alive():
                raise ManagedError('busy', '上一连接步骤正在退出，请稍后修复。', retryable=True)
        cfg = self.controller.configuration()
        if cfg.get('enabled') and not cfg.get('stopped'):
            self.controller.manual_stop()
        else:
            self.controller.stop()
        if action == 'reset' and target_account:
            result = self.managed.reset(accepted=accepted, target_account=target_account)
        else:
            result = getattr(self.managed, action)(accepted=accepted)
        with self.lock:
            self.state = None
        value = self.status()
        value['managed_result'] = result.get('phase')
        return value

    def stop(self):
        self.halt.set()
        thread = self.thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(5)
        self.controller.manual_stop()
        with self.lock:
            if self.state is None:
                self.state = dict(id=None, steps=[], blockers=[], failure=None)
            for step in self.state['steps']:
                if step['state'] in ('running', 'waiting'):
                    step.update(state='cancelled', message='已手动停止；已保存的配置保留。',
                                next_action=None)
            self.state.update(phase='stopped', failure=None, updated=time.time(),
                              next_action=dict(action='resume', label=ACTIONS['resume'],
                                               method='POST', path='/api/desktop/start/resume'))
        return self.status()

    def resume(self):
        snapshot = self._control_snapshot()
        if snapshot.get('emergency'):
            raise ValueError('当前处于急停：' + (snapshot.get('emergency_reason') or '未填写原因')
                             + '。未自动解除，请先在运行控制台明确恢复。')
        self.controller.resume_manual()
        deadline = time.monotonic() + self.controller_wait
        while True:
            status = self.controller.status()
            if status['phase'] == 'running' and (status.get('receiver') or {}).get('state') == 'connected':
                latest = self._control_snapshot()
                if not latest.get('emergency') and not self._pauses(latest, self.controller.configuration().get('groups', []), ''):
                    self.controller.activate()
                with self.lock:
                    self.state = self._restored('ready')
                return self.status()
            if status['phase'] in ('error', 'stopped'):
                raise ValueError(status['message'] or '控制器未能恢复。')
            if status['phase'] in ('waiting_connection', 'waiting_service'):
                with self.lock:
                    self.state = self._restored('waiting_login', dict(
                        action='open_qq', label=ACTIONS['open_qq']))
                return self.status()
            if time.monotonic() >= deadline:
                raise ValueError('等待控制器恢复超时；配置已保留，可重试。')
            time.sleep(self.poll)

    # ---- run ------------------------------------------------------------
    def _unchanged(self, body):
        """A repeated click on an already working setup starts nothing again."""
        if any(isinstance(body.get(key), str) and body[key].strip()
               for key in ('api_base', 'api_key', 'model')):
            return False
        settings=read_product_settings(self.root)
        if any(key in body and body[key]!=bool(settings.get(key)) for key in ('model_vision','auto_collect_stickers')):
            return False
        try:
            managed = self.managed.status()
            cfg = self.controller.configuration()
        except (ManagedError, OSError, ValueError):
            return False
        if managed.get('phase') != 'ready' or not self.controller.status().get('reply_ready') or cfg.get('stopped'):
            return False
        account = str(managed.get('account') or '')
        groups = body.get('groups') or cfg.get('groups')
        replies = (body['reply_groups'] if 'reply_groups' in body
                   else cfg.get('reply_groups', cfg.get('groups') or []))
        mode = body.get('mode') or cfg.get('mode')
        cloud = body['cloud_approved'] if 'cloud_approved' in body else cfg.get('cloud_approved')
        persona = body['persona_id'] if 'persona_id' in body else cfg.get('persona_id', '')
        return (str(body.get('bot_qq') or account) == account
                and str(body.get('admin_qq') or cfg.get('admin_qq') or '') == cfg.get('admin_qq')
                and list(groups) == list(cfg.get('groups') or [])
                and list(replies) == list(cfg.get('reply_groups') or [])
                and mode == cfg.get('mode')
                and bool(cloud) == bool(cfg.get('cloud_approved'))
                and persona == cfg.get('persona_id', ''))

    def _run(self, body):
        try:
            self._step('settings', lambda: self._settings_step(body))
            managed = self._step('component', lambda: self._component_step(body))
            account, admin = self._step('qq', lambda: self._qq_step(body, managed))
            cfg, grant = self._step('authorization', lambda: self._authorization_step(body, account, admin))
            self._step('driver', lambda: self._driver_step(account, cfg))
            with self.lock:
                self.state['phase'] = 'blocked' if self.state['blockers'] else 'ready'
                self.state['next_action'] = (dict(action=self.state['blockers'][0]['action'],
                                                   label=ACTIONS[self.state['blockers'][0]['action']], method='POST',
                                                   path=self.state['blockers'][0].get('path', ''))
                                             if self.state['blockers'] else None)
                self.state['updated'] = time.time()
        except Cancelled:
            with self.lock:
                if self.state.get('phase') == 'running':
                    self.state.update(phase='stopped', updated=time.time(),
                                      next_action=dict(action='resume', label=ACTIONS['resume'],
                                                       method='POST', path='/api/desktop/start/resume'))
        except StepError as exc:
            self._fail(exc)
        except ManagedError as exc:
            self._fail(StepError(exc.code, str(exc), action='retry',
                                 retryable=bool(getattr(exc, 'retryable', False))))
        except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
            self._fail(StepError('internal_error', f'一键启动未完成：{exc}', action='retry'))
        except Exception as exc:
            self._fail(StepError('internal_error',
                                 f'一键启动未完成（{type(exc).__name__}），可重试或查看诊断。', action='retry'))

    def _step(self, step_id, func):
        self._alive()
        self.current = step_id
        self._set_step(step_id, 'running', '正在执行。', dict(action='wait', label=ACTIONS['wait']))
        value = func()
        self._set_step(step_id, 'done', self._done_message(step_id, value), None)
        return value

    def _done_message(self, step_id, value):
        if step_id == 'settings':
            return f"模型设置已就绪（{value.get('model')}）。"
        if step_id == 'component':
            return f"SnowLuma 已就绪（QQ {value.get('account')}，版本 {value.get('version')}）。"
        if step_id == 'qq':
            return f'机器人 QQ {value[0]}；管理 QQ {value[1]}。'
        if step_id == 'authorization':
            grant = value[1]
            note = grant.get('note') or ''
            cfg = value[0]
            return (f"群授权已写入现有体系：读取 {'、'.join(cfg['groups'])}；"
                    f"允许回复 {'、'.join(cfg.get('reply_groups') or []) or '无（仅观察）'}。{note}")
        return '控制器已由 Fabula 托管并开始处理群消息。'

    # ---- steps ----------------------------------------------------------
    def _settings_step(self, body):
        update = {key: body[key].strip() for key in ('api_base', 'api_key', 'model', 'provider')
                  if isinstance(body.get(key), str) and body[key].strip()}
        update.update({key:body[key] for key in ('model_vision','auto_collect_stickers') if key in body})
        if update:
            try:
                save_product_settings(update, self.root)
            except ValueError as exc:
                raise StepError('settings_invalid', str(exc), action='fill_settings',
                                retryable=False) from None
        values = read_product_settings(self.root)
        if not values.get('configured'):
            raise StepError('settings_required', '请填写模型 API 地址、API Key 与模型名称。',
                            action='fill_settings', retryable=False)
        if values.get('environment_overrides'):
            values['note'] = '部分设置来自进程环境变量；保存的界面设置不会被环境变量覆盖，重启后仍以已保存值为准。'
        return values

    def _component_step(self, body):
        deadline = time.monotonic() + self.component_wait
        started = False
        while True:
            self._alive()
            status = self.managed.status()
            phase = status.get('phase') or 'idle'
            if phase == 'ready':
                return {**status, 'account': status.get('account') or ''}
            if not started and phase not in WAIT_PHASES:
                started = True
                status = self._start_component(status, body)
                phase = status.get('phase') or 'idle'
            if phase in WAIT_PHASES:
                self._set_step('component', 'waiting',
                               f"SnowLuma：{status.get('phase_label') or phase}。{status.get('message') or ''}",
                               self._component_action(status))
            elif phase in STOP_PHASES or status.get('code'):
                code = status.get('code') or ('consent_required' if phase == 'revoked' else 'component_failed')
                raise StepError(code, status.get('message') or 'SnowLuma 未能就绪。',
                                action='accept_terms' if phase == 'revoked' else self._action(code),
                                retryable=bool(status.get('retryable', True)),
                                choices=status.get('choices') or [],
                                selection_required=bool(status.get('selection_required')))
            else:
                raise StepError('component_missing', '没有可自动接管的 SnowLuma 运行包。',
                                action='place_component', retryable=True)
            if time.monotonic() >= deadline:
                raise StepError('component_timeout', '等待 SnowLuma 就绪超时；已保存的配置会保留。',
                                action='retry')
            if self.halt.wait(self.poll):
                raise Cancelled

    def _start_component(self, status, body):
        phase = status.get('phase') or 'idle'
        if status.get('consent_current') and status.get('folder'):
            if phase == 'revoked':
                raise StepError('consent_required', 'SnowLuma 授权已撤销，需要重新勾选协议。',
                                action='accept_terms', retryable=False)
            try:
                return self.managed.retry()
            except ManagedError as exc:
                raise StepError(exc.code, str(exc), action=self._action(exc.code),
                                retryable=bool(getattr(exc, 'retryable', True))) from None
        try:
            preview = self.managed.autodetect()
        except ManagedError as exc:
            raise StepError(exc.code, str(exc), action=self._action(exc.code),
                            retryable=bool(getattr(exc, 'retryable', True))) from None
        if preview.get('mode') != 'local':
            raise StepError('existing_installation',
                            '检测到已有 SnowLuma 配置；需要导入这份连接，不会重置其管理密码。',
                            action='import_existing', retryable=False,
                            candidate=preview.get('candidate'))
        if body.get('accept_terms') is not True:
            raise StepError('consent_required', '首次接入需要勾选 SnowLuma 协议与自动配置授权。',
                            action='accept_terms', retryable=False)
        try:
            return self.managed.begin(dict(accepted=True, fingerprint=preview['consent_fingerprint'],
                                           selection_id=preview['selection_id']))
        except ManagedError as exc:
            raise StepError(exc.code, str(exc), action=self._action(exc.code),
                            retryable=bool(getattr(exc, 'retryable', True))) from None

    def _component_action(self, status):
        phase = status.get('phase')
        if phase == 'choosing' and status.get('selection_required'):
            return dict(action='select_qq', label=ACTIONS['select_qq'],
                        method='POST', path='/api/desktop/snowluma/managed/select',
                        choices=status.get('choices') or [],
                        selection_required=True)
        if phase in ('waiting_qq', 'waiting_login', 'reconnecting'):
            return dict(action='open_qq', label=ACTIONS['open_qq'])
        return dict(action='wait', label=ACTIONS['wait'])

    def _qq_step(self, body, managed):
        account = str(managed.get('account') or '')
        if not account:
            raise StepError('qq_not_ready', '尚未取得已登录的机器人 QQ。', action='open_qq')
        expected = str(body.get('bot_qq') or '').strip()
        if expected and expected != account:
            raise StepError('bot_account_mismatch',
                            f'当前登录的机器人 QQ 是 {account}，与填写的 {expected} 不一致；未自动换号。',
                            action='confirm_bot_qq', retryable=False,
                            bot_qq=account, requested_bot_qq=expected)
        try:
            cfg = self.controller.configuration()
        except (OSError, ValueError) as exc:
            raise StepError('controller_config_invalid', f'控制器配置无法读取：{exc}',
                            action='fix_config', retryable=False) from None
        admin = str(body.get('admin_qq') or cfg.get('admin_qq') or '').strip()
        if not admin:
            raise StepError('admin_required', '请填写管理 QQ。', action='fill_admin_qq', retryable=False)
        if admin == account:
            raise StepError('admin_is_bot', '管理 QQ 不能与机器人 QQ 相同；这是两个不同身份。',
                            action='fix_admin_qq', retryable=False)
        return account, admin

    def _authorization_step(self, body, account, admin):
        try:
            cfg = self.controller.configuration()
        except (OSError, ValueError) as exc:
            raise StepError('controller_config_invalid', f'控制器配置无法读取：{exc}',
                            action='fix_config', retryable=False) from None
        groups = body.get('groups') or cfg.get('groups') or []
        if not groups:
            raise StepError('groups_required', '请填写至少一个读取群号。',
                            action='fill_groups', retryable=False)
        replies = (body['reply_groups'] if 'reply_groups' in body
                   else cfg.get('reply_groups', cfg.get('groups') or []))
        if not isinstance(replies, list) or any(group not in groups for group in replies):
            raise StepError('reply_groups_invalid', '允许回复的群必须同时是读取范围内的群。',
                            action='fill_groups', retryable=False)
        mode = body.get('mode') or cfg.get('mode') or ''
        if mode not in ('observe', 'live'):
            raise StepError('mode_required', '请选择观察或实际自动聊天。',
                            action='choose_mode', retryable=False)
        if mode == 'live' and not replies:
            raise StepError('reply_groups_required', '实际自动聊天需要至少一个允许回复的群。',
                            action='choose_mode', retryable=False)
        cloud = body['cloud_approved'] if 'cloud_approved' in body else cfg.get('cloud_approved', False)
        if mode == 'live' and not cloud:
            raise StepError('cloud_required',
                            '实际自动聊天需要确认授权把所选群消息交给当前模型处理（可能产生费用）。',
                            action='approve_cloud', retryable=False)
        persona = body['persona_id'] if 'persona_id' in body else cfg.get('persona_id', '')
        saved = self.controller.save(dict(enabled=False, mode=mode, groups=groups,
                                          reply_groups=replies, admin_qq=admin,
                                          cloud_approved=bool(cloud), persona_id=persona))
        values = saved.get('settings') or dict(mode=mode, groups=groups, reply_groups=replies,
                                               admin_qq=admin, cloud_approved=bool(cloud),
                                               persona_id=persona)
        grant = self._extend_grant(account, values.get('reply_groups') or [])
        return values, grant

    def _extend_grant(self, account, groups):
        access = (getattr(self.app.state, 'tulpa_p203', None) or {}).get('access')
        if access is None:
            return dict(applied=False, note='授权体系尚未初始化；本次由控制器现有群授权承担，未新建 Token。')
        candidates = [c for c in access.list().get('connections', [])
                      if not c['revoked'] and c['valid'] and c['scope']['chat'] and c['scope']['send']
                      and 'qq' in c['scope']['platforms'] and c['scope'].get('chat_account') == account]
        if not candidates:
            return dict(applied=False,
                        note='未发现同账号的持续群聊授权；本次由控制器现有群授权承担，未新建 Token。')
        candidates.sort(key=lambda c: c.get('updated_at') or 0, reverse=True)
        grant = candidates[0]
        pairs = grant['scope']['conversations']
        if not pairs:
            return dict(applied=False, grant_id=grant['id'], note='该授权已允许全部 QQ 会话，无需追加。')
        try:
            existing = [json.loads(pair) for pair in pairs]
        except (TypeError, ValueError):
            raise StepError('grant_invalid', '现有持续群聊授权的会话记录无法读取，未覆盖该授权。',
                            action='fix_config', retryable=False) from None
        known = {tuple(pair) for pair in existing}
        missing = [['qq', f'{account}:group:{group}'] for group in groups
                   if ('qq', f'{account}:group:{group}') not in known]
        if not missing:
            return dict(applied=False, grant_id=grant['id'], note='目标群已在现有授权内，未新增配置。')
        try:
            access.update_scope(grant['id'], dict(conversations=existing + missing),
                                expected_revision=grant['revision'])
        except (ValueError, LookupError) as exc:
            raise StepError('grant_group_unavailable', f'目标群未能写入现有授权：{exc}',
                            action='check_group_membership', retryable=False) from None
        return dict(applied=True, grant_id=grant['id'],
                    note='目标群已写入现有持续群聊授权，未新建第二份配置或 Token。')

    def _driver_step(self, account, cfg):
        snapshot = self._control_snapshot()
        if snapshot.get('emergency'):
            raise StepError('emergency_stop',
                            '当前处于急停：' + (snapshot.get('emergency_reason') or '未填写原因')
                            + '。未自动解除，请在运行控制台明确恢复。',
                            action='reset_emergency', retryable=False)
        self._set_blockers(self._pauses(snapshot, cfg['groups'], account))
        pairs = getattr(self.app.state, 'tulpa_p203', None) or {}
        owners = pairs.get('owners')
        if owners is None:
            raise StepError('authorization_unavailable', '群驱动归属尚未初始化，未启动第二个驱动。',
                            action='retry')
        for group in cfg['groups']:
            if self._active_session(account, group):
                raise StepError('mcp_session_active',
                                f'群 {group} 仍有外部 Agent 会话在运行；同一群只保留一个自动驱动，'
                                '请先停止该会话。',
                                action='stop_mcp_session', retryable=False)
        self._claim(owners, cfg['groups'], snapshot)
        self.controller.save(dict(enabled=True, mode=cfg['mode'], groups=cfg['groups'],
                                   reply_groups=cfg.get('reply_groups') or [],
                                   admin_qq=cfg['admin_qq'], cloud_approved=cfg['cloud_approved'],
                                   persona_id=cfg.get('persona_id', '')))
        deadline = time.monotonic() + self.controller_wait
        while True:
            self._alive()
            status = self.controller.status()
            if status['phase'] == 'running' and (status.get('receiver') or {}).get('state') == 'connected':
                latest = self._control_snapshot()
                if latest.get('emergency'):
                    self._set_blockers([dict(code='emergency_stop',
                                             reason=latest.get('emergency_reason') or '未填写原因',
                                             action='reset_emergency', path='/api/admin/runtime/emergency',
                                             message='控制器已启动，但全局急停仍在，未发送任何消息。')])
                else:
                    if self._revision(latest) != self._revision(snapshot):
                        self._claim(owners, cfg['groups'], latest)
                    self._set_blockers(self._pauses(latest, cfg['groups'], account))
                    if not self._pauses(latest, cfg['groups'], account):
                        try:
                            status = self.controller.activate()
                            if not status.get('reply_ready'):
                                self._set_blockers([dict(code=status.get('block_reason') or 'reply_not_ready',
                                    message=REASONS.get(status.get('block_reason'), '群聊驱动仍受本地停止或预算限制；请在运行控制台明确处理。'),
                                    action='fix_config')])
                        except (ValueError, RuntimeError) as exc:
                            raise StepError('group_reply_blocked', str(exc), action='fix_config', retryable=False) from None
                return status
            if status['phase'] in ('error', 'stopped'):
                raise StepError('controller_error', status['message'] or '控制器未能启动。',
                                action='retry')
            if status['phase'] in ('waiting_connection', 'waiting_service'):
                self._set_step('driver', 'waiting', status['message'],
                               dict(action='open_qq', label=ACTIONS['open_qq']))
            elif status['phase'] == 'running':
                receiver = status.get('receiver') or {}
                self._set_step('driver', 'waiting', receiver.get('note') or '正在连接群聊事件接收器。',
                               dict(action='retry', label='重试连接'))
            if time.monotonic() >= deadline:
                raise StepError('controller_timeout', '等待群聊控制器启动超时；已保存的群授权会保留。',
                                action='retry')
            if self.halt.wait(self.poll):
                raise Cancelled

    def _claim(self, owners, groups, snapshot):
        for group in groups:
            owner = owners.owner(group)
            if (owner and owner.get('driver') == 'controller'
                    and int(owner.get('control_revision') or 0) == self._revision(snapshot)):
                continue
            try:
                owners.claim(group, dict(driver='controller', confirm=True, stop_old=True,
                                         operator='Fabula 一键启动'), control=snapshot)
            except DriverError as exc:
                raise StepError(exc.code, str(exc), action='retry', retryable=False) from None

    def _active_session(self, account, group):
        access = (getattr(self.app.state, 'tulpa_p203', None) or {}).get('access')
        if access is None:
            return False
        with access.connect() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_sessions'").fetchone():
                return False
            return bool(db.execute('SELECT 1 FROM chat_sessions WHERE active=1 AND conversation_id=?',
                                   (f'{account}:group:{group}',)).fetchone())

    def _control_snapshot(self):
        control = (getattr(self.app.state, 'tulpa_p203', None) or {}).get('control')
        return control.snapshot() if control is not None else {}

    @staticmethod
    def _revision(snapshot):
        try:
            return int((snapshot or {}).get('revision') or 0)
        except (TypeError, ValueError):
            return 0

    def _pauses(self, snapshot, groups, account):
        result = []
        for pause in snapshot.get('pauses') or []:
            if not pause.get('active'):
                continue
            scope_type, scope_id = pause.get('scope_type'), str(pause.get('scope_id') or '')
            if scope_type != 'global' and not (scope_type == 'group' and
                                               scope_id in set(groups) | {f'{account}:group:{g}' for g in groups}):
                continue
            result.append(dict(code='paused', scope=f'{scope_type}:{scope_id}',
                               reason=pause.get('reason') or '未填写原因',
                               action='resume_pause', path='/api/admin/runtime/pause/release',
                               message=f'范围 {scope_type}:{scope_id} 处于暂停：{pause.get("reason") or "未填写原因"}'
                                       '。未自动恢复。'))
        return result

    # ---- state helpers ---------------------------------------------------
    def _alive(self):
        if self.halt.is_set():
            raise Cancelled()

    def _set_step(self, step_id, state, message, next_action):
        with self.lock:
            for step in self.state['steps']:
                if step['id'] == step_id:
                    step.update(state=state, message=message, next_action=next_action)
            self.state['updated'] = time.time()

    def _set_blockers(self, blockers):
        with self.lock:
            self.state['blockers'] = list(blockers)

    def _fail(self, exc):
        with self.lock:
            if self.state is None:
                return
            action = dict(action=exc.action, label=ACTIONS.get(exc.action, ACTIONS['retry']),
                          path=self._action_path(exc.action), method='POST' if self._action_path(exc.action) else '',
                          message=exc.message, retryable=exc.retryable)
            for step in self.state['steps']:
                if step['id'] == self.current:
                    step.update(state='failed', message=exc.message, next_action=action)
            self.state.update(phase='failed', updated=time.time(), next_action=action,
                              failure=dict(step=self.current, code=exc.code, message=exc.message,
                                           retryable=exc.retryable, **exc.extra))

    @staticmethod
    def _action_path(action):
        return {'reset_emergency': '/api/admin/runtime/emergency',
                'resume_pause': '/api/admin/runtime/pause/release',
                'select_qq': '/api/desktop/snowluma/managed/select',
                'resume': '/api/desktop/start/resume',
                'reuse_component': '/api/desktop/snowluma/managed/retry',
                'retry': '/api/desktop/start'}.get(action, '')

    def _restored(self, phase, next_action=None):
        return dict(id='resume-' + time.strftime('%Y%m%d%H%M%S', time.localtime()), phase=phase,
                    failure=None, blockers=[], reused=False, next_action=next_action,
                    steps=[dict(id=i, label=label, state='done', message='',
                                next_action=None) for i, label in STEPS],
                    started=time.time(), updated=time.time())

    @staticmethod
    def _action(code):
        return {'component_missing': 'place_component',
                'installation_bound': 'reuse_component',
                'folder_missing': 'reuse_component',
                'owned_elsewhere': 'import_existing',
                'folder_unreadable': 'retry',
                'existing_installation': 'import_existing',
                'credential_unavailable': 'import_existing',
                'consent_required': 'accept_terms',
                'unsupported_mode': 'place_component',
                'account_mismatch': 'fix_account',
                'unexpected_account': 'fix_account',
                'external_hook_present': 'import_existing',
                'login_timeout': 'open_qq',
                'managed_not_ready': 'open_qq',
                'login_lost': 'open_qq'}.get(code, 'retry')

    # ---- boundary validation --------------------------------------------
    @staticmethod
    def _validate(body):
        if not isinstance(body, dict) or set(body) - FIELDS:
            raise ValueError('一键启动字段无效。')
        for key in ('api_base', 'api_key', 'model', 'bot_qq', 'admin_qq', 'mode', 'persona_id'):
            if key in body and not isinstance(body[key], str):
                raise ValueError(f'{key} 必须是字符串。')
        if len(str(body.get('api_base', ''))) > 2048 or len(str(body.get('api_key', ''))) > 4096:
            raise ValueError('模型配置过长。')
        if len(str(body.get('model', ''))) > 200 or len(str(body.get('persona_id', ''))) > 160:
            raise ValueError('模型名称或人格编号过长。')
        if len(str(body.get('provider', ''))) > 40:
            raise ValueError('服务商标识过长。')
        for key in ('api_base', 'api_key', 'model', 'persona_id'):
            if any(ord(c) < 32 for c in str(body.get(key, ''))):
                raise ValueError('配置中不能包含换行或控制字符。')
        if 'groups' in body:
            groups = body['groups']
            if not isinstance(groups, list) or not 1 <= len(groups) <= 8:
                raise ValueError('请填写 1–8 个读取群号。')
            if any(not isinstance(g, str) or not QQ.fullmatch(g.strip()) for g in groups):
                raise ValueError('群号须为 5–12 位数字。')
        if 'reply_groups' in body:
            replies = body['reply_groups']
            if not isinstance(replies, list) or len(replies) > 8:
                raise ValueError('回复群最多八个。')
            if any(not isinstance(g, str) or not QQ.fullmatch(g.strip()) for g in replies):
                raise ValueError('回复群号须为 5–12 位数字。')
        for key in ('bot_qq', 'admin_qq'):
            value = str(body.get(key, '')).strip()
            if value and not QQ.fullmatch(value):
                raise ValueError(f'{key} 须为 5–12 位数字。')
        if 'mode' in body and body['mode'] not in ('observe', 'live'):
            raise ValueError('运行方式只能是观察或实际自动聊天。')
        for key in ('cloud_approved', 'accept_terms', 'model_vision', 'auto_collect_stickers'):
            if key in body and type(body[key]) is not bool:
                raise ValueError(f'{key} 必须为布尔值。')
