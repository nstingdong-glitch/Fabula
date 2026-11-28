'use strict';
/* 形态掷骰：按人格卡与受众分别保存设置；支持 15 种内置与高自由度自定义组合形态。 */
(() => {
  const el = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (text !== undefined && text !== null) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  };

  const AUDIENCES = [
    { id: 'admin', label: '管理者', note: '群聊 + 管理员私聊' },
    { id: 'others', label: '其他群友', note: '群聊；非管理员私聊保持核心语气' },
  ];

  const PALETTE = [
    '#bd552f', '#3b7fc4', '#2e9e5b', '#a855b7', '#d97706',
    '#db2777', '#0d9488', '#6366f1', '#65a30d', '#dc2626',
    '#0284c7', '#9333ea', '#ca8a04', '#475569',
  ];

  let host = null;
  const ui = {
    data: null,
    selectedPersonaId: '',
    activeAudience: 'admin',
    draftWeights: { admin: {}, others: {} },
    dirtyWeights: { admin: false, others: false },
    rollPreview: '',
    statusNote: '',
    workshopOpen: false,
    editingCustomId: null,
    customDraft: emptyCustomDraft(),
  };

  function emptyCustomDraft() {
    return {
      label: '',
      hint: '',
      prompt: '',
      admin_label: '',
      admin_hint: '',
      admin_prompt: '',
      adminOpen: false,
      enabled: true,
      traits: { tone: [], rhythm: [], posture: [], warmth: [], based_on: '' },
    };
  }

  async function api(path = '', method = 'GET', body) {
    const write = method !== 'GET';
    const r = await fetch('/api/admin/persona-form' + path, {
      method,
      cache: 'no-store',
      headers: write
        ? { 'Content-Type': 'application/json', 'x-tulpa-ui': '1' }
        : { 'Accept': 'application/json' },
      body: write && body !== undefined ? JSON.stringify(body) : undefined,
      signal: AbortSignal.timeout(20000),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      throw new Error(typeof data.detail === 'string' ? data.detail : '请求未完成（HTTP ' + r.status + '）');
    }
    return data;
  }

  function querySuffix(pid) {
    return pid ? '?persona_id=' + encodeURIComponent(pid) : '';
  }

  function activeCatalog(data) {
    return (data && Array.isArray(data.catalog)) ? data.catalog : [];
  }

  function enabledForms(data) {
    return activeCatalog(data).filter(item => item.enabled !== false);
  }

  function syncDraftFromData(data, { preserveDirty = false } = {}) {
    const prevPersona = ui.selectedPersonaId;
    ui.data = data;
    if (data.persona_id) ui.selectedPersonaId = data.persona_id;
    const samePersona = prevPersona && prevPersona === ui.selectedPersonaId;
    const forms = enabledForms(data);
    for (const aud of AUDIENCES) {
      const serverRaw = (data.weights_raw && data.weights_raw[aud.id]) || {};
      const keep = preserveDirty && samePersona && ui.dirtyWeights[aud.id];
      const existing = ui.draftWeights[aud.id] || {};
      const next = {};
      for (const item of forms) {
        const rawVal = keep && Object.prototype.hasOwnProperty.call(existing, item.id)
          ? existing[item.id]
          : serverRaw[item.id];
        const val = Number(rawVal);
        next[item.id] = Number.isFinite(val) && val >= 0 ? val : 0;
      }
      ui.draftWeights[aud.id] = next;
      if (!keep) ui.dirtyWeights[aud.id] = false;
    }
  }

  function computeProbs(weightsMap, forms) {
    let total = 0;
    let enabledCount = 0;
    for (const item of forms) {
      const w = Number(weightsMap[item.id] || 0);
      if (Number.isFinite(w) && w > 0) {
        total += w;
        enabledCount += 1;
      }
    }
    const probs = {};
    for (const item of forms) {
      const w = Number(weightsMap[item.id] || 0);
      probs[item.id] = (total > 0 && Number.isFinite(w) && w > 0) ? (w / total) * 100 : 0;
    }
    return { total, enabledCount, probs };
  }

  function formatPct(pct) {
    if (!pct || pct <= 0) return '0%';
    const rounded = Math.round(pct * 10) / 10;
    return (Number.isInteger(rounded) ? rounded.toFixed(0) : rounded.toFixed(1)) + '%';
  }

  function rebalanceTo100(weightsMap, forms) {
    const positive = forms
      .map(item => ({ id: item.id, w: Number(weightsMap[item.id] || 0) }))
      .filter(x => Number.isFinite(x.w) && x.w > 0);
    if (!positive.length) return null;
    const sum = positive.reduce((acc, x) => acc + x.w, 0);
    const shares = positive.map(x => {
      const exact = (x.w / sum) * 100;
      const floor = Math.floor(exact);
      return { id: x.id, floor, rem: exact - floor };
    });
    let remaining = 100 - shares.reduce((acc, x) => acc + x.floor, 0);
    const sorted = [...shares].sort((a, b) => b.rem - a.rem);
    for (let i = 0; i < sorted.length && remaining > 0; i += 1) {
      sorted[i].floor += 1;
      remaining -= 1;
    }
    const next = {};
    for (const item of forms) next[item.id] = 0;
    for (const item of shares) next[item.id] = item.floor;
    return next;
  }

  function rollOnce(weightsMap, forms, audId) {
    const { total, probs } = computeProbs(weightsMap, forms);
    if (total <= 0) return null;
    const r = Math.random() * total;
    let acc = 0;
    for (const item of forms) {
      const w = Number(weightsMap[item.id] || 0);
      if (w <= 0) continue;
      acc += w;
      if (r < acc) {
        const eff = (item.effective && item.effective[audId]) || item;
        return { id: item.id, label: eff.label, pct: probs[item.id] };
      }
    }
    return null;
  }

  function statusSummary(data) {
    if (!data.ok) return data.note || '尚未选择人格卡。';
    if (!data.enabled) return '形态掷骰已关闭；所有群聊仅使用核心人格语气。';
    const modes = data.modes || {};
    const pools = data.daily_pools || {};
    const fmt = (audId, label) => {
      const x = (data.audiences && data.audiences[audId]) || {};
      if (x && x.manual) return label + '：已锁定·' + (x.label || '—');
      if (modes[audId] === 'daily_random') {
        const count = Object.keys((pools[audId] && pools[audId].weights) || {}).length;
        return label + '：每日随机(' + count + '种切换)';
      }
      return label + '：手动配比(' + ((x && x.label) || '—') + ')';
    };
    return fmt('admin', '管理者') + ' ｜ ' + fmt('others', '其他群友');
  }

  function composeComboPrompt(traits, dimensions) {
    const parts = [];
    for (const dim of dimensions || []) {
      const selectedIds = Array.isArray(traits[dim.key]) ? traits[dim.key] : [];
      const snippets = [];
      for (const opt of dim.options || []) {
        if (selectedIds.includes(opt.id)) snippets.push(opt.snippet);
      }
      if (snippets.length) parts.push(snippets.join('，') + '。');
    }
    if (!parts.length) return '';
    parts.push('只通过口语措辞和反应态度体现，不写动作或神态旁白；遇到认真、求助或对方明显不适时立刻收住。');
    return parts.join('\n');
  }

  function paint() {
    if (!host || !ui.data) return;
    host.replaceChildren(render(ui.data));
  }

  function renderPersonaBar(data, statusNode) {
    const bar = el('div', undefined, 'pf-persona-bar');
    const lbl = el('label', '配置人格卡：');
    lbl.htmlFor = 'pf-persona-select';
    const sel = el('select');
    sel.id = 'pf-persona-select';
    const personas = Array.isArray(data.personas) ? data.personas : [];
    if (!data.persona_id) {
      const placeholder = el('option', personas.length ? '请选择要配置的人格卡…' : '暂未检测到人格卡');
      placeholder.value = '';
      sel.append(placeholder);
    }
    for (const p of personas) {
      const suffix = p.id === data.active_persona_id ? '（当前默认/运行中）' : '';
      const opt = el('option', (p.name || p.id) + ' [' + p.id + ']' + suffix);
      opt.value = p.id;
      sel.append(opt);
    }
    if (data.persona_id && !personas.some(p => p.id === data.persona_id)) {
      const extra = el('option', data.persona_id);
      extra.value = data.persona_id;
      sel.append(extra);
    }
    sel.value = data.persona_id || '';
    sel.onchange = () => {
      const chosen = sel.value;
      if (!chosen) return;
      ui.selectedPersonaId = chosen;
      ui.rollPreview = '';
      ui.statusNote = '';
      void load(chosen);
    };

    const note = el('span',
      data.active_persona_id
        ? (data.persona_id === data.active_persona_id
          ? '当前正在查看群聊正在使用的人格卡；不同人格卡各自独立保存权重。'
          : '正在编辑非当前默认卡（当前默认：' + data.active_persona_id + '）；切回默认卡后即按此权重生效。')
        : '提示：不同人格卡各自保存一套权重；先选一张人格卡即可配置。',
      'fp-note');
    bar.append(lbl, sel, note);
    if (!personas.length && !data.persona_id) {
      statusNode.textContent = data.note || '尚未检测到可用人格卡。';
    }
    return bar;
  }

  function renderDistribution(forms, weightsMap, audMeta, probsInfo) {
    const wrap = el('div', undefined, 'pf-dist-wrap');
    const bar = el('div', undefined, 'pf-dist-bar');
    const badges = el('div', undefined, 'pf-badges');
    if (probsInfo.total <= 0) {
      wrap.append(bar, el('p', '当前没有启用任何自动抽取形态（总权重为 0）。', 'fp-note'));
      return wrap;
    }
    forms.forEach((item, idx) => {
      const pct = probsInfo.probs[item.id] || 0;
      if (pct <= 0) return;
      const color = PALETTE[idx % PALETTE.length];
      const seg = el('div', undefined, 'pf-dist-seg');
      seg.style.width = pct + '%';
      seg.style.background = color;
      const eff = (item.effective && item.effective[audMeta.id]) || item;
      seg.title = eff.label + ' ' + formatPct(pct);
      bar.append(seg);

      const chip = el('span', eff.label + ' ' + formatPct(pct), 'pf-badge');
      chip.style.borderColor = color;
      badges.append(chip);
    });
    wrap.append(bar, badges);
    return wrap;
  }

  function applyPreset(audId, presetName, forms) {
    const next = {};
    for (const item of forms) next[item.id] = 0;
    if (presetName === 'default') {
      const defaults = (ui.data.defaults && ui.data.defaults[audId]) || {};
      for (const item of forms) next[item.id] = Number(defaults[item.id] || 0);
    } else if (presetName === 'balanced_builtin') {
      for (const item of forms) {
        if (item.builtin) next[item.id] = 10;
      }
    } else if (presetName === 'sweet_admin') {
      const map = { pure_love: 25, mensao: 20, mesugaki: 15, clingy: 15, tsundere: 15, sunny: 10 };
      for (const item of forms) if (map[item.id]) next[item.id] = map[item.id];
    } else if (presetName === 'lively_group') {
      const map = { sunny: 20, mesugaki: 20, banter: 20, sly: 15, curious: 15, chuuni: 10 };
      for (const item of forms) if (map[item.id]) next[item.id] = map[item.id];
    }
    if (Object.values(next).every(v => v <= 0) && forms.length) {
      next[forms[0].id] = 100;
    }
    ui.draftWeights[audId] = next;
    ui.dirtyWeights[audId] = true;
    ui.rollPreview = '';
    paint();
  }

  function renderAudiencePanel(data, statusNode) {
    const audMeta = AUDIENCES.find(a => a.id === ui.activeAudience) || AUDIENCES[0];
    const audId = audMeta.id;
    const panel = el('div');

    const tabs = el('div', undefined, 'pf-tab-row');
    tabs.setAttribute('role', 'tablist');
    for (const a of AUDIENCES) {
      const tab = el('button', a.label + '（' + (a.id === 'admin' ? '群聊 + 私聊' : '群聊') + '）', 'ah-btn');
      tab.type = 'button';
      tab.setAttribute('role', 'tab');
      tab.setAttribute('aria-selected', a.id === audId ? 'true' : 'false');
      tab.onclick = () => {
        ui.activeAudience = a.id;
        ui.rollPreview = '';
        paint();
      };
      tabs.append(tab);
    }
    panel.append(tabs);

    const audState = (data.audiences && data.audiences[audId]) || {};
    const forms = enabledForms(data);
    const allItems = activeCatalog(data);
    const modes = data.modes || {};
    const mode = modes[audId] || (audId === 'others' ? 'daily_random' : 'manual_weights');
    const isDaily = mode === 'daily_random';
    const dailyPoolInfo = (data.daily_pools && data.daily_pools[audId]) || {};
    const dailyWeights = dailyPoolInfo.weights || {};
    const excludedIds = Array.isArray(dailyPoolInfo.excluded) ? dailyPoolInfo.excluded : [];
    const activeMap = isDaily ? dailyWeights : (ui.draftWeights[audId] || {});
    const probsInfo = computeProbs(activeMap, forms);

    // Mode switcher bar
    const modeBar = el('div', undefined, 'pf-mode-bar');
    modeBar.append(el('span', '抽选模式：', 'fp-note'));
    for (const [mId, mTitle] of [
      ['daily_random', '每日随机 3～4 种（随机概率切换）'],
      ['manual_weights', '手动固定权重'],
    ]) {
      const mb = el('button', mTitle, 'ah-btn');
      mb.type = 'button';
      mb.setAttribute('aria-pressed', mode === mId ? 'true' : 'false');
      mb.disabled = !data.ok || mode === mId;
      mb.onclick = async () => {
        mb.disabled = true;
        try {
          const updated = await api('', 'PUT', {
            persona_id: ui.selectedPersonaId,
            audience: audId,
            mode: mId,
          });
          syncDraftFromData(updated);
          ui.rollPreview = '';
          ui.statusNote = audMeta.label + '已切换为「' + mTitle + '」。';
          paint();
        } catch (err) {
          ui.statusNote = '切换模式失败：' + err.message;
          paint();
        }
      };
      modeBar.append(mb);
    }
    panel.append(modeBar);

    const infoRow = el('div', undefined, 'pf-form-toolbar');
    if (isDaily) {
      const pickedCount = Object.keys(dailyWeights).length;
      const candCount = Array.isArray(dailyPoolInfo.candidates) ? dailyPoolInfo.candidates.length : forms.length;
      infoRow.append(el('span',
        audMeta.note + ' · 今日(' + (dailyPoolInfo.day || audState.day || '今天') + ')随机抽中 '
        + pickedCount + ' 种形态按随机概率切换（候选池 ' + candCount + '/' + forms.length + ' 种）',
        'fp-note'));
    } else {
      const customMark = data.weights_customized && data.weights_customized[audId] ? '已自定义权重' : '默认权重';
      infoRow.append(el('span',
        audMeta.note + ' · ' + customMark + ' · 当前启用 ' + probsInfo.enabledCount + '/' + forms.length + ' 个形态',
        'fp-note'));
    }
    if (audState.manual) {
      infoRow.append(el('span', '今日已锁定：' + (audState.label || '—'), 'pf-badge admin-only'));
      const autoBtn = el('button', '恢复自动掷骰', 'ah-btn');
      autoBtn.type = 'button';
      autoBtn.disabled = !data.ok;
      autoBtn.onclick = async () => {
        autoBtn.disabled = true;
        try {
          const updated = await api('', 'PUT', {
            persona_id: ui.selectedPersonaId,
            audience: audId,
            auto: true,
          });
          syncDraftFromData(updated);
          ui.statusNote = '已恢复' + audMeta.label + '的自动掷骰。';
          paint();
        } catch (err) {
          ui.statusNote = '恢复失败：' + err.message;
          paint();
        }
      };
      infoRow.append(autoBtn);
    }
    panel.append(infoRow);

    const distWrap = renderDistribution(forms, activeMap, audMeta, probsInfo);
    panel.append(distWrap);

    let balanceBtn = null;
    const testRollBtn = el('button', '试掷一次', 'ah-btn');
    testRollBtn.type = 'button';
    testRollBtn.disabled = probsInfo.total <= 0;
    testRollBtn.onclick = () => {
      const hit = rollOnce(activeMap, forms, audId);
      ui.rollPreview = hit
        ? ('试掷结果（' + audMeta.label + '）：命中「' + hit.label + '」（当前概率 ' + formatPct(hit.pct) + '）')
        : '当前总权重为 0，无法试掷。';
      statusNode.textContent = ui.rollPreview;
    };

    const presetBar = el('div', undefined, 'pf-form-toolbar');
    presetBar.style.margin = '8px 0';
    if (isDaily) {
      const rerollBtn = el('button', '重新抽取今日阵容', 'ah-btn primary');
      rerollBtn.type = 'button';
      rerollBtn.disabled = !data.ok;
      rerollBtn.onclick = async () => {
        rerollBtn.disabled = true;
        try {
          const updated = await api('', 'PUT', {
            persona_id: ui.selectedPersonaId,
            audience: audId,
            reroll_daily: true,
          });
          syncDraftFromData(updated);
          const newPool = (updated.daily_pools && updated.daily_pools[audId] && updated.daily_pools[audId].weights) || {};
          const summary = Object.entries(newPool).map(([id, pct]) => {
            const item = activeCatalog(updated).find(x => x.id === id);
            const eff = item && item.effective && item.effective[audId];
            return ((eff && eff.label) || id) + ' ' + pct + '%';
          }).join(' · ');
          ui.rollPreview = '';
          ui.statusNote = '已重新抽取' + audMeta.label + '今日阵容：' + summary;
          paint();
        } catch (err) {
          ui.statusNote = '重抽失败：' + err.message;
          rerollBtn.disabled = false;
          statusNode.textContent = ui.statusNote;
        }
      };
      presetBar.append(rerollBtn, testRollBtn);
    } else {
      const presetList = [
        ['default', '载入默认配比'],
        ['balanced_builtin', '内置全形态均分'],
        audId === 'admin' ? ['sweet_admin', '甜撩偏爱预设'] : ['lively_group', '群聊整活预设'],
      ];
      for (const [key, title] of presetList) {
        const b = el('button', title, 'ah-btn');
        b.type = 'button';
        b.disabled = !data.ok;
        b.onclick = () => applyPreset(audId, key, forms);
        presetBar.append(b);
      }
      balanceBtn = el('button', '一键配平到 100%', 'ah-btn');
      balanceBtn.type = 'button';
      balanceBtn.disabled = !data.ok || probsInfo.total <= 0;
      balanceBtn.onclick = () => {
        const balanced = rebalanceTo100(activeMap, forms);
        if (!balanced) return;
        ui.draftWeights[audId] = balanced;
        ui.dirtyWeights[audId] = true;
        paint();
      };
      presetBar.append(balanceBtn, testRollBtn);
    }
    panel.append(presetBar);

    const list = el('div', undefined, 'pf-form-list');
    for (const item of allItems) {
      const eff = (item.effective && item.effective[audId]) || item;
      const wVal = item.enabled === false ? 0 : Number(activeMap[item.id] || 0);
      const pct = item.enabled === false ? 0 : (probsInfo.probs[item.id] || 0);
      const isLocked = !!audState.manual && audState.form === item.id;
      const isExcluded = excludedIds.includes(item.id);

      const card = el('div', undefined, 'pf-form-card' + (wVal > 0 ? ' active' : '') + (isLocked ? ' locked' : ''));
      const head = el('div', undefined, 'pf-form-head');
      const titleBox = el('div', undefined, 'pf-form-title');
      titleBox.append(el('strong', eff.label));
      titleBox.append(el('span', item.builtin ? '内置' : '自定义', 'pf-badge' + (item.builtin ? '' : ' custom')));
      if (item.enabled === false) {
        titleBox.append(el('span', '已停用', 'pf-badge disabled'));
      } else if (isDaily) {
        if (wVal > 0) titleBox.append(el('span', '今日入选 · ' + formatPct(pct), 'pf-badge picked'));
        else if (isExcluded) titleBox.append(el('span', '已排除出随机池', 'pf-badge disabled'));
        else titleBox.append(el('span', '今日未入选', 'pf-badge'));
      }
      if (audId === 'admin' && item.admin_prompt) titleBox.append(el('span', '管理者专属语气', 'pf-badge admin-only'));

      const lockBtn = el('button', isLocked ? '✓ 今日已锁定' : '今日锁定', 'ah-btn');
      lockBtn.type = 'button';
      lockBtn.disabled = !data.ok || !data.enabled || item.enabled === false;
      lockBtn.onclick = async () => {
        lockBtn.disabled = true;
        try {
          const updated = await api('', 'PUT', {
            persona_id: ui.selectedPersonaId,
            audience: audId,
            form: item.id,
          });
          syncDraftFromData(updated);
          ui.statusNote = '已锁定' + audMeta.label + '今日形态为「' + eff.label + '」。';
          paint();
        } catch (err) {
          ui.statusNote = '锁定失败：' + err.message;
          paint();
        }
      };
      head.append(titleBox, lockBtn);

      const hint = el('div', eff.hint || '—', 'fp-note');
      const detailText = (audId === 'admin' && item.admin_prompt) ? item.admin_prompt : item.prompt;
      const preview = el('details', undefined, 'pf-prompt-preview');
      preview.append(el('summary', '查看语气规则'), el('p', detailText));

      const controls = el('div', undefined, 'pf-form-controls');
      if (isDaily) {
        const poolLabel = el('label', '参与每日随机池 ');
        poolLabel.className = 'fp-note';
        const poolCheck = el('input');
        poolCheck.type = 'checkbox';
        poolCheck.checked = item.enabled !== false && !isExcluded;
        poolCheck.disabled = !data.ok || item.enabled === false;
        poolCheck.onchange = async () => {
          poolCheck.disabled = true;
          const nextExcluded = poolCheck.checked
            ? excludedIds.filter(id => id !== item.id)
            : [...excludedIds, item.id];
          try {
            const updated = await api('', 'PUT', {
              persona_id: ui.selectedPersonaId,
              audience: audId,
              excluded: nextExcluded,
            });
            syncDraftFromData(updated);
            ui.statusNote = (poolCheck.checked ? '已允许「' : '已排除「') + eff.label + '」参与每日随机抽选。';
            paint();
          } catch (err) {
            poolCheck.checked = !poolCheck.checked;
            poolCheck.disabled = false;
            ui.statusNote = '更新候选池失败：' + err.message;
            statusNode.textContent = ui.statusNote;
          }
        };
        poolLabel.append(poolCheck);
        controls.append(poolLabel);
      } else {
        const range = el('input');
        range.type = 'range';
        range.min = '0';
        range.max = '100';
        range.step = '1';
        range.value = String(Math.min(100, Math.round(wVal)));
        range.disabled = !data.ok || item.enabled === false;
        range.setAttribute('aria-label', eff.label + ' 权重滑块');

        const num = el('input');
        num.type = 'number';
        num.min = '0';
        num.max = '1000';
        num.step = '1';
        num.value = String(wVal);
        num.disabled = !data.ok || item.enabled === false;
        num.setAttribute('aria-label', eff.label + ' 权重数值');

        const pctSpan = el('span', formatPct(pct), 'pf-pct-label');

        const updateWeight = raw => {
          const parsed = Math.max(0, Math.min(1000, Number(raw) || 0));
          activeMap[item.id] = parsed;
          ui.dirtyWeights[audId] = true;
          range.value = String(Math.min(100, Math.round(parsed)));
          num.value = String(parsed);
          const latest = computeProbs(activeMap, forms);
          const cards = list.querySelectorAll('.pf-pct-label');
          allItems.forEach((entry, idx) => {
            const p = entry.enabled === false ? 0 : (latest.probs[entry.id] || 0);
            if (cards[idx]) cards[idx].textContent = formatPct(p);
            const cardEl = cards[idx] && cards[idx].closest('.pf-form-card');
            if (cardEl) cardEl.classList.toggle('active', Number(activeMap[entry.id] || 0) > 0);
          });
          const newDist = renderDistribution(forms, activeMap, audMeta, latest);
          distWrap.replaceChildren(...newDist.childNodes);
          if (balanceBtn) balanceBtn.disabled = !data.ok || latest.total <= 0;
          testRollBtn.disabled = latest.total <= 0;
          const dirtyBanner = panel.querySelector('.pf-dirty-hint');
          if (dirtyBanner) dirtyBanner.textContent = '有未保存的权重改动（点击“保存当前对象权重”生效）。';
        };

        range.oninput = () => updateWeight(range.value);
        num.oninput = () => updateWeight(num.value);
        controls.append(el('span', '权重', 'fp-note'), range, num, pctSpan);
      }

      card.append(head, hint, preview, controls);
      list.append(card);
    }
    panel.append(list);

    if (!isDaily) {
      const actions = el('div', undefined, 'pf-form-actions');
      const saveWeightsBtn = el('button', '保存' + audMeta.label + '权重', 'ah-btn primary');
      saveWeightsBtn.type = 'button';
      saveWeightsBtn.disabled = !data.ok;
      saveWeightsBtn.onclick = async () => {
        saveWeightsBtn.disabled = true;
        try {
          const payloadWeights = {};
          for (const item of forms) {
            payloadWeights[item.id] = Number(activeMap[item.id] || 0);
          }
          const updated = await api('', 'PUT', {
            persona_id: ui.selectedPersonaId,
            audience: audId,
            weights: payloadWeights,
          });
          syncDraftFromData(updated);
          ui.statusNote = '已保存人格卡「' + ui.selectedPersonaId + '」对' + audMeta.label + '的形态权重，下一轮接话即刻生效。';
          paint();
        } catch (err) {
          ui.statusNote = '保存权重失败：' + err.message;
          saveWeightsBtn.disabled = false;
          statusNode.textContent = ui.statusNote;
        }
      };

      const resetBtn = el('button', '恢复默认权重', 'ah-btn');
      resetBtn.type = 'button';
      resetBtn.disabled = !data.ok;
      resetBtn.onclick = async () => {
        resetBtn.disabled = true;
        try {
          const updated = await api('', 'PUT', {
            persona_id: ui.selectedPersonaId,
            audience: audId,
            reset_weights: true,
          });
          syncDraftFromData(updated);
          ui.statusNote = '已将' + audMeta.label + '恢复为默认形态权重。';
          paint();
        } catch (err) {
          ui.statusNote = '恢复失败：' + err.message;
          resetBtn.disabled = false;
          statusNode.textContent = ui.statusNote;
        }
      };

      const dirtyHint = el('span',
        ui.dirtyWeights[audId] ? '有未保存的权重改动（点击“保存”生效）。' : '设为 0 即不参与该对象的自动掷骰；保存后立即生效。',
        'fp-note pf-dirty-hint');
      actions.append(saveWeightsBtn, resetBtn, dirtyHint);
      panel.append(actions);
    }
    return panel;
  }

  function renderWorkshop(data, statusNode) {
    const customItems = activeCatalog(data).filter(x => !x.builtin);
    const box = el('details', undefined, 'pf-workshop');
    box.open = ui.workshopOpen || ui.editingCustomId !== null;
    box.ontoggle = () => { ui.workshopOpen = box.open; };
    box.append(el('summary', '自定义形态工坊（高自由度组合 · 已有 ' + customItems.length + ' 个自定义）'));

    const intro = el('p',
      '可从内置形态导入底板、勾选多维积木自由组合，或完全手写语气与反应规则；系统会自动前置核心身份、唯一亲人与禁旁白安全边界。保存后可给任意人格卡分配权重。',
      'fp-note');
    box.append(intro);

    if (customItems.length) {
      const list = el('div');
      for (const item of customItems) {
        const row = el('div', undefined, 'pf-custom-item');
        const titleLine = el('div', undefined, 'pf-form-head');
        const left = el('div', undefined, 'pf-form-title');
        left.append(el('strong', item.label));
        left.append(el('span', item.enabled ? '已启用' : '已停用', 'pf-badge' + (item.enabled ? ' custom' : ' disabled')));
        if (item.admin_prompt || item.admin_label) left.append(el('span', '含管理者专属版', 'pf-badge admin-only'));

        const btns = el('div', undefined, 'pf-custom-actions');
        const editBtn = el('button', '编辑', 'ah-btn');
        editBtn.type = 'button';
        editBtn.onclick = () => {
          ui.workshopOpen = true;
          ui.editingCustomId = item.id;
          const tr = item.traits || {};
          ui.customDraft = {
            label: item.label || '',
            hint: item.hint || '',
            prompt: item.prompt || '',
            admin_label: item.admin_label || '',
            admin_hint: item.admin_hint || '',
            admin_prompt: item.admin_prompt || '',
            adminOpen: !!(item.admin_label || item.admin_hint || item.admin_prompt),
            enabled: item.enabled !== false,
            traits: {
              tone: Array.isArray(tr.tone) ? [...tr.tone] : [],
              rhythm: Array.isArray(tr.rhythm) ? [...tr.rhythm] : [],
              posture: Array.isArray(tr.posture) ? [...tr.posture] : [],
              warmth: Array.isArray(tr.warmth) ? [...tr.warmth] : [],
              based_on: tr.based_on || '',
            },
          };
          paint();
        };

        const toggleBtn = el('button', item.enabled ? '停用' : '启用', 'ah-btn');
        toggleBtn.type = 'button';
        toggleBtn.onclick = async () => {
          toggleBtn.disabled = true;
          try {
            const res = await api('/custom/' + encodeURIComponent(item.id) + querySuffix(ui.selectedPersonaId),
              'PUT', { enabled: !item.enabled });
            syncDraftFromData(res.snapshot, { preserveDirty: true });
            ui.statusNote = (item.enabled ? '已停用' : '已启用') + '自定义形态「' + item.label + '」。';
            paint();
          } catch (err) {
            ui.statusNote = '操作失败：' + err.message;
            paint();
          }
        };

        const delBtn = el('button', '删除', 'ah-btn');
        delBtn.type = 'button';
        delBtn.onclick = async () => {
          if (!window.confirm('确认删除自定义形态「' + item.label + '」？相关权重也会一并清理。')) return;
          delBtn.disabled = true;
          try {
            const res = await api('/custom/' + encodeURIComponent(item.id) + querySuffix(ui.selectedPersonaId), 'DELETE');
            if (ui.editingCustomId === item.id) {
              ui.editingCustomId = null;
              ui.customDraft = emptyCustomDraft();
            }
            syncDraftFromData(res.snapshot, { preserveDirty: true });
            ui.statusNote = '已删除自定义形态「' + item.label + '」。';
            paint();
          } catch (err) {
            ui.statusNote = '删除失败：' + err.message;
            paint();
          }
        };

        btns.append(editBtn, toggleBtn, delBtn);
        titleLine.append(left, btns);
        row.append(titleLine, el('div', item.hint || '', 'fp-note'));
        list.append(row);
      }
      box.append(list);
    }

    const editor = el('div');
    editor.style.marginTop = '12px';
    const editorHead = el('div', undefined, 'pf-form-head');
    editorHead.append(el('strong', ui.editingCustomId ? '正在编辑：' + (ui.customDraft.label || ui.editingCustomId) : '＋ 新建自定义形态'));
    const resetDraftBtn = el('button', ui.editingCustomId ? '取消编辑（切回新建）' : '清空草稿', 'ah-btn');
    resetDraftBtn.type = 'button';
    resetDraftBtn.onclick = () => {
      ui.editingCustomId = null;
      ui.customDraft = emptyCustomDraft();
      paint();
    };
    editorHead.append(resetDraftBtn);
    editor.append(editorHead);

    // 1. Import from existing form as base
    const baseRow = el('div', undefined, 'pf-form-toolbar');
    baseRow.style.margin = '8px 0';
    const baseSelect = el('select');
    baseSelect.style.width = 'auto';
    baseSelect.style.flex = '1 1 180px';
    baseSelect.setAttribute('aria-label', '导入现有形态底板');
    const baseEmpty = el('option', '可选：从现有形态导入底板继续组合…');
    baseEmpty.value = '';
    baseSelect.append(baseEmpty);
    for (const item of activeCatalog(data)) {
      const opt = el('option', item.label + (item.builtin ? '（内置）' : '（自定义）'));
      opt.value = item.id;
      baseSelect.append(opt);
    }
    baseSelect.value = (ui.customDraft.traits && ui.customDraft.traits.based_on) || '';
    const importBtn = el('button', '导入底板到下方', 'ah-btn');
    importBtn.type = 'button';
    importBtn.onclick = () => {
      const target = activeCatalog(data).find(x => x.id === baseSelect.value);
      if (!target) return;
      if (!ui.customDraft.label) ui.customDraft.label = (target.label.replace(/版$/, '') + '魔改版').slice(0, 24);
      ui.customDraft.hint = target.hint || '';
      ui.customDraft.prompt = target.prompt || '';
      ui.customDraft.admin_label = target.admin_label || '';
      ui.customDraft.admin_hint = target.admin_hint || '';
      ui.customDraft.admin_prompt = target.admin_prompt || '';
      ui.customDraft.adminOpen = !!(target.admin_label || target.admin_hint || target.admin_prompt);
      ui.customDraft.traits.based_on = target.id;
      paint();
    };
    baseRow.append(baseSelect, importBtn);
    editor.append(baseRow);

    // 2. High-freedom combination chips
    const dims = Array.isArray(data.combo_dimensions) ? data.combo_dimensions : [];
    if (dims.length) {
      const comboBox = el('div', undefined, 'pf-combo-box');
      comboBox.append(el('div', '自由组合积木（先点选任意风格与节奏，再一键合成到下方规则）', 'pf-combo-group-title'));
      for (const dim of dims) {
        const grp = el('div', undefined, 'pf-combo-group');
        grp.append(el('div', dim.label, 'pf-combo-group-title'));
        const chipRow = el('div', undefined, 'pf-chip-group');
        const chosen = Array.isArray(ui.customDraft.traits[dim.key]) ? ui.customDraft.traits[dim.key] : [];
        for (const opt of dim.options || []) {
          const pressed = chosen.includes(opt.id);
          const chip = el('button', opt.label, 'pf-chip');
          chip.type = 'button';
          chip.setAttribute('aria-pressed', pressed ? 'true' : 'false');
          chip.title = opt.snippet || '';
          chip.onclick = () => {
            const cur = Array.isArray(ui.customDraft.traits[dim.key]) ? [...ui.customDraft.traits[dim.key]] : [];
            if (dim.multi) {
              const idx = cur.indexOf(opt.id);
              if (idx >= 0) cur.splice(idx, 1);
              else cur.push(opt.id);
            } else {
              ui.customDraft.traits[dim.key] = cur[0] === opt.id ? [] : [opt.id];
              paint();
              return;
            }
            ui.customDraft.traits[dim.key] = cur;
            paint();
          };
          chipRow.append(chip);
        }
        grp.append(chipRow);
        comboBox.append(grp);
      }

      const synthRow = el('div', undefined, 'pf-form-actions');
      synthRow.style.marginTop = '8px';
      const replaceBtn = el('button', '按所选积木生成规则（替换）', 'ah-btn');
      replaceBtn.type = 'button';
      const appendBtn = el('button', '追加积木到当前规则', 'ah-btn');
      appendBtn.type = 'button';

      const applyCombo = mode => {
        const composed = composeComboPrompt(ui.customDraft.traits, dims);
        if (!composed) {
          statusNode.textContent = '请先在积木区至少点选一个标签。';
          return;
        }
        if (mode === 'append' && ui.customDraft.prompt.trim()) {
          ui.customDraft.prompt = (ui.customDraft.prompt.trim() + '\n' + composed).slice(0, 800);
        } else {
          ui.customDraft.prompt = composed.slice(0, 800);
        }
        if (!ui.customDraft.label.trim()) {
          const pickedLabels = [];
          for (const d of dims) {
            const ids = ui.customDraft.traits[d.key] || [];
            for (const opt of d.options || []) {
              if (ids.includes(opt.id)) pickedLabels.push(opt.label);
            }
          }
          ui.customDraft.label = pickedLabels.slice(0, 2).join('×').slice(0, 20) + '版';
        }
        paint();
      };
      replaceBtn.onclick = () => applyCombo('replace');
      appendBtn.onclick = () => applyCombo('append');
      synthRow.append(replaceBtn, appendBtn);
      comboBox.append(synthRow);
      editor.append(comboBox);
    }

    // 3. Form inputs
    const field = (labelText, inputEl) => {
      const wrap = el('label', labelText, 'pf-field');
      wrap.append(inputEl);
      return wrap;
    };

    const nameIn = el('input');
    nameIn.type = 'text';
    nameIn.maxLength = 24;
    nameIn.placeholder = '例如：毒舌猫系版、傲娇学姐版、树洞守护版';
    nameIn.value = ui.customDraft.label;
    nameIn.oninput = () => { ui.customDraft.label = nameIn.value; };

    const hintIn = el('input');
    hintIn.type = 'text';
    hintIn.maxLength = 80;
    hintIn.placeholder = '选填：一句话介绍这个形态的特色（留空将自动截取规则首句）';
    hintIn.value = ui.customDraft.hint;
    hintIn.oninput = () => { ui.customDraft.hint = hintIn.value; };

    const promptIn = el('textarea');
    promptIn.rows = 4;
    promptIn.maxLength = 800;
    promptIn.placeholder = '描述该形态的说话语气、反应方式与边界（4～800字）；系统会自动附加身份、记忆与禁旁白规则。';
    promptIn.value = ui.customDraft.prompt;
    promptIn.oninput = () => { ui.customDraft.prompt = promptIn.value; };

    editor.append(
      field('形态名称（1–24字）', nameIn),
      field('一句话简介（选填，最多80字）', hintIn),
      field('语气与反应规则（4–800字）', promptIn),
    );

    const adminDetails = el('details');
    adminDetails.open = !!ui.customDraft.adminOpen;
    adminDetails.ontoggle = () => { ui.customDraft.adminOpen = adminDetails.open; };
    adminDetails.append(el('summary', '对管理者单独设定称呼与语气（可选）'));

    const aLabel = el('input');
    aLabel.type = 'text';
    aLabel.maxLength = 24;
    aLabel.placeholder = '留空则与群友显示相同名称';
    aLabel.value = ui.customDraft.admin_label;
    aLabel.oninput = () => { ui.customDraft.admin_label = aLabel.value; };

    const aHint = el('input');
    aHint.type = 'text';
    aHint.maxLength = 80;
    aHint.placeholder = '留空则沿用通用简介';
    aHint.value = ui.customDraft.admin_hint;
    aHint.oninput = () => { ui.customDraft.admin_hint = aHint.value; };

    const aPrompt = el('textarea');
    aPrompt.rows = 3;
    aPrompt.maxLength = 800;
    aPrompt.placeholder = '留空则对管理者也使用上面的通用语气规则；填写后对管理者优先使用这段规则。';
    aPrompt.value = ui.customDraft.admin_prompt;
    aPrompt.oninput = () => { ui.customDraft.admin_prompt = aPrompt.value; };

    adminDetails.append(
      field('对管理者专用名称（可选）', aLabel),
      field('对管理者专用简介（可选）', aHint),
      field('对管理者专用语气（可选）', aPrompt),
    );
    editor.append(adminDetails);

    const saveCustomBtn = el('button', ui.editingCustomId ? '保存自定义形态修改' : '保存为新自定义形态', 'ah-btn primary');
    saveCustomBtn.type = 'button';
    saveCustomBtn.style.marginTop = '10px';
    saveCustomBtn.onclick = async () => {
      saveCustomBtn.disabled = true;
      try {
        const body = {
          label: ui.customDraft.label,
          hint: ui.customDraft.hint,
          prompt: ui.customDraft.prompt,
          admin_label: ui.customDraft.admin_label,
          admin_hint: ui.customDraft.admin_hint,
          admin_prompt: ui.customDraft.admin_prompt,
          traits: ui.customDraft.traits,
          enabled: ui.customDraft.enabled,
        };
        const path = ui.editingCustomId
          ? '/custom/' + encodeURIComponent(ui.editingCustomId) + querySuffix(ui.selectedPersonaId)
          : '/custom' + querySuffix(ui.selectedPersonaId);
        const res = await api(path, ui.editingCustomId ? 'PUT' : 'POST', body);
        const savedLabel = (res.created || res.updated || {}).label || ui.customDraft.label;
        ui.editingCustomId = null;
        ui.customDraft = emptyCustomDraft();
        syncDraftFromData(res.snapshot, { preserveDirty: true });
        ui.statusNote = '自定义形态「' + savedLabel + '」已保存，可在上方为其分配权重。';
        paint();
      } catch (err) {
        ui.statusNote = '保存自定义形态失败：' + err.message;
        saveCustomBtn.disabled = false;
        statusNode.textContent = ui.statusNote;
      }
    };
    editor.append(saveCustomBtn);
    box.append(editor);
    return box;
  }

  function render(data) {
    const box = el('div');
    box.append(
      el('h2', '形态掷骰'),
      el('p', '不同人格卡各自保存设置；管理者默认按手动权重抽选，其他群友默认每天随机抽选 3～4 种形态并分配随机概率在当天切换（也可切为手动权重）。@、拍一拍、叫名字 10 分钟内沿用最近形态；严肃、求助、任务仍回核心语气。', 'fp-note'),
    );

    const topControls = el('div', undefined, 'pf-form-toolbar');
    const toggleLabel = el('label', '启用形态掷骰 ');
    const toggle = el('input');
    toggle.type = 'checkbox';
    toggle.checked = !!data.enabled;
    toggle.onchange = async () => {
      toggle.disabled = true;
      try {
        const updated = await api('', 'PUT', {
          persona_id: ui.selectedPersonaId,
          enabled: toggle.checked,
        });
        syncDraftFromData(updated);
        ui.statusNote = toggle.checked ? '已开启形态掷骰。' : '已关闭形态掷骰。';
        paint();
      } catch (err) {
        ui.statusNote = '保存失败：' + err.message;
        toggle.disabled = false;
        toggle.checked = !toggle.checked;
        status.textContent = ui.statusNote;
      }
    };
    toggleLabel.append(toggle);

    const reload = el('button', '重新读取', 'ah-btn');
    reload.type = 'button';
    reload.onclick = () => {
      ui.rollPreview = '';
      ui.statusNote = '';
      void load(ui.selectedPersonaId);
    };
    topControls.append(toggleLabel, reload);
    box.append(topControls);

    const status = el('p', ui.statusNote || ui.rollPreview || statusSummary(data), 'fp-note');
    status.setAttribute('role', 'status');
    box.append(status);

    box.append(renderPersonaBar(data, status));
    box.append(renderAudiencePanel(data, status));
    box.append(renderWorkshop(data, status));

    box.append(el('p',
      '两套对象的权重与锁定互相独立；手动锁定只作用于今天，明天自动恢复按权重掷骰。形态只改变语气和反应方式，不改变人格身份、记忆、关系、权限或事实。',
      'fp-note'));
    return box;
  }

  async function load(personaId = ui.selectedPersonaId) {
    if (!host) return;
    host.replaceChildren(el('p', '正在读取形态设置…', 'fp-note'));
    try {
      const data = await api(querySuffix(personaId));
      syncDraftFromData(data);
      paint();
    } catch (error) {
      host.replaceChildren(el('p', '暂时无法读取形态设置：' + error.message + '。未修改任何设置。', 'fp-note'));
    }
  }

  function mount(target) {
    const box = el('section', undefined, 'fp-custom');
    box.id = 'fp-persona-form';
    const body = el('div');
    box.append(body);
    target.append(box);
    host = body;
    void load();
    return box;
  }

  window.TulpaPersonaForm = { mount, refresh: () => load(ui.selectedPersonaId) };
})();
