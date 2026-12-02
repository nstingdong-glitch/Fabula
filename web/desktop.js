"use strict";
(function(){
  if(document.getElementById('desktop-settings'))return;
  const isDesktop=document.documentElement.dataset.desktop==='true';
  const icon=name=>`<svg aria-hidden="true"><use href="#i-${name}"/></svg>`;
  const el=id=>document.getElementById(id);
  window.TulpaRuntimeLogs={async export(){
    const response=await fetch('/api/desktop/runtime-logs/export',{cache:'no-store',signal:AbortSignal.timeout(20000)});
    if(!response.ok){const error=await response.json();throw Error(error.detail||'运行日志导出失败。');}
    const url=URL.createObjectURL(new Blob([await response.text()],{type:'application/json'}));
    const link=document.createElement('a');link.href=url;link.download='Fabula-runtime-logs.json';
    document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),60000);
  }};
  if(isDesktop){
    document.title='Fabula';
    document.querySelector('#welcome h2').textContent='从真实交流中，慢慢懂你。';
    document.querySelector('#welcome > p').textContent='留住重要的消息，理清值得继续的事。';
    const eyebrow=document.createElement('div');eyebrow.className='desktop-eyebrow';eyebrow.textContent='FABULA / 通信工作区';
    document.querySelector('#welcome h2').before(eyebrow);
    document.querySelectorAll('.suggestions button').forEach((button,i)=>button.insertAdjacentHTML('afterbegin',icon(['chat','watch','workspace'][i])));
    const badge=document.createElement('span');badge.className='desktop-local-badge';badge.textContent='本机工作空间';
    el('header-range').before(badge);
  }
  const settings=document.createElement('button');settings.id='desktop-settings';settings.className='desktop-settings-button';
  settings.innerHTML=icon('sliders')+'<span>模型与连接</span><span id="desktop-model-status">设置</span>';
  document.querySelector('.sidebar-bottom').prepend(settings);
  const dialog=document.createElement('dialog');dialog.id='desktop-config';dialog.className='desktop-config';
  dialog.setAttribute('aria-labelledby','desktop-config-title');
  dialog.innerHTML=`<div class="dialog-head"><h2 id="desktop-config-title">模型与连接</h2><button type="button" class="icon-button" id="desktop-config-close" aria-label="关闭设置">${icon('close')}</button></div>
  <div class="desktop-config-body">
    <p class="config-intro">内置聊天和外部 Agent 共用本机资料。只连接 Codex 等外部 Agent 时，无需填写模型 API Key。</p>
    <div class="desktop-settings-nav"><button type="button" id="desktop-open-mcp">连接外部 Agent / MCP</button></div>
    <details id="desktop-model-section" open><summary>模型 API 接入</summary><p class="config-intro">1. 选择支持方式 → 2. 填写或保留密钥 → 3. 保存 → 4. 检测。API Key 接入不等于订阅账号登录。请选择服务商并填写其提供的密钥与模型名称。保存后先检测，再按需试聊；不同模型的工具和图片能力以检测结果为准。</p><label for="desktop-provider">接入方式</label><select id="desktop-provider">${window.FabulaProviders.options()}</select>
      <form id="desktop-config-form" autocomplete="off">
        <label for="desktop-api-base">API 地址</label><input id="desktop-api-base" type="url" required placeholder="例如 https://api.deepseek.com" spellcheck="false" maxlength="2048"><small>填写基础地址，无需添加 /chat/completions。</small>
        <label for="desktop-api-key">API Key</label><input id="desktop-api-key" type="password" autocomplete="new-password" maxlength="4096"><small id="desktop-key-hint"></small>
        <label for="desktop-model">模型名称</label><input id="desktop-model" required placeholder="例如 deepseek-flash" spellcheck="false" maxlength="200"><small>须与服务商提供的模型 ID 一致，接口需支持流式输出与工具调用。</small>
        <details><summary>表情看图与自动保存</summary><p class="fp-note">网络搜索已独立到“感知与行动 → 网络搜索”，这里只保留看图与本地表情自动保存。</p><label class="desktop-check"><input id="desktop-model-vision" type="checkbox">服务商已明确此模型支持图片输入</label><small>已有核对原件可发送；读取新表情并理解内容需要模型支持看图。当前官方 deepseek-flash 支持图片输入，仍需启用本开关。</small><label class="desktop-check"><input id="desktop-auto-collect" type="checkbox">允许按人物卡和本轮上下文自动保存到本地表情库</label><small>默认关闭。每轮最多1张、每小时3张、累计100次；失败退避10分钟，UNKNOWN先核对。仅保存当前来源实际收到的图片，不逐图额外调用模型。文件夹：data/mcp-chat-library/，不读取或写入 QQ 收藏。</small></details>
        <div class="config-foot"><button type="submit" class="primary-button" id="desktop-config-save">保存模型设置</button><button type="button" id="desktop-model-test">检测已保存的模型</button></div><p id="desktop-model-test-status" class="fp-connect-stages" role="status">尚未检测；只读模型列表检测不会发起试聊。</p><small>只读检测不发送聊天、不消耗模型Tokens，不能据此确认实际推理成功。</small><section id="desktop-trial-panel" aria-label="单次试聊"></section>
      </form>
    </details>
    <details id="desktop-onebot-section"><summary>QQ 连接</summary>
      <div id="desktop-snowluma"></div>
      <details id="desktop-onebot-manual"><summary>高级设置：手动配置连接</summary>
      <form id="desktop-onebot-form" autocomplete="off">
        <p class="config-intro">这份连接用于实时群聊、QQ 回复、群管理和已授权的 MCP 群资料读取。本地聊天检索不受影响。</p>
        <label for="desktop-sender-url">本机 OneBot 地址</label><input id="desktop-sender-url" type="url" placeholder="http://127.0.0.1:3000" maxlength="2048">
        <label for="desktop-sender-token">访问 Token</label><input id="desktop-sender-token" type="password" autocomplete="new-password" maxlength="4096"><small>只保存在本机，不提供给外部 Agent。留空保留已存 Token。</small>
        <label for="desktop-events-url">实时事件地址 · 持续群聊</label><input id="desktop-events-url" type="url" placeholder="ws://127.0.0.1:3001" maxlength="2048"><small>在 SnowLuma 开启正向 WebSocket 服务。持续群聊从这里接收新消息，无需数据库实时读取。</small>
        <label for="desktop-events-token">事件 Token</label><input id="desktop-events-token" type="password" autocomplete="new-password" maxlength="4096"><small>填写 WebSocket 节点的 Token，可能与 HTTP 不同。留空保留；尚未设置时使用 HTTP Token。</small>
        <div class="config-foot"><button type="button" id="desktop-onebot-test">检测已保存的连接</button><button type="submit" class="primary-button" id="desktop-onebot-save">保存QQ连接</button></div>
        <p id="desktop-onebot-status" role="status"></p>
      </form>
      <p id="desktop-onebot-current" class="config-intro"></p>
      </details>
    </details>
    <section class="fp-desktop-preferences"><h3>窗口与启动</h3><p>关闭留在托盘由下方原偏好保存。开机启动仍使用原生托盘菜单中的原有开关，本页不扩建原生壳能力。</p><label class="desktop-check" id="desktop-background-label"><input id="desktop-background" type="checkbox">关闭窗口后留在托盘，继续提供 MCP 和实时读取</label>
    <small id="desktop-tray-hint">托盘菜单可以打开窗口、设置开机启动或彻底退出。退出会停止本机服务。</small>
    <p class="desktop-storage" id="desktop-storage"></p></section><p><a href="/api/desktop/diagnostics" download="Tulpa-diagnostics.json">导出运行诊断</a><small>包含系统与客户端版本、权限和错误类别，不包含聊天或密钥。</small></p>
    <p id="desktop-config-error" class="config-error" role="status"></p><button type="button" id="desktop-adopt-revision" hidden>回读并采用当前修订，保留输入</button>
  </div>`;
  document.body.append(dialog);

  let section='model',modelDirty=false,qqDirty=false,busy=false;
  const revisions={model:null,onebot:null};
  const trial=window.TulpaModelTrial.mount({root:el('desktop-trial-panel'),getRevision:()=>revisions.model,isDirty:()=>modelDirty,isVisible:()=>dialog.open&&section==='model',reload:()=>load('model',true)});
  function fillOnebot(s){
    el('desktop-sender-url').value=s.sender_url||'';el('desktop-sender-token').value='';el('desktop-sender-token').placeholder=s.has_sender_token?'已保存 · 留空保留':'访问Token（如需要）';
    el('desktop-events-url').value=s.events_url||'';el('desktop-events-token').value='';el('desktop-events-token').placeholder=s.has_events_token?'已保存 · 留空保留':'事件Token';
    el('desktop-onebot-current').textContent=(s.managed_onebot?'正在使用托管QQ；手动字段保存将被拒绝，须先明确撤销托管。':'手动连接可编辑；保存不会启用自动回复。')+(s.sender_url?' 当前HTTP：'+s.sender_url+(s.events_url?'；事件：'+s.events_url:'；未配置事件连接。'):' 尚未配置OneBot。');
  }
  const snow=window.TulpaSnowLuma.mount(el('desktop-snowluma'),{prefix:'desktop',onSaved:s=>{if(!qqDirty)fillOnebot(s);}});
  async function api(path,method='GET',body,revision){
    const headers={'Content-Type':'application/json','X-ChatWeave-UI':'1'};
    if(revision)headers['If-Match']=revision;
    const r=await fetch('/api/desktop/'+path,{method,cache:'no-store',headers,body:body===undefined?undefined:JSON.stringify(body),signal:AbortSignal.timeout(30000)});
    const d=await r.json();if(!r.ok){const e=Error(typeof d.detail==='string'?d.detail:'设置操作失败。');e.status=r.status;throw e;}return d;
  }
  async function load(target,force=false){
    dialog.dataset.loading='true';
    try {
    const [loaded,prefs]=await Promise.all([api('status'),api('preferences')]),s=loaded.settings;
    if((!target||target==='model')&&(!modelDirty||force)){
      el('desktop-api-base').value=s.api_base||'';el('desktop-provider').value=[...el('desktop-provider').options].find(o=>o.dataset.base===s.api_base)?.value||[...el('desktop-provider').options].find(o=>o.value===(s.model_status?.provider||s.provider))?.value||'custom';el('desktop-model').value=s.model||'';el('desktop-api-key').value='';el('desktop-api-key').required=!s.has_api_key;
      el('desktop-auto-collect').checked=!!s.auto_collect_stickers;el('desktop-model-vision').checked=!!s.model_vision;
      el('desktop-api-key').placeholder=s.has_api_key?'已保存 · 留空保留现有密钥':'输入自己的API Key';
      el('desktop-key-hint').textContent=s.has_api_key?'密钥已保存，不会回显；留空保留。':'离开页面会清除尚未保存的密钥输入。';revisions.model=loaded.settings_revision||null;
      trial.settings(loaded);
    }
    if((!target||target==='onebot')&&(!qqDirty||force)){fillOnebot(s);revisions.onebot=loaded.settings_revision||null;}
    el('desktop-model-status').textContent=s.configured?'已配置，连接仍待检测':'未配置';el('model-label').textContent=s.configured?s.model:'未配置模型';
    el('desktop-background').checked=!!prefs.background;el('desktop-background-label').hidden=el('desktop-tray-hint').hidden=!loaded.owned;
    el('desktop-storage').textContent=`Tulpa ${loaded.version} · 数据保存在 ${loaded.storage}` + (loaded.owned?'':'。当前为连接/浏览器模式；关闭留托盘偏好仅在原生自有实例显示，开机启动沿用原生托盘菜单。');
    return {s,prefs};
    } finally { dialog.dataset.loading='false'; }
  }
  function select(value){
    section=['onebot','preferences'].includes(value)?value:'model';dialog.dataset.section=section;dialog.dataset.formalRoute=section==='onebot'?'qq':section;
    if(section!=='model')trial.deactivate();
    el('desktop-config-title').textContent=section==='model'?'模型与接入':section==='onebot'?'QQ接入与维护':'窗口与启动偏好';
    el('desktop-model-section').open=section==='model';el('desktop-onebot-section').open=section==='onebot';
    el('desktop-adopt-revision').hidden=true;
  }
  async function open(value){
    if(value&&typeof value==='object')value=value.section;select(value);el('desktop-config-error').textContent='';
    if(dialog.open&&window.TulpaFormalPages&&window.TulpaAdminHome.state.detail!==dialog.dataset.formalRoute){window.TulpaAdminHome.navigate(dialog.dataset.formalRoute);return;}
    try{await load(section);}catch(e){el('desktop-config-error').textContent='设置读取失败：'+e.message+'。已有输入保留。';}
    if(!dialog.open)dialog.showModal();void snow.refresh();
    if(section==='model')trial.activate();
    if(section==='model'&&!el('desktop-reset-section')){
      const reset=document.createElement('section');reset.id='desktop-reset-section';el('desktop-model-section').append(reset);window.TulpaAdminHome?.renderFormal('model-reset',reset);
    }
  }
  window.TulpaDesktop={open,select,resume(value){select(value);void load(section).catch(e=>{el('desktop-config-error').textContent='当前设置无法回读，保留输入：'+e.message;});}};settings.onclick=()=>open('model');
  window.addEventListener('tulpa-open-settings',e=>open(e.detail));
  el('desktop-config-close').onclick=()=>dialog.close();
  el('desktop-open-mcp').onclick=()=>el('open-mcp').click();
  el('desktop-config-form').addEventListener('input',()=>{modelDirty=true;el('desktop-model-test-status').textContent='输入尚未保存；检测只使用已经保存的配置。';});
  el('desktop-onebot-form').addEventListener('input',()=>{qqDirty=true;});
  el('desktop-provider').onchange=()=>{
    const option=el('desktop-provider').selectedOptions[0];if(option.dataset.base){el('desktop-api-base').value=option.dataset.base;el('desktop-model').value=(option.dataset.models||'').split(',')[0]||'';modelDirty=true;el('desktop-config-error').textContent='已填入服务商建议值，尚未保存；请填写对应服务商的密钥并核对模型名称。';}
  };
  async function action(button,fn){
    if(busy)return;busy=true;button.disabled=true;el('desktop-config-error').textContent='处理中…';
    try{await fn();}
    catch(e){
      el('desktop-config-error').textContent=(e.status===409?'配置修订冲突，输入保留；先核对服务器状态。':e.status&&e.status<500?'操作失败，输入保留：':'结果未确认，输入保留；请先回读当前状态：')+e.message;
      if(e.status===409)el('desktop-adopt-revision').hidden=false;
    }finally{busy=false;button.disabled=false;}
  }
  el('desktop-adopt-revision').onclick=()=>action(el('desktop-adopt-revision'),async()=>{
    const d=await api('status');revisions[section]=d.settings_revision;el('desktop-adopt-revision').hidden=true;
    el('desktop-config-error').textContent='已回读并采用服务器修订，当前模型 '+(d.settings.model||'未配置')+'，QQ连接 '+(d.settings.managed_onebot?'托管':d.settings.sender_url?'手动已配置':'未配置')+'。输入未覆盖；再次保存才会提交。';
  });
  el('desktop-config-form').onsubmit=e=>{e.preventDefault();action(el('desktop-config-save'),async()=>{
    if(!revisions.model)throw Error('设置修订未知，请先重新读取配置。');
    await api('settings','PUT',{api_base:el('desktop-api-base').value,api_key:el('desktop-api-key').value,model:el('desktop-model').value,auto_collect_stickers:el('desktop-auto-collect').checked,model_vision:el('desktop-model-vision').checked},revisions.model);
    modelDirty=false;await load('model',true);el('desktop-model-test-status').textContent='已保存，尚未检测新配置。';el('desktop-config-error').textContent='模型设置已保存并回读，对下一次提问生效；未启用自动回复或解除停止。';window.dispatchEvent(new Event('tulpa-maintenance-changed'));
  });};
  el('desktop-model-test').onclick=()=>action(el('desktop-model-test'),async()=>{
    el('desktop-model-test-status').textContent='正在只读检测已保存的模型列表…';
    const r=await api('model/test','POST',{});
    const stages={not_configured:'未配置密钥',address:'地址不支持',network:'网络不可达',auth:'鉴权失败',models_unsupported:'模型列表不受支持，模型未验证',provider:'供应商返回错误',response:'响应不可读取',model:'模型未匹配',ready:'模型列表检测通过，实际推理待验证'};
    el('desktop-model-test-status').textContent=(r.ok&&r.stage==='ready'?'已连接（只读检测）':'未确认连接')+' · '+(stages[r.stage]||'未知阶段')+'\n'+(r.message||'')+(r.available?.length?'\n可见模型：'+r.available.join('、'):'');
    el('desktop-config-error').textContent='检测完成；没有发起聊天或消耗模型Tokens。';
  });
  async function testOneBot(){const r=await api('onebot/test','POST',{});el('desktop-onebot-status').textContent=r.message;el('desktop-config-error').textContent='已回读连接检测结果，自动回复状态独立。';}
  el('desktop-onebot-form').onsubmit=e=>{e.preventDefault();action(el('desktop-onebot-save'),async()=>{
    if(!revisions.onebot)throw Error('设置修订未知，请先重新读取配置。');
    await api('settings','PUT',{sender_url:el('desktop-sender-url').value,sender_token:el('desktop-sender-token').value,events_url:el('desktop-events-url').value,events_token:el('desktop-events-token').value},revisions.onebot);
    qqDirty=false;await load('onebot',true);el('desktop-config-error').textContent='QQ连接已保存并回读；未开启自动发言。可按需点击检测连接。';window.dispatchEvent(new Event('tulpa-maintenance-changed'));
  });};
  el('desktop-onebot-test').onclick=()=>action(el('desktop-onebot-test'),testOneBot);
  el('desktop-background').onchange=()=>action(el('desktop-background'),async()=>{await api('preferences','PUT',{background:el('desktop-background').checked});const p=await api('preferences');el('desktop-background').checked=!!p.background;el('desktop-config-error').textContent='窗口偏好已保存并回读。';});
  dialog.addEventListener('close',()=>{trial.deactivate();el('desktop-api-key').value='';el('desktop-sender-token').value='';el('desktop-events-token').value='';});
  const welcome=document.createElement('dialog');welcome.id='desktop-onboarding';welcome.className='desktop-config';
  welcome.innerHTML=`<div class="dialog-head"><h2>选择一条接入流程</h2><button type="button" id="desktop-onboarding-close">稍后设置</button></div><div class="desktop-config-body"><p>三条流程独立；已有配置直接复用，不必填写另外两条。</p><button id="desktop-mode-chat" class="desktop-mode">模型API接入</button><button id="desktop-mode-qq" class="desktop-mode">QQ接入与日常维护</button><button id="desktop-mode-mcp" class="desktop-mode">连接DSH / Codex / 外部AI工具</button><p id="desktop-onboarding-error" role="status"></p></div>`;
  document.body.append(welcome);el('desktop-onboarding-close').onclick=()=>welcome.close();
  el('desktop-mode-chat').onclick=()=>{welcome.close();void open('model');};
  el('desktop-mode-qq').onclick=()=>{welcome.close();void open('onebot');};
  el('desktop-mode-mcp').onclick=()=>{welcome.close();el('open-mcp').click();};
  load().catch(()=>{el('desktop-model-status').textContent='设置不可用';});
})();
