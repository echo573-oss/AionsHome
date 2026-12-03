import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtemp, readFile, rmdir } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { runInNewContext } from 'node:vm';
import { chromium } from '../Connor-BrowserTool/node_modules/playwright/index.mjs';
import { allowResource, readVisibleNote, resolveNote, sharedUrl } from '../Connor-BrowserTool/src/xhs-share.mjs';

const note = 'https://www.xiaohongshu.com/explore/0123456789abcdef01234567?xsec_token=fake';

test('已有小红书卡片时隐藏复制口令，保留用户的话和其他链接', async () => {
  const window = {};
  runInNewContext(await readFile(new URL('./static/xhs-share-card.js', import.meta.url), 'utf8'), {
    window, URL, document: { addEventListener() {} },
  });
  const share = 'https://xhslink.cn/o/synthetic-001';
  const card = { type: 'link_preview', xhs: true, url: share, title: '长文测试：从第二页说起' };
  const copied = `长文测试：从第二页说起 后面还有很多……\n${share} 来【小红书】逛逛这篇笔记吧～`;
  const displayText = window.XhsShareCard.displayText;
  assert.equal(displayText(copied, [card]), '');
  assert.equal(displayText(`我主要想看第二页。\n${copied}\n你觉得呢？`, [card]), '我主要想看第二页。\n\n你觉得呢？');
  assert.equal(displayText(`${share} 请对照 https://example.com`, [card]), '请对照 https://example.com');
  assert.equal(displayText(`看看这条 [原帖](${share})`, [card]), '看看这条');
  assert.equal(displayText(copied, []), copied);
});

test('分享短链只跟到指定笔记，不请求外部跳转', async () => {
  let calls = 0;
  const redirectTo = target => async (_, options) => {
    calls += 1;
    assert.equal(options.redirect, 'manual');
    return new Response(null, { status: 302, headers: { location: target } });
  };
  const short = 'https://xhslink.com/a/read-me';
  assert.equal((await resolveNote(short, redirectTo(note))).href, note);
  const mobile = 'https://xhslink.cn/o/shared-note';
  const mobileNote = note.replace('/explore/', '/discovery/item/') + '&xsec_source=app_share';
  assert.equal((await resolveNote(mobile, (url, options) =>
    redirectTo(url.hostname === 'xhslink.cn' ? 'https://xhslink.com/o/shared-note' : mobileNote)(url, options))).href, mobileNote);
  assert.equal(await resolveNote(short, redirectTo('https://outside.invalid/')), null);
  assert.equal(await resolveNote(mobile, redirectTo('https://xhslink.cn.invalid/o/shared-note')), null);
  assert.equal(calls, 5);
});

test('读取浏览器只访问当前笔记及小红书资源，不发互动请求', () => {
  const target = sharedUrl(note);
  const allow = (url, method = 'GET', main = false) => allowResource(url, method, main, target);
  assert.equal(allow(note, 'GET', true), true);
  assert.equal(allow('https://www.xiaohongshu.com/explore', 'GET', true), false);
  assert.equal(allow('https://example.xhscdn.com/img.jpg'), true);
  assert.equal(allow('https://example.xhscdn.com.invalid/img.jpg'), false);
  assert.equal(allow('https://www.xiaohongshu.com/api/sns/web/v1/feed', 'POST'), true);
  assert.equal(allow('https://www.xiaohongshu.com/api/sns/web/v1/comment/post', 'POST'), false);
  assert.equal(allow('http://localhost:8080/'), false);
});

test('从真实 Chrome 的离线页面提取正文及可见配图，不读侧栏', async () => {
  const browser = await chromium.launch({ channel: 'chrome' });
  try {
    const page = await browser.newPage();
    await page.setContent(`<aside>侧栏不应被读取</aside><div id="noteContainer">
      <div id="detail-title">测试标题</div><div id="detail-desc">测试正文</div>
      <div class="media-container"><div class="swiper-slide-active"><img width="120" height="120" src="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='120' height='120'%3E%3Crect width='120' height='120' fill='red'/%3E%3C/svg%3E"></div></div></div>`);
    const result = await readVisibleNote(page);
    assert.equal(result.status, 'ok');
    assert.equal(result.headline, '测试标题');
    assert.equal(result.body, '测试正文');
    assert.equal(Buffer.from(result.photos[0].data, 'base64').subarray(0, 3).toString('hex'), 'ffd8ff');
    await page.locator('body').evaluate(body => body.insertAdjacentHTML('beforeend', '<div role="dialog">扫码登录</div>'));
    assert.deepEqual(await readVisibleNote(page), { status: 'login_required' });
  } finally { await browser.close(); }
});

test('按顺序读取轮播图，加载失败的中间页不能让后续页消失', async () => {
  const browser = await chromium.launch({ channel: 'chrome' });
  try {
    const page = await browser.newPage();
    await page.setContent(`<div id="noteContainer"><div id="detail-desc">图文内容</div>
      <div class="media-container"><div id="slide" class="swiper-slide-active"></div>
      <button class="swiper-pagination-bullet" data-page="1">一</button><button class="swiper-pagination-bullet" data-page="2">二</button>
      <button class="swiper-pagination-bullet" data-page="3">三</button>
      <script>
        function show(num) {
          document.querySelectorAll('button').forEach(b => b.classList.toggle('swiper-pagination-bullet-active', Number(b.dataset.page) === num));
          const img = document.createElement('img'); img.width=120; img.height=120;
          img.src = num === 2 ? 'data:image/jpeg;base64,AA==' : 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="120" height="120"><rect width="120" height="120" fill="red"/></svg>');
          document.querySelector('#slide').replaceChildren(img);
        }
        document.querySelectorAll('button').forEach(b => b.onclick = () => show(Number(b.dataset.page))); show(1);
      </script></div></div>`);
    const result = await readVisibleNote(page);
    assert.equal(result.total, 3);
    assert.deepEqual(result.photos.map(photo => photo.page), [1, 3]);
  } finally { await browser.close(); }
});

test('电脑和手机视口都能从卡片查看图文并把追问带回输入框', async () => {
  const browser = await chromium.launch({ channel: 'chrome' });
  try {
    for (const width of [1080, 360]) {
      const page = await browser.newPage({ viewport: { width, height: 760 } });
      const prefix = 'http://localhost:8080';
      await page.route(`${prefix}/**`, route => {
        if (route.request().method() === 'POST') {
          assert.equal(route.request().postDataJSON().url, note);
          return route.fulfill({ json: { status: 'ok', headline: '真实标题', author: '示例作者', body: '原文正文', total: 2,
            photos: [{ page: 2, data: '/9j/AQ==' }] } });
        }
        return route.fulfill({ body: '<textarea id="input"></textarea><div id="bubble"></div>', contentType: 'text/html' });
      });
      await page.goto(`${prefix}/chat`);
      await page.addScriptTag({ content: await readFile(new URL('./static/xhs-share-card.js', import.meta.url), 'utf8') });
      await page.addStyleTag({ content: await readFile(new URL('./static/xhs-share-card.css', import.meta.url), 'utf8') });
      await page.evaluate(url => {
        document.querySelector('#bubble').innerHTML = window.XhsShareCard.render({ url, title: '卡片标题', photo_total: 2 });
      }, note);
      await page.getByRole('button', { name: /卡片标题/ }).click();
      await page.getByText('原文正文').waitFor();
      assert.equal(await page.getByRole('dialog').isVisible(), true);
      assert.equal(await page.getByText('已读 1 / 2 张 · 缺第 1 张').isVisible(), true);
      await page.getByRole('button', { name: '接着聊这篇' }).click();
      assert.match(await page.locator('#input').inputValue(), /接着聊这篇小红书/);
      await page.close();
    }
  } finally { await browser.close(); }
});

test('没有专用登录资料时不启动浏览器', async () => {
  const local = await mkdtemp(join(tmpdir(), 'xhs-share-test-'));
  try {
    const worker = fileURLToPath(new URL('../Connor-BrowserTool/src/xhs-share.mjs', import.meta.url));
    const run = spawnSync(process.execPath, [worker, 'read'], {
      input: note, encoding: 'utf8', env: { ...process.env, LOCALAPPDATA: local }, timeout: 8000,
    });
    assert.equal(run.status, 0, run.stderr);
    assert.deepEqual(JSON.parse(run.stdout), { status: 'login_required' });
  } finally { await rmdir(local); }
});
