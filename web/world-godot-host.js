(() => {
  'use strict';
  const channel = 'fabula-godot-world';
  const activities = {
    read: ['bookshelf', 'reading', 'house_1f'],
    tea: ['tea_bar', 'drinking_tea', 'house_1f'],
    eat: ['tea_bar', 'eating_snack', 'house_1f'],
    pet: ['cat_cushion', 'petting_cat', 'house_1f'],
    bake: ['kitchen_oven', 'baking', 'house_1f'],
    sofa_rest: ['cozy_sofa', 'sitting_rest', 'house_1f'],
    baking_sideboard_browse: ['baking_sideboard', 'browsing_books', 'house_1f'],
    vanity_mirror: ['vanity_mirror', 'primp_mirror', 'house_2f'],
    stargaze: ['skylight', 'stargazing', 'house_2f'],
    front_yard_afternoon_tea: ['yard_tea_table', 'gazebo_tea', 'front_yard'],
    front_yard_mailbox: ['mailbox', 'reading_reply', 'front_yard'],
    orchard_harvest: ['orchard_trees', 'harvesting_crops', 'back_yard'],
    plant_orchard: ['orchard_trees', 'watering_plants', 'back_yard'],
    water_orchard: ['orchard_trees', 'watering_plants', 'back_yard'],
    uproot_orchard: ['orchard_trees', 'watering_plants', 'back_yard'],
    rain_barrel_water: ['rain_barrel', 'watering_plants', 'back_yard'],
  };
  const farmAnchors = {
    front_yard: ['strawberry_patch', 'front_yard'],
    back_yard: ['farm_patch_center', 'back_yard'],
  };
  const weatherToGodot = {
    sunny: 'sunny', clear: 'sunny', partly_cloudy: 'partly_cloudy',
    cloudy: 'cloudy', foggy: 'cloudy', rainy: 'rain', rain: 'rain',
    snowy: 'snow', snow: 'snow', stormy: 'storm', storm: 'storm',
  };
  const legacyZoneAlias = {
    room_home_01: 'house_1f',
    room_2f_01: 'house_2f',
    courtyard_01: 'front_yard',
    backyard_01: 'back_yard',
    rooftop_01: 'house_2f',
    basement_01: 'house_1f',
  };
  const poseToAction = {
    reading: 'read',
    browsing_books: 'read',
    listening_music: 'read',
    drinking_tea: 'tea',
    eating_snack: 'eat',
    baking: 'bake',
    gazebo_tea: 'front_yard_tea',
    petting_cat: 'pet',
    stargazing: 'stargaze',
    peeking_telescope: 'stargaze',
    sleeping: 'sleep',
    watering_plants: 'front_yard_garden_watch',
    sitting_rest: 'front_yard_tea',
  };
  const dishNames = {
    item_dish_strawberry_cookie: '草莓曲奇',
    item_dish_lavender_tea: '晚安薰衣草花茶',
    item_dish_tomato_soup: '暮光番茄浓汤',
    item_dish_carrot_cake: '脆甜胡萝卜小蛋糕',
    item_dish_pear_pie: '蜂蜜烤梨派',
    item_dish_plum_tart: '紫李果酱挞',
    item_dish_peach_tart: '蜜桃奶油塔',
    item_dish_cherry_pie: '樱桃果酱派',
    item_dish_orange_tea: '香橙蜂蜜茶',
  };
  const arrivals = {
    house_1f: ['front_yard', 'portal_house_door'],
    front_yard: ['house_1f', 'portal_front_door'],
    back_yard: ['house_1f', 'portal_back_door'],
    house_2f: ['front_yard', 'portal_stairs_up'],
  };
  const origin = location.origin;
  const KEEPALIVE_LIMIT_BYTES = 65536;
  const SAVE_WARN_BYTES = 50 * 1024;
  const AUTO_SAVE_INTERVAL_MS = 30000;
  const RESTART_WINDOW_MS = 30000;
  const MAX_AUTO_RESTARTS = 2;
  const LOAD_TIMEOUT_MS = 25000;
  const textEncoder = typeof TextEncoder !== 'undefined' ? new TextEncoder() : null;
  let root, frame, bond, vitality, hydration, satiety, coinsEl, weather, cravingEl, timelineBtn, timelineDrawer, asideBtn, status, timer, autoSaveTimer, loadTimeoutTimer, state, scope;
  let shown = false, active = false, visible = false, ready = false, probing = false;
  let polling = false, initializing = false, engineReady = false, lastPoll = 0, generation = 0, unloading = false;
  let actorScene = 'house_1f', writes = Promise.resolve();
  let latestRevision = 0, saveInFlight = false, inFlightBaseRev = null, pendingSave = null, saveSizeWarned = false;
  let lastIntentSeq = -1, lastEventId = 0, timelineOpen = false, timelineSeq = 0;
  let autoRestartTimestamps = [], restartBlocked = false;
  const flushedSyncEchoes = new Map();
  const sentCmdIds = new Set();
  const hiddenAllowedEvents = new Set([
    'world_command', 'command_cancel', 'activity_completed', 'actor_scene_changed', 'feed_request',
  ]);
  const flushForwardEvents = new Set([
    'world_command', 'command_cancel', 'activity_completed', 'actor_scene_changed', 'feed_request',
  ]);

  function echoKey(type, payload) {
    try { return type + ':' + JSON.stringify(payload); }
    catch { return ''; }
  }
  function markFlushedEcho(type, payload) {
    const key = echoKey(type, payload);
    if (!key) return;
    flushedSyncEchoes.set(key, (flushedSyncEchoes.get(key) || 0) + 1);
    if (flushedSyncEchoes.size > 256) flushedSyncEchoes.clear();
  }
  function consumeFlushedEcho(type, payload) {
    const key = echoKey(type, payload);
    if (!key) return false;
    const count = flushedSyncEchoes.get(key) || 0;
    if (count <= 0) return false;
    if (count === 1) flushedSyncEchoes.delete(key);
    else flushedSyncEchoes.set(key, count - 1);
    return true;
  }
  function rememberCmdId(cmdId) {
    if (!cmdId) return true;
    if (sentCmdIds.has(cmdId)) return false;
    sentCmdIds.add(cmdId);
    if (sentCmdIds.size > 512) {
      const oldest = sentCmdIds.values().next().value;
      if (oldest !== undefined) sentCmdIds.delete(oldest);
    }
    return true;
  }

  const obj = v => v && typeof v === 'object' && !Array.isArray(v);
  const worldGroup = () => String(window.TulpaAdminHome?.state?.daily?.intent?.reply_groups?.[0] || '');
  const mock = () => Boolean(window.TulpaAdminHome?.state?.mock);
  const normZone = z => legacyZoneAlias[z] || String(z || '');
  const isPortalChatter = text => typeof text === 'string' && /^(来到星糖|来到后院)/.test(text.trim());
  const isSleepBubble = (text, charState) => {
    const pose = charState?.override_pose || charState?.pose || '';
    if (pose === 'sleeping' || charState?.expression === '安睡') return true;
    return typeof text === 'string' && /(正在做.*梦|呼…….*休息中)/.test(text);
  };
  const eventStorageKey = sc => 'fabula_world_last_event_id:' + (sc || 'default');
  const pendingSaveStorageKey = sc => 'fabula_world_pending_save:' + (sc || 'default');
  function byteLength(text) {
    if (textEncoder) return textEncoder.encode(text).length;
    return new Blob([text]).size;
  }
  function stashUnloadSave(sc, record) {
    if (!sc || !record) return;
    try { localStorage.setItem(pendingSaveStorageKey(sc), JSON.stringify(record)); }
    catch {}
  }
  function loadUnloadSave(sc) {
    if (!sc) return null;
    try {
      const raw = localStorage.getItem(pendingSaveStorageKey(sc));
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      return obj(parsed) && obj(parsed.data) ? parsed : null;
    } catch { return null; }
  }
  function clearUnloadSave(sc) {
    if (!sc) return;
    try { localStorage.removeItem(pendingSaveStorageKey(sc)); } catch {}
  }
  function clearLoadTimeout() {
    if (loadTimeoutTimer != null) {
      clearTimeout(loadTimeoutTimer);
      loadTimeoutTimer = null;
    }
  }
  function formatTimelineTime(raw) {
    if (raw == null || raw === '') return '--:--';
    let dt = null;
    if (typeof raw === 'number' && Number.isFinite(raw)) {
      dt = new Date(raw > 1e12 ? raw : raw * 1000);
    } else if (typeof raw === 'string') {
      const trimmed = raw.trim();
      if (!trimmed) return '--:--';
      if (/^\d+(\.\d+)?$/.test(trimmed)) {
        const num = Number(trimmed);
        dt = new Date(num > 1e12 ? num : num * 1000);
      } else {
        dt = new Date(trimmed);
      }
    }
    if (!dt || Number.isNaN(dt.getTime())) return '--:--';
    return dt.toTimeString().slice(0, 5);
  }
  function loadLastEventId(sc) {
    try { return Math.max(0, Number(localStorage.getItem(eventStorageKey(sc))) || 0); }
    catch { return 0; }
  }
  function saveLastEventId(sc, id) {
    lastEventId = Math.max(lastEventId, Number(id) || 0);
    try { localStorage.setItem(eventStorageKey(sc), String(lastEventId)); } catch {}
  }

  function el(tag, text, cls) {
    const n = document.createElement(tag);
    if (text != null) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  }
  function tell(text, opts = null) {
    if (!status) return;
    status.textContent = '';
    if (!text) {
      status.hidden = true;
      return;
    }
    status.append(el('span', text));
    if (opts?.retry) {
      const btn = el('button', '重新加载小世界', 'gw-tl-btn');
      btn.type = 'button';
      btn.style.marginLeft = '0.75rem';
      btn.onclick = () => restart('manual');
      status.append(btn);
    }
    status.hidden = false;
  }
  async function api(path, method = 'GET', data, keepalive = false, extraHeaders = null) {
    if (mock()) throw Error('请关闭模拟模式以进入角色的小世界。');
    const headers = { 'x-tulpa-ui': '1' };
    if (data !== undefined) headers['Content-Type'] = 'application/json';
    if (scope) headers['x-fabula-world-scope'] = scope;
    if (extraHeaders && obj(extraHeaders)) Object.assign(headers, extraHeaders);
    const body = data === undefined ? undefined : JSON.stringify(data);
    const bodySize = body === undefined ? 0 : byteLength(body);
    const useKeepalive = Boolean(keepalive && body !== undefined && bodySize < KEEPALIVE_LIMIT_BYTES);
    const fetchOpts = { method, headers, body, cache: 'no-store', keepalive: useKeepalive };
    if (!unloading) fetchOpts.signal = AbortSignal.timeout(20000);
    const res = await fetch('/api/admin/world/' + path, fetchOpts);
    const rawText = await res.text();
    let result = {};
    if (rawText) {
      try { result = JSON.parse(rawText); }
      catch { result = { detail: rawText.slice(0, 200) }; }
    }
    if (!res.ok) throw Object.assign(Error(result.detail || '小世界请求失败（' + res.status + '）'), { result });
    return result;
  }
  const readState = () => api('state?group=' + encodeURIComponent(worldGroup()));
  function send(type, payload) {
    frame?.contentWindow?.postMessage({ channel, v: 1, type, payload }, origin);
  }
  function normalizeWeatherCondition(raw) {
    const key = String(raw || '').trim().toLowerCase();
    return weatherToGodot[key] || key;
  }
  function resolveCravingName(s) {
    const cid = String(s?.autonomy?.state?.craving_item || '');
    if (!cid) return '';
    if (dishNames[cid]) return dishNames[cid];
    const catalog = Array.isArray(s?.items_catalog) ? s.items_catalog : [];
    const hit = catalog.find(item => item?.item_id === cid);
    return hit?.name ? String(hit.name) : '';
  }
  function enrichForGodot(s) {
    const cname = resolveCravingName(s);
    if (cname && obj(s?.autonomy?.state)) {
      s.autonomy = { ...s.autonomy, state: { ...s.autonomy.state, craving_name: cname } };
    }
    if (obj(s?.weather)) {
      const rawCond = String(s.weather.raw_condition || s.weather.condition || '');
      const normCond = normalizeWeatherCondition(rawCond);
      s.weather = { ...s.weather, raw_condition: rawCond, condition: normCond };
    }
    if (obj(s?.character)) {
      s.character = { ...s.character, zone_id: normZone(s.character.zone_id) };
    }
    return cname;
  }
  async function replayMissedEvents(gen) {
    try {
      const res = await api('events?after=' + encodeURIComponent(String(lastEventId)) + '&limit=50');
      if (gen !== generation || !ready) return;
      const items = Array.isArray(res?.events) ? res.events : [];
      if (items.length > 0) {
        send('world_events', { events: items });
        saveLastEventId(scope, res.last_event_id || items[items.length - 1].id);
      } else if (res?.last_event_id) {
        saveLastEventId(scope, res.last_event_id);
      }
    } catch {}
  }
  function update(s, explicitLine = '', initial = false, local = false) {
    if (!s || (state && s.server_time < state.server_time)) return;
    if (s.godot_scope && scope && scope !== s.godot_scope) { restart('scope_mismatch'); return; }
    const previous = state;
    state = { ...state, ...s };
    const cravingName = enrichForGodot(state);
    const stats = state.stats || {};
    bond.textContent = '羁绊 Lv.' + (stats.bond_level ?? 1);
    bond.title = (stats.bond_exp ?? 0) + ' 羁绊经验';
    const energyScore = stats.energy_score != null ? Math.round(stats.energy_score) : Math.round((stats.energy ?? 0.6) * 100);
    vitality.textContent = '活力 ' + energyScore;
    vitality.title = '当前心情：' + (stats.mood_primary || '平静');
    hydration.textContent = '茶水 ' + Math.round(stats.hydration ?? 80);
    satiety.textContent = '点心 ' + Math.round(stats.satiety ?? 80);
    if (coinsEl) {
      const coins = state.wallet?.star_coins ?? 0;
      const q = state.gift_quota;
      coinsEl.textContent = '星币 ' + coins;
      coinsEl.title = q ? `今日群聊礼物额度：${q.used}/${q.limit}` : '小镇星币余额';
    }
    weather.textContent = state.weather?.condition_label || '天气待同步';
    if (cravingEl) {
      cravingEl.textContent = cravingName ? ('想吃：' + cravingName) : '';
      cravingEl.hidden = !cravingName;
    }
    const c = state.character || {}, old = previous?.character || {};
    const seq = Number(c.intent_seq) || 0;
    if (initial) {
      lastIntentSeq = seq;
      return;
    }
    send('state_sync', { state, line: isPortalChatter(explicitLine) ? '' : explicitLine });
    const pose = c.override_pose || c.pose;
    const mappedScene = normZone(c.zone_id);
    const mappedAction = state.current_activity?.godot_action || poseToAction[pose] || '';
    const rawBubble = c.thought_bubble && !isPortalChatter(c.thought_bubble) ? c.thought_bubble : '';
    // Stage 0.2: ONLY dispatch autonomy_intent when backend intent_seq advances!
    const intentAdvanced = !local && seq > lastIntentSeq;
    if (seq > lastIntentSeq) lastIntentSeq = seq;
    if (intentAdvanced && (mappedScene || mappedAction)) {
      send('autonomy_intent', {
        intent_seq: seq,
        scene: mappedScene,
        action: mappedAction,
        anchor_id: c.anchor_id || '',
        activity: state.current_activity || {},
        thought: rawBubble && rawBubble !== old.thought_bubble ? rawBubble : '',
      });
    }
    if (stats.mood_primary !== previous?.stats?.mood_primary) {
      send('mood', { mood: stats.mood_primary });
    }
    const last = previous?.recent_logs?.[0]?.id || 0;
    const event = (s.recent_logs || []).find(e => e.id > last && ['feed', 'interact'].includes(e.action_type));
    const candidateLine = explicitLine || (rawBubble && rawBubble !== old.thought_bubble ? rawBubble : event?.summary);
    if (candidateLine && !isPortalChatter(candidateLine)) {
      send('say', { text: candidateLine, pose: pose || '', scene: mappedScene });
    }
    if (timelineOpen) void refreshTimeline();
  }
  async function init() {
    if (initializing || ready || !frame) return;
    const gen = generation;
    initializing = true;
    try {
      let [s, saveData] = await Promise.all([readState(), api('godot-save')]);
      if (gen !== generation) return;
      if (s.godot_scope !== saveData.scope) { restart('scope_mismatch'); return; }
      scope = saveData.scope;
      latestRevision = Number(saveData.revision) || 0;
      const recovered = loadUnloadSave(scope);
      if (recovered) {
        if (Number(recovered.base_revision) === latestRevision) {
          try {
            const ack = await api('godot-save', 'PUT', {
              schema_version: '1.0',
              base_revision: latestRevision,
              data: recovered.data,
            }, false);
            if (gen !== generation) return;
            latestRevision = Math.max(latestRevision, Number(ack.revision) || latestRevision);
            saveData = { ...saveData, revision: latestRevision, data: recovered.data };
            clearUnloadSave(scope);
          } catch (recoverErr) {
            if (gen !== generation) return;
            if (recoverErr.result?.latest) {
              saveData = recoverErr.result.latest;
              latestRevision = Number(saveData.revision) || latestRevision;
              clearUnloadSave(scope);
            }
          }
        } else {
          clearUnloadSave(scope);
        }
      }
      lastEventId = loadLastEventId(scope);
      actorScene = normZone(s.character?.zone_id || saveData.data?.xingtang_scene || saveData.data?.current_scene || actorScene);
      const savedActivity = String(saveData.data?.xingtang?.activity || '');
      const savedSleeping = actorScene === 'house_2f' && savedActivity === 'house_2f_sleep';
      update(s, '', true);
      ready = true;
      lastPoll = Date.now();
      send('init_session', { state, save: saveData, active: visible });
      await replayMissedEvents(gen);
      if (gen !== generation) return;
      send('visibility_changed', { active: visible });
      if (state.stats?.mood_primary) send('mood', { mood: state.stats.mood_primary });
      const ch = state.character || {};
      const currentPose = ch.override_pose || ch.pose || '';
      const openingBubble = ch.thought_bubble && !isPortalChatter(ch.thought_bubble) ? ch.thought_bubble : '';
      if (openingBubble && (savedSleeping || !isSleepBubble(openingBubble, ch))) {
        send('say', { text: openingBubble, pose: currentPose, scene: normZone(ch.zone_id) });
      }
      tell('');
    } catch (err) { if (gen === generation) tell(err.message); }
    finally { if (gen === generation) initializing = false; }
  }
  async function poll(force = false) {
    if (!visible || restartBlocked) return;
    if (mock()) { tell('请关闭模拟模式以进入角色的小世界。'); return; }
    if (!frame) { await probe(); return; }
    if (!ready) { if (engineReady) await init(); return; }
    if (polling || (!force && Date.now() - lastPoll < 7900)) return;
    const gen = generation;
    polling = true;
    lastPoll = Date.now();
    try {
      await writes.catch(() => {});
      if (gen !== generation || !visible) return;
      const s = await readState();
      if (gen === generation && visible) {
        update(s);
        if ((Number(s.last_event_id) || 0) > lastEventId) {
          await replayMissedEvents(gen);
        }
      }
    } catch (err) { if (gen === generation) tell(err.message); }
    finally { if (gen === generation) polling = false; }
  }
  function lifecycle() {
    if (!root) return;
    root.hidden = !shown;
    if (mock() && frame) restart('mock_mode');
    const next = shown && active && !document.hidden;
    if (visible === next) return;
    const wasVisible = visible;
    visible = next;
    if (wasVisible && !visible) flush(false);
    send('visibility_changed', { active: visible });
    clearInterval(timer);
    clearInterval(autoSaveTimer);
    if (visible) {
      if (!restartBlocked) void poll(true);
      timer = setInterval(() => void poll(), 8000);
      autoSaveTimer = setInterval(() => {
        if (visible && ready && !unloading && !saveInFlight) flush(false);
      }, AUTO_SAVE_INTERVAL_MS);
    }
  }
  function restart(reason = 'auto') {
    const isManual = reason === 'manual';
    const isTeardown = reason === 'destroy' || reason === 'mock_mode';
    if (isManual) {
      autoRestartTimestamps = [];
      restartBlocked = false;
    } else if (!isTeardown) {
      const now = Date.now();
      autoRestartTimestamps = autoRestartTimestamps.filter(ts => now - ts < RESTART_WINDOW_MS);
      if (autoRestartTimestamps.length >= MAX_AUTO_RESTARTS) {
        restartBlocked = true;
        ++generation;
        ++timelineSeq;
        clearLoadTimeout();
        clearInterval(autoSaveTimer);
        frame?.remove(); frame = null; state = null; scope = null;
        ready = probing = initializing = polling = engineReady = false;
        latestRevision = 0; saveInFlight = false; inFlightBaseRev = null; pendingSave = null; saveSizeWarned = false;
        lastIntentSeq = -1;
        flushedSyncEchoes.clear();
        sentCmdIds.clear();
        tell('检测到小世界档案作用域连续不一致，已暂停自动重载以防资源耗尽。请确认角色状态后手动重试。', { retry: true });
        return false;
      }
      autoRestartTimestamps.push(now);
    }
    ++generation;
    ++timelineSeq;
    clearLoadTimeout();
    frame?.remove(); frame = null; state = null; scope = null;
    ready = probing = initializing = polling = engineReady = false;
    latestRevision = 0; saveInFlight = false; inFlightBaseRev = null; pendingSave = null; saveSizeWarned = false;
    lastIntentSeq = -1;
    flushedSyncEchoes.clear();
    sentCmdIds.clear();
    if (visible && !isTeardown && !restartBlocked) void probe();
    return true;
  }
  async function probe() {
    if (probing || frame || !root || restartBlocked) return;
    const gen = generation;
    probing = true;
    try {
      const info = await api('godot-runtime');
      if (gen !== generation) return;
      if (!info.available) {
        tell('尚未检测到 Godot 导出文件 Fabula/web/world-godot/index.html 或配套运行文件。请运行 Godot/tools/export_to_fabula.ps1。');
        return;
      }
      if (!window.crossOriginIsolated) {
        tell('当前页面未启用跨源隔离，星糖小世界无法启动。请从 Fabula 桌面端重新打开。');
        return;
      }
      frame = el('iframe');
      frame.id = 'godot-world-frame'; frame.title = '星糖小世界'; frame.allow = 'autoplay';
      const hostParams = new URLSearchParams(location.search);
      const devParams = new URLSearchParams();
      for (const k of ['dev', 'qa', 'debug']) {
        if (hostParams.get(k) === '1') devParams.set(k, '1');
      }
      const q = devParams.toString();
      frame.addEventListener('error', () => {
        if (gen !== generation) return;
        clearLoadTimeout();
        tell('星糖小世界页面加载失败，请检查本地资源文件是否完整。', { retry: true });
      });
      frame.src = q ? (info.entry_url + (info.entry_url.includes('?') ? '&' : '?') + q) : info.entry_url;
      root.append(frame);
      tell('正在加载星糖小世界…');
      clearLoadTimeout();
      loadTimeoutTimer = setTimeout(() => {
        loadTimeoutTimer = null;
        if (gen !== generation || engineReady || ready || !frame) return;
        tell(
          '星糖小世界加载超过 25 秒仍未完成握手（约 140 MB 游戏包）。请检查硬件加速/WebGL 是否开启或稍后重试。',
          { retry: true }
        );
      }, LOAD_TIMEOUT_MS);
    } catch (err) { if (gen === generation) tell(err.message, { retry: true }); }
    finally { if (gen === generation) probing = false; }
  }
  function enqueueSave(p, gen, immediate = false) {
    if (!immediate && saveInFlight) {
      pendingSave = { payload: p, gen };
      return;
    }
    void save(p, gen, immediate);
  }
  async function save(p, gen, immediate = false) {
    const useSupersede = immediate && saveInFlight && inFlightBaseRev != null;
    const baseRevision = useSupersede ? inFlightBaseRev : Math.max(Number(p.base_revision) || 0, latestRevision);
    const extraHeaders = useSupersede ? { 'x-fabula-supersede-revision': String(inFlightBaseRev) } : null;
    const savePayload = {
      schema_version: '1.0',
      base_revision: baseRevision,
      data: p.data,
    };
    const saveBytes = byteLength(JSON.stringify(savePayload));
    const currentScope = scope;
    if (saveBytes >= SAVE_WARN_BYTES) {
      if (!saveSizeWarned && !unloading) {
        saveSizeWarned = true;
        tell(`当前小世界存档约 ${(saveBytes / 1024).toFixed(1)} KB（接近 64 KB 关窗保活上限），已启用定时自动落盘与关窗本地防丢兜底。`);
      }
    } else if (saveBytes < SAVE_WARN_BYTES * 0.9) {
      saveSizeWarned = false;
    }
    if ((unloading || immediate) && saveBytes >= KEEPALIVE_LIMIT_BYTES && currentScope) {
      stashUnloadSave(currentScope, {
        scope: currentScope,
        base_revision: baseRevision,
        data: p.data,
        saved_at: Date.now(),
      });
    }
    if (!immediate) {
      saveInFlight = true;
      inFlightBaseRev = baseRevision;
    }
    try {
      const ack = await api('godot-save', 'PUT', savePayload, true, extraHeaders);
      clearUnloadSave(currentScope);
      if (gen === generation) {
        latestRevision = Math.max(latestRevision, Number(ack.revision) || 0);
        const ackPayload = p.save_seq != null ? { ...ack, save_seq: p.save_seq } : ack;
        send('save_ack', ackPayload);
      }
    } catch (err) {
      if (gen !== generation) return;
      if (err.result?.error_code === 'save_scope_changed') { clearUnloadSave(currentScope); restart('scope_changed'); return; }
      if (err.result?.latest) {
        clearUnloadSave(currentScope);
        const latest = err.result.latest;
        latestRevision = Number(latest.revision) || 0;
        send('save_loaded', latest);
        return;
      }
      send('save_failed', {});
      tell('存档未同步。' + err.message);
    } finally {
      if (!immediate) {
        saveInFlight = false;
        inFlightBaseRev = null;
        if (pendingSave && pendingSave.gen === generation && !unloading) {
          const next = pendingSave;
          pendingSave = null;
          void save(next.payload, next.gen, false);
        }
      }
    }
  }
  async function action(type, p, gen, keepalive = false) {
    if (gen !== generation || !ready) return;
    const group_id = worldGroup();
    let res;
    if (type === 'world_command' && typeof p.verb === 'string') {
      const cmdId = typeof p.cmd_id === 'string' ? p.cmd_id : '';
      if (!rememberCmdId(cmdId)) return;
      try {
        res = await api('command', 'POST', {
          cmd_id: cmdId,
          verb: p.verb,
          target: obj(p.target) ? p.target : {},
          source: p.source || 'guide',
          group_id,
        }, true);
        if (gen === generation && !unloading) {
          send('command_result', {
            cmd_id: res.command?.cmd_id || cmdId,
            status: res.status,
            reason: res.reason || '',
            line: res.line || '',
            result: res.result || {},
            state: res.state,
          });
          if (res.state) update(res.state, res.line || '', false, true);
        }
      } catch (err) {
        if (cmdId) sentCmdIds.delete(cmdId);
        if (gen === generation && !unloading) {
          send('command_result', {
            cmd_id: cmdId,
            status: 'error',
            reason: err.result?.error_code || 'command_failed',
            line: err.message,
          });
        }
      }
      return;
    } else if (type === 'command_cancel' && typeof p.cmd_id === 'string') {
      await api('command/' + encodeURIComponent(p.cmd_id), 'DELETE');
      if (!unloading) void poll(true);
      return;
    } else if (type === 'snapshot_image' && typeof p.image_b64 === 'string') {
      await api('snapshot-image', 'POST', {
        image_b64: p.image_b64,
        mime_type: p.mime_type || 'image/png',
        zone_id: normZone(p.zone_id || actorScene),
        caption: p.caption || '',
      });
      return;
    } else if (type === 'player_petted') {
      res = await api('interact', 'POST', { part: 'head', local_only: true, group_id });
    } else if (type === 'feed_request' && typeof p.item_id === 'string') {
      res = await api('feed', 'POST', { item_id: p.item_id, group_id, feed_source: p.feed_source || 'web' }, keepalive);
    } else if (type === 'activity_completed' && (p.action === 'water' || p.action === 'harvest')) {
      const keyScene = typeof p.cell_key === 'string' && p.cell_key.includes(':') ? p.cell_key.split(':')[0] : '';
      const execScene = Object.hasOwn(farmAnchors, p.scene) ? p.scene
        : (Object.hasOwn(farmAnchors, keyScene) ? keyScene
          : (Object.hasOwn(farmAnchors, actorScene) ? actorScene : 'front_yard'));
      const [anchor_id, zone_id] = farmAnchors[execScene];
      const pose = p.action === 'harvest' ? 'harvesting_crops' : 'watering_plants';
      let detail = '';
      if (p.action === 'harvest' && p.crop_name) {
        const amt = Number(p.amount) || 0;
        detail = amt > 0 ? `${p.crop_name} ×${amt}` : String(p.crop_name);
      }
      actorScene = execScene;
      res = await api('activity', 'POST', {
        anchor_id, pose, zone_id, duration_sec: 45, group_id,
        ...(detail ? { detail } : {}),
      }, true);
    } else if (type === 'activity_completed' && Object.hasOwn(activities, p.action)) {
      const [anchor_id, pose, zone_id] = activities[p.action];
      res = await api('activity', 'POST', { anchor_id, pose, zone_id, duration_sec: 45, group_id }, true);
    } else if (type === 'actor_scene_changed') {
      const to = normZone(p.scene || p.current_scene);
      if (!Object.hasOwn(arrivals, to)) return;
      const [entrance, portal_id] = arrivals[to];
      res = await api('portal', 'POST', { portal_id, from_zone: entrance, group_id }, keepalive);
      if (res.moved) actorScene = to;
      if (res && gen === generation && !unloading) update(res.state, '', false, true);
      return;
    } else if (type === 'scene_changed') {
      return;
    }
    if (res && gen === generation && !unloading) update(res.state, res.interaction?.line || res.line || '', false, true);
  }
  function receive(e) {
    const m = e.data;
    if (!frame || e.source !== frame.contentWindow || e.origin !== origin || !obj(m) ||
        m.channel !== channel || m.v !== 1 || !obj(m.payload) || mock()) return;
    if (m.type === 'world_ready') {
      clearLoadTimeout();
      if (m.payload.scene) actorScene = normZone(m.payload.scene);
      engineReady = true; void init(); return;
    }
    if (m.type === 'world_load_error') {
      clearLoadTimeout();
      tell('星糖小世界引擎启动失败：' + String(m.payload.message || '请检查硬件加速/WebGL 设置。'), { retry: true });
      return;
    }
    if (!ready) return;
    if (consumeFlushedEcho(m.type, m.payload)) return;
    const gen = generation;
    if (m.type === 'save_request') { enqueueSave(m.payload, gen, false); return; }
    if (!visible && !hiddenAllowedEvents.has(m.type)) return;
    writes = writes.then(() => action(m.type, m.payload, gen, false)).catch(err => { if (gen === generation) tell(err.message); });
  }
  async function refreshTimeline() {
    if (!timelineDrawer || !timelineOpen) return;
    const seq = ++timelineSeq;
    try {
      const data = await api('timeline?limit=40');
      if (seq !== timelineSeq || !timelineOpen || !timelineDrawer) return;
      timelineDrawer.textContent = '';
      const head = el('div', null, 'gw-tl-head');
      head.append(el('strong', '星糖今日时间线'));
      const closeBtn = el('button', '×', 'gw-tl-close');
      closeBtn.type = 'button';
      closeBtn.onclick = () => { timelineOpen = false; timelineDrawer.hidden = true; };
      head.append(closeBtn);
      timelineDrawer.append(head);

      const list = el('ul', null, 'gw-tl-list');
      const items = Array.isArray(data.items) ? data.items : [];
      if (!items.length) {
        list.append(el('li', '今天还没有新的时间线记录。', 'gw-tl-empty'));
      } else {
        for (const item of items) {
          const hhmm = formatTimelineTime(item.created_at);
          const li = el('li', null, 'gw-tl-item');
          li.append(el('span', hhmm, 'gw-tl-time'), el('span', item.category || '', 'gw-tl-cat'), el('span', item.title || '', 'gw-tl-title'));
          list.append(li);
        }
      }
      timelineDrawer.append(list);
    } catch (err) {
      if (seq !== timelineSeq || !timelineOpen || !timelineDrawer) return;
      timelineDrawer.textContent = '时间线加载失败：' + err.message;
    }
  }
  function syncAsideButton() {
    if (!asideBtn) return;
    const footToggle = document.getElementById('ah-aside-toggle');
    const expanded = footToggle?.getAttribute('aria-expanded') === 'true';
    asideBtn.setAttribute('aria-expanded', String(expanded));
    asideBtn.textContent = expanded ? '收起用量摘要' : '展开用量摘要';
  }
  function mount(container) {
    if (root) { syncAsideButton(); return; }
    root = el('section', null, 'gw-root'); root.hidden = !shown;
    const top = el('div', null, 'gw-bar');
    bond = el('span', '羁绊 —');
    vitality = el('span', '活力 —');
    hydration = el('span', '茶水 —');
    satiety = el('span', '点心 —');
    coinsEl = el('span', '星币 —', 'gw-coins');
    weather = el('span', '天气 —');
    cravingEl = el('span', '', 'gw-craving'); cravingEl.hidden = true;
    timelineBtn = el('button', '今日时间线', 'gw-tl-btn');
    timelineBtn.type = 'button';
    timelineBtn.onclick = () => {
      timelineOpen = !timelineOpen;
      if (timelineDrawer) timelineDrawer.hidden = !timelineOpen;
      if (timelineOpen) void refreshTimeline();
    };
    asideBtn = el('button', '展开用量摘要', 'gw-aside-btn');
    asideBtn.type = 'button';
    asideBtn.onclick = () => {
      document.getElementById('ah-aside-toggle')?.click();
      syncAsideButton();
    };
    top.append(bond, vitality, hydration, satiety, coinsEl, weather, cravingEl, timelineBtn, asideBtn);
    status = el('p', null, 'gw-status'); status.hidden = true; status.setAttribute('role', 'status');
    timelineDrawer = el('aside', null, 'gw-tl-drawer');
    timelineDrawer.hidden = true;
    root.append(top, status, timelineDrawer);
    const main = document.getElementById('ah-main');
    if (main) main.after(root); else container.append(root);
    syncAsideButton();
    lifecycle();
  }
  function flush(immediate = true) {
    if (!ready || !frame || mock()) return;
    const win = frame.contentWindow;
    if (!win) return;
    const gen = generation;
    const onFlushEvent = e => {
      const evType = e.detail?.event_type;
      const payload = e.detail?.payload;
      if (typeof evType !== 'string' || !obj(payload)) return;
      if (evType === 'save_request') {
        markFlushedEcho(evType, payload);
        enqueueSave(payload, gen, immediate);
      } else if (flushForwardEvents.has(evType)) {
        markFlushedEcho(evType, payload);
        if (immediate) {
          void action(evType, payload, gen, true).catch(() => {});
        } else {
          writes = writes.then(() => action(evType, payload, gen, true)).catch(err => { if (gen === generation) tell(err.message); });
        }
      }
    };
    win.addEventListener('fabula-world-event', onFlushEvent);
    try { win.on_fabula_event?.('flush_save', {}); }
    finally { win.removeEventListener('fabula-world-event', onFlushEvent); }
  }
  window.addEventListener('beforeunload', () => { flush(true); });
  window.addEventListener('pagehide', () => { unloading = true; flush(true); });
  window.addEventListener('pageshow', () => { unloading = false; });
  window.addEventListener('focus', () => { unloading = false; });
  window.addEventListener('message', e => { if (!unloading) receive(e); });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) unloading = false;
    lifecycle();
  });
  window.TulpaWorldStage = {
    mount,
    syncAsideButton,
    setShown(v) { shown = !!v; lifecycle(); syncAsideButton(); },
    setActive(v) { active = !!v; lifecycle(); },
    refresh() { lifecycle(); syncAsideButton(); return poll(); },
    worldGroup,
    destroy() {
      flush(true); visible = shown = active = false;
      clearInterval(timer); clearInterval(autoSaveTimer); clearLoadTimeout();
      restart('destroy'); root?.remove(); root = null;
    },
  };
})();
