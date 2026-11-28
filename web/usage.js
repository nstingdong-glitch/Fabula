/* API 用量与费用页 · 接入 /api/admin/usage/*（见 docs/ui-api-contract.md 第 4 节）
   只读聚合 + 价格配置追加；不生成任何模型请求；未知用量保持“未知”，不显示为 0。 */
'use strict';
(() => {
  const nav = document.getElementById('open-usage');
  if (!nav) return;
  const node = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (text !== undefined) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  };

  const COMPONENTS = {
    native_agent: 'Tulpa 原生对话 Agent', reply_copilot: '回复副驾驶', group_controller: '内置群聊控制器',
    workspace: '工作区任务', memory: 'Tulpa 记忆整理', growth_reflection: '成长反思', vision: '视觉识图',
  };
  const USAGE_STATES = {
    confirmed: '实报', partial: '部分已知', unknown: '未知', none: '无模型请求', pending: '进行中',
  };
  const BUCKETS = [['today', '今日'], ['month', '本月'], ['all', '累计']];
  const RANGES = [['today', '今天'], ['7d', '7 天'], ['30d', '30 天'], ['90d', '90 天']];
  const RANGE_LABELS = {today: '今天', '7d': '近 7 天', '30d': '近 30 天', '90d': '近 90 天'};
  const CURRENCY_SIGNS = {CNY: '¥', USD: '$', EUR: '€', GBP: '£', JPY: '¥'};

  const dialog = document.createElement('section');
  dialog.id = 'usage-dialog';
  dialog.setAttribute('aria-labelledby', 'usage-title');
  dialog.innerHTML = `
    <header class="us-head">
      <div class="us-head-copy">
        <p class="us-eyebrow">FABULA · 用量与额度</p>
        <h2 id="usage-title">用量与预算</h2>
        <p class="us-note" id="us-note">查看每天花了多少 Token 与估算费用，并设置每日消费上限。金额按本机价格估算，实际扣费以模型平台账单为准。</p>
      </div>
      <div class="us-head-actions">
        <div class="us-ranges" id="us-ranges" role="group" aria-label="统计范围"></div>
        <button type="button" id="us-refresh" class="quiet-button">刷新</button>
        <button type="button" class="icon-button" id="us-close" aria-label="关闭">×</button>
      </div>
    </header>
    <div class="us-banner" id="us-banner" hidden></div>
    <div class="us-body">
      <section class="us-hero-grid" id="us-hero-grid">
        <article class="us-card us-budget-hero" id="us-budget-hero">
          <div class="us-card-head">
            <div>
              <h3>今日可用额度</h3>
              <p class="us-card-sub" id="us-budget-window">按每日预算周期自动重置</p>
            </div>
            <span class="us-badge" id="us-budget-badge" data-tone="unknown">读取中</span>
          </div>
          <div class="us-hero-figure">
            <div class="us-hero-main">
              <span class="us-hero-label">今日还剩</span>
              <strong class="us-hero-number" id="us-budget-remaining-big">—</strong>
            </div>
            <p class="us-hero-sub" id="us-budget-remaining-sub">正在读取今日预算状态…</p>
          </div>
          <div class="us-progress-wrap" id="us-progress-wrap">
            <div class="us-progress-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0" id="us-budget-progressbar">
              <div class="us-progress-fill" id="us-budget-bar" data-tone="unknown" style="width:0%"></div>
            </div>
            <div class="us-progress-legend">
              <span id="us-progress-left">已用 —</span>
              <span id="us-progress-right">上限 —</span>
            </div>
          </div>
          <div class="us-budget-pills">
            <div class="us-pill-stat"><span>今日已用</span><b id="us-b-used">—</b></div>
            <div class="us-pill-stat"><span>今日上限</span><b id="us-b-limit">—</b></div>
            <div class="us-pill-stat"><span>处理中 / 未知</span><b id="us-b-pending">—</b></div>
          </div>
          <details class="us-subfold us-facts-fold">
            <summary>查看详细账本数字</summary>
            <output id="p2-budget-facts" class="us-budget-facts" aria-live="polite">预算读取中…</output>
          </details>
        </article>
      </section>
      <section class="us-kpis" id="us-kpis"></section>
      <section class="us-overview" id="us-overview">
        <article class="us-card us-card-chart">
          <div class="us-card-head">
            <div><h3>每日趋势</h3><p class="us-card-sub" id="us-daily-note"></p></div>
            <div class="us-metric" id="us-metric">
              <button type="button" id="us-metric-cost" aria-pressed="true">按花费</button>
              <button type="button" id="us-metric-tokens" aria-pressed="false">按 Token</button>
            </div>
          </div>
          <div class="us-daily-chart" id="us-daily-chart"></div>
        </article>
      </section>
      <section class="us-breakdowns">
        <article class="us-card">
          <div class="us-card-head"><div><h3>按模型分布</h3><p class="us-card-sub" id="us-model-note"></p></div></div>
          <div id="us-model-table"></div>
        </article>
        <article class="us-card">
          <div class="us-card-head"><div><h3>按用途分布</h3><p class="us-card-sub" id="us-component-note"></p></div></div>
          <div id="us-component-table"></div>
        </article>
      </section>
      <details class="us-card us-fold">
        <summary>请求明细<span class="us-fold-hint">按时间、模型或状态筛选单次调用记录</span></summary>
        <div class="us-fold-body">
          <div class="us-filters" id="us-filters">
            <label>组件<select id="us-f-component"><option value="">全部</option></select></label>
            <label>模型<input id="us-f-model" placeholder="模型名；unknown 表示无记录"></label>
            <label>API 配置<input id="us-f-api-config" placeholder="配置名；unknown 表示无记录"></label>
            <label>来源<input id="us-f-source" placeholder="如 agent-sessions.sqlite3"></label>
            <label>状态<input id="us-f-status" placeholder="如 completed / failed"></label>
            <label>用量状态<select id="us-f-usage-state"><option value="">全部</option></select></label>
            <label>开始时间<input id="us-f-start" type="datetime-local"></label>
            <label>结束时间<input id="us-f-end" type="datetime-local"></label>
            <label>每页<select id="us-f-limit"><option>20</option><option selected>50</option><option>100</option><option>200</option></select></label>
            <button type="button" id="us-f-apply" class="primary-button">查询</button>
            <button type="button" id="us-f-reset" class="quiet-button">重置</button>
          </div>
          <div class="us-table-wrap"><table class="us-table us-request-table" id="us-table">
            <thead><tr><th>时间</th><th>组件</th><th>模型</th><th>API 配置</th><th>状态</th><th>请求</th><th>输入</th><th>输出</th><th>缓存命中</th><th>缓存未命中</th><th>合计</th><th>用量</th><th>估算费用</th></tr></thead>
            <tbody id="us-tbody"></tbody></table></div>
          <div class="us-paging">
            <button type="button" id="us-prev" class="quiet-button">上一页</button>
            <span id="us-page-info"></span>
            <button type="button" id="us-next" class="quiet-button">下一页</button>
          </div>
          <p class="us-sub" id="us-requests-note"></p>
        </div>
      </details>
      <details class="us-card us-fold">
        <summary>口径与周期明细</summary>
        <div class="us-fold-body">
          <div id="us-coverage" class="us-coverage"></div>
          <p class="us-sub" id="us-coverage-line"></p>
          <div id="us-buckets" class="us-buckets"></div>
          <div id="us-chart" class="us-chart"></div>
          <div id="us-notes"></div>
        </div>
      </details>
      <details class="us-card us-fold">
        <summary>价格配置（估算口径）</summary>
        <div class="us-fold-body">
          <p class="us-sub" id="us-pricing-status"></p>
          <div class="us-price-grid">
            <div><div class="us-table-wrap"><table class="us-table us-price-table" id="us-price-table">
              <thead><tr><th>生效时间</th><th>适用模型</th><th>输入/百万</th><th>输出/百万</th><th>缓存命中/百万</th><th>缓存未命中/百万</th><th>备注</th></tr></thead>
              <tbody id="us-price-tbody"></tbody></table></div></div>
            <form class="us-price-form" id="us-price-form">
              <p class="us-sub">追加一条价格，按记录发生时间匹配当时生效的价格；历史价格保留不覆盖。</p>
              <label for="us-p-currency">币种（三位字母代码）</label><input id="us-p-currency" value="CNY" maxlength="3" required>
              <label for="us-p-effective">生效时间（缺省为现在，不能晚于一天之后）</label><input id="us-p-effective" type="datetime-local">
              <label for="us-p-models">适用模型（逗号分隔；* 表示未单独配置的模型）</label><input id="us-p-models" value="*" required>
              <div class="us-price-row">
                <div><label for="us-p-input">输入价（每百万 token，必填）</label><input id="us-p-input" type="number" min="0" max="100000" step="any" required></div>
                <div><label for="us-p-output">输出价（每百万 token，必填）</label><input id="us-p-output" type="number" min="0" max="100000" step="any" required></div>
              </div>
              <div class="us-price-row">
                <div><label for="us-p-cache-hit">缓存命中价（可选，需成对）</label><input id="us-p-cache-hit" type="number" min="0" max="100000" step="any"></div>
                <div><label for="us-p-cache-miss">缓存未命中价（可选，需成对）</label><input id="us-p-cache-miss" type="number" min="0" max="100000" step="any"></div>
              </div>
              <label for="us-p-note">备注（可选，≤ 500 字）</label><input id="us-p-note" maxlength="500">
              <p class="us-status" id="us-p-status"></p>
              <button type="submit" class="primary-button" id="us-p-save">追加价格</button>
            </form>
          </div>
        </div>
      </details>
    </div>`;
  dialog.hidden = true;
  document.body.append(dialog);
  const $ = id => dialog.querySelector('#' + id);
  const banner = $('us-banner');

  for (const [value, label] of Object.entries(COMPONENTS)) {
    const o = node('option', label);
    o.value = value;
    $('us-f-component').append(o);
  }
  for (const [value, label] of Object.entries(USAGE_STATES)) {
    const o = node('option', label);
    o.value = value;
    $('us-f-usage-state').append(o);
  }

  const state = {
    summary: null, pricing: null,
    offset: 0, total: 0, hasMore: false,
    loading: false, reqLoading: false,
    range: '30d', metric: 'cost', metricTouched: false,
  };
  const rangeButtons = [];
  for (const [value, label] of RANGES) {
    const b = node('button', label, 'us-range');
    b.type = 'button';
    b.setAttribute('aria-pressed', String(value === state.range));
    b.onclick = () => setRange(value);
    $('us-ranges').append(b);
    rangeButtons.push({value, el: b});
  }
  function setRange(value) {
    state.range = value;
    for (const item of rangeButtons) item.el.setAttribute('aria-pressed', String(item.value === value));
    if (state.summary) renderDashboard(state.summary);
  }
  function setMetric(value) {
    state.metric = value;
    state.metricTouched = true;
    $('us-metric-cost').setAttribute('aria-pressed', String(value === 'cost'));
    $('us-metric-tokens').setAttribute('aria-pressed', String(value === 'tokens'));
    if (state.summary) renderDailyChart(state.summary);
  }

  async function api(path, method, body) {
    const r = await fetch('/api/admin' + path, {
      method: method || 'GET', cache: 'no-store',
      headers: { 'Content-Type': 'application/json', 'x-tulpa-ui': '1' },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(30000),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) { const e = new Error(d.detail || '请求未完成（HTTP ' + r.status + '）'); e.status = r.status; e.code = d.error_code; throw e; }
    return d;
  }

  function showBanner(kind, text, retry) {
    banner.className = 'us-banner us-banner-' + kind;
    banner.replaceChildren(document.createTextNode(text));
    if (retry) {
      const b = node('button', '重新加载', 'quiet-button');
      b.type = 'button';
      b.onclick = () => loadAll();
      banner.append(b);
    }
    banner.hidden = false;
  }
  function hideBanner() { banner.hidden = true; }

  const fmtInt = v => v === null || v === undefined ? null : Number(v).toLocaleString();
  function numCell(v, unknownText) {
    const s = fmtInt(v);
    if (s === null) { const b = node('b', unknownText || '未知', 'us-unknown'); return b; }
    return node('b', s);
  }
  function kv(label, valueNode) {
    const row = node('div', undefined, 'us-kv');
    row.append(node('span', label), valueNode);
    return row;
  }
  const fmtCost = (v, currency) => v === null || v === undefined ? null :
    (Math.abs(v) < 0.000001 && v !== 0 ? v.toExponential(2) : String(Math.round(v * 1e6) / 1e6)) + ' ' + (currency || '');

  /* ---- 仪表盘 ---- */
  function money(v, currency) {
    if (v === null || v === undefined) return null;
    const n = Number(v);
    if (!isFinite(n)) return null;
    const abs = Math.abs(n);
    const digits = abs >= 1 ? 2 : abs >= 0.01 ? 3 : 6;
    const text = n.toLocaleString('zh-CN', {minimumFractionDigits: digits, maximumFractionDigits: digits});
    const sign = CURRENCY_SIGNS[currency] || '';
    return sign ? sign + text : text + ' ' + (currency || '');
  }
  function fmtCompact(v) {
    if (v === null || v === undefined) return null;
    const n = Number(v);
    if (!isFinite(n)) return null;
    const abs = Math.abs(n);
    if (abs >= 1e8) return (n / 1e8).toFixed(2).replace(/\.?0+$/, '') + ' 亿';
    if (abs >= 1e4) return (n / 1e4).toFixed(1).replace(/\.0$/, '') + ' 万';
    return n.toLocaleString('zh-CN');
  }
  function pctText(hit, miss) {
    if (hit === null || hit === undefined || miss === null || miss === undefined) return '未上报';
    const total = Number(hit) + Number(miss);
    if (!total) return '—';
    return Math.round(Number(hit) / total * 100) + '%';
  }
  function rangeData(d) {
    const ranges = d && d.ranges;
    if (ranges && ranges[state.range]) return ranges[state.range];
    const buckets = d && d.summary;
    if (!buckets) return {};
    if (state.range === 'today') return buckets.today || {};
    if (state.range === '90d') return buckets.all || {};
    return buckets.month || buckets.today || {};
  }
  const KPI_ICONS = {
    cost: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><circle cx="10" cy="10" r="7.2"/><path d="M10 5.6v8.8M12.6 7.7c0-1-1.1-1.6-2.6-1.6s-2.5.6-2.5 1.6c0 1.9 5.2 1.2 5.2 3.3 0 1-1.1 1.7-2.7 1.7s-2.6-.6-2.7-1.6"/></svg>',
    tokens: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M10 2.8 16.5 6.4v7.2L10 17.2l-6.5-3.6V6.4z"/><path d="M10 10 16.5 6.4M10 10v7.2M10 10 3.5 6.4"/></svg>',
    cache: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M11.2 2.6 5.4 11h4.4l-1 6.4 5.8-8.4h-4.4z" stroke-linejoin="round"/></svg>',
    requests: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M3.5 12h3.2l1.8-4.5 3 6.5 2-3.5h3" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  };
  function kpiCard(iconKey, label, value, sub, tone) {
    const card = node('article', undefined, 'us-kpi us-kpi-' + tone);
    const iconEl = node('span', undefined, 'us-kpi-icon');
    iconEl.innerHTML = KPI_ICONS[iconKey] || '';
    card.append(iconEl);
    const body = node('div', undefined, 'us-kpi-body');
    body.append(node('span', label, 'us-kpi-label'), node('b', value, 'us-kpi-value'), node('span', sub, 'us-kpi-sub'));
    card.append(body);
    return card;
  }
  function renderKpis(d) {
    const host = $('us-kpis');
    host.replaceChildren();
    const range = rangeData(d);
    const currency = range.currency || d.currency || 'CNY';
    const label = RANGE_LABELS[state.range] || '';
    const today = d.summary?.today, month = d.summary?.month;
    const costText = money(range.estimated_cost, currency);
    const costSub = costText === null
      ? (d.pricing?.configured ? '本期暂无计价记录' : '未配置单价，点下方可设')
      : '今日 ' + (money(today?.estimated_cost, currency) || '—') + ' · 本月 ' + (money(month?.estimated_cost, currency) || '—');
    const tokensSub = '输入 ' + (fmtCompact(range.input_tokens) || '未知') + ' · 输出 ' + (fmtCompact(range.output_tokens) || '未知');
    const hit = range.cache_hit_tokens, miss = range.cache_miss_tokens;
    const cacheSub = hit === null || hit === undefined || miss === null || miss === undefined
      ? '接口未返回缓存数据' : '省下 ' + fmtCompact(hit) + ' · 未命中 ' + fmtCompact(miss);
    const reqText = range.requests === null || range.requests === undefined ? '未知' : fmtInt(range.requests);
    const reqSub = '记录 ' + (fmtInt(range.records) ?? '0') + ' 条 · 失败 ' + (fmtInt(range.failed_records) ?? '0') + ' 条';
    host.append(
      kpiCard('cost', label + '预计花费', costText || '—', costSub, 'cost'),
      kpiCard('tokens', label + ' Token 消耗', fmtCompact(range.total_tokens) || '未知', tokensSub, 'tokens'),
      kpiCard('cache', '缓存省钱率', pctText(hit, miss), cacheSub, 'cache'),
      kpiCard('requests', '调用次数', reqText, reqSub, 'requests'));
  }
  function svgText(svg, x, y, content, anchor) {
    const t = document.createElementNS('http://www.w3.org/2000/svg', 'text');
    t.setAttribute('x', x); t.setAttribute('y', y);
    t.setAttribute('font-size', '11');
    if (anchor) t.setAttribute('text-anchor', anchor);
    t.textContent = content;
    svg.append(t);
    return t;
  }
  function renderDailyChart(d) {
    const host = $('us-daily-chart');
    const note = $('us-daily-note');
    host.replaceChildren();
    const daily = d && d.daily;
    if (!Array.isArray(daily) || !daily.length) {
      host.append(node('p', '后端未提供每日序列；当前只显示周期汇总。', 'us-chart-empty'));
      note.textContent = '';
      return;
    }
    const count = state.range === 'today' ? 1 : state.range === '7d' ? 7 : state.range === '30d' ? 30 : 90;
    const rows = daily.slice(-count);
    const metric = state.metric;
    const currency = d.currency || 'CNY';
    const valueOf = r => metric === 'cost'
      ? (r.estimated_cost === null || r.estimated_cost === undefined ? null : Number(r.estimated_cost))
      : (r.total_tokens === null || r.total_tokens === undefined ? null : Number(r.total_tokens));
    const values = rows.map(valueOf);
    const max = Math.max(0, ...values.filter(v => v !== null));
    const plotted = values.filter(v => v !== null && v > 0).length;
    const emptyDays = rows.filter(r => (r.records || 0) === 0).length;
    const unknownCost = metric === 'cost'
      ? rows.filter(r => (r.records || 0) > 0 && (r.estimated_cost === null || r.estimated_cost === undefined)).length : 0;
    const unknownTokens = metric === 'tokens'
      ? rows.filter(r => (r.records || 0) > 0 && (r.total_tokens === null || r.total_tokens === undefined)).length : 0;
    let noteText = RANGE_LABELS[state.range] + ' · ' + (metric === 'cost' ? '估算花费（' + currency + '）' : 'Token');
    if (metric === 'cost' && d.pricing && d.pricing.configured === false) noteText += ' · 未配置价格，无法估算';
    else if (unknownCost) noteText += ' · ' + unknownCost + ' 天有记录但暂无定价';
    if (metric === 'tokens' && unknownTokens) noteText += ' · ' + unknownTokens + ' 天 token 未知';
    if (emptyDays) noteText += ' · ' + emptyDays + ' 天无记录';
    note.textContent = noteText;
    if (!plotted || !max) {
      host.append(node('p', '该区间暂无可绘制的' + (metric === 'cost' ? '花费' : 'Token') + '数据。', 'us-chart-empty'));
      return;
    }
    const fmtTick = val => metric === 'cost' ? (money(val, currency) || '0') : (fmtCompact(val) || '0');
    const wrap = node('div', undefined, 'us-barchart');
    wrap.setAttribute('role', 'img');
    wrap.setAttribute('aria-label', '每日' + (metric === 'cost' ? '估算花费' : ' Token ') + '柱状图');
    const yAxis = node('div', undefined, 'us-bc-yaxis');
    yAxis.append(
      node('span', fmtTick(max)),
      node('span', fmtTick(max / 2)),
      node('span', '0')
    );
    const main = node('div', undefined, 'us-bc-main');
    const plot = node('div', undefined, 'us-bc-plot');
    plot.style.setProperty('--cols', String(rows.length));
    const grid = node('div', undefined, 'us-bc-grid');
    grid.append(node('i'), node('i'), node('i'));
    plot.append(grid);
    const tip = node('div', '', 'us-chart-tip');
    tip.hidden = true;
    const showTip = (r, clientX, clientY) => {
      const valStr = metric === 'cost' ? (money(r.estimated_cost, currency) || '未计价') : (fmtCompact(r.total_tokens) || '未知') + ' Tokens';
      const reqStr = r.requests === null || r.requests === undefined ? '请求未知' : fmtInt(r.requests) + ' 次调用';
      tip.textContent = r.date + ' · ' + valStr + ' · ' + reqStr;
      tip.hidden = false;
      const box = host.getBoundingClientRect();
      const x = Math.max(8, Math.min(box.width - 210, clientX - box.left + 12));
      const y = Math.max(6, clientY - box.top - 36);
      tip.style.left = x + 'px';
      tip.style.top = y + 'px';
    };
    rows.forEach((r, i) => {
      const v = values[i];
      const col = node('div', undefined, 'us-bc-col');
      const bar = node('div', undefined, v !== null && v > 0 ? 'us-bc-bar' : 'us-bc-bar is-zero');
      if (v !== null && v > 0) {
        const pct = Math.max(3, Math.round(v / max * 1000) / 10);
        bar.style.height = pct + '%';
      }
      col.title = r.date + ' · ' + (metric === 'cost' ? (money(r.estimated_cost, currency) || '未计价') : (fmtCompact(r.total_tokens) || '未知')) +
        ' · ' + (r.requests === null || r.requests === undefined ? '请求未知' : fmtInt(r.requests) + ' 次请求');
      col.addEventListener('mouseenter', e => showTip(r, e.clientX, e.clientY));
      col.addEventListener('mousemove', e => showTip(r, e.clientX, e.clientY));
      col.addEventListener('mouseleave', () => { tip.hidden = true; });
      col.append(bar);
      plot.append(col);
    });
    const xAxis = node('div', undefined, 'us-bc-xaxis');
    xAxis.style.setProperty('--cols', String(rows.length));
    const maxLabels = rows.length <= 7 ? rows.length : 6;
    const step = Math.max(1, Math.ceil((rows.length - 1) / Math.max(1, maxLabels - 1)));
    let lastShown = -99;
    rows.forEach((r, i) => {
      const cell = node('span', '', 'us-bc-xlabel');
      const isLast = i === rows.length - 1;
      const onStep = i % step === 0 && (rows.length - 1 - i >= Math.max(2, Math.floor(step * 0.55)) || isLast);
      if (onStep || (isLast && i - lastShown >= 2)) {
        cell.textContent = r.date.slice(5).replace('-', '/');
        lastShown = i;
      }
      xAxis.append(cell);
    });
    main.append(plot, xAxis);
    wrap.append(yAxis, main);
    host.append(wrap, tip);
  }
  function renderBreakdownTable(host, rows, emptyText, currency) {
    host.replaceChildren();
    if (!Array.isArray(rows)) {
      host.append(node('p', '后端未提供聚合数据。', 'us-chart-empty'));
      return;
    }
    if (!rows.length) {
      host.append(node('p', emptyText, 'us-chart-empty'));
      return;
    }
    const costMax = Math.max(0, ...rows.map(r => r.estimated_cost === null || r.estimated_cost === undefined ? 0 : Number(r.estimated_cost)));
    const tokenMax = Math.max(0, ...rows.map(r => r.total_tokens === null || r.total_tokens === undefined ? 0 : Number(r.total_tokens)));
    const wrap = node('div', undefined, 'us-mini-table-wrap');
    const table = node('table', undefined, 'us-mini-table');
    const head = node('tr');
    for (const h of ['名称', '请求', 'Token', '缓存', '花费', '']) head.append(node('th', h));
    const thead = node('thead'); thead.append(head); table.append(thead);
    const tbody = node('tbody');
    for (const r of rows) {
      const tr = node('tr');
      const name = node('td', r.label || r.id || '未命名', 'us-mini-name');
      if (r.tokens_partial) name.append(node('span', '部分', 'us-badge us-badge-info'));
      tr.append(name);
      tr.append(node('td', r.requests === null || r.requests === undefined ? '未知' : fmtInt(r.requests), 'us-num'));
      tr.append(node('td', fmtCompact(r.total_tokens) || '未知', 'us-num'));
      tr.append(node('td', pctText(r.cache_hit_tokens, r.cache_miss_tokens), 'us-num'));
      const cost = money(r.estimated_cost, currency);
      const costCell = node('td', cost || '—', 'us-num us-cost-cell');
      if (r.unpriced_records) costCell.append(node('span', '未计价 ' + r.unpriced_records, 'us-badge'));
      tr.append(costCell);
      const barCell = node('td', undefined, 'us-mini-cell');
      const bar = node('div', undefined, 'us-mini-bar');
      const fill = node('div', undefined, 'us-mini-fill');
      const basis = costMax || tokenMax;
      const value = costMax ? Number(r.estimated_cost || 0) : Number(r.total_tokens || 0);
      fill.style.width = basis ? Math.max(value > 0 ? 3 : 0, Math.round(value / basis * 100)) + '%' : '0%';
      bar.append(fill); barCell.append(bar); tr.append(barCell);
      tbody.append(tr);
    }
    table.append(tbody); wrap.append(table); host.append(wrap);
  }
  function renderBreakdowns(d) {
    const data = d && d.breakdowns && d.breakdowns[state.range];
    const currency = d.currency || 'CNY';
    renderBreakdownTable($('us-model-table'), data ? data.models : null, '本期没有模型记录。', currency);
    renderBreakdownTable($('us-component-table'), data ? data.components : null, '本期没有用途记录。', currency);
    $('us-model-note').textContent = data ? '按估算花费排序 · 最多 20 行' : '等待汇总';
    $('us-component-note').textContent = data ? '按估算花费排序' : '等待汇总';
  }
  function renderDashboard(d) {
    renderKpis(d);
    renderDailyChart(d);
    renderBreakdowns(d);
  }

  /* ---- 汇总 ---- */
  function renderSummary(d) {
    const host = $('us-buckets');
    host.replaceChildren();
    for (const [key, label] of BUCKETS) {
      const b = d.summary[key];
      const card = node('div', undefined, 'us-bucket');
      card.append(node('h4', label));
      card.append(kv('已知请求次数', node('b', fmtInt(b.requests) ?? '未知')));
      card.append(kv('记录条数', node('b', fmtInt(b.records) ?? '0')));
      card.append(kv('输入 token', numCell(b.input_tokens)));
      card.append(kv('输出 token', numCell(b.output_tokens)));
      card.append(kv('合计 token', numCell(b.total_tokens)));
      card.append(kv('缓存命中', numCell(b.cache_hit_tokens, '未上报')));
      card.append(kv('缓存未命中', numCell(b.cache_miss_tokens, '未上报')));
      const cost = node('div', undefined, 'us-cost');
      const costText = fmtCost(b.estimated_cost, b.currency);
      cost.append(node('span', '估算费用（' + (b.currency || d.currency || 'CNY') + '）'),
        costText === null ? node('b', d.pricing.configured ? '— 无可估算记录' : '— 未配置价格', 'us-unknown') : node('b', costText));
      card.append(cost);
      const flags = node('p', undefined, 'us-flags');
      const parts = [];
      if (!b.records) parts.push('本期没有记录。');
      if (b.tokens_partial) parts.push('含 ' + b.incomplete_records + ' 条未知、部分上报或进行中记录，token 为已知小计');
      if (b.unknown_request_records) parts.push(b.unknown_request_records + ' 条记录请求次数未知');
      if (b.unpriced_records) parts.push(b.unpriced_records + ' 条记录缺少完整用量、模型或匹配价格');
      if (b.partial_cost_records) parts.push(b.partial_cost_records + ' 条缓存明细缺失，按输入总价保守估算');
      if (b.cost_complete) parts.push('全部可计费记录均已定价');
      if (b.pending_records) parts.push('进行中 ' + b.pending_records + ' 条');
      if (b.failed_records) parts.push('失败 ' + b.failed_records + ' 条');
      flags.textContent = parts.join('；') || '本期记录用量与费用口径完整。';
      card.append(flags);
      host.append(card);
    }
    renderChart(d.summary);
    const cov = d.coverage;
    $('us-coverage-line').textContent =
      '统计起点：' + (cov.start || '暂无记录') + ' · 覆盖记录 ' + cov.records + ' 条 · 时区 ' + (d.timezone || 'Asia/Shanghai') +
      ' · 生成于 ' + (d.generated_at || '—') +
      (cov.unknown_usage_records ? ' · 未知用量 ' + cov.unknown_usage_records + ' 条' : '') +
      (cov.failed_requests ? ' · 失败请求 ' + cov.failed_requests + ' 次' : '') +
      (cov.pending_requests ? ' · 进行中请求 ' + cov.pending_requests + ' 次' : '');
    const notes = $('us-notes');
    notes.replaceChildren();
    for (const n of d.notes || []) notes.append(node('p', n, 'us-sub'));
    if (d.warnings?.length) for (const w of d.warnings) notes.append(node('p', '警告：' + (w.reason || w), 'us-sub'));
    notes.append(node('p', cov.note, 'us-sub'));
  }

  function renderChart(summary) {
    const host = $('us-chart');
    host.replaceChildren();
    const rows = [];
    let max = 0;
    for (const [key, label] of BUCKETS) {
      const b = summary[key];
      const input = b.input_tokens, output = b.output_tokens;
      const hit = b.cache_hit_tokens, miss = b.cache_miss_tokens;
      rows.push({ label, input, output, hit, miss, unknown: b.input_tokens === null && b.output_tokens === null });
      max = Math.max(max, (input ?? 0) + (output ?? 0), (hit ?? 0) + (miss ?? 0));
    }
    if (!max) { host.append(node('p', '暂无可绘制的 token 数据。', 'us-sub')); return; }
    const W = 720, rowH = 56, barH = 14, labelW = 48, barMax = W - labelW - 170;
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 ' + W + ' ' + (rows.length * rowH + 26));
    svg.style.width = '100%';
    svg.style.height = 'auto';
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', '各周期输入、输出与缓存 token 对比条形图');
    const scale = v => barMax * (max ? v / max : 0);
    const colors = { input: '#4b86a2', output: '#dd7741', hit: '#17776a', miss: '#b97d2f' };
    const text = (x, y, content, cls) => {
      const t = document.createElementNS('http://www.w3.org/2000/svg', 'text');
      t.setAttribute('x', x); t.setAttribute('y', y);
      t.setAttribute('font-size', '11'); t.setAttribute('fill', 'currentColor');
      if (cls) t.setAttribute('opacity', '0.65');
      t.textContent = content;
      return t;
    };
    const rightText = (y, content) => {
      const t = text(W, y, content, 'muted');
      t.setAttribute('text-anchor', 'end');
      return t;
    };
    rows.forEach((r, i) => {
      const y = i * rowH + 12;
      svg.append(text(0, y + 11, r.label));
      if (r.unknown) { svg.append(text(labelW + 4, y + 11, 'token 未知', 'muted')); return; }
      let x = labelW;
      for (const [key, value] of [['input', r.input], ['output', r.output]]) {
        if (value > 0) {
          const rect = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
          rect.setAttribute('x', x); rect.setAttribute('y', y);
          rect.setAttribute('width', Math.max(1.5, scale(value))); rect.setAttribute('height', barH);
          rect.setAttribute('rx', 2); rect.setAttribute('fill', colors[key]);
          svg.append(rect);
          x += scale(value);
        }
      }
      svg.append(rightText(y + 11, '入 ' + (fmtInt(r.input) ?? '未知') + ' · 出 ' + (fmtInt(r.output) ?? '未知')));
      const y2 = y + barH + 6;
      if (r.hit + r.miss > 0) {
        let x2 = labelW;
        for (const [key, value] of [['hit', r.hit], ['miss', r.miss]]) {
          if (value > 0) {
            const rect = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
            rect.setAttribute('x', x2); rect.setAttribute('y', y2);
            rect.setAttribute('width', Math.max(1.5, scale(value))); rect.setAttribute('height', 5);
            rect.setAttribute('rx', 1.5); rect.setAttribute('fill', colors[key]);
            svg.append(rect);
            x2 += scale(value);
          }
        }
        svg.append(rightText(y2 + 17, '缓存 中 ' + (fmtInt(r.hit) ?? '未上报') + ' · 未中 ' + (fmtInt(r.miss) ?? '未上报')));
      } else if (r.hit === null || r.miss === null) {
        svg.append(rightText(y2 + 17, '缓存未上报'));
      }
    });
    const legend = document.createElementNS('http://www.w3.org/2000/svg', 'g');
    const items = [['输入', colors.input], ['输出', colors.output], ['缓存命中', colors.hit], ['缓存未命中', colors.miss]];
    let lx = labelW;
    for (const [label, color] of items) {
      const rect = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
      rect.setAttribute('x', lx); rect.setAttribute('y', rows.length * rowH + 6);
      rect.setAttribute('width', 10); rect.setAttribute('height', 10); rect.setAttribute('rx', 2);
      rect.setAttribute('fill', color);
      legend.append(rect);
      const t = text(lx + 14, rows.length * rowH + 15, label, 'muted');
      legend.append(t);
      lx += 26 + label.length * 12;
    }
    svg.append(legend);
    host.append(svg);
  }

  /* ---- 覆盖范围 ---- */
  function renderCoverage(cov) {
    const host = $('us-coverage');
    host.replaceChildren();
    for (const c of cov.components || []) {
      const item = node('div', undefined, 'us-cover-item');
      item.append(node('strong', c.label || c.id));
      const badge = c.state === 'available' ? node('span', '已覆盖', 'us-badge us-badge-ok')
        : c.state === 'missing' ? node('span', '暂无数据', 'us-badge')
        : node('span', '读取失败', 'us-badge us-badge-warn');
      item.append(badge, node('p', (c.source || '') + (c.note ? ' · ' + c.note : '')));
      host.append(item);
    }
    for (const u of cov.unsupported || []) {
      const item = node('div', undefined, 'us-cover-item');
      item.append(node('strong', u.label || u.id));
      item.append(u.state === 'partial' ? node('span', '部分覆盖', 'us-badge us-badge-info') : node('span', '未覆盖', 'us-badge us-badge-warn'),
        node('p', u.reason || ''));
      host.append(item);
    }
  }

  /* ---- 请求明细 ---- */
  function filterParams() {
    const p = new URLSearchParams();
    const map = { component: 'us-f-component', model: 'us-f-model', api_config: 'us-f-api-config', source: 'us-f-source', status: 'us-f-status', usage_state: 'us-f-usage-state' };
    for (const [key, id] of Object.entries(map)) {
      const v = $(id).value.trim();
      if (v) p.set(key, v);
    }
    for (const [key, id] of [['start', 'us-f-start'], ['end', 'us-f-end']]) {
      const v = $(id).value;
      if (v) p.set(key, v);
    }
    p.set('limit', $('us-f-limit').value);
    p.set('offset', String(state.offset));
    return p;
  }

  async function loadRequests() {
    if (state.reqLoading) return;
    state.reqLoading = true;
    $('us-f-apply').disabled = true;
    $('us-f-reset').disabled = true;
    $('us-f-limit').disabled = true;
    $('us-prev').disabled = true;
    $('us-next').disabled = true;
    const tbody = $('us-tbody');
    const loadingTr = node('tr');
    const loadingTd = node('td', '正在加载…', 'us-wrap');
    loadingTd.colSpan = 13;
    loadingTr.append(loadingTd);
    tbody.replaceChildren(loadingTr);
    try {
      const d = await api('/usage/requests?' + filterParams());
      state.total = d.total;
      state.hasMore = d.has_more;
      state.offset = d.offset;
      tbody.replaceChildren();
      if (!d.items.length) {
        const tr = node('tr');
        const td = node('td', '没有符合筛选条件的记录。' + (state.total === 0 ? '（该账本范围内暂时没有请求记录，不是接口故障。）' : ''), 'us-wrap');
        td.colSpan = 13;
        tr.append(td);
        tbody.append(tr);
      }
      for (const item of d.items) {
        const tr = node('tr');
        tr.append(node('td', (item.at_iso || '时间未知').replace('T', ' ')));
        tr.append(node('td', COMPONENTS[item.component] || item.component || '—'));
        const modelTd = node('td', item.model || '未知', item.model ? '' : 'us-unknown');
        if (!item.model) modelTd.title = '历史记录没有保存模型信息，不会按当前配置猜测。';
        tr.append(modelTd);
        const cfgTd = node('td', item.api_config || '未知', item.api_config ? '' : 'us-unknown');
        if (!item.api_config) cfgTd.title = '历史记录没有保存 API 配置信息。';
        tr.append(cfgTd);
        const statusTd = node('td', undefined, 'us-wrap');
        statusTd.append(node('span', item.status || '—'));
        if (item.pending) statusTd.append(node('span', '进行中', 'us-badge us-badge-warn'));
        if (item.failed && !item.pending) statusTd.append(node('span', '失败', 'us-badge us-badge-warn'));
        if (item.error) statusTd.title = item.error;
        tr.append(statusTd);
        tr.append(node('td', fmtInt(item.requests) ?? '—'));
        const tok = v => node('td', v === null || v === undefined ? '未知' : fmtInt(v), v == null ? 'us-unknown' : '');
        tr.append(tok(item.input_tokens));
        tr.append(tok(item.output_tokens));
        tr.append(item.cache_hit_tokens === null || item.cache_hit_tokens === undefined ? node('td', '未上报', 'us-unknown') : node('td', fmtInt(item.cache_hit_tokens)));
        tr.append(item.cache_miss_tokens === null || item.cache_miss_tokens === undefined ? node('td', '未上报', 'us-unknown') : node('td', fmtInt(item.cache_miss_tokens)));
        tr.append(tok(item.total_tokens));
        const stateTd = node('td');
        const st = item.usage_state;
        stateTd.append(node('span', USAGE_STATES[st] || st || '—',
          'us-badge' + (st === 'confirmed' ? ' us-badge-ok' : st === 'pending' ? ' us-badge-warn' : st === 'partial' ? ' us-badge-info' : '')));
        tr.append(stateTd);
        const costTd = node('td');
        const cost = fmtCost(item.estimated_cost, item.currency);
        if (cost !== null) {
          costTd.append(node('span', cost));
          if (item.cache_basis === 'unsplit_conservative') costTd.append(node('span', '保守预留', 'us-badge us-badge-info'));
        } else if (st === 'unknown') costTd.append(node('span', '未知', 'us-unknown'));
        else if (st === 'none' || st === 'pending') costTd.append(node('span', '—'));
        else costTd.append(node('span', state.pricing?.revisions?.length ? '无匹配价格' : '未配置价格', 'us-unknown'));
        tr.append(costTd);
        tbody.append(tr);
      }
      const from = d.total ? d.offset + 1 : 0;
      const to = Math.min(d.offset + d.limit, d.total);
      $('us-page-info').textContent = '第 ' + from + '–' + to + ' 条 / 共 ' + d.total + ' 条';
      $('us-prev').disabled = d.offset <= 0;
      $('us-next').disabled = !d.has_more;
      $('us-requests-note').textContent = d.note || '';
    } catch (e) {
      tbody.replaceChildren();
      const tr = node('tr');
      const td = node('td', '明细加载失败：' + e.message, 'us-wrap');
      td.colSpan = 13;
      tr.append(td);
      tbody.append(tr);
      showBanner('error', '请求明细加载失败：' + e.message, true);
    } finally {
      state.reqLoading = false;
      $('us-f-apply').disabled = false;
      $('us-f-reset').disabled = false;
      $('us-f-limit').disabled = false;
    }
  }

  /* ---- 价格配置 ---- */
  function renderPricing(p) {
    const status = $('us-pricing-status');
    status.replaceChildren();
    if (p.error) {
      status.append(node('span', '价格配置无法读取，金额不会估算。', 'us-badge us-badge-warn'), document.createTextNode(' ' + p.error));
    } else if (p.revisions?.length) {
      status.append(node('span', '已配置 ' + p.revisions.length + ' 个历史价格 · 币种 ' + p.currency + (p.updated_at ? ' · 更新于 ' + p.updated_at : ''), ''));
    } else {
      status.append(node('span', '尚未配置价格；只统计 token，不估算金额。'));
    }
    if (p.note) status.append(node('p', p.note, 'us-sub'));
    const tbody = $('us-price-tbody');
    tbody.replaceChildren();
    if (!p.revisions?.length) {
      const tr = node('tr');
      const td = node('td', '暂无价格记录。', 'us-wrap');
      td.colSpan = 7;
      tr.append(td);
      tbody.append(tr);
    }
    for (const r of p.revisions || []) {
      const tr = node('tr');
      tr.append(node('td', (r.effective_from || '').replace('T', ' ')));
      tr.append(node('td', (r.models || []).join('、'), 'us-wrap'));
      tr.append(node('td', String(r.input_per_million)));
      tr.append(node('td', String(r.output_per_million)));
      tr.append(node('td', r.cache_hit_per_million === null || r.cache_hit_per_million === undefined ? '—' : String(r.cache_hit_per_million)));
      tr.append(node('td', r.cache_miss_per_million === null || r.cache_miss_per_million === undefined ? '—' : String(r.cache_miss_per_million)));
      tr.append(node('td', r.note || '', 'us-wrap'));
      tbody.append(tr);
    }
    const currencyInput = $('us-p-currency');
    const locked = Boolean(p.revisions?.length);
    currencyInput.disabled = locked;
    if (locked || !state.pricingDirty) currencyInput.value = p.currency || 'CNY';
    currencyInput.title = locked ? '已有历史价格，不能更换币种，避免历史金额口径混用。' : '';
  }

  async function savePricing(event) {
    event.preventDefault();
    const btn = $('us-p-save');
    if (btn.disabled) return;
    const status = $('us-p-status');
    const optNumber = id => $(id).value === '' ? null : Number($(id).value);
    const hit = optNumber('us-p-cache-hit'), miss = optNumber('us-p-cache-miss');
    if ((hit === null) !== (miss === null)) {
      status.className = 'us-status us-status-failed';
      status.textContent = '缓存命中价与未命中价需要同时填写或同时留空。';
      return;
    }
    const body = {
      currency: $('us-p-currency').value.trim().toUpperCase(),
      models: $('us-p-models').value.split(',').map(s => s.trim()).filter(Boolean),
      input_per_million: Number($('us-p-input').value),
      output_per_million: Number($('us-p-output').value),
      note: $('us-p-note').value.trim(),
    };
    if ($('us-p-effective').value) body.effective_from = $('us-p-effective').value;
    if (hit !== null) { body.cache_hit_per_million = hit; body.cache_miss_per_million = miss; }
    btn.disabled = true;
    status.className = 'us-status';
    status.textContent = '正在保存…';
    try {
      const r = await api('/usage/pricing', 'PUT', body);
      status.className = 'us-status us-status-ok';
      status.textContent = '已追加价格（当前共 ' + r.revisions + ' 个历史价格）。正在刷新统计…';
      $('us-p-note').value = '';
      await loadAll(true);
      status.textContent = '已追加价格并刷新统计；历史记录按发生时间匹配当时生效的价格。';
    } catch (e) {
      status.className = 'us-status us-status-failed';
      status.textContent = '保存失败：' + e.message;
    } finally {
      btn.disabled = false;
    }
  }

  /* ---- 整体加载 ---- */
  async function loadAll(silent) {
    if (state.loading) return;
    state.loading = true;
    $('us-refresh').disabled = true;
    if (!silent) hideBanner();
    $('us-kpis').replaceChildren(node('p', '正在加载用量汇总…', 'us-loading'));
    $('us-daily-chart').replaceChildren(node('p', '正在加载每日数据…', 'us-loading'));
    $('us-model-table').replaceChildren(node('p', '正在加载…', 'us-loading'));
    $('us-component-table').replaceChildren(node('p', '正在加载…', 'us-loading'));
    $('us-buckets').replaceChildren(node('p', '正在加载用量汇总…', 'us-loading'));
    try {
      const [summary, pricing] = await Promise.allSettled([api('/usage/summary'), api('/usage/pricing')]);
      if (summary.status === 'fulfilled') {
        state.summary = summary.value;
        if (!state.metricTouched && summary.value.pricing && summary.value.pricing.configured === false) {
          state.metric = 'tokens';
          $('us-metric-cost').setAttribute('aria-pressed', 'false');
          $('us-metric-tokens').setAttribute('aria-pressed', 'true');
        }
        renderDashboard(summary.value);
        renderSummary(summary.value);
        renderCoverage(summary.value.coverage);
      } else {
        state.summary = null;
        const message = '用量汇总未知：' + summary.reason.message;
        $('us-kpis').replaceChildren(node('p', message, 'us-empty'));
        $('us-daily-chart').replaceChildren(node('p', '每日数据当前无法读取。', 'us-empty'));
        $('us-model-table').replaceChildren(node('p', '分项聚合当前无法读取。', 'us-empty'));
        $('us-component-table').replaceChildren(node('p', '分项聚合当前无法读取。', 'us-empty'));
        $('us-buckets').textContent = message;
        $('us-chart').replaceChildren(); $('us-coverage').replaceChildren();
        $('us-coverage-line').textContent = '统计当前无法读取。';
      }
      if (pricing.status === 'fulfilled') { state.pricing = pricing.value; renderPricing(pricing.value); }
      else { state.pricing = null; renderPricing({error:pricing.reason.message}); }
      if (summary.status === 'rejected' || pricing.status === 'rejected') showBanner('error', '部分统计不可用；其余可用数据及输入已保留。', true);
    } catch (e) {
      const message = '无法连接管理接口：' + e.message + '。请确认 Tulpa 管理页后端已启动（/api/admin/*），然后点击“刷新”。';
      $('us-kpis').replaceChildren(node('p', message, 'us-empty'));
      $('us-daily-chart').replaceChildren(node('p', '每日数据当前无法读取。', 'us-empty'));
      $('us-model-table').replaceChildren(node('p', '分项聚合当前无法读取。', 'us-empty'));
      $('us-component-table').replaceChildren(node('p', '分项聚合当前无法读取。', 'us-empty'));
      $('us-buckets').replaceChildren(node('p', message, 'us-empty'));
      $('us-chart').replaceChildren();
      $('us-coverage').replaceChildren();
      $('us-coverage-line').textContent = '统计当前无法读取。';
      showBanner('error', '用量汇总加载失败：' + e.message, true);
    } finally {
      state.loading = false;
      $('us-refresh').disabled = false;
    }
    await loadRequests();
  }

  nav.addEventListener('click', () => window.TulpaAdminHome?.navigate('usage'));
  $('us-refresh').onclick = () => { loadAll(); loadBudget(); loadProvider(true); };
  $('us-close').onclick = () => window.TulpaAdminHome?.navigate('body');
  $('us-metric-cost').onclick = () => setMetric('cost');
  $('us-metric-tokens').onclick = () => setMetric('tokens');
  $('us-f-apply').onclick = () => { state.offset = 0; loadRequests(); };
  $('us-f-reset').onclick = () => {
    for (const id of ['us-f-component', 'us-f-model', 'us-f-api-config', 'us-f-source', 'us-f-status', 'us-f-usage-state', 'us-f-start', 'us-f-end']) $(id).value = '';
    state.offset = 0;
    loadRequests();
  };
  $('us-prev').onclick = () => { state.offset = Math.max(0, state.offset - Number($('us-f-limit').value)); loadRequests(); };
  $('us-next').onclick = () => { if (state.hasMore) { state.offset += Number($('us-f-limit').value); loadRequests(); } };
  $('us-f-limit').onchange = () => { state.offset = 0; loadRequests(); };
  $('us-price-form').addEventListener('submit', savePricing);
  $('us-price-form').addEventListener('input', () => { state.pricingDirty = true; });
  /* P2 budget editor: one mounted component, no independent polling. */
  const budgetBox = node('section', null, 'p2-budget us-card us-budget');
  budgetBox.innerHTML = `<div class="us-card-head"><div><h3>快速调整与加餐</h3><p class="us-card-sub">点选常用档位或直接输入数字 · 保存立即生效</p></div></div>
    <div class="us-budget-block">
      <form id="p2-policy-form">
        <div class="us-label-row">
          <label for="p2-daily">每日消费上限（Tokens，0 = 不限制）</label>
          <span class="us-unit-hint" id="p2-daily-hint"></span>
        </div>
        <div class="us-chips" role="group" aria-label="每日上限常用档位">
          <button type="button" class="us-chip" data-policy-preset="100000">10 万</button>
          <button type="button" class="us-chip" data-policy-preset="500000">50 万</button>
          <button type="button" class="us-chip" data-policy-preset="2000000">200 万</button>
          <button type="button" class="us-chip" data-policy-preset="0">不限额</button>
        </div>
        <div class="us-input-row"><input id="p2-daily" type="number" min="0" max="1000000000000" step="1" required><button id="p2-policy-save" class="primary-button" disabled>保存限额</button></div>
        <button id="p2-policy-adopt" type="button" class="quiet-button" hidden>采用服务器修订，保留输入</button>
      </form>
      <p id="p2-policy-status" class="us-status" role="status"></p>
    </div>
    <div class="us-budget-block">
      <form id="p2-topup-form">
        <div class="us-label-row">
          <label for="p2-amount">今日临时加餐（仅今天有效）</label>
          <span class="us-unit-hint" id="p2-amount-hint"></span>
        </div>
        <div class="us-chips" role="group" aria-label="临时加餐常用档位">
          <button type="button" class="us-chip" data-topup-preset="50000">+5 万</button>
          <button type="button" class="us-chip" data-topup-preset="200000">+20 万</button>
          <button type="button" class="us-chip" data-topup-preset="500000">+50 万</button>
        </div>
        <div class="us-input-row"><input id="p2-amount" type="number" min="1" max="1000000000" step="1" placeholder="输入要追加的 Token 数" required><button id="p2-topup-save" class="primary-button" disabled>确认追加</button></div>
      </form>
      <output id="p2-topup-preview" class="us-budget-preview">选择或填写数量后可预览今日生效额度。</output>
      <p id="p2-topup-status" class="us-status" role="status"></p>
      <button type="button" id="p2-topup-reconcile" class="quiet-button" hidden>查询状态并确认同一追加请求</button>
    </div>
    <details class="us-subfold">
      <summary>高级保护：每小时防刷上限</summary>
      <div class="us-budget-block us-subfold-body">
        <form id="p2-hourly-form">
          <label for="p2-hourly">控制器每小时 Token 安全上限（10,000–1,000,000）</label>
          <div class="us-input-row"><input id="p2-hourly" type="number" min="10000" max="1000000" step="1" required><button id="p2-hourly-save" class="primary-button" disabled>保存上限</button></div>
        </form>
        <p id="p2-hourly-status" class="us-status" role="status">每小时上限读取中…</p>
        <p class="us-budget-foot">说明：保存限额不会自动开启回复、不会解除暂停/急停，也不清空记忆；达到上限仅拦截纳管调用，QQ 连接保持在线。</p>
      </div>
    </details>`;
  $('us-hero-grid').append(budgetBox);

  /* P3 supplier account: a read-only external reading next to, never inside,
     the local token budget. Refresh is explicit; the card has no timer. */
  const providerBox = node('section', null, 'us-card us-provider');
  providerBox.id = 'us-provider';
  providerBox.innerHTML = `<div class="us-card-head"><div><h3>供应商账户余额</h3><p class="us-card-sub" id="us-provider-subtitle">外部接口读数 · 与本地 Token 限额分开计算</p></div>
    <button type="button" id="us-provider-refresh" class="quiet-button">刷新余额</button></div>
    <div class="us-provider-warn" id="us-provider-warn" hidden></div>
    <div class="us-provider-grid">
      <div class="us-provider-cell"><span class="us-provider-label">账户余额</span><b id="us-provider-total" class="us-provider-total">—</b><span id="us-provider-split" class="us-sub"></span></div>
      <div class="us-provider-cell"><span class="us-provider-label">今日已观测消耗</span><b id="us-provider-today">—</b><span id="us-provider-today-sub" class="us-sub"></span></div>
      <div class="us-provider-cell"><span class="us-provider-label">未计入用量的变动</span><b id="us-provider-adjust">—</b><span id="us-provider-adjust-sub" class="us-sub"></span></div>
      <div class="us-provider-cell"><span class="us-provider-label">最近采样</span><b id="us-provider-sampled">—</b><span id="us-provider-source" class="us-sub"></span></div>
    </div>
    <p class="us-sub us-provider-note" id="us-provider-note"></p>
    <div class="us-provider-controls">
      <form id="us-provider-threshold-form" class="us-provider-inline">
        <label for="us-provider-threshold">低余额提醒阈值（与余额同币种；0 表示关闭）</label>
        <div class="us-input-row"><input id="us-provider-threshold" type="number" min="0" max="10000000" step="any" required><button type="submit" class="quiet-button" id="us-provider-threshold-save">保存阈值</button></div>
      </form>
      <form id="us-provider-calibrate-form" class="us-provider-inline" hidden>
        <label for="us-provider-amount">按供应商用量页今天的消费金额校准（只改“今日已用”，不动余额基准）</label>
        <div class="us-input-row"><input id="us-provider-amount" type="number" min="0" max="10000000" step="any" required><button type="submit" class="primary-button">确认校准</button><button type="button" id="us-provider-calibrate-cancel" class="quiet-button">取消</button></div>
      </form>
      <button type="button" id="us-provider-calibrate-toggle" class="quiet-button">校准今日已用…</button>
      <p class="us-status" id="us-provider-status" role="status"></p>
    </div>`;
  $('us-overview').after(providerBox);
  let provider = null, providerBusy = false, providerAutoTried = false;
  const providerCurrency = () => provider?.balance?.currency || '';
  const providerMoney = value => money(value, providerCurrency());
  function renderProvider(p) {
    provider = p;
    const balance = p.balance || null;
    const today = p.today || {};
    const warn = $('us-provider-warn');
    warn.hidden = true;
    const compact = !p.configured || !p.supported;
    providerBox.dataset.compact = compact ? 'true' : 'false';
    if (!p.configured) {
      $('us-provider-subtitle').textContent = '未配置 API Key · 配置后可在此直接查看平台余额';
      $('us-provider-total').textContent = '未配置 API Key';
      $('us-provider-split').textContent = '';
      $('us-provider-today').textContent = '—';
      $('us-provider-today-sub').textContent = '配置 Key 后才会采样';
      $('us-provider-adjust').textContent = '—';
      $('us-provider-adjust-sub').textContent = '';
      $('us-provider-sampled').textContent = '—';
      $('us-provider-source').textContent = p.provider_label || '';
      $('us-provider-note').textContent = 'Fabula 使用本机 .env 中的 API Key 在服务端查询余额；Key 不会返回到页面。';
      $('us-provider-threshold').value = p.low_threshold ?? '';
    } else if (!p.supported) {
      $('us-provider-subtitle').textContent = (p.provider_label ? p.provider_label + ' · ' : '') + '当前模型接口暂不支持自动查询余额（不影响本地每日限额）';
      $('us-provider-total').textContent = '该服务不提供余额接口';
      $('us-provider-split').textContent = '';
      $('us-provider-today').textContent = '—';
      $('us-provider-today-sub').textContent = '';
      $('us-provider-adjust').textContent = '—';
      $('us-provider-adjust-sub').textContent = '';
      $('us-provider-sampled').textContent = '—';
      $('us-provider-source').textContent = '';
      $('us-provider-note').textContent = '目前仅支持 DeepSeek（api.deepseek.com）与 OpenRouter（openrouter.ai）自动余额查询；其他平台请在其官网控制台查看余额。';
      $('us-provider-threshold').value = p.low_threshold ?? '';
    } else {
      $('us-provider-subtitle').textContent = '外部接口读数 · 与本地 Token 限额分开计算';
      $('us-provider-total').textContent = balance ? (providerMoney(balance.total) || '—') : '— 尚未采样';
      const parts = [];
      if (balance && balance.granted !== null && balance.granted !== undefined) parts.push('赠送 ' + providerMoney(balance.granted));
      if (balance && balance.topped_up !== null && balance.topped_up !== undefined) parts.push('充值 ' + providerMoney(balance.topped_up));
      $('us-provider-split').textContent = parts.length ? parts.join(' · ') : (p.provider === 'openrouter' ? '总额度 − 已用' : '');
      $('us-provider-today').textContent = today.spent === null || today.spent === undefined ? '—' : (providerMoney(today.spent) || '—');
      $('us-provider-today-sub').textContent = today.spent === null || today.spent === undefined ? '今天尚未采样' : '按余额下降采样，不是 token 账本';
      const adjusted = today.adjusted;
      $('us-provider-adjust').textContent = adjusted === null || adjusted === undefined ? '—' : (providerMoney(adjusted) || '—');
      $('us-provider-adjust-sub').textContent = today.reason ? today.reason + (today.adjusted_at ? ' · ' + new Date(today.adjusted_at).toLocaleString('zh-CN') : '') : (adjusted ? '' : '无异常变动');
      $('us-provider-sampled').textContent = p.last_sample_at ? new Date(p.last_sample_at).toLocaleString('zh-CN') : '—';
      $('us-provider-source').textContent = (p.provider_label || '供应商') + (p.age_seconds === null || p.age_seconds === undefined ? '' : ' · ' + Math.round(p.age_seconds) + ' 秒前');
      $('us-provider-threshold').value = p.low_threshold ?? '';
      $('us-provider-note').textContent = '打开本页且读数超过 60 秒时会自动查询一次，也可手动刷新。今日已用按余额差值采样：跨日未观测的余额下降单列为未归属变动，赠送额度到期和异常跳变不计入用量，币种变化会重置今日采样；请以供应商用量页为准。余额不是 token 限额的一部分，也不会自动阻断模型调用。';
      if (p.low) {
        warn.hidden = false;
        warn.textContent = '余额偏低：' + (providerMoney(balance?.total) || '未知') + '（提醒阈值 ' + (providerMoney(p.low_threshold) || '未知') + '）。仅提示，不阻断模型调用；请及时充值或在供应商后台核对。';
      } else if (p.stale && balance) {
        warn.hidden = false;
        warn.textContent = '余额读数已超过 ' + p.ttl_seconds + ' 秒未刷新，点击“刷新余额”获取最新值。';
      }
    }
    $('us-provider-refresh').disabled = providerBusy || !p.configured || !p.supported;
    $('us-provider-threshold').disabled = !p.configured || !p.supported;
    $('us-provider-threshold-save').disabled = !p.configured || !p.supported;
    $('us-provider-calibrate-toggle').disabled = !p.configured || !p.supported;
  }
  async function loadProvider(force) {
    if (providerBusy) return;
    providerBusy = true;
    $('us-provider-refresh').disabled = true;
    $('us-provider-status').className = 'us-status';
    $('us-provider-status').textContent = force ? '正在刷新余额…' : '正在读取余额状态…';
    try {
      const p = force ? await api('/usage/provider-account/refresh', 'POST', {}) : await api('/usage/provider-account');
      renderProvider(p);
      if (p.error) {
        $('us-provider-status').className = 'us-status us-status-failed';
        $('us-provider-status').textContent = '余额查询失败：' + p.error + '；已保留上次成功读数。';
      } else if (p.throttled) {
        $('us-provider-status').textContent = '刷新过于频繁，已保留当前读数。';
      } else if (force) {
        $('us-provider-status').textContent = '余额已刷新。';
      }
      if (!force && p.should_refresh && !providerAutoTried) {
        providerAutoTried = true;
        providerBusy = false;
        await loadProvider(true);
        return;
      }
    } catch (e) {
      $('us-provider-status').className = 'us-status us-status-failed';
      $('us-provider-status').textContent = '余额状态读取失败：' + e.message + '；未把失败读数当作零。';
    } finally {
      providerBusy = false;
      $('us-provider-refresh').disabled = !provider || !provider.configured || !provider.supported;
    }
  }
  $('us-provider-refresh').onclick = () => loadProvider(true);
  $('us-provider-calibrate-toggle').onclick = () => {
    const form = $('us-provider-calibrate-form');
    form.hidden = !form.hidden;
    if (!form.hidden) {
      const value = provider?.today?.spent;
      $('us-provider-amount').value = value === null || value === undefined ? '' : value;
      $('us-provider-amount').focus();
    }
  };
  $('us-provider-calibrate-cancel').onclick = () => { $('us-provider-calibrate-form').hidden = true; };
  $('us-provider-threshold-form').onsubmit = async event => {
    event.preventDefault();
    if (providerBusy) return;
    const threshold = Number($('us-provider-threshold').value);
    if (!Number.isFinite(threshold) || threshold < 0) {
      $('us-provider-status').className = 'us-status us-status-failed';
      $('us-provider-status').textContent = '阈值必须是 0 到 10,000,000 之间的数字。';
      return;
    }
    providerBusy = true;
    $('us-provider-status').className = 'us-status';
    $('us-provider-status').textContent = '正在保存阈值…';
    try {
      const p = await api('/usage/provider-account/threshold', 'PUT', {threshold});
      renderProvider(p);
      $('us-provider-status').className = 'us-status us-status-ok';
      $('us-provider-status').textContent = p.low_threshold ? '低余额提醒阈值已保存为 ' + (providerMoney(p.low_threshold) || p.low_threshold) + '。' : '低余额提醒已关闭。';
      changed();
    } catch (e) {
      $('us-provider-status').className = 'us-status us-status-failed';
      $('us-provider-status').textContent = '阈值保存失败：' + e.message;
    } finally { providerBusy = false; }
  };
  $('us-provider-calibrate-form').onsubmit = async event => {
    event.preventDefault();
    if (providerBusy) return;
    const amount = Number($('us-provider-amount').value);
    if (!Number.isFinite(amount) || amount < 0) {
      $('us-provider-status').className = 'us-status us-status-failed';
      $('us-provider-status').textContent = '校准金额必须是 0 到 10,000,000 之间的数字。';
      return;
    }
    if (!confirm('把“今日已用”校准为 ' + (providerMoney(amount) || amount) + '？只改今日值，不动余额基准和本地 Token 账本。')) return;
    providerBusy = true;
    $('us-provider-status').className = 'us-status';
    $('us-provider-status').textContent = '正在校准…';
    try {
      const p = await api('/usage/provider-account/calibration', 'PUT', {amount});
      renderProvider(p);
      $('us-provider-calibrate-form').hidden = true;
      $('us-provider-status').className = 'us-status us-status-ok';
      $('us-provider-status').textContent = '已校准：' + (providerMoney(p.calibrated?.was) || p.calibrated?.was) + ' → ' + (providerMoney(p.calibrated?.now) || p.calibrated?.now) + '。';
      changed();
    } catch (e) {
      $('us-provider-status').className = 'us-status us-status-failed';
      $('us-provider-status').textContent = '校准失败：' + e.message;
    } finally { providerBusy = false; }
  };

  let budget = null, editRevision = null, dirty = false, policyBusy = false, topupBusy = false, budgetLoading = null, active = false;
  let hourlyBusy = false, hourlyLoaded = false;
  let pending = null, storageBroken = false, pendingLoaded = false, pendingInit = null, cookieName = null;
  const cookieValue = () => document.cookie.split('; ').find(s => s.startsWith(cookieName + '='))?.slice(cookieName.length + 1);
  function persistPending(value) {
    const encoded = value ? encodeURIComponent(JSON.stringify(value)) : '';
    document.cookie = cookieName + '=' + encoded + '; Path=/; SameSite=Strict; Max-Age=' + (value ? 31536000 : 0);
    if ((cookieValue() || '') !== encoded) throw new Error('待确认标识无法持久保存');
  }
  async function initializePending() {
    if (pendingInit) return pendingInit;
    pendingInit = (async () => {
      try {
        const r = await fetch('/api/desktop/status', {cache:'no-store',signal:AbortSignal.timeout(30000)});
        const info = await r.json();
        if (!r.ok || typeof info.storage !== 'string' || !info.storage) throw new Error('安装目录未知');
        const digest = await crypto.subtle.digest('SHA-256',new TextEncoder().encode(info.storage.toLowerCase()));
        cookieName = 'tulpa_p2_pending_' + Array.from(new Uint8Array(digest)).map(n=>n.toString(16).padStart(2,'0')).join('').slice(0,24);
        // Cookies are host scoped, so this non-credential intent survives the native
        // server's random port. Installation digest prevents cross-copy mixing.
        const saved = cookieValue();
        pending = saved ? JSON.parse(decodeURIComponent(saved)) : null;
        if (pending && (!pending.windowStart || !Number.isSafeInteger(pending.body?.amount_tokens) || typeof pending.body?.idempotency_key !== 'string')) throw new Error('待确认记录格式不正确');
      } catch (_) { storageBroken = true; }
      finally { pendingLoaded = true; pendingUI(); }
    })();
    return pendingInit;
  }
  const valueText = v => v === null || v === undefined ? '未知' : Number(v).toLocaleString('zh-CN');
  const changed = () => window.dispatchEvent(new Event('tulpa-maintenance-changed'));
  function pendingUI() {
    $('p2-amount').disabled = !!pending || topupBusy;
    $('p2-topup-save').disabled = !!pending || topupBusy || !budget || storageBroken || !pendingLoaded;
    $('p2-topup-reconcile').hidden = !pending;
    $('p2-topup-reconcile').disabled = topupBusy;
    $('p2-policy-save').disabled = !budget || policyBusy || !!pending || !pendingLoaded;
    $('p2-hourly-save').disabled = !hourlyLoaded || hourlyBusy;
    $('p2-hourly').disabled = hourlyBusy;
    if (pending) {
      $('p2-amount').value = pending.body.amount_tokens;
      $('p2-topup-status').textContent = '待确认：同一追加请求已保留。先查询当前预算，再使用原标识确认结果；不能新建重复追加。';
    }
    if (storageBroken) $('p2-topup-status').textContent = '本机待确认记录无法保存或读取，追加已禁用，避免超时后重复记账。';
  }
  function preview() {
    const n = Number($('p2-amount').value), limit = budget?.topups?.effective_daily_tokens;
    $('p2-topup-preview').textContent = !Number.isSafeInteger(n) || n < 1 || n > 1000000000 ? '填写 1–1,000,000,000 的整数 Tokens。' :
      '本次增加 ' + valueText(n) + ' Tokens；' + (limit === null ? '当前未设每日限额，追加仍记账，不将其变成限额。' : limit === undefined ? '当前额度未知，先重新读取。' : '当日有效额度 ' + valueText(limit) + ' → ' + valueText(limit + n) + ' Tokens。') + ' 已用量不清零；窗口 ' + (budget?.window?.end || '未知') + ' 结束后不续加。';
  }
  async function loadHourly() {
    try {
      const h = await api('/usage/hourly-limit');
      hourlyLoaded = true;
      $('p2-hourly').value = Number.isSafeInteger(h.tokens_per_hour) ? h.tokens_per_hour : '';
      $('p2-hourly-status').textContent = '当前生效 ' + valueText(h.tokens_per_hour) + ' Tokens/小时' + (h.controller_running ? '' : '；控制器未运行') + '。' + (h.note || '');
    } catch (e) {
      hourlyLoaded = false;
      $('p2-hourly-status').textContent = '每小时上限暂时无法读取：' + e.message + '。不影响每日策略。';
    }
    pendingUI();
  }
  function unitHint(raw) {
    if (raw === '' || raw === null || raw === undefined) return '';
    const n = Number(raw);
    if (!Number.isFinite(n) || n < 0) return '';
    if (n === 0) return '不限制';
    return '≈ ' + (fmtCompact(n) || valueText(n)) + ' Tokens';
  }
  function syncPresetChips() {
    const dailyVal = String($('p2-daily').value ?? '').trim();
    budgetBox.querySelectorAll('[data-policy-preset]').forEach(btn => {
      btn.classList.toggle('is-active', dailyVal !== '' && btn.dataset.policyPreset === dailyVal);
    });
    const topupVal = String($('p2-amount').value ?? '').trim();
    budgetBox.querySelectorAll('[data-topup-preset]').forEach(btn => {
      btn.classList.toggle('is-active', topupVal !== '' && btn.dataset.topupPreset === topupVal);
    });
    const dailyHint = $('p2-daily-hint');
    if (dailyHint) dailyHint.textContent = unitHint($('p2-daily').value);
    const amountHint = $('p2-amount-hint');
    if (amountHint) amountHint.textContent = unitHint($('p2-amount').value);
  }
  function renderBudgetHero(b, errMsg) {
    const badge = $('us-budget-badge');
    const big = $('us-budget-remaining-big');
    const sub = $('us-budget-remaining-sub');
    const bar = $('us-budget-bar');
    const pb = $('us-budget-progressbar');
    const pLeft = $('us-progress-left');
    const pRight = $('us-progress-right');
    const bUsed = $('us-b-used');
    const bLimit = $('us-b-limit');
    const bPending = $('us-b-pending');
    const win = $('us-budget-window');
    if (!b) {
      badge.textContent = '读取失败'; badge.dataset.tone = 'unknown';
      big.textContent = '未知';
      sub.textContent = errMsg ? '无法读取：' + errMsg : '暂无法获取今日预算，未把失败当作零。';
      bar.style.width = '0%'; bar.dataset.tone = 'unknown'; pb.setAttribute('aria-valuenow', '0');
      pLeft.textContent = '已用 未知'; pRight.textContent = '上限 未知';
      bUsed.textContent = '未知'; bLimit.textContent = '未知'; bPending.textContent = '未知';
      return;
    }
    const u = b.usage || {}, t = b.topups || {};
    const unlimited = t.effective_daily_tokens === null && b.policy?.daily_tokens === 0;
    const actual = Number(u.actual_tokens ?? 0), est = Number(u.estimated_tokens ?? 0);
    const usedKnown = (u.actual_tokens !== null && u.actual_tokens !== undefined) || (u.estimated_tokens !== null && u.estimated_tokens !== undefined);
    const usedTotal = actual + est;
    const reserved = Number(u.reserved_tokens ?? 0), pend = Number(u.pending_tokens ?? 0);
    const inFlight = reserved + pend;
    const limitVal = t.effective_daily_tokens;
    const remVal = b.remaining_tokens;
    if (b.window?.end) win.textContent = '本周期截止 ' + b.window.end + (b.policy?.timezone ? '（' + b.policy.timezone + '）' : '');
    bUsed.textContent = usedKnown ? (fmtCompact(usedTotal) || valueText(usedTotal)) : '未知';
    bLimit.textContent = unlimited ? '不限额' : (limitVal === null || limitVal === undefined ? '未知' : (fmtCompact(limitVal) || valueText(limitVal)));
    bPending.textContent = (u.unknown_tokens && Number(u.unknown_tokens) > 0)
      ? ('预留 ' + (fmtCompact(inFlight) || '0') + ' · 未知 ' + fmtCompact(u.unknown_tokens))
      : (fmtCompact(inFlight) || '0');
    if (unlimited) {
      badge.textContent = '不限额'; badge.dataset.tone = 'unlimited';
      big.textContent = '不限额';
      sub.textContent = '今日已用 ' + (usedKnown ? (fmtCompact(usedTotal) || valueText(usedTotal)) + ' Tokens' : '未知') + (t.tokens ? '（含临时加餐 ' + fmtCompact(t.tokens) + '）' : '');
      bar.style.width = '100%'; bar.dataset.tone = 'unlimited'; pb.setAttribute('aria-valuenow', '100');
      pLeft.textContent = '已用 ' + bUsed.textContent;
      pRight.textContent = '每日上限：不限制';
      return;
    }
    if (limitVal === null || limitVal === undefined || limitVal <= 0) {
      badge.textContent = '状态未知'; badge.dataset.tone = 'unknown';
      big.textContent = remVal === null || remVal === undefined ? '未知' : (fmtCompact(remVal) || valueText(remVal));
      sub.textContent = '未能确认今日有效额度上限。';
      bar.style.width = '0%'; bar.dataset.tone = 'unknown'; pb.setAttribute('aria-valuenow', '0');
      pLeft.textContent = '已用 ' + bUsed.textContent;
      pRight.textContent = '上限 未知';
      return;
    }
    const remNum = remVal === null || remVal === undefined ? null : Number(remVal);
    const pctUsed = Math.max(0, Math.min(100, Math.round((usedTotal + inFlight) / Number(limitVal) * 100)));
    const tone = remNum !== null && remNum <= 0 ? 'danger' : pctUsed >= 80 ? 'warn' : 'ok';
    badge.textContent = tone === 'danger' ? '已达上限' : tone === 'warn' ? '即将用完' : '额度充足';
    badge.dataset.tone = tone;
    big.textContent = remNum === null ? '未知' : (fmtCompact(remNum) || valueText(remNum));
    sub.textContent = '今日有效上限 ' + (fmtCompact(limitVal) || valueText(limitVal)) + ' Tokens' + (t.tokens ? '（含今日加餐 +' + (fmtCompact(t.tokens) || valueText(t.tokens)) + '）' : '');
    bar.style.width = pctUsed + '%'; bar.dataset.tone = tone; pb.setAttribute('aria-valuenow', String(pctUsed));
    pLeft.textContent = '已用 ' + pctUsed + '%（' + bUsed.textContent + '）';
    pRight.textContent = '上限 ' + bLimit.textContent;
  }
  async function loadBudget() {
    if (budgetLoading) return budgetLoading;
    budgetLoading = (async () => {
      try {
        budget = await api('/usage/budget');
        const u = budget.usage || {}, t = budget.topups || {};
        $('p2-budget-facts').textContent = '今日实报 ' + valueText(u.actual_tokens) + ' · 估算 ' + valueText(u.estimated_tokens) + ' · 预留 ' + valueText(u.reserved_tokens) + ' · 待结算 ' + valueText(u.pending_tokens) + ' · 未知用量 ' + valueText(u.unknown_tokens) + ' Tokens\n' +
          '每日策略 ' + valueText(budget.policy?.daily_tokens) + ' · 当日追加 ' + valueText(t.tokens) + ' · 有效额度 ' + (t.effective_daily_tokens === null && budget.policy?.daily_tokens === 0 ? '未设限额' : valueText(t.effective_daily_tokens)) + ' · 剩余 ' + valueText(budget.remaining_tokens) + ' Tokens\n' + (budget.notes || []).join(' ');
        if (!dirty && !policyBusy) { $('p2-daily').value = budget.policy?.daily_tokens ?? ''; editRevision = budget.policy?.revision ?? null; }
        if (dirty && editRevision !== budget.policy?.revision) {
          $('p2-policy-status').textContent = '服务器修订已变化，当前每日策略 ' + valueText(budget.policy?.daily_tokens) + ' Tokens（修订 ' + budget.policy?.revision + '）。输入已保留，请核对后采用服务器修订再保存。';
          $('p2-policy-adopt').hidden = false;
        }
        renderBudgetHero(budget);
        syncPresetChips();
        preview(); pendingUI(); loadHourly(); return true;
      } catch (e) {
        budget = null; $('p2-budget-facts').textContent = '预算不可用／未知：' + e.message + '。保留输入，禁止把失败读数当作零。';
        renderBudgetHero(null, e.message);
        pendingUI(); return false;
      }
    })();
    try { return await budgetLoading; } finally { budgetLoading = null; }
  }
  $('p2-daily').oninput = () => { dirty = true; syncPresetChips(); };
  $('p2-amount').oninput = () => { syncPresetChips(); preview(); };
  budgetBox.querySelectorAll('[data-policy-preset]').forEach(btn => {
    btn.onclick = () => {
      $('p2-daily').value = btn.dataset.policyPreset;
      dirty = true;
      syncPresetChips();
    };
  });
  budgetBox.querySelectorAll('[data-topup-preset]').forEach(btn => {
    btn.onclick = () => {
      if ($('p2-amount').disabled) return;
      $('p2-amount').value = btn.dataset.topupPreset;
      syncPresetChips();
      preview();
    };
  });
  $('p2-policy-adopt').onclick = () => {
    if (!budget) return;
    editRevision = budget.policy.revision; $('p2-policy-adopt').hidden = true;
    $('p2-policy-status').textContent = '已采用修订 ' + editRevision + '，输入未变；再次点击保存才会提交。';
  };
  $('p2-policy-form').onsubmit = async event => {
    event.preventDefault(); if (policyBusy || !budget || pending) return;
    const n = Number($('p2-daily').value);
    if ($('p2-daily').value === '' || !Number.isSafeInteger(n) || n < 0 || n > 1000000000000 || !editRevision) return;
    if (editRevision !== budget.policy?.revision) { $('p2-policy-status').textContent = '先核对并采用当前服务器修订。'; return; }
    policyBusy = true; pendingUI(); $('p2-policy-status').textContent = '保存中…';
    try {
      await api('/usage/budget/policy', 'PUT', {daily_tokens:n,expected_revision:editRevision,timezone:budget.policy.timezone,auto_topup:false});
      dirty = false; policyBusy = false;
      const ok = await loadBudget(); changed();
      $('p2-policy-status').textContent = ok ? '策略已保存并回读：' + valueText(budget.policy.daily_tokens) + ' Tokens；修订 ' + budget.policy.revision : '保存已返回，回读不可用；请刷新核对。';
    } catch (e) {
      dirty = true; policyBusy = false; await loadBudget();
      $('p2-policy-status').textContent = (e.status === 409 ? '修订冲突，未覆盖服务器。' : e.status && e.status < 500 ? '保存失败：' : '保存结果未知，请核对服务器当前策略：') + e.message + ' 输入已保留。服务器策略 ' + valueText(budget?.policy?.daily_tokens) + ' Tokens，修订 ' + (budget?.policy?.revision ?? '未知') + '。';
    } finally { policyBusy = false; pendingUI(); }
  };
  $('p2-hourly-form').onsubmit = async event => {
    event.preventDefault(); if (hourlyBusy || !hourlyLoaded) return;
    const n = Number($('p2-hourly').value);
    if (!Number.isSafeInteger(n) || n < 10000 || n > 1000000) {
      $('p2-hourly-status').textContent = '请输入 10,000–1,000,000 的整数 Tokens。'; return;
    }
    hourlyBusy = true; pendingUI(); $('p2-hourly-status').textContent = '保存中…';
    try {
      const saved = await api('/usage/hourly-limit', 'PUT', {tokens_per_hour:n});
      $('p2-hourly-status').textContent = '已保存 ' + valueText(saved.tokens_per_hour) + ' Tokens/小时；控制器约 3 秒内自动重启，QQ 连接与暂停状态保留。';
      await loadHourly();
    } catch (e) {
      $('p2-hourly-status').textContent = '保存失败：' + e.message + ' 输入已保留。';
    } finally { hourlyBusy = false; pendingUI(); }
  };
  async function sendPending() {
    if (!pending || topupBusy) return;
    topupBusy = true; pendingUI(); $('p2-topup-status').textContent = '追加请求处理中…';
    try {
      if (!await loadBudget()) throw new Error('无法回读，原追加请求仍待确认。');
      if (budget.window?.start !== pending.windowStart) throw new Error('已跨预算日，原请求保留待人工核对；禁止以新标识自动重试。');
      const r = await api('/usage/budget/topup', 'POST', pending.body);
      // Persist completion before enabling a new operation. Replaying the same key is safe if storage fails.
      persistPending(null); pending = null;
      const ok = await loadBudget(); changed();
      $('p2-topup-status').textContent = (r.replayed ? '已确认原追加请求，未重复记账。' : '当日额度已追加一次。') + (ok ? ' 服务器读数已刷新。' : ' 回读暂不可用，请刷新。');
    } catch (e) {
      if (e.status && e.status < 500 && e.code !== 'idempotency_conflict') {
        try { persistPending(null); pending = null; } catch (_) { storageBroken = true; }
        await loadBudget();
        $('p2-topup-status').textContent = '追加被服务器拒绝：' + e.message + '。未自动重试；输入保留，请核对当前策略。';
      } else $('p2-topup-status').textContent = '结果待确认：' + e.message + '。原幂等标识已保留，不生成新请求。';
    } finally {
      topupBusy = false;
      const message = $('p2-topup-status').textContent; pendingUI(); $('p2-topup-status').textContent = message;
    }
  }
  $('p2-topup-form').onsubmit = async event => {
    event.preventDefault(); if (pending || topupBusy || !budget || storageBroken) return;
    const amount = Number($('p2-amount').value);
    if (!Number.isSafeInteger(amount) || amount < 1 || amount > 1000000000 || !budget.window?.start || !budget.policy?.revision) return;
    if (!confirm($('p2-topup-preview').textContent + '\n确认本次当日追加？')) return;
    pending = {windowStart:budget.window.start, body:{amount_tokens:amount,expected_revision:budget.policy.revision,idempotency_key:crypto.randomUUID(),reason:'运行与维护：当日显式追加'}};
    try { persistPending(pending); }
    catch (_) { storageBroken = true; pending = null; pendingUI(); return; }
    await sendPending();
  };
  $('p2-topup-reconcile').onclick = sendPending;
  window.TulpaUsage = {
    mount(host, visible) {
      if (dialog.parentNode !== host) host.append(dialog);
      dialog.hidden = !visible;
      if (visible && !active) { providerAutoTried = false; loadAll(); initializePending().then(loadBudget); loadProvider(); }
      active = visible;
    },
    deactivate() { active = false; dialog.hidden = true; }
  };
  pendingUI();

  // 深链：/#usage 直接打开本页
  if (location.hash === '#usage') nav.click();
})();
