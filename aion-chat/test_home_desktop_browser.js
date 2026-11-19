const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

test('电脑版单页收纳可恢复，旧布局和手机分页不被收纳改写', async () => {
  const browser = await chromium.launch({ channel: 'chrome' });
  try {
    const context = await browser.newContext({ viewport: { width: 1280, height: 760 }, serviceWorkers: 'block' });
    let positions = { camera: 120, repair: 300 };
    const writes = [];
    await context.route('http://home.test/**', async route => {
      const { pathname } = new URL(route.request().url());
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
    });
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto('http://home.test/');
    const icon = id => page.locator(`#appPages [data-app-id="${id}"]`);
    await page.locator('#appPages [data-app-id="camera"][data-cell="120"]').waitFor();
    assert.equal(await page.locator('.app-page').count(), 1);
    assert.equal(await page.locator('.page-dot').count(), 0);
    assert.equal(await page.locator('.app-slot.empty').count(), 0);
    const appCount = await page.locator('#appPages .app-icon').count();
    assert.ok(appCount > 32, '超过旧版宽屏单页容量的图标仍在同一页');
    assert.ok(await page.locator('#appPages').evaluate(el => el.scrollHeight <= el.clientHeight));

    const trigger = page.getByRole('button', { name: /^收纳图标/ });
    const dialog = page.getByRole('dialog', { name: '图标收纳' });
    await trigger.click();
    await dialog.getByRole('button', { name: '收起监控摄像头' }).click();
    assert.equal(await icon('camera').count(), 0);
    assert.equal(await dialog.getByRole('button', { name: '放回监控摄像头' }).count(), 1);
    await page.keyboard.press('Escape');
    assert.equal(await dialog.count(), 0);
    assert.equal(await trigger.textContent(), '收纳图标 · 1');
    await page.reload();
    await trigger.waitFor();
    assert.equal(await icon('camera').count(), 0);

    await page.setViewportSize({ width: 390, height: 760 });
    await trigger.waitFor({ state: 'hidden' });
    assert.equal(await icon('camera').count(), 1);
    assert.ok(await page.locator('.page-dot').count() > 1);
    assert.equal(writes.length, 0);

    await page.setViewportSize({ width: 900, height: 400 });
    await trigger.waitFor();
    assert.equal(await page.locator('.app-page').count(), 1);
    assert.ok(await page.locator('#appPages').evaluate(el => el.scrollHeight > el.clientHeight));
    await icon('hearttree').scrollIntoViewIfNeeded();
    assert.ok(await page.locator('#appPages').evaluate(el => el.scrollTop > 0));

    await page.setViewportSize({ width: 1280, height: 760 });
    await trigger.click();
    await dialog.getByRole('button', { name: '放回监控摄像头' }).click();
    await dialog.getByRole('button', { name: '完成' }).click();
    assert.equal(await icon('camera').getAttribute('data-cell'), '120');
    assert.equal(await page.locator('#appPages .app-icon').count(), appCount);
    assert.equal(writes.length, 0);

    // 宽屏紧凑呈现，拖动仍交换原布局的位置，不挪动其他图标。
    const source = await icon('camera').boundingBox();
    const target = await icon('repair').boundingBox();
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
    await trigger.click();
    await dialog.getByRole('button', { name: '收起监控摄像头' }).click();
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
