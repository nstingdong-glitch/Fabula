/* Existing rule/ledger settings, each with one daily entry. */
(() => {
 'use strict';
 const el=(tag,text)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;return n;};
 async function api(path='',body,method){const write=!!body||method==='DELETE';const r=await fetch('/api/admin/runtime/closure'+path,{method:method||(body?'PUT':'GET'),headers:write?{'Content-Type':'application/json','x-tulpa-ui':'1'}:{},body:body?JSON.stringify(body):undefined,cache:'no-store'});const d=await r.json();if(!r.ok)throw Error(d.detail||'保存未完成');return d;}
 function field(form,label,type='number'){const l=el('label',label),n=el('input');n.type=type;l.append(n);form.append(l);return n;}
 const PRESETS={quiet:{label:'安静',react:.42,later:.34,observe:.24,seconds:12},natural:{label:'自然',react:.32,later:.26,observe:.22,seconds:8},active:{label:'活跃',react:.24,later:.18,observe:.12,seconds:5}};
 const presetOf=s=>{for(const [key,p] of Object.entries(PRESETS)){if(Math.abs(Number(s.attention_react_threshold)-p.react)<.001&&Math.abs(Number(s.attention_later_threshold)-p.later)<.001&&Math.abs(Number(s.attention_observe_threshold)-p.observe)<.001)return key;}return 'custom';};
 let selectedGroup='';
 function settingsView(host,kind){const form=el('form');form.className='cs-form-grid';const note=el('p'),fields={};let current=null,preset=null,groupSelect=null,inherit=null;
  if(kind==='participation'){
    const groupLabel=el('label','调整哪个群');groupSelect=el('select');
    const global=el('option','全局默认（所有未单独设置的群）');global.value='';groupSelect.append(global);
    groupLabel.append(groupSelect);form.append(groupLabel);
    const presetLabel=el('label','接话档位');preset=el('select');
    for(const [value,title] of [['quiet','安静：少接话'],['natural','自然：普通闲聊也会接'],['active','活跃：尽量接话'],['custom','自定义']]){const o=el('option',title);o.value=value;preset.append(o);}
    presetLabel.append(preset);form.append(presetLabel);
    fields.attention_enabled=field(form,'启用上下文选择性参与','checkbox');
    const advanced=el('details');advanced.append(el('summary','高级：阈值、概率与延迟'));
    fields.ordinary_probability=field(advanced,'普通接话概率（仅关闭注意力时生效）');
    fields.topic_probability=field(advanced,'主动话题概率');
    fields.attention_react_threshold=field(advanced,'直接接话阈值（0–1）');
    fields.attention_later_threshold=field(advanced,'稍后接话阈值（0–1）');
    fields.attention_observe_threshold=field(advanced,'旁观阈值（0–1）');
    fields.attention_later_seconds=field(advanced,'稍后接话延迟（秒）');
    form.append(advanced);
    for(const [k,n] of Object.entries(fields)){if(n.type!=='checkbox'){n.min=0;n.max=k==='attention_later_seconds'?120:1;n.step=k==='attention_later_seconds'?1:.01;}}
    host.append(el('p','先选群；全局默认管所有未单独设置的群，群设置只覆盖接话档位、阈值、概率和延迟，预算仍全局。直接@、叫名字、任务、私聊和动作请求始终免筛。'));
  }
  else{fields.default_topup=field(form,'默认追加Token');fields.timezone=field(form,'账期时区','text');host.append(el('p','账期调整不清账，不恢复已用额度。'));}
  const save=el('button','保存设置');save.type='submit';save.className='ah-btn primary';form.append(save);
  if(groupSelect){inherit=el('button','恢复跟随全局');inherit.type='button';inherit.disabled=true;}
  host.append(form,note);
  if(inherit)host.append(inherit);
  if(groupSelect)groupSelect.onchange=()=>{selectedGroup=groupSelect.value;load();};
  async function load(){
    try{
      const path=kind==='participation'&&selectedGroup?'?group='+encodeURIComponent(selectedGroup):'';
      const d=await api(path);
      if(groupSelect){
        const groups=d.groups||[];
        if(selectedGroup&&!groups.includes(selectedGroup))selectedGroup='';
        groupSelect.replaceChildren();const global=el('option','全局默认（所有未单独设置的群）');global.value='';groupSelect.append(global);
        for(const id of groups){const o=el('option','群 '+id);o.value=id;groupSelect.append(o);}
        groupSelect.value=selectedGroup;
      }
      current=d.settings;
      for(const [k,n] of Object.entries(fields)){if(k==='timezone')n.value=d.budget.timezone;else if(n.type==='checkbox')n.checked=!!current[k];else n.value=current[k];}
      if(preset)preset.value=presetOf(current);
      if(inherit)inherit.disabled=!selectedGroup||current.inherits;
      const scope=!groupSelect?'':selectedGroup?(current.inherits?'群 '+selectedGroup+' 当前跟随全局':'群 '+selectedGroup+' 使用独立设置'):'当前调整全局默认';
      const mode=current.attention_enabled?'上下文注意力判断':'普通概率回退';
      note.textContent=d.log_error?'持久记录故障，自动请求已拒绝。':(groupSelect?scope+'；当前生效：'+mode+'。':'设置来自当前共享账本与预算规则。');
    }catch(e){note.textContent=e.message;}
  }
  if(preset)preset.onchange=()=>{if(preset.value==='custom'){note.textContent='自定义：直接修改下方高级阈值。';return;}const p=PRESETS[preset.value];fields.attention_react_threshold.value=p.react;fields.attention_later_threshold.value=p.later;fields.attention_observe_threshold.value=p.observe;fields.attention_later_seconds.value=p.seconds;note.textContent='已载入「'+p.label+'」档；'+(selectedGroup?'保存后只影响群 '+selectedGroup:'保存后影响所有未单独设置的群')+'。';};
  if(inherit)inherit.onclick=async()=>{if(!selectedGroup)return;try{await api('/group/'+encodeURIComponent(selectedGroup),undefined,'DELETE');await load();note.textContent='已恢复跟随全局。';}catch(error){note.textContent=error.message;}};
  form.onsubmit=async e=>{e.preventDefault();if(!current)return;try{const body={revision:current.revision};if(groupSelect&&selectedGroup)body.group_id=selectedGroup;if(preset)body.attention_preset=preset.value;for(const [k,n] of Object.entries(fields))body[k]=k==='timezone'?n.value:n.type==='checkbox'?n.checked:Number(n.value);await api('/settings',body);await load();note.textContent='已保存'+(selectedGroup?'群 '+selectedGroup+' 的接话设置':'全局接话设置')+'。';}catch(error){note.textContent=error.message+'；输入已保留。';}};
  const reload=el('button','重新读取');reload.type='button';reload.onclick=load;host.append(reload);void load();
 }
 function objectsView(host){const form=el('form');form.className='cs-form-grid';const fields={};for(const [key,text,type] of [['group_id','群号','text'],['qq','目标QQ（可多个，逗号或空格分隔）','text'],['weight','权重（概率乘数 0–100%）','number'],['reply_limit','连续回应上限','number'],['cooldown','冷却秒数','number']])fields[key]=field(form,text,type);
  fields.weight.value=100;fields.reply_limit.value=3;fields.cooldown.value=120;fields.enabled=field(form,'启用此对象限制','checkbox');fields.enabled.checked=true;fields.group_id.placeholder='必填，例如 100000003';fields.qq.placeholder='例如 123456789,987654321';const save=el('button','保存对象');save.type='submit';save.className='ah-btn primary';form.append(save);const note=el('p'),list=el('div');host.append(el('p','列表显示实际计数和冷却；只有启用且权重大于0才会限制。保存后下一轮生效。'),form,note,list);let rows=[];
  async function load(){try{const d=await api();rows=d.objects;list.replaceChildren();for(const row of rows){const until=row.cooldown_until?new Date(row.cooldown_until*1000).toLocaleString():'无';const b=el('button','群 '+row.group_id+' / QQ '+row.qq+' · '+(row.enabled?'启用':'停用')+' · 权重 '+row.weight+'% · 连续 '+(row.count||0)+'/'+row.reply_limit+' · 冷却至 '+until);b.title='权重是概率乘数：100%=不惩罚，0%=完全拦截；停用则不参与限制。';b.type='button';b.onclick=()=>{for(const [k,n] of Object.entries(fields))if(k==='enabled')n.checked=!!row[k];else n.value=row[k];};list.append(b);}note.textContent=rows.length?'选择已有对象可原地编辑；权重是概率乘数，列表计数来自实际回应。':'暂无逐人限制。';}catch(e){note.textContent=e.message;}}
  form.onsubmit=async e=>{e.preventDefault();const group=fields.group_id.value.trim(),qqs=fields.qq.value.split(/[\s,，;；]+/).filter(Boolean);if(!/^[1-9][0-9]{0,19}$/.test(group)){note.textContent='请填写群号（纯数字）。';return;}if(!qqs.length||qqs.some(x=>!/^[1-9][0-9]{0,19}$/.test(x))){note.textContent='请填写至少一个有效QQ号。';return;}const saved=[],failed=[];for(const qq of qqs){try{const body={revision:rows.find(x=>x.group_id===group&&x.qq===qq)?.revision||0,group_id:group,qq,enabled:fields.enabled.checked,weight:Number(fields.weight.value),reply_limit:Number(fields.reply_limit.value),cooldown:Number(fields.cooldown.value)};await api('/objects',body);saved.push(qq);}catch(error){failed.push(qq+'：'+error.message);}}await load();note.textContent=(saved.length?'已保存：群 '+group+' / QQ '+saved.join('、')+'；下一轮生效，计数见上方列表。':'')+(failed.length?' 失败：'+failed.join('；'):'');};void load();
  botTargetsView(host);
 }
 function botTargetsView(host){const section=el('section');section.className='cs-card';section.append(el('h3','其他机器人限制'));
  section.append(el('p','针对群里其他机器人：拍一拍、@、叫名字，10分钟最多回应1次；连续回应超过5次后，对该机器人冷却10分钟。只限制这个机器人，不影响和其他人的聊天。'));
  const form=el('form');form.className='cs-form-grid';const fields={};
  fields.group_id=field(form,'群号','text');fields.qq=field(form,'目标机器人QQ（可多个，逗号或空格分隔）','text');
  fields.enabled=field(form,'启用此机器人限制','checkbox');fields.enabled.checked=true;
  fields.group_id.placeholder='例如 100000003';fields.qq.placeholder='例如 123456789,987654321';
  const save=el('button','保存机器人限制');save.type='submit';save.className='ah-btn primary';form.append(save);
  const note=el('p'),list=el('div');section.append(form,note,list);host.append(section);let rows=[];
  async function load(){try{const d=await api();rows=d.bot_targets||[];list.replaceChildren();for(const row of rows){
    const until=row.cooldown_until?new Date(row.cooldown_until*1000).toLocaleString():'无';
    const last=row.direct_last_at?new Date(row.direct_last_at*1000).toLocaleString():'无';
    const b=el('button','群 '+row.group_id+' / 机器人 '+row.qq+' · '+(row.enabled?'启用':'停用')+' · 连续 '+(row.chain||0)+'/5 · 上次直接回应 '+last+' · 冷却至 '+until);
    b.type='button';b.onclick=()=>{fields.group_id.value=row.group_id;fields.qq.value=row.qq;fields.enabled.checked=!!row.enabled;};
    list.append(b);}
    note.textContent=rows.length?'选择已有机器人可原地编辑；计数来自实际发出的回应。':'暂无其他机器人限制。';
  }catch(e){note.textContent=e.message;}}
  form.onsubmit=async e=>{e.preventDefault();const group=fields.group_id.value.trim(),qqs=fields.qq.value.split(/[\s,，;；]+/).filter(Boolean);
    if(!/^[1-9][0-9]{0,19}$/.test(group)){note.textContent='请填写群号（纯数字）。';return;}
    if(!qqs.length||qqs.some(x=>!/^[1-9][0-9]{0,19}$/.test(x))){note.textContent='请填写至少一个有效QQ号。';return;}
    const saved=[],failed=[];for(const qq of qqs){try{
      const body={revision:rows.find(x=>x.group_id===group&&x.qq===qq)?.revision||0,group_id:group,qq,enabled:fields.enabled.checked};
      await api('/bots',body);saved.push(qq);
    }catch(error){failed.push(qq+'：'+error.message);}}
    await load();note.textContent=(saved.length?'已保存：群 '+group+' / 机器人 '+saved.join('、')+'；下一轮生效。':'')+(failed.length?' 失败：'+failed.join('；'):'');};
  void load();
 }
 window.TulpaClosureControls={mount(host,id){if(id==='objects')objectsView(host);else settingsView(host,id);}};
 const consoleHost=document.getElementById('cs-page-console');
 if(consoleHost){const panel=el('details');panel.id='closure-panel';panel.className='cs-card';panel.append(el('summary','追加与账期设置'));let mounted=false;panel.addEventListener('toggle',()=>{if(panel.open&&!mounted){mounted=true;settingsView(panel,'budget');}});consoleHost.prepend(panel);}
})();
