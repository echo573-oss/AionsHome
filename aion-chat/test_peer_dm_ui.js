const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync(`${__dirname}/static/peer-dm.js`, 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));
const fixture = (id, mode, created_at, content, sign = '') => ({
  id, mode, created_at, sign, state: 'done', messages: [{ sender: 'aion', content }],
});

function setup(fetchData) {
  const elements = new Map();
  let focus = null;
  let sidebarCloses = 0;
  class Element {
    children = [];
    dataset = {};
    listeners = {};
    content = '';
    attributes = {};
    set textContent(value) { this.content = value; this.children = []; }
    get textContent() { return this.content + this.children.map(child => child.textContent).join(''); }
    append(element) { this.children.push(element); }
    replaceChildren() { this.children = []; }
    setAttribute(name, value) { this.attributes[name] = value; }
    addEventListener(type, fn) { this.listeners[type] = fn; }
    click() { return this.listeners.click(); }
    focus() { focus = this; }
  }
  const get = id => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const document = {
    getElementById: get,
    createElement: () => new Element(),
    get activeElement() { return focus; },
    body: { classList: { contains: () => false } },
  };
  const window = { closeSidebar() { sidebarCloses++; } };
  const requests = [];
  const fetch = async (url, opts) => {
    requests.push([url, opts]);
    return { ok: true, json: async () => fetchData(url, opts) };
  };
  vm.runInNewContext(source, { document, window, fetch, setInterval: () => 1, clearInterval() {} });
  return { get, window, requests, get sidebarCloses() { return sidebarCloses; } };
}

test('每次对话各有一条历史，切换只展示选中的一条，闭门只展示门牌', async () => {
  const page = setup(() => ({ items: [
    fixture('c2', 'closed', 300, '不该显示的正文', '准备惊喜'),
    fixture('o1', 'open', 100, '只显示这一次对话'),
  ], next_before: null }));
  assert.equal(page.requests.length, 0);
  page.window.PeerDmRoom.setVisible(true);
  await flush();
  const rows = () => page.get('peerDmEntries').children;
  const thread = () => page.get('peerDmThread').textContent;
  assert.deepEqual(rows().map(row => row.dataset.peerExchange), ['c2', 'o1']);
  assert.equal(page.get('peerDmTitle').textContent, '准备惊喜');
  assert.doesNotMatch(thread(), /不该显示|只显示这一次/);
  rows()[1].click();
  assert.equal(rows()[1].attributes['aria-current'], 'true');
  assert.match(thread(), /只显示这一次对话/);
  assert.doesNotMatch(thread(), /准备惊喜|不该显示/);
  assert.equal(page.sidebarCloses, 1);
  page.window.PeerDmRoom.setVisible(false);
  page.window.onPeerDmUpdated();
  assert.equal(page.requests.length, 1);
});

test('翻阅更早的对话，再收到新对话，不会跳走正在看的记录', async () => {
  const recent = fixture('new', 'open', 200, '最近一段');
  const old = fixture('old', 'open', 100, '更早的一段');
  let newest = [recent];
  const page = setup(url => url.includes('before=200')
    ? { items: [old], next_before: null }
    : { items: newest, next_before: 200 });
  page.window.PeerDmRoom.setVisible(true);
  await flush();
  page.get('peerDmOlder').click();
  await flush();
  page.get('peerDmEntries').children[1].click();
  newest = [fixture('next', 'open', 300, '刚收到的对话'), recent];
  await page.window.onPeerDmUpdated();
  await flush();
  assert.deepEqual(page.get('peerDmEntries').children.map(row => row.dataset.peerExchange), ['next', 'new', 'old']);
  assert.match(page.get('peerDmThread').textContent, /更早的一段/);
  assert.doesNotMatch(page.get('peerDmThread').textContent, /刚收到/);
  assert.equal(page.get('peerDmOlder').hidden, true);
});

test('邀请成功后自动打开刚保存的新窗口', async () => {
  let latest = [fixture('previous', 'open', 200, '上一段')];
  const page = setup((_url, opts) => {
    if (opts.method === 'POST') {
      latest = [{ ...fixture('started', 'closed', 300, '不可见', '私人谈话'), state: 'running' }, ...latest];
      return { id: 'started' };
    }
    return { items: latest, next_before: null };
  });
  page.window.PeerDmRoom.setVisible(true);
  await flush();
  await page.get('peerDmInvite').click();
  await flush();
  assert.equal(page.get('peerDmEntries').children[0].dataset.peerExchange, 'started');
  assert.equal(page.get('peerDmTitle').textContent, '私人谈话');
  assert.doesNotMatch(page.get('peerDmThread').textContent, /不可见|上一段/);
  assert.equal(page.get('peerDmInvite').disabled, true);
});

test('旁观时不把环境语音送到后台保留的普通群聊', async () => {
  const chatroom = fs.readFileSync(`${__dirname}/static/chatroom.js`, 'utf8');
  const context = {
    crPeerDmSelected: true, crAmbientVoiceEnabled: true, crAmbientLocalArmed: true,
    currentRoom: { id: 'group', type: 'group' }, crAmbientEvaluating: false, crAmbientOwned: true,
  };
  for (const name of ['crAmbientDesired', 'crAmbientEvaluate']) {
    vm.runInNewContext(chatroom.match(new RegExp(`(?:async )?function ${name}\\([^]*?\\r?\\n\\}`))[0], context);
  }
  assert.equal(context.crAmbientDesired(), false);
  await context.crAmbientEvaluate('不会发送的语音', true);
  context.crPeerDmSelected = false;
  assert.equal(context.crAmbientDesired(), true);
});
