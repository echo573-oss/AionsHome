'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

const STATIC = path.join(__dirname, 'static');
const read = name => fs.readFileSync(path.join(STATIC, name), 'utf8');

test('墨迹接真实未读：正式页挂模块，样张页共用同一份墨痕样式', () => {
  const html = read('journal.html');
  assert.match(html, /\/static\/journal-ink-mark\.css\?v=/);
  assert.match(html, /\/static\/journal-ink-mark\.js\?v=/);

  const js = read('journal.js');
  assert.match(js, /JournalInkMark\.mount\(paper, plan\)/, '纸面铺好后要挂墨迹层');
  assert.match(js, /JournalInkMark\.sync\(unread, HOTSPOT_UNREAD\)/, '未读变化要同步给墨迹');
  assert.doesNotMatch(js, /badge-dot/, '未读不加红点');

  const mark = read('journal-ink-mark.js');
  assert.doesNotMatch(mark, /fetch\(|XMLHttpRequest|\/api\//, '墨迹模块自己不发请求，未读只由 journal.js 喂进来');

  const sample = read('journal-ink-sample.html');
  assert.match(sample, /journal-ink-mark\.css\?v=/, '样张页复用同一份墨痕样式');
  assert.match(read('journal-ink.css'), /\.inkpanel/, '样张控制条样式留在样张自己的文件里');
});

test('四枚书签按真实未读洇出墨痕，已读淡去，不重复堆叠', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'chrome' });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 780 }, hasTouch: true, isMobile: true });
    const json = body => ({ contentType: 'application/json', body: JSON.stringify(body) });
    const typeOf = name => name.endsWith('.js') ? 'text/javascript'
      : name.endsWith('.css') ? 'text/css'
      : name.endsWith('.json') ? 'application/json'
      : name.endsWith('.svg') ? 'image/svg+xml'
      : name.endsWith('.png') ? 'image/png'
      : name.endsWith('.webp') ? 'image/webp'
      : name.endsWith('.jpg') ? 'image/jpeg' : 'text/html';

    let momentsUnread = false;
    let latest = [];
    await page.route('http://ink.test/**', async route => {
      const url = new URL(route.request().url());
      const p = decodeURIComponent(url.pathname);
      if (p === '/api/moments/unread') return route.fulfill(json({ has_unread: momentsUnread }));
      if (p === '/api/rooms/unread') return route.fulfill(json({ has_unread: false }));
      if (p === '/api/memory-library/mailbox/unread') return route.fulfill(json({ count: 0 }));
      if (p === '/api/message-notifications/latest') return route.fulfill(json({ as_of: 1000, latest }));
      if (p === '/api/themes/active') return route.fulfill(json({ id: 'default-starlight', backgrounds: {}, avatars: {}, icons: {} }));
      if (p.startsWith('/api/')) return route.fulfill(json({}));
      if (p.startsWith('/static/') || p.startsWith('/public/')) {
        const base = p.startsWith('/static/') ? STATIC : path.join(__dirname, '..', 'public');
        const file = path.join(base, p.replace(/^\/(static|public)\//, ''));
        if (fs.existsSync(file) && fs.statSync(file).isFile()) return route.fulfill({ path: file, contentType: typeOf(file) });
      }
      return route.fulfill({ status: 404, body: '' });
    });

    const refresh = () => page.evaluate(() => window.dispatchEvent(new Event('focus')));
    const inks = () => page.evaluate(() => [...document.querySelectorAll('.inks .ink')].map(el => ({
      tab: el.dataset.tab,
      state: el.dataset.state,
      lobes: el.querySelectorAll('i').length,
      x: el.getBoundingClientRect().left,
      y: el.getBoundingClientRect().top,
    })));

    await page.goto('http://ink.test/static/journal.html');
    await page.locator('.hot').first().waitFor();
    await page.locator('.inks').waitFor();
    assert.equal((await inks()).length, 0, '没有未读时不留墨痕');

    // 岚（私聊）来未读：只出一枚，反复刷新也不堆叠、不重播。
    latest = [{ kind: 'chat', scope_id: 'c1', id: 'm1', created_at: 2000 }];
    await refresh();
    await page.locator('.ink[data-tab="lan"]').waitFor({ state: 'attached' });
    assert.deepEqual((await inks()).map(i => i.tab), ['lan']);
    await refresh();
    await refresh();
    assert.equal((await inks()).length, 1, '已读状态不重复堆叠');
    assert.equal((await inks())[0].lobes, 10);

    // 四枚书签同时有未读：墨痕落在右侧书签列，尺寸跟着纸面走。
    latest = [
      { kind: 'chat', scope_id: 'c1', id: 'm1', created_at: 2000 },
      { kind: 'lumi', scope_id: 'r1', id: 'm2', created_at: 2000 },
      { kind: 'chatroom', scope_id: 'r2', id: 'm3', created_at: 2000 },
    ];
    momentsUnread = true;
    await refresh();
    await page.waitForFunction(() => document.querySelectorAll('.inks .ink').length === 4);
    assert.deepEqual((await inks()).map(i => i.tab).sort(), ['circulate', 'lan', 'lumi', 'us']);

    const geometry = await page.evaluate(() => {
      const paper = document.querySelector('.paper').getBoundingClientRect();
      const layer = document.querySelector('.inks');
      return {
        paperWidth: paper.width,
        paperLeft: paper.left,
        paperTop: paper.top,
        pointerEvents: getComputedStyle(layer).pointerEvents,
        unit: getComputedStyle(document.querySelector('.ink')).fontSize,
        marks: [...document.querySelectorAll('.inks .ink')].map(el => {
          const r = el.getBoundingClientRect();
          return { tab: el.dataset.tab, cx: r.left - paper.left, cy: r.top - paper.top };
        }),
      };
    });
    assert.equal(geometry.pointerEvents, 'none', '墨痕层不拦点击');
    assert.ok(Math.abs(parseFloat(geometry.unit) - geometry.paperWidth / 852) < 0.05, '墨痕尺寸按母图比例换算');
    for (const m of geometry.marks) {
      assert.ok(m.cx > geometry.paperWidth * 0.8, `${m.tab} 墨痕应在右侧书签列`);
      assert.ok(m.cy > 0 && m.cy < 900, `${m.tab} 墨痕落在书签上`);
    }

    // 全部已读：墨痕淡去后移除。
    latest = [];
    momentsUnread = false;
    await refresh();
    await page.waitForFunction(() => document.querySelectorAll('.inks .ink').length === 0, null, { timeout: 5000 });
    assert.equal(await page.locator('.badge-dot').count(), 0, '未读不画红点');
  } finally {
    await browser.close();
  }
});

test('样张页改用共用样式后仍能手动洇出墨痕', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'chrome' });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 780 } });
    await page.route('http://ink.test/**', async route => {
      const url = new URL(route.request().url());
      const p = decodeURIComponent(url.pathname);
      if (p.startsWith('/static/') || p.startsWith('/public/')) {
        const base = p.startsWith('/static/') ? STATIC : path.join(__dirname, '..', 'public');
        const file = path.join(base, p.replace(/^\/(static|public)\//, ''));
        if (fs.existsSync(file) && fs.statSync(file).isFile()) {
          const type = file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css'
            : file.endsWith('.json') ? 'application/json' : file.endsWith('.png') ? 'image/png' : 'text/html';
          return route.fulfill({ path: file, contentType: type });
        }
      }
      return route.fulfill({ status: 404, body: '' });
    });

    await page.goto('http://ink.test/static/journal-ink-sample.html');
    await page.locator('.inks').waitFor();
    await page.locator('button[data-act="arrive"][data-tab="lan"]').click();
    await page.locator('.ink[data-tab="lan"]').waitFor({ state: 'attached' });
    const lobe = page.locator('.ink[data-tab="lan"] i').first();
    assert.equal(await lobe.count(), 1);
    assert.match(await lobe.evaluate(el => getComputedStyle(el).backgroundImage), /radial-gradient/, '共用样式已生效');
    await page.locator('button[data-act="read-all"]').click();
    await page.waitForFunction(() => document.querySelectorAll('.inks .ink').length === 0, null, { timeout: 5000 });
  } finally {
    await browser.close();
  }
});
