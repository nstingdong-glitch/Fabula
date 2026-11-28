'use strict';
/* 参与与关系统计：只读、面向新手，不改变任何设置。 */
(() => {
  const el = (tag, text, cls) => { const n = document.createElement(tag); if (text !== undefined && text !== null) n.textContent = text; if (cls) n.className = cls; return n; };
  const pct = value => value === undefined || value === null ? '—' : value + '%';
  const fmtTime = ts => ts ? new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false }) : '—';
  let host = null, currentGroup = '', currentDays = 7;

  async function api(query) {
    const r = await fetch('/api/admin/participation-stats' + (query || ''), {
      cache: 'no-store',
      headers: { 'Accept': 'application/json' },
      signal: AbortSignal.timeout(20000),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '请求未完成（HTTP ' + r.status + '）');
    return data;
  }

  function card(title) {
    const box = el('section', undefined, 'ps-card');
    if (title) box.append(el('h3', title));
    return box;
  }

  function metric(label, value, hint) {
    const box = el('div', undefined, 'ps-metric');
    box.append(el('b', value), el('span', label));
    if (hint) box.append(el('small', hint));
    return box;
  }

  function bar(label, count, max, cls) {
    const row = el('div', undefined, 'ps-bar-row');
    row.append(el('span', label, 'ps-bar-label'));
    const track = el('div', undefined, 'ps-bar-track');
    const fill = el('div', undefined, 'ps-bar-fill ' + (cls || ''));
    fill.style.width = (max > 0 ? Math.min(100, Math.round(count / max * 100)) : 0) + '%';
    track.append(fill);
    row.append(track, el('span', String(count), 'ps-bar-count'));
    return row;
  }

  function renderSummary(data) {
    const box = card('最近这段时间，她参与得怎么样');
    const s = data.summary || {};
    if (data.attention_enabled === false) {
      box.append(el('p', '当前“上下文选择性参与”已关闭。新消息按普通概率（约 ' + (data.ordinary_probability ?? 0) + '%）接话。下方展示选定期间已有的注意力记录。', 'ps-note'));
    } else if (!s.considered) {
      box.append(el('p', '这段时间没有可统计的普通消息判断。', 'ps-note'));
    }
    const head = el('div', undefined, 'ps-hero');
    head.append(el('strong', (s.considered ? pct(s.confirmed_rate) : '—') + ' 自身已发比例'),
      el('p', '想接话的比例 ' + (s.considered ? pct(s.speak_rate) : '—')));
    box.append(head);
    const grid = el('div', undefined, 'ps-grid');
    grid.append(
      metric('有判断的普通消息', s.considered ?? 0),
      metric('想接话', s.spoke ?? 0, '包括稍后接话'),
      metric('自身已发出', s.confirmed_turns ?? 0, '其中部分发送 ' + (s.partial_turns ?? 0) + ' 轮'),
      metric('并入成功回复', s.merged_confirmed ?? 0, '按原消息计'),
      metric('旁观', s.silent ?? 0, '先观察或不接'),
      metric('缺少判断', s.legacy ?? 0, '含旧记录'),
    );
    if (s.unknown_turns || s.unresolved_merges || s.merged_partial) {
      grid.append(
        metric('发送待核对', s.unknown_turns ?? 0),
        metric('合并目标不可用', s.unresolved_merges ?? 0),
        metric('并入部分发送', s.merged_partial ?? 0),
      );
    }
    box.append(grid);
    const score = el('div', undefined, 'ps-score');
    score.append(el('b', (s.average_score ?? 0) + ' / 100'), el('span', '平均注意分'));
    score.append(el('small', '分数越高，说明她判断“这次值得接话”的倾向越强；不是必须接话。'));
    box.append(score);
    box.append(el('p', '两个比率都以有判断的普通消息为分母。合并消息单计，实际发言按回执计轮次。', 'ps-note'));
    return box;
  }

  function renderActions(data) {
    const box = card('她的四种选择');
    const actions = (data.summary || {}).actions || {};
    for (const [label, count] of Object.entries(actions)) {
      const row = el('div', undefined, 'ps-action');
      row.append(el('span', label), el('b', String(count)));
      box.append(row);
    }
    box.append(el('p', '这里是当时的参与判断。发送结果以回执为准。', 'ps-note'));
    return box;
  }

  function renderReasons(data) {
    const box = card('她为什么这样判断');
    const reasons = data.reasons || [];
    if (!reasons.length) {
      box.append(el('p', '最近没有明显的判断原因。可能是消息太少，也可能都是没有注意力数据的新消息。', 'ps-note'));
      return box;
    }
    const max = Math.max(...reasons.map(x => x.count), 1);
    for (const item of reasons) box.append(bar(item.label, item.count, max, 'reason'));
    box.append(el('p', '这些是加分或减分的原因，不是硬规则；同一条消息可能同时受几个原因影响。', 'ps-note'));
    return box;
  }

  function renderTrend(data) {
    const box = card('最近每天的接话与旁观');
    const trend = data.trend || [];
    if (!trend.length) {
      box.append(el('p', '这段时间没有记录。', 'ps-note'));
      return box;
    }
    const max = Math.max(...trend.map(x => Math.max(x.spoke, x.confirmed_turns ?? 0, x.merged_confirmed ?? 0, x.silent)), 1);
    for (const day of trend) {
      const row = el('div', undefined, 'ps-trend-row');
      row.append(el('span', day.date, 'ps-date'));
      row.append(bar('想接话', day.spoke, max, 'spoke'));
      row.append(bar('已发出', day.confirmed_turns ?? 0, max, 'spoke'));
      row.append(bar('合并成功', day.merged_confirmed ?? 0, max, 'reason'));
      row.append(bar('旁观', day.silent, max, 'silent'));
      box.append(row);
    }
    box.append(el('p', '每天只统计当天有注意力判断的普通消息；数字小不代表她不在线。', 'ps-note'));
    return box;
  }

  function renderRelationship(data) {
    const box = card('她和这个群的人熟不熟');
    const r = data.relationships || {};
    if (!r.total) {
      box.append(el('p', '还没有关系记录。关系是随着对话慢慢形成的，不会从旧消息回溯生成。', 'ps-note'));
      return box;
    }
    const grid = el('div', undefined, 'ps-grid');
    grid.append(
      metric('有记录的成员', r.total, ''),
      metric('比较熟', r.familiar, '熟悉度 ≥ 35%'),
      metric('信任较高', r.trusted, '信任度 ≥ 55%'),
      metric('当前紧张', r.tense, '紧张度 ≥ 25%'),
    );
    box.append(grid);
    const top = r.top || [];
    for (const person of top) {
      const row = el('div', undefined, 'ps-person');
      row.append(el('b', 'QQ ' + person.contact_id));
      row.append(el('span', '熟悉 ' + Math.round(person.familiarity * 100) + '% · 信任 ' + Math.round(person.trust * 100) + '% · 紧张 ' + Math.round(person.tension * 100) + '%', 'ps-note'));
      row.append(bar('熟悉', Math.round(person.familiarity * 100), 100, 'familiar'));
      row.append(bar('信任', Math.round(person.trust * 100), 100, 'trust'));
      if (person.tension > 0) row.append(bar('紧张', Math.round(person.tension * 100), 100, 'tense'));
      row.append(el('p', person.note_text || '', 'ps-note'));
      if (person.last_interaction) row.append(el('small', '最近交流 ' + fmtTime(person.last_interaction)));
      box.append(row);
    }
    box.append(el('p', '熟悉＝聊得多；信任＝正面互动累积；紧张＝直接负面互动，会随时间慢慢降低。关系只影响这一位成员，不改变权限或记忆。', 'ps-note'));
    return box;
  }

  function renderHeader(data) {
    const box = card('先选一个群');
    const group = el('select');
    group.setAttribute('aria-label', '选择群');
    for (const id of data.groups || []) {
      const option = el('option', id);
      option.value = id;
      if (id === data.group) option.selected = true;
      group.append(option);
    }
    group.onchange = () => { currentGroup = group.value; load(); };
    const days = el('select');
    days.setAttribute('aria-label', '统计天数');
    for (const n of [7, 14, 30]) {
      const option = el('option', '最近 ' + n + ' 天');
      option.value = String(n);
      if (n === currentDays) option.selected = true;
      days.append(option);
    }
    days.onchange = () => { currentDays = Number(days.value); load(); };
    const label = el('label', '群 ');
    label.append(group);
    const label2 = el('label', '范围 ');
    label2.append(days);
    const row = el('div', undefined, 'ps-controls');
    row.append(label, label2);
    box.append(row);
    box.append(el('p', '只读统计，不会改变她的接话设置、关系或记忆。', 'ps-note'));
    return box;
  }

  async function load() {
    if (!host) return;
    const body = host.querySelector('.ps-body');
    body.replaceChildren(el('p', '正在计算统计…', 'ps-note'));
    try {
      const params = new URLSearchParams({ days: String(currentDays) });
      if (currentGroup) params.set('group', currentGroup);
      const data = await api('?' + params.toString());
      currentGroup = data.group || currentGroup;
      body.replaceChildren();
      if (data.empty) {
        body.append(renderHeader(data), el('p', data.note || '暂时没有可统计的群。', 'ps-note'));
        return;
      }
      body.append(renderHeader(data), renderSummary(data), renderActions(data),
                  renderReasons(data), renderTrend(data), renderRelationship(data),
                  el('p', data.note || '', 'ps-note'));
      if (data.truncated) body.append(el('p', '记录较多，本页只统计最近的一部分；可以缩小统计天数再看。', 'ps-note'));
    } catch (e) {
      body.replaceChildren(el('p', '暂时无法读取统计：' + e.message + '。未修改任何设置。', 'ps-note'));
    }
  }

  function mount(target) {
    host = target;
    const box = el('section', undefined, 'fp-custom ps-page');
    box.id = 'fp-participation-stats';
    box.append(el('h2', '参与与关系统计'),
               el('p', '用大白话看：她最近看了多少消息、接了多少、为什么选择不接，以及和群友的关系。只统计，不改变设置。', 'ps-note'));
    const body = el('div', undefined, 'ps-body');
    box.append(body);
    target.append(box);
    load();
    return box;
  }

  window.TulpaParticipationStats = { mount, refresh: load };
})();
