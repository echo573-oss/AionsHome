const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

const origin = 'http://chat-image-download.test';
const originalUrl = '/uploads/original.png';
const original = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a2ioAAAAASUVORK5CYII=', 'base64');

async function setup(t, entry, mobile = false) {
  const browser = await chromium.launch({ headless: true, channel: 'chrome' });
  t.after(() => browser.close());
  const page = await browser.newPage({
    viewport: mobile ? { width: 390, height: 780 } : { width: 1100, height: 780 },
    hasTouch: mobile,
    isMobile: mobile,
    serviceWorkers: 'block',
  });
  await page.routeWebSocket('**/*', () => {});
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) return route.abort();
    if (['/chat', '/chatroom'].includes(url.pathname)) {
      return route.fulfill({ path: path.join(__dirname, 'static', url.pathname.slice(1) + '.html') });
    }
    if (url.pathname.startsWith('/static/')) {
      const file = path.join(__dirname, url.pathname);
      return fs.existsSync(file) && fs.statSync(file).isFile() ? route.fulfill({ path: file }) : route.abort();
    }
    if (url.pathname === originalUrl) {
      return route.fulfill({ contentType: 'image/png', body: original });
    }
    if (url.pathname === '/api/chat-media/thumbnail') {
      return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"/>' });
    }
    if (url.pathname.startsWith('/api/')) return route.fulfill({ json: {} });
    return route.fulfill({ status: 404 });
  });
  await page.goto(origin + entry, { waitUntil: 'domcontentloaded' });
  return page;
}

async function addImage(frame, url = originalUrl) {
  await frame.evaluate(url => {
    document.getElementById('sample-message')?.remove();
    const message = document.createElement('div');
    message.id = 'sample-message';
    message.style.cssText = 'position:fixed;top:90px;left:20px;z-index:999';
    message.innerHTML = renderAttachments([url]);
    document.body.append(message);
  }, url);
  return frame.locator('#sample-message img');
}

async function expectDownload(page, button) {
  const [download] = await Promise.all([page.waitForEvent('download', { timeout: 4000 }), button.click()]);
  assert.equal(download.suggestedFilename(), 'original.png');
  assert.deepEqual(fs.readFileSync(await download.path()), original);
}

test('桌面聊天室：小家内右键保存会下载原图，保留 iframe 限制', async t => {
  const page = await setup(t, '/chat');
  await page.evaluate(() => openSubPage('/chatroom?view=lumi'));
  const frame = page.frame({ url: /\/chatroom\?view=lumi$/ })
    || await page.waitForEvent('framenavigated', { predicate: frame => frame.url().endsWith('/chatroom?view=lumi') });
  await frame.waitForLoadState('domcontentloaded');
  const image = await addImage(frame);
  assert.match(await image.getAttribute('src'), /thumbnail/);
  assert.doesNotMatch(await (await frame.frameElement()).getAttribute('sandbox'), /allow-downloads/);
  await image.click({ button: 'right' });
  await expectDownload(page, frame.locator('.image-save-menu').getByRole('button', { name: '保存图片' }));
  await image.click();
  await expectDownload(page, frame.locator('.aion-image-viewer').getByRole('button', { name: '保存图片' }));
  await frame.getByRole('button', { name: '关闭大图' }).click();
  const missingImage = await addImage(frame, '/uploads/missing.png');
  await missingImage.click({ button: 'right' });
  await frame.locator('.image-save-menu').getByRole('button', { name: '保存图片' }).click();
  await frame.getByText('保存图片失败，请重试', { exact: true }).waitFor();
});

test('桌面私聊：从查看大图下载原图', async t => {
  const page = await setup(t, '/chat?conv=fixture');
  const image = await addImage(page.mainFrame());
  await image.click();
  await expectDownload(page, page.locator('.aion-image-viewer').getByRole('button', { name: '保存图片' }));
});

test('手机聊天室：从小家进入的大图保存仍使用原生相册', async t => {
  const page = await setup(t, '/chat?page=/chatroom', true);
  await page.evaluate(() => {
    window.AionImageSaver = { save: (base64, filename) => { window.savedImage = { base64, filename }; } };
  });
  const frame = page.frame({ url: origin + '/chatroom' })
    || await page.waitForEvent('framenavigated', { predicate: frame => frame.url() === origin + '/chatroom' });
  await frame.waitForLoadState('domcontentloaded');
  const image = await addImage(frame);
  await image.tap();
  await frame.locator('.aion-image-viewer').getByRole('button', { name: '保存图片' }).tap();
  await page.waitForFunction(() => window.savedImage);
  assert.deepEqual(await page.evaluate(() => window.savedImage), {
    base64: original.toString('base64'), filename: 'original.png',
  });
});
