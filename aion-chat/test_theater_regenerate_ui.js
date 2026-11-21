const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, 'static', 'theater.html'), 'utf8');
const regenerateBlock = html
  .split('/* ── 重新生成 ── */')[1]
  .split('/* ── 文件上传 ── */')[0];

test('regenerate sends the selected old message before tracking the new message', async () => {
  const fetchCalls = [];
  const toasts = [];
  const elements = {
    sendBtn: { disabled: false },
    contextSlider: { value: '20' },
    tempSlider: { value: '0.7' },
    modelSelect: { value: 'new-model' },
  };
  const context = {
    TextDecoder,
    console,
    document: {
      querySelectorAll() { return []; },
      querySelector() { return null; },
    },
    fetch: async (url, options) => {
      fetchCalls.push({ url, options });
      return {
        ok: true,
        body: { getReader: () => ({ read: async () => ({ done: true }) }) },
      };
    },
    showToast(message) { toasts.push(message); },
    discardMessageTTS() {},
    renderMessages() {},
  };
  context.globalElements = elements;
  vm.createContext(context);
  vm.runInContext(`
    const $ = id => globalElements[id];
    let currentConvId = 'tc_test';
    let currentPersonaId = 'new-persona';
    let currentMessages = [{ id: 'tm_old' }];
    let isStreaming = false;
    let ttsEnabled = false;
    let ttsVoice = '';
    ${regenerateBlock}
  `, context);

  await context.regenerateMsg('tm_old');

  assert.equal(fetchCalls.length, 1);
  assert.deepEqual(JSON.parse(fetchCalls[0].options.body), {
    message_id: 'tm_old',
    model: 'new-model',
    persona_id: 'new-persona',
  });
  assert.deepEqual(toasts, []);
});

test('variant nav shows arrows only before the user continues the conversation', () => {
  const context = { console };
  vm.createContext(context);
  vm.runInContext(`
    let currentMessages = [
      { id: 'u1', role: 'user' },
      { id: 'a1', role: 'assistant', variant_count: 3, variant_index: 1 },
    ];
    let isStreaming = false;
    ${regenerateBlock}
    globalThis.render = id => variantNavHtml(currentMessages.find(m => m.id === id));
    globalThis.addUser = () => currentMessages.push({ id: 'u2', role: 'user' });
    globalThis.single = () => variantNavHtml({ id: 'x', role: 'assistant' });
  `, context);

  const open = context.render('a1');
  assert.match(open, /switchVariant\('a1',-1\)/);
  assert.match(open, /2\/3/);
  assert.equal(context.single(), '');
  context.addUser();
  const locked = context.render('a1');
  assert.doesNotMatch(locked, /switchVariant/);
  assert.match(locked, /🔒 2\/3/);
});
