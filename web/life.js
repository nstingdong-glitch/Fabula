'use strict';
/* 生活连续性：名字、自我记忆、近期事件、休息与提醒的只读展示。 */
(() => {
  const el = (tag, text, cls) => { const n = document.createElement(tag); if (text !== undefined && text !== null) n.textContent = text; if (cls) n.className = cls; return n; };
  const fmtTime = ts => ts ? new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai' }) : '—';
  const sourceLabel = { message: '群聊消息', reply: '她的回复', memory: '长期记忆', identity: '她的名字', self: '她自己的决定', reminder: '提醒' };
  const kindLabel = { decision: '决定', experience: '经历', preference: '偏好', relationship: '关系' };
  let host = null;

  async function api(query) {
    const r = await fetch('/api/admin/life' + (query || ''), {
      cache: 'no-store',
      headers: { 'Accept': 'application/json' },
      signal: AbortSignal.timeout(20000),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '请求未完成（HTTP ' + r.status + '）');
    return data;
  }

  function card(title) {
    const box = el('section', undefined, 'life-card');
    if (title) box.append(el('h4', title));
    return box;
  }

  function field(label, value) {
    const row = el('div', undefined, 'life-field');
    row.append(el('span', label, 'life-label'), el('span', value === undefined || value === null || value === '' ? '—' : String(value), 'life-value'));
    return row;
  }

  function renderIdentity(data) {
    const box = card('她的名字');
    const identity = data.identity;
    if (!identity) {
      box.append(el('p', data.note || '暂时没有名字记录。', 'fp-note'));
      return box;
    }
    const source = identity.source === 'self' ? '她自己决定' : '人格卡初始名';
    box.append(el('p', '“' + identity.name + '”', 'life-name'));
    box.append(field('来源', source));
    if (identity.reason) box.append(field('改名原因', identity.reason));
    box.append(field('最近更新', fmtTime(identity.updated)));
    if ((data.history || []).length) {
      const list = el('div', undefined, 'life-history');
      for (const item of data.history) {
        const row = el('div', undefined, 'life-history-row');
        row.append(el('span', fmtTime(item.at), 'life-time'));
        row.append(el('span', (item.previous ? item.previous + ' → ' : '初始：') + item.name, 'life-history-name'));
        if (item.reason) row.append(el('span', '（' + item.reason + '）', 'life-muted'));
        list.append(row);
      }
      box.append(el('p', '改名记录', 'life-subtitle'), list);
    }
    box.append(el('p', '名字属于她自己；管理页面只读，不代她改名。', 'fp-note'));
    return box;
  }

  function renderDailySlices(data) {
    const box = card('今日生活切片');
    box.classList.add('life-daily-slices');
    const daily = data.daily_slices || {};
    if (daily.enabled === false) {
      box.append(el('p', '今日生活切片已关闭，可在插件工作台重新启用。', 'fp-note'));
      return box;
    }
    if (!(daily.slices || []).length) {
      box.append(el('p', '连接当前人格后，会在本机生成今天的生活切片。', 'fp-note'));
      return box;
    }
    box.append(el('p', daily.day_key + ' · 北京时间 · 凌晨延续前一天的夜间档', 'fp-note'));
    const list = el('ol', undefined, 'life-slice-timeline');
    for (const item of daily.slices) {
      const row = el('li', undefined, 'life-slice' + (item.is_current ? ' is-current' : item.is_past ? ' is-past' : ''));
      if (item.is_current) row.setAttribute('aria-current', 'step');
      const time = String(item.start_hour).padStart(2, '0') + ':00–' + (item.end_hour===24 ? '次日07:00' : String(item.end_hour).padStart(2, '0')+':00');
      const head = el('div', undefined, 'life-slice-heading');
      head.append(el('b', item.slot_label + ' · ' + item.title),
                  el('span', item.is_current ? '正在进行' : item.is_past ? '稍早' : '稍后', 'life-slice-state'));
      row.append(head, el('small', time, 'life-time'), el('p', item.activity));
      if (item.detail) row.append(el('p', item.detail, 'life-muted'));
      if (item.dynamic_note) row.append(el('p', item.dynamic_note, 'life-slice-note'));
      list.append(row);
    }
    box.append(list, el('p', '这些是她的日常连续背景，真实发图、休息和提醒会补入当前时段。这里只读查看。', 'fp-note'));
    return box;
  }

  function renderMemories(data) {
    const box = card('她自己的长期记忆');
    const items = data.self_memories || [];
    if (!items.length) {
      box.append(el('p', '她还没有记下自己的经历或决定。', 'fp-note'));
      return box;
    }
    for (const item of items) {
      const row = el('div', undefined, 'life-memory');
      row.append(el('b', '#' + item.id + ' ' + (kindLabel[item.kind] || item.kind || '记忆')));
      row.append(el('p', item.summary));
      row.append(el('span', fmtTime(item.created), 'life-muted'));
      box.append(row);
    }
    return box;
  }

  function renderEvents(data) {
    const box = card('最近经历');
    const list = el('div', undefined, 'life-events');
    const events = data.events || [];
    if (!events.length) {
      box.append(el('p', '还没有可展示的近期事件。', 'fp-note'));
      return box;
    }
    for (const event of events) {
      const row = el('div', undefined, 'life-event');
      row.append(el('span', fmtTime(event.at), 'life-time'));
      row.append(el('span', sourceLabel[event.source] || event.source, 'life-source'));
      row.append(el('span', event.summary, 'life-summary'));
      list.append(row);
    }
    box.append(list);
    box.append(el('p', data.group
      ? '当前群只展示本群事件和她自己的全局决定；其他群的私聊内容不会串进来。'
      : '“全部”只用于管理查看；选择具体群后，她只会看到本群事件和自己的全局决定。', 'fp-note'));
    return box;
  }

  function renderRelationships(data) {
    const box = card('关系状态');
    if (!data.group) {
      box.append(el('p', '选择具体群后，才会显示她与该群成员的关系状态。', 'fp-note'));
      return box;
    }
    const items = data.relationships || [];
    if (!items.length) {
      box.append(el('p', '还没有长期关系记录；关系会随着持续交流慢慢形成。', 'fp-note'));
      return box;
    }
    for (const item of items) {
      const row = el('div', undefined, 'life-relationship');
      const head = el('div', undefined, 'life-relationship-head');
      head.append(el('b', 'QQ ' + item.contact_id));
      head.append(el('span', '熟悉 ' + (item.familiarity * 100).toFixed(0) + '% · 信任 ' + (item.trust * 100).toFixed(0) + '% · 紧张 ' + (item.tension * 100).toFixed(0) + '%', 'life-muted'));
      row.append(head);
      row.append(el('p', item.note_text || '', 'life-muted'));
      if (item.last_interaction) row.append(el('span', '最近交流 ' + fmtTime(item.last_interaction), 'life-time'));
      box.append(row);
    }
    box.append(el('p', '关系状态只影响这一位对象，慢变、可衰减；它不是权限、事实或其他群的记忆。', 'fp-note'));
    return box;
  }

  function renderRest(data) {
    const box = card('休息与提醒');
    if (!data.group) {
      box.append(el('p', '选择具体群后可查看她的休息状态和提醒。', 'fp-note'));
      return box;
    }
    box.append(field('休息状态', data.rest ? data.rest.text : '未休息'));
    const reminders = data.reminders || [];
    if (!reminders.length) {
      box.append(el('p', '当前没有待触发的提醒。', 'fp-note'));
    } else {
      for (const item of reminders) {
        const row = el('div', undefined, 'life-reminder');
        row.append(el('span', fmtTime(item.due_at), 'life-time'));
        row.append(el('span', item.text, 'life-summary'));
        box.append(row);
      }
    }
    box.append(el('p', '她可以调用 rest_proactive 暂停主动话题，也可以给自己设提醒；两者都由她自己决定。', 'fp-note'));
    return box;
  }

  function renderGroupSelect(data) {
    const box = card('查看范围');
    const label = el('label', '群 ');
    const select = el('select');
    select.setAttribute('aria-label', '选择要查看的群');
    const all = el('option', '全部（管理查看）');
    all.value = '';
    select.append(all);
    for (const group of data.groups || []) {
      const option = el('option', group);
      option.value = group;
      if (data.group === group) option.selected = true;
      select.append(option);
    }
    select.onchange = () => load(select.value);
    label.append(select);
    box.append(el('p', '“全部”用于管理查看全部事件；选择具体群后，她只会看到本群事件和自己的全局决定。', 'fp-note'), label);
    return box;
  }

  async function load(group) {
    if (!host) return;
    const body = host.querySelector('.life-body');
    body.replaceChildren(el('p', '正在读取她的生活记录…', 'fp-note'));
    try {
      const data = await api(group ? '?group=' + encodeURIComponent(group) : '');
      body.replaceChildren();
      body.append(renderGroupSelect(data), renderIdentity(data), renderDailySlices(data), renderMemories(data),
                  renderRelationships(data), renderRest(data), renderEvents(data));
    } catch (e) {
      body.replaceChildren(el('p', '暂时无法读取生活记录：' + e.message + '。未修改任何设置。', 'fp-note'));
    }
  }

  function mount(target) {
    host = target;
    const box = el('section', undefined, 'fp-custom life-page');
    box.id = 'fp-life';
    box.append(el('h2', '生活连续性'),
               el('p', '她自己的名字、经历与决定，以及最近的近期事件；让“刚刚发生了什么”不再只靠聊天窗口。', 'fp-note'));
    const body = el('div', undefined, 'life-body');
    box.append(body);
    target.append(box);
    load('');
    return box;
  }

  window.TulpaLife = { mount, refresh: load };
})();
