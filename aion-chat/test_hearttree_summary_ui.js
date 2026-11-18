const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, 'static/seeky.js'), 'utf8');
const readPage = (file) => fs.readFileSync(path.join(__dirname, file), 'utf8');

function setup() {
  const elements = new Map();
  const requests = [];
  const preferences = new Map();
  const styles = new Map();
  const document = {
    documentElement: { style: { setProperty: (key, value) => styles.set(key, value) } },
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
    localStorage: { getItem: key => preferences.get(key) ?? null, setItem: (key, value) => preferences.set(key, value) },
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
  return { run, requests, preferences, styles, element: document.getElementById };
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
  assert.equal(element('summaryToggleBtn').textContent, '摘要');
  assert.equal(element('messageInput').placeholder, '下一条不带旧对话和摘要…');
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
  assert.equal(element('messageInput').placeholder, '在心树里说点什么…');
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

test('主页独立入口和心树返回入口相互对应', () => {
  assert.match(readPage('static/home.html'), /id: 'hearttree', name: '心树', icon: '[^']+', url: '\/hearttree'/);
  assert.doesNotMatch(readPage('entertainment/lobby.html'), /href="\/(hearttree|seeky)"/);
  const markup = readPage('static/seeky.html');
  assert.match(markup, /id="homeBtn" href="\/" aria-label="返回主页"/);
  const header = markup.match(/<header class="top-bar">([\s\S]+?)<\/header>/)[1];
  assert.equal((header.match(/<button\b/g) || []).length, 1);
  assert.match(markup, /<aside[^>]*id="sideDrawer">[\s\S]*?id="summaryToggleBtn"[\s\S]*?<\/aside>/);
});

test('嵌在小家里时通过外层导航返回主页', () => {
  const { run } = setup();
  assert.equal(run(`
    let target = null;
    window.parent = { openSubPage(url) { target = url } };
    returnToHome({ button: 0, currentTarget: { getAttribute: () => '/' }, preventDefault() {} });
    target;
  `), '/');
});

test('知的气泡显示名字，心树字号即时应用并能从本机设置恢复', () => {
  const { run, requests, preferences, styles, element } = setup();
  assert.equal(run("messageName('user')"), '知');
  run('initHeartTreeFontSize()');
  assert.equal(styles.get('--hearttree-font-size'), '15px');
  run("setHeartTreeFontSize('22', true)");
  assert.equal(element('heartTreeFontSizeValue').textContent, '22 px');
  assert.equal(preferences.get('aion_hearttree_font_size'), '22');
  run('setHeartTreeFontSize(null); initHeartTreeFontSize()');
  assert.equal(styles.get('--hearttree-font-size'), '22px');
  run("setHeartTreeFontSize('99')");
  assert.equal(styles.get('--hearttree-font-size'), '24px');
  assert.deepEqual(requests, []);
});
