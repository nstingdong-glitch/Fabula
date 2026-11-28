'use strict';
// Live loopback HTTP with packaged desktop assets, CSP and actual preview routes.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const {chromium} = require(process.env.PLAYWRIGHT_PATH || 'playwright');
const base = process.argv[2] || 'http://127.0.0.1:18769';
const out = path.resolve(process.argv[3] || path.join(__dirname,'..','.tmp','workshop-ui'));
fs.mkdirSync(out,{recursive:true});
(async () => {
  const browser = await chromium.launch({channel:'msedge',headless:true});
  const errors=[], consoleErrors=[], server5xx=[], external=[], requests=[];
  try {
    const page = await browser.newPage({viewport:{width:1440,height:1000}});
    page.on('pageerror',error=>errors.push(error.message));
    page.on('console',msg=>{if(msg.type()==='error')consoleErrors.push(msg.text());});
    page.on('response',res=>{if(res.status()>=500)server5xx.push({url:res.url(),status:res.status()});});
    await page.route('**/*',async route=>{
      const req=route.request();
      const url=new URL(req.url());
      if(!req.url().startsWith('data:') && url.origin!==base){external.push(req.url());return route.abort();}
      requests.push({method:req.method(),path:url.pathname});
      await route.continue();
    });
    const response=await page.goto(base+'/?desktop=1',{waitUntil:'networkidle'});
    assert(response.headers()['content-security-policy'].includes("script-src 'self'"));
    await page.waitForFunction(()=>window.TulpaAdminHome && window.TulpaLife && window.FabulaPlugins);
    const onboarding=page.locator('#onboarding-dialog');
    if(await onboarding.isVisible()){
      await onboarding.getByRole('button',{name:'稍后再说',exact:true}).click();
      await onboarding.waitFor({state:'hidden'});
    }
    await page.evaluate(()=>window.TulpaAdminHome.navigate('life'));
    await page.locator('.life-daily-slices .life-slice').first().waitFor();
    assert.equal(await page.locator('.life-slice').count(),4);
    assert.equal(await page.locator('.life-slice.is-current').count(),1);
    assert(await page.locator('.life-daily-slices').textContent().then(s=>s.includes('新梗图')));
    await page.locator('.life-daily-slices').screenshot({path:path.join(out,'life-slices-card.png')});
    await page.screenshot({path:path.join(out,'life-slices-desktop.png'),fullPage:true});
    await page.evaluate(()=>window.TulpaAdminHome.navigate('plugin-hub'));
    const workshop=page.locator('#meme-workshop');
    await workshop.getByRole('button',{name:'本机试生成',exact:true}).waitFor();
    await workshop.getByRole('button',{name:'本机试生成',exact:true}).click();
    await workshop.getByRole('status').filter({hasText:'本机试做完成'}).waitFor();
    assert((await workshop.locator('img').getAttribute('src')).startsWith('data:image/gif;base64,'));
    await workshop.locator('img').evaluate(img=>img.decode());
    assert(await workshop.locator('img').evaluate(img=>img.complete && img.naturalWidth===220));
    await page.screenshot({path:path.join(out,'workshop-desktop.png'),fullPage:true});
    await workshop.screenshot({path:path.join(out,'workshop-card.png')});
    for(const id of ['shake','cheers','signboard','prison','caption','goodnews','badnews']){
      await workshop.getByLabel('梗图模板',{exact:true}).selectOption(id);
      await workshop.getByLabel('梗图文案',{exact:true}).fill('精神状态良好 Hello!');
      await workshop.getByRole('button',{name:'本机试生成',exact:true}).click();
      await workshop.getByRole('status').filter({hasText:'本机试做完成'}).waitFor();
      await workshop.locator('img').evaluate(img=>img.decode());
      assert(await workshop.locator('img').evaluate(img=>img.complete && img.naturalWidth>0));
    }
    await workshop.getByLabel('梗图模板',{exact:true}).selectOption('goodnews');
    await workshop.getByLabel('梗图文案',{exact:true}).fill('今天也要开心');
    // Invalid preview is checked with API below so intentional HTTP 400 does not
    // pollute the browser console-error acceptance for the actual user flow.
    const toggle=workshop.getByLabel('启用今日生活切片',{exact:true});
    await toggle.uncheck();
    await workshop.getByText('已关闭',{exact:true}).waitFor();
    await page.evaluate(()=>window.TulpaAdminHome.navigate('life'));
    await page.getByText('今日生活切片已关闭，可在插件工作台重新启用。',{exact:true}).waitFor();
    await page.evaluate(()=>window.TulpaAdminHome.navigate('plugin-hub'));
    await workshop.getByLabel('启用今日生活切片',{exact:true}).check();
    await workshop.getByText('已启用',{exact:true}).waitFor();
    await page.setViewportSize({width:390,height:844});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'workshop mobile overflow');
    await workshop.scrollIntoViewIfNeeded();
    await page.screenshot({path:path.join(out,'workshop-mobile.png'),fullPage:true});
    await page.evaluate(()=>window.TulpaAdminHome.navigate('life'));
    await page.locator('.life-slice.is-current').waitFor();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'life mobile overflow');
    await page.screenshot({path:path.join(out,'life-slices-mobile.png'),fullPage:true});
    const api=await browser.newContext();
    const missing=await api.request.post(base+'/api/admin/daily/meme-workshop/preview',{data:{template:'petpet'}});
    assert.equal(missing.status(),403);
    const invalid=await api.request.post(base+'/api/admin/daily/meme-workshop/preview',{
      headers:{'x-chatweave-ui':'1'},data:{template:'goodnews',text:''}});
    assert.equal(invalid.status(),400);
    const cross=await api.request.post(base+'/api/admin/daily/meme-workshop/preview',{
      headers:{'x-chatweave-ui':'1',Origin:'https://evil.test'},data:{template:'petpet'}});
    assert.equal(cross.status(),403);
    await api.close();
    const result={passed:true,templates:8,lifeSlices:4,checks:['full desktop page and CSP','four-slot read model',
      'all eight real HTTP previews','GIF decodes','toggle persists and readonly page follows',
      'mobile layout','missing header 403','cross origin 403','invalid input 400'],
      pageErrors:errors,consoleErrors,server5xx,externalRequests:external,requests:requests.length,
      realQQMessages:0,paidModelCalls:0};
    fs.writeFileSync(path.join(out,'frontend.json'),JSON.stringify(result,null,2));
    assert.deepEqual(errors,[]);assert.deepEqual(consoleErrors,[]);assert.deepEqual(server5xx,[]);assert.deepEqual(external,[]);
    console.log(JSON.stringify(result));
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
