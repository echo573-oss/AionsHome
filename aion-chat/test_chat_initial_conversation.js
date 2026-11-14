'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const CHAT_JS = fs.readFileSync(path.join(__dirname, 'static', 'chat.js'), 'utf8');

function sourceBetween(startMarker, endMarker) {
  const start = CHAT_JS.indexOf(startMarker);
  const end = CHAT_JS.indexOf(endMarker, start);
  assert.notEqual(start, -1, `missing ${startMarker}`);
  assert.notEqual(end, -1, `missing ${endMarker}`);
  return CHAT_JS.slice(start, end);
}

async function runInit({ initialConversations, lastConversationId = null, apiOverride = () => undefined, search = '' }) {
  const requests = [];
  const storage = new Map();
  if (lastConversationId) storage.set('aion_last_conv', lastConversationId);
  const jumpCalls = [];

  const elements = new Map([
    ['modelSelect', { value: 'test-model' }],
    ['chatTitle', { textContent: 'Aion Chat' }],
    ['messages', { addEventListener() {} }],
    ['contextSlider', { value: '30' }],
    ['contextValue', { textContent: '' }],
    ['tempSlider', { value: '0.7' }],
    ['tempValue', { textContent: '' }],
    ['maxTokensSlider', { value: '0' }],
    ['maxTokensValue', { textContent: '' }],
    ['sendBtn', { disabled: true }],
  ]);

  let href = 'https://test.invalid/chat' + search;
  const history = {
    state: null,
    replaceState(state, _title, url) {
      this.state = state;
      href = new URL(url, 'https://test.invalid').href;
    },
  };

  const context = {
    models: [],
    privateModelReady: Promise.resolve(),
    worldBook: {},
    chatroomConfig: {},
    conversations: [],
    currentConvId: null,
    privateConversationLoadId: 0,
    privateMessageRevision: 0,
    sending: false,
    streamingAiId: null,
    currentMessages: [],
    msgDebugData: {},
    _heartWhisperMsgIds: new Set(),
    _heartWhisperContent: {},
    _memoryRecordMsgIds: new Set(),
    _memoryRecordContent: {},
    MSG_PAGE_SIZE: 50,
    location: {
      get href() { return href; },
      get search() { return new URL(href).search; },
      get pathname() { return new URL(href).pathname; },
      get hash() { return new URL(href).hash; },
    },
    history,
    URL,
    URLSearchParams,
    setTimeout,
    Notification: { permission: 'denied' },
    window: {},
    document: { getElementById: id => elements.get(id) || null },
    localStorage: {
      getItem: key => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, String(value)),
    },
    $: id => elements.get(id) || { value: '', textContent: '', addEventListener() {} },
    api: async (method, url, body) => {
      requests.push({ method, url, body });
      const overridden = apiOverride(method, url, body);
      if (overridden !== undefined) return overridden;
      if (method === 'GET' && url === '/api/models') {
        return [{ key: 'test-model', provider: 'openai' }];
      }
      if (method === 'GET' && url === '/api/worldbook') return {};
      if (method === 'GET' && url === '/api/chatroom/config') return {};
      if (method === 'GET' && url === '/api/conversations') return initialConversations;
      if (method === 'POST' && url === '/api/conversations') {
        return {
          id: 'conv-created',
          title: body.title,
          model: body.model,
          created_at: 1,
          updated_at: 1,
          message_count: 0,
        };
      }
      if (method === 'GET' && /\/messages\?limit=/.test(url)) return [];
      if (method === 'GET' && /\/api\/(heart-whispers|memories)\/by-conv\//.test(url)) return [];
      throw new Error(`unexpected request: ${method} ${url}`);
    },
    renderModelSelect() {},
    loadProactiveCompanionshipStatus: async () => {},
    privateIntimacyEnabled: () => false,
    applyPrivateIntimacyState() {},
    syncPrivateIntimacy() {},
    renderConvList() {},
    renderMessages() { context.renderCount = (context.renderCount || 0) + 1; },
    appliedHints: [],
    _applyHeartHint(id) { context.appliedHints.push(['heart', id]); },
    _applyMemoryHint(id) { context.appliedHints.push(['memory', id]); },
    setCurrentMessages(messages) { context.currentMessages = messages; },
    closeSidebar() {},
    connectWS() {},
    jumpToChatMessage(...args) { jumpCalls.push(args); },
    loadOlderMessages() {},
  };

  vm.createContext(context);
  const source = [
    sourceBetween('function consumeLaunchQueryParams', 'function escHtml'),
    sourceBetween('async function newConversation()', 'async function refreshCurrentConversationFromServer'),
  ].join('\n');
  vm.runInContext(`${source}\nthis.runInit = init;`, context);
  await context.runInit();

  return { context, requests, storage, jumpCalls };
}

test('an empty installation creates and selects its first conversation', async () => {
  const { context, requests, storage } = await runInit({ initialConversations: [] });

  assert.equal(context.currentConvId, 'conv-created');
  assert.equal(storage.get('aion_last_conv'), 'conv-created');
  assert.deepEqual(
    Array.from(context.conversations, conversation => conversation.id),
    ['conv-created'],
  );
  assert.equal(
    requests.filter(request => request.method === 'POST' && request.url === '/api/conversations').length,
    1,
  );
});

test('existing conversation displays without waiting for the model list', async () => {
  let releaseModels;
  let completed = false;
  const pending = runInit({
    initialConversations: [{ id: 'existing', title: 'Test', model: 'test-model' }],
    lastConversationId: 'existing',
    apiOverride(method, url) {
      if (url === '/api/models') return new Promise(resolve => { releaseModels = resolve; });
    },
  }).then(result => { completed = true; return result; });
  await new Promise(resolve => setImmediate(resolve));
  try { assert.equal(completed, true, 'message display cannot depend on the model list'); }
  finally { releaseModels([{ key: 'test-model' }]); await pending; }
});

test('an existing last conversation is selected without creating another one', async () => {
  const existing = {
    id: 'conv-existing',
    title: '现在的窗口',
    model: 'test-model',
    created_at: 1,
    updated_at: 2,
    message_count: 3,
  };
  const { context, requests } = await runInit({
    initialConversations: [existing],
    lastConversationId: existing.id,
  });

  assert.equal(context.currentConvId, existing.id);
  assert.equal(context.$('chatTitle').textContent, existing.title);
  assert.equal(
    requests.filter(request => request.method === 'POST' && request.url === '/api/conversations').length,
    0,
  );
});

test('a memory-library jump query is used once and then removed from the address', async () => {
  const source = {
    id: 'conv-source',
    title: '原文对话',
    model: 'test-model',
    created_at: 1,
    updated_at: 2,
    message_count: 3,
  };
  const later = {
    id: 'conv-later',
    title: '后来的对话',
    model: 'test-model',
    created_at: 3,
    updated_at: 4,
    message_count: 1,
  };
  const first = await runInit({
    initialConversations: [source, later],
    lastConversationId: later.id,
    search: '?conv=conv-source&msg=msg-42',
  });
  await new Promise(resolve => setTimeout(resolve, 120));

  assert.equal(first.context.currentConvId, source.id);
  assert.deepEqual(first.jumpCalls, [[source.id, 'msg-42']]);
  assert.equal(first.context.location.search, '');
  assert.equal(new URL(first.context.location.href).pathname, '/chat');

  const second = await runInit({
    initialConversations: [source, later],
    lastConversationId: later.id,
    search: first.context.location.search,
  });
  await new Promise(resolve => setTimeout(resolve, 120));
  assert.equal(second.context.currentConvId, later.id);
  assert.deepEqual(second.jumpCalls, []);
  assert.equal(second.context.location.search, '');
});

test('desktop opens before a pending chat initialization and remains on initialization failure', async () => {
  const opened = [];
  let rejectInit;
  const context = {
    location: { search: '' }, URLSearchParams,
    window: {},
    openSubPage: url => opened.push(url),
    init: () => new Promise((resolve, reject) => { rejectInit = reject; }),
    console: { warn() {} },
  };
  vm.createContext(context);
  vm.runInContext(sourceBetween('function startChatApp()', '// ── 摄像头/监控日志'), context);
  const initialized = context.startChatApp();
  assert.deepEqual(opened, ['/']);
  rejectInit(new Error('offline'));
  await initialized;
  assert.deepEqual(opened, ['/']);
});

function loadDesktopShell(search = '') {
  const html = fs.readFileSync(path.join(__dirname, 'static', 'chat.html'), 'utf8');
  const shell = html.match(/<script id="initial-desktop">([\s\S]*?)<\/script>/)[1];
  const classes = new Set();
  const frames = [];
  const overlay = { classList: {
    add: name => classes.add(name), remove: name => classes.delete(name),
    toggle: (name, enabled) => enabled ? classes.add(name) : classes.delete(name),
  } };
  const makeFrame = () => ({
    dataset: {}, style: {}, setAttribute() {},
    removeAttribute(name) { delete this[name]; },
    cloneNode() { const copy = makeFrame(); copy.dataset = { ...this.dataset }; return copy; },
    replaceWith(frame) { frames[frames.indexOf(this)] = frame; },
  });
  const context = {
    window: { AionSubPageNavigation: { show() {}, hide() {} } }, URL, URLSearchParams,
    location: { search, origin: 'https://test.invalid' },
    document: {
      createElement: makeFrame,
      getElementById: id => id === 'subPageOverlay' ? overlay : { appendChild: frame => frames.push(frame) },
    },
  };
  vm.createContext(context);
  vm.runInContext(shell, context);
  return { context, frames, classes };
}

test('HTML desktop shell supports navigation and native back before chat scripts load', () => {
  const { context, frames, classes } = loadDesktopShell();
  assert.equal(frames.length, 1);
  assert.equal(frames[0].src, 'https://test.invalid/');
  assert.equal(classes.has('show'), true);
  context.window.openSubPage('/settings');
  assert.equal(frames[0].src, 'https://test.invalid/settings');
  assert.equal(context.window.__aionStartupPage, '/settings');
  assert.equal(context.window.handleNativeBack(), 'handled');
  assert.equal(frames[0].src, 'https://test.invalid/');
  assert.equal(context.window.handleNativeBack(), 'dialog');
});

test('early shell lets a board close its paper before returning home', () => {
  const { context, frames } = loadDesktopShell('?page=%2Flounge-board');
  let paperOpen = true;
  frames[0].contentWindow = { handleLoungeBoardBack() {
    if (!paperOpen) return false;
    paperOpen = false;
    return true;
  } };
  assert.equal(context.window.handleNativeBack(), 'handled');
  assert.equal(paperOpen, false);
  assert.equal(frames[0].src, 'https://test.invalid/lounge-board');
  assert.equal(context.window.handleNativeBack(), 'handled');
  assert.equal(frames[0].src, 'https://test.invalid/');
});

test('native feature launch keeps all later navigation inside the shell', async () => {
  const destination = '/chatroom?room=room%20%26%3F%23';
  const { context, frames, classes } = loadDesktopShell('?page=' + encodeURIComponent(destination));
  assert.equal(frames[0].src, 'https://test.invalid' + destination);
  assert.equal(classes.has('show'), true);
  assert.equal(classes.has('home-subpage'), false);
  const opened = [];
  context.openSubPage = url => opened.push(url);
  context.init = async () => {};
  vm.runInContext(sourceBetween('function startChatApp()', '// ── 摄像头/监控日志'), context);
  await context.startChatApp();
  assert.deepEqual(opened, [destination]);
  // Home opens the next feature in this same padded shell after a command wakeup.
  for (const feature of ['/theater', '/settings', '/diary']) {
    context.window.openSubPage(feature);
    assert.equal(classes.has('home-subpage'), false);
    assert.equal(frames[0].src, 'https://test.invalid' + feature);
    assert.equal(context.window.handleNativeBack(), 'handled');
    assert.equal(frames[0].src, 'https://test.invalid/');
    assert.equal(context.window.handleNativeBack(), 'dialog');
  }
});

test('shell entry rejects external pages and recursive chat frames', () => {
  for (const page of ['https://external.invalid/', '/chat?page=%2Fchatroom']) {
    const { frames } = loadDesktopShell('?page=' + encodeURIComponent(page));
    assert.equal(frames[0].src, 'https://test.invalid/');
  }
});

test('chat startup preserves a destination already chosen on the early desktop', async () => {
  for (const target of ['/settings', '/chat']) {
    const opened = [];
    const context = {
      window: { __aionStartupPage: target },
      location: { search: '' }, URLSearchParams,
      openSubPage: url => opened.push(url), init: async () => {}, console,
    };
    vm.createContext(context);
    vm.runInContext(sourceBetween('function startChatApp()', '// ── 摄像头/监控日志'), context);
    await context.startChatApp();
    assert.deepEqual(opened, target === '/chat' ? [] : [target]);
  }
});

test('bootstrap requests start together and slow annotations do not block message display', async () => {
  const pending = new Map();
  const annotationResolvers = [];
  let finished = false;
  const initialization = runInit({
    initialConversations: [], lastConversationId: 'existing',
    apiOverride(method, url) {
      if (['/api/models', '/api/worldbook', '/api/conversations'].includes(url)) {
        return new Promise(resolve => pending.set(url, resolve));
      }
      if (/\/api\/(heart-whispers|memories)\/by-conv\//.test(url)) {
        return new Promise(resolve => annotationResolvers.push(resolve));
      }
    },
  }).then(result => { finished = true; return result; });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(pending.size, 3);
  pending.get('/api/models')([{ key: 'test-model' }]);
  pending.get('/api/worldbook')({});
  pending.get('/api/conversations')([{ id: 'existing', title: 'Test', model: 'test-model' }]);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(finished, true);
  assert.equal(annotationResolvers.length, 2);
  const { context } = await initialization;
  assert.equal(context.$('sendBtn').disabled, false);
  const rendersBeforeAnnotations = context.renderCount;
  annotationResolvers[0]([{ msg_id: 'message', content: 'heart' }]);
  annotationResolvers[1]([{ msg_id: 'message', content: 'memory' }]);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(context.renderCount, rendersBeforeAnnotations);
  assert.deepEqual(context.appliedHints, [['heart', 'message'], ['memory', 'message']]);
});

test('changeModel persists preferred model and newConversation uses it instead of current select value', async () => {
  const { context, requests, storage } = await runInit({
    initialConversations: [{ id: 'old-conv', title: 'Old', model: 'ChatGPT-5.6-Sol' }],
    lastConversationId: 'old-conv',
    apiOverride(method, url) {
      if (method === 'GET' && url === '/api/models') {
        return [
          { key: 'ChatGPT-5.6-Sol', provider: 'siwc' },
          { key: 'Codex-5.6-Sol', provider: 'codex_cli' },
        ];
      }
      if (method === 'PUT' && url.startsWith('/api/conversations/')) return { ok: true };
    },
  });

  vm.runInContext(sourceBetween('async function changeModel()', 'async function renameConv('), context);
  context.$('modelSelect').value = 'Codex-5.6-Sol';
  await context.changeModel();
  assert.equal(storage.get('aion_preferred_model'), 'Codex-5.6-Sol');

  // 模拟页面停留在另一个旧模型对话上，然后点击新建对话
  context.$('modelSelect').value = 'ChatGPT-5.6-Sol';
  await context.newConversation();

  const createReq = requests.find(r => r.method === 'POST' && r.url === '/api/conversations');
  assert.equal(createReq.body.model, 'Codex-5.6-Sol');
});

test('newConversation falls back to modelSelect value when preferred model is unavailable', async () => {
  const { context, requests, storage } = await runInit({
    initialConversations: [{ id: 'old-conv', title: 'Old', model: 'ChatGPT-5.6-Sol' }],
    lastConversationId: 'old-conv',
    apiOverride(method, url) {
      if (method === 'GET' && url === '/api/models') {
        return [{ key: 'ChatGPT-5.6-Sol', provider: 'siwc' }];
      }
    },
  });

  storage.set('aion_preferred_model', 'Removed-Model');
  context.$('modelSelect').value = 'ChatGPT-5.6-Sol';
  await context.newConversation();

  const createReq = requests.find(r => r.method === 'POST' && r.url === '/api/conversations');
  assert.equal(createReq.body.model, 'ChatGPT-5.6-Sol');
});
