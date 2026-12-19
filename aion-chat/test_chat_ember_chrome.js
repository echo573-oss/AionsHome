const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const ROOT = __dirname;
const chrome = require(path.join(ROOT, 'static', 'chat-ember-chrome.js'));

function makeMemoryStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem: k => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
  };
}

test('computeHasContent：空文本无附件为 false，有字/附件/停止态均为 true', () => {
  const emptyInput = { value: '   ' };
  const emptyPreview = { classList: { contains: () => false }, children: [] };
  const idleBtn = { classList: { contains: () => false } };
  assert.equal(chrome.computeHasContent(emptyInput, emptyPreview, idleBtn), false);

  assert.equal(chrome.computeHasContent({ value: '晚安' }, emptyPreview, idleBtn), true);

  const previewWithFiles = { classList: { contains: c => c === 'has-files' }, children: [] };
  assert.equal(chrome.computeHasContent(emptyInput, previewWithFiles, idleBtn), true);

  const stopBtn = { classList: { contains: c => c === 'stop-mode' } };
  assert.equal(chrome.computeHasContent(emptyInput, emptyPreview, stopBtn), true);
});

test('isThinkingActive：检测 proactive-orb 显隐状态', () => {
  const idleHost = {
    querySelectorAll: () => [{ hidden: true, getAttribute: () => '' }],
  };
  assert.equal(chrome.isThinkingActive(idleHost), false);

  const activeHost = {
    querySelectorAll: () => [
      { hidden: true, getAttribute: () => '' },
      { hidden: false, getAttribute: () => null },
    ],
  };
  assert.equal(chrome.isThinkingActive(activeHost), true);
});

test('纯净阅读状态读写持久化', () => {
  const store = makeMemoryStorage();
  assert.equal(chrome.readPureReading(store), false);
  chrome.savePureReading(true, store);
  assert.equal(chrome.readPureReading(store), true);
  chrome.savePureReading(false, store);
  assert.equal(chrome.readPureReading(store), false);
});

test('computeKeyboardOpen：根据可视视口缩减判断软键盘弹起', () => {
  assert.equal(chrome.computeKeyboardOpen(844, 844), false);
  assert.equal(chrome.computeKeyboardOpen(844, 780), false);
  assert.equal(chrome.computeKeyboardOpen(844, 520), true);
  assert.equal(chrome.computeKeyboardOpen(0, 520), false);
});

test('私聊与聊天室成对引入共享模块，且样式采用三段不穿透布局并避开信纸模式', () => {
  const chatHtml = fs.readFileSync(path.join(ROOT, 'static', 'chat.html'), 'utf8');
  const roomHtml = fs.readFileSync(path.join(ROOT, 'static', 'chatroom.html'), 'utf8');
  const css = fs.readFileSync(path.join(ROOT, 'static', 'chat-ember-chrome.css'), 'utf8');

  assert.match(chatHtml, /chat-ember-chrome\.css\?v=\d{8}-[0-9a-f]{6}/);
  assert.match(chatHtml, /chat-ember-chrome\.js\?v=\d{8}-[0-9a-f]{6}/);
  assert.match(roomHtml, /chat-ember-chrome\.css\?v=\d{8}-[0-9a-f]{6}/);
  assert.match(roomHtml, /chat-ember-chrome\.js\?v=\d{8}-[0-9a-f]{6}/);
  assert.ok(css.includes('body:not(.letter)'), '共享样式须排除信纸模式');
  assert.ok(css.includes('.send-btn:not(.stop-mode)'), '发送小光点须保留停止生成态');
  assert.ok(css.includes('flex: 1 1 0% !important'), '消息区须位于独立中间 Flex 槽，防穿透顶栏与底栏');
  assert.ok(css.includes('position: relative !important'), '顶栏与输入区须退出 fixed 叠层，避免内容穿透');
});
