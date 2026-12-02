/* Fabula 扩展插件管理页 · 接入 /api/admin/daily/* 插件端点
   涵盖：群聊日报与 60s 早报海报生成预览、pHash 表情去重、ChineseBQB/ZIP 导入、
   CLIP/sqlite-vec 向量状态、MaiBot 海马体整理、链接秒懂测试。 */
'use strict';
(() => {
  const el = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (text !== undefined && text !== null) n.textContent = String(text);
    if (cls) n.className = cls;
    return n;
  };
  const fmtTime = ts => ts ? new Date(Number(ts) * 1000).toLocaleString() : '—';

  async function api(path, method, body) {
    const r = await fetch('/api/admin/daily' + path, {
      method: method || 'GET',
      cache: 'no-store',
      headers: { 'Content-Type': 'application/json', 'x-chatweave-ui': '1' },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(45000),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      const msg = typeof d.detail === 'string' ? d.detail : '请求失败（HTTP ' + r.status + '）';
      throw new Error(msg);
    }
    return d;
  }

  function renderKvGrid(pairs) {
    const dl = el('dl', undefined, 'daily-facts');
    for (const [k, v] of pairs) {
      dl.append(el('dt', k), el('dd', v));
    }
    return dl;
  }

  function mount(host) {
    const root = el('section', undefined, 'fp-custom daily-page plug-page');
    root.id = 'fp-plugin-hub';
    root.append(el('h2', '群聊插件工作台（本地梗图 · 早报 · 海报 · 表情与记忆）'));
    root.append(el(
      'p',
      '所有写操作只在本机回环控制台执行；开源模型权重与表情大包按需从本地目录导入，不在未授权时自动外发或消耗对话模型预算。',
      'fp-note'
    ));

    const statusLine = el('p', '正在读取插件运行状态…', 'daily-status');
    const summaryBox = el('div', undefined, 'plug-card');
    const posterSection = el('section', undefined, 'plug-card');
    const stickerSection = el('section', undefined, 'plug-card');
    const workshopSection = el('section', undefined, 'plug-card');
    const hippoSection = el('section', undefined, 'plug-card');
    root.append(statusLine, summaryBox, posterSection, workshopSection, stickerSection, hippoSection);

    let cachedInsights = null;

    function withBusy(btn, fn) {
      return async () => {
        if (btn.disabled) return;
        btn.disabled = true;
        try {
          await fn();
        } finally {
          if (root.isConnected) btn.disabled = false;
        }
      };
    }

    async function refreshInsights() {
      try {
        const data = await api('/insights', 'GET');
        if (!root.isConnected) return;
        cachedInsights = data;
        statusLine.textContent = '插件状态已更新（' + new Date().toLocaleTimeString() + '）。';
        renderSummary(data);
        populateGroupDefault(data);
        renderPosterList(data.posters || []);
        renderHippoTopics(data.hippocampus_topics || []);
      } catch (e) {
        statusLine.textContent = '状态读取失败：' + e.message;
      }
    }

    function renderSummary(d) {
      summaryBox.replaceChildren(el('h3', '1. 向量检索（sqlite-vec）与视觉匹配引擎状态'));
      const vf = d.vectors?.facts || {};
      const vs = d.vectors?.stickers || {};
      const vh = d.vectors?.hippocampus || {};
      const cl = d.clip || {};
      const dup = d.sticker_duplicates || {};
      summaryBox.append(renderKvGrid([
        ['事实向量索引', (vf.mode || 'unknown') + ' · 已索引 ' + (vf.count ?? 0) + ' 条（' + (vf.dim || 256) + '维）'],
        ['表情语义向量', (vs.mode || 'unknown') + ' · 已索引 ' + (vs.count ?? 0) + ' 张'],
        ['海马体话题向量', (vh.mode || 'unknown') + ' · 已索引 ' + (vh.count ?? 0) + ' 个话题'],
        ['Chinese-CLIP 引擎', (cl.active_backend || 'hybrid') + (cl.weights_present ? '（ONNX 权重已就绪）' : '（未检测到 vision.onnx/text.onnx，自动启用混合局部语义匹配；权重目录：' + (cl.model_dir || '') + '）')],
        ['pHash 相似冗余', '发现 ' + (dup.groups ?? 0) + ' 组相似重复表情，可瘦身 ' + (dup.redundant_count ?? 0) + ' 张'],
        ['今日 60s 早报缓存', d.briefing_today ? (d.briefing_today.title + '（' + d.briefing_today.count + ' 条）') : '尚未拉取今日早报'],
      ]));
      const btn = el('button', '刷新引擎状态', 'quiet-button');
      btn.type = 'button';
      btn.onclick = () => refreshInsights();
      const act = el('div', undefined, 'daily-actions');
      act.append(btn);
      summaryBox.append(act);
    }

    // ---- 2. 群聊日报视觉海报 & 60s 早报 ----
    posterSection.append(el('h3', '2. 群聊日报海报与每日 60 秒早报'));
    const pFilters = el('div', undefined, 'daily-filters');
    const gWrap = el('label', 'QQ 群号');
    const groupInput = el('input');
    groupInput.placeholder = '例如 123456789';
    gWrap.append(groupInput);

    const dWrap = el('label', '日期（可选）');
    const dateInput = el('input');
    dateInput.type = 'date';
    dWrap.append(dateInput);

    const tWrap = el('label', '海报配色主题');
    const themeSel = el('select');
    for (const [val, txt] of [
      ['claude', 'Claude 暖橙'],
      ['gpt', 'GPT 清雅绿'],
      ['deepseek', 'DeepSeek 深蓝'],
      ['newspaper', '早报报刊风'],
    ]) {
      const opt = el('option', txt);
      opt.value = val;
      themeSel.append(opt);
    }
    tWrap.append(themeSel);
    pFilters.append(gWrap, dWrap, tWrap);
    posterSection.append(pFilters);

    const pActions = el('div', undefined, 'daily-actions');
    const btnGroupPoster = el('button', '生成群聊日报海报', 'primary-button');
    const btnMorningPoster = el('button', '生成 60s 早报海报', 'quiet-button');
    const btnMorningText = el('button', '预览 60s 早报文本', 'quiet-button');
    [btnGroupPoster, btnMorningPoster, btnMorningText].forEach(b => { b.type = 'button'; });
    pActions.append(btnGroupPoster, btnMorningPoster, btnMorningText);
    posterSection.append(pActions);

    const posterStatus = el('p', '', 'daily-status');
    const posterPreview = el('div', undefined, 'plug-preview');
    const posterList = el('div', undefined, 'plug-list');
    posterSection.append(posterStatus, posterPreview, posterList);

    function populateGroupDefault(d) {
      if (!groupInput.value.trim() && Array.isArray(d.groups) && d.groups.length) {
        groupInput.value = d.groups[0];
      }
    }

    function showPosterResult(res) {
      posterPreview.replaceChildren();
      if (!res.url) return;
      const img = el('img', undefined, 'plug-poster-img');
      img.src = res.url;
      img.alt = res.filename || '群聊海报';
      const link = el('a', '下载原图：' + (res.filename || 'poster.png'), 'quiet-button');
      link.href = res.url;
      link.download = res.filename || 'poster.png';
      posterPreview.append(img, el('div', undefined, 'daily-actions'));
      posterPreview.lastChild.append(link);
    }

    function renderPosterList(items) {
      posterList.replaceChildren();
      if (!items.length) return;
      posterList.append(el('p', '近期已生成海报：', 'fp-note'));
      const row = el('div', undefined, 'daily-actions');
      for (const it of items.slice(0, 6)) {
        const b = el('button', it.filename + '（' + Math.round((it.bytes || 0) / 1024) + ' KB）', 'quiet-button');
        b.type = 'button';
        b.onclick = () => showPosterResult(it);
        row.append(b);
      }
      posterList.append(row);
    }

    btnGroupPoster.onclick = withBusy(btnGroupPoster, async () => {
      posterStatus.textContent = '正在统计今日消息并渲染高分辨率海报…';
      try {
        const res = await api('/poster', 'POST', {
          kind: 'group',
          group_id: groupInput.value.trim(),
          date: dateInput.value || '',
          theme: themeSel.value,
        });
        if (!root.isConnected) return;
        posterStatus.textContent = '群聊日报海报已生成（' + res.filename + '，共统计 ' + (res.stats?.total_messages ?? 0) + ' 条消息）。';
        showPosterResult(res);
        refreshInsights();
      } catch (e) {
        if (root.isConnected) posterStatus.textContent = '生成失败：' + e.message;
      }
    });

    btnMorningPoster.onclick = withBusy(btnMorningPoster, async () => {
      posterStatus.textContent = '正在获取 60s 早报并渲染海报…';
      try {
        const res = await api('/poster', 'POST', {
          kind: 'morning',
          group_id: groupInput.value.trim(),
          date: dateInput.value || '',
          theme: themeSel.value,
        });
        if (!root.isConnected) return;
        posterStatus.textContent = '每日 60s 早报海报已生成（' + res.filename + '）。';
        showPosterResult(res);
        refreshInsights();
      } catch (e) {
        if (root.isConnected) posterStatus.textContent = '生成早报海报失败：' + e.message;
      }
    });

    btnMorningText.onclick = withBusy(btnMorningText, async () => {
      posterStatus.textContent = '正在拉取今日 60s 早报…';
      try {
        const res = await api('/briefing', 'POST', { force_refresh: false });
        if (!root.isConnected) return;
        posterStatus.textContent = res.ok ? '早报获取成功。' : ('未获取成功：' + (res.error || ''));
        posterPreview.replaceChildren(el('pre', res.formatted_text || JSON.stringify(res, null, 2)));
        refreshInsights();
      } catch (e) {
        if (root.isConnected) posterStatus.textContent = '早报获取失败：' + e.message;
      }
    });

    workshopSection.id = 'meme-workshop';
    workshopSection.append(el('h3', '3. 本地动态梗图工坊（零费用 · 本机试做预览）'));
    workshopSection.append(el('p', '选一个模板，给测试头像做张梗图。这里只在本机预览，不会发到 QQ；群聊中可直接叫她摸头、举牌、做喜报或给图片加字。', 'fp-note'));
    const memeFields = el('div', undefined, 'daily-filters');
    const memeTemplateLabel = el('label', '梗图模板');
    const memeTemplate = el('select');
    memeTemplate.setAttribute('aria-label', '梗图模板');
    memeTemplateLabel.append(memeTemplate);
    const memeTextLabel = el('label', '梗图文案');
    const memeText = el('input');
    memeText.maxLength = 36;
    memeText.value = '今天也要开心';
    memeText.setAttribute('aria-label', '梗图文案');
    memeTextLabel.append(memeText);
    const memeSampleLabel = el('label', '样例名字');
    const memeSample = el('input');
    memeSample.maxLength = 24;
    memeSample.value = '测试群友';
    memeSample.setAttribute('aria-label', '样例名字');
    const memeSamples = el('datalist');
    memeSamples.id = 'meme-sample-speakers';
    memeSample.setAttribute('list', memeSamples.id);
    memeSampleLabel.append(memeSample, memeSamples);
    memeFields.append(memeTemplateLabel, memeTextLabel, memeSampleLabel);
    const memeSpecs = new Map();
    memeTemplate.onchange = () => {
      const spec = memeSpecs.get(memeTemplate.value) || {};
      memeText.maxLength = spec.text_max || 36;
      memeTextLabel.firstChild.textContent = spec.text_required
        ? '梗图文案（' + (spec.text_min || 1) + '–' + (spec.text_max || 36) + '字）'
        : '梗图文案（选填，最多36字）';
    };
    const memeButton = el('button', '本机试生成', 'primary-button');
    memeButton.type = 'button';
    memeButton.disabled = true;
    const memeStatus = el('p', '正在读取模板…', 'daily-status');
    memeStatus.setAttribute('role', 'status');
    const memePreview = el('div', undefined, 'plug-preview meme-preview');
    const sliceLabel = el('label', undefined, 'meme-life-toggle');
    const sliceToggle = el('input');
    sliceToggle.type = 'checkbox';
    sliceToggle.setAttribute('aria-label', '启用今日生活切片');
    sliceToggle.disabled = true;
    sliceLabel.append(sliceToggle, document.createTextNode(' 启用今日生活切片'));
    const sliceStatus = el('span', '', 'fp-note');
    workshopSection.append(memeFields, memeButton, memeStatus, memePreview, sliceLabel, sliceStatus);
    workshopSection.append(el('p', '生活切片按北京时间生成四段日常背景，在“生活记录”中只读查看；关闭后停止注入，已有记录保留。', 'fp-note'));
    api('/meme-workshop').then(data => {
      for (const item of data.templates || []) {
        memeSpecs.set(item.id, item);
        const option = el('option', item.name + (item.animated ? ' · 动图' : item.preserves_animation ? ' · 可保留动画' : ''));
        option.value = item.id;
        memeTemplate.append(option);
      }
      memeButton.disabled = false;
      memeTemplate.onchange();
      sliceToggle.disabled = false;
      sliceToggle.checked = data.daily_life_slices !== false;
      for (const speaker of data.sample_speakers || []) {
        const option = el('option');
        option.value = speaker.display_name || speaker.tag;
        memeSamples.append(option);
      }
      memeStatus.textContent = '模板就绪；临时作品 ' + data.temporary_count + ' 张，默认保留最近 ' + data.max_ephemeral + ' 张。';
    }).catch(error => { memeStatus.textContent = '模板暂不可读：' + error.message; });
    memeButton.onclick = async () => {
      memeButton.disabled = true;
      memeStatus.textContent = '正在本机制作…';
      try {
        const data = await api('/meme-workshop/preview', 'POST', {
          template: memeTemplate.value, text: memeText.value, sample_label: memeSample.value,
        });
        const img = el('img', undefined, 'meme-result');
        img.alt = '本地梗图试做预览';
        img.src = data.data_url;
        memePreview.replaceChildren(img);
        memeStatus.textContent = '本机试做完成 · ' + data.format + ' · ' + data.frames + ' 帧 · ' + Math.round(data.bytes/1024) + ' KB';
      } catch (error) {
        memeStatus.textContent = '试做未完成：' + error.message;
      } finally {
        memeButton.disabled = false;
      }
    };
    sliceToggle.onchange = async () => {
      const enabled = sliceToggle.checked;
      sliceToggle.disabled = true;
      try {
        await api('/life-slices/settings', 'POST', { enabled });
        sliceStatus.textContent = enabled ? ' 已启用' : ' 已关闭';
      } catch (error) {
        sliceToggle.checked = !enabled;
        sliceStatus.textContent = ' 保存失败：' + error.message;
      } finally { sliceToggle.disabled = false; }
    };

    // ---- 4. 表情包瘦身（pHash 去重）与开源表情包底库导入 ----
    stickerSection.append(el('h3', '4. 表情包瘦身（pHash 去重）与开源表情包批量导入'));
    const sActions = el('div', undefined, 'daily-actions');
    const btnStarter = el('button', '安装内置入门表情包（8 张）', 'primary-button');
    const btnDedupScan = el('button', 'pHash 去重扫描', 'quiet-button');
    const btnDedupApply = el('button', '清理相似重复表情', 'quiet-button');
    [btnStarter, btnDedupScan, btnDedupApply].forEach(b => { b.type = 'button'; });
    sActions.append(btnStarter, btnDedupScan, btnDedupApply);
    stickerSection.append(sActions);

    const pImpFilters = el('div', undefined, 'daily-filters');
    const pWrap = el('label', 'ChineseBQB 文件夹或 .zip 压缩包路径');
    const pathInput = el('input');
    pathInput.placeholder = '例如 D:\\memes\\ChineseBQB_v2 或 D:\\memes\\pack.zip';
    pathInput.className = 'plug-wide-input';
    pWrap.append(pathInput);
    const btnImportPack = el('button', '导入本地表情包/ZIP', 'quiet-button');
    btnImportPack.type = 'button';
    pImpFilters.append(pWrap, btnImportPack);
    stickerSection.append(pImpFilters);

    const stickerOut = el('pre', '等待操作…');
    stickerSection.append(stickerOut);

    btnStarter.onclick = withBusy(btnStarter, async () => {
      stickerOut.textContent = '正在写入内置入门表情包并生成 pHash / 语义向量…';
      try {
        const res = await api('/sticker-starter-pack', 'POST', {});
        if (!root.isConnected) return;
        stickerOut.textContent = JSON.stringify(res, null, 2);
        refreshInsights();
      } catch (e) {
        if (root.isConnected) stickerOut.textContent = '失败：' + e.message;
      }
    });
    btnDedupScan.onclick = withBusy(btnDedupScan, async () => {
      stickerOut.textContent = '正在计算并扫描全库 pHash 相似度…';
      try {
        const res = await api('/sticker-dedup', 'POST', { apply: false, max_distance: 5 });
        if (!root.isConnected) return;
        stickerOut.textContent = JSON.stringify(res, null, 2);
      } catch (e) {
        if (root.isConnected) stickerOut.textContent = '扫描失败：' + e.message;
      }
    });
    btnDedupApply.onclick = withBusy(btnDedupApply, async () => {
      if (!confirm('确认清理 pHash 距离 ≤ 5 的重复表情包？每组将保留使用次数最多/体积最大的一张原图。')) return;
      stickerOut.textContent = '正在清理重复表情…';
      try {
        const res = await api('/sticker-dedup', 'POST', { apply: true, max_distance: 5 });
        if (!root.isConnected) return;
        stickerOut.textContent = JSON.stringify(res, null, 2);
        refreshInsights();
      } catch (e) {
        if (root.isConnected) stickerOut.textContent = '清理失败：' + e.message;
      }
    });
    btnImportPack.onclick = withBusy(btnImportPack, async () => {
      const p = pathInput.value.trim();
      if (!p) { stickerOut.textContent = '请先填写表情包文件夹或 ZIP 的本机路径。'; return; }
      stickerOut.textContent = '正在扫描导入（自动 pHash 去重 + 标签语义索引）…';
      try {
        const res = await api('/sticker-pack-import', 'POST', { path: p, max_files: 300 });
        if (!root.isConnected) return;
        stickerOut.textContent = JSON.stringify(res, null, 2);
        refreshInsights();
      } catch (e) {
        if (root.isConnected) stickerOut.textContent = '导入失败：' + e.message;
      }
    });

    // ---- 4. MaiBot 海马体整理 & 链接秒懂测试 ----
    hippoSection.append(el('h3', '5. 海马体话题整理（MaiBot 参照）与链接秒懂测试'));
    const hRow = el('div', undefined, 'daily-actions');
    const btnHippo = el('button', '整理近期群话题与群友印象', 'quiet-button');
    btnHippo.type = 'button';
    hRow.append(btnHippo);
    hippoSection.append(hRow);

    const lRow = el('div', undefined, 'daily-filters');
    const lWrap = el('label', '分享链接即时解析测试（B站 / GitHub / 公开文章）');
    const urlInput = el('input');
    urlInput.className = 'plug-wide-input';
    urlInput.placeholder = '例如 https://github.com/Mai-with-u/MaiBot';
    lWrap.append(urlInput);
    const btnLinkTest = el('button', '解析链接摘要', 'quiet-button');
    btnLinkTest.type = 'button';
    lRow.append(lWrap, btnLinkTest);
    hippoSection.append(lRow);

    const hippoTopicsBox = el('div');
    const linkOut = el('pre', '');
    hippoSection.append(hippoTopicsBox, linkOut);

    function renderHippoTopics(items) {
      hippoTopicsBox.replaceChildren();
      if (!items.length) {
        hippoTopicsBox.append(el('p', '暂无已整理的海马体话题（群聊每积累约 15 条消息会自动触发，或点击上方按钮手动整理）。', 'fp-note'));
        return;
      }
      for (const t of items) {
        const box = el('div', undefined, 'daily-message');
        box.append(el('strong', (t.topic || '话题') + '（热度 ' + t.strength + '）'), el('p', t.summary));
        hippoTopicsBox.append(box);
      }
    }

    btnHippo.onclick = withBusy(btnHippo, async () => {
      linkOut.textContent = '正在压缩归档最近 48 小时的群聊片段…';
      try {
        const res = await api('/hippocampus-consolidate', 'POST', {
          group_id: groupInput.value.trim(),
          lookback_hours: 48,
        });
        if (!root.isConnected) return;
        renderHippoTopics(res.topics || []);
        linkOut.textContent = '整理完成：新增/更新 ' + res.topics_consolidated + ' 个话题，更新 ' + res.impressions_updated + ' 位群友印象。';
        refreshInsights();
      } catch (e) {
        if (root.isConnected) linkOut.textContent = '整理失败：' + e.message;
      }
    });

    btnLinkTest.onclick = withBusy(btnLinkTest, async () => {
      const u = urlInput.value.trim();
      if (!u) { linkOut.textContent = '请输入 HTTPS 链接。'; return; }
      linkOut.textContent = '正在通过 SSRF 安全通道解析链接…';
      try {
        const res = await api('/link-preview', 'POST', { url: u });
        if (!root.isConnected) return;
        linkOut.textContent = JSON.stringify(res, null, 2);
      } catch (e) {
        if (root.isConnected) linkOut.textContent = '解析失败：' + e.message;
      }
    });

    host.append(root);
    refreshInsights();
    return root;
  }

  window.FabulaPlugins = { mount };
})();
