/* 机器人权限页 · 聚合只读视图 /api/admin/permissions + 契约 V1.0 §3 权限编辑/撤销
   （contracts/底座接口契约.md 3.2/3.3：PUT /api/mcp/connections/{gid}/permissions、POST .../revoke）
   规则：默认只读；编辑/撤销均显式点击触发，携带 expected_revision；409 version_conflict 重拉不重发；
   页面加载零写操作：不隐式调用 /api/mcp/test、rotate、codex 配置写入（契约 §3.3）；
   Token 不回读（token_recoverable=false），保存原地更新原 Token，不新建连接；
   收窄权限前提示在途排队将被取消；已交给 QQ 的操作不宣称撤回；失败如实显示不报成功。 */
'use strict';
(() => {
  const nav = document.getElementById('open-permissions');
  if (!nav) return;
  const node = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (text !== undefined) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  };
  const fmtTime = ts => ts ? new Date(ts * 1000).toLocaleString() : '—';

  const FEATURES = [
    ['realtime_messages', '实时消息'], ['send_messages', '发送消息'], ['message_reactions', '表情回应'],
    ['history_read', '历史读取'], ['history_media', '历史图片/媒体'],
    ['chat_images', '聊天图片'], ['send_stickers', '发送表情'], ['collect_stickers', '收集表情'],
    ['file_read', '文件读取'], ['file_write', '文件写入'],
    ['voice_transcribe', '语音转写'], ['onebot_control', 'OneBot 控制'], ['group_manage', '群管理'],
    ['web_search', '联网搜索'], ['dsh_tasks', 'DSH 任务'],
  ];
  const COMPONENTS = [
    ['tulpa_mcp', 'Tulpa MCP 服务'], ['snowluma_http', 'OneBot HTTP（发送 / 控制）'],
    ['snowluma_events', 'OneBot WebSocket（实时事件）'], ['dsh', 'DSH（工作台外）'],
    ['group_controller', '独立群聊控制器'],
  ];
  const AUTH = {
    authorized: ['已授权', 'ok'], revoked: ['已撤销', 'warn'], invalid: ['已失效', 'warn'],
    configured: ['已配置', 'info'], not_configured: ['未配置', ''], local_only: ['仅本机', 'ok'],
    unknown: ['未知', 'info'],
  };
  const CONN = {
    running: ['服务运行中', 'info'], connected: ['已连接', 'ok'], stopped: ['已停止', 'warn'],
    invalid: ['已失效', 'warn'], unverified: ['未验证', 'info'], unknown: ['未知', 'info'],
  };
  const VERIFY = {
    binding_verified: ['历史来源绑定一致', 'info'],
    verified: ['已验证', 'ok'], unverified: ['未验证', 'info'], failed: ['验证失败', 'warn'],
    revoked: ['已撤销', 'warn'], invalid: ['已失效', 'warn'], not_applicable: ['不适用', ''], unknown: ['未知', 'info'],
  };

  const dialog = document.createElement('dialog');
  dialog.id = 'permissions-dialog';
  dialog.setAttribute('aria-labelledby', 'permissions-title');
  dialog.innerHTML = `
    <div class="dialog-head"><h2 id="permissions-title">机器人权限</h2>
      <button type="button" id="pm-refresh" class="quiet-button">重新加载</button>
      <button type="button" class="icon-button" id="pm-close" aria-label="关闭">×</button></div>
    <p class="pm-note" id="pm-note"></p>
    <p class="pm-note">这里原地维护已有连接权限，不轮换Token。Fabula私聊只向当前配置的管理员开放；旧范围中的其他私聊不会获准派发。管理QQ与获准群在“管理账号与获准群”维护。</p>
    <div class="pm-banner" id="pm-banner" hidden></div>
    <div class="pm-body" id="pm-body"></div>`;
  document.body.append(dialog);
  const $ = id => dialog.querySelector('#' + id);
  const body = $('pm-body'), banner = $('pm-banner');

  const state = { loading: false, data: null };

  async function api(path) {
    const r = await fetch('/api/admin' + path, { cache: 'no-store', signal: AbortSignal.timeout(30000) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : '请求未完成（HTTP ' + r.status + '）');
    return d;
  }
  /* /api/mcp 写路径：契约 0.4 —— 错误按 error_code 呈现（version_conflict 附 current_revision） */
  async function apiMcp(path, method, body) {
    const r = await fetch('/api/mcp' + path, {
      method: method || 'GET', cache: 'no-store',
      headers: { 'Content-Type': 'application/json', 'x-tulpa-ui': '1', 'x-chatweave-ui': '1' },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(30000),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      const err = new Error(typeof d.detail === 'string' ? d.detail : '请求未完成（HTTP ' + r.status + '）');
      err.status = r.status;
      if (d.error_code) err.code = d.error_code;
      if (d.current_revision !== undefined && d.current_revision !== null) err.currentRevision = d.current_revision;
      throw err;
    }
    return d;
  }

  function showBanner(kind, text, retry) {
    banner.className = 'pm-banner pm-banner-' + kind;
    banner.replaceChildren(document.createTextNode(text));
    if (retry) {
      const b = node('button', '重新加载', 'quiet-button');
      b.type = 'button';
      b.onclick = () => load();
      banner.append(b);
    }
    banner.hidden = false;
  }
  function hideBanner() { banner.hidden = true; }

  function badge(map, value) {
    const [label, kind] = map[value] || [value || '未知', 'info'];
    return node('span', label, 'pm-badge' + (kind ? ' pm-badge-' + kind : ''));
  }
  function stateBadge(value) {
    if (value === true) return node('span', '已勾选授权', 'pm-badge pm-badge-info');
    if (value === false) return node('span', '未授权', 'pm-badge');
    if (value === 'unsupported') return node('span', '不支持', 'pm-badge');
    return node('span', '无法确认', 'pm-badge pm-badge-info');
  }
  function kv(label, value) {
    const row = node('div', undefined, 'pm-kv');
    row.append(node('span', label), node('b', value === null || value === undefined || value === '' ? '—' : String(value)));
    return row;
  }

  /* ---- 总览 ---- */
  function renderSummary(d) {
    const box = node('div', undefined, 'pm-summary');
    const items = [['授权连接', d.summary.connections], ['已授权', d.summary.authorized],
      ['已撤销', d.summary.revoked], ['来源绑定失效', d.summary.invalid], ['活动会话', d.summary.live_sessions]];
    for (const [label, value] of items) {
      const chip = node('span', undefined, 'pm-chip');
      chip.append(node('b', String(value ?? 0)), document.createTextNode(label));
      box.append(chip);
    }
    return box;
  }

  /* ---- 本机服务 ---- */
  function serviceCard(title, rows) {
    const card = node('div', undefined, 'pm-card');
    card.append(node('h4', title));
    for (const r of rows) card.append(r);
    return card;
  }
  function renderServices(d) {
    const grid = node('div', undefined, 'pm-grid');
    const mcp = d.mcp || {};
    const mcpCard = serviceCard('Tulpa MCP 服务', []);
    mcpCard.append(mcp.running ? node('span', '运行中', 'pm-badge pm-badge-ok') : node('span', mcp.enabled ? '已启用但未运行' : '未启用', 'pm-badge pm-badge-warn'));
    if (mcp.url) mcpCard.append(node('p', mcp.url));
    if (mcp.port) mcpCard.append(node('p', '端口 ' + mcp.port));
    if (mcp.error) mcpCard.append(node('p', mcp.error));
    grid.append(mcpCard);
    const recv = d.receiver || {};
    const recvCard = serviceCard('SnowLuma 事件接收器', []);
    const stateMap = { connected: ['已连接', 'ok'], connecting: ['连接中', 'info'], stopped: ['已停止', 'warn'], disconnected: ['未连接', 'warn'], error: ['异常', 'warn'], auth_error: ['鉴权失败', 'warn'], account_mismatch: ['账号不一致', 'warn'] };
    const [label, kind] = stateMap[recv.state] || [recv.state || '未知', 'info'];
    recvCard.append(node('span', label, 'pm-badge' + (kind ? ' pm-badge-' + kind : '')));
    if (recv.account) recvCard.append(node('p', '账号 ' + recv.account));
    if (recv.last_message_at) recvCard.append(node('p', '最近消息 ' + fmtTime(recv.last_message_at)));
    if (recv.note) recvCard.append(node('p', recv.note));
    grid.append(recvCard);
    return grid;
  }

  /* ---- 授权连接 ---- */
  function scopeLine(scope) {
    const parts = [];
    parts.push('平台：' + ((scope.platforms || []).map(p => p === 'qq' ? 'QQ' : p).join('、') || '—'));
    if (scope.all_conversations) parts.push('范围：所选平台全部会话');
    else parts.push('群 ' + (scope.group_count ?? 0) + ' · 私聊 ' + (scope.private_count ?? 0) + ' · 共 ' + (scope.conversation_count ?? 0) + ' 个会话');
    if (scope.history_start || scope.history_end) parts.push('历史 ' + (scope.history_start || '…') + ' ~ ' + (scope.history_end || '…'));
    return parts.join(' · ');
  }

  function featureGrid(features) {
    const grid = node('div', undefined, 'pm-features');
    for (const [key, label] of FEATURES) {
      const f = (features || {})[key];
      const item = node('div', undefined, 'pm-feature');
      item.append(node('strong', label));
      if (!f) { item.append(node('span', '无数据', 'pm-badge')); }
      else {
        item.append(stateBadge(f.state));
        if (f.reason) item.append(node('p', f.reason, 'pm-sub'));
        item.title = '来源：' + (f.source || '—') + ' · 检查于 ' + (f.checked_at || '—');
      }
      grid.append(item);
    }
    return grid;
  }

  function liveSessionsTable(sessions) {
    if (!sessions?.length) return node('p', '该连接下没有会话记录。', 'pm-sub');
    const table = node('table', undefined, 'pm-table');
    const head = node('tr');
    for (const t of ['会话', '状态', '人格卡', '最近联系']) head.append(node('th', t));
    table.append(head);
    for (const s of sessions) {
      const tr = node('tr');
      tr.append(node('td', (s.name || '—') + (s.conversation_id ? '\n' + s.conversation_id : '')));
      const stateLabel = { connected: 'Agent 最近联系', waiting: '等待 Agent 联系', stopped: '已停止',
        source_unavailable: '实时来源不可用', unavailable: '授权已撤销' }[s.state] || s.state || '—';
      tr.append(node('td', (s.active ? '运行中 · ' : '') + stateLabel));
      tr.append(node('td', s.persona_name || s.persona_preset || '—'));
      tr.append(node('td', fmtTime(s.last_contact)));
      table.append(tr);
    }
    return table;
  }

  function connectionCard(c) {
    const card = node('div', undefined, 'pm-conn');
    const head = node('div', undefined, 'pm-conn-head');
    head.append(node('h4', c.name || c.id || '未命名连接'));
    head.append(node('span', '授权 ', 'pm-sub'), badge(AUTH, c.authorization?.state));
    head.append(node('span', '连接 ', 'pm-sub'), badge(CONN, c.connection?.state));
    head.append(node('span', '验证 ', 'pm-sub'), badge(VERIFY, c.verification?.state));
    card.append(head);
    card.append(node('p', scopeLine(c.scope || {}), 'pm-sub'));
    if (c.unavailable_reason) {
      const reason = node('p', '不可用原因：' + c.unavailable_reason, 'pm-sub');
      reason.style.color = '#bf6841';
      card.append(reason);
    }
    const details = node('details');
    details.append(node('summary', '查看范围、控制来源、能力状态与检查时间'));
    const box = node('div');
    box.append(kv('控制来源', c.control_source));
    box.append(kv('不可用原因', c.unavailable_reason || '无'));
    box.append(kv('授权检查于', c.authorization?.checked_at));
    box.append(kv('连接检查于', c.connection?.checked_at));
    box.append(kv('验证检查于', c.verification?.checked_at));
    if (c.verification?.reason) box.append(kv('验证说明', c.verification.reason));
    if (c.connection?.mcp_url) box.append(kv('MCP 地址', c.connection.mcp_url));
    box.append(kv('创建于', fmtTime(c.created_at)));
    const scope = c.scope || {};
    if (scope.all_conversations) {
      box.append(kv('会话范围', scope.scope_note || '覆盖所选平台全部会话；不展开真实群列表。'));
    } else if (scope.conversations?.length) {
      const list = scope.conversations.map(v => (v.platform === 'qq' ? 'QQ' : v.platform || '') + ' ' +
        ({ group: '群', private: '私聊', channel: '频道' }[v.kind] || '会话') + ' ' + v.conversation_id).join('\n');
      box.append(kv('会话范围', list + (scope.truncated ? '\n（仅显示前 100 个）' : '')));
    }
    if (scope.scope_note && !scope.all_conversations) box.append(kv('范围说明', scope.scope_note));
    box.append(node('h4', '授权开关（不代表实际可用）'));
    box.append(featureGrid(c.features));
    box.append(node('h4', '运行中的会话'));
    box.append(liveSessionsTable(c.live_sessions));
    details.append(box);
    card.append(details);
    /* 契约 §3.2/§3.3：有 gid 的连接提供显式编辑入口；无 id 的聚合项如实不提供（防御） */
    if (c.id) {
      const editBtn = node('button', '编辑权限', 'quiet-button');
      editBtn.type = 'button';
      editBtn.onclick = () => openEditor(c.id, c.name || c.id);
      card.append(editBtn);
    }
    return card;
  }

  /* ---- 组件状态 ---- */
  function componentCard(key, label, c) {
    const card = node('div', undefined, 'pm-card');
    card.append(node('h4', label));
    if (!c) { card.append(node('p', '没有该组件的状态数据。')); return card; }
    const row = node('p');
    row.append(node('span', '授权 ', ''), badge(AUTH, c.authorization),
      node('span', ' 连接 ', ''), badge(CONN, c.connection),
      node('span', ' 验证 ', ''), badge(VERIFY, c.verification));
    row.className = '';
    card.append(row);
    if (c.scope) card.append(kv('范围', c.scope));
    if (c.control_source) card.append(kv('控制来源', c.control_source));
    if (c.unavailable_reason) card.append(kv('不可用原因', c.unavailable_reason));
    if (c.account) card.append(kv('账号', c.account));
    if (c.last_message_at) card.append(kv('最近消息', fmtTime(c.last_message_at)));
    if (c.checked_at) card.append(kv('检查于', c.checked_at));
    return card;
  }

  /* ---- 主渲染 ---- */
  function render(d) {
    body.replaceChildren();
    $('pm-note').textContent = '检查时间 ' + (d.checked_at || '—') + ' · 时区 ' + (d.timezone || 'Asia/Shanghai') +
      ' · 本页默认只读；编辑/撤销需显式点击并携带权限修订号，页面加载不发起任何写操作。';
    const s1 = node('section', undefined, 'pm-section');
    s1.append(node('h3', '总览'), renderSummary(d));
    body.append(s1);
    const s2 = node('section', undefined, 'pm-section');
    s2.append(node('h3', '本机服务'), renderServices(d));
    body.append(s2);
    const s3 = node('section', undefined, 'pm-section');
    s3.append(node('h3', '授权连接（' + (d.connections?.length || 0) + '）'));
    if (!d.connections?.length) s3.append(node('p', '还没有已保存的 MCP 授权连接。在“外部 Agent / MCP”中创建连接后会显示在这里。', 'pm-empty'));
    for (const c of d.connections || []) s3.append(connectionCard(c));
    body.append(s3);
    const s4 = node('section', undefined, 'pm-section');
    s4.append(node('h3', '组件能力'));
    const grid = node('div', undefined, 'pm-grid');
    for (const [key, label] of COMPONENTS) grid.append(componentCard(key, label, d.components?.[key]));
    s4.append(grid);
    body.append(s4);
    const s5 = node('section', undefined, 'pm-section');
    s5.append(node('h3', '说明'));
    s5.append(node('p', d.disclaimer || '', 'pm-sub'));
    body.append(s5);
  }

  async function load() {
    if (state.loading) return;
    state.loading = true;
    $('pm-refresh').disabled = true;
    hideBanner();
    body.replaceChildren(node('p', '正在读取授权与连接状态…', 'pm-loading'));
    try {
      const d = await api('/permissions');
      state.data = d;
      render(d);
    } catch (e) {
      state.data = null;
      body.replaceChildren(node('p', '无法连接管理接口：' + e.message + '。请确认 Tulpa 管理页后端已启动（/api/admin/*），然后点击“重新加载”。', 'pm-empty'));
      showBanner('error', '权限状态读取失败：' + e.message, true);
    } finally {
      state.loading = false;
      $('pm-refresh').disabled = false;
    }
  }

  /* ================= 权限编辑器（契约 V1.0 §3.2/§3.3） ================= */
  const SCOPE_BOOL = [
    ['send', '发送消息'], ['chat', '持续聊天'], ['media', '媒体读写'], ['prepare', '素材准备'],
    ['voice', '语音'], ['onebot', 'OneBot 控制'], ['manage', '群管理'],
    ['chat_images', '聊天图片'], ['chat_sticker_send', '发送表情'], ['chat_sticker_collect', '收集表情'],
    ['chat_reactions', '表情回应'],
  ];
  const editDialog = document.createElement('dialog');
  editDialog.id = 'permissions-edit-dialog';
  editDialog.setAttribute('aria-labelledby', 'pe-title');
  editDialog.innerHTML = `
    <div class="dialog-head"><h2 id="pe-title">编辑权限 · <span id="pe-name"></span></h2>
      <button type="button" class="icon-button" id="pe-close" aria-label="关闭">×</button></div>
    <p class="pm-sub" id="pe-rev"></p>
    <div class="pm-banner" id="pe-banner" hidden></div>
    <div class="pm-body" id="pe-body"></div>`;
  document.body.append(editDialog);
  const pe$ = id => editDialog.querySelector('#' + id);
  const peBody = pe$('pe-body'), peBanner = pe$('pe-banner');
  const checks = new Map();
  let editing = null;  // { id, name, revision, updated_at, revoked, valid, token_recoverable, scope }

  function editBanner(kind, text, retry) {
    peBanner.className = 'pm-banner pm-banner-' + kind;
    peBanner.replaceChildren(document.createTextNode(text));
    if (retry) {
      const b = node('button', '重新读取', 'quiet-button');
      b.type = 'button';
      b.onclick = () => refreshEditor();
      peBanner.append(b);
    }
    peBanner.hidden = false;
  }
  function hideEditBanner() { peBanner.hidden = true; }

  function renderEditor() {
    peBody.replaceChildren();
    if (!editing) { peBody.append(node('p', '尚未加载连接数据。', 'pm-empty')); return; }
    pe$('pe-rev').textContent = '权限修订 revision ' + editing.revision + ' · 更新于 ' + fmtTime(editing.updated_at)
      + (editing.revoked ? ' · 已撤销（编辑与撤销已禁用）' : '')
      + (!editing.revoked && editing.valid === false ? ' · 来源绑定已失效，保存以接口结果为准' : '');
    if (editing.revoked) editBanner('warn', '该连接已撤销：原 Token 已失效，编辑与撤销不可用。');
    const form = node('div', undefined, 'pm-features');
    checks.clear();
    for (const [key, label] of SCOPE_BOOL) {
      const item = node('label', undefined, 'pm-feature');
      const cb = node('input');
      cb.type = 'checkbox';
      cb.checked = !!editing.scope[key];
      cb.disabled = !!editing.revoked;
      item.append(cb, document.createTextNode(' ' + label));
      checks.set(key, cb);
      form.append(item);
    }
    peBody.append(form);
    peBody.append(node('p', '会话范围只读显示（' + (editing.scope.conversations?.length || 0) + ' 个会话）；'
      + '范围增删请使用“外部 Agent / MCP”页；保存时原样回传，不做猜测。', 'pm-sub'));
    if (editing.token_recoverable === false)
      peBody.append(node('p', 'Token 不回读：保存使用原 Token 原地更新，不新建连接、不轮换凭据。', 'pm-sub'));
    const actions = node('div');
    const saveBtn = node('button', '保存权限', 'primary-button');
    saveBtn.type = 'button';
    saveBtn.disabled = !!editing.revoked;
    saveBtn.onclick = () => savePermissions(saveBtn);
    const revokeBtn = node('button', '撤销连接', 'quiet-button');
    revokeBtn.type = 'button';
    revokeBtn.disabled = !!editing.revoked;
    revokeBtn.onclick = () => revokeConnection(revokeBtn);
    actions.append(saveBtn, revokeBtn);
    peBody.append(actions);
  }

  window.TulpaPermissions={openEditor};
  async function openEditor(connId, connName) {
    editing = null;
    pe$('pe-name').textContent = connName || connId || '—';
    hideEditBanner();
    pe$('pe-rev').textContent = '';
    peBody.replaceChildren(node('p', '正在读取连接权限（revision 与 scope）…', 'pm-loading'));
    if (dialog.open) dialog.close();   // 浏览器同时只允许一个 modal dialog
    editDialog.showModal();
    try {
      const c = await apiMcp('/connections/' + encodeURIComponent(connId));
      editing = {
        id: c.id, name: c.name || connName, revision: c.revision, updated_at: c.updated_at,
        revoked: !!c.revoked, valid: c.valid, token_recoverable: c.token_recoverable, scope: c.scope || {},
      };
      renderEditor();
    } catch (e) {
      peBody.replaceChildren(node('p', '连接权限读取失败：' + e.message + (e.code ? '（错误码 ' + e.code + '）' : '') + '。', 'pm-empty'));
      editBanner('error', '无法读取连接权限，未做任何修改。', true);
    }
  }
  async function refreshEditor() {
    if (!editing) return;
    try {
      const c = await apiMcp('/connections/' + encodeURIComponent(editing.id));
      editing = { ...editing, revision: c.revision, updated_at: c.updated_at, revoked: !!c.revoked, valid: c.valid, scope: c.scope || {} };
      renderEditor();
    } catch (e) {
      editBanner('error', '重新读取失败：' + e.message + (e.code ? '（错误码 ' + e.code + '）' : ''), true);
    }
  }

  async function savePermissions(saveBtn) {
    if (!editing || editing.revoked) return;
    // 收窄检测：任一开关从开到关 → 显式提示在途排队将被取消（契约 §3.2 规则）
    const narrowed = SCOPE_BOOL.some(([key]) => editing.scope[key] === true && !checks.get(key)?.checked);
    if (narrowed && !confirm('保存将收窄权限：在途排队动作会被取消，不再允许的持续聊天会停止；已交给 QQ 的操作不宣称撤回。\n确定保存？'))
      return;
    saveBtn.disabled = true;
    hideEditBanner();
    try {
      const payload = {
        expected_revision: editing.revision,
        platforms: editing.scope.platforms || [],
        conversations: editing.scope.conversations || [],
        start: editing.scope.start || '',
        end: editing.scope.end || '',
      };
      for (const [key] of SCOPE_BOOL) payload[key] = !!(checks.get(key)?.checked);
      const r = await apiMcp('/connections/' + encodeURIComponent(editing.id) + '/permissions', 'PUT', payload);
      // 契约 §3.2 响应：connection.revision 为新修订号；保存失败在上方 catch 如实显示
      if (r.connection) {
        editing.revision = r.connection.revision ?? editing.revision;
        editing.scope = r.connection.scope || editing.scope;
      }
      renderEditor();
      editBanner('ok', (r.note || '权限已保存；原 Token 继续有效。')
        + (r.stopped_sessions ? ' 已停止 ' + r.stopped_sessions + ' 个不再允许的会话。' : '')
        + (r.refresh?.note ? ' ' + r.refresh.note : ''));
      load();  // 刷新外层只读聚合（GET）
    } catch (e) {
      if (e.code === 'version_conflict') {
        editBanner('error', '权限已被其他入口修改（当前 revision ' + (e.currentRevision ?? '未知') + '）；已重新读取最新权限，请核对后再次保存。本次未写入。', true);
        await refreshEditor();   // 重拉不重发（契约 §3.2）
      } else {
        editBanner('error', '保存未确认：' + e.message + (e.code ? '（错误码 ' + e.code + '）' : '') + '。未写入任何权限；可核对后重试。');
      }
      renderEditor();
    } finally {
      saveBtn.disabled = !!editing?.revoked;
    }
  }

  async function revokeConnection(revokeBtn) {
    if (!editing || editing.revoked) return;
    // 契约 §3.3：撤销是独立操作；旧 Token 失效；不能撤销已完成外部操作；不可自动恢复
    if (!confirm('撤销后原 Token 立即失效，连接不可再用；已交给 QQ 的操作不宣称撤回，已产生费用不退；不可自动恢复。\n确定撤销“' + (editing.name || editing.id) + '”？'))
      return;
    revokeBtn.disabled = true;
    hideEditBanner();
    try {
      const r = await apiMcp('/connections/' + encodeURIComponent(editing.id) + '/revoke', 'POST',
        { expected_revision: editing.revision, idempotency_key: 'revoke-' + editing.id + '-' + Date.now() });
      editing.revoked = true;
      renderEditor();
      editBanner('ok', '已撤销：原 Token 已失效。' + (r.note ? ' ' + r.note : ''));
      load();
    } catch (e) {
      if (e.code === 'version_conflict') {
        editBanner('error', '权限已被其他入口修改（当前 revision ' + (e.currentRevision ?? '未知') + '）；已重新读取最新权限，请核对后再次撤销。本次未撤销。', true);
        await refreshEditor();
      } else {
        editBanner('error', '撤销未确认：' + e.message + (e.code ? '（错误码 ' + e.code + '）' : '') + '。连接未被撤销。');
      }
      renderEditor();
    } finally {
      revokeBtn.disabled = !!editing?.revoked;
    }
  }

  pe$('pe-close').onclick = () => editDialog.close();

  nav.addEventListener('click', () => {
    if (!dialog.open) dialog.showModal();
    load();
  });
  $('pm-refresh').onclick = () => load();
  $('pm-close').onclick = () => dialog.close();
  // 深链：/#permissions 直接打开本页
  if (location.hash === '#permissions') nav.click();
})();
