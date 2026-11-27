const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const directorSource = fs.readFileSync(path.join(__dirname, 'static', 'theater-director.js'), 'utf8');
const directorCss = fs.readFileSync(path.join(__dirname, 'static', 'theater-director.css'), 'utf8');
const theaterHtml = fs.readFileSync(path.join(__dirname, 'static', 'theater.html'), 'utf8');

function createHarness(overrides = {}) {
  const fetches = [];
  const barState = {
    hidden: true,
    innerHTML: '',
    classes: new Set(),
    listeners: {},
    classList: {
      toggle(name, force) {
        if (force === undefined) {
          if (barState.classes.has(name)) barState.classes.delete(name);
          else barState.classes.add(name);
        } else if (force) {
          barState.classes.add(name);
        } else {
          barState.classes.delete(name);
        }
      },
      contains(name) { return barState.classes.has(name); },
    },
    addEventListener(type, fn) { barState.listeners[type] = fn; },
    querySelector(sel) {
      if (sel === '.director-dot') return { className: '' };
      if (sel === '.director-summary') return { textContent: '' };
      return null;
    },
  };
  const saveStateEl = { textContent: '', classList: { toggle() {} } };
  const textareaEl = {
    id: 'directorTextarea',
    value: '',
    selectionStart: 0,
    selectionEnd: 0,
    focus() { context.document.activeElement = textareaEl; },
    setSelectionRange() {},
  };
  const inputBoxEl = {
    insertAdjacentHTML(_pos, _html) { barMounted = true; },
  };
  let barMounted = false;

  const timers = new Map();
  let nextTimerId = 1;

  const context = {
    console,
    Date,
    RegExp,
    Set,
    Array,
    Number,
    Boolean,
    String,
    Object,
    Promise,
    JSON,
    encodeURIComponent,
    setTimeout(fn, ms) {
      const id = nextTimerId++;
      timers.set(id, { fn, ms });
      return id;
    },
    clearTimeout(id) { timers.delete(id); },
    document: {
      activeElement: null,
      querySelector(sel) {
        if (sel === '.input-box') return inputBoxEl;
        return null;
      },
      getElementById(id) {
        if (id === 'directorBar') return barMounted ? barState : null;
        if (id === 'directorSaveState') return saveStateEl;
        if (id === 'directorTextarea') return textareaEl;
        return null;
      },
    },
    fetch: async (url, opts) => {
      fetches.push({ url, opts, body: opts?.body ? JSON.parse(opts.body) : null });
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          director_note: opts?.body ? { ...JSON.parse(opts.body), updated_at: 123 } : {},
        }),
      };
    },
    window: {},
    currentConvId: 'c1',
    conversations: [
      { id: 'c1', title: '剧场一', director_note: { enabled: true, pov: '', length: '', speech: '', note: '' } },
      { id: 'c2', title: '剧场二', director_note: { enabled: true, pov: 'second', length: 'short', speech: '', note: '回到庄园' } },
    ],
    selectConv: async id => { context.currentConvId = id; },
    showToast() {},
    ...overrides,
  };
  vm.createContext(context);
  vm.runInContext(directorSource.replace('window.TheaterDirector =', 'globalThis.TheaterDirector ='), context);
  return {
    director: context.TheaterDirector,
    context,
    barState,
    textareaEl,
    saveStateEl,
    fetches,
    timers,
    flushTimers() {
      for (const [id, item] of [...timers.entries()]) {
        timers.delete(id);
        item.fn();
      }
    },
  };
}

test('normalize and buildSummary handle empty, active and paused notes', () => {
  const { director } = createHarness();
  assert.equal(director.buildSummary(null), '未设置（可快捷定人称 / 字数 / 氛围）');
  assert.equal(
    director.buildSummary({ enabled: false, pov: 'first', note: '气氛冷峻' }),
    '已暂停（本轮不夹带）'
  );
  const summary = director.buildSummary({
    enabled: true,
    pov: 'first',
    length: 'long',
    speech: 'hijack',
    note: 'Raymond 醋意很重但表面极度克制，暂时不心软',
  });
  assert.ok(summary.includes('第一人称'));
  assert.ok(summary.includes('1500–2200字'));
  assert.ok(summary.includes('适度抢话'));
  assert.ok(summary.includes('便签：'));
});

test('chip clicks save immediately and second click resets to default', async () => {
  const { director, barState, fetches, context } = createHarness();
  const chip = {
    dataset: { dirGroup: 'pov', dirVal: 'first' },
    closest(sel) { return sel === '[data-dir-group]' ? chip : null; },
  };
  await barState.listeners.click({ target: chip });
  assert.equal(director._state.draft.pov, 'first');
  assert.equal(fetches.length, 1);
  assert.equal(fetches[0].url, '/api/theater/conversations/c1/director-note');
  assert.equal(fetches[0].body.pov, 'first');
  assert.equal(context.conversations[0].director_note.pov, 'first');

  await barState.listeners.click({ target: chip });
  assert.equal(director._state.draft.pov, '');
  assert.equal(fetches.length, 2);
  assert.equal(fetches[1].body.pov, '');
});

test('debounced textarea edit flushes to the original convId before switching conversations', async () => {
  const { director, barState, fetches, context, timers } = createHarness();
  barState.listeners.input({ target: { id: 'directorTextarea', value: '切到暴雨夜庄园' } });
  assert.equal(timers.size, 1);
  assert.equal(fetches.length, 0);

  await context.selectConv('c2');
  assert.equal(timers.size, 0);
  assert.equal(fetches.length, 1);
  assert.equal(fetches[0].url, '/api/theater/conversations/c1/director-note');
  assert.equal(fetches[0].body.note, '切到暴雨夜庄园');

  assert.equal(context.currentConvId, 'c2');
  assert.equal(director._state.draft.pov, 'second');
  assert.equal(director._state.draft.note, '回到庄园');
});

test('remote sync skips overwriting while textarea is focused and updates when unfocused', () => {
  const { director, context, textareaEl } = createHarness();
  context.document.activeElement = textareaEl;
  context.conversations[0].director_note = { enabled: true, pov: 'third', length: '', speech: '', note: '远端覆盖' };
  director.sync(true);
  assert.equal(director._state.draft.pov, '');

  context.document.activeElement = null;
  director.sync(true);
  assert.equal(director._state.draft.pov, 'third');
  assert.equal(director._state.draft.note, '远端覆盖');
});

test('theater.html mounts versioned director assets and hides bar in novel mode', () => {
  assert.match(theaterHtml, /\/static\/theater-director\.css\?v=\d{8}-[0-9a-f]{6}/);
  assert.match(theaterHtml, /\/static\/theater-director\.js\?v=\d{8}-[0-9a-f]{6}/);
  assert.ok(directorCss.includes('.novel-mode .director-bar'));
});
