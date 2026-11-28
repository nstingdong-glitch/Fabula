'use strict';
/* Static character view only. Theme and portrait are independent saved preferences. */
(() => {
  const {el,button,label,select,api,status}=window.TulpaBehaviorPages;
  const stage=el('section',undefined,'character-stage');
  stage.id='character-stage';stage.setAttribute('aria-label','默认静态角色舞台');
  const viewport=el('div',undefined,'stage-viewport'),stageBg=el('img'),image=el('img'),desk=el('img'),notice=el('p','','stage-notice'),live=el('div','','sr-only');
  stageBg.className='stage-bg';stageBg.alt='';stageBg.draggable=false;
  image.className='stage-portrait';image.draggable=false;
  desk.className='stage-desk';desk.alt='';desk.draggable=false;desk.hidden=true;
  live.setAttribute('aria-live','polite');live.setAttribute('aria-atomic','true');
  const overflow=button('',()=>window.TulpaAdminHome.navigate('messages'));overflow.className='stage-overflow';overflow.hidden=true;
  viewport.append(stageBg,image,desk,notice,overflow);stage.append(viewport,live);
  const characters={
    claude:{file:'claude-halfbody.png',name:'Claude',alt:'Claude · 默认静态半身像'},
    gpt:{file:'gpt-portrait-default.png',name:'GPT 娘',alt:'GPT 娘 · 白龙礼服默认静态半身像'},
    deepseek:{file:'deepseek_portrait_default.png',name:'DeepSeek 娘',alt:'DeepSeek 娘 · 鲸尾女仆递茶默认静态半身像'}
  };
  let prefs=null,visible=false,active=null,queue=[],session=null,currentCharacter='claude',currentTheme='warm-claude';
  const seen=new Set();let overflowCount=0,resizeFrame=0;

  function updateGreeting(){
    const previous = viewport.querySelector('.ah-greeting');
    if(currentTheme === 'deepseek-life' || currentCharacter === 'deepseek'){
      previous?.remove();
      return;
    }
    const greeting = previous || el('div', undefined, 'ah-greeting');
    const title = el('h1');
    const gpt = currentCharacter === 'gpt';
    const firstLine = gpt ? '今天我们要执行' : '你好呀~';
    const secondLine = gpt ? '什么任务？' : '我们今天做什么？';
    const signature = gpt ? '安静工作，也安静陪伴。' : '从一句问候开始，也从这里回到你的每一段对话。';
    title.setAttribute('aria-label', firstLine + secondLine);
    title.append(document.createTextNode(firstLine), document.createElement('br'), document.createTextNode(secondLine));
    greeting.replaceChildren(el('p', characters[currentCharacter]?.name || 'Fabula', 'ah-eyebrow'),
      title, el('p', signature, 'ah-muted'));
    if(!previous) viewport.prepend(greeting);
  }
  function sceneGeometry(w,h){
    const scale=Math.max(w/2560,h/1440),iw=2560*scale,ih=1440*scale;
    return {iw,ih,left:(w-iw)/2,top:ih>h?0:(h-ih)/2};
  }
  function geometryStyle(g){return {width:g.iw+'px',height:g.ih+'px',left:g.left+'px',top:g.top+'px'};}
  function position(){
    cancelAnimationFrame(resizeFrame);resizeFrame=requestAnimationFrame(()=>{
      const w=viewport.clientWidth,h=viewport.clientHeight;if(!w||!h)return;
      const deepseek=currentCharacter==='deepseek',gpt=currentCharacter==='gpt',compact=w<620||h<430,ratio=image.naturalWidth?image.naturalWidth/image.naturalHeight:1;
      let iw=0,ih=0,left=0,top=0;
      if(currentTheme==='deepseek-life'){
        const scene=sceneGeometry(w,h);Object.assign(stageBg.style,geometryStyle(scene));
        if(deepseek){iw=scene.iw;ih=scene.ih;left=scene.left;top=scene.top;Object.assign(desk.style,geometryStyle(scene));}
      }else Object.assign(stageBg.style,{width:'',height:'',left:'',top:''});
      if(!image.naturalWidth||image.hidden)return;
      if(deepseek){
        if(currentTheme!=='deepseek-life'){const scene=sceneGeometry(w,h);iw=scene.iw;ih=scene.ih;left=scene.left;top=scene.top;}
      }else if(gpt){
        const over=16;ih=Math.min(h*.96+over,w*.94/ratio);iw=ih*ratio;left=(w-iw)/2+w*.035;top=h-ih+over;
      }else{
        const scale=compact?1.10:1.28;iw=Math.min(w*(compact?.99:.92),h*scale);ih=iw/ratio;left=(w-iw)/2+(compact?w*.025:w*.045);top=Math.max(compact?4:10,h*(compact?.01:.025));
      }
      Object.assign(image.style,{width:iw+'px',height:ih+'px',left:left+'px',top:top+'px'});
      const waist=top+ih*(deepseek?.80:gpt?.78:.72),chest=top+ih*(deepseek?.40:gpt?.40:.43),start=Math.min(h-100,waist);
      viewport.style.setProperty('--bubble-x',Math.max(10,left+iw*.03)+'px');viewport.style.setProperty('--bubble-y',start+'px');viewport.style.setProperty('--bubble-rise',Math.max(35,start-chest)+'px');
    });
  }
  const observer=new ResizeObserver(position);observer.observe(viewport);image.onload=position;desk.onload=position;
  image.onerror=()=>{image.hidden=true;desk.hidden=true;notice.textContent='角色素材暂不可用；已保留背景与全部正式操作。';};
  desk.onerror=()=>{desk.hidden=true;notice.textContent='桌面前景暂不可用；人物、背景与全部正式操作仍保留。';};
  stageBg.onerror=()=>{stageBg.hidden=true;notice.textContent='背景素材暂不可用；已使用浅色回退，页面仍可操作。';};
  function updatePortrait(id){
    currentCharacter=id;const item=characters[id];viewport.dataset.character=id;
    image.hidden=!item;desk.hidden=!(currentTheme==='deepseek-life'&&id==='deepseek');notice.textContent='';
    if(item){const src='/ui/'+item.file;if(!image.src.endsWith(src)){image.src=src;}image.alt=item.alt;image.hidden=false;}
    else notice.textContent='所选角色没有默认静态立绘；正式功能保持可用。';
    updateGreeting();position();
  }
  function updateBackground(id){
    currentTheme=id||'warm-claude';const gpt=currentTheme==='gpt-glass',deepseek=currentTheme==='deepseek-life',src=deepseek?'/ui/deepseek_background.png':gpt?'/ui/gpt-background.png':'/ui/claude-stage-bg.png';
    stageBg.hidden=false;if(!stageBg.src.endsWith(src))stageBg.src=src;
    desk.hidden=!(deepseek&&currentCharacter==='deepseek');
    if(deepseek){const deskSrc='/ui/deepseek_desk_foreground_masked.png';if(!desk.src.endsWith(deskSrc))desk.src=deskSrc;}
    viewport.dataset.theme=currentTheme;
  }
  async function load(){
    try{
      prefs=await api('ui-preferences');
      if(prefs.theme)window.TulpaAppearance?.applyTheme({id:prefs.theme});
      window.TulpaAppearance?.applyCharacter({id:prefs.character});
      updateBackground(prefs.theme);updatePortrait(prefs.character||'claude');
    }catch{notice.textContent='外观偏好读取失败；使用默认静态预览，未改写偏好。';updateBackground('warm-claude');updatePortrait('claude');}
  }
  function clear(){if(active){active.animation?.cancel();active.node.remove();active=null;}queue=[];overflowCount=0;overflow.hidden=true;live.textContent='';}
  function pause(){if(!active)return;const p=active.node.matches(':hover')||active.node.contains(document.activeElement)||document.hidden;if(p)active.animation.pause();else active.animation.play();}
  function openBubble(item){const d=el('dialog');d.id='stage-reply-detail';const text=el('p',item.text);text.style.whiteSpace='pre-wrap';d.append(el('h2','回应查看'),text,button('关闭',()=>d.close()));d.addEventListener('close',()=>d.remove(),{once:true});document.body.append(d);d.showModal();}
  function next(){
    if(active||!visible||!queue.length)return;const item=queue.shift(),node=button('',()=>openBubble(item));node.className='stage-bubble';node.setAttribute('aria-label','查看完整回复：'+item.text.slice(0,120));node.append(el('span',item.text.length>240?item.text.slice(0,240)+'…':item.text,'stage-bubble-text'),el('span','查看消息活动 →','stage-bubble-link'));viewport.append(node);live.textContent='新回复：'+item.text.slice(0,240)+'。可打开消息活动阅读。';
    const css=getComputedStyle(viewport),hold=parseFloat(css.getPropertyValue('--bubble-hold'))||5000,rise=parseFloat(css.getPropertyValue('--bubble-duration'))||6000,total=hold+rise,move=matchMedia('(prefers-reduced-motion: reduce)').matches?'none':'translateY(calc(-1 * var(--bubble-rise)))';
    const animation=node.animate([{transform:'translateY(0)',opacity:1,offset:0},{transform:'translateY(0)',opacity:1,offset:hold/total},{transform:move,opacity:0,offset:1}],{duration:total,easing:'linear',fill:'forwards'});active={node,animation,item};for(const name of ['pointerenter','pointerleave','focus','blur'])node.addEventListener(name,pause);animation.finished.then(()=>{if(active?.node!==node)return;node.remove();active=null;live.textContent='';next();}).catch(()=>{});pause();
  }
  function reply(e){const d=e.detail;if(d?.source!=='local'||!d.completed||!d.sessionId||d.sessionId!==window.TulpaLocalChat.current()||typeof d.text!=='string'||!d.text.trim()||!d.messageKey||seen.has(d.messageKey))return;seen.add(d.messageKey);if(seen.size>256)seen.delete(seen.values().next().value);if(!visible)return;if(queue.length>=4){overflowCount++;overflow.textContent='还有 '+overflowCount+' 条回复，查看消息活动';overflow.hidden=false;return;}queue.push(d);next();}
  document.addEventListener('tulpa-local-reply-completed',reply);
  document.addEventListener('tulpa-local-session',e=>{if(session!==e.detail.sessionId){session=e.detail.sessionId;clear();}});
  document.addEventListener('visibilitychange',pause);
  const back=button('返回角色舞台',()=>window.TulpaAdminHome.navigate('overview'));back.className='stage-return quiet-button';document.querySelector('.workspace .topbar')?.append(back);
  function applyThemeChoice(id){window.TulpaAppearance?.applyTheme({id});updateBackground(id);position();}
  function applyCharacterChoice(id){window.TulpaAppearance?.applyCharacter({id});updatePortrait(id);}
  function preferences(p){
    const theme=select([]),note=el('p','','fp-note');
    let choices=null,saved=null;
    const characterLabel=id=>choices?.characters?.find(row=>row.id===id)?.label||id||'';
    function pairLabel(row){return row.label+(row.character?' · '+characterLabel(row.character):'');}
    function fill(node,rows,current,fallback){
      node.replaceChildren();for(const row of rows){const option=document.createElement('option');option.value=row.id;option.textContent=pairLabel(row)+(row.available?'':'（不可用）');option.disabled=!row.available;option.title=row.reason||'';node.append(option);}
      const usable=rows.filter(row=>row.available).map(row=>row.id);node.value=usable.includes(current)?current:(usable.includes(fallback)?fallback:(usable[0]||''));
    }
    function current(){return choices?.themes.find(row=>row.id===theme.value)||null;}
    function describe(){const row=current();note.textContent=row&&row.available?'可用；主题与角色一起应用，保存后重启仍生效。':row?'不可用：'+row.reason:'清单不可用，未伪装可选。';}
    function apply(row){if(!row?.character)return;applyThemeChoice(row.id);applyCharacterChoice(row.character);}
    function render(){
      fill(theme,choices.themes,saved?.theme,'warm-claude');describe();
      if(saved&&choices.themes.some(row=>row.id===saved.theme&&!row.available))note.textContent='已保存的主题“'+saved.theme+'”素材缺失；当前只预览可用项，保存会改写偏好。';
    }
    async function readAll(quiet){
      try{await load();if(prefs)saved={theme:prefs.theme,character:prefs.character};choices=await api('stage/assets');if(!Array.isArray(choices?.themes)||!Array.isArray(choices?.characters))throw Error('外观清单格式无效');render();if(!quiet)status(p,'已读取外观偏好与可用素材。');}
      catch(error){note.textContent='读取失败：'+error.message;status(p,'外观读取失败：'+error.message);}
    }
    theme.onchange=()=>{const row=current();if(row)apply(row);if(choices)describe();};
    const preview=button('预览所选外观',async()=>{const row=current();if(!row)return;apply(row);status(p,'已在本页预览；未保存，重启后仍使用已保存的外观。');});
    const savePair=button('保存主题与角色',async()=>{if(!choices)throw Error('请先读取外观偏好与素材清单');const row=current();if(!row?.available)throw Error('所选外观不可用：'+(row?.reason||'素材缺失'));if(!row.character)throw Error('所选主题缺少绑定角色。');const result=await api('ui-preferences','PUT',{theme:row.id,character:row.character});saved={theme:result.theme,character:result.character};apply({id:result.theme,character:result.character});status(p,'主题与角色已一起保存；人格、模型、记忆、预算与授权均未改动。');});
    const restore=button('恢复默认外观',async()=>{if(!confirm('只恢复主题与角色为默认（Claude 暖橙 / Claude 半身），不修改人格、模型、记忆、预算或授权。继续？'))return;const result=await api('ui-preferences','PUT',{theme:'warm-claude',character:'claude'});saved={theme:result.theme,character:result.character};if(choices)render();apply({id:result.theme,character:result.character});status(p,'已恢复默认外观。');});
    p.append(el('p','主题与角色已绑定为一个外观：选择主题会同时切换对应角色，不再单独保存，也不能交叉组合。所有角色只使用一张默认静态半身像，不使用表情差分、人物热点或 Live2D。'),label('主题与角色',theme),note,preview,savePair,restore,el('p','缺失素材的主题与角色会整体禁用并注明原因；预览不会改写已保存偏好。','fp-note'));
    void readAll(true);
  }
  window.TulpaStage={
    mount(page){page.append(stage);void load();position();},
    visibility(v){
      if(visible===v)return;
      visible=v;
      if(!v)clear();else{session=window.TulpaLocalChat.current();position();}
    },
    refresh(){if(visible)position();},
    preferences
  };
})();
