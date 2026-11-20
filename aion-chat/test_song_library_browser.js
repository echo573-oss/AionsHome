const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

function testAudio() {
  const samples = 8000 * 5;
  const data = Buffer.alloc(44 + samples * 2);
  data.write('RIFF', 0);
  data.writeUInt32LE(data.length - 8, 4);
  data.write('WAVEfmt ', 8);
  data.writeUInt32LE(16, 16);
  data.writeUInt16LE(1, 20);
  data.writeUInt16LE(1, 22);
  data.writeUInt32LE(8000, 24);
  data.writeUInt32LE(16000, 28);
  data.writeUInt16LE(2, 32);
  data.writeUInt16LE(16, 34);
  data.write('data', 36);
  data.writeUInt32LE(samples * 2, 40);
  return data;
}

const authors = { aion: '岚', connor: 'Lumi' };
const songs = ['雨停之前', '留一盏灯'].map((title, i) => ({
  id: 'song_gen_demo' + i + '.wav', title, author: i ? 'connor' : 'aion', source: i ? 'group' : 'private',
  created_at: Date.UTC(2026, 10, 20 - i, 12) / 1000,
  lyrics: i ? '' : '[主歌]\n晚风轻轻穿过屋檐\n路灯把影子留在窗边\n\n[副歌]\n再留一盏灯，等夜色慢慢走远',
  audio_url: '/songs/song_gen_demo' + i + '.wav',
  download_url: '/api/song-library/song_gen_demo' + i + '.wav/download',
  download_name: title + '.wav',
}));

async function mockSite(context, response = () => ({ json: { songs, authors } })) {
  const audio = testAudio();
  await context.route('http://home.test/**', async route => {
    const { pathname } = new URL(route.request().url());
    if (pathname === '/song-library') return route.fulfill({ path: path.join(__dirname, 'static/song-library.html') });
    if (pathname === '/api/song-library') return route.fulfill(response());
    if (pathname.endsWith('/download')) {
      const song = songs.find(item => item.download_url === pathname);
      return route.fulfill({
        body: audio, contentType: 'audio/wav',
        headers: { 'content-disposition': "attachment; filename*=UTF-8''" + encodeURIComponent(song.download_name) },
      });
    }
    if (pathname.startsWith('/songs/')) return route.fulfill({ body: audio, contentType: 'audio/wav' });
    if (pathname.startsWith('/static/') || pathname.startsWith('/public/')) {
      const root = pathname.startsWith('/static/') ? __dirname : path.dirname(__dirname);
      const file = path.join(root, pathname);
      if (fs.existsSync(file)) return route.fulfill({ path: file });
    }
    return route.fulfill({ json: {} });
  });
}

test('拾音集播放、切歌、展开歌词和下载，在手机宽度不会横向溢出', async () => {
  const browser = await chromium.launch({ channel: 'chrome', args: ['--autoplay-policy=no-user-gesture-required'] });
  try {
    const context = await browser.newContext({ viewport: { width: 1180, height: 740 }, acceptDownloads: true });
    await mockSite(context, () => ({ json: { songs: songs.map(song => ({ ...song, author: 'aion' })), authors } }));
    const page = await context.newPage();
    await page.goto('http://home.test/song-library');
    await page.getByText('2 首').waitFor();
    const first = page.locator('.song-card').first();
    await first.getByText('歌词', { exact: true }).click();
    assert.match(await first.locator('.song-lyrics').textContent(), /路灯把影子留在窗边/);
    await page.locator('audio').nth(0).evaluate(audio => audio.play());
    await page.locator('audio').nth(1).evaluate(audio => audio.play());
    assert.equal(await page.locator('audio').nth(0).evaluate(audio => audio.paused), true);
    await page.evaluate(() => window.onAionSubPageVisibilityChanged(false));
    assert.equal(await page.locator('audio').nth(1).evaluate(audio => audio.paused), true);
    const download = page.waitForEvent('download');
    await page.getByRole('link', { name: '下载《雨停之前》' }).click();
    assert.equal((await download).suggestedFilename(), '雨停之前.wav');

    await page.setViewportSize({ width: 390, height: 820 });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
    assert.equal(await page.getByRole('link', { name: '返回小家' }).getAttribute('href'), '/');
    await page.getByRole('tab', { name: 'Lumi' }).click();
    await page.getByText('还没有收录「Lumi」的歌曲。').waitFor();
    assert.equal(await page.locator('.song-card').count(), 0);
  } finally {
    await browser.close();
  }
});

test('读取失败可重试；空库提示与无歌词作品可区分', async () => {
  const browser = await chromium.launch({ channel: 'chrome' });
  try {
    const context = await browser.newContext();
    let attempt = 0;
    await mockSite(context, () => {
      attempt += 1;
      if (attempt === 1) return { status: 503, json: {} };
      return { json: { songs: attempt === 2 ? [] : [songs[1]], authors } };
    });
    const page = await context.newPage();
    await page.goto('http://home.test/song-library');
    await page.getByRole('button', { name: '重新加载' }).click();
    await page.getByText('还没有保存的歌曲。', { exact: false }).waitFor();
    await page.reload();
    await page.getByText('歌词', { exact: true }).click();
    await page.getByText('这首歌没有保存歌词。').waitFor();
  } finally {
    await browser.close();
  }
});

test('按创作者分开作品，键盘切换时不继续播放上一位的歌', async () => {
  const browser = await chromium.launch({ channel: 'chrome', args: ['--autoplay-policy=no-user-gesture-required'] });
  try {
    const context = await browser.newContext({ viewport: { width: 390, height: 740 } });
    await mockSite(context);
    const page = await context.newPage();
    await page.goto('http://home.test/song-library');
    const lumi = page.getByRole('tab', { name: 'Lumi', selected: true });
    await lumi.waitFor();
    assert.deepEqual(await page.locator('.song-card h3').allTextContents(), ['留一盏灯']);
    const oldAudio = await page.locator('audio').elementHandle();
    await oldAudio.evaluate(audio => audio.play());
    await lumi.press('ArrowRight');
    await page.getByRole('tab', { name: '岚', selected: true }).waitFor();
    assert.deepEqual(await page.locator('.song-card h3').allTextContents(), ['雨停之前']);
    assert.equal(await oldAudio.evaluate(audio => audio.paused), true);
    await page.getByText('歌词', { exact: true }).click();
    const preview = process.env.SONG_LIBRARY_PREVIEW_DIR;
    if (preview) await page.screenshot({ fullPage: true, path: path.join(preview, 'song-library-authors-phone.png') });
  } finally {
    await browser.close();
  }
});

test('App 只把同一首歌的下载地址和文件名交给原生保存接口', async () => {
  const browser = await chromium.launch({ channel: 'chrome' });
  try {
    const context = await browser.newContext({ userAgent: 'AionChatApp' });
    await mockSite(context);
    const page = await context.newPage();
    await page.addInitScript(() => {
      window.songDownloadCalls = [];
      window.AionRepairFiles = {
        supportsSongDownload: () => true,
        save: (...args) => window.songDownloadCalls.push(args),
      };
    });
    await page.goto('http://home.test/song-library');
    await page.getByRole('link', { name: '下载《留一盏灯》' }).click();
    assert.deepEqual(await page.evaluate(() => window.songDownloadCalls), [
      ['http://home.test/api/song-library/song_gen_demo1.wav/download', '留一盏灯.wav'],
    ]);
  } finally {
    await browser.close();
  }
});
