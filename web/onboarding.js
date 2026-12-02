'use strict';
/* Fabula 首次引导：五步写入既有配置，不新建第二套设置。 */
(() => {
  const DEFAULT_BASE = 'https://api.deepseek.com';
  const DEFAULT_MODEL = 'deepseek-flash';
  const QQ_RE = /^[1-9][0-9]{4,11}$/;

  async function request(path, method = 'GET', body, base = '/api/desktop/') {
    const response = await fetch(base + path, {
      method, cache: 'no-store',
      headers: { 'Content-Type': 'application/json', 'X-Tulpa-UI': '1', 'X-ChatWeave-UI': '1' },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(method === 'GET' ? 20000 : 120000),
    });
    let value = null;
    try { value = await response.json(); } catch { value = null; }
    if (!response.ok) {
      const message = value && value.detail ? value.detail : '本机操作失败（' + response.status + '）';
      throw Error(message);
    }
    return value;
  }
  const adminRequest = (path, method = 'GET', body) => request(path, method, body, '/api/admin/');

  const state = { step: 1, status: null, personas: null, personaErr: '', persona: '',
    filled: false, busy: false, timer: null, autoUsed: false, notice: '', noticeKind: '',
    replies: new Set(),
    termsChecked: false, openEpoch: 0, completed: new Set() };
  // Desktop launches use different ports, so origin storage cannot remember this.
  const saveDismissed = () => request('ui-preferences', 'PUT', { onboarding_dismissed: true }, '/api/');

  const dialog = document.createElement('dialog');
  dialog.id = 'onboarding-dialog';
  dialog.className = 'ob-dialog';
  dialog.setAttribute('aria-labelledby', 'ob-title');
  dialog.innerHTML = `
    <div class="ob-head">
      <img class="ob-brand" data-appearance-brand src="/ui/claude-icon.png" alt="" width="40" height="40">
      <div><h2 id="ob-title">开始使用 Fabula</h2><div class="ob-sub">五步接入：模型 · QQ 与群 · 权限 · 人格卡 · 开始</div></div>
      <button class="ob-close" type="button" id="ob-close">稍后再说</button>
    </div>
    <ol class="ob-steps" id="ob-steps">
      <li><button type="button" data-step="1">1 接入模型</button></li>
      <li><button type="button" data-step="2">2 QQ 与目标群</button></li>
      <li><button type="button" data-step="3">3 群权限</button></li>
      <li><button type="button" data-step="4">4 人格卡</button></li>
      <li><button type="button" data-step="5">5 开始</button></li>
    </ol>
    <div class="ob-body">
      <section class="ob-panel" data-panel="1">
        <h3>接入模型</h3>
        <p class="ob-hint">Fabula 的群聊回复使用这里保存的模型与 Key。Key 只写入本机 .env，不会出现在页面状态、日志或报告里。</p>
        <div class="ob-card">
          <label class="ob-field"><span>服务商</span>
            <select id="ob-provider">${window.FabulaProviders.options()}</select>
          </label>
          <label class="ob-field" id="ob-base-row"><span>API 地址（可编辑）</span>
            <input id="ob-base" inputmode="url" maxlength="2048" placeholder="${DEFAULT_BASE}" spellcheck="false">
            <small>只追加 /chat/completions。智谱根地址以 /api/paas/v4 结尾，不要自行再加 /v1。</small>
          </label>
          <label class="ob-field"><span>模型名称</span>
            <input id="ob-model" list="ob-models" maxlength="200" spellcheck="false" placeholder="${DEFAULT_MODEL}">
            <datalist id="ob-models"><option value="deepseek-flash"><option value="deepseek-chat"><option value="deepseek-reasoner"></datalist>
            <small id="ob-model-capability">模型列表只是建议；也可以直接填写账号可用的型号。</small>
          </label>
          <label class="ob-field"><span>API Key</span>
            <input id="ob-key" type="password" maxlength="4096" spellcheck="false" autocomplete="off" placeholder="sk-…">
            <small id="ob-key-hint">已保存的 Key 不会回显；留空表示不修改。切换服务商或域名时必须重新填写该服务的 Key。</small>
          </label>
          <label class="ob-check"><input id="ob-vision" type="checkbox"><span>服务商确认所选模型支持看图，允许读取当前群图片<small>图片会发送给所选模型处理，可能产生用量；关闭后不进行模型看图。</small></span></label>
          <label class="ob-check"><input id="ob-auto-stickers" type="checkbox"><span>允许根据聊天和角色喜好自动保存群图片到本地表情库<small>默认关闭；仅限获准来源并受保存次数及容量限制。以后可在本地表情库或模型设置中关闭。</small></span></label>
        </div>
        <details class="ob-card">
          <summary>可选：外部 Codex 推理（未纳管）</summary>
          <p class="ob-hint">外部 Codex 可作为本机编码工具单独使用，但它的推理、费用与限额不进入 Fabula 的用量账本，Fabula 也不会代它登录或计费。这里不会把它伪装成受管模型。</p>
          <button class="ob-btn" type="button" id="ob-open-external">打开外部工具连接页</button>
        </details>
        <p class="ob-note" id="ob-model-note"></p>
      </section>

      <section class="ob-panel" data-panel="2">
        <h3>QQ 与目标群</h3>
        <p class="ob-hint">SnowLuma 由 Fabula 管理：检查设置、准备组件、引导 QQ 登录、确认消息连接。已有安装和登录会被复用，不会重置密码或新建 Token。</p>
        <div class="ob-card">
          <h4>内置 QQ 连接组件</h4>
          <p class="ob-status" id="ob-managed">正在读取组件状态…</p>
          <div class="ob-row" id="ob-managed-choices" hidden>
            <label class="ob-field"><span>选择已登录的 QQ 进程</span>
              <select id="ob-choice" class="ob-choice-select"></select>
            </label>
            <button class="ob-btn" type="button" id="ob-bind">绑定此 QQ</button>
          </div>
          <div class="ob-actions">
            <button class="ob-btn" type="button" id="ob-open-qq">打开 QQ（本人登录）</button>
            <button class="ob-btn" type="button" id="ob-managed-retry">修复 QQ 连接</button>
            <button class="ob-btn" type="button" id="ob-managed-reset">重置 QQ 连接</button>
            <button class="ob-btn" type="button" id="ob-managed-takeover" hidden>退出旧实例并接管</button>
          </div>
          <details><summary>高级：外部组件／目录与诊断</summary><p class="ob-note" id="ob-managed-folder"></p><button class="ob-btn" type="button" id="ob-import">导入外部 SnowLuma 连接</button></details>
        </div>
        <div class="ob-card">
          <label class="ob-check" id="ob-terms-row"><input type="checkbox" id="ob-terms">
            <span>我同意 SnowLuma 的协议，并授权 Fabula 自动配置本机 SnowLuma（仅使用本机已有运行包，不下载、不替换文件）。</span>
          </label>
          <label class="ob-field"><span>机器人 QQ（自动读取，不手填）</span>
            <input id="ob-bot" readonly placeholder="登录后自动读取">
          </label>
          <label class="ob-field"><span>管理 QQ（接收指令、审批与确认的身份）</span>
            <input id="ob-admin" inputmode="numeric" maxlength="12" placeholder="例如 123456789">
            <small>管理 QQ 不能与机器人 QQ 相同；Fabula 不会猜测账号。</small>
          </label>
        </div>
      </section>

      <section class="ob-panel" data-panel="3">
        <h3>群权限</h3>
        <p class="ob-hint">读取群只在本机接收消息；只有勾选“允许回复”的群才会调用模型并在群内发言。读取群不会把其他群的原文发到回复群。</p>
        <div class="ob-card">
          <label class="ob-field"><span>读取群号（最多八个，用空格或逗号分隔）</span>
            <textarea id="ob-groups" maxlength="240" placeholder="例如 123456789 987654321"></textarea>
            <small>群号只做本地筛选；机器人未加入的群会在开始时明确报错。</small>
          </label>
          <div class="ob-groups" id="ob-group-list"></div>
          <p class="ob-note" id="ob-groups-note"></p>
        </div>
        <div class="ob-card">
          <h4>运行方式</h4>
          <label class="ob-check"><input type="radio" name="ob-mode" value="observe"> <span>观察：接收并筛选群消息，不调用模型、不发言。</span></label>
          <label class="ob-check"><input type="radio" name="ob-mode" value="live"> <span>实际自动聊天：对“允许回复”的群调用模型并在群内发送。</span></label>
          <label class="ob-check" id="ob-cloud-row"><input type="checkbox" id="ob-cloud">
            <span>我授权把所选回复群的群消息交给当前模型服务商处理（可能产生费用）。此授权只覆盖上方选中的群。</span>
          </label>
          <p class="ob-note">群权限会写入现有控制器授权；持续群聊授权已存在时只追加目标回复群，不新建第二份 Token。</p>
        </div>
      </section>

      <section class="ob-panel" data-panel="4">
        <h3>人格卡</h3>
        <p class="ob-hint">群聊跟随你选定的当前人格卡。人物卡作为起点，自己的风格和已学记忆会继续保留。</p>
        <div class="ob-card">
          <div class="ob-personas" id="ob-personas"></div>
          <p class="ob-status" id="ob-persona-status"></p>
          <div class="ob-actions"><button class="ob-btn" type="button" id="ob-persona-manage">管理或导入人格卡</button></div>
        </div>
        <p class="ob-note">切换人物卡不改变模型、QQ、群权限或预算。自主成长模式会结合交流和反馈逐步形成自己的表达偏好。</p>
      </section>

      <section class="ob-panel" data-panel="5">
        <h3>开始</h3>
        <p class="ob-hint">下面是要写入现有配置的摘要。点击“连接并开始群聊”后，Fabula 会依次检查模型、准备 SnowLuma、确认 QQ、写入群权限、启动驱动。</p>
        <div class="ob-card"><dl class="ob-summary" id="ob-summary"></dl></div>
        <div class="ob-card">
          <h4>启动进度</h4>
          <ul class="ob-progress" id="ob-progress"></ul>
          <p class="ob-status" id="ob-run-status"></p>
          <div id="ob-blockers"></div>
          <div class="ob-actions">
            <button class="ob-btn" type="button" id="ob-stop">停止</button>
            <button class="ob-btn" type="button" id="ob-resume" hidden>恢复上次运行</button>
            <button class="ob-btn" type="button" id="ob-retry" hidden>重试</button>
          </div>
          <p class="ob-note" id="ob-verify-note">只有真实控制器进入运行后才会显示“群聊已启动”；消息收发是否实测通过会单独标注。</p>
        </div>
      </section>
    </div>
    <div class="ob-foot">
      <button class="ob-btn quiet" type="button" id="ob-help">打开组件与诊断</button>
      <span class="ob-spacer"></span>
      <span class="ob-status" id="ob-notice" role="status"></span>
      <button class="ob-btn" type="button" id="ob-back" hidden>上一步</button>
      <button class="ob-btn primary" type="button" id="ob-next">下一步</button>
      <button class="ob-btn primary" type="button" id="ob-start" hidden>连接并开始群聊</button>
    </div>`;
  document.body.append(dialog);

  const $ = id => document.getElementById(id);
  const notice = (text, kind = '') => { state.notice = text || ''; state.noticeKind = kind; renderNotice(); };
  function renderNotice() { const n = $('ob-notice'); n.textContent = state.notice; n.className = 'ob-status ' + state.noticeKind; }
  function setHint(id, text, kind = '') { const n = $(id); if (n) { n.textContent = text || ''; n.className = 'ob-status ' + kind; } }

  function parseGroups(raw) {
    return [...new Set(String(raw || '').split(/[\s,，;；]+/).map(v => v.trim()).filter(Boolean))]
      .filter(v => QQ_RE.test(v)).slice(0, 8);
  }
  function checkedReplies() {
    const groups = parseGroups($('ob-groups').value);
    return new Set([...state.replies].filter(group => groups.includes(group)));
  }
  function selectedMode() { return document.querySelector('input[name=ob-mode]:checked')?.value || 'observe'; }
  function groupList() {
    const replies = checkedReplies();
    const wrap = $('ob-group-list'); wrap.replaceChildren();
    const groups = parseGroups($('ob-groups').value);
    if (!groups.length) { wrap.append(Object.assign(document.createElement('p'), { className: 'ob-note', textContent: '先填写至少一个读取群号。' })); return groups; }
    for (const group of groups) {
      const row = document.createElement('div'); row.className = 'ob-group';
      const id = 'ob-reply-' + group;
      const b = document.createElement('b'); b.textContent = '群 ' + group;
      const label = document.createElement('label');
      const box = document.createElement('input'); box.type = 'checkbox'; box.id = id; box.dataset.group = group;
      box.checked = replies.has(group);
      box.addEventListener('change', () => {
        if (box.checked) state.replies.add(group); else state.replies.delete(group);
        renderGroupNote();
      });
      label.append(box, document.createTextNode('允许回复（调用模型并发言）'));
      row.append(b, label); wrap.append(row);
    }
    renderGroupNote(); return groups;
  }
  function renderGroupNote() {
    const groups = parseGroups($('ob-groups').value), replies = checkedReplies();
    const leak = replies.size && groups.some(g => !replies.has(g));
    $('ob-groups-note').textContent = replies.size
      ? '读取 ' + groups.length + ' 个群；允许回复 ' + replies.size + ' 个。' + (leak ? '其余群仅本地读取，不会把原文转发到回复群。' : '')
      : '未选择回复群：只能观察，不会调用模型。';
  }

  function renderSteps() {
    for (const b of document.querySelectorAll('#ob-steps button')) {
      b.setAttribute('aria-current', Number(b.dataset.step) === state.step ? 'step' : 'false');
      b.toggleAttribute('data-completed', state.completed.has(Number(b.dataset.step)));
      b.disabled = state.busy || Number(b.dataset.step) === 5 && state.step < 5;
    }
    for (const panel of document.querySelectorAll('.ob-panel')) panel.toggleAttribute('data-active', Number(panel.dataset.panel) === state.step);
    $('ob-back').hidden = false;
    $('ob-back').disabled = state.step === 1 || state.busy;
    $('ob-next').hidden = state.step === 5;
    $('ob-next').disabled = state.busy;
    $('ob-start').hidden = state.step !== 5;
    $('ob-next').textContent = state.step === 4 ? '下一步：核对并开始' : '下一步';
    $('ob-close').textContent = state.status?.phase === 'ready' ? '返回主界面' : '稍后再说';
  }

  function renderManaged() {
    const s = state.status || {};
    const managed = s.managed || {};
    $('ob-managed-takeover').hidden=!s.connection_conflict;
    const parts = [];
    if (managed.phase_label || managed.phase) parts.push(managed.phase_label || managed.phase);
    if (managed.message) parts.push(managed.message);
    if (managed.account) parts.push('QQ ' + managed.account);
    setHint('ob-managed', parts.join(' · ') || '尚未读取组件状态。', ['ready', 'idle'].includes(managed.phase) ? '' : managed.phase === 'error' ? 'err' : 'warn');
    $('ob-managed-folder').textContent = managed.folder ? '受管位置：' + managed.folder : (managed.consent_current ? '' : '首次接入需要勾选协议；组件随 Fabula 分发，也可复用本机已有安装。');
    const choices = managed.selection_required && Array.isArray(managed.choices) ? managed.choices : [];
    const box = $('ob-managed-choices');
    box.hidden = !choices.length;
    if (choices.length) {
      const select = $('ob-choice'), previous = select.value;
      select.replaceChildren();
      const head = document.createElement('option'); head.value = ''; head.textContent = '请选择 QQ 进程'; select.append(head);
      for (const choice of choices) {
        const option = document.createElement('option'); option.value = choice.id;
        option.disabled = choice.selectable === false;
        option.textContent = (choice.account_label || choice.account || '账号待验证') + ' · PID ' + choice.pid + ' · ' + (choice.path || '');
        select.append(option);
      }
      const selectable = choices.filter(choice => choice.selectable !== false);
      select.value = selectable.some(c => c.id === previous) ? previous : (selectable.length === 1 ? selectable[0].id : '');
    }
    const consent = !!(managed.consent_current);
    $('ob-terms').checked = consent || state.termsChecked;
    $('ob-terms').disabled = consent;
    $('ob-terms-row').hidden = false;
    const bot = s.bot_qq || managed.account || '';
    $('ob-bot').value = bot;
    if (!bot) $('ob-bot').placeholder = '登录后自动读取';
  }

  function renderPersonas() {
    const wrap = $('ob-personas'); wrap.replaceChildren();
    if (state.personaErr) { wrap.append(Object.assign(document.createElement('p'), { className: 'ob-note err', textContent: state.personaErr })); return; }
    if (!state.personas) { wrap.append(Object.assign(document.createElement('p'), { className: 'ob-note', textContent: '正在读取人格卡…' })); return; }
    const rows = state.personas.personas || [];
    if (!rows.length) { wrap.append(Object.assign(document.createElement('p'), { className: 'ob-note', textContent: '尚未导入人格卡；可先用现有默认人格，或打开人格管理导入。' })); return; }
    for (const card of rows) {
      const button = document.createElement('button'); button.type = 'button'; button.className = 'ob-persona';
      button.setAttribute('aria-pressed', String(card.id === state.persona));
      const name = document.createElement('b'); name.textContent = card.name || card.id;
      const note = document.createElement('span'); note.textContent = card.summary || (card.active ? '当前人格' : card.id);
      button.append(name, note);
      button.onclick = () => choosePersona(card);
      wrap.append(button);
    }
  }
  async function choosePersona(card) {
    state.persona = card.id;
    renderPersonas(); renderSummary();
    if (card.active) { setHint('ob-persona-status', '已是当前人格。', 'ok'); return; }
    setHint('ob-persona-status', '正在切换当前人格…');
    try {
      await adminRequest('personas/' + encodeURIComponent(card.id) + '/activate', 'POST', {});
      for (const row of state.personas?.personas || []) row.active = row.id === card.id;
      renderPersonas();
      setHint('ob-persona-status', '已切换为当前人格，群聊启动后会实际使用。', 'ok');
    } catch (error) {
      setHint('ob-persona-status', '人格切换未完成：' + error.message + '；仍会在启动时写入已选人格，若无效会明确报错。', 'err');
    }
  }

  function currentValues() {
    return {
      provider: $('ob-provider').value,
      api_base: $('ob-base').value.trim() || (providerOption().dataset.base || ''),
      model: $('ob-model').value.trim() || DEFAULT_MODEL,
      api_key: $('ob-key').value.trim(),
      model_vision: !!$('ob-vision').checked,
      auto_collect_stickers: !!$('ob-auto-stickers').checked,
      bot_qq: $('ob-bot').value.trim(),
      admin_qq: $('ob-admin').value.trim(),
      groups: parseGroups($('ob-groups').value),
      reply_groups: [...checkedReplies()],
      mode: selectedMode(),
      cloud_approved: !!$('ob-cloud').checked,
      persona_id: state.persona || '',
      accept_terms: !!$('ob-terms').checked,
    };
  }

  function renderSummary() {
    const v = currentValues(), s = state.status || {}, managed = s.managed || {};
    const rows = [
      ['模型', (v.model || '未填写') + ' · ' + v.api_base],      ['API Key', $('ob-key').value.trim() ? '本次填写（保存后不回显）' : (s.settings?.has_api_key ? '已保存' : '未填写')],
      ['模型看图', v.model_vision ? '已允许' : '关闭'],
      ['自动保存表情', v.auto_collect_stickers ? '已允许，保存到本地' : '关闭'],
      ['机器人 QQ', v.bot_qq || '等待 SnowLuma 登录'],
      ['管理 QQ', v.admin_qq || '未填写'],
      ['读取群', v.groups.join('、') || '未填写'],
      ['允许回复', v.reply_groups.join('、') || '无（仅观察）'],
      ['运行方式', v.mode === 'live' ? '实际自动聊天' : '观察（不调用模型）'],
      ['云处理授权', v.mode === 'live' ? (v.cloud_approved ? '已确认（可能产生费用）' : '未确认') : '不适用'],
      ['人格卡', state.personas?.personas?.find(p => p.id === state.persona)?.name || v.persona_id || '沿用当前人格'],
      ['SnowLuma', [managed.phase_label, managed.message, managed.folder].filter(Boolean).join(' · ') || '待检查'],
    ];
    const dl = $('ob-summary'); dl.replaceChildren();
    for (const [key, value] of rows) {
      const dt = document.createElement('dt'); dt.textContent = key;
      const dd = document.createElement('dd'); dd.textContent = value;
      dl.append(dt, dd);
    }
  }

  function renderProgress() {
    const list = $('ob-progress'); list.replaceChildren();
    const steps = state.status?.steps || [];
    const marks = { pending: '·', running: '›', waiting: '…', done: '✓', failed: '✕', cancelled: '–' };
    const labels = { pending: '未开始', running: '进行中', waiting: '等待', done: '完成', failed: '失败', cancelled: '已取消' };
    if (!steps.length) {
      list.append(Object.assign(document.createElement('li'), { textContent: '尚未开始；点击下方按钮后显示真实步骤。' }));
      return;
    }
    for (const step of steps) {
      const li = document.createElement('li'); li.dataset.state = step.state || 'pending';
      const mark = document.createElement('span'); mark.className = 'ob-mark'; mark.textContent = marks[step.state] || '·';
      const text = document.createElement('div');
      const title = document.createElement('b'); title.textContent = step.label || step.id;
      const sub = document.createElement('small'); sub.textContent = (step.state === 'done' ? '' : (labels[step.state] || '') + ' ') + (step.message || '');
      text.append(title, sub);
      li.append(mark, text); list.append(li);
    }
  }

  function renderRun() {
    const s = state.status || {}, managed = s.managed || {};
    const phase = s.phase || 'idle';
    renderProgress();
    const blockers = Array.isArray(s.blockers) ? s.blockers : [];
    const box = $('ob-blockers'); box.replaceChildren();
    for (const blocker of blockers) {
      const p = document.createElement('p'); p.className = 'ob-note warn';
      p.textContent = (blocker.message || blocker.code || '受阻') + (blocker.reason ? '：' + blocker.reason : '');
      box.append(p);
    }
    let text = '', kind = '';
    if (state.busy) text = '正在提交…';
    else if (phase === 'running') text = '正在接入：' + (managed.phase_label || managed.phase || '进行中') + (managed.message ? '。' + managed.message : '');
    else if (phase === 'ready') { text = '群聊已启动（消息收发待验证）。'; kind = 'ok'; }
    else if (phase === 'blocked') { text = '群聊已启动，但存在需要手动处理的阻塞；未发送的消息不会补发。'; kind = 'warn'; }
    else if (phase === 'stopped') { text = '已停止；已保存的配置、凭据、群权限、人格与记忆均保留。'; kind = 'warn'; }
    else if (phase === 'failed') {
      const failure = s.failure || {};
      text = (failure.message || '接入未完成') + (s.next_action?.label ? '。下一步：' + s.next_action.label : '。');
      kind = 'err';
    } else if (phase === 'idle') text = '尚未开始。确认上方摘要后点击“连接并开始群聊”。';
    $('ob-run-status').textContent = text;
    $('ob-run-status').className = 'ob-status ' + kind;
    $('ob-stop').hidden = !['running', 'ready', 'blocked', 'waiting'].includes(phase);
    $('ob-resume').hidden = !(phase === 'stopped' || s.existing?.stopped || s.next_action?.action === 'resume');
    $('ob-retry').hidden = !(phase === 'failed' && s.failure?.retryable !== false);
    $('ob-start').disabled = state.busy;
    $('ob-start').textContent = state.busy ? '正在提交…' : phase === 'running' ? '查看当前进度' : '连接并开始群聊';
    $('ob-verify-note').textContent = phase === 'ready'
      ? '控制器已真实运行。消息收发是否实测通过取决于当前 QQ 与目标群；未实测时按“待验证”显示，不伪造已发送。'
      : '只有真实控制器进入运行后才会显示“群聊已启动”；消息收发是否实测通过会单独标注。';
    renderSummary();
  }

  function render() {
    renderSteps(); renderManaged(); renderPersonas(); renderRun(); renderNotice();
    if (state.step === 3) { groupList(); }
  }

  function providerOption() {
    return $('ob-provider').selectedOptions[0] || $('ob-provider').options[0];
  }

  function syncProvider(presetOnly) {
    const option = providerOption();
    const base = option.dataset.base || '';
    const models = (option.dataset.models || '').split(',').filter(Boolean);
    $('ob-base-row').hidden = false;
    if (presetOnly && base) $('ob-base').value = base;
    const list = $('ob-models');
    list.innerHTML = '';
    for (const name of models) {
      const item = document.createElement('option');
      item.value = name; list.append(item);
    }
    const capability = state.status?.settings?.model_status;
    const note = $('ob-model-capability');
    if (capability?.ok) {
      const caps = capability.capabilities || {};
      note.textContent = '能力：文本' + (caps.vision ? ' · 图片' : ' · 未声明图片') +
        ' · 工具' + (caps.tool_choice === 'auto_only' ? '（仅自动选择）' : '') +
        ' · JSON' + (caps.json_mode ? '' : ' 需本地校验') +
        (caps.thinking === 'forced' ? ' · 强制思考' : '');
    } else {
      note.textContent = '模型列表只是建议；也可以直接填写账号可用的型号。';
    }
  }

  function fillFromStatus(s) {
    if (!s) return;
    const settings = s.settings || {}, existing = s.existing || {};
    const base = settings.api_base || DEFAULT_BASE;
    $('ob-base').value = base;
    const known = [...$('ob-provider').options].find(o => o.dataset.base && base.startsWith(o.dataset.base));
    $('ob-provider').value = settings.provider || (known ? known.value : 'custom');
    syncProvider(false);
    $('ob-model').value = settings.model || DEFAULT_MODEL;
    $('ob-key').value = '';
    $('ob-key').placeholder = settings.has_api_key ? '已保存；留空表示不修改' : 'sk-…';
    $('ob-vision').checked = !!settings.model_vision;
    $('ob-auto-stickers').checked = !!settings.auto_collect_stickers;
    $('ob-admin').value = existing.admin_qq || '';
    $('ob-groups').value = (existing.groups || []).join(' ');
    $('ob-cloud').checked = !!existing.cloud_approved;
    state.replies = new Set(existing.reply_groups || []);
    const mode = existing.mode === 'live' ? 'live' : 'observe';
    for (const input of document.querySelectorAll('input[name=ob-mode]')) input.checked = input.value === mode;
    $('ob-cloud-row').hidden = mode !== 'live';
    state.persona = existing.persona_id || '';
    state.termsChecked = false;
    state.filled = true;
    groupList();
    $('ob-model-note').textContent = settings.configured
      ? '模型设置已存在；可修改后保存，或直接下一步复用。'
      : '尚未配置模型；至少需要 API 地址、Key 与模型名称。';
  }

  async function refreshStatus(options = {}) {
    try {
      const s = await request('start');
      state.status = s;
      if (!state.filled || options.refill) fillFromStatus(s);
      render();
      return s;
    } catch (error) {
      state.status = null;
      setHint('ob-managed', '本机接入状态读取失败：' + error.message, 'err');
      return null;
    }
  }

  async function loadPersonas() {
    if (state.personas) { renderPersonas(); return; }
    try {
      const data = await adminRequest('personas');
      state.personas = data; state.personaErr = '';
      if (!state.persona) state.persona = data.active_id || data.personas?.[0]?.id || '';
      renderPersonas(); renderSummary();
    } catch (error) {
      state.personaErr = '人格卡读取失败：' + error.message;
      renderPersonas();
    }
  }

  function go(step) {
    if (state.busy) return;
    if (step === 5) {
      if (!validateStep(1) || !validateStep(2) || !validateStep(3)) return;
      renderSummary();
    }
    state.step = step;
    notice('');
    render();
    dialog.querySelector('.ob-body').scrollTop = 0;
    const heading = dialog.querySelector('.ob-panel[data-active] h3');
    heading.setAttribute('tabindex', '-1');
    heading.focus({ preventScroll: true });
    if (step === 2) void refreshStatus();
    if (step === 3) { groupList(); renderSummary(); }
    if (step === 4) void loadPersonas();
    if (step === 5) { renderSummary(); renderRun(); }
  }

  function validateStep(step) {
    const v = currentValues();
    if (step === 1) {
      if (!v.model || !v.api_base) { notice('请填写模型名称与 API 地址。', 'err'); return false; }
      if (!v.api_key && !state.status?.settings?.has_api_key) { notice('请填写 API Key；已保存的 Key 留空即可。', 'err'); $('ob-key').focus(); return false; }
      return true;
    }
    if (step === 2) {
      if (!v.admin_qq || !QQ_RE.test(v.admin_qq)) { notice('请填写 5–12 位数字的管理 QQ。', 'err'); $('ob-admin').focus(); return false; }
      if (v.bot_qq && v.admin_qq === v.bot_qq) { notice('管理 QQ 不能与机器人 QQ 相同。', 'err'); return false; }
      return true;
    }
    if (step === 3) {
      if (!v.groups.length) { notice('请填写至少一个读取群号。', 'err'); return false; }
      if (v.reply_groups.some(g => !v.groups.includes(g))) { notice('允许回复的群必须同时是读取范围内的群。', 'err'); return false; }
      if (v.mode === 'live' && !v.reply_groups.length) { notice('实际自动聊天需要至少一个允许回复的群。', 'err'); return false; }
      if (v.mode === 'live' && !v.cloud_approved) { notice('实际自动聊天需要确认云处理授权（可能产生费用）。', 'err'); return false; }
      return true;
    }
    return true;
  }

  function next() {
    if (!validateStep(state.step)) return;
    state.completed.add(state.step);
    if (state.step === 4) { go(5); return; }
    go(Math.min(5, state.step + 1));
  }
  function back() { if (state.step > 1) go(state.step - 1); }

  async function start() {
    if (state.busy) return;
    if (!validateStep(1) || !validateStep(2) || !validateStep(3)) { state.step = 1; render(); return; }
    const v = currentValues(), s = state.status || {};
    const body = {
      bot_qq: v.bot_qq, admin_qq: v.admin_qq, groups: v.groups, reply_groups: v.reply_groups,
      mode: v.mode, cloud_approved: v.cloud_approved, persona_id: v.persona_id,
    };
    if (!s.settings?.configured || v.provider !== (s.settings?.provider || '')) body.provider = v.provider;
    if (!s.settings?.configured || v.api_base !== (s.settings?.api_base || '')) body.api_base = v.api_base;
    if (!s.settings?.configured || v.model !== (s.settings?.model || '')) body.model = v.model;
    if (v.api_key) body.api_key = v.api_key;
    if (v.model_vision !== !!s.settings?.model_vision) body.model_vision = v.model_vision;
    if (v.auto_collect_stickers !== !!s.settings?.auto_collect_stickers) body.auto_collect_stickers = v.auto_collect_stickers;
    if (v.accept_terms && !s.managed?.consent_current) body.accept_terms = true;
    state.busy = true; notice('正在提交；已保存的输入与配置会在失败后保留。'); render();
    try {
      const result = await request('start', 'POST', body);
      state.status = result;
      if (result.reused) notice('当前运行状态已复用，未重复启动。', 'ok');
      else notice('接入已开始；下方显示真实步骤。');
      if (result.phase && result.phase !== 'failed') state.autoUsed = true;
      if (result.phase === 'ready') {
        try { await saveDismissed(); }
        catch (error) { notice('接入已完成，但未能保存引导偏好：' + error.message, 'warn'); }
      }
      if (result.settings?.configured) { state.filled = false; fillFromStatus(result); }
      render();
    } catch (error) {
      notice('提交失败：' + error.message + '；输入已保留，可直接重试。', 'err');
    } finally {
      state.busy = false; render();
      void refreshStatus();
    }
  }

  async function runAction(path, body = {}, label = '') {
    if (state.busy) return;
    state.busy = true; notice(label || '正在执行…'); render();
    try {
      const result = await request(path, 'POST', body);
      state.status = result; notice('操作已完成。', 'ok');
    } catch (error) {
      notice('操作未完成：' + error.message, 'err');
    } finally {
      state.busy = false; render();
      void refreshStatus();
    }
  }

  function openQQ() {
    if (window.chrome?.webview?.postMessage) {
      window.chrome.webview.postMessage('tulpa-open-qq');
      notice('已请求打开桌面 QQ；登录后本页会自动更新。');
    } else {
      notice('当前环境不能直接打开 QQ；请手动打开桌面 QQ 并登录同一账号，然后回到本页重试。', 'warn');
    }
  }

  function openComponents() {
    close();
    if (window.TulpaAdminHome) window.TulpaAdminHome.navigate('qq');
    else window.dispatchEvent(new CustomEvent('tulpa-open-settings', { detail: { section: 'onebot' } }));
  }

  function openPersonas() {
    close();
    if (window.TulpaAdminHome) window.TulpaAdminHome.navigate('personas');
    else document.getElementById('open-personas')?.click();
  }

  function openExternal() {
    close();
    const trigger = document.getElementById('open-mcp');
    if (trigger) { trigger.click(); return; }
    window.dispatchEvent(new CustomEvent('tulpa-open-settings', { detail: { section: 'mcp' } }));
  }

  // ---- events ---------------------------------------------------------
  for (const button of document.querySelectorAll('#ob-steps button')) button.onclick = () => {
    const step = Number(button.dataset.step);
    if (step === 5 && state.step < 5) { next(); return; }
    go(step);
  };
  $('ob-close').onclick = async () => {
    const button = $('ob-close');
    button.disabled = true;
    try { await saveDismissed(); close(); }
    catch (error) { notice('未能记住“稍后再说”：' + error.message + '；请重试。', 'err'); }
    finally { button.disabled = false; }
  };
  $('ob-back').onclick = back;
  $('ob-next').onclick = next;
  $('ob-start').onclick = () => void start();
  $('ob-stop').onclick = () => {
    if (!confirm('停止当前接入与群聊驱动？已保存的模型、凭据、群权限、人格与记忆都会保留。')) return;
    void runAction('start/stop', {}, '正在停止…');
  };
  $('ob-resume').onclick = () => {
    if (!confirm('恢复上次运行，继续使用已保存的群权限与人格？急停与分范围暂停仍独立生效，不会自动解除。')) return;
    void runAction('start/resume', {}, '正在恢复…');
  };
  $('ob-retry').onclick = () => void start();
  $('ob-provider').onchange = () => {
    syncProvider(true);
    renderSummary();
  };
  $('ob-groups').addEventListener('input', () => { groupList(); });
  for (const input of document.querySelectorAll('input[name=ob-mode]')) input.addEventListener('change', () => {
    $('ob-cloud-row').hidden = selectedMode() !== 'live';
    renderSummary();
  });
  $('ob-cloud').addEventListener('change', renderSummary);
  $('ob-admin').addEventListener('input', renderSummary);
  $('ob-bot').addEventListener('input', renderSummary);
  $('ob-model').addEventListener('input', renderSummary);
  $('ob-key').addEventListener('input', renderSummary);
  $('ob-vision').addEventListener('change', renderSummary);
  $('ob-auto-stickers').addEventListener('change', renderSummary);
  $('ob-terms').addEventListener('change', () => { state.termsChecked = $('ob-terms').checked; });
  $('ob-open-qq').onclick = openQQ;
    $('ob-managed-retry').onclick = () => void runAction('connection/repair', {accept_terms:$('ob-terms').checked}, '正在修复 QQ 连接…');
    $('ob-managed-reset').onclick = () => {
      if(confirm('只重建本副本的 QQ 连接，可能需要重新登录；模型、人格、记忆、群权限、账本和暂停／急停都会保留。继续？'))
        void runAction('connection/reset', {accept_terms:$('ob-terms').checked}, '正在重建 QQ 连接…');
    };
    $('ob-managed-takeover').onclick = () => {
      if(confirm('将有序退出旧 Fabula 并由当前副本接管 QQ 连接，保存的资料和 QQ 不会删除。继续？'))
        void runAction('connection/takeover', {accept_terms:$('ob-terms').checked}, '正在等待旧实例有序退出…');
    };
  $('ob-bind').onclick = () => {
    const choice = $('ob-choice').value;
    if (!choice) { notice('请选择要绑定的 QQ 进程。', 'err'); return; }
    void runAction('snowluma/managed/select', { choice_id: choice }, '正在绑定 QQ…');
  };
  $('ob-import').onclick = openComponents;
  $('ob-open-external').onclick = openExternal;
  $('ob-persona-manage').onclick = openPersonas;
  $('ob-help').onclick = openComponents;

  // ---- open / poll -----------------------------------------------------
  function startPolling() {
    stopPolling();
    state.timer = setInterval(() => {
      if (!dialog.open || document.hidden || state.busy) return;
      void refreshStatus().then(() => {
        if (state.step === 5) renderRun();
      });
    }, 2200);
  }
  function stopPolling() { if (state.timer) { clearInterval(state.timer); state.timer = null; } }
  // Esc / 原生关闭等任何关闭方式都要停掉 2.2 秒轮询，避免弹窗关闭后继续请求。
  dialog.addEventListener('close', stopPolling);

  function open(status) {
    state.openEpoch++;
    if (dialog.open) return;
    state.autoUsed = true;
    state.step = 1;
    state.completed.clear();
    notice('');
    if (status) { state.status = status; state.filled = false; fillFromStatus(status); }
    else { state.filled = false; }
    render();
    dialog.showModal();
    if (!status) void refreshStatus({ refill: true });
    else render();
    void loadPersonas();
    startPolling();
  }
  function close() { state.openEpoch++; stopPolling(); if (dialog.open) dialog.close(); }

  async function consider(status, product) {
    if (state.autoUsed || !status || !product?.installed || product.acceptance_mode) return;
    const groups = status.existing?.groups || [];
    if (!status.settings?.configured || !groups.length) {
      state.autoUsed = true;
      const epoch = state.openEpoch;
      let prefs;
      try { prefs = await request('ui-preferences', 'GET', undefined, '/api/'); }
      catch { return; } // Keep the manual settings entry usable if preferences cannot be read.
      if (prefs.onboarding_dismissed === true || epoch !== state.openEpoch) return;
      setTimeout(() => { if (!dialog.open && epoch === state.openEpoch) open(status); }, 600);
    }
  }

  function mount(host) {
    const old = host.querySelector('#fp-onboarding'); if (old) old.remove();
    const section = document.createElement('section');
    section.className = 'fp-custom ob-page'; section.id = 'fp-onboarding';
    section.innerHTML = `<h2>首次引导</h2>
      <p class="fp-note">五步完成模型、SnowLuma、QQ 与目标群、群权限、人格卡和启动。已有配置会回填；失败保留输入并可从失败步骤重试。</p>
      <div class="ah-card"><h4>当前接入状态</h4><p id="ob-page-status" class="ah-muted">正在读取…</p>
      <div class="ah-grid" style="margin-top:8px">
        <button class="ah-entry" type="button" id="ob-page-open"><b>打开五步引导</b><span>模型 · QQ 与群 · 权限 · 人格卡 · 开始</span></button>
        <button class="ah-entry" type="button" id="ob-page-components"><b>组件与诊断</b><span>SnowLuma 受管位置 · 运行状态 · 失败原因</span></button>
      </div></div>
      <div class="ah-card"><h4>说明</h4>
      <p class="ah-muted">“群聊已启动”只在真实控制器进入运行后显示；消息收发是否实测通过会单独标注为待验证。停止、暂停与急停仍由现有运行控制体系负责。</p></div>`;
    host.append(section);
    const status = section.querySelector('#ob-page-status');
    request('start').then(s => {
      state.status = s;
      const managed = s.managed || {};
      status.textContent = [
        s.settings?.configured ? '模型已配置（' + (s.settings.model || '') + '）' : '模型未配置',
        s.existing?.groups?.length ? '读取群 ' + s.existing.groups.join('、') : '未设置读取群',
        '回复群 ' + ((s.existing?.reply_groups || []).join('、') || '无'),
        s.phase === 'ready' ? '群聊已启动（消息收发待验证）' : '未运行或未完成',
        managed.phase_label ? 'SnowLuma：' + managed.phase_label : '',
        managed.folder ? '受管位置：' + managed.folder : '',
      ].filter(Boolean).join(' · ');
    }).catch(error => { status.textContent = '接入状态读取失败：' + error.message; });
    section.querySelector('#ob-page-open').onclick = () => open();
    section.querySelector('#ob-page-components').onclick = openComponents;
    return section;
  }

  window.TulpaOnboarding = { open, close, consider, mount, refresh: refreshStatus };
})();
