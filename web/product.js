'use strict';
// Installed software entry. All operations use real saved product APIs.
(async () => {
  const api = (path, method = 'GET', body) => window.FabulaApi.apiRequest('/api/desktop/' + path, {method, body});
  let product;
  try { product = await api('product'); } catch { return; }
  if (!product.installed) return;
  document.title = 'Fabula';
  try { localStorage.removeItem('tulpa-fe-mock'); } catch {}
  window.TulpaAdminHome?.enter();
  const mock = document.getElementById('ah-mock-toggle');
  if (mock) mock.closest('label').hidden = true;
  window.TulpaSnowLuma?.suggestFolder(product.snowluma_folder);
  const onboarding = await api('start').catch(() => null);
  window.TulpaOnboarding?.consider(onboarding, product);
  const dialog = document.createElement('dialog');
  dialog.className = 'wide-dialog';
  dialog.id = 'product-components';
  dialog.innerHTML = `<div class="dialog-head"><h2>组件与自动聊天</h2><button id="pc-close" type="button">关闭</button></div>
    <p>SnowLuma、自动聊天控制器均从 Fabula 管理。首次连接需本人同意协议并登录 QQ；之后复用已保存的授权和配置。</p>
    <button id="pc-snow" class="quiet-button" type="button">连接 QQ / SnowLuma 状态与修复</button>
    <p id="pc-snow-status" role="status"></p>
    <h3>自动聊天控制器</h3><p>使用“人格”页面选中的人格及“模型设置”中的模型和 Key。自动聊天支持 DeepSeek、智谱 GLM、Z.ai、OpenRouter 及兼容 OpenAI 的自定义地址；实际能力以具体服务商与型号为准。人格、模型或 QQ 绑定变化后重新载入；旧队列不重发。</p>
    <label class="field-label">主人 QQ<input id="pc-admin" inputmode="numeric" maxlength="12"></label>
    <label class="field-label">明确授权的群号（最多八个，用空格或逗号分隔）<input id="pc-groups" maxlength="120"></label>
    <label class="field-label">运行方式<select id="pc-mode"><option value="observe">观察（不调用模型）</option><option value="live">实际自动聊天</option></select></label>
    <label class="field-label">人格前缀<select id="pc-core"><option value="core">精简核心（推荐，可回滚）</option><option value="full">完整人格卡</option></select></label>
    <label class="checkbox-field"><input type="checkbox" id="pc-cloud">我授权将上述群消息交给当前模型服务商处理（可能产生模型费用）</label>
    <label class="checkbox-field"><input type="checkbox" id="pc-enabled" disabled>自动回复已启用（服务器状态）</label>
    <p>保存配置会停用自动回复，QQ连接保持；之后需要明确点击“启用已保存的自动回复”。主人QQ来自现有控制器配置，与设置页主人账号来源尚未合并。</p>
    <div class="reply-actions"><button id="pc-save" class="quiet-button">保存配置并停用自动回复</button><button id="pc-enable" class="quiet-button">启用已保存的自动回复</button><button id="pc-stop" class="quiet-button">停止控制器</button><button id="pc-resume" class="quiet-button">恢复处理新消息（不重发旧消息）</button><button id="pc-refresh" class="quiet-button">刷新状态</button></div>
    <p id="pc-status" role="status"></p><pre id="pc-details" style="white-space:pre-wrap"></pre>
    <p>停止控制器、暂停 AI 和紧急停止都会保留 QQ 在线。急停在顶栏；解除急停后，还须在运行控制台恢复暂停。彻底退出请用托盘菜单，按归属关闭本软件启动的组件。</p>`;
  document.body.append(dialog);
  window.TulpaFormalPages?.wrapDialog?.(dialog);
  const el = id => document.getElementById('pc-' + id);
  const button = document.createElement('button');
  button.type = 'button'; button.className = 'ah-legacy-component-entry';
  button.id = 'open-product-components'; button.hidden = true;
  const title = document.createElement('b'); title.textContent = '组件与自动聊天';
  const sub = document.createElement('span'); sub.textContent = 'SnowLuma · 控制器 · 启停';
  button.append(title, sub);
  document.body.append(button); // P1: one editor, reached from the six-entry navigation.
  let dirty = false;
  let savedConfig = null;
  dialog.querySelectorAll('input,select').forEach(input => input.addEventListener('input', () => { dirty = true; }));
  async function refresh(fill = false) {
    try {
      const [state, snow] = await Promise.all([api('controller'), api('snowluma/managed')]);
      const cfg = state.settings;
      savedConfig = cfg;
      el('enabled').checked = !!cfg.enabled;
      if (fill && !dirty) {
        el('admin').value = cfg.admin_qq || ''; el('groups').value = (cfg.groups || []).join(' ');
        el('mode').value = cfg.mode || 'observe'; el('cloud').checked = !!cfg.cloud_approved;
        el('enabled').checked = !!cfg.enabled;
        el('core').value = state.persona_core || cfg.persona_core || 'core';
      }
      el('status').textContent = state.phase + '：' + state.message;
      el('snow-status').textContent = 'SnowLuma：' + (snow.phase_label || snow.phase) + '。' + (snow.message || '') + (snow.account ? ' · QQ ' + snow.account : '');
      const d = state.details;
      el('details').textContent = d ? JSON.stringify({运行方式:d.mode,排队群数:d.queued_groups,急停:d.emergency_stop,最近原因:d.last_reason,计数:d.counters}, null, 2) : '';
    } catch (error) { el('status').textContent = error.message; }
  }
  let pollTimer = 0;
  function stopPolling() { if (pollTimer) { clearInterval(pollTimer); pollTimer = 0; } }
  function startPolling() { if (!dialog.open) return; stopPolling(); pollTimer = setInterval(() => { if (dialog.open && !document.hidden) void refresh(); }, 3000); }
  dialog.addEventListener('close', stopPolling);
  document.addEventListener('tulpa-formal-activate', event => { if (event.detail === 'controller') startPolling(); });
  button.onclick = () => { if (!dialog.open) dialog.showModal(); startPolling(); void refresh(true); };
  el('close').onclick = () => dialog.close();
  el('snow').onclick = () => { dialog.close(); window.dispatchEvent(new CustomEvent('tulpa-open-settings', {detail:{section:'onebot'}})); };
  el('refresh').onclick = () => void refresh(!dirty);
  el('save').onclick = async () => {
    if (el('save').disabled) return;
    if (savedConfig?.enabled && !confirm('保存本次配置会停用自动回复，QQ连接保持。之后需单独启用。继续保存？')) return;
    el('save').disabled = true;
    try {
      await api('controller', 'PUT', {admin_qq:el('admin').value.trim(), groups:el('groups').value.split(/[\s,，;；]+/).filter(Boolean),
        reply_groups:savedConfig?.reply_groups || [],
        mode:el('mode').value, enabled:false, cloud_approved:el('cloud').checked, persona_id:savedConfig?.persona_id || '',
        persona_core:el('core').value});
      dirty = false; await refresh(true);
      el('status').textContent += ' · 配置已保存，自动回复未启用。';
      window.dispatchEvent(new Event('tulpa-maintenance-changed'));
    } catch (error) { el('status').textContent = error.message; }
    finally { el('save').disabled = false; }
  };
  el('enable').onclick = async () => {
    if (el('enable').disabled) return;
    if (dirty) { el('status').textContent='请先保存输入，再明确启用已保存配置。'; return; }
    el('enable').disabled=true;
    try {
      const current=await api('controller');
      if (!confirm('启用已保存配置：'+(current.settings.mode==='live'?'实际自动聊天，可能产生模型费用并在授权群发言。':'仅观察，不调用模型。')+' 全局暂停、急停、权限和预算仍独立生效。继续？'))return;
      const cfg=current.settings;
      await api('start','POST',{admin_qq:cfg.admin_qq,groups:cfg.groups,reply_groups:cfg.reply_groups,
        mode:cfg.mode,cloud_approved:cfg.cloud_approved,persona_id:cfg.persona_id,persona_core:current.persona_core||cfg.persona_core||'core'});
      await refresh(true);window.dispatchEvent(new Event('tulpa-maintenance-changed'));
    } catch(error) { await refresh();el('status').textContent='启用结果未确认，请核对当前服务器状态：'+error.message; }
    finally { el('enable').disabled=false; }
  };
  el('stop').onclick = async () => {
    try { await api('controller/stop', 'POST', {}); dirty = false; await refresh(true); }
    catch (error) { el('status').textContent = error.message; }
  };
  el('resume').onclick = async () => {
    try {
      const current=await api('controller');
      const circuit=current.details?.circuit||'';
      const unknown=circuit==='send_unknown';
      const notice=circuit?('检测到熔断原因：'+circuit+'；将清除熔断，不重发旧消息。'):'';
      if (!confirm((unknown?'上次有一条发送结果未知，保留该记录且不重发。':'')+notice+'只恢复处理之后的新消息，不解除全局暂停或急停。继续？')) return;
      if(circuit)await api('controller/reset-circuit', 'POST', {});
      await api('controller/reset-stop', 'POST', {});
      const cfg=current.settings;
      await api('start','POST',{admin_qq:cfg.admin_qq,groups:cfg.groups,reply_groups:cfg.reply_groups,
        mode:cfg.mode,cloud_approved:cfg.cloud_approved,persona_id:cfg.persona_id,persona_core:current.persona_core||cfg.persona_core||'core'});
      await refresh();
      window.dispatchEvent(new Event('tulpa-maintenance-changed'));
    }
    catch (error) { el('status').textContent = error.message; }
  };
  if (product.acceptance_mode) {
    const warning = document.createElement('p'); warning.textContent = '隔离启动验收中：外网访问已阻断。正常双击启动不使用此模式。';
    warning.className = 'ah-stale'; document.querySelector('.ah-footbar')?.prepend(warning);
  }
})();
