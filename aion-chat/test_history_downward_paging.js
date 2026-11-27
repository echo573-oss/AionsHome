'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const STATIC = path.join(__dirname, 'static');

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add: (...names) => names.forEach(n => set.add(n)),
    remove: (...names) => names.forEach(n => set.delete(n)),
    contains: name => set.has(name),
  };
}

function makeFakeContainer() {
  const children = [];
  const doc = {
    createElement(tag) {
      return {
        tagName: String(tag || 'div').toUpperCase(),
        className: '',
        textContent: '',
        onclick: null,
        removed: false,
        remove() {
          this.removed = true;
          const idx = children.indexOf(this);
          if (idx >= 0) children.splice(idx, 1);
        },
      };
    },
  };
  return {
    ownerDocument: doc,
    scrollTop: 0,
    scrollHeight: 2000,
    clientHeight: 500,
    children,
    scrollCalls: [],
    scrollTo(opts) {
      this.scrollCalls.push(opts);
      if (opts && typeof opts.top === 'number') this.scrollTop = opts.top;
    },
    appendChild(node) {
      children.push(node);
      return node;
    },
    querySelectorAll(selector) {
      if (selector === '.load-newer-bar') {
        return children.filter(n => String(n.className || '').split(/\s+/).includes('load-newer-bar'));
      }
      return [];
    },
  };
}

function loadPagerModule() {
  const code = fs.readFileSync(path.join(STATIC, 'chat-history-pager.js'), 'utf8');
  const window = {};
  vm.runInNewContext(code, { window, module: undefined });
  return window.ChatHistoryPager;
}

test('computeAroundBounds 精确判断上下边界与兜底策略', () => {
  const Pager = loadPagerModule();
  const list = Array.from({ length: 10 }, (_, i) => ({ id: `m${i}` }));
  const bounds = (target, limit) => ({ ...Pager.computeAroundBounds(list, target, limit) });
  assert.deepEqual(bounds('m2', 5), { hasOlder: false, hasNewer: true });
  assert.deepEqual(bounds('m4', 5), { hasOlder: true, hasNewer: true });
  assert.deepEqual(bounds('m7', 5), { hasOlder: true, hasNewer: false });
  assert.deepEqual(bounds('missing', 5), { hasOlder: true, hasNewer: true });
  assert.deepEqual({ ...Pager.computeAroundBounds([], 'm1', 5) }, { hasOlder: true, hasNewer: true });
});

test('ChatHistoryPager 向下续加载、防竞态切窗丢弃、实时新消息计数与回到最新', async () => {
  const Pager = loadPagerModule();
  let scopeId = 'room-1';
  let messages = [
    { id: 'm1', created_at: 10 },
    { id: 'm2', created_at: 20 },
  ];
  const container = makeFakeContainer();
  const btn = { hidden: true, textContent: '', classList: makeClassList() };
  let olderCalls = 0;
  let cancelJumpCalls = 0;
  let pendingFetchResolve = null;

  const pager = Pager.create({
    pageSize: 2,
    useDomNewerBar: true,
    getScopeId: () => scopeId,
    getContainer: () => container,
    getButton: () => btn,
    hasMessages: () => messages.length > 0,
    getNewestCursor: () => ({ ts: messages[messages.length - 1].created_at, id: messages[messages.length - 1].id }),
    fetchNewer: () => new Promise(resolve => { pendingFetchResolve = resolve; }),
    applyNewer: rows => { messages = [...messages, ...rows]; },
    fetchAndApplyLatest: async () => {
      messages = [{ id: 'm99', created_at: 990 }];
      return true;
    },
    onLoadOlder: () => { olderCalls++; },
    onCancelJump: () => { cancelJumpCalls++; },
  });

  // 进入历史切片：应渲染底栏和回到最新按钮
  pager.enterHistorySlice({ hasNewer: true });
  assert.equal(pager.hasNewer, true);
  assert.equal(container.querySelectorAll('.load-newer-bar').length, 1);
  assert.equal(btn.hidden, false);
  assert.equal(btn.textContent, '⬇ 回到最新');

  // 历史切片期间收到实时新消息：只计数不拼接
  assert.equal(pager.onLiveMessageWhileInHistory(), true);
  assert.equal(pager.onLiveMessageWhileInHistory(), true);
  assert.equal(pager.pendingNewerCount, 2);
  assert.equal(btn.textContent, '⬇ 回到最新（2条新消息）');
  assert.equal(btn.classList.contains('has-unread'), true);

  // jumping 期间屏蔽滚动触发
  pager.setJumping(true);
  container.scrollTop = 10;
  pager.handleScroll();
  assert.equal(olderCalls, 0);
  pager.setJumping(false);

  // 滚动到底部附近触发向下加载第 1 页（满页，仍留 hasNewer）
  container.scrollTop = 1450; // 2000 - 1450 - 500 = 50 < 120
  const load1 = pager.handleScroll();
  void load1;
  assert.equal(pager.loadingNewer, true);
  pendingFetchResolve([
    { id: 'm3', created_at: 30 },
    { id: 'm4', created_at: 40 },
  ]);
  await new Promise(r => setImmediate(r));
  assert.equal(pager.loadingNewer, false);
  assert.equal(pager.hasNewer, true);
  assert.deepEqual(messages.map(m => m.id), ['m1', 'm2', 'm3', 'm4']);
  assert.equal(container.querySelectorAll('.load-newer-bar').length, 1);

  // 竞态保护：向下加载途中切窗，旧结果必须被丢弃
  const load2 = pager.loadNewer();
  assert.equal(pager.loadingNewer, true);
  scopeId = 'room-2';
  pager.resetToLatest();
  pendingFetchResolve([{ id: 'stale-5', created_at: 50 }]);
  assert.equal(await load2, false);
  assert.equal(messages.some(m => m.id === 'stale-5'), false);
  assert.equal(pager.loadingNewer, false);

  // 切回 room-1 再进入历史切片，点击回到最新恢复最新页
  scopeId = 'room-1';
  pager.enterHistorySlice({ hasNewer: true });
  assert.equal(await pager.ensureLatestBeforeAction(), true);
  assert.equal(cancelJumpCalls, 1);
  assert.equal(pager.hasNewer, false);
  assert.equal(pager.pendingNewerCount, 0);
  assert.equal(container.querySelectorAll('.load-newer-bar').length, 0);
  assert.deepEqual(messages.map(m => m.id), ['m99']);

  // 已在最新窗口内上滑 > 600px 显示“回到底部”，点击平滑滚到底并隐藏
  container.scrollHeight = 2000;
  container.clientHeight = 500;
  container.scrollTop = 100; // dist = 1400 > 600
  pager.handleScroll();
  assert.equal(btn.hidden, false);
  assert.equal(btn.textContent, '⬇ 回到底部');
  await pager.backToLatest();
  assert.equal(container.scrollCalls.length, 1);
  assert.equal(btn.hidden, true);
});

test('chat.js 和 chatroom.js 语法合法且私聊向下加载保持 scrollTop 不触发滚底', () => {
  const chatJs = fs.readFileSync(path.join(STATIC, 'chat.js'), 'utf8');
  const chatroomJs = fs.readFileSync(path.join(STATIC, 'chatroom.js'), 'utf8');
  assert.doesNotThrow(() => new vm.Script(chatJs, { filename: 'chat.js' }));
  assert.doesNotThrow(() => new vm.Script(chatroomJs, { filename: 'chatroom.js' }));

  const pagerCode = fs.readFileSync(path.join(STATIC, 'chat-history-pager.js'), 'utf8');
  const start = chatJs.indexOf('const privateHistoryPager =');
  const end = chatJs.indexOf('async function delConv', start);
  assert.ok(start >= 0 && end > start);

  const el = { scrollTop: 320, scrollHeight: 1500, clientHeight: 500, querySelectorAll: () => [] };
  let scrollBottomCalls = 0;
  const ctx = {
    MSG_PAGE_SIZE: 50,
    currentConvId: 'c1',
    currentMessages: [{ id: 'm1', created_at: 10 }],
    hasMoreMessages: false,
    privateMessageRevision: 0,
    _chatJumpSeq: 0,
    _suppressScrollBottom: false,
    _scrollBottomRaf: 0,
    cancelAnimationFrame: () => {},
    $: id => (id === 'messages' ? el : { hidden: true, classList: makeClassList() }),
    setCurrentMessages(msgs) { ctx.currentMessages = msgs; },
    renderMessages() {
      if (!ctx._suppressScrollBottom) scrollBottomCalls++;
      el.scrollTop = 9999; // 模拟 innerHTML 重绘导致浏览器改动 scrollTop
    },
    scrollBottom() {
      if (!ctx._suppressScrollBottom) scrollBottomCalls++;
    },
    api: async () => [{ id: 'm2', created_at: 20 }],
    loadOlderMessages: () => {},
    window: {},
  };
  vm.createContext(ctx);
  vm.runInContext(pagerCode, ctx);
  ctx.ChatHistoryPager = ctx.window.ChatHistoryPager;
  vm.runInContext(chatJs.slice(start, end) + '\nthis.privateHistoryPager = privateHistoryPager;', ctx);

  ctx.privateHistoryPager.enterHistorySlice({ hasNewer: true });
  return ctx.loadNewerMessages().then(ok => {
    assert.equal(ok, true);
    assert.equal(scrollBottomCalls, 0);
    assert.equal(el.scrollTop, 320);
    assert.equal(ctx._suppressScrollBottom, false);
    assert.deepEqual(Array.from(ctx.currentMessages, m => m.id), ['m1', 'm2']);
  });
});

test('offline-chat.js 不拦截带 after 或 after_id 的向下分页请求', () => {
  const offlineJs = fs.readFileSync(path.join(STATIC, 'offline-chat.js'), 'utf8');
  const window = { AionOfflineChatRead: { onmessage: null, postMessage() {} } };
  vm.runInNewContext(offlineJs, { window, URL, setTimeout, clearTimeout });
  assert.equal(window.AionOfflineChat.handles('/api/conversations/c1/messages?limit=50&before=100'), true);
  assert.equal(window.AionOfflineChat.handles('/api/conversations/c1/messages?limit=50&after=100&after_id=m1'), false);
  assert.equal(window.AionOfflineChat.handles('/api/chatroom/rooms/r1/messages?limit=50&after=100'), false);
  assert.equal(window.AionOfflineChat.handles('/api/chatroom/rooms/r1/messages?limit=50&after_id=m1'), false);
});
