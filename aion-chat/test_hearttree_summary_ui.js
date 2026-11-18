const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, 'static/seeky.js'), 'utf8');

function setup() {
  const elements = new Map();
  const requests = [];
  const document = {
    getElementById(id) {
      if (!elements.has(id)) {
        elements.set(id, {
          value: '', style: {}, attrs: {}, contains: () => false, focus() {},
          setAttribute(key, value) { this.attrs[key] = value; },
          classList: { toggle() {}, add() {}, remove() {} },
        });
      }
      return elements.get(id);
    },
  };
  const ctx = vm.createContext({
    document, window: { innerHeight: 800 }, TextDecoder,
    setTimeout() {}, clearTimeout() {},
    fetch: async (_url, opts) => {
      requests.push(JSON.parse(opts.body));
      return { ok: true, body: { getReader: () => ({ read: async () => ({ done: true }) }) } };
    },
  });
  const startup = source.lastIndexOf('\nbindEvents();');
  assert.ok(startup > 0);
  const run = (script) => vm.runInContext(script, ctx);
  run(source.slice(0, startup));
  run(`
    renderChat = () => {};
    loadThreadMessages = async () => {};
    refreshPending = async () => renderThread();
    current = { id: 'test-tree', title: '测试', summary: '之前的摘要' };
    previous = { id: 'old-tree', title: '旧话题' };
    renderThread();
  `);
  return { run, requests, element: document.getElementById };
}

test('摘要可以收起和重开，刷新不抢回聊天空间', async () => {
  const { run, element } = setup();
  run('setSummaryExpanded(true)');
  assert.equal(element('summaryCard').hidden, false);
  assert.equal(element('summaryToggleBtn').attrs['aria-expanded'], 'true');
  run('setSummaryExpanded(false)');
  await run('refreshPending()');
  assert.equal(element('summaryCard').hidden, true);
  assert.equal(element('summaryToggleBtn').textContent, '摘要');
  run('setSummaryExpanded(true)');
  assert.equal(element('summaryText').textContent, '之前的摘要');
  assert.equal(element('continuePrevBtn').title, '接上次：旧话题');
});

test('不带上次会收起摘要，而且只生效一条消息', async () => {
  const { run, requests, element } = setup();
  run('setSummaryExpanded(true); parkThread()');
  assert.equal(element('summaryCard').hidden, true);
  assert.equal(element('summaryToggleBtn').textContent, '摘要 · 不带上次');
  for (const content of ['第一条', '第二条']) {
    element('messageInput').value = content;
    await run('sendMessage({ preventDefault() {} })');
  }
  assert.deepEqual(requests, [
    { thread_id: 'test-tree', content: '第一条', include_summary: false, include_history: false },
    { thread_id: 'test-tree', content: '第二条', include_summary: true, include_history: true },
  ]);
  assert.equal(element('summaryCard').hidden, true);
  assert.equal(element('summaryToggleBtn').textContent, '摘要');
});

test('切到上次话题后摘要收起，旧话题的一次性选择不串过去', async () => {
  const { run, element } = setup();
  run(`
    parkThread();
    setSummaryExpanded(true);
    api = async () => ({ id: 'old-tree', summary: '切换后的摘要' });
  `);
  await run('continuePrevious()');
  assert.equal(element('summaryText').textContent, '切换后的摘要');
  assert.equal(element('summaryCard').hidden, true);
  assert.equal(element('summaryToggleBtn').textContent, '摘要');
});
