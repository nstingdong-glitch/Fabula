'use strict';
// Packaged UI, synthetic responses only. Every browser request is intercepted.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {chromium}=require(process.env.PLAYWRIGHT_PATH || 'playwright');
const root=path.resolve(process.argv[2] || path.join(__dirname,'..'));
const out=path.resolve(process.argv[3] || path.join(root,'.tmp','cognition-personality-ui'));
fs.mkdirSync(out,{recursive:true});
const requests=[],errors=[],external=[];
let rejectNext=false;
const data={groups:['123'],group:'123',profile:{},events:[],repairs:[],growth:{
  exchanges:2,feedback:0,insights:[{id:10,kind:'style',summary:'先体贴地回应对方。',confidence:.55,origin:'reflection',source_valid:true,usable:false,evidence:'{}'}],
  reviews:[],recent_exchanges:[{id:1,incoming:'今天好累',reply:'先歇会儿呀。'}]}};
(async()=>{
 const browser=await chromium.launch({channel:'msedge',headless:true});
 try {
  const page=await browser.newPage({viewport:{width:1280,height:900}});
  page.on('pageerror',error=>errors.push(error.message));
  await page.route('**/*',async route=>{
   const request=route.request(),url=new URL(request.url());
   requests.push({method:request.method(),path:url.pathname});
   if(url.hostname!=='fabula-offline.test'){external.push(url.hostname);return route.abort();}
   if(url.pathname==='/api/evolution')return route.fulfill({contentType:'application/json',body:JSON.stringify(data)});
   if(url.pathname==='/api/evolution/reviews'){
    assert.equal(request.method(),'POST');assert.equal(request.headers()['x-chatweave-ui'],'1');
    const body=request.postDataJSON();assert.equal(body.group,'123');assert.equal(body.exchange_id,1);assert.equal(body.insight_id,undefined);
    if(rejectNext){rejectNext=false;return route.fulfill({status:400,contentType:'application/json',body:JSON.stringify({detail:'评价已变化，请刷新后重试。'})});}
    const old=data.growth.reviews[0],revision=(old?.revision || 0)+1;
    if(old)assert.equal(body.revision,old.revision);
    data.growth.reviews=[{...body,id:1,revision}];
    return route.fulfill({contentType:'application/json',body:JSON.stringify({saved:true,id:1,revision})});
   }
   if(url.pathname.startsWith('/ui/'))return route.fulfill({contentType:url.pathname.endsWith('.js')?'application/javascript':'text/css',body:fs.readFileSync(path.join(root,'web',path.basename(url.pathname)),'utf8')});
   return route.fulfill({contentType:'text/html',body:'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/ui/evolution.css"><style>body{font-family:Segoe UI,Microsoft YaHei,sans-serif;margin:18px;background:#f4f7fb;color:#203b59}#host{max-width:1000px;margin:auto}*{box-sizing:border-box}</style><script src="/ui/evolution.js" defer></script><script>addEventListener("DOMContentLoaded",()=>TulpaEvolution.mount(document.getElementById("host")))</script><body><main id="host"></main></body></html>'});
  });
  await page.goto('http://fabula-offline.test/');
  await page.getByText('待验证观察，暂不引导回复',{exact:true}).waitFor();
  const item=()=>page.locator('.ev-review-item').first();
  async function openItem(){await item().locator('summary').click();}
  await openItem();
  await item().getByLabel('评价',{exact:true}).selectOption('unhelpful');
  await item().getByLabel('评价说明').fill('先关心，不要泛泛点评。');
  await item().getByLabel('参考回复').fill('今天忙坏了吧，先歇一会儿呀。');
  await item().getByRole('button',{name:'保存评价',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('.ev-review-item button')?.textContent==='保存评价修改');
  assert.equal(data.growth.reviews[0].preferred_reply,'今天忙坏了吧，先歇一会儿呀。');
  await openItem();
  await item().getByLabel('评价说明').fill('补充：认真话题温柔地回答。');
  await item().getByRole('button',{name:'保存评价修改'}).click();
  await page.waitForFunction(()=>!document.querySelector('.ev-review-item[open]') && document.querySelector('.ev-review-item textarea')?.value==='补充：认真话题温柔地回答。');
  assert.equal(data.growth.reviews[0].revision,2);
  await openItem();
  rejectNext=true;
  await item().getByRole('button',{name:'保存评价修改'}).click();
  await item().getByRole('status').filter({hasText:'评价已变化'}).waitFor();
  assert.equal(data.growth.reviews[0].revision,2);
  assert.equal(await item().getByLabel('评价说明').inputValue(),'补充：认真话题温柔地回答。');
  await item().getByRole('button',{name:'撤回这条评价'}).click();
  await page.getByText('这条评价已撤回，可重新保存。',{exact:true}).waitFor({state:'attached'});
  assert.equal(data.growth.reviews[0].active,false);
  await openItem();
  await page.screenshot({path:path.join(out,'reviews-desktop.png'),fullPage:true});
  await page.setViewportSize({width:390,height:844});
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'mobile overflow');
  await page.screenshot({path:path.join(out,'reviews-mobile.png'),fullPage:true});
  assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
  assert(requests.every(r=>r.method==='GET' || r.path==='/api/evolution/reviews'));
  const result={passed:true,checks:['tentative status','save counterexample','edit review','stale revision error','retire review','mobile layout'],pageErrors:errors,externalRequests:external.length,realQQMessages:0,paidModelCalls:0};
  fs.writeFileSync(path.join(out,'frontend.json'),JSON.stringify(result,null,2));console.log(JSON.stringify(result));
 } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
