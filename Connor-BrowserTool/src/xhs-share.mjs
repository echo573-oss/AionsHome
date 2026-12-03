import { chromium } from 'playwright';
import { access } from 'node:fs/promises';
import { join } from 'node:path';
import { homedir } from 'node:os';
import { fileURLToPath } from 'node:url';

const profile = join(process.env.LOCALAPPDATA || homedir(), 'AionsHome', 'xhs-share-browser');
const home = 'https://www.xiaohongshu.com/explore';
const shortHosts = new Set(['xhslink.com', 'xhslink.cn']);

export function sharedUrl(raw) {
  let url;
  try { url = new URL(raw); } catch { return null; }
  if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || url.port) return null;
  const short = shortHosts.has(url.hostname) && /^\/(?:(?:a|o)\/)?[\w-]+\/?$/.test(url.pathname);
  const note = ['xiaohongshu.com', 'www.xiaohongshu.com'].includes(url.hostname) &&
    /^\/(?:explore|discovery\/item|user\/profile\/[\da-f]{24})\/[\da-f]{24}\/?$/i.test(url.pathname);
  if (!short && !note) return null;
  url.protocol = 'https:';
  if (note) url.hostname = 'www.xiaohongshu.com';
  url.hash = '';
  return url;
}

export async function resolveNote(raw, request = fetch) {
  let url = sharedUrl(raw);
  for (let hop = 0; url && hop < 5; hop += 1) {
    if (!shortHosts.has(url.hostname)) return url;
    const response = await request(url, { redirect: 'manual', signal: AbortSignal.timeout(5000) });
    await response.body?.cancel();
    const next = response.headers.get('location');
    if (response.status < 300 || response.status >= 400 || !next) break;
    url = sharedUrl(new URL(next, url));
  }
  return null;
}

export function allowResource(raw, method, navigation, note) {
  const url = new URL(raw);
  if (url.protocol !== 'https:' || url.username || url.password || url.port) return false;
  if (navigation) return method === 'GET' && url.href === note.href;
  const domain = name => url.hostname === name || url.hostname.endsWith(`.${name}`);
  if (method === 'POST') return domain('xiaohongshu.com') && url.pathname === '/api/sns/web/v1/feed';
  return method === 'GET' && (domain('xiaohongshu.com') || domain('xhscdn.com'));
}

const gallerySelector = '#noteContainer .media-container, .note-detail-mask .media-container';
const standalonePhoto = '#noteContainer .note-image img';

async function galleryPosition(gallery) {
  return gallery.evaluate(root => {
    const swiper = root.swiper || root.querySelector('.swiper, .swiper-container')?.swiper;
    const counter = [...root.querySelectorAll('.swiper-pagination-fraction, .swiper-pagination, .page-count, .swiper-indicator')]
      .map(item => item.textContent.trim().match(/^(\d+)\s*\/\s*(\d+)$/)).find(Boolean);
    const bullets = [...root.querySelectorAll('.swiper-pagination-bullet')];
    const active = bullets.findIndex(item => item.classList.contains('swiper-pagination-bullet-active'));
    const slides = [...root.querySelectorAll('.swiper-slide:not(.swiper-slide-duplicate)')];
    const slide = slides.findIndex(item => item.classList.contains('swiper-slide-active'));
    const total = counter ? Number(counter[2]) : (bullets.length || swiper?.virtual?.slides?.length ||
      (swiper && !swiper.params?.virtual?.enabled ? slides.length || null : null));
    const index = counter ? Number(counter[1]) : 1 + (swiper?.realIndex ?? Math.max(active, slide, 0));
    return { index, total };
  }).catch(() => ({ index: 1, total: null }));
}

async function capturePhoto(photo) {
  try {
    const handle = await photo.elementHandle({ timeout: 850 });
    try {
      const ready = await handle.evaluate(img => new Promise(resolve => {
        if (img.complete) return resolve(img.naturalWidth > 0);
        const finish = () => { clearTimeout(timer); resolve(img.naturalWidth > 0); };
        const timer = setTimeout(finish, 1300);
        img.addEventListener('load', finish, { once: true });
        img.addEventListener('error', finish, { once: true });
      }));
      const box = ready && await handle.boundingBox();
      if (!box || box.width < 80 || box.height < 80 || box.width * box.height > 3_000_000) return null;
      const image = await handle.screenshot({ type: 'jpeg', quality: 88, timeout: 1800 });
      return image.length <= 750_000 ? image : null;
    } finally { await handle.dispose(); }
  } catch { return null; }
}

async function galleryPhotos(page) {
  const gallery = page.locator(gallerySelector).filter({ visible: true }).first();
  if (!(await gallery.isVisible())) {
    const image = await capturePhoto(page.locator(standalonePhoto).first());
    return { total: image ? 1 : null, photos: image ? [{ page: 1, data: image.toString('base64') }] : [] };
  }
  const photos = [];
  const seen = new Set();
  const deadline = Date.now() + 20_000;
  const activePhoto = gallery.locator('.swiper-slide-active img, .note-image img:not(.swiper-slide img)')
    .filter({ visible: true }).first();
  let { index, total } = await galleryPosition(gallery);
  async function moveTo(target, next) {
    const bullet = gallery.locator('.swiper-pagination-bullet').nth(target - 1);
    if (await bullet.isVisible()) {
      try { await bullet.click({ timeout: 1000 }); } catch { return false; }
    } else {
      const moved = await gallery.evaluate((root, pageNumber) => {
        const swiper = root.swiper || root.querySelector('.swiper, .swiper-container')?.swiper;
        if (!swiper?.slideTo) return false;
        if (swiper.params?.loop && swiper.slideToLoop) swiper.slideToLoop(pageNumber - 1, 0);
        else swiper.slideTo(pageNumber - 1, 0);
        return true;
      }, target).catch(() => false);
      if (!moved) {
        if (!next) return false;
        const button = gallery.locator('.swiper-button-next:not(.swiper-button-disabled), button[aria-label="下一张"]')
          .filter({ visible: true }).first();
        try { await button.click({ timeout: 850 }); } catch { return false; }
      }
    }
    for (let i = 0; i < 16; i += 1) {
      const position = await galleryPosition(gallery);
      if (position.index === target) return true;
      await new Promise(resolve => setTimeout(resolve, 60));
    }
    return false;
  }
  if (index !== 1 && await moveTo(1, false)) index = 1;
  let bytes = 0;
  // shortcut: 单次有大小和等待上限；未读全就保留实际页码和网页可见总数。
  while (!seen.has(index) && seen.size < 24 && Date.now() < deadline) {
    seen.add(index);
    const image = await capturePhoto(activePhoto);
    if (image && bytes + image.length <= 9_000_000) {
      bytes += image.length;
      photos.push({ page: index, data: image.toString('base64') });
    }
    if ((total && index >= total) || !await moveTo(index + 1, true)) break;
    const position = await galleryPosition(gallery);
    index = position.index;
    total = position.total ?? total;
  }
  return { total, photos };
}

export async function readVisibleNote(page) {
  const body = page.locator('#detail-desc, #noteContainer .note-content .desc').first();
  const title = page.locator('#detail-title, #noteContainer .note-content .title').first();
  const photo = page.locator(`${gallerySelector.split(', ').map(s => `${s} .swiper-slide-active img`).join(', ')}, ${standalonePhoto}`).first();
  await body.or(photo).filter({ visible: true }).first().waitFor({ state: 'visible', timeout: 5500 }).catch(() => {});
  const loginText = /扫码登录|登录后查看|登录小红书/;
  const loginOverlay = page.locator('.login-container, .login-modal, .login-mask, [role="dialog"]')
    .filter({ hasText: loginText, visible: true }).first();
  if (await loginOverlay.isVisible()) return { status: 'login_required' };
  const text = async node => await node.isVisible() ? await node.innerText({ timeout: 1000 }) : '';
  const more = page.locator('#noteContainer .note-content button, .note-detail-mask .note-content button')
    .filter({ hasText: /^\s*展开全文\s*$/, visible: true }).first();
  if (await more.isVisible()) await more.click({ timeout: 1000 }).catch(() => {});
  const headline = await text(title);
  const content = await text(body);
  const { total, photos } = await galleryPhotos(page);
  if (await loginOverlay.isVisible()) return { status: 'login_required' };
  if (!content.trim() && !photos.length) {
    const login = await page.getByText(loginText).first().isVisible().catch(() => false);
    return { status: login ? 'login_required' : 'unavailable' };
  }
  const authorNode = page.locator('#noteContainer .author-wrapper .username, .note-detail-mask .author-wrapper .username').first();
  return { status: 'ok', headline: headline.trim().slice(0, 300), body: content.trim().slice(0, 12000),
    body_truncated: content.trim().length > 12000,
    author: (await text(authorNode)).trim().slice(0, 100), total, photos };
}

async function main() {
  const login = process.argv[2] === 'login';
  if (!login) {
    try { await access(join(profile, 'Local State')); } catch { return { status: 'login_required' }; }
  }
  let raw = '';
  if (!login) for await (const chunk of process.stdin) raw += chunk;
  const note = login ? null : await resolveNote(raw.trim());
  if (!login && !note) return { status: 'unavailable' };
  const context = await chromium.launchPersistentContext(profile, {
    channel: 'chrome', headless: !login, acceptDownloads: false,
    args: ['--disable-sync'],
    serviceWorkers: login ? 'allow' : 'block', timeout: 8500,
  });
  try {
    const page = context.pages()[0] || await context.newPage();
    if (login) {
      const closed = new Promise(resolve => context.once('close', resolve));
      await page.goto(home, { waitUntil: 'domcontentloaded', timeout: 12000 });
      await closed;
      return { status: 'closed' };
    }
    const routeRequest = async route => {
      const request = route.request();
      if (request.resourceType() === 'media' || !allowResource(request.url(), request.method(), request.isNavigationRequest(), note)) {
        return route.abort();
      }
      try {
        const response = await route.fetch({ maxRedirects: 0, maxRetries: 0, timeout: 7000 });
        try {
          if (response.status() >= 300 && response.status() < 400) {
            const location = response.headers().location || '';
            if (request.isNavigationRequest() && /(?:^|\/)login(?:[/?#]|$)/i.test(location)) {
              return await route.fulfill({ status: 401, contentType: 'text/plain; charset=utf-8', body: '登录后查看' });
            }
            return await route.abort();
          }
          await route.fulfill({ response });
        } finally { await response.dispose(); }
      } catch { await route.abort().catch(() => {}); }
    };
    await context.route('**/*', routeRequest);
    await page.goto(note.href, { waitUntil: 'domcontentloaded', timeout: 9500 });
    return await readVisibleNote(page);
  } finally {
    await context.close();
  }
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  try { console.log(JSON.stringify(await main())); }
  catch { console.log(JSON.stringify({ status: 'unavailable' })); process.exitCode = 1; }
}
