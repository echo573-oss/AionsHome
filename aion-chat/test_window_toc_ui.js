'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = __dirname;
const STATIC = path.join(ROOT, 'static');

function makeElement(id = '', tagName = 'div') {
  const listeners = new Map();
  const classes = new Set();
  const attrs = new Map();
  const children = [];
  let rawInnerHtml = '';
  let classNameStr = '';

  const el = {
    id,
    tagName: tagName.toUpperCase(),
    textContent: '',
    value: '',
    type: '',
    placeholder: '',
    checked: false,
    disabled: false,
    scrollTop: 0,
    selectionStart: null,
    selectionEnd: null,
    _focused: false,
    _children: children,
    get innerHTML() {
      if (children.length > 0) {
        return children.map(c => c.innerHTML || '').join('');
      }
      return rawInnerHtml;
    },
    set innerHTML(val) {
      rawInnerHtml = String(val ?? '');
      children.length = 0;
    },
    get className() {
      return classNameStr;
    },
    set className(val) {
      classNameStr = String(val ?? '');
      classes.clear();
      for (const part of classNameStr.split(/\s+/).filter(Boolean)) {
        classes.add(part);
      }
    },
    classList: {
      add: c => classes.add(c),
      remove: c => classes.delete(c),
      toggle: (c, force) => (
        force === undefined
          ? (classes.has(c) ? (classes.delete(c), false) : (classes.add(c), true))
          : (force ? classes.add(c) : classes.delete(c), force)
      ),
      contains: c => classes.has(c),
    },
    setAttribute: (k, v) => attrs.set(k, String(v)),
    getAttribute: k => (attrs.has(k) ? attrs.get(k) : null),
    appendChild(child) {
      children.push(child);
      return child;
    },
    addEventListener(ev, fn) {
      if (!listeners.has(ev)) listeners.set(ev, []);
      listeners.get(ev).push(fn);
    },
    dispatch(ev, eventObj = {}) {
      for (const fn of listeners.get(ev) || []) {
        fn({ target: el, ...eventObj });
      }
    },
    click() {
      el.dispatch('click', {});
    },
    focus() {
      this._focused = true;
    },
    setSelectionRange(start, end) {
      this.selectionStart = start;
      this.selectionEnd = end;
    },
    querySelector(sel) {
      const matches = el.querySelectorAll(sel);
      return matches[0] || null;
    },
    querySelectorAll(sel) {
      const out = [];
      const visit = node => {
        for (const child of node._children || []) {
          if (matchesSelector(child, sel)) out.push(child);
          visit(child);
        }
      };
      visit(el);
      return out;
    },
  };
  return el;
}

function matchesSelector(node, sel) {
  if (!sel) return false;
  if (sel.startsWith('.')) {
    const cls = sel.slice(1);
    return node.classList?.contains?.(cls) || String(node.className || '').split(/\s+/).includes(cls);
  }
  if (sel.startsWith('[') && sel.endsWith(']')) {
    const attrName = sel.slice(1, -1);
    return node.getAttribute?.(attrName) !== null;
  }
  return false;
}

function makeDoc() {
  const doc = {
    activeElement: null,
    body: makeElement('body', 'body'),
    _byId: new Map(),
    getElementById: id => doc._byId.get(id) || null,
    createElement: tag => makeElement('', tag),
  };
  return doc;
}

test('window-toc.js parses cleanly without syntax errors', () => {
  const js = fs.readFileSync(path.join(STATIC, 'window-toc.js'), 'utf8');
  assert.doesNotThrow(() => new vm.Script(js, { filename: 'window-toc.js' }));
});

test('chat.html 和 chatroom.html 已接入侧栏纵向手风琴 TAB 与 window-toc 资源', () => {
  const chatHtml = fs.readFileSync(path.join(STATIC, 'chat.html'), 'utf8');
  const chatroomHtml = fs.readFileSync(path.join(STATIC, 'chatroom.html'), 'utf8');

  assert.match(chatHtml, /window-toc\.css\?v=\d{8}-[0-9a-f]{6}/);
  assert.match(chatHtml, /window-toc\.js\?v=\d{8}-[0-9a-f]{6}/);
  assert.match(chatHtml, /chat\.css\?v=\d{8}-[0-9a-f]{6}/);
  assert.match(chatHtml, /src="\/static\/chat\.js\?v=\d{8}-[0-9a-f]{6}"/);
  assert.match(chatHtml, /id="privateSidebarStack"/);
  assert.match(chatHtml, /id="privateListPane"/);
  assert.match(chatHtml, /id="privateTocPane"/);
  assert.match(chatHtml, /id="convList"/);

  assert.match(chatroomHtml, /window-toc\.css\?v=\d{8}-[0-9a-f]{6}/);
  assert.match(chatroomHtml, /window-toc\.js\?v=\d{8}-[0-9a-f]{6}/);
  assert.match(chatroomHtml, /chatroom\.css\?v=\d{8}-[0-9a-f]{6}/);
  assert.match(chatroomHtml, /src="\/static\/chatroom\.js\?v=\d{8}-[0-9a-f]{6}"/);
  assert.match(chatroomHtml, /id="chatroomSidebarStack"/);
  assert.match(chatroomHtml, /id="chatroomListPane"/);
  assert.match(chatroomHtml, /id="chatroomTocPane"/);
  assert.match(chatroomHtml, /class="room-tabs"/);
  assert.match(chatroomHtml, /id="roomList"/);

  for (const [html, prefix, logId] of [
    [chatHtml, 'private', 'sysLogBtn'],
    [chatroomHtml, 'chatroom', 'crSysLogBtn'],
  ]) {
    const stack = html.slice(html.indexOf(`id="${prefix}SidebarStack"`), html.indexOf('class="sidebar-home-link"'));
    assert.match(stack, /<section class="wtoc-pane" data-wtoc-pane="shortcuts">/);
    assert.ok(stack.indexOf('data-wtoc-pane="toc"') < stack.indexOf('data-wtoc-pane="shortcuts"'));
    assert.match(stack, new RegExp(`aria-controls="${prefix}ShortcutsBody" aria-expanded="false"`));
    assert.match(stack, /data-wtoc-pin-shortcuts aria-label="固定快捷入口" aria-pressed="false"/);
    assert.match(stack, new RegExp(`id="${prefix}ShortcutsBody"[\\s\\S]*<nav class="sidebar-footer"[\\s\\S]*id="${logId}"`));
  }
});

test('WindowTocUI 纵向 TAB 切换、拉取目录、过滤搜索（含中文输入法）与跳回原话行为正确', async () => {
  const js = fs.readFileSync(path.join(STATIC, 'window-toc.js'), 'utf8');
  const doc = makeDoc();
  const listHeader = makeElement();
  const tocHeader = makeElement();
  const listPane = makeElement('privateListPane');
  listPane.classList.add('is-open');
  listPane.querySelector = sel => (sel.includes('list') ? listHeader : null);
  const tocPane = makeElement('privateTocPane');
  tocPane.querySelector = sel => (sel.includes('toc') ? tocHeader : null);
  const shortcutsHeader = makeElement();
  const shortcutsPane = makeElement();
  shortcutsPane.querySelector = sel => (sel === '[data-wtoc-toggle="shortcuts"]' ? shortcutsHeader : null);
  const stack = makeElement('privateSidebarStack');
  stack.querySelector = sel => (sel === '[data-wtoc-pane="shortcuts"]' ? shortcutsPane : null);
  shortcutsHeader.setAttribute('aria-expanded', 'false');
  const tocBody = makeElement('privateTocBody');
  const listCount = makeElement('privateListCount');
  const tocCount = makeElement('privateTocCount');

  const requests = [];
  const jumps = [];
  let mobileClosed = false;

  const sandbox = {
    window: {},
    document: doc,
    console,
    Date,
    Set,
    Map,
    URLSearchParams,
    encodeURIComponent,
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(js, sandbox);

  const samplePayload = {
    ok: true,
    archive_order: false,
    state: { enabled: true },
    overflow_count: 5,
    remaining_to_trigger: 15,
    unindexed_older_count: 40,
    volumes: [],
    chapters: [
      {
        id: 'c1',
        chapter_no: 1,
        level: 0,
        parent_id: '',
        title: '早起买咖啡',
        summary: '买了冰美式并聊了天气。',
        start_msg_id: 'm1',
        start_ts: 1700000000,
        msg_count: 10,
        day_key: '2026-11-18',
      },
      {
        id: 'c2',
        chapter_no: 2,
        level: 0,
        parent_id: '',
        title: '讨论目录折叠',
        summary: '决定放左边侧栏。',
        start_msg_id: 'm20',
        start_ts: 1700090000,
        msg_count: 12,
        day_key: '2026-11-19',
      },
    ],
  };

  const ctrl = sandbox.window.WindowTocUI.mount({
    scopeType: 'private',
    stackEl: stack,
    listPaneEl: listPane,
    tocPaneEl: tocPane,
    tocBodyEl: tocBody,
    listCountEl: listCount,
    tocCountEl: tocCount,
    getScopeId: () => 'conv-1',
    getContextLimit: () => 30,
    fetcher: async (url) => {
      requests.push(url);
      if (url.includes('/jump')) return { ok: true, msg_id: 'm20' };
      return samplePayload;
    },
    onJump: async (msgId) => jumps.push(msgId),
    closeMobileSidebar: () => { mobileClosed = true; },
    notify: () => {},
  });

  ctrl.setListCount(4);
  assert.equal(listCount.textContent, '4');

  // 切换到目录 TAB 并加载数据
  ctrl.setScope('conv-1');
  await new Promise(resolve => setImmediate(resolve));
  tocHeader.click();
  await new Promise(resolve => setImmediate(resolve));

  assert.equal(listPane.classList.contains('is-open'), false);
  assert.equal(tocPane.classList.contains('is-open'), true);
  assert.equal(shortcutsPane.classList.contains('is-open'), false);
  assert.equal(shortcutsHeader.getAttribute('aria-expanded'), 'false');
  assert.equal(tocCount.textContent, '2');
  assert.match(tocBody.innerHTML, /讨论目录折叠/);
  assert.doesNotMatch(tocBody.innerHTML, /仅自己看/);
  assert.match(tocBody.innerHTML, /更早 40 条未编目/);

  const requestCount = requests.length;
  shortcutsHeader.click();
  assert.equal(shortcutsPane.classList.contains('is-open'), true);
  assert.equal(tocPane.classList.contains('is-open'), true);
  assert.equal(listPane.classList.contains('is-open'), false);
  assert.equal(shortcutsHeader.getAttribute('aria-expanded'), 'true');
  assert.equal(tocHeader.getAttribute('aria-expanded'), 'true');
  assert.equal(requests.length, requestCount);
  listHeader.click();
  assert.equal(shortcutsPane.classList.contains('is-open'), true);
  assert.equal(listPane.classList.contains('is-open'), true);
  tocHeader.click();
  await new Promise(resolve => setImmediate(resolve));
  shortcutsHeader.click();
  assert.equal(shortcutsPane.classList.contains('is-open'), false);
  assert.equal(tocPane.classList.contains('is-open'), true);

  // IME 组合输入期间绝不重建搜索框节点，也不会提前过滤打断拼音；compositionend 后再更新搜索过滤
  const searchNode = ctrl._searchInputEl;
  assert.ok(searchNode);
  searchNode.value = 'kafei';
  searchNode.dispatch('compositionstart', {});
  searchNode.dispatch('input', { isComposing: true });
  assert.equal(ctrl.searchQuery, '');
  assert.equal(ctrl._searchInputEl, searchNode);

  searchNode.value = '咖啡';
  searchNode.dispatch('compositionend', {});
  assert.equal(ctrl.searchQuery, '咖啡');
  assert.equal(ctrl._searchInputEl, searchNode);
  assert.equal(ctrl._filteredChapters().length, 1);
  assert.equal(ctrl._filteredChapters()[0].id, 'c1');

  // 点击章节跳回原话
  await ctrl.jumpChapter('c2');
  assert.deepEqual(jumps, ['m20']);
  assert.equal(mobileClosed, true);
  assert.ok(requests.some(u => u.includes('/api/window-toc/chapters/c2/jump')));
});

test('固定快捷入口后保持展开，刷新后恢复，取消固定后可单独收起', () => {
  const js = fs.readFileSync(path.join(STATIC, 'window-toc.js'), 'utf8');
  const values = new Map();
  const sandbox = {
    document: makeDoc(),
    localStorage: { getItem: k => values.get(k), setItem: (k, v) => values.set(k, v) },
    console,
  };
  sandbox.window = sandbox;
  vm.runInNewContext(js, sandbox);
  function mount(scopeType = 'private') {
    const stack = makeElement();
    const shortcuts = makeElement();
    const toc = makeElement();
    const header = makeElement();
    const pin = makeElement();
    stack.querySelector = selector => selector === '[data-wtoc-pane="shortcuts"]' ? shortcuts : null;
    shortcuts.querySelector = selector => selector === '[data-wtoc-pin-shortcuts]' ? pin : header;
    const ctrl = sandbox.WindowTocUI.mount({ scopeType, stackEl: stack, tocPaneEl: toc, tocBodyEl: makeElement() });
    return { ctrl, shortcuts, toc, header, pin };
  }

  const first = mount();
  first.header.click();
  first.pin.click();
  first.ctrl.switchPane('toc');
  assert.equal(first.pin.getAttribute('aria-pressed'), 'true');
  assert.equal(first.header.getAttribute('aria-disabled'), 'true');
  first.header.click();
  assert.equal(first.shortcuts.classList.contains('is-open'), true);
  assert.equal(first.toc.classList.contains('is-open'), true);

  const reloaded = mount();
  assert.equal(reloaded.shortcuts.classList.contains('is-open'), true);
  assert.equal(reloaded.pin.getAttribute('aria-pressed'), 'true');
  reloaded.pin.click();
  assert.equal(reloaded.header.getAttribute('aria-disabled'), 'false');
  assert.equal(reloaded.shortcuts.classList.contains('is-open'), true);
  reloaded.header.click();
  assert.equal(reloaded.shortcuts.classList.contains('is-open'), false);
  assert.equal(mount().shortcuts.classList.contains('is-open'), false);
});

test('阶段总览默认收起摘要与子章，并按原话结束时间与日期组一起倒序排列', async () => {
  const js = fs.readFileSync(path.join(STATIC, 'window-toc.js'), 'utf8');
  const sandbox = { document: makeDoc(), console };
  sandbox.window = sandbox;
  vm.runInNewContext(js, sandbox);

  const atNoon = day => new Date(`${day}T12:00:00`).getTime() / 1000;
  const chapter = (id, day, parent_id = '') => ({
    id, day_key: day, start_ts: atNoon(day), title: id, summary: id, msg_count: 5, parent_id,
  });
  const payload = {
    unindexed_older_count: 20,
    chapters: [
      chapter('旧阶段子章', '2026-11-14', 'old-volume'),
      chapter('较早的散章', '2026-11-16'),
      chapter('跨日阶段子章', '2026-11-15', 'recent-volume'),
      chapter('最近的散章', '2026-11-20'),
    ],
    volumes: [
      { id: 'old-volume', title: '旧阶段', summary: '旧阶段正文', start_ts: atNoon('2026-11-14') - 3600, end_ts: atNoon('2026-11-14'), updated_at: atNoon('2026-11-21') },
      { id: 'recent-volume', title: '跨日阶段', summary: '跨日阶段正文', start_ts: atNoon('2026-11-15'), end_ts: atNoon('2026-11-18') },
    ],
  };
  const ctrl = sandbox.WindowTocUI.mount({
    scopeType: 'chatroom',
    tocBodyEl: makeElement('toc'),
    getScopeId: () => 'room-1',
    fetcher: async () => payload,
  });
  await ctrl.refresh();
  const list = () => ctrl._listEl.innerHTML;
  assert.deepEqual(
    Array.from(list().matchAll(/data-wtoc-(?:day|volume)="([^"]+)"/g), m => m[1]),
    ['2026-11-20', 'recent-volume', '2026-11-16', 'old-volume']
  );
  assert.ok(list().indexOf('data-wtoc-volume="old-volume"') < list().indexOf('更早 20 条未编目'));
  assert.match(list(), /11月15日 12:00—11月18日 12:00<\/span>\s*<span>· 阶段总览/);
  assert.match(list(), /11月14日 11:00—12:00<\/span>\s*<span>· 阶段总览/);
  assert.match(list(), /data-wtoc-vol-toggle="old-volume" aria-expanded="false"/);
  assert.doesNotMatch(list(), /阶段正文|阶段子章/);

  // 模拟点击阶段总览的展开按钮。
  const root = makeElement();
  const toggle = root.appendChild(makeElement('toggle', 'button'));
  toggle.setAttribute('data-wtoc-vol-toggle', 'old-volume');
  ctrl._bindSubtreeEvents([root]);
  toggle.click();
  assert.match(list(), /data-wtoc-vol-toggle="old-volume" aria-expanded="true"/);
  assert.match(list(), /旧阶段正文/);
  assert.match(list(), /旧阶段子章/);
  assert.doesNotMatch(list(), /跨日阶段正文/);
  toggle.click();
  assert.doesNotMatch(list(), /旧阶段正文|旧阶段子章/);
});

test('WindowTocUI 错误态、stale/相邻合并限制、整理提示语、倒序补全与切窗防篡改', async () => {
  const js = fs.readFileSync(path.join(STATIC, 'window-toc.js'), 'utf8');
  const listPane = makeElement('privateListPane');
  const tocPane = makeElement('privateTocPane');
  const tocBody = makeElement('privateTocBody');
  const doc = makeDoc();

  const sandbox = {
    window: {},
    document: doc,
    console,
    Date,
    Set,
    Map,
    URLSearchParams,
    encodeURIComponent,
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(js, sandbox);

  let failRefresh = true;
  let nextTriggerRes = { ok: true, skipped: 'stale_snapshot' };
  let nextPayloadArchiveOrder = false;
  let resolveJump;
  let resolveModels;
  const postedUrls = [];
  const jumps = [];
  const notices = [];
  let mobileClosed = false;

  const ctrl = sandbox.window.WindowTocUI.mount({
    scopeType: 'private',
    stackEl: makeElement('privateSidebarStack'),
    listPaneEl: listPane,
    tocPaneEl: tocPane,
    tocBodyEl: tocBody,
    listCountEl: makeElement('privateListCount'),
    tocCountEl: makeElement('privateTocCount'),
    getScopeId: () => ctrl.scopeId || 'conv-1',
    fetcher: async (url, opts) => {
      if (url.includes('/api/window-toc?')) {
        if (failRefresh) throw new Error('网络超时');
        return {
          ok: true,
          archive_order: nextPayloadArchiveOrder,
          state: { enabled: true },
          overflow_count: 5,
          unindexed_older_count: 10,
          volumes: [],
          chapters: [
            {
              id: 'c1',
              chapter_no: 1,
              level: 0,
              parent_id: '',
              title: '第一章',
              summary: '旧摘要1',
              start_msg_id: 'm1',
              start_ts: 1700080000,
              msg_count: 5,
              day_key: '2026-11-19',
              status: 'stale',
            },
            {
              id: 'c2',
              chapter_no: 2,
              level: 0,
              parent_id: '',
              title: '第二章',
              summary: '摘要2',
              start_msg_id: 'm6',
              start_ts: 1700085000,
              msg_count: 5,
              day_key: '2026-11-19',
              status: 'active',
            },
            {
              id: 'c3',
              chapter_no: 3,
              level: 0,
              parent_id: '',
              title: '第三章',
              summary: '摘要3',
              start_msg_id: 'm11',
              start_ts: 1700090000,
              msg_count: 5,
              day_key: '2026-11-19',
              status: 'active',
            },
          ],
        };
      }
      if (url === '/api/window-toc/trigger') {
        return nextTriggerRes;
      }
      if (url.includes('/jump')) {
        return new Promise(resolve => { resolveJump = resolve; });
      }
      if (url.includes('/backfill/models')) {
        return new Promise(resolve => { resolveModels = resolve; });
      }
      postedUrls.push({ url, body: opts?.body || '' });
      return { ok: true };
    },
    onJump: async (msgId) => jumps.push(msgId),
    closeMobileSidebar: () => { mobileClosed = true; },
    notify: (msg) => notices.push(msg),
  });

  // 1) 加载失败显示明确错误与重试按钮，不伪装同步成功
  ctrl.setScope('conv-1');
  await new Promise(resolve => setImmediate(resolve));
  assert.match(tocBody.innerHTML, /目录加载失败/);
  assert.match(tocBody.innerHTML, /目录暂不可用/);
  assert.doesNotMatch(tocBody.innerHTML, /当前记录已与窗口同步/);

  // 2) 恢复成功后，列表滚动位置保留，stale 徽标展示
  failRefresh = false;
  await ctrl.refresh();
  assert.match(tocBody.innerHTML, /is-stale/);
  assert.match(tocBody.innerHTML, /原话已变动 · 暂不注入/);

  ctrl._listEl.scrollTop = 180;
  ctrl._renderTocBody();
  assert.equal(ctrl._listEl.scrollTop, 180);

  // 3) 手动整理返回 stale_snapshot / in_flight 时，不得伪报「已整理 0 条」
  notices.length = 0;
  nextTriggerRes = { ok: true, skipped: 'stale_snapshot' };
  await ctrl.triggerNow();
  assert.ok(notices.some(m => /作废/.test(m)));
  assert.ok(!notices.some(m => /已整理 0 条/.test(m)));

  notices.length = 0;
  nextTriggerRes = { ok: true, skipped: 'in_flight' };
  await ctrl.triggerNow();
  assert.ok(notices.some(m => /正在整理/.test(m)));
  assert.ok(!notices.some(m => /已整理 0 条/.test(m)));

  // 4) 非相邻章节（c1 + c3）禁止触发 AI 或手动合并
  notices.length = 0;
  ctrl.selectedIds = new Set(['c1', 'c3']);
  await ctrl.runAiMerge();
  assert.equal(postedUrls.length, 0);
  assert.ok(notices.some(m => /只能合并相邻/.test(m)));

  // 5) 倒序原档打开补全弹窗时不提供 last_7d 选项；含 stale 的相邻手动合并必须清空默认摘要
  let modalBody = '';
  ctrl._showModal = ({ bodyHtml }) => {
    modalBody = bodyHtml;
  };
  nextPayloadArchiveOrder = true;
  await ctrl.refresh();
  const bfArchivePromise = ctrl.openBackfillModal();
  resolveModels({ models: [{ key: 'fast-m', recommended: true }] });
  await bfArchivePromise;
  assert.doesNotMatch(modalBody, /last_7d/);

  ctrl.selectedIds = new Set(['c1', 'c2']);
  ctrl.openManualMergeModal();
  assert.match(modalBody, /重新填写合并后的摘要/);

  // 6) 切窗后重设滚动位置，jump / backfill 异步回归不得越权
  ctrl._listEl.scrollTop = 180;
  ctrl.setScope('conv-reset');
  assert.equal(ctrl._listEl.scrollTop, 0);

  const jumpPromise = ctrl.jumpChapter('c1');
  ctrl.setScope('conv-2');
  resolveJump({ ok: true, msg_id: 'm1', scope_id: 'conv-reset' });
  await jumpPromise;
  assert.deepEqual(jumps, []);
  assert.equal(mobileClosed, false);

  let modalShown = false;
  let capturedConfirm = null;
  ctrl._showModal = ({ onConfirm }) => {
    modalShown = true;
    capturedConfirm = onConfirm;
  };
  const bfPromise = ctrl.openBackfillModal();
  ctrl.setScope('conv-3');
  resolveModels({ models: [{ key: 'fast-m', recommended: true }] });
  await bfPromise;
  assert.equal(modalShown, false);
  assert.equal(postedUrls.length, 0);

  const bfOpenPromise = ctrl.openBackfillModal();
  resolveModels({ models: [{ key: 'fast-m', recommended: true }] });
  await bfOpenPromise;
  assert.equal(modalShown, true);
  ctrl.setScope('conv-4');
  await assert.rejects(() => capturedConfirm(makeElement()), /窗口已切换/);
  assert.equal(postedUrls.length, 0);
});

test('chat.js 和 chatroom.js 在二次 around 请求期间切窗会丢弃旧结果', async () => {
  const chatJs = fs.readFileSync(path.join(STATIC, 'chat.js'), 'utf8');
  const chatroomJs = fs.readFileSync(path.join(STATIC, 'chatroom.js'), 'utf8');

  const extractBlock = (src, startMarker, endMarker) => {
    const start = src.indexOf(startMarker);
    const end = src.indexOf(endMarker, start);
    assert.ok(start >= 0 && end > start, `未找到代码段: ${startMarker}`);
    return src.slice(start, end);
  };

  // 验证私聊 jumpToChatMessage
  const chatSnippet = extractBlock(chatJs, 'let _chatJumpSeq = 0;', 'window.jumpToGlobalSearchTarget');
  let resolveChatAround;
  let chatReplaced = false;
  const chatSandbox = {
    console,
    _suppressScrollBottom: false,
    currentConvId: 'conv-a',
    selectConv: async (id) => { chatSandbox.currentConvId = id; },
    setCurrentMessages: () => { chatReplaced = true; },
    hasMoreMessages: false,
    renderMessages: () => { chatReplaced = true; },
    requestAnimationFrame: fn => fn(),
    setTimeout: () => {},
    document: { getElementById: () => null },
    api: async () => new Promise(resolve => { resolveChatAround = resolve; }),
  };
  vm.createContext(chatSandbox);
  vm.runInContext(chatSnippet, chatSandbox);

  const pChat = chatSandbox.jumpToChatMessage('conv-a', 'm1');
  chatSandbox.currentConvId = 'conv-b';
  resolveChatAround([{ id: 'm1', content: 'old' }]);
  await pChat;
  assert.equal(chatReplaced, false);

  // 验证聊天室 jumpToChatSearchResult
  const roomSnippet = extractBlock(chatroomJs, 'let crSearchJumpReqSeq = 0;', 'let crSearchJumpToken = 0;');
  let resolveRoomAround;
  let roomReplaced = false;
  const roomSandbox = {
    console,
    currentRoom: { id: 'room-a' },
    messagesEl: { querySelector: () => null },
    crMsgSelector: id => `[data-id="${id}"]`,
    chatSearchMeta: { textContent: '' },
    oldestMsgTs: 999,
    noMoreMessages: false,
    loadingOlder: false,
    renderMessages: () => { roomReplaced = true; },
    closeChatSearch: () => {},
    crCenterSearchResult: async () => {},
    toast: () => {},
    setTimeout: () => {},
    api: async () => new Promise(resolve => { resolveRoomAround = resolve; }),
  };
  vm.createContext(roomSandbox);
  vm.runInContext(roomSnippet, roomSandbox);

  const pRoom = roomSandbox.jumpToChatSearchResult('cm1', 'room-a');
  roomSandbox.currentRoom = { id: 'room-b' };
  resolveRoomAround({ ok: true, messages: [{ id: 'cm1', created_at: 100 }], has_more_older: true });
  await pRoom;
  assert.equal(roomReplaced, false);
  assert.equal(roomSandbox.oldestMsgTs, 999);
});

test('openBackfillModal 遇重复补全 ok:false 时提示真实错误，且 WS 重连刷新目录', async () => {
  const js = fs.readFileSync(path.join(STATIC, 'window-toc.js'), 'utf8');
  const chatJs = fs.readFileSync(path.join(STATIC, 'chat.js'), 'utf8');
  const chatroomJs = fs.readFileSync(path.join(STATIC, 'chatroom.js'), 'utf8');

  const doc = makeDoc();
  const listPane = makeElement('pList');
  const tocPane = makeElement('pToc');
  const tocBody = makeElement('pBody');
  const modalBody = makeElement('wtocModalBody');
  const selModel = makeElement('wtocBackfillModel');
  selModel.value = 'm1';
  const selRange = makeElement('wtocBackfillRange');
  selRange.value = 'last_100';
  modalBody.querySelector = sel => (sel === '#wtocBackfillModel' ? selModel : (sel === '#wtocBackfillRange' ? selRange : null));

  const notices = [];
  let openedConfirm = null;
  const sandbox = {
    window: {},
    document: doc,
    console,
    Date,
    Set,
    Map,
    URLSearchParams,
    encodeURIComponent,
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(js, sandbox);

  const ctrl = sandbox.window.WindowTocUI.mount({
    scopeType: 'private',
    stackEl: makeElement('privateSidebarStack'),
    listPaneEl: listPane,
    tocPaneEl: tocPane,
    tocBodyEl: tocBody,
    listCountEl: makeElement('privateListCount'),
    tocCountEl: makeElement('privateTocCount'),
    getScopeId: () => 'conv-bf',
    notify: msg => notices.push(msg),
    fetcher: async (url) => {
      if (url.startsWith('/api/window-toc/backfill/models')) return { models: [{ key: 'm1', label: 'M1' }] };
      if (url === '/api/window-toc/backfill') return { ok: false, error: '该窗口正在补全历史目录' };
      return { chapters: [], state: { enabled: true }, unindexed_older_count: 10, backfill: { running: true } };
    },
  });
  ctrl._showModal = ({ onConfirm }) => { openedConfirm = onConfirm; };
  ctrl.scopeId = 'conv-bf';
  ctrl.payload = { chapters: [], state: { enabled: true }, unindexed_older_count: 10, backfill: {} };
  await ctrl.openBackfillModal();
  assert.equal(typeof openedConfirm, 'function');
  await openedConfirm(modalBody);
  assert.deepEqual(notices, ['该窗口正在补全历史目录']);
  assert.ok(!notices.includes('已开始后台补全历史目录'));

  assert.match(chatJs, /reconcilePrivateSync\(\);\s*\n\s*window\.WindowTocUI\?\.refresh\?\.\(\);/);
  assert.match(chatroomJs, /crReconcileSyncEvents\(\);\s*\n\s*window\.WindowTocUI\?\.refresh\?\.\(\);/);
});

test('WindowTocUI 3 档注入模式切换与详细模式 600 字编辑上限生效', async () => {
  const js = fs.readFileSync(path.join(STATIC, 'window-toc.js'), 'utf8');
  const doc = makeDoc();
  const listPane = makeElement('privateListPane');
  const tocPane = makeElement('privateTocPane');
  const tocBody = makeElement('privateTocBody');

  const sandbox = {
    window: {},
    document: doc,
    console,
    Date,
    Set,
    Map,
    URLSearchParams,
    encodeURIComponent,
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(js, sandbox);

  let curMode = 'standard';
  const stateUpdates = [];
  const notices = [];
  let modalBodyHtml = '';

  const ctrl = sandbox.window.WindowTocUI.mount({
    scopeType: 'private',
    stackEl: makeElement('privateSidebarStack'),
    listPaneEl: listPane,
    tocPaneEl: tocPane,
    tocBodyEl: tocBody,
    listCountEl: makeElement('privateListCount'),
    tocCountEl: makeElement('privateTocCount'),
    getScopeId: () => 'conv-mode',
    notify: msg => notices.push(msg),
    fetcher: async (url, opts) => {
      if (url === '/api/window-toc/state' && opts?.method === 'PATCH') {
        const body = JSON.parse(opts.body);
        stateUpdates.push(body);
        if (body.inject_mode) curMode = body.inject_mode;
        return { ok: true, enabled: true, inject_mode: curMode };
      }
      return {
        ok: true,
        state: { enabled: true, inject_mode: curMode },
        overflow_count: 0,
        unindexed_older_count: 0,
        volumes: [],
        chapters: [{
          id: 'ch_m1',
          chapter_no: 1,
          level: 0,
          parent_id: '',
          title: '辩论章节',
          summary: '简短初始摘要',
          edit_version: 'a'.repeat(64),
          start_msg_id: 'm1',
          start_ts: 1700000000,
          msg_count: 5,
          day_key: '2026-11-20',
          status: 'active',
        }],
      };
    },
  });

  await ctrl.refresh();
  assert.ok(ctrl._modeBarEl);
  assert.match(ctrl._modeBarEl.innerHTML, /class="wtoc-mode-btn active" data-wtoc-mode="standard"/);
  assert.match(ctrl._modeBarEl.innerHTML, /class="wtoc-mode-btn" data-wtoc-mode="detailed"/);
  assert.match(ctrl._modeBarEl.innerHTML, /class="wtoc-mode-btn" data-wtoc-mode="off"/);

  // 用真实绑定路径验证点击 [data-wtoc-mode="detailed"] 会调用 setInjectMode('detailed')
  const fakeDetBtn = makeElement('btnDet', 'button');
  fakeDetBtn.setAttribute('data-wtoc-mode', 'detailed');
  const fakeHost = makeElement('host');
  fakeHost.appendChild(fakeDetBtn);
  ctrl._bindSubtreeEvents([fakeHost]);
  fakeDetBtn.click();
  await new Promise(resolve => setTimeout(resolve, 10));

  assert.equal(stateUpdates.length, 1);
  assert.deepEqual(stateUpdates[0], { scope_type: 'private', scope_id: 'conv-mode', inject_mode: 'detailed' });
  assert.ok(!('enabled' in stateUpdates[0]));
  assert.match(ctrl._modeBarEl.innerHTML, /class="wtoc-mode-btn active" data-wtoc-mode="detailed"/);

  ctrl._showModal = ({ bodyHtml }) => { modalBodyHtml = bodyHtml; };
  ctrl.openEditModal('ch_m1');
  assert.match(modalBodyHtml, /id="wtocEditSummary" maxlength="600"/);

  await ctrl.setInjectMode('off');
  ctrl.openEditModal('ch_m1');
  assert.match(modalBodyHtml, /不注入，仅留侧栏查看/);

  const originalFetch = ctrl.fetcher;
  let payloadSent;
  let save;
  ctrl.fetcher = async (url, opts) => {
    if (url.endsWith('/chapters/ch_m1')) {
      payloadSent = JSON.parse(opts.body);
      return { ok: true };
    }
    return originalFetch(url, opts);
  };
  ctrl._showModal = ({ onConfirm }) => { save = onConfirm; };
  ctrl.openEditModal('ch_m1');
  await save({ querySelector: sel => ({ value: sel.endsWith('Title') ? '只改标题' : '简短初始摘要' }) });
  assert.deepEqual(payloadSent, { title: '只改标题', expected_version: 'a'.repeat(64) });
});

test('WindowTocUI 快速连点切换档位（off -> detailed -> off）在延迟回包下仍串行落盘最后意图且处理 ok:false', async () => {
  const js = fs.readFileSync(path.join(STATIC, 'window-toc.js'), 'utf8');
  const doc = makeDoc();
  const sandbox = {
    window: {},
    document: doc,
    console,
    Date,
    Set,
    Map,
    URLSearchParams,
    encodeURIComponent,
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(js, sandbox);

  let serverMode = 'off';
  const patchOrder = [];
  const notices = [];
  let releaseFirstPatch = null;
  let patchCount = 0;

  const ctrl = sandbox.window.WindowTocUI.mount({
    scopeType: 'chatroom',
    stackEl: makeElement('chatroomSidebarStack'),
    listPaneEl: makeElement('chatroomListPane'),
    tocPaneEl: makeElement('chatroomTocPane'),
    tocBodyEl: makeElement('chatroomTocBody'),
    listCountEl: makeElement('chatroomListCount'),
    tocCountEl: makeElement('chatroomTocCount'),
    getScopeId: () => 'room-race',
    notify: msg => notices.push(msg),
    fetcher: async (url, opts) => {
      if (url === '/api/window-toc/state' && opts?.method === 'PATCH') {
        const body = JSON.parse(opts.body);
        patchCount += 1;
        patchOrder.push(body.inject_mode);
        if (patchCount === 1) {
          await new Promise(resolve => { releaseFirstPatch = resolve; });
        }
        serverMode = body.inject_mode;
        return { ok: true, enabled: true, inject_mode: serverMode };
      }
      return {
        ok: true,
        state: { enabled: true, inject_mode: serverMode },
        overflow_count: 0,
        unindexed_older_count: 0,
        volumes: [],
        chapters: [
          {
            id: 'c1', chapter_no: 1, level: 0, parent_id: '', title: '章1',
            summary: '摘要1', start_msg_id: 'm1', start_ts: 1700000000, msg_count: 3, day_key: '2026-11-20', status: 'active',
          },
          {
            id: 'c2', chapter_no: 2, level: 0, parent_id: '', title: '章2',
            summary: '摘要2', start_msg_id: 'm2', start_ts: 1700000100, msg_count: 3, day_key: '2026-11-20', status: 'active',
          },
        ],
      };
    },
  });

  await ctrl.refresh();
  assert.match(ctrl._modeBarEl.innerHTML, /class="wtoc-mode-btn active" data-wtoc-mode="off"/);

  // off -> detailed（第一个 PATCH 悬停），立刻点回 off（必须在队列里续发 off）
  const p1 = ctrl.setInjectMode('detailed');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(patchOrder.length, 1);
  assert.equal(patchOrder[0], 'detailed');
  assert.ok(typeof releaseFirstPatch === 'function');

  const p2 = ctrl.setInjectMode('off');
  // 乐观高亮应立刻回到 off
  assert.match(ctrl._modeBarEl.innerHTML, /class="wtoc-mode-btn active" data-wtoc-mode="off"/);
  // 此时第一个 PATCH 尚未返回，不应并发发出第二个 PATCH
  assert.equal(patchOrder.length, 1);

  releaseFirstPatch();
  await Promise.all([p1, p2]);

  assert.deepEqual(patchOrder, ['detailed', 'off']);
  assert.equal(serverMode, 'off');
  assert.equal(ctrl.payload.state.inject_mode, 'off');
  assert.match(ctrl._modeBarEl.innerHTML, /class="wtoc-mode-btn active" data-wtoc-mode="off"/);
  assert.equal(notices[notices.length - 1], '已设为「不注入」：侧栏仍保留目录，不会发给 AI');

  // 手动合并框统一 600 字上限
  let mergeHtml = '';
  ctrl._showModal = ({ bodyHtml }) => { mergeHtml = bodyHtml; };
  ctrl.mergeMode = true;
  ctrl.selectedIds = new Set(['c1', 'c2']);
  ctrl.openManualMergeModal();
  assert.match(mergeHtml, /id="wtocMergeSummary" maxlength="600"/);

  // ok:false 回包不得报成功，并恢复服务端状态
  notices.length = 0;
  ctrl.fetcher = async (url, opts) => {
    if (url === '/api/window-toc/state' && opts?.method === 'PATCH') {
      return { ok: false, error: '保存失败示例' };
    }
    return {
      ok: true,
      state: { enabled: true, inject_mode: serverMode },
      overflow_count: 0,
      unindexed_older_count: 0,
      volumes: [],
      chapters: [],
    };
  };
  await ctrl.setInjectMode('detailed');
  assert.deepEqual(notices, ['保存失败示例']);
  assert.equal(ctrl.payload.state.inject_mode, 'off');
  assert.match(ctrl._modeBarEl.innerHTML, /class="wtoc-mode-btn active" data-wtoc-mode="off"/);

  const afterLostResponse = [];
  let rejectFirst;
  ctrl.fetcher = async (url, opts) => {
    if (url === '/api/window-toc/state' && opts?.method === 'PATCH') {
      const { inject_mode: mode } = JSON.parse(opts.body);
      afterLostResponse.push(mode);
      serverMode = mode;
      if (afterLostResponse.length === 1) {
        return new Promise((_, reject) => { rejectFirst = reject; });
      }
      return { ok: true, inject_mode: serverMode };
    }
    return { ok: true, state: { inject_mode: serverMode }, chapters: [] };
  };
  const pending = ctrl.setInjectMode('detailed');
  const finalOff = ctrl.setInjectMode('off');
  rejectFirst(new Error('请求回包丢失'));
  await Promise.all([pending, finalOff]);
  assert.deepEqual(afterLostResponse, ['detailed', 'off']);
  assert.equal(serverMode, 'off');
});
