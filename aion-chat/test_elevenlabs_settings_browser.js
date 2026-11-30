'use strict';

const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

test('ElevenLabs 设置在桌面和手机分别保存两种模型，旧 v3 不会自动更换', async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    for (const width of [1280, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 850 }, isMobile: width < 500, hasTouch: width < 500 });
      try {
        let settings = { elevenlabs_tts_model: 'eleven_v3', elevenlabs_expressive_model: 'eleven_v3' };
        await page.route('**/*', route => {
          const req = route.request();
          const url = new URL(req.url());
          if (url.host !== 'settings-fixture.test') return route.abort();
          if (url.pathname === '/settings') return route.fulfill({ path: path.join(__dirname, 'static', 'settings.html') });
          if (url.pathname === '/api/settings') {
            if (req.method() === 'PUT') settings = { ...settings, ...req.postDataJSON() };
            return route.fulfill({ json: settings });
          }
          if (url.pathname === '/api/tts/elevenlabs-voices') return route.fulfill({ json: { voices: [] } });
          if (url.pathname.startsWith('/api/')) return route.fulfill({ json: {} });
          if (url.pathname.startsWith('/static/')) {
            return route.fulfill({ path: path.join(__dirname, url.pathname) }).catch(() => route.abort());
          }
          return route.fulfill({ status: 404 });
        });
        await page.goto('http://settings-fixture.test/settings');
        await page.getByText('ElevenLabs 语音', { exact: false }).first().click();
        const ordinary = page.getByLabel('普通朗读模型');
        const expressive = page.getByLabel('主动语音模型');
        await page.waitForFunction(() => document.querySelector('#elevenModel').value === 'eleven_v3');
        assert.equal(await expressive.inputValue(), 'eleven_v3');
        await ordinary.selectOption('eleven_v4_turbo');
        await page.getByRole('button', { name: '保存 ElevenLabs 配置并加载音色' }).click();
        await page.waitForFunction(() => document.querySelector('#elevenStatus').textContent.includes('已加载'));
        assert.equal(settings.elevenlabs_tts_model, 'eleven_v4_turbo');
        assert.equal(settings.elevenlabs_expressive_model, 'eleven_v3');
        await expressive.selectOption('eleven_v4');
        await page.getByRole('button', { name: '保存 ElevenLabs 配置并加载音色' }).click();
        await page.waitForFunction(() => document.querySelector('#elevenStatus').textContent.includes('已加载'));
        assert.equal(settings.elevenlabs_tts_model, 'eleven_v4_turbo');
        assert.equal(settings.elevenlabs_expressive_model, 'eleven_v4');
        await page.reload();
        await page.waitForFunction(() => document.querySelector('#elevenModel').value === 'eleven_v4_turbo');
        assert.equal(await expressive.inputValue(), 'eleven_v4');
        assert.equal(await page.locator('#elevenModel option[value="eleven_v3"], #elevenExpressiveModel option[value="eleven_v3"]').count(), 0);
      } finally {
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
});
