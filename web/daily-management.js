/* Daily views reuse the message record, existing settings and owned recovery. */
(() => {
  'use strict';
  const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;};
  const button=(text,action)=>{const b=el('button',text,'ah-btn');b.type='button';b.onclick=action;return b;};
  const states={received:'已接收',blocked:'被拦截',queued:'排队',processing:'生成中',sent:'已发送',partial:'部分发送',failed:'失败',unknown:'UNKNOWN／待核对',cancelled:'已取消',merged:'已合并',handled:'已处理',ignored:'未参与'};
  const reasons={central_global_pause:'全局暂停',native_at:'原生@直接回应',conversation_moved_on:'群友已接上这段对话，本轮未发言',merged:'消息已合并',probability_skip:'本次普通接话未命中',attention_ignore:'上下文判断不值得接话，保持旁观',attention_observe:'上下文判断先观察，不立即接话',attention_reply_later:'上下文判断稍后接话',attention_react:'上下文判断值得接话',read_only_group:'该群只有读取权限',master_left_group:'管理账号成员校验受阻',private_not_admin:'非管理员私聊不开放',budget_requests_or_tokens:'共享额度不足',generation_invalidated:'设置或停止状态已改变',send_unknown:'QQ发送回执未知',send_result_unknown:'QQ发送回执未知',emergency_stop:'人工急停',persona_changed:'人格已改变，旧轮次取消'};
  const reason=x=>reasons[x]||x;
  const time=t=>t?new Date(t*1000).toLocaleString():'未记录';
  async function api(path,body,method){const r=await fetch(path,{method:method||(body===undefined?'GET':'POST'),headers:body===undefined?{}:{'Content-Type':'application/json','x-tulpa-ui':'1','x-chatweave-ui':'1'},body:body===undefined?undefined:JSON.stringify(body),cache:'no-store',signal:AbortSignal.timeout(90000)});const v=await r.json();if(!r.ok)throw Error(v.detail||v.message||'请求未完成');return v;}
  function input(form,text,type='text'){const label=el('label',text);const n=el('input');n.type=type;label.append(n);form.append(label);return n;}
  function select(form,text,options){const label=el('label',text),n=el('select');for(const [v,t] of options){const o=el('option',t);o.value=v;n.append(o);}label.append(n);form.append(label);return n;}
  let active=null,timer=null,selectedRecord=null,maintenanceBusy=false,maintenanceResult='尚未执行修复。';
  let describing=false,resumeMessages=null;
  function stop(){if(timer)clearTimeout(timer);timer=null;active=null;resumeMessages=null;}
  document.addEventListener('tulpa-formal-deactivate',stop);
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden){if(timer){clearTimeout(timer);timer=null;}return;}
    if(active==='messages'&&resumeMessages){if(timer){clearTimeout(timer);timer=null;}resumeMessages();}
  });
  async function download(kind,body,format,note){
    const r=await fetch('/api/admin/daily/export/'+kind,{method:'POST',headers:{'Content-Type':'application/json','x-tulpa-ui':'1'},body:JSON.stringify({...body,format}),signal:AbortSignal.timeout(40000)});
    if(!r.ok){const e=await r.json();throw Error(e.detail||'导出失败');}
    const data=await r.blob(),url=URL.createObjectURL(data),a=el('a');a.href=url;a.download='Fabula-'+kind+'.'+format;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),60000);
    note.textContent='导出已生成，请在本地保存对话框选择位置；未上传。范围与截断情况见文件头。';
  }
  function exportControls(host,kind,body,note,content){
    const bar=el('div',undefined,'daily-actions');let include=null;
    if(content){const l=el('label','明确包含聊天正文与完整回应 ');include=el('input');include.type='checkbox';l.append(include);bar.append(l);}
    for(const [format,title] of [['txt','导出可读文本'],['json','导出JSON'],['jsonl','导出JSONL']])bar.append(button(title,async()=>{try{await download(kind,{...body(),...(include?{include_content:include.checked}:{})},format,note);}catch(e){note.textContent=e.message;}}));
    host.append(bar);
  }
  function filters(host){const form=el('form',undefined,'daily-filters');const f={};f.source=input(form,'群／管理员私聊来源');f.source.placeholder='留空全部；如 group:群号';f.sender=input(form,'发送者QQ');f.since=input(form,'开始时间','datetime-local');f.until=input(form,'结束时间','datetime-local');f.state=select(form,'消息结果',[['','全部'],...Object.entries(states)]);
    const defaultStart=new Date(Date.now()-86400000);f.since.value=new Date(defaultStart-defaultStart.getTimezoneOffset()*60000).toISOString().slice(0,16);
    const run=el('button','查询');run.type='submit';form.append(run);host.append(form);
    return {form,read(){const r={limit:50};for(const [key,n] of Object.entries(f))if(n.value)r[key]=['since','until'].includes(key)?new Date(n.value).getTime()/1000:n.value;return r;}};
  }

  function renderTiming(host, row) {
    const timing = row.timing || {};
    const received = timing.selected_received_at ?? timing.received_at;
    const offset = (at, missing = '未记录') => Number.isFinite(at) && at >= received
      ? (at - received).toFixed(1) + ' 秒' : missing;
    const [first, ...extra] = timing.model_calls || [];
    host.replaceChildren(el('h4', '本轮耗时'));
    const values = [
      ['收到消息', time(received)],
      ['首次发起模型请求', offset(first?.started_at)],
      ['首轮模型返回', offset(first?.returned_at, first?.failed_at ? '请求失败' : '未记录')],
      ['首句发送确认', offset(timing.first_ack_at, '待确认')],
      ['末句发送确认', offset(timing.last_ack_at, '待确认')],
    ];
    const list = el('dl', undefined, 'daily-facts');
    for (const [label, value] of values) list.append(el('dt', label), el('dd', value));
    host.append(list);
    if (row.linked_record_id) host.append(el('p', '显示当前这条消息收到后，到关联回复各阶段的耗时。', 'fp-note'));
    for (const call of extra) {
      host.append(el('p', '模型第 ' + call.index + ' 次请求 · ' + call.stage + ' · 发起 '
        + offset(call.started_at) + ' · 返回 ' + offset(call.returned_at, call.failed_at ? '请求失败' : '未记录'), 'fp-note'));
    }
    renderWebLookup(host, row);
    if (row.thought_trace) {
      const box = el('div', undefined, 'fp-note');
      box.style.marginTop = '8px';
      box.append(el('p', '模型思考与工具轨迹：' + (row.thought_trace.why_summary || row.thought_trace.outcome_label || ''), 'fp-note'));
      const jump = el('button', '在左侧「思维链」查看完整思考与工具参数 →', 'ah-btn');
      jump.type = 'button';
      jump.onclick = () => window.TulpaAdminHome?.openThoughts({ id: row.thought_trace.id });
      box.append(jump);
      host.append(box);
    }
  }

  function renderWebLookup(host, row) {
    const events = row.web_lookup_events || [];
    if (!events.length) return;
    const search = events.filter(event => event.event === 'web_search_result');
    const fetches = events.filter(event => event.event === 'fetch_attempt');
    const older = name => events.some(event => event.event === 'tool' && event.fields?.name === name);
    const answer = events.filter(event => event.event === 'web_answer').at(-1)?.fields;
    const section = el('section', undefined, 'fp-note');
    section.append(el('h4', '查到了什么'));
    if (search.length) {
      const descriptions = search.map(({fields}) => fields.ok
        ? '返回 ' + fields.source_count + ' 条来源'
        : fields.error === 'no_results' ? '无结果' : '失败（' + (fields.error || '原因未记录') + '）');
      section.append(el('p', '搜索 · ' + descriptions.join('；')));
    } else if (older('web_search')) {
      section.append(el('p', '搜索 · 已调用，旧记录未保留结果条数'));
    }
    if (fetches.length) {
      const pages = el('ul');
      for (const {fields} of fetches) {
        const title = fields.page_title || fields.index_title || fields.source_id || '网页';
        const state = fields.ok && fields.content_chars > 0
          ? (fields.truncated ? '读到正文节选' : '取得正文') + '，' + fields.content_chars + ' 字'
          : '未取得正文（' + (fields.error || '原因未记录') + '）';
        pages.append(el('li', title + ' · ' + state));
      }
      section.append(el('p', '网页读取'), pages);
    } else {
      section.append(el('p', older('web_fetch') ? '网页读取 · 已调用，旧记录未保留结果' : '网页读取 · 无正文读取记录'));
    }
    if (answer) {
      const outcome = {answered:'已整理回答',excerpts:'返回查到的资料节选',unavailable:'未形成可核实的回答'};
      section.append(el('p', '回答 · ' + (outcome[answer.outcome] || '详情未记录')
        + (answer.evidence_label ? ' · ' + answer.evidence_label : '')
        + (answer.code ? '（' + answer.code + '）' : '')));
      const citations = answer.citations || [];
      if (citations.length) {
        section.append(el('p', '采用的来源 · ' + citations.map(source =>
          (source.title || source.id) + '（' +
          (source.evidence === 'page' ? (source.truncated ? '正文节选' : '网页正文') : '搜索摘要') + '）').join('；')));
      }
    }
    const state = row.linked_state || row.state;
    const first = row.timing?.first_ack_at;
    const sent = state === 'sent' && Number.isFinite(first)
      ? '首句已获 QQ 回执' : (states[state] || state || '状态未记录');
    section.append(el('p', '发送 · ' + sent));
    host.append(section);
  }

  function messages(host){
    host.append(el('p','同一条消息关联触发、参与判断、实际回应和发送回执。生成不等于发送；旧UNKNOWN不会因恢复而改成成功。','fp-note'));
    const view=filters(host),note=el('p','正在读取…','daily-status'),connection=el('p','','fp-note'),list=el('div',undefined,'daily-messages');host.append(connection,note,list);
    const cache=new Map();let cursor=null,query=view.read(),pending=false,snapshotUntil=null;
    const reviewRequests = new WeakMap();
    async function loadReview(node) {
      const panel = node.querySelector('.daily-review');
      const request = {};
      reviewRequests.set(node, request);
      panel.textContent = '正在核对回复是否可以评价…';
      try {
        const params = new URLSearchParams({ record_id: node.dataset.id });
        const context = await api('/api/evolution/review-context?' + params);
        if (!node.isConnected || reviewRequests.get(node) !== request) return;
        if (!context.available) {
          panel.textContent = context.reason || '当前记录没有可评价的回复。';
          return;
        }
        const editor = el('details', undefined, 'ev-review-item');
        editor.append(el('summary', '纠正这次回复'), window.TulpaEvolution.replyReviewForm(context));
        panel.replaceChildren(editor);
      } catch (error) {
        if (reviewRequests.get(node) === request) panel.textContent = '暂时无法读取评价。' + error.message;
      }
    }
    async function loadDetail(node) {
      const stamp = node.dataset.updated;
      if (node.dataset.detailStamp === stamp) return;
      const panel = node.querySelector('.daily-timing');
      node.dataset.detailStamp = stamp;
      panel.textContent = '正在读取本轮耗时…';
      try {
        const row = await api('/api/admin/daily/message/' + encodeURIComponent(node.dataset.id));
        if (node.isConnected && node.dataset.updated === stamp) renderTiming(panel, row);
      } catch (error) {
        if (node.dataset.updated === stamp) {
          delete node.dataset.detailStamp;
          panel.textContent = '本轮耗时暂不可读。' + error.message;
        }
      }
    }
    function draw(row){
      let node=cache.get(row.id);
      if(!node){
        node=el('details',undefined,'daily-message');node.dataset.id=row.id;
        node.append(el('summary'),el('section',undefined,'daily-timing fp-note'),
          el('section',undefined,'daily-review fp-note'),el('pre'));
        node.addEventListener('toggle',event=>{
          if(event.target===node&&node.open){void loadDetail(node);void loadReview(node);}
        });
        cache.set(row.id,node);list.append(node);
      }
      const previousStamp=node.dataset.updated;
      node.dataset.updated=String(row.updated)+'|'+String(row.linked_updated??'');
      if(row.timing){
        renderTiming(node.querySelector('.daily-timing'),row);
        node.dataset.detailStamp=node.dataset.updated;
      }else if(node.open)void loadDetail(node);
      if(node.open&&previousStamp!==node.dataset.updated&&!node.querySelector('.daily-review form'))void loadReview(node);
      const d=row.data||{},original=(row.original||[]).filter(x=>x.type==='text').map(x=>x.data?.text||'').join('');
      const a=d.attention;
      const dice=a?('注意力 '+a.action+' · 分数 '+(a.score??'—')+' · '+((a.reasons||[]).join('/')||'—')+' · '+(d.allowed?'接话':'不接话')):(d.rolled===true?'真实骰子 '+d.rng+' < '+d.threshold+' · '+(d.allowed?'通过':'未通过'):'未投骰：'+reason(d.decision_reason||row.reason||d.trigger||'未触发参与骰'));
      const segments=row.linked_segments?.length?row.linked_segments:(d.segments||[]),sentText=segments.filter(x=>x.state==='sent').map(x=>x.text|| (x.kind==='native_sticker'?'[本地表情]':'')).join(' / ');
      const reply=sentText||((row.linked_state||row.state)==='sent'?(row.linked_response||d.response|| (d.media_operations?.some(x=>x.tool==='send_chat_sticker'&&x.result?.state==='SUCCEEDED')?'[本地表情]':'未含文字')):d.response?'生成／待发：'+d.response:'未回应');
      const linkedLabel=row.linked_state==='unavailable'?'合并目标不可用':states[row.linked_state]||row.linked_state;
      node.firstChild.textContent=time(row.at)+' · '+row.source+' · '+(row.nickname||row.sender)+'｜'+(d.content_expired?'正文已按保留策略清理':original.slice(0,100)||'[非文字消息]')+'｜'+dice+'｜'+reply.slice(0,160)+'｜'+(states[row.state]||row.state)+(linkedLabel?' · 关联回应：'+linkedLabel:'');
      node.lastChild.textContent=JSON.stringify({记录编号:row.id,原消息编号:row.message_id,状态:row.state,原因:row.reason,本轮形态:d.persona_form||'—',原文:d.content_expired?'已按保留策略清理':original,计划回应:d.response||'',关联状态:row.linked_state,分句与表情:segments.map(x=>Object.fromEntries(Object.entries(x).filter(([k])=>['index','kind','state','text','message_id','permit_id','error_code','sha256','bytes'].includes(k)))),操作:(row.linked_media_operations||d.media_operations||[]).map(x=>({工具:x.tool,状态:x.result?.state,结果:x.result?.result?.local,QQ回执:x.result?.result?.message_id})),预算关联:d.budget_reservation_id,参与判断:d.attention,正文过期:!!d.content_expired},null,2);
    }
    async function load(more=false,refresh=false){if(pending||active!=='messages')return;pending=true;try{
      if(!more&&!refresh){cache.clear();list.replaceChildren();cursor=null;query=view.read();}
      const params=new URLSearchParams({...query,...(more&&snapshotUntil?{until:snapshotUntil}:{}),...(more&&cursor?{cursor}:{})});const data=await api('/api/admin/runtime/closure/messages?'+params);
      for(const row of data.items)draw(row);if(!refresh){cursor=data.next_cursor;if(!more)snapshotUntil=data.filters.until;}
      const atById=new Map(data.items.map(x=>[String(x.id),x.at]));
      for(const node of [...cache.values()].sort((a,b)=>{
        const ta=atById.get(a.dataset.id)??(Number(a.dataset.time)||0),tb=atById.get(b.dataset.id)??(Number(b.dataset.time)||0);
        return tb-ta;
      }))list.append(node);
      for(const row of data.items)cache.get(row.id).dataset.time=row.at;
      while(cache.size>500){const last=list.lastElementChild;cache.delete(last.dataset.id);last.remove();}
      older.hidden=!cursor;note.textContent=cache.size?'已载入'+cache.size+'条；更新时间 '+time(data.updated_at)+(cache.size>=500?'；页面最多500条，导出最多1000条。':'；自动刷新仅更新最近50条，完整范围请重新查询或导出。'):'当前筛选没有记录。';
      const state=await api('/api/admin/daily/status');connection.textContent=state.reply_ready?'自动回复运行中':state.blockers.map(x=>x.label).join('；')||'当前没有自动处理新消息';
    }catch(e){note.textContent=e.message;}finally{pending=false;}}
    const older=button('加载更早记录',()=>load(true));host.append(older);
    const liveLabel=el('label','自动刷新当前筛选 '),live=el('input');live.type='checkbox';liveLabel.append(live);host.append(liveLabel);
    function schedule(){if(active!=='messages'||document.hidden||!live.checked)return;timer=setTimeout(async()=>{await load(false,true);schedule();},5000);}
    resumeMessages=schedule;
    live.onchange=()=>{if(timer)clearTimeout(timer);if(live.checked)schedule();};view.form.onsubmit=e=>{e.preventDefault();void load();};
    exportControls(host,'messages',()=>({filters:{...query,...(snapshotUntil?{until:snapshotUntil}:{})}}),note,true);void load().then(async()=>{if(!selectedRecord)return;const rid=selectedRecord;selectedRecord=null;try{const row=await api('/api/admin/daily/message/'+rid);draw(row);const item=cache.get(rid);if(!item)return;item.open=true;item.scrollIntoView({block:'center'});note.textContent='已定位关联主记录；该条可能不在当前筛选范围。';}catch(e){note.textContent=e.message;}});
  }
  function errorView(host){const form=el('form',undefined,'daily-filters'),since=input(form,'开始时间','datetime-local'),until=input(form,'结束时间','datetime-local'),run=el('button','查询近期错误');run.type='submit';form.append(run);const note=el('p'),list=el('div');host.append(el('p','同一持续错误合并显示次数与首次／最近时间。暂停、未配置搜索等预期状态不会刷成异常。','fp-note'),form,note,list);
    function read(){return {...(since.value?{since:new Date(since.value).getTime()/1000}:{}),...(until.value?{until:new Date(until.value).getTime()/1000}:{})};}
    async function load(){try{const d=await api('/api/admin/daily/errors?'+new URLSearchParams(read()));list.replaceChildren();for(const x of d.items){const row=el('details',undefined,'daily-message');row.append(el('summary',x.summary+' · '+x.count+'次 · 最近 '+time(x.last_at)));
      const advice=el('div',undefined,'daily-error-advice'),key=[x.code,x.error_code,x.summary].join(' ');
      const target=/budget|quota|额度|余额/.test(key)?'usage':/401|auth|鉴权|密钥|模型/.test(key)?'model':/pause|emergency|暂停|急停/.test(key)?'runtime':'components';
      advice.append(el('p',target==='usage'?'当前额度不足，请查看用量和预算；服务商余额需要到服务商处理。':target==='model'?'检查模型地址、服务商及密钥；重新检测后再继续。':target==='runtime'?'先确认暂停或急停原因，再明确恢复群聊。':'先检查当前连接状态，按建议修复；修复后核对是否仍暂停。'),button(target==='usage'?'查看用量与预算':target==='model'?'检查模型设置':target==='runtime'?'查看暂停与急停':'检查并修复连接',()=>window.TulpaAdminHome.navigate(target)));
      const technical=el('details');technical.append(el('summary','技术详情'),el('pre',JSON.stringify(x,null,2)));row.append(advice,technical);if(x.record_id)row.append(button('查看关联消息',()=>{selectedRecord=x.record_id;window.TulpaAdminHome.navigate('messages');}));list.append(row);}note.textContent=d.items.length?'合并后'+d.items.length+'类问题'+(d.truncated?'（已达保留／加载上限）':''):'所选范围没有已记录错误。';}catch(e){note.textContent=e.message;}}
    form.onsubmit=e=>{e.preventDefault();void load();};exportControls(host,'errors',()=>({filters:read()}),note,false);void load();
  }
  function stickers(host){const note=el('p'),path=el('p'),form=el('form',undefined,'daily-filters'),account=input(form,'机器人账号'),source=input(form,'来源会话'),run=el('button','筛选本地原件');run.type='submit';form.append(run);const list=el('div',undefined,'daily-stickers'),files=el('div',undefined,'daily-stickers'),group=el('select'),fileNote=el('p');group.setAttribute('aria-label','选择表情导入群');host.append(el('p','只使用本地文件夹；不读取或加入QQ收藏。原件保留原格式，在已授权会话间共享，并保留来源记录。','fp-note'),path,el('p','把图片放入上面的目录（可放子文件夹），程序会自动导入到当前获准群（约每分钟检查一次）；也可刷新后手动单张或批量导入。文件名只作为名称，不代表模型看过图片。','fp-note'),group,button('刷新目录',loadFiles),fileNote,files,form,note,list);let offset=0,folderPath='',selectedFiles=[],importing=false;host.append(button('复制表情目录',async()=>{try{if(!folderPath)throw Error('目录尚未加载');await navigator.clipboard.writeText(folderPath);fileNote.textContent='已复制表情目录。';}catch(e){fileNote.textContent='无法复制，请手动选择上方目录路径。';}}));
    const describeButton=button('批量识图并标记新表情',async()=>{if(describing)return;describing=true;describeButton.disabled=true;try{const status=await api('/api/admin/daily/sticker-describe');if(!status.pending){fileNote.textContent='没有待识图的新表情。';return;}if(!confirm('将调用视觉模型逐张看图并写描述，共 '+status.pending+' 张，可能消耗 token。继续？'))return;let done=0;const failures=[];while(active==='local-stickers'){const result=await api('/api/admin/daily/sticker-describe',{limit:2});done+=(result.processed||[]).length;failures.push(...(result.failed||[]));fileNote.textContent='已识图 '+done+' 张，剩余 '+result.pending+' 张…';if(!result.pending||!(result.processed||[]).length)break;}if(active!=='local-stickers')return;await load();fileNote.textContent='识图完成：'+done+' 张'+(failures.length?'；失败 '+failures.length+' 张：'+failures.slice(0,3).join('；'):'')+'。';}catch(error){fileNote.textContent='识图中断：'+error.message;}finally{describing=false;describeButton.disabled=false;}});host.append(describeButton);host.append(button('核对并恢复本地原件',async()=>{try{fileNote.textContent='正在核对原件…';const d=await api('/api/admin/daily/sticker-reconcile',{});await load();fileNote.textContent='核对完成：本地恢复 '+d.restored+' 张；共享库可用 '+d.shared_available+' 张，仍缺失或损坏 '+d.shared_missing+' 张。理解笔记已保留。';}catch(e){fileNote.textContent=e.message;}}));
    async function loadFiles(){try{const d=await api('/api/admin/daily/sticker-files');selectedFiles=d.files.map(x=>x.name);folderPath=d.directory;path.textContent='本地目录：'+d.directory;const chosen=group.value;group.replaceChildren();for(const g of d.groups){const o=el('option','导入到群 '+g);o.value=g;group.append(o);}if(d.groups.includes(chosen))group.value=chosen;files.replaceChildren();for(const x of d.files){const card=el('article',undefined,'daily-sticker'),img=el('img'),availability=el('p','正在核对图片…');img.loading='lazy';img.onload=()=>availability.textContent='图片可预览';img.onerror=()=>availability.textContent='图片损坏、过大或不可用';img.alt=x.name;img.src='/api/admin/daily/sticker-file?'+new URLSearchParams({name:x.name});img.style.maxWidth='160px';img.style.maxHeight='120px';card.append(img,el('b',x.name),el('p',x.bytes+' 字节'),availability,button('导入所选群',async()=>{try{if(!group.value)throw Error('请先配置允许回复的群。');const result=await api('/api/admin/daily/sticker-import',{group:group.value,name:x.name});fileNote.textContent=result.state==='duplicate'?'该图片已在所选群的本地库中。':'已导入所选群的本地表情库。';await load();}catch(e){fileNote.textContent=e.message;}}));files.append(card);}fileNote.textContent=d.files.length?'发现 '+d.files.length+' 张待选图片'+(d.truncated?'（仅显示前200张）':''):'目录（含子文件夹）没有可导入的图片。';const auto=d.auto_import||{};fileNote.textContent+=auto.state==='waiting_for_group'?'；自动导入已开启，连接并开始群聊后生效。':auto.state==='waiting_for_folder'?'；自动导入已开启，等待表情目录。':auto.state==='error'?'；自动导入出错：'+(auto.error||'请检查目录权限'):'；自动导入已开启（约每分钟检查一次）。';}catch(e){fileNote.textContent=e.message;}}
    const importAll=button('将当前显示图片全部导入所选群',async()=>{if(importing)return;const target=group.value,names=selectedFiles.slice();if(!target||!names.length){fileNote.textContent='请先选择获准群并刷新目录。';return;}importing=true;importAll.disabled=true;let done=0,failed=[];try{for(let i=0;i<names.length;i+=10){const result=await api('/api/admin/daily/sticker-import-batch',{group:target,names:names.slice(i,i+10)});done+=result.items.length;failed.push(...result.items.filter(x=>x.state==='failed'));fileNote.textContent='已处理 '+done+'/'+names.length+' 张，失败 '+failed.length+' 张。';}await load();if(failed.length)fileNote.textContent+=' 未导入：'+failed.map(x=>x.filename+'（'+x.reason+'）').join('、');}catch(e){fileNote.textContent='批量导入中断：'+e.message+'。请先刷新列表核对已导入的图片，再决定是否重试。';}finally{importing=false;importAll.disabled=false;}});group.after(importAll);
    async function load(more=false){try{if(!more){offset=0;list.replaceChildren();}const d=await api('/api/admin/daily/stickers?'+new URLSearchParams({account:account.value,source:source.value,limit:30,offset}));let missing=0;for(const x of d.items){const card=el('article',undefined,'daily-sticker'),availability=el('p',x.available?'原件可用':x.availability==='hash_changed'?'原件已变化，不能发送':'原件缺失，保留理解笔记');if(x.available){const img=el('img');img.alt=x.filename||'本地表情';img.style.maxWidth='160px';img.style.maxHeight='120px';img.src='/api/admin/daily/sticker-original?'+new URLSearchParams({grant_id:x.grant_id,account:x.account,sha256:x.sha256});img.onerror=()=>availability.textContent='原件已不可用，请重新核对';card.append(img);}else missing++;card.append(availability,el('b',x.filename||x.description||'尚无内容笔记'),el('p',x.understood?'已理解'+(x.sendable?'，可选用':'，等待恢复原件'):'尚未理解'),el('p',x.account+' · '+x.source),el('p',x.format+' · '+x.bytes+'字节 · '+(states[x.last_send_state]||x.last_send_state||'未发送')),el('code',x.sha256));list.append(card);}offset=d.next_offset;older.hidden=!d.has_more;note.textContent='匹配 '+d.matched+' 条保存记录'+(missing?'；本页 '+missing+' 条原件不可用':'')+'。';}catch(e){note.textContent=e.message;}}
    const older=button('加载更多本地表情',()=>load(true));host.append(older,button('自动保存设置',()=>window.TulpaAdminHome.navigate('model')));form.onsubmit=e=>{e.preventDefault();void load();};
    const autoNote=el('p','','fp-note'),autoLabel=el('label','允许按聊天语境和角色喜好自动保存群图片到本地 '),autoSwitch=el('input');autoSwitch.type='checkbox';autoLabel.append(autoSwitch);const saveAuto=button('保存自动保存设置',async()=>{try{const before=await api('/api/desktop/status');const response=await fetch('/api/desktop/settings',{method:'PUT',headers:{'Content-Type':'application/json','x-chatweave-ui':'1','x-tulpa-ui':'1','If-Match':before.settings_revision},body:JSON.stringify({auto_collect_stickers:autoSwitch.checked}),signal:AbortSignal.timeout(40000)});const result=await response.json();if(!response.ok)throw Error(result.detail||'设置未保存');autoNote.textContent='自动保存已'+(autoSwitch.checked?'开启':'关闭')+'。仅限获准来源；每轮最多1张、每小时3张、累计100次。';}catch(e){autoNote.textContent=e.message;}});host.append(autoLabel,saveAuto,autoNote);void api('/api/admin/daily/status').then(d=>{autoSwitch.checked=!!d.local_stickers.auto_save;autoNote.textContent='自动保存：'+(autoSwitch.checked?'已开启':'关闭')+'；每轮1张、每小时3张、累计100次、失败退避10分钟。';}).catch(e=>{autoNote.textContent=e.message;});void loadFiles();void load();
  }
  function diagnostics(host){
    const health=el('p','','daily-health'),result=el('p',maintenanceResult,'daily-operation-result');result.setAttribute('role','status');result.setAttribute('aria-live','polite');
    const facts=el('dl',undefined,'daily-facts'),blockers=el('ul'),details=el('details'),raw=el('pre');details.append(el('summary','技术详情与程序位置'),raw);
    const recovery=el('section',undefined,'daily-recovery');recovery.append(el('h3','检查与修复'),el('p','先检查连接，再尝试修复。需要本人登录 QQ 时，请在 QQ 窗口完成。'),result);
    host.append(recovery,health,facts,blockers,details);
    async function load(){try{const d=await api('/api/admin/daily/status');facts.replaceChildren();const phases={idle:'尚未连接',ready:'已就绪',error:'连接异常',stopped:'已停止',waiting_login:'等待登录'};
      const rows=[['模型',d.model.configured?d.model.name:'尚未配置'],['QQ组件',phases[d.component.phase]||d.component.phase||'未知'],['QQ账号',d.component.qq_ready?'最近检测正常':'需要检查登录状态'],['消息连接',d.receiver.state==='connected'?'已连接':'尚未连接'],['群聊服务',d.consumer.thread_alive?'运行中':'未运行'],['自动回复',d.intent.stopped?'已由用户停止':d.intent.enabled?'已启用':'尚未启用']];
      for(const [k,v] of rows)facts.append(el('dt',k),el('dd',v));blockers.replaceChildren(...d.blockers.map(x=>el('li',x.label)));
      raw.textContent=JSON.stringify(d,null,2);health.textContent=(d.reply_ready?'群聊可以处理新消息。':'群聊暂未就绪，请核对下面原因。')+' 更新于 '+time(d.updated_at);return d;
    }catch(e){health.textContent='当前状态读取失败：'+e.message+'。可稍后刷新；上次操作结果保留。';return null;}}
    async function maintain(action){if(maintenanceBusy)return;maintenanceBusy=true;maintenanceResult='正在检查和处理 QQ 连接，请稍候…';result.textContent=maintenanceResult;
      const lock=v=>document.querySelectorAll('[data-maintenance-action]').forEach(b=>{b.disabled=v;});lock(true);
      try{maintenanceResult=await action();}catch(e){maintenanceResult='操作未确认完成：'+e.message+'。请先检查当前状态，再决定是否重试。';}
      finally{maintenanceBusy=false;lock(false);document.querySelectorAll('.daily-operation-result').forEach(n=>{n.textContent=maintenanceResult;});if(result.isConnected)result.scrollIntoView({block:'nearest'});}}
    const actionButton=(text,action,primary=false)=>{const b=button(text,()=>maintain(action));b.dataset.maintenanceAction='true';b.disabled=maintenanceBusy;if(primary)b.classList.add('primary');return b;};
    recovery.append(actionButton('诊断并修复连接',async()=>{const r=await api('/api/admin/daily/test-qq',{});if(r.probe.ok&&r.status.receiver.state==='connected'){await load();return '消息连接检测正常，无需重新连接。若群聊仍未回复，请检查暂停、授权和模型状态。';}
      const receipt=await api('/api/desktop/connection/repair',{});const current=await load();return (receipt.connection_message||'连接修复请求已返回。')+' '+(current?.receiver?.state==='connected'?'消息连接已恢复；请核对下方群聊状态。':current?'消息连接仍未就绪，请到 QQ 接入页检查登录或冲突。':'当前连接状态尚未确认，请刷新核对。')+' 暂停和急停需单独处理。';},true),button('QQ 登录与连接设置',()=>window.TulpaAdminHome.navigate('qq')),button('查看暂停与急停',()=>window.TulpaAdminHome.navigate('runtime')));
    const checks=el('section',undefined,'daily-actions');checks.append(button('刷新当前状态',load),button('检查模型设置',()=>window.TulpaAdminHome.navigate('model')),button('继续完成设置',()=>window.TulpaAdminHome.navigate('onboarding')));host.append(checks);
    const advanced=el('details',undefined,'daily-advanced');advanced.append(el('summary','高级修复：重建 QQ 连接'),el('p','仅重建本产品的连接，可能需要重新登录。聊天、记忆、模型设置和用量保留。'));
    advanced.append(actionButton('重建 QQ 连接…',async()=>{if(!confirm('将重建本产品拥有的 QQ 连接，可能需要重新登录。聊天、记忆、用量、模型设置与暂停／急停保留。继续？'))return '已取消重建连接。';const receipt=await api('/api/desktop/connection/reset',{});await load();return (receipt.connection_message||'重建连接请求已返回，请核对当前状态。')+' 群聊未自动恢复。';}));host.append(advanced);
    const support=el('details',undefined,'daily-support');support.append(el('summary','技术支持：导出诊断'));host.append(support);exportControls(support,'diagnostics',()=>({}),health,false);void load();
  }
  window.FabulaDaily={mount(target,id){stop();active=id;const host=el('section',undefined,'fp-custom daily-page');host.id='daily-'+id;host.append(el('h2',({messages:'消息活动',errors:'运行与错误记录','local-stickers':'本地表情库',components:'连接状态与诊断'})[id]||id));target.append(host);({messages,errors:errorView,'local-stickers':stickers,components:diagnostics})[id]?.(host);return host;}};
})();
