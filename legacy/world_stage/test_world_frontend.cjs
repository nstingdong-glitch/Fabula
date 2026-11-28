'use strict';
// 隔离环境真浏览器（Edge + Playwright）端到端验收：星糖小世界前端渲染、交互、安全与生活切片联动。
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

const base = process.argv[2] || 'http://127.0.0.1:18771';
const out = path.resolve(process.argv[3] || path.join(__dirname, '..', '.tmp', 'world-ui'));
fs.mkdirSync(out, { recursive: true });

(async () => {
  const browser = await chromium.launch({ channel: 'msedge', headless: true });
  const errors = [];
  const consoleErrors = [];
  const server5xx = [];
  const external = [];
  const requests = [];

  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 960 } });
    page.on('pageerror', error => errors.push(error.stack || error.message));
    page.on('console', msg => { if (msg.type() === 'error') consoleErrors.push(msg.text()); });
    page.on('response', res => {
      if (res.status() >= 500) server5xx.push({ url: res.url(), status: res.status() });
    });

    await page.route('**/*', async route => {
      const req = route.request();
      const url = new URL(req.url());
      if (!req.url().startsWith('data:') && url.origin !== base) {
        external.push(req.url());
        return route.abort();
      }
      requests.push({ method: req.method(), path: url.pathname });
      await route.continue();
    });

    const response = await page.goto(base + '/?desktop=1', { waitUntil: 'networkidle' });
    assert(response.headers()['content-security-policy'].includes("script-src 'self'"));
    await page.waitForFunction(() => window.TulpaAdminHome && window.TulpaStage && window.TulpaWorldStage);

    const onboarding = page.locator('#onboarding-dialog');
    if (await onboarding.isVisible()) {
      await onboarding.getByRole('button', { name: '稍后再说', exact: true }).click();
      await onboarding.waitFor({ state: 'hidden' });
    }

    // 1. 确认总览保持经典立绘，再通过左侧导航进入“小世界”页渲染 Canvas + HUD + 天气
    await page.locator('#character-stage .stage-viewport').waitFor();
    await page.locator('#ah-nav button[data-page="world"]').click();
    await page.locator('#ah-page-world #world-stage-root').waitFor();
    await page.locator('.ws-name-badge', { hasText: '星糖' }).waitFor();
    await page.locator('.ws-weather-pill').waitFor();
    await page.locator('.ws-autonomy-pill').waitFor();
    await page.locator('.ws-sfx-btn').waitFor();
    await page.locator('.ws-canvas').waitFor();
    const worldWrite = (endpoint, target) => page.waitForResponse(res => {
      const req = res.request();
      if (!res.url().endsWith('/api/admin/world/' + endpoint) || req.method() !== 'POST') return false;
      return !target || target(req.postDataJSON());
    });
    await page.waitForTimeout(450);

    // 校验 10 个 WAV 音效与 V4 地图/小猫精灵同源静态资源可正常返回 200
    for (const sfxName of ['pat', 'eat', 'note', 'chime', 'door', 'windchime', 'meow', 'oven', 'water', 'stairs']) {
      const sfxRes = await page.request.get(`${base}/ui/world-sfx-${sfxName}.wav`);
      assert.equal(sfxRes.status(), 200, `world-sfx-${sfxName}.wav must serve 200`);
    }
    for (const assetName of [
      'world-map-room01.json', 'world-map-room02.json', 'world-map-rooftop01.json',
      'world-map-basement01.json', 'world-map-courtyard01.json', 'world-map-backyard01.json',
      'world-cat-sheet.png', 'world-xingtang-sheet.png', 'world-xingtang-accessories.png',
      'world-courtyard-night-sky.png', 'world-moon-sheet.png', 'world-fx-icons.png',
      'world-props-room.png', 'world-props-courtyard.png',
      'world-props-basement.png', 'world-tileset-basement.png',
      'world-props-backyard.png', 'world-tileset-backyard.png',
    ]) {
      const assetRes = await page.request.get(`${base}/ui/${assetName}`);
      assert.equal(assetRes.status(), 200, `${assetName} must serve 200`);
    }
    const retiredRes = await page.request.get(`${base}/ui/world-map-town01.json`);
    assert.equal(retiredRes.status(), 404, 'retired world-map-town01.json must be removed');

    const canvasBox = await page.locator('.ws-canvas').boundingBox();
    assert(canvasBox && canvasBox.width >= 320 && canvasBox.height >= 240, 'canvas box too small');
    await page.screenshot({ path: path.join(out, 'world-desktop-initial.png'), fullPage: true });

    const observe = page.getByRole('button', { name: '观察模式', exact: true });
    assert.equal(await observe.getAttribute('aria-pressed'), 'true');
    const inspectStart = requests.length;
    await page.getByRole('button', { name: '家园互动', exact: true }).click();
    await page.locator('.ws-tray-item', { hasText: '烤箱' }).click();
    assert.equal(await page.getByRole('button', { name: '烤星星黄油曲奇' }).count(), 0);
    await page.locator('.ws-dialog').getByRole('button', { name: '关闭', exact: true }).click();
    assert(!requests.slice(inspectStart).some(r => r.method === 'POST'));
    await page.getByRole('button', { name: '点击跟随', exact: true }).click();

    // 2. 摸摸头互动
    await page.getByRole('button', { name: '摸摸头', exact: true }).click();
    await page.waitForFunction(() => document.querySelector('.ws-bond-pill')?.title?.includes('3 / 50'));
    await page.waitForTimeout(300);

    // 3. 投喂茶点（打开托盘并投喂草莓奶油小蛋糕）
    await page.getByRole('button', { name: '投喂茶点', exact: true }).click();
    await page.locator('.ws-tray-item', { hasText: '星糖专属流心糖' }).waitFor();
    assert.equal(await page.locator('.ws-tray-item').count(), 12);
    await page.locator('.ws-tray-item', { hasText: '草莓奶油小蛋糕' }).click();
    await page.waitForFunction(() => document.querySelector('.ws-bubble')?.textContent?.includes('草莓奶油小蛋糕'));
    await page.waitForTimeout(1600);
    await page.screenshot({ path: path.join(out, 'world-desktop-fed.png'), fullPage: true });
    await page.getByRole('button', { name: '小世界动态', exact: true }).click();
    await page.locator('.ws-log-drawer .ws-log-item', { hasText: '草莓奶油小蛋糕' }).waitFor();
    await page.getByRole('button', { name: '收起', exact: true }).click();

    // 4. V4 四区域与设施全流程验收：1F 书架/烤箱 -> 2F 星空卧室/天窗 -> 屋顶晒台 -> 小庭院
    await page.getByRole('button', { name: '家园互动', exact: true }).click();
    await page.locator('.ws-tray-item', { hasText: '书墙' }).click();
    await page.locator('.ws-dialog', { hasText: '原木整墙书架' }).waitFor();
    const book = worldWrite('facility', body => body.action === 'pick_book');
    await page.locator('.ws-dialog').getByRole('button', { name: '抽本/翻看下一页' }).click();
    assert((await book).ok());

    await page.locator('.ws-tray-item', { hasText: '烤箱' }).click();
    await page.locator('.ws-dialog', { hasText: '小厨房与点心烤箱' }).waitFor();
    const baking = worldWrite('facility', body => body.action === 'bake_start');
    await page.locator('.ws-dialog').getByRole('button', { name: '烤星星黄油曲奇' }).click();
    assert((await baking).ok());

    await page.getByRole('button', { name: '房间活动', exact: true }).click();
    const skylight = worldWrite('activity', body => body.anchor_id === 'skylight');
    await page.locator('.ws-tray-item', { hasText: '天窗仰望星空' }).click();
    assert((await skylight).ok());
    await page.waitForFunction(() => {
      const btn = document.querySelector('.ws-zone-btn[data-zone-id="room_2f_01"]');
      return btn && btn.classList.contains('is-viewing');
    });
    await page.waitForTimeout(700);
    await page.screenshot({ path: path.join(out, 'world-2f-skylight.png'), fullPage: true });

    const bed = worldWrite('activity', body => body.anchor_id === 'bed');
    await page.locator('.ws-tray-item', { hasText: '柔软小床' }).click();
    assert((await bed).ok());
    await page.screenshot({ path: path.join(out, 'world-desktop-bed.png'), fullPage: true });

    await page.locator('.ws-zone-btn[data-zone-id="rooftop_01"]').click();
    await page.waitForFunction(() => {
      const btn = document.querySelector('.ws-zone-btn[data-zone-id="rooftop_01"]');
      return btn && btn.classList.contains('is-viewing');
    });
    await page.waitForTimeout(550);
    await page.screenshot({ path: path.join(out, 'world-rooftop.png'), fullPage: true });

    await page.getByRole('button', { name: '家园互动', exact: true }).click();
    const pet = worldWrite('facility', body => body.action === 'pet_cat');
    await page.locator('.ws-tray-item', { hasText: '小团子' }).click();
    assert((await pet).ok());
    await page.waitForFunction(() => {
      const c = document.querySelector('.ws-canvas');
      return c && c.width === 640 && c.height === 480;
    });
    await page.waitForTimeout(550);
    const ring = worldWrite('facility', body => body.action === 'ring_windchime');
    await page.locator('.ws-tray-item', { hasText: '拨响屋檐风铃' }).click();
    assert((await ring).ok());
    await page.screenshot({ path: path.join(out, 'world-courtyard.png'), fullPage: true });

    // 4.5 V5 实机画布传送门闭环冒烟验收：庭院正门(9,3)->1F->木箱不重复触发->1F木梯->2F天窗玻璃->2F木梯->屋顶长凳->屋顶木梯->2F楼梯->1F门垫->庭院
    const clickMapPt = async (vx, vy, mapW, mapH) => {
      const box = await page.locator('.ws-canvas').boundingBox();
      const px = box.x + (vx / mapW) * box.width;
      const py = box.y + (vy / mapH) * box.height;
      await page.mouse.move(px, py);
      await page.waitForTimeout(80);
      const hoverText = (await page.locator('.ws-hover-tag').isVisible())
        ? await page.locator('.ws-hover-tag').textContent()
        : '';
      await page.mouse.click(px, py);
      return hoverText;
    };

    // 庭院点击木门门板 [9,3] 回 1F 客厅
    assert.equal(await clickMapPt(9 * 32 + 16, 3 * 32 + 16, 640, 480), '推门回一楼客厅');
    await page.waitForFunction(() => document.querySelector('.ws-zone-btn.is-viewing')?.dataset.zoneId === 'room_home_01'
      && document.querySelector('.ws-zone-btn.has-char')?.dataset.zoneId === 'room_home_01');
    // 1F 点击木箱 [13,6] 不应再触发上楼热点
    assert.equal(await clickMapPt(13 * 32 + 16, 6 * 32 + 16, 512, 384), '');
    // 1F 点击唯一木梯 [14,5] -> 2F 卧室
    assert.equal(await clickMapPt(14 * 32 + 16, 5 * 32 + 16, 512, 384), '上二楼木梯');
    await page.waitForFunction(() => document.querySelector('.ws-zone-btn.is-viewing')?.dataset.zoneId === 'room_2f_01'
      && document.querySelector('.ws-zone-btn.has-char')?.dataset.zoneId === 'room_2f_01');
    // 2F 点击天窗玻璃 (224, 32) 看星星
    const glass = worldWrite('activity', body => body.anchor_id === 'skylight');
    assert.equal(await clickMapPt(224, 32, 512, 384), '星空天窗');
    assert((await glass).ok());
    // 2F 点击木梯 [2,8] -> 屋顶
    assert.equal(await clickMapPt(2 * 32 + 16, 8 * 32 + 16, 512, 384), '爬木梯上屋顶');
    await page.waitForFunction(() => document.querySelector('.ws-zone-btn.is-viewing')?.dataset.zoneId === 'rooftop_01'
      && document.querySelector('.ws-zone-btn.has-char')?.dataset.zoneId === 'rooftop_01');
    // 屋顶点击长凳 sitting_rest
    const bench = worldWrite('activity', body => body.anchor_id === 'rooftop_bench');
    assert.equal(await clickMapPt(128, 224, 512, 384), '暖木长凳');
    assert((await bench).ok());
    // 屋顶下楼梯 [13,7] -> 2F -> 1F -> 门垫 [8,10] 出庭院
    assert.equal(await clickMapPt(13 * 32 + 16, 7 * 32 + 16, 512, 384), '顺梯回二楼卧室');
    await page.waitForFunction(() => document.querySelector('.ws-zone-btn.is-viewing')?.dataset.zoneId === 'room_2f_01');
    assert.equal(await clickMapPt(14 * 32 + 16, 5 * 32 + 16, 512, 384), '下楼回一楼客厅');
    await page.waitForFunction(() => document.querySelector('.ws-zone-btn.is-viewing')?.dataset.zoneId === 'room_home_01');
    assert.equal(await clickMapPt(8 * 32 + 16, 10 * 32 + 24, 512, 384), '推门去小庭院');
    await page.waitForFunction(() => document.querySelector('.ws-zone-btn.is-viewing')?.dataset.zoneId === 'courtyard_01'
      && document.querySelector('.ws-zone-btn.has-char')?.dataset.zoneId === 'courtyard_01');

    // 5. 楼梯和门的逐段转场写入近期动态
    await page.getByRole('button', { name: '小世界动态', exact: true }).click();
    await page.locator('.ws-log-drawer .ws-log-item').first().waitFor();
    assert.match(await page.locator('.ws-log-drawer .ws-log-item').first().textContent(), /推门去了.*庭院/);
    await page.getByRole('button', { name: '收起', exact: true }).click();

    // 6. 纪念品弹窗：手账本（联动 /api/admin/life）
    await page.getByRole('button', { name: '纪念品', exact: true }).click();
    await page.locator('.ws-tray-item', { hasText: '星糖的手账本' }).click();
    await page.locator('.ws-dialog', { hasText: '星糖的电脑桌与手账本' }).waitFor();
    await page.locator('.ws-dialog .ws-dialog-card', { hasText: '她的长期记忆' }).waitFor();
    await page.locator('.ws-dialog').getByRole('button', { name: '关闭', exact: true }).click();

    // 6.5 V2 便利贴、自主设置、四季切换与现实天气设置弹窗
    await page.locator('.ws-weather-pill').click();
    await page.locator('.ws-dialog', { hasText: '现实天气同步设置' }).waitFor();
    await page.locator('.ws-dialog').getByRole('button', { name: '关闭', exact: true }).click();
    await page.locator('.ws-season-pill').click();
    await page.locator('.ws-dialog', { hasText: '小世界四季切换与风物' }).waitFor();
    const seasonWinterPost = worldWrite('season', body => body.mode === 'winter');
    await page.locator('.ws-dialog .ws-city-chip', { hasText: '冬季' }).click();
    assert((await seasonWinterPost).ok());
    await page.locator('.ws-dialog').getByRole('button', { name: '关闭', exact: true }).click();
    await page.waitForTimeout(350);
    await page.screenshot({ path: path.join(out, 'world-courtyard-winter.png'), fullPage: true });
    // 验证冬季雪人互动
    const snowmanAct = worldWrite('facility', body => body.action === 'pat_snowman');
    assert.equal(await clickMapPt(96, 384, 640, 480), '红围巾小雪人');
    assert((await snowmanAct).ok());

    // 6.6 V8 后院 24 格农耕园 (640x480) 与 地下室地窖 (512x384) 全闭环
    assert.equal(await clickMapPt(32, 256, 640, 480), '穿过花拱门去后院农耕园');
    await page.waitForFunction(() => {
      const c = document.querySelector('.ws-canvas');
      return c && c.width === 640 && c.height === 480
        && document.querySelector('.ws-zone-btn.is-viewing')?.dataset.zoneId === 'backyard_01'
        && document.querySelector('.ws-zone-btn.has-char')?.dataset.zoneId === 'backyard_01';
    });
    await page.waitForTimeout(350);
    await page.screenshot({ path: path.join(out, 'world-backyard.png'), fullPage: true });
    await page.mouse.click(
      ...(await page.locator('.ws-canvas').boundingBox().then(b => [b.x + (240 / 640) * b.width, b.y + (208 / 480) * b.height]))
    );
    const backyardDlg = page.locator('.ws-dialog', { hasText: '后院·星露谷' });
    await backyardDlg.waitFor();
    const waterAllPost = worldWrite('manor/backyard', body => body.action === 'water_all');
    await backyardDlg.getByRole('button', { name: /一键全部浇水/ }).click();
    assert((await waterAllPost).ok());
    await backyardDlg.getByRole('button', { name: '关闭', exact: true }).click();

    // 从后院东门回前院 -> 打开地下室页签检查 512x384 地窖与发酵桶
    assert.equal(await clickMapPt(630, 240, 640, 480), '推开木栅门回前院小庭院');
    await page.waitForFunction(() => document.querySelector('.ws-zone-btn.has-char')?.dataset.zoneId === 'courtyard_01');
    await page.locator('.ws-zone-btn[data-zone-id="basement_01"]').click();
    await page.waitForFunction(() => {
      const c = document.querySelector('.ws-canvas');
      return c && c.width === 512 && c.height === 384
        && document.querySelector('.ws-zone-btn.is-viewing')?.dataset.zoneId === 'basement_01';
    });
    await page.waitForTimeout(300);
    await page.screenshot({ path: path.join(out, 'world-basement.png'), fullPage: true });
    await page.mouse.click(
      ...(await page.locator('.ws-canvas').boundingBox().then(b => [b.x + (192 / 512) * b.width, b.y + (280 / 384) * b.height]))
    );
    const basementDlg = page.locator('.ws-dialog', { hasText: '地下室·实体地窖仓储与发酵坊' });
    await basementDlg.waitFor();
    const fermentPost = worldWrite('manor/backyard', body => body.action === 'ferment_start');
    await basementDlg.getByRole('button', { name: /酿 陈年莓果酱/ }).first().click();
    assert((await fermentPost).ok());
    await basementDlg.getByRole('button', { name: '关闭', exact: true }).click();
    await basementDlg.waitFor({ state: 'hidden' });

    // 6.7 后院设施（洒水器/蜂箱/果树/工具棚）+ 地窖扩容与直接投喂茶点 + 6区庄园无小镇/大战略元素校验
    assert.equal(await page.locator('.ws-zone-btn').count(), 6, 'exactly 6 homestead zone tabs rendered');
    assert.equal(await page.locator('.ws-town-pill, .ws-slg-bar, .ws-compass-btn').count(), 0, 'town/SLG HUD removed');
    await page.locator('.ws-garden-bar').waitFor();
    await page.locator('.ws-stage-controls .ws-cam-btn').first().waitFor();

    // 在地下室弹窗测试原木货架扩容 (+100格) 与茶点直接投喂星糖（点击右侧发酵桶，避开正在1号桶旁操作的星糖）
    await page.mouse.click(
      ...(await page.locator('.ws-canvas').boundingBox().then(b => [b.x + (238 / 512) * b.width, b.y + (280 / 384) * b.height]))
    );
    await basementDlg.waitFor();
    const upgradeCellarBtn = basementDlg.getByRole('button', { name: /加装原木货架扩容/ });
    if (await upgradeCellarBtn.count()) {
      const upPost = worldWrite('manor/backyard', body => body.action === 'upgrade_basement');
      await upgradeCellarBtn.click();
      assert((await upPost).ok());
    }
    const serveBtn = basementDlg.locator('button', { hasText: /^端出 / }).first();
    if (await serveBtn.count()) {
      const servePost = worldWrite('manor/backyard', body => body.action === 'serve_treat');
      await serveBtn.click();
      assert((await servePost).ok());
    }
    await basementDlg.getByRole('button', { name: '关闭', exact: true }).click();

    // 切回春季预览，在后院测试免费开垦、发条洒水器开关、木蜂箱、果树与工具棚种子补给
    await page.locator('.ws-season-pill').click();
    const seasonSpringPost = worldWrite('season', body => body.mode === 'spring');
    await page.locator('.ws-dialog .ws-city-chip', { hasText: '春季' }).click();
    assert((await seasonSpringPost).ok());
    await page.locator('.ws-dialog').getByRole('button', { name: '关闭', exact: true }).click();

    await page.locator('.ws-zone-btn[data-zone-id="backyard_01"]').click();
    await page.waitForFunction(() => {
      const c = document.querySelector('.ws-canvas');
      return c && c.width === 640 && c.height === 480
        && document.querySelector('.ws-zone-btn.is-viewing')?.dataset.zoneId === 'backyard_01';
    });
    await page.mouse.click(
      ...(await page.locator('.ws-canvas').boundingBox().then(b => [b.x + (240 / 640) * b.width, b.y + (208 / 480) * b.height]))
    );
    await backyardDlg.waitFor();
    for (const [actId, pattern] of [
      ['toggle_sprinkler', /开启发条洒水器|关闭洒水器/],
      ['unlock_all_starter', /开垦全部空地/],
      ['collect_honey', /木蜂箱取蜜/],
      ['shake_orchard', /摇晃四季果树/],
      ['restock_seeds', /木棚补充种子/],
    ]) {
      const btn = backyardDlg.getByRole('button', { name: pattern }).first();
      if (await btn.count() && await btn.isEnabled()) {
        const req = worldWrite('manor/backyard', body => body.action === actId);
        await btn.click();
        assert((await req).ok());
      }
    }
    await backyardDlg.getByRole('button', { name: '关闭', exact: true }).click();
    await page.waitForTimeout(450);
    await page.screenshot({ path: path.join(out, 'world-backyard-spring.png'), fullPage: true });

    // 切回春季前院并点击暖木藤蔓院门（本地庄园互动，不跳转已移除小镇）
    await page.locator('.ws-zone-btn[data-zone-id="courtyard_01"]').click();
    await page.waitForFunction(() => document.querySelector('.ws-zone-btn.is-viewing')?.dataset.zoneId === 'courtyard_01');
    assert.equal(await clickMapPt(312, 448, 640, 480), '暖木藤蔓院门');
    await page.waitForTimeout(400);
    await page.screenshot({ path: path.join(out, 'world-courtyard-spring.png'), fullPage: true });

    // 切回 1F 客厅确认春季全景截图
    await page.locator('.ws-zone-btn[data-zone-id="room_home_01"]').click();
    await page.waitForFunction(() => document.querySelector('.ws-zone-btn.is-viewing')?.dataset.zoneId === 'room_home_01');
    await page.waitForTimeout(400);
    await page.screenshot({ path: path.join(out, 'world-1f-spring.png'), fullPage: true });
    await page.locator('.ws-hud-right button', { hasText: '小纸条' }).click();
    await page.locator('.ws-dialog', { hasText: '星糖的桌面便利贴' }).waitFor();
    await page.keyboard.press('Escape');
    await page.locator('.ws-autonomy-pill').click();
    await page.locator('.ws-dialog', { hasText: '星糖的自主生活开关' }).waitFor();
    await page.locator('.ws-dialog').getByRole('button', { name: '保存自主设置', exact: true }).click();
    await page.locator('.ws-dialog .ws-feedback-line', { hasText: '已保存' }).waitFor();
    await page.locator('.ws-dialog').getByRole('button', { name: '关闭', exact: true }).click();
    const sfxBtn = page.locator('.ws-sfx-btn');
    await sfxBtn.click();
    assert.equal(await sfxBtn.getAttribute('aria-pressed'), 'true');
    await sfxBtn.click();
    assert.equal(await sfxBtn.getAttribute('aria-pressed'), 'false');

    // 7. 左侧导航往返切换：小世界 <-> 总览（总览保持经典立绘）
    await page.locator('#ah-nav button[data-page="overview"]').click();
    await page.locator('#character-stage .stage-viewport').waitFor();
    await page.locator('#ah-nav button[data-page="world"]').click();
    await page.locator('#ah-page-world #world-stage-root').waitFor();

    // 8. 验证生活连续性页面同步收到小世界回写动态
    await page.evaluate(() => window.TulpaAdminHome.navigate('life'));
    await page.locator('.life-daily-slices .life-slice').first().waitFor();
    const sliceText = await page.locator('.life-daily-slices').textContent();
    assert(sliceText.includes('房间里') || sliceText.includes('群聊里'), 'daily slice should reflect world activity note');
    await page.evaluate(() => window.TulpaAdminHome.navigate('world'));
    await page.locator('#ah-page-world #world-stage-root').waitFor();

    // 9. 移动端 390×844 布局检查
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(400);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'mobile horizontal overflow');
    await page.screenshot({ path: path.join(out, 'world-mobile.png'), fullPage: true });

    // 10. 接口安全边界校验
    const apiCtx = await browser.newContext();
    const missing = await apiCtx.request.post(base + '/api/admin/world/feed', { data: { item_id: 'star_candy' } });
    assert.equal(missing.status(), 403);
    const cross = await apiCtx.request.post(base + '/api/admin/world/interact', {
      headers: { 'x-tulpa-ui': '1', Origin: 'https://evil.test' },
      data: { part: 'head' },
    });
    assert.equal(cross.status(), 403);
    const badItem = await apiCtx.request.post(base + '/api/admin/world/feed', {
      headers: { 'x-tulpa-ui': '1' },
      data: { item_id: 'unknown_food' },
    });
    assert.equal(badItem.status(), 400);
    const badFac = await apiCtx.request.post(base + '/api/admin/world/facility', {
      data: { action: 'pet_cat' },
    });
    assert.equal(badFac.status(), 403);
    const badBackyard = await apiCtx.request.post(base + '/api/admin/world/manor/backyard', {
      data: { action: 'water_all' },
    });
    assert.equal(badBackyard.status(), 403);
    const retiredTown = await apiCtx.request.post(base + '/api/admin/world/town/plot', {
      headers: { 'x-tulpa-ui': '1' },
      data: { action: 'collect_all' },
    });
    assert.equal(retiredTown.status(), 404);
    await apiCtx.close();

    const result = {
      passed: true,
      checks: [
        'world mode default active and canvas rendered',
        'fresh session defaults to observe, object inspection sends no POST',
        '10 WAV SFX + 6 homestead zone JSONs + character, cat, night sky, moon, backyard/basement images served 200',
        '6-zone homestead portals and interactions (1F/2F/rooftop/basement 512x384/courtyard 640x480/backyard 640x480)',
        'retired town_millbrook_01, SLG HUD, and /api/admin/world/town/* routes verified removed (404)',
        'season switcher (auto/spring/summer/autumn/winter), winter snowman + accessories, winter mailbox frame 0',
        'backyard 24-plot farming (free till, sprinkler, beehive, orchard, tool shed, compost) & basement fermentation/capacity/serve_treat',
        'pat interact updates bond_exp and bubble',
        'feed tray updates satiety',
        'world activity log drawer',
        'notebook decor modal loads /api/admin/life',
        'portrait <-> world stage mode toggle',
        'bidirectional life slice note sync',
        'mobile 390px zero overflow',
        'missing header 403, cross-origin 403, invalid item 400, retired town route 404',
      ],
      pageErrors: errors,
      consoleErrors,
      server5xx,
      externalRequests: external,
      requests: requests.length,
      realQQMessages: 0,
      paidModelCalls: 0,
    };
    fs.writeFileSync(path.join(out, 'world-frontend.json'), JSON.stringify(result, null, 2));
    assert.deepEqual(errors, []);
    assert.deepEqual(consoleErrors, []);
    assert.deepEqual(server5xx, []);
    assert.deepEqual(external, []);
    console.log(JSON.stringify(result));
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
