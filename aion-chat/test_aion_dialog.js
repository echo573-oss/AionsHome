'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

test('aion-dialog 提供统一的 alert / confirm / prompt 且支持确认、取消、回车与遮罩关闭', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'chrome' });
  try {
    const page = await browser.newPage({ viewport: { width: 1024, height: 720 } });
    const css = fs.readFileSync(path.join(__dirname, 'static/aion-dialog.css'), 'utf8');
    const js = fs.readFileSync(path.join(__dirname, 'static/aion-dialog.js'), 'utf8');
    await page.setContent(`<!doctype html><html><head><style>${css}</style></head><body><script>${js}</script></body></html>`);

    // 1. aionConfirm 确认与遮罩取消
    const confirmPromise = page.evaluate(() => window.aionConfirm('确定删除？', { title: '删除确认', confirmText: '删除', danger: true }));
    await page.locator('.aion-modal-dialog').waitFor({ state: 'visible' });
    assert.equal(await page.locator('.aion-modal-title').textContent(), '删除确认');
    assert.equal(await page.locator('.aion-modal-btn-confirm').evaluate(el => el.classList.contains('is-danger')), true);
    await page.locator('.aion-modal-btn-confirm').click();
    assert.equal(await confirmPromise, true);
    assert.equal(await page.locator('.aion-modal-dialog').count(), 0);

    const cancelPromise = page.evaluate(() => window.aionConfirm('取消测试'));
    await page.locator('.aion-modal-dialog').waitFor({ state: 'visible' });
    await page.locator('.aion-modal-btn-cancel').click();
    assert.equal(await cancelPromise, false);

    // 2. aionPrompt 默认值、回车提交与 Esc 取消
    const promptPromise = page.evaluate(() => window.aionPrompt('请输入新名称', '旧名字', { title: '重命名' }));
    const input = page.locator('.aion-modal-input');
    await input.waitFor({ state: 'visible' });
    assert.equal(await input.inputValue(), '旧名字');
    await input.fill('新名字');
    await input.press('Enter');
    assert.equal(await promptPromise, '新名字');

    const escPromise = page.evaluate(() => window.aionPrompt('取消输入', '草稿'));
    await page.locator('.aion-modal-input').waitFor({ state: 'visible' });
    await page.keyboard.press('Escape');
    assert.equal(await escPromise, null);

    // 3. aionAlert 确认后移除节点
    const alertPromise = page.evaluate(() => window.aionAlert('操作完成'));
    await page.locator('.aion-modal-dialog').waitFor({ state: 'visible' });
    assert.equal(await page.locator('.aion-modal-btn-cancel').count(), 0);
    await page.locator('.aion-modal-btn-confirm').click();
    await alertPromise;
    assert.equal(await page.locator('.aion-modal-dialog').count(), 0);
  } finally {
    await browser.close();
  }
});
