'use strict';
/* P2-02. Move existing editors into the shell; their modules own all writes. */
(() => {
  const $=id=>document.getElementById(id);
  const catalog=[
    ['personality-hub','head','人格与关系',null,null,'人格 · 演化 · 关系 · 统计'],
    ['memory-hub','head','记忆与生活',null,null,'长期记忆 · 生活时间线'],
    ['participation-hub','head','接话与情绪',null,null,'接话方式 · 情绪修复 · 逐人限制'],
    ['model','head','模型与接入','desktop-config','desktop-settings','API密钥 · 模型 · 分层检测'],
    ['personas','head','人格版本与绑定','personas-dialog','open-personas','原人格卡 · 历史版本 · 会话绑定'],
    ['persona-form','head','形态掷骰',null,null,'按人格卡分别配权重 · 群友每日随机 · 自定义组合'],
    ['memory','head','记忆管理','tulpa-dialog','open-tulpa','已有记忆 · 人工修正 · 来源'],
    ['life','head','生活连续性',null,null,'名字 · 自我记忆 · 近期事件 · 休息与提醒'],
    ['participation-stats','head','参与与关系统计',null,null,'接话率 · 旁观原因 · 关系概览'],
    ['evolution','head','人格与情绪变化',null,null,'核心锁定 · 慢漂移 · 本群表达 · 修复原因'],
    ['storage','body','记忆与数据位置',null,null,'当前路径 · 占用 · 打开目录 · 更改位置'],
    ['emotion','head','情绪与骰子（外部 MCP）','console-dialog',null,'原情绪状态 · 参数 · 演练'],
    ['interpersonal','head','人际情绪',null,null,'逐人影响 · 锁定 · 解除 · 变化因素'],
    ['files','head','文件与资料','artifacts-dialog','open-artifacts','原文件 · 提取内容 · 来源关联'],
    ['records','hand','聊天记录','chat-dialog','browse-chats','原文 · 图片'],
    ['external-sessions','hand','外部驱动会话','mcp-chat-manager','mcp-chat-open','群聊会话 · 人格快照'],
    ['permissions','foot','连接授权','permissions-dialog','open-permissions','原地编辑 · 有效凭据 · 独立撤销'],
    ['social','foot','社交授权与审批',null,null,'群与联系人 · 审批 · 主人通知回执'],
    ['drivers','foot','同群自动驱动',null,null,'当前归属 · 停旧切换 · 待发失效'],
    ['permission-edit','foot','编辑连接权限','permissions-edit-dialog',null,'同一连接与Token · 修订冲突'],
    ['group-policy','foot','当前会话群管理',null,null,'当前会话审批模式 · 原回执'],
    ['controller','foot','管理账号与获准群','product-components','open-product-components','管理QQ · 读取群 · 回复群 · 启用与停止'],
    ['qq','body','QQ接入与维护','desktop-config',null,'托管SnowLuma · 手动OneBot · 诊断'],
    ['external','body','连接外部AI工具','mcp-settings','open-mcp','DSH / Codex / 通用 · 原连接复用'],
    ['data','body','数据接入与同步','data-dialog','open-data','导入预览 · 同步 · 实时 · 语音'],
    ['components','body','组件与诊断',null,null,'归属 · 退出预览 · 日志 · 诊断'],
    ['master','settings','主人与控制指令','console-dialog',null,'原身份来源 · 指令回执'],
    ['onboarding','settings','首次引导',null,null,'五步 · 模型 · QQ与群 · 权限 · 人格卡 · 开始'],
    ['preferences','settings','窗口与启动偏好','desktop-config',null,'原托盘偏好 · 独立保存'],
    ['appearance','settings','主题与角色',null,null,'主题与静态立绘 · 独立预览 · 分别保存'],
    ['about','settings','外观与版本',null,null,'已有外观 · 数据目录 · 版本边界'],
  ];
  const merged=new Set(['personas','persona-form','memory','life','participation-stats','evolution','emotion','interpersonal','participation','objects']);
  const retired=new Set(['files','records','external-sessions','social','drivers','group-policy','external','data']);
  catalog.push(['participation','head','接话与话题概率',null,null,'普通接话 · 主动话题 · 原地保存'],['objects','head','逐人回应限制',null,null,'群与QQ · 权重 · 连续回应上限 · 冷却'],['local-stickers','hand','本地表情库',null,null,'本地原件 · 来源 · 自动保存与限额'],['plugin-hub','hand','早报海报与梗图',null,null,'本地梗图试做 · 60s早报 · 日报海报 · 本地扩展'],['network-search','hand','网络搜索',null,null,'搜索服务 · 密钥 · 群友配额 · 管理员测试'],['messages','foot','消息活动',null,null,'原消息 · 未投骰原因 · 实际回应与回执'],['errors','body','运行与错误记录',null,null,'近期问题 · 合并计数 · 本地导出']);
  const records=new Map(catalog.filter(r=>!retired.has(r[0])).map(([id,group,title,root,trigger,note])=>[id,{id,group,title,root,trigger,note,initialized:false}]));
  const nativeShowModal=HTMLDialogElement.prototype.showModal,nativeShow=HTMLDialogElement.prototype.show,nativeClose=HTMLDialogElement.prototype.close;
  let active=null,host=null,opening=false,navigating=false,switchAnchor=null,switchLabel=null;
  const roots=new Map();
  const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;};
  // “记忆管理”借用侧栏的 #tulpa-switch；用注释锚点记住原位，离开时归还。
  function borrowMemorySwitch(dialog){
    const toggle=$('tulpa-switch'),head=dialog?.querySelector('.tulpa-head');
    if(!toggle||!head||dialog.contains(toggle))return;
    if(!switchAnchor||!switchAnchor.isConnected){switchAnchor=document.createComment('formal:tulpa-switch');toggle.before(switchAnchor);}
    if(!switchLabel)switchLabel=el('label','行为记忆开关 ');
    switchLabel.append(toggle);head.append(switchLabel);
  }
  function returnMemorySwitch(){
    const toggle=$('tulpa-switch');
    if(!toggle||!switchLabel)return;
    if(switchAnchor?.isConnected)switchAnchor.after(toggle);
    else document.querySelector('.tulpa-nav')?.append(toggle);
    switchLabel.remove();switchLabel=null;
  }
  function recordFor(dialog){
    if(dialog.dataset.formalRoute)return records.get(dialog.dataset.formalRoute);
    if(dialog.id==='desktop-config')return records.get('model');
    if(dialog.id==='console-dialog')return records.get(dialog.dataset.consolePage==='master'?'master':'emotion');
    return [...records.values()].find(r=>r.root===dialog.id);
  }
  function openExisting(dialog,r){
    r.node=dialog;r.initialized=true;
    if(window.TulpaAdminHome?.state.mock)return;
    if(!opening){navigating=true;window.TulpaAdminHome?.navigate(r.id);navigating=false;}
    if(!host)return;
    if(dialog.parentNode!==host)host.append(dialog);
    dialog.classList.add('fp-editor');dialog.hidden=false;
    if(!dialog.open)nativeShow.call(dialog);
    active=r;roots.set(r.id,dialog);
  }
  function routeDialogOpen(dialog){
    const r=recordFor(dialog);
    if(!r || !window.TulpaAdminHome)return nativeShowModal.call(dialog);
    openExisting(dialog,r);
  }
  function routeDialogClose(dialog,value){
    const r=recordFor(dialog);
    nativeClose.call(dialog,value);
    if(r && active?.node===dialog && !opening){
      const was=active.id;
      queueMicrotask(()=>{if(active?.id===was && window.TulpaAdminHome?.state.detail===was)window.TulpaAdminHome.navigate(r.group);});
    }
  }
  // 只给登记过的页面弹窗套显式包装，不改 HTMLDialogElement.prototype。
  function wrapDialog(dialog){
    if(!dialog||dialog.dataset.formalDialogWrapped)return dialog;
    dialog.dataset.formalDialogWrapped='1';
    dialog.showModal=()=>routeDialogOpen(dialog);
    dialog.close=value=>routeDialogClose(dialog,value);
    return dialog;
  }
  for(const r of records.values())if(r.root)wrapDialog($(r.root));
  function deactivate(next){
    if(!active || active.id===next)return;
    const old=active;active=null;
    if(host)old.scrollTop=host.scrollTop;
    if(old.id==='memory')returnMemorySwitch();
    if(old.id==='group-policy')for(const key of ['group-admin-policy-control','group-admin-policy-note','group-admin-panel']){const n=$(key);if(n?._formalHome?.parentNode)n._formalHome.after(n);}
    if(old.node?.open)nativeClose.call(old.node);
    if(old.node)old.node.hidden=true;
    document.dispatchEvent(new CustomEvent('tulpa-formal-deactivate',{detail:old.id}));
    // Daily views are created anew when revisited, so discard the old mount.
    if(['messages','errors','local-stickers','plugin-hub','network-search','components','life','participation-stats','persona-form','evolution','personality-hub','memory-hub','participation-hub'].includes(old.id))old.node?.remove();
  }
  function invoke(r){
    if(['model','qq','preferences'].includes(r.id))return window.TulpaDesktop?.open(r.id==='qq'?'onebot':r.id);
    if(['emotion','master'].includes(r.id))return window.TulpaConsole?.open(r.id==='emotion'?'dice':'master');
    if(r.trigger)return $(r.trigger)?.click();
  }
  function mountContent(target,id){
    host=target;const r=records.get(id);if(!r)return;
    // Status refreshes render the shell repeatedly. Keep the current mounted
    // page instead of appending another live copy on each refresh.
    if(active?.id===id && active.node?.parentNode===host)return;
    deactivate(id);
    if(r.id==='onboarding'||r.id==='storage'){
      const module=r.id==='onboarding'?window.TulpaOnboarding:window.TulpaStorage;
      if(!module){const box=el('section',undefined,'fp-custom');box.id='fp-'+id;box.append(el('h2',r.title),el('p','该页面模块尚未加载；请完全重启 Fabula 后重试。','fp-note'));host.append(box);r.node=box;active=r;return;}
      r.node=module.mount(host);if(r.node)r.node.hidden=false;active=r;return;
    }
    if(['interpersonal','social','drivers','appearance'].includes(id)){
      r.node=window.TulpaBehaviorPages?.mount(host,id);active=r;return;
    }
    if(['messages','errors','local-stickers','components'].includes(id)){
      r.node=window.FabulaDaily?.mount(host,id);active=r;return;
    }
    if(id==='plugin-hub'){
      r.node=window.FabulaPlugins?.mount(host);active=r;return;
    }
    if(id==='network-search'){
      if(!window.TulpaNetworkSearch){const box=el('section',undefined,'fp-custom');box.append(el('h2',r.title),el('p','该页面模块尚未加载；请完全重启 Fabula 后重试。','fp-note'));host.append(box);r.node=box;active=r;return;}
      r.node=window.TulpaNetworkSearch.mount(host);active=r;return;
    }
    if(['personality-hub','memory-hub','participation-hub'].includes(id)){
      if(!window.TulpaHubs){const box=el('section',undefined,'fp-custom');box.append(el('h2',r.title),el('p','该页面模块尚未加载；请完全重启 Fabula 后重试。','fp-note'));host.append(box);r.node=box;active=r;return;}
      r.node=window.TulpaHubs.mount(host,id);active=r;return;
    }
    if(id==='life'){
      if(!window.TulpaLife){const box=el('section',undefined,'fp-custom');box.append(el('h2',r.title),el('p','该页面模块尚未加载；请完全重启 Fabula 后重试。','fp-note'));host.append(box);r.node=box;active=r;return;}
      r.node=window.TulpaLife.mount(host);active=r;return;
    }
    if(id==='participation-stats'){
      if(!window.TulpaParticipationStats){const box=el('section',undefined,'fp-custom');box.append(el('h2',r.title),el('p','该页面模块尚未加载；请完全重启 Fabula 后重试。','fp-note'));host.append(box);r.node=box;active=r;return;}
      r.node=window.TulpaParticipationStats.mount(host);active=r;return;
    }
    if(id==='persona-form'){
      if(!window.TulpaPersonaForm){const box=el('section',undefined,'fp-custom');box.append(el('h2',r.title),el('p','该页面模块尚未加载；请完全重启 Fabula 后重试。','fp-note'));host.append(box);r.node=box;active=r;return;}
      r.node=window.TulpaPersonaForm.mount(host);active=r;return;
    }
    if(id==='evolution'){
      if(!window.TulpaEvolution){const box=el('section',undefined,'fp-custom');box.append(el('h2',r.title),el('p','该页面模块尚未加载；请完全重启 Fabula 后重试。','fp-note'));host.append(box);r.node=box;active=r;return;}
      r.node=window.TulpaEvolution.mount(host);active=r;return;
    }
    if(['participation','objects'].includes(id)){
      r.node=el('section',undefined,'fp-custom');r.node.append(el('h2',r.title));host.append(r.node);window.TulpaClosureControls?.mount(r.node,id);active=r;return;
    }
    if(r.id==='about') {
      if(!r.node){r.node=el('section',undefined,'fp-custom');r.node.id='fp-'+id;window.TulpaAdminHome.renderFormal(id,r.node);}
      if(r.node.parentNode!==host)host.append(r.node);r.node.hidden=false;active=r;return;
    }
    if(r.id==='workspace'||r.id==='watch-thread') {
      if(!r.node){r.node=el('section',undefined,'fp-custom fp-compact');r.node.id='fp-'+id;r.node.append(el('h2',r.title),el('p',r.id==='workspace'?'选择工作区后使用下方原输入区；创建与任务均需明确操作。':'继续现有关注对话；页面挂载不会生成模型回复。','fp-note'));
        if(r.id==='workspace') {const d=el('details');d.open=true;d.append(el('summary','工作区目录'));if($('new-workspace'))d.append($('new-workspace'));if($('workspace-list'))d.append($('workspace-list'));r.node.append(d);}
      }
      if(r.node.parentNode!==host)host.append(r.node);r.node.hidden=false;active=r;
      if(id==='workspace')window.TulpaWorkspaces?.refresh();return;
    }
    if(r.id==='group-policy') {
      if(!r.node){r.node=el('section',undefined,'fp-custom');r.node.id='fp-group-policy';r.node.append(el('h2',r.title),el('p','只维护当前普通聊天会话的原审批策略。主人身份、群授权与连接权限仍为各自已有来源；本包不合并来源。','fp-note'));
        for(const key of ['group-admin-policy-control','group-admin-policy-note','group-admin-panel']){const n=$(key);if(n){const mark=document.createComment('formal:'+key);n.before(mark);n._formalHome=mark;r.node.append(n);}}
        const b=el('button','回到当前聊天','quiet-button');b.onclick=()=>window.TulpaAdminHome.navigate('overview');r.node.append(b);}
      for(const key of ['group-admin-policy-control','group-admin-policy-note','group-admin-panel']){const n=$(key);if(n)r.node.append(n);}
      if(r.node.parentNode!==host)host.append(r.node);r.node.hidden=false;active=r;return;
    }
    const dialog=r.node?.isConnected?r.node:$(r.root);
    wrapDialog(dialog);
    if(id==='memory')borrowMemorySwitch(dialog);
    if(dialog && r.initialized){
      if(r.id==='model'||r.id==='qq'||r.id==='preferences')window.TulpaDesktop?.resume(r.id==='qq'?'onebot':r.id);
      if(r.id==='emotion'||r.id==='master')window.TulpaConsole?.select(r.id==='emotion'?'dice':'master');
      opening=true;try{openExisting(dialog,r);}finally{opening=false;}
      document.dispatchEvent(new CustomEvent('tulpa-formal-activate',{detail:id}));return;
    }
    if(dialog?.open)nativeClose.call(dialog);
    if(!navigating){opening=true;try{invoke(r);}finally{opening=false;}}
  }
  function mount(target,id){
    const previous=active?.id,top=records.get(id)?.scrollTop||0;
    mountContent(target,id);
    // One scroller serves every formal page. A new page starts at its heading;
    // returning to an editor restores that editor's own reading position.
    if(previous!==id){
      target.scrollTop=top;
      requestAnimationFrame(()=>{if(host===target&&active?.id===id)target.scrollTop=top;});
    }
  }
  function landing(group){
    const box=el('div',undefined,'ah-grid fp-directory');

    for(const r of records.values()){
      if(r.group!==group||merged.has(r.id)||['permission-edit','workspace-detail','watch-edit','watch-thread'].includes(r.id))continue;
      const b=el('button',undefined,'ah-entry');b.type='button';b.dataset.formalLink=r.id;b.append(el('b',r.title),el('span',r.note));b.onclick=()=>window.TulpaAdminHome.navigate(r.id);box.append(b);
    }
    if(group==='body')for(const [id,title,note] of [['runtime','运行控制','暂停 · 急停 · 模式 · 动作'],['usage','用量与预算','明细 · 价格 · 策略 · 当日追加']]){const b=el('button',undefined,'ah-entry');b.type='button';b.append(el('b',title),el('span',note));b.onclick=()=>window.TulpaAdminHome.navigate(id);box.prepend(b);}
    return box;
  }
  function tabs(group,current){
    const wrap=el('nav',undefined,'fp-tabs');wrap.setAttribute('aria-label','页面导航');
    const back=el('button','返回分类','ah-btn');back.onclick=()=>window.TulpaAdminHome.navigate(group);wrap.append(back);
    for(const r of records.values())if(r.group===group&&!merged.has(r.id)&&!['permission-edit','workspace-detail','watch-edit','watch-thread'].includes(r.id)){const b=el('button',r.title,'ah-btn');b.setAttribute('aria-current',r.id===current?'page':'false');b.onclick=()=>window.TulpaAdminHome.navigate(r.id);wrap.append(b);}
    return wrap;
  }
  window.TulpaFormalPages={records,mount,deactivate,landing,tabs,wrapDialog,groupFor:id=>records.get(id)?.group};
  // No mutation scan or independent timer. Existing modules own reads/lifecycle.
})();
