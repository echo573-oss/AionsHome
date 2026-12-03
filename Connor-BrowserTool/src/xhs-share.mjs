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

export async function readVisibleNote(page) {
  const body = page.locator('#detail-desc, #noteContainer .note-content .desc').first();
  const title = page.locator('#detail-title, #noteContainer .note-content .title').first();
  // shortcut: 第一版仅给模型首张可见配图；确认需要图集或视频后再扩展。
  const photo = page.locator('#noteContainer .media-container .swiper-slide-active img, .note-detail-mask .media-container .swiper-slide-active img, #noteContainer .note-image img').first();
  await body.or(photo).filter({ visible: true }).first().waitFor({ state: 'visible', timeout: 5500 }).catch(() => {});
  const loginText = /扫码登录|登录后查看|登录小红书/;
  const loginOverlay = page.locator('.login-container, .login-modal, .login-mask, [role="dialog"]')
    .filter({ hasText: loginText, visible: true }).first();
  if (await loginOverlay.isVisible()) return { status: 'login_required' };
  const text = async node => await node.isVisible() ? await node.innerText({ timeout: 1000 }) : '';
  const headline = await text(title);
  const content = await text(body);
  const box = await photo.boundingBox({ timeout: 700 }).catch(() => null);
  const image = box && box.width >= 80 && box.height >= 80 && box.width * box.height <= 1_500_000
    ? await photo.screenshot({ type: 'jpeg', quality: 78, timeout: 2000 }).catch(() => null)
    : null;
  const imageData = image?.length <= 1_000_000 ? image.toString('base64') : '';
  if (!content.trim() && !imageData) {
    const login = await page.getByText(loginText).first().isVisible().catch(() => false);
    return { status: login ? 'login_required' : 'unavailable' };
  }
  return { status: 'ok', headline: headline.trim().slice(0, 300), body: content.trim().slice(0, 6000),
    image: imageData };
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
      if (!allowResource(request.url(), request.method(), request.isNavigationRequest(), note)) return route.abort();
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
