'use strict';

const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

test('设置页保留失效的 Lumi 默认模型，只有明确保存才更新全局配置', async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    for (const width of [1280, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 850 }, isMobile: width < 500, hasTouch: width < 500 });
      try {
        let current = 'AGY · 已下架';
        let failSave = true;
        const writes = [];
        await page.route('**/*', route => {
          const req = route.request();
          const url = new URL(req.url());
          if (url.host !== 'settings-fixture.test') return route.abort();
          if (url.pathname === '/settings') return route.fulfill({ path: path.join(__dirname, 'static', 'settings.html') });
          if (req.method() === 'PUT') writes.push([url.pathname, req.postDataJSON()]);
          if (url.pathname === '/api/chatroom/config') {
            if (req.method() === 'PUT') {
              if (failSave) return route.fulfill({ status: 503, json: { detail: '暂时不可用' } });
              current = req.postDataJSON().connor_model;
            }
            return route.fulfill({ json: { ok: true, connor_model: current, config: { connor_model: current } } });
          }
          if (url.pathname === '/api/models') return route.fulfill({ json: [
            { key: 'AGY · 新模型', provider: 'antigravity_cli' }, { key: 'Codex', provider: 'codex_cli' },
            { key: '已接好的 API', provider: 'custom_openai' },
            { key: 'AGY ACP · Gemini Carbon', provider: 'antigravity_acp' },
            { key: 'Vertex · 4 Argon', provider: 'vertex' },
          ] });
          if (url.pathname.startsWith('/api/')) return route.fulfill({ json: {} });
          if (url.pathname.startsWith('/static/')) return route.fulfill({ path: path.join(__dirname, url.pathname) }).catch(() => route.abort());
          return route.fulfill({ status: 404 });
        });
        await page.goto('http://settings-fixture.test/settings');
        const panel = page.locator('#lumiDefaultModelSettings');
        const select = panel.getByLabel('Lumi 全局默认模型');
        const save = panel.getByRole('button', { name: '保存模型' });
        await page.waitForFunction(() => document.querySelector('#lumiDefaultModel').value === 'AGY · 已下架');
        assert.equal(await save.isDisabled(), true);
        assert.match(await panel.innerText(), /当前模型不在可用列表/);
        assert.match(await panel.innerText(), /记忆星云下次整理时使用这里保存的模型/);
        await select.selectOption('Codex');
        assert.match(await panel.innerText(), /星云不支持这条线路/);
        await select.selectOption('已接好的 API');
        assert.doesNotMatch(await panel.innerText(), /星云不支持这条线路/);
        await select.selectOption('AGY ACP · Gemini Carbon');
        assert.doesNotMatch(await panel.innerText(), /星云不支持这条线路/);
        await select.selectOption('Vertex · 4 Argon');
        assert.doesNotMatch(await panel.innerText(), /星云不支持这条线路/);
        assert.deepEqual(writes, []);
        await save.click();
        await panel.getByText('未能确认保存结果，请刷新设置后核对。').waitFor();
        assert.equal(current, 'AGY · 已下架');
        failSave = false;
        await save.click();
        await panel.getByText('已保存为 Lumi 的全局默认模型。').waitFor();
        assert.deepEqual(writes, Array(2).fill(['/api/chatroom/config', { connor_model: 'Vertex · 4 Argon' }]));
        await page.reload();
        await page.waitForFunction(() => document.querySelector('#lumiDefaultModel').value === 'Vertex · 4 Argon');
        assert.equal(await save.isDisabled(), true);
      } finally {
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
});
