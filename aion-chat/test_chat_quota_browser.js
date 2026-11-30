const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

const snapshot = (name, remaining, error = null) => ({
  groups: [{ name, buckets: [{ window: '5 小时', remaining, reset_at: '2026-11-30T16:00:00Z' }] }],
  updated_at: '2026-11-30T12:00:00Z',
  error,
});

test('真实聊天页共用仪表图标和弹层，打开不发起 CLI 查询', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'chrome' });
  try {
    for (const [routePath, width] of [['/chat', 1280], ['/chat', 360], ['/chatroom', 360],
      ['/chatroom?view=lumi', 360]]) {
      const mobile = width < 500;
      const page = await browser.newPage({ viewport: { width, height: 800 }, deviceScaleFactor: 1,
        hasTouch: mobile, isMobile: mobile });
      const requests = [];
      let forbidden = false;
      await page.route('http://quota.test/**', async route => {
        const url = new URL(route.request().url());
        if (url.pathname.startsWith('/api/chat-quota')) {
          requests.push([route.request().method(), url.pathname]);
          if (forbidden) return route.fulfill({ status: 403, json: {} });
          if (url.pathname === '/api/chat-quota') {
            return route.fulfill({ json: { codex: snapshot('Codex', 84), agy: snapshot('Gemini', 52) } });
          }
          return route.fulfill({ json: snapshot('Gemini', 52, '查询失败') });
        }
        if (url.pathname === '/chat' || url.pathname === '/chatroom') {
          const raw = fs.readFileSync(path.join(__dirname, 'static', url.pathname.slice(1) + '.html'), 'utf8');
          // 读实际页面和样式，只隔离与额度无关的聊天初始化与私有接口。
          const html = raw.replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi,
            block => block.includes('/static/chat-quota.js') ? block : '');
          return route.fulfill({ contentType: 'text/html; charset=utf-8', body: html });
        }
        if (url.pathname.startsWith('/static/')) {
          const asset = path.join(__dirname, url.pathname);
          if (fs.existsSync(asset) && fs.statSync(asset).isFile()) return route.fulfill({ path: asset });
        }
        return route.fulfill({ status: 404, body: '' });
      });
      await page.goto('http://quota.test' + routePath);
      const button = page.getByRole('button', { name: '查看账号额度' });
      await button.locator('svg').waitFor();
      assert.equal(await button.textContent(), '');
      assert.equal(requests.length, 0, '进聊天页不查额度，也不读缓存');
      const iconBox = await button.boundingBox();
      assert.ok(iconBox.x + iconBox.width <= width, '窄屏图标在视口内');
      const gear = page.locator('.chat-header :is(.config-btn, .room-settings-btn)');
      const gearBox = await gear.boundingBox();
      assert.ok(gearBox && Math.abs(iconBox.x - gearBox.x) < 70, '图标紧邻齿轮');
      await button.click();
      const panel = page.getByRole('dialog', { name: '账号额度' });
      await panel.getByText('84%').waitFor();
      assert.deepEqual(requests, [['GET', '/api/chat-quota']]);
      const panelBox = await panel.boundingBox();
      assert.ok(panelBox.x >= 0 && panelBox.x + panelBox.width <= width, '窄屏弹层不溢出');
      await panel.getByRole('button', { name: 'AGY' }).click();
      await panel.getByText('52%').waitFor();
      await panel.getByRole('button', { name: '刷新' }).click();
      await panel.getByRole('status').getByText('查询失败，仍显示上次结果。').waitFor();
      assert.equal(await panel.getByText('52%').count(), 1);
      assert.deepEqual(requests.at(-1), ['POST', '/api/chat-quota/agy/refresh']);
      await panel.getByRole('button', { name: '关闭额度面板' }).click();
      await panel.waitFor({ state: 'hidden' });
      assert.equal(await button.evaluate(el => el === document.activeElement), true);
      if (mobile) {
        forbidden = true;
        await button.click();
        await panel.getByText('仅可在运行小家的电脑上通过 localhost:8080 查看。').waitFor();
        assert.equal(await panel.getByRole('button', { name: '刷新' }).isDisabled(), true);
        assert.equal(await panel.locator('meter').count(), 0);
      }
      await page.close();
    }
  } finally {
    await browser.close();
  }
});
