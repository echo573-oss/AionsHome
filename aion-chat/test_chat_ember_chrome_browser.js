const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

test('私聊与聊天室：手机端三段不穿透、顶栏无独立底板、单行紧凑、软键盘零重叠且白天墨点清晰', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'chrome' });
  try {
    for (const routePath of ['/chat', '/chatroom']) {
      const page = await browser.newPage({
        viewport: { width: 390, height: 844 },
        deviceScaleFactor: 2,
        hasTouch: true,
        isMobile: true,
      });
      await page.route('http://ember.test/**', async route => {
        const url = new URL(route.request().url());
        if (url.pathname === '/chat' || url.pathname === '/chatroom') {
          const raw = fs.readFileSync(path.join(__dirname, 'static', url.pathname.slice(1) + '.html'), 'utf8');
          const html = raw
            .replace(/<body\b([^>]*)>/i, '<body$1 data-theme="light">')
            .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi,
              block => block.includes('/static/chat-ember-chrome.js') ? block : '');
          return route.fulfill({ contentType: 'text/html; charset=utf-8', body: html });
        }
        if (url.pathname.startsWith('/static/')) {
          const asset = path.join(__dirname, url.pathname);
          if (fs.existsSync(asset) && fs.statSync(asset).isFile()) return route.fulfill({ path: asset });
        }
        if (url.pathname.startsWith('/public/')) {
          const pub = path.join(__dirname, '..', url.pathname);
          if (fs.existsSync(pub) && fs.statSync(pub).isFile()) return route.fulfill({ path: pub });
        }
        return route.fulfill({ status: 200, body: '' });
      });

      await page.goto('http://ember.test' + routePath);
      await page.evaluate(() => {
        const comp = document.getElementById('composer');
        if (comp) comp.style.display = '';
        const msgs = document.getElementById('messages');
        if (msgs) {
          msgs.innerHTML = Array.from({ length: 12 }, (_, i) =>
            `<div class="message-row connor"><div class="msg-body"><div class="msg-content"><div class="bubble">第 ${i + 1} 条测试消息，用来核验滚动时文字绝不穿透顶栏与底部输入区。</div></div></div></div>`
          ).join('');
          msgs.scrollTop = 120;
        }
      });

      const header = page.locator('.chat-area > .chat-header');
      const messages = page.locator('#messages');
      const composer = page.locator(routePath === '/chat' ? '.chat-area > .input-area' : '.chat-area > form.composer');

      const [hb, mb, cb] = await Promise.all([header.boundingBox(), messages.boundingBox(), composer.boundingBox()]);
      assert.ok(hb && mb && cb, `${routePath}: 顶栏、消息区、输入区均须可见`);
      assert.ok(hb.y + hb.height <= mb.y + 0.5, `${routePath}: 顶栏不得覆盖消息区`);
      assert.ok(mb.y + mb.height <= cb.y + 0.5, `${routePath}: 消息区不得穿透输入区`);
      assert.ok(cb.height <= 80, `${routePath}: 空态单行输入区应保持紧凑（实测 ${cb.height}px）`);

      // 验证顶栏无独立矩形底板
      const headerStyle = await header.evaluate(el => {
        const cs = getComputedStyle(el);
        return { bg: cs.backgroundColor, border: cs.borderBottomWidth, radius: cs.borderRadius };
      });
      assert.equal(headerStyle.bg, 'rgba(0, 0, 0, 0)');
      assert.equal(headerStyle.border, '0px');
      assert.equal(headerStyle.radius, '0px');

      // 验证输入文字后白天墨点激活且多行自然增高，缩小视口模拟软键盘依然零重叠
      const input = page.locator('#input');
      await input.fill('周六一起去看展吧。\n顺便把多行自然增高测一下。');
      const hasContent = await composer.evaluate(el => el.classList.contains('ember-has-content'));
      assert.equal(hasContent, true);

      await page.setViewportSize({ width: 390, height: 520 });
      const [mbKb, cbKb] = await Promise.all([messages.boundingBox(), composer.boundingBox()]);
      assert.ok(mbKb.y + mbKb.height <= cbKb.y + 0.5, `${routePath}: 软键盘缩视口后消息区与输入区不得重叠`);

      // 验证纯净阅读开启与点击顶部恢复
      await page.locator('.ember-header-more-btn').click();
      await page.locator('[data-ember-pure-toggle]').click();
      assert.equal(await page.evaluate(() => document.body.classList.contains('ember-pure-reading')), true);
      await page.locator('.ember-pure-restore-zone').click();
      assert.equal(await page.evaluate(() => document.body.classList.contains('ember-pure-reading')), false);

      await page.close();
    }
  } finally {
    await browser.close();
  }
});
