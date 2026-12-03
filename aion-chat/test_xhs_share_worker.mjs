import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtemp, rmdir } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from '../Connor-BrowserTool/node_modules/playwright/index.mjs';
import { allowResource, readVisibleNote, resolveNote, sharedUrl } from '../Connor-BrowserTool/src/xhs-share.mjs';

const note = 'https://www.xiaohongshu.com/explore/0123456789abcdef01234567?xsec_token=fake';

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
    assert.equal(Buffer.from(result.image, 'base64').subarray(0, 3).toString('hex'), 'ffd8ff');
    await page.locator('body').evaluate(body => body.insertAdjacentHTML('beforeend', '<div role="dialog">扫码登录</div>'));
    assert.deepEqual(await readVisibleNote(page), { status: 'login_required' });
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
