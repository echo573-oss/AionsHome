const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const mailboxSrc = fs.readFileSync(path.join(__dirname, 'static/memory-mailbox.js'), 'utf8');
const homeSrc = fs.readFileSync(path.join(__dirname, 'static/home.html'), 'utf8');
const chatSrc = fs.readFileSync(path.join(__dirname, 'static/chat.js'), 'utf8');
const chatroomSrc = fs.readFileSync(path.join(__dirname, 'static/chatroom.js'), 'utf8');

function sliceBetween(src, startMarker, endMarker) {
  const start = src.indexOf(startMarker);
  assert.notEqual(start, -1, `missing start marker: ${startMarker}`);
  const end = endMarker ? src.indexOf(endMarker, start) : src.length;
  assert.notEqual(end, -1, `missing end marker: ${endMarker}`);
  return src.slice(start, end);
}

function makeEl(id = '') {
  return {
    id,
    value: '',
    textContent: '',
    innerHTML: '',
    disabled: false,
    hidden: false,
    checked: false,
    style: {},
    dataset: {},
    attrs: {},
    focused: false,
    selected: false,
    open: true,
    closed: false,
    className: '',
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k]; },
    showModal() { this.open = true; this.closed = false; },
    close() { this.open = false; this.closed = true; },
    focus() { this.focused = true; },
    select() { this.selected = true; },
    setSelectionRange() {},
    listeners: {},
    addEventListener(type, handler) { this.listeners[type] = handler; },
  };
}

function buildMailboxHarness({ localStorage, windowOverrides = {} } = {}) {
  const elements = new Map();
  const getEl = id => {
    if (!elements.has(id)) elements.set(id, makeEl(id));
    return elements.get(id);
  };
  const chips = ['all', 'week', 'month', 'fact', 'important'].map(cat => {
    const el = makeEl(`chip-${cat}`);
    el.dataset = { cat };
    return el;
  });
  const pendingRequests = [];
  const fetchCalls = [];
  const loc = { href: 'http://local.test/memory-mailbox' };

  const ctx = vm.createContext({
    URLSearchParams,
    encodeURIComponent,
    Map,
    Set,
    Date,
    Math,
    Number,
    String,
    Boolean,
    JSON,
    Object,
    Array,
    Promise,
    setTimeout,
    clearTimeout,
    confirm: () => true,
    localStorage: localStorage || {
      _data: new Map(),
      getItem(k) { return this._data.has(k) ? this._data.get(k) : null; },
      setItem(k, v) { this._data.set(k, String(v)); },
      removeItem(k) { this._data.delete(k); },
    },
    location: loc,
    window: { parent: null, ...windowOverrides },
    document: {
      getElementById: id => getEl(id),
      querySelectorAll: sel => (sel === '#categoryChips .chip' ? chips : []),
      createElement: () => {
        let txt = '';
        return {
          set textContent(v) { txt = String(v); },
          get innerHTML() {
            return txt
              .replace(/&/g, '&amp;')
              .replace(/</g, '&lt;')
              .replace(/>/g, '&gt;')
              .replace(/"/g, '&quot;');
          },
        };
      },
    },
    fetch: (url, opts = {}) => {
      fetchCalls.push({ url, opts });
      return new Promise((resolve, reject) => pendingRequests.push({ url, opts, resolve, reject }));
    },
  });

  const code = sliceBetween(mailboxSrc, '  const CATEGORY_LABELS =', "  $('back').addEventListener");
  const exported = vm.runInContext(
    `${code}\n({ state, loadMailbox, handleAction, openForwardDialog, dispatchForwardTarget, openEditDialog, openSupersedeDialog, searchSupersedeCandidates, submitSupersede, closeSupersedeDialog });`,
    ctx,
  );
  Object.assign(ctx, exported);
  ctx.__test = { elements, getEl, pendingRequests, fetchCalls, location: loc };
  return ctx;
}

test('mailbox discards stale store responses and binds card actions to the card store (AH-20261118-09)', async () => {
  const ctx = buildMailboxHarness();
  const { pendingRequests, getEl } = ctx.__test;

  ctx.state.store = 'main';
  const mainLoad = ctx.loadMailbox();
  ctx.state.store = 'chatroom';
  const crLoad = ctx.loadMailbox();

  assert.equal(pendingRequests.length, 2);
  assert.ok(pendingRequests[0].url.startsWith('/api/memory-library/main/mailbox'));
  assert.ok(pendingRequests[1].url.startsWith('/api/memory-library/chatroom/mailbox'));

  // Fast chatroom response returns first; slow main response arrives late.
  pendingRequests[1].resolve({
    ok: true,
    json: async () => ({
      items: [{ id: 'cr-1', content: 'Lumi记忆', mailbox_category: 'week', review_state: '' }],
      total: 1, page: 1, limit: 20, pending_total: 1, confirmed_total: 0,
      counts: { week: 1, month: 0, fact: 0, important: 0 },
    }),
  });
  await crLoad;

  pendingRequests[0].resolve({
    ok: true,
    json: async () => ({
      items: [{ id: 'main-1', content: '岚记忆', mailbox_category: 'month', review_state: '' }],
      total: 1, page: 1, limit: 20, pending_total: 1, confirmed_total: 0,
      counts: { week: 0, month: 1, fact: 0, important: 0 },
    }),
  });
  await mainLoad;

  assert.deepEqual(Array.from(ctx.state.items, x => x.id), ['cr-1']);
  assert.equal(ctx.state.items[0]._store, 'chatroom');
  assert.ok(getEl('mailboxList').innerHTML.includes('data-store="chatroom"'));
  assert.ok(!getEl('mailboxList').innerHTML.includes('main-1'));

  // Even if state.items still held a main-tagged card after store toggled, action binds to item store.
  ctx.state.items = [{ id: 'main-legacy', _store: 'main', content: '岚卡', mailbox_category: 'fact', review_state: '' }];
  ctx.state.store = 'chatroom';
  const beforeActionIdx = pendingRequests.length;
  const actionPromise = ctx.handleAction('confirm', 'main-legacy', 'main');
  assert.equal(pendingRequests[beforeActionIdx].url, '/api/memory-library/main/main-legacy/mailbox-action');
  pendingRequests[beforeActionIdx].resolve({ ok: true, json: async () => ({ ok: true }) });
  // Follow-up loadMailbox triggered after confirm
  await new Promise(r => setImmediate(r));
  while (pendingRequests.length > beforeActionIdx + 1) {
    const req = pendingRequests.pop();
    req.resolve({ ok: true, json: async () => ({ items: [], total: 0, page: 1, limit: 20, counts: {} }) });
  }
  await actionPromise;
});

test('promoting a card to long-term saves it without signing for it', async () => {
  const ctx = buildMailboxHarness();
  const { getEl, pendingRequests } = ctx.__test;
  vm.runInContext(
    sliceBetween(mailboxSrc, "  $('editKind').addEventListener('change'", '  window.onAionSubPageVisibilityChanged'),
    ctx,
  );
  ctx.openEditDialog({ id: 'daily-card', content: '在公园散步', memory_kind: 'daily' }, 'main');
  assert.equal(getEl('saveEditBtn').textContent, '保存并签收');
  getEl('editKind').value = 'long_term';
  getEl('editKind').listeners.change();
  assert.equal(getEl('saveEditBtn').textContent, '保存，待签收');

  const save = getEl('editForm').listeners.submit({ preventDefault() {} });
  assert.equal(pendingRequests[0].url, '/api/memory-library/main/daily-card');
  const body = JSON.parse(pendingRequests[0].opts.body);
  assert.equal(body.memory_kind, 'long_term');
  assert.equal(body.confirm_review, false);
  pendingRequests[0].resolve({ ok: true, json: async () => ({ review_state: 'pending' }) });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(getEl('toast').textContent, '已标为长期重要，待签收');
  for (const req of pendingRequests.slice(1)) {
    req.resolve({ ok: true, json: async () => ({ items: [], total: 0, page: 1, limit: 20 }) });
  }
  await save;
});

test('forward dialog retains draft and stays open on storage failure; normal forward never auto-sends (AH-20261118-11)', () => {
  let parentClosed = 0;
  let parentOpened = null;
  const ctxFail = buildMailboxHarness({
    localStorage: {
      setItem() { throw new Error('QuotaExceededError'); },
      getItem() { return null; },
    },
    windowOverrides: {
      parent: {
        closeSubPage() { parentClosed++; },
        openSubPage(url) { parentOpened = url; },
      },
    },
  });
  // Force iframe parent !== window check cleanly
  ctxFail.window.parent = {
    closeSubPage() { parentClosed++; },
    openSubPage(url) { parentOpened = url; },
  };
  ctxFail.openForwardDialog({ id: 'm-1', content: '重要回忆', mailbox_category: 'important', mailbox_category_label: '长期重要', created_at: 1700000000 });
  const dlg = ctxFail.__test.getEl('forwardDialog');
  const txt = ctxFail.__test.getEl('forwardText');
  const errEl = ctxFail.__test.getEl('forwardError');
  const originalText = txt.value;

  ctxFail.dispatchForwardTarget('chat');
  assert.equal(dlg.open, true);
  assert.equal(dlg.closed, false);
  assert.equal(txt.value, originalText);
  assert.ok(errEl.textContent.length > 0);
  assert.equal(ctxFail.__test.location.href, 'http://local.test/memory-mailbox');
  assert.equal(parentClosed, 0);
  assert.equal(parentOpened, null);

  // Silent drop (setItem doesn't throw, but getItem returns null) also stays open cleanly.
  const ctxSilent = buildMailboxHarness({
    localStorage: { setItem() {}, getItem() { return null; } },
  });
  ctxSilent.openForwardDialog({ id: 'm-2', content: '静默丢弃测试', mailbox_category: 'week', created_at: 1700000000 });
  ctxSilent.dispatchForwardTarget('chatroom');
  assert.equal(ctxSilent.__test.getEl('forwardDialog').open, true);
  assert.ok(ctxSilent.__test.getEl('forwardError').textContent.length > 0);
  assert.equal(ctxSilent.__test.location.href, 'http://local.test/memory-mailbox');

  // Normal forward: verify chat.js & chatroom.js populate #input without triggering send.
  const sharedStorage = new Map();
  const ls = {
    setItem(k, v) { sharedStorage.set(k, String(v)); },
    getItem(k) { return sharedStorage.has(k) ? sharedStorage.get(k) : null; },
    removeItem(k) { sharedStorage.delete(k); },
  };
  const ctxOk = buildMailboxHarness({ localStorage: ls });
  ctxOk.openForwardDialog({ id: 'm-3', content: '去年海边散步', mailbox_category: 'month', created_at: 1700000000 });
  ctxOk.dispatchForwardTarget('chat');
  assert.equal(ctxOk.__test.getEl('forwardDialog').closed, true);
  assert.equal(ctxOk.__test.location.href, '/chat');

  let chatSent = 0;
  const chatInput = makeEl('input');
  const chatCtx = vm.createContext({
    localStorage: ls,
    Date,
    JSON,
    $: id => (id === 'input' ? chatInput : null),
    autoResize() {},
    sendMessage() { chatSent++; },
    window: { addEventListener() {} },
    document: { hidden: false },
  });
  vm.runInContext(
    sliceBetween(chatSrc, 'window.consumeForwardedMemoryDraft = function()', "window.addEventListener('focus'"),
    chatCtx,
  );
  assert.equal(chatCtx.window.consumeForwardedMemoryDraft(), true);
  assert.ok(chatInput.value.includes('去年海边散步'));
  assert.equal(chatSent, 0);
  assert.equal(ls.getItem('aion_memory_forward_draft'), null);

  // Repeat for chatroom standalone / iframe consumer
  ctxOk.openForwardDialog({ id: 'm-4', content: '聊天室草稿测试', mailbox_category: 'fact', created_at: 1700000000 });
  ctxOk.dispatchForwardTarget('chatroom');
  let crSent = 0;
  const crInput = makeEl('input');
  const crCtx = vm.createContext({
    localStorage: ls,
    Date,
    JSON,
    document: { getElementById: id => (id === 'input' ? crInput : null) },
    resizeInput() {},
    sendMessage() { crSent++; },
    window: { addEventListener() {} },
  });
  vm.runInContext(
    sliceBetween(chatroomSrc, '  window.consumeForwardedMemoryDraft = function()', "  window.addEventListener('focus'"),
    crCtx,
  );
  assert.equal(crCtx.window.consumeForwardedMemoryDraft(), true);
  assert.ok(crInput.value.includes('聊天室草稿测试'));
  assert.equal(crSent, 0);
  assert.equal(ls.getItem('aion_memory_forward_draft'), null);
});

test('home redraw preserves unread badge state without losing dot until next poll (AH-20261118-12)', async () => {
  const domBadges = new Map();
  const track = makeEl('appPagesTrack');
  const dots = makeEl('pageDots');
  const dock = makeEl('dock');

  function syncBadgesFromHtml(html) {
    domBadges.clear();
    const re = /class="badge-dot([^"]*)"\s+id="([^"]+)"/g;
    let m;
    while ((m = re.exec(html)) !== null) {
      const classes = new Set(m[1].trim().split(/\s+/).filter(Boolean));
      classes.add('badge-dot');
      domBadges.set(m[2], {
        classList: {
          toggle(cls, force) {
            if (force) classes.add(cls);
            else classes.delete(cls);
          },
          contains(cls) { return classes.has(cls); },
        },
      });
    }
  }

  Object.defineProperty(track, 'innerHTML', {
    get() { return this._h || ''; },
    set(v) { this._h = v; syncBadgesFromHtml(v); },
  });

  const ctx = vm.createContext({
    window: { innerWidth: 390, AionSkin: null, KitchenCards: null },
    document: {
      hidden: false,
      documentElement: { style: { setProperty() {} } },
      getElementById(id) {
        if (id === 'appPagesTrack') return track;
        if (id === 'pageDots') return dots;
        if (id === 'dock') return dock;
        return domBadges.get(id) || null;
      },
    },
    APPS: [
      { id: 'chat', name: '聊天', icon: '/chat.svg', url: '/chat', dock: true },
      { id: 'memory-mailbox', name: '记忆信箱', icon: '/memory-mailbox.svg', url: '/memory-mailbox' },
    ],
    PAGE_COLUMNS: 4,
    pageCapacity: 12,
    visiblePages: [0],
    pageCount: 1,
    pendingFocusPage: null,
    currentPage: 0,
    Math,
    Number,
    String,
    Boolean,
    Array,
    getRowsPerPage: () => 3,
    getVisiblePages: () => [0],
    makeCellMap: () => new Map([[0, { type: 'app', app: { id: 'memory-mailbox', name: '记忆信箱', icon: '/memory-mailbox.svg', url: '/memory-mailbox' } }]]),
    escapeAttr: s => String(s),
    updatePager() {},
    setInterval() {},
    fetch: async url => {
      if (url === '/api/memory-library/mailbox/unread') {
        return { json: async () => ({ count: 1, main: 1, chatroom: 0 }) };
      }
      return { json: async () => ({ has_unread: false }) };
    },
  });

  vm.runInContext(
    sliceBetween(homeSrc, 'const _homeBadgeState =', 'let localLayoutFromStorage')
      + sliceBetween(homeSrc, 'function renderApps()', 'function updatePager(')
      + sliceBetween(homeSrc, 'async function checkMomentsUnread()', 'checkRoomsUnread();'),
    ctx,
  );

  ctx.renderApps();
  assert.equal(domBadges.get('memoryMailboxBadge').classList.contains('show'), false);

  await ctx.checkMemoryMailboxUnread();
  assert.equal(domBadges.get('memoryMailboxBadge').classList.contains('show'), true);

  // Trigger layout/skin redraw; rendered HTML must keep .show!
  ctx.renderApps();
  assert.equal(domBadges.get('memoryMailboxBadge').classList.contains('show'), true);
});

test('mailbox supersede dialog isolates late searches, errors, and submits across close/target/store changes (AH-20261125-10)', async () => {
  const ctx = buildMailboxHarness();
  const { pendingRequests, getEl } = ctx.__test;

  // 1) Open dialog for card A in main, start candidate load + manual search, then close & open card B in chatroom
  const openA = ctx.openSupersedeDialog({ id: 'card-a', content: '新卡A', review_state: 'pending' }, 'main');
  const idxLoadA = pendingRequests.length - 1;
  pendingRequests[idxLoadA].resolve({
    ok: true,
    json: async () => ({ candidates: [] }),
  });
  await openA;

  getEl('supersedeSearchInput').value = '旧A';
  const searchA = ctx.searchSupersedeCandidates();
  const idxSearchA = pendingRequests.length - 1;

  ctx.closeSupersedeDialog();
  const openB = ctx.openSupersedeDialog({ id: 'card-b', content: '新卡B', review_state: 'confirmed' }, 'chatroom');
  const idxLoadB = pendingRequests.length - 1;
  pendingRequests[idxLoadB].resolve({
    ok: true,
    json: async () => ({ candidates: [{ id: 'cand-b', content: '候选B', match_reason: '语义接近', created_at: 1700000000 }] }),
  });
  await openB;
  assert.ok(getEl('supersedeList').innerHTML.includes('候选B'));

  // Late response from A search must NOT overwrite B's list or pool
  pendingRequests[idxSearchA].resolve({
    ok: true,
    json: async () => ({ items: [{ id: 'stale-a', content: '陈旧A结果', archive_state: 'active', created_at: 1700000000 }] }),
  });
  await searchA;
  assert.ok(getEl('supersedeList').innerHTML.includes('候选B'));
  assert.ok(!getEl('supersedeList').innerHTML.includes('陈旧A结果'));
  assert.equal(ctx.state.supersedePool.has('stale-a'), false);

  // 2) Late error on old search in same dialog after newer search cleared/succeeded must NOT write error
  getEl('supersedeSearchInput').value = '第一次失败';
  const badSearch = ctx.searchSupersedeCandidates();
  const idxBad = pendingRequests.length - 1;
  getEl('supersedeSearchInput').value = '第二次成功';
  const goodSearch = ctx.searchSupersedeCandidates();
  const idxGood = pendingRequests.length - 1;

  pendingRequests[idxGood].resolve({
    ok: true,
    json: async () => ({ items: [{ id: 'cand-b2', content: '新搜索B2', archive_state: 'active', created_at: 1700000000 }] }),
  });
  await goodSearch;
  pendingRequests[idxBad].reject(new Error('旧查询报错'));
  await badSearch;
  assert.equal(getEl('supersedeError').textContent, '');
  assert.ok(getEl('supersedeList').innerHTML.includes('新搜索B2'));

  // 3) Late submit error from closed dialog B must NOT clobber newly opened dialog C
  ctx.state.supersedePicked.add('cand-b2');
  const submitB = ctx.submitSupersede();
  const idxSubB = pendingRequests.length - 1;
  ctx.closeSupersedeDialog();

  const openC = ctx.openSupersedeDialog({ id: 'card-c', content: '新卡C', review_state: 'pending' }, 'main');
  const idxLoadC = pendingRequests.length - 1;
  pendingRequests[idxLoadC].resolve({
    ok: true,
    json: async () => ({ candidates: [{ id: 'cand-c', content: '候选C', match_reason: '主题接近', created_at: 1700000000 }] }),
  });
  await openC;

  pendingRequests[idxSubB].reject(new Error('B提交延迟失败'));
  await submitB;
  assert.equal(getEl('supersedeError').textContent, '');
  assert.equal(getEl('supersedeDialog').open, true);
  assert.equal(ctx.state.supersedeTarget.id, 'card-c');

  // 4) Late initial /supersede-candidates settle after manual search must NOT mix or clear search results (AH-20261125-10)
  const openD = ctx.openSupersedeDialog({ id: 'card-d', content: '新卡D', review_state: 'pending' }, 'main');
  const idxLoadD = pendingRequests.length - 1;
  getEl('supersedeSearchInput').value = '手动匹配D';
  const searchD = ctx.searchSupersedeCandidates();
  const idxSearchD = pendingRequests.length - 1;
  pendingRequests[idxSearchD].resolve({
    ok: true,
    json: async () => ({ items: [{ id: 'manual-d', content: '手动结果D', archive_state: 'active', created_at: 1700000000 }] }),
  });
  await searchD;
  assert.ok(getEl('supersedeList').innerHTML.includes('手动结果D'));

  pendingRequests[idxLoadD].resolve({
    ok: true,
    json: async () => ({ candidates: [{ id: 'init-d', content: '初始候选D', match_reason: '旧', created_at: 1700000000 }] }),
  });
  await openD;
  assert.ok(getEl('supersedeList').innerHTML.includes('手动结果D'));
  assert.ok(!getEl('supersedeList').innerHTML.includes('初始候选D'));
  // Subcase 6c: Clearing search input afterwards immediately surfaces the cached auto-candidate
  getEl('supersedeSearchInput').value = '';
  await ctx.searchSupersedeCandidates();
  assert.ok(getEl('supersedeList').innerHTML.includes('初始候选D'));

  // Even late initial candidate rejection must NOT wipe current manual search results
  const openE = ctx.openSupersedeDialog({ id: 'card-e', content: '新卡E', review_state: 'pending' }, 'main');
  const idxLoadE = pendingRequests.length - 1;
  getEl('supersedeSearchInput').value = '手动匹配E';
  const searchE = ctx.searchSupersedeCandidates();
  const idxSearchE = pendingRequests.length - 1;
  pendingRequests[idxSearchE].resolve({
    ok: true,
    json: async () => ({ items: [{ id: 'manual-e', content: '手动结果E', archive_state: 'active', created_at: 1700000000 }] }),
  });
  await searchE;
  pendingRequests[idxLoadE].reject(new Error('初始候选加载超时'));
  await openE;
  assert.ok(getEl('supersedeList').innerHTML.includes('手动结果E'));
  assert.equal(getEl('supersedeError').textContent, '');

  // 5) Late native dialog 'close' event arriving after dialog reopened (open===true) must NOT wipe current target
  const dlg = getEl('supersedeDialog');
  assert.equal(dlg.open, true);
  if (dlg.listeners && typeof dlg.listeners.close === 'function') {
    dlg.listeners.close();
  }
  assert.equal(ctx.state.supersedeTarget.id, 'card-e');

  // 6a) Empty search submitted while initial /supersede-candidates is still in flight still renders auto-candidates on resolve
  const openF = ctx.openSupersedeDialog({ id: 'card-f', content: '新卡F', review_state: 'pending' }, 'main');
  const idxLoadF = pendingRequests.length - 1;
  getEl('supersedeSearchInput').value = '';
  await ctx.searchSupersedeCandidates();
  assert.ok(getEl('supersedeList').innerHTML.includes('正在查找'));
  pendingRequests[idxLoadF].resolve({
    ok: true,
    json: async () => ({ candidates: [{ id: 'init-f', content: '自动候选F', match_reason: '高度相似', created_at: 1700000000 }] }),
  });
  await openF;
  assert.ok(getEl('supersedeList').innerHTML.includes('自动候选F'));
  assert.equal(getEl('supersedeError').textContent, '');

  // 6b) Non-empty search followed by clearing back to empty while initial GET is in flight renders auto-candidates & ignores late non-empty result
  const openG = ctx.openSupersedeDialog({ id: 'card-g', content: '新卡G', review_state: 'pending' }, 'main');
  const idxLoadG = pendingRequests.length - 1;
  getEl('supersedeSearchInput').value = '临时词';
  const searchG = ctx.searchSupersedeCandidates();
  const idxSearchG = pendingRequests.length - 1;
  getEl('supersedeSearchInput').value = '';
  await ctx.searchSupersedeCandidates();
  pendingRequests[idxLoadG].resolve({
    ok: true,
    json: async () => ({ candidates: [{ id: 'init-g', content: '自动候选G', match_reason: '主题接近', created_at: 1700000000 }] }),
  });
  await openG;
  assert.ok(getEl('supersedeList').innerHTML.includes('自动候选G'));
  pendingRequests[idxSearchG].resolve({
    ok: true,
    json: async () => ({ items: [{ id: 'late-g', content: '迟到临时词G', archive_state: 'active', created_at: 1700000000 }] }),
  });
  await searchG;
  assert.ok(getEl('supersedeList').innerHTML.includes('自动候选G'));
  assert.ok(!getEl('supersedeList').innerHTML.includes('迟到临时词G'));
});
