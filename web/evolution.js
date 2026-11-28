'use strict';
/* 人格变化与可修订的本机评价；生成和发送仍由原有控制器管理。 */
(() => {
  const el = (tag, text, cls) => { const n = document.createElement(tag); if (text !== undefined && text !== null) n.textContent = text; if (cls) n.className = cls; return n; };
  const pct = value => Math.round((Number(value) || 0) * 100);
  const signed = value => (Number(value) > 0 ? '+' : '') + (Math.round((Number(value) || 0) * 100) / 100);
  const fmtTime = ts => ts ? new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false }) : '—';
  const kinds = { direct_insult: '直接冲突', direct_praise: '直接夸她', apology: '道歉', explanation: '解释', direct_distress: '对方表达难受', group_negative: '群里负面', group_positive: '群里正面', question: '提问', repair_success: '修复成功', task_success: '任务成功', task_failure: '任务失败' };
  const repairs = { calm: '平静', ruptured: '刚有冲突', repairing: '正在缓和', resolved: '已缓和', cooling: '冷却中' };
  const dims = { warmth: '热情', exploration: '探索', empathy: '共情', orderliness: '条理' };
  let host = null, group = '', days = 7, contact = '';

  async function api() {
    const params = new URLSearchParams({ days: String(days) });
    if (group) params.set('group', group);
    if (contact) params.set('contact', contact);
    const r = await fetch('/api/evolution?' + params.toString(), { cache: 'no-store', headers: { Accept: 'application/json' }, signal: AbortSignal.timeout(20000) });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '请求未完成（HTTP ' + r.status + '）');
    return data;
  }

  function card(title) { const box = el('section', undefined, 'ev-card'); if (title) box.append(el('h3', title)); return box; }
  function metric(label, value, hint) { const box = el('div', undefined, 'ev-metric'); box.append(el('b', value), el('span', label)); if (hint) box.append(el('small', hint)); return box; }
  function bar(label, value, max, cls) {
    const row = el('div', undefined, 'ev-bar-row');
    row.append(el('span', label, 'ev-bar-label'));
    const track = el('div', undefined, 'ev-bar-track');
    const fill = el('div', undefined, 'ev-bar-fill ' + (cls || ''));
    fill.style.width = (max > 0 ? Math.min(100, Math.round(value / max * 100)) : 0) + '%';
    track.append(fill); row.append(track, el('span', String(value), 'ev-bar-count'));
    return row;
  }

  function renderHeader(data) {
    const box = card('先选一个群');
    const select = el('select'); select.setAttribute('aria-label', '选择群');
    for (const id of data.groups || []) { const option = el('option', id); option.value = id; if (id === data.group) option.selected = true; select.append(option); }
    select.onchange = () => { group = select.value; load(); };
    const range = el('select'); range.setAttribute('aria-label', '统计天数');
    for (const n of [7, 14, 30]) { const option = el('option', '最近 ' + n + ' 天'); option.value = String(n); if (n === days) option.selected = true; range.append(option); }
    range.onchange = () => { days = Number(range.value); load(); };
    const row = el('div', undefined, 'ev-controls');
    const one = el('label', '群 '); one.append(select); const two = el('label', '范围 '); two.append(range);
    const refresh = el('button', '刷新学习状态', 'ev-refresh'); refresh.type = 'button'; refresh.onclick = () => load();
    row.append(one, two, refresh); box.append(row);if(!(data.groups||[]).length){select.disabled=true;box.append(el('p','请先设置允许回复的群。','ev-note'));const setup=el('button','去设置获准群','ah-btn primary');setup.type='button';setup.onclick=()=>window.TulpaAdminHome.navigate('controller');box.append(setup);}
    box.append(el('p', '查看成长记忆和情绪原因；下方可以单独保存或修订人工评价。', 'ev-note'));
    return box;
  }

  function renderProfile(data) {
    const box = card('四维与自动漂移已停用');
    box.append(el('p', '人格以人格卡为准；四维和自动漂移已停用，不再影响语气、接话或表情。下方成长记忆仍然生效。', 'ev-note'));
    return box;
  }

  function renderExpression(data) {
    const box = card('自动表达适应已停用');
    box.append(el('p', '系统不再按群自动调整表达统计；显式成长记忆仍会作为参考。', 'ev-note'));
    return box;
  }

  function renderGrowth(data) {
    const box = card('逐渐形成的自己的风格');
    const growth = data.growth || {};
    const names = { style: '表达风格', preference: '自己的偏好', interaction: '相处方式', interest: '兴趣' };
    const list = growth.insights || [];
    const learning = growth.learning;
    if (learning) {
      const labels = { collecting: '正在积累', ready: '已满足整理条件', waiting: '等待下一次检查', running: '正在整理', blocked: '学习已暂停' };
      const status = el('div', undefined, 'ev-status'); status.dataset.state = learning.state;
      status.setAttribute('role', 'status');
      status.append(el('b', labels[learning.state] || '学习状态待确认'), el('p', learning.message || '', 'ev-note'));
      const progress = el('div', undefined, 'ev-grid');
      progress.append(metric('待整理交流', String(learning.pending_exchanges || 0), '已确认发出的回复'),
        metric('新相关反馈', String(learning.pending_feedback || 0), '明确对应自己的回复'),
        metric('新人工评价', String(learning.pending_reviews || 0), '包括修订和撤回'));
      if (growth.weekly) progress.append(
        metric('本周整理消耗', String(growth.weekly.tokens || 0), '有回执的整理请求 token'),
        metric('本周有效反馈', String(growth.weekly.feedback || 0), '可用于修订的具体评价'),
        metric('可用偏好', String(growth.weekly.usable_insights || 0), '通过来源与注入门槛'));
      status.append(progress);
      const threshold = Math.max(1, Number(learning.min_exchanges) || 8);
      const minutes = Math.max(1, Math.ceil((Number(learning.interval_seconds) || 900) / 60));
      status.append(el('p', '累计 ' + threshold + ' 次新交流，或收到相关反馈、人工评价后可整理；两次整理至少间隔 ' + minutes + ' 分钟。', 'ev-note'));
      if (learning.state === 'collecting') status.append(el('p', '还需 ' + (learning.remaining_exchanges || 0) + ' 次新交流；新的相关反馈也可触发整理。', 'ev-note'));
      if (learning.next_attempt_at) status.append(el('p', '满足学习条件后，最早再次检查：' + fmtTime(learning.next_attempt_at) + '。', 'ev-note'));
      if (learning.action) status.append(el('p', learning.action, 'ev-note'));
      box.append(status);
    }
    box.append(el('p', '已积累 ' + (growth.exchanges || 0) + ' 次交流、' + (growth.feedback || 0) + ' 条相关反馈。' + (growth.last_reflection ? '最近整理：' + fmtTime(growth.last_reflection) : '有足够的新交流或明确反馈后会整理。'), 'ev-note'));
    if (!list.length) box.append(el('p', '还没有形成稳定的风格记忆。她可以主动记下自己的选择，也会从实际交流中逐步总结。', 'ev-note'));
    for (const item of list) {
      const row = el('div', undefined, 'ev-row');
      const label = item.source_valid === false ? '来源待核验，已停止使用'
        : item.origin === 'self' ? '自己的选择' : item.usable === false ? '待验证观察，暂不引导回复' : Number(item.confidence) >= .7 ? '有评价支持' : '仍在尝试';
      row.append(el('b', names[item.kind] || item.kind), el('span', item.summary), el('span', label, 'ev-tag'));
      let evidence = {};
      try { evidence = typeof item.evidence === 'string' ? JSON.parse(item.evidence) : item.evidence || {}; } catch (_) { /* Old entries may lack structured references. */ }
      const exchanges = Array.isArray(evidence?.exchange_ids) ? evidence.exchange_ids.length : 0;
      const feedback = Array.isArray(evidence?.feedback_ids) ? evidence.feedback_ids.length : 0;
      if (exchanges || feedback) row.append(el('span', '依据 ' + exchanges + ' 次交流、' + feedback + ' 条相关反馈', 'ev-note'));
      if (item.updated) row.append(el('span', '更新于 ' + fmtTime(item.updated) + ' · 第 ' + (item.revision || 1) + ' 版', 'ev-note'));
      if (item.source_valid !== false) {
        const details=el('details',undefined,'ev-review');
        details.append(el('summary','评价这条观察'),reviewForm(data, { insight_id: item.id }));
        row.append(details);
      }
      box.append(row);
    }
    if (growth.last_run?.state === 'deferred') {
      const diagnostic = growth.last_run.diagnostic;
      const warning = el('div', undefined, 'ev-diagnostic'); warning.setAttribute('role', 'status');
      warning.append(el('b', '最近一次整理暂缓'), el('p', diagnostic?.message || '原有记忆和待学习的交流仍然保留。', 'ev-note'));
      if (diagnostic?.action) warning.append(el('p', diagnostic.action, 'ev-note'));
      box.append(warning);
    }
    if (growth.recent_runs?.length || growth.last_run?.diagnostic) {
      const details = el('details', undefined, 'ev-run-history'); details.append(el('summary', '最近整理与诊断'));
      const runs = growth.recent_runs?.length ? growth.recent_runs : [growth.last_run];
      for (const run of runs) {
        const row = el('div', undefined, 'ev-row');
        row.append(el('b', run.state === 'complete' ? '整理完成' : '整理暂缓'), el('span', fmtTime(run.created), 'ev-time'));
        if (run.diagnostic) {
          const d = run.diagnostic;
          row.append(el('span', d.stage_label + '：' + d.message, 'ev-note'),
            el('code', '诊断编号 ' + d.code + (d.http_status ? ' · HTTP ' + d.http_status : ''), 'ev-note'));
        }
        if (run.state === 'complete') row.append(el('span', run.usage_state === 'known'
          ? '本次已记录用量：' + (run.usage?.total_tokens ?? ((run.usage?.prompt_tokens || 0) + (run.usage?.completion_tokens || 0))) + ' tokens'
          : '本次用量未完整返回，请以用量账本为准。', 'ev-note'));
        details.append(row);
      }
      box.append(details);
    }
    box.append(el('p', growth.note || '风格可以修订，切换人物卡后继续保留。', 'ev-note'));
    return box;
  }

  const reviewTopics = ['回错人了', '插话太早', '记忆用错了'];

  function makeReviewForm(groupId, target, old, onSaved) {
    let current = old;
    let pending = null;
    let saving = false;
    const form = el('form', undefined, 'ev-review');
    const rating = el('select'); rating.setAttribute('aria-label', '评价');
    for (const [value, text] of [['neutral', '暂不评价'], ['helpful', '合适'], ['unhelpful', '需要调整']]) {
      const option = el('option', text); option.value = value; rating.append(option);
    }
    rating.value = old?.rating || 'neutral';
    const topic = el('select'); topic.setAttribute('aria-label', '需要纠正的问题');
    for (const label of ['', ...reviewTopics]) {
      const option = el('option', label || '选择需要纠正的问题（可选）');
      option.value = label; topic.append(option);
    }
    const storedComment = old?.comment || '';
    topic.value = reviewTopics.find(label => storedComment.startsWith('【' + label + '】')) || '';
    const comment = el('textarea'); comment.maxLength = 400; comment.rows = 2;
    comment.placeholder = '哪里合适，或希望她怎么调整'; comment.setAttribute('aria-label', '评价说明');
    comment.value = topic.value ? storedComment.slice(topic.value.length + 2).trimStart() : storedComment;
    function adjustLength() { comment.maxLength = topic.value ? 397 - topic.value.length : 400; }
    adjustLength();
    topic.onchange = () => {
      if (topic.value) rating.value = 'unhelpful';
      adjustLength();
    };
    rating.onchange = () => {
      if (rating.value !== 'unhelpful') topic.value = '';
      adjustLength();
    };
    const preferred = el('textarea'); preferred.maxLength = 500; preferred.rows = 2;
    preferred.placeholder = '可选：写一句更合适的回复供对照'; preferred.setAttribute('aria-label', '参考回复'); preferred.value = old?.preferred_reply || '';
    const save = el('button', current ? '保存评价修改' : '保存评价'); save.type = 'submit';
    const retire = el('button', '撤回这条评价'); retire.type = 'button'; retire.hidden = !current?.active;
    const status = el('p', old && !old.active ? '这条评价已撤回，可重新保存。' : '', 'ev-note'); status.setAttribute('role', 'status');
    async function submit(active) {
      if (saving) return;
      saving = true;
      const controls = [rating, topic, comment, preferred, save, retire];
      controls.forEach(control => { control.disabled = true; });
      try {
        const text = comment.value.trim();
        const annotation = topic.value ? '【' + topic.value + '】' + (text ? ' ' + text : '') : text;
        if (annotation.length > 400) throw new Error('评价说明超过 400 字。');
        const body = { group: groupId, ...target, rating: rating.value, comment: annotation,
          preferred_reply: preferred.value, active };
        if (current) {
          Object.assign(body, { review_id: current.id, revision: current.revision });
        } else {
          const key = JSON.stringify(body);
          if (pending?.key !== key) {
            const bytes = crypto.getRandomValues(new Uint8Array(16));
            pending = { key, submissionId: Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('') };
          }
          body.submission_id = pending.submissionId;
        }
        const response = await fetch('/api/evolution/reviews', { method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-ChatWeave-UI': '1' }, body: JSON.stringify(body), signal: AbortSignal.timeout(20000) });
        const value = await response.json().catch(() => ({}));
        if (!response.ok || value.saved !== true || !Number.isInteger(value.id) || !Number.isInteger(value.revision)) {
          throw new Error(typeof value.detail === 'string' ? value.detail : '保存未确认，请重试。');
        }
        current = { id: value.id, revision: value.revision, active: value.active ?? active };
        pending = null;
        save.textContent = '保存评价修改';
        retire.hidden = !current.active;
        status.textContent = current.active ? '评价已保存' : '这条评价已撤回，可重新保存。';
        if (onSaved) await onSaved();
      } catch (error) { status.textContent = error.message; }
      finally {
        saving = false;
        controls.forEach(control => { control.disabled = false; });
      }
    }
    form.onsubmit = event => { event.preventDefault(); submit(true); };
    retire.onclick = () => submit(false);
    form.append(rating);
    if (target.exchange_id !== undefined) form.append(topic);
    form.append(comment, preferred, save, retire, status);
    return form;
  }

  function reviewForm(data, target) {
    const review = (data.growth?.reviews || []).find(r => target.exchange_id !== undefined
      ? r.exchange_id === target.exchange_id : r.insight_id === target.insight_id);
    return makeReviewForm(data.group, target, review, load);
  }

  function renderReviews(data) {
    const box = card('评价最近的回复');
    box.append(el('p', '评价与参考回复可以随时修改或撤回。保存只记在本机，后台学习沿用原有开关；不会发送群消息。', 'ev-note'));
    const recent = data.growth?.recent_exchanges || [];
    if (!recent.length) box.append(el('p', '还没有可评价的已确认回复。', 'ev-note'));
    for (const item of recent) {
      const detail = el('details', undefined, 'ev-review-item');
      detail.append(el('summary', item.reply.slice(0, 70)), el('p', '对方：' + item.incoming), el('p', '她的回复：' + item.reply),
        reviewForm(data, { exchange_id: item.id }));
      box.append(detail);
    }
    return box;
  }

  function renderEvidence(data) {
    const box = card('人格为什么变了一点');
    const list = data.evidence || [];
    if (!list.length) { box.append(el('p', '最近还没有计入四维变化的证据；日常交流仍可逐步形成下面的风格与偏好记忆。', 'ev-note')); return box; }
    for (const item of list) {
      const row = el('div', undefined, 'ev-row');
      row.append(el('b', (dims[item.dimension] || item.dimension_label || item.dimension) + ' ' + signed(item.delta)), el('span', item.rule_id || '', 'ev-tag'), el('span', item.applied ? '已计入' : '待观察', 'ev-note'));
      row.append(el('span', fmtTime(item.created), 'ev-time'));
      box.append(row);
    }
    box.append(el('p', '同一方向至少 3 条证据、净变化达到 1 分才会计入；每天最多 ±0.5。', 'ev-note'));
    return box;
  }

  function renderEvents(data) {
    const box = card('最近的情绪事件');
    const list = data.events || [];
    if (!list.length) { box.append(el('p', '最近没有可解释的情绪事件。没有事件就不会改变情绪。', 'ev-note')); return box; }
    for (const item of list) {
      const row = el('div', undefined, 'ev-row');
      row.append(el('b', kinds[item.kind] || item.kind), el('span', signed(item.delta), 'ev-tag'), el('span', fmtTime(item.created), 'ev-time'));
      row.append(el('span', item.cause_text || '', 'ev-note'));
      box.append(row);
    }
    box.append(el('p', '每一条情绪变化都来自真实消息和固定规则，不使用随机心情。', 'ev-note'));
    return box;
  }

  function renderRepairs(data) {
    const box = card('对话修复');
    const list = data.repairs || [];
    if (!list.length) { box.append(el('p', '最近没有需要修复的对话。', 'ev-note')); return box; }
    for (const item of list) {
      const row = el('div', undefined, 'ev-row');
      row.append(el('b', 'QQ ' + (item.contact_id || '—')), el('span', repairs[item.state] || item.state, 'ev-tag'));
      row.append(el('span', '程度 ' + (item.severity || 0) + ' · 尝试 ' + (item.attempts || 0), 'ev-note'));
      row.append(el('span', item.note || '', 'ev-note'));
      box.append(row);
    }
    box.append(el('p', '修复状态只影响这一位和本群；不改权限、记忆或事实。对方道歉后还需要一次平静或正面互动才算缓和。', 'ev-note'));
    return box;
  }

  async function load() {
    if (!host) return;
    const body = host.querySelector('.ev-body');
    body.replaceChildren(el('p', '正在读取变化记录…', 'ev-note'));
    try {
      const data = await api();
      group = data.group || group;
      body.replaceChildren();
      if (data.empty) { body.append(renderHeader(data), el('p', data.note || '暂时没有可查看的群。', 'ev-note')); return; }
      body.append(renderHeader(data), renderProfile(data), renderGrowth(data), renderReviews(data), renderExpression(data),
        renderEvidence(data), renderEvents(data), renderRepairs(data), el('p', data.note || '', 'ev-note'));
    } catch (e) {
      body.replaceChildren(el('p', '暂时无法读取变化记录：' + e.message + '。未修改任何设置。', 'ev-note'));
    }
  }

  function mount(target) {
    host = target;
    const box = el('section', undefined, 'fp-custom ev-page');
    box.id = 'fp-evolution';
    box.append(el('h2', '人格与情绪变化'),
      el('p', '看看真实相处留下了哪些变化：逐渐形成的风格、自己的偏好、近期情绪和关系。', 'ev-note'));
    const body = el('div', undefined, 'ev-body');
    box.append(body);
    target.append(box);
    load();
    return box;
  }

  window.TulpaEvolution = {
    mount, refresh: load,
    replyReviewForm: ({ group, exchange_id, review }) => makeReviewForm(group, { exchange_id }, review),
  };
})();
