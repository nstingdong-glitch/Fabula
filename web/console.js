/* 运行控制台 · 总览 / 运行控制台 / 情绪与骰子（任务书 2026-10-21 新增需求 A/B/C）
   原则：只接真实接口；后端未提供的字段一律显示“未采集/未知/待联调”，不画假数据。
   真实接口：
   - GET  /api/mcp/chats                        群聊会话 + 事件接收器状态
   - POST /api/mcp/chats/{sid}/stop             停止会话
   - GET  /api/admin/usage/summary|requests     用量汇总 / 明细（近七天费用）
   - GET  /api/admin/permissions                MCP 服务状态（只读）
   - GET  /api/admin/runtime/status             控制快照（急停/暂停/开关）+ 队列 + 情绪默认参数
   - GET  /api/admin/runtime/actions[...]       动作轨迹（筛选/分页）
   - GET  /api/admin/runtime/actions/{id}       动作详情（事件流）
   - POST /api/admin/runtime/actions/{id}/cancel 请求取消动作
   - POST /api/admin/runtime/emergency          全局急停 engage / 恢复 release
   - POST /api/admin/runtime/pause[/release]    分范围暂停 / 恢复
   - POST /api/admin/runtime/switches           行为开关
   - POST /api/admin/runtime/drafts/discard     放弃未发草稿
   - GET  /api/admin/runtime/emotion            情绪状态 + 人格特质 + 参数
   - POST /api/admin/runtime/emotion/override|clear 情绪手动覆盖 / 恢复自然
   - GET|PUT /api/admin/runtime/participation   参与骰参数
   - POST /api/admin/runtime/traits             人格特质
   - POST /api/admin/runtime/dice (dry_run)     模拟投骰（不发送/不写正式记录）
   - GET  /api/admin/runtime/dice/{candidate_id} 查询历史投骰
   - GET|POST /api/admin/runtime/mode           运行模式 auto/observe/manual
   - GET|POST /api/admin/runtime/approvals[/id/revoke] 人工接管一次性批准
   - GET  /api/admin/runtime/master[/commands]  主人账号（掩码）与指令回执
   - POST /api/admin/runtime/master/import|accounts|accounts/disable 主人账号管理
   - POST /api/admin/runtime/master/parse       指令解析演练（不执行）
   降级：runtime 接口未就绪（404/503）时对应区域显示“待联调”，不伪造状态。 */
'use strict';
(() => {
  const nav = document.getElementById('open-console');
  if (!nav) return;
  const node = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (text !== undefined) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  };
  const fmtTime = ts => ts ? new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false }) : '—';
  const fmtNum = v => (v === null || v === undefined) ? '未知' : Number(v).toLocaleString('zh-CN');
  const fmtCost = (v, cur) => (v === null || v === undefined) ? '未知' : (cur || '币种未知') + ' ' + Number(v).toFixed(4);
  const pct = v => (v === null || v === undefined) ? '未知' : Math.round(v * 100) + '%';
  const uuid = () => (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + '-' + Math.random().toString(16).slice(2));

  const dialog = document.createElement('dialog');
  dialog.id = 'console-dialog';
  dialog.className = 'cs-dialog';
  dialog.setAttribute('aria-labelledby', 'cs-title');
  dialog.innerHTML = `
    <div class="cs-head">
      <h2 id="cs-title">运行控制台</h2>
      <div class="cs-tabs" role="tablist">
        <button class="cs-tab" role="tab" data-page="overview" aria-selected="true">总览</button>
        <button class="cs-tab" role="tab" data-page="console" aria-selected="false">运行控制台</button>
        <button class="cs-tab" role="tab" data-page="dice" aria-selected="false">情绪与骰子（外部 MCP）</button>
        <button class="cs-tab" role="tab" data-page="master" aria-selected="false">主人与指令</button>
      </div>
      <button type="button" class="cs-close" id="cs-close" aria-label="关闭">×</button>
    </div>
    <div class="cs-body">
      <section class="cs-page" id="cs-page-overview" role="tabpanel">
        <div class="cs-banner" id="cs-ov-banner" hidden></div>
        <div class="cs-stats" id="cs-ov-stats"></div>
        <div class="cs-overview-grid">
          <div>
            <div class="cs-card"><h4>运行中的群</h4><div id="cs-ov-groups"></div></div>
            <div class="cs-card"><h4>最近动态</h4><p class="cs-muted">来源：运行事件与动作、模型请求与用量、聊天消息、组件退出回执。未完成与 UNKNOWN 记录保留；已完成、失败及取消终态按留存策略裁剪。</p><div id="cs-ov-activity"></div></div>
          </div>
          <div>
            <div class="cs-card"><h4>近七天费用</h4><p class="cs-muted" id="cs-ov-chart-note"></p><div class="cs-chart" id="cs-ov-chart"></div></div>
            <div class="cs-card"><h4>常用</h4><div class="cs-quick" id="cs-ov-quick"></div></div>
          </div>
        </div>
      </section>
      <section class="cs-page" id="cs-page-console" role="tabpanel" hidden>
        <div class="cs-banner" id="cs-cc-banner" hidden></div>
        <div class="cs-console-top" id="cs-cc-top"></div>
        <div id="cs-cc-mode"></div>
        <div id="cs-cc-pauses"></div>
        <div class="cs-console-grid">
          <div class="cs-card">
            <h4>实时轨迹（动作）</h4>
            <div class="cs-filters">
              <select id="cs-cc-state" aria-label="按状态筛选">
                <option value="">全部状态</option>
                <option value="RUNNING">执行中</option>
                <option value="PENDING">待执行</option>
                <option value="QUEUED">排队中</option>
                <option value="CANCEL_REQUESTED">已请求取消</option>
                <option value="SUCCEEDED">已成功</option>
                <option value="FAILED">已失败</option>
                <option value="CANCELLED">已取消</option>
                <option value="UNKNOWN">未知</option>
              </select>
              <select id="cs-cc-category" aria-label="按动作类型筛选"><option value="">全部类型</option></select>
              <select id="cs-cc-group" aria-label="按群筛选"><option value="">全部群</option></select>
              <input id="cs-cc-trace" type="search" placeholder="trace_id（可选）" aria-label="按 trace 筛选">
              <button class="cs-btn" id="cs-cc-refresh" type="button">刷新</button>
            </div>
            <div id="cs-cc-actions"></div>
            <div class="cs-filters" style="margin-top:10px">
              <button class="cs-btn" id="cs-cc-prev" type="button">上一页</button>
              <span class="cs-muted" id="cs-cc-pageinfo"></span>
              <button class="cs-btn" id="cs-cc-next" type="button">下一页</button>
            </div>
          </div>
          <div>
            <div class="cs-card"><h4>正在执行 / 待执行队列</h4><div id="cs-cc-queue"></div></div>
            <div class="cs-card" style="margin-top:16px"><h4>行为开关</h4>
              <p class="cs-muted">全局开关立即生效并持久保存；分群/分人格覆盖在下方列出（只读）。</p>
              <div id="cs-cc-switches"></div>
            </div>
            <div class="cs-card" style="margin-top:16px"><h4>动作能力与可控范围</h4><div id="cs-cc-catalog"></div></div>
          </div>
        </div>
      </section>
      <section class="cs-page" id="cs-page-dice" role="tabpanel" hidden>
        <div class="cs-banner" id="cs-dc-banner" hidden></div>
        <div class="cs-filters" style="margin-bottom:14px">
          <label class="cs-muted" for="cs-dc-scope">查看范围</label>
          <select id="cs-dc-scope" aria-label="选择会话范围"></select>
          <button class="cs-btn" id="cs-dc-reload" type="button">刷新</button>
        </div>
        <div class="cs-dice-grid">
          <div>
            <div class="cs-card">
              <h4>当前情绪 <span class="cs-badge cs-badge-neutral">角色状态</span></h4>
              <dl class="cs-kv" id="cs-dc-emotion"></dl>
              <div id="cs-dc-override"></div>
            </div>
            <div class="cs-card" style="margin-top:16px">
              <h4>外部 MCP 兼容参与参数</h4>
              <p class="cs-muted">此处只影响外部 MCP 会话，不影响 QQ。Fabula 受管群聊的普通接话/主动话题概率请到「认知与人格 → 接话与话题概率」；人格与情绪不参与 QQ 的概率计算。</p>
              <div id="cs-dc-params"></div>
            </div>
          </div>
          <div>
            <div class="cs-card">
              <h4>本轮骰子</h4>
              <p class="cs-muted">投骰记录按 candidate_id 查询；动作详情中带有候选时可复制其 ID。每轮候选只投一次，刷新不重投。</p>
              <div class="cs-filters">
                <input id="cs-dc-draw-id" type="search" placeholder="candidate_id" aria-label="candidate_id">
                <button class="cs-btn" id="cs-dc-draw-load" type="button">查询</button>
              </div>
              <div id="cs-dc-draw"></div>
            </div>
            <div class="cs-card" style="margin-top:16px">
              <h4>模拟投骰 <span class="cs-test-tag">测试 · 不发送消息 · 不调用模型</span></h4>
              <p class="cs-muted">调用后端 dry_run 模拟：使用真实参数与情绪状态计算，但不写正式候选记录、不产生费用。</p>
              <label class="cs-muted"><input type="checkbox" id="cs-dc-sim-direct"> 视为直接呼叫（绕过参与抽签，仍受权限与控制约束）</label>
              <div class="cs-filters" style="margin-top:8px">
                <button class="cs-btn cs-btn-primary" id="cs-dc-sim-roll" type="button">模拟投一次</button>
              </div>
              <div id="cs-dc-sim"></div>
            </div>
            <div class="cs-card" style="margin-top:16px">
              <h4>人格特质（当前范围人格）</h4>
              <div id="cs-dc-traits"></div>
            </div>
          </div>
        </div>
      </section>
      <section class="cs-page" id="cs-page-master" role="tabpanel" hidden>
        <div class="cs-banner" id="cs-mc-banner" hidden></div>
        <div class="cs-card">
          <h4>规则说明</h4>
          <p class="cs-muted">主人明确指令优先：管理指令（急停/解除/停止/继续/取消/状态）不受情绪与参与骰影响，普通聊天不会自动变成任务。</p>
          <p class="cs-muted">主人识别只认已核验 OneBot 来源的新鲜事件及真实 QQ 号（已启用账号）；昵称、引用、合并转发、“主人说”式自称不构成身份。普通“停”只暂停本群；私聊控制须明确目标，私聊“状态”查询本地全局事实。</p>
          <p class="cs-muted">人格卡里的人设与语气描写不等于后台身份授权；授权以本页账号为准。未配置账号时显示“待配置”，不填示例号码，也不使用机器人账号。</p>
        </div>
        <div class="cs-master-grid" style="margin-top:16px">
          <div>
            <div class="cs-card"><h4>主人账号</h4><div id="cs-mc-accounts"></div></div>
            <div class="cs-card" style="margin-top:16px">
              <h4>指令解析演练 <span class="cs-test-tag">测试 · 仅解析 · 不执行</span></h4>
              <p class="cs-muted">输入一句话检查是否会被识别为主人指令；不会真正执行。</p>
              <div class="cs-filters">
                <input id="cs-mc-parse-text" type="search" placeholder="例如：停止本群" aria-label="演练文本" style="flex:1">
                <button class="cs-btn" id="cs-mc-parse-run" type="button">解析</button>
              </div>
              <div id="cs-mc-parse-result"></div>
            </div>
          </div>
          <div>
            <div class="cs-card">
              <h4>主人指令回执</h4>
              <p class="cs-muted">真实执行结果（收到/执行中/完成/失败/待澄清等）持久化在后端；空“好的”不代表执行成功。</p>
              <div class="cs-filters"><button class="cs-btn" id="cs-mc-cmd-refresh" type="button">刷新</button></div>
              <div id="cs-mc-commands"></div>
            </div>
          </div>
        </div>
      </section>
    </div>`;
  document.body.append(dialog);
  const $ = id => document.getElementById(id);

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
      throw err;
    }
    return d;
  }
  const apiMcp = (path, method, body) => api('/api/mcp', path, method, body);
  const apiAdmin = (path, method, body) => api('/api/admin', path, method, body);
  const apiRt = (path, method, body) => api('/api/admin/runtime', path, method, body);

  function showBanner(el, kind, text, retry) {
    el.className = 'cs-banner' + (kind === 'err' ? ' cs-banner-err' : '');
    el.replaceChildren(document.createTextNode(text));
    if (retry) {
      const b = node('button', '重新加载', 'cs-btn');
      b.type = 'button';
      b.onclick = retry;
      el.append(b);
    }
    el.hidden = false;
  }
  function kv(k, v) {
    const span = node('span');
    span.append(node('b', k + '：'), document.createTextNode(v === undefined || v === null || v === '' ? '—' : String(v)));
    return span;
  }

  const STATE_MAP = {
    agent_connected: ['Agent 已连接', 'cs-badge-ok'],
    waiting_messages: ['等待消息', ''],
    waiting_agent: ['等待 Agent', 'cs-badge-warn'],
    service_offline: ['服务离线', 'cs-badge-err'],
    stopped: ['已停止', 'cs-badge-neutral'],
  };
  function stateBadge(state) {
    const [label, cls] = STATE_MAP[state] || [state || '未知', 'cs-badge-neutral'];
    return node('span', label, 'cs-badge ' + cls);
  }
  const ACTION_STATE_MAP = {
    RUNNING: ['执行中', ''], PENDING: ['待执行', 'cs-badge-neutral'], QUEUED: ['排队中', 'cs-badge-neutral'],
    CANCEL_REQUESTED: ['已请求取消', 'cs-badge-warn'], SUCCEEDED: ['已成功', 'cs-badge-ok'],
    FAILED: ['已失败', 'cs-badge-err'], CANCELLED: ['已取消', 'cs-badge-neutral'], UNKNOWN: ['未知', 'cs-badge-warn'],
  };
  function actionBadge(state) {
    const [label, cls] = ACTION_STATE_MAP[state] || [state || '未知', 'cs-badge-neutral'];
    return node('span', label, 'cs-badge ' + cls);
  }

  /* ---------- 共享数据 ---------- */
  let chatsData = null, usageSummary = null, permData = null, runtimeStatus = null, runtimeError = null;
  let loading = null;
  let loadGeneration = 0;
  const categoryLabels = {};

  async function loadAll(fresh = false) {
    if (loading) {
      await loading;
      if (fresh !== true) return;
    }
    const pending = loadAllOnce();
    loading = pending;
    try { await pending; }
    finally { if (loading === pending) loading = null; }
  }

  async function loadAllOnce() {
    const generation = ++loadGeneration;
    const errs = [];
    const [chats, summary, perm, rt] = await Promise.allSettled([
      apiMcp('/chats'), apiAdmin('/usage/summary'), apiAdmin('/permissions'), apiRt('/status'),
    ]);
    if (generation !== loadGeneration) return;
    chatsData = chats.status === 'fulfilled' ? chats.value : null;
    usageSummary = summary.status === 'fulfilled' ? summary.value : null;
    permData = perm.status === 'fulfilled' ? perm.value : null;
    runtimeStatus = rt.status === 'fulfilled' ? rt.value : null;
    runtimeError = rt.status === 'rejected' ? rt.reason : null;
    if (chats.status === 'rejected') errs.push('群聊会话：' + chats.reason.message);
    if (summary.status === 'rejected') errs.push('用量汇总：' + summary.reason.message);
    if (rt.status === 'rejected') errs.push('运行控制：' + rt.reason.message + '（控制区显示待联调）');
    if (runtimeStatus && runtimeStatus.catalog) runtimeStatus.catalog.forEach(c => { categoryLabels[c.category] = c.label; });
    renderOverview(errs);
    renderConsole(errs);
  }

  /* ---------- 总览 ---------- */
  function statCard(icon, label, value, note) {
    const card = node('div', null, 'cs-stat');
    const head = node('div', null, 'cs-stat-label');
    head.append(node('span', icon, 'cs-stat-icon'), node('span', label));
    card.append(head, node('div', value, 'cs-stat-value'), node('div', note, 'cs-stat-note'));
    return card;
  }

  async function renderOverview(errs) {
    const banner = $('cs-ov-banner');
    if (runtimeStatus && runtimeStatus.emergency) {
      showBanner(banner, 'err', 'MCP 急停锁存中（' + (runtimeStatus.emergency_by || '管理员') + '：' + (runtimeStatus.emergency_reason || '—') + '）。受管工具与发送被阻止；已注册并纳管的控制器同受派发与急停约束；原生模型与 DSH 未接管。恢复请到“运行控制台”页。', null);
    } else if (errs && errs.length) showBanner(banner, 'err', '部分数据加载失败：' + errs.join('；'), loadAll);
    else banner.hidden = true;

    const stats = $('cs-ov-stats');
    stats.replaceChildren();
    const sessions = chatsData ? chatsData.sessions || [] : [];
    const active = sessions.filter(s => s.active);
    const today = usageSummary && usageSummary.summary ? usageSummary.summary.today : null;
    const currency = today && today.currency || 'CNY';
    stats.append(
      statCard('👥', '运行群数', chatsData ? String(active.length) : '未知',
        chatsData ? '共 ' + sessions.length + ' 个会话（含已停止）' : '加载失败'),
      statCard('💬', '今日模型请求', today ? fmtNum(today.requests) : '未知',
        '发言/发送条数：未采集（无统计接口）'),
      statCard('🔤', '今日 Token', today ? fmtNum(today.total_tokens) : '未知',
        today ? (today.tokens_partial ? '含未知/部分记录，不是完整值' : '已知字段小计') : '加载失败'),
      statCard('💰', '今日估算费用', today ? fmtCost(today.estimated_cost, currency) : '未知',
        today ? (today.estimated_cost === null ? '未配置价格或无可估算记录' : '本地估算，不是账单或余额') : '加载失败'),
    );

    const groups = $('cs-ov-groups');
    groups.replaceChildren();
    if (!chatsData) groups.append(node('p', '加载失败，请点上方“重新加载”。', 'cs-muted'));
    else if (!active.length) groups.append(node('p', '当前没有运行中的群聊会话。可在“外部 Agent / MCP”中开启。', 'cs-muted'));
    else active.slice(0, 8).forEach(s => {
      const row = node('div', null, 'cs-group-row');
      row.append(node('div', (s.name || '群').slice(0, 1), 'cs-group-avatar'));
      const main = node('div', null, 'cs-group-main');
      main.append(node('div', s.name || s.conversation_id, 'cs-group-name'));
      main.append(node('div', '人格：' + (s.persona_name || s.persona_preset || '未指定'), 'cs-group-meta'));
      row.append(main, stateBadge(s.state));
      groups.append(row);
    });

    const act = $('cs-ov-activity');
    act.replaceChildren(node('p', '正在加载…', 'cs-muted'));
    try {
      const data = await apiAdmin('/activity?limit=8');
      const sourceName = {runtime: '运行', usage: '模型请求', chat: '聊天', component: '组件'};
      const levelName = {info: '信息', warn: '关注', error: '失败'};
      act.replaceChildren();
      if (!data.items || !data.items.length) act.append(node('p', '暂无活动记录。', 'cs-muted'));
      else data.items.forEach(it => {
        const row = node('div', null, 'cs-group-row');
        const main = node('div', null, 'cs-group-main');
        main.append(node('div', (sourceName[it.source] || it.source || '活动') + ' · ' + (it.summary || it.id), 'cs-group-name'));
        const links = [it.task_id && '任务 ' + it.task_id, it.event_id && '事件 ' + it.event_id,
                       it.call_id && '调用 ' + it.call_id].filter(Boolean).join(' · ');
        main.append(node('div', fmtTime(it.at) + (links ? ' · ' + links : ''), 'cs-group-meta'));
        row.append(main, node('span', levelName[it.level] || it.result || '未知',
          'cs-badge ' + (it.level === 'error' ? 'cs-badge-err' : it.level === 'warn' ? 'cs-badge-warn' : '')));
        act.append(row);
      });
    } catch (e) {
      act.replaceChildren(node('p', '加载失败：' + e.message, 'cs-muted'));
    }

    renderWeekChart();

    const quick = $('cs-ov-quick');
    quick.replaceChildren();
    [['open-personas', '人格卡', '新增/编辑人格与版本'], ['open-usage', '用量与费用', '明细、筛选与价格'],
     ['open-permissions', '机器人权限', '授权与能力状态'], ['open-mcp', '外部 Agent / MCP', '连接与群聊会话'],
     ['open-tulpa', '记忆', '长期记忆管理'],
    ].forEach(([id, title, desc]) => {
      const b = node('button');
      b.type = 'button';
      b.append(node('div', title, 'cs-quick-title'), node('div', desc, 'cs-quick-desc'));
      b.onclick = () => {
        const target = document.getElementById(id);
        if (target) { dialog.close(); target.click(); }
      };
      quick.append(b);
    });
  }

  async function renderWeekChart() {
    const chart = $('cs-ov-chart'), note = $('cs-ov-chart-note');
    chart.replaceChildren(node('p', '正在加载…', 'cs-muted'));
    try {
      const start = new Date();
      start.setHours(0, 0, 0, 0);
      start.setDate(start.getDate() - 6);
      const data = await apiAdmin('/usage/requests?limit=200&start=' + encodeURIComponent(start.toISOString()));
      chart.replaceChildren();
      const days = [];
      for (let i = 0; i < 7; i++) {
        const d = new Date(start);
        d.setDate(d.getDate() + i);
        days.push({ key: d.toDateString(), label: (d.getMonth() + 1) + '/' + d.getDate(), cost: 0, records: 0, unknown: 0 });
      }
      (data.items || []).forEach(it => {
        const day = days.find(x => x.key === new Date(it.at * 1000).toDateString());
        if (!day) return;
        day.records += 1;
        if (it.estimated_cost === null || it.estimated_cost === undefined) day.unknown += 1;
        else day.cost += it.estimated_cost;
      });
      const max = Math.max(...days.map(d => d.cost), 0);
      const currency = usageSummary && usageSummary.currency || 'CNY';
      days.forEach(d => {
        const col = node('div', null, 'cs-bar');
        const fill = node('div', null, 'cs-bar-fill' + (d.records ? '' : ' cs-bar-none'));
        fill.style.height = d.records && max > 0 ? Math.max(4, Math.round(d.cost / max * 96)) + 'px' : '2px';
        fill.title = d.records
          ? d.label + '：' + d.records + ' 条记录，估算 ' + fmtCost(d.cost, currency) + (d.unknown ? '；' + d.unknown + ' 条未定价' : '')
          : d.label + '：无记录';
        col.append(fill, node('div', d.label, 'cs-bar-label'));
        chart.append(col);
      });
      note.textContent = (data.has_more ? '仅含最近 200 条记录，可能不完整；' : '按天聚合本地估算（' + currency + '）；') +
        '空白为无记录，未定价记录不计入柱子。';
    } catch (e) {
      chart.replaceChildren(node('p', '加载失败：' + e.message, 'cs-muted'));
      note.textContent = '';
    }
  }

  /* ---------- 运行控制台 ---------- */
  let actionsOffset = 0;
  let actionsGeneration = 0;
  const ACTIONS_LIMIT = 20;

  function topCard(title, valueNode, noteText) {
    const card = node('div', null, 'cs-card');
    card.append(node('span', title, 'cs-muted'), valueNode, node('span', noteText || '', 'cs-muted'));
    return card;
  }

  let pauseDraftCache = [];
  function renderConsole(errs) {
    const draftFields = ['暂停范围', '暂停范围标识', '暂停时长分钟', '暂停原因'];
    const pauseDraft = draftFields.map(label => {
      const field = runtimePageForDraft().querySelector('[aria-label="' + label + '"]');
      return field ? field.value : pauseDraftCache[draftFields.indexOf(label)] ?? null;
    });
    pauseDraftCache = pauseDraft;
    const banner = $('cs-cc-banner');
    if (errs && errs.length) showBanner(banner, 'err', '部分数据加载失败：' + errs.join('；'), loadAll);
    else banner.hidden = true;

    const top = $('cs-cc-top');
    top.replaceChildren();
    // 急停状态 + 操作（恢复是独立操作）
    const rt = runtimeStatus;
    const estopBox = node('div');
    if (rt) {
      estopBox.append(node('span', rt.emergency ? '急停锁存中' : '急停未锁存', 'cs-badge ' + (rt.emergency ? 'cs-badge-err' : 'cs-badge-neutral')));
      estopBox.append(document.createTextNode(' '));
      if (rt.emergency) {
        const release = node('button', '恢复（解除急停）', 'cs-btn cs-btn-primary');
        release.type = 'button';
        release.onclick = () => emergencyAction('release', release);
        estopBox.append(release);
      } else {
        const engage = node('button', '全局急停', 'cs-btn cs-btn-danger');
        engage.type = 'button';
        engage.title = '阻止受管 MCP 工具与发送，停止 MCP 持续聊天；已注册控制器同受派发与急停约束；原生模型与 DSH 未接管。在途结果以真实回执为准。';
        engage.onclick = () => {
          emergencyAction('engage', engage);
        };
        estopBox.append(engage);
      }
    } else {
      estopBox.append(node('span', '待联调', 'cs-badge cs-badge-neutral'));
    }
    top.append(topCard('全局急停', estopBox,
      rt ? (rt.emergency ? '锁存于 ' + fmtTime(rt.emergency_since) + ' · ' + (rt.emergency_by || '') : '锁存后需显式恢复；恢复后聊天不会自动继续') : (runtimeError ? runtimeError.message : '')));
    const mcp = permData && permData.mcp;
    top.append(topCard('MCP 服务',
      node('span', mcp ? (mcp.running ? '运行中' : '未运行') : '未知', 'cs-badge ' + (mcp && mcp.running ? 'cs-badge-ok' : 'cs-badge-neutral')),
      mcp && mcp.url ? mcp.url : ''));
    const receiver = chatsData && chatsData.receiver;
    const rcState = receiver && (receiver.state || receiver.status) || '未知';
    top.append(topCard('事件接收',
      node('span', rcState === 'connected' ? '已连接' : rcState, 'cs-badge ' + (rcState === 'connected' ? 'cs-badge-ok' : 'cs-badge-warn')),
      '更新于 ' + new Date().toLocaleTimeString('zh-CN', { hour12: false })));
    if (rt) top.append(topCard('控制修订 ' + rt.revision,
      node('span', '快照更新', 'cs-badge cs-badge-neutral'), fmtTime(rt.updated)));

    // 暂停列表
    const pausesBox = $('cs-cc-pauses');
    pausesBox.replaceChildren();
    if (rt && rt.pauses && rt.pauses.length) {
      const card = node('div', null, 'cs-card');
      card.style.marginBottom = '16px';
      card.append(node('h4', '进行中的暂停'));
      rt.pauses.forEach(p => {
        const row = node('div', null, 'cs-group-row');
        const main = node('div', null, 'cs-group-main');
        main.append(node('div', p.scope_type + (p.scope_id ? '：' + p.scope_id : '（全局）'), 'cs-group-name'));
        main.append(node('div', (p.reason || '未填写原因') + ' · ' + (p.until ? '至 ' + fmtTime(p.until) : '永久') + ' · ' + (p.operator || ''), 'cs-group-meta'));
        const release = node('button', '恢复此范围暂停', 'cs-btn');
        release.type = 'button';
        release.onclick = async () => {
          if (!confirm('恢复此范围暂停？不会解除急停；允许该范围后续新动作，既有停止会话不会自动续跑。')) return;
          release.disabled = true; release.textContent = '处理中…';
          try {
            await apiRt('/pause/release', 'POST', { scope_type: p.scope_type, scope_id: p.scope_id, idempotency_key: uuid() });
            await loadAll(true);
            window.dispatchEvent(new Event('tulpa-maintenance-changed'));
            controlResult('已恢复此范围暂停；急停保持独立，停止会话不会自动续跑');
          } catch (e) { showBanner($('cs-cc-banner'), 'err', '恢复命令结果未确认，请刷新状态后判断：' + e.message, loadAll); release.disabled = false; }
        };
        row.append(main, release);
        card.append(row);
      });
      pausesBox.append(card);
    }

    // 群筛选选项
    const groupSel = $('cs-cc-group');
    const currentGroup = groupSel.value;
    groupSel.replaceChildren(node('option', '全部群'));
    groupSel.options[0].value = '';
    (chatsData ? chatsData.sessions || [] : []).forEach(s => {
      const o = node('option', s.name || s.conversation_id);
      o.value = s.conversation_id;
      groupSel.append(o);
    });
    groupSel.value = currentGroup;
    // 类型筛选选项
    const catSel = $('cs-cc-category');
    if (catSel.options.length <= 1 && rt && rt.catalog) {
      rt.catalog.forEach(c => {
        const o = node('option', c.label);
        o.value = c.category;
        catSel.append(o);
      });
    }
    if (![...catSel.options].some(o => o.value === 'master_command')) {
      const o = node('option', '主人指令');
      o.value = 'master_command';
      catSel.append(o);
    }

    renderMode();
    renderPauseForm();
    draftFields.forEach((label, index) => {
      const field = runtimePageForDraft().querySelector('[aria-label="' + label + '"]');
      if (field && pauseDraft[index] !== null) field.value = pauseDraft[index];
    });
    renderActions();
    renderQueue();
    renderSwitches();
    renderCatalog();
  }

  function runtimePageForDraft() { return document.getElementById('cs-page-console'); }
  function controlResult(text) {
    showBanner($('cs-cc-banner'), runtimeStatus ? 'ok' : 'err', text + (runtimeStatus ? '。已回读服务器修订 ' + runtimeStatus.revision + '。' : '。命令已返回，状态回读失败；当前状态未知，请刷新核对。'), null);
  }

  async function emergencyAction(action, btn) {
    if (window.TulpaAdminHome) {
      await (action === 'engage' ? window.TulpaAdminHome.engageEmergency(btn) : window.TulpaAdminHome.releaseEmergency());
      await loadAll(true); return;
    }
    btn.disabled = true;
    btn.textContent = '处理中…';
    try {
      const r = await apiRt('/emergency', 'POST', { action, operator: '控制台', reason: action === 'engage' ? '控制台全局急停' : '控制台显式恢复', idempotency_key: uuid() });
      showBanner($('cs-cc-banner'), action === 'engage' ? 'err' : 'ok',
        (r.note || '已完成') + (r.stopped_sessions !== undefined ? '（停止会话 ' + r.stopped_sessions + ' 个）' : ''), null);
      await loadAll(true);
            window.dispatchEvent(new Event('tulpa-maintenance-changed'));
    } catch (e) {
      await loadAll(true);
            window.dispatchEvent(new Event('tulpa-maintenance-changed'));
      showBanner($('cs-cc-banner'), 'err', '控制命令结果未确认：' + e.message + '。已重新查询状态；以当前事实为准，不自动重发。', loadAll);
    }
  }

  /* ---------- 运行模式与人工批准 ---------- */
  const MODE_MAP = {
    auto: ['自动（默认）', 'cs-badge-ok'], observe: ['只观察', 'cs-badge-warn'], manual: ['人工接管', 'cs-badge-warn'],
  };

  function renderMode() {
    const box = $('cs-cc-mode');
    box.replaceChildren();
    const rt = runtimeStatus;
    if (!rt || !rt.mode) return;
    const card = node('div', null, 'cs-card');
    card.style.marginBottom = '16px';
    const head = node('div', null, 'cs-group-row');
    const main = node('div', null, 'cs-group-main');
    const [label, cls] = MODE_MAP[rt.mode] || [rt.mode, 'cs-badge-neutral'];
    const title = node('div', null, 'cs-group-name');
    title.append(document.createTextNode('运行模式 '), node('span', label, 'cs-badge ' + cls));
    main.append(title);
    main.append(node('div',
      '更新于 ' + fmtTime(rt.mode_updated) + (rt.mode_by ? ' · 操作 ' + rt.mode_by : '') +
      (rt.mode === 'observe' ? ' · 已接线 MCP 副作用被拒绝（observe_only）；已注册控制器同受派发边界约束，原生模型/DSH 未接管，不能保证其无新费用'
        : rt.mode === 'manual' ? ' · 一次性批准绑定具体受管动作与范围；批准后仍检查权限、目标、时效与去重'
        : ''), 'cs-group-meta'));
    const btns = node('div');
    Object.keys(MODE_MAP).forEach(m => {
      const b = node('button', MODE_MAP[m][0], 'cs-btn' + (rt.mode === m ? ' cs-btn-primary' : ''));
      b.type = 'button';
      b.disabled = rt.mode === m;
      b.style.marginLeft = '6px';
      b.onclick = async () => {
        if (!confirm('切换运行模式为「' + MODE_MAP[m][0] + '」？' +
          (m === 'observe' ? '\n只观察：读取与查看不受影响；副作用类别被拒绝。' :
           m === 'manual' ? '\n人工接管：副作用动作需一次性批准，批准不等于跳过权限与去重检查。' : '\n自动模式将允许满足权限、预算和停止约束的新动作；不会自动启动控制器。'))) return;
        b.disabled = true;
        try {
          const r = await apiRt('/mode', 'POST', { mode: m, operator: '控制台', idempotency_key: uuid() });
          showBanner($('cs-cc-banner'), 'ok', r.note || ('已切换为 ' + MODE_MAP[m][0]), null);
          await loadAll(true);
            window.dispatchEvent(new Event('tulpa-maintenance-changed'));
          controlResult('已切换模式为 ' + MODE_MAP[m][0]);
        } catch (e) {
          await loadAll(true);
            window.dispatchEvent(new Event('tulpa-maintenance-changed'));
          showBanner($('cs-cc-banner'), 'err', '模式命令结果未确认：' + e.message + '。已重新查询状态；以控制修订和当前快照为准，不自动重发。', loadAll);
        }
      };
      btns.append(b);
    });
    head.append(main, btns);
    card.append(head);
    box.append(card);
    renderApprovals(box, rt);
  }

  async function renderApprovals(box, rt) {
    const card = node('div', null, 'cs-card');
    card.style.marginBottom = '16px';
    card.append(node('h4', '人工批准（人工接管模式下生效）'));
    const list = node('div');
    list.append(node('p', '正在加载…', 'cs-muted'));
    card.append(list);
    // 新增批准表单
    const form = node('div', null, 'cs-filters');
    form.style.marginTop = '8px';
    const catSel = node('select');catSel.setAttribute('aria-label','副作用类别');
    catSel.append(node('option', '全部副作用类别'));
    catSel.options[0].value = '*';
    (rt.side_effect_categories || []).forEach(c => {
      const o = node('option', categoryLabels[c] || c);
      o.value = c;
      catSel.append(o);
    });
    const scopeSel = node('select');
    scopeSel.setAttribute('aria-label', '暂停范围');
    [['global', '全局'], ['group', '分群'], ['session', '分会话']].forEach(([v, t]) => {
      const o = node('option', t);
      o.value = v;
      scopeSel.append(o);
    });
    const scopeId = node('input');
    scopeId.type = 'search';
    scopeId.placeholder = '范围标识（全局留空）';
    scopeId.setAttribute('aria-label', '范围标识');
    const uses = node('input');
    uses.type = 'number'; uses.min = 1; uses.max = 20; uses.value = 1; uses.title = '可用次数';
    uses.style.width = '64px';uses.setAttribute('aria-label','批准可用次数');
    const lease = node('input');
    lease.type = 'number'; lease.min = 0; lease.max = 3600; lease.value = 120; lease.title = '租约秒数（0=不用租约）';
    lease.style.width = '76px';lease.setAttribute('aria-label','批准租约秒数');
    const grant = node('button', '下发批准', 'cs-btn');
    grant.type = 'button';
    grant.onclick = async () => {
      grant.disabled = true;
      try {
        const r = await apiRt('/approvals', 'POST', {
          category: catSel.value, scope_type: scopeSel.value, scope_id: scopeId.value.trim(),
          uses: Number(uses.value), lease_seconds: Number(lease.value), operator: '控制台',
          reason: '控制台人工批准', idempotency_key: uuid() });
        showBanner($('cs-cc-banner'), 'ok', r.note || '已下发批准。', null);
        renderMode();
      } catch (e) { showBanner($('cs-cc-banner'), 'err', '下发批准失败：' + e.message, null); grant.disabled = false; }
    };
    form.append(catSel, scopeSel, scopeId, uses, lease, grant);
    card.append(form);
    box.append(card);
    try {
      const d = await apiRt('/approvals?active_only=false');
      list.replaceChildren();
      const approvals = d.approvals || [];
      if (!approvals.length) list.append(node('p', '当前没有批准记录；自动模式下无需批准。', 'cs-muted'));
      approvals.slice(0, 20).forEach(a => {
        const row = node('div', null, 'cs-group-row');
        const main = node('div', null, 'cs-group-main');
        main.append(node('div', (a.category === '*' ? '全部类别' : (categoryLabels[a.category] || a.category)) +
          ' · ' + a.scope_type + (a.scope_id ? '：' + a.scope_id : ''), 'cs-group-name'));
        main.append(node('div', '已用 ' + a.used + '/' + a.max_uses + ' 次' +
          (a.lease_until ? ' · 租约至 ' + fmtTime(a.lease_until) : '') +
          (a.expires ? ' · 到期 ' + fmtTime(a.expires) : ' · 长期') +
          (a.operator ? ' · ' + a.operator : ''), 'cs-group-meta'));
        row.append(main, node('span', a.revoked ? '已撤销' : (a.active ? '生效中' : '已失效'),
          'cs-badge ' + (a.revoked ? 'cs-badge-neutral' : (a.active ? 'cs-badge-ok' : 'cs-badge-warn'))));
        if (a.active && !a.revoked) {
          const revoke = node('button', '撤销', 'cs-btn');
          revoke.type = 'button';
          revoke.title = '撤销立即失效；不会撤销已经发出的外部操作。';
          revoke.onclick = async () => {
            revoke.disabled = true;
            try {
              await apiRt('/approvals/' + encodeURIComponent(a.id) + '/revoke', 'POST', { operator: '控制台', idempotency_key: uuid() });
              renderMode();
            } catch (e) { showBanner($('cs-cc-banner'), 'err', '撤销失败：' + e.message, null); revoke.disabled = false; }
          };
          row.append(revoke);
        }
        list.append(row);
      });
    } catch (e) {
      list.replaceChildren(node('p', '批准列表加载失败：' + e.message, 'cs-muted'));
    }
  }

  /* ---------- 新增暂停 ---------- */
  function renderPauseForm() {
    const box = $('cs-cc-pauses');
    const rt = runtimeStatus;
    if (!rt) return;
    const card = node('div', null, 'cs-card');
    card.style.marginBottom = '16px';
    card.append(node('h4', '新增暂停（按范围）'));
    const form = node('div', null, 'cs-filters');
    const scopeSel = node('select');
    scopeSel.setAttribute('aria-label','新增暂停范围');
    [['global', '全局'], ['group', '分群'], ['persona', '分人格'], ['session', '分会话']].forEach(([v, t]) => {
      const o = node('option', t);
      o.value = v;
      scopeSel.append(o);
    });
    const scopeId = node('input');
    scopeId.type = 'search';
    scopeId.placeholder = '范围标识（全局留空）';
    scopeId.setAttribute('aria-label', '暂停范围标识');
    scopeId.style.flex = '1';
    const minutes = node('input');
    minutes.type = 'number'; minutes.min = 0; minutes.value = 0; minutes.title = '时长（分钟，0=直到手动恢复）';
    minutes.setAttribute('aria-label', '暂停时长分钟');
    minutes.style.width = '72px';
    const reason = node('input');
    reason.type = 'search';
    reason.placeholder = '原因（可选）';
    reason.setAttribute('aria-label', '暂停原因');
    reason.style.flex = '1';
    const apply = node('button', '暂停', 'cs-btn');
    apply.type = 'button';
    apply.onclick = async () => {
      apply.disabled = true;
      try {
        const r = await apiRt('/pause', 'POST', {
          scope_type: scopeSel.value, scope_id: scopeId.value.trim(),
          until: Number(minutes.value) > 0 ? Date.now() / 1000 + Number(minutes.value) * 60 : 0,
          reason: reason.value.trim(), operator: '控制台', idempotency_key: uuid() });
        showBanner($('cs-cc-banner'), 'ok', '已暂停 ' + (r.scope || '') + '；解除需显式恢复。', null);
        await loadAll(true);
            window.dispatchEvent(new Event('tulpa-maintenance-changed'));
        controlResult('暂停命令已完成；恢复暂停与解除急停为独立操作');
      } catch (e) { showBanner($('cs-cc-banner'), 'err', '暂停命令结果未确认（输入已保留，请刷新状态后判断）：' + e.message, loadAll); apply.disabled = false; }
    };
    form.append(scopeSel, scopeId, minutes, reason, apply);
    card.append(form);
    card.append(node('p', '暂停只阻止对应范围的新动作；恢复后聊天不会自动继续，需重新等待/触发。', 'cs-muted'));
    box.append(card);
  }

  async function renderActions() {
    const generation = ++actionsGeneration;
    const box = $('cs-cc-actions');
    if (!runtimeStatus) {
      box.replaceChildren(node('div', null, 'cs-blocked'));
      box.firstChild.textContent = '实时轨迹：待联调。运行控制接口暂不可用（' +
        (runtimeError ? runtimeError.message : '') + '），恢复后此处展示动作轨迹。';
      $('cs-cc-pageinfo').textContent = '';
      return;
    }
    box.replaceChildren(node('p', '正在加载…', 'cs-muted'));
    const params = new URLSearchParams();
    if ($('cs-cc-state').value) params.set('state', $('cs-cc-state').value);
    if ($('cs-cc-category').value) params.set('category', $('cs-cc-category').value);
    if ($('cs-cc-group').value) params.set('conversation_id', $('cs-cc-group').value);
    if ($('cs-cc-trace').value.trim()) params.set('trace_id', $('cs-cc-trace').value.trim());
    params.set('limit', ACTIONS_LIMIT);
    params.set('offset', actionsOffset);
    try {
      const data = await apiRt('/actions?' + params);
      if (generation !== actionsGeneration) return;
      box.replaceChildren();
      if (!data.actions.length) box.append(node('p', '没有匹配的动作记录。动作由后端在实际执行时落库；尚无执行则为空，不是故障。', 'cs-muted'));
      data.actions.forEach(a => box.append(actionRow(a)));
      $('cs-cc-pageinfo').textContent = data.total ? '第 ' + (data.offset + 1) + '–' + (data.offset + data.actions.length) + ' 条 / 共 ' + data.total + ' 条' : '共 0 条';
      $('cs-cc-prev').disabled = data.offset <= 0;
      $('cs-cc-next').disabled = !data.has_more;
    } catch (e) {
      if (generation !== actionsGeneration) return;
      box.replaceChildren(node('p', '加载失败：' + e.message, 'cs-muted'));
    }
  }

  function actionRow(a) {
    const row = node('div', null, 'cs-session-row');
    const head = node('div', null, 'cs-session-head');
    const main = node('div', null, 'cs-group-main');
    main.append(node('div', (categoryLabels[a.category] || a.category) + ' · ' + (a.summary || '（无摘要）'), 'cs-group-name'));
    main.append(node('div', fmtTime(a.created) + (a.scope_id ? ' · ' + a.scope_id : '') + ' · trace ' + String(a.trace_id || '').slice(0, 8), 'cs-group-meta'));
    head.append(main, actionBadge(a.state));
    const active = ['PENDING', 'QUEUED', 'RUNNING'].includes(a.state);
    if (active) {
      const cancel = node('button', '请求取消', 'cs-btn');
      cancel.type = 'button';
      cancel.title = '已交给远端的操作可能仍会完成；结果为“已请求取消”，以真实回执为准。';
      cancel.onclick = async () => {
        cancel.disabled = true;
        try {
          const r = await apiRt('/actions/' + encodeURIComponent(a.id) + '/cancel', 'POST',
            { operator: '控制台', reason: '控制台取消', idempotency_key: uuid() });
          showBanner($('cs-cc-banner'), 'ok', r.note || '已请求取消。', null);
          await renderActions();
        } catch (e) {
          showBanner($('cs-cc-banner'), 'err', '取消失败：' + e.message, null);
          cancel.disabled = false;
        }
      };
      head.append(cancel);
    }
    row.append(head);
    const detail = node('div', null, 'cs-session-detail');
    detail.append(
      kv('阶段', a.state + (a.error ? '（' + a.error + '）' : '')),
      kv('开始 / 结束', fmtTime(a.started) + ' / ' + fmtTime(a.finished)),
    );
    if (a.state === 'CANCEL_REQUESTED') detail.append(kv('取消', '已请求，远端可能仍完成'));
    if (a.state === 'UNKNOWN') detail.append(kv('说明', '结果未知（发送/派发不确定），按契约禁止重试'));
    if (a.detail && a.detail.content_state === 'not_collected') detail.append(kv('正文', '未采集（仅保留元数据）'));
    row.append(detail);
    const toggle = node('button', '查看详情', 'cs-btn');
    toggle.type = 'button';
    toggle.style.marginTop = '8px';
    const detailBox = node('div', null, 'cs-blocked');
    detailBox.style.marginTop = '8px';
    detailBox.hidden = true;
    toggle.onclick = async () => {
      if (!detailBox.hidden) { detailBox.hidden = true; toggle.textContent = '查看详情'; return; }
      toggle.textContent = '加载中…';
      try {
        const d = await apiRt('/actions/' + encodeURIComponent(a.id));
        detailBox.replaceChildren();
        if (d.events && d.events.length) {
          d.events.forEach(ev => detailBox.append(node('p',
            fmtTime(ev.at) + ' · ' + ev.kind + ' · ' + JSON.stringify(ev.detail), 'cs-muted')));
        } else detailBox.append(node('p', '无事件明细。', 'cs-muted'));
        const keys = d.detail && Object.keys(d.detail);
        detailBox.append(node('p', '详情字段：' + (keys && keys.length ? JSON.stringify(d.detail) : '未采集/已脱敏'), 'cs-muted'));
        detailBox.hidden = false;
        toggle.textContent = '收起详情';
      } catch (e) {
        detailBox.textContent = '详情加载失败：' + e.message;
        detailBox.hidden = false;
        toggle.textContent = '收起详情';
      }
    };
    row.append(toggle, detailBox);
    return row;
  }

  function renderQueue() {
    const box = $('cs-cc-queue');
    box.replaceChildren();
    if (!runtimeStatus || !runtimeStatus.queue) {
      box.append(node('p', '待联调：队列接口暂不可用。', 'cs-muted'));
      return;
    }
    const q = runtimeStatus.queue;
    box.append(node('p', '活跃会话 ' + q.counts.sessions + ' · 待发/发送中计划 ' + q.counts.plans + ' · 执行中操作 ' + q.counts.operations, 'cs-muted'));
    if (q.plans.length) {
      box.append(node('h4', '待发 / 发送中计划'));
      const bySession = {};
      q.plans.forEach(p => { (bySession[p.session_id] = bySession[p.session_id] || []).push(p); });
      Object.entries(bySession).forEach(([sid, plans]) => {
        const row = node('div', null, 'cs-group-row');
        const main = node('div', null, 'cs-group-main');
        main.append(node('div', '会话 ' + sid.slice(0, 8) + ' · ' + plans.length + ' 条', 'cs-group-name'));
        main.append(node('div', plans.map(p => p.state).join(' / ') + (plans[0].reason ? ' · ' + plans[0].reason : ''), 'cs-group-meta'));
        const discard = node('button', '放弃未发草稿', 'cs-btn');
        discard.type = 'button';
        discard.title = '仅作废 READY/WAITING 状态的未发草稿；已发送的部分无法撤回。';
        discard.onclick = async () => {
          discard.disabled = true;
          try {
            const r = await apiRt('/drafts/discard', 'POST', { session_id: sid, operator: '控制台', idempotency_key: uuid() });
            showBanner($('cs-cc-banner'), 'ok', (r.note || '已处理') + '（作废 ' + r.cancelled + ' 条）', null);
            await loadAll(true);
            window.dispatchEvent(new Event('tulpa-maintenance-changed'));
          } catch (e) { showBanner($('cs-cc-banner'), 'err', '放弃草稿失败：' + e.message, loadAll); discard.disabled = false; }
        };
        row.append(main, discard);
        box.append(row);
      });
    }
    if (q.operations.length) {
      box.append(node('h4', '执行中 / 结果未知的外部操作'));
      q.operations.forEach(o => box.append(node('p',
        (o.kind || '操作') + ' · ' + o.state + ' · ' + fmtTime(o.created) + (o.conversation_id ? ' · ' + o.conversation_id : ''), 'cs-muted')));
    }
    if (!q.plans.length && !q.operations.length) box.append(node('p', '队列当前为空。', 'cs-muted'));
  }

  function renderSwitches() {
    const box = $('cs-cc-switches');
    box.replaceChildren();
    if (!runtimeStatus || !runtimeStatus.switches_catalog) {
      box.append(node('div', null, 'cs-blocked'));
      box.firstChild.innerHTML = '<strong>行为开关：待联调。</strong>运行控制接口暂不可用，不提供假开关。';
      return;
    }
    const rows = runtimeStatus.switches || [];
    const globalOf = cat => {
      const r = rows.find(x => x.category === cat && x.scope_type === 'global');
      return r ? !!r.enabled : true;
    };
    runtimeStatus.switches_catalog.forEach(c => {
      const row = node('div', null, 'cs-group-row');
      const main = node('div', null, 'cs-group-main');
      main.append(node('div', c.label, 'cs-group-name'));
      const overrides = rows.filter(x => x.category === c.id && x.scope_type !== 'global');
      main.append(node('div', overrides.length
        ? '覆盖：' + overrides.map(o => o.scope_type + ':' + o.scope_id + '=' + (o.enabled ? '开' : '关')).join('，')
        : '无分群/分人格覆盖', 'cs-group-meta'));
      const tog = node('button', globalOf(c.id) ? '已开启' : '已关闭', 'cs-btn' + (globalOf(c.id) ? ' cs-btn-primary' : ''));
      tog.type = 'button';
      tog.onclick = async () => {
        if (!globalOf(c.id) && !confirm('开启「' + c.label + '」将允许符合权限和运行约束的后续动作。不会自动启动控制器。继续？')) return;
        tog.disabled = true; tog.textContent = '处理中…';
        try {
          await apiRt('/switches', 'POST', { category: c.id, enabled: !globalOf(c.id), scope_type: 'global', operator: '控制台', idempotency_key: uuid() });
          await loadAll(true);
            window.dispatchEvent(new Event('tulpa-maintenance-changed'));
          controlResult('行为开关已保存；未启动控制器');
        } catch (e) { showBanner($('cs-cc-banner'), 'err', '开关命令结果未确认，请刷新状态后判断：' + e.message, loadAll); tog.disabled = false; }
      };
      row.append(main, tog);
      box.append(row);
    });
  }

  function renderCatalog() {
    const box = $('cs-cc-catalog');
    box.replaceChildren();
    if (!runtimeStatus || !runtimeStatus.catalog) {
      box.append(node('p', '待联调。', 'cs-muted'));
      return;
    }
    runtimeStatus.catalog.forEach(c => {
      const row = node('div', null, 'cs-session-row');
      const main = node('div', null, 'cs-group-main');
      main.append(node('div', c.label, 'cs-group-name'));
      main.append(node('div',
        '可观' + (c.observe ? '✓' : '✗') + ' 可暂停' + (c.pause ? '✓' : '✗') + ' 可取消' + (c.cancel ? '✓' : '✗') +
        ' 可禁用' + (c.disable ? '✓' : '✗') + ' 可接管' + (c.takeover ? '✓' : '✗'), 'cs-group-meta'));
      row.append(main);
      if (c.uncontrollable) row.append(node('p', '不可控部分：' + c.uncontrollable, 'cs-muted'));
      box.append(row);
    });
  }

  /* ---------- 情绪与骰子 ---------- */
  let diceScope = { session_id: '', bot_id: '', persona_id: '', conversation_id: '' };
  let diceData = null;      // /emotion 响应
  let participation = null; // /participation 响应
  let paramsDirty = false;
  let diceGeneration = 0;

  function setupDiceScope() {
    const sel = $('cs-dc-scope');
    sel.replaceChildren();
    const base = node('option', '全局基线（无会话）');
    base.value = '';
    sel.append(base);
    (chatsData ? chatsData.sessions || [] : []).filter(s => s.active).forEach(s => {
      const o = node('option', (s.name || s.conversation_id) + ' · ' + (s.persona_name || s.persona_preset || ''));
      o.value = s.id;
      sel.append(o);
    });
    sel.onchange = () => {
      const s = (chatsData.sessions || []).find(x => x.id === sel.value);
      diceScope = s ? { session_id: s.id, bot_id: '', persona_id: '', conversation_id: '' }
                    : { session_id: '', bot_id: '', persona_id: '', conversation_id: '' };
      loadDice();
    };
  }

  async function loadDice() {
    const generation = ++diceGeneration;
    const banner = $('cs-dc-banner');
    banner.hidden = true;
    const q = diceScope.session_id ? '?session_id=' + encodeURIComponent(diceScope.session_id) : '';
    const [emo, part] = await Promise.allSettled([apiRt('/emotion' + q), apiRt('/participation')]);
    if (generation !== diceGeneration) return;
    diceData = emo.status === 'fulfilled' ? emo.value : null;
    participation = part.status === 'fulfilled' ? part.value : null;
    if (emo.status === 'rejected' || part.status === 'rejected') {
      showBanner(banner, 'err', '情绪/参数接口待联调：' +
        [emo, part].filter(x => x.status === 'rejected').map(x => x.reason.message).join('；'), loadDice);
    }
    renderEmotion();
    renderParams();
    renderTraits();
  }

  function renderEmotion() {
    const dl = $('cs-dc-emotion');
    dl.replaceChildren();
    const box = $('cs-dc-override');
    box.replaceChildren();
    if (!diceData) {
      dl.append(node('dt', '状态'), node('dd', '待联调：接口不可用'));
      return;
    }
    const e = diceData.emotion;
    const srcMap = { baseline: '人格基线', event: '消息事件', override: '手动覆盖' };
    const put = (k, v) => { dl.append(node('dt', k), node('dd', v)); };
    put('主要情绪', e.primary + '（强度 ' + pct(e.intensity) + ' · 精力 ' + pct(e.energy) + '）');
    put('来源', (srcMap[e.source] || e.source) + (e.source_event ? ' · 事件 ' + String(e.source_event).slice(0, 12) : ''));
    put('更新时间', fmtTime(e.updated) + ' · 版本 ' + e.version);
    put('人格基线', e.baseline.primary + '（强度 ' + pct(e.baseline.intensity) + ' · 精力 ' + pct(e.baseline.energy) + '），随时间自然回落');
    put('手动覆盖', e.override_active && e.override
      ? e.override.primary + '（强度 ' + pct(e.override.intensity) + ' · 精力 ' + pct(e.override.energy) + '）· ' +
        (e.override.until ? '至 ' + fmtTime(e.override.until) : '永久') + ' · ' + (e.override.operator || '')
      : '无（自然变化）');

    // 覆盖表单
    box.append(node('h4', '临时覆盖情绪'));
    const form = node('div');
    const sel = node('select');
    ['开心', '关注', '平静', '低落', '烦躁'].forEach(v => sel.append(node('option', v)));
    sel.value = e.primary;
    const intensity = node('input'), energy = node('input'), until = node('input');
    intensity.type = energy.type = 'range';
    intensity.min = energy.min = 0; intensity.max = energy.max = 100;
    intensity.value = Math.round(e.intensity * 100); energy.value = Math.round(e.energy * 100);
    until.type = 'number'; until.min = 0; until.max = 10080; until.value = 60; until.style.width = '80px';
    const iOut = node('output', Math.round(e.intensity * 100) + '%');
    const eOut = node('output', Math.round(e.energy * 100) + '%');
    intensity.oninput = () => { iOut.textContent = intensity.value + '%'; };
    energy.oninput = () => { eOut.textContent = energy.value + '%'; };
    const f1 = node('div', null, 'cs-field');
    f1.append(node('label', '情绪'), sel);
    const f2 = node('div', null, 'cs-field');
    f2.append(node('label', '强度'), iOut, intensity);
    const f3 = node('div', null, 'cs-field');
    f3.append(node('label', '精力'), eOut, energy);
    const f4 = node('div', null, 'cs-field');
    const l4 = node('label', '覆盖时长（分钟，0=直到手动恢复）');
    f4.append(l4, until);
    const apply = node('button', '应用覆盖', 'cs-btn cs-btn-primary');
    apply.type = 'button';
    apply.onclick = async () => {
      apply.disabled = true;
      try {
        const body = { primary: sel.value, intensity: Number(intensity.value) / 100, energy: Number(energy.value) / 100,
          until: Number(until.value) > 0 ? Date.now() / 1000 + Number(until.value) * 60 : 0,
          operator: '控制台', reason: '控制台手动覆盖' };
        if (diceScope.session_id) body.session_id = diceScope.session_id;
        await apiRt('/emotion/override', 'POST', body);
        await loadDice();
      } catch (err) { showBanner($('cs-dc-banner'), 'err', '覆盖失败：' + err.message, loadDice); apply.disabled = false; }
    };
    const clear = node('button', '恢复自然变化', 'cs-btn');
    clear.type = 'button';
    clear.style.marginLeft = '8px';
    clear.disabled = !e.override_active;
    clear.onclick = async () => {
      clear.disabled = true;
      try {
        const body = {};
        if (diceScope.session_id) body.session_id = diceScope.session_id;
        await apiRt('/emotion/clear', 'POST', body);
        await loadDice();
      } catch (err) { showBanner($('cs-dc-banner'), 'err', '恢复失败：' + err.message, loadDice); clear.disabled = false; }
    };
    form.append(f1, f2, f3, f4, apply, clear);
    box.append(form);
  }

  const PARAM_FIELDS = [
    ['base_willingness', '基础参与概率（无其他因子时的基准）', 0, 1, 0.01],
    ['interest_weight', '兴趣权重（人格兴趣对概率的贡献）', 0, 1, 0.01],
    ['affect_weight', '情绪权重（情绪对概率的贡献）', 0, 1, 0.01],
    ['continuity_weight', '承接权重（承接上文时的加成）', 0, 1, 0.01],
    ['recency_weight', '近期参与权重', 0, 1, 0.01],
    ['min_probability', '最终概率下限', 0, 1, 0.01],
    ['max_probability', '最终概率上限', 0, 1, 0.01],
    ['decay_half_life_minutes', '情绪衰减半衰期（分钟）', 1, 1440, 1],
    ['jitter', '随机抖动幅度', 0, 0.2, 0.005],
    ['recent_window_seconds', '近期参与窗口（秒）', 10, 86400, 10],
  ];

  function renderParams() {
    const box = $('cs-dc-params');
    box.replaceChildren();
    if (!participation) { box.append(node('p', '待联调：接口不可用。', 'cs-muted')); return; }
    const p = participation.params;
    const status = node('p', paramsDirty ? '有未保存修改' : '已生效 · 更新于 ' + fmtTime(p.updated), 'cs-muted');
    box.append(status);
    const enabledLabel = node('label', null, 'cs-muted');
    const enabled = node('input');
    enabled.type = 'checkbox';
    enabled.checked = !!p.enabled;
    enabled.onchange = () => { paramsDirty = true; status.textContent = '有未保存修改'; };
    enabledLabel.append(enabled, document.createTextNode(' 启用参与骰（关闭后直接应答路径不受影响，随机拒绝停用）'));
    box.append(enabledLabel);
    const inputs = {};
    PARAM_FIELDS.forEach(([key, label, min, max, step]) => {
      const wrap = node('div', null, 'cs-field');
      const out = node('output', String(p[key]));
      const input = node('input');
      input.type = 'range';
      input.min = min; input.max = max; input.step = step; input.value = p[key];
      input.oninput = () => { out.textContent = input.value; paramsDirty = true; status.textContent = '有未保存修改'; };
      const lab = node('label', label);
      lab.append(out);
      wrap.append(lab, input);
      box.append(wrap);
      inputs[key] = input;
    });
    const save = node('button', '保存参数', 'cs-btn cs-btn-primary');
    save.type = 'button';
    save.onclick = async () => {
      save.disabled = true;
      status.textContent = '保存中…';
      const body = { enabled: enabled.checked };
      PARAM_FIELDS.forEach(([key]) => { body[key] = Number(inputs[key].value); });
      try {
        const r = await apiRt('/participation', 'PUT', { params: body });
        participation.params = r.params;
        paramsDirty = false;
        status.textContent = '已生效 · 更新于 ' + fmtTime(r.params.updated);
      } catch (e) {
        status.textContent = '保存失败：' + e.message;
      } finally { save.disabled = false; }
    };
    box.append(save);
  }

  function renderTraits() {
    const box = $('cs-dc-traits');
    box.replaceChildren();
    if (!diceData) { box.append(node('p', '待联调。', 'cs-muted')); return; }
    const t = diceData.traits;
    const personaId = diceData.emotion.persona_id;
    box.append(node('p', (personaId ? '人格：' + personaId : '全局基线无人格') + ' · 来源：' + (t.source === 'config' ? '已配置' : '默认值'), 'cs-muted'));
    if (!personaId) { box.append(node('p', '选择一个会话范围后可保存该人格的特质。', 'cs-muted')); return; }
    const inputs = {};
    [['interest', '兴趣（对群内话题的兴趣倾向）'], ['expressiveness', '表达欲（影响表达风格）'], ['emotion_sensitivity', '情绪敏感度']].forEach(([key, label]) => {
      const wrap = node('div', null, 'cs-field');
      const out = node('output', String(t[key]));
      const input = node('input');
      input.type = 'range'; input.min = 0; input.max = 1; input.step = 0.01; input.value = t[key];
      input.oninput = () => { out.textContent = input.value; };
      const lab = node('label', label);
      lab.append(out);
      wrap.append(lab, input);
      box.append(wrap);
      inputs[key] = input;
    });
    const save = node('button', '保存特质', 'cs-btn');
    save.type = 'button';
    save.onclick = async () => {
      save.disabled = true;
      try {
        await apiRt('/traits', 'POST', { persona_id: personaId,
          interest: Number(inputs.interest.value), expressiveness: Number(inputs.expressiveness.value),
          emotion_sensitivity: Number(inputs.emotion_sensitivity.value) });
        await loadDice();
      } catch (e) { showBanner($('cs-dc-banner'), 'err', '保存特质失败：' + e.message, loadDice); save.disabled = false; }
    };
    box.append(save);
  }

  function renderDraw(target, d, note) {
    target.replaceChildren();
    if (!d) return;
    const decMap = { reply: '参与应答', silent: '不参与（潜水）', direct: '直接应答', disabled: '骰子已停用' };
    const grid = node('dl', null, 'cs-kv');
    const put = (k, v) => { grid.append(node('dt', k), node('dd', v)); };
    put('结果', (decMap[d.decision] || d.decision) + (d.cached ? '（已存在的投骰，未重投）' : ''));
    put('判定原因', d.direct ? '直接呼叫/主人指令：必定应答，不因随机落空'
      : d.decision === 'disabled' ? '参与骰已停用：直接应答路径不受影响'
      : d.decision === 'silent' ? '进入骰子且随机落空：本轮避让'
      : d.decision === 'reply' ? '进入骰子且随机命中：本轮参与' : '未知');
    if (d.allowed === false) put('执行许可', '否 · 本轮按沉默处理');
    put('最终概率', pct(d.probability) + ' · 随机值 ' + (d.rng !== undefined ? Number(d.rng).toFixed(4) : '未知'));
    put('场景', d.scene === 'serious' ? '严肃（求助/事故等）' : '日常');
    if (d.components && d.components.note) put('说明', d.components.note);
    if (d.components && d.components.base !== undefined) {
      const c = d.components, w = c.weights || {};
      put('基础', pct(c.base) + (w.base !== undefined ? ' × 权重 ' + Number(w.base).toFixed(2) : ''));
      put('兴趣贡献', pct(c.interest) + (w.interest !== undefined ? ' × ' + w.interest : ''));
      put('情绪贡献', pct(c.affect) + (w.affect !== undefined ? ' × ' + w.affect : ''));
      put('承接贡献', pct(c.continuity) + (w.continuity !== undefined ? ' × ' + w.continuity : ''));
      put('近期参与贡献', pct(c.recency) + (w.recency !== undefined ? ' × ' + w.recency : ''));
    }
    put('表达风格', (d.style || '未知') + (d.style_components && d.style_components.roll !== undefined
      ? '（权重 ' + JSON.stringify(d.style_components.weights) + ' · 随机 ' + d.style_components.roll + '）' : ''));
    put('时间', fmtTime(d.created));
    target.append(grid);
    if (note) target.append(node('p', note, 'cs-muted'));
  }

  function setupDiceActions() {
    $('cs-dc-reload').onclick = () => loadDice();
    $('cs-dc-draw-load').onclick = async () => {
      const id = $('cs-dc-draw-id').value.trim();
      if (!id) return;
      const box = $('cs-dc-draw');
      box.replaceChildren(node('p', '正在查询…', 'cs-muted'));
      try {
        const d = await apiRt('/dice/' + encodeURIComponent(id));
        renderDraw(box, d.draw, null);
      } catch (e) {
        box.replaceChildren(node('p', e.message, 'cs-muted'));
      }
    };
    $('cs-dc-sim-roll').onclick = async () => {
      const box = $('cs-dc-sim');
      const btn = $('cs-dc-sim-roll');
      btn.disabled = true;
      // 纯前端滚动动画：不触发任何额外请求，只装饰等待过程
      const anim = node('div', '🎲 …', 'cs-roll-anim');
      box.replaceChildren(anim);
      const t0 = Date.now();
      const tick = () => {
        if (Date.now() - t0 < 700) {
          anim.textContent = '🎲 ' + (Math.random() * 100).toFixed(1) + '% …';
          requestAnimationFrame(tick);
        }
      };
      requestAnimationFrame(tick);
      try {
        const body = { candidate_id: 'sim-' + uuid(), dry_run: true, direct: $('cs-dc-sim-direct').checked, items: [] };
        if (diceScope.session_id) body.session_id = diceScope.session_id;
        const r = await apiRt('/dice', 'POST', body);
        await new Promise(res => setTimeout(res, Math.max(0, 720 - (Date.now() - t0))));
        renderDraw(box, r.draw, r.note || '模拟结果不发送消息、不写正式记录。');
      } catch (e) {
        box.replaceChildren(node('p', '模拟待联调：' + e.message, 'cs-muted'));
      } finally { btn.disabled = false; }
    };
  }

  /* ---------- 主人与指令 ---------- */
  let masterData = null, masterCommands = null, masterGeneration = 0;
  const MASTER_CMD_STATE = {
    ACCEPTED: ['仅受理，待核实', 'cs-badge-warn'], UNKNOWN: ['结果未知', 'cs-badge-warn'],
    TARGET_REQUIRED: ['需明确目标', 'cs-badge-warn'], PERMISSION_DENIED: ['权限受阻', 'cs-badge-err'],
    OBSERVING: ['只观察', 'cs-badge-neutral'], MANUAL: ['等待人工批准', 'cs-badge-warn'],
    RUNNING: ['执行中', ''], STOPPED: ['已停止', 'cs-badge-ok'], CANCEL_REQUESTED: ['已请求取消', 'cs-badge-warn'],
    CANCELLED: ['已取消', 'cs-badge-neutral'], NOT_RUNNING: ['未在运行', 'cs-badge-warn'],
    NOT_STOPPED: ['未停止', 'cs-badge-warn'], PAUSED: ['已暂停', 'cs-badge-ok'],
    EMERGENCY: ['急停中', 'cs-badge-err'], ACTIVE: ['活跃', 'cs-badge-ok'],
    FAILED: ['已失败', 'cs-badge-err'], UNSUPPORTED: ['不支持', 'cs-badge-err'],
  };
  const MASTER_ACTION_LABEL = {
    emergency: '全局急停', release: '解除急停', status: '查询状态', cancel: '取消本轮',
    stop_all: '停止全部', stop: '停止本群', continue: '继续',
  };

  async function loadMaster() {
    const generation = ++masterGeneration;
    const banner = $('cs-mc-banner');
    banner.hidden = true;
    const [m, c] = await Promise.allSettled([apiRt('/master'), apiRt('/master/commands?limit=50')]);
    if (generation !== masterGeneration) return;
    masterData = m.status === 'fulfilled' ? m.value : null;
    masterCommands = c.status === 'fulfilled' ? c.value : null;
    if (m.status === 'rejected' || c.status === 'rejected') {
      showBanner(banner, 'err', '主人接口待联调：' +
        [m, c].filter(x => x.status === 'rejected').map(x => x.reason.message).join('；'), loadMaster);
    }
    renderMasterAccounts();
    renderMasterCommands();
  }

  function renderMasterAccounts() {
    const box = $('cs-mc-accounts');
    box.replaceChildren();
    if (!masterData) { box.append(node('p', '待联调：接口不可用。', 'cs-muted')); return; }
    const accSection = masterData.accounts || {};
    const accounts = Array.isArray(accSection) ? accSection : (accSection.accounts || []);
    if (!accounts.length) box.append(node('p', '待配置：尚未导入或添加主人账号。', 'cs-muted'));
    accounts.forEach(a => {
      const row = node('div', null, 'cs-group-row');
      const main = node('div', null, 'cs-group-main');
      main.append(node('div', 'QQ ' + (a.qq || '—'), 'cs-group-name'));
      main.append(node('div', '来源：' + (a.source || '未知') + (a.note ? ' · ' + a.note : '') +
        (a.created ? ' · 添加于 ' + fmtTime(a.created) : ''), 'cs-group-meta'));
      row.append(main, node('span', a.enabled ? '生效中' : '已停用', 'cs-badge ' + (a.enabled ? 'cs-badge-ok' : 'cs-badge-neutral')));
      box.append(row);
    });
    box.append(node('p', '作用范围：全机器人群聊；只认 OneBot 事件中的真实 user_id。' +
      (accSection.note ? ' ' + accSection.note : ''), 'cs-muted'));
    // 导入与添加/停用表单（均走后端鉴权接口）
    const importBtn = node('button', '从控制器配置导入', 'cs-btn');
    importBtn.type = 'button';
    importBtn.title = '读取 TULPA_MASTER_CONFIG 或已知控制器配置中的 admin.admin_qq；导入结果含掩码与来源。';
    importBtn.onclick = async () => {
      importBtn.disabled = true;
      try {
        const r = await apiRt('/master/import', 'POST', { operator: '控制台' });
        showBanner($('cs-mc-banner'), 'ok', (r.note || '已导入') + (r.imported_from ? '（来源：' + r.imported_from + '）' : ''), null);
        await loadMaster();
      } catch (e) { showBanner($('cs-mc-banner'), 'err', '导入失败：' + e.message, loadMaster); importBtn.disabled = false; }
    };
    const qqInput = node('input');
    qqInput.type = 'search';
    qqInput.placeholder = 'QQ 号（5–12 位数字）';
    qqInput.setAttribute('aria-label', 'QQ 号');
    const noteInput = node('input');
    noteInput.type = 'search';
    noteInput.placeholder = '备注（可选，如：另一个主人账号）';
    noteInput.setAttribute('aria-label', '备注');
    noteInput.style.flex = '1';
    const addBtn = node('button', '添加', 'cs-btn cs-btn-primary');
    addBtn.type = 'button';
    addBtn.onclick = async () => {
      addBtn.disabled = true;
      try {
        await apiRt('/master/accounts', 'POST', { qq: qqInput.value.trim(), note: noteInput.value.trim(), operator: '控制台' });
        qqInput.value = ''; noteInput.value = '';
        await loadMaster();
      } catch (e) { showBanner($('cs-mc-banner'), 'err', '添加失败：' + e.message, loadMaster); addBtn.disabled = false; }
    };
    const disableBtn = node('button', '停用该号', 'cs-btn');
    disableBtn.type = 'button';
    disableBtn.title = '停用需输入完整号码；停用后立即不再识别其指令。';
    disableBtn.onclick = async () => {
      if (!confirm('停用账号 ' + qqInput.value.trim() + '？停用后该号的指令不再被识别。')) return;
      disableBtn.disabled = true;
      try {
        await apiRt('/master/accounts/disable', 'POST', { qq: qqInput.value.trim(), operator: '控制台' });
        qqInput.value = '';
        await loadMaster();
      } catch (e) { showBanner($('cs-mc-banner'), 'err', '停用失败：' + e.message, loadMaster); disableBtn.disabled = false; }
    };
    const row1 = node('div', null, 'cs-filters');
    row1.style.marginTop = '8px';
    row1.append(importBtn);
    const row2 = node('div', null, 'cs-filters');
    row2.append(qqInput, noteInput, addBtn, disableBtn);
    box.append(row1, row2);
  }

  function renderMasterCommands() {
    const box = $('cs-mc-commands');
    box.replaceChildren();
    if (!masterCommands) { box.append(node('p', '待联调：接口不可用。', 'cs-muted')); return; }
    const cmds = masterCommands.commands || [];
    if (!cmds.length) {
      box.append(node('p', '暂无主人指令记录。收到真实 OneBot 群消息中的锚定指令后才会落库；不会凭空生成。', 'cs-muted'));
      return;
    }
    cmds.forEach(c => {
      const row = node('div', null, 'cs-session-row');
      const head = node('div', null, 'cs-session-head');
      const main = node('div', null, 'cs-group-main');
      main.append(node('div', (MASTER_ACTION_LABEL[c.action] || c.action || '未知指令') +
        (c.scope ? ' · ' + (c.scope === 'global' ? '全局' : '本群') : ''), 'cs-group-name'));
      main.append(node('div', fmtTime(c.created) + ' · QQ ' + (c.qq || '—') +
        (c.conversation_id ? ' · ' + String(c.conversation_id).slice(0, 16) : ''), 'cs-group-meta'));
      const [label, cls] = MASTER_CMD_STATE[c.state] || [c.state || '未知', 'cs-badge-warn'];
      head.append(main, node('span', label, 'cs-badge ' + cls));
      row.append(head);
      const detail = node('div', null, 'cs-session-detail');
      detail.append(kv('原文', c.text || '—'));
      if (c.error) detail.append(kv('结果说明', c.error));
      detail.append(kv('实际执行', c.executed === null || c.executed === undefined ? '未确认' : c.executed ? '已执行本地动作' : '未执行'));
      if (c.result && Object.keys(c.result).length) detail.append(kv('回执', JSON.stringify(c.result)));
      if (c.trace_id) {
        const traceBtn = node('button', '查看关联轨迹', 'cs-btn');
        traceBtn.type = 'button';
        traceBtn.onclick = () => {
          switchPage('console');
          $('cs-cc-trace').value = c.trace_id;
          actionsOffset = 0;
          renderActions();
        };
        detail.append(traceBtn);
      }
      row.append(detail);
      box.append(row);
    });
  }

  function setupMasterActions() {
    $('cs-mc-cmd-refresh').onclick = () => loadMaster();
    $('cs-mc-parse-run').onclick = async () => {
      const text = $('cs-mc-parse-text').value.trim();
      const box = $('cs-mc-parse-result');
      if (!text) return;
      box.replaceChildren(node('p', '解析中…', 'cs-muted'));
      try {
        const r = await apiRt('/master/parse', 'POST', { text });
        box.replaceChildren();
        const grid = node('dl', null, 'cs-kv');
        grid.append(node('dt', '是否识别'), node('dd', r.recognized ? '是' : '否'));
        if (r.command) {
          grid.append(node('dt', '动作'), node('dd', (MASTER_ACTION_LABEL[r.command.action] || r.command.action) +
            ' · ' + (r.command.scope === 'global' ? '全局' : '本群')));
        }
        if (r.note) grid.append(node('dt', '说明'), node('dd', r.note));
        box.append(grid, node('p', '演练结果仅展示解析，不会执行。', 'cs-muted'));
      } catch (e) {
        box.replaceChildren(node('p', '解析待联调：' + e.message, 'cs-muted'));
      }
    };
  }

  /* ---------- 框架 ---------- */
  function switchPage(name) {
    if ((name === 'console' || name === 'overview') && window.TulpaAdminHome) { dialog.close(); window.TulpaAdminHome.navigate('runtime'); return; }
    dialog.querySelectorAll('.cs-tab').forEach(t => t.setAttribute('aria-selected', String(t.dataset.page === name)));
    dialog.querySelectorAll('.cs-page').forEach(p => { p.hidden = p.id !== 'cs-page-' + name; });
    if (name === 'overview' || name === 'console') loadAll();
    if (name === 'dice') { setupDiceScope(); loadDice(); }
    if (name === 'master') loadMaster();
  }
  dialog.querySelectorAll('.cs-tab').forEach(t => { t.onclick = () => switchPage(t.dataset.page); });
  $('cs-close').onclick = () => dialog.close();
  dialog.addEventListener('cancel', () => dialog.close());
  $('cs-cc-refresh').onclick = () => { actionsOffset = 0; loadAll(); };
  ['cs-cc-state', 'cs-cc-category', 'cs-cc-group'].forEach(id => { $(id).onchange = () => { actionsOffset = 0; renderActions(); }; });
  $('cs-cc-trace').onchange = () => { actionsOffset = 0; renderActions(); };
  $('cs-cc-prev').onclick = () => { actionsOffset = Math.max(0, actionsOffset - ACTIONS_LIMIT); renderActions(); };
  $('cs-cc-next').onclick = () => { actionsOffset += ACTIONS_LIMIT; renderActions(); };
  setupDiceActions();
  setupMasterActions();

  function open(page) {
    dialog.dataset.consolePage=page;
    if (dialog.open && window.TulpaFormalPages && ['dice','master'].includes(page) && window.TulpaAdminHome.state.detail !== (page === 'dice' ? 'emotion' : 'master')) { window.TulpaAdminHome.navigate(page === 'dice' ? 'emotion' : 'master'); return; }
    if ((!page || page === 'console' || page === 'overview') && window.TulpaAdminHome) { dialog.close(); window.TulpaAdminHome.navigate('runtime'); return; }
    if (!dialog.open) dialog.showModal();
    switchPage(page || 'overview');
  }

  const runtimePage = $('cs-page-console');
  const statusStrip = node('div', null, 'cs-card');
  statusStrip.id = 'p2-runtime-state';
  runtimePage.prepend(statusStrip);
  let formalActive = false;
  window.TulpaConsole = {
    open, select(name) { dialog.dataset.consolePage=name; switchPage(name); },
    mount(host, active) {
      if (active && dialog.open) dialog.close();
      if (runtimePage.parentNode !== host) host.append(runtimePage);
      runtimePage.classList.add('p2-runtime', 'cs-dialog');
      runtimePage.hidden = !active;
      if (active && !formalActive) loadAll();
      formalActive = active;
    },
    deactivate() { formalActive = false; runtimePage.hidden = true; },
    snapshot(rt, chats, controller) {
      if (!formalActive) return;
      if ((!rt && runtimeStatus) || (rt && (!runtimeStatus || rt.revision !== runtimeStatus.revision))) {
        runtimeStatus = rt; chatsData = chats; renderConsole([]);
      }
      statusStrip.replaceChildren(node('h3', '运行控制'));
      const globalPause = rt && Array.isArray(rt.pauses) ? rt.pauses.some(p => p.scope_type === 'global' && (!p.until || p.until > Date.now()/1000)) : null;
      const qq = chats && chats.receiver;
      const cfg = controller && controller.settings;
      const reply = !cfg ? '未知' : !cfg.enabled ? '未启用' : cfg.mode === 'observe' ? '仅观察，不发送' : !controller.running || controller.thread_alive !== true ? '已启用，未运行或线程未知' : '已启用，仍受授权/暂停/急停/预算约束';
      statusStrip.append(node('p', '全局暂停：' + (globalPause === null ? '未知' : globalPause ? '暂停中' : '未暂停') + ' · 急停：' + (!rt ? '未知' : rt.emergency ? '锁存中' : '未锁存')),
        node('p', 'QQ连接：' + (qq && (qq.state || qq.status) || '未知') + ' · 自动回复：' + reply),
        node('p', '暂停和急停独立持久保存；恢复暂停不会解除急停。解除急停不会解除暂停或启动控制器。QQ在线不代表自动回复开启。', 'cs-muted'));
      const edit=node('button','QQ与自动回复设置','cs-btn');edit.onclick=()=>document.getElementById('open-product-components')?.click();statusStrip.append(edit);
    }
  };

  nav.onclick = () => open('overview');
  const hash = location.hash;
  if (hash === '#overview' || hash === '#console' || hash === '#dice' || hash === '#master') open(hash.slice(1));
})();
