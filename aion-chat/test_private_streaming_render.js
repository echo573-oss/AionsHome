'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const ROOT = __dirname;

function functionBlock(source, startMarker, endMarker) {
  const start = source.indexOf(startMarker);
  const end = source.indexOf(endMarker, start);
  assert.notEqual(start, -1, `missing ${startMarker}`);
  assert.notEqual(end, -1, `missing ${endMarker}`);
  return source.slice(start, end);
}

function createStreamingHarness() {
  const source = fs.readFileSync(path.join(ROOT, 'static', 'chat.js'), 'utf8');
  const schedulerSrc = functionBlock(
    source,
    'let _privateStreamRenderRaf = 0;',
    'function renderMessages',
  );
  const scrollSrc = functionBlock(
    source,
    'let _scrollBottomRaf = 0;',
    'function renderDebugBar',
  );

  let rafSeq = 0;
  const rafQueue = new Map();
  const domUpdates = [];
  const timings = [];
  const generation = { target: 'private', sentAt: 100, messageIds: new Set(['ai_1']), timing: {} };
  const messagesBox = {
    scrollHeight: 1200,
    scrollTop: 0,
    querySelector: () => null,
  };

  const context = {
    streamingAiId: 'ai_1',
    serverMessageIds: new Set(),
    currentMessages: [{ id: 'ai_1', role: 'assistant', content: '...' }],
    currentConvId: 'private',
    _chatControl: { active: generation },
    performance: { now: () => 345 },
    console: { info: line => timings.push(line) },
    _suppressScrollBottom: false,
    document: {
      getElementById: id => (id === 'm_ai_1' ? {
        id, querySelector: () => ({ textContent: domUpdates.at(-1)?.display }),
      } : null),
    },
    $: id => (id === 'messages' ? messagesBox : null),
    updatePrivateStreamingMessage: (msgId, display) => {
      domUpdates.push({ msgId, display });
    },
    requestAnimationFrame: fn => {
      const id = ++rafSeq;
      rafQueue.set(id, fn);
      return id;
    },
    cancelAnimationFrame: id => {
      rafQueue.delete(id);
    },
    setTimeout,
    clearTimeout,
  };
  vm.createContext(context);
  vm.runInContext(`${schedulerSrc}\n${scrollSrc}`, context);

  function flushNextFrame() {
    const callbacks = [...rafQueue.entries()];
    rafQueue.clear();
    for (const [, fn] of callbacks) fn();
    return callbacks.length;
  }

  return {
    context,
    domUpdates,
    timings,
    messagesBox,
    rafQueue,
    flushNextFrame,
  };
}

test('rapid streaming chunks coalesce into one DOM render and one scrollBottom rAF per frame', () => {
  const { context, domUpdates, messagesBox, rafQueue, flushNextFrame } = createStreamingHarness();

  let acc = '';
  for (let i = 1; i <= 50; i += 1) {
    acc += `字${i}`;
    if (i === 50) acc += '[MEMORY:记得买茶]<autonomy_state>hidden';
    context._schedulePrivateStreamingRender('ai_1', acc);
  }

  // 尚未到下一帧前，50 次 chunk 只挂了 1 个渲染回调，未反复触发重绘
  assert.equal(domUpdates.length, 0);
  assert.equal(rafQueue.size, 1);

  // 执行流渲染这一帧：应一次性渲染并请求 1 个 scrollBottom rAF
  assert.equal(flushNextFrame(), 1);
  assert.equal(domUpdates.length, 1);
  assert.ok(domUpdates[0].display.endsWith('字50'));
  assert.doesNotMatch(domUpdates[0].display, /MEMORY:|autonomy_state/);
  assert.equal(context.currentMessages[0].content, domUpdates[0].display);

  // scrollBottom 在这一帧也只排队 1 次，多次重复调用也合批
  context.scrollBottom();
  context.scrollBottom();
  assert.equal(rafQueue.size, 1);
  assert.equal(flushNextFrame(), 1);
  assert.equal(messagesBox.scrollTop, 1200);
});

test('private timing records the first rendered body once without logging its contents', () => {
  const { context, timings, flushNextFrame } = createStreamingHarness();
  context._schedulePrivateStreamingRender('ai_1', '[MEMORY:hidden]');
  flushNextFrame();
  assert.equal(timings.length, 0);
  context._schedulePrivateStreamingRender('ai_1', '可读正文');
  assert.equal(timings.length, 0);
  flushNextFrame();
  context._flushPrivateStreamingRender('ai_1', '后续正文');
  assert.deepEqual(timings, [
    '[reply-timing] private-text {"message_id":"ai_1","rendered_at_ms":345,"send_to_render_ms":245}',
  ]);
});

test('_flushPrivateStreamingRender renders buffered chunks once and cancels pending rAF', () => {
  const { context, domUpdates, messagesBox, rafQueue, flushNextFrame } = createStreamingHarness();

  context._schedulePrivateStreamingRender('ai_1', '片段一');
  context._schedulePrivateStreamingRender('ai_1', '片段一、片段二');
  assert.equal(rafQueue.size, 1);

  context._flushPrivateStreamingRender();
  assert.equal(domUpdates.length, 1);
  assert.equal(domUpdates[0].display, '片段一、片段二');
  // _flush 应取消原流式渲染帧；队列里只剩 scrollBottom() 排队的一帧滚动回调
  assert.equal(rafQueue.size, 1);

  // 执行剩余帧（scrollBottom）后应滚动到底部，且不应再重复渲染气泡
  flushNextFrame();
  assert.equal(rafQueue.size, 0);
  assert.equal(messagesBox.scrollTop, 1200);
  assert.equal(domUpdates.length, 1);
});

test('_cancelPrivateStreamingRender and serverMessageIds stop stale frames after finalize', () => {
  const { context, domUpdates, rafQueue, flushNextFrame } = createStreamingHarness();

  context._schedulePrivateStreamingRender('ai_1', '半截流式内容');
  assert.equal(rafQueue.size, 1);

  context._cancelPrivateStreamingRender('ai_1');
  assert.equal(rafQueue.size, 0);
  flushNextFrame();
  assert.equal(domUpdates.length, 0);

  // 若服务端终态已先落盘，_applyPrivateStreamingRender / _flush 也不应回写覆盖
  context.serverMessageIds.add('ai_1');
  context._flushPrivateStreamingRender('ai_1', '落后终态的内容');
  assert.equal(domUpdates.length, 0);
});
