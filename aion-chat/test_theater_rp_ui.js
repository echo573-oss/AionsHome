const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const rpSource = fs.readFileSync(path.join(__dirname, 'static', 'theater-rp.js'), 'utf8');
const rpCss = fs.readFileSync(path.join(__dirname, 'static', 'theater-rp.css'), 'utf8');
const theaterHtml = fs.readFileSync(path.join(__dirname, 'static', 'theater.html'), 'utf8');

function createHarness(overrides = {}) {
  const fetches = [];
  const toasts = [];
  const backdropClasses = new Set();
  const storage = new Map(Object.entries(overrides.storage || {}));
  const elements = new Map();

  function makeEl(id, extra = {}) {
    const el = {
      id,
      value: '',
      hidden: false,
      disabled: false,
      innerHTML: '',
      textContent: '',
      style: {},
      files: [],
      listeners: {},
      classList: {
        add(c) { backdropClasses.add(c); },
        remove(c) { backdropClasses.delete(c); },
        contains(c) { return backdropClasses.has(c); },
      },
      addEventListener(type, fn) { el.listeners[type] = fn; },
      removeAttribute(name) { delete el[name]; },
      setAttribute(k, v) { el[k] = v; },
      getAttribute(k) { return el[k] ?? null; },
      insertAdjacentHTML() {},
      close() {},
      showModal() {},
      ...extra,
    };
    elements.set(id, el);
    return el;
  }

  const backdropEl = makeEl('theaterBackdrop');
  const sendBtnEl = makeEl('sendBtn');
  const contBtnEl = makeEl('theaterContinueBtn');
  const stopBtnEl = makeEl('theaterStopBtn', { hidden: true });
  const effSelEl = makeEl('theaterEffortSelect');
  makeEl('contextSlider', { value: '20' });
  makeEl('tempSlider', { value: '0.8' });
  makeEl('personaEditId', { value: '' });
  makeEl('rpAvatarRow');
  makeEl('rpAvatarPreview');
  makeEl('rpAvatarPlaceholder');
  makeEl('rpAvatarClearBtn');
  makeEl('rpBackdropToggle');
  makeEl('rpUserPersonasBtn');

  let renderedCount = 0;
  let convRenderedCount = 0;
  let selectedConv = null;

  const context = {
    console,
    Date,
    Number,
    Boolean,
    String,
    Array,
    Object,
    Promise,
    JSON,
    TextDecoder,
    encodeURIComponent,
    localStorage: {
      getItem: k => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    },
    conversations: overrides.conversations || [
      { id: 'c1', title: '夜访档案室', persona_id: 'p1', user_persona_id: '' },
    ],
    personas: overrides.personas || [
      { id: 'p1', name: 'Raymond', avatar: '/api/theater/personas/avatar/p1_abc.webp' },
    ],
    currentConvId: overrides.currentConvId !== undefined ? overrides.currentConvId : 'c1',
    currentPersonaId: overrides.currentPersonaId !== undefined ? overrides.currentPersonaId : 'p1',
    currentMessages: overrides.currentMessages || [
      { id: 'm1', conv_id: 'c1', role: 'user', content: '你好' },
    ],
    isStreaming: false,
    ttsVoice: '',
    showToast(msg) { toasts.push(msg); },
    renderMessages() { renderedCount += 1; },
    renderConvList() { convRenderedCount += 1; },
    async selectConv(id) {
      selectedConv = id;
      context.currentConvId = id;
    },
    async selectPersona(pid) { context.currentPersonaId = pid; },
    renderPersonaList() {},
    openPersonaModal() {},
    async savePersona() {},
    async deletePersona() {},
    async send() {},
    async regenerateMsg() {},
    scrollBottom() {},
    updateStreamingReasoning() {},
    updateStreamingBody() {},
    finishStreamingMessage(id) {
      const m = context.currentMessages.find(x => x.id === id);
      if (m) m._streaming = false;
    },
    window: {},
    document: {
      getElementById: id => elements.get(id) || null,
      querySelector(sel) {
        if (sel === '.chat-area') return { insertAdjacentHTML() {} };
        if (sel === '.input-row') return { insertAdjacentHTML() {} };
        if (sel === '.studio-menu-basics') return { insertAdjacentHTML() {} };
        if (sel === '.input-box') return null; // 手动触发 mount()
        if (sel === '#personaModalOverlay .persona-switcher') return { insertAdjacentHTML() {} };
        if (sel === 'body') return { insertAdjacentHTML() {} };
        return null;
      },
      querySelectorAll() { return []; },
    },
    fetch: async (url, opts) => {
      fetches.push({ url, opts });
      if (overrides.onFetch) return overrides.onFetch(url, opts);
      if (url === '/api/theater/rp-settings' && (!opts || opts.method === 'GET')) {
        return { ok: true, json: async () => ({ reasoning_effort: 'medium' }) };
      }
      if (url === '/api/theater/rp-settings' && opts?.method === 'PUT') {
        const body = JSON.parse(opts.body);
        return { ok: true, json: async () => ({ ok: true, reasoning_effort: body.reasoning_effort }) };
      }
      if (url === '/api/theater/user-personas' && (!opts || opts.method === 'GET')) {
        return {
          ok: true,
          json: async () => ({
            items: [{ id: 'up_1', name: '沈知', description: '调查员' }],
            bindings: { c1: 'up_1' },
          }),
        };
      }
      return { ok: true, json: async () => ({ ok: true }) };
    },
  };
  context.window = context;

  vm.runInNewContext(rpSource, context);
  return {
    rp: context.TheaterRP,
    context,
    fetches,
    toasts,
    elements,
    backdropEl,
    effSelEl,
    sendBtnEl,
    contBtnEl,
    stopBtnEl,
    getRenderedCount: () => renderedCount,
    getConvRenderedCount: () => convRenderedCount,
    getSelectedConv: () => selectedConv,
  };
}

function makeSseResponse(events) {
  const payload = events.map(ev => `data: ${JSON.stringify(ev)}\n\n`).join('');
  const bytes = Buffer.from(payload, 'utf8');
  let consumed = false;
  return {
    ok: true,
    body: {
      getReader() {
        return {
          async read() {
            if (consumed) return { done: true, value: undefined };
            consumed = true;
            return { done: false, value: bytes };
          },
        };
      },
    },
  };
}

test('getAssistantDisplay / getUserDisplay and backdrop sync', async () => {
  const h = createHarness();
  await h.rp.loadUserPersonas();

  const ai = h.rp.getAssistantDisplay();
  assert.equal(ai.name, 'Raymond');
  assert.equal(ai.avatar, '/api/theater/personas/avatar/p1_abc.webp');
  assert.equal(ai.hasCustomAvatar, true);

  const usr = h.rp.getUserDisplay();
  assert.equal(usr.name, '沈知');

  h.rp.syncBackdrop();
  assert.equal(h.backdropEl.classList.contains('is-active'), true);
  assert.match(h.backdropEl.style.backgroundImage, /p1_abc\.webp/);

  // 无绑定与无选定角色时回退默认展示，且关闭背景柔焦
  h.context.currentPersonaId = '';
  h.context.conversations[0].persona_id = '';
  h.context.conversations[0].user_persona_id = '';
  const fallbackAi = h.rp.getAssistantDisplay();
  assert.equal(fallbackAi.name, '🎭');
  assert.equal(fallbackAi.avatar, '/public/AIIcon.png');
  assert.equal(h.rp.getUserDisplay().name, '你');
  h.rp.syncBackdrop();
  assert.equal(h.backdropEl.classList.contains('is-active'), false);
});

test('rp-settings load and independent save do not leak elsewhere', async () => {
  const h = createHarness();
  h.rp.mount();
  await h.rp.loadRpSettings();
  assert.equal(h.rp._state.rpSettings.reasoning_effort, 'medium');

  await h.rp.saveReasoningEffort('high');
  assert.equal(h.rp._state.rpSettings.reasoning_effort, 'high');
  const putCall = h.fetches.find(f => f.url === '/api/theater/rp-settings' && f.opts?.method === 'PUT');
  assert.ok(putCall);
  assert.equal(JSON.parse(putCall.opts.body).reasoning_effort, 'high');
});

test('continueStream empty stop cleans placeholder, stopGeneration and forkFromMessage work', async () => {
  const h = createHarness({
    onFetch: async (url, opts) => {
      if (url === '/api/theater/conversations/c1/continue') {
        return makeSseResponse([
          { type: 'start', id: 'ai_cont_1', continue: true },
          { type: 'stopped', msg_id: 'ai_cont_1', empty: true, regenerate: false },
        ]);
      }
      if (url === '/api/theater/conversations/c1/stop') {
        return { ok: true, json: async () => ({ ok: true, stopped: true }) };
      }
      if (url === '/api/theater/conversations/c1/fork') {
        return {
          ok: true,
          json: async () => ({
            copied_messages: 1,
            conversation: { id: 'c_fork_1', title: '夜访档案室 · 分支', persona_id: 'p1', user_persona_id: 'up_1' },
          }),
        };
      }
      return { ok: true, json: async () => ({}) };
    },
  });

  await h.rp.continueStream();
  assert.equal(h.context.currentMessages.length, 1);
  assert.equal(h.context.isStreaming, false);
  assert.ok(h.toasts.includes('已停止生成'));

  // 正常续写流程与玩家马甲绑定
  const prevOnFetch = h.fetches.length;
  h.context.fetch = async (url, opts) => {
    h.fetches.push({ url, opts });
    if (url === '/api/theater/conversations/c1/continue') {
      return makeSseResponse([
        { type: 'start', id: 'ai_cont_ok', continue: true },
        { type: 'chunk', content: '窗外夜雨渐急。' },
        { type: 'debug', model: 'm1', msg_id: 'ai_cont_ok' },
      ]);
    }
    if (url === '/api/theater/conversations/c1/user-persona') {
      return { ok: true, json: async () => ({ ok: true, user_persona_id: 'up_1' }) };
    }
    if (url === '/api/theater/conversations/c1/stop') {
      return { ok: true, json: async () => ({ ok: true, stopped: true }) };
    }
    if (url === '/api/theater/conversations/c1/fork') {
      return {
        ok: true,
        json: async () => ({
          copied_messages: 1,
          conversation: { id: 'c_fork_1', title: '夜访档案室 · 分支', persona_id: 'p1', user_persona_id: 'up_1' },
        }),
      };
    }
    return { ok: true, json: async () => ({}) };
  };
  await h.rp.continueStream();
  assert.equal(h.context.currentMessages.length, 2);
  assert.equal(h.context.currentMessages[1]._streaming, false);
  assert.ok(h.fetches.length > prevOnFetch);

  await h.rp.bindConvUserPersona('c1', 'up_1');
  assert.equal(h.context.conversations[0].user_persona_id, 'up_1');
  assert.ok(h.getRenderedCount() >= 2);

  await h.rp.stopGeneration();
  assert.ok(h.fetches.some(f => f.url === '/api/theater/conversations/c1/stop'));

  const forked = await h.rp.forkFromMessage('m1');
  assert.equal(forked.id, 'c_fork_1');
  assert.equal(h.context.conversations[0].id, 'c_fork_1');
  assert.equal(h.getSelectedConv(), 'c_fork_1');
  assert.ok(h.getConvRenderedCount() >= 1);
});

test('theater.html and theater-rp.css contracts and asset version hashes', () => {
  // AI 与用户消息菜单均含 编辑 与 从这里分叉
  assert.match(theaterHtml, /<div class="msg-menu" id="menu_\$\{m\.id\}">[\s\S]*?<button onclick="editMsg\('\$\{m\.id\}'\)">编辑<\/button>[\s\S]*?forkFromMessage\('\$\{m\.id\}'\)">从这里分叉<\/button>/);

  // novel-mode 隐藏背景图与续写/停止按钮
  assert.match(rpCss, /\.novel-mode \.theater-backdrop\s*\{[\s\S]*?display:\s*none\s*!important;/);
  assert.match(rpCss, /\.novel-mode \.theater-continue-btn,\s*\.novel-mode \.theater-stop-btn\s*\{[\s\S]*?display:\s*none\s*!important;/);

  // 版本号 hash 与真实文件一致
  const expectedCssHash = crypto.createHash('sha256').update(rpCss).digest('hex').slice(0, 6);
  const expectedJsHash = crypto.createHash('sha256').update(rpSource).digest('hex').slice(0, 6);
  assert.ok(
    theaterHtml.includes(`/static/theater-rp.css?v=20261124-${expectedCssHash}`),
    `Expected CSS hash ${expectedCssHash} in theater.html`
  );
  assert.ok(
    theaterHtml.includes(`/static/theater-rp.js?v=20261124-${expectedJsHash}`),
    `Expected JS hash ${expectedJsHash} in theater.html`
  );
});
