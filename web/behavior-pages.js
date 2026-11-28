'use strict';
/* B.26 editors. Existing modules retain card, mood, owner and connection writes. */
(() => {
  const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;};
  const fmt=t=>t?new Date(t*1000).toLocaleString('zh-CN'):'无期限';
  async function api(path,method='GET',body,signal){
    if(window.TulpaAdminHome?.state.mock)throw Error('模拟布局不开放真实读写');
    const r=await fetch('/api/'+path,{method,cache:'no-store',headers:{'Content-Type':'application/json','X-ChatWeave-UI':'1'},body:body===undefined?undefined:JSON.stringify(body),signal:signal||AbortSignal.timeout(10000)});
    const d=await r.json();if(!r.ok){const e=Error((d.detail||'操作未确认')+(d.error_code?'（'+d.error_code+'）':''));e.data=d;e.status=r.status;throw e;}return d;
  }
  const button=(text,run)=>{const b=el('button',text,'ah-btn');b.type='button';b.onclick=async()=>{if(b.disabled)return;b.disabled=true;try{await run();}catch(e){b.closest('.bh-panel')?.querySelector('[role=status]')?.replaceChildren(el('span',e.message));}finally{b.disabled=false;}};return b;};
  const input=(type='text',value='')=>{const i=el('input');i.type=type;i.value=value;return i;};
  const label=(text,control)=>{const l=el('label',text,'bh-field');l.append(control);return l;};
  const select=rows=>{const s=el('select');for(const [v,t] of rows){const o=el('option',t);o.value=v;s.append(o);}return s;};
  const panel=title=>{const p=el('section',undefined,'bh-panel');p.append(el('h3',title));const status=el('p','','bh-status');status.setAttribute('role','status');p.append(status);return p;};
  const status=(p,s)=>p.querySelector('[role=status]').textContent=s;
  const dump=(p,obj)=>{p.textContent=JSON.stringify(obj,null,2);};
  const dimensions=new Map();
  function persona(host,card){
    const id=card.id,p=panel('人格卡与版本');host.append(p);
    p.append(el('p','四维已停用，不再影响语气、接话或表情；人格卡、情绪和成长记忆继续生效。','fp-note'));
    const out=el('pre',undefined,'bh-output');
    const sessions=input('text'),mode=select([['default','跟随实例默认'],['fixed','固定所选版本']]),version=input('number',1);version.min=1;version.step=1;
    const showEffective=d=>{dump(out,d);status(p,d.available===false?'版本 '+d.version+' 不可用：'+d.note:'实际版本 '+d.version+' · '+d.source+' · '+d.note);};
    p.append(el('h4','明确应用到指定会话'),label('会话编号（不按昵称匹配）',sessions),label('生效方式',mode),label('固定人格版本',version),button('读取会话实际生效版本',async()=>{if(!sessions.value.trim())throw Error('请填写会话编号');showEffective(await api('personality/effective/'+encodeURIComponent(sessions.value.trim())));}),button('确认应用到此会话',async()=>{if(!sessions.value.trim())throw Error('请填写会话编号');if(!confirm('只更改所填会话的下一轮来源，在途轮次保持；继续？'))return;const body={confirm:true,mode:mode.value};if(mode.value==='fixed')Object.assign(body,{persona_id:id,version:Number(version.value)});await api('personality/sessions/'+encodeURIComponent(sessions.value.trim()),'PUT',body);showEffective(await api('personality/effective/'+encodeURIComponent(sessions.value.trim())));}),out);
    void api('personality/'+encodeURIComponent(id)).then(d=>{status(p,'人格卡版本 '+d.version+' · '+(d.default_persona_id===id?'实例默认':'未设为实例默认'));}).catch(e=>status(p,'人格信息不可用：'+e.message));
  }
  function interpersonal(p){
    p.append(el('p','只影响指定对象；解除不满不删除记忆、不添加授权。全局心情仍在原「情绪与骰子」页。'));
    const contact=input(),bot=input(),pid=input(),mood=select(['平静','开心','关注','低落','烦躁'].map(x=>[x,x])),strength=input('range',.2),minutes=input('number',30),locked=input('checkbox'),updates=input('checkbox');strength.min=0;strength.max=1;strength.step=.05;updates.checked=true;minutes.min=0;
    const output=el('pre',undefined,'bh-output');
    for(const [t,n] of [['联系人标识',contact],['机器人标识（留空为默认）',bot],['人格ID（留空为默认）',pid],['心情',mood],['强度',strength],['覆盖分钟（0为不限）',minutes],['锁定此对象',locked],['允许此对象自动更新',updates]])p.append(label(t,n));
    function path(){if(!contact.value.trim())throw Error('请先填写联系人标识');return 'interpersonal/'+encodeURIComponent(contact.value.trim());}
    function query(){return '?'+new URLSearchParams({bot_id:bot.value.trim(),persona_id:pid.value.trim()});}
    async function show(d){dump(output,d);locked.checked=d.locked;updates.checked=d.updates_enabled;status(p,d.note||'状态已回读');}
    p.append(button('读取对象状态与因素',async()=>show(await api(path()+query()))),button('保存手动覆盖',async()=>show(await api(path()+'/override'+query(),'PUT',{primary:mood.value,intensity:Number(strength.value),until:Number(minutes.value)?Date.now()/1000+Number(minutes.value)*60:0,locked:locked.checked}))),button('保存锁定和自动更新',async()=>show(await api(path()+'/settings'+query(),'PUT',{locked:locked.checked,updates_enabled:updates.checked}))),button('解除本次不满',async()=>{if(!confirm('仅回落该对象情绪基线，不删记忆、不加权限，继续？'))return;await show(await api(path()+'/release'+query(),'POST',{}));}),button('打开全局情绪与决策记录',async()=>window.TulpaAdminHome.navigate('emotion')),output);
  }
  function social(p){
    p.append(el('p','通知状态由本机传输回执更新；unknown 表示结果未知，不会自动重发。','bh-status'));
    p.append(el('p','唯一社交授权与审批中心。连接Token权限仍由原「连接授权」管理；不提供主动新开私聊授权。保存不会解除暂停或开启自动回复。'));
    const kind=select([['group','群'],['contact','联系人']]),subject=input(),cap=select([['group_participate','群参与'],['respond_direct','回应收到的私聊'],['use_tools','工具使用']]),scope=select([['once','单次'],['timed','限时'],['long','长期']]),minutes=input('number',60);minutes.min=1;
    for(const [t,n] of [['对象类型',kind],['对象真实标识',subject],['能力',cap],['范围',scope],['限时分钟',minutes]])p.append(label(t,n));
    const list=el('div'),approvals=el('div'),notifications=el('div');
    const expiry=()=>scope.value==='timed'?Date.now()/1000+Number(minutes.value)*60:0;
    async function refresh(){
      const results=await Promise.allSettled([api('social/authorizations'),api('social/approvals?status=all'),api('social/notifications')]);
      for(const [index,root] of [list,approvals,notifications].entries()){
        root.replaceChildren(el('h4',['授权记录','审批中心','主人通知回执'][index]));const r=results[index];if(r.status==='rejected'){root.append(el('p','不可用：'+r.reason.message));continue;}
        const d=r.value;root.append(el('p',d.note));if(!d.items.length)root.append(el('p','暂无记录'));
        for(const row of d.items){const item=el('article',undefined,'bh-row');item.append(el('p',index===0?`${row.subject_type} ${row.subject_id} · ${row.capability} · ${row.scope} · ${row.state} · 到期 ${fmt(row.expires_at)} · 修订 ${row.revision}`:index===1?`${row.kind} ${row.subject_id} · ${row.capability} · ${row.state} · ${fmt(row.created)} · ${row.has_text?'有申请正文（不回显）':'无正文'}`:`${row.event_type} · ${row.state} · ${row.targets}个主人目标 · 尝试${row.attempts}次 · ${row.last_error||'无错误回执'} · 下次${fmt(row.next_attempt_at)}`));
          if(index===0&&row.state==='active')item.append(button('撤销此授权',async()=>{if(!confirm('撤销此能力并拦截未发送动作，继续？'))return;await api('social/authorizations/'+encodeURIComponent(row.id)+'/revoke','POST',{expected_revision:row.revision});await refresh();}));
          if(index===1&&row.state==='pending')for(const [action,text] of [['approve','批准'],['reject','拒绝（冷却）'],['ban','永久禁止']])item.append(button(text,async()=>{if(!confirm(text+'该对象？批准仅影响以后动作，不补发旧消息。'))return;await api('social/approvals/'+encodeURIComponent(row.id),'POST',{action,expected_revision:row.revision,scope:scope.value,expires_at:expiry()});await refresh();}));
          root.append(item);
        }
      }
      status(p,results.every(x=>x.status==='fulfilled')?'已回读服务端状态；待发通知不代表已送达。':'部分状态不可用，见下方原因。');
    }
    p.append(button('确认授予所列能力',async()=>{if(!subject.value.trim())throw Error('请填写对象标识');if(!confirm('仅授予所选对象、能力及期限；不扩大连接权限，继续？'))return;await api('social/authorizations','POST',{subject_type:kind.value,subject_id:subject.value.trim(),capabilities:[cap.value],scope:scope.value,expires_at:expiry(),confirm:true});await refresh();}),button('刷新审批及授权',refresh),button('主人身份与通知目标',async()=>window.TulpaAdminHome.navigate('master')),list,approvals,notifications);
    void refresh();
  }
  function drivers(p){
    p.append(el('p','归属在实际交接前复查；切换后旧代次结果不再发送。','bh-status'));
    const group=input(),driver=select([['controller','托管控制器'],['mcp','外部MCP驱动']]),out=el('pre',undefined,'bh-output');
    p.append(el('p','切换前停止旧归属并作废待发动作；停止/恢复不能复活旧动作。未登记群沿用既有状态，不假称已互斥。'),label('群标识',group),label('新自动驱动',driver),button('读取当前驱动',async()=>{dump(out,await api('drivers/groups'+(group.value.trim()?'?group_id='+encodeURIComponent(group.value.trim()):'')));}),button('停止旧驱动并确认切换',async()=>{if(!group.value.trim())throw Error('请填写群标识');if(!confirm('停止此群旧驱动的待发动作并切换归属？不会解除暂停或急停。'))return;dump(out,await api('drivers/groups/'+encodeURIComponent(group.value.trim())+'/claim','POST',{driver:driver.value,confirm:true,stop_old:true}));status(p,'切换以回执为准；真实群未代发验证。');}),out);
    void api('drivers/groups').then(d=>dump(out,d)).catch(e=>status(p,e.message));
    group.placeholder='机器人账号:group:群号';
  }
  const pages=new Map();
  function mount(host,id){
    let p=pages.get(id);if(!p){p=panel({interpersonal:'人际情绪',social:'社交授权与审批',drivers:'同群自动驱动',appearance:'主题与角色'}[id]);pages.set(id,p);({interpersonal,social,drivers,appearance:p=>window.TulpaStage?.preferences(p)})[id](p);}
    if(p.parentNode!==host)host.append(p);p.hidden=false;return p;
  }
  window.TulpaBehaviorPages={mount,persona,canLeavePersona:()=>![...dimensions.values()].some(d=>d.dirty)||confirm('有未保存的四维草稿，暂离后草稿仍保留，继续？'),api,el,button,label,input,select,status,panel};
})();
