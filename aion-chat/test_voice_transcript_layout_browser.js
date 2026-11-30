'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

const assets = path.join(__dirname, 'static');

function renderSource(surface) {
  const js = fs.readFileSync(path.join(assets, `${surface}.js`), 'utf8');
  const start = js.indexOf('function renderAttachments(');
  const end = js.indexOf(surface === 'chat' ? 'function renderPreview(' : 'async function handleChatroomFileSelect(', start);
  assert.ok(start >= 0 && end > start);
  return js.slice(start, end);
}

test('桌面和手机聊天中，转写在播放气泡下方，点气泡仍能播放', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'chrome' });
  try {
    for (const surface of ['chat', 'chatroom']) {
      for (const width of [1280, 360]) {
        const mobile = width < 500;
        const page = await browser.newPage({ viewport: { width, height: 800 }, hasTouch: mobile, isMobile: mobile });
        try {
          await page.route('**/*', route => {
            const url = new URL(route.request().url());
            if (url.host !== 'voice-layout.test') return route.abort();
            if (url.pathname === `/${surface}`) {
              const html = fs.readFileSync(path.join(assets, `${surface}.html`), 'utf8')
                .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, '');
              return route.fulfill({ body: html, contentType: 'text/html; charset=utf-8' });
            }
            if (url.pathname.startsWith('/static/')) {
              const asset = path.join(__dirname, url.pathname);
              if (fs.existsSync(asset) && fs.statSync(asset).isFile()) return route.fulfill({ path: asset });
            }
            return route.fulfill({ status: 404, body: '' });
          });
          await page.goto(`http://voice-layout.test/${surface}`);
          await page.addScriptTag({ content: renderSource(surface) });
          await page.evaluate(({ room }) => {
            window.esc = window.escHtml = val => String(val);
            window.worldBook = {};
            window.played = null;
            window.playVoiceMsg = window.crPlayVoice = (element, url) => { window.played = url; };
            const message = document.createElement('div');
            message.className = room ? 'message-row user' : 'msg-row user';
            const content = document.createElement('div');
            content.className = 'msg-content';
            content.innerHTML = renderAttachments([{
              type: 'voice', url: '/uploads/fixture.wav', duration: 8,
              transcript: '来听听我敲了几下桌子哈哈。这是一段稍长的转写，用来看窄屏是否能自然换行。',
            }]);
            message.appendChild(content);
            document.querySelector('#messages').replaceChildren(message);
          }, { room: surface === 'chatroom' });

          const bubble = page.locator('#messages .voice-bubble');
          const transcript = page.locator('#messages :is(.voice-transcript, .vb-transcript)');
          const a = await bubble.boundingBox();
          const b = await transcript.boundingBox();
          assert.ok(a && b, `${surface} / ${width}: 气泡和转写可见`);
          assert.ok(b.y >= a.y + a.height, `${surface} / ${width}: 转写应在气泡下方`);
          assert.ok(b.x >= 0 && b.x + b.width <= width, `${surface} / ${width}: 转写不超出视口`);
          await bubble.click();
          assert.equal(await page.evaluate(() => window.played), '/uploads/fixture.wav');
        } finally {
          await page.close();
        }
      }
    }
  } finally {
    await browser.close();
  }
});
