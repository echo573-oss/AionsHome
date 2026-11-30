const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

async function assertHomeDock(page) {
  const dock = page.locator('#dock .app-icon');
  const entries = await dock.evaluateAll(icons => icons.map(icon => [
    icon.dataset.appId, icon.getAttribute('aria-label'), icon.dataset.url,
  ]));
  assert.deepEqual(entries, [
    ['chat', '主私聊', '/chat'],
    ['lumi', 'Lumi 私聊', '/chatroom?view=lumi'],
    ['chatroom', '群聊', '/chatroom'],
    ['diary', '私人空间', '/rooms'],
  ]);
  const lumi = page.locator('#dock [data-app-id="lumi"] img');
  assert.match(await lumi.getAttribute('src'), /^\/public\/home-icons-v4\/lumi\.webp\?v=/);
  assert.ok(await lumi.evaluate(img => img.decode().then(() => img.naturalWidth > 0)));
  for (const id of ['memory', 'moments']) {
    assert.equal(await page.locator(`#appPages [data-app-id="${id}"]`).count(), 1);
  }
}

test('小荷包使用应用网格入口，电脑和手机继续同步收纳名单', async () => {
  const browser = await chromium.launch({ channel: 'chrome' });
  try {
    const context = await browser.newContext({ viewport: { width: 1280, height: 760 }, serviceWorkers: 'block' });
    const phone = await browser.newContext({ viewport: { width: 390, height: 760 }, isMobile: true, hasTouch: true, serviceWorkers: 'block' });
    let positions = { camera: 120, repair: 300 };
    let syncOnline = false;
    const writes = [];
    const hidden = new Map([['app-storage', true]]);
    const serveHome = async route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === '/api/home/hidden-apps' || pathname === '/api/home/hidden-apps/migrate') {
        if (!syncOnline) return route.fulfill({ status: 404, json: {} });
        if (route.request().method() === 'PUT') {
          const body = route.request().postDataJSON();
          hidden.set(body.app_id, body.hidden);
        } else if (route.request().method() === 'POST') {
          for (const id of route.request().postDataJSON().hidden) if (!hidden.has(id)) hidden.set(id, true);
        }
        return route.fulfill({ json: { hidden: [...hidden].filter(([, value]) => value).map(([id]) => id) } });
      }
      if (pathname === '/api/home/layout') {
        if (route.request().method() === 'PUT') {
          positions = route.request().postDataJSON().positions;
          writes.push(positions);
        }
        return route.fulfill({ json: { version: 2, positions } });
      }
      if (pathname === '/') return route.fulfill({ path: path.join(__dirname, 'static', 'home.html') });
      if (pathname.startsWith('/static/') || pathname.startsWith('/public/')) {
        const root = pathname.startsWith('/static/') ? __dirname : path.dirname(__dirname);
        const file = path.join(root, decodeURIComponent(pathname));
        if (fs.existsSync(file)) return route.fulfill({ path: file });
      }
      return route.fulfill({ json: {} });
    };
    await context.route('http://home.test/**', serveHome);
    await phone.route('http://home.test/**', serveHome);
    await context.addInitScript(() => {
      if (!localStorage.getItem('fixture_seeded')) {
        localStorage.setItem('fixture_seeded', '1');
        localStorage.setItem('aion_home_desktop_hidden_apps_v1', JSON.stringify(['album']));
      }
    });
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto('http://home.test/');
    const icon = id => page.locator(`#appPages [data-app-id="${id}"]`);
    const trigger = page.locator('#appPages').getByRole('button', { name: '小荷包', exact: true });
    const dialog = page.getByRole('dialog', { name: '图标收纳' });
    await page.locator('#appPages [data-app-id="camera"][data-cell="120"]').waitFor();
    await assertHomeDock(page);
    assert.equal(await page.locator('.home-quick-row button').getByText('收纳图标').count(), 0);
    await trigger.press('Enter');
    assert.equal(await dialog.getByRole('button', { name: '收起小荷包' }).count(), 0);
    await dialog.getByRole('button', { name: '收起监控摄像头' }).click();
    await dialog.getByRole('button', { name: '放回监控摄像头' }).waitFor();
    assert.match(await dialog.getByRole('status').textContent(), /已保存到这个浏览器/);
    await dialog.getByRole('button', { name: '放回监控摄像头' }).click();
    await dialog.getByRole('button', { name: '收起监控摄像头' }).waitFor();
    await dialog.getByRole('button', { name: '完成' }).click();
    syncOnline = true;
    await page.reload();
    await page.locator('#appPages [data-app-id="camera"][data-cell="120"]').waitFor();
    await page.waitForFunction(() => localStorage.getItem('aion_home_desktop_hidden_apps_v1') === null);
    assert.equal(hidden.get('album'), true);
    await trigger.click();
    await dialog.getByRole('button', { name: '放回相册' }).click();
    await icon('album').waitFor({ state: 'attached' });
    await dialog.getByRole('button', { name: '完成' }).click();
    assert.equal(await page.locator('.app-page').count(), 1);
    assert.equal(await page.locator('.page-dot').count(), 0);
    assert.equal(await page.locator('.app-slot.empty').count(), 0);
    const appCount = await page.locator('#appPages .app-icon').count();
    assert.ok(appCount > 32, '超过旧版宽屏单页容量的图标仍在同一页');
    assert.ok(await page.locator('#appPages').evaluate(el => el.scrollHeight <= el.clientHeight));

    await trigger.click();
    await dialog.getByRole('button', { name: '收起监控摄像头' }).click();
    await icon('camera').waitFor({ state: 'detached' });
    assert.equal(await dialog.getByRole('button', { name: '放回监控摄像头' }).count(), 1);
    await page.keyboard.press('Escape');
    assert.equal(await dialog.count(), 0);
    assert.equal((await trigger.textContent()).trim(), '小荷包');
    await page.reload();
    await trigger.waitFor();
    assert.equal(await icon('camera').count(), 0);

    const mobile = await phone.newPage();
    await mobile.goto('http://home.test/');
    await assertHomeDock(mobile);
    const mobileTrigger = mobile.getByRole('button', { name: '小荷包', exact: true });
    const storagePage = await mobileTrigger.evaluate(button => Number(button.closest('.app-page').dataset.visualIndex));
    assert.ok(storagePage > 0, '默认在网格末尾，不固定在手机第一页');
    await mobile.getByRole('button', { name: `第 ${storagePage + 1} 页`, exact: true }).tap();
    if (process.env.HOME_POUCH_PREVIEW) {
      await mobile.locator('#appPagesTrack').evaluate(el => Promise.all(el.getAnimations().map(animation => animation.finished)));
      await mobile.screenshot({ path: process.env.HOME_POUCH_PREVIEW });
    }
    await mobileTrigger.tap();
    const mobileDialog = mobile.getByRole('dialog', { name: '图标收纳' });
    assert.equal(await mobile.locator('#appPages [data-app-id="camera"]').count(), 0);
    assert.ok(await mobile.locator('.page-dot').count() > 1);
    if (process.env.HOME_MOBILE_PREVIEW) await mobile.screenshot({ path: process.env.HOME_MOBILE_PREVIEW });
    await mobileDialog.getByRole('button', { name: '放回监控摄像头' }).click();
    await mobile.locator('#appPages [data-app-id="camera"]').waitFor({ state: 'attached' });
    await mobileDialog.getByRole('button', { name: '完成' }).click();
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await icon('camera').waitFor({ state: 'attached' });
    assert.equal(writes.length, 0);

    await page.setViewportSize({ width: 900, height: 400 });
    await trigger.waitFor();
    assert.equal(await page.locator('.app-page').count(), 1);
    assert.ok(await page.locator('#appPages').evaluate(el => el.scrollHeight > el.clientHeight));
    await icon('hearttree').scrollIntoViewIfNeeded();
    assert.ok(await page.locator('#appPages').evaluate(el => el.scrollTop > 0));

    await page.setViewportSize({ width: 1280, height: 760 });
    assert.equal(await icon('camera').getAttribute('data-cell'), '120');
    assert.equal(await page.locator('#appPages .app-icon').count(), appCount);
    assert.equal(writes.length, 0);

    // 宽屏紧凑呈现，拖动仍交换原布局的位置，不挪动其他图标。
    const [source, target] = await page.evaluate(async () => {
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      return ['camera', 'repair'].map(id => document.querySelector(`#appPages [data-app-id="${id}"]`).getBoundingClientRect().toJSON());
    });
    await page.mouse.move(source.x + source.width / 2, source.y + 24);
    await page.mouse.down();
    await page.locator('.drag-ghost').waitFor();
    await page.mouse.move(target.x + target.width / 2, target.y + 24);
    const put = page.waitForResponse(res => res.request().method() === 'PUT' && res.url().endsWith('/api/home/layout'));
    await page.mouse.up();
    await put;
    assert.equal(positions.camera, 300);
    assert.equal(positions.repair, 120);

    if (process.env.HOME_PREVIEW_DIR) {
      await page.screenshot({ path: path.join(process.env.HOME_PREVIEW_DIR, '小家电脑版单页.png') });
    }
    await page.waitForFunction(() => Date.now() >= suppressClicksUntil);
    await trigger.click();
    await dialog.getByRole('button', { name: '收起监控摄像头' }).click();
    await dialog.getByRole('button', { name: '放回监控摄像头' }).waitFor();
    if (process.env.HOME_PREVIEW_DIR) {
      await page.screenshot({ path: path.join(process.env.HOME_PREVIEW_DIR, '小家图标收纳.png') });
    }
    await dialog.getByRole('button', { name: '监控摄像头', exact: true }).click();
    await page.waitForURL('http://home.test/camera');
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
});
