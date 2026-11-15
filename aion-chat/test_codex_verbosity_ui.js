'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

test('private chat and chatroom pages expose codex_verbosity selector and wire API sync', () => {
  const chatHtml = fs.readFileSync(path.join(__dirname, 'static', 'chat.html'), 'utf8');
  const chatJs = fs.readFileSync(path.join(__dirname, 'static', 'chat.js'), 'utf8');
  const chatroomHtml = fs.readFileSync(path.join(__dirname, 'static', 'chatroom.html'), 'utf8');
  const chatroomJs = fs.readFileSync(path.join(__dirname, 'static', 'chatroom.js'), 'utf8');

  assert.match(chatHtml, /id="codexVerbositySelect"[^>]*onchange="syncCodexVerbosity\(\)"/);
  for (const val of ['low', 'medium', 'high']) {
    assert.match(chatHtml, new RegExp(`id="codexVerbositySelect"[\\s\\S]*<option value="${val}"`));
    assert.match(chatroomHtml, new RegExp(`id="setCodexVerbosity"[\\s\\S]*<option value="${val}"`));
  }
  assert.match(chatHtml, /chat\.js\?v=20261114-codex-verbosity/);
  assert.match(chatroomHtml, /chatroom\.js\?v=20261114-codex-verbosity/);

  assert.match(chatJs, /\/api\/settings\/codex_verbosity/);
  assert.match(chatroomJs, /setCodexVerbosity/);
  assert.match(chatroomJs, /\/api\/settings\/codex_verbosity/);
});

test('chat.js codex_verbosity helpers normalize, sync, and prevent stale refresh overwrite', async () => {
  const chatJs = fs.readFileSync(path.join(__dirname, 'static', 'chat.js'), 'utf8');
  const start = chatJs.indexOf('const CODEX_VERBOSITY_LEVELS =');
  const end = chatJs.indexOf('async function syncTemperature()', start);
  assert.ok(start >= 0 && end > start, 'expected codex_verbosity helper block in chat.js');

  const storage = new Map();
  const selectEl = { value: 'high' };
  const apiCalls = [];
  let resolveGet;

  const ctx = {
    document: {
      getElementById: (id) => (id === 'codexVerbositySelect' ? selectEl : null),
    },
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    },
    api: (method, url, body) => {
      apiCalls.push({ method, url, body });
      if (method === 'GET' && url === '/api/settings') {
        return new Promise((resolve) => {
          resolveGet = resolve;
        });
      }
      return Promise.resolve({ ok: true });
    },
    console,
  };

  vm.runInNewContext(chatJs.slice(start, end), ctx);

  assert.equal(ctx.normalizeCodexVerbosityValue('invalid'), 'high');
  assert.equal(ctx.normalizeCodexVerbosityValue(' LOW '), 'low');

  ctx.applyCodexVerbosityUi('medium');
  assert.equal(selectEl.value, 'medium');

  const refreshPromise = ctx.refreshCodexVerbosityFromServer();
  selectEl.value = 'low';
  await ctx.syncCodexVerbosity();

  resolveGet({ codex_verbosity: 'high' });
  await refreshPromise;

  assert.equal(selectEl.value, 'low');
  assert.equal(storage.get('aion_codex_verbosity'), 'low');
  assert.deepEqual(JSON.parse(JSON.stringify(apiCalls[1])), {
    method: 'PUT',
    url: '/api/settings/codex_verbosity',
    body: { codex_verbosity: 'low' },
  });
});
