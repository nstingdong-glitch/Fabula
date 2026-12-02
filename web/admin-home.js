/* 管理控制台 · 基础布局与关键交互（FE-01/FE-02，任务书 GLM_前端基础控制台 V1.0）
   定位：整合入口的路由复用与布局整合，不复制后端功能，不新建第二套状态库。
   布局：顶栏（AI状态/事件接收/组件/模型/今日用量 + 常驻紧急停止）；
        左侧唯一主导航；中央当前页内容；右侧可折叠活动摘要；底部来源与模拟开关。
   真实数据来源（接口契约《contracts/底座接口契约.md》V1.2，2026-10-21 交付；contract_version="1.2"）：
   - GET /api/admin/contract          契约发现（版本与能力；进入/手动刷新/重连时查询）
   - GET /api/admin/runtime/unified   统一运行状态（ai/emergency/blockers/qq/components/dispatch/exit/inflight/unmanaged）
   - GET /api/admin/runtime/status    控制快照（急停/暂停/模式/开关）
   - GET /api/mcp/chats              群聊会话 + 事件接收器状态
   - GET /api/admin/usage/summary     今日用量
   - GET /api/admin/permissions       MCP 服务状态
   - GET /api/desktop/status          桌面/托管/配置状态
   - GET /api/admin/runtime/actions   管理动作轨迹（活动摘要）
   - GET /api/admin/usage/requests    模型请求记录（活动摘要）
   - GET /api/admin/usage/pricing     本地价格版本（价格更新时间；FE-04 用量卡）
   - GET /api/admin/components        统一组件视图（归属/托管/hooks/原生壳材料与回执；V1.2 §4.2）
   - GET /api/admin/components/ports  端口只读诊断（listening/time_wait/free；V1.2 §4.2）
   - GET /api/admin/engines          引擎注册表（V1.2 §8.2，只读）
   - GET /api/admin/dispatch          派发列表（六阶段语义区分；V1.2 §8.3，只读）
   - GET /api/admin/leases            活动租约（fencing；V1.2 §8.4，只读）
   - GET /api/admin/usage/budget      预算状态与来源覆盖（V1.2 §6.2，只读）
   - GET /api/admin/activity          活动游标（V1.2 §7.2，四来源、脱敏、稳定分页）
   - GET /api/admin/model-binding     模型绑定状态（V1.2 §5，只读，不返回密钥）
   写操作（仅紧急停止/解除/暂停恢复/组件退出/模型解绑，均显式点击触发）：
   - POST /api/admin/runtime/emergency  engage / release
   - POST /api/admin/runtime/pause/release  恢复分范围暂停
   - POST /api/admin/components/exit/prepare  退出预览（只读取令牌，不改变任何状态）
   - POST /api/admin/components/exit  退出执行（必须携带 prepare 返回的令牌；两步确认）
   - POST /api/admin/model-binding/reset/preview  解绑预览（只读取令牌，不修改配置）
   - POST /api/admin/model-binding/reset  解绑执行（必须携带预览令牌与幂等键）
   规则：
   - 紧急停止：无二次确认、不等模型、立即请求；请求不携带修订号，过期页面也不被前端阻止。
   - 停止结果以后端权威响应为准；cleanup/在途/未知如实显示，不乐观显示成功。
   - 失败显示"未确认停止"，重查状态，不自动重发；错误按契约 error_code 呈现（0.4 节）。
   - 普通恢复（暂停 release）不清急停锁存；解除急停是独立操作且需确认。
   - 进入控制台/刷新页面只做 GET，不触发任何启动动作。
   - 轮询（契约 0.6 节建议）：进入控制台后运行状态约 3s、活动约 6s、用量等慢档约 30s；
     页面隐藏时暂停轮询，恢复可见立即重拉；断线重连后全量重拉，不沿用旧缓存。
   - unmanaged[] 未纳管能力必须如实展示（契约第 9 节），不得显示为已受控；
     controller 注册后显示 partial（部分纳管，real_transport=false），未注册只显示"未纳管"；deliver 是唯一执行发送的入口，与 stop 共用序列锁；
     native_shell 材料就绪（source_found/implemented_unverified）仍不得显示完整纳管；
     两者都不得显示为已停止；exit.tracked=false 时不得显示"正在安全退出"。
   - 退出协议（V1.2 §4.3）：必须先 prepare 取令牌再 execute；blockers 非空禁止执行；warnings 必须显示；
     退出后全局暂停保留、需显式恢复；不结束 QQ/外部控制器/DSH/原生壳，不得宣称"已优雅关闭"；
     原生壳回执（desktop-shell-state/exit.json）只读展示，不得显示"壳已确认退出"。
   - 派发六阶段（V1.2 §8.1）：transmit 仅签发短时准入（状态仍 PERMITTED、may_send=false），
     start 在发送入口消费准入后才 TRANSMITTING（may_send=true）；准入/许可都不等于已发送；
     TRANSMITTING 不可撤回且不代表已送达（real_transport=false）；UNKNOWN 不自动重试。
   - 端口诊断（V1.2 §4.2）：netstat 不可用时 state=unknown/bindable=null，不得显示"可重启"。
   - 顶栏优先用 /unified 渲染（契约 2.1 迁移建议）；/status 供详细开关与暂停列表。
   - 模拟模式（mock）：仅演示布局与交互流程，不调用任何后端；全局红字标记，
     与真实状态隔离，不写入任何真实配置（仅 localStorage 显示偏好）。 */
'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const node = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (text !== undefined && text !== null) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  };
  const fmtTime = ts => ts ? new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false }) : '—';
  const fmtNum = v => (v === null || v === undefined) ? '未知' : Number(v).toLocaleString('zh-CN');
  const fmtCost = (v, cur) => (v === null || v === undefined) ? '未知' : (cur || '币种未知') + ' ' + Number(v).toFixed(4);
  const MONEY_SIGNS = { CNY: '¥', USD: '$', EUR: '€', GBP: '£', JPY: '¥' };
  const fmtMoney = (v, cur) => {
    if (v === null || v === undefined || !Number.isFinite(Number(v))) return '未知';
    const sign = MONEY_SIGNS[cur] || '';
    const text = Number(v).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 4 });
    return sign ? sign + text : text + ' ' + (cur || '');
  };
  const uuid = () => (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + '-' + Math.random().toString(16).slice(2));
  const MOCK_KEY = 'tulpa-fe-mock';
  const ASIDE_KEY = 'tulpa-fe-aside';
  const STALE_MS = 90000;

  async function api(base, path, method, body) {
    const r = await fetch(base + path, {
      method: method || 'GET', cache: 'no-store',
      headers: { 'Content-Type': 'application/json', 'x-tulpa-ui': '1', 'x-chatweave-ui': '1' },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(30000),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      const err = new Error(typeof d.detail === 'string' ? d.detail : '请求未完成（HTTP ' + r.status + '）');
      err.status = r.status;
      // 契约 0.4：前端只依赖 error_code，不解析后端英文异常文本拼接授权判断
      if (d.error_code) err.code = d.error_code;
      if (d.current_revision !== undefined && d.current_revision !== null) err.currentRevision = d.current_revision;
      throw err;
    }
    return d;
  }
  const apiAdmin = (path, method, body) => api('/api/admin', path, method, body);
  const apiRt = (path, method, body) => api('/api/admin/runtime', path, method, body);
  const apiMcp = (path, method, body) => api('/api/mcp', path, method, body);
  const apiDesktop = (path, method, body) => api('/api/desktop', path, method, body);

  /* ---------- 共享状态（仅显示缓存，每次进入/刷新重新拉取；不是第二套运行状态库） ---------- */
  const state = {
    rt: null, rtErr: null, chats: null, chatsErr: null, usage: null, usageErr: null,
    perm: null, permErr: null, desktop: null, deskErr: null,
    pricing: null, pricingErr: null,
    actions: null, actionsErr: null, requests: null, requestsErr: null,
    contract: null, contractErr: null, uni: null, uniErr: null,
    components: null, componentsErr: null, ports: null, portsErr: null,
    engines: null, enginesErr: null, permits: null, permitsErr: null,
    leases: null, leasesErr: null,
    budget: null, budgetErr: null, activity: null, activityErr: null,
    activityLoading: false, binding: null, bindingErr: null, controller: null, controllerErr: null,
    onboard: null, onboardErr: null, daily: null, dailyErr: null,
    exitPreview: null, exitReport: null,  // 本次会话的退出预览/执行报告（渲染层状态，非运行状态库）
    lastUpdate: 0, mock: false, page: 'overview', generation: 0,
  };

  /* ---------- 一级导航（“头手足躯体”旁必须带具体功能名） ---------- */
  const NAV = [
    { id: 'overview', title: '总览', sub: '群聊 · 状态 · 最近动态', icon: 'home' },
    { id: 'world', title: '小世界', sub: '房间 · 天气 · 投喂互动', icon: 'world' },
    { id: 'head', title: '认知与人格', sub: '模型 · 人格 · 记忆 · 接话', icon: 'head' },
    { id: 'hand', title: '感知与行动', sub: '网络搜索 · 本地表情 · 自动保存', icon: 'hand' },
    { id: 'foot', title: '活动与社交', sub: '消息 · 对象限制 · 群授权', icon: 'foot' },
    { id: 'body', title: '运行与维护', sub: '连接 · 组件 · 用量 · 日志', icon: 'body' },
    { id: 'thoughts', title: '思维链', sub: '思考 · 工具 · 决策原因', icon: 'thoughts' },
    { id: 'settings', title: '系统与外观', sub: '主人 · 桌面偏好 · 关于', icon: 'settings' },
  ];

  /* ---------- 旧入口复用（点击转发到既有按钮/事件，不复制实现；目标不存在时如实提示） ---------- */
  function openLegacy(id) {
    const target = $(id);
    if (target) { target.click(); return; }
    toastHint('未找到入口 #' + id + '（当前模式可能不可用）');
  }
  function openModelSettings(section) {
    window.dispatchEvent(new CustomEvent('tulpa-open-settings', { detail: section ? { section } : {} }));
  }
  let toastTimer = null;
  function toastHint(text) {
    const t = $('toast');
    if (!t) return;
    t.textContent = text;
    t.hidden = false;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, 4000);
  }

  /* ---------- 视图构建 ---------- */
  const shell = document.createElement('section');
  shell.id = 'admin-shell';
  shell.className = 'ah-shell';
  shell.hidden = true;
  shell.setAttribute('aria-label', 'Fabula 控制台');
  shell.innerHTML = `
    <header class="ah-topbar">
      <span class="ah-brand"><img data-appearance-brand src="/ui/claude-icon.png" alt="" width="28" height="28"><b>Fabula</b><span class="ah-theme-label">Claude 暖橙</span></span>
      <button type="button" class="ah-back" id="ah-back">总览</button><button type="button" class="ah-back" id="ah-history">消息活动</button>
      <div class="ah-status-strip" id="ah-strip" aria-live="polite"></div>
      <div class="ah-actions">
        <button type="button" class="ah-release" id="ah-release" hidden>解除急停</button>
        <button type="button" class="ah-estop" id="ah-estop" title="立即发送认证停止请求；不等模型、无二次确认。在途结果以真实回执为准。">紧急停止</button>
      </div>
    </header>
    <div class="ah-layout">
      <nav class="ah-nav" id="ah-nav" aria-label="主导航"></nav>
      <section class="ah-center"><main class="ah-main" id="ah-main"></main><section id="ah-maintenance-host" hidden aria-label="运行与维护正式内容"></section><div id="ah-chat-host" hidden></div></section>
      <aside class="ah-aside" id="ah-aside" aria-label="实时活动摘要"></aside>
    </div>
    <footer class="ah-footbar">
      <span id="ah-lastupdate"></span>
      <span id="ah-stale" class="ah-stale" hidden>数据可能过期，请刷新</span>
      <span id="ah-offline" class="ah-stale" hidden>连接断开，正在重试…</span>
      <span id="ah-contract" title="后端接口契约版本（/api/admin/contract）"></span>
      <span class="ah-footnote">状态来自本机 · 未知信息如实显示</span>
      <label><input type="checkbox" id="ah-mock-toggle">模拟模式（演示布局，不调用后端）</label>
      <button type="button" class="ah-btn" id="ah-aside-toggle">活动摘要</button>
      <button type="button" class="ah-btn" id="ah-refresh">刷新</button>
    </footer>`;
  document.body.append(shell);
  const originalShell = document.querySelector ? document.querySelector('.shell') : null;
  const workspace = document.querySelector ? document.querySelector('.workspace') : null;
  const oldSidebar = $('sidebar');
  const historyDialog = document.createElement('dialog');
  historyDialog.id = 'ah-history-dialog';
  historyDialog.className = 'wide-dialog ah-history-dialog';
  historyDialog.setAttribute('aria-label', '会话与工作区列表');
  const historyHeader = node('div', null, 'dialog-head');
  historyHeader.append(node('h2', '会话与工作区'));
  const closeHistory = node('button', '关闭', 'ah-btn');
  closeHistory.onclick = () => historyDialog.close();
  historyHeader.append(closeHistory);
  historyDialog.append(historyHeader);
  document.body.append(historyDialog);

  function mountChat() {
    if (workspace) $('ah-chat-host').append(workspace);
    if (oldSidebar) historyDialog.append(oldSidebar);
  }
  function openHistory() {
    mountChat();
    if (!historyDialog.open) historyDialog.showModal();
  }
  function openConsole(tab) {
    if (window.TulpaConsole && window.TulpaConsole.open) { window.TulpaConsole.open(tab); return; }
    openLegacy('open-console');
    const button = document.querySelector && document.querySelector('.cs-tab[data-page="' + tab + '"]');
    if (button) button.click();
  }
  function navigate(page, updateHash = true) {
    shell.classList.remove('stage-full-chat');
    const formalGroup = window.TulpaFormalPages?.groupFor(page);
    if (formalGroup) { state.detail = page; state.maintenance = null; page = formalGroup; }
    else { state.detail = null; }
    if (page === 'runtime' || page === 'usage') { state.maintenance = page; page = 'body'; }
    else if (page === 'body') state.maintenance = null;
    if (!NAV.some(n => n.id === page)) return;
    const wasHidden = shell.hidden;
    mountChat();
    shell.hidden = false;
    document.body.classList.add('tulpa-navigation-active');
    const prevPage = state.page;
    state.page = page;
    if (page === 'world' && prevPage !== 'world') shell.dataset.worldAside = 'closed';
    renderNav(); renderPage(); renderAside();
    if (wasHidden) { loadAll().then(renderAll); if (!state.mock) startPolling(); }
    if (updateHash && window.history && typeof window.history.pushState === 'function') {
      const hash = '#tulpa/' + page + (state.detail ? '/' + state.detail : page === 'body' && state.maintenance ? '/' + state.maintenance : '');
      if (location.hash !== hash) window.history.pushState(null, '', hash);
    }
    if (page === 'overview' && $('question')) $('question').focus({ preventScroll: true });
  }
  const legacyRoutes = { permissions: 'foot', personas: 'head', usage: 'body', overview: 'body', console: 'body', dice: 'head', master: 'settings', thoughts: 'thoughts' };
  function readRoute(openDetail) {
    const match = /^#tulpa\/(overview|world|head|hand|foot|body|thoughts|settings)(?:\/([a-z-]+))?$/.exec(location.hash);
    const old = location.hash.slice(1);
    if (match) { state.page = match[1]; state.detail = window.TulpaFormalPages?.groupFor(match[2]) === match[1] ? match[2] : null; state.maintenance = match[1] === 'body' && ['runtime','usage'].includes(match[2]) ? match[2] : null; }
    else if (legacyRoutes[old]) { state.page = legacyRoutes[old]; state.detail = ({permissions:'permissions',personas:'personas',dice:'emotion',master:'master'})[old] || null; state.maintenance = old === 'usage' ? 'usage' : ['console','overview'].includes(old) ? 'runtime' : null; }
    mountChat();
    if (openDetail && legacyRoutes[old]) {
      if (['permissions', 'personas', 'usage'].includes(old)) openLegacy('open-' + old);
      else openConsole(old);
    }
  }
  if (typeof window.addEventListener === 'function') window.addEventListener('hashchange', () => {
    readRoute(true); renderNav(); renderPage();
  });
  if (typeof document.addEventListener === 'function') document.addEventListener('click', event => {
    const target = event.target && event.target.closest ? event.target.closest('button,a') : null;
    if (!target) return;
    const local = ['new-chat', 'new-workspace', 'search-history'].includes(target.id)
      || (target.closest && target.closest('#history-list, #workspace-list, #watch-sidebar'));
    if (local) {
      if (historyDialog.open && target.id !== 'search-history') historyDialog.close();
      navigate(target.closest('#workspace-list') ? 'workspace' : 'overview');
      if(target.closest('#history-list')||target.id==='new-chat')void window.TulpaLocalChat.open();
    }
  }, true);
  mountChat();

  const NAV_ICONS = {
    home: '<svg viewBox="0 0 24 24"><path d="m3 10 9-7 9 7v10H3Z"/><path d="M9 20v-7h6v7"/></svg>',
    world: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M3.6 9h16.8M3.6 15h16.8"/><path d="M12 3a13.5 13.5 0 0 0 0 18M12 3a13.5 13.5 0 0 1 0 18"/></svg>',
    head: '<svg viewBox="0 0 24 24"><path d="M8 21v-5C2 12 5 3 12 3c5 0 7 4 7 7l2 3h-3v5h-5v3"/><path d="M10 7c3-2 6 2 3 4"/></svg>',
    hand: '<svg viewBox="0 0 24 24"><path d="M8 12V5c0-2 3-2 3 0v6-8c0-2 3-2 3 0v8-6c0-2 3-2 3 0v7-4c0-2 3-2 3 0v7c0 8-10 9-13 4l-4-5c-1-2 1-4 3-2l2 2"/></svg>',
    foot: '<svg viewBox="0 0 24 24"><ellipse cx="9" cy="14" rx="4" ry="7" transform="rotate(25 9 14)"/><circle cx="15" cy="4" r="2"/><circle cx="19" cy="7" r="1.5"/></svg>',
    body: '<svg viewBox="0 0 24 24"><path d="m8 3-5 5 3 5 2-2-1 10h10l-1-10 2 2 3-5-5-5c0 5-8 5-8 0Z"/></svg>',
    thoughts: '<svg viewBox="0 0 24 24"><circle cx="6" cy="7" r="2.2"/><circle cx="18" cy="7" r="2.2"/><circle cx="12" cy="18" r="2.2"/><path d="M8.1 7h7.8M7.3 9l3.7 7M16.7 9 13 16"/></svg>',
    settings: '<svg viewBox="0 0 24 24"><path d="m9 3-1 3-3 1 1 4-2 2 2 4 3-1 2 3 4-1 1-3 3-1-1-4 2-2-2-4-3 1-2-3Z"/><circle cx="12" cy="11" r="3"/></svg>',
  };

  NAV.forEach(item => {
    const b = node('button', null, 'ah-nav-item');
    b.type = 'button';
    b.dataset.page = item.id;
    b.setAttribute('aria-label', item.title);
    const label = node('div', null, 'ah-nav-label');
    label.append(node('b', item.title), node('span', item.sub));
    const icon = node('span', null, 'ah-nav-icon');
    icon.setAttribute('aria-hidden', 'true');
    icon.innerHTML = NAV_ICONS[item.icon];
    b.append(icon, label);
    b.onclick = () => navigate(item.id);
    $('ah-nav').append(b);
  });
  const navFoot = node('div', null, 'gpt-nav-foot');
  navFoot.append(node('b', 'Fabula'), node('span', '与美好的对话'), node('span', '一直在发生。'));
  $('ah-nav').append(navFoot);

  function renderNav() {
    [...$('ah-nav').querySelectorAll('button')].forEach(b =>
      b.setAttribute('aria-current', b.dataset.page === state.page ? 'page' : 'false'));
  }

  /* ---------- 数据加载（进入视图/手动刷新时 GET；失败降级显示，不伪造） ---------- */
  let loading = null;
  async function loadAll() {
    if (loading) { await loading; return; }
    const gen = ++state.generation;
    if (state.mock) { renderAll(); return; }
    const pending = loadAllOnce();
    loading = pending;
    try { await pending; } finally { if (loading === pending) loading = null; }
    if (gen !== state.generation) return;
    renderAll();
  }
  async function loadAllOnce() {
    const daily = apiAdmin('/daily/status').then(v=>{state.daily=v;state.dailyErr=null;},e=>{state.daily=null;state.dailyErr=e.message;});
    const controller = apiDesktop('/controller').then(v => { state.controller = v; state.controllerErr = null; }, e => { state.controller = null; state.controllerErr = e.message; });
    const [uni, contract, rt, chats, usage, perm, desk, actions, requests, pricing,
      components, ports, engines, permits, leases, budget, activity, binding, onboard] = await Promise.allSettled([
      apiRt('/unified'), apiAdmin('/contract'), apiRt('/status'), apiMcp('/chats'),
      apiAdmin('/usage/summary'), apiAdmin('/permissions'), apiDesktop('/status'),
      apiRt('/actions?limit=10'), apiAdmin('/usage/requests?limit=5'), apiAdmin('/usage/pricing'),
      Promise.resolve(null), Promise.resolve(null), apiAdmin('/engines'),
      apiAdmin('/dispatch?limit=20'), apiAdmin('/leases'),
      apiAdmin('/usage/budget'), apiAdmin(activityQuery(null)), apiAdmin('/model-binding'),
      apiDesktop('/start'),
    ]);
    apply(uni, 'uni', 'uniErr');
    apply(contract, 'contract', 'contractErr');
    apply(rt, 'rt', 'rtErr');
    apply(chats, 'chats');
    apply(usage, 'usage', 'usageErr');
    apply(perm, 'perm', 'permErr');
    apply(desk, 'desktop', 'deskErr');
    apply(actions, 'actions', 'actionsErr');
    apply(requests, 'requests', 'requestsErr');
    apply(pricing, 'pricing', 'pricingErr');
    apply(components, 'components', 'componentsErr');
    apply(ports, 'ports', 'portsErr');
    apply(engines, 'engines', 'enginesErr');
    apply(permits, 'permits', 'permitsErr');
    apply(leases, 'leases', 'leasesErr');
    apply(budget, 'budget', 'budgetErr');
    apply(activity, 'activity', 'activityErr');
    apply(binding, 'binding', 'bindingErr');
    apply(onboard, 'onboard', 'onboardErr');
    await Promise.all([controller,daily]);
    state.lastUpdate = Date.now();
  }
  function apply(p, key, errKey) {
    if (p.status === 'fulfilled') { state[key] = p.value; state[errKey || key + 'Err'] = null; }
    else {
      // Historical records remain inspectable with an explicit stale/error
      // banner. Live state and counters must never masquerade as a fresh read.
      if (!['activity', 'actions', 'requests'].includes(key)) state[key] = null;
      state[errKey || key + 'Err'] = p.reason && p.reason.message ? p.reason.message : '请求失败';
    }
  }

  /* ---------- 模拟数据（仅 mock 模式；显示布局用，明确标注，与真实配置隔离） ---------- */
  const MOCK = {
    rt: { emergency: true, emergency_by: '演示', emergency_reason: '模拟模式演示数据', emergency_since: Math.floor(Date.now() / 1000) - 600,
      mode: 'observe', mode_updated: Math.floor(Date.now() / 1000) - 1800, mode_by: '演示',
      revision: 0, updated: Math.floor(Date.now() / 1000), pauses: [{ scope_type: 'group', scope_id: '10086', reason: '模拟暂停', until: 0, operator: '演示' }], queue: [] },
    chats: { sessions: [], receiver: { state: 'offline' } },
    usage: { timezone: 'Asia/Shanghai', generated_at: '2026-10-21T20:10:00+08:00', currency: 'CNY',
      summary: { today: { requests: 12, records: 12, input_tokens: 21000, output_tokens: 13500,
        total_tokens: 34500, tokens_partial: true, incomplete_records: 2, unknown_request_records: 1,
        unpriced_records: 1, partial_cost_records: 0, cost_complete: false, pending_records: 1,
        failed_records: 1, estimated_cost: 0.21, currency: 'CNY' } },
      coverage: { start: '2026-10-21T00:00:00+08:00',
        components: [{ id: 'native_agent', label: 'Tulpa 原生对话 Agent', state: 'available', source: '演示来源' }],
        unsupported: [{ id: 'external_model', label: '外部模型请求', state: 'partial', reason: '模拟：外部 Agent 调用不可见' }],
        note: '模拟口径：演示实际/估算/未知分列与覆盖缺口展示。' } },
    pricing: { currency: 'CNY', updated_at: '2026-10-21T18:00:00+08:00',
      revisions: [{ effective_from: '2026-10-01T00:00:00+08:00', models: ['*'], input_per_m: 4, output_per_m: 12, note: '演示价格' }] },
    perm: { mcp: { running: false, url: '' } },
    desktop: { settings: { model: '演示模型' }, managed: { phase: 'mock' }, version: 'MOCK' },
    actions: { actions: [{ id: 'mock-1', state: 'CANCEL_REQUESTED', category: 'send_message', conversation_id: 'qq:10086', updated: Math.floor(Date.now() / 1000) - 60 }] },
    requests: { items: [{ at: Math.floor(Date.now() / 1000) - 120, component: '演示请求', model: '演示模型', total_tokens: 1200, estimated_cost: 0.01, currency: 'CNY', usage_state: 'unknown' }] },
    contract: { contract_version: '1.2', baseline: 'B0-20261021-cbef025abc6d', generated_at: '2026-10-21T20:10:00+08:00',
      capabilities: { runtime_unified_status: true, permission_revision: true, idempotent_control: true,
        engine_registry: true, dispatch_permits: true, dispatch_admission: true, stop_dispatch_boundary: true,
        transport_gateway: true,
        activity_leases: true, component_exit_protocol: true, port_diagnostics: true,
        budget_policy: true, budget_topup: true, budget_producer: true, budget_reservation: false,
        activity_cursor: true, model_unbind: true,
        simulated_transport: true, real_transport: false, native_shell_managed_exit: false },
      notes: ['模拟契约数据（V1.2）'] },
    uni: { contract_version: '1.2', generated_at: '2026-10-21T20:10:00+08:00', revision: 0,
      ai: { intent: 'observe', state: 'stopped' },
      emergency: { engaged: true, since: Math.floor(Date.now() / 1000) - 600, by: '演示', reason: '模拟急停' },
      blockers: [
        { code: 'emergency_stop', label: '全局急停', scope: 'global', source: 'runtime_control', since: Math.floor(Date.now() / 1000) - 600, reason: '模拟模式演示数据', clearable_by: 'explicit_release' },
        { code: 'paused', label: '分范围暂停', scope: 'group', source: 'runtime_control', since: Math.floor(Date.now() / 1000) - 300, reason: '群 10086 模拟暂停', clearable_by: 'pause_release' },
      ],
      qq: { state: 'offline', account: '', source: 'event_receiver_not_connected', checked_at: '2026-10-21T20:10:00+08:00' },
      components: [
        { id: 'tulpa_mcp', state: 'stopped', phase: 'off', owned: true, ownership: 'owned', pid: null, reason: '模拟：MCP 服务未启动', source: 'app.state.tulpa_mcp' },
        { id: 'snowluma', state: 'unknown', phase: 'unknown', owned: false, ownership: 'unknown', pid: null, reason: '模拟：未读取托管状态', source: 'snowluma_managed' },
        { id: 'controller', state: 'partial', phase: 'registered', owned: false, registered: true, engines: 1, real_transport: false, reason: '模拟：引擎已注册，真实传输未验证（partial）', source: 'src/controller' },
      ],
      exit: { phase: 'idle', tracked: false, updated: 0, reason: '模拟：尚未执行组件退出；不能据此声称任何组件已停止。', residual: false },
      dispatch: { available: true, engines: 1, active_engines: 1, stale_engines: 0, retired_engines: 0,
        permits_open: 1, reserved: 1, permitted: 0, transmitting: 0, unknown: 0, active_leases: 1,
        stages: ['check', 'reserve', 'permit', 'admission', 'transmit_enter', 'receipt'],
        permit_states: ['RESERVED', 'PERMITTED', 'TRANSMITTING', 'DONE', 'FAILED', 'UNKNOWN', 'CANCELLED', 'EXPIRED'],
        admission: { required: true, ttl_seconds: 10, issue_stage: 'admission', start_stage: 'transmit_enter',
          start_route: '/api/admin/dispatch/{permit_id}/start', stop_cancels_unconsumed: true, replay_never_sends: true },
        real_transport: false, generated_at: '2026-10-21T20:10:00+08:00' },
      inflight: { actions: 1, operations: 0, unknown: 1, sessions: 0, plans: 0 },
      queue: { sessions: [], plans: [], operations: [], counts: { sessions: 0, plans: 0, operations: 0 } },
      unmanaged: [
        { id: 'controller', label: '独立群聊控制器', state: 'partial', coverage: 'partial', registered: true, engines: 1, real_transport: false, reason: '模拟：引擎已注册（partial），真实发送未验证，不能由本状态证明已停止' },
        { id: 'external_model', state: 'unmanaged', reason: '模拟：外部 Agent 模型请求不可见' },
        { id: 'dsh', state: 'unmanaged', reason: '模拟：DSH 任务进程未接入' },
        { id: 'native_shell', label: '原生桌面壳', state: 'partial', coverage: 'partial', materials_ready: true, protocol_verified: false, managed_exit: false, reason: '模拟：壳源码已在工作区，退出/恢复协议已写入源码但未真机验收' },
        { id: 'native_memory', state: 'unmanaged', reason: '模拟：原生记忆未接入统一 Runtime' },
      ],
      notes: ['模拟：窗口可见性不代表 AI 正在运行。'] },
    /* V1.2 §4.2/§8 mock：组件归属 / 端口诊断 / 引擎注册表 / 派发许可 / 活动租约 */
    components: { ownership: { ownership: 'owned', owned: true, managed: true, instance: 'mock-inst', generation: 1,
        pid: 1234, recorded_pid: 1234, folder: 'D:/mock/snowluma', phase: 'running', enabled: true, mode: 'auto',
        hooks: { present: true, pids: [1234], error: '' }, reason: '模拟：托管核验一致', checked_at: 1792584000 },
      managed: { phase: 'running' },
      exit: null,
      native_shell: { materials: [
          { id: 'csharp_source', label: '原生 C# 壳源码', required: true, status: 'source_found', available: true, verified_in_source: false },
          { id: 'exit_handshake', label: '原生退出握手', required: true, status: 'implemented_unverified', available: true, verified_in_source: true },
          { id: 'restart_hook', label: '下次启动恢复钩子', required: true, status: 'implemented_unverified', available: true, verified_in_source: true },
          { id: 'single_instance_mutex', label: '单实例互斥', required: true, status: 'implemented_unverified', available: true, verified_in_source: true }],
        available: false, materials_ready: true, source_found: true, protocol_verified: false,
        receipt: { source: 'data', state: null, exit: null } },
      unmanaged: [{ id: 'controller', state: 'partial', coverage: 'partial', registered: true, reason: '模拟：引擎已注册（partial），真实发送未验证' }],
      note: '模拟组件归属（V1.2 §4.2）：未安装托管时 instance/generation/pid 缺省，前端不推断。' },
    ports: { schema: 1, checked_at: 1792584000,
      ports: [{ port: 3000, state: 'listening', listening: true, pids: [1234], bindable: false, restartable: false,
        note: '模拟：端口正在监听，不能作为新实例端口' }],
      error: '', source: 'netstat -ano -p tcp', bind_probed: true,
      note: '模拟端口诊断（V1.2 §4.2）：只读，不结束进程。' },
    engines: { engines: [{ id: 'eng_mock', name: '模拟引擎', kind: 'controller', instance: 'mock-1', generation: 1,
        state: 'active', health: { fresh: true, heartbeat_age: 1.2, expires_in: 13.8 },
        capabilities: { send: true, receive: true }, registered_at: 1792584000, heartbeat_at: 1792584000,
        expires_at: 1792584015, ttl_seconds: 15, authorization_revision: '5', runtime_revision: 7, open_permits: 1 }],
      total: 1, active: 1, stale: 0, retired: 0, kinds: ['controller'],
      note: '模拟引擎注册表（V1.2 §8.2）：心跳只证明实例仍在线。' },
    permits: { permits: [{ id: 'dsp_mock', engine_id: 'eng_mock', account: '10001', conversation: 'qq:group:1001',
        action: 'send_reply', category: 'send', automatic: true, state: 'RESERVED', lease_fencing: '7',
        created: 1792584000, expires: 1792584060, transmit_at: 0, receipt_at: 0, retry_allowed: false,
        stage_note: '模拟：数据库预留不等于已经开始传输。' }],
      total: 1, offset: 0, limit: 20, has_more: false,
      stage_order: ['check', 'reserve', 'permit', 'admission', 'transmit_enter', 'receipt'],
      note: '模拟派发列表（V1.2 §8.3）。' },
    leases: { leases: [{ account: '10001', conversation: 'qq:group:1001', engine_id: 'eng_mock', engine_name: '模拟引擎',
        generation: 1, fencing_token: '7', acquired: 1792584000, expires_at: 1792584020, active: true }],
      total: 1, active: 1, note: '模拟活动租约（V1.2 §8.4）。' },
    budget: { contract_version: '1.2', generated_at: '2026-10-21T20:10:00+08:00', timezone: 'Asia/Shanghai',
      policy: { daily_tokens: 1000000, timezone: 'Asia/Shanghai', auto_topup: false, revision: 3, updated_at: 1792584000 },
      window: { start: '2026-10-21T00:00:00+08:00', end: '2026-10-22T00:00:00+08:00',
        start_ts: 1792569600, end_ts: 1792656000 },
      usage: { actual_tokens: 34500, estimated_tokens: 0, reserved_tokens: 0, pending_tokens: 0,
        unknown_tokens: 0, records: 12, reservation_rows: 0 },
      topups: { tokens: 0, count: 0, effective_daily_tokens: 1000000 },
      remaining_tokens: 965500,
      sources: [{ id: 'native_agent', label: 'Tulpa 原生对话 Agent', state: 'managed_partial', coverage: 'partial',
        reason: '模拟：已有落盘用量，模型调用未全部接入预算预留。' }],
      notes: ['模拟：预留只统计真实预留表；未接入部分不伪造覆盖。'] },
    activity: { items: [
        { id: 'action:mock-1', at: Math.floor(Date.now() / 1000) - 60, at_iso: '2026-10-21 20:09:00',
          source: 'runtime', level: 'info', result: 'ok', event_id: '', task_id: '', call_id: '',
          summary: '发送：发送完成', detail: { kind: 'action', category: 'send_message', state: 'SUCCEEDED' } },
        { id: 'usage:mock-1', at: Math.floor(Date.now() / 1000) - 120, at_iso: '2026-10-21 20:08:00',
          source: 'usage', level: 'warn', result: 'unknown', event_id: '', task_id: '', call_id: 'mock-call',
          summary: '模型请求：unknown', detail: { component: '演示请求', total_tokens: 1200 } }],
      next_cursor: 'mock-next', has_more: true, count: 2, contract_version: '1.2',
      generated_at: '2026-10-21T20:10:00+08:00',
      filters: { source: null, level: null, result: null, event_id: null, task_id: null, call_id: null, limit: 20 },
      note: '模拟活动游标（四来源，已脱敏）。' },
    binding: { contract_version: '1.2', generated_at: '2026-10-21T20:10:00+08:00',
      target: 'D:/mock/.env', env_exists: true, api_base: 'https://api.example.com', model: '演示模型',
      has_api_key: true, api_key_source: 'dotenv', runtime_env_override: false,
      agent_options: {}, agent_options_error: null, test_state: 'unknown',
      warnings: [], note: '模拟：只读取配置，未发起模型请求。' },
  };

  /* ---------- 渲染（renderShell 不重建中央页面，供轮询刷新顶栏/侧栏/底栏，不打断用户操作） ---------- */
  document.addEventListener('fabula-theme-applied',()=>renderAside());
  function renderAll() { renderTopbar(); renderPage(); renderAside(); renderFootbar(); window.TulpaStage?.refresh(); window.TulpaWorldStage?.refresh(); }
  function renderConnectionStatus() {
    if (state.mock) return;
    const on = state.onboard, managed = on?.managed;
    const phase = $('ah-connection-state'), component = $('ah-connection-snowluma'), driver = $('ah-connection-driver');
    if (phase) phase.textContent = state.onboardErr ? '接入状态读取失败' : on?.connection_message || '未采集';
    if (component) component.textContent = state.onboardErr ? '状态读取失败' : managed ? [managed.phase_label, managed.message].filter(Boolean).join(' · ') : '未采集';
    if (driver) driver.textContent = state.controllerErr ? '读取失败' : state.controller ? state.controller.phase + (state.controller.running ? ' · 运行中' : ' · 未运行') : '未采集';
  }
  function renderShell() { renderTopbar(); renderAside(); renderFootbar(); renderConnectionStatus(); renderStageFooter(document.querySelector('#character-stage .stage-viewport')); if (window.TulpaConsole) window.TulpaConsole.snapshot(state.rt, state.chats, state.controller); }

  /* 契约 2.1：ai.state / qq.state / 组件 / 退出 阶段枚举的显示映射 */
  const AI_STATE = { stopped: '已停止', paused: '已暂停', restricted: '受限运行', active: '活动中', idle: '空闲' };
  const AI_DOT = { stopped: 'err', paused: 'warn', restricted: 'warn', active: 'ok', idle: 'ok' };
  const QQ_STATE = { online: '在线', offline: '离线', unknown: '未知', revoked: '已撤销' };
  function activeReceiver() {
    return !state.mock && state.controller?.settings?.enabled
      ? state.controller.receiver || {state:'stopped'} : (state.mock ? MOCK.chats : state.chats)?.receiver;
  }
  const COMP_STATE = { running: '运行中', stopped: '已停止', degraded: '降级', unknown: '未知', external: '外部', unmanaged: '未纳管', partial: '部分纳管' };
  const COMP_NAME = { tulpa_mcp: 'MCP 服务（tulpa_mcp）', snowluma: 'SnowLuma（托管）', controller: '外部控制器（qq-controller）', external_model: '外部模型请求', dsh: 'DSH 任务进程', native_shell: '原生桌面壳（C#）' };
  const UNMANAGED_NAME = { controller: '外部控制器（qq-controller）', external_model: '外部模型请求', dsh: 'DSH 任务进程', native_memory: '原生记忆', native_shell: '原生桌面壳（C#）' };

  /* 契约 V1.1 显示映射（§2.1 归属 / §4.2 端口 / §4.3 退出 / §8 派发与租约） */
  const OWNERSHIP_STATE = { owned: '受管且核验一致', stale_record: '托管记录过期（进程不可核验，不结束进程）', external: '外部接入管道（未纳管，不操作）', absent: '无托管记录', unknown: '归属不可读（禁止据此启停）' };
  const EXIT_PHASE = { idle: '无报告（未执行过退出）', completed: '已完成且无残留', partial: '部分完成（有错误/残留/未排空）', failed: '取消或注销失败', unknown: '结果无法确认' };
  const EXIT_STEP = { confirm: '确认令牌', stop_new_tasks: '阻止新任务', retire_engines: '注销引擎', wait_inflight: '等待在途', stop_managed: '停止受管实例', ports: '端口诊断', write_report: '写退出报告' };
  const EXIT_WARNING = { stale_owner_record: '托管记录过期', inflight_work: '存在在途工作', open_permits: '存在开放预留', transmitting: '存在传输中派发（不可撤回）' };
  const EXIT_ERR = {
    confirm_required: '退出确认令牌缺失，请重新预览。',
    confirm_invalid: '退出确认令牌格式错误，请重新预览。',
    confirm_expired: '退出确认令牌已过期，请重新预览。',
    state_changed: '预览后运行/托管/端口已变化，请重新预览并确认。',
    exit_busy: '退出协议正在执行，等待本轮报告，不重复执行。',
    ownership_unknown: '归属不可读，不执行退出，请先人工处理。',
    external_service: '外部 SnowLuma/OneBot 实例未纳管，不执行退出，请先人工处理。',
  };
  const PERMIT_STATE = { RESERVED: '已预留（数据库预留，未开始传输）', PERMITTED: '已许可（含已签发准入，≠已发送）', TRANSMITTING: '传输中（准入已消费，不可撤回，≠已送达）', DONE: '完成', FAILED: '失败', UNKNOWN: '结果未知（不自动重试）', CANCELLED: '已取消', EXPIRED: '已过期' };
  const ENGINE_STATE = { active: '活跃', stale: '心跳过期（拒绝新自动动作）', retired: '已注销' };
  const ENGINE_KIND = { controller: '控制器', adapter: '适配器', mcp_host: 'MCP 宿主', dsh: 'DSH', test: '测试' };
  const PORT_STATE = { listening: '监听中', time_wait: '等待回收（TIME_WAIT）', free: '空闲', other: '其他', unknown: '未知' };
  /* 契约 V1.2 §4.2.1：原生壳材料四态；available=false / protocol_verified=false 恒成立 */
  const NATIVE_SHELL_STATUS = { missing: '材料缺失', source_found: '源码已找到', not_implemented: '协议未实现', implemented_unverified: '协议已写入源码（未真机验收）' };

  function chip(label, text, dotCls) {
    const chip = node('span', null, 'ah-chip');
    const dot = node('i', null, 'ah-dot ' + (dotCls || ''));
    chip.append(dot, node('b', label), document.createTextNode(text));
    return chip;
  }
  function mockTag() { return node('span', '模拟', 'ah-mock-tag'); }

  /* 顶栏签名：数据未变时跳过 DOM 更新；仅文本变化时就地改写文本节点 */
  let topbarSig = null, topbarStruct = null, topbarChipRefs = null;
  function renderTopbar() {
    const strip = $('ah-strip');
    const rt = state.mock ? MOCK.rt : state.rt;
    const uni = state.mock ? MOCK.uni : state.uni;
    const chats = state.mock ? MOCK.chats : state.chats;
    const usage = state.mock ? MOCK.usage : state.usage;
    const desk = state.mock ? MOCK.desktop : state.desktop;
    const today = usage && usage.summary ? usage.summary.today : null;
    const blockerCount = uni && Array.isArray(uni.blockers) ? uni.blockers.length : blockReasons().length;

    // AI 运行状态：优先 /unified 的权威 ai.state（契约 2.1）；不可用时回退 /status 推断
    let aiText, aiDot;
    if (uni && uni.ai && AI_STATE[uni.ai.state]) {
      aiText = AI_STATE[uni.ai.state] + (blockerCount ? '（受阻 ' + blockerCount + ' 项）' : '');
      aiDot = blockerCount && uni.ai.state !== 'stopped' ? 'warn' : AI_DOT[uni.ai.state];
    } else if (state.mock) {
      aiText = '已停止（模拟）'; aiDot = 'err';
    } else if (!state.rt) {
      aiText = state.rtErr || state.uniErr ? '未知（待联调）' : '待联调'; aiDot = state.rtErr || state.uniErr ? 'warn' : '';
    } else {
      const mode = rt.mode === 'auto' ? '可自动运行' : rt.mode === 'observe' ? '只观察' : '人工接管';
      aiText = blockerCount ? '受阻（' + blockerCount + ' 项）' : mode; aiDot = blockerCount ? 'err' : 'ok';
    }
    // QQ 账号状态（契约 2.1 qq.state：online/offline/unknown/revoked；窗口可见性不代表在线）
    const component = state.daily?.component;
    const qqText = state.mock ? '离线（模拟）' : component ? (component.qq_ready ? '账号最近校验就绪' : '账号尚未真实就绪') : '状态未采集';
    const qqDot = state.mock ? 'warn' : component?.qq_ready ? 'ok' : 'warn';
    // 事件接收器（QQ 消息通道的真实可观测状态；与 qq.state 口径不同，均如实显示）
    const receiver = activeReceiver(), rc = receiver && (receiver.state || receiver.status) || '未知';
    // 关键组件（MCP 服务）
    const mcp = state.mock ? MOCK.perm.mcp : (state.perm && state.perm.mcp);
    const chips = [
      { label: 'AI', text: aiText, dot: aiDot, tag: state.mock },
      { label: 'QQ', text: qqText, dot: qqDot },
      { label: '事件接收', text: state.mock ? '离线（模拟）' : (chats ? (rc === 'connected' ? '已连接' : rc) : '待联调'),
        dot: state.mock ? 'warn' : chats ? (rc === 'connected' ? 'ok' : 'warn') : '' },
      { label: 'MCP', text: state.mock ? '未运行（模拟）' : (mcp ? (mcp.running ? '运行中' : '未运行') : '未知'),
        dot: state.mock ? 'warn' : mcp && mcp.running ? 'ok' : 'warn' },
    ];
    // 在途动作（契约 2.1 inflight；UNKNOWN 是真实状态，不掩盖）
    if (uni && uni.inflight && !state.mock) {
      const inf = uni.inflight;
      const total = (inf.actions || 0) + (inf.operations || 0) + (inf.sessions || 0) + (inf.plans || 0);
      chips.push({ label: '在途', text: total ? total + ' 项' + (inf.unknown ? '（回执未知 ' + inf.unknown + '）' : '') : '无', dot: total ? 'warn' : '' });
    } else if (state.mock) {
      chips.push({ label: '在途', text: '1 项（回执未知 1，模拟）', dot: 'warn' });
    }
    // 当前模型
    const model = state.daily?.model;
    chips.push({ label: '模型', text: state.mock ? '演示模型' : model ? (model.configured ? (model.name || '当前模型') + ' · 已配置' : '未配置') : '状态未采集', dot: '' });
    // 今日用量摘要
    chips.push({ label: '今日', text: today
      ? fmtNum(today.requests) + ' 请求 · ' + fmtNum(today.total_tokens) + ' tok'
      + (today.estimated_cost !== null && today.estimated_cost !== undefined ? ' · ≈' + Number(today.estimated_cost).toFixed(2) + (today.currency || 'CNY') : '')
      : (state.mock ? '模拟数据' : (state.usageErr ? '加载失败' : '未知')), dot: '', tag: state.mock });

    const sig = JSON.stringify(chips);
    if (sig !== topbarSig) {
      const struct = chips.map(c => c.label + (c.tag ? '*' : '')).join('|');
      if (struct === topbarStruct && topbarChipRefs && topbarChipRefs.length === chips.length) {
        chips.forEach((c, i) => {
          const ref = topbarChipRefs[i];
          const dotCls = 'ah-dot ' + (c.dot || '');
          if (ref.dot.className !== dotCls) ref.dot.className = dotCls;
          if (ref.text.nodeValue !== c.text) ref.text.nodeValue = c.text;
        });
      } else {
        strip.replaceChildren();
        topbarChipRefs = chips.map(c => {
          const el = chip(c.label, c.text, c.dot);
          if (c.tag) el.append(mockTag());
          strip.append(el);
          return { dot: el.firstChild, text: el.childNodes[2] };
        });
        topbarStruct = struct;
      }
      topbarSig = sig;
    }

    // 急停按钮形态（锁存时顶栏出现“解除急停”独立入口；普通刷新不改变任何状态）
    const estop = $('ah-estop');
    const release = $('ah-release');
    if (state.mock) { release.hidden = true; estop.textContent = '紧急停止'; return; }
    const latched = (uni && uni.emergency && uni.emergency.engaged) || (rt && rt.emergency);
    release.hidden = !latched;
    estop.disabled = false;
    estop.textContent = '紧急停止';
    estop.classList.remove('pending');
  }

  /* 阻塞原因收集：优先契约 /unified blockers[]（后端权威汇总）；不可用时回退 /status 推断；
     组件类问题（MCP/接收器）作为补充行，来源标注前端观察 */
  function blockReasons() {
    const rt = state.mock ? MOCK.rt : state.rt;
    const uni = state.mock ? MOCK.uni : state.uni;
    const chats = state.mock ? MOCK.chats : state.chats;
    const mcp = state.mock ? MOCK.perm.mcp : (state.perm && state.perm.mcp);
    const list = [];
    if (state.mock) {
      list.push({ level: 'err', title: '急停锁存中（模拟）', detail: '模拟数据：解除入口与真实流程一致' });
      list.push({ level: 'warn', title: '分范围暂停（模拟）', detail: '群 10086 模拟暂停' });
      return list;
    }
    if (uni && Array.isArray(uni.blockers)) {
      uni.blockers.forEach(b => list.push({
        level: b.code === 'emergency_stop' ? 'err' : 'warn',
        title: b.label || b.code,
        detail: (b.reason || '未填写原因') + '（范围 ' + (b.scope || '—') + '，自 ' + fmtTime(b.since) + '；来源 ' + (b.source || '—')
          + (b.clearable_by === 'explicit_release' ? '，需显式解除' : b.clearable_by ? '，' + b.clearable_by : '') + '）',
      }));
    } else {
      if (!state.rt && state.rtErr) list.push({ level: 'warn', title: '运行控制状态未知', detail: state.rtErr + '（接口未就绪或失败，不代表运行正常）' });
      if (rt && rt.emergency) list.push({ level: 'err', title: '紧急停止已锁存', detail: (rt.emergency_by || '管理员') + '：' + (rt.emergency_reason || '—') + '，锁存于 ' + fmtTime(rt.emergency_since) + '。需独立解除，普通恢复不可越过。' });
      if (rt && rt.pauses && rt.pauses.length) list.push({ level: 'warn', title: rt.pauses.length + ' 项分范围暂停', detail: rt.pauses.map(p => p.scope_type + (p.scope_id ? '：' + p.scope_id : '（全局）')).join('、') });
    }
    if (uni && uni.ai && !AI_STATE[uni.ai.state] && !list.length) list.push({ level: 'warn', title: 'AI 状态未知（' + (uni.ai.state || '空') + '）', detail: '契约未识别的 ai.state，如实显示，不猜测。' });
    if (mcp && !mcp.running) list.push({ level: 'warn', title: 'MCP 服务未运行', detail: '外部 Agent 连接受影响；本地聊天检索不受影响。（前端观察）' });
    const receiver = activeReceiver();
    if (receiver && (receiver.state || receiver.status) !== 'connected')
      list.push({ level: 'warn', title: '群聊接收未连接', detail: '当前驱动接收状态：' + (receiver.state || receiver.status) + '。请点击修复 QQ 连接。' });
    if (!state.mock && state.controller?.block_reason)
      list.push({level:'warn',title:'群聊回复受阻',detail:state.onboard?.connection_message || state.controller.block_reason});
    return list;
  }

  let pendingThoughtsFocus = null;

  /* ---------- 中央页面 ---------- */
  function renderPage() {
    window.TulpaStage?.visibility(state.page==='overview'&&!state.detail&&!state.mock&&!shell.classList.contains('stage-full-chat'));
    const worldVisible = state.page === 'world' && !state.detail;
    window.TulpaWorldStage?.setShown(worldVisible);
    window.TulpaWorldStage?.setActive(worldVisible);
    shell.dataset.page = state.page;
    shell.dataset.detail = state.detail || '';
    shell.dataset.maintenance = state.page === 'body' && state.maintenance ? state.maintenance : '';
    shell.dataset.editing = String(Boolean(state.detail || (state.page === 'body' && state.maintenance) || state.page === 'thoughts'));
    shell.dataset.worldCompact = String(worldVisible);
    if (worldVisible && !shell.dataset.worldAside) shell.dataset.worldAside = 'closed';
    const asideOpen = shell.dataset.editing === 'true'
      ? shell.dataset.editAside === 'open'
      : (worldVisible ? shell.dataset.worldAside === 'open' : !$('ah-aside').hidden);
    $('ah-aside-toggle').setAttribute('aria-expanded',String(asideOpen));
    $('ah-aside-toggle').textContent=asideOpen?'收起运行摘要':'查看运行摘要';
    window.TulpaWorldStage?.syncAsideButton?.();
    const host = $('ah-chat-host');
    if (host) host.hidden = state.page !== 'overview' && !['workspace','watch-thread'].includes(state.detail);
    const main = $('ah-main');
    const formal = $('ah-maintenance-host');
    if (formal) formal.hidden = !(state.detail || (state.page === 'body' && state.maintenance) || state.page === 'thoughts');
    if (state.detail && formal) {
      if (window.TulpaConsole) window.TulpaConsole.deactivate();
      if (window.TulpaUsage) window.TulpaUsage.deactivate();
      if (window.TulpaThoughts) window.TulpaThoughts.deactivate();
      if (state.mock) { formal.hidden=true; window.TulpaFormalPages.deactivate(); main.replaceChildren(node('p','模拟模式不开放真实设置编辑。请先关闭模拟模式。','ah-card')); return; }
      main.replaceChildren(window.TulpaFormalPages.tabs(state.page,state.detail));
      window.TulpaFormalPages.mount(formal,state.detail); return;
    }
    window.TulpaFormalPages?.deactivate();
    if (state.page === 'thoughts' && formal) {
      if (window.TulpaConsole) window.TulpaConsole.deactivate();
      if (window.TulpaUsage) window.TulpaUsage.deactivate();
      main.replaceChildren();
      const focus = pendingThoughtsFocus;
      pendingThoughtsFocus = null;
      if (window.TulpaThoughts) window.TulpaThoughts.mount(formal, state.mock, focus);
      return;
    }
    if (window.TulpaThoughts) window.TulpaThoughts.deactivate();
    if (formal && state.page === 'body' && state.maintenance && state.mock) {
      formal.hidden = true;
      if (window.TulpaConsole) window.TulpaConsole.deactivate();
      if (window.TulpaUsage) window.TulpaUsage.deactivate();
      main.replaceChildren(node('p', '模拟模式不开放真实运行与预算编辑。关闭页脚“模拟模式”后再进入正式页面。', 'ah-card'));
      return;
    }
    if (state.page === 'body' && state.maintenance && formal) {
      main.replaceChildren();
      const tabs = node('div', null, 'p2-tabs');
      [['body','维护总览'],['runtime','运行控制'],['usage','用量与预算']].forEach(([id,label]) => {
        const b = node('button', label, 'ah-btn'); b.onclick = () => navigate(id); b.setAttribute('aria-pressed', String(state.maintenance === id)); tabs.append(b);
      });
      main.append(tabs);
      if (window.TulpaConsole) window.TulpaConsole.mount(formal, state.maintenance === 'runtime');
      if (window.TulpaUsage) window.TulpaUsage.mount(formal, state.maintenance === 'usage');
      return;
    }
    if (window.TulpaConsole) window.TulpaConsole.deactivate();
    if (window.TulpaUsage) window.TulpaUsage.deactivate();
    // Keep the live world attached while the surrounding dashboard refreshes.
    if (worldVisible && main.firstElementChild?.id === 'ah-page-world') return;
    main.replaceChildren();
    const page = document.createElement('div');
    page.className = 'ah-page';
    page.dataset.active = '';
    page.id = 'ah-page-' + state.page;
    ({ overview: pageOverview, world: pageWorld, head: pageHead, hand: pageHand, foot: pageFoot, body: pageBody, settings: pageSettings })[state.page](page);
    main.append(page);
  }

  function pageWorld(page) {
    if (window.TulpaWorldStage) {
      window.TulpaWorldStage.mount(page);
      window.TulpaWorldStage.setShown(true);
      window.TulpaWorldStage.setActive(true);
    } else {
      page.append(node('p', '小世界模块暂未加载，请刷新页面重试。', 'ah-card'));
    }
  }

  function entryCard(title, desc, onclick, note) {
    const b = node('button', null, 'ah-entry');
    b.type = 'button';
    b.append(node('b', title), node('span', desc));
    if (note) b.append(node('em', note));
    b.onclick = onclick;
    return b;
  }

  function renderStageFooter(stageViewport) {
    if (!stageViewport) return;
    let footer = stageViewport.querySelector(':scope > .gpt-stage-footer');
    if (!footer) { footer = node('div', null, 'gpt-stage-footer'); stageViewport.append(footer); }
    const daily = state.mock ? null : state.daily;
    const globallyPaused = !!state.rt?.pauses?.some(p => p.scope_type === 'global' && p.active !== false);
    const emergency = !!state.uni?.emergency?.engaged;
    const statusText = emergency ? '紧急停止中' : globallyPaused || daily?.intent?.stopped ? '群聊已暂停' : daily?.reply_ready === true ? '正在陪伴群聊' : '当前未在陪伴群聊';
    const statePill = node('div', null, 'gpt-stage-state');
    statePill.dataset.state = emergency || globallyPaused || daily?.intent?.stopped ? 'paused' : daily?.reply_ready === true ? 'ready' : 'unknown';
    statePill.append(node('span', '', 'gpt-stage-state-dot'), node('span', statusText));
    const actions = node('div', null, 'gpt-stage-actions');
    const pause = node('button', '暂停群聊', 'ah-btn'); pause.type = 'button'; pause.disabled = state.mock || !state.rt || globallyPaused || emergency;
    pause.onclick = () => pauseGlobal(pause);
    const resume = node('button', '恢复群聊', 'ah-btn'); resume.type = 'button'; resume.hidden = !globallyPaused; resume.disabled = state.mock || !globallyPaused || emergency;
    resume.onclick = () => resumePause({scope_type:'global',scope_id:''}, resume);
    const logs = node('button', '查看日志', 'ah-btn'); logs.type = 'button'; logs.onclick = () => navigate('errors');
    actions.append(pause, resume, logs); footer.replaceChildren(statePill, actions);
  }

  /* 总览：问候与舞台 + 运行状态 / Token / 活动摘要；高级入口折叠但保留 */
  function pageOverview(page) {
    window.TulpaStage?.mount(page);
    const stageViewport = page.querySelector('#character-stage .stage-viewport');
    if (stageViewport) renderStageFooter(stageViewport);

    const health=node('section',null,'ui-health-card');health.setAttribute('aria-label','群聊健康状态');
    const healthDaily=state.daily,paused=!!state.rt?.pauses?.some(p=>p.scope_type==='global'&&p.active!==false),emergency=!!state.uni?.emergency?.engaged;
    const heading=emergency?'群聊已紧急停止':paused||healthDaily?.intent?.stopped?'群聊已暂停':healthDaily?.reply_ready?'群聊运行正常':healthDaily&&!healthDaily.model?.configured?'继续完成首次设置':'群聊需要检查';
    const description=emergency?'请先核对停止原因，再到运行控制中明确解除。':paused?'恢复前请确认当前连接和任务状态。':healthDaily?.reply_ready?'正在等待并处理获准群的新消息。':healthDaily?.blockers?.[0]?.label||'正在读取状态；暂时不能确认群聊已就绪。';
    const target=emergency||paused?'runtime':healthDaily&&!healthDaily.model?.configured?'onboarding':'components';
    const action=node('button',target==='runtime'?'查看暂停与急停':target==='onboarding'?'继续设置':'检查与修复','ah-btn primary');action.type='button';action.onclick=()=>navigate(target);
    const copy=node('div');copy.append(node('strong',heading),node('p',description));health.append(copy,action);page.prepend(health);
    const shortcuts=node('nav',null,'ah-home-shortcuts');shortcuts.setAttribute('aria-label','常用功能');
    for(const [id,label] of [['evolution','学习状态'],['memory','记忆管理'],['participation','接话设置']]){
      const b=node('button',label,'ah-btn');b.type='button';b.onclick=()=>navigate(id);shortcuts.append(b);
    }
    page.append(shortcuts);
    const running = node('div', null, 'ah-card');running.id='ah-daily-status';page.append(running);renderDailyStatus(running);

    const usageCard = node('div', null, 'ah-card'); usageCard.append(node('h4', 'Token 用量'));
    const usage = state.mock ? MOCK.usage : (state.usageErr ? null : state.usage);
    const today = usage && usage.summary ? usage.summary.today : null;
    const budget = state.mock ? MOCK.budget : (state.budgetErr ? null : state.budget);
    const token = node('p', today ? fmtNum(today.total_tokens) : (state.usageErr ? '读取失败' : '未知 / 未采集'), 'ah-stat-value');
    usageCard.append(token, node('p', 'Tokens · 本机统计' + (today && today.tokens_partial ? '（部分统计）' : ''), 'ah-muted'));
    const ukv = node('dl', null, 'ah-kv');
    const urow = (key, value) => ukv.append(node('dt', key), node('dd', value));
    const daily = budget && budget.policy ? ((budget.topups && budget.topups.effective_daily_tokens) ?? budget.policy.daily_tokens) : null;
    urow('今日 / 预算', fmtNum(today && today.total_tokens) + ' / ' + (daily === null ? '未知' : fmtNum(daily)));
    urow('剩余', budget && budget.remaining_tokens != null ? fmtNum(budget.remaining_tokens) : '未知 / 未设限额');
    const providerAccount = budget && budget.provider_account;
    if (providerAccount && providerAccount.total !== null && providerAccount.total !== undefined) {
      urow('供应商余额', fmtCost(providerAccount.total, providerAccount.currency)
        + (providerAccount.low
          ? '（低于提醒阈值 ' + fmtCost(providerAccount.low_threshold, providerAccount.currency) + '；仅提示，不阻断）'
          : '（外部读数，不计入 Token 限额）'));
    }
    urow('估算费用', today ? fmtCost(today.estimated_cost, today.currency) : '未知');
    urow('来源', '本机用量记录（/api/admin/usage/summary）' + (usage && usage.timezone ? ' · ' + usage.timezone : ''));
    usageCard.append(ukv);
    usageCard.append(node('p', '费用为按本地价格版本估算，未知或未纳管的调用不显示为 0；外部 Codex 推理未纳管，不进入本账本。', 'ah-muted'));
    const usageMore = node('button', '用量与预算明细', 'ah-btn'); usageMore.onclick = () => navigate('usage'); usageCard.append(usageMore);
    page.append(usageCard);

    const activityCard = node('div', null, 'ah-card'); activityCard.append(node('h4', '活动与回复'));
    const items = state.mock ? (MOCK.activity?.items || []) : (state.activity?.items || []);
    if (state.activityErr) activityCard.append(node('p', '活动记录读取失败：' + state.activityErr + '；以下为上次已获取内容（可能过期）。', 'ah-stale'));
    if (!items.length) activityCard.append(node('p', '暂无活动记录；不会为解释日志额外调用模型。', 'ah-muted'));
    else for (const item of items.slice(0, 3)) {
      const row = node('div', null, 'ah-act');
      row.append(node('span', ACT_SOURCE[item.source] || item.source || '记录', 'ah-badge'));
      const main = node('div', null, 'ah-act-main');
      main.append(node('div', item.summary || '（后端未提供摘要）', 'ah-act-title'),
        node('div', fmtTime(item.at) + (item.event_id ? ' · 事件 ' + item.event_id : ''), 'ah-act-meta'));
      row.append(main, node('span', ACT_RESULT[item.result] || item.result || '未知', 'ah-badge ' + (ACT_RESULT_CLS[item.result] || 'warn')));
      activityCard.append(row);
    }
    activityCard.append(node('p', '来自现有活动与会话记录：显示涉及的群、回复对象、结果或未回复原因；记住的内容以记忆页为准。', 'ah-muted'));
    const activityMore = node('button', '查看消息活动', 'ah-btn'); activityMore.onclick = () => navigate('messages'); activityCard.append(activityMore);
    page.append(activityCard);

    const advanced = node('details', null, 'ah-card');
    advanced.append(node('summary', '状态、记录与运行控制'));
    const advText = node('p', '查看连接事实、问题记录及暂停原因。', 'ah-muted'); advanced.append(advText);
    const advActions = node('div', null, 'storage-actions');
    for (const [title, target] of [['QQ 接入', 'qq'], ['连接状态与诊断', 'components'], ['运行与错误记录', 'errors'], ['运行控制与暂停', 'runtime'], ['用量与预算', 'usage']]) {
      const b = node('button', title, 'ah-btn'); b.onclick = () => navigate(target); advActions.append(b);
    }
    advanced.append(advActions); page.append(advanced);
  }

  function renderDailyStatus(host=document.getElementById('ah-daily-status')){
    if(!host)return;host.replaceChildren(node('h4','群聊状态'));
    const d=state.daily;if(state.mock||!d){host.append(node('p',state.mock?'模拟模式，未核验真实连接。':'状态读取失败或尚未采集：'+(state.dailyErr||'请稍候'),'ah-stale'));return;}
    if(['model','component','receiver','consumer','intent'].some(key=>!d[key]||typeof d[key]!=='object')){host.append(node('p','运行状态快照尚未完整采集，请稍后刷新。','ah-stale'));return;}
    host.append(node('p',d.reply_ready?'可处理新群消息':'当前受阻／暂停','ah-stat-value'));
    const facts=node('dl',null,'ah-kv');for(const [k,v] of [['模型',d.model.configured?'已配置':'未配置'],['QQ组件',d.component.phase||'未知'],['QQ账号',d.component.qq_ready?'最近校验就绪':'尚未真实就绪'],['接收器',d.receiver.state||'未连接'],['唯一消费者',d.consumer.thread_alive?'运行中':'未运行'],['回复意图',d.intent.stopped?'用户已停止':d.intent.enabled?'已启用':'未启用']])facts.append(node('dt',k),node('dd',v));host.append(facts);
    for(const b of (Array.isArray(d.blockers)?d.blockers:[]))host.append(node('p',b.label,'ah-muted'));
    host.append(node('p','更新时间：'+fmtTime(d.updated_at)+'；状态刷新不测试模型，不发送群消息。','ah-muted'));
    const actions=node('div',null,'storage-actions');for(const [title,target] of [['连接并开始群聊','onboarding'],['运行控制／暂停恢复','runtime'],['连接诊断与有限修复','components']]){const b=node('button',title,'ah-btn');b.onclick=()=>navigate(target);actions.append(b);}host.append(actions);
  }

  async function repairConnection(button) {
    if (state.mock) { toastHint('模拟模式：未调用后端，真实模式才执行修复。'); return; }
    button.disabled = true;
    try {
      if(!await window.TulpaSnowLuma.repair())throw Error('组件尚未恢复；请在 QQ 接入页查看原因或先在首次引导同意组件条款。');
      toastHint('修复请求已完成；以刷新后的真实状态为准。急停与暂停未自动解除，旧消息不重发。');
    } catch (error) {
      toastHint('修复未完成：' + error.message + '；已保留现有配置，请按接入页给出的原因处理。');
    } finally {
      button.disabled = false;
      await loadAll(); renderAll();
    }
  }

  async function resetConnection(button) {
    if (state.mock) { toastHint('模拟模式：未调用后端。'); return; }
    button.disabled = true;
    try {
      if(!await window.TulpaSnowLuma.reset())return;
      toastHint('已执行 QQ 连接重置；以组件状态为准，群聊不会自动恢复。');
    } catch (error) {
      toastHint('重置未完成：' + error.message + '；配置与账本保留，可在接入页重试。');
    } finally {
      button.disabled = false;
      await loadAll(); renderAll();
    }
  }

  async function resumePause(p, btn) {
    if (state.mock) { toastHint('模拟模式：未调用后端，真实模式才执行恢复。'); return; }
    btn.disabled = true;
    try {
      await apiRt('/pause/release', 'POST', { scope_type: p.scope_type, scope_id: p.scope_id, idempotency_key: uuid() });
      await loadAll();
      toastHint('已恢复该范围暂停（急停锁存不受影响，如锁存仍需单独解除）。');
    } catch (e) {
      toastHint('恢复结果未确认：' + e.message + (e.code ? '（错误码 ' + e.code + '）' : '') + '；已重查状态，不自动重发。');
      await loadAll();
    } finally { btn.disabled = false; renderAll(); }
  }

  async function pauseGlobal(btn) {
    if (state.mock) { toastHint('模拟模式：未调用后端。'); return; }
    btn.disabled = true;
    try {
      await apiRt('/pause', 'POST', {scope_type:'global',scope_id:'',reason:'用户在右侧运行状态点击全局暂停',operator:'daily-status',idempotency_key:uuid()});
      toastHint('已全局暂停，QQ连接保持；恢复需明确操作，旧消息不会重发。');
    } catch(e) { toastHint('暂停结果未确认：'+e.message+'；请查看当前阻断状态。'); }
    // 渲染改为局部更新后按钮不会重建，先恢复可点击，再由本轮状态渲染决定是否禁用
    finally { btn.disabled = false; await loadAll(); renderAll(); }
  }

  /* 头部：模型与记忆（只接既有入口，不建新编辑器/存储）+ 模型搭载重置（FE-03 §4.2） */
  function pageHead(page) {
    if (window.TulpaFormalPages) { page.append(node('h3', '认知与人格'),window.TulpaFormalPages.landing('head')); return; }
    page.append(node('h3', '认知与人格'));
    page.append(node('p', '模型设置、人格卡、记忆与长期资料复用现有功能入口；本轮不开发新编辑器或新存储。', 'ah-muted'));
    const grid = node('div', null, 'ah-grid');
    grid.append(
      entryCard('模型接入', 'API 地址、密钥与模型；使用现有设置编辑器', () => openModelSettings('model'), '现有详情'),
      entryCard('情绪与骰子（外部 MCP）', '外部 MCP 会话的情绪覆盖与参数；不影响 QQ', () => openConsole('dice'), '现有详情'),
      entryCard('人格卡', '群聊人格、版本与群绑定', () => openLegacy('open-personas'), '已有功能'),
      entryCard('记忆（Tulpa）', '长期行为记忆管理', () => openLegacy('open-tulpa'), '已有功能'),
      entryCard('文件 / 资料', '本地文件与资料检索', () => openLegacy('open-artifacts'), '已有功能'),
    );
    page.append(grid);
    renderModelReset(page);
    page.append(node('p', '四维已停用；人格卡、情绪和成长记忆继续生效。', 'ah-muted'));
  }

  /* V1.2 §5 模型搭载重置：真实接口已交付（capabilities.model_unbind=true）。
     只移除本工作区 .env 的 API_KEY 行；预览 → 二次确认；不删除人格/记忆/资料/授权/账本。
     预览令牌绑定 API_BASE/MODEL/Key 存在性/.env mtime，120 秒有效；有运行中任务返回 tasks_active。 */
  const BIND_ERR = {
    tasks_active: '仍有运行中任务，未修改 .env；请先安全停止任务。',
    confirmation_invalid: '确认令牌无效或预览后配置已变化，请重新预览。',
    confirmation_expired: '确认令牌已过期（120 秒），请重新预览。',
    binding_unavailable: '工作区 .env 无法安全读写，未做修改。',
    invalid_argument: '请求参数无效，未做修改。',
  };
  const bindErr = e => (e && e.code && BIND_ERR[e.code]) || (e && e.message) || '请求失败';
  function renderModelReset(page) {
    const mock = state.mock;
    const data = mock ? MOCK.binding : (state.bindingErr ? null : state.binding);
    const card = node('div', null, 'ah-card');
    card.append(node('h4', '移除已保存的模型密钥'));
    if (mock) card.append(node('p', '模拟数据：仅演示预览与确认流程，不调用真实接口、不修改任何配置。', 'ah-muted'));
    if (!mock && state.bindingErr) {
      card.append(node('div', '模型绑定状态加载失败：' + state.bindingErr + '；解绑入口暂不开放，避免在未知配置上操作。', 'ah-banner warn'));
    }
    if (!data || !data.target) {
      if (!mock && !state.bindingErr) card.append(node('p', '暂不可用：后端未返回模型绑定状态。', 'ah-muted'));
      page.append(card);
      return;
    }
    const dl = node('dl', null, 'ah-kv');
    const kv = (k, v) => { dl.append(node('dt', k), node('dd', v)); };
    kv('目标配置', data.target + (data.env_exists ? '（存在）' : '（不存在）'));
    kv('API 地址 / 模型', (data.api_base || NA) + ' / ' + (data.model || NA));
    kv('API Key', (data.has_api_key ? '已配置' : '未配置') + '（来源：'
      + ({ env: '进程环境变量', dotenv: '工作区 .env', none: '无' }[data.api_key_source] || NA) + '）');
    kv('运行环境覆盖', data.runtime_env_override
      ? '是：进程环境仍提供 API_KEY；文件解绑后需重启并清理系统环境变量才真正生效'
      : '否');
    kv('连接测试', data.test_state === 'unknown' ? '未测试（只读，不发起模型请求，不能据此声称可用）' : (data.test_state || NA));
    if (data.agent_options_error) kv('Agent 参数', '解析失败：' + data.agent_options_error);
    card.append(dl);
    (data.warnings || []).forEach(w => card.append(node('p', '提示：' + w, 'ah-muted')));

    const holder = node('div');
    const row = node('div', null, 'ah-row');
    const previewBtn = node('button', '查看移除密钥的影响', 'ah-btn'); previewBtn.type = 'button';
    const reason = node('input'); reason.type = 'text'; reason.maxLength = 200;
    reason.placeholder = '解绑原因（可选，≤200 字）';
    reason.setAttribute('aria-label', '解绑原因');
    const reasonLabel = node('label', '解绑原因'); reasonLabel.append(reason);
    row.append(previewBtn, reasonLabel);
    card.append(row, holder);

    const finish = (res, refresh = true) => {
      holder.replaceChildren();
      const r = node('dl', null, 'ah-kv');
      r.append(node('dt', '移除'), node('dd', (res.removed || []).join('、') || '无（当前没有可移除的 Key 行）'));
      r.append(node('dt', '保留'), node('dd', 'MODEL、API_BASE、人格、记忆、资料、权限与授权连接、用量账本均未改动。'));
      r.append(node('dt', '备份'), node('dd', res.backup_path || '无（未写入文件）'));
      r.append(node('dt', '生效'), node('dd', res.requires_restart
        ? '需重启：进程环境变量仍提供 API_KEY，需清理后重启才真正解绑。'
        : '文件已改写；进程环境未提供 API_KEY。'));
      holder.append(r, node('p', '未发起任何模型请求。' + (res.replayed ? '（幂等重放：返回首次结果，未重复读取或改写文件）' : ''), 'ah-muted'));
      (res.warnings || []).forEach(w => holder.append(node('p', '提示：' + w, 'ah-muted')));
      if (mock || !refresh) return;
      state.bindingResult = res;
      loadAll().then(renderAll);  // 刷新权威状态，不沿用旧缓存
    };

    previewBtn.onclick = async () => {
      state.bindingResult = null;
      previewBtn.disabled = true;
      holder.replaceChildren(node('p', '正在读取解绑影响…', 'ah-muted'));
      try {
        if (mock) {
          const pv = { target: data.target, will_remove: ['API_KEY'],
            will_keep: ['API_BASE', 'MODEL', 'REPLY_ONEBOT_URL'], affected_tasks: [],
            confirmation_token: 'sha256:mock', expires_at: Date.now() / 1000 + 120, ttl_seconds: 120,
            runtime_env_override: data.runtime_env_override, warnings: ['模拟：预览未修改任何文件。'] };
          renderPreview(pv);
          return;
        }
        const pv = await apiAdmin('/model-binding/reset/preview', 'POST', {});
        renderPreview(pv);
      } catch (e) {
        holder.replaceChildren(node('div', '预览未完成：' + bindErr(e) + '；未修改任何配置。', 'ah-banner warn'));
      } finally { previewBtn.disabled = false; }
    };

    function renderPreview(pv) {
      holder.replaceChildren();
      const list = node('dl', null, 'ah-kv');
      list.append(node('dt', '本次将移除'), node('dd', (pv.will_remove || []).join('、') || '无'));
      list.append(node('dt', '保留不动'), node('dd', (pv.will_keep || []).join('、') || '无其他配置行'));
      list.append(node('dt', '受影响任务'), node('dd', pv.affected_task_count
        ? pv.affected_task_count + ' 项：' + (pv.affected_tasks || []).map(t => t.kind + '#' + t.id + '（' + t.state + '）').join('、')
        : '当前未检测到运行中任务（任务库不可读时会在提示中说明，不推断为 0）'));
      list.append(node('dt', '令牌有效期至'), node('dd', fmtTime(pv.expires_at) + '（' + Math.round((pv.ttl_seconds || 0)) + ' 秒）'));
      holder.append(list);
      if (pv.runtime_env_override) holder.append(node('p', '注意：进程环境变量仍提供 API_KEY；文件解绑后需重启并清理系统环境变量。', 'ah-banner warn'));
      (pv.warnings || []).forEach(w => holder.append(node('p', '提示：' + w, 'ah-muted')));
      holder.append(node('p', '预览未修改任何文件；配置变化或令牌过期需重新预览。', 'ah-muted'));
      const acts = node('div', null, 'ah-row');
      const go = node('button', mock ? '确认解绑（模拟）' : '确认解绑（写入 .env）', 'ah-btn primary'); go.type = 'button';
      const cancel = node('button', '取消', 'ah-btn'); cancel.type = 'button';
      acts.append(go, cancel);
      holder.append(acts);
      cancel.onclick = () => holder.replaceChildren();  // 取消：零变更、零请求
      go.onclick = async () => {
        go.disabled = true;
        if (mock) {
          finish({ removed: ['API_KEY'], backup_path: '（模拟）未写入文件', requires_restart: false, warnings: ['模拟：未调用真实解绑接口。'] });
          return;
        }
        try {
          const res = await apiAdmin('/model-binding/reset', 'POST', {
            confirmation_token: pv.confirmation_token, idempotency_key: uuid(),
            reason: String(reason.value || '').slice(0, 200),
          });
          finish(res);
        } catch (e) {
          go.disabled = false;
          holder.append(node('div', '解绑未完成：' + bindErr(e) + '；未显示成功。', 'ah-banner warn'));
        }
      };
    }
    if (state.bindingResult) finish(state.bindingResult, false);
    page.append(card);
    return;
  }


  /* 手部：聊天与工具 */
  function pageHand(page) {
    if (window.TulpaFormalPages) { page.append(node('h3', '感知与行动'),window.TulpaFormalPages.landing('hand')); return; }
    page.append(node('h3', '感知与行动'));
    page.append(node('p', '聊天、原文、回复与任务，沿用现有工作台。', 'ah-muted'));
    const grid = node('div', null, 'ah-grid');
    grid.append(
      entryCard('本地聊天', '继续对话，保留正在输入的内容', () => navigate('overview')),
      entryCard('新对话', '开始新的提问', () => { navigate('overview'); openLegacy('new-chat'); }),
      entryCard('聊天历史与搜索', '搜索并打开已保存的本地对话', () => openHistory()),
      entryCard('聊天记录', '浏览原文、来源与图片', () => openLegacy('browse-chats')),
      entryCard('外部驱动会话', '现有 MCP 群聊、人格选择与会话生命周期', () => openLegacy('open-mcp'), '现有详情'),
      entryCard('图片、语音与表情', '聊天记录中的原图和语音入口；表情配置位于现有外部接入详情', () => openLegacy('browse-chats'), '保留原能力'),
    );
    page.append(grid);
  }

  /* 足部：活动与授权（FE-04：用量口径卡 + 活动流卡；完整明细仍复用旧页面） */
  const NA = '暂不可用';
  const isoTime = s => (s ? String(s).replace('T', ' ') : NA);
  function pageFoot(page) {
    if (window.TulpaFormalPages) { page.append(node('h3', '活动与社交'),window.TulpaFormalPages.landing('foot')); return; }
    page.append(node('h3', '活动与社交'));
    page.append(node('p', '按连接和场景查看现有权限。这里不新增授权或自动活动。', 'ah-muted'));
    const grid = node('div', null, 'ah-grid');
    grid.append(
      entryCard('连接授权', '原连接编辑权限、冲突提示与撤销；有效 Token 保持不变', () => openLegacy('open-permissions'), '唯一权限编辑器'),
      entryCard('当前会话群管理策略', '进入原聊天输入区的策略编辑器；仅在适用会话中显示', () => {
        navigate('overview');
        const control = $('group-admin-policy-control');
        if (control && !control.hidden) $('group-admin-policy').focus({ preventScroll: true });
        else toastHint('请先打开适用的普通聊天会话；群管理策略仍由原输入区编辑器维护。');
      }),
      entryCard('现有群范围与控制器', '沿用原组件设置，不在本包修改主人或群授权', () => openLegacy('open-product-components'), '现有详情'),
    );
    page.append(grid);
    page.append(node('p', '群/联系人统一授权、新审批中心和陌生事件通知属于后续包；不以本导航表示这些新规则已完成。', 'ah-muted'));
  }

  /* FE-04 用量卡（契约 6.1 + V1.2 §6.2）：实际/估算/未知分开；币种、价格更新时间、统计口径如实显示；
     预算只读状态来自 /api/admin/usage/budget；缺少的数据显示"暂不可用"不填假值，不伪造剩余。 */
  function renderUsageCard(page) {
    const card = node('div', null, 'ah-card');
    card.append(node('h4', '今日用量与费用（实际 / 估算 / 未知分开）'));
    if (state.mock) card.append(node('p', '模拟数据：仅演示口径与布局，不代表真实用量。', 'ah-muted'));
    if (!state.mock && state.usageErr) card.append(node('div', '用量汇总加载失败：' + state.usageErr + '；以下字段暂不可用，不显示旧缓存或假值。', 'ah-banner warn'));
    // 加载失败时不沿用旧缓存渲染（契约 0.6 精神）：字段一律“暂不可用”
    const usage = (!state.mock && state.usageErr) ? null : (state.mock ? MOCK.usage : state.usage);
    const pricing = (!state.mock && state.pricingErr) ? null : (state.mock ? MOCK.pricing : state.pricing);
    const t = usage && usage.summary ? usage.summary.today : null;
    const cov = usage && usage.coverage ? usage.coverage : null;
    const has = v => v !== null && v !== undefined;
    const cur = (t && t.currency) || (usage && usage.currency) || (pricing && pricing.currency) || null;
    const dl = node('dl', null, 'ah-kv');
    const kv = (k, v) => { dl.append(node('dt', k), node('dd', v)); };
    kv('今日已知请求次数', has(t && t.requests) ? fmtNum(t.requests) + ' 次（本机统计，' + (usage && usage.timezone ? usage.timezone : '时区未知') + ' 自然日）' : NA);
    kv('今日已知 Token', has(t && t.total_tokens)
      ? fmtNum(t.total_tokens) + ' tok（输入 ' + (has(t.input_tokens) ? fmtNum(t.input_tokens) : NA) + ' · 输出 ' + (has(t.output_tokens) ? fmtNum(t.output_tokens) : NA) + '）'
        + (t.tokens_partial ? ' · 已知小计，含 ' + (has(t.incomplete_records) ? t.incomplete_records + ' 条' : '数量未知') + '未知/部分上报/进行中记录' : ' · 完整小计')
      : NA);
    kv('今日估算费用（' + (cur || '币种未知') + '）', has(t && t.estimated_cost)
      ? fmtCost(t.estimated_cost, cur) + ' · 本地按本机价格估算，非供应商账单或余额'
        + (has(t.unpriced_records) && t.unpriced_records ? '；' + t.unpriced_records + ' 条记录缺价未计入' : '')
        + (has(t.partial_cost_records) && t.partial_cost_records ? '；' + t.partial_cost_records + ' 条缓存明细缺失按输入保守估算' : '')
      : NA + (pricing ? '（无可估算记录或未配置价格）' : '（价格配置未就绪）'));
    kv('进行中记录', has(t && t.pending_records) ? t.pending_records + ' 条（未完成，不计入已知小计口径差异）' : NA);
    kv('请求次数未知记录', has(t && t.unknown_request_records) ? t.unknown_request_records + ' 条' : NA);
    kv('失败记录', has(t && t.failed_records) ? t.failed_records + ' 条' : NA);
    kv('统计起点 / 生成时间', (cov && cov.start ? isoTime(cov.start) : NA) + ' / ' + (usage && usage.generated_at ? isoTime(usage.generated_at) : NA));
    kv('价格更新时间', !state.mock && state.pricingErr
      ? NA + '（/api/admin/usage/pricing 加载失败：' + state.pricingErr + '）'
      : pricing && pricing.updated_at
        ? isoTime(pricing.updated_at) + '（本机价格配置 ' + (Array.isArray(pricing.revisions) ? pricing.revisions.length + ' 个' : '数量未知') + '历史版本；估算口径非官方价格）'
        : NA + (state.mock ? '' : '（价格接口未就绪）'));
    const budget = state.mock ? MOCK.budget : (state.budgetErr ? null : state.budget);
    if (!state.mock && state.budgetErr) card.append(node('div', '预算状态加载失败：' + state.budgetErr + '；以下预算字段暂不可用，不显示估算空壳。', 'ah-banner warn'));
    if (!budget || !budget.policy) {
      kv('预算与剩余', NA + '（/api/admin/usage/budget 未返回或加载失败；不显示估算空壳）');
    } else {
      const p = budget.policy || {};
      const u = budget.usage || {};
      const top = budget.topups || {};
      const daily = p.daily_tokens;
      kv('每日预算', daily === 0
        ? '未设限（remaining_tokens 不计算，不伪造剩余）'
        : fmtNum(daily) + ' tok（当日追加 ' + fmtNum(top.tokens) + ' · 生效上限 ' + fmtNum(top.effective_daily_tokens) + '）'
          + ' · 策略 revision ' + fmtNum(p.revision) + ' · 更新于 ' + fmtTime(p.updated_at));
      kv('今日预算用量', '实际 ' + fmtNum(u.actual_tokens) + ' tok · 估算 ' + fmtNum(u.estimated_tokens)
        + ' tok · 预留 ' + fmtNum(u.reserved_tokens) + ' · 待结算 ' + fmtNum(u.pending_tokens)
        + ' · 未知 ' + (u.unknown_tokens === null || u.unknown_tokens === undefined ? '未知（不按 0 计算）' : fmtNum(u.unknown_tokens)));
      kv('预算剩余', budget.remaining_tokens === null || budget.remaining_tokens === undefined
        ? NA + '（' + ((budget.notes || []).find(n => /remaining_tokens|未设置每日限额|未知用量/.test(n)) || '无法计算，不伪造剩余') + '）'
        : fmtNum(budget.remaining_tokens) + ' tok（按本机记录估算，非供应商余额或账单）');
      kv('预算窗口', (budget.window && budget.window.start ? isoTime(budget.window.start) : NA) + ' → '
        + (budget.window && budget.window.end ? isoTime(budget.window.end) : NA) + '（' + (budget.timezone || '时区未知') + '）');
      const srcs = Array.isArray(budget.sources) ? budget.sources : null;
      kv('预算来源覆盖', srcs && srcs.length
        ? srcs.map(s => (s.label || s.id) + '：' + (s.state === 'managed' ? '已纳管' : s.state === 'managed_partial' ? '部分纳管' : s.state === 'unsupported' ? '不支持采集' : '未纳管')
          + (s.coverage === 'calls_only' ? '（只记调用次数与字符数）' : '')).join('；')
        : NA);
      kv('预留边界', 'reserved_tokens 只统计真实预留表；原生 Agent/Reply/Workspace/记忆/识图与已注册控制器的模型调用已接入预算门禁与结算，'
        + 'DSH/外部 Agent 的模型调用不可采集（capabilities.budget_reservation=false），不伪造覆盖。同一预留只计一次，'
        + '已结算但未写回执计入待结算；取消、超时、流中断保留未知（不当作最终用量）；已记录可信回执后不同金额会被拒绝，不洗账；未知用量不自动归零。');
    }
    const unsupported = cov && Array.isArray(cov.unsupported) ? cov.unsupported : null;
    kv('覆盖缺口', unsupported && unsupported.length
      ? unsupported.map(u => (u.label || u.id) + '：' + (u.state === 'partial' ? '部分覆盖' : '未覆盖') + (u.reason ? '（' + u.reason + '）' : '')).join('；')
      : (unsupported ? '暂无未覆盖来源' : NA));
    const comps = cov && Array.isArray(cov.components) ? cov.components : null;
    kv('纳入统计的组件', comps
      ? comps.map(c => (c.label || c.id) + '（' + (c.state === 'available' ? '已覆盖' : c.state === 'missing' ? '暂无数据' : '读取失败') + '）').join('、')
      : NA);
    card.append(dl);
    card.append(node('p', '口径：未知保持未知，不显示为 0；不是今日的数据不挂在“今日”下；“清上下文”不清用量、不恢复费用。完整明细、逐条筛选与分页在「用量与费用」页。', 'ah-muted'));
    page.append(card);
  }

  /* 契约 V1.2 §7.2 活动流卡：/api/admin/activity 四来源（运行/用量/会话/组件）游标分页，
     source/level/result 三筛选；接口不可用时如实标注并回退旧的“管理动作 + 模型请求”合并视图。
     只展示后端返回的脱敏摘要，不补造消息正文、提示词、密钥或原始错误详情。 */
  const ACT_FILTER = { source: 'all', level: 'all', result: 'all' };  // 纯显示筛选状态，切页保留，不影响任何后端写入
  const ACT_SOURCE = { runtime: '运行', usage: '用量', chat: '会话', component: '组件' };
  const ACT_LEVEL = { info: '信息', warn: '注意', error: '错误' };
  const ACT_RESULT = { ok: '成功', failed: '失败', unknown: '未知', cancelled: '已取消' };
  const ACT_LEVEL_CLS = { info: '', warn: 'warn', error: 'err' };
  const ACT_RESULT_CLS = { ok: 'ok', failed: 'err', unknown: 'warn', cancelled: '' };

  function activityQuery(cursor) {
    const parts = ['limit=20'];
    if (ACT_FILTER.source !== 'all') parts.push('source=' + encodeURIComponent(ACT_FILTER.source));
    if (ACT_FILTER.level !== 'all') parts.push('level=' + encodeURIComponent(ACT_FILTER.level));
    if (ACT_FILTER.result !== 'all') parts.push('result=' + encodeURIComponent(ACT_FILTER.result));
    if (cursor) parts.push('cursor=' + encodeURIComponent(cursor));
    return '/activity?' + parts.join('&');
  }

  async function loadActivity(reset) {
    if (state.mock) { renderAll(); return; }
    if (state.activityLoading) return;
    const prev = state.activity;
    const cursor = reset ? null : (prev && prev.next_cursor);
    if (!reset && (!prev || !prev.has_more || !cursor)) return;
    state.activityLoading = true;
    renderAll();
    try {
      const res = await apiAdmin(activityQuery(cursor));
      const items = Array.isArray(res.items) ? res.items : [];
      state.activity = reset ? res : Object.assign({}, res, { items: ((prev && prev.items) || []).concat(items) });
      state.activityErr = null;
    } catch (e) {
      state.activityErr = e && e.message ? e.message : '请求失败';
    } finally {
      state.activityLoading = false;
      renderAll();
    }
  }

  function mergedActivities() {
    const actions = state.mock ? MOCK.actions.actions : (state.actions && Array.isArray(state.actions.actions) ? state.actions.actions : []);
    const items = state.mock ? MOCK.requests.items : (state.requests && Array.isArray(state.requests.items) ? state.requests.items : []);
    const seen = new Set();
    const out = [];
    for (const a of actions) {
      const key = 'a:' + (a.id || ((a.category || '') + '@' + (a.updated || a.created || '')));  // 同一动作 ID 只展示一次
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({ kind: 'action', at: a.updated || a.created || 0, raw: a });
    }
    for (const r of items) {
      const key = 'r:' + ((r.at || '') + '|' + (r.component || '') + '|' + (r.model || '') + '|' + (r.total_tokens ?? '') + '|' + (r.status || ''));
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({ kind: 'request', at: r.at || 0, raw: r });
    }
    out.sort((x, y) => y.at - x.at);
    return out;
  }
  function actResult(it) {
    if (it.kind === 'action') {
      const s = it.raw.state;
      if (s === 'SUCCEEDED') return '成功';
      if (s === 'FAILED') return '失败';
      if (s === 'RUNNING' || s === 'PENDING' || s === 'QUEUED' || s === 'CANCEL_REQUESTED') return '进行中';
      if (s === 'CANCELLED') return '已取消';
      if (s === 'UNKNOWN') return '未知';
      return s || '未知';  // 未识别的枚举原样展示，不猜
    }
    const r = it.raw;
    if (r.usage_state === 'in_progress') return '进行中';
    if (r.usage_state === 'unknown') return '未知';
    if (r.failed || r.status === 'failed') return '失败';
    if (r.usage_state === 'confirmed' || r.usage_state === 'partial') return '成功';
    return r.usage_state || r.status || '未知';
  }
  function renderActivityCard(page) {
    const card = node('div', null, 'ah-card');
    const live = state.mock || !!(state.activity && Array.isArray(state.activity.items));
    card.append(node('h4', '活动流（运行 / 用量 / 会话 / 组件四来源，游标分页）'));
    if (state.mock) card.append(node('p', '模拟数据：仅演示四来源筛选与游标分页，不代表真实活动，不会请求后端。', 'ah-muted'));
    if (!state.mock) {
      // 断线与加载失败如实显示，不伪造活动（数据为最近一次已获取内容）
      if (offline) card.append(node('div', '连接断开：正在重试；以下为最近一次已获取的数据，更新时间见底栏。', 'ah-banner warn'));
      else {
        if (state.activityErr) card.append(node('div', '活动游标加载失败：' + state.activityErr
          + (live ? '；以下为最近一次已获取内容。' : '；已回退到管理动作 + 模型请求合并视图。'), 'ah-banner warn'));
        if (!live) {
          if (state.actionsErr) card.append(node('div', '管理动作加载失败：' + state.actionsErr + '；以下为最近一次已获取内容。', 'ah-banner warn'));
          if (state.requestsErr) card.append(node('div', '模型请求加载失败：' + state.requestsErr + '；以下为最近一次已获取内容。', 'ah-banner warn'));
        }
      }
    }
    const merged = live ? null : mergedActivities();
    const bar = node('div', null, 'ah-filter');
    const opt = (v, l) => { const o = node('option', l); o.value = v; return o; };
    const build = (label, key, options, handler) => {
      if (!options.some(([v]) => v === ACT_FILTER[key])) ACT_FILTER[key] = 'all';
      const sel = node('select');
      sel.append(...options.map(([v, l]) => opt(v, l)));
      sel.value = ACT_FILTER[key];
      sel.onchange = () => { ACT_FILTER[key] = sel.value; handler(); };
      bar.append(node('span', label), sel);
    };
    const sourceOptions = live
      ? [['all', '全部来源'], ...Object.entries(ACT_SOURCE)]
      : [['all', '全部来源'], ['action', '管理动作'], ['request', '模型请求']];
    build('来源', 'source', sourceOptions, () => (live ? loadActivity(true) : renderPage()));
    if (live) {
      build('等级', 'level', [['all', '全部等级'], ...Object.entries(ACT_LEVEL)], () => loadActivity(true));
      build('结果', 'result', [['all', '全部结果'], ...Object.entries(ACT_RESULT)], () => loadActivity(true));
    } else {
      const results = [...new Set(merged.map(actResult))];
      build('结果', 'result', [['all', '全部结果'], ...results.map(r => [r, r])], () => renderPage());  // 兼容视图结果选项由数据驱动
    }
    card.append(bar);
    let shown;
    if (live) {
      const items = state.mock ? MOCK.activity.items : state.activity.items;
      shown = items.filter(it =>
        (ACT_FILTER.source === 'all' || it.source === ACT_FILTER.source) &&
        (ACT_FILTER.level === 'all' || it.level === ACT_FILTER.level) &&
        (ACT_FILTER.result === 'all' || it.result === ACT_FILTER.result));
    } else {
      shown = merged.filter(it =>
        (ACT_FILTER.source === 'all' || it.kind === ACT_FILTER.source) &&
        (ACT_FILTER.result === 'all' || actResult(it) === ACT_FILTER.result));
    }
    if (!shown.length) card.append(node('p', (live ? (state.mock ? MOCK.activity.items : state.activity.items).length : merged.length)
      ? '没有符合筛选条件的记录。' : '暂无活动记录。', 'ah-muted'));
    if (live) shown.forEach(it => card.append(actItemRow(it)));
    else shown.slice(0, 20).forEach(it => card.append(it.kind === 'action' ? actRow(it.raw, '动作') : reqRow(it.raw, '请求')));
    if (live) {
      if (!state.mock) {
        if (state.activityLoading) {
          const loading = node('button', '加载中…', 'ah-btn'); loading.type = 'button'; loading.disabled = true;
          card.append(loading);
        } else if (state.activity && state.activity.has_more && state.activity.next_cursor) {
          const more = node('button', '加载更多（游标）', 'ah-btn'); more.type = 'button';
          more.onclick = () => loadActivity(false);
          card.append(more);
        } else if (state.activity) {
          card.append(node('p', '已到本批末尾（has_more=false）。', 'ah-muted'));
        }
      } else {
        card.append(node('p', '模拟：next_cursor / has_more 仅演示，不会请求后端。', 'ah-muted'));
      }
      card.append(node('p', '游标按 (时间倒序, id 倒序) 稳定续读，每页 ≤20；四来源已脱敏，不含消息正文、提示词、密钥或原始错误详情。', 'ah-muted'));
    } else {
      card.append(node('p', '回退视图：合并管理动作（≤10）与模型请求（≤5），按时间去重；游标接口恢复后自动切回四来源视图。', 'ah-muted'));
    }
    const jump = node('div', null, 'ah-row');
    const fullUsage = node('button', '完整历史：用量与费用', 'ah-btn'); fullUsage.type = 'button';
    fullUsage.onclick = () => openLegacy('open-usage');
    const fullConsole = node('button', '动作轨迹：运行控制台', 'ah-btn'); fullConsole.type = 'button';
    fullConsole.onclick = () => openLegacy('open-console');
    jump.append(fullUsage, fullConsole);
    card.append(jump);
    page.append(card);
  }

  /* 躯体：运行与组件（区分 SnowLuma 托管 / OneBot / MCP / 控制器，不都叫“接口”） */
  /* FE-03 §4.3 组件错误 → 具体处理建议（关键词映射后端原因字段；未识别的不硬套建议，不盲目要求重建连接） */
  const COMP_ADVICE = [
    [/端口|port.*(占用|in use)|10048|address already/i, '端口被占用：先用任务管理器或诊断 JSON 找到占用进程再处理，或改用其他端口重启服务；不建议直接重建连接。'],
    [/未登录|not logged|登录(失效|过期)|(重新)?扫码/, 'QQ 未登录：在对应客户端完成登录后刷新状态即可；无需重建连接或重新分发凭据。'],
    [/账号(不符|不一致)|account.*mismatch/i, '账号不符：核对客户端登录账号与配置的机器人账号是否一致，二者取一修改，不动其他连接。'],
    [/鉴权|授权失败|unauthorized|forbidden|401|403|token(无效|失效)|access key/i, '鉴权失败：核对服务地址与凭据是否正确；不要在页面上明文展示或传播完整密钥。'],
    [/未启动|not.*(start|running)|服务.*(停止|未运行)|连接(被拒|拒绝)|connection refused|无法连接/i, '服务未启动/连接被拒：先启动对应本机服务再刷新状态；反复失败时查看诊断 JSON 里的错误类别。'],
    [/配置(损坏|文件)|corrupt|损坏/i, '配置损坏：按备份恢复配置文件，不要反复重试写入。'],
  ];
  function compAdvice(reason) {
    const text = String(reason || '');
    if (!text) return null;
    for (const [re, advice] of COMP_ADVICE) if (re.test(text)) return advice;
    return null;  // 未识别的原因不硬套建议
  }
  function pageBody(page) {
    if (window.TulpaFormalPages && state.detail !== 'components') { page.append(node('h3','运行与维护'),window.TulpaFormalPages.landing('body')); return; }
    page.append(node('h3', '运行与维护'));
    const formalLinks = node('div', null, 'p2-tabs');
    [['runtime','运行控制'],['usage','用量与预算']].forEach(([id,label]) => { const b=node('button',label,'ah-btn'); b.onclick=()=>navigate(id); formalLinks.append(b); });
    page.append(formalLinks);
    renderDispatchSummary(page);
    const coverageState = state.mock ? MOCK.uni : state.uni;
    if (coverageState && Array.isArray(coverageState.unmanaged) && coverageState.unmanaged.length) {
      const coverage = node('div', null, 'ah-card');
      coverage.append(node('h4', '未纳管能力（不受本控制台管理）'));
      coverageState.unmanaged.forEach(item => coverage.append(node('p', (item.state === 'partial' ? '部分纳管 · ' : '') + (UNMANAGED_NAME[item.id] || item.id) + '：' + (item.reason || '未说明原因'), 'ah-muted')));
      page.append(coverage);
    }
    const grid = node('div', null, 'ah-grid');
    grid.append(
      entryCard('运行控制台', '模式 · 暂停 · 开关 · 动作轨迹 · 情绪骰子', () => openLegacy('open-console'), '已有功能'),
    );
    page.append(grid);

    const card = node('div', null, 'ah-card');
    card.append(node('h4', '组件状态'));
    const desk = state.mock ? MOCK.desktop : state.desktop;
    const chats = state.mock ? MOCK.chats : state.chats;
    const mcp = state.mock ? MOCK.perm.mcp : (state.perm && state.perm.mcp);
    const uni = state.mock ? MOCK.uni : state.uni;
    const rows = node('div');
    const compRow = (name, badgeText, cls, detail, advice) => {
      const row = node('div', null, 'ah-row');
      row.style.marginBottom = '8px';
      row.append(node('span', name), node('span', badgeText, 'ah-badge ' + cls), node('span', detail, 'ah-muted'));
      rows.append(row);
      if (advice) rows.append(node('div', '建议：' + advice, 'ah-block none'));  // 具体下一步，不一律要求重建连接
    };
    if (uni && Array.isArray(uni.components) && uni.components.length) {
      // 契约 2.1 components[]：后端统一组件投影（state/phase/owned/reason/source）
      uni.components.forEach(c => compRow(
        COMP_NAME[c.id] || c.id,
        (COMP_STATE[c.state] || c.state || '未知') + (c.phase && c.phase !== c.state && c.phase !== 'unknown' ? ' · ' + c.phase : ''),
        c.state === 'running' ? 'ok' : (c.state === 'stopped' || c.state === 'external' || c.state === 'unmanaged' || c.state === 'degraded' ? 'warn' : ''),
        (c.ownership ? (OWNERSHIP_STATE[c.ownership] || c.ownership) : (c.owned ? '受管' : '非受管'))
          + (c.pid ? ' · PID ' + c.pid : '') + (c.reason ? ' · ' + c.reason : '') + ' · 来源 ' + (c.source || '—')
          + (c.registered !== undefined ? ' · 注册=' + (c.registered ? '是' : '否') + (c.engines !== undefined ? '（引擎 ' + c.engines + '）' : '') : '')
          + (c.real_transport !== undefined ? ' · real_transport=' + (c.real_transport ? 'true' : 'false') : ''),
        c.state === 'running' ? null : compAdvice(c.reason),
      ));
    } else {
      compRow('SnowLuma 托管', state.mock ? '模拟' : (desk && desk.managed ? (desk.managed.phase || '未知') : '未知'),
        state.mock ? 'warn' : (desk && desk.managed && desk.managed.phase === 'running' ? 'ok' : 'warn'),
        desk && desk.managed ? (desk.managed.enabled === false ? '未启用托管' : '') : '状态读取失败');
      compRow('MCP 服务', state.mock ? '未运行（模拟）' : (mcp ? (mcp.running ? '运行中' : '未运行') : '未知'),
        state.mock ? 'warn' : mcp && mcp.running ? 'ok' : 'warn', mcp && mcp.url ? mcp.url : '');
      const receiver = activeReceiver(), rc = receiver && (receiver.state || receiver.status) || '未知';
      compRow('事件接收器（实时群聊）', state.mock ? '离线（模拟）' : (chats ? (rc === 'connected' ? '已连接' : rc) : '未知'),
        (state.mock ? 'warn' : chats && rc === 'connected' ? 'ok' : 'warn'), 'QQ 客户端在线状态无直接接口，以事件接收为准');
    }
    compRow('OneBot 连接配置', state.mock ? '模拟' : (desk && desk.settings && desk.settings.sender_url ? '已配置' : '未配置'), '',
      '发送通道配置存在性；连接可用性以“检测”结果为准');
    // 契约 4.3：exit.tracked=false 时不得显示“正在安全退出”
    const ex = uni && uni.exit ? uni.exit : null;
    compRow('退出跟踪', ex ? (EXIT_PHASE[ex.phase] || ex.phase || '未知') : '未知', ex && ex.tracked ? '' : 'warn',
      ex && ex.tracked ? ('更新于 ' + fmtTime(ex.updated)) : (ex && ex.reason ? ex.reason : '尚未执行过退出或无跟踪数据；不得显示“已安全退出”'));
    card.append(rows);
    const more = node('div', null, 'ah-row');
    const diagBtn = node('a', '下载组件诊断 JSON', 'ah-btn');
    diagBtn.href = '/api/desktop/diagnostics';
    diagBtn.setAttribute('download', 'Tulpa-diagnostics.json');
    more.append(diagBtn, node('span', '含版本、权限与错误类别；不含聊天与密钥。PID 等诊断细节以导出内容为准。', 'ah-muted'));
    const exportLogs = node('button', '导出运行日志', 'ah-btn'); exportLogs.type='button';
    const exportStatus = node('span', '最近24小时；包含诊断信息，不含密钥和聊天全文。', 'ah-muted');
    exportLogs.onclick=async()=>{exportLogs.disabled=true;try{
      await window.TulpaRuntimeLogs.export();exportStatus.textContent='诊断内容已生成，请选择保存位置；未自动上传。';
    }catch(error){exportStatus.textContent='导出失败：'+error.message;}finally{exportLogs.disabled=false;}};
    more.append(exportLogs, exportStatus);
    card.append(more);
    card.append(node('p', '错误建议按后端原因字段的关键词映射；未覆盖的原因不硬套建议，先查看诊断 JSON 的错误类别，不建议盲目重建连接。', 'ah-muted'));
    page.append(card);

    const access = node('div', null, 'ah-grid');
    access.append(entryCard('QQ 接入与自动聊天', 'SnowLuma、现有控制器及连接状态', () => openLegacy('open-product-components')),
      entryCard('连接外部 AI 工具', '现有 MCP 接入、持续群聊、访问记录与操作记录', () => openLegacy('open-mcp')),
      entryCard('数据接入与同步', '历史导入、消息刷新、实时接收与删除预览', () => openLegacy('open-data')),
      entryCard('刷新消息', '原有批量刷新动作；不会改变授权', () => openLegacy('sync-messages')),
      entryCard('实时接收状态', '打开原实时摄取设置', () => openLegacy('live-summary')),
      entryCard('用量与预算', '用量明细 · 价格配置 · 每日策略 · 当日追加额度', () => openLegacy('open-usage')));
    page.append(access);
    renderUsageCard(page);
    renderActivityCard(page);
    renderOwnershipCard(page);      // V1.2 §4.2：组件归属核验 + 端口只读诊断 + 原生壳材料/回执
    renderExitCard(page);           // V1.2 §4.3：确认式退出协议（prepare → execute）
    renderEnginesCard(page);        // V1.2 §8.2：引擎注册表（只读）
    renderDispatchLeasesCard(page); // V1.2 §8.3/§8.4：派发六阶段 + 活动租约（只读）

    /* 桌面行为差别说明（FE 3.3：×进托盘 / 暂停AI / 急停 / 彻底退出的区别；原生壳协议已写源码、未真机验收） */
    const behavior = node('div', null, 'ah-card');
    behavior.append(node('h4', '窗口与退出行为（Web 层说明）'));
    const dl = node('dl', null, 'ah-kv');
    [
      ['隐藏窗口 / 托盘', '关闭窗口默认留在托盘，继续提供 MCP 与实时读取（桌面偏好可改）。'],
      ['暂停 AI', '分范围暂停发送与动作；连接保持，QQ 不下线。'],
      ['紧急停止', '立即阻止受管工具与发送、尽力取消在途并持久锁存；重启后仍锁存，需显式解除。'],
      ['彻底退出', '通过统一后端协议停止本机服务；不由网页自行结束进程。'],
    ].forEach(([k, v]) => { dl.append(node('dt', k), node('dd', v)); });
    behavior.append(dl);
    behavior.append(node('p', '注：原生桌面壳（C#）源码已纳入工作区，退出/恢复协议已写入源码并通过只编译校验，但未真机验收；托盘/退出等真实桌面行为尚未验证，此处仅为受测 Web 层说明，不宣称已完成桌面验收。', 'ah-muted'));
    page.append(behavior);
  }

  /* ---------- V1.1 引入 / V1.2 维护（§2.1 摘要 / §4.2 归属与端口 / §4.3 退出协议 / §8 引擎·派发·租约） ---------- */
  /* §2.1/§8.6 引擎与派发摘要（unified.dispatch 投影；available=false 表示未安装注册表，不填假值） */
  function renderDispatchSummary(page) {
    const uni = state.mock ? MOCK.uni : state.uni;
    const d = uni && uni.dispatch ? uni.dispatch : null;
    const card = node('div', null, 'ah-card');
    card.append(node('h4', '引擎与派发摘要（V1.2）'));
    if (state.mock) card.append(mockTag());
    if (!d) {
      card.append(node('p', '暂不可用：统一状态未包含 dispatch 摘要（可能为旧版本后端或本轮加载失败）。', 'ah-muted'));
    } else if (d.available === false) {
      card.append(node('p', '未安装（dispatch.available=false），计数暂不可用，不填假值。', 'ah-muted'));
    } else {
      const dl = node('dl', null, 'ah-kv');
      const kv = (k, v) => { dl.append(node('dt', k), node('dd', v)); };
      kv('引擎', fmtNum(d.engines) + '（活跃 ' + fmtNum(d.active_engines) + ' · 心跳过期 ' + fmtNum(d.stale_engines) + ' · 已注销 ' + fmtNum(d.retired_engines) + '）');
      kv('开放预留', fmtNum(d.permits_open) + '（已预留 ' + fmtNum(d.reserved) + ' · 已许可 ' + fmtNum(d.permitted) + ' · 传输中 ' + fmtNum(d.transmitting) + '）');
      kv('回执未知 / 活动租约', fmtNum(d.unknown) + ' 项 / ' + fmtNum(d.active_leases) + ' 个');
      kv('派发阶段', Array.isArray(d.stages) && d.stages.length ? d.stages.join(' → ') : '未知');
      const adm = d.admission && typeof d.admission === 'object' ? d.admission : null;
      kv('准入 / 真实传输', (adm
          ? 'admission=' + (adm.required === undefined ? '未知' : (adm.required
              ? '必经（transmit 只签发，TTL ' + (adm.ttl_seconds !== undefined && adm.ttl_seconds !== null ? adm.ttl_seconds + ' 秒' : '未知')
                + '；start 在发送入口消费后才进入传输）' : '不要求'))
          : 'admission=未知（旧版本后端？）')
        + ' · real_transport=' + (d.real_transport === undefined || d.real_transport === null ? '未知' : (d.real_transport ? 'true' : 'false')));
      card.append(dl);
      card.append(node('p', 'transmit 只签发短时准入（状态仍 PERMITTED、may_send=false）；start 只消费准入，deliver 在网关序列内接管发送；RESERVED/PERMITTED 均未传输；real_transport=false，不得把 TRANSMITTING、阶段或 may_send 显示为已发送；UNKNOWN 不自动重试。明细见“躯体”页。', 'ah-muted'));
    }
    page.append(card);
  }

  /* §4.2 组件归属核验 + 端口只读诊断（GET /components、/components/ports；只读，不结束进程） */
  function renderOwnershipCard(page) {
    const card = node('div', null, 'ah-card');
    card.append(node('h4', '组件归属核验（V1.2 §4.2）'));
    const cv = state.mock ? MOCK.components : state.components;
    if (state.mock) card.append(mockTag());
    if (!state.mock && state.componentsErr) card.append(node('div', '组件归属加载失败：' + state.componentsErr + '；本卡暂不可用，不显示旧缓存。', 'ah-banner warn'));
    if (cv && cv.ownership) {
      const o = cv.ownership;
      card.append(node('div', 'SnowLuma 托管归属：' + (OWNERSHIP_STATE[o.ownership] || o.ownership || '未知'),
        'ah-badge ' + (o.ownership === 'owned' ? 'ok' : (o.ownership === 'unknown' ? 'warn' : ''))));
      const dl = node('dl', null, 'ah-kv');
      const kv = (k, v) => { dl.append(node('dt', k), node('dd', v)); };
      kv('核验时间', o.checked_at ? fmtTime(o.checked_at) : '未知');
      if (o.instance !== undefined && o.instance !== null) {
        kv('实例 / 代次', o.instance + ' / ' + fmtNum(o.generation));
        kv('PID（核验 / 记录）', fmtNum(o.pid) + ' / ' + fmtNum(o.recorded_pid));
      } else {
        kv('实例 / 代次 / PID', '未安装托管时缺省，不推断 PID 与代次');
      }
      if (o.folder) kv('运行目录', o.folder);
      if (o.phase) kv('托管阶段', o.phase);
      if (o.enabled !== undefined) kv('托管开关', o.enabled ? '启用' : '停用');
      if (o.mode) kv('托管模式', o.mode);
      if (o.hooks) kv('钩子', o.hooks.present === null || o.hooks.present === undefined
        ? '读取失败' + (o.hooks.error ? '（' + o.hooks.error + '）' : '')
        : (o.hooks.present ? '存在（PID ' + (Array.isArray(o.hooks.pids) && o.hooks.pids.length ? o.hooks.pids.join(',') : '未见') + '）' : '不存在'));
      if (o.reason) kv('原因', o.reason);
      card.append(dl);
    } else if (!cv) {
      card.append(node('p', '暂不可用：未获取组件归属数据。', 'ah-muted'));
    }
    if (cv && cv.managed && (cv.managed.phase === 'error' || cv.managed.code === 'status_unavailable')) {
      card.append(node('div', '托管状态读取失败（' + (cv.managed.code || cv.managed.phase) + '）：不推断进程是否存活，不得据此启停。', 'ah-banner warn'));
    }
    if (cv && cv.native_shell) {
      const ns = cv.native_shell;
      const mat = Array.isArray(ns.materials)
        ? ns.materials.map(m => (m.label || m.id) + '：' + (NATIVE_SHELL_STATUS[m.status] || m.status || '未知')).join('；')
        : '未知';
      const rc = ns.receipt || {};
      card.append(node('p', '原生桌面壳（C#）材料：' + mat + '；available=' + (ns.available ? 'true' : 'false')
        + ' · protocol_verified=' + (ns.protocol_verified === undefined || ns.protocol_verified === null ? '未知' : (ns.protocol_verified ? 'true' : 'false'))
        + '；壳回执 state/exit：' + (rc.state ? '已写入' : '未写入') + ' / ' + (rc.exit ? '已写入' : '未写入') + '（控制台只读回执，不合成）。'
        + 'available=false 恒成立：静态材料不能证明壳真实退出，不得显示“壳已安全退出”。', 'ah-muted'));
    }
    if (cv && Array.isArray(cv.unmanaged) && cv.unmanaged.length) {
      cv.unmanaged.forEach(u => card.append(node('p', (u.state === 'partial' ? '部分纳管：' : '未纳管：') + (UNMANAGED_NAME[u.id] || u.id) + ' — ' + (u.reason || '未说明原因')
        + (u.state === 'partial' ? '（partial：已注册/材料就绪但真实传输未验证，不得显示为已停止）' : '（只显示“未纳管”，不得显示为已停止）'), 'ah-muted')));
    }
    if (cv && cv.note) card.append(node('p', cv.note, 'ah-muted'));
    page.append(card);

    /* 端口只读诊断：netstat 不可用（state=unknown/bindable=null/restartable=null）不得显示“可重启” */
    const pcard = node('div', null, 'ah-card');
    pcard.append(node('h4', '端口只读诊断（V1.2 §4.2）'));
    const pt = state.mock ? MOCK.ports : state.ports;
    if (state.mock) pcard.append(mockTag());
    if (!state.mock && state.portsErr) pcard.append(node('div', '端口诊断加载失败：' + state.portsErr + '；本卡暂不可用。', 'ah-banner warn'));
    if (pt) {
      if (Array.isArray(pt.ports) && pt.ports.length) {
        pt.ports.forEach(p => {
          const row = node('div', null, 'ah-row');
          row.style.marginBottom = '8px';
          const bindable = (p.bindable === null || p.bindable === undefined) ? '探测失败' : (p.bindable ? '可绑定' : '不可绑定');
          const restartable = (p.restartable === null || p.restartable === undefined)
            ? '未知（探测不可用，不得显示可重启）' : (p.restartable ? '可重启' : '不可重启');
          row.append(
            node('span', '端口 ' + p.port + '：' + (PORT_STATE[p.state] || p.state || '未知'), 'ah-badge' + (p.state === 'listening' ? ' ok' : '')),
            node('span', 'PID ' + (Array.isArray(p.pids) && p.pids.length ? p.pids.join(',') : '—') + ' · ' + bindable + ' · ' + restartable, 'ah-muted'));
          pcard.append(row);
          if (p.note) pcard.append(node('div', p.note, 'ah-block none'));
        });
      } else {
        pcard.append(node('p', '无已记录端口' + (pt.error ? '（error=' + pt.error + '）' : '') + '；不推断端口。', 'ah-muted'));
      }
      pcard.append(node('p', '诊断只读，不结束任何进程；仅 state=free 且可绑定的端口才可作新实例端口。checked_at=' + (pt.checked_at ? fmtTime(pt.checked_at) : '未知') + '。', 'ah-muted'));
    } else {
      pcard.append(node('p', '暂不可用：未获取端口诊断数据。', 'ah-muted'));
    }
    page.append(pcard);
  }

  /* §4.3 确认式退出协议：先 prepare 取令牌再 execute；blockers 非空禁止执行；warnings 必须显示 */
  function renderExitCard(page) {
    const card = node('div', null, 'ah-card');
    card.append(node('h4', '组件退出协议（V1.2 §4.3，两步确认）'));
    const uni = state.mock ? MOCK.uni : state.uni;
    const ex = uni && uni.exit ? uni.exit : null;
    if (ex) {
      const dl = node('dl', null, 'ah-kv');
      const kv = (k, v) => { dl.append(node('dt', k), node('dd', v)); };
      kv('最近退出报告', (EXIT_PHASE[ex.phase] || ex.phase || '未知')
        + (ex.tracked ? ' · 更新于 ' + fmtTime(ex.updated) : ' · 无跟踪数据'));
      if (ex.reason) kv('原因', ex.reason);
      if (typeof ex.elapsed === 'number') kv('耗时', Math.round(ex.elapsed) + ' 秒');
      if (ex.residual) kv('残留', '存在残留进程/端口，见完整报告');
      card.append(dl);
      if (ex.phase === 'idle') card.append(node('p', '尚未执行过退出；不能据此声称任何组件已停止。', 'ah-muted'));
    } else {
      card.append(node('p', '暂不可用：统一状态未包含退出报告投影。', 'ah-muted'));
    }
    /* 退出预览（prepare 响应存入 state.exitPreview，重渲染保留） */
    const pv = state.exitPreview;
    if (pv) {
      const box = node('div', null, 'ah-block');
      box.append(node('b', '退出预览（prepare）'));
      const dl = node('dl', null, 'ah-kv');
      const kv = (k, v) => { dl.append(node('dt', k), node('dd', v)); };
      kv('ready', pv.ready ? 'true' : 'false');
      if (pv.token) kv('确认令牌', '已签发（TTL ' + (pv.ttl_seconds !== undefined ? pv.ttl_seconds : '未知') + ' 秒，过期 ' + (pv.expires_at ? fmtTime(pv.expires_at) : '未知') + '）');
      if (pv.confirm) kv('令牌绑定', [
        pv.confirm.runtime_revision !== undefined ? 'runtime_revision=' + pv.confirm.runtime_revision : null,
        pv.confirm.ownership !== undefined ? 'ownership=' + pv.confirm.ownership : null,
        pv.confirm.pid !== undefined ? 'pid=' + pv.confirm.pid : null,
        pv.confirm.emergency !== undefined ? 'emergency=' + pv.confirm.emergency : null,
      ].filter(Boolean).join(' · ') || '见后端 confirm 字段');
      kv('计划步骤', Array.isArray(pv.plan && pv.plan.steps) && pv.plan.steps.length
        ? pv.plan.steps.map(s => EXIT_STEP[s] || s).join(' → ') : '未知');
      kv('阻塞', Array.isArray(pv.blockers) && pv.blockers.length
        ? pv.blockers.map(b => b.code || b.id || b).join('、') + ' — 禁止执行，先人工处理' : '无');
      if (Array.isArray(pv.warnings) && pv.warnings.length) {
        kv('警告（必须显示）', pv.warnings.map(w => EXIT_WARNING[w.code || w] || w.code || w).join('；'));
      }
      if (pv.report_path) kv('报告路径', pv.report_path);
      if (pv.native_shell) {
        const ns = pv.native_shell;
        kv('原生桌面壳', 'materials_ready=' + (ns.materials_ready === undefined ? '未知' : (ns.materials_ready ? 'true' : 'false'))
          + ' · protocol_verified=' + (ns.protocol_verified === undefined || ns.protocol_verified === null ? '未知' : (ns.protocol_verified ? 'true' : 'false'))
          + '；协议已写入源码、未真机验收。退出顺序：prepare →（确认）→ execute → 后端退出 → 壳自身退出（回执只读，不宣称壳已确认退出）');
      }
      box.append(dl);
      card.append(box);
      const row = node('div', null, 'ah-row');
      if (pv.ready) {
        const go = node('button', '执行退出（需确认令牌）', 'ah-btn');
        go.type = 'button';
        go.onclick = () => doExitExecute(go);
        row.append(go);
      }
      const cancel = node('button', '取消预览', 'ah-btn');
      cancel.type = 'button';
      cancel.onclick = () => { state.exitPreview = null; renderPage(); };
      row.append(cancel);
      card.append(row);
      if (!pv.ready) {
        card.append(node('div', '存在阻塞（blockers 非空或 ready=false），禁止执行退出；请先人工处理。', 'ah-banner warn'));
      }
    } else {
      const row = node('div', null, 'ah-row');
      const btn = node('button', '预览退出（prepare，只读）', 'ah-btn');
      btn.type = 'button';
      btn.onclick = () => doExitPrepare(btn);
      row.append(btn, node('span', '先预览取确认令牌，再执行；不预览不执行。', 'ah-muted'));
      card.append(row);
    }
    /* 执行报告（execute 响应存入 state.exitReport，重渲染保留） */
    const rep = state.exitReport;
    if (rep) {
      const box = node('div', null, 'ah-block');
      box.append(node('b', '最近一次执行报告（execute 响应）'));
      const dl = node('dl', null, 'ah-kv');
      const kv = (k, v) => { dl.append(node('dt', k), node('dd', v)); };
      kv('状态', rep.state ? (EXIT_PHASE[rep.state] || rep.state) : '未知');
      if (typeof rep.elapsed === 'number') kv('耗时', Math.round(rep.elapsed) + ' 秒');
      if (rep.written !== undefined) kv('报告写入', rep.written ? '成功（' + (rep.report_path || '路径见后端') + '）' : '失败：' + (rep.write_error || '原因未知'));
      if (Array.isArray(rep.steps) && rep.steps.length) kv('步骤', rep.steps.map(s => s.step ? (EXIT_STEP[s.step] || s.step) + (s.state ? ':' + s.state : '') : (EXIT_STEP[s] || s)).join('；'));
      if (rep.errors && (Array.isArray(rep.errors) ? rep.errors.length : rep.errors)) kv('错误', Array.isArray(rep.errors) ? rep.errors.join('；') : String(rep.errors));
      if (rep.registry) kv('引擎注册表', '注销 ' + fmtNum(rep.registry.engines_retired) + ' · 释放租约 ' + fmtNum(rep.registry.leases_released)
        + ' · 取消预留 ' + fmtNum(rep.registry.permits_cancelled) + ' · 传输中 ' + fmtNum(rep.registry.transmitting));
      if (rep.managed) {
        const mg = rep.managed;
        const ownPid = x => (x && typeof x === 'object')
          ? (OWNERSHIP_STATE[x.ownership] || x.ownership || '归属未知') + ' · PID ' + (x.pid === null || x.pid === undefined ? '未知' : x.pid)
          : ((x === undefined || x === null) ? '未知' : String(x));  // 契约 §4.3：before/after 为对象；缺省显示“未知”
        kv('受管实例', (mg.stopped === true ? '已停止' : mg.stopped === false ? '未停止/未核验' : '停止结果未知')
          + '（' + ownPid(mg.before) + ' → ' + ownPid(mg.after) + '）' + (mg.residual ? '；存在残留' : ''));
      }
      if (rep.inflight) {
        const inf = rep.inflight;
        const CNT_LABEL = { actions: '动作', operations: '操作', plans: '计划', sessions: '会话', unknown: '未知', permits_open: '开放预留' };
        const cnt = x => (x && typeof x === 'object')
          ? (Object.keys(CNT_LABEL).filter(k => x[k] !== undefined && x[k] !== null)
              .map(k => CNT_LABEL[k] + ' ' + fmtNum(x[k])).join(' · ') || '无数据')
          : ((x === undefined || x === null) ? '未知' : String(x));  // 契约 §4.3：before/remaining 为对象
        kv('在途工作', '执行前：' + cnt(inf.before) + ' → 剩余：' + cnt(inf.remaining) + (inf.drained ? '（已排空）' : '（未完全排空）'));
      }
      if (rep.pause) kv('全局暂停', (rep.pause.changed ? '已设置（revision ' + rep.pause.revision + '）' : '未变化') + '；保留到下次启动，需显式恢复，QQ 在线不自动恢复 AI');
      if (Array.isArray(rep.notes) && rep.notes.length) kv('备注', rep.notes.join('；'));
      box.append(dl);
      card.append(box);
    }
    card.append(node('p', '退出只停止本机 MCP、引擎注册表与经核验归属（ownership=owned）的 SnowLuma 实例；不结束 QQ、外部控制器、DSH 或原生桌面壳；受管进程按核验身份结束，不得宣称已优雅关闭。', 'ah-muted'));
    page.append(card);
  }
  async function doExitPrepare(btn) {
    if (state.mock) { toastHint('模拟模式：已演示预览入口，未调用后端 prepare 接口。'); return; }
    btn.disabled = true;
    btn.textContent = '正在预览…';
    try {
      const pv = await apiAdmin('/components/exit/prepare', 'POST', { reason: '管理控制台发起退出预览' });
      state.exitPreview = pv;
      state.exitReport = null;
      toastHint(pv.ready
        ? '退出预览完成：请核对绑定与警告后执行（令牌 TTL ' + (pv.ttl_seconds !== undefined ? pv.ttl_seconds : '未知') + ' 秒）。'
        : '退出预览完成，但 ready=false：禁止执行退出。');
    } catch (e) {
      toastHint('退出预览失败：' + (EXIT_ERR[e.code] || (e.message + (e.code ? '（错误码 ' + e.code + '）' : ''))));
    } finally {
      btn.disabled = false;
      btn.textContent = '预览退出（prepare，只读）';
      renderPage();
    }
  }
  async function doExitExecute(btn) {
    if (state.mock) { toastHint('模拟模式：未调用后端 execute 接口。'); return; }
    const pv = state.exitPreview;
    if (!pv || !pv.token) { toastHint('缺少确认令牌，请先预览。'); return; }
    if (!confirm('确认执行组件退出？\n- 令牌绑定当前 runtime_revision/归属/端口，执行后不可撤销。\n- 将设置全局暂停：保留到下次启动，需显式恢复，QQ 在线不自动恢复 AI。\n- 不结束 QQ、外部控制器、DSH 或原生桌面壳。\n- 受管进程按核验身份结束，不宣称已优雅关闭。')) return;
    btn.disabled = true;
    btn.textContent = '正在执行退出…';
    try {
      const r = await apiAdmin('/components/exit', 'POST', { token: pv.token, operator: '管理控制台', reason: '组件退出', wait_seconds: 3 });
      state.exitReport = r;
      state.exitPreview = null;
      toastHint('退出执行完成：状态 ' + (r.state || '未知')
        + (r.written === false ? '；报告写入失败：' + (r.write_error || '原因未知') : '；详见“最近一次执行报告”。'));
    } catch (e) {
      state.exitPreview = null;  // 契约 0.4：confirm_*/state_changed/exit_busy 一律重新预览，不沿用旧令牌
      toastHint('退出执行失败：' + (EXIT_ERR[e.code] || (e.message + (e.code ? '（错误码 ' + e.code + '）' : ''))) + '；未重复执行，请重新预览。');
    } finally {
      btn.disabled = false;
      await loadAll();
      renderAll();
    }
  }

  /* §8.2 引擎注册表（只读；注册/心跳/注销由引擎侧调用，本页不提供写操作） */
  function renderEnginesCard(page) {
    const card = node('div', null, 'ah-card');
    card.append(node('h4', '引擎注册表（V1.2 §8.2，只读）'));
    const en = state.mock ? MOCK.engines : state.engines;
    if (state.mock) card.append(mockTag());
    if (!state.mock && state.enginesErr) card.append(node('div', '引擎注册表加载失败：' + state.enginesErr + '；本卡暂不可用。', 'ah-banner warn'));
    if (en && Array.isArray(en.engines)) {
      const dl = node('dl', null, 'ah-kv');
      const kv = (k, v) => { dl.append(node('dt', k), node('dd', v)); };
      kv('统计', '共 ' + fmtNum(en.total) + ' · 活跃 ' + fmtNum(en.active) + ' · 心跳过期 ' + fmtNum(en.stale)
        + ' · 已注销 ' + fmtNum(en.retired) + ' · 类型 ' + (Array.isArray(en.kinds) ? en.kinds.join(',') : '未知'));
      card.append(dl);
      if (!en.engines.length) {
        card.append(node('p', '当前没有已注册引擎（控制器接入由 Codex 负责，见未纳管能力）。', 'ah-muted'));
      } else {
        en.engines.forEach(g => {
          const row = node('div', null, 'ah-row');
          row.style.marginBottom = '8px';
          const h = g.health || {};
          row.append(
            node('span', (g.name || g.id) + '（' + (ENGINE_KIND[g.kind] || g.kind || '未知类型') + '）'),
            node('span', ENGINE_STATE[g.state] || g.state || '未知', 'ah-badge ' + (g.state === 'active' ? 'ok' : (g.state === 'stale' ? 'warn' : ''))),
            node('span', '实例 ' + (g.instance || '—') + ' · 代次 ' + fmtNum(g.generation)
              + ' · 心跳 ' + (h.heartbeat_age !== undefined && h.heartbeat_age !== null ? h.heartbeat_age + ' 秒前' : '未知')
              + (h.expires_in !== undefined && h.expires_in !== null
                ? (h.expires_in < 0 ? ' · 已过期 ' + Math.abs(Math.round(h.expires_in)) + ' 秒' : ' · ' + Math.round(h.expires_in) + ' 秒后过期')
                : '')
              + ' · 开放预留 ' + fmtNum(g.open_permits)
              + ' · 授权修订 ' + (g.authorization_revision !== undefined && g.authorization_revision !== null ? g.authorization_revision : '未知')
              + ' · runtime 修订 ' + fmtNum(g.runtime_revision), 'ah-muted'),
          );
          card.append(row);
        });
      }
    } else if (!en) {
      card.append(node('p', '暂不可用：未获取引擎注册表数据。', 'ah-muted'));
    }
    card.append(node('p', '心跳只证明实例仍在线；每次派发阶段都会重新检查停止、授权与代次。引擎注册/心跳/注销由引擎侧（Codex 控制器）调用，本页只读。', 'ah-muted'));
    page.append(card);
  }

  /* §8.3 派发许可（六阶段语义：admission 为短时准入，start 才进入传输） + §8.4 活动租约（fencing）；只读，写操作由引擎侧调用 */
  function renderDispatchLeasesCard(page) {
    const card = node('div', null, 'ah-card');
    card.append(node('h4', '派发许可（V1.2 §8.3，六阶段语义，只读）'));
    const dp = state.mock ? MOCK.permits : state.permits;
    if (state.mock) card.append(mockTag());
    if (!state.mock && state.permitsErr) card.append(node('div', '派发列表加载失败：' + state.permitsErr + '；本卡暂不可用。', 'ah-banner warn'));
    if (dp && Array.isArray(dp.permits)) {
      if (!dp.permits.length) {
        card.append(node('p', '当前没有派发记录。', 'ah-muted'));
      } else {
        dp.permits.forEach(p => {
          const row = node('div', null, 'ah-row');
          row.style.marginBottom = '8px';
          row.append(
            node('span', (p.action || p.id) + (p.category ? '（' + p.category + '）' : '') + (p.automatic ? ' · 自动（需租约）' : ' · 手动')),
            node('span', PERMIT_STATE[p.state] || p.state || '未知', 'ah-badge '
              + (p.state === 'DONE' ? 'ok' : (p.state === 'RESERVED' || p.state === 'PERMITTED' || p.state === 'TRANSMITTING' ? 'warn' : (p.state === 'FAILED' || p.state === 'UNKNOWN' ? 'err' : '')))),
            node('span', (p.conversation || '—') + ' · 账号 ' + (p.account || '—')
              + ' · 创建 ' + fmtTime(p.created) + ' · 过期 ' + fmtTime(p.expires)
              + (p.lease_fencing ? ' · 租约 fencing=' + p.lease_fencing : ''), 'ah-muted'),
          );
          card.append(row);
          if (p.stage_note) card.append(node('div', p.stage_note, 'ah-block none'));
        });
      }
      card.append(node('p', '显示最近 ' + dp.permits.length + ' 条（共 ' + fmtNum(dp.total) + (dp.has_more ? '，有更多未显示' : '') + '）。', 'ah-muted'));
    } else if (!dp) {
      card.append(node('p', '暂不可用：未获取派发列表数据。', 'ah-muted'));
    }
    card.append(node('p', '六阶段：check → reserve（数据库预留）→ permit（许可）→ admission（transmit 只签发短时准入，状态仍 PERMITTED、may_send=false）→ transmit_enter（POST …/start 消费准入后才进入传输）→ receipt（回执）。实际发送走 POST …/deliver（网关序列锁）。预留/许可/准入都不等于已发送；TRANSMITTING 不能撤回且不代表已送达（real_transport=false）；UNKNOWN 不自动重试。', 'ah-muted'));
    page.append(card);

    const lcard = node('div', null, 'ah-card');
    lcard.append(node('h4', '活动租约（V1.2 §8.4，fencing，只读）'));
    const le = state.mock ? MOCK.leases : state.leases;
    if (state.mock) lcard.append(mockTag());
    if (!state.mock && state.leasesErr) lcard.append(node('div', '租约列表加载失败：' + state.leasesErr + '；本卡暂不可用。', 'ah-banner warn'));
    if (le && Array.isArray(le.leases)) {
      if (!le.leases.length) {
        lcard.append(node('p', '当前没有活动租约。', 'ah-muted'));
      } else {
        le.leases.forEach(l => {
          const row = node('div', null, 'ah-row');
          row.style.marginBottom = '8px';
          row.append(
            node('span', (l.account || '—') + ' @ ' + (l.conversation || '—')),
            node('span', l.active ? '有效' : '已失效', 'ah-badge ' + (l.active ? 'ok' : '')),
            node('span', (l.engine_name || l.engine_id || '—') + ' · 代次 ' + fmtNum(l.generation)
              + ' · fencing=' + (l.fencing_token || '—')
              + ' · 取得 ' + fmtTime(l.acquired) + ' · 过期 ' + fmtTime(l.expires_at), 'ah-muted'),
          );
          lcard.append(row);
        });
      }
    } else if (!le) {
      lcard.append(node('p', '暂不可用：未获取租约数据。', 'ah-muted'));
    }
    lcard.append(node('p', '同账号/会话只有一个有效拥有者；过期后可接管，fencing 令牌单调递增。租约获取/释放由引擎侧调用，本页只读。', 'ah-muted'));
    page.append(lcard);
  }

  /* 系统设置 */
  function pageSettings(page) {
    if (window.TulpaFormalPages && state.detail !== 'about') { page.append(node('h3','系统与外观'),window.TulpaFormalPages.landing('settings')); return; }
    page.append(node('h3', '系统与外观'));
    const card = node('div', null, 'ah-card');
    card.append(node('h4', 'Fabula · 主题与角色'));
    card.append(node('p', 'Claude 与 GPT 玻璃主题、默认静态立绘可独立选择和交叉组合。管理功能从六个正式导航进入；人物没有点击热点或表情差分。', 'ah-muted'));
    card.append(node('p', 'Fabula ' + ((state.desktop && state.desktop.version) || '版本读取中'), 'ah-muted'));
    const details=node('button','查看版本、程序与数据位置','ah-btn');details.onclick=()=>navigate('components');card.append(details);
    card.append(node('p', '记忆与聊天记录保存在本机数据目录；本地保存不等于调用模型时也会发送全部记忆——只有按需检索或实际调用模型时，相关片段才会发送给当前模型服务商。位置与迁移见“记忆与数据位置”。', 'ah-muted'));
    card.append(node('p', '本控制台保存显示偏好及未确认预算追加的请求标识；不保存凭据，不把本机缓存作为运行状态或账本。运行状态一律以本机管理接口为准。', 'ah-muted'));
    card.append(node('p', '模拟模式与真实配置完全隔离：模拟数据只用于演示布局，切换回真实模式后不残留任何模拟状态。', 'ah-muted'));
    page.append(card);
  }

  /* ---------- 右侧活动摘要（合并真实动作与请求；断线/失败如实显示；不自动轮询）
     渲染策略：先比对数据签名，数据未变化时直接跳过；变化时优先改写已有节点的 textContent，
     只有结构变化才重建对应卡片，避免每 3 秒 aside.replaceChildren() 打断选择文字或点击按钮。 ---------- */
  const asideExpanded = new Map();
  const asideRenderCache = { mode: null, refSig: null, refs: null, cards: {} };

  function syncProgress(track, fill, percent) {
    if (percent !== null) {
      track.setAttribute('role', 'progressbar');
      track.setAttribute('aria-label', '今日已用额度');
      track.setAttribute('aria-valuemin', '0');
      track.setAttribute('aria-valuemax', '100');
      track.setAttribute('aria-valuenow', String(percent));
      fill.style.width = percent + '%';
    } else {
      for (const name of ['role', 'aria-label', 'aria-valuemin', 'aria-valuemax', 'aria-valuenow']) track.removeAttribute(name);
      fill.style.width = '0%';
    }
  }

  function referenceActivityRow(item) {
    const b = node('button', null, 'reference-activity-row'); b.type = 'button';
    const text = node('span', null, 'reference-activity-copy');
    const summary = node('strong', item.summary || '活动记录');
    const result = node('small', ACT_RESULT[item.result] || item.result || '结果待确认');
    text.append(summary, result);
    const clock = item.at ? new Date(item.at * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }) : '—';
    const time = node('time', clock);
    b.append(node('span', item.source === 'runtime' ? '◷' : '◌', 'reference-activity-icon'), text, time, node('span', '›', 'reference-chevron'));
    b.onclick = () => navigate(/chat|message/.test(item.source || '') ? 'messages' : 'errors');
    return { button: b, summary, result, time };
  }

  function fillReferenceActivity(card, items, activityErr) {
    for (const child of [...card.children]) if (child.tagName !== 'H4') child.remove();
    if (activityErr) card.append(node('p', '记录读取失败，以下为上次记录', 'reference-empty'));
    if (!items.length) card.append(node('p', activityErr ? '活动暂时无法读取' : '暂无消息活动', 'reference-empty'));
    const shown = items.slice(0, 2);
    const rows = shown.map(item => referenceActivityRow(item));
    rows.forEach(row => card.append(row.button));
    return { ids: shown.map(item => item.id), err: activityErr, rows };
  }

  function renderReferenceAside(aside) {
    const d=state.mock?null:state.daily,rt=state.rt,uni=state.uni;
    const emergency=Boolean(uni?.emergency?.engaged||rt?.emergency);
    const paused=Boolean(rt?.pauses?.some(p=>p.scope_type==='global'&&p.active!==false));
    const stopped=Boolean(d?.intent?.stopped),ready=d?.reply_ready===true&&!state.dailyErr&&!emergency&&!paused;
    const tone=ready?'ready':emergency?'danger':d?'warning':'unknown';
    const label=emergency?'已紧急停止':paused||stopped?'已暂停':ready?'正在运行':d?'需要检查':'状态待采集';
    const reason=state.dailyErr?'状态读取失败，请重新检查':emergency?'需要明确解除急停':paused||stopped?'按你的要求暂停中':ready?'QQ 连接正常':d?.blockers?.[0]?.label||'请检查 QQ 与模型连接';
    const today=state.usage?.summary?.today;
    const tokens=today?.total_tokens,known=typeof tokens==='number'&&Number.isFinite(tokens);
    const limit=state.budget?.topups?.effective_daily_tokens??state.budget?.policy?.daily_tokens;
    const finite=typeof limit==='number'&&limit>0,percent=known&&finite?Math.min(100,Math.max(0,tokens/limit*100)):null;
    const items=state.activity?.items||[];
    const activityErr=Boolean(state.activityErr);
    const canPause=ready&&!emergency&&!paused,canResume=paused&&!emergency;
    const controlLabel=emergency?'检查急停':canResume?'恢复群聊':canPause?'暂停群聊':stopped?'恢复设置':'连接设置';
    const sig=JSON.stringify([state.mock,label,reason,tone,known?tokens:null,limit,percent,activityErr,
      items.slice(0,2).map(i=>[i.id,i.at,i.source,i.result,i.summary]),canPause,canResume,controlLabel,state.dailyErr]);

    if (asideRenderCache.mode==='reference' && aside.dataset.asideMode==='reference' && asideRenderCache.refs && asideRenderCache.refs.statusButton.isConnected) {
      if (asideRenderCache.refSig === sig) return;
      // 局部更新：只改文本与状态，不移动节点
      const refs = asideRenderCache.refs;
      if (refs.statusButton.dataset.tone !== tone) refs.statusButton.dataset.tone = tone;
      if (refs.statusStrong.textContent !== label) refs.statusStrong.textContent = label;
      if (refs.statusSmall.textContent !== reason) refs.statusSmall.textContent = reason;
      refs.statusButton.onclick = () => navigate(emergency||paused||stopped?'runtime':'components');
      const usageText = known ? fmtNum(tokens) : '待采集';
      const unitText = known ? 'tokens' : '';
      if (refs.usageStrong.textContent !== usageText) refs.usageStrong.textContent = usageText;
      if (refs.usageUnit.textContent !== unitText) refs.usageUnit.textContent = unitText;
      const percentText = percent !== null ? percent.toFixed(1) + '%' : limit === 0 ? '未设上限' : '用量待确认';
      if (refs.percent.textContent !== percentText) refs.percent.textContent = percentText;
      syncProgress(refs.track, refs.fill, percent);
      const shown = items.slice(0, 2);
      const ids = shown.map(item => item.id);
      if (refs.activityState.err !== activityErr || ids.length !== refs.activityState.ids.length || ids.some((id, i) => id !== refs.activityState.ids[i])) {
        refs.activityState = fillReferenceActivity(refs.activity, items, activityErr);
      } else {
        shown.forEach((item, i) => {
          const row = refs.activityState.rows[i];
          const summaryText = item.summary || '活动记录';
          const resultText = ACT_RESULT[item.result] || item.result || '结果待确认';
          const clock = item.at ? new Date(item.at * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }) : '—';
          if (row.summary.textContent !== summaryText) row.summary.textContent = summaryText;
          if (row.result.textContent !== resultText) row.result.textContent = resultText;
          if (row.time.textContent !== clock) row.time.textContent = clock;
          row.button.onclick = () => navigate(/chat|message/.test(item.source || '') ? 'messages' : 'errors');
        });
      }
      if (refs.controlIcon.textContent !== (canPause ? 'Ⅱ' : '▷')) refs.controlIcon.textContent = canPause ? 'Ⅱ' : '▷';
      if (refs.controlLabel.textContent !== controlLabel) refs.controlLabel.textContent = controlLabel;
      refs.control.onclick = () => canPause ? pauseGlobal(refs.control) : canResume ? resumePause({ scope_type: 'global', scope_id: '' }, refs.control) : navigate(emergency ? 'runtime' : 'onboarding');
      asideRenderCache.refSig = sig;
      return;
    }

    aside.replaceChildren();
    aside.classList.add('reference-home-aside');
    aside.dataset.asideMode = 'reference';
    asideRenderCache.mode = 'reference';
    asideRenderCache.cards = {};
    const refs = {};
    const card=(title,id)=>{const s=node('section',null,'reference-card');s.id=id;const heading=node('h4');heading.innerHTML='<svg aria-hidden="true"><use href="#'+(id==='reference-status'?'i-chat':id==='reference-usage'?'i-data':id==='reference-activity'?'i-chat':'i-sliders')+'"/></svg>';heading.append(document.createTextNode(title));s.append(heading);aside.append(s);return s;};
    const status=card('群聊状态','reference-status');
    const statusButton=node('button',null,'reference-status-button');statusButton.type='button';
    statusButton.dataset.tone=tone;
    const statusStrong=node('strong',label),statusSmall=node('small',reason);
    const copy=node('span',null,'reference-status-copy');copy.append(statusStrong,statusSmall);
    statusButton.append(node('span','','reference-status-dot'),copy,node('span','›','reference-chevron'));
    statusButton.onclick=()=>navigate(emergency||paused||stopped?'runtime':'components');status.append(statusButton);
    const usage=card('今日用量','reference-usage');
    const usageButton=node('button',null,'reference-usage-button');usageButton.type='button';usageButton.onclick=()=>navigate('usage');
    const usageStrong=node('strong',known?fmtNum(tokens):'待采集'),usageUnit=node('span',known?'tokens':'');
    const number=node('div',null,'reference-token-number');
    number.append(usageStrong,usageUnit,node('span','›','reference-chevron'));usageButton.append(number);
    const progress=node('div',null,'reference-progress'),track=node('span',null,'reference-progress-track'),fill=node('span',null,'reference-progress-fill');
    syncProgress(track,fill,percent);
    const percentEl=node('span',percent!==null?percent.toFixed(1)+'%':limit===0?'未设上限':'用量待确认');
    track.append(fill);progress.append(track,percentEl);usageButton.append(progress);usage.append(usageButton);
    const activity=card('活动与回复','reference-activity');
    const activityState=fillReferenceActivity(activity,items,activityErr);
    const quick=card('快捷操作','reference-quick'),actions=node('div',null,'reference-quick-actions');
    const control=node('button',null,'reference-quick-button');control.type='button';
    const controlIcon=node('span',canPause?'Ⅱ':'▷','reference-quick-icon'),controlLabelEl=node('span',controlLabel);
    control.append(controlIcon,controlLabelEl);
    control.onclick=()=>canPause?pauseGlobal(control):canResume?resumePause({scope_type:'global',scope_id:''},control):navigate(emergency?'runtime':'onboarding');
    const logs=node('button',null,'reference-quick-button');logs.type='button';logs.append(node('span','▤','reference-quick-icon'),node('span','查看日志'));logs.onclick=()=>navigate('errors');actions.append(control,logs);quick.append(actions);
    refs.statusButton=statusButton;refs.statusStrong=statusStrong;refs.statusSmall=statusSmall;
    refs.usageStrong=usageStrong;refs.usageUnit=usageUnit;refs.percent=percentEl;refs.track=track;refs.fill=fill;
    refs.activity=activity;refs.activityState=activityState;
    refs.control=control;refs.controlIcon=controlIcon;refs.controlLabel=controlLabelEl;
    asideRenderCache.refs=refs;
    asideRenderCache.refSig=sig;
  }

  /* 默认（非参考主题）右栏：按卡片比对签名，只更新文本，结构变化才重建该卡片 */
  function asideDetails(key, summary, lines) {
    const d = node('details');
    d.dataset.asideSection = key;
    d.open = asideExpanded.get(key) || false;
    d.addEventListener('toggle', () => { if (d.isConnected) asideExpanded.set(key, d.open); });
    const summaryEl = node('summary', summary);
    d.append(summaryEl);
    const lineEls = lines.map(text => node('p', text));
    lineEls.forEach(p => p.className = 'ah-muted');
    d.append(...lineEls);
    return { el: d, summaryEl, lines, lineEls };
  }

  function buildAsideItem(item) {
    if (item.t === 'p' || item.t === 'div') return { el: node(item.t, item.text, item.cls) };
    if (item.t === 'row') {
      const line = node('div', null, 'ah-summary-row');
      line.append(node('span', item.label, 'ah-muted'), node('strong', item.value));
      return { el: line };
    }
    if (item.t === 'button') {
      const b = node('button', item.text, 'ah-btn');
      b.type = 'button';
      if (item.id) b.id = item.id;
      b.disabled = Boolean(item.disabled);
      b.onclick = () => item.action(b);
      return { el: b };
    }
    if (item.t === 'details') {
      const d = asideDetails(item.keep || item.k, item.summary, item.lines);
      return { el: d.el, details: d };
    }
    if (item.t === 'act') {
      const row = node('div', null, 'ah-act');
      if (item.kindTag) row.append(node('span', item.kindTag, 'ah-badge'));
      const main = node('div', null, 'ah-act-main');
      const title = node('div', item.title, 'ah-act-title');
      const meta = node('div', item.meta, 'ah-act-meta');
      main.append(title, meta);
      const badge = node('span', item.badgeText, 'ah-badge ' + (item.badgeCls || ''));
      row.append(main, badge);
      return { el: row, title, meta, badge };
    }
    return { el: node('div') };
  }

  function patchAsideItem(rec, item) {
    const el = rec.el;
    if (item.t === 'p' || item.t === 'div') {
      if (el.textContent !== item.text) el.textContent = item.text;
      const cls = item.cls || '';
      if (el.className !== cls) el.className = cls;
    } else if (item.t === 'row') {
      const strong = el.lastElementChild;
      if (strong.textContent !== item.value) strong.textContent = item.value;
    } else if (item.t === 'button') {
      if (el.textContent !== item.text) el.textContent = item.text;
      if (item.id && el.id !== item.id) el.id = item.id;
      if (el.disabled !== Boolean(item.disabled)) el.disabled = Boolean(item.disabled);
      el.onclick = () => item.action(el);
    } else if (item.t === 'details') {
      const d = rec.details;
      if (d.summaryEl.textContent !== item.summary) d.summaryEl.textContent = item.summary;
      if (JSON.stringify(d.lines) !== JSON.stringify(item.lines)) {
        d.lineEls.forEach(n => n.remove());
        d.lines = item.lines;
        d.lineEls = item.lines.map(text => { const p = node('p', text, 'ah-muted'); d.el.append(p); return p; });
      }
    } else if (item.t === 'act') {
      if (rec.title.textContent !== item.title) rec.title.textContent = item.title;
      if (rec.meta.textContent !== item.meta) rec.meta.textContent = item.meta;
      if (rec.badge.textContent !== item.badgeText) rec.badge.textContent = item.badgeText;
      const badgeCls = 'ah-badge ' + (item.badgeCls || '');
      if (rec.badge.className !== badgeCls) rec.badge.className = badgeCls;
    }
  }

  function syncAsideCard(aside, id, title, items) {
    const sig = JSON.stringify(items);
    const struct = items.map(i => i.t + ':' + i.k).join('|');
    const cache = asideRenderCache.cards[id];
    if (cache && cache.el.isConnected) {
      for (const detail of cache.el.querySelectorAll('details[data-aside-section]')) asideExpanded.set(detail.dataset.asideSection, detail.open);
      if (cache.sig === sig) return;
      if (cache.struct === struct) {
        items.forEach(item => patchAsideItem(cache.refs[item.k], item));
        cache.sig = sig;
        return;
      }
    }
    const el = node('section', null, 'ah-card ah-summary');
    el.id = id;
    el.append(node('h4', title));
    const refs = {};
    items.forEach(item => {
      const rec = buildAsideItem(item);
      refs[item.k] = rec;
      el.append(rec.el);
    });
    if (cache && cache.el.isConnected) cache.el.replaceWith(el);
    else aside.append(el);
    asideRenderCache.cards[id] = { el, sig, struct, refs };
  }

  function renderDefaultAside(aside) {
    if (asideRenderCache.mode !== 'default' || aside.dataset.asideMode !== 'default') {
      aside.replaceChildren();
      aside.dataset.asideMode = 'default';
      asideRenderCache.mode = 'default';
      asideRenderCache.cards = {};
    }
    const uni = state.mock ? MOCK.uni : state.uni;
    const rt = state.mock ? MOCK.rt : state.rt;
    const budget = state.mock ? MOCK.budget : state.budget;
    const data = state.mock ? MOCK.usage : state.usage;
    const today = data && data.summary && data.summary.today;
    const account = budget && budget.provider_account;

    const usageItems = [];
    if (state.mock) {
      usageItems.push({ k: 'mock', t: 'p', text: '模拟模式：余额不查询后端', cls: 'ah-stale' });
    } else if (account && account.total !== null && account.total !== undefined) {
      const cur = account.currency || '';
      usageItems.push({ k: 'balanceLabel', t: 'div', text: '账户余额', cls: 'ah-balance-label' });
      usageItems.push({ k: 'balanceTotal', t: 'div', text: fmtMoney(account.total, cur), cls: 'ah-balance-total' });
      const parts = [];
      if (account.granted !== null && account.granted !== undefined) parts.push('赠送 ' + fmtMoney(account.granted, cur));
      if (account.topped_up !== null && account.topped_up !== undefined) parts.push('充值 ' + fmtMoney(account.topped_up, cur));
      usageItems.push({ k: 'balanceSub', t: 'p', text: (account.provider_label || '供应商') + (parts.length ? ' · ' + parts.join(' · ') : ''), cls: 'ah-balance-sub' });
      if (account.low) usageItems.push({ k: 'balanceWarn', t: 'p', text: '余额偏低（阈值 ' + fmtMoney(account.low_threshold, cur) + '）：仅提示，不阻断模型调用。', cls: 'ah-balance-warn' });
      else if (account.stale) usageItems.push({ k: 'balanceStale', t: 'p', text: '余额读数可能已过期；点“刷新余额”获取最新值。', cls: 'ah-stale' });
      if (account.error) usageItems.push({ k: 'balanceErr', t: 'p', text: '最近一次余额查询失败：' + account.error + '；显示的是上次成功读数。', cls: 'ah-stale' });
      usageItems.push({ k: 'rowSpent', t: 'row', label: '平台侧今日已用', value: account.today_spent === null || account.today_spent === undefined ? '今天尚未采样' : fmtMoney(account.today_spent, cur) });
    } else if (account && account.state === 'never_sampled') {
      usageItems.push({ k: 'neverSampled', t: 'p', text: '余额尚未采样；点“刷新余额”查询一次。', cls: 'ah-muted' });
    } else if (account && account.error) {
      usageItems.push({ k: 'balanceError', t: 'p', text: '余额查询失败：' + account.error + '；未把失败读数当作 0。', cls: 'ah-stale' });
    } else if (account && account.supported === false) {
      usageItems.push({ k: 'balanceUnsupported', t: 'p', text: '当前 API 地址不提供余额接口（支持 DeepSeek / OpenRouter）。', cls: 'ah-muted' });
    } else if (account && account.configured === false) {
      usageItems.push({ k: 'balanceNoKey', t: 'p', text: '未配置 API Key，无法查询供应商余额。', cls: 'ah-muted' });
    } else {
      usageItems.push({ k: 'balanceUnknown', t: 'p', text: '余额状态暂不可用；不把失败读数当作 0。', cls: 'ah-stale' });
    }
    usageItems.push({ k: 'tokenLabel', t: 'div', text: '今日已用 Token', cls: 'ah-balance-label' });
    usageItems.push({ k: 'tokenTotal', t: 'div', text: today ? fmtNum(today.total_tokens) : '读取失败 / 未采集', cls: 'ah-token-total' });
    usageItems.push({ k: 'tokenNote', t: 'p', text: 'Tokens · 本机记录' + (today && today.tokens_partial ? '（部分统计）' : ''), cls: 'ah-muted' });
    usageItems.push({ k: 'rowLimit', t: 'row', label: '当日额度', value: budget && budget.policy ? fmtNum((budget.topups && budget.topups.effective_daily_tokens) ?? budget.policy.daily_tokens) : '未知' });
    usageItems.push({ k: 'rowRemain', t: 'row', label: '预算剩余', value: budget && budget.remaining_tokens != null ? fmtNum(budget.remaining_tokens) : '未知 / 未设限额' });
    if (data && data.coverage) {
      usageItems.push({ k: 'rowReserved', t: 'row', label: '当前群聊预留', value: fmtNum(data.coverage.reserved_tokens ?? 0) });
      usageItems.push({ k: 'rowPending', t: 'row', label: '群聊待确认用量', value: fmtNum(data.coverage.pending_unknown_tokens ?? 0) });
    }
    usageItems.push({ k: 'rowCost', t: 'row', label: '估算费用', value: today ? fmtCost(today.estimated_cost, today.currency) : '未知' });
    if (!state.mock && (!account || (account.supported && account.configured))) {
      usageItems.push({ k: 'refreshButton', t: 'button', text: '刷新余额', action: button => refreshProviderBalance(button) });
    }
    usageItems.push({ k: 'moreButton', t: 'button', text: '用量明细与预算状态', action: () => navigate('usage') });
    syncAsideCard(aside, 'ah-usage-summary', '账户余额与今日用量', usageItems);

    const runningItems = [];
    if (state.mock) runningItems.push({ k: 'mock', t: 'p', text: '模拟数据 · 不调用后端', cls: 'ah-stale' });
    runningItems.push({ k: 'rowAi', t: 'row', label: 'AI', value: uni && uni.ai ? (AI_STATE[uni.ai.state] || '未知') : '读取失败 / 未采集' });
    runningItems.push({ k: 'rowQq', t: 'row', label: 'QQ账号', value: state.daily?.component ? (state.daily.component.qq_ready ? '最近校验就绪' : '尚未真实就绪') : '状态未采集' });
    const c = state.mock ? null : state.controller;
    const cfg = c && c.settings;
    const receiver = c && (c.receiver || (c.details && c.details.receiver));
    const rc = receiver && (receiver.state || receiver.status);
    let reply = state.controllerErr ? '读取失败' : !cfg ? '未知 / 未采集' : !cfg.enabled ? '未启用' : cfg.mode === 'observe' ? '仅观察（不发送）' : !c.running ? '已启用，未运行' : c.thread_alive !== true ? '已启用，线程未运行或未知' : !cfg.groups || !cfg.groups.length ? '未设置群范围' : !rc ? '已启用，接收状态未知' : !['connected', 'running', 'online'].includes(rc) ? '已启用，接收异常' : '已启用（当前驱动）';
    if (uni && uni.ai && ['stopped', 'paused', 'restricted'].includes(uni.ai.state) && cfg && cfg.enabled) reply += ' · AI受阻';
    runningItems.push({ k: 'rowReply', t: 'row', label: '自动回复', value: typeof state.daily?.reply_ready === 'boolean' ? (state.daily.reply_ready ? '可处理新消息' : state.daily.intent?.stopped ? '用户已停止' : '受阻／暂停') : reply });
    if (c && c.phase && c.phase !== 'running') runningItems.push({ k: 'rowPhase', t: 'row', label: '群聊阶段', value: ({ stopped: '已停止', running: '运行中', waiting: '等待连接', starting: '正在启动' }[c.phase] || c.phase) });
    runningItems.push({ k: 'rowModel', t: 'row', label: '模型', value: state.daily?.model ? (state.daily.model.configured ? (state.daily.model.name || '当前模型') + ' · 已配置' : '未配置') : '状态未采集' });
    if (uni && uni.emergency && uni.emergency.engaged && uni.emergency.persistence_confirmed === false) runningItems.push({ k: 'warnEstop', t: 'p', text: '急停落盘未确认', cls: 'ah-stale warn' });
    runningItems.push({ k: 'detailButton', t: 'button', text: '查看全部连接与阻断原因', action: () => navigate('components') });
    const globallyPaused = !!rt?.pauses?.some(p => p.scope_type === 'global' && p.active !== false);
    runningItems.push({ k: 'pauseButton', t: 'button', id: 'ah-global-pause', text: '全局暂停', disabled: globallyPaused, action: button => pauseGlobal(button) });
    runningItems.push({ k: 'resumeButton', t: 'button', id: 'ah-global-resume', text: '恢复全局暂停', disabled: !globallyPaused, action: button => resumePause({ scope_type: 'global', scope_id: '' }, button) });
    if (rt && Array.isArray(rt.pauses)) rt.pauses.forEach((p, i) => {
      if (p.scope_type === 'global') return;
      const scopeKey = p.scope_type + ':' + (p.scope_id || '') + ':' + i;
      runningItems.push({ k: 'scopePause:' + scopeKey, t: 'button', scope: scopeKey, text: '恢复此范围暂停', action: button => resumePause(p, button) });
    });
    const blocks = blockReasons();
    if (blocks.length) runningItems.push({ k: 'detailsBlockers', t: 'details', keep: 'blockers', summary: '查看 ' + blocks.length + ' 项阻塞原因', lines: blocks.map(b => b.title + '：' + b.detail) });
    if (uni && Array.isArray(uni.unmanaged) && uni.unmanaged.length) {
      runningItems.push({ k: 'detailsUnmanaged', t: 'details', keep: 'unmanaged', summary: '未纳管能力', lines: uni.unmanaged.map(item => (UNMANAGED_NAME[item.id] || item.id) + '：' + (item.reason || '未纳管')) });
    }
    if (uni && uni.inflight) runningItems.push({ k: 'inflight', t: 'p', text: '在途回执未知 ' + (uni.inflight.unknown ?? '未知') + ' 项；不自动重试', cls: 'ah-muted' });
    syncAsideCard(aside, 'ah-running-summary', '运行状态', runningItems);

    const activityItems = [];
    if (state.actionsErr || state.requestsErr) activityItems.push({ k: 'stale', t: 'p', text: '部分记录读取失败；以下为最近一次已获取内容', cls: 'ah-stale' });
    const actions = state.mock ? MOCK.actions : state.actions;
    const requests = state.mock ? MOCK.requests : state.requests;
    const ACT_STATE = { RUNNING: '', PENDING: 'warn', QUEUED: 'warn', CANCEL_REQUESTED: 'warn', SUCCEEDED: 'ok', FAILED: 'err', CANCELLED: '', UNKNOWN: 'warn' };
    const ACT_LABEL = { RUNNING: '执行中', PENDING: '待执行', QUEUED: '排队中', CANCEL_REQUESTED: '已请求取消', SUCCEEDED: '已成功', FAILED: '已失败', CANCELLED: '已取消', UNKNOWN: '未知' };
    let activityIndex = 0;
    if (actions && Array.isArray(actions.actions)) actions.actions.slice(0, 3).forEach(a => activityItems.push({
      k: 'act' + (activityIndex++), t: 'act',
      title: (a.category || '动作') + (a.conversation_id ? ' · ' + a.conversation_id : ''),
      meta: fmtTime(a.updated || a.created),
      badgeText: ACT_LABEL[a.state] || a.state || '未知',
      badgeCls: ACT_STATE[a.state] || 'warn',
    }));
    if (requests && Array.isArray(requests.items)) requests.items.slice(0, 2).forEach(a => activityItems.push({
      k: 'act' + (activityIndex++), t: 'act',
      title: (a.component || '请求') + (a.model ? ' · ' + a.model : ''),
      meta: fmtTime(a.at) + ' · ' + fmtNum(a.total_tokens) + ' tok · ' + fmtCost(a.estimated_cost, a.currency),
      badgeText: a.usage_state === 'confirmed' ? '已确认' : (a.usage_state || '未知'),
      badgeCls: a.failed ? 'err' : a.usage_state === 'confirmed' ? 'ok' : 'warn',
    }));
    if (!activityItems.length) activityItems.push({ k: 'empty', t: 'p', text: actions && requests ? '暂无记录' : '未知 / 未采集', cls: 'ah-muted' });
    activityItems.push({ k: 'logsButton', t: 'button', text: '完整动态与日志', action: () => navigate('body') });
    syncAsideCard(aside, 'ah-activity-summary', '最近动态', activityItems);
  }

  function renderAside() {
    const aside = $('ah-aside');
    if(document.documentElement.dataset.themeId==='deepseek-life'&&state.page==='overview'&&!state.detail){renderReferenceAside(aside);return;}
    aside.classList.remove('reference-home-aside');
    renderDefaultAside(aside);
  }

  async function refreshProviderBalance(button) {
    if (button) { button.disabled = true; button.textContent = '刷新中…'; }
    try {
      await apiAdmin('/usage/provider-account/refresh', 'POST', {});
      await loadAll();
    } catch (e) {
      toastHint('余额查询失败：' + e.message);
    } finally {
      // 右栏改为签名渲染后不会每次都重建按钮，这里显式恢复可点击状态
      if (button) { button.disabled = false; button.textContent = '刷新余额'; }
    }
  }

  async function autoRefreshProvider() {
    if (providerAutoTried || state.mock) return;
    const account = state.budget && state.budget.provider_account;
    if (!account || !account.supported || !account.configured || !account.stale) return;
    providerAutoTried = true;
    await refreshProviderBalance();
  }

  function actRow(a, kindTag) {
    const row = node('div', null, 'ah-act');
    if (kindTag) row.append(node('span', kindTag, 'ah-badge'));
    const main = node('div', null, 'ah-act-main');
    main.append(node('div', (a.category || '动作') + (a.conversation_id ? ' · ' + a.conversation_id : ''), 'ah-act-title'));
    main.append(node('div', fmtTime(a.updated || a.created), 'ah-act-meta'));
    const STATE = { RUNNING: '', PENDING: 'warn', QUEUED: 'warn', CANCEL_REQUESTED: 'warn', SUCCEEDED: 'ok', FAILED: 'err', CANCELLED: '', UNKNOWN: 'warn' };
    const LABEL = { RUNNING: '执行中', PENDING: '待执行', QUEUED: '排队中', CANCEL_REQUESTED: '已请求取消', SUCCEEDED: '已成功', FAILED: '已失败', CANCELLED: '已取消', UNKNOWN: '未知' };
    row.append(main, node('span', LABEL[a.state] || a.state || '未知', 'ah-badge ' + (STATE[a.state] || 'warn')));
    return row;
  }
  function actItemRow(it) {
    const row = node('div', null, 'ah-act');
    row.append(node('span', ACT_SOURCE[it.source] || it.source || '未知', 'ah-badge'));
    const main = node('div', null, 'ah-act-main');
    main.append(node('div', it.summary || '（后端未提供摘要）', 'ah-act-title'));
    const refs = [
      it.event_id ? '事件 ' + it.event_id : '',
      it.task_id ? '任务 ' + it.task_id : '',
      it.call_id ? '调用 ' + it.call_id : '',
    ].filter(Boolean).join(' · ');
    main.append(node('div', (it.at_iso ? isoTime(it.at_iso) : fmtTime(it.at)) + (refs ? ' · ' + refs : ''), 'ah-act-meta'));
    row.append(main,
      node('span', ACT_LEVEL[it.level] || it.level || '未知', 'ah-badge ' + (ACT_LEVEL_CLS[it.level] || 'warn')),
      node('span', ACT_RESULT[it.result] || it.result || '未知', 'ah-badge ' + (ACT_RESULT_CLS[it.result] || 'warn')));
    return row;
  }
  function reqRow(it, kindTag) {
    const row = node('div', null, 'ah-act');
    if (kindTag) row.append(node('span', kindTag, 'ah-badge'));
    const main = node('div', null, 'ah-act-main');
    main.append(node('div', (it.component || '请求') + (it.model ? ' · ' + it.model : ''), 'ah-act-title'));
    main.append(node('div', fmtTime(it.at) + ' · ' + fmtNum(it.total_tokens) + ' tok · ' + fmtCost(it.estimated_cost, it.currency), 'ah-act-meta'));
    row.append(main, node('span', it.usage_state === 'confirmed' ? '已确认' : (it.usage_state || '未知'), 'ah-badge ' + (it.failed ? 'err' : it.usage_state === 'confirmed' ? 'ok' : 'warn')));
    return row;
  }

  function renderFootbar() {
    const el = $('ah-lastupdate');
    if (state.mock) {
      el.textContent = '模拟模式：未连接后端';
      $('ah-contract').textContent = '契约 1.2（模拟）';
      $('ah-offline').hidden = true;
      return;
    }
    el.textContent = state.lastUpdate ? '更新于 ' + new Date(state.lastUpdate).toLocaleTimeString('zh-CN', { hour12: false }) : '尚未加载';
    $('ah-stale').hidden = !(state.lastUpdate && Date.now() - state.lastUpdate > STALE_MS);
    $('ah-offline').hidden = !offline;
    // 契约发现：版本与界面开发基线（1.2）比对；不匹配时明确警示，不静默兼容；
    // V1.2 关键能力（准入派发/停止边界）缺失或 real_transport / native_shell_managed_exit 声明异常时同样警示
    const c = state.contract;
    const cEl = $('ah-contract');
    if (!c) cEl.textContent = state.contractErr ? '契约未知（' + state.contractErr + '）' : '契约未知（待联调）';
    else if (c.contract_version === '1.2') {
      const cap = c.capabilities || {};
      const capBad = [];
      if (cap.dispatch_admission !== true) capBad.push('dispatch_admission');
      if (cap.stop_dispatch_boundary !== true) capBad.push('stop_dispatch_boundary');
      if (cap.budget_policy !== true) capBad.push('budget_policy');
      if (cap.budget_topup !== true) capBad.push('budget_topup');
      if (cap.activity_cursor !== true) capBad.push('activity_cursor');
      if (cap.model_unbind !== true) capBad.push('model_unbind');
      if (cap.real_transport !== false && !(cap.real_transport === true && cap.managed_product_transport === true)) capBad.push('real_transport');
      if (cap.native_shell_managed_exit !== false && !(cap.native_shell_managed_exit === true && cap.managed_product_transport === true)) capBad.push('native_shell_managed_exit');
      if (capBad.length) {
        cEl.textContent = '契约 1.2 但能力声明异常：' + capBad.join('、');
        cEl.classList.add('warn');
      } else {
        cEl.textContent = '契约 1.2' + (c.baseline ? ' · 基线 ' + c.baseline : '');
        cEl.classList.remove('warn');
      }
    } else {
      cEl.textContent = '契约版本不匹配：后端 ' + c.contract_version + '，界面按 1.2 开发；字段可能有差异';
      cEl.classList.add('warn');
    }
  }

  /* ---------- 紧急停止 / 解除（关键交互，规则见文件头） ---------- */
  function setEstopPending(on, text) {
    const estop = $('ah-estop');
    estop.disabled = on;
    estop.classList.toggle('pending', on);
    estop.textContent = text;
  }
  async function engageEmergency(sourceBtn) {
    if (state.mock) {
      toastHint('模拟模式：已演示停止流程，未调用后端；真实模式下点击会立即发送认证停止请求。');
      return;
    }
    // 无二次确认、不等模型；不携带修订号，过期页面不被前端阻止。
    if (sourceBtn) { sourceBtn.disabled = true; sourceBtn.textContent = '正在停止…'; }
    setEstopPending(true, '正在停止·等待确认…');
    try {
      const r = await apiRt('/emergency', 'POST', {
        action: 'engage', operator: '管理控制台', reason: '管理控制台紧急停止', idempotency_key: uuid(),
      });
      // 权威结果：如实呈现 cleanup / 在途 / 未知，不乐观显示成功
      const parts = [];
      if (r.persistence_confirmed === false) parts.push('本进程已阻断，但急停持久化未确认；请排查存储，不保证重启后仍受保护');
      if (r.changed === false) parts.push('状态未变化（可能已处于急停）');
      if (r.cleanup === 'completed') parts.push('会话清理已完成（停止会话 ' + (r.stopped_sessions === null || r.stopped_sessions === undefined ? '数量未知' : r.stopped_sessions) + ' 个）');
      else if (r.cleanup === 'pending') parts.push('会话清理进行中');
      else if (r.cleanup === 'unknown') parts.push('会话清理状态未知（可能存在在途操作，以真实回执为准）');
      else if (r.cleanup === 'not_available') parts.push('当前实例无清理能力（外部控制器 / 模型请求 / DSH 未接管，不能确认已停止）');
      else parts.push('清理状态：未知');
      toastHint('急停指令已被后端接受：' + parts.join('；') + (r.note ? '。' + r.note : ''));
    } catch (e) {
      // 失败/断线：明确“未确认停止”，不显示成功；重查事实，不自动重发
      // 契约 0.4：错误按 error_code 呈现（如 version_conflict / permission_denied / service_unavailable）
      toastHint('停止未确认：' + e.message + (e.code ? '（错误码 ' + e.code + (e.currentRevision !== undefined ? '，当前 revision ' + e.currentRevision : '') + '）' : '')
        + '。已重新查询状态，以当前事实为准；可再次点击重试。');
    } finally {
      if (sourceBtn) { sourceBtn.disabled = false; sourceBtn.textContent = '紧急停止'; }
      await loadAll();
      renderAll();
    }
  }
  async function releaseEmergency() {
    if (state.mock) { toastHint('模拟模式：未调用后端。'); return; }
    // 解除是独立管理动作，需明确确认；不与“保存权限”等混用
    if (!confirm('解除紧急停止锁存？\n仅解除急停锁存：分范围暂停仍保持，需分别恢复；不会自动恢复聊天或补发旧任务。')) return;
    const btn = $('ah-release');
    btn.disabled = true;
    try {
      const r = await apiRt('/emergency', 'POST', {
        action: 'release', operator: '管理控制台', reason: '管理控制台显式解除急停', idempotency_key: uuid(),
      });
      toastHint('已解除急停锁存。' + (r.note || '') + ' 如有暂停仍需分别恢复。');
    } catch (e) {
      toastHint('解除结果未确认：' + e.message + (e.code ? '（错误码 ' + e.code + '）' : '') + '；已重查状态，不自动重发。');
    } finally {
      btn.disabled = false;
      await loadAll();
      renderAll();
    }
  }

  /* ---------- 轮询（契约 0.6 建议：运行状态 2–5s、动作/活动 3–10s、用量 15–60s；不提供 WebSocket） ---------- */
  const POLL_FAST = 3000;   // unified + status（运行状态）
  const POLL_ACTIVITY_EVERY = 2;  // 每 2 轮（约 6s）拉活动摘要
  const POLL_SLOW_EVERY = 10;     // 每 10 轮（约 30s）拉会话/用量/权限/桌面
  let pollTimer = null, pollGen = 0, pollTick = 0, offline = false;
  let providerAutoTried = false;

  function startPolling() {
    stopPolling();
    if (state.mock) return;
    pollTick = 0;  // 每次进入重新开始轮询周期
    schedulePoll(POLL_FAST);
  }
  function stopPolling() {
    pollGen++;
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
  }
  function schedulePoll(ms) {
    const gen = pollGen;
    pollTimer = setTimeout(() => pollOnce(gen), ms);
  }
  async function pollOnce(gen) {
    pollTimer = null;
    if (gen !== pollGen || shell.hidden || state.mock) return;
    if (document.hidden) { schedulePoll(POLL_FAST); return; }  // 页面隐藏：不请求，稍后再看
    try { await pollRound(); } catch (e) { /* 单轮失败由 offline 标记呈现 */ }
    if (gen !== pollGen || shell.hidden || state.mock) return;
    schedulePoll(POLL_FAST);
  }
  async function pollRound() {
    pollTick++;
    const fast = await Promise.allSettled([apiRt('/unified'), apiRt('/status'), apiDesktop('/controller'), apiDesktop('/start'),apiAdmin('/daily/status')]);
    apply(fast[0], 'uni', 'uniErr');
    apply(fast[1], 'rt', 'rtErr');
    apply(fast[2], 'controller', 'controllerErr');
    apply(fast[3], 'onboard', 'onboardErr');apply(fast[4],'daily','dailyErr');renderDailyStatus();
    const wasOffline = offline;
    // 本机回环：fast 档全部失败视为连接断开；恢复成功后全量重拉（契约 0.6：不沿用旧缓存继续放行）
    offline = fast.slice(0, 2).every(p => p.status === 'rejected');
    if (offline) { renderShell(); return; }
    state.lastUpdate = Date.now();
    if (wasOffline) { await loadAll(); renderAll(); return; }
    const jobs = [];
    if (pollTick % POLL_SLOW_EVERY === 0) jobs.push(Promise.allSettled([apiAdmin('/usage/budget'), apiAdmin('/model-binding')]).then(([b, m]) => { apply(b, 'budget', 'budgetErr'); apply(m, 'binding', 'bindingErr'); }));
    if (pollTick % POLL_ACTIVITY_EVERY === 0) jobs.push(Promise.allSettled([apiRt('/actions?limit=10'), apiAdmin('/usage/requests?limit=5')]).then(([a, r]) => {
      apply(a, 'actions', 'actionsErr'); apply(r, 'requests', 'requestsErr');
    }));
    if (pollTick % POLL_SLOW_EVERY === 0) jobs.push(Promise.allSettled([apiMcp('/chats'), apiAdmin('/usage/summary'), apiAdmin('/permissions'), apiDesktop('/status'), apiAdmin('/usage/pricing'), Promise.resolve(null), Promise.resolve(null), apiAdmin('/engines'), apiAdmin('/dispatch?limit=20'), apiAdmin('/leases')]).then(([c, u, p, d, pr, cp, pt, en, dp, le]) => {
      apply(c, 'chats'); apply(u, 'usage', 'usageErr'); apply(p, 'perm', 'permErr'); apply(d, 'desktop', 'deskErr'); apply(pr, 'pricing', 'pricingErr');
      apply(cp, 'components', 'componentsErr'); apply(pt, 'ports', 'portsErr');
      apply(en, 'engines', 'enginesErr'); apply(dp, 'permits', 'permitsErr'); apply(le, 'leases', 'leasesErr');
    }));
    if (jobs.length) await Promise.all(jobs);
    renderShell();  // 只刷顶栏/侧栏/底栏，不重建中央页面
  }
  // 契约 0.6：页面隐藏暂停轮询；恢复可见立即重拉
  function onVisibility() {
    if (shell.hidden || state.mock || document.hidden) return;
    stopPolling();
    schedulePoll(0);
  }
  if (typeof document.addEventListener === 'function') document.addEventListener('visibilitychange', onVisibility);

  /* ---------- 进入 / 退出 ---------- */
  function enter() {
    shell.hidden = false;
    document.body.classList.add('tulpa-navigation-active');
    readRoute(false);
    mountChat();
    renderNav();
    renderPage();
    state.mock = (() => { try { return localStorage.getItem(MOCK_KEY) === '1'; } catch (e) { return false; } })();
    $('ah-mock-toggle').checked = state.mock;
    providerAutoTried = false;
    loadAll().then(() => { renderAll(); autoRefreshProvider(); });
    if (state.mock) stopPolling(); else startPolling();
  }
  function leave() {
    shell.hidden = true; stopPolling();
    document.body.classList.remove('tulpa-navigation-active');
    if (workspace && originalShell) originalShell.append(workspace);
    if (oldSidebar && originalShell) originalShell.prepend(oldSidebar);
  }
  window.TulpaAdminHome = { enter, leave, navigate, openThoughts(opts) { pendingThoughtsFocus = opts || null; navigate('thoughts'); }, engageEmergency, releaseEmergency, state, renderFormal(id,host) { if(id==='components')pageBody(host); else if(id==='about')pageSettings(host); else if(id==='model-reset')renderModelReset(host); } };
  if (typeof window.addEventListener === 'function') window.addEventListener('tulpa-maintenance-changed', async () => { await loadAll(); renderShell(); });

  $('ah-back').onclick = () => navigate('overview');
  $('ah-history').onclick = () => navigate('messages');
  $('ah-aside-toggle').onclick = () => {
    const aside = $('ah-aside');
    if(shell.dataset.editing==='true'){
      shell.dataset.editAside=shell.dataset.editAside==='open'?'closed':'open';
      aside.hidden=false;
      const open=shell.dataset.editAside==='open';
      $('ah-aside-toggle').setAttribute('aria-expanded',String(open));
      $('ah-aside-toggle').textContent=open?'收起运行摘要':'查看运行摘要';return;
    }
    if(shell.dataset.worldCompact==='true'){
      shell.dataset.worldAside=shell.dataset.worldAside==='open'?'closed':'open';
      aside.hidden=false;
      const open=shell.dataset.worldAside==='open';
      $('ah-aside-toggle').setAttribute('aria-expanded',String(open));
      $('ah-aside-toggle').textContent=open?'收起运行摘要':'查看运行摘要';
      window.TulpaWorldStage?.syncAsideButton?.();
      return;
    }
    aside.hidden = !aside.hidden;
    $('ah-aside-toggle').setAttribute('aria-expanded',String(!aside.hidden));
    $('ah-aside-toggle').textContent=aside.hidden?'查看运行摘要':'收起运行摘要';
    try { localStorage.setItem(ASIDE_KEY, aside.hidden ? '0' : '1'); } catch (e) {}
  };
  $('ah-refresh').onclick = () => loadAll().then(renderAll);
  $('ah-estop').onclick = () => engageEmergency($('ah-estop'));
  $('ah-release').onclick = releaseEmergency;
  $('ah-mock-toggle').onchange = e => {
    state.mock = e.target.checked;
    try { localStorage.setItem(MOCK_KEY, state.mock ? '1' : '0'); } catch (err) {}
    if (state.mock) stopPolling();
    else { offline = false; loadAll().then(renderAll); startPolling(); }
    renderAll();
  };

  /* 聊天顶栏常驻急停（紧凑按钮，同一逻辑；旧页面也能停止，不被版本阻止） */
  const chatbarEstop = $('chatbar-estop');
  if (chatbarEstop) chatbarEstop.onclick = () => engageEmergency(chatbarEstop);
  const navEntry = $('open-admin-home');
  if (navEntry) navEntry.onclick = enter;
  // Native modal dialogs make the background inert. Keep the SAME emergency
  // handler reachable in their top layer rather than faking a clickable bar.
  function decorateDialogs() {
    if (typeof document.querySelectorAll !== 'function') return;
    document.querySelectorAll('dialog').forEach(dialog => {
      if (dialog.querySelector('.ah-dialog-safety')) return;
      const bar = node('div', null, 'ah-dialog-safety');
      const stop = node('button', '紧急停止', 'ah-estop');
      stop.type = 'button'; stop.onclick = () => engageEmergency(stop);
      bar.append(stop); dialog.prepend(bar);
    });
  }
  decorateDialogs();
  if (typeof MutationObserver === 'function') new MutationObserver(decorateDialogs).observe(document.body, { childList: true });
})();
