'use strict';
// 纯 Node.js（零外网、零浏览器进程）沙箱内前端单元测试：验证 world-stage.js 与 character-stage.js 的完整状态机、寻路、渲染与接口调用。
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');

const root = path.resolve(__dirname, '..');
const mapJson = JSON.parse(fs.readFileSync(path.join(root, 'web', 'world-map-room01.json'), 'utf8'));
const map2fJson = JSON.parse(fs.readFileSync(path.join(root, 'web', 'world-map-room02.json'), 'utf8'));
const mapRooftopJson = JSON.parse(fs.readFileSync(path.join(root, 'web', 'world-map-rooftop01.json'), 'utf8'));
const mapBasementJson = JSON.parse(fs.readFileSync(path.join(root, 'web', 'world-map-basement01.json'), 'utf8'));
const mapCourtyardJson = JSON.parse(fs.readFileSync(path.join(root, 'web', 'world-map-courtyard01.json'), 'utf8'));
const mapBackyardJson = JSON.parse(fs.readFileSync(path.join(root, 'web', 'world-map-backyard01.json'), 'utf8'));
const mapsByZone = {
  room_home_01: mapJson,
  room_2f_01: map2fJson,
  rooftop_01: mapRooftopJson,
  basement_01: mapBasementJson,
  courtyard_01: mapCourtyardJson,
  backyard_01: mapBackyardJson,
};
const mapsByUrl = {
  '/ui/world-map-room01.json': mapJson,
  '/ui/world-map-room02.json': map2fJson,
  '/ui/world-map-rooftop01.json': mapRooftopJson,
  '/ui/world-map-basement01.json': mapBasementJson,
  '/ui/world-map-courtyard01.json': mapCourtyardJson,
  '/ui/world-map-backyard01.json': mapBackyardJson,
};

function makeClassList(el) {
  const set = new Set();
  return {
    add: (...c) => { c.forEach(x => x && set.add(x)); },
    remove: (...c) => { c.forEach(x => set.delete(x)); },
    toggle: (c, force) => {
      const on = force === undefined ? !set.has(c) : Boolean(force);
      if (on) set.add(c); else set.delete(c);
      return on;
    },
    contains: c => set.has(c),
    _set: set,
  };
}

function makeElement(tag) {
  let ownText = '';
  const el = {
    tagName: tag.toUpperCase(),
    id: '',
    hidden: false,
    open: false,
    disabled: false,
    checked: false,
    value: '',
    src: '',
    alt: '',
    title: '',
    style: { setProperty(k, v) { this[k] = v; } },
    dataset: {},
    attributes: {},
    children: [],
    parentNode: null,
    listeners: {},
    clientWidth: 640,
    clientHeight: 480,
    naturalWidth: 100,
    naturalHeight: 100,
    width: 512,
    height: 384,
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return this.attributes[k] ?? null; },
    append(...nodes) {
      for (const n of nodes) {
        if (typeof n === 'string') {
          this.children.push({ tagName: '#TEXT', textContent: n, parentNode: this, children: [] });
        } else if (n) {
          n.parentNode = this;
          this.children.push(n);
        }
      }
    },
    prepend(...nodes) {
      for (const n of [...nodes].reverse()) {
        if (n) { n.parentNode = this; this.children.unshift(n); }
      }
    },
    replaceChildren(...nodes) { ownText = ''; this.children = []; this.append(...nodes); },
    remove() {
      if (this.parentNode) {
        this.parentNode.children = this.parentNode.children.filter(c => c !== this);
        this.parentNode = null;
      }
    },
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
    dispatchEvent(evt) { (this.listeners[evt.type] || []).forEach(fn => fn(evt)); },
    click() {
      if (this.onclick) this.onclick({ target: this });
      this.dispatchEvent({ type: 'click', target: this });
      if (String(this.attributes?.type || this.type || '') === 'submit') {
        const form = this.closest('form');
        if (form) form.dispatchEvent({ type: 'submit', target: form, preventDefault() {} });
      }
    },
    showModal() { this.open = true; },
    close() { this.open = false; this.dispatchEvent({ type: 'close' }); },
    closest(sel) {
      let cur = this;
      while (cur) {
        if (sel === 'dialog' && cur.tagName === 'DIALOG') return cur;
        if (sel === 'form' && cur.tagName === 'FORM') return cur;
        cur = cur.parentNode;
      }
      return null;
    },
    querySelector(sel) { return findAll(this, sel)[0] || null; },
    querySelectorAll(sel) { return findAll(this, sel); },
    getBoundingClientRect() { return { left: 0, top: 0, width: this.width || 512, height: this.height || 384 }; },
    matches() { return false; },
    contains(other) {
      let cur = other;
      while (cur) { if (cur === this) return true; cur = cur.parentNode; }
      return false;
    },
    animate() { return { cancel() {}, pause() {}, play() {}, finished: Promise.resolve() }; },
  };
  el.classList = makeClassList(el);
  Object.defineProperty(el, 'className', {
    get() { return [...el.classList._set].join(' '); },
    set(v) { el.classList._set.clear(); String(v || '').split(/\s+/).filter(Boolean).forEach(c => el.classList._set.add(c)); },
  });
  Object.defineProperty(el, 'textContent', {
    get() { return el.children.length ? el.children.map(c => c.textContent || '').join('') : ownText; },
    set(v) { el.children = []; ownText = String(v ?? ''); },
  });
  Object.defineProperty(el, 'isConnected', {
    get() {
      let cur = this;
      while (cur.parentNode) cur = cur.parentNode;
      return cur === doc.body;
    },
  });
  return el;
}

function matchSel(el, sel) {
  if (!el || !el.tagName || el.tagName === '#TEXT') return false;
  if (sel.startsWith('.')) return el.classList.contains(sel.slice(1));
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  return el.tagName.toLowerCase() === sel.toLowerCase();
}

function findAll(rootEl, sel) {
  const out = [];
  for (const child of rootEl.children || []) {
    if (matchSel(child, sel)) out.push(child);
    out.push(...findAll(child, sel));
  }
  return out;
}

const drawOps = [];
const drawnCharacterRows = new Set();
const drawnAccessoryRows = new Set();
const drawnPropRects = new Set();
const skyDraws = [];
function makeCtx() {
  return {
    imageSmoothingEnabled: true,
    fillStyle: '',
    strokeStyle: '',
    lineWidth: 1,
    font: '11px sans-serif',
    textAlign: 'left',
    textBaseline: 'alphabetic',
    globalAlpha: 1,
    globalCompositeOperation: 'source-over',
    clearRect() { drawOps.push('clearRect'); },
    fillRect() { drawOps.push('fillRect'); },
    strokeRect() { drawOps.push('strokeRect'); },
    fillText() { drawOps.push('fillText'); },
    beginPath() {},
    moveTo() {},
    lineTo() {},
    closePath() {},
    ellipse() {},
    arc() {},
    fill() { drawOps.push('fill'); },
    save() {},
    restore() {},
    drawImage(image, sx, sy, width, height) {
      drawOps.push('drawImage');
      if (image?._src?.endsWith('/world-xingtang-sheet.png') && width === 48 && height === 48) {
        drawnCharacterRows.add(sy / 48);
      }
      if (image?._src?.endsWith('/world-xingtang-accessories.png') && width === 48 && height === 48) {
        drawnAccessoryRows.add(sy / 48);
      }
      if (image?._src?.endsWith('/world-props-courtyard.png') || image?._src?.endsWith('/world-props-basement.png') || image?._src?.endsWith('/world-props-backyard.png')) {
        drawnPropRects.add(`${sx},${sy},${width},${height}`);
      }
      const file = image?._src?.split('/').pop();
      if (file === 'world-courtyard-night-sky.png' || file === 'world-moon-sheet.png') {
        skyDraws.push([file, sx, sy]);
      }
    },
    createRadialGradient() { return { addColorStop() {} }; },
    createLinearGradient() { return { addColorStop() {} }; },
  };
}

const doc = {
  hidden: false,
  documentElement: { dataset: {} },
  body: null,
  listeners: {},
  createElement(tag) {
    const el = makeElement(tag);
    if (tag === 'canvas') el.getContext = () => makeCtx();
    return el;
  },
  createTextNode(t) { return { tagName: '#TEXT', textContent: t, children: [] }; },
  querySelector(sel) { return findAll(this.body, sel)[0] || null; },
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
  dispatchEvent(evt) { (this.listeners[evt.type] || []).forEach(fn => fn(evt)); },
};
doc.body = makeElement('body');

const fetchCalls = [];
const audioPlays = [];
let notesStore = [
  { id: 102, content: '桌角留了一张想对主人说的话~', anchor_id: 'computer_desk', source: 'autonomy', created_at: 1795154800, read_at: 0, unread: true, reply_text: '', replied_at: 0 },
  { id: 101, content: '今天也想喝热可可呀！', anchor_id: 'tea_bar', source: 'chat_tool', created_at: 1795154500, read_at: 0, unread: true, reply_text: '', replied_at: 0 },
];
let autonomyState = {
  settings: { enabled: true, cooldown_minutes: 90, daily_llm_cap: 8, proactive_notes_enabled: true, revision: 1 },
  state: {
    day_key: '2026-11-20',
    llm_calls_today: 1,
    last_tick_at: 1795154000,
    daily_intention: '画一张新梗图',
    craving_item: 'hot_cocoa',
    craving_until: 1795168800,
  },
  eligible: true,
  reason: '',
  enabled: true,
  cooldown_minutes: 90,
  daily_llm_cap: 8,
  proactive_notes_enabled: true,
};
let worldState = {
  contract_version: '1.0',
  beijing_time: '14:20',
  lighting_phase: 'afternoon',
  season: {
    season: 'spring', season_label: '春季', mode: 'spring',
    auto_season: 'autumn', auto_season_label: '秋季', theme_hint: '桃花青团',
  },
  character: {
    name: '星糖', persona_id: 'custom', zone_id: 'room_home_01',
    anchor_id: 'center_rug', tile: [8, 6], facing: 'down', pose: 'idle_down',
    expression: '常态微笑', thought_bubble: '在自己的小房间里待一会儿。',
    bubble_source: 'idle', override_remaining_sec: 0,
  },
  stats: {
    mood_primary: '开心', mood_intensity: 0.55, mood_score: 82,
    energy: 0.72, energy_score: 72, satiety: 80.0, hydration: 80.0,
    comfort: 90.0, bond_level: 1, bond_exp: 0, bond_next_exp: 50,
  },
  current_slice: { slot_label: '午后', title: '窗边歇一会儿', activity: '窝在窗边看一小段故事' },
  items_catalog: [
    { item_id: 'star_candy', name: '星糖专属流心糖', category: 'snack', satiety: 15, hydration: 0, pose: 'eating_snack', anchor_id: 'center_rug' },
    { item_id: 'hot_cocoa', name: '棉花糖热可可', category: 'drink', satiety: 10, hydration: 30, pose: 'drinking_tea', anchor_id: 'tea_bar' },
    { item_id: 'strawberry_cake', name: '草莓奶油小蛋糕', category: 'snack', satiety: 35, hydration: -5, pose: 'eating_snack', anchor_id: 'tea_bar' },
  ],
  recent_logs: [{ id: 1, action_type: 'activity', summary: '星糖自己泡了杯茶', at: 1795154400 }],
  autonomy: autonomyState,
  unread_notes_count: 2,
  latest_notes: notesStore,
  zones: {
    room_home_01: { zone_id: 'room_home_01', map_asset: '/ui/world-map-room01.json' },
    room_2f_01: { zone_id: 'room_2f_01', map_asset: '/ui/world-map-room02.json' },
    rooftop_01: { zone_id: 'rooftop_01', map_asset: '/ui/world-map-rooftop01.json' },
    basement_01: { zone_id: 'basement_01', map_asset: '/ui/world-map-basement01.json' },
    courtyard_01: { zone_id: 'courtyard_01', map_asset: '/ui/world-map-courtyard01.json' },
    backyard_01: { zone_id: 'backyard_01', map_asset: '/ui/world-map-backyard01.json' },
  },
  features: {
    cat: { name: '小团子', mood: 'rolling', affection: 3, last_pet_at: 0, cooldown_remaining_sec: 0 },
    strawberry: { stage: 1, stage_label: '开花', watered_at: 0, next_at: 0, harvested_total: 1, stock: 2, rainy_watering: false },
    osmanthus: { stock: 2, last_shaken_at: 0, cooldown_remaining_sec: 0 },
    quilt: { sunning: false, started_at: 0, fresh_until: 0, fresh: false, remaining_sec: 0 },
    oven: { item: '', ready: false, ready_at: 0, remaining_sec: 0, extra: false },
    book: { title: '屋檐下的风铃集', page: 12, total_pages: 120, last_read_at: 0 },
    yard_tea_table_out: true,
    lamp_2f_on: true,
    fan_1f_on: false,
    brazier_1f_on: true,
    gacha: { free_remaining: 2, collected_count: 1, recent_prizes: ['桃花酥书签'] },
    mailbox_unread: 2,
    backyard: {
      plots: (mapBackyardJson.farm_plots || []).map((fp, idx) => ({
        slot_id: fp.slot_id,
        unlocked: idx < 6,
        crop_id: idx < 2 ? 'strawberry' : (idx < 4 ? 'wheat' : ''),
        crop_name: idx < 2 ? '四季甜草莓' : (idx < 4 ? '溪谷黄金麦' : '空地'),
        stage: idx === 0 ? 3 : (idx < 4 ? 1 : 0),
        stage_label: idx === 0 ? '熟透' : (idx < 4 ? '嫩苗' : '空地'),
        watered: idx < 4,
        planted_at: idx < 4 ? 1795154000 : 0,
        next_stage_at: idx === 0 ? 0 : 1795154520,
        remaining_sec: idx === 0 ? 0 : 120,
        harvest_count: 0,
        tile: fp.tile,
      })),
      crops: [
        { crop_id: 'strawberry', name: '四季甜草莓', seed_id: 'seed_strawberry', grow_seconds: 120, yields: { raw_strawberry: 3 }, stage_labels: ['种子', '嫩苗', '开花', '熟透'], desc: '甜草莓' },
        { crop_id: 'wheat', name: '溪谷黄金麦', seed_id: 'seed_wheat', grow_seconds: 90, yields: { raw_wheat: 4 }, stage_labels: ['种子', '嫩苗', '抽穗', '金黄成熟'], desc: '黄金麦' },
      ],
      unlocked_count: 6,
      planted_count: 4,
      mature_count: 1,
      sprinkler_active: false,
      honey_ready: true,
      orchard_ready: true,
      compost_ready: true,
      restock_ready: true,
    },
    basement: {
      inventory: { seed_strawberry: 4, seed_wheat: 4, raw_strawberry: 4, raw_wheat: 4, raw_honey: 2, flour_bag: 2, star_cookie: 2 },
      used: 22,
      capacity: 200,
      capacity_max: 1000,
      rack_levels: { crop_rack_stage: 2, material_rack_stage: 1, pastry_rack_stage: 1, ferment_rack_stage: 0 },
      rack_counts: { crop: 16, material: 4, pastry: 2, ferment: 0 },
      item_names: {
        seed_strawberry: '草莓种子',
        seed_wheat: '金麦种子',
        raw_strawberry: '鲜草莓',
        raw_wheat: '金麦穗',
        raw_honey: '百花蜂蜜',
        flour_bag: '精磨面粉',
        star_cookie: '星星黄油曲奇',
        fermented_jam: '陈年莓果酱',
        raw_apple: '蜜脆苹果',
      },
      treats: [
        { item_id: 'star_cookie', name: '星星黄油曲奇', count: 2 },
      ],
      ferment_slots: [
        { barrel_id: 1, recipe_id: '', recipe_name: '', status: 'empty', started_at: 0, finish_at: 0, remaining_sec: 0, outputs: {} },
        { barrel_id: 2, recipe_id: '', recipe_name: '', status: 'empty', started_at: 0, finish_at: 0, remaining_sec: 0, outputs: {} },
      ],
      ferment_recipes: [
        { recipe_id: 'fermented_jam', name: '陈年莓果酱', duration_sec: 180, input_options: [{ raw_strawberry: 2 }], outputs: { fermented_jam: 2 }, line: '橡木桶发酵莓果酱~' },
      ],
      pastry_recipes: [
        { recipe_id: 'star_cookie', name: '星星黄油曲奇', duration_sec: 0, input_options: [{ raw_wheat: 1 }], outputs: { star_cookie: 2 }, line: '星星曲奇出炉~' },
        { recipe_id: 'strawberry_pie', name: '现烤草莓派', duration_sec: 0, input_options: [{ raw_strawberry: 2, raw_wheat: 1 }], outputs: { strawberry_pie: 2 }, line: '草莓派鼓鼓的~' },
      ],
    },
  },
  weather: {
    enabled: true,
    city_name: '北京',
    condition: 'sunny',
    condition_label: '晴朗',
    temperature_c: 18.2,
    apparent_c: 17.0,
    humidity: 45,
    wind_kmh: 8.5,
    is_day: true,
    source: 'open-meteo',
    fetched_at: 1795154000,
    stale: false,
    error: '',
  },
  sfx_manifest: {
    pat: '/ui/world-sfx-pat.wav',
    eat: '/ui/world-sfx-eat.wav',
    note: '/ui/world-sfx-note.wav',
    chime: '/ui/world-sfx-chime.wav',
    door: '/ui/world-sfx-door.wav',
    windchime: '/ui/world-sfx-windchime.wav',
    meow: '/ui/world-sfx-meow.wav',
    oven: '/ui/world-sfx-oven.wav',
    water: '/ui/world-sfx-water.wav',
    stairs: '/ui/world-sfx-stairs.wav',
    music: '/ui/world-sfx-music.wav',
    gacha: '/ui/world-sfx-gacha.wav',
    switch: '/ui/world-sfx-switch.wav',
  },
};
function syncWorldAutonomyView() {
  const unread = notesStore.filter(n => n.unread).length;
  worldState = {
    ...worldState,
    autonomy: autonomyState,
    unread_notes_count: unread,
    latest_notes: notesStore.slice(0, 5).map(n => ({ ...n })),
  };
}

const storage = new Map();
let rafNextId = 1;
const rafQueue = new Map();
function flushRaf(ts) {
  const pending = [...rafQueue.entries()];
  rafQueue.clear();
  for (const [, fn] of pending) fn(ts);
}
const sandbox = {
  console,
  Math,
  Date,
  Number,
  String,
  Boolean,
  Array,
  Object,
  Map,
  Set,
  Promise,
  Error,
  encodeURIComponent,
  setTimeout: () => 1,
  clearTimeout: () => {},
  requestAnimationFrame: fn => { const id = rafNextId++; rafQueue.set(id, fn); return id; },
  cancelAnimationFrame: id => { rafQueue.delete(id); },
  matchMedia: () => ({ matches: false }),
  AbortSignal: { timeout: () => undefined },
  localStorage: {
    getItem: k => storage.get(k) ?? null,
    setItem: (k, v) => storage.set(k, String(v)),
  },
  ResizeObserver: class { observe() {} disconnect() {} },
  Audio: class {
    constructor(src) { this.src = src; this.volume = 1; this.currentTime = 0; }
    play() { audioPlays.push(this.src); return Promise.resolve(); }
  },
  Image: class {
    set src(v) {
      this._src = v;
      this.width = 256;
      this.height = 256;
      queueMicrotask(() => this.onload && this.onload());
    }
  },
  fetch: async (url, opts = {}) => {
    fetchCalls.push({ url, method: opts.method || 'GET', headers: opts.headers || {}, body: opts.body });
    if (mapsByUrl[url]) {
      return { ok: true, status: 200, json: async () => mapsByUrl[url] };
    }
    if (url.startsWith('/api/admin/world/state')) {
      syncWorldAutonomyView();
      return { ok: true, status: 200, json: async () => worldState };
    }
    if (url.startsWith('/api/admin/world/notes?')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          items: notesStore.map(n => ({ ...n })),
          unread_count: notesStore.filter(n => n.unread).length,
          has_more: false,
          next_before_id: 0,
        }),
      };
    }
    const readMatch = url.match(/^\/api\/admin\/world\/notes\/(\d+)\/read$/);
    if (readMatch && opts.method === 'POST') {
      assert.equal(opts.headers['x-tulpa-ui'], '1');
      assert.equal(opts.headers['Content-Type'], 'application/json');
      const nid = Number(readMatch[1]);
      const item = notesStore.find(n => n.id === nid);
      assert(item, 'note exists to mark read');
      item.unread = false;
      item.read_at = 1795155000;
      syncWorldAutonomyView();
      return { ok: true, status: 200, json: async () => ({ ...item }) };
    }
    const replyMatch = url.match(/^\/api\/admin\/world\/notes\/(\d+)\/reply$/);
    if (replyMatch && opts.method === 'POST') {
      const body = JSON.parse(opts.body);
      const nid = Number(replyMatch[1]);
      const item = notesStore.find(n => n.id === nid);
      assert(item && body.reply_text, 'note reply payload valid');
      item.reply_text = body.reply_text;
      item.replied_at = 1795155050;
      syncWorldAutonomyView();
      return {
        ok: true,
        status: 200,
        json: async () => ({ note: { ...item }, star_reply: '收到啦，开心！', billed: false }),
      };
    }
    if (url === '/api/admin/world/autonomy/settings' && opts.method === 'POST') {
      const body = JSON.parse(opts.body);
      assert.equal(typeof body.enabled, 'boolean');
      assert.equal(typeof body.proactive_notes_enabled, 'boolean');
      assert(Number.isInteger(body.cooldown_minutes) && body.cooldown_minutes >= 30 && body.cooldown_minutes <= 360);
      assert(Number.isInteger(body.daily_llm_cap) && body.daily_llm_cap >= 1 && body.daily_llm_cap <= 24);
      autonomyState = {
        ...autonomyState,
        settings: { ...autonomyState.settings, ...body },
        ...body,
      };
      syncWorldAutonomyView();
      return { ok: true, status: 200, json: async () => ({ ok: true, settings: autonomyState.settings }) };
    }
    if (url === '/api/admin/world/autonomy/tick' && opts.method === 'POST') {
      const body = JSON.parse(opts.body);
      assert.deepEqual(Object.keys(body), ['force'], 'autonomy/tick payload must only pass force');
      autonomyState = {
        ...autonomyState,
        state: {
          ...autonomyState.state,
          llm_calls_today: autonomyState.state.llm_calls_today + 1,
          last_tick_at: 1795156000,
          daily_intention: '在窗边听会儿轻音乐',
          craving_item: 'hot_cocoa',
        },
      };
      const newNote = {
        id: 103,
        content: '刚思考了一个新点子，写进便利贴给主人看！',
        anchor_id: 'computer_desk',
        source: 'autonomy',
        created_at: 1795156000,
        read_at: 0,
        unread: true,
        reply_text: '',
        replied_at: 0,
      };
      notesStore = [newNote, ...notesStore];
      worldState = {
        ...worldState,
        character: {
          ...worldState.character,
          anchor_id: 'window_nook',
          tile: [8, 3],
          pose: 'leave_note',
          thought_bubble: '决定写一张新纸条留给主人~',
          bubble_source: 'override',
        },
      };
      syncWorldAutonomyView();
      return {
        ok: true,
        status: 200,
        json: async () => ({
          executed: true,
          reason: '',
          note_created: true,
          note: newNote,
          decision: { thought: '决定写一张新纸条留给主人~' },
          state: worldState,
        }),
      };
    }
    if (url === '/api/admin/world/interact') {
      const body = JSON.parse(opts.body);
      assert.equal(opts.headers['x-tulpa-ui'], '1');
      assert.equal(opts.headers['x-chatweave-ui'], '1');
      worldState = {
        ...worldState,
        character: { ...worldState.character, pose: 'react_shy', thought_bubble: '嘿嘿，被主人摸头啦', bubble_source: 'override' },
        stats: { ...worldState.stats, bond_exp: worldState.stats.bond_exp + 3 },
      };
      return { ok: true, status: 200, json: async () => ({ interaction: { part: body.part, line: '嘿嘿，被主人摸头啦', bond_gained: 3 }, state: worldState }) };
    }
    if (url === '/api/admin/world/feed') {
      const body = JSON.parse(opts.body);
      assert.deepEqual(body.arrival, { zone_id: 'room_home_01', tile: mapJson.anchors.tea_bar.tile });
      worldState = {
        ...worldState,
        character: { ...worldState.character, zone_id: 'room_home_01', anchor_id: 'tea_bar', tile: mapJson.anchors.tea_bar.tile, pose: 'eating_snack', thought_bubble: '是草莓奶油小蛋糕！', bubble_source: 'override' },
        stats: { ...worldState.stats, satiety: 100, bond_exp: worldState.stats.bond_exp + 8 },
      };
      return { ok: true, status: 200, json: async () => ({ accepted: true, line: '是草莓奶油小蛋糕！', item: { item_id: body.item_id }, state: worldState }) };
    }
    if (url === '/api/admin/world/activity') {
      const body = JSON.parse(opts.body);
      const targetZone = body.zone_id || Object.keys(mapsByZone).find(z => mapsByZone[z].anchors?.[body.anchor_id]) || 'room_home_01';
      const targetMap = mapsByZone[targetZone];
      assert.deepEqual(body.arrival, { zone_id: targetZone, tile: targetMap.anchors[body.anchor_id].tile });
      worldState = {
        ...worldState,
        zone: targetZone,
        character: { ...worldState.character, zone_id: targetZone, anchor_id: body.anchor_id, tile: targetMap.anchors[body.anchor_id].tile, pose: body.pose },
      };
      return { ok: true, status: 200, json: async () => ({ ok: true, state: worldState }) };
    }
    if (url === '/api/admin/world/portal') {
      const body = JSON.parse(opts.body);
      assert(body.from_zone, 'portal POST includes from_zone');
      const curZ = body.from_zone || worldState.character.zone_id || 'room_home_01';
      const portal = (mapsByZone[curZ]?.portals || []).find(p => p.portal_id === body.portal_id)
        || Object.values(mapsByZone).flatMap(m => m.portals || []).find(p => p.portal_id === body.portal_id);
      assert(portal, 'portal exists in unit maps: ' + body.portal_id);
      assert.deepEqual(body.arrival, { zone_id: curZ, tile: portal.tile });
      assert.equal(worldState.character.zone_id, curZ, 'portal starts from the actual character zone');
      worldState = {
        ...worldState,
        zone: portal.target_zone,
        character: {
          ...worldState.character,
          zone_id: portal.target_zone,
          anchor_id: 'door_mat',
          tile: portal.target_tile,
          pose: 'idle_down',
          thought_bubble: `推门来到${portal.target_zone}~`,
          bubble_source: 'override',
        },
      };
      return { ok: true, status: 200, json: async () => ({ moved: true, state: worldState }) };
    }
    if (url === '/api/admin/world/facility' && opts.method === 'POST') {
      const body = JSON.parse(opts.body);
      assert.equal(opts.headers['x-tulpa-ui'], '1');
      let zoneId = worldState.character.zone_id || 'room_home_01';
      let anchorId = 'center_rug';
      let pose = 'idle_down';
      let sfx = 'chime';
      let line = '好呀~';
      const nextFeat = JSON.parse(JSON.stringify(worldState.features));
      if (body.action === 'pet_cat') {
        zoneId = 'courtyard_01'; anchorId = 'cat_lawn'; pose = 'petting_cat'; sfx = 'meow';
        nextFeat.cat.affection += 1; nextFeat.cat.mood = 'happy';
        line = '小团子蹭了蹭手心~';
      } else if (body.action === 'pick_book') {
        zoneId = 'room_home_01'; anchorId = 'bookshelf'; pose = 'browsing_books'; sfx = 'note';
        nextFeat.book.title = body.item || '星糖烘焙手记'; nextFeat.book.page += 15;
        line = `翻到了《${nextFeat.book.title}》`;
      } else if (body.action === 'bake_start') {
        zoneId = 'room_home_01'; anchorId = 'kitchen_oven'; pose = 'baking'; sfx = 'oven';
        nextFeat.oven.item = body.item || 'star_cookie'; nextFeat.oven.ready = false; nextFeat.oven.remaining_sec = 45;
        line = '开始烤点心啦~';
      } else if (body.action === 'sun_quilt') {
        zoneId = 'rooftop_01'; anchorId = 'quilt_rack'; pose = 'sunning_quilt'; sfx = 'chime';
        nextFeat.quilt.sunning = true; nextFeat.quilt.remaining_sec = 30;
        line = '把星星棉被晾出去晒太阳咯~';
      } else if (body.action === 'ring_windchime') {
        zoneId = 'courtyard_01'; anchorId = 'wind_chime'; pose = 'idle_up'; sfx = 'windchime';
        line = '风铃叮铃响起~';
      } else if (body.action === 'water_strawberries') {
        zoneId = 'courtyard_01'; anchorId = 'strawberry_patch'; pose = 'watering_plants'; sfx = 'water';
        nextFeat.strawberry.stage = 2; nextFeat.strawberry.stage_label = '熟透的红草莓';
        line = '草莓红透啦~';
      } else if (body.action === 'shake_osmanthus') {
        zoneId = 'courtyard_01'; anchorId = 'osmanthus_tree'; pose = 'idle_left'; sfx = 'windchime';
        nextFeat.osmanthus.stock += 1;
        line = '落下好多金桂花瓣~';
      } else if (body.action === 'yard_tea') {
        zoneId = 'courtyard_01'; anchorId = 'yard_tea_table'; pose = 'gazebo_tea'; sfx = 'eat';
        line = '在院子里晒太阳喝茶~';
      } else if (body.action === 'spin_gacha') {
        zoneId = 'room_home_01'; anchorId = 'gacha_machine'; pose = 'react_happy'; sfx = 'gacha';
        nextFeat.gacha = nextFeat.gacha || { free_remaining: 2, collected_count: 1, recent_prizes: ['桃花酥书签'] };
        nextFeat.gacha.free_remaining = Math.max(0, nextFeat.gacha.free_remaining - 1);
        nextFeat.gacha.collected_count = 2;
        nextFeat.gacha.recent_prizes = ['桃花酥书签', '金桂玻璃瓶'];
        line = '硬币转了一圈，掉出一枚「金桂玻璃瓶」~';
      } else if (body.action === 'toggle_lamp_2f') {
        zoneId = 'room_2f_01'; anchorId = 'bedside_lamp'; pose = 'idle_left'; sfx = 'switch';
        nextFeat.lamp_2f_on = !nextFeat.lamp_2f_on;
        line = nextFeat.lamp_2f_on ? '打开床头暖光夜灯~' : '关掉床头灯~';
      } else if (body.action === 'pat_snowman') {
        zoneId = 'courtyard_01'; anchorId = 'winter_snowman'; pose = 'warming_hands'; sfx = 'pat';
        line = '替小雪人整理红围巾~';
      } else if (body.action === 'use_telescope') {
        zoneId = 'rooftop_01'; anchorId = 'telescope'; pose = 'peeking_telescope'; sfx = 'chime';
        line = '用望远镜看远处和夜空~';
      } else if (body.action === 'play_music') {
        zoneId = 'room_home_01'; anchorId = 'gramophone'; pose = 'listening_music'; sfx = 'music';
        line = '放一张黑胶唱片~';
      } else if (body.action === 'toggle_seasonal_1f') {
        zoneId = 'room_home_01'; anchorId = 'seasonal_comfort_1f'; pose = 'warming_hands'; sfx = 'switch';
        nextFeat.brazier_1f_on = !nextFeat.brazier_1f_on;
        line = '红泥暖炉暖洋洋的~';
      } else if (body.action === 'ride_swing') {
        zoneId = 'courtyard_01'; anchorId = 'garden_swing'; pose = 'swinging'; sfx = 'windchime';
        line = '在花园秋千上荡呀荡~';
      } else if (body.action === 'check_mirror') {
        zoneId = 'room_2f_01'; anchorId = 'vanity_mirror'; pose = 'primp_mirror'; sfx = 'chime';
        line = '照镜子整理今天的发饰~';
      }
      assert.deepEqual(body.arrival, { zone_id: zoneId, tile: mapsByZone[zoneId].anchors[anchorId].tile });
      worldState = {
        ...worldState,
        zone: zoneId,
        features: nextFeat,
        character: {
          ...worldState.character,
          zone_id: zoneId,
          anchor_id: anchorId,
          tile: mapsByZone[zoneId].anchors[anchorId].tile,
          pose,
          thought_bubble: line,
          bubble_source: 'override',
        },
        stats: { ...worldState.stats, bond_exp: worldState.stats.bond_exp + 5 },
      };
      const { weather, ...snapshot } = worldState;
      return { ok: true, status: 200, json: async () => ({ ok: true, accepted: true, action: body.action, line, bond_gained: 5, sfx, state: snapshot }) };
    }
    if (url === '/api/admin/world/season' && opts.method === 'POST') {
      const body = JSON.parse(opts.body);
      assert.equal(opts.headers['x-tulpa-ui'], '1');
      const labels = { spring: '春季', summer: '夏季', autumn: '秋季', winter: '冬季' };
      const hints = { spring: '桃花青团', summer: '竹帘荷花', autumn: '金桂红枫', winter: '红泥暖炉' };
      const mode = body.mode || 'auto';
      const eff = mode === 'auto' ? 'autumn' : mode;
      worldState = {
        ...worldState,
        season: {
          season: eff,
          season_label: labels[eff],
          mode,
          auto_season: 'autumn',
          auto_season_label: '秋季',
          theme_hint: hints[eff],
        },
      };
      return { ok: true, status: 200, json: async () => worldState };
    }
    if (url === '/api/admin/world/manor/backyard' && opts.method === 'POST') {
      const body = JSON.parse(opts.body);
      assert.equal(opts.headers['x-tulpa-ui'], '1');
      const nextFeat = JSON.parse(JSON.stringify(worldState.features));
      const inv = nextFeat.basement.inventory;
      let line = '后院操作完成~';
      const syncBackyardCounts = () => {
        nextFeat.backyard.unlocked_count = nextFeat.backyard.plots.filter(p => p.unlocked).length;
        nextFeat.backyard.planted_count = nextFeat.backyard.plots.filter(p => p.crop_id).length;
        nextFeat.backyard.mature_count = nextFeat.backyard.plots.filter(p => p.stage >= 3).length;
        nextFeat.basement.used = Object.values(inv).reduce((a, b) => a + Math.max(0, Number(b || 0)), 0);
        nextFeat.basement.treats = Object.entries(inv)
          .filter(([k, cnt]) => Number(cnt) > 0 && ['star_cookie', 'strawberry_pie', 'fermented_jam'].includes(k))
          .map(([item_id, count]) => ({ item_id, name: nextFeat.basement.item_names?.[item_id] || item_id, count }));
      };
      if (body.action === 'till') {
        const p = nextFeat.backyard.plots.find(x => x.slot_id === body.slot_id);
        if (p) p.unlocked = true;
        line = '免费把田垄翻松啦~';
      } else if (body.action === 'unlock_all_starter') {
        nextFeat.backyard.plots.forEach(p => { p.unlocked = true; });
        line = '24块后院菜畦全部翻耕就绪~';
      } else if (body.action === 'toggle_sprinkler') {
        nextFeat.backyard.sprinkler_active = !nextFeat.backyard.sprinkler_active;
        if (nextFeat.backyard.sprinkler_active) {
          nextFeat.backyard.plots.forEach(p => { if (p.crop_id) p.watered = true; });
        }
        line = nextFeat.backyard.sprinkler_active ? '启动发条洒水器~' : '停下发条洒水器~';
      } else if (body.action === 'collect_honey') {
        nextFeat.backyard.honey_ready = false;
        inv.raw_honey = (inv.raw_honey || 0) + 3;
        line = '从三座木蜂箱取回 3 罐百花蜂蜜~';
      } else if (body.action === 'shake_orchard') {
        nextFeat.backyard.orchard_ready = false;
        inv.raw_apple = (inv.raw_apple || 0) + 3;
        line = '摇下 3 颗脆苹果~';
      } else if (body.action === 'restock_seeds') {
        nextFeat.backyard.restock_ready = false;
        inv.seed_strawberry = (inv.seed_strawberry || 0) + 3;
        inv.seed_wheat = (inv.seed_wheat || 0) + 3;
        line = '领回种子补给~';
      } else if (body.action === 'compost_boost') {
        nextFeat.backyard.compost_ready = false;
        line = '有机肥箱催熟完成~';
      } else if (body.action === 'upgrade_basement') {
        nextFeat.basement.capacity = Math.min(nextFeat.basement.capacity_max || 1000, (nextFeat.basement.capacity || 200) + 100);
        line = `加装原木货架完成！扩容至 ${nextFeat.basement.capacity} 格~`;
      } else if (body.action === 'serve_treat') {
        const itemId = body.item_id || body.recipe_id || 'star_cookie';
        if ((inv[itemId] || 0) > 0) inv[itemId] -= 1;
        worldState = { ...worldState, stats: { ...worldState.stats, bond_exp: worldState.stats.bond_exp + 8 } };
        line = '把手作点心端到桌上请星糖尝鲜~';
      } else if (body.action === 'water_all' || body.action === 'water') {
        nextFeat.backyard.plots.forEach(p => { if (p.crop_id && (!body.slot_id || p.slot_id === body.slot_id)) p.watered = true; });
        line = '给后院菜畦浇透甜溪水啦~';
      } else if (body.action === 'harvest_all' || body.action === 'harvest') {
        nextFeat.backyard.plots.forEach(p => {
          if (p.stage === 3 && (!body.slot_id || p.slot_id === body.slot_id)) {
            inv.raw_strawberry = (inv.raw_strawberry || 0) + 3;
            inv.seed_strawberry = (inv.seed_strawberry || 0) + 1;
            p.crop_id = ''; p.crop_name = '空地'; p.stage = 0; p.stage_label = '空地'; p.watered = false;
          }
        });
        line = '收获鲜果入地窖，每株回落 1 包种子~';
      } else if (body.action === 'plant') {
        const p = nextFeat.backyard.plots.find(x => x.slot_id === body.slot_id);
        if (p) {
          p.crop_id = body.crop_id || 'strawberry';
          p.crop_name = p.crop_id === 'wheat' ? '溪谷黄金麦' : '四季甜草莓';
          p.stage = 0; p.stage_label = '种子'; p.watered = true;
        }
        line = '播下饱满的新种子~';
      } else if (body.action === 'ferment_start') {
        const slot = nextFeat.basement.ferment_slots[0];
        slot.recipe_id = body.recipe_id || 'fermented_jam';
        slot.recipe_name = '陈年莓果酱';
        slot.status = 'fermenting';
        slot.remaining_sec = 180;
        nextFeat.basement.rack_levels.ferment_rack_stage = 1;
        line = '橡木桶开始慢慢发酵啦~';
      } else if (body.action === 'craft_pastry') {
        const rid = body.recipe_id || 'star_cookie';
        inv[rid] = (inv[rid] || 0) + 2;
        line = '点心烤出炉存进地窖啦~';
      }
      syncBackyardCounts();
      worldState = { ...worldState, features: nextFeat };
      return { ok: true, status: 200, json: async () => ({ ok: true, action: body.action, line, sfx: 'water', state: worldState }) };
    }
    if (url === '/api/admin/world/weather' && opts.method === 'POST') {
      const body = JSON.parse(opts.body);
      assert.equal(opts.headers['x-tulpa-ui'], '1');
      const nextCity = body.city_name || worldState.weather.city_name;
      worldState = {
        ...worldState,
        weather: {
          ...worldState.weather,
          enabled: body.enabled !== undefined ? Boolean(body.enabled) : worldState.weather.enabled,
          city_name: nextCity,
          condition: nextCity === '上海' ? 'rainy' : 'snowy',
          condition_label: nextCity === '上海' ? '小到中雨' : '降雪',
          temperature_c: nextCity === '上海' ? 16.0 : -1.0,
          fetched_at: 1795156500,
        },
      };
      return { ok: true, status: 200, json: async () => worldState.weather };
    }
    if (url.startsWith('/api/admin/life')) {
      return { ok: true, status: 200, json: async () => ({ self_memories: [{ summary: '喜欢热可可和星星糖' }] }) };
    }
    if (url === '/api/admin/ui-preferences') {
      return { ok: true, status: 200, json: async () => ({ theme: 'warm-claude', character: 'claude' }) };
    }
    throw new Error('Unexpected fetch: ' + url);
  },
  document: doc,
  window: null,
};
sandbox.window = sandbox;
sandbox.TulpaBehaviorPages = {
  el: (tag, text, cls) => { const n = doc.createElement(tag); if (text) n.textContent = text; if (cls) n.className = cls; return n; },
  button: (text, fn) => { const b = doc.createElement('button'); b.textContent = text; b.onclick = fn; return b; },
  label: (t, c) => { const l = doc.createElement('label'); l.textContent = t; l.append(c); return l; },
  select: () => doc.createElement('select'),
  api: async () => ({ theme: 'warm-claude', character: 'claude' }),
  status: () => {},
};
sandbox.TulpaLocalChat = { current: () => 's1' };
sandbox.TulpaAdminHome = { state: { mock: false, page: 'overview', detail: null, daily: { intent: { reply_groups: ['100000002'] } } }, navigate: () => {} };

vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(root, 'web', 'world-stage.js'), 'utf8'), sandbox);
vm.runInContext(fs.readFileSync(path.join(root, 'web', 'character-stage.js'), 'utf8'), sandbox);

(async () => {
  assert(sandbox.TulpaWorldStage, 'TulpaWorldStage registered');
  assert(sandbox.TulpaStage, 'TulpaStage registered');
  // 校验未 mount 时提前调用 refresh() 不抛出未初始化 DOM 异常
  sandbox.TulpaWorldStage.refresh();

  // 校验 admin-home.js 左侧导航配置包含“小世界”
  const adminHomeSrc = fs.readFileSync(path.join(root, 'web', 'admin-home.js'), 'utf8');
  assert(adminHomeSrc.includes("{ id: 'world', title: '小世界'"), 'admin-home.js defines 小世界 nav item');
  assert(adminHomeSrc.includes('pageWorld'), 'admin-home.js defines pageWorld route handler');

  // 总览舞台保持经典立绘（不内嵌小世界）
  const overviewPage = makeElement('div');
  doc.body.append(overviewPage);
  sandbox.TulpaStage.visibility(true);
  sandbox.TulpaStage.mount(overviewPage);
  const stage = findAll(overviewPage, '#character-stage')[0];
  assert(stage, 'character-stage mounted on overview');
  assert(!stage.classList.contains('is-world-mode'), 'overview stage stays portrait mode');
  assert.equal(findAll(stage, '#world-stage-root').length, 0, 'world stage moved out of overview');

  // 进入左侧导航“小世界”页面挂载 TulpaWorldStage
  const worldPage = makeElement('div');
  worldPage.id = 'ah-page-world';
  doc.body.append(worldPage);
  sandbox.TulpaAdminHome.state.page = 'world';
  sandbox.TulpaWorldStage.mount(worldPage);
  sandbox.TulpaWorldStage.setShown(true);
  sandbox.TulpaWorldStage.setActive(true);

  await new Promise(r => setTimeout(r, 40));

  const worldRoot = findAll(worldPage, '#world-stage-root')[0];
  assert(worldRoot && !worldRoot.hidden, 'world-stage-root visible inside ah-page-world');
  assert(findAll(worldRoot, '.ws-name-badge')[0].textContent.includes('星糖'), 'HUD shows 星糖');
  const weatherPill = findAll(worldRoot, '.ws-weather-pill')[0];
  assert(weatherPill && weatherPill.textContent.includes('北京') && weatherPill.textContent.includes('晴朗'), 'HUD shows real weather pill');

  // 触发一帧 Canvas 渲染
  assert(rafQueue.size > 0, 'RAF scheduled');
  let frameTime = 1000;
  const advance = async (frames = 130) => {
    for (let n = 0; n < frames; n++) {
      flushRaf(frameTime += 100);
      await new Promise(resolve => setImmediate(resolve));
    }
  };
  flushRaf(frameTime);
  assert(drawOps.includes('drawImage'), 'Canvas rendered floor/walls/props/character');

  // 验证首屏历史未读纸条不自动补播音效
  assert.equal(audioPlays.length, 0, 'initial load must not auto-play historical note chime');

  // V2：愿望条与投喂栏 Craving 双倍羁绊高亮
  const wishBar = findAll(worldRoot, '.ws-wish-bar')[0];
  assert(wishBar && !wishBar.hidden, 'wish bar visible when daily_intention / craving_item set');
  assert(wishBar.textContent.includes('画一张新梗图'), 'daily intention shown');
  assert(wishBar.textContent.includes('棉花糖热可可'), 'craving snack shown');

  // 默认观察，查看家具与独立切换视角时没有角色写请求。
  const canvas = findAll(worldRoot, '.ws-canvas')[0];
  const [observeBtn, followBtn] = findAll(worldRoot, '.ws-mode-btn');
  assert.equal(observeBtn.getAttribute('aria-pressed'), 'true');
  const beforeObserve = fetchCalls.filter(c => c.method === 'POST').length;
  canvas.dispatchEvent({ type: 'click', clientX: 432, clientY: 48 });
  const observedOven = findAll(doc.body, '.ws-dialog')[0];
  assert(observedOven?.textContent.includes('烤箱空闲中'));
  assert(findAll(observedOven, '.ws-dialog-actions')[0].hidden);
  findAll(observedOven, 'button').find(b => b.textContent === '关闭').click();
  const viewed = worldState.character.zone_id;
  canvas.dispatchEvent({ type: 'click', clientX: 464, clientY: 176 });
  await advance(5);
  assert.equal(findAll(worldRoot, '.ws-zone-btn').find(b => b.classList.contains('is-viewing')).dataset.zoneId, 'room_2f_01');
  assert.equal(worldState.character.zone_id, viewed);
  assert.equal(fetchCalls.filter(c => c.method === 'POST').length, beforeObserve);
  assert.equal(storage.has('fabula-world-interaction-mode'), false);
  followBtn.click();
  assert.equal(storage.get('fabula-world-interaction-mode'), 'follow');

  // 摸摸头互动 + pat 音效
  const patBtn = findAll(worldRoot, 'button').find(b => b.textContent === '摸摸头');
  patBtn.click();
  await new Promise(r => setTimeout(r, 20));
  assert(fetchCalls.some(c => c.url === '/api/admin/world/interact' && c.method === 'POST'), 'interact POST called');
  assert(findAll(worldRoot, '.ws-bond-pill')[0].title.includes('3 / 50'), 'bond_exp incremented in HUD');
  assert(audioPlays.includes('/ui/world-sfx-pat.wav'), 'pat sfx triggered');

  // 投喂托盘 + Craving 标记 + 投喂 eat 音效
  const feedToggle = findAll(worldRoot, 'button').find(b => b.textContent === '投喂茶点');
  feedToggle.click();
  const cravingBtn = findAll(worldRoot, '.ws-tray-item').find(b => b.classList.contains('is-craving'));
  assert(cravingBtn && cravingBtn.textContent.includes('棉花糖热可可'), 'craving item highlighted in feed tray');
  const cakeBtn = findAll(worldRoot, '.ws-tray-item').find(b => b.textContent.includes('草莓奶油小蛋糕'));
  assert(cakeBtn, 'feed tray rendered cake');
  drawnCharacterRows.clear();
  cakeBtn.click();
  await advance(3);
  assert(!fetchCalls.some(c => c.url === '/api/admin/world/feed'), 'no feeding while en route');
  assert(!audioPlays.includes('/ui/world-sfx-eat.wav'), 'no eating sound before arrival');
  await advance();
  assert(fetchCalls.some(c => c.url === '/api/admin/world/feed'), 'feed POST called');
  assert(audioPlays.includes('/ui/world-sfx-eat.wav'), 'eat sfx triggered');
  assert([...drawnCharacterRows].some(row => row >= 28), 'guided movement draws a running sprite');

  // 模拟睡觉活动（2F 卧室柔软小床），验证 Canvas 渲染路径与多区域自动切换
  const actToggle = findAll(worldRoot, 'button').find(b => b.textContent === '房间活动');
  actToggle.click();
  const sleepBtn = findAll(worldRoot, '.ws-tray-item').find(b => b.textContent.includes('柔软小床'));
  const beforeSleep = fetchCalls.length;
  sleepBtn.click();
  await advance();
  assert(fetchCalls.some(c => c.url === '/api/admin/world/activity'), 'activity POST called');
  assert.deepEqual(fetchCalls.slice(beforeSleep).filter(c => c.method === 'POST').map(c => c.url),
    ['/api/admin/world/portal', '/api/admin/world/activity']);
  assert.equal(worldState.character.zone_id, 'room_2f_01', 'sleeping moved星糖 to room_2f_01');

  // 通过 2F 楼梯下回一楼（V5 单一精确热区 [448, 160, 32, 64]，点击原木箱 [13,6] 不触发第二个热区）
  const portalsBeforeCrate = fetchCalls.filter(c => c.url === '/api/admin/world/portal').length;
  canvas.dispatchEvent({ type: 'click', clientX: 13 * 32 + 16, clientY: 6 * 32 + 16 });
  await new Promise(r => setTimeout(r, 20));
  assert.equal(fetchCalls.filter(c => c.url === '/api/admin/world/portal').length, portalsBeforeCrate, '2F crate [13,6] must not trigger duplicate portal');
  canvas.dispatchEvent({ type: 'click', clientX: 14 * 32 + 16, clientY: 5 * 32 + 16 });
  await advance();
  assert.equal(worldState.character.zone_id, 'room_home_01', 'portal_to_1f moved星糖 back to 1F');
  assert(audioPlays.includes('/ui/world-sfx-stairs.wav'), 'stairs sfx triggered');

  // 纪念品弹窗：手账本
  const decorToggle = findAll(worldRoot, 'button').find(b => b.textContent === '纪念品');
  decorToggle.click();
  const noteBtn = findAll(worldRoot, '.ws-tray-item').find(b => b.textContent.includes('星糖的手账本'));
  noteBtn.click();
  await new Promise(r => setTimeout(r, 20));
  const dlg = findAll(doc.body, '.ws-dialog')[0];
  assert(dlg && dlg.open, 'notebook modal opened');
  assert(findAll(dlg, 'p').some(p => p.textContent.includes('喜欢热可可')), 'real self_memories loaded in notebook modal');
  findAll(dlg, 'button').find(b => b.textContent === '关闭').click();

  // 验证五时段光照混合与 V2 新姿态均正常绘制不报错
  for (const [phase, pose] of [
    ['morning', 'writing_note'],
    ['afternoon', 'leave_note'],
    ['evening', 'idle_stretch'],
    ['night', 'craving_snack'],
    ['late_night', 'pondering'],
  ]) {
    worldState = { ...worldState, lighting_phase: phase, character: { ...worldState.character, pose } };
    sandbox.TulpaWorldStage.refresh();
    await new Promise(r => setTimeout(r, 15));
    await advance(1);
  }
  worldState = { ...worldState, lighting_phase: 'afternoon', character: { ...worldState.character, zone_id: 'room_home_01', pose: 'idle_down', tile: [8, 6] } };
  sandbox.TulpaWorldStage.refresh();
  await new Promise(r => setTimeout(r, 25));

  // V2：点击 1F 桌面未读便利贴角标打开便利贴弹窗、标记已读、写回信
  const badgeBefore = findAll(worldRoot, '.ws-badge-count')[0];
  assert(badgeBefore && !badgeBefore.hidden && badgeBefore.textContent === '2', 'unread note badge shows 2');
  canvas.dispatchEvent({ type: 'click', clientX: 84, clientY: 312 });
  await new Promise(r => setTimeout(r, 25));
  const notesDlg = findAll(doc.body, '.ws-dialog')[0];
  assert(notesDlg && notesDlg.open, 'notes modal opened from canvas unread badge');
  const markReadBtns = findAll(notesDlg, 'button').filter(b => b.textContent === '标记已读');
  assert.equal(markReadBtns.length, 2, 'two unread note cards rendered');
  markReadBtns[0].click();
  await new Promise(r => setTimeout(r, 25));
  assert(fetchCalls.some(c => c.url === '/api/admin/world/notes/102/read' && c.body === '{}'), 'note read POST called with {}');

  const input = findAll(notesDlg, '.ws-note-input')[0];
  const replyBtn = findAll(notesDlg, 'button').find(b => b.textContent === '回信');
  input.value = '晚上给你泡热可可~';
  replyBtn.click();
  await new Promise(r => setTimeout(r, 25));
  assert(fetchCalls.some(c => c.url === '/api/admin/world/notes/101/reply' || c.url === '/api/admin/world/notes/102/reply'), 'note reply POST called');
  assert(findAll(notesDlg, 'button').find(b => b.textContent === '关闭'), 'notes dialog close btn present');
  findAll(notesDlg, 'button').find(b => b.textContent === '关闭').click();

  // 校验 CSS 精灵宽高、缓存版本、1F 书墙与烤箱交互。
  const cssSrc = fs.readFileSync(path.join(root, 'web', 'world-stage.css'), 'utf8');
  assert(cssSrc.includes('192px 296px') && cssSrc.includes('.ws-px-icon'), 'CSS pixel icons sprite rules match 192x296 sheet');
  assert(cssSrc.includes('overscroll-behavior: contain;'), 'dialog scroll containment applied');
  assert(cssSrc.includes('.ws-garden-bar') && cssSrc.includes('.ws-stage-controls'), 'homestead garden bar and stage controls styles present');
  assert(!cssSrc.includes('.ws-slg-bar') && !cssSrc.includes('.ws-town-pill'), 'removed town/SLG HUD classes from CSS');
  assert(cssSrc.includes('.ws-toast'), 'mobile-visible toast style present');
  const htmlSrc = fs.readFileSync(path.join(root, 'web', 'index.html'), 'utf8');
  assert(htmlSrc.includes('/ui/world-stage.js?v=32') && htmlSrc.includes('/ui/world-stage.css?v=32'), 'index.html uses v32 homestead stage cache busters');
  assert(!htmlSrc.includes('phaser'), 'index.html no longer loads Phaser');

  // 1F 点击原木书墙打开书架弹窗 -> 选书
  canvas.dispatchEvent({ type: 'click', clientX: 60, clientY: 40 });
  const bookDlg = findAll(doc.body, '.ws-dialog')[0];
  assert(bookDlg && bookDlg.open, 'bookshelf modal opened');
  findAll(bookDlg, 'button').find(b => b.textContent.includes('抽本')).click();
  await advance();
  assert(fetchCalls.some(c => c.url === '/api/admin/world/facility' && JSON.parse(c.body).action === 'pick_book'), 'pick_book facility called');

  // 1F 点击烤箱打开烘焙弹窗 -> 烤曲奇
  canvas.dispatchEvent({ type: 'click', clientX: 432, clientY: 48 });
  const ovenDlg = findAll(doc.body, '.ws-dialog')[0];
  assert(ovenDlg && ovenDlg.open, 'oven modal opened');
  findAll(ovenDlg, 'button').find(b => b.textContent.includes('黄油曲奇')).click();
  await advance(4);
  assert(!fetchCalls.some(c => c.url === '/api/admin/world/facility' && JSON.parse(c.body).action === 'bake_start'));
  observeBtn.click();
  await advance();
  assert(!fetchCalls.some(c => c.url === '/api/admin/world/facility' && JSON.parse(c.body).action === 'bake_start'), 'switching to observe cancels unsubmitted baking');
  followBtn.click();
  canvas.dispatchEvent({ type: 'click', clientX: 432, clientY: 48 });
  findAll(findAll(doc.body, '.ws-dialog')[0], 'button').find(b => b.textContent.includes('黄油曲奇')).click();
  await advance();
  assert(fetchCalls.some(c => c.url === '/api/admin/world/facility' && JSON.parse(c.body).action === 'bake_start'), 'bake_start facility called');
  assert(audioPlays.includes('/ui/world-sfx-oven.wav'), 'oven sfx triggered');

  // 验证南墙门传送门已解锁 -> 出门进入 20x15 小庭院 (640x480 Canvas) + door 音效 + 小猫打滚/摸猫 + 庭院夜灯渲染
  canvas.dispatchEvent({ type: 'click', clientX: 8 * 32 + 16, clientY: 11 * 32 + 16 });
  await advance();
  assert(fetchCalls.some(c => c.url === '/api/admin/world/portal'), 'portal POST called on door click');
  assert(audioPlays.includes('/ui/world-sfx-door.wav'), 'door sfx triggered');
  assert.equal(canvas.width, 640, 'courtyard canvas width resized to 640');
  assert.equal(canvas.height, 480, 'courtyard canvas height resized to 480');
  await advance(1);

  // 点击庭院小猫 NPC -> pet_cat + meow 音效
  canvas.dispatchEvent({ type: 'click', clientX: 10 * 32 + 16, clientY: 10 * 32 + 16 });
  await advance();
  assert(fetchCalls.some(c => c.url === '/api/admin/world/facility' && JSON.parse(c.body).action === 'pet_cat'), 'pet_cat facility called on cat click');
  assert(audioPlays.includes('/ui/world-sfx-meow.wav'), 'meow sfx triggered');

  // 点击屋檐风铃 -> ring_windchime + windchime 音效
  canvas.dispatchEvent({ type: 'click', clientX: 364, clientY: 76 });
  await advance();
  assert(fetchCalls.some(c => c.url === '/api/admin/world/facility' && JSON.parse(c.body).action === 'ring_windchime'), 'ring_windchime called');
  assert(audioPlays.includes('/ui/world-sfx-windchime.wav'), 'windchime sfx triggered');

  // 白天保留原天空，晴夜按月相取帧，朔夜无亮月，阴天选用云层图。
  for (const [phase, condition, cycle, expectedSkyY, expectedMoonY] of [
    ['afternoon', 'sunny', .5, null, null],
    ['night', 'sunny', .25, 0, 96],
    ['late_night', 'sunny', .5, 0, 192],
    ['late_night', 'partly_cloudy', .75, 0, 288],
    ['night', 'sunny', .9998, 0, null],
    ['night', 'cloudy', .5, 96, null],
  ]) {
    worldState = { ...worldState, lighting_phase: phase,
      moon: { cycle_fraction: cycle, illumination: .5, label: '验收用月相' },
      weather: { ...worldState.weather, enabled: true, condition } };
    sandbox.TulpaWorldStage.refresh();
    await new Promise(r => setTimeout(r, 15));
    skyDraws.length = 0;
    await advance(1);
    const sky = skyDraws.find(([file]) => file === 'world-courtyard-night-sky.png');
    const moon = skyDraws.find(([file]) => file === 'world-moon-sheet.png');
    assert.equal(sky?.[2] ?? null, expectedSkyY, `${phase}/${condition} sky layer`);
    assert.equal(moon?.[2] ?? null, expectedMoonY, `${cycle} moon frame`);
  }
  const cloudyInteractionStart = fetchCalls.length;
  canvas.dispatchEvent({ type: 'click', clientX: 364, clientY: 76 });
  await advance();
  assert(fetchCalls.slice(cloudyInteractionStart).some(c => c.url === '/api/admin/world/facility'));
  skyDraws.length = 0;
  await advance(1);
  assert.deepEqual(skyDraws, [['world-courtyard-night-sky.png', 0, 96]], 'an interaction keeps the cloudy sky before the next poll');

  // 从庭院点屋顶长凳，逐段穿过庭院门、1F 楼梯和 2F 梯子。
  const rooftopTab = findAll(worldRoot, '.ws-zone-btn').find(b => b.textContent.includes('屋顶'));
  rooftopTab.click();
  await new Promise(r => setTimeout(r, 40));
  assert.equal(canvas.width, 512, 'rooftop canvas width resized back to 512');
  await advance(1);
  assert.equal(worldState.character.zone_id, 'courtyard_01');
  if (actToggle.getAttribute('aria-expanded') !== 'true') actToggle.click();
  const routeStart = fetchCalls.length;
  findAll(worldRoot, '.ws-tray-item').find(b => b.textContent.includes('暖木长凳')).click();
  await advance(210);
  assert.deepEqual(fetchCalls.slice(routeStart).filter(c => c.method === 'POST').map(c => {
    const body = JSON.parse(c.body);
    return body.portal_id || body.anchor_id;
  }), ['portal_to_room01', 'portal_to_2f', 'portal_to_rooftop', 'rooftop_bench']);
  assert.equal(worldState.character.zone_id, 'rooftop_01');

  // V2：自主生活弹窗：保存设置 + 触发一次自主思考 + note 音效
  const autoPill = findAll(worldRoot, '.ws-autonomy-pill')[0];
  autoPill.click();
  const autoDlg = findAll(doc.body, '.ws-dialog')[0];
  assert(autoDlg && autoDlg.open, 'autonomy settings modal opened');
  const numInputs = findAll(autoDlg, '.ws-form-num');
  numInputs[0].value = '120';
  numInputs[1].value = '6';
  findAll(autoDlg, 'button').find(b => b.textContent === '保存自主设置').click();
  await new Promise(r => setTimeout(r, 20));
  assert(fetchCalls.some(c => c.url === '/api/admin/world/autonomy/settings'), 'autonomy settings saved');

  const audioCountBeforeTick = audioPlays.length;
  findAll(autoDlg, 'button').find(b => b.textContent === '现在思考一次').click();
  await new Promise(r => setTimeout(r, 25));
  assert(fetchCalls.some(c => c.url === '/api/admin/world/autonomy/tick'), 'autonomy tick POST called');
  assert(audioPlays.slice(audioCountBeforeTick).includes('/ui/world-sfx-note.wav'), 'autonomy note sfx played on note_created');
  findAll(autoDlg, 'button').find(b => b.textContent === '关闭').click();

  // V2：SFX 静音开关与持久化校验
  const sfxBtn = findAll(worldRoot, '.ws-sfx-btn')[0];
  assert.equal(sfxBtn.getAttribute('aria-pressed'), 'false', 'sfx enabled initially');
  sfxBtn.click();
  assert.equal(sfxBtn.getAttribute('aria-pressed'), 'true', 'sfx muted after toggle');
  assert.equal(storage.get('fabula-world-sfx-muted'), '1', 'sfx mute persisted');
  const audioCountMuted = audioPlays.length;
  patBtn.click();
  await new Promise(r => setTimeout(r, 20));
  assert.equal(audioPlays.length, audioCountMuted, 'no audio played while muted');
  sfxBtn.click();
  assert.equal(sfxBtn.getAttribute('aria-pressed'), 'false', 'sfx unmuted');

  // V3：天气设置弹窗与城市切换（北京 -> 上海 小到中雨） + 全天气窗户渲染校验
  weatherPill.click();
  const weatherDlg = findAll(doc.body, '.ws-dialog')[0];
  assert(weatherDlg && weatherDlg.open, 'weather settings modal opened');
  const shChip = findAll(weatherDlg, '.ws-city-chip').find(b => b.textContent === '上海');
  assert(shChip, 'preset city 上海 present');
  shChip.click();
  findAll(weatherDlg, 'button').find(b => b.textContent === '保存并同步天气').click();
  await new Promise(r => setTimeout(r, 25));
  assert(fetchCalls.some(c => c.url === '/api/admin/world/weather' && c.method === 'POST'), 'weather POST called');
  assert(weatherPill.textContent.includes('上海') && weatherPill.textContent.includes('小到中雨'), 'weather pill updated after sync');
  findAll(weatherDlg, 'button').find(b => b.textContent === '关闭').click();

  for (const cond of ['sunny', 'partly_cloudy', 'cloudy', 'rainy', 'stormy', 'snowy', 'foggy']) {
    worldState = { ...worldState, weather: { ...worldState.weather, condition: cond } };
    sandbox.TulpaWorldStage.refresh();
    await new Promise(r => setTimeout(r, 15));
    await advance(1);
  }

  // V6：四季切换胶囊弹窗、室内外轻配饰分层渲染与新设施（扭蛋机/冬季雪人/夜灯/望远镜）
  const seasonPill = findAll(worldRoot, '.ws-season-pill')[0];
  assert(seasonPill && seasonPill.textContent.includes('春季'), 'season pill rendered in HUD');
  seasonPill.click();
  const seasonDlg = findAll(doc.body, '.ws-dialog')[0];
  assert(seasonDlg && seasonDlg.open, 'season modal opened');
  findAll(seasonDlg, '.ws-city-chip').find(b => b.textContent.includes('冬季')).click();
  await new Promise(r => setTimeout(r, 25));
  assert(fetchCalls.some(c => c.url === '/api/admin/world/season' && JSON.parse(c.body).mode === 'winter'), 'season POST winter called');
  assert(seasonPill.textContent.includes('冬季'), 'season pill updated to winter');
  findAll(seasonDlg, 'button').find(b => b.textContent === '关闭').click();

  // 冬季室内(2F -> accessory row 5) vs 冬季室外(courtyard -> accessory row 4)，且睡觉时不叠戴帽子围巾
  findAll(worldRoot, '.ws-zone-btn').find(b => b.textContent.includes('小庭院')).click();
  await new Promise(r => setTimeout(r, 25));
  drawnAccessoryRows.clear();
  drawnPropRects.clear();
  worldState = { ...worldState, character: { ...worldState.character, zone_id: 'courtyard_01', pose: 'warming_hands', tile: [4, 12] }, features: { ...worldState.features, mailbox_unread: 0 } };
  sandbox.TulpaWorldStage.refresh();
  await new Promise(r => setTimeout(r, 15));
  await advance(1);
  assert(drawnAccessoryRows.has(4), 'winter outdoor accessory row 4 rendered');
  const winterMailRect = mapCourtyardJson.props.find(p => p.prop_id === 'mailbox').season_frames.winter.frames_rects[0];
  assert(drawnPropRects.has(winterMailRect.join(',')), 'winter mailbox renders frame 0 when mailbox_unread is 0');
  // 冬季点击小雪人 (64, 352) -> pat_snowman
  canvas.dispatchEvent({ type: 'click', clientX: 80, clientY: 368 });
  await advance();
  assert(fetchCalls.some(c => c.url === '/api/admin/world/facility' && JSON.parse(c.body).action === 'pat_snowman'), 'pat_snowman called on winter snowman click');

  // 回 1F 客厅点击扭蛋机 (448, 224) -> spin_gacha + gacha sfx
  canvas.dispatchEvent({ type: 'click', clientX: 9 * 32 + 16, clientY: 3 * 32 + 16 });
  await advance();
  assert.equal(worldState.character.zone_id, 'room_home_01');
  drawnAccessoryRows.clear();
  await advance(1);
  assert(drawnAccessoryRows.has(5), 'winter indoor accessory row 5 rendered');
  canvas.dispatchEvent({ type: 'click', clientX: 460, clientY: 236 });
  const gachaDlg = findAll(doc.body, '.ws-dialog')[0];
  assert(gachaDlg && gachaDlg.open && gachaDlg.textContent.includes('扭蛋'), 'gacha modal opened');
  findAll(gachaDlg, 'button').find(b => b.textContent.includes('投币扭一颗')).click();
  await advance();
  assert(fetchCalls.some(c => c.url === '/api/admin/world/facility' && JSON.parse(c.body).action === 'spin_gacha'), 'spin_gacha facility called');
  assert(audioPlays.includes('/ui/world-sfx-gacha.wav'), 'gacha sfx played');

  // 测试夏季夜间萤火虫 + 室外草帽(row 1) + 睡觉跳过配饰叠层
  seasonPill.click();
  findAll(findAll(doc.body, '.ws-dialog')[0], '.ws-city-chip').find(b => b.textContent.includes('夏季')).click();
  await new Promise(r => setTimeout(r, 20));
  findAll(findAll(doc.body, '.ws-dialog')[0], 'button').find(b => b.textContent === '关闭').click();
  worldState = { ...worldState, lighting_phase: 'night', character: { ...worldState.character, zone_id: 'room_2f_01', pose: 'sleeping', tile: [3, 3] } };
  sandbox.TulpaWorldStage.refresh();
  await new Promise(r => setTimeout(r, 15));
  findAll(worldRoot, '.ws-zone-btn').find(b => b.textContent.includes('2F')).click();
  await new Promise(r => setTimeout(r, 25));
  drawnAccessoryRows.clear();
  await advance(1);
  assert.equal(drawnAccessoryRows.size, 0, 'sleeping pose hides accessories overlay');

  // 6区庄园无小镇/大战略HUD校验（室内视角隐藏田园摘要条）
  assert.equal(findAll(worldRoot, '.ws-zone-btn').length, 6, 'exactly 6 homestead zone tabs rendered');
  assert.equal(findAll(worldRoot, '.ws-town-pill').length, 0, 'town pill removed');
  assert.equal(findAll(worldRoot, '.ws-slg-bar').length, 0, 'SLG bar removed');
  assert.equal(findAll(worldRoot, '.ws-compass-btn').length, 0, 'grand-strategy compass buttons removed');
  const gardenBar = findAll(worldRoot, '.ws-garden-bar')[0];
  assert(gardenBar && gardenBar.hidden === true, 'homestead garden bar hidden in indoor rooms');

  // 后院 24 格农耕 (640x480)：免费翻地、发条洒水器动画、蜂箱/果树/工具棚/堆肥箱、一键收获回落种子
  findAll(worldRoot, '.ws-zone-btn').find(b => b.textContent.includes('后院')).click();
  await new Promise(r => setTimeout(r, 25));
  worldState = { ...worldState, character: { ...worldState.character, zone_id: 'backyard_01', tile: [18, 8], pose: 'idle_down' } };
  sandbox.TulpaWorldStage.refresh();
  await new Promise(r => setTimeout(r, 20));
  assert.equal(canvas.width, 640, 'backyard_01 canvas width is 640');
  assert.equal(canvas.height, 480, 'backyard_01 canvas height is 480');
  assert(gardenBar.hidden === false && gardenBar.textContent.includes('已开垦') && gardenBar.textContent.includes('洒水器'), 'garden bar renders backyard stats');
  const zoomBtn = findAll(worldRoot, '.ws-cam-btn')[0];
  assert(zoomBtn, 'zoom buttons mounted in stage controls');
  // 点击后院 slot_01 (224,192,32,32) -> 打开24格农田面板并测试洒水器/蜂箱/果树/种子补给/一键收获
  canvas.dispatchEvent({ type: 'click', clientX: 240, clientY: 208 });
  const backyardDlg = findAll(doc.body, '.ws-dialog')[0];
  assert(backyardDlg && backyardDlg.open && backyardDlg.textContent.includes('农耕园'), 'backyard plot modal opened');
  findAll(backyardDlg, 'button').find(b => b.textContent.includes('开启发条洒水器')).click();
  await new Promise(r => setTimeout(r, 20));
  assert(fetchCalls.some(c => c.url === '/api/admin/world/manor/backyard' && JSON.parse(c.body).action === 'toggle_sprinkler'), 'backyard toggle_sprinkler POST called');
  drawnPropRects.clear();
  await advance(1);
  const sprinklerFrames = mapBackyardJson.props.find(p => p.prop_id === 'clockwork_sprinkler').active_frames.map(r => r.join(','));
  assert(sprinklerFrames.some(r => drawnPropRects.has(r)), 'active clockwork_sprinkler draws active_frames animation rect');
  for (const [act, label] of [
    ['collect_honey', '木蜂箱取蜜'],
    ['shake_orchard', '摇晃四季果树'],
    ['restock_seeds', '木棚补充种子'],
    ['compost_boost', '堆肥施肥加速'],
    ['unlock_all_starter', '开垦全部空地'],
    ['harvest_all', '一键收获进地窖'],
  ]) {
    const b = findAll(backyardDlg, 'button').find(btn => btn.textContent.includes(label));
    assert(b && !b.disabled, `backyard button ${act} rendered and enabled`);
    b.click();
    await new Promise(r => setTimeout(r, 20));
    assert(fetchCalls.some(c => c.url === '/api/admin/world/manor/backyard' && JSON.parse(c.body).action === act), `backyard ${act} POST called`);
  }
  assert.equal(worldState.features.backyard.unlocked_count, 24, 'free unlock_all_starter unlocks all 24 plots');
  findAll(backyardDlg, 'button').find(b => b.textContent === '关闭').click();

  // 进入地下室 (512x384)：验证货架动态贴图、橡木桶发酵、原木货架扩容 (+100格) 与直接投喂星糖
  findAll(worldRoot, '.ws-zone-btn').find(b => b.textContent.includes('地下室')).click();
  await new Promise(r => setTimeout(r, 25));
  worldState = { ...worldState, character: { ...worldState.character, zone_id: 'basement_01', tile: [3, 2], pose: 'idle_down' } };
  sandbox.TulpaWorldStage.refresh();
  await new Promise(r => setTimeout(r, 20));
  assert.equal(canvas.width, 512, 'basement_01 canvas width is 512');
  assert.equal(canvas.height, 384, 'basement_01 canvas height is 384');
  assert(gardenBar.hidden === false && gardenBar.textContent.includes('地窖仓储') && gardenBar.textContent.includes('发酵桶'), 'garden bar renders cellar stats in basement_01');
  drawnPropRects.clear();
  await advance(1);
  assert(drawnPropRects.has('384,144,64,64'), 'basement crop_rack stage 2 draws dynamic rect 384,144,64,64');
  canvas.dispatchEvent({ type: 'click', clientX: 192, clientY: 280 });
  const basementDlg = findAll(doc.body, '.ws-dialog')[0];
  assert(basementDlg && basementDlg.open && basementDlg.textContent.includes('地窖'), 'basement modal opened');
  findAll(basementDlg, 'button').find(b => b.textContent.includes('陈年莓果酱')).click();
  await new Promise(r => setTimeout(r, 20));
  assert(fetchCalls.some(c => c.url === '/api/admin/world/manor/backyard' && JSON.parse(c.body).action === 'ferment_start'), 'basement ferment_start POST called');
  findAll(basementDlg, 'button').find(b => b.textContent.includes('加装原木货架扩容')).click();
  await new Promise(r => setTimeout(r, 20));
  assert(fetchCalls.some(c => c.url === '/api/admin/world/manor/backyard' && JSON.parse(c.body).action === 'upgrade_basement'), 'basement upgrade_basement POST called');
  assert.equal(worldState.features.basement.capacity, 300, 'basement capacity upgraded from 200 to 300');
  const bondBeforeTreat = worldState.stats.bond_exp;
  findAll(basementDlg, 'button').find(b => b.textContent.includes('端出 星星黄油曲奇')).click();
  await new Promise(r => setTimeout(r, 20));
  assert(fetchCalls.some(c => c.url === '/api/admin/world/manor/backyard' && JSON.parse(c.body).action === 'serve_treat'), 'basement serve_treat POST called');
  assert.equal(worldState.stats.bond_exp, bondBeforeTreat + 8, 'serve_treat feeds Xingtang directly and raises bond_exp');
  findAll(basementDlg, 'button').find(b => b.textContent === '关闭').click();

  // 前院南边暖木藤蔓院门改为庄园本地散步点，不触发任何小镇传送
  findAll(worldRoot, '.ws-zone-btn').find(b => b.textContent.includes('小庭院')).click();
  await new Promise(r => setTimeout(r, 25));
  worldState = { ...worldState, character: { ...worldState.character, zone_id: 'courtyard_01', tile: [9, 11], pose: 'idle_down' } };
  sandbox.TulpaWorldStage.refresh();
  await new Promise(r => setTimeout(r, 20));
  canvas.dispatchEvent({ type: 'click', clientX: 9 * 32 + 16, clientY: 13 * 32 + 16 });
  await advance();
  assert.equal(worldState.character.zone_id, 'courtyard_01', 'south_garden_gate stays inside homestead courtyard');

  // 切回总览页应停止小世界循环与显示；再切回小世界恢复显示
  sandbox.TulpaWorldStage.setShown(false);
  sandbox.TulpaWorldStage.setActive(false);
  assert(worldRoot.hidden === true, 'world root hidden when leaving 小世界 nav page');
  sandbox.TulpaWorldStage.setShown(true);
  sandbox.TulpaWorldStage.setActive(true);
  assert(worldRoot.hidden === false, 'world root visible again when returning to 小世界 nav page');

  // 模拟模式零请求校验（含 V2 便利贴、自主思考、天气切换与 V4 家园互动）
  const countBeforeMock = fetchCalls.length;
  sandbox.TulpaAdminHome.state.mock = true;
  const mock1fTab = findAll(worldRoot, '.ws-zone-btn').find(b => b.textContent.includes('1F'));
  mock1fTab.click();
  await new Promise(r => setTimeout(r, 20));
  const facBtn = findAll(worldRoot, 'button').find(b => b.textContent === '家园互动');
  facBtn.click();
  const mockCatBtn = findAll(worldRoot, '.ws-tray-item').find(b => b.textContent.includes('小团子'));
  mockCatBtn.click();
  patBtn.click();
  weatherPill.click();
  const mockWeatherDlg = findAll(doc.body, '.ws-dialog')[0];
  findAll(mockWeatherDlg, 'button').find(b => b.textContent === '立即刷新天气').click();
  findAll(mockWeatherDlg, 'button').find(b => b.textContent === '关闭').click();
  autoPill.click();
  const mockAutoDlg = findAll(doc.body, '.ws-dialog')[0];
  findAll(mockAutoDlg, 'button').find(b => b.textContent === '现在思考一次').click();
  findAll(mockAutoDlg, 'button').find(b => b.textContent === '关闭').click();
  findAll(worldRoot, 'button').find(b => b.textContent.includes('小纸条')).click();
  const mockNoteDlg = findAll(doc.body, '.ws-dialog')[0];
  findAll(mockNoteDlg, 'button').find(b => b.textContent === '关闭').click();
  findAll(worldRoot, '.ws-zone-btn').find(b => b.textContent.includes('后院')).click();
  await new Promise(r => setTimeout(r, 20));
  findAll(worldRoot, '.ws-garden-btn').find(b => b.textContent.includes('24格菜园')).click();
  const mockByDlg = findAll(doc.body, '.ws-dialog')[0];
  findAll(mockByDlg, 'button').find(b => b.textContent.includes('洒水器')).click();
  findAll(mockByDlg, 'button').find(b => b.textContent === '关闭').click();
  await new Promise(r => setTimeout(r, 20));
  assert.equal(fetchCalls.length, countBeforeMock, 'mock mode must fire zero HTTP requests');
  assert(findAll(worldRoot, '.ws-offline-tag')[0].textContent === '模拟预览', 'mock badge displayed');

  console.log(JSON.stringify({
    passed: true,
    drawOpsCount: drawOps.length,
    fetchCallsCount: fetchCalls.length,
    audioPlaysCount: audioPlays.length,
    checks: [
      'overview stage restored to portrait; 小世界 hosted in dedicated nav page',
      '6-zone navigation tabs and portals (1F/2F/rooftop/basement 512x384/courtyard 640x480/backyard 640x480)',
      'homestead garden bar, free backyard till, animated sprinkler, beehive/orchard/shed/compost & basement cellar',
      'winter mailbox frame 0 rendered even with mailbox_unread == 0; south_garden_gate stays inside courtyard',
      'V4 facilities: bookshelf pick_book, oven bake_start, cat NPC pet_cat + meow sfx, windchime, night windows',
      'HUD weather pill and modal city sync with animated window & skylight weather panes',
      'courtyard day and night layers, waxing and waning moon frames, and cloud cover during interactions',
      'daily intention wish bar and craving highlight',
      'BFS pathfinding and Canvas 2D frame rendering across homestead poses',
      'interact/feed/activity/portal/facility/backyard POST headers and SFX triggers',
      'notes modal unread badge, canvas click, mark read, and reply',
      'autonomy modal settings save and strict {force:true} tick',
      'SFX mute toggle persistence and silence enforcement',
      'notebook decor modal integration with /api/admin/life',
      'mock mode zero HTTP request guard (including weather, notes & homestead backyard)',
    ],
  }));
})().catch(err => {
  console.error(err);
  process.exitCode = 1;
});
