/* 控制台左侧导航「思维链」观测页：记录与解读每次模型思考、工具调用与决策原因 */
'use strict';
(() => {
  const el = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (text !== undefined && text !== null) n.textContent = String(text);
    if (cls) n.className = cls;
    return n;
  };

  const fmtTime = ts => ts ? new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false }) : '—';
  const fmtTokens = item => {
    const p = item.prompt_tokens || 0;
    const c = item.completion_tokens || 0;
    const r = item.reasoning_tokens || 0;
    if (!p && !c && !r) return '未上报';
    return `输入 ${p} · 输出 ${c}` + (r ? `（含思考 ${r}）` : '');
  };

  const outcomeBadgeClass = outcome => {
    if (outcome === 'replied' || outcome === 'completed') return 'th-badge th-badge-ok';
    if (outcome === 'action_only') return 'th-badge th-badge-action';
    if (outcome === 'silent' || outcome === 'blocked' || outcome === 'incomplete') return 'th-badge th-badge-warn';
    return 'th-badge th-badge-err';
  };

  async function api(path, method = 'GET', body) {
    const opts = {
      method,
      cache: 'no-store',
      headers: method === 'GET'
        ? {}
        : { 'Content-Type': 'application/json', 'x-tulpa-ui': '1', 'x-chatweave-ui': '1' },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(30000),
    };
    const r = await fetch(path, opts);
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw Error(typeof d.detail === 'string' ? d.detail : '请求未完成（HTTP ' + r.status + '）');
    return d;
  }

  const MOCK_DATA = {
    stats: { total: 2, no_reply_count: 1, with_tools: 1, reasoning_tokens: 420, reasoning_chars: 980 },
    facets: {
      components: [
        { id: 'group_controller', label: '群聊机器人' },
        { id: 'growth_reflection', label: '成长与风格反思' },
      ],
      groups: ['100000002'],
      tools: [
        { id: 'poke_chat_member', label: '拍一拍对方' },
        { id: 'send_chat_sticker', label: '发送表情包' },
      ],
    },
    items: [
      {
        id: 'tr_mock_poke',
        component: 'group_controller',
        component_label: '群聊机器人',
        source: 'group:100000002',
        group_id: '100000002',
        sender_id: '100000001',
        sender_name: '群友示例',
        rid: '',
        trace_id: 'ctrl-mock-1',
        trigger: 'poke',
        trigger_label: '拍了拍星糖',
        model: 'demo-model',
        outcome: 'replied',
        outcome_label: '已发出回复',
        outcome_reason: '',
        input_preview: '@星糖 拍了拍你',
        output_preview: '嘿咻，被你戳中啦～我也拍回去！',
        why_summary: '因「拍了拍星糖」触发群聊机器人。模型输出了 310 字思考过程。动用工具/动作：拍一拍对方（目标成员：100000001）[✓]、发送表情包（表情 ID：乖巧点头）[✓]。最终决定回复：嘿咻，被你戳中啦～我也拍回去！',
        reasoning_tokens: 210,
        reasoning_chars: 310,
        prompt_tokens: 800,
        completion_tokens: 260,
        tool_count: 2,
        tool_error_count: 0,
        has_reply: true,
        tool_names: ['poke_chat_member', 'send_chat_sticker'],
        action_tags: [
          { name: 'poke_chat_member', label: '拍一拍对方', ok: true, detail: '目标成员：100000001' },
          { name: 'send_chat_sticker', label: '发送表情包', ok: true, detail: '表情 ID：乖巧点头' },
        ],
        created: Date.now() / 1000 - 120,
        steps: [
          {
            seq: 1, kind: 'model', stage: 'chat', stage_label: '群聊思考与工具决策', model: 'demo-model',
            finish_reason: 'tool_calls', elapsed_ms: 920,
            reasoning_content: '对方拍了拍我，想轻松互动回去。我可以先调用 poke_chat_member 回拍对方，再选一个乖巧点的表情包让氛围更生动。',
            tool_calls: [{ id: 'c1', name: 'poke_chat_member', label: '拍一拍对方', arguments: { user_id: '100000001' } }],
            output: '',
          },
          {
            seq: 2, kind: 'tool', tool: 'poke_chat_member', tool_label: '拍一拍对方',
            tool_desc: '在群里拍一拍指定成员的头像', ok: true, elapsed_ms: 48,
            arguments: { user_id: '100000001' }, arg_summary: '目标成员：100000001',
            result: { state: 'SUCCEEDED', result: { permit_id: 'dsp_demo' } }, result_summary: '执行成功',
          },
          {
            seq: 3, kind: 'model', stage: 'chat', stage_label: '群聊思考与工具决策', model: 'demo-model',
            finish_reason: 'stop', elapsed_ms: 610,
            reasoning_content: '回拍已经成功，现在顺着接一句俏皮话并附上乖巧表情即可。',
            output: '{"kind":"chat","text":"嘿咻，被你戳中啦～我也拍回去！","playful":true}',
          },
        ],
      },
      {
        id: 'tr_mock_silent',
        component: 'group_controller',
        component_label: '群聊机器人',
        source: 'group:100000002',
        group_id: '100000002',
        sender_id: '222333444',
        sender_name: '其他群友',
        rid: '',
        trace_id: 'ctrl-mock-2',
        trigger: 'ordinary_batch',
        trigger_label: '群聊日常闲聊判断',
        model: 'demo-model',
        outcome: 'silent',
        outcome_label: '思考后决定沉默（无回复）',
        outcome_reason: 'model_silent',
        input_preview: '你们两个打完游戏记得吃饭',
        output_preview: '',
        why_summary: '因「群聊日常闲聊判断」触发群聊机器人。模型输出了 180 字思考过程。模型决定本次不说话，保持沉默（无回复）。',
        reasoning_tokens: 130,
        reasoning_chars: 180,
        prompt_tokens: 650,
        completion_tokens: 145,
        tool_count: 0,
        tool_error_count: 0,
        has_reply: false,
        tool_names: [],
        action_tags: [],
        created: Date.now() / 1000 - 480,
        steps: [
          {
            seq: 1, kind: 'model', stage: 'chat', stage_label: '群聊思考与工具决策', model: 'demo-model',
            finish_reason: 'stop', elapsed_ms: 540,
            reasoning_content: '这是两个群友在互相嘱咐吃饭，没有叫到我也没有适合自然接话的空隙，强行插嘴会显突兀，输出 silent 保持沉默。',
            output: '{"kind":"silent","text":""}',
          },
        ],
      },
    ],
  };

  let mountedHost = null;
  let currentMock = false;
  let activeRoot = null;
  let activeApplyFocus = null;
  let state = null;

  function makeState() {
    return {
      filters: { component: 'all', outcome: '', tool: '', group_id: '', q: '', rid: '', trace_id: '' },
      items: [],
      stats: null,
      facets: { components: [], groups: [], tools: [] },
      selectedId: '',
      detailCache: new Map(),
      nextCursor: null,
      hasMore: false,
      loading: false,
      loadSeq: 0,
      detailLoading: false,
    };
  }

  function renderDetailPanel(detailHost, trace, fullItem) {
    detailHost.replaceChildren();
    if (!trace) {
      detailHost.append(el('p', '从左侧选择一条对话或动作，查看模型当时的思考过程、动用了哪些工具，以及为什么这样回复或保持沉默。', 'th-sub'));
      return;
    }

    const box = el('div', null, 'th-summary-box');
    const titleText = (trace.component_label || '模型调用') + ' · ' + (trace.trigger_label || trace.trigger || '对话');
    box.append(el('h3', titleText));
    const kv = el('dl', null, 'th-kv');
    const addKv = (k, v) => { kv.append(el('dt', k), el('dd', v || '—')); };
    addKv('触发时间', fmtTime(trace.created));
    addKv('来源范围', trace.source || (trace.group_id ? '群 ' + trace.group_id : '全局/后台'));
    addKv('输入 / 触发', trace.input_preview || '（非文本消息或系统后台任务）');
    addKv('为何这样做', trace.why_summary || '—');
    addKv('最终输出', trace.output_preview || (trace.has_reply ? '已回复' : (trace.outcome_label || '无文本回复')));
    addKv('模型与耗时', (trace.model || '未知模型') + ' · ' + fmtTokens(trace) + (trace.reasoning_chars ? ` · 思考共 ${trace.reasoning_chars} 字` : ''));
    if (trace.rid || trace.trace_id) {
      addKv('关联编号', [trace.rid && ('消息 ' + trace.rid.slice(0, 12) + '…'), trace.trace_id && ('追踪 ' + trace.trace_id.slice(0, 24))].filter(Boolean).join(' · '));
    }
    box.append(kv);
    detailHost.append(box);

    if (trace.body_cleared) {
      detailHost.append(el('p', '该条历史记录的正文与思考明细已被一键清空，仅保留上方摘要与统计计数。', 'th-sub'));
      return;
    }
    if (state.detailLoading && !fullItem) {
      detailHost.append(el('p', '正在加载分步思考与工具时间线…', 'th-status'));
      return;
    }

    const steps = (fullItem && fullItem.steps) || trace.steps || [];
    if (!steps.length) {
      detailHost.append(el('p', '暂无可展示的分步思考或工具调用明细。', 'th-sub'));
      return;
    }

    const timeline = el('div', null, 'th-timeline');
    steps.forEach((step, idx) => {
      const seq = step.seq || (idx + 1);
      if (step.kind === 'tool') {
        const card = el('section', null, 'th-step ' + (step.ok ? 'th-step-tool' : 'th-step-tool-err'));
        const head = el('div', null, 'th-step-head');
        const left = el('div', null, 'th-badges');
        left.append(el('span', `第 ${seq} 步 · ${step.tool_label || step.tool}`, 'th-step-title'));
        if (step.implicit) left.append(el('span', '隐式动作', 'th-badge'));
        left.append(el('span', step.ok ? '成功 ✓' : (step.error === 'action_not_executed' ? '派发前被拦截 ✗' : '未成功 ✗'),
          step.ok ? 'th-badge th-badge-ok' : 'th-badge th-badge-err'));
        head.append(left, el('span', [step.tool, step.elapsed_ms != null ? step.elapsed_ms + ' ms' : ''].filter(Boolean).join(' · '), 'th-step-meta'));
        card.append(head);
        if (step.tool_desc) card.append(el('p', '作用：' + step.tool_desc, 'th-sub'));
        if (step.arg_summary) card.append(el('p', '传入参数：' + step.arg_summary, 'th-note-text'));
        if (step.result_summary) card.append(el('p', '执行结果：' + step.result_summary, 'th-note-text'));

        const jsonWrap = el('div', null, 'th-json-box');
        const det = el('details');
        det.append(el('summary', '展开完整工具参数与返回回执 JSON'));
        det.append(el('pre', JSON.stringify({ arguments: step.arguments ?? {}, result: step.result ?? {}, error: step.error || '' }, null, 2), 'th-pre th-code-pre'));
        jsonWrap.append(det);
        card.append(jsonWrap);
        timeline.append(card);
        return;
      }

      if (step.kind === 'decision') {
        const card = el('section', null, 'th-step th-step-decision');
        const head = el('div', null, 'th-step-head');
        head.append(el('span', `第 ${seq} 步 · ${step.stage_label || '策略与风格检查'}`, 'th-step-title'),
          el('span', step.stage || 'decision', 'th-step-meta'));
        card.append(head);
        if (step.note) card.append(el('p', step.note, 'th-note-text'));
        if (step.detail && Object.keys(step.detail).length) {
          const det = el('details');
          det.append(el('summary', '展开策略详情'));
          det.append(el('pre', JSON.stringify(step.detail, null, 2), 'th-pre th-code-pre'));
          card.append(det);
        }
        timeline.append(card);
        return;
      }

      // Model step
      const card = el('section', null, 'th-step');
      const head = el('div', null, 'th-step-head');
      const titleWrap = el('div', null, 'th-badges');
      titleWrap.append(el('span', `第 ${seq} 步 · ${step.stage_label || step.stage || '模型思考与生成'}`, 'th-step-title'));
      if (step.error) titleWrap.append(el('span', step.error, 'th-badge th-badge-err'));
      else if (step.finish_reason === 'tool_calls') titleWrap.append(el('span', '发起工具调用', 'th-badge th-badge-action'));
      else if (step.finish_reason === 'stop') titleWrap.append(el('span', '完成生成', 'th-badge th-badge-ok'));

      const metaParts = [
        step.model || trace.model || '',
        step.elapsed_ms != null ? `${step.elapsed_ms} ms` : '',
        step.reasoning_chars ? `思考 ${step.reasoning_chars} 字` : '',
      ].filter(Boolean);
      head.append(titleWrap, el('span', metaParts.join(' · '), 'th-step-meta'));
      card.append(head);

      const cotBox = el('div', null, 'th-cot-box');
      if (step.reasoning_content) {
        const det = el('details');
        det.open = true;
        const label = `思考过程（思维链 · ${step.reasoning_chars || step.reasoning_content.length} 字${step.reasoning_truncated ? '，已截断展示' : ''}）`;
        det.append(el('summary', label), el('pre', step.reasoning_content, 'th-pre'));
        cotBox.append(det);
      } else {
        cotBox.append(el('p', '本步模型接口未单独返回思维链字段（模型直接给出了下方决策或答复）。', 'th-sub'));
      }
      card.append(cotBox);

      if (step.tool_calls && step.tool_calls.length) {
        const callWrap = el('div', null, 'th-chips');
        callWrap.style.marginTop = '8px';
        callWrap.append(el('span', '本步计划调用：', 'th-sub'));
        step.tool_calls.forEach(tc => {
          callWrap.append(el('span', (tc.label || tc.name) + '(' + tc.name + ')', 'th-badge th-badge-action'));
        });
        card.append(callWrap);
      }

      if (step.note) card.append(el('p', step.note, 'th-note-text'));
      if (step.output) {
        const outBox = el('div', null, 'th-json-box');
        const det = el('details');
        det.append(el('summary', `查看本步模型原始输出（${step.output_chars || step.output.length} 字）`));
        det.append(el('pre', step.output, 'th-pre th-code-pre'));
        outBox.append(det);
        card.append(outBox);
      }
      timeline.append(card);
    });
    detailHost.append(timeline);
  }

  function mount(target, isMock = false, focus = null) {
    if (!target) return null;
    if (mountedHost === target && activeRoot && activeRoot.parentNode === target && currentMock === Boolean(isMock)) {
      if (focus && (focus.id || focus.rid || focus.trace_id) && activeApplyFocus) activeApplyFocus(focus);
      return activeRoot;
    }
    deactivate();
    mountedHost = target;
    currentMock = Boolean(isMock);
    state = makeState();
    if (focus) {
      if (focus.rid) state.filters.rid = focus.rid;
      if (focus.trace_id) state.filters.trace_id = focus.trace_id;
      if (focus.id) state.selectedId = focus.id;
    }

    const root = el('section', null, 'th-page fp-custom');
    activeRoot = root;

    const head = el('div', null, 'th-head');
    const titleBox = el('div');
    titleBox.append(
      el('h2', '思维链'),
      el('p', '记录每次搭载模型交互的思考过程（思维链）、动用工具、入参回执与最终决策原因——包含旁观无回复、派发前拦截与后台反思；密钥与图片已自动脱敏。', 'th-sub'),
    );
    const actions = el('div', null, 'th-head-actions');
    const refreshBtn = el('button', '刷新', 'ah-btn');
    refreshBtn.type = 'button';
    const clearBtn = el('button', '一键清空历史轨迹正文', 'ah-btn th-btn-danger');
    clearBtn.type = 'button';
    actions.append(refreshBtn, clearBtn);
    head.append(titleBox, actions);
    root.append(head);

    const statsBar = el('div', null, 'th-stats');
    root.append(statsBar);

    const filterForm = el('form', null, 'th-filters');
    const addSelect = (labelText, key, options) => {
      const wrap = el('label', labelText);
      const sel = el('select');
      options.forEach(([v, t]) => {
        const o = el('option', t); o.value = v; sel.append(o);
      });
      sel.value = state.filters[key] || '';
      wrap.append(sel);
      filterForm.append(wrap);
      return sel;
    };
    const compSel = addSelect('来源模块', 'component', [
      ['all', '全部模型来源'],
      ['group_controller', '群聊机器人'],
      ['growth_reflection', '成长与风格反思'],
      ['memory', '长期记忆整理'],
      ['stage_interaction', '立绘台词互动'],
      ['vision', '视觉识图'],
      ['model_trial', '模型试跑测试'],
      ['llm_qa', '聊天证据问答'],
      ['native_agent', '本地对话 Agent'],
    ]);
    const outSel = addSelect('回复/结果', 'outcome', [
      ['', '全部结果'],
      ['no_reply', '仅无回复（沉默 / 拦截 / 后台）'],
      ['replied_or_action', '已回复或完成动作'],
      ['issues', '工具失败 / 被拦截 / 截断'],
      ['silent', '仅思考后保持沉默'],
      ['blocked', '仅被拦下未发送'],
      ['failed', '仅失败/异常'],
    ]);
    const toolSel = addSelect('动用工具', 'tool', [['', '全部工具与动作']]);
    const groupSel = addSelect('群聊范围', 'group_id', [['', '全部群与后台']]);

    const qWrap = el('label', '搜索内容 / 思维链 / 工具 / trace_id', 'th-search-label');
    const qInput = el('input');
    qInput.type = 'search';
    qInput.placeholder = '输入发言、回复、表情名、工具名或 trace_id…';
    qInput.value = state.filters.q || '';
    qWrap.append(qInput);
    filterForm.append(qWrap);

    const applyBtn = el('button', '筛选', 'ah-btn primary');
    applyBtn.type = 'submit';
    const resetBtn = el('button', '重置', 'ah-btn');
    resetBtn.type = 'button';
    filterForm.append(applyBtn, resetBtn);
    root.append(filterForm);

    const statusLine = el('p', '正在读取模型轨迹…', 'th-status');
    root.append(statusLine);

    const split = el('div', null, 'th-split');
    const leftCol = el('div');
    const feed = el('div', null, 'th-feed');
    const moreBtn = el('button', '加载更早记录', 'ah-btn');
    moreBtn.type = 'button';
    moreBtn.style.marginTop = '10px';
    moreBtn.hidden = true;
    leftCol.append(feed, moreBtn);

    const detailHost = el('div', null, 'th-detail');
    split.append(leftCol, detailHost);
    root.append(split);
    target.append(root);

    function renderStats() {
      statsBar.replaceChildren();
      const s = state.stats || { total: 0, no_reply_count: 0, with_tools: 0, reasoning_tokens: 0, reasoning_chars: 0 };
      const pill = (label, val) => {
        const p = el('span', label, 'th-stat-pill');
        p.append(el('strong', String(val)));
        statsBar.append(p);
      };
      pill('累计记录轮次', s.total);
      pill('无回复/后台动作', s.no_reply_count);
      pill('动用过工具', s.with_tools);
      pill('累计思考字数', Number(s.reasoning_chars || 0).toLocaleString('zh-CN'));
      if (s.reasoning_tokens) pill('累计思考 tokens', Number(s.reasoning_tokens).toLocaleString('zh-CN'));
    }

    function syncFacetSelect(selectEl, defaultOpt, entries) {
      const prev = selectEl.value;
      selectEl.replaceChildren();
      const d = el('option', defaultOpt[1]); d.value = defaultOpt[0]; selectEl.append(d);
      entries.forEach(([v, l]) => {
        const o = el('option', l); o.value = v; selectEl.append(o);
      });
      if ([...selectEl.options].some(o => o.value === prev)) selectEl.value = prev;
    }

    function renderFeed() {
      feed.replaceChildren();
      if (!state.items.length) {
        feed.append(el('p', '当前筛选条件下没有思维链记录。', 'th-sub'));
        return;
      }
      state.items.forEach(item => {
        const btn = el('button', null, 'th-item');
        btn.type = 'button';
        btn.setAttribute('aria-current', item.id === state.selectedId ? 'true' : 'false');

        const top = el('div', null, 'th-item-top');
        const badges = el('div', null, 'th-badges');
        badges.append(
          el('span', item.component_label || item.component, 'th-badge'),
          el('span', item.trigger_label || item.trigger || '调用', 'th-badge'),
          el('span', item.outcome_label || item.outcome, outcomeBadgeClass(item.outcome)),
        );
        top.append(badges, el('span', fmtTime(item.created)));
        btn.append(top);

        const inTitle = item.input_preview || (item.group_id ? `群 ${item.group_id}` : item.source || '模型动作');
        btn.append(el('p', inTitle, 'th-item-input'));
        btn.append(el('p', item.why_summary || item.output_preview || '—', 'th-item-why'));

        const chips = el('div', null, 'th-chips');
        if (item.model) chips.append(el('span', item.model, 'th-badge'));
        if (item.reasoning_chars) chips.append(el('span', `思考 ${item.reasoning_chars} 字`, 'th-badge'));
        (item.action_tags || []).slice(0, 4).forEach(tag => {
          chips.append(el('span', `${tag.label} ${tag.ok ? '✓' : '✗'}`, tag.ok ? 'th-badge th-badge-action' : 'th-badge th-badge-err'));
        });
        if (!item.has_reply) chips.append(el('span', '无回复', 'th-badge th-badge-warn'));
        if (item.body_cleared) chips.append(el('span', '正文已清空', 'th-badge'));
        btn.append(chips);

        btn.onclick = () => selectTrace(item.id);
        feed.append(btn);
      });
    }

    const DETAIL_CACHE_LIMIT = 50;
    function cacheDetail(id, full) {
      state.detailCache.delete(id);
      state.detailCache.set(id, full);
      while (state.detailCache.size > DETAIL_CACHE_LIMIT) {
        state.detailCache.delete(state.detailCache.keys().next().value);
      }
    }

    async function selectTrace(id) {
      state.selectedId = id;
      renderFeed();
      const summary = state.items.find(x => x.id === id) || state.detailCache.get(id) || null;
      if (currentMock) {
        renderDetailPanel(detailHost, summary, summary);
        return;
      }
      if (state.detailCache.has(id)) {
        renderDetailPanel(detailHost, summary, state.detailCache.get(id));
        return;
      }
      state.detailLoading = true;
      renderDetailPanel(detailHost, summary, null);
      try {
        const full = await api('/api/admin/thoughts/' + encodeURIComponent(id));
        if (activeRoot !== root) return;
        cacheDetail(id, full);
        if (state.selectedId === id) {
          state.detailLoading = false;
          renderDetailPanel(detailHost, full, full);
        }
      } catch (e) {
        if (activeRoot !== root || state.selectedId !== id) return;
        state.detailLoading = false;
        detailHost.replaceChildren(el('p', '详情读取失败：' + e.message, 'th-status'));
      }
    }

    async function load(append = false) {
      const seq = ++state.loadSeq;
      state.loading = true;
      statusLine.textContent = append ? '正在加载更多记录…' : '正在加载思维链与工具轨迹…';
      if (currentMock) {
        state.items = MOCK_DATA.items.slice();
        state.stats = MOCK_DATA.stats;
        state.facets = MOCK_DATA.facets;
        state.hasMore = false;
        state.nextCursor = null;
        if (!state.selectedId && state.items[0]) state.selectedId = state.items[0].id;
        renderStats();
        renderFeed();
        renderDetailPanel(detailHost, state.items.find(x => x.id === state.selectedId), state.items.find(x => x.id === state.selectedId));
        statusLine.textContent = '模拟模式：展示思维链与工具调用界面布局（不读写后端数据）。';
        state.loading = false;
        return;
      }
      try {
        const p = new URLSearchParams();
        if (state.filters.component && state.filters.component !== 'all') p.set('component', state.filters.component);
        if (state.filters.outcome) p.set('outcome', state.filters.outcome);
        if (state.filters.tool) p.set('tool', state.filters.tool);
        if (state.filters.group_id) p.set('group_id', state.filters.group_id);
        if (state.filters.q) p.set('q', state.filters.q);
        if (state.filters.rid) p.set('rid', state.filters.rid);
        if (state.filters.trace_id) p.set('trace_id', state.filters.trace_id);
        if (append && state.nextCursor) p.set('cursor', state.nextCursor);
        const data = await api('/api/admin/thoughts?' + p.toString());
        if (seq !== state.loadSeq || activeRoot !== root) return;
        state.items = append ? state.items.concat(data.items || []) : (data.items || []);
        state.stats = data.stats || null;
        state.facets = data.facets || state.facets;
        state.nextCursor = data.next_cursor || null;
        state.hasMore = Boolean(data.has_more && state.nextCursor);
        moreBtn.hidden = !state.hasMore;

        syncFacetSelect(groupSel, ['', '全部群与后台'], (state.facets.groups || []).map(g => [g, '群 ' + g]));
        syncFacetSelect(toolSel, ['', '全部工具与动作'], (state.facets.tools || []).map(t => [t.id, `${t.label} (${t.id})`]));

        renderStats();
        if ((!state.selectedId || !state.items.some(x => x.id === state.selectedId)) && state.items[0]) {
          state.selectedId = state.items[0].id;
        }
        renderFeed();
        if (state.selectedId) {
          void selectTrace(state.selectedId);
        } else {
          renderDetailPanel(detailHost, null, null);
        }
        statusLine.textContent = state.items.length
          ? `已加载 ${state.items.length} 条记录 · 最后更新 ${fmtTime(data.updated_at)}`
          : '暂无匹配的模型思考或工具调用记录（发起对话、动作或反思后将自动出现在这里）。';
      } catch (e) {
        if (seq !== state.loadSeq || activeRoot !== root) return;
        statusLine.textContent = '读取失败：' + e.message;
      } finally {
        if (seq === state.loadSeq) state.loading = false;
      }
    }

    function applyFocus(nextFocus) {
      if (!nextFocus) return;
      state.filters.rid = nextFocus.rid || '';
      state.filters.trace_id = nextFocus.trace_id || '';
      if (nextFocus.id) state.selectedId = nextFocus.id;
      void load(false);
    }
    activeApplyFocus = applyFocus;

    filterForm.onsubmit = e => {
      e.preventDefault();
      state.filters = {
        component: compSel.value,
        outcome: outSel.value,
        tool: toolSel.value,
        group_id: groupSel.value,
        q: qInput.value.trim(),
        rid: '',
        trace_id: '',
      };
      state.selectedId = '';
      void load(false);
    };
    resetBtn.onclick = () => {
      compSel.value = 'all'; outSel.value = ''; toolSel.value = ''; groupSel.value = ''; qInput.value = '';
      state.filters = { component: 'all', outcome: '', tool: '', group_id: '', q: '', rid: '', trace_id: '' };
      state.selectedId = '';
      state.detailCache.clear();
      void load(false);
    };
    refreshBtn.onclick = () => {
      state.detailCache.clear();
      void load(false);
    };
    moreBtn.onclick = () => { void load(true); };
    clearBtn.onclick = async () => {
      if (currentMock) {
        statusLine.textContent = '模拟模式下不会执行真实清空。';
        return;
      }
      if (!confirm('确认一键清空全部历史思维链与工具调用正文？此操作将擦除所有已保存的思考原文、工具参数与返回明细（仅保留次数和触发统计），且不可恢复。')) return;
      clearBtn.disabled = true;
      try {
        const res = await api('/api/admin/thoughts/clear', 'POST', {});
        state.detailCache.clear();
        await load(false);
        statusLine.textContent = `已清空 ${res.cleared_rows ?? 0} 条历史记录的思维链与工具正文。`;
      } catch (e) {
        statusLine.textContent = '清空失败：' + e.message;
      } finally {
        clearBtn.disabled = false;
      }
    };

    void load(false);
    return root;
  }

  function deactivate() {
    if (activeRoot) {
      activeRoot.remove();
      activeRoot = null;
    }
    activeApplyFocus = null;
    mountedHost = null;
  }

  document.addEventListener('tulpa-formal-deactivate', deactivate);
  window.TulpaThoughts = { mount, deactivate };
})();
