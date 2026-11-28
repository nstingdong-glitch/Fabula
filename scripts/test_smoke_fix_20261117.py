"""Repair regression: isolated schema states, failure visibility and diagnostics."""
import base64
import contextlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fastapi import FastAPI
from fastapi.testclient import TestClient
from chatlocal import admin_routes, persona_admin
from chatlocal.mcp_access import MCPAccess
from chatlocal.permission_view import PermissionView
from chatlocal.persona_admin import PersonaAdmin, PersonaError
from chatlocal.store import Store
from desktop import diagnose


def card_body(pid):
    raw = json.dumps(dict(spec='chara_card_v2', spec_version='2.0',
                          data=dict(name=pid, description='Synthetic character.'))).encode()
    return dict(id=pid, filename='synthetic.json', data_base64=base64.b64encode(raw).decode())


class SchemaRegression(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cards = self.root / 'personas'
        self.cards.mkdir()
        (self.cards / 'original.md').write_text('# Original\nSynthetic persona.', encoding='utf-8')
        self.store = Store(self.root / 'chats.sqlite3')
        self.access = MCPAccess(self.store)
        self.admin = PersonaAdmin(self.cards, self.root / 'admin.sqlite3', self.access)
        self.permissions = PermissionView(self.access, root=self.root)

    def assert_no_sessions_table(self):
        with self.access.connect() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='chat_sessions'").fetchone())

    def client(self):
        app = FastAPI()
        admin_routes.install_admin_routes(app, store=self.store, access=self.access,
            personas=self.admin, permissions=self.permissions, usage=SimpleNamespace())
        client = TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 50000))
        self.addCleanup(client.close)
        return client

    def test_grants_only_supports_list_create_import_in_both_connection_modes(self):
        self.assert_no_sessions_table()
        for index, access in enumerate((self.access, None)):
            with self.subTest(access=access is not None):
                admin = PersonaAdmin(self.cards, self.root / 'admin.sqlite3', access)
                self.assertEqual(admin.list()['runtime_bindings'], [])
                created = admin.create(dict(id=f'created{index}', content='# New\nSynthetic.'))
                imported = admin.import_sillytavern(card_body(f'imported{index}'))
                self.assertEqual(created['bindings'], [])
                self.assertEqual(imported['bindings'], [])
        self.assertEqual(self.permissions._sessions(), [])
        self.assertEqual(self.permissions.status()['summary']['live_sessions'], 0)
        self.assert_no_sessions_table()

    def test_independent_admin_http_routes_return_200_without_session_schema(self):
        client = self.client()
        for method, url, body in (
            ('GET', '/api/admin/personas', None),
            ('POST', '/api/admin/personas', dict(id='http-new', content='# HTTP\nSynthetic.')),
            ('POST', '/api/admin/personas/import-card', card_body('http-import')),
            ('GET', '/api/admin/permissions', None),
        ):
            with self.subTest(url=url):
                response = client.request(method, url, json=body, headers={'X-Tulpa-UI': '1'})
                self.assertEqual(response.status_code, 200, response.text)
                data = response.json()
                if method == 'POST':self.assertEqual(data['bindings'], [])
                elif url.endswith('personas'):self.assertEqual(data['runtime_bindings'], [])
                else:self.assertEqual(data['summary']['live_sessions'], 0)
        self.assert_no_sessions_table()

    def test_custom_admin_database_never_falls_back_to_global_data(self):
        global_data = self.root / 'unrelated-data'
        global_data.mkdir()
        (global_data / 'mcp-access.sqlite3').write_bytes(b'corrupt unrelated database')
        custom = self.root / 'custom'
        custom.mkdir()
        admin = PersonaAdmin(self.cards, custom / 'admin.sqlite3')
        with patch.object(persona_admin, 'DATA', global_data):
            self.assertEqual(admin.list()['runtime_bindings'], [])
            self.assertFalse((custom / 'mcp-access.sqlite3').exists())
            with contextlib.closing(sqlite3.connect(custom / 'mcp-access.sqlite3')) as db:
                db.execute('CREATE TABLE grants(id TEXT PRIMARY KEY, name TEXT)')
                db.commit()
            self.assertEqual(admin._bindings(), [])
            (custom / 'mcp-access.sqlite3').write_bytes(b'corrupt local database')
            with self.assertRaises(PersonaError) as error:admin._bindings()
            self.assertEqual(error.exception.status, 503)

    def test_initialized_session_rows_and_grant_names_are_preserved(self):
        with self.access.connect() as db:
            db.executescript('''CREATE TABLE chat_sessions(
                id TEXT PRIMARY KEY,grant_id TEXT,conversation_id TEXT,name TEXT,active INTEGER,
                persona TEXT,persona_preset TEXT,persona_name TEXT,updated REAL,last_contact REAL);
                INSERT INTO chat_sessions VALUES('stopped','missing','qq:group:1','Stopped',0,'p','original','Original',20,10);
                INSERT INTO chat_sessions VALUES('active','missing','qq:group:2','Active',1,'p','original','Original',10,9);''')
        for access in (self.access, None):
            admin = PersonaAdmin(self.cards, self.root / 'admin.sqlite3', access)
            self.assertEqual([r['id'] for r in admin._bindings()], ['active', 'stopped'])
            self.assertEqual(admin.list()['personas'][0]['active_sessions'], 1)
        self.assertEqual([r['id'] for r in self.permissions._sessions()], ['active', 'stopped'])

    def test_corrupt_database_remains_503_for_all_admin_endpoints(self):
        Path(self.access.path).write_bytes(b'not a sqlite database')
        client = self.client()
        for method, url, body in (
            ('GET', '/api/admin/personas', None),
            ('POST', '/api/admin/personas', dict(id='bad-new', content='# New\nSynthetic.')),
            ('POST', '/api/admin/personas/import-card', card_body('bad-import')),
            ('GET', '/api/admin/permissions', None),
        ):
            with self.subTest(url=url):
                response = client.request(method, url, json=body, headers={'X-Tulpa-UI': '1'})
                self.assertEqual(response.status_code, 503, response.text)

    def test_unopenable_database_remains_503(self):
        Path(self.access.path).unlink()
        Path(self.access.path).mkdir()
        for access in (self.access, None):
            admin = PersonaAdmin(self.cards, self.root / 'admin.sqlite3', access)
            with self.assertRaises(PersonaError) as error:admin._bindings()
            self.assertEqual(error.exception.status, 503)
        with self.assertRaises(sqlite3.OperationalError):self.permissions._sessions()

    def test_permission_and_lock_errors_are_not_downgraded_to_empty_bindings(self):
        for error in (PermissionError('synthetic denied'), sqlite3.OperationalError('database is locked')):
            with self.subTest(error=type(error).__name__):
                with patch.object(self.access, 'connect', side_effect=error):
                    with self.assertRaises(PersonaError) as caught:self.admin._bindings()
                    self.assertEqual(caught.exception.status, 503)
                    with self.assertRaises(sqlite3.OperationalError):self.permissions._sessions()


class DiagnosticRegression(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.product = dict(edition='xiaofeiyu', live_gateway=True, version='0.5.9-deepseek-life.10')
        self.write_product()
        self.executable = self.root / 'runtime/qq-sqlite/python.exe'
        self.executable.parent.mkdir(parents=True)
        self.executable.touch()

    def write_product(self):
        (self.root / 'product-build.json').write_text(json.dumps(self.product), encoding='utf-8')

    def collect(self, result=None, error=None):
        result = result or SimpleNamespace(returncode=0, stdout=b'{"sqlite_version":"3.50.4","secret":"do not export"}')
        with patch.object(diagnose, 'client_processes', return_value=[]), \
             patch.object(diagnose.subprocess, 'run', return_value=result, side_effect=error) as run:
            report = diagnose.collect(self.root)
        return report, run

    def test_daily_package_uses_isolated_runtime_and_exports_only_safe_fields(self):
        report, run = self.collect()
        self.assertEqual(report['format'], 'chatweave-support-v1')
        self.assertEqual(report['build_version'], self.product['version'])
        self.assertEqual(report['build_edition'], 'xiaofeiyu')
        self.assertEqual(report['qq_runtime'], dict(ok=True, mode='packaged_no_helper',
                         helper_bundled=False, sqlite_version='3.50.4'))
        self.assertEqual(run.call_args.args[0][:3], [str(self.executable), '-I', '-B'])
        self.assertNotIn(str(self.root), json.dumps(report))
        self.assertNotIn('do not export', json.dumps(report))

    def test_build_manifest_precedence_and_product_fallback(self):
        manifest = self.root / 'build-manifest.json'
        for contents, expected in (('{"version":"dev.1"}', 'dev.1'),
                                   ('broken', self.product['version']), ('[]', self.product['version'])):
            with self.subTest(contents=contents):
                manifest.write_text(contents, encoding='utf-8')
                self.assertEqual(self.collect()[0]['build_version'], expected)

    def test_missing_daily_runtime_is_a_real_error(self):
        self.executable.unlink()
        report, run = self.collect()
        self.assertEqual(report['qq_runtime']['error'], 'missing_qq_sqlite_runtime')
        self.assertFalse(report['qq_runtime']['ok'])
        run.assert_not_called()

    def test_development_or_unrecognized_package_still_reports_missing_helper(self):
        for product in ({}, dict(edition='xiaofeiyu', live_gateway=False),
                        dict(edition='xiaofeiyu', live_gateway='true')):
            with self.subTest(product=product):
                self.product = product
                self.write_product()
                report, run = self.collect()
                self.assertEqual(report['qq_runtime'], dict(ok=False, error='missing_helper'))
                run.assert_not_called()

    def test_runtime_failure_timeout_and_invalid_payload_remain_visible(self):
        for result, error, code in (
            (SimpleNamespace(returncode=1, stdout=b''), None, 'runtime_probe_failed'),
            (SimpleNamespace(returncode=0, stdout=b'[]'), None, 'invalid_runtime_probe'),
            (SimpleNamespace(returncode=0, stdout=b'bad json'), None, 'invalid_runtime_probe'),
            (SimpleNamespace(returncode=0, stdout=b'{"sqlite_version":"C:/private/123456"}'), None, 'invalid_runtime_probe'),
            (None, subprocess.TimeoutExpired('synthetic', 15), 'runtime_probe_timeout'),
            (None, OSError('C:/private/123456'), 'runtime_probe_unavailable'),
        ):
            with self.subTest(code=code, result=result):
                runtime = self.collect(result, error)[0]['qq_runtime']
                self.assertFalse(runtime['ok'])
                self.assertEqual(runtime['error'], code)
                self.assertNotIn('C:/private', json.dumps(runtime))

    def test_bundled_helper_keeps_existing_probe_contract(self):
        helper = self.root / 'tools/qq-reader/chatlog_keeper/_qq_sqlite_helper.py'
        helper.parent.mkdir(parents=True)
        helper.touch()
        report, run = self.collect(SimpleNamespace(returncode=0, stdout=b'{"ok":true,"sqlite_version":"3.50.4","isolated":true,"secret":"hidden"}'))
        self.assertEqual(report['qq_runtime'], dict(ok=True, sqlite_version='3.50.4', isolated=True))
        self.assertIn('--runtime-probe', run.call_args.args[0])


if __name__ == '__main__':
    unittest.main(verbosity=2)
