"""Automated smoke tests for desktop/serve.py and desktop/diagnose.py (DK-H6)."""
import importlib
import ipaddress
import json
import os
import secrets
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

FABULA_ROOT = Path(__file__).resolve().parents[1]
if str(FABULA_ROOT) not in sys.path:
    sys.path.insert(0, str(FABULA_ROOT))


def _local_private_ipv4():
    """Return a bindable private LAN IPv4 on this host if one exists, else None."""
    private_nets = (
        ipaddress.ip_network('10.0.0.0/8'),
        ipaddress.ip_network('172.16.0.0/12'),
        ipaddress.ip_network('192.168.0.0/16'),
        ipaddress.ip_network('100.64.0.0/10'),
    )
    candidates = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in candidates:
                candidates.append(ip)
    except OSError:
        pass
    for ip in candidates:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if not any(addr in net for net in private_nets):
            continue
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.bind((ip, 0))
            return ip
        except OSError:
            continue
        finally:
            probe.close()
    return None


def _http_request(url, *, method='GET', headers=None, timeout=3.0):
    req = urllib.request.Request(url, headers=headers or {}, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode('utf-8', errors='replace')
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode('utf-8', errors='replace')


class DesktopServeLifecycleTests(unittest.TestCase):
    def setUp(self):
        self._orig_cwd = os.getcwd()
        self.addCleanup(os.chdir, self._orig_cwd)
        self.tmp = tempfile.TemporaryDirectory(prefix='fabula-desktop-serve-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.serve_mod = importlib.import_module('desktop.serve')

    def test_serve_rejects_missing_or_short_token_and_invalid_ready_paths(self):
        with patch.object(self.serve_mod, 'ROOT', self.root):
            with patch.dict(os.environ, {'CHATWEAVE_SESSION_TOKEN': 'too-short'}, clear=False), \
                 patch.object(sys, 'argv', ['serve.py', 'ready.json']):
                with self.assertRaises(SystemExit) as ctx:
                    self.serve_mod.main()
                self.assertIn('token', str(ctx.exception).lower())

            valid_token = secrets.token_urlsafe(32)
            with patch.dict(os.environ, {'CHATWEAVE_SESSION_TOKEN': valid_token}, clear=False), \
                 patch.object(sys, 'argv', ['serve.py']):
                with self.assertRaises(SystemExit) as ctx:
                    self.serve_mod.main()
                self.assertIn('ready', str(ctx.exception).lower())

            for bad_name in ('../escape.json', 'nested/ready.json', str(self.root / 'outside.json')):
                with patch.dict(os.environ, {'CHATWEAVE_SESSION_TOKEN': valid_token}, clear=False), \
                     patch.object(sys, 'argv', ['serve.py', bad_name]):
                    with self.assertRaises(SystemExit) as ctx:
                        self.serve_mod.main()
                    self.assertIn('ready', str(ctx.exception).lower())

    def test_serve_atomic_ready_file_and_quit_endpoint_auth(self):
        token = secrets.token_urlsafe(36)
        ready_name = f'desktop-ready-{secrets.token_hex(6)}.json'
        ready_path = self.root / '.tmp' / ready_name
        staged_path = ready_path.with_name(ready_name + '.part')

        fake_app = FastAPI()
        fake_app.state.tulpa_mcp = SimpleNamespace(source_base='')
        replace_calls = []
        real_replace = os.replace

        def tracked_replace(src, dst):
            src_p, dst_p = Path(src), Path(dst)
            replace_calls.append((src_p.name, dst_p.name, src_p.is_file()))
            return real_replace(src, dst)

        class _ControlledServer:
            def __init__(self, config):
                self.config = config
                self.started = False
                self.should_exit = False
                self._ready_seen = threading.Event()
                self._allow_exit = threading.Event()

            def run(self, sockets=None):
                self.started = True
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not self.should_exit:
                    if ready_path.is_file():
                        self._ready_seen.set()
                        break
                    time.sleep(0.02)
                self._allow_exit.wait(timeout=5.0)

        holder = {}

        def _server_factory(config):
            srv = _ControlledServer(config)
            holder['server'] = srv
            return srv

        app_stub = SimpleNamespace(create_app=lambda: fake_app)
        exc_box = []

        def _run_main():
            try:
                self.serve_mod.main()
            except BaseException as exc:  # pragma: no cover
                exc_box.append(exc)

        with patch.object(self.serve_mod, 'ROOT', self.root), \
             patch.dict(sys.modules, {'app': app_stub}), \
             patch.dict(os.environ, {'CHATWEAVE_SESSION_TOKEN': token}, clear=False), \
             patch.object(sys, 'argv', ['serve.py', ready_name]), \
             patch('uvicorn.Server', side_effect=_server_factory), \
             patch('desktop.serve.os.replace', side_effect=tracked_replace):
            worker = threading.Thread(target=_run_main, daemon=True)
            worker.start()

            deadline = time.monotonic() + 5.0
            while 'server' not in holder and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertIn('server', holder)
            srv = holder['server']
            self.assertTrue(srv._ready_seen.wait(timeout=5.0), 'ready file was not created atomically')

            # Verify atomic write via .part -> os.replace
            self.assertTrue(replace_calls, 'os.replace should have been used to publish ready file')
            self.assertEqual(replace_calls[-1][:2], (staged_path.name, ready_path.name))
            self.assertTrue(replace_calls[-1][2])
            self.assertTrue(ready_path.is_file())
            self.assertFalse(staged_path.exists())
            self.assertTrue(getattr(fake_app.state, 'tulpa_desktop_ready', False))

            ready_data = json.loads(ready_path.read_text(encoding='utf-8'))
            self.assertTrue(ready_data['url'].startswith('http://127.0.0.1:'))
            self.assertEqual(ready_data['pid'], os.getpid())
            self.assertEqual(ready_data['storage'], str(self.root))
            self.assertEqual(fake_app.state.tulpa_mcp.source_base, ready_data['url'])

            # Verify /api/desktop/quit authorization boundaries
            client = TestClient(fake_app, base_url=ready_data['url'])
            r_no_auth = client.post('/api/desktop/quit')
            self.assertEqual(r_no_auth.status_code, 403)
            self.assertFalse(srv.should_exit)

            r_wrong_token = client.post('/api/desktop/quit', headers={'Authorization': 'Bearer wrong-token'})
            self.assertEqual(r_wrong_token.status_code, 403)
            self.assertFalse(srv.should_exit)

            r_bad_scheme = client.post('/api/desktop/quit', headers={'Authorization': f'Token {token}'})
            self.assertEqual(r_bad_scheme.status_code, 403)
            self.assertFalse(srv.should_exit)

            r_ok = client.post('/api/desktop/quit', headers={'Authorization': f'Bearer {token}'})
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(r_ok.json(), {'stopping': True})
            self.assertTrue(srv.should_exit)

            srv._allow_exit.set()
            worker.join(timeout=5.0)

        self.assertFalse(worker.is_alive())
        self.assertEqual(exc_box, [])
        # Cleanup in finally removes both ready and staged files
        self.assertFalse(ready_path.exists())
        self.assertFalse(staged_path.exists())

    def test_serve_exits_and_cleans_part_file_when_ready_replace_fails(self):
        token = secrets.token_urlsafe(36)
        ready_name = f'desktop-ready-err-{secrets.token_hex(6)}.json'
        ready_path = self.root / '.tmp' / ready_name
        staged_path = ready_path.with_name(ready_name + '.part')

        fake_app = FastAPI()
        fake_app.state.tulpa_mcp = SimpleNamespace(source_base='')
        holder = {}

        class _WaitingServer:
            def __init__(self, config):
                self.started = False
                self.should_exit = False

            def run(self, sockets=None):
                self.started = True
                deadline = time.monotonic() + 5.0
                while not self.should_exit and time.monotonic() < deadline:
                    time.sleep(0.02)

        def _server_factory(config):
            srv = _WaitingServer(config)
            holder['server'] = srv
            return srv

        app_stub = SimpleNamespace(create_app=lambda: fake_app)
        with patch.object(self.serve_mod, 'ROOT', self.root), \
             patch.dict(sys.modules, {'app': app_stub}), \
             patch.dict(os.environ, {'CHATWEAVE_SESSION_TOKEN': token}, clear=False), \
             patch.object(sys, 'argv', ['serve.py', ready_name]), \
             patch('uvicorn.Server', side_effect=_server_factory), \
             patch('desktop.serve.os.replace', side_effect=OSError('disk full')):
            self.serve_mod.main()

        self.assertTrue(holder['server'].should_exit)
        self.assertFalse(ready_path.exists())
        self.assertFalse(staged_path.exists())


class DesktopDiagnoseSecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='fabula-desktop-diag-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.diag = importlib.import_module('desktop.diagnose')

    def test_collect_redaction_never_leaks_env_secrets_or_chat_content(self):
        secret_api_key = 'sk-SUPER-SECRET-ENV-KEY-99999'
        secret_onebot_token = 'onebot-secret-token-88888'
        secret_search_key = 'tvly-secret-77777'
        secret_chat_body = 'PRIVATE_CHAT_BODY_绝密聊天正文_XYZ123'
        secret_user_path = 'SecretAliceHome'

        # 1. Populate .env with high-value secrets
        (self.root / '.env').write_text(
            f'API_KEY="{secret_api_key}"\n'
            f'REPLY_ONEBOT_TOKEN="{secret_onebot_token}"\n'
            f'SEARCH_API_KEY="{secret_search_key}"\n',
            encoding='utf-8',
        )

        # 2. Populate a real SQLite message database containing private chat text
        data_dir = self.root / 'data'
        data_dir.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(data_dir / 'chats.sqlite3'))
        con.execute('CREATE TABLE messages(id INTEGER PRIMARY KEY, sender TEXT, content TEXT)')
        con.execute('INSERT INTO messages VALUES(1, ?, ?)', ('Alice', secret_chat_body))
        con.commit()
        con.close()

        # 3. Populate read-latest.json with valid counts plus injected secret fields
        (data_dir / 'read-latest.json').write_text(
            json.dumps({
                'started_at': '2026-12-01T10:00:00+00:00',
                'finished_at': '2026-12-01T10:01:00+00:00',
                'status': 'ok',
                'detail': secret_api_key,
                'platforms': [
                    {
                        'platform': 'qq',
                        'status': 'ok',
                        'added': 7,
                        'duplicate': 2,
                        'raw_excerpt': secret_chat_body,
                    }
                ],
            }, ensure_ascii=False),
            encoding='utf-8',
        )

        # 4. Populate failure error log containing secrets, chat text, non-shipped user path, and a shipped frame
        err_dir = self.root / 'reports' / 'private'
        err_dir.mkdir(parents=True, exist_ok=True)
        (err_dir / 'data-qq-error.log').write_text(
            'Traceback (most recent call last):\n'
            f'  File "C:/Users/{secret_user_path}/private_script.py", line 99, in leak\n'
            f'    raise PermissionError("{secret_chat_body}")\n'
            '  File "D:/Fabula/chatlocal/onebot.py", line 42, in call\n'
            f'PermissionError: [WinError 5] Access denied for {secret_api_key} msg="{secret_chat_body}"\n',
            encoding='utf-8',
        )

        # 5. Populate live JSONL with both allowlisted fields and injected secrets / unenumerated codes
        live_dir = err_dir / 'live'
        live_dir.mkdir(parents=True, exist_ok=True)
        (live_dir / 'qq.jsonl').write_text(
            json.dumps({
                'event': 'failure',
                'at': 1730000000,
                'added': 3,
                'code': 'source_busy',
                'stage': 'open_pages',
                'raw_text': secret_chat_body,
                'api_key': secret_api_key,
            }, ensure_ascii=False) + '\n' +
            json.dumps({
                'event': 'failure',
                'at': 1730000010,
                'code': 'unenumerated_secret_code',
                'stage': 'unknown_stage',
                'content': secret_chat_body,
            }, ensure_ascii=False) + '\n',
            encoding='utf-8',
        )

        with patch.object(self.diag, 'client_processes', return_value=[]):
            report = self.diag.collect(root=self.root)

        serialized = json.dumps(report, ensure_ascii=False)
        for forbidden in (
            secret_api_key,
            secret_onebot_token,
            secret_search_key,
            secret_chat_body,
            secret_user_path,
            'private_script.py',
            'unenumerated_secret_code',
            'unknown_stage',
        ):
            self.assertNotIn(forbidden, serialized, f'Diagnostic report leaked forbidden text: {forbidden}')

        # Verify expected sanitized diagnostics were preserved
        self.assertEqual(report['format'], 'chatweave-support-v1')
        qq_err = report['last_import']['qq']
        self.assertTrue(qq_err['present'])
        self.assertEqual(qq_err['exception_type'], 'PermissionError')
        self.assertEqual(qq_err['winerror'], 5)
        self.assertIn('permission_denied', qq_err['codes'])
        self.assertEqual(qq_err['frames'], [{'file': 'chatlocal/onebot.py', 'line': 42}])

        live_recent = report['live']['qq']['recent']
        self.assertEqual(len(live_recent), 2)
        self.assertEqual(live_recent[0]['code'], 'source_busy')
        self.assertEqual(live_recent[0]['stage'], 'open_pages')
        self.assertNotIn('raw_text', live_recent[0])
        self.assertNotIn('api_key', live_recent[0])
        self.assertNotIn('code', live_recent[1])

        self.assertEqual(report['latest_read']['status'], 'ok')
        self.assertEqual(report['latest_read']['platforms'], [{'platform': 'qq', 'status': 'ok', 'added': 7, 'duplicate': 2}])

    def test_serve_rejects_non_private_bind_and_invalid_ready_path(self):
        valid_ready = self.root / '.tmp' / 'support-deadbeef.json'
        with patch.object(self.diag, 'ROOT', self.root):
            for bad_bind in ('8.8.8.8', '127.0.0.1', '0.0.0.0', '::1', 'not-an-ip'):
                with self.assertRaises(ValueError):
                    self.diag.serve(bad_bind, str(valid_ready))

            with self.assertRaises(ValueError):
                self.diag.serve('192.168.1.2', '')

            (self.root / '.tmp').mkdir(parents=True, exist_ok=True)
            real_http_init = self.diag.HTTPServer.__init__

            def _loopback_init(srv_self, server_address, handler_cls):
                res = real_http_init(srv_self, ('127.0.0.1', server_address[1]), handler_cls)
                self.addCleanup(srv_self.server_close)
                return res

            with patch.object(self.diag, 'collect', return_value={'format': 'chatweave-support-v1'}), \
                 patch.object(self.diag.HTTPServer, '__init__', _loopback_init):
                for bad_ready in (
                    str(self.root / '.tmp' / 'wrong-name.json'),
                    str(self.root / 'support-deadbeef.json'),
                    str(self.root / '.tmp' / '..' / 'support-deadbeef.json'),
                ):
                    with self.assertRaises(ValueError):
                        self.diag.serve('10.255.0.1', bad_ready)

    def test_serve_pairing_code_anti_bruteforce_and_origin_block(self):
        tmp_dir = self.root / '.tmp'
        tmp_dir.mkdir(parents=True, exist_ok=True)
        ready_path = tmp_dir / f'support-{secrets.token_hex(8)}.json'

        local_lan = _local_private_ipv4()
        bind_ip = local_lan or '10.255.0.1'
        use_loopback_fallback = local_lan is None

        real_http_init = self.diag.HTTPServer.__init__

        def _fallback_http_init(srv_self, server_address, handler_cls):
            host = '127.0.0.1' if use_loopback_fallback else server_address[0]
            return real_http_init(srv_self, (host, server_address[1]), handler_cls)

        exc_box = []

        def _run_serve():
            try:
                self.diag.serve(bind_ip, str(ready_path))
            except BaseException as exc:  # pragma: no cover
                exc_box.append(exc)

        with patch.object(self.diag, 'ROOT', self.root), \
             patch.object(self.diag, 'collect', return_value={'format': 'chatweave-support-v1', 'ok': True}), \
             patch.object(self.diag.HTTPServer, '__init__', _fallback_http_init):
            thread = threading.Thread(target=_run_serve, daemon=True)
            thread.start()

            deadline = time.monotonic() + 5.0
            while not ready_path.is_file() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(ready_path.is_file(), 'support ready file not created')
            self.assertFalse(ready_path.with_suffix('.part').exists())

            meta = json.loads(ready_path.read_text(encoding='utf-8'))
            token = meta['token']
            url = meta['url']
            if use_loopback_fallback:
                url = url.replace(f'http://{bind_ip}:', 'http://127.0.0.1:', 1)

            # 1. Four consecutive invalid pairing codes -> 403, server stays alive
            for attempt in range(4):
                code, _ = _http_request(url, headers={'Authorization': f'Bearer wrong-{attempt}'})
                self.assertEqual(code, 403)
            self.assertTrue(thread.is_alive())

            # 2. Valid pairing code succeeds and resets consecutive failure counter
            code, body = _http_request(url, headers={'Authorization': f'Bearer {token}'})
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body)['format'], 'chatweave-support-v1')

            # 3. Cross-origin request is rejected even with a valid token (failure #1)
            code, _ = _http_request(
                url,
                headers={'Authorization': f'Bearer {token}', 'Origin': 'http://evil.example'},
            )
            self.assertEqual(code, 403)

            # 4. Four more consecutive invalid pairing codes (failures #2..#5) trigger shutdown
            for attempt in range(4):
                code, _ = _http_request(url, headers={'Authorization': f'Bearer brute-{attempt}'})
                self.assertEqual(code, 403)

            thread.join(timeout=5.0)
            self.assertFalse(thread.is_alive(), 'diagnose server must stop after 5 consecutive failures')
            self.assertEqual(exc_box, [])
            self.assertFalse(ready_path.exists(), 'ready file must be removed on server shutdown')


if __name__ == '__main__':
    unittest.main()
