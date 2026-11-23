const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, 'static', 'theater-preset.js'), 'utf8');

function loadPreset(overrides = {}) {
  const context = {
    console,
    Date,
    RegExp,
    Set,
    Array,
    Number,
    Boolean,
    String,
    CSS: { escape: s => s },
    document: {
      body: { classList: { contains: () => false } },
      querySelector() { return null; },
      getElementById() { return null; },
    },
    fetch: async () => ({ ok: true, json: async () => ({ presets: [], model_defaults: {}, rules: [] }) }),
    window: {},
    personas: [{ id: 'p1', name: '白鸦' }],
    currentPersonaId: 'p1',
    currentConvId: 'c1',
    conversations: [{ id: 'c1', model: 'm1', preset_id: '' }],
    currentMessages: [],
    ...overrides,
  };
  vm.createContext(context);
  vm.runInContext(source.replace('window.TheaterPreset =', 'globalThis.TheaterPreset ='), context);
  return { preset: context.TheaterPreset, context };
}

test('formatDisplay applies markdown_only and dual-side rules while ignoring prompt_only and disabled', () => {
  const { preset, context } = loadPreset();
  const m0 = { id: 'm0', role: 'assistant', content: '<thinking>旧思考</thinking>坏词。' };
  const m1 = { id: 'm1', role: 'user', content: '“你好废话”' };
  const m2 = { id: 'm2', role: 'assistant', content: '<thinking>新思考</thinking>【隐藏】{{char}}来了' };
  context.currentMessages = [m0, m1, m2];

  const rules = [
    {
      id: 'r1', name: '去思考', find_regex: '/<thinking>[\\s\\S]*?<\\/thinking>/gi',
      replace_string: '', trim_strings: [], placement: [2],
      disabled: false, markdown_only: true, prompt_only: false,
      min_depth: 0, max_depth: 1, scope: 'global', preset_id: '',
    },
    {
      id: 'r2', name: '出站专清', find_regex: '/【隐藏】/g',
      replace_string: '', trim_strings: [], placement: [2],
      disabled: false, markdown_only: false, prompt_only: true,
      min_depth: null, max_depth: null, scope: 'global', preset_id: '',
    },
    {
      id: 'r3', name: '用户引号修剪', find_regex: '/“([^”]+)”/g',
      replace_string: '「$1」', trim_strings: ['废话'], placement: [1],
      disabled: false, markdown_only: false, prompt_only: false,
      min_depth: null, max_depth: null, scope: 'global', preset_id: '',
    },
    {
      id: 'r4', name: '停用规则', find_regex: '/坏词/g',
      replace_string: '好词', trim_strings: [], placement: [2],
      disabled: true, markdown_only: true, prompt_only: false,
      min_depth: null, max_depth: null, scope: 'global', preset_id: '',
    },
    {
      id: 'r5', name: '非法正则容错', find_regex: '/[unclosed/',
      replace_string: 'x', trim_strings: [], placement: [2],
      disabled: false, markdown_only: true, prompt_only: false,
      min_depth: null, max_depth: null, scope: 'global', preset_id: '',
    },
  ];

  // m0 depth=2 超出 r1 max_depth=1，且 r4 停用
  assert.equal(preset.formatDisplay(m0.content, m0, undefined, rules), '<thinking>旧思考</thinking>坏词。');
  // m1 placement=1 命中且 trim_strings 生效
  assert.equal(preset.formatDisplay(m1.content, m1, undefined, rules), '「你好」');
  // m2 depth=0 去除思考，但保留 prompt_only 的 【隐藏】
  assert.equal(preset.formatDisplay(m2.content, m2, undefined, rules), '【隐藏】{{char}}来了');
  // 原对象 content 绝不被修改
  assert.equal(m2.content, '<thinking>新思考</thinking>【隐藏】{{char}}来了');
});

test('esc helper escapes HTML special characters in preset and rule labels', () => {
  const { preset } = loadPreset();
  const out = preset._esc('<script>alert("1")</script>&\'');
  assert.doesNotMatch(out, /<script>/);
  assert.equal(out, '&lt;script&gt;alert(&quot;1&quot;)&lt;/script&gt;&amp;&#39;');
});
