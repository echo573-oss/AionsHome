// Behavioral checks for 按主题 frontend view & memory-library linked_topics integration.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const topicsSource = fs.readFileSync(path.join(__dirname, 'static/memory-topics.js'), 'utf8');
const librarySource = fs.readFileSync(path.join(__dirname, 'static/memory-library.js'), 'utf8');

function mountTopicsHarness() {
  const nodes = new Map();
  const el = id => {
    if (!nodes.has(id)) {
      nodes.set(id, {
        innerHTML: '',
        textContent: '',
        value: '',
        checked: true,
        disabled: false,
        open: false,
        dataset: {},
        setAttribute() {},
        querySelectorAll() { return []; },
        querySelector() { return null; },
        close() { this.open = false; },
        showModal() { this.open = true; },
      });
    }
    return nodes.get(id);
  };

  let store = 'main';
  let filter = 'all';
  let dialogTicket = 0;
  const requests = [];
  const notices = [];
  const jumped = [];
  const win = {};
  const ctx = vm.createContext({
    window: win,
    URLSearchParams,
    encodeURIComponent,
    confirm: () => true,
    el,
  });
  vm.runInContext(topicsSource, ctx);

  const view = win.MemoryTopicsView.createTopicsView({
    el,
    esc: s => String(s ?? ''),
    request: (method, url, body) => new Promise((resolve, reject) => {
      requests.push({ method, url, body, resolve, reject });
    }),
    notify: msg => notices.push(msg),
    modal: (title, body, actions) => {
      dialogTicket += 1;
      el('dialogTitle').textContent = title;
      el('dialogBody').innerHTML = body + '<p id="dialogError" class="dialog-error"></p>';
      el('dialogActions').innerHTML = actions || '';
      el('dialog').open = true;
      return dialogTicket;
    },
    isDialogTicketActive: t => Boolean(el('dialog').open && t === dialogTicket),
    dismissDialog: () => { dialogTicket += 1; el('dialog').open = false; },
    submitDialog: (_, fn) => fn(),
    day: () => '2026-11-27',
    getStore: () => store,
    getFilter: () => filter,
    isMobile: () => false,
    openDrawer() {},
    openMemoryDetail: id => jumped.push(id),
  });

  return {
    el,
    view,
    requests,
    notices,
    jumped,
    setStore: s => { store = s; },
    setFilter: f => { filter = f; },
  };
}

test('topics view discards stale store responses when switching store mid-flight', async () => {
  const h = mountTopicsHarness();
  const mainLoad = h.view.loadList();
  assert.equal(h.requests.length, 1);
  assert.ok(h.requests[0].url.includes('store=main'));

  h.setStore('chatroom');
  const crLoad = h.view.loadList();
  assert.equal(h.requests.length, 2);
  assert.ok(h.requests[1].url.includes('store=chatroom'));

  h.requests[1].resolve({
    items: [{ id: 'top_cr', name: 'Lumi书单', mode: 'collection', scope_mode: 'shared_per_store', enabled: true }],
  });
  await new Promise(r => setImmediate(r));
  // Auto-selected detail request for Lumi topic fires (requests[2]); resolve old main response first and detail next
  h.requests[0].resolve({
    items: [{ id: 'top_main', name: '岚书单', mode: 'collection', scope_mode: 'main', enabled: true }],
  });
  await mainLoad;
  if (h.requests[2]) {
    h.requests[2].resolve({
      topic: { id: 'top_cr', name: 'Lumi书单', mode: 'collection', scope_mode: 'shared_per_store' },
      store: 'chatroom',
      cards: [],
      inbox: [],
    });
  }
  await crLoad;
  assert.equal(h.view.local.topics[0].id, 'top_cr');
  assert.ok(h.el('list').innerHTML.includes('Lumi书单'));
  assert.ok(!h.el('list').innerHTML.includes('岚书单'));

  // Passing a topicId from another store / non-existent in current store must NOT trigger a detail fetch for it
  const foreignLoad = h.view.loadList('top_other_store');
  h.requests[3].resolve({ items: [{ id: 'top_cr', name: 'Lumi书单', mode: 'collection', scope_mode: 'shared_per_store', enabled: true }] });
  await new Promise(r => setImmediate(r));
  assert.ok(h.requests[4].url.includes('/top_cr/detail'));
  h.requests[4].resolve({
    topic: { id: 'top_cr', name: 'Lumi书单', mode: 'collection', scope_mode: 'shared_per_store' },
    store: 'chatroom',
    cards: [],
    inbox: [],
  });
  await foreignLoad;
});

test('topics view renders folded members and undo posts to store-scoped endpoint', async () => {
  const h = mountTopicsHarness();
  const loadPromise = h.view.loadList();
  h.requests[0].resolve({
    items: [{ id: 'top_1', name: '读书卡', mode: 'collection', scope_mode: 'shared_per_store', enabled: true, card_count: 1, member_count: 1, inbox_count: 0 }],
  });
  // Flush microtask so detail fetch runs
  await new Promise(r => setImmediate(r));
  assert.equal(h.requests.length, 2);
  h.requests[1].resolve({
    topic: { id: 'top_1', name: '读书卡', mode: 'collection', scope_mode: 'shared_per_store' },
    store: 'main',
    cards: [{
      id: 'tc_1',
      title: '读书卡',
      volume_index: 1,
      summary: '《三体》书评摘录',
      keywords: ['三体'],
      members: [{
        memory_id: 'wk_1',
        content: '上周晚上读《三体》',
        occurred_ts: 1700000000,
        is_calendar: true,
        source_status: 'valid',
      }],
    }],
    inbox: [],
  });
  await loadPromise;
  const detailHtml = h.el('detailBody').innerHTML;
  assert.ok(detailHtml.includes('《三体》书评摘录'));
  assert.ok(detailHtml.includes('日历摘录（只读保留原文）'));
  assert.ok(detailHtml.includes('data-undo-card="tc_1"'));
});

test('library renderDetail displays clickable linked_topics badges', () => {
  const nodes = new Map();
  const el = id => {
    if (!nodes.has(id)) nodes.set(id, { innerHTML: '', textContent: '' });
    return nodes.get(id);
  };
  const ctx = vm.createContext({
    state: {
      store: 'main',
      pane: 'source',
      detail: {
        item: { id: 'wk_2', content: '这周聊起读书', archive_state: 'active', period_kind: 'week', created_at: 1700000000 },
        related: [],
        originals: [],
        is_superseded: false,
        superseded_by_item: null,
        supersedes: [],
        linked_topics: [{ topic_id: 'top_books', name: '一起读过的书', mode: 'collection' }],
      },
    },
    names: { main: '岚' },
    el,
    esc: s => String(s ?? ''),
    periodLabel: () => '周摘要',
    stamp: () => '2026-11-27',
    kindLabel: () => '日常',
    keywords: () => '',
    day: () => '2026-11-27',
  });
  vm.runInContext(
    librarySource.slice(
      librarySource.indexOf('  function renderDetail()'),
      librarySource.indexOf('  async function loadSources'),
    ),
    ctx,
  );
  ctx.renderDetail();
  const html = el('detailBody').innerHTML;
  assert.ok(html.includes('data-jump-topic="top_books"'));
  assert.ok(html.includes('一起读过的书'));
});

test('same-store switch from memories to topics ignores late timeline list response (AH-20261127-04)', async () => {
  const nodes = new Map();
  const el = id => {
    if (!nodes.has(id)) {
      nodes.set(id, {
        innerHTML: '',
        textContent: '',
        value: '',
        hidden: false,
        open: false,
        disabled: false,
        classList: { add() {}, remove() {} },
        setAttribute() {},
        removeAttribute() {},
        querySelectorAll() { return []; },
        querySelector() { return null; },
        close() { this.open = false; },
        showModal() { this.open = true; },
      });
    }
    return nodes.get(id);
  };
  const pending = [];
  const win = {};
  vm.runInContext(topicsSource, vm.createContext({ window: win, URLSearchParams, encodeURIComponent, confirm: () => true, el }));
  const ctx = vm.createContext({
    state: { store: 'main', view: 'memories', filter: 'all', page: 1, limit: 20, selected: null, detail: null },
    listRequest: 0,
    detailRequest: 0,
    sourceRequest: 0,
    dialogRequest: 0,
    searchTimer: null,
    topicsController: null,
    innerWidth: 1024,
    URLSearchParams,
    params: new URLSearchParams(),
    window: win,
    el,
    esc: s => String(s ?? ''),
    base: () => '/api/memory-library/main',
    endpoint: id => `/api/memory-library/main/${id}`,
    request: (method, url) => new Promise((resolve, reject) => pending.push({ method, url, resolve, reject })),
    clearTimeout() {},
    renderControls() {},
    restoreSnapshot: () => false,
    saveSnapshot() {},
    renderList() { el('list').innerHTML = 'TIMELINE_LIST'; },
    closeDetail() {},
    openDetail(id) { pending.push({ url: `/detail/${id}` }); },
    notify() {},
    modal: (title, body, actions) => { el('dialogTitle').textContent = title; el('dialogBody').innerHTML = body; el('dialogActions').innerHTML = actions || ''; el('dialog').open = true; return ++ctx.dialogRequest; },
    dismissDialog() {},
    submitDialog() {},
    day: () => '2026-11-27',
    status() {},
  });
  vm.runInContext(
    librarySource.slice(
      librarySource.indexOf('  async function loadList('),
      librarySource.indexOf('  function closeDetail()'),
    ),
    ctx,
  );

  // Start slow timeline fetch in memories view, then switch same store to topics
  const memLoad = ctx.loadList();
  ctx.state.view = 'topics';
  const topicsLoad = ctx.loadList();
  await new Promise(r => setImmediate(r));
  pending[1].resolve({ items: [{ id: 'top_live', name: '实时主题', mode: 'collection', scope_mode: 'shared_per_store', enabled: true }] });
  await new Promise(r => setImmediate(r));
  pending[2].resolve({ topic: { id: 'top_live', name: '实时主题', mode: 'collection', scope_mode: 'shared_per_store' }, cards: [], inbox: [] });
  await topicsLoad;
  assert.ok(el('list').innerHTML.includes('实时主题'));

  // Late timeline list arrives now — must NOT overwrite topics list or open /detail/old
  const reqCountBeforeLate = pending.length;
  pending[0].resolve({ items: [{ id: 'old_mem_1', content: '陈旧时间线' }], total: 1, page: 1 });
  await memLoad;
  assert.ok(el('list').innerHTML.includes('实时主题'));
  assert.ok(!el('list').innerHTML.includes('TIMELINE_LIST'));
  assert.equal(pending.length, reqCountBeforeLate);
});

test('cancelling preview/scan and opening topic editor ignores late responses & errors (AH-20261127-05)', async () => {
  const h = mountTopicsHarness();
  const load = h.view.loadList();
  h.requests[0].resolve({
    items: [{ id: 'top_1', name: '读书', mode: 'collection', scope_mode: 'shared_per_store', enabled: true }],
  });
  await new Promise(r => setImmediate(r));
  h.requests[1].resolve({
    topic: { id: 'top_1', name: '读书', mode: 'collection', scope_mode: 'shared_per_store' },
    store: 'main',
    cards: [],
    inbox: [],
  });
  await load;

  // Trigger scan modal, capture handle/requests[2], then simulate opening topic editor (replacing dialog + deleting scan DOM)
  const scanBtn = {};
  const topicEditBtn = {};
  // Invoke preview directly via topics hook or trigger UI by mocking el('scanResultsWrap') removal
  const win = {};
  const nodes = new Map();
  const el = id => nodes.get(id) || null;
  const ensure = id => {
    if (!nodes.has(id)) nodes.set(id, { innerHTML: '', textContent: '', value: '', open: false, disabled: false, setAttribute() {}, querySelectorAll() { return []; }, querySelector() { return null; }, close() { this.open = false; }, showModal() { this.open = true; } });
    return nodes.get(id);
  };
  ['list', 'count', 'detailBody', 'detailTitle', 'edit', 'delete', 'dialog', 'dialogTitle', 'dialogBody', 'dialogActions', 'dialogError', 'topicScanBtn', 'topicEditBtn', 'topicDisableBtn', 'topicMergeInbox', 'topicDismissInbox', 'scanRunBtn', 'scanMarkDoneBtn', 'scanNextBtn', 'scanResultsWrap', 'scanQueryInput', 'cancelPreview', 'commitPreview', 'cancelTopicEdit', 'saveTopicEdit'].forEach(ensure);

  let ticket = 0;
  const reqs = [];
  vm.runInContext(topicsSource, vm.createContext({ window: win, URLSearchParams, encodeURIComponent, confirm: () => true, el }));
  const v = win.MemoryTopicsView.createTopicsView({
    el,
    esc: s => String(s ?? ''),
    request: (m, u) => new Promise((resolve, reject) => reqs.push({ m, u, resolve, reject })),
    notify() {},
    modal: (title, body, actions) => {
      ticket += 1;
      ensure('dialogTitle').textContent = title;
      ensure('dialogBody').innerHTML = body;
      ensure('dialogActions').innerHTML = actions || '';
      ensure('dialogError').textContent = '';
      ensure('dialog').open = true;
      return ticket;
    },
    isDialogTicketActive: t => Boolean(ensure('dialog').open && t === ticket),
    dismissDialog: () => { ticket += 1; ensure('dialog').open = false; },
    submitDialog: (_, fn) => fn(),
    day: () => '2026-11-27',
    getStore: () => 'main',
    getFilter: () => 'all',
    isMobile: () => false,
    openDrawer() {},
    openMemoryDetail() {},
  });

  const pLoad = v.loadList();
  reqs[0].resolve({ items: [{ id: 'top_1', name: '读书', mode: 'collection', scope_mode: 'shared_per_store', enabled: true }] });
  await new Promise(r => setImmediate(r));
  reqs[1].resolve({ topic: { id: 'top_1', name: '读书', mode: 'collection', scope_mode: 'shared_per_store' }, store: 'main', cards: [], inbox: [{ link_id: 'lnk_1', content: '碎片1', keywords: [] }] });
  await pLoad;

  // Open scan modal -> simulate switching to editor (which replaces scan DOM nodes and deletes scanResultsWrap)
  const scanModalPromise = ensure('topicScanBtn').onclick();
  nodes.delete('scanResultsWrap');
  ensure('topicEditBtn').onclick();
  assert.equal(ensure('dialogTitle').textContent, '编辑主题');

  // Late scan failure/success must NOT throw on missing scanResultsWrap or change editor
  reqs[2].reject(new Error('过期扫描超时'));
  await scanModalPromise;
  assert.equal(ensure('dialogTitle').textContent, '编辑主题');
  assert.equal(ensure('dialogError').textContent, '');

  // Open preview modal -> switch to topic editor -> late preview resolve & reject must NOT overwrite editor or dialogError
  const prevOkPromise = ensure('topicMergeInbox').onclick();
  ensure('topicEditBtn').onclick();
  reqs[3].resolve({ title: '过期预览标题', summary: '过期预览正文', keywords: [], members: [], inbox_items: [] });
  await prevOkPromise;
  assert.equal(ensure('dialogTitle').textContent, '编辑主题');

  const prevErrPromise = ensure('topicMergeInbox').onclick();
  ensure('topicEditBtn').onclick();
  reqs[4].reject(new Error('过期预览报错'));
  await prevErrPromise;
  assert.equal(ensure('dialogTitle').textContent, '编辑主题');
  assert.equal(ensure('dialogError').textContent, '');
});
