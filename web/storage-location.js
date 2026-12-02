'use strict';
/* 记忆与数据位置：显示真实路径、占用、打开目录与经校验的整目录迁移。 */
(() => {
  async function request(path, method = 'GET', body) {
    const response = await fetch('/api/desktop/storage' + path, {
      method, cache: 'no-store',
      headers: { 'Content-Type': 'application/json', 'X-Tulpa-UI': '1', 'X-ChatWeave-UI': '1' },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(method === 'GET' ? 20000 : 180000),
    });
    let value = null;
    try { value = await response.json(); } catch { value = null; }
    if (!response.ok) throw Error(value && value.detail ? value.detail : '本机操作失败（' + response.status + '）');
    return value;
  }
  const bytes = value => {
    if (value === null || value === undefined) return '未知';
    const units = ['B', 'KB', 'MB', 'GB', 'TB']; let n = Number(value), i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return (i ? n.toFixed(1) : n) + ' ' + units[i];
  };
  const node = (tag, text, cls) => { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; };

  function mount(host) {
    const old = host.querySelector('#fp-storage'); if (old) old.remove();
    const section = node('section', undefined, 'fp-custom storage-page'); section.id = 'fp-storage';
    section.append(node('h2', '记忆与数据位置'),
      node('p', '聊天记录、人格、记忆、学习、授权、附件与索引保存在同一个本地数据目录。迁移由 Fabula 整体复制并校验，不硬拆共享数据库；旧目录保留，重启后使用新位置。', 'fp-note'));
    const card = node('div', undefined, 'ah-card');
    card.append(node('h4', '当前位置'));
    const path = node('p', '正在读取…', 'storage-path'); card.append(path);
    const details = node('div', undefined, 'ah-kv'); card.append(details);
    const note = node('p', '本地保存不等于调用模型时也会发送全部记忆：只有按需检索或实际调用模型时，相关片段才会发送给当前模型服务商。打开本页不会触发模型调用。', 'ah-muted'); card.append(note);
    const actions = node('div', undefined, 'storage-actions');
    const openBtn = node('button', '打开目录', 'ah-btn'); openBtn.type = 'button';
    const refreshBtn = node('button', '刷新', 'ah-btn'); refreshBtn.type = 'button';
    const repairBtn = node('button', '修复位置记录', 'ah-btn'); repairBtn.type = 'button'; repairBtn.hidden = true;
    actions.append(openBtn, refreshBtn, repairBtn); card.append(actions);
    section.append(card);

    const move = node('div', undefined, 'ah-card');
    move.append(node('h4', '更改位置'));
    move.append(node('p', '先检查目标：必须是绝对路径、空目录或尚不存在，且剩余空间足够。检查不会复制或修改任何文件。', 'ah-muted'));
    const field = node('label', undefined, 'ob-field');
    field.append(node('span', '新的数据文件夹'));
    const input = document.createElement('input'); input.id = 'storage-target'; input.maxLength = 2048;
    input.placeholder = '例如 D:\\FabulaData'; input.spellcheck = false;
    field.append(input, node('small', '不会复制 .env 或登录凭据；账号、群关联、聊天记录与记忆按范围整体迁移。', 'ah-muted'));
    move.append(field);
    const btnRow = node('div', undefined, 'storage-actions');
    const previewBtn = node('button', '检查目标', 'ah-btn'); previewBtn.type = 'button';
    const migrateBtn = node('button', '开始迁移', 'ob-btn primary'); migrateBtn.type = 'button'; migrateBtn.disabled = true;
    btnRow.append(previewBtn, migrateBtn); move.append(btnRow);
    const previewBox = node('div'); move.append(previewBox);
    section.append(move);
    host.append(section);

    let plan = null, previewSeq = 0, previewInflight = 0;
    input.addEventListener('input', () => {
      plan = null;
      migrateBtn.disabled = true;
      previewSeq += 1;
    });
    const renderStatus = s => {
      path.textContent = s.path || '未知';
      details.replaceChildren();
      const rows = [
        ['文件数', s.files === null || s.files === undefined ? '未知' : s.files + ' 个'],
        ['占用', bytes(s.bytes)],
        ['所在磁盘剩余', bytes(s.free_bytes)],
        ['默认位置', s.default || '未知'],
        ['位置记录', s.pointer || '未知'],
        ['回退提示', s.warning || '无'],
      ];
      for (const [key, value] of rows) {
        details.append(node('dt', key), node('dd', value));
      }
      if (s.pending_restart || s.writes_frozen) details.append(node('dt', '待重启'), node('dd', '位置已记录到 ' + (s.recorded || '新位置') + '；已暂停旧目录写入与发送，请完全退出并重新打开 Fabula。'));
      repairBtn.hidden = !s.fallback && !s.warning;
    };
    const load = async () => {
      try { renderStatus(await request('')); }
      catch (error) { path.textContent = '读取失败：' + error.message; }
    };
    openBtn.onclick = async () => {
      openBtn.disabled = true;
      try { await request('/open', 'POST', {}); }
      catch (error) { previewBox.append(node('p', '打开目录失败：' + error.message, 'ob-note err')); }
      finally { openBtn.disabled = false; }
    };
    refreshBtn.onclick = () => void load();
    repairBtn.onclick = async () => {
      if (!confirm('把可用数据目录写回位置记录？不会复制或删除文件。')) return;
      repairBtn.disabled = true;
      try { const r = await request('/repair', 'POST', {}); previewBox.append(node('p', '已修复：' + (r.path || '') + ' ' + (r.note || ''), 'ob-note')); await load(); }
      catch (error) { previewBox.append(node('p', '修复失败：' + error.message, 'ob-note err')); }
      finally { repairBtn.disabled = false; }
    };
    previewBtn.onclick = async () => {
      const seq = ++previewSeq;
      previewInflight += 1; previewBtn.disabled = true;
      previewBox.replaceChildren(); plan = null; migrateBtn.disabled = true;
      const folder = input.value.trim();
      try {
        if (!folder) { previewBox.append(node('p', '请填写新的数据位置。', 'ob-note err')); return; }
        const result = await request('/preview', 'POST', { folder });
        if (seq !== previewSeq) return;
        plan = result;
        const box = node('div');
        box.append(node('p', '目标可用：' + result.target, 'ob-note ok'),
          node('p', '将整体复制 ' + result.files + ' 个文件 · ' + bytes(result.bytes) + '；目标磁盘剩余 ' + bytes(result.free_bytes) + '（至少需要 ' + bytes(result.required_bytes) + '）。', 'ob-note'),
          node('p', result.note || '', 'ob-note'));
        const list = node('ul', undefined, 'storage-scope'); (result.scope || []).forEach(row => list.append(node('li', row))); box.append(list);
        previewBox.append(box); migrateBtn.disabled = false;
      } catch (error) {
        if (seq !== previewSeq) return;
        previewBox.append(node('p', '目标不可用：' + error.message, 'ob-note err'));
      } finally {
        previewInflight -= 1;
        if (!previewInflight) previewBtn.disabled = false;
      }
    };
    migrateBtn.onclick = async () => {
      if (!plan) return;
      if (!confirm('确认迁移到：' + plan.target + '\n\n将整体复制并逐库校验；完成后旧目录保留，需要完全退出并重新打开 Fabula 才会使用新位置。不会复制 .env 或登录凭据。继续？')) return;
      migrateBtn.disabled = true;
      try {
        const result = await request('/migrate', 'POST', { folder: plan.target, confirmed: true });
        previewBox.replaceChildren(node('p', '迁移与校验已完成：' + result.target + '（' + (result.copied ?? result.files ?? '') + ' 个文件，' + (result.databases ?? '') + ' 个数据库）。', 'ob-note ok'),
          node('p', result.note || '旧目录保留；请完全退出并重新打开 Fabula。', 'ob-note'));
        migrateBtn.hidden = true; input.disabled = true; previewBtn.disabled = true;
        await load();
      } catch (error) {
        previewBox.append(node('p', '迁移未完成：' + error.message + '。当前仍使用原位置，旧数据未删除。', 'ob-note err'));
        migrateBtn.disabled = false;
      }
    };
    void load();
    return section;
  }
  window.TulpaStorage = { mount };
})();
