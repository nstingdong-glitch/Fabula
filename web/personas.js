/* 人格卡管理页 · 接入 /api/admin/personas（见 docs/ui-api-contract.md 第 3 节）
   只读 GET 与写操作都在这里发出；写操作带 x-tulpa-ui: 1 与 JSON 请求体。 */
'use strict';
(() => {
  const nav = document.getElementById('open-personas');
  if (!nav) return;
  const node = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (text !== undefined) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  };
  const fmtTime = ts => ts ? new Date(ts * 1000).toLocaleString() : '—';

  const dialog = document.createElement('dialog');
  dialog.id = 'personas-dialog';
  dialog.setAttribute('aria-labelledby', 'personas-title');
  dialog.innerHTML = `
    <div class="dialog-head"><h2 id="personas-title">人格卡管理</h2>
      <button type="button" id="pf-refresh" class="quiet-button">重新加载</button>
      <button type="button" class="icon-button" id="pf-close" aria-label="关闭">×</button></div>
    <p class="pf-note" id="pf-note"></p>
    <div class="pf-banner" id="pf-banner" hidden></div>
    <div class="pf-body">
      <aside class="pf-list" aria-label="人格卡列表">
        <div class="pf-list-head"><strong id="pf-count">人格卡</strong><div class="pf-actions"><button type="button" id="pf-import-st" class="quiet-button" title="导入 SillyTavern v2/v3 PNG 或 JSON 角色卡">导入酒馆卡</button><input type="file" id="pf-import-file" accept=".png,.json,image/png,application/json" hidden><button type="button" id="pf-new" class="quiet-button">＋ 新建人格卡</button></div></div>
        <div id="pf-cards"></div>
        <div id="pf-warnings"></div>
      </aside>
      <section class="pf-detail" id="pf-detail" aria-label="人格卡详情"></section>
    </div>`;
  document.body.append(dialog);
  const $ = id => dialog.querySelector('#' + id);
  const cardsBox = $('pf-cards'), detailBox = $('pf-detail'), banner = $('pf-banner');

  const state = {
    data: null,          // GET /api/admin/personas 响应
    selected: null,      // 当前选中人格 id；mode==='create' 时为 null
    mode: 'view',        // view | create
    loading: false,
    saving: false,
    original: '',        // 编辑器加载时的原文
    originalName: '',    // 编辑器加载时的角色名
    baseVersion: null,   // 乐观锁：当前内容 SHA-256
    versionsFor: null,   // 展开历史的人格 id
    otherNames: [],      // 别人的名字（当前草稿）
    otherOriginal: [],   // 别人的名字（服务端已保存/默认基准）
  };

  async function api(path, method, body) {
    const r = await fetch('/api/admin' + path, {
      method: method || 'GET', cache: 'no-store',
      headers: { 'Content-Type': 'application/json', 'x-tulpa-ui': '1' },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(30000),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      const detail = typeof d.detail === 'string' ? d.detail : '请求未完成（HTTP ' + r.status + '）';
      const err = new Error(detail);
      err.status = r.status;
      err.details = d;
      throw err;
    }
    return d;
  }

  function showBanner(kind, text, retry) {
    banner.className = 'pf-banner pf-banner-' + kind;
    banner.replaceChildren(document.createTextNode(text));
    if (retry) {
      const b = node('button', '重新加载', 'quiet-button');
      b.type = 'button';
      b.onclick = () => { if (allowLeave()) load(); };
      banner.append(b);
    }
    banner.hidden = false;
  }
  function hideBanner() { banner.hidden = true; }

  function cardById(id) {
    return (state.data?.personas || []).find(p => p.id === id) || null;
  }

  function otherNamesDirty() {
    const input = $('pf-other-names-input');
    const draft = input ? input.value.trim() : '';
    if (draft) return true;
    const cur = state.otherNames || [];
    const orig = state.otherOriginal || [];
    return cur.length !== orig.length || cur.some((v, i) => v !== orig[i]);
  }

  function allowLeave() {
    if(window.TulpaBehaviorPages&&!window.TulpaBehaviorPages.canLeavePersona())return false;
    if (state.saving) { showBanner('error', '操作正在保存，请稍候。'); return false; }
    const editor = $('pf-editor');
    const nameInput = $('pf-name-input');
    const nameDirty = nameInput && nameInput.value.trim() !== state.originalName;
    const dirty = (editor && (state.mode === 'create' ? editor.value.trim() : (editor.value !== state.original || nameDirty))) || otherNamesDirty();
    return !dirty || confirm('当前有未保存的修改，继续会丢弃这些修改。继续？');
  }

  /* ---- 列表 ---- */
  function renderList() {
    const data = state.data;
    cardsBox.replaceChildren();
    $('pf-warnings').replaceChildren();
    if (!data) return;
    $('pf-count').textContent = '人格卡 · ' + (data.count ?? 0);
    if (!data.personas.length) {
      cardsBox.append(node('p', '人格目录中还没有可加载的人格卡。点击上方“新建人格卡”创建第一张。', 'pf-empty'));
    }
    for (const p of data.personas) {
      const b = node('button', undefined, 'pf-card' + (state.mode === 'view' && state.selected === p.id ? ' selected' : ''));
      b.type = 'button';
      b.append(node('strong', p.name || p.id));
      const meta = node('span', undefined, 'pf-card-meta');
      meta.append(node('span', p.id, 'pf-badge'));
      if (p.active) meta.append(node('span', '新会话默认', 'pf-badge pf-badge-active'));
      if (p.active_sessions > 0) meta.append(node('span', '运行中会话 ' + p.active_sessions, 'pf-badge pf-badge-live'));
      if (p.compatibility === 'claude_markdown') meta.append(node('span', 'Claude 兼容', 'pf-badge'));
      if (p.external_change) meta.append(node('span', '文件被外部修改', 'pf-badge pf-badge-warn'));
      meta.append(document.createTextNode(
        (p.bindings.length ? '绑定会话 ' + p.bindings.length + ' · ' : '无群绑定 · ') +
        '历史版本 ' + (p.versions_count ?? 0)));
      b.append(meta);
      b.onclick = () => { selectCard(p.id); };
      cardsBox.append(b);
    }
    for (const w of data.warnings || []) {
      const box = node('p', '无法加载 ' + w.file + '：' + w.reason, 'pf-card-meta');
      box.style.color = '#bf6841';
      $('pf-warnings').append(box);
    }
  }

  /* ---- 详情 ---- */
  function chips(p) {
    const box = node('p', undefined, 'pf-chips');
    if (p.active) box.append(node('span', '新会话默认卡', 'pf-badge pf-badge-active'));
    box.append(node('span', p.active_sessions > 0 ? '运行中会话 ' + p.active_sessions + ' 个' : '没有运行中会话',
      'pf-badge' + (p.active_sessions > 0 ? ' pf-badge-live' : '')));
    box.append(node('span', '历史版本 ' + (p.versions_count ?? 0), 'pf-badge'));
    if (p.compatibility === 'claude_markdown') box.append(node('span', '兼容现有 Claude 人格卡', 'pf-badge'));
    if (p.external_change) box.append(node('span', '注意：最新保存版本与当前文件不一致，可能有人直接改了文件', 'pf-badge pf-badge-warn'));
    return box;
  }

  function bindingsTable(bindings) {
    if (!bindings.length) return node('p', '没有群聊或会话绑定过这张卡。', 'pf-sub');
    const table = node('table', undefined, 'pf-table');
    const head = node('tr');
    for (const t of ['会话', '来源连接', '状态', '人格快照', '最近使用']) head.append(node('th', t));
    table.append(head);
    for (const b of bindings) {
      const tr = node('tr');
      tr.append(node('td', (b.name || b.conversation_id || '—') + (b.conversation_id ? '\n' + b.conversation_id : '')));
      tr.append(node('td', b.connection_name || '—'));
      tr.append(node('td', b.active ? '运行中' : '已停止'));
      tr.append(node('td', b.persona_name || '—'));
      tr.append(node('td', fmtTime(b.updated_at)));
      table.append(tr);
    }
    return table;
  }

  function setStatus(kind, text) {
    const el = $('pf-save-status');
    if (!el) return;
    el.className = 'pf-status pf-status-' + kind;
    el.textContent = text;
  }

  function syncDirty() {
    const editor = $('pf-editor');
    if (!editor || state.mode !== 'view') return;
    const nameInput = $('pf-name-input');
    const nameDirty = nameInput && nameInput.value.trim() !== state.originalName;
    const dirty = editor.value !== state.original || nameDirty;
    $('pf-save').disabled = !dirty || state.saving;
    if (state.saving) setStatus('saving', '正在保存…');
    else if (dirty) setStatus('dirty', nameDirty && nameInput.value.trim() !== state.originalName ? '角色名和内容有未保存修改' : '有未保存修改');
    else setStatus('saved', $('pf-save-status').dataset.savedNote || '内容与文件一致，没有未保存修改。');
  }

  function otherNamesSection(p) {
    const section = node('section', undefined, 'pf-section');
    const form = node('form', undefined, 'pf-other-form');
    form.setAttribute('aria-labelledby', 'pf-other-names-heading');
    form.noValidate = true;

    const head = node('div', undefined, 'pf-other-head');
    const title = node('label', '别人的名字', 'pf-other-title');
    title.id = 'pf-other-names-heading';
    title.htmlFor = 'pf-other-names-input';

    const copyBtn = node('button', undefined, 'quiet-button pf-other-copy');
    copyBtn.type = 'button';
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'pf-btn-icon');
    svg.setAttribute('aria-hidden', 'true');
    const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', '#i-copy');
    svg.append(use);
    copyBtn.append(svg, node('span', '复制到其他卡'));
    head.append(title, copyBtn);
    form.append(head);

    const box = node('div', undefined, 'pf-other-box');
    const tagList = node('ul', undefined, 'pf-other-tags');
    const input = node('input', undefined, 'pf-tag-input');
    input.id = 'pf-other-names-input';
    input.type = 'text';
    input.name = 'other_name_draft';
    input.maxLength = 24;
    input.autocomplete = 'off';
    input.setAttribute('autocorrect', 'off');
    input.setAttribute('autocapitalize', 'none');
    input.spellcheck = false;
    input.setAttribute('enterkeyhint', 'done');
    input.setAttribute('aria-describedby', 'pf-other-names-help');
    input.placeholder = '例如群里其他机器人的名字，回车添加';
    box.append(tagList, input);
    form.append(box);

    const help = node('p', '群里别人（比如其他机器人）的名字。消息叫的是这些名字、又没叫它时，会标成“在叫别人”，它就不会去认领。', 'pf-other-help');
    help.id = 'pf-other-names-help';
    form.append(help);

    const foot = node('div', undefined, 'pf-other-foot');
    const status = node('p', '', 'pf-status pf-other-status');
    status.id = 'pf-other-status';
    status.setAttribute('role', 'status');
    status.setAttribute('aria-live', 'polite');
    const saveBtn = node('button', '✓ 保存称呼', 'pf-other-save');
    saveBtn.id = 'pf-other-save';
    saveBtn.type = 'submit';
    foot.append(status, saveBtn);
    form.append(foot);

    function setOtherStatus(kind, text) {
      status.className = 'pf-status pf-other-status' + (kind ? ' pf-status-' + kind : '');
      status.textContent = text || '';
      if (kind === 'failed') {
        box.setAttribute('aria-invalid', 'true');
        input.setAttribute('aria-invalid', 'true');
      } else {
        box.removeAttribute('aria-invalid');
        input.removeAttribute('aria-invalid');
      }
    }

    function syncOtherStatus() {
      if (state.saving) return;
      if (otherNamesDirty()) setOtherStatus('dirty', '有未保存的称呼改动');
      else if (status.dataset.savedNote) setOtherStatus('saved', status.dataset.savedNote);
      else setOtherStatus('', '');
    }

    function renderTags() {
      tagList.replaceChildren();
      for (let i = 0; i < state.otherNames.length; i++) {
        const name = state.otherNames[i];
        const li = node('li');
        const chip = node('span', undefined, 'pf-tag');
        chip.append(node('span', name));
        const rm = node('button', '×', 'pf-tag-remove');
        rm.type = 'button';
        rm.setAttribute('aria-label', '删除 ' + name);
        rm.onclick = () => {
          if (state.saving) return;
          state.otherNames.splice(i, 1);
          delete status.dataset.savedNote;
          renderTags();
          syncOtherStatus();
          input.focus();
        };
        chip.append(rm);
        li.append(chip);
        tagList.append(li);
      }
    }

    function addFromText(raw) {
      const parts = String(raw || '').split(/[,，、\n]+/);
      let added = false;
      for (const part of parts) {
        const cleaned = part.trim().replace(/^["'“”‘’「」『』]+|["'“”‘’「」『』]+$/g, '').replace(/\s+/g, ' ');
        if (!cleaned) continue;
        if (cleaned.length > 24) {
          setOtherStatus('failed', '“' + cleaned.slice(0, 12) + '…”超过 24 个字符。');
          return false;
        }
        if (/https?:\/\//i.test(cleaned)) {
          setOtherStatus('failed', '名字里不能包含网址。');
          return false;
        }
        if (state.otherNames.some(x => x.toLowerCase() === cleaned.toLowerCase())) continue;
        if (state.otherNames.length >= 60) {
          setOtherStatus('failed', '最多保存 60 个名字。');
          return false;
        }
        state.otherNames.push(cleaned);
        added = true;
      }
      if (added) {
        delete status.dataset.savedNote;
        renderTags();
      }
      return true;
    }

    box.addEventListener('click', e => {
      if (!e.target.closest('button')) input.focus();
    });
    input.addEventListener('input', () => {
      if (box.getAttribute('aria-invalid') === 'true') setOtherStatus('', '');
      syncOtherStatus();
    });
    input.addEventListener('keydown', e => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Enter') {
        e.preventDefault();
        if (!input.value.trim()) return;
        if (addFromText(input.value)) {
          input.value = '';
          syncOtherStatus();
        }
      }
    });
    input.addEventListener('paste', e => {
      const pasted = e.clipboardData?.getData('text') || '';
      if (/[,，、\n]/.test(pasted)) {
        e.preventDefault();
        if (addFromText(pasted)) {
          input.value = '';
          syncOtherStatus();
        }
      }
    });

    form.addEventListener('submit', async e => {
      e.preventDefault();
      if (state.saving) return;
      if (input.value.trim()) {
        if (!addFromText(input.value)) { input.focus(); return; }
        input.value = '';
      }
      state.saving = true;
      saveBtn.disabled = true;
      copyBtn.disabled = true;
      setOtherStatus('saving', '正在保存称呼…');
      try {
        const r = await api('/personas/' + encodeURIComponent(p.id) + '/other-names', 'PUT', {
          names: state.otherNames,
        });
        state.otherNames = Array.isArray(r.names) ? r.names.slice() : [];
        state.otherOriginal = state.otherNames.slice();
        const card = cardById(p.id);
        if (card) {
          card.other_names = state.otherNames.slice();
          card.other_names_customized = true;
          card.other_names_updated_at = r.updated_at;
        }
        renderTags();
        const note = '已保存 · ' + new Date().toLocaleTimeString() + '（共 ' + state.otherNames.length + ' 个名字，立即生效）';
        status.dataset.savedNote = note;
        setOtherStatus('saved', note);
      } catch (err) {
        setOtherStatus('failed', '保存称呼失败：' + err.message);
      } finally {
        state.saving = false;
        saveBtn.disabled = false;
        copyBtn.disabled = false;
      }
    });

    copyBtn.onclick = async () => {
      if (state.saving) return;
      if (input.value.trim()) {
        if (!addFromText(input.value)) { input.focus(); return; }
        input.value = '';
      }
      const others = (state.data?.personas || []).filter(x => x.id !== p.id);
      if (!others.length) {
        setOtherStatus('failed', '没有其他可复制的人格卡。');
        return;
      }
      state.saving = true;
      saveBtn.disabled = true;
      copyBtn.disabled = true;
      setOtherStatus('saving', '正在复制到其他卡…');
      try {
        const r = await api('/personas/' + encodeURIComponent(p.id) + '/other-names/copy', 'POST', {
          names: state.otherNames,
        });
        for (const tid of (r.copied_to || [])) {
          const target = cardById(tid);
          if (target) {
            target.other_names = Array.isArray(r.names) ? r.names.slice() : state.otherNames.slice();
            target.other_names_customized = true;
          }
        }
        const dirtySuffix = otherNamesDirty() ? '；当前卡请点“保存称呼”保存草稿' : '';
        const note = '已复制到其余 ' + (r.count ?? 0) + ' 张人格卡' + dirtySuffix;
        status.dataset.savedNote = note;
        setOtherStatus(otherNamesDirty() ? 'dirty' : 'saved', note);
      } catch (err) {
        setOtherStatus('failed', '复制失败：' + err.message);
      } finally {
        state.saving = false;
        saveBtn.disabled = false;
        copyBtn.disabled = false;
      }
    };

    renderTags();
    section.append(form);
    return section;
  }

  function editorBlock(p) {
    const wrap = node('div');
    const nameField = node('div', undefined, 'pf-field');
    nameField.append(node('label', '角色名（1–24 字符；保存后同步到称呼、消息记录、记忆、搜索和管理命令）'));
    const nameInput = node('input', undefined, 'pf-note-input');
    nameInput.id = 'pf-name-input';
    nameInput.maxLength = 24;
    nameInput.value = p.name || p.id;
    nameInput.placeholder = '例如：星糖';
    nameField.append(nameInput);
    nameField.append(node('p', '改名会同时改写人格卡标题和正文中的旧称呼；旧名字只保留为命令兼容前缀，不会再唤醒角色。', 'pf-sub'));
    wrap.append(nameField);
    const label = node('label', '人格内容（Markdown，UTF-8，≤ 64 KiB）', 'pf-field');
    const editor = node('textarea', undefined, 'pf-editor');
    editor.id = 'pf-editor';
    editor.value = p.content;
    editor.spellcheck = false;
    editor.setAttribute('aria-label', '人格卡内容');
    label.append(editor);
    wrap.append(label);
    const bytes = node('p', '', 'pf-bytes');
    bytes.id = 'pf-bytes';
    const count = () => { bytes.textContent = '当前 ' + new Blob([editor.value]).size + ' 字节 / 上限 65536'; };
    count();
    wrap.append(bytes);
    const noteField = node('div', undefined, 'pf-field');
    noteField.append(node('label', '本次修改说明（可选，会记入历史版本）'));
    const note = node('input', undefined, 'pf-note-input');
    note.id = 'pf-save-note';
    note.maxLength = 500;
    note.placeholder = '例如：调整口吻';
    noteField.append(note);
    wrap.append(noteField);
    const row = node('div', undefined, 'pf-actions');
    const save = node('button', '保存', 'primary-button');
    save.id = 'pf-save';
    save.type = 'button';
    save.disabled = true;
    save.onclick = () => saveCard(p.id);
    const revert = node('button', '放弃修改', 'quiet-button');
    revert.type = 'button';
    revert.onclick = () => {
      if (state.saving) return;
      editor.value = state.original;
      nameInput.value = state.originalName;
      note.value = '';
      count();
      syncDirty();
    };
    row.append(save, revert);
    wrap.append(row);
    const status = node('p', '内容与文件一致，没有未保存修改。', 'pf-status pf-status-saved');
    status.id = 'pf-save-status';
    wrap.append(status);
    editor.addEventListener('input', () => { count(); syncDirty(); });
    nameInput.addEventListener('input', syncDirty);
    return wrap;
  }

  async function saveCard(id) {
    if (state.saving) return;
    const editor = $('pf-editor');
    state.saving = true;
    $('pf-save').disabled = true;
    setStatus('saving', '正在保存…');
    try {
      const card = await api('/personas/' + encodeURIComponent(id), 'PUT', {
        name: $('pf-name-input').value.trim(),
        content: editor.value,
        base_version: state.baseVersion,
        note: $('pf-save-note').value || '',
      });
      upsertCard(card);
      state.original = card.content;
      state.originalName = card.name;
      state.baseVersion = card.content_version;
      state.saving = false;
      $('pf-save-note').value = '';
      const note = '已保存 · ' + new Date().toLocaleTimeString() + '。角色名“' + card.name + '”已同步到称呼、记录和命令；文件已写入人格目录，将在下一次读取目录或新建会话时生效；运行中会话仍使用启动时快照。' +
        (card.identity_sync_error ? ' 身份记录同步失败：' + card.identity_sync_error : '');
      renderList();
      renderDetail(card);
      $('pf-save-status').dataset.savedNote = note;
      syncDirty();
      $('pf-version-toggle').textContent = state.versionsFor === id ? '收起历史版本' : '历史版本（' + card.versions_count + '）';
      if (state.versionsFor === id) void fetchVersions(id);
    } catch (e) {
      state.saving = false;
      if (e.status === 409) {
        setStatus('failed', '保存失败：' + e.message);
        const reload = node('button', '重新加载最新内容', 'quiet-button');
        reload.type = 'button';
        reload.onclick = () => { if (confirm('放弃当前未保存的修改，重新加载文件内容？')) load(true); };
        $('pf-save-status').append(document.createTextNode(' '), reload);
      } else {
        setStatus('failed', '保存失败：' + e.message);
      }
      $('pf-save').disabled = false;
    }
  }

  function upsertCard(card) {
    const list = state.data.personas;
    const i = list.findIndex(p => p.id === card.id);
    if (i >= 0) list[i] = card; else list.push(card);
    state.data.count = list.length;
    if (card.active) state.data.active_id = card.id;
  }

  function actionBar(p) {
    const row = node('div', undefined, 'pf-actions');
    if (!p.active) {
      const act = node('button', '设为新会话默认卡', 'quiet-button');
      act.type = 'button';
      act.onclick = () => activate(p.id);
      row.append(act);
    }
    const dup = node('button', '复制', 'quiet-button');
    dup.type = 'button';
    dup.onclick = () => { if (allowLeave()) renderDetail(p, 'duplicate'); };
    const ver = node('button', state.versionsFor === p.id ? '收起历史版本' : '历史版本（' + (p.versions_count ?? 0) + '）', 'quiet-button');
    ver.id = 'pf-version-toggle';
    ver.type = 'button';
    ver.onclick = () => toggleVersions(p.id);
    const del = node('button', '删除', 'quiet-button danger-button');
    del.type = 'button';
    del.onclick = () => { if (allowLeave()) renderDetail(p, 'delete'); };
    row.append(dup, ver, del);
    return row;
  }

  async function activate(id) {
    if (!allowLeave()) return;
    state.saving = true;
    hideBanner();
    try {
      const r = await api('/personas/' + encodeURIComponent(id) + '/activate', 'POST', {});
      state.data.active_id = r.active_id;
      for (const p of state.data.personas) p.active = p.id === r.active_id;
      upsertCard(r.card);
      renderList();
      renderDetail(cardById(id));
      showBanner('ok', '已设为新会话默认卡。' + (r.note || '未指定人格的新会话会加载此卡；已有会话保留快照。'));
    } catch (e) {
      showBanner('error', '切换失败：' + e.message);
    } finally {
      state.saving = false;
      syncDirty();
    }
  }

  /* ---- 历史版本 ---- */
  function toggleVersions(id) {
    if (!allowLeave()) return;
    state.versionsFor = state.versionsFor === id ? null : id;
    renderDetail(cardById(id));
  }

  async function fetchVersions(id) {
    const box = $('pf-versions');
    if (!box) return;
    box.replaceChildren(node('p', '正在读取历史版本…', 'pf-loading'));
    try {
      const d = await api('/personas/' + encodeURIComponent(id) + '/versions');
      if (state.versionsFor !== id || !box.isConnected) return;
      box.replaceChildren();
      if (d.current.content_version !== state.baseVersion) {
        box.append(node('p', '文件已被外部修改。当前编辑器仍保留原内容与版本；保存或恢复前请重新加载。', 'pf-status-failed'));
      }
      if (!d.versions.length) box.append(node('p', '还没有历史版本；第一次通过管理页保存时会自动记录当前文件。', 'pf-sub'));
      for (const v of d.versions) {
        const row = node('div', undefined, 'pf-version');
        row.append(node('strong', 'v' + v.version));
        row.append(node('span', { create: '新建', save: '保存', duplicate: '复制', restore: '恢复', adopted: '接管', external: '外部改动' }[v.origin] || v.origin, 'pf-badge'));
        const meta = node('span', (v.name || '') + ' · ' + fmtTime(v.created_at) + ' · ' + (v.bytes ?? '—') + ' 字节 · ' +
          String(v.content_sha256 || '').slice(0, 12) + (v.note ? ' · ' + v.note : ''), 'pf-version-meta');
        row.append(meta);
        const restore = node('button', '恢复为此版本', 'quiet-button');
        restore.type = 'button';
        restore.onclick = () => restoreVersion(id, v.version);
        row.append(restore);
        box.append(row);
      }
    } catch (e) {
      box.replaceChildren(node('p', '历史版本读取失败：' + e.message, 'pf-status-failed'));
    }
  }

  async function restoreVersion(id, version) {
    if (!allowLeave()) return;
    if (!confirm('恢复为版本 v' + version + '？当前文件会被覆盖（会先自动保存为一个历史版本）。')) return;
    hideBanner();
    state.saving = true;
    try {
      const card = await api('/personas/' + encodeURIComponent(id) + '/restore', 'POST', {
        version, base_version: state.baseVersion, note: '',
      });
      upsertCard(card);
      showBanner('ok', '已恢复为版本 v' + version + '，并追加了一条“恢复”历史记录。');
      state.versionsFor = null;
      renderList();
      renderDetail(cardById(id));
    } catch (e) {
      if (e.status === 409) showBanner('error', '恢复失败：' + e.message, true);
      else showBanner('error', '恢复失败：' + e.message);
    } finally {
      state.saving = false;
      syncDirty();
    }
  }

  /* ---- 复制 / 删除 ---- */
  function duplicateBlock(p) {
    const box = node('div', undefined, 'pf-confirm');
    box.append(node('p', '复制「' + (p.name || p.id) + '」为一张新人格卡。'));
    const field = node('div', undefined, 'pf-field');
    field.append(node('label', '新人格 ID（1–80 字符，不能含路径分隔符，不要带 .md）'));
    const input = node('input', undefined, 'pf-id-input');
    input.placeholder = p.id + 'Copy';
    input.maxLength = 80;
    field.append(input);
    box.append(field);
    const row = node('div', undefined, 'pf-actions');
    const ok = node('button', '确认复制', 'primary-button');
    ok.type = 'button';
    const cancel = node('button', '取消', 'quiet-button');
    cancel.type = 'button';
    cancel.onclick = () => { if (allowLeave()) renderDetail(cardById(p.id)); };
    ok.onclick = async () => {
      if (state.saving) return;
      state.saving = true;
      ok.disabled = true;
      try {
        const card = await api('/personas/' + encodeURIComponent(p.id) + '/duplicate', 'POST', {
          new_id: input.value.trim(), note: '',
        });
        state.data.personas.push(card);
        state.data.count = state.data.personas.length;
        state.selected = card.id;
        showBanner('ok', '已复制为「' + card.id + '」。');
        renderList();
        renderDetail(card);
      } catch (e) {
        ok.disabled = false;
        showBanner('error', '复制失败：' + e.message);
      } finally {
        state.saving = false;
        syncDirty();
      }
    };
    row.append(ok, cancel);
    box.append(row);
    return box;
  }

  function deleteBlock(p) {
    const box = node('div', undefined, 'pf-confirm');
    box.append(node('p', '删除「' + (p.name || p.id) + '」会删除人格文件与全部历史版本，不可撤销。' +
      (p.active_sessions > 0 ? '该卡正被运行中的会话使用，后端会拒绝删除，需要先停止相关会话。' : '')));
    let select = null;
    if (p.active) {
      const field = node('div', undefined, 'pf-field');
      field.append(node('label', '这张卡是新会话默认卡，删除前需要选择替代卡：'));
      select = node('select', undefined, 'pf-id-input');
      const placeholder = node('option', '请选择替代卡…');
      placeholder.value = '';
      select.append(placeholder);
      for (const other of state.data.personas) {
        if (other.id === p.id) continue;
        const opt = node('option', (other.name || other.id) + '（' + other.id + '）');
        opt.value = other.id;
        select.append(opt);
      }
      field.append(select);
      box.append(field);
    }
    const row = node('div', undefined, 'pf-actions');
    const ok = node('button', '确认删除', 'quiet-button danger-button');
    ok.type = 'button';
    const cancel = node('button', '取消', 'quiet-button');
    cancel.type = 'button';
    cancel.onclick = () => { if (allowLeave()) renderDetail(cardById(p.id)); };
    ok.onclick = async () => {
      if (state.saving) return;
      if (p.active && select && !select.value) { showBanner('error', '请先选择替代卡。'); return; }
      ok.disabled = true;
      state.saving = true;
      try {
        const q = (p.active && select) ? '?replacement_id=' + encodeURIComponent(select.value) : '';
        const r = await api('/personas/' + encodeURIComponent(p.id) + q, 'DELETE');
        state.data.personas = state.data.personas.filter(x => x.id !== p.id);
        state.data.count = state.data.personas.length;
        state.data.active_id = r.active_id;
        for (const x of state.data.personas) x.active = x.id === r.active_id;
        state.selected = state.data.personas[0]?.id || null;
        showBanner('ok', '已删除「' + r.deleted + '」。' + (r.replacement_id ? '新会话默认卡已切换为「' + r.replacement_id + '」。' : ''));
        renderList();
        renderDetail(state.selected ? cardById(state.selected) : null);
      } catch (e) {
        ok.disabled = false;
        // 后端规则：运行中会话使用 / 默认卡未给替代卡时返回 409，直接展示 detail 说明
        const bindings = e.details?.bindings || [];
        showBanner('error', '删除失败：' + e.message + (bindings.length ? ' 相关会话：' + bindings.map(b => b.name || b.conversation_id).join('、') : ''));
      } finally {
        state.saving = false;
        syncDirty();
      }
    };
    row.append(ok, cancel);
    box.append(row);
    return box;
  }

  /* ---- 新建 ---- */
  function renderCreate() {
    state.mode = 'create';
    state.selected = null;
    detailBox.replaceChildren();
    detailBox.append(node('h3', '新建人格卡'));
    detailBox.append(node('p', '创建后立即写入人格目录，下一次读取目录或新建会话即可使用。', 'pf-sub'));
    const idField = node('div', undefined, 'pf-field');
    idField.append(node('label', '人格 ID（文件名，1–80 字符；不能含 \\ / : * ? " < > |；不要用 behavior / readme；不要带 .md）'));
    const idInput = node('input', undefined, 'pf-id-input');
    idInput.maxLength = 80;
    idInput.placeholder = '例如 little_whale_v3';
    idField.append(idInput);
    detailBox.append(idField);
    const editorField = node('div', undefined, 'pf-field');
    editorField.append(node('label', '人格内容（Markdown，非空，≤ 64 KiB；第一行“# 标题”会作为卡片名称）'));
    const editor = node('textarea', undefined, 'pf-editor');
    editor.id = 'pf-editor';
    editor.spellcheck = false;
    editor.placeholder = '# 新人格\n…';
    editorField.append(editor);
    detailBox.append(editorField);
    const noteField = node('div', undefined, 'pf-field');
    noteField.append(node('label', '说明（可选，记入历史版本）'));
    const note = node('input', undefined, 'pf-note-input');
    note.maxLength = 500;
    note.placeholder = '首次创建';
    noteField.append(note);
    detailBox.append(noteField);
    const status = node('p', '', 'pf-status');
    detailBox.append(status);
    const row = node('div', undefined, 'pf-actions');
    const ok = node('button', '创建', 'primary-button');
    ok.type = 'button';
    const cancel = node('button', '取消', 'quiet-button');
    cancel.type = 'button';
    cancel.onclick = () => { state.mode = 'view'; state.selected = state.data?.active_id || state.data?.personas[0]?.id || null; renderList(); renderDetail(state.selected ? cardById(state.selected) : null); };
    ok.onclick = async () => {
      if (state.saving) return;
      state.saving = true;
      ok.disabled = true;
      status.className = 'pf-status pf-status-saving';
      status.textContent = '正在创建…';
      try {
        const card = await api('/personas', 'POST', { id: idInput.value.trim(), content: editor.value, note: note.value || '' });
        state.data.personas.push(card);
        state.data.count = state.data.personas.length;
        state.mode = 'view';
        state.selected = card.id;
        showBanner('ok', '已创建「' + card.id + '」。');
        renderList();
        renderDetail(card);
      } catch (e) {
        ok.disabled = false;
        status.className = 'pf-status pf-status-failed';
        status.textContent = '创建失败：' + e.message;
      } finally {
        state.saving = false;
        syncDirty();
      }
    };
    row.append(ok, cancel);
    detailBox.append(row);
    renderList();
  }

  /* ---- 详情主渲染 ---- */
  function renderDetail(p, panel) {
    state.mode = 'view';
    detailBox.replaceChildren();
    if (!p) {
      detailBox.append(node('p', state.data && !state.data.personas.length
        ? '还没有人格卡。点击左侧“新建人格卡”开始。' : '选择左侧一张人格卡查看与编辑。', 'pf-empty'));
      return;
    }
    state.selected = p.id;
    state.original = p.content;
    state.originalName = p.name || p.id;
    state.baseVersion = p.content_version;
    state.otherNames = Array.isArray(p.other_names) ? p.other_names.slice() : [];
    state.otherOriginal = state.otherNames.slice();
    detailBox.append(node('h3', p.name || p.id));
    detailBox.append(node('p', 'ID：' + p.id + ' · 文件：' + p.file + ' · 内容版本 ' + String(p.content_version || '').slice(0, 12) +
      (p.updated_at ? ' · 更新于 ' + fmtTime(p.updated_at) : ''), 'pf-sub'));
    detailBox.append(chips(p));
    detailBox.append(node('p', p.summary ? '摘要：' + p.summary : '（文件中没有摘要行）', 'pf-sub'));
    detailBox.append(node('p', '生效状态：保存即写入人格文件；受管群聊下一轮采用新内容，旧轮次取消，QQ接收器保留。外部固定会话仍保留启动时快照。', 'pf-sub'));
    detailBox.append(actionBar(p));
    detailBox.append(otherNamesSection(p));
    // The four-dimension panel already owns its reads/writes and version
    // conflict handling; mount it here instead of building a second editor.
    if (window.TulpaBehaviorPages && typeof window.TulpaBehaviorPages.persona === 'function') {
      const dimensionHost = node('section', undefined, 'pf-section');
      window.TulpaBehaviorPages.persona(dimensionHost, p);
      detailBox.append(dimensionHost);
    }
    // Daily persona editing is the original text card; old dimension tables stay intact.
    if (panel === 'duplicate') detailBox.append(duplicateBlock(p));
    if (panel === 'delete') detailBox.append(deleteBlock(p));
    const editSection = node('section', undefined, 'pf-section');
    editSection.append(node('h4', '编辑内容'));
    editSection.append(editorBlock(p));
    detailBox.append(editSection);
    const bindSection = node('section', undefined, 'pf-section');
    bindSection.append(node('h4', '群绑定关系（' + p.bindings.length + '）'));
    bindSection.append(bindingsTable(p.bindings));
    detailBox.append(bindSection);
    const verSection = node('section', undefined, 'pf-section');
    verSection.append(node('h4', '历史版本'));
    const verBox = node('div');
    verBox.id = 'pf-versions';
    if (state.versionsFor === p.id) verBox.append(node('p', '正在读取历史版本…', 'pf-loading'));
    else verBox.append(node('p', '点击上方“历史版本”展开。', 'pf-sub'));
    verSection.append(verBox);
    detailBox.append(verSection);
    if (state.versionsFor === p.id) void fetchVersions(p.id);
    syncDirty();
  }

  function selectCard(id) {
    if (!allowLeave()) return;
    state.mode = 'view';
    state.versionsFor = null;
    hideBanner();
    renderList();
    renderDetail(cardById(id));
  }

  /* ---- 整体加载 ---- */
  async function load(keepSelection) {
    if (state.loading || state.saving) return;
    state.loading = true;
    $('pf-refresh').disabled = true;
    hideBanner();
    cardsBox.replaceChildren(node('p', '正在加载人格卡…', 'pf-loading'));
    try {
      const data = await api('/personas');
      state.data = data;
      $('pf-note').textContent = data.note || '';
      if (!keepSelection || !cardById(state.selected)) {
        state.selected = cardById(data.active_id)?.id || data.personas[0]?.id || null;
        if (state.mode !== 'create') state.mode = 'view';
      }
      renderList();
      if (state.mode !== 'create') renderDetail(state.selected ? cardById(state.selected) : null);
    } catch (e) {
      state.data = null;
      cardsBox.replaceChildren();
      detailBox.replaceChildren(node('p', '无法连接管理接口：' + e.message + '。请确认 Tulpa 管理页后端已启动（/api/admin/*），然后点击“重新加载”。', 'pf-empty'));
      showBanner('error', '人格卡列表加载失败：' + e.message, true);
    } finally {
      state.loading = false;
      $('pf-refresh').disabled = false;
    }
  }

  nav.addEventListener('click', () => {
    if (!allowLeave()) return;
    if (!dialog.open) dialog.showModal();
    load();
  });
  $('pf-refresh').onclick = () => { if (allowLeave()) load(true); };
  $('pf-close').onclick = () => { if (allowLeave()) dialog.close(); };
  dialog.addEventListener('cancel', e => { if (!allowLeave()) e.preventDefault(); });
  $('pf-new').onclick = () => {
    if (!state.data) { showBanner('error', '列表尚未加载成功，暂时不能新建。', true); return; }
    if (!allowLeave()) return;
    hideBanner();
    renderCreate();
  };
  const stImportBtn = $('pf-import-st');
  const stImportFile = $('pf-import-file');
  if (stImportBtn && stImportFile) {
    stImportBtn.onclick = () => {
      if (!state.data) { showBanner('error', '列表尚未加载成功，暂时不能导入。', true); return; }
      if (!allowLeave()) return;
      stImportFile.value = '';
      stImportFile.click();
    };
    stImportFile.onchange = async () => {
      const file = stImportFile.files && stImportFile.files[0];
      if (!file) return;
      if (state.saving) return;
      if (file.size > 16 * 1024 * 1024) {
        showBanner('error', '角色卡文件超过 16 MiB 上限。');
        return;
      }
      state.saving = true;
      stImportBtn.disabled = true;
      hideBanner();
      try {
        const buf = await file.arrayBuffer();
        const bytes = new Uint8Array(buf);
        let binary = '';
        for (let i = 0; i < bytes.length; i += 0x8000) {
          binary += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
        }
        const card = await api('/personas/import-card', 'POST', {
          filename: file.name,
          data_base64: btoa(binary),
        });
        state.data.personas.push(card);
        state.data.count = state.data.personas.length;
        state.mode = 'view';
        state.selected = card.id;
        const info = card.import_info || {};
        showBanner(
          info.truncated ? 'warn' : 'ok',
          '已导入 SillyTavern ' + String(info.spec_version || '').toUpperCase() +
          ' 角色卡「' + (card.name || card.id) + '」' +
          (info.lorebook_count ? '（含 ' + info.lorebook_count + ' 条世界书）' : '') +
          (info.truncated ? '；部分超长内容已按 64 KiB 上限自动截断。' : '。')
        );
        renderList();
        renderDetail(card);
      } catch (e) {
        showBanner('error', '导入酒馆角色卡失败：' + e.message);
      } finally {
        state.saving = false;
        stImportBtn.disabled = false;
      }
    };
  }
  // 深链：/#personas 直接打开本页
  if (location.hash === '#personas') nav.click();
})();
