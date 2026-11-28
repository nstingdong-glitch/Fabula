"""User-authorized configuration of a selected local SnowLuma installation.

No package download, component copying, or Agent-facing management API.
"""
import atexit
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import threading
import time

from .snowluma_secure import (ManagedError, SecretVault, atomic_json, file_lock,
                             local_path, private_directory, read_json)
from .snowluma_local import LocalInstallation, fingerprint, same_folder, binding_owner
from .snowluma_runtime import (SnowLumaAPI, WindowsRuntime, free_port, port_available,
                               port_diagnostics)


PHASES = dict(idle='等待准备 SnowLuma 组件', detecting='核对本地运行文件',
    starting='后台启动', initializing='首次初始化', choosing='选择 QQ',
    identity_pending='身份待核验', waiting_qq='等待打开 QQ', waiting_login='等待 QQ 登录', configuring='配置 OneBot',
    verifying='验证连接', ready='QQ 已就绪', reconnecting='连接恢复中',
    cancelled='已取消', revoked='已撤销授权', stopped='托管服务已停止', error='接入未完成')


def load_manifest():
    return read_json(Path(__file__).with_name('snowluma_manifest.json'))


def consent_key(manifest):
    value = {k:manifest[k] for k in ('version','adapter','agreements','scope')}
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class ManagedSnowLuma:
    def __init__(self, root, *, manifest=None, runtime=None, api_factory=SnowLumaAPI,
                 installer_factory=LocalInstallation, vault_factory=SecretVault,
                 on_invalidated=lambda:None, probe=None, poll_seconds=3,
                 login_timeout=180, event_timeout=20, login_lost_timeout=1800,
                 auto_select_single=True, check_account=lambda account:None):
        self.root = local_path(root)
        self.directory = self.root/'data/snowluma-managed'
        self.state_path = self.directory/'state.json'
        self.manifest = manifest if manifest is not None else load_manifest()
        self.runtime = runtime or WindowsRuntime()
        self.api_factory, self.installer_factory = api_factory, installer_factory
        self.installations = installer_factory(self.manifest, self.directory)
        self.previews = {}
        self.auto_select_single, self.check_account = auto_select_single, check_account
        self.vault = vault_factory(self.directory)
        self.on_invalidated, self.probe = on_invalidated, probe
        self.poll_seconds = max(.02, poll_seconds)
        self.login_timeout = max(.1, min(180, login_timeout))
        self.event_timeout = max(.1, min(20, event_timeout))
        self.login_lost_timeout = max(10, min(7200, login_lost_timeout))
        self.halt = threading.Event()
        self.thread = None
        self.mutex = threading.RLock()
        self.api = None
        self.heartbeat = None
        self._fresh_sig = None
        self._fresh_mono = 0.0

    def state(self):
        return read_json(self.state_path, dict(schema=1, phase='idle', enabled=False, generation=0))

    def _require_permission(self):
        if not self._permitted():
            raise ManagedError('unsupported_mode', '当前仅支持自动接管本机已有的匹配 SnowLuma 运行包。')

    def _permitted(self):
        component = self.manifest.get('component')
        return (self.manifest.get('mode') == 'user_selected_local_directory'
                or bool(isinstance(component, dict) and component.get('directories')))

    def component_folders(self):
        """Delivered or side-by-side component folders, in priority order.

        The recorded folder comes first so an existing valid installation is
        reused instead of re-initialized. No download, copy or folder picker.
        """
        rows = []
        try: state = self.state()
        except ManagedError: state = {}
        recorded = (state.get('installation') or {}).get('folder')
        bundled = self.root/'components/snowluma'
        # A copied internal binding belongs to this copy, never the old master.
        if (recorded and state.get('mode') != 'external' and self._internal_folder(recorded)
                and bundled.is_dir() and not same_folder(recorded, bundled)):
            recorded = str(bundled)
        if recorded:
            try: rows.append(local_path(recorded))
            except (ManagedError, OSError): pass
        component = self.manifest.get('component')
        for relative in (component.get('directories') if isinstance(component, dict) else []) or []:
            if not isinstance(relative, str) or not relative:
                continue
            try: folder = local_path(self.root / relative)
            except (ManagedError, OSError): continue
            if folder not in rows: rows.append(folder)
        return [folder for folder in rows if folder.is_dir()]

    def component_folder(self):
        folders = self.component_folders()
        return str(folders[0]) if folders else ''

    def autodetect(self):
        """Return the same preview ``inspect`` gives for the best local package.

        Reuses every existing verification (version, agreements, file tree) and
        never rewrites another root's install: a non-owned package with existing
        configuration is reported for the import path instead.
        """
        self._require_permission()
        self._recover_binding()
        skipped, existing = [], None
        for folder in self.component_folders():
            try:
                preview = self.inspect(str(folder))
            except ManagedError as exc:
                skipped.append(dict(folder=str(folder), code=exc.code, message=str(exc)))
                continue
            if preview.get('mode') == 'local':
                return dict(preview, candidate=str(folder), skipped=skipped)
            if existing is None:
                existing = dict(preview, candidate=str(folder), skipped=skipped)
        if existing is not None:
            return existing
        raise ManagedError('component_missing',
            '内置 QQ 连接组件缺失或无法使用；请重新完整复制 Fabula，或在高级设置选择已有 SnowLuma。',
            retryable=True)

    def _recover_binding(self):
        """Reuse the recorded installation, including a verified directory move."""
        state = self.state()
        old = state.get('installation') or {}
        if not old.get('folder') or state.get('mode') == 'external':
            return state
        bundled = self.root/'components/snowluma'
        copied = (self._internal_folder(old['folder']) and bundled.is_dir()
                  and not same_folder(old['folder'], bundled))
        if local_path(old['folder']).is_dir() and not copied:
            return state
        for folder in self.component_folders():
            marker = read_json(folder/'config/tulpa-owner.json')
            if not marker.get('instance') or marker['instance'] != state.get('instance'):
                continue
            receipt = self.installations.inspect(str(folder))
            if receipt.get('mode') != 'local' or receipt.get('files') != old.get('files'):
                raise ManagedError('installation_changed', '迁移后的 SnowLuma 运行文件已变化，请重新核对原运行包；现有配置与凭据已保留。')
            with file_lock(self.directory/'state.lock'):
                current = self.state()
                if current.get('generation') != state.get('generation'):
                    raise ManagedError('busy', '组件状态已变化，请点击“重试组件”重新核对。', retryable=True)
                current['installation'] = receipt
                if self._consented(state):
                    current['consent'] = dict(state['consent'], source=receipt['fingerprint'])
                current['message'] = '已找到并复用迁移后的原 SnowLuma；现有凭据、QQ 与配置已保留。'
                self._write(current)
            return current
        raise ManagedError('folder_missing', '原绑定的 SnowLuma 目录不可用。请恢复原目录，或将原运行包连同 config 迁入当前 Fabula 后点击“重试组件”；不会改用空白安装或重置凭据。', retryable=True)

    @staticmethod
    def _internal_folder(folder):
        path = Path(folder)
        return path.name.lower() == 'snowluma' and path.parent.name.lower() == 'components'

    def conflict(self):
        state = self.state()
        handed = state.get('handoff_to') or {}
        if handed.get('root') and not same_folder(handed['root'], self.root):
            owner = binding_owner(dict(tulpa_root=handed['root'], instance=handed.get('instance')))
            if owner:
                return owner
        folder = (self.root/'components/snowluma' if self._internal_folder(
            (state.get('installation') or {}).get('folder', '')) else
            local_path((state.get('installation') or {}).get('folder') or self.root/'components/snowluma'))
        marker = read_json(folder/'config/tulpa-owner.json')
        if marker.get('tulpa_root') and not same_folder(marker['tulpa_root'], self.root):
            return binding_owner(marker)
        return None

    def repair(self, *, accepted=False, target_account=''):
        owner = self.conflict()
        if owner:
            raise ManagedError('owned_elsewhere', '连接正由 '+owner['root']+' 使用；请明确点击“退出旧实例并接管”。', retryable=True)
        state = self._recover_binding()
        if state.get('mode') == 'external':
            raise ManagedError('existing_installation', '当前使用高级导入的外部连接；请在高级设置检测原连接，未改成内置组件。')
        if self._consented(state) and state.get('phase') != 'revoked':
            return self.retry()
        if accepted is not True:
            raise ManagedError('consent_required', '请先勾选内置 QQ 组件使用条款与自动配置授权。')
        preview = self.autodetect()
        return self.begin(dict(accepted=True, fingerprint=preview['consent_fingerprint'], selection_id=preview['selection_id']),
                          target_account=target_account)

    def reset(self, *, accepted=False, target_account=''):
        if self.conflict():
            raise ManagedError('owned_elsewhere', '原实例仍在使用此连接；请明确点击“退出旧实例并接管”。')
        state = self.state()
        if state.get('mode') == 'external':
            raise ManagedError('existing_installation', '外部导入的连接请在高级设置维护；未重置外部组件。')
        target_account = target_account or state.get('account') or state.get('target_account', '')
        if target_account:
            if not re.fullmatch(r'[1-9][0-9]{4,9}', target_account):
                raise ManagedError('invalid_account', '请输入完整的机器人 QQ 号。')
            self.check_account(target_account)
        if not self._consented(state) and not accepted:
            raise ManagedError('consent_required', '请先勾选内置 QQ 组件使用条款与自动配置授权。')
        consented = self._consented(state) and state.get('phase') != 'revoked'
        folder = self.root/'components/snowluma'
        if not folder.is_dir():
            raise ManagedError('component_missing', '内置 QQ 连接组件缺失，请重新完整复制 Fabula。')
        # Explicit reset archives only this copy's connection state, not its QQ
        # data, chat/memory/grants/ledger, or any external installation.
        resume = getattr(self, 'resume_after_exit', False)
        self.resume_after_exit = False
        try:
            report = self.shutdown(reason='重置 QQ 连接')
        finally:
            self.resume_after_exit = resume
        if report['residual'] or report.get('worker_timeout'):
            raise ManagedError('busy', '原受管服务尚未退出；未重建连接，请稍后修复。', retryable=True)
        backup = self.directory/'reset-backups'/secrets.token_hex(8)
        private_directory(backup)
        paths = [self.state_path, self.directory/'credentials.dpapi']
        config = folder/'config'
        paths += [config/name for name in ('tulpa-owner.json', 'runtime.json', 'webui.json', 'onebot.json')]
        paths += list(config.glob('onebot_*.json'))
        for path in paths:
            if not path.is_file():
                continue
            saved = backup/('config' if path.parent == config else 'managed')/path.name
            saved.parent.mkdir(exist_ok=True)
            shutil.copy2(path, saved)
            if saved.read_bytes() != path.read_bytes():
                raise ManagedError('backup_failed', '连接状态备份校验失败，未继续重置。')
        for path in paths:
            path.unlink(missing_ok=True)
        return self.repair(accepted=consented or accepted, target_account=target_account)

    def takeover(self, *, accepted=False):
        import httpx
        owner = self.conflict()
        if owner:
            if not owner['url']:
                raise ManagedError('owner_unavailable', '已核对原 SnowLuma 仍在运行，但原 Fabula 无法接收有序退出请求；请在原实例托盘彻底退出后重试。')
            response = httpx.post(owner['url']+'/api/desktop/exit-request',
                                  json={'confirmed': True, 'handoff_to': str(self.root), 'instance': self.state().get('instance')},
                                  headers={'X-Tulpa-UI': '1', 'X-ChatWeave-UI': '1'}, timeout=5, trust_env=False)
            if response.status_code != 200:
                raise ManagedError('owner_unavailable', '原实例暂不支持有序交接；请在原实例托盘彻底退出后修复本连接。')
            deadline = time.monotonic()+30
            while self.conflict():
                if time.monotonic() >= deadline:
                    raise ManagedError('owner_busy', '原实例尚未完成退出（可能有待确认任务）；未接管，请先处理原窗口提示。', retryable=True)
                time.sleep(.2)
        return self.repair(accepted=accepted)

    def inspect(self, folder):
        self._require_permission()
        try:receipt = self.installations.inspect(folder)
        except ManagedError:raise
        except (OSError,ValueError,TypeError,RuntimeError):
            raise ManagedError('folder_unreadable', '文件夹无法完整读取或正在变化，请核对权限和解压结果后重新载入。') from None
        with self.mutex:
            now = time.monotonic()
            self.previews = {k:v for k,v in self.previews.items() if now-v[0]<600}
            if len(self.previews) >= 8:
                self.previews.pop(next(iter(self.previews)))
            key = secrets.token_urlsafe(24)
            consent = fingerprint([consent_key(self.manifest), receipt['fingerprint']])
            self.previews[key] = (now, receipt, consent)
        return dict(selection_id=key, consent_fingerprint=consent,
                    **{k:receipt[k] for k in ('folder','version','mode','message')})

    def _consented(self, state):
        return (state.get('consent', {}).get('fingerprint') == consent_key(self.manifest)
                and state.get('consent', {}).get('scope') == self.manifest['scope']
                and bool(state.get('installation'))
                and state.get('consent', {}).get('source') == state['installation'].get('fingerprint'))

    def _write(self, state):
        state['updated_at'] = time.time()
        atomic_json(self.state_path, state)

    def _set(self, generation, phase=None, **fields):
        with file_lock(self.directory/'state.lock'):
            state = self.state()
            if state.get('generation') != generation or not state.get('enabled'):
                raise ManagedError('cancelled', '任务已取消或授权已变化。')
            if phase and state.get('phase') != phase:
                history = state.get('history', [])[-23:]
                history.append(dict(phase=phase, at=time.time()))
                fields.update(phase=phase, history=history)
            state.update(fields)
            self._write(state)
            return state

    def status(self):
        try:
            state = self.state()
        except ManagedError as exc:
            state = dict(phase='error', code=exc.code, message=str(exc), enabled=False)
        phase = state.get('phase', 'idle')
        public = {k:state[k] for k in ('mode','enabled','generation','account','target_account','message','code','retryable',
            'progress','ports','verified_at','updated_at','history','choices','selection_required') if k in state}
        owner = state.get('owner') or {}
        selected = state.get('selected') or {}
        public.update(phase=phase, phase_label=PHASES.get(phase,'状态未知'),
            version=self.manifest['version'], real_pc_verified=self.manifest['compatibility']['real_pc_verified'],
            available=self._permitted(), component=dict(
                folder=self.component_folder(),
                folders=[str(path) for path in self.component_folders()],
                bundled=bool((self.manifest.get('component') or {}).get('bundled')),
                license_note=(self.manifest.get('component') or {}).get('license_note','')),
            consent_current=self._consented(state), has_consent=bool(state.get('consent')), consent_fingerprint=consent_key(self.manifest),
            consent_at=state.get('consent',{}).get('at'), agreements=self.manifest['agreements'],
            scope=self.manifest['scope'], service_pid=owner.get('pid'), qq_pid=selected.get('pid'),
            storage=str(self.directory), folder=state.get('installation',{}).get('folder',''), qq_ready=phase=='ready',
            authorization_note='',
            security_note='Tulpa 凭据由 Windows 当前用户 DPAPI 保护。所选 SnowLuma 的配置目录会保存它运行所需的明文 Token，并限制为当前用户和系统访问。')
        public['conflict'] = self.conflict()
        if public['conflict']:
            public.update(service_pid=None, qq_ready=False, phase='error', phase_label=PHASES['error'],
                          code='owned_elsewhere', message='连接正由 '+public['conflict']['root']+' 使用；普通修复不会抢占。可点击“退出旧实例并接管”。')
        if public.get('qq_ready') and (not self.thread or not self.thread.is_alive()):
            public.update(qq_ready=False, phase='reconnecting', phase_label=PHASES['reconnecting'])
        return public

    def begin(self, body, *, target_account=''):
        if set(body) != {'accepted','fingerprint','selection_id'} or body['accepted'] is not True:
            raise ManagedError('consent_required', '请先检测本地文件夹，再主动勾选协议与自动配置授权。')
        with self.mutex:
            preview = self.previews.get(body.get('selection_id')) if isinstance(body.get('selection_id'),str) else None
        if not preview or time.monotonic()-preview[0]>=600:
            raise ManagedError('selection_expired', '文件夹检查已过期，请重新检测后确认。')
        _, receipt, agreed = preview
        if body['fingerprint'] != agreed:
            raise ManagedError('consent_required', '文件夹或协议已变化，请重新检测并主动同意。')
        if receipt['mode'] != 'local':
            raise ManagedError('existing_installation', '请导入这份 SnowLuma 的已有连接；不会重置其管理密码。')
        self._require_permission()
        self.installations.verify(receipt)
        private_directory(self.directory)
        with file_lock(self.directory/'state.lock'):
            state = self.state()
            if state.get('installation') and not same_folder(state['installation']['folder'], receipt['folder']):
                raise ManagedError('installation_bound', '检测目录与原绑定不一致。请点击“重试组件”复用原 SnowLuma；若已迁移，请保留原 config 与凭据后恢复。未切换目录或撤销授权。', retryable=True)
            if state.get('enabled') and self._consented(state):
                duplicate = True
            else:
                duplicate = False
                state.update(schema=1, mode='managed', instance=state.get('instance') or secrets.token_hex(16),
                    generation=state.get('generation',0)+1, enabled=True, phase='detecting', code='', message='',
                    installation=receipt,
                    consent=dict(fingerprint=consent_key(self.manifest), source=receipt['fingerprint'], at=time.time(), scope=self.manifest['scope']),
                    version=self.manifest['version'], retryable=False, choices=[], selection_required=False)
                if target_account:
                    state['target_account'] = target_account
                self._write(state)
        if not duplicate or state.get('phase') not in ('error','cancelled','revoked'):
            self.launch()
        return dict(self.status(), already_started=duplicate)

    def _use_bundled(self):
        """Move a stale foreign binding to this delivery's bundled component.

        A folder owned by another Tulpa root is never rewritten. The bundled
        component is the only folder this root may manage, and the external
        installation, its login and tokens stay untouched. Consent is cleared
        so the user explicitly accepts the bundled package.
        """
        folder = (self.root/'components/snowluma').resolve()
        if not folder.is_dir():
            raise ManagedError('component_missing', '随包 SnowLuma 组件缺失，无法改用本地组件。', retryable=True)
        receipt = self.installations.inspect(str(folder))
        if receipt.get('mode') != 'local':
            raise ManagedError('component_missing', '随包 SnowLuma 含已有配置，未自动接管。', retryable=True)
        with file_lock(self.directory/'state.lock'):
            state = self.state()
            if (state.get('installation') or {}).get('folder') == receipt['folder']:
                return receipt
            previous = {key: state[key] for key in
                        ('installation','owner','selected','account','consent','ports','verified_at')
                        if key in state}
            state.update(schema=1, mode='managed', enabled=False,
                         generation=state.get('generation',0)+1, phase='idle', code='', message='',
                         installation=receipt, choices=[], selection_required=False,
                         previous_installation=previous)
            for key in ('owner','selected','account','target_account','consent','ports','verified_at'):
                state.pop(key, None)
            self._write(state)
        return receipt

    def retry(self):
        self._require_permission()
        state = self._recover_binding()
        if state.get('code') == 'owned_elsewhere' and state.get('installation'):
            self.installations.verify(state['installation'])
        with file_lock(self.directory/'state.lock'):
            state = self.state()
            if not self._consented(state) or state.get('phase') == 'revoked':
                raise ManagedError('consent_required', '需要重新主动同意，不能靠重试恢复已撤销授权。')
            if self.thread and self.thread.is_alive() and state.get('enabled'):
                return self.status()
            state.update(enabled=True, generation=state.get('generation',0)+1, phase='detecting', code='', message='')
            self._write(state)
        self.launch()
        return self.status()

    def select(self, choice_id):
        self._require_permission()
        with file_lock(self.directory/'state.lock'):
            state = self.state()
            if (not state.get('enabled') or not self._consented(state)
                    or state.get('phase') != 'choosing' or not state.get('selection_required')
                    or state.get('selected')):
                raise ManagedError('selection_expired', '当前不是选择 QQ 阶段，请刷新状态。')
            choice = next((c for c in state.get('choices',[]) if c['id']==choice_id), None)
            if not choice or not choice.get('identity'):
                raise ManagedError('selection_expired', '所选进程不在当前列表，请刷新后重选。')
            if self.runtime.identity(choice['pid']) != choice['identity']:
                raise ManagedError('process_changed', 'QQ 进程已变化，请重新选择。')
            expected = state.get('account') or state.get('target_account')
            if expected and choice.get('session_account') and expected != choice['session_account']:
                raise ManagedError('account_mismatch', '该实例已绑定另一个 QQ 账号，不能自动换号。')
            state.update(selected=choice['identity'], selected_at=time.time(), selection_required=False)
            self._write(state)
        return self.status()

    def cancel(self, *, revoke=False):
        # Change generation first. In-flight operations/results cannot republish
        # credentials or ready status after this point.
        if not self.state_path.exists():
            return self.status()
        with file_lock(self.directory/'state.lock'):
            state = self.state()
            state.update(enabled=False, generation=state.get('generation',0)+1,
                         phase='revoked' if revoke else 'cancelled', choices=[], selection_required=False)
            if revoke:
                state.pop('consent', None)
            self._write(state)
        self.halt.set()
        self.on_invalidated()
        # Worker cleanup only stops the exact owned SnowLuma, never QQ/external.
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(5)
        return self.status()

    def use_external(self):
        if not self.state_path.exists():
            return
        with file_lock(self.directory/'state.lock'):
            state=self.state()
            if state.get('enabled'):
                raise ManagedError('managed_active','请先撤销托管授权。')
            state.update(mode='external',generation=state.get('generation',0)+1)
            self._write(state)

    def launch(self):
        with self.mutex:
            if self.thread and self.thread.is_alive():
                return
            self.halt.clear()
            self.thread = threading.Thread(target=self.run, name='tulpa-snowluma-managed', daemon=True)
            self.thread.start()

    def resume(self):
        try:state = self.state()
        except ManagedError:return  # Corrupt QQ setup must not disable historical MCP.
        if state.get('enabled') and self._consented(state):
            self.launch()

    def close(self):
        self.halt.set()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(6)

    def _check(self, generation):
        state = self.state()
        if self.halt.is_set() or not state.get('enabled') or state.get('generation') != generation:
            raise ManagedError('cancelled', '托管操作已取消。')
        self._require_permission()
        if not self._consented(state):
            raise ManagedError('terms_changed', '协议或配置授权范围已变化，请重新同意。')
        return state

    def _pause(self, generation, seconds):
        if self.halt.wait(seconds):
            raise ManagedError('cancelled', '托管操作已取消。')
        return self._check(generation)

    def run(self):
        generation = self.state().get('generation')
        try:
            with file_lock(self.directory/'owner.lock', blocking=False):
                self._work(generation)
        except ManagedError as exc:
            if exc.code == 'busy':
                return  # Another window owns this root; never stop its process.
            if exc.code != 'cancelled':
                try:
                    self._set(generation, 'error', code=exc.code, message=str(exc), retryable=exc.retryable)
                except ManagedError:
                    pass
            self.on_invalidated()
        except Exception:
            try:
                self._set(generation, 'error', code='internal_error', message='托管接入异常，已停止；请重试或恢复备份。', retryable=True)
            except ManagedError:
                pass
            self.on_invalidated()

    def _foreign_hooks(self, state, selected=None):
        """Hooks that cannot belong to this binding.

        A pipe named for the already-bound QQ PID is an orphan left by an
        unclean service exit; SnowLuma adopts it when the service starts again.
        Any other pipe means another account/service is active and is left
        untouched.
        """
        hooks = self.runtime.hooks()
        pid = (selected or state.get('selected') or {}).get('pid')
        if hooks and pid and hooks == {pid}:
            return set()
        return hooks

    def _work(self, generation):
        check = lambda: self._check(generation)
        self._recover_binding()
        state = check()
        conflict = self.conflict()
        if conflict:
            raise ManagedError('owned_elsewhere', '连接正由 '+conflict['root']+' 使用；普通重试不会抢占，请明确选择交接。', retryable=True)
        self._set(generation, 'detecting')
        install = local_path(state['installation']['folder'])
        if not (state.get('owner') and self.runtime.owned(state['owner'],install,state['instance'])) and self._foreign_hooks(state):
            raise ManagedError('external_hook_present', 'QQ 接入通道仍被占用，尚不能核实连接归属。请关闭并重新打开 QQ 后重试；未结束 QQ 或接管其他服务。')
        with self.installations.acquire(state['installation'], state['instance'], check) as install:
            while True:
                try:
                    self._run_installation(generation, install)
                    return
                except ManagedError as exc:
                    if exc.code != 'process_changed':
                        raise
                    self._set(generation, 'reconnecting', selected=None, choices=[],
                              selection_required=False, verified_at=0, code='',
                              message='QQ 进程已改变，正在重新查找原绑定账号。')
                    self.on_invalidated()
                    self._pause(generation, self.poll_seconds)

    @staticmethod
    def _session_account(process):
        if process.get('connected') is True and process.get('loggedIn') is True:
            account = str(process.get('uin') or '')
            if re.fullmatch(r'[1-9][0-9]{4,9}', account):
                return account
        return ''

    def _session_for_pid(self, pid):
        rows = [row for row in self.api.processes() if row.get('pid') == pid]
        return rows[0] if len(rows) == 1 else {}

    def _choose_qq(self, generation, expected):
        while True:
            state = self._check(generation)
            selected = state.get('selected')
            if selected:
                if self.runtime.identity(selected['pid']) == selected:
                    return selected
                state = self._set(generation, selected=None)
            if self._foreign_hooks(state):
                raise ManagedError('external_hook_present', '选择 QQ 期间出现外部接入通道，已停止本托管服务。')
            choices = []
            for process in self.api.processes():
                pid = process.get('pid')
                identity = self.runtime.identity(pid)
                if not identity or Path(identity['executable']).name.lower() != 'qq.exe':
                    continue
                account = self._session_account(process)
                try:
                    hint = '' if account else self.api.probe(pid)
                except ManagedError as exc:
                    if exc.code not in ('admin_unreachable', 'admin_rate_limited', 'admin_rejected'):
                        raise
                    hint = ''
                choice_id = hashlib.sha256(json.dumps([generation,identity],sort_keys=True).encode()).hexdigest()[:24]
                choices.append(dict(id=choice_id, pid=pid, identity=identity, path=identity['executable'],
                                    session_account=account, account_hint=hint,
                                    selectable=not (expected and account and account != expected),
                                    account_label=account or ('可能为 QQ '+hint if hint else '账号待验证')))
            message = '请选择要连接的 QQ 进程，连接后会核对实际账号。'
            if expected:
                message = '正在查找目标 QQ '+expected+'。若未自动连接，可手动选择该账号所在的进程。'
            if not choices:
                message = '请打开桌面 QQ 并登录。' if not expected else '请打开桌面 QQ 并登录 '+expected+'。'
            self._set(generation, 'choosing' if choices else 'waiting_qq', choices=choices,
                      selection_required=bool(choices), message=message)
            matches = [choice for choice in choices if expected and
                       (choice['session_account'] or choice['account_hint']) == expected]
            if self.auto_select_single:
                automatic = matches if expected else choices
                if len(automatic) == 1:
                    try:
                        self.select(automatic[0]['id'])
                    except ManagedError as exc:
                        if exc.code not in ('selection_expired', 'process_changed'):
                            raise
                    else:
                        continue
            self._pause(generation, self.poll_seconds)

    def _run_installation(self, generation, install):
        check = lambda: self._check(generation)
        state = check()
        existing_owner = state.get('owner')
        if not (existing_owner and self.runtime.owned(existing_owner, install, state['instance'])):
            if self._foreign_hooks(state):
                raise ManagedError('external_hook_present', 'QQ 接入通道仍被占用，请关闭并重新打开 QQ 后重试。未据此认定另一份 Fabula 活跃，也未操作其他实例。')
        credentials = self.vault.read()
        if not credentials:
            if state.get('initialized') or (install/'config/webui.json').exists():
                raise ManagedError('credential_unavailable', '已初始化服务的托管凭据缺失，未重置密码。')
            credentials = dict(admin_password=secrets.token_urlsafe(36), http_token=secrets.token_urlsafe(32),
                               ws_token=secrets.token_urlsafe(32))
            check(); self.vault.write(credentials)
        check()
        owner = state.get('owner')
        receiver = None
        selected = None
        load_requested = False
        try:
            if owner and self.runtime.owned(owner, install, state['instance']):
                ports = state['ports']
            else:
                ports = dict(admin=free_port(), http=free_port(), ws=free_port())
                while len(set(ports.values())) != 3:
                    ports = dict(admin=free_port(), http=free_port(), ws=free_port())
                self._set(generation, 'starting', ports=ports)
                check()
                bound_account = state.get('account') or state.get('target_account', '')
                owner = self.runtime.spawn(install, ports['admin'], dict(credentials,bound_account=bound_account), state['instance'])
                self._set(generation, owner=owner)
            self.api = self.api_factory(ports['admin'])
            self._set(generation, 'initializing')
            for attempt in range(8):
                check()
                try:
                    self.api.initialize(credentials['admin_password'], self.manifest, check)
                    break
                except ManagedError as exc:
                    if exc.code != 'admin_unreachable' or attempt == 7:
                        raise
                    self._pause(generation, min(2, .3*(attempt+1)))
            self._set(generation, initialized=True)
            expected = state.get('account') or state.get('target_account', '')
            selected = self._choose_qq(generation, expected)
            check()
            if self.runtime.identity(selected['pid']) != selected:
                raise ManagedError('process_changed', '所选 QQ 进程已退出或被复用，请重选。', retryable=True)
            if self._foreign_hooks(state, selected):
                raise ManagedError('external_hook_present', '加载前检测到已有 QQ Hook，未接管。')
            before = self._session_account(self._session_for_pid(selected['pid']))
            if expected and before and before != expected:
                raise ManagedError('account_mismatch', 'QQ 登录账号与固定绑定不同，未加载该账号。')
            if before:
                self.check_account(before)
            check()
            if self.runtime.identity(selected['pid']) != selected:
                raise ManagedError('process_changed', '所选 QQ 进程已变化，正在重新选择。', retryable=True)
            load_requested = True
            self.api.load(selected['pid'])
            self._set(generation, 'waiting_login', message='等待所选 QQ 返回已登录账号；无需设置端口或 Token。')
            deadline = time.monotonic()+self.login_timeout
            account = ''
            while not account:
                check()
                if self.runtime.identity(selected['pid']) != selected:
                    raise ManagedError('process_changed', 'QQ 进程已变化，已停止接入。', retryable=True)
                current = self._session_account(self._session_for_pid(selected['pid']))
                if expected and current and current != expected:
                    raise ManagedError('account_mismatch', '所选 QQ 已切换账号，相关工具已停止。')
                accounts = self.api.accounts()
                observed = expected or current
                if observed and any(a != observed for a in accounts):
                    raise ManagedError('unexpected_account', '托管实例出现未选择的账号，已停止。')
                if current and accounts == [current]:
                    account = current
                    self.check_account(account)
                    break
                if time.monotonic() >= deadline:
                    raise ManagedError('login_timeout', 'QQ 登录尚未完成，请完成扫码后重试。', retryable=True)
                self._pause(generation, self.poll_seconds)
            self._set(generation, 'configuring', target_account=account, choices=[], selection_required=False)
            check()
            if not port_available(ports['http']) or not port_available(ports['ws']):
                # Only our listeners may be replaced. Fresh ports avoid probing
                # an unrelated service that acquired the previous reservation.
                ports.update(http=free_port(), ws=free_port())
                while len(set(ports.values())) != 3:
                    ports.update(http=free_port(), ws=free_port())
                self._set(generation, ports=ports)
            self.api.configure(account, ports, credentials)
            check()
            from .onebot import Client
            from .onebot_events import EventReceiver
            http = dict(url=f'http://127.0.0.1:{ports["http"]}',token=credentials['http_token'])
            ws = dict(url=f'ws://127.0.0.1:{ports["ws"]}',token=credentials['ws_token'])
            self._set(generation, 'verifying')
            if self.probe:
                receiver = self.probe(http, ws, account, check)
            else:
                receiver = EventReceiver(lambda event:None, lambda phase:None,
                    config_factory=lambda:dict(ws), client_factory=lambda **kw:Client(http,**kw), metadata_only=True)
                receiver.start()
            self.heartbeat = receiver
            deadline = time.monotonic()+self.event_timeout
            while True:
                check()
                status = receiver.status()
                if status['state'] == 'connected' and status.get('account') == account:
                    break
                if status['state'] in ('connected','account_mismatch','auth_error','handshake_error'):
                    raise ManagedError('event_identity_failed', '实时事件账号或认证不匹配，未启用 QQ 工具。')
                if time.monotonic() >= deadline:
                    raise ManagedError('event_unverified', '尚未收到同账号的真实生命周期或心跳事件，不能判定就绪。', retryable=True)
                self._pause(generation, .1)
            self._verify_identity(state['instance'], owner, install, selected, account)
            self._set(generation, 'ready', account=account, target_account='', verified_at=time.time(),
                      message='管理认证、QQ 账号与实时事件已核对一致。', code='')
            disconnect_since, identity_pending_since = 0, 0
            while True:
                live = self._pause(generation, self.poll_seconds)
                self._verify_process(state['instance'], owner, install, selected)
                verdict = self._bound_state(selected, account)
                if verdict == 'identity_pending':
                    disconnect_since = 0
                    if not identity_pending_since:
                        identity_pending_since = time.monotonic()
                        self._set(generation, 'identity_pending', code='identity_pending', verified_at=0,
                                  message='所选进程与 OneBot 账号状态暂未对齐，身份核验期间暂停发送。')
                        self.on_invalidated()
                    elif time.monotonic()-identity_pending_since > self.login_lost_timeout:
                        raise ManagedError('identity_pending','身份持续无法核验，请检查原账号连接。',retryable=True)
                    continue
                if verdict == 'login_lost':
                    disconnect_since = identity_pending_since = 0
                    if live.get('phase') != 'waiting_login':
                        self._set(generation, 'waiting_login', code='login_lost', verified_at=0,
                                  message='绑定的 QQ 已离线；用同一账号重新登录桌面 QQ 后会自动恢复，不会改用其他账号。')
                        self.on_invalidated()
                    continue
                if verdict != 'ok':
                    raise ManagedError(
                        'unexpected_account' if verdict == 'unexpected_account' else 'account_mismatch',
                        '托管实例出现未绑定的 QQ 账号，已停止相关工具；不会自动采用其他账号。' if verdict == 'unexpected_account'
                        else '检测到其他 QQ 账号登录，已停止相关工具；不会自动换号。')
                identity_pending_since = 0
                status = receiver.status()
                if status['state'] != 'connected' or status.get('account') != account:
                    if not disconnect_since:
                        disconnect_since = time.monotonic()
                        self._set(generation, 'reconnecting', message='事件连接中断，QQ 工具暂停；正在按原账号恢复。')
                        self.on_invalidated()
                    if status['state'] in ('account_mismatch','auth_error') or time.monotonic()-disconnect_since > 45:
                        raise ManagedError('event_disconnected', '实时事件未恢复，请重试；不会切换账号或 Token。', retryable=True)
                else:
                    disconnect_since = 0
                    self._fresh_sig = (generation, state['instance'], account)
                    self._fresh_mono = time.monotonic()
                    self._set(generation, 'ready', verified_at=time.time(), code='', message='QQ 托管连接正常。')
        finally:
            if receiver:
                receiver.stop()
            self.heartbeat = None
            # The OS owner lock is still held here. Never touch another window's
            # process or a reused external instance, and never terminate QQ.
            if owner and self.runtime.owned(owner, install, state['instance']):
                if load_requested and selected and self.runtime.identity(selected['pid'])==selected:
                    try:self.api.unload(selected['pid'])
                    except Exception:pass  # No speculative retry or QQ termination.
                self.runtime.stop(owner, install, state['instance'])
            current = self.state()
            if current.get('generation') == generation and self.halt.is_set() and current.get('enabled'):
                self._set(generation, 'stopped', verified_at=0)

    def _verify_process(self, instance, owner, install, selected):
        if not self.runtime.owned(owner, install, instance):
            raise ManagedError('service_changed', '托管服务进程已变化，相关 QQ 工具已停止。', retryable=True)
        if self.runtime.identity(selected['pid']) != selected:
            raise ManagedError('process_changed', 'QQ 进程已重启，需要重新确认目标进程。', retryable=True)
        if self.runtime.hooks() - {selected['pid']}:
            raise ManagedError('external_hook_present', '出现其他 QQ Hook，已暂停本托管服务；未操作其他账号。')
        if self.api.request('GET','/api/auth/state').get('mustChangePassword') is not False:
            raise ManagedError('admin_not_ready', '管理认证状态已变化，相关工具已停止。')

    def _bound_state(self, selected, account):
        """Classify the bound QQ; a different account is never adopted."""
        session = self._session_for_pid(selected['pid'])
        current = self._session_account(session)
        accounts = self.api.accounts()
        if current == account and accounts == [account]:
            return 'ok'
        if current and current != account:
            return 'account_mismatch'
        if any(value != account for value in accounts):
            return 'unexpected_account'
        if session.get('loggedIn') is False and not accounts:
            return 'login_lost'
        return 'identity_pending'

    def _verify_identity(self, instance, owner, install, selected, account):
        try:
            self.check_account(account)
            self._verify_process(instance, owner, install, selected)
            verdict = self._bound_state(selected, account)
            if verdict == 'ok':
                return
            if verdict == 'identity_pending':
                raise ManagedError('identity_pending','账号身份待核验，未启用工具。',retryable=True)
            if verdict == 'login_lost':
                raise ManagedError('managed_not_ready', '绑定的 QQ 已离线；用原账号重新登录后会自动恢复，未切换账号。')
            if verdict == 'unexpected_account':
                raise ManagedError('unexpected_account', '托管实例出现未绑定的 QQ 账号，已停止；不会自动采用其他账号。')
            raise ManagedError('account_mismatch', '检测到其他 QQ 账号登录，已停止相关工具；不会自动换号。')
        except ManagedError:
            self._fresh_sig = None
            self._fresh_mono = 0.0
            raise

    def connection(self, kind):
        state = self.state()
        # Once explicitly selected, a stopped/revoked managed mode must never
        # fall back to a previous .env account behind the user's back.
        if not state.get('instance') or state.get('mode')=='external':
            return None
        empty = dict(url='',token='')
        if (not state.get('enabled') or not self._consented(state)
                or state.get('phase') != 'ready' or time.time()-state.get('verified_at',0)>12
                or not self.thread or not self.thread.is_alive()):
            return empty
        credentials = self.vault.read()
        return dict(url=('http' if kind=='http' else 'ws')+f'://127.0.0.1:{state["ports"][kind]}',
            token=credentials[kind+'_token'], _managed=dict(root=str(self.root), generation=state['generation'],
            instance=state['instance'], account=state['account']))

    def guard(self, marker, *, fresh=True):
        # A transient probe/list disagreement is not a permanent revocation.
        # Wait only before handoff, always requiring a newly verified identical
        # binding. The final fresh=False gateway guard stays local/nonblocking.
        deadline=time.monotonic()+8
        def checked():
            state=self._check(marker['generation'])
            if state.get('instance')!=marker['instance'] or state.get('account')!=marker['account']:
                raise ManagedError('managed_not_ready','QQ 托管绑定已失效，未执行操作。')
            if state.get('phase')=='identity_pending':
                raise ManagedError('identity_pending','QQ 身份暂待核验，尚未派发。',retryable=True)
            if state.get('phase')!='ready':
                raise ManagedError('managed_not_ready','QQ 托管绑定已失效，未执行操作。')
            if time.time()-state.get('verified_at',0)>12:
                raise ManagedError('managed_not_ready','QQ 托管身份验证已过期。',retryable=True)
            return state
        while True:
            try:
                state=checked()
                sig = (state.get('generation'), state.get('instance'), state.get('account'))
                need_fresh = (fresh is True) or (
                    fresh == 'auto' and (self._fresh_sig != sig or (time.monotonic() - self._fresh_mono) > 2.5)
                )
                if need_fresh:
                    self._verify_identity(state['instance'],state['owner'],local_path(state['installation']['folder']),state['selected'],state['account'])
                    checked()  # Generation/consent can change during the read.
                    self._fresh_sig = sig
                    self._fresh_mono = time.monotonic()
                status = self.heartbeat.status() if self.heartbeat else {}
                if status.get('state') != 'connected' or status.get('account') != marker['account']:
                    raise ManagedError('event_disconnected','QQ 事件通道未就绪，未执行操作。')
                return
            except ManagedError as exc:
                if fresh is True or fresh == 'auto':
                    self._fresh_sig = None
                    self._fresh_mono = 0.0
                transient=exc.code in ('identity_pending','admin_unreachable','admin_rate_limited') or (exc.code=='managed_not_ready' and exc.retryable)
                remaining=deadline-time.monotonic()
                if not fresh or not transient or remaining<=0:raise
                self.halt.wait(min(.2,remaining))

    def _hook_inventory(self):
        try:
            return self.runtime.hooks(), ''
        except ManagedError as exc:
            return None, exc.code
        except OSError:
            return None, 'hook_inventory_failed'

    def ownership(self):
        """Classify who owns the SnowLuma process. Read-only; never signals it."""
        checked = time.time()
        try:
            state = self.state()
        except ManagedError as exc:
            return dict(schema=1, ownership='unknown', owned=False, managed=False,
                        phase='error', code=exc.code, message=str(exc), pid=None,
                        recorded_pid=None, instance='', generation=0, folder='',
                        enabled=False, mode='', hooks=dict(present=None, pids=[], error=''),
                        reason=str(exc), checked_at=checked,
                        note='状态文件损坏；未据此停止或启动任何进程。')
        owner = state.get('owner') or {}
        install = state.get('installation') or {}
        instance = str(state.get('instance') or '')
        folder = str(install.get('folder') or '')
        managed = bool(instance and folder)
        hooks, hook_error = self._hook_inventory()
        foreign = self.conflict()
        hook_pids = sorted(hooks) if hooks is not None else []
        owned = False
        if owner and managed and not foreign:
            try:
                owned = bool(self.runtime.owned(owner, local_path(folder), instance))
            except (ManagedError, OSError):
                owned = False
        orphan = False
        if not owned and not owner and managed and hook_pids:
            try:
                bound = int((state.get('selected') or {}).get('pid'))
            except (TypeError, ValueError):
                bound = 0
            recorded = state.get('ports') if isinstance(state.get('ports'), dict) else {}
            ports = []
            for value in recorded.values():
                try:
                    ports.append(int(value))
                except (TypeError, ValueError):
                    continue
            if bound and hook_pids == [bound] and ports and all(port_available(p) for p in ports):
                orphan = True
        if foreign:
            kind = 'external'
            reason = '连接由 '+foreign['root']+' 管理；本副本不得按复制来的进程记录结束它。'
        elif owned:
            kind = 'owned'
            reason = '托管记录与当前进程身份一致。'
        elif owner:
            kind = 'stale_record'
            reason = '托管记录中的进程已不可核验（可能已退出或被复用）；不按 PID、端口或进程名结束它。'
        elif orphan:
            kind = 'stale_record'
            reason = '只在已绑定的 QQ 中发现残留接入管道，且托管端口均空闲：服务未运行，可由下次托管启动接管；未结束该进程。'
        elif hook_pids:
            kind = 'external'
            reason = '检测到已有 QQ 接入管道，但本连接没有可核验归属的托管进程；未操作该外部实例。'
        else:
            kind = 'absent'
            reason = '没有托管记录，也未检测到 QQ 接入服务。'
        return dict(schema=1, ownership=kind, owned=owned, managed=managed,
                    instance=instance, generation=int(state.get('generation') or 0),
                    pid=owner.get('pid') if owned else None,
                    recorded_pid=owner.get('pid'), folder=folder,
                    phase=str(state.get('phase') or 'idle'),
                    enabled=bool(state.get('enabled')), mode=str(state.get('mode') or ''),
                    hooks=dict(present=bool(hook_pids) if hooks is not None else None,
                               pids=hook_pids, error=hook_error),
                    reason=reason, checked_at=checked,
                    note='只读分类，不代表已停止任何进程；外部实例只能由用户自行退出。')

    def _recorded_ports(self, extra=None):
        values = []
        try:
            state = self.state()
        except ManagedError:
            state = {}
        recorded = state.get('ports') if isinstance(state.get('ports'), dict) else {}
        for value in list(recorded.values()) + list(extra or []):
            try:
                port = int(value)
            except (TypeError, ValueError):
                continue
            if 1024 <= port <= 65535 and port not in values:
                values.append(port)
        return values[:16]

    def shutdown(self, *, reason='组件退出', wait_seconds=5.0, ports=None):
        """Bounded, ownership-checked stop used by the exit protocol.

        Stops automatic start/retry first, waits for the worker, then stops only
        a process whose OS identity matches the recorded owner. Never kills by
        port, PID list or image name.
        """
        started = time.time()
        wait_seconds = max(0.0, min(float(wait_seconds or 0), 10.0))
        before = self.ownership()
        resume_enabled = bool(getattr(self, 'resume_after_exit', False) and self.state().get('enabled'))
        steps = []
        state = {}
        if self.state_path.exists():
            try:
                with file_lock(self.directory/'state.lock'):
                    state = self.state()
                    state.update(enabled=False, generation=int(state.get('generation') or 0)+1,
                                 phase='stopped', choices=[], selection_required=False,
                                 stopped_at=time.time(), stop_reason=str(reason)[:200])
                    self._write(state)
                steps.append('state_disabled')
            except (ManagedError, OSError) as exc:
                steps.append('state_disable_failed:' + getattr(exc, 'code', 'state_error'))
        else:
            try:
                state = self.state()
            except ManagedError:
                state = {}
        self.halt.set()
        self.on_invalidated()
        worker_timeout = False
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(wait_seconds)
            worker_timeout = bool(self.thread.is_alive())
            steps.append('worker_timeout' if worker_timeout else 'worker_joined')
        stopped = False
        residual = before['ownership'] == 'owned'
        if before['ownership'] == 'owned':
            owner = state.get('owner') or {}
            folder = before['folder']
            try:
                stopped = bool(self.runtime.stop(owner, local_path(folder), before['instance']))
                steps.append('owned_tree_stopped' if stopped else 'owned_tree_stop_refused')
            except (ManagedError, OSError):
                steps.append('owned_tree_stop_failed')
            deadline = time.monotonic() + max(1.0, wait_seconds)
            while time.monotonic() < deadline:
                if not self.runtime.owned(owner, local_path(folder), before['instance']):
                    break
                time.sleep(.05)
            try:
                residual = bool(self.runtime.owned(owner, local_path(folder), before['instance']))
            except (ManagedError, OSError):
                residual = True
            steps.append('owned_tree_residual' if residual else 'owned_tree_verified_gone')
        elif before['ownership'] == 'stale_record':
            steps.append('stale_record_untouched')
        # Clear an unverifiable record only after the process is confirmed gone;
        # keep it when it is still alive so the next ownership read stays honest.
        if self.state_path.exists() and state and not residual:
            try:
                with file_lock(self.directory/'state.lock'):
                    current = self.state()
                    owner = current.pop('owner', None)
                    if owner:
                        current['last_owner'] = dict(owner, released_at=time.time(),
                                                    reason=str(reason)[:200])
                    current['phase'] = 'stopped'
                    if resume_enabled and self._consented(current):
                        current['enabled'] = True  # Halt remains set until the next owned launch.
                    self._write(current)
                steps.append('owner_record_settled')
            except (ManagedError, OSError):
                steps.append('owner_record_settle_failed')
        recorded = self._recorded_ports(ports)
        diagnostics = (port_diagnostics(recorded) if recorded else
                       dict(schema=1, checked_at=time.time(), ports=[], error='no_ports',
                            source='', bind_probed=False,
                            note='没有已记录的托管端口可诊断。'))
        finished = time.time()
        after = self.ownership()
        report = dict(
            schema=1, component='snowluma',
            state='partial' if residual else 'completed',
            reason=str(reason)[:200], started_at=started, finished_at=finished,
            elapsed=round(finished-started, 3),
            before=dict(ownership=before['ownership'], owned=before['owned'],
                        pid=before.get('recorded_pid'), instance=before['instance'],
                        generation=before['generation'], folder=before['folder']),
            after=dict(ownership=after['ownership'], owned=after['owned'], pid=after.get('pid')),
            stopped=stopped, residual=residual, worker_timeout=worker_timeout,
            steps=steps, ports=diagnostics,
            unmanaged_notes=[
                'QQ 桌面进程不归托管所有，退出协议不会结束 QQ。',
                '外部 SnowLuma/OneBot 实例只能由用户在界面自行退出。',
                '未按端口、进程名或 PID 批量结束任何进程。',
                '上游未提供已审核的优雅关闭接口；受管进程按已核验身份结束。',
            ])
        try:
            atomic_json(self.directory/'exit-report.json', report)
        except (ManagedError, OSError):
            report['report_write_failed'] = True
        return report

    def exit_report(self):
        path = self.directory/'exit-report.json'
        try:
            if not path.exists():
                return None
            value = read_json(path)
        except (ManagedError, OSError):
            return dict(schema=1, component='snowluma', state='unknown',
                        code='report_unreadable',
                        message='退出报告无法读取；未重置该文件。', finished_at=0)
        return value or None


_registry, _registry_lock = {}, threading.RLock()


def manager(root):
    key = str(Path(root).resolve()).casefold()
    with _registry_lock:
        if key not in _registry:
            _registry[key] = ManagedSnowLuma(root)
        return _registry[key]


def connection(root, kind='http'):
    # No access or new folders for untouched existing/manual installations.
    if not (Path(root)/'data/snowluma-managed/state.json').exists():
        return None
    try:
        return manager(root).connection(kind)
    except ManagedError:
        return dict(url='',token='')  # Fail closed; do not silently switch account.


def guard(config, *, fresh=True):
    marker = config.get('_managed')
    if marker:
        manager(marker['root']).guard(marker,fresh=fresh)


def shutdown_all():
    for value in list(_registry.values()):
        value.close()


atexit.register(shutdown_all)
