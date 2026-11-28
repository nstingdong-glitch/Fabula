'use strict';
/* 网络搜索独立页：搜索服务配置、群友配额、最近一次查询与管理员测试。 */
(() => {
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  const fmt = ts => {
    if (!ts) return '—';
    const d = new Date(Number(ts) * 1000);
    return Number.isNaN(d.getTime()) ? '—' : d.toLocaleString();
  };
  const fmtDuration = seconds => {
    const value = Math.max(0, Math.round(Number(seconds) || 0));
    return value >= 60 ? Math.floor(value / 60) + ' 分钟' : value + ' 秒';
  };

  async function api(path, method, body, extra) {
    const r = await fetch('/api/admin' + path, {
      method: method || 'GET',
      cache: 'no-store',
      headers: Object.assign({ 'Content-Type': 'application/json', 'x-tulpa-ui': '1' }, extra || {}),
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(30000),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      const error = new Error(typeof data.detail === 'string' ? data.detail : '请求未完成（HTTP ' + r.status + '）');
      error.status = r.status;
      error.details = data;
      throw error;
    }
    return data;
  }

  function mount(host) {
    const box = el('section', undefined, 'fp-custom daily-page');
    box.id = 'fp-network-search';
    box.append(el('h2', '网络搜索'));
    box.append(el('p', '独立管理联网搜索服务、群友配额和最近一次查询。搜索失败不会把本地表情、记忆或旧结果冒充成新资料。', 'fp-note'));

    const status = el('div', undefined, 'fp-note');
    status.id = 'ns-status';
    status.textContent = '正在读取搜索状态…';
    box.append(status);

    const form = el('form');
    form.id = 'ns-form';
    const baseField = el('div', undefined, 'pf-field');
    baseField.append(el('label', '搜索服务地址（Tavily / DeepSeek / 智谱 GLM）'));
    const base = el('input', undefined, 'pf-name-input');
    base.id = 'ns-base';
    base.placeholder = 'https://open.bigmodel.cn/api/paas/v4/web_search';
    base.autocomplete = 'off';
    baseField.append(base);
    form.append(baseField);

    const keyField = el('div', undefined, 'pf-field');
    keyField.append(el('label', '搜索密钥（留空保留已保存密钥）'));
    const key = el('input', undefined, 'pf-name-input');
    key.id = 'ns-key';
    key.type = 'password';
    key.autocomplete = 'new-password';
    key.placeholder = '未配置时填写搜索服务密钥';
    keyField.append(key);
    form.append(keyField);

    const actions = el('div', undefined, 'pf-actions');
    const save = el('button', '保存搜索设置', 'primary-button');
    save.type = 'submit';
    const reload = el('button', '重新读取', 'quiet-button');
    reload.type = 'button';
    actions.append(save, reload);
    form.append(actions);
    box.append(form);

    const saveStatus = el('p', '', 'pf-status');
    saveStatus.id = 'ns-save-status';
    box.append(saveStatus);

    const quota = el('div');
    quota.id = 'ns-quota';
    box.append(quota);

    const testSection = el('section', undefined, 'pf-section');
    testSection.append(el('h3', '管理员测试'));
    testSection.append(el('p', '直接调用已保存的搜索服务，只在本页显示结果；不进入群友配额，也不会发到群里。会实际消耗一次搜索服务调用。', 'fp-note'));
    const testRow = el('div', undefined, 'pf-actions');
    const query = el('input', undefined, 'pf-name-input');
    query.id = 'ns-test-query';
    query.placeholder = '例如：今天的 AI 新闻';
    query.maxLength = 128;
    const test = el('button', '测试搜索', 'quiet-button');
    test.type = 'button';
    testRow.append(query, test);
    testSection.append(testRow);
    const testResult = el('div');
    testResult.id = 'ns-test-result';
    testSection.append(testResult);
    box.append(testSection);

    let revision = null;

    function render(data) {
      revision = data.revision || null;
      base.value = data.base || '';
      key.placeholder = data.has_key ? '已保存搜索密钥；留空保留' : '未配置搜索密钥';
      status.replaceChildren();
      status.append(el('p', (data.enabled ? '搜索服务已启用' : '搜索服务未启用') +
        ' · ' + (data.provider || '未配置')));
      if (data.normalized_base && data.normalized_base !== data.base) {
        status.append(el('p', '规范化地址：' + data.normalized_base));
      }
      status.append(el('p', '密钥：' + (data.has_key ? '已保存' : '未配置')));
      const last = data.last || {};
      status.append(el('p', '最近一次：' + (last.at ? fmt(last.at) + ' · ' + (last.ok ? '成功' : '失败') +
        (last.count ? ' · ' + last.count + ' 条结果' : '') + (last.error ? ' · ' + last.error : '') : '还没有记录')));
      status.append(el('p', data.note || ''));
      renderQuota(data);
    }

    function renderQuota(data) {
      quota.replaceChildren();
      const policy = data.policy || {};
      const head = el('h3', '群友配额');
      quota.append(head);
      quota.append(el('p', '每群 ' + (policy.limit ?? 10) + ' 次 / ' +
        fmtDuration(policy.window_seconds ?? 3600) + '；用完进入 ' +
        fmtDuration(policy.cooldown_seconds ?? 3600) + ' 冷却；待批准请求保留 ' +
        fmtDuration(policy.approval_ttl ?? 600) + '。', 'fp-note'));
      const groups = data.groups || [];
      if (!groups.length) {
        quota.append(el('p', '还没有群产生搜索计数。', 'fp-note'));
      } else {
        const table = el('table', undefined, 'pf-table');
        const row = el('tr');
        ['群', '窗口内次数', '窗口开始', '冷却到'].forEach(t => row.append(el('th', t)));
        table.append(row);
        for (const item of groups) {
          const tr = el('tr');
          tr.append(el('td', String(item.group_id || '')));
          tr.append(el('td', String(item.count ?? 0)));
          tr.append(el('td', fmt(item.window_start)));
          tr.append(el('td', Number(item.cooldown_until) > Date.now() / 1000 ? fmt(item.cooldown_until) : '—'));
          table.append(tr);
        }
        quota.append(table);
      }
      const pending = data.pending || [];
      quota.append(el('h3', '待管理员批准'));
      if (!pending.length) {
        quota.append(el('p', '当前没有待批准的搜索请求。', 'fp-note'));
      } else {
        for (const item of pending) {
          quota.append(el('p', '群 ' + (item.group_id || '') + ' · ' + (item.requester || '') +
            ' · ' + (item.query || '') + ' · 到期 ' + fmt(item.expires), 'fp-note'));
        }
      }
    }

    async function load() {
      status.textContent = '正在读取搜索状态…';
      try {
        render(await api('/search'));
        saveStatus.className = 'pf-status pf-status-saved';
        saveStatus.textContent = '已读取当前搜索设置。';
      } catch (error) {
        status.textContent = '读取失败：' + error.message;
        saveStatus.className = 'pf-status pf-status-failed';
        saveStatus.textContent = '搜索状态读取失败：' + error.message;
      }
    }

    form.onsubmit = async event => {
      event.preventDefault();
      save.disabled = true;
      saveStatus.className = 'pf-status pf-status-saving';
      saveStatus.textContent = '正在保存搜索设置…';
      try {
        await api('/search', 'PUT', {
          search_base: base.value.trim(),
          search_api_key: key.value,
          revision,
        });
        key.value = '';
        await load();
        saveStatus.className = 'pf-status pf-status-saved';
        saveStatus.textContent = '已保存并回读；下一次搜索请求使用新配置。';
      } catch (error) {
        saveStatus.className = 'pf-status pf-status-failed';
        saveStatus.textContent = error.status === 409
          ? '保存失败：设置已被其他操作修改，请先重新读取。'
          : '保存失败：' + error.message;
      } finally {
        save.disabled = false;
      }
    };

    reload.onclick = load;

    test.onclick = async () => {
      const value = query.value.trim();
      if (!value) {
        testResult.className = 'pf-status pf-status-failed';
        testResult.textContent = '请先填写测试搜索词。';
        return;
      }
      test.disabled = true;
      testResult.className = 'pf-status pf-status-saving';
      testResult.textContent = '正在调用搜索服务…';
      try {
        const data = await api('/search/test', 'POST', { query: value });
        testResult.replaceChildren();
        testResult.className = 'pf-status ' + (data.ok ? 'pf-status-saved' : 'pf-status-failed');
        testResult.append(el('p', data.ok ? '搜索成功，返回 ' + data.results.length + ' 条。' : '搜索失败：' + (data.error || '未知错误')));
        for (const item of data.results || []) {
          const row = el('p', '', 'fp-note');
          row.append(el('strong', item.title || item.url || '未命名结果'), document.createTextNode('\n' + (item.summary || '') + '\n' + (item.url || '')));
          testResult.append(row);
        }
        testResult.append(el('p', data.note || '', 'fp-note'));
      } catch (error) {
        testResult.className = 'pf-status pf-status-failed';
        testResult.textContent = '测试失败：' + error.message;
      } finally {
        test.disabled = false;
      }
    };

    host.append(box);
    load();
    return box;
  }

  window.TulpaNetworkSearch = { mount };
})();
