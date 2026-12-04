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
  function makeNode() {
    return {
      value: '', style: {}, attrs: {}, children: [], events: {}, contains: () => false, focus() {},
      set innerHTML(_value) { this.children = []; },
      appendChild(child) { this.children.push(child); },
      addEventListener(type, listener) { this.events[type] = listener; },
      setAttribute(key, value) { this.attrs[key] = value; },
      classList: { toggle() {}, add() {}, remove() {} },
    };
  }
  const document = {
    createElement: makeNode,
    documentElement: { style: { setProperty: (key, value) => styles.set(key, value) } },
    getElementById(id) {
      if (!elements.has(id)) {
        elements.set(id, makeNode());
      }
      return elements.get(id);
    },
  };
  const ctx = vm.createContext({
    document, window: { innerHeight: 800 }, TextDecoder, TextEncoder,
    crypto: require('node:crypto').webcrypto,
    localStorage: { getItem: key => preferences.get(key) ?? null, setItem: (key, value) => preferences.set(key, value) },
    setTimeout() {}, clearTimeout() {},
    fetch: async (_url, opts) => {
      requests.push(JSON.parse(opts.body));
      let delivered = false;
      return { ok: true, body: { getReader: () => ({ read: async () => {
        if (delivered) return { done: true };
        delivered = true;
        return { done: false, value: new TextEncoder().encode('data: {"type":"assistant_done","message":{"id":"reply"}}\n\n') };
      } }) } };
    },
  });
  const startup = source.lastIndexOf('\nbindEvents();');
  assert.ok(startup > 0);
  const run = (script) => vm.runInContext(script, ctx);
  run(source.slice(0, startup));
  run(`
    const realRenderChat = renderChat;
    const realLoadThreadMessages = loadThreadMessages;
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
  assert.deepEqual(requests.map(({ request_id, ...rest }) => rest), [
    { thread_id: 'test-tree', content: '第一条', include_summary: false, include_history: false },
    { thread_id: 'test-tree', content: '第二条', include_summary: true, include_history: true },
  ]);
  assert.notEqual(requests[0].request_id, requests[1].request_id);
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

test('换话题后，旧轮询结果不能覆盖新话题的消息', async () => {
  const { run } = setup();
  await run(`
    (async () => {
      let finishPoll;
      api = async (method, url) => {
        if (url.includes('thread_id=test-tree')) return new Promise(resolve => { finishPoll = resolve; });
        if (method === 'POST') return { id: 'old-tree', summary: '旧话题摘要' };
        return { messages: [{ id: 'right', content: '旧话题的消息' }] };
      };
      loadThreadMessages = realLoadThreadMessages;
      const poll = pollMessages();
      await resumeThread('old-tree');
      finishPoll({ messages: [{id: 'wrong'}, {id: 'also-wrong'}] });
      await poll;
    })()
  `);
  assert.equal(run('current.id'), 'old-tree');
  assert.equal(run('messages.map(item => item.id).join()'), 'right');
});

test('明确拒绝发送时恢复草稿和不带上次的选择', async () => {
  const { run, element } = setup();
  run(`
    parkThread();
    fetch = async () => ({ ok: false, status: 422, statusText: 'Rejected' });
  `);
  element('messageInput').value = '我的草稿';
  await run('sendMessage({ preventDefault() {} })');
  assert.equal(element('messageInput').value, '我的草稿');
  assert.equal(run('pendingMode'), 'park');
  assert.equal(run('messages.length'), 0);
});

test('断流恢复原文，重发沿用同一请求和上下文设置', async () => {
  const { run, requests, element } = setup();
  run(`
    parkThread();
    const normalFetch = fetch;
    fetch = async (url, opts) => {
      await normalFetch(url, opts);
      return { ok: true, body: { getReader: () => ({ read: async () => ({ done: true }) }) } };
    };
  `);
  element('messageInput').value = '断线前那句';
  await run('sendMessage({ preventDefault() {} })');
  assert.equal(element('messageInput').value, '断线前那句');
  run('fetch = normalFetch');
  await run('sendMessage({ preventDefault() {} })');
  assert.deepEqual(requests[1], requests[0]);
  assert.equal(requests[1].include_history, false);
  assert.equal(run('retryableSends.size'), 0);
});

test('主页独立入口和心树返回入口相互对应', () => {
  assert.match(readPage('static/home-apps.js'), /id: 'hearttree', name: '心树', icon: '[^']+', url: '\/hearttree'/);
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

test('分段气泡只改变显示，点击任一段仍选中同一条完整消息', () => {
  const { run, element } = setup();
  const content = '第一行\r\n同一段\r\n \r\n第二段\n\n第三段';
  run(`
    renderChat = realRenderChat;
    messages = [{ id: 'whole-message', role: 'user', content: ${JSON.stringify(content)} }];
    renderChat();
  `);
  const [row] = element('chatList').children;
  assert.equal(row.children.filter(child => child.className === 'row-meta').length, 1);
  assert.deepEqual(row.children.slice(1).map(child => child.textContent), ['第一行\n同一段', '第二段', '第三段']);
  row.events.click();
  assert.equal(element('extractCount').textContent, '已选 1 条消息');
  assert.equal(run("messages.find(m => selected.has(m.id)).content"), content);
});
