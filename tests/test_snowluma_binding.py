from contextlib import nullcontext
from itertools import count
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from chatlocal.snowluma_managed import ManagedSnowLuma, consent_key
from chatlocal.snowluma_secure import ManagedError, atomic_json


BOT = '123456789'
PERSONAL = '987654321'


class Desktop:
    def __init__(self):
        self.accounts = {321: BOT, 432: PERSONAL}
        self.identities = {pid: self.make_identity(pid) for pid in self.accounts}
        self.hints = {}
        self.probes = []
        self.loads = []
        self.configured = []
        self.loaded = None
        self.owner = None
        self.event_account = None
        self.extra_session = None
        self.owner_ids = count(900)

    @staticmethod
    def make_identity(pid):
        return dict(pid=pid, created=pid, executable=str(Path('QQ.exe').resolve()))

    def identity(self, pid):
        return self.identities.get(pid)

    def hooks(self):
        return {self.loaded} if self.loaded in self.identities else set()

    def spawn(self, folder, port, credentials, instance):
        self.owner = dict(pid=next(self.owner_ids), instance=instance)
        return self.owner

    def owned(self, owner, folder, instance):
        return owner == self.owner and owner['instance'] == instance

    def stop(self, owner, folder, instance):
        self.owner = None
        self.loaded = None

    def initialize(self, password, manifest, check):
        check()

    def request(self, method, route):
        return dict(mustChangePassword=False)

    def processes(self):
        rows = []
        for pid in list(self.identities):
            linked = self.loaded == pid
            account = self.accounts.get(pid, '') if linked else ''
            rows.append(dict(pid=pid, connected=linked, loggedIn=bool(account), uin=account))
        return rows

    def probe(self, pid):
        self.probes.append(pid)
        return self.hints.get(pid, '')

    def load(self, pid):
        self.loads.append(pid)
        self.loaded = pid

    def unload(self, pid):
        if self.loaded == pid:
            self.loaded = None

    def accounts_list(self):
        return [account for account in (self.accounts.get(self.loaded), self.extra_session) if account]

    def configure(self, account, ports, credentials):
        self.configured.append(account)

    def status(self):
        account = self.event_account or self.accounts.get(self.loaded)
        return dict(state='connected' if account else 'disconnected', account=account)


class BindingTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.desktop = Desktop()
        self.install = Path(self.temp.name).resolve() / 'components/snowluma'
        self.install.mkdir(parents=True)
        self.manager = ManagedSnowLuma(
            self.install.parent.parent, runtime=self.desktop,
            api_factory=lambda port: self.api(), installer_factory=lambda *_: self,
            vault_factory=lambda *_: self,
            probe=lambda *_: SimpleNamespace(status=self.desktop.status, stop=lambda: None),
            poll_seconds=.025, login_timeout=.4, event_timeout=.4,
        )
        self.addCleanup(self.manager.close)
        ports = count(18000)
        self.enterContext(patch('chatlocal.snowluma_managed.free_port', side_effect=lambda: next(ports)))
        self.enterContext(patch('chatlocal.snowluma_managed.port_available', return_value=True))

    def api(self):
        class API:
            def __getattr__(inner, name):
                return self.desktop.accounts_list if name == 'accounts' else getattr(self.desktop, name)
        return API()

    def acquire(self, receipt, instance, check):
        return nullcontext(self.install)

    def read(self):
        return dict(admin_password='admin', http_token='http', ws_token='ws')

    def start(self, *, account=BOT, selected=321, target=''):
        receipt = dict(folder=str(self.install), fingerprint='test')
        consent = dict(fingerprint=consent_key(self.manager.manifest), source='test',
                       scope=self.manager.manifest['scope'])
        atomic_json(self.manager.state_path, dict(
            enabled=True, phase='stopped', generation=1, mode='managed', instance='test',
            installation=receipt, consent=consent, account=account, target_account=target,
            selected=self.desktop.identity(selected),
        ))
        self.manager.resume()

    def wait_for(self, phase, *, code=None, pid=None):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            state = self.manager.state()
            if (state.get('phase') == phase and (code is None or state.get('code') == code)
                    and (pid is None or (state.get('selected') or {}).get('pid') == pid)):
                return state
            time.sleep(.012)
        self.fail(f'phase={state.get("phase")}, code={state.get("code")}, message={state.get("message")}')

    def test_restart_with_two_qq_processes_and_unusable_port_probe(self):
        self.desktop.hints[321] = PERSONAL
        self.start()
        state = self.wait_for('ready', pid=321)
        self.assertEqual(state['account'], BOT)
        self.assertEqual(self.desktop.probes, [])
        self.assertEqual(self.desktop.loads, [321])
        self.assertEqual(self.desktop.configured, [BOT])

    def test_relogin_and_replacement_pid_recover_same_account(self):
        self.start()
        self.wait_for('ready', pid=321)
        self.desktop.accounts[321] = ''
        self.wait_for('waiting_login', code='login_lost')
        self.desktop.accounts[321] = BOT
        self.wait_for('ready', pid=321)
        self.desktop.accounts[654] = BOT
        self.desktop.hints.update({432: PERSONAL, 654: BOT})
        self.desktop.identities[654] = self.desktop.make_identity(654)
        del self.desktop.identities[321]
        del self.desktop.accounts[321]
        self.wait_for('ready', pid=654)
        self.assertEqual(self.desktop.loads, [321, 654])

    def test_only_other_qq_or_ambiguous_processes_wait_for_selection(self):
        self.desktop.hints[432] = PERSONAL
        del self.desktop.identities[321]
        self.start(selected=None)
        self.wait_for('choosing')
        self.assertEqual(self.desktop.loads, [])
        self.desktop.identities[321] = self.desktop.make_identity(321)
        self.desktop.hints.update({321: BOT, 432: BOT})
        deadline = time.monotonic() + 2
        while len(self.manager.state().get('choices', [])) != 2 and time.monotonic() < deadline:
            time.sleep(.015)
        choices = self.manager.state()['choices']
        self.assertEqual(len(choices), 2)
        self.assertEqual(self.desktop.loads, [])
        self.manager.select(next(choice['id'] for choice in choices if choice['pid'] == 321))
        self.wait_for('ready', pid=321)

    def test_switch_in_desktop_stops_without_changing_binding(self):
        self.start()
        self.wait_for('ready')
        self.desktop.accounts[321] = PERSONAL
        state = self.wait_for('error', code='account_mismatch')
        self.assertEqual(state['account'], BOT)
        self.assertEqual(self.manager.connection('http'), dict(url='', token=''))
        self.assertEqual(self.desktop.configured, [BOT])

    def test_another_attached_onebot_session_stops_the_connection(self):
        self.start()
        self.wait_for('ready')
        self.desktop.extra_session = PERSONAL
        self.wait_for('error', code='unexpected_account')
        self.assertEqual(self.desktop.configured, [BOT])

    def test_target_is_saved_as_binding_only_after_verification(self):
        self.desktop.hints.update({321: BOT, 432: PERSONAL})
        self.start(account='', selected=None, target=PERSONAL)
        self.assertEqual(self.wait_for('ready', pid=432)['account'], PERSONAL)
        self.assertEqual(self.desktop.configured, [PERSONAL])
        self.assertEqual(self.desktop.loads, [432])

    def test_wrong_event_account_cannot_bind(self):
        self.desktop.hints[432] = PERSONAL
        self.desktop.event_account = BOT
        self.start(account='', selected=None, target=PERSONAL)
        state = self.wait_for('error', code='event_identity_failed')
        self.assertEqual(state['account'], '')
        self.assertEqual(state['target_account'], PERSONAL)

    def test_reset_checks_target_scope_before_stopping_or_archiving(self):
        self.start()
        self.wait_for('ready')
        error = ManagedError('scope_mismatch', 'wrong account scope')
        with patch.object(self.manager, 'check_account', side_effect=error), \
                patch.object(self.manager, 'shutdown') as shutdown:
            with self.assertRaisesRegex(ManagedError, 'wrong account scope'):
                self.manager.reset(target_account=PERSONAL)
            shutdown.assert_not_called()
        self.assertEqual(self.manager.state()['account'], BOT)


if __name__ == '__main__':
    unittest.main()
