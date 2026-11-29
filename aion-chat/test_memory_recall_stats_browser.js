const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const {chromium} = require(process.env.PLAYWRIGHT_PATH || 'playwright');

test('召回统计在桌面与窄屏切库、展开账本并打开对应记忆', async () => {
  const browser = await chromium.launch({channel:'chrome'});
  try {
    const page = await browser.newPage({viewport:{width:1024,height:720}});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const card = (store) => ({
      id:'same', preview:store === 'main' ? '主库示例卡' : '第二库示例卡',
      memory_kind:'daily', created_at:100, matched_count:2, injected_count:1,
      last_injected_at:100,
    });
    await page.route('http://library.test/**', route => {
      const url = new URL(route.request().url());
      if (url.pathname === '/static/common.js') return route.fulfill({contentType:'text/javascript',
        body:"window.connectRetainedPageWS = () => {}; window.api = (_method,url) => fetch(url).then(r => r.json());"});
      if (url.pathname === '/memory' || url.pathname.startsWith('/static/')) {
        const file = url.pathname === '/memory' ? 'memory.html' : path.basename(url.pathname);
        return route.fulfill({path:path.join(__dirname,'static',file)});
      }
      if (url.pathname === '/api/memory-library/recall-stats') {
        const sample = card(url.searchParams.get('store'));
        return route.fulfill({json:{
          summary:{active_total:1,ever_matched:1,ever_injected:1,dormant_count:0},
          frequent:[sample], runner_up:[sample], dormant:[], dormant_days:14,
          recent_verdicts:[{created_at:100,counts:{injected:1},
            entries:[{id:'same',final_state:'injected',reason:'已送入本轮对话',preview:sample.preview,score:.75}]}],
        }});
      }
      if (url.pathname.endsWith('/sources')) return route.fulfill({json:{messages:[],total:0,page:1}});
      if (url.pathname.endsWith('/same')) {
        const sample = card(url.pathname.split('/')[3]);
        return route.fulfill({json:{item:{...sample,content:sample.preview,recall_stats:sample},related:[],originals:[]}});
      }
      return route.fulfill({json:{items:[],total:0,page:1}});
    });
    await page.goto('http://library.test/memory');
    await page.getByRole('tab', {name:'召回统计'}).click();
    const topCard = page.locator('.recall-stat-group').first().locator('.entry-open');
    await topCard.getByText('主库示例卡').waitFor();
    assert.equal(await page.locator('.recall-stat-overview > div').count(), 4);
    await topCard.click();
    await page.locator('#detailBody').getByText('召回记录：搜到 2 次 · 用上 1 次', {exact:false}).waitFor();
    assert.equal(await page.locator('.searchrow').isVisible(), false);
    await page.setViewportSize({width:360,height:740});
    await page.locator('[data-store="chatroom"]').click();
    await topCard.getByText('第二库示例卡').waitFor();
    assert.equal(await page.getByText('主库示例卡', {exact:true}).count(), 0);
    await page.getByText('最近几轮召回记录', {exact:true}).click();
    await page.locator('.recall-verdict > summary').click();
    const recent = page.locator('.recall-verdict button');
    await recent.getByText('得分 0.7500', {exact:false}).waitFor();
    await recent.click();
    await page.locator('#detail[aria-modal="true"]').getByText('第二库示例卡', {exact:true}).waitFor();
    await page.locator('#closeDetail').click();
    assert.equal(await page.locator('#detail.open').count(), 0);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
});
