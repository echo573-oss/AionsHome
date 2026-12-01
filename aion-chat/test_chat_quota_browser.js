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

test('聊天页点仪表图标自动并行查询三项，一项慢或失败不挡住其他项', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'chrome' });
  try {
    for (const [routePath, width] of [['/chat', 1280], ['/chat', 360], ['/chatroom', 360],
      ['/chatroom?view=lumi', 360]]) {
      const mobile = width < 500;
      const page = await browser.newPage({ viewport: { width, height: 800 }, deviceScaleFactor: 1,
        hasTouch: mobile, isMobile: mobile });
      const requests = [];
      let forbidden = false;
      let releaseAgy;
      const agyWait = new Promise(resolve => { releaseAgy = resolve; });
      const kiro = snapshot('KIRO FREE', 93);
      Object.assign(kiro.groups[0].buckets[0], {
        window: '订阅额度', credits_remaining: 46.5, credits_limit: 50, reset_at: '2027-01-01',
      });
      kiro.groups[0].buckets.push({ window: '赠送额度', remaining: 80, credits_remaining: 80, credits_limit: 100 });
      const codex = snapshot('Codex', 91);
      codex.groups[0].buckets.push({ ...codex.groups[0].buckets[0], window: '每周', remaining: 81 });
      const agy = snapshot('Gemini', 52);
      for (const name of ['Claude', 'GPT', 'Gemini 其他模型']) {
        agy.groups.push(snapshot(name, 68).groups[0]);
      }
      await page.route('http://quota.test/**', async route => {
        const url = new URL(route.request().url());
        if (url.pathname.startsWith('/api/chat-quota')) {
          requests.push([route.request().method(), url.pathname]);
          if (forbidden) return route.fulfill({ status: 403, json: {} });
          if (url.pathname === '/api/chat-quota') {
            return route.fulfill({ json: { codex: snapshot('Codex', 84), agy } });
          }
          if (url.pathname.includes('/codex/')) return route.fulfill({ json: codex });
          if (url.pathname.includes('/kiro/')) return route.fulfill({ json: kiro });
          await agyWait;
          return route.fulfill({ json: { ...agy, error: '查询失败' } });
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
      const codexCard = panel.getByRole('region', { name: 'Codex' });
      const agyCard = panel.getByRole('region', { name: 'AGY' });
      const kiroCard = panel.getByRole('region', { name: 'Kiro' });
      await codexCard.getByText('91%').waitFor();
      await kiroCard.getByText('剩 46.5 / 50 积分').waitFor();
      await kiroCard.getByText('2027-01-01 恢复').waitFor();
      await agyCard.getByText('52%').waitFor();
      await agyCard.getByRole('status').getByText('正在查询…').waitFor();
      assert.deepEqual(requests[0], ['GET', '/api/chat-quota']);
      assert.deepEqual(requests.slice(1).map(item => item.join(' ')).sort(), [
        'POST /api/chat-quota/agy/refresh', 'POST /api/chat-quota/codex/refresh', 'POST /api/chat-quota/kiro/refresh',
      ]);
      assert.equal(await panel.getByRole('button', { name: '刷新' }).count(), 0);
      const panelBox = await panel.boundingBox();
      assert.ok(panelBox.x >= 0 && panelBox.x + panelBox.width <= width, '窄屏弹层不溢出');
      assert.ok(panelBox.width >= (mobile ? width - 20 : 650), `${routePath} @ ${width}px：面板实际宽 ${panelBox.width}px`);
      await panel.getByRole('button', { name: '关闭额度面板' }).click();
      await panel.waitFor({ state: 'hidden' });
      await button.click();
      await agyCard.getByRole('status').getByText('正在查询…').waitFor();
      assert.equal(requests.length, 4, '额度查询还在进行时重开，不重复请求');
      releaseAgy();
      await agyCard.getByRole('status').getByText('查询失败，仍显示上次结果。').waitFor();
      assert.equal(await agyCard.getByText('52%').count(), 1);
      assert.equal(await panel.locator('meter').count(), 8);
      const sizes = await panel.evaluate(el => ({ content: el.scrollHeight, visible: el.clientHeight }));
      assert.ok(sizes.content <= sizes.visible, `${routePath} @ ${width}px：三路八条额度不需要滚动 ${JSON.stringify(sizes)}`);
      if (!mobile) {
        await page.setViewportSize({ width, height: 360 });
        assert.ok(await panel.evaluate(el => el.scrollHeight > el.clientHeight && getComputedStyle(el).overflowY === 'auto'),
          '极矮窗口仍可滚动查看，不裁掉额度');
      }
      await panel.getByRole('button', { name: '关闭额度面板' }).click();
      await panel.waitFor({ state: 'hidden' });
      assert.equal(await button.evaluate(el => el === document.activeElement), true);
      if (mobile) {
        forbidden = true;
        await button.click();
        await panel.getByText('请从已授权的小家入口打开聊天页后再试。').waitFor();
        assert.equal(await agyCard.isVisible(), false);
        assert.equal(requests.length, 5, '远程被拒时只发出缓存请求，不启动查询');
      }
      await page.close();
    }
  } finally {
    await browser.close();
  }
});
