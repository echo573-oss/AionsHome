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
      el('dialogTitle').textContent = title;
      el('dialogBody').innerHTML = body;
      el('dialogActions').innerHTML = actions || '';
      el('dialog').open = true;
      return 1;
    },
    dismissDialog: () => { el('dialog').open = false; },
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
