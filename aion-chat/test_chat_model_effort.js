const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

test('聊天选模时显示 302 五档，切回 SIWC 不覆盖原强度', async () => {
  const browser = await chromium.launch({channel: 'chrome', headless: true});
  try {
    for (const width of [390, 1280]) {
      const page = await browser.newPage({viewport: {width, height: 800}});
      const read = f => fs.readFileSync(__dirname + '/static/' + f, 'utf8');
      const slice = (f, from, to) => read(f).split(from)[1].split(to)[0];
      await page.route('**/*', route => route.fulfill({contentType:'text/html', body:
        '<select id="modelSelect"' + slice('chat.html','<select id="modelSelect"', '<label id="codexVerbosityLabel"') +
        '<div id="fieldAionModel"><select id="setAionModel"' + slice('chatroom.html','<select id="setAionModel"', '<div class="field" id="fieldCodexVerbosity">')}));
      await page.goto('http://effort.test/');
      await page.addScriptTag({content: `
        const $ = id => document.getElementById(id), currentConvId = null;
        const models = [{key:'A',provider:'siwc'}, {key:'B',provider:'302.ai',ai302_effort:'high',fable_cache:'5m'}];
        const chatroomModels = models;
        const api = async (...args) => { window.saved = args; };
        for (const id of ['modelSelect','setAionModel','setConnorModel'])
          for (const m of models) $(id).add(new Option(m.key, m.key));
        localStorage.setItem('aion_siwc_reasoning_effort','low');
        function renderModelEffort()${slice('chat.js','function renderModelEffort()', 'async function syncCodexVerbosity')}
        async function changeModel()${slice('chat.js','async function changeModel()', 'async function toggleIncludeGroupMessages')}
        function crModelEffort(${slice('chatroom.js','function crModelEffort(', 'function crPopulateSettings')}
      `});
      await page.selectOption('#modelSelect','B');
      assert.equal(await page.inputValue('#siwcEffortSelect'),'high');
      await page.selectOption('#siwcEffortSelect','max');
      assert.deepEqual(await page.evaluate(() => window.saved), ['PUT','/api/settings',{ai302_effort:'max'}]);
      assert.equal(await page.inputValue('#fableCache'), '5m');
      await page.selectOption('#fableCache','mixed');
      assert.deepEqual(await page.evaluate(() => window.saved), ['PUT','/api/settings',{fable_cache:'mixed'}]);
      await page.selectOption('#modelSelect','A');
      assert.ok(await page.isHidden('#fableCache'));
      assert.equal(await page.inputValue('#siwcEffortSelect'),'low');
      await page.selectOption('#setConnorModel','B');
      assert.equal(await page.inputValue('#setAi302Effort'),'max');
      assert.equal(await page.inputValue('#setFableCache'),'mixed');
      assert.ok(await page.isVisible('#setReasoningEffort'));
      await page.selectOption('#setAionModel','B');
      assert.ok(await page.isHidden('#setReasoningEffort'));
      await page.close();
    }
  } finally { await browser.close(); }
});
