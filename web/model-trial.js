'use strict';
// B.25: browser intent only; the existing backend owns admission and billing.
window.TulpaModelTrial={mount(options){
  const root=options.root,$=id=>root.querySelector('#'+id);
  root.innerHTML=`<h3>单次试聊</h3><p class="fp-note">向已保存的模型发送固定短测试，不含聊天资料，最多输出64 Tokens。可能消耗模型额度；统一预算、暂停和急停仍生效。</p>
    <div class="trial-actions"><button type="button" id="desktop-model-trial">单次试聊（消耗额度）</button><button type="button" id="trial-read" hidden>回读原请求</button><button type="button" id="trial-resubmit" hidden>按原编号重新提交</button><button type="button" id="trial-cancel" hidden>请求取消</button><button type="button" id="trial-reload" hidden>重新读取已保存配置</button></div>
    <p id="desktop-model-trial-status" role="status" aria-live="polite">尚未发起试聊。保存、检测、刷新及页面切换不会自动试聊。</p><p id="trial-note" class="fp-note" role="status"></p><p id="trial-identity" class="fp-note"></p><p id="trial-usage" class="fp-note"></p><pre id="trial-reply" aria-label="试聊结果" hidden></pre>
    <p class="fp-note">取消须等待后端确认，不能保证免单。DNS阶段、跨进程取消和Windows客户端中断时延尚未实测；请求可能已到达供应商时，用量保留待核对。</p>`;
  const confirmation=document.createElement('dialog');confirmation.id='trial-confirm';confirmation.className='desktop-config';
  confirmation.innerHTML=`<div class="dialog-head"><h2>确认单次试聊</h2></div><div class="desktop-config-body"><p id="trial-confirm-model"></p><p>仅发送固定连接测试，不读取聊天资料；最多输出64 Tokens，可能收费。试聊受统一预算、暂停及急停约束。取消不保证免单。</p><div class="trial-actions"><button type="button" id="trial-confirm-no">返回</button><button type="button" id="trial-confirm-yes" class="primary-button">确认单次试聊</button></div></div>`;
  document.body.append(confirmation);
  const terminal=new Set(['completed','failed','cancelled','unknown']);
  const stages={starting:'等待发送',running:'正在请求模型',completed:'推理完成',cancelled:'后端已确认取消',auth:'鉴权失败',model:'接口或模型不存在',provider:'供应商错误',protocol:'响应格式异常',response:'返回内容为空',network:'连接失败',timeout:'超时或传输中断',budget:'预算拦截',internal:'服务内部错误',unknown:'结果未知'};
  const codes={invalid_request:'请求字段无效',not_configured:'模型配置不完整',address:'地址不支持',revision_conflict:'配置修订冲突：请明确重新读取配置，再确认',paused:'已暂停，未启动试聊',emergency_stop:'已急停，未启动试聊',budget_exceeded:'预算不足或用量暂不可读',budget_gate_unavailable:'预算门禁不可用',budget_unavailable:'本地账本暂不可读',not_found:'原编号暂未查到，启动结果仍待核对'};
  let info=null,key=null,intent=null,result=null,ready=false,broken=false,note='',rejection=null,requireRead=false,notFound=false;
  let timer=null,query=null,startFlight=false,cancelFlight=false,failures=0,generation=0,boot=null;
  const visible=()=>options.isVisible()&&!document.hidden&&!window.TulpaAdminHome?.state.mock;
  const cookie=()=>document.cookie.split('; ').find(v=>v.startsWith(key+'='))?.slice(key.length+1);
  const valid=v=>v&&/^[A-Za-z0-9_-]{8,64}$/.test(v.request_id)&&/^[a-fA-F0-9]{64}$/.test(v.settings_revision)&&v.confirm===true;
  function persist(value){
    const encoded=encodeURIComponent(JSON.stringify(value));document.cookie=key+'='+encoded+'; Path=/; SameSite=Strict; Max-Age=31536000';
    if(cookie()!==encoded)throw Error('无法可靠保存请求编号；禁止启动，避免超时后重复计费。');
  }
  function stop(){generation++;clearTimeout(timer);timer=null;query?.controller.abort();}
  function canNew(){return !intent||!!rejection||(result?.state==='completed'&&!!result.reply?.trim())||result?.retry_allowed===true;}
  function render(){
    const state=result?.state,done=terminal.has(state),success=state==='completed'&&typeof result.reply==='string'&&!!result.reply.trim();
    $('desktop-model-trial').disabled=!ready||broken||startFlight||cancelFlight||requireRead||!canNew();
    $('desktop-model-trial').textContent=!intent?'单次试聊（消耗额度）':success?'另一次试聊（需重新确认）':'重新确认试聊（新请求）';
    $('trial-read').hidden=!intent;$('trial-read').disabled=!!query||startFlight;
    $('trial-resubmit').hidden=!intent||done||!!rejection||!notFound;$('trial-resubmit').disabled=startFlight||cancelFlight||broken;
    $('trial-cancel').hidden=!intent||done||!!rejection;$('trial-cancel').disabled=cancelFlight||startFlight;
    $('trial-cancel').textContent=cancelFlight?'正在请求取消…':'请求取消（可能计费）';
    $('trial-reload').hidden=!requireRead;
    $('desktop-model-trial-status').textContent=rejection?rejection:success?'试聊成功 · 推理已返回有效内容':state==='completed'?'终态缺少有效回复，结果待核对':result?(stages[result.stage]||'未知阶段')+' · '+(result.message||''):intent?'请求结果待确认；先回读原请求，不创建新编号。':'尚未发起试聊。保存、检测、刷新及页面切换不会自动试聊。';
    $('trial-note').textContent=broken?'待确认编号无法持久保存，启动已禁用。保留原请求供回读。':note;
    $('trial-identity').textContent=intent?'请求编号：'+intent.request_id+(result?.model?' · 模型：'+result.model:'')+(result?.replayed?' · 幂等回读，未重复推理':''):'';
    $('trial-usage').textContent=!result?'':Number.isSafeInteger(result.usage_tokens)&&result.usage_tokens>=0?'供应商实报：'+result.usage_tokens+' Tokens；扣费以供应商账单为准。':result.billed?'用量未知；请求可能已到达供应商，保留待核对，不能按0计算。':done?'已确认未发送或已释放，未计费。':'尚未确认最终计费结果。';
    $('trial-reply').hidden=!success;$('trial-reply').textContent=success?result.reply.slice(0,2000)+(result.truncated?'\n[回复已截断]':''):'';
  }
  async function initialize(data){
    info=data;
    if(boot)return boot;
    boot=(async()=>{try{
      if(typeof data.storage!=='string'||!data.storage)throw Error('安装目录未知');
      const digest=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(data.storage.toLowerCase()));
      key='tulpa_trial_'+Array.from(new Uint8Array(digest),n=>n.toString(16).padStart(2,'0')).join('').slice(0,24);
      const saved=cookie();if(saved){intent=JSON.parse(decodeURIComponent(saved));if(!valid(intent))throw Error('本机编号格式无效');}
    }catch(e){broken=true;note=e.message;}finally{ready=true;render();}})();
    return boot;
  }
  function schedule(delay){clearTimeout(timer);timer=null;if(visible()&&intent&&!terminal.has(result?.state)&&!rejection)timer=setTimeout(()=>{timer=null;void read();},delay);}
  async function http(path,method='GET',body,controller=new AbortController()){
    const timeout=setTimeout(()=>controller.abort(),method==='GET'?5000:10000);
    try{
      const r=await fetch('/api/desktop/model/trial'+path,{method,cache:'no-store',headers:{'Content-Type':'application/json','X-ChatWeave-UI':'1'},body:body===undefined?undefined:JSON.stringify(body),signal:controller.signal});
      const d=await r.json();if(!r.ok){const e=Error(typeof d.detail==='string'?d.detail:'本机试聊服务错误');e.code=d.error_code;e.status=r.status;e.data=d;throw e;}return d;
    }finally{clearTimeout(timeout);}
  }
  function accept(data){
    if(data.request_id!==intent?.request_id||!['starting','running',...terminal].includes(data.state))throw Error('试聊回执不匹配，保留原编号待核对。');
    if(terminal.has(result?.state)&&!terminal.has(data.state))return;
    result=data;rejection=null;notFound=false;failures=0;
    if(terminal.has(data.state)){clearTimeout(timer);timer=null;note=data.state==='cancelled'?'已确认取消；计费边界以上述回执为准。':data.state==='unknown'?'后端已返回未知终态。自动查询已停止；可手动回读核对，禁止自动重发。':intent.cancel_requested?'取消请求未改变已确认终态；以回读结果为准。':'';}
    else note=intent.cancel_requested?'已请求取消，尚未确认；继续回读，不能承诺免单。':'';
    render();
  }
  async function read(){
    if(!intent||!visible())return;if(query)return query.promise;
    clearTimeout(timer);timer=null;const epoch=generation,id=intent.request_id,controller=new AbortController();
    const holder={controller,promise:null,epoch,resumeScheduled:false};query=holder;
    holder.promise=(async()=>{let delay=700;try{
      const d=await http('/'+encodeURIComponent(id),'GET',undefined,controller);if(epoch!==generation||id!==intent?.request_id)return;accept(d);
    }catch(e){
      if(epoch!==generation)return;
      failures++;delay=Math.min(11200,700*2**Math.min(failures,4));notFound=e.status===404&&e.code==='not_found';
      note=(codes[e.code]||'查询超时或连接未确认')+'。不等于试聊失败或已取消；保留原编号，稍后回读。';render();
    }finally{if(query===holder)query=null;render();if(epoch===generation)schedule(delay);}})();
    render();return holder.promise;
  }
  function activate(){if(!visible())return;void boot?.then(()=>{
    if(!visible()||!intent)return;
    if(query){
      if(query.epoch!==generation&&!query.resumeScheduled){query.resumeScheduled=true;const epoch=generation;void query.promise.finally(()=>{if(visible()&&!query&&generation===epoch)void read();});}
      return;
    }
    void read();
  });}
  async function start(){
    if(!intent||startFlight||cancelFlight)return;startFlight=true;stop();rejection=null;notFound=false;note='正在提交已确认的原请求；响应不确定时只回读此编号。';render();
    try{accept(await http('','POST',{request_id:intent.request_id,settings_revision:intent.settings_revision,confirm:true}));}
    catch(e){
      const beforeSend=['invalid_request','not_configured','address','revision_conflict','paused','emergency_stop','budget_exceeded'];
      if(beforeSend.includes(e.code)&&e.status<500){rejection=(codes[e.code]||'请求被拒绝')+'；启动前已拒绝，未发起本次推理。';requireRead=e.code==='revision_conflict';note=e.code==='budget_exceeded'?'剩余额度：'+(e.data.remaining_tokens??'未知')+'；预计预留：'+(e.data.estimated_tokens??'未知')+' Tokens。':'';}
      else note='启动回执未确认。保留原请求编号，优先回读；不会因网络超时重新发起。';
      render();
    }finally{startFlight=false;render();if(visible()&&!rejection&&!terminal.has(result?.state))void read();}
  }
  $('desktop-model-trial').onclick=()=>{
    if(!ready||broken||startFlight||cancelFlight||requireRead||!canNew()||confirmation.open)return;
    if(options.isDirty()){note='模型输入尚未保存；请先保存或明确重新读取配置，再确认试聊。';render();return;}
    const revision=options.getRevision();if(!/^[a-fA-F0-9]{64}$/.test(revision||'')){note='设置修订未知，请重新读取模型配置。';requireRead=true;render();return;}
    confirmation._revision=revision;
    confirmation.querySelector('#trial-confirm-model').textContent='使用已保存的模型：'+(info?.settings?.model||'未配置')+'。'+(intent?'这是你另一次明确确认的新意图，将使用新编号；旧账本记录仍保留。':'确认后生成稳定请求编号。');confirmation.showModal();
  };
  confirmation.querySelector('#trial-confirm-no').onclick=()=>confirmation.close();
  confirmation.querySelector('#trial-confirm-yes').onclick=()=>{
    if(startFlight||!confirmation.open)return;
    const body={request_id:'trial-'+crypto.randomUUID(),settings_revision:confirmation._revision,confirm:true};
    try{persist(body);}catch(e){broken=true;note=e.message;confirmation.close();render();return;}
    intent=body;result=null;rejection=null;failures=0;confirmation.close();void start();
  };
  $('trial-read').onclick=()=>{if(query||startFlight)return;rejection=null;void read();};
  $('trial-resubmit').onclick=()=>{if(notFound&&!rejection&&!terminal.has(result?.state))void start();};
  $('trial-cancel').onclick=async()=>{
    if(!intent||cancelFlight||startFlight||terminal.has(result?.state))return;
    cancelFlight=true;intent.cancel_requested=true;try{persist(intent);}catch{}note='已请求取消，等待后端确认；不能保证免单。';render();
    try{accept(await http('/'+encodeURIComponent(intent.request_id)+'/cancel','POST',{}));}
    catch{note='取消回执未确认，不能视为已取消；保留原编号继续回读，可能已计费。';}
    finally{cancelFlight=false;render();if(visible()&&!terminal.has(result?.state))schedule(700);}
  };
  $('trial-reload').onclick=async()=>{if(options.isDirty()&&!confirm('重新读取会替换未保存的模型输入，继续？'))return;try{await options.reload();requireRead=false;note='已明确重新读取配置；仍须再次点击并确认，才启动新的试聊。';}catch(e){note='读取失败，未采用新修订：'+e.message;}render();};
  document.addEventListener('visibilitychange',()=>document.hidden?stop():activate());
  document.addEventListener('tulpa-formal-activate',e=>{if(e.detail==='model')activate();});
  document.addEventListener('tulpa-formal-deactivate',e=>{if(e.detail==='model')stop();});
  render();return {settings(data){void initialize(data).then(activate);},activate,deactivate:stop};
}};
