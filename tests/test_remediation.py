import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import app as fabula_app
from chatlocal import config as chat_config
from chatlocal.store import Store
from chatlocal.world_weather import godot_weather_condition, map_wmo_weather


class RemediationVerificationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.tmp_data = Path(cls._tmp.name) / 'data'
        cls.tmp_data.mkdir(parents=True, exist_ok=True)
        cls.store = Store(cls.tmp_data / 'chats.sqlite3')

        orig_store = Store

        def isolated_store(*args, **kwargs):
            if not args and not kwargs:
                return cls.store
            return orig_store(*args, **kwargs)

        cls._patches = [
            patch.object(chat_config, 'DATA', cls.tmp_data),
            patch('chatlocal.store.Store', side_effect=isolated_store),
            patch('chatlocal.world_routes.Store', side_effect=isolated_store),
        ]
        for p in cls._patches:
            p.start()

        app = fabula_app._create_app(lease='remediation-test-lease')
        cls.client = TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 4321))
        cls.headers = {'x-tulpa-ui': '1'}

    @classmethod
    def tearDownClass(cls):
        for p in reversed(cls._patches):
            p.stop()
        cls._tmp.cleanup()

    def test_01_supersede_revision_for_delayed_ack_exit_flush(self):
        env0 = self.client.get('/api/admin/world/godot-save').json()
        scope_headers = self.headers | {'x-fabula-world-scope': env0['scope']}
        base_rev = env0['revision']

        # Earlier in-flight save commits on server first (rev -> base_rev + 1)
        r1 = self.client.put(
            '/api/admin/world/godot-save',
            json={'schema_version': '1.0', 'base_revision': base_rev, 'data': {'step': 'before_plant'}},
            headers=scope_headers,
        )
        self.assertEqual(r1.status_code, 200)
        rev1 = r1.json()['revision']
        self.assertEqual(rev1, base_rev + 1)

        # Without supersede header, stale base_revision STILL conflicts (409)
        r_conflict = self.client.put(
            '/api/admin/world/godot-save',
            json={'schema_version': '1.0', 'base_revision': base_rev, 'data': {'step': 'stale_writer'}},
            headers=scope_headers,
        )
        self.assertEqual(r_conflict.status_code, 409)

        # With x-fabula-supersede-revision matching the single unacked save, final exit flush succeeds
        r2 = self.client.put(
            '/api/admin/world/godot-save',
            json={'schema_version': '1.0', 'base_revision': base_rev, 'data': {'step': 'final_settled_plant'}},
            headers=scope_headers | {'x-fabula-supersede-revision': str(base_rev)},
        )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()['revision'], rev1 + 1)
        reloaded = self.client.get('/api/admin/world/godot-save').json()
        self.assertEqual(reloaded['data']['step'], 'final_settled_plant')

    def test_02_activity_records_match_front_and_back_yard_and_distinguish_actions(self):
        # Backyard harvest carrots
        r_bh = self.client.post(
            '/api/admin/world/activity',
            json={
                'zone_id': 'backyard_01',
                'anchor_id': 'farm_patch_center',
                'pose': 'harvesting_crops',
                'duration_sec': 45,
                'detail': '胡萝卜 ×2',
            },
            headers=self.headers,
        )
        self.assertEqual(r_bh.status_code, 200)
        st_bh = r_bh.json()['state']
        self.assertEqual(st_bh['character']['zone_id'], 'back_yard')
        self.assertEqual(st_bh['character']['anchor_id'], 'farm_patch_center')
        self.assertEqual(st_bh['character']['pose'], 'harvesting_crops')
        self.assertIn('后院农田菜地', st_bh['recent_logs'][0]['summary'])
        self.assertIn('收获', st_bh['recent_logs'][0]['summary'])
        self.assertIn('胡萝卜 ×2', st_bh['recent_logs'][0]['summary'])

        # Backyard watering
        r_bw = self.client.post(
            '/api/admin/world/activity',
            json={
                'zone_id': 'backyard_01',
                'anchor_id': 'farm_patch_center',
                'pose': 'watering_plants',
                'duration_sec': 45,
            },
            headers=self.headers,
        )
        self.assertEqual(r_bw.status_code, 200)
        st_bw = r_bw.json()['state']
        self.assertEqual(st_bw['character']['zone_id'], 'back_yard')
        self.assertIn('浇水', st_bw['recent_logs'][0]['summary'])
        self.assertNotIn('收获', st_bw['recent_logs'][0]['summary'])

        # Front yard harvest & watering
        r_fh = self.client.post(
            '/api/admin/world/activity',
            json={
                'zone_id': 'courtyard_01',
                'anchor_id': 'strawberry_patch',
                'pose': 'harvesting_crops',
                'duration_sec': 45,
                'detail': '草莓 ×2',
            },
            headers=self.headers,
        )
        self.assertEqual(r_fh.status_code, 200)
        st_fh = r_fh.json()['state']
        self.assertEqual(st_fh['character']['zone_id'], 'front_yard')
        self.assertEqual(st_fh['character']['anchor_id'], 'strawberry_patch')
        self.assertIn('收获', st_fh['recent_logs'][0]['summary'])

        r_fw = self.client.post(
            '/api/admin/world/activity',
            json={
                'zone_id': 'courtyard_01',
                'anchor_id': 'strawberry_patch',
                'pose': 'watering_plants',
                'duration_sec': 45,
            },
            headers=self.headers,
        )
        self.assertEqual(r_fw.status_code, 200)
        st_fw = r_fw.json()['state']
        self.assertEqual(st_fw['character']['zone_id'], 'front_yard')
        self.assertIn('浇水', st_fw['recent_logs'][0]['summary'])

    def test_03_weather_normalization_preserves_chinese_labels(self):
        cases = [
            (0, 'sunny', '晴朗', 'sunny'),
            (61, 'rainy', '小到中雨', 'rain'),
            (73, 'snowy', '降雪', 'snow'),
            (95, 'stormy', '雷雨', 'storm'),
        ]
        for wmo, raw_cond, label, godot_cond in cases:
            cond, lbl = map_wmo_weather(wmo)
            self.assertEqual(cond, raw_cond)
            self.assertEqual(lbl, label)
            self.assertEqual(godot_weather_condition(cond), godot_cond)

    def test_11_world_asset_etag_304_and_version_update(self):
        # 1. Verify real exported assets return 200 -> 304 with empty body and isolation headers
        for path, expected_mime in [
            ('/world-godot/index.html', 'text/html'),
            ('/world-godot/index.js', 'application/javascript'),
            ('/world-godot/index.wasm', 'application/wasm'),
            ('/world-godot/index.pck', 'application/octet-stream'),
        ]:
            first = self.client.get(path)
            self.assertEqual(first.status_code, 200, path)
            self.assertGreater(len(first.content), 0, path)
            self.assertIn(expected_mime, first.headers.get('content-type', ''), path)
            etag = first.headers.get('etag')
            self.assertTrue(etag, f'Missing ETag on {path}')
            self.assertEqual(first.headers.get('cross-origin-opener-policy'), 'same-origin')
            self.assertEqual(first.headers.get('cross-origin-embedder-policy'), 'require-corp')
            self.assertEqual(first.headers.get('cross-origin-resource-policy'), 'same-origin')

            second = self.client.get(path, headers={'If-None-Match': etag})
            self.assertEqual(second.status_code, 304, path)
            self.assertEqual(len(second.content), 0, f'304 must have empty body for {path}')
            self.assertEqual(second.headers.get('etag'), etag)
            self.assertEqual(second.headers.get('cross-origin-opener-policy'), 'same-origin')
            self.assertEqual(second.headers.get('cross-origin-embedder-policy'), 'require-corp')
            self.assertEqual(second.headers.get('cross-origin-resource-policy'), 'same-origin')

            # Weak ETag comparison should also hit 304
            weak = self.client.get(path, headers={'If-None-Match': f'W/{etag}'})
            self.assertEqual(weak.status_code, 304, path)
            self.assertEqual(len(weak.content), 0, path)

        # 2. Verify updating a file produces a new ETag and returns 200 with updated content
        probe_file = chat_config.ROOT / 'web' / 'world-godot' / 'etag_probe.json'
        try:
            probe_file.write_text('{"v":1}', encoding='utf-8')
            r1 = self.client.get('/world-godot/etag_probe.json')
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r1.text, '{"v":1}')
            etag1 = r1.headers['etag']

            r2 = self.client.get('/world-godot/etag_probe.json', headers={'If-None-Match': etag1})
            self.assertEqual(r2.status_code, 304)
            self.assertEqual(len(r2.content), 0)

            probe_file.write_text('{"v":2}', encoding='utf-8')
            r3 = self.client.get('/world-godot/etag_probe.json', headers={'If-None-Match': etag1})
            self.assertEqual(r3.status_code, 200)
            self.assertEqual(r3.text, '{"v":2}')
            self.assertNotEqual(r3.headers['etag'], etag1)
        finally:
            if probe_file.exists():
                probe_file.unlink()

    def test_12_exit_flush_farm_commands_sync_authoritatively_and_idempotently(self):
        world = self.client.app.state.tulpa_world
        st0 = self.client.get('/api/admin/world/state').json()
        scope_headers = self.headers | {'x-fabula-world-scope': st0['godot_scope']}
        seeds_before = int(st0['inventory'].get('item_seed_strawberry', 0))
        carrots_before = int(st0['inventory'].get('item_carrot', 0))

        # 1. Exit-flush plant on front_yard:bed_top_0
        plant_payload = {
            'cmd_id': 'gcmd_exit_plant_1',
            'verb': 'plant',
            'target': {
                'cell_key': 'front_yard:bed_top_0',
                'crop_id': 'crop_strawberry',
                'plot_type': 'raised_bed',
                'scene': 'front_yard',
                'exit_flush': True,
            },
            'source': 'guide',
        }
        r_plant = self.client.post('/api/admin/world/command', json=plant_payload, headers=scope_headers)
        self.assertEqual(r_plant.status_code, 200)
        d_plant = r_plant.json()
        self.assertEqual(d_plant['status'], 'accepted')
        self.assertIn('front_yard:bed_top_0', d_plant['state']['farm']['plots'])
        self.assertEqual(d_plant['state']['inventory']['item_seed_strawberry'], seeds_before - 1)
        self.assertIn('前院高架花箱', d_plant['state']['recent_logs'][0]['summary'])
        self.assertIn('星夜草莓', d_plant['state']['recent_logs'][0]['summary'])

        # Replaying the exact same cmd_id must be strictly idempotent (settled once!)
        r_plant_dup = self.client.post('/api/admin/world/command', json=plant_payload, headers=scope_headers)
        self.assertEqual(r_plant_dup.status_code, 200)
        self.assertEqual(r_plant_dup.json()['reason'], 'already_processed')
        self.assertEqual(r_plant_dup.json()['state']['inventory']['item_seed_strawberry'], seeds_before - 1)

        # 2. Seed a mature carrot on back_yard:field_3_3 directly, then test exit-flush harvest
        with world.store.connect() as db:
            acct_row = db.execute('SELECT bot_account, persona_id FROM world_pet_state LIMIT 1').fetchone()
            self.assertIsNotNone(acct_row)
            db.execute(
                'INSERT OR REPLACE INTO world_farm_plots('
                'bot_account,persona_id,cell_key,crop_id,stage_index,growth_sec,watered_until_unix,regrowing,updated_at) '
                'VALUES(?,?,?,?,3,0.0,0.0,0,?)',
                (acct_row['bot_account'], acct_row['persona_id'], 'back_yard:field_3_3', 'crop_carrot', 1700000000.0),
            )
            db.commit()

        harvest_payload = {
            'cmd_id': 'gcmd_exit_harvest_1',
            'verb': 'harvest',
            'target': {
                'cell_key': 'back_yard:field_3_3',
                'scene': 'back_yard',
                'exit_flush': True,
            },
            'source': 'guide',
        }
        r_harv = self.client.post('/api/admin/world/command', json=harvest_payload, headers=scope_headers)
        self.assertEqual(r_harv.status_code, 200)
        d_harv = r_harv.json()
        self.assertEqual(d_harv['status'], 'accepted')
        actual_amount = int(d_harv['result']['amount'])
        self.assertGreaterEqual(actual_amount, 1)
        self.assertNotIn('back_yard:field_3_3', d_harv['state']['farm']['plots'])
        self.assertEqual(d_harv['state']['inventory']['item_carrot'], carrots_before + actual_amount)
        self.assertIn('后院农田菜地', d_harv['state']['recent_logs'][0]['summary'])
        self.assertIn(f'脆甜胡萝卜 ×{actual_amount}', d_harv['state']['recent_logs'][0]['summary'])

        # Replaying the exact same harvest cmd_id must NOT double-add carrots or error
        r_harv_dup = self.client.post('/api/admin/world/command', json=harvest_payload, headers=scope_headers)
        self.assertEqual(r_harv_dup.status_code, 200)
        self.assertEqual(r_harv_dup.json()['reason'], 'already_processed')
        self.assertEqual(r_harv_dup.json()['state']['inventory']['item_carrot'], carrots_before + actual_amount)

        # Reloading state confirms both settled farm tasks persist without rollback
        reloaded = self.client.get('/api/admin/world/state').json()
        self.assertIn('front_yard:bed_top_0', reloaded['farm']['plots'])
        self.assertNotIn('back_yard:field_3_3', reloaded['farm']['plots'])
        self.assertEqual(reloaded['inventory']['item_seed_strawberry'], seeds_before - 1)
        self.assertEqual(reloaded['inventory']['item_carrot'], carrots_before + actual_amount)

    def test_13_host_js_exit_flush_forwards_commands_without_duplication(self):
        import json as _json
        import shutil
        import subprocess

        node = shutil.which('node')
        if not node:
            self.skipTest('node runtime not available')
        host_js = (chat_config.ROOT / 'web' / 'world-godot-host.js').read_text(encoding='utf-8')
        harness = r'''
const fs = require('fs');
const vm = require('vm');

const hostSrc = process.env.HOST_JS_SRC;
const fetchCalls = [];
const winListeners = {};
const docListeners = {};
let frameWin = null;
let flushCounter = 0;

function makeEl(tag) {
  const node = {
    tagName: tag.toUpperCase(),
    children: [],
    attrs: {},
    hidden: false,
    textContent: '',
    className: '',
    id: '',
    append(...xs) { this.children.push(...xs); },
    after() {},
    remove() {},
    setAttribute(k, v) { this.attrs[k] = v; },
    getAttribute(k) { return this.attrs[k] ?? null; },
  };
  if (tag === 'iframe') {
    const iframeListeners = {};
    let pendingTasks = [];
    frameWin = {
      addEventListener(t, fn) { (iframeListeners[t] ||= []).push(fn); },
      removeEventListener(t, fn) {
        iframeListeners[t] = (iframeListeners[t] || []).filter(f => f !== fn);
      },
      dispatchEvent(ev) {
        for (const fn of [...(iframeListeners[ev.type] || [])]) fn(ev);
      },
      postMessage() {},
      _setPending(tasks) { pendingTasks = tasks.slice(); },
      on_fabula_event(type) {
        if (type !== 'flush_save') return;
        flushCounter++;
        const toFlush = pendingTasks.splice(0, pendingTasks.length);
        for (const t of toFlush) {
          const payload = t.payload;
          // Mirror Godot FabulaBridge.publish: sync CustomEvent + async postMessage echo
          this.dispatchEvent({ type: 'fabula-world-event', detail: { event_type: t.type, payload } });
          setTimeout(() => {
            for (const fn of (winListeners.message || [])) {
              fn({
                source: frameWin,
                origin: 'http://127.0.0.1:7860',
                data: { channel: 'fabula-godot-world', v: 1, type: t.type, payload },
              });
            }
          }, 0);
        }
      },
    };
    node.contentWindow = frameWin;
  }
  return node;
}

const sandbox = {
  console,
  setTimeout,
  clearTimeout,
  setInterval: () => 1,
  clearInterval: () => {},
  Blob,
  URLSearchParams,
  AbortSignal,
  location: { origin: 'http://127.0.0.1:7860', search: '' },
  localStorage: { getItem: () => null, setItem: () => {} },
  document: {
    hidden: false,
    createElement: makeEl,
    getElementById: () => null,
    addEventListener(t, fn) { (docListeners[t] ||= []).push(fn); },
  },
  fetch: async (url, opts) => {
    const rec = {
      url,
      method: opts.method || 'GET',
      keepalive: Boolean(opts.keepalive),
      body: opts.body ? JSON.parse(opts.body) : null,
    };
    fetchCalls.push(rec);
    if (url.endsWith('/godot-runtime')) return { ok: true, status: 200, json: async () => ({ available: true, entry_url: '/world-godot/index.html' }) };
    if (url.includes('/state?')) return { ok: true, status: 200, json: async () => ({ server_time: 100, godot_scope: 'sc1', stats: {}, character: { zone_id: 'front_yard' }, last_event_id: 0 }) };
    if (url.endsWith('/godot-save') && rec.method === 'GET') return { ok: true, status: 200, json: async () => ({ scope: 'sc1', revision: 5, data: {} }) };
    if (url.endsWith('/godot-save') && rec.method === 'PUT') return { ok: true, status: 200, json: async () => ({ ok: true, revision: 6 }) };
    if (url.includes('/events?')) return { ok: true, status: 200, json: async () => ({ events: [], last_event_id: 0 }) };
    if (url.endsWith('/command')) return { ok: true, status: 200, json: async () => ({ status: 'accepted', command: { cmd_id: rec.body.cmd_id }, result: { amount: 1 }, state: { server_time: 101, godot_scope: 'sc1', stats: {}, character: { zone_id: 'front_yard' } } }) };
    return { ok: true, status: 200, json: async () => ({ ok: true }) };
  },
};
sandbox.window = sandbox;
sandbox.window.crossOriginIsolated = true;
sandbox.window.addEventListener = (t, fn) => { (winListeners[t] ||= []).push(fn); };

vm.createContext(sandbox);
vm.runInContext(hostSrc, sandbox);

(async () => {
  const container = makeEl('div');
  sandbox.window.TulpaWorldStage.mount(container);
  sandbox.window.TulpaWorldStage.setShown(true);
  sandbox.window.TulpaWorldStage.setActive(true);
  await new Promise(r => setTimeout(r, 20));
  // Trigger world_ready from iframe
  for (const fn of (winListeners.message || [])) {
    fn({ source: frameWin, origin: 'http://127.0.0.1:7860', data: { channel: 'fabula-godot-world', v: 1, type: 'world_ready', payload: { scene: 'front_yard' } } });
  }
  await new Promise(r => setTimeout(r, 30));

  // Case 1: Switch nav to Overview (setShown(false)) with pending plant
  fetchCalls.length = 0;
  frameWin._setPending([
    { type: 'world_command', payload: { cmd_id: 'gcmd_tab_plant_1', verb: 'plant', target: { cell_key: 'front_yard:bed_top_0', crop_id: 'crop_strawberry', exit_flush: true }, source: 'guide' } },
    { type: 'save_request', payload: { base_revision: 5, save_seq: 1, data: { farm_plots: { 'front_yard:bed_top_0': { crop_id: 'crop_strawberry' } } } } },
  ]);
  sandbox.window.TulpaWorldStage.setShown(false);
  sandbox.window.TulpaWorldStage.setActive(false);
  await new Promise(r => setTimeout(r, 40));
  const tabCmds = fetchCalls.filter(c => c.url.endsWith('/command'));
  const tabSaves = fetchCalls.filter(c => c.url.endsWith('/godot-save') && c.method === 'PUT');

  // Case 2: Return to world, then reload (beforeunload + pagehide) with pending harvest
  sandbox.window.TulpaWorldStage.setShown(true);
  sandbox.window.TulpaWorldStage.setActive(true);
  await new Promise(r => setTimeout(r, 30));
  fetchCalls.length = 0;
  frameWin._setPending([
    { type: 'world_command', payload: { cmd_id: 'gcmd_reload_harv_1', verb: 'harvest', target: { cell_key: 'back_yard:field_3_3', exit_flush: true }, source: 'guide' } },
    { type: 'save_request', payload: { base_revision: 6, save_seq: 2, data: { farm_plots: {} } } },
  ]);
  for (const fn of (winListeners.beforeunload || [])) fn();
  for (const fn of (winListeners.pagehide || [])) fn();
  const reloadCmds = fetchCalls.filter(c => c.url.endsWith('/command'));
  const reloadSaves = fetchCalls.filter(c => c.url.endsWith('/godot-save') && c.method === 'PUT');

  // Case 3: Reset unloading (pageshow), test destroy() normal window close
  for (const fn of (winListeners.pageshow || [])) fn();
  fetchCalls.length = 0;
  frameWin._setPending([
    { type: 'world_command', payload: { cmd_id: 'gcmd_close_harv_2', verb: 'harvest', target: { cell_key: 'back_yard:field_0_0', exit_flush: true }, source: 'guide' } },
    { type: 'save_request', payload: { base_revision: 6, save_seq: 3, data: { farm_plots: {} } } },
  ]);
  sandbox.window.TulpaWorldStage.destroy();
  const closeCmds = fetchCalls.filter(c => c.url.endsWith('/command'));
  const closeSaves = fetchCalls.filter(c => c.url.endsWith('/godot-save') && c.method === 'PUT');

  console.log(JSON.stringify({
    tabCmds: tabCmds.length,
    tabCmdKeepalive: tabCmds[0]?.keepalive === true,
    tabCmdVerb: tabCmds[0]?.body?.verb,
    tabSaves: tabSaves.length,
    reloadCmds: reloadCmds.length,
    reloadCmdKeepalive: reloadCmds[0]?.keepalive === true,
    reloadCmdVerb: reloadCmds[0]?.body?.verb,
    reloadSaves: reloadSaves.length,
    closeCmds: closeCmds.length,
    closeCmdKeepalive: closeCmds[0]?.keepalive === true,
    closeSaves: closeSaves.length,
  }));
})();
'''
        proc = subprocess.run(
            [node, '-e', harness],
            env={**__import__('os').environ, 'HOST_JS_SRC': host_js},
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f'Node harness failed: {proc.stderr}')
        summary = _json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(summary['tabCmds'], 1, summary)
        self.assertTrue(summary['tabCmdKeepalive'], summary)
        self.assertEqual(summary['tabCmdVerb'], 'plant', summary)
        self.assertEqual(summary['tabSaves'], 1, summary)
        self.assertEqual(summary['reloadCmds'], 1, summary)
        self.assertTrue(summary['reloadCmdKeepalive'], summary)
        self.assertEqual(summary['reloadCmdVerb'], 'harvest', summary)
        self.assertEqual(summary['reloadSaves'], 1, summary)
        self.assertEqual(summary['closeCmds'], 1, summary)
        self.assertTrue(summary['closeCmdKeepalive'], summary)
        self.assertEqual(summary['closeSaves'], 1, summary)


if __name__ == '__main__':
    unittest.main()
