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

test('ECMA-262 capture group replacement matches native JS String.prototype.replace', () => {
  const { preset } = loadPreset();
  const nativeCases = [
    ['12', '/(12)/g', /(12)/g, '$10', '120'],
    ['12', '/(12)/g', /(12)/g, '$01', '12'],
    ['12', '/(12)/g', /(12)/g, '$0', '$0'],
    ['12', '/(12)/g', /(12)/g, '$00', '$00'],
    ['12', '/(12)/g', /(12)/g, '$2', '$2'],
    ['12', '/(12)/g', /(12)/g, '$20', '$20'],
    ['12', '/(12)(x)?/g', /(12)(x)?/g, '[$2|$20]', '[|0]'],
    ['abcdefghij', '/(a)(b)(c)(d)(e)(f)(g)(h)(i)(j)/g', /(a)(b)(c)(d)(e)(f)(g)(h)(i)(j)/g, '$10-$01', 'j-a'],
    ['12', '/(12)/g', /(12)/g, '$$10', '$10'],
    ['ab', '/b*/g', /b*/g, 'X', 'XaXX'],
  ];

  for (const [input, findRegex, nativeRe, replaceStr, expected] of nativeCases) {
    assert.equal(input.replace(nativeRe, replaceStr), expected);
    const out = preset.applyRegexRule(input, { find_regex: findRegex, replace_string: replaceStr });
    assert.equal(out, expected);
  }

  // {{match}} containing $1 must not be re-interpreted as capture group 1
  const macroOut = preset.applyRegexRule('价格$1', {
    find_regex: '/价格(\\$1)/g',
    replace_string: '【{{match}}|$1】',
  });
  assert.equal(macroOut, '【价格$1|$1】');
});

test('checkRegexSafety and applyRegexRuleWithMeta enforce safety boundaries and execution budgets', () => {
  const { preset, context } = loadPreset();

  for (const bad of ['/(a+)+/', '/(a|aa)+/', '/([a-z]+)*$/', '/(a)\\1/', '/a{5000}/', '/.*.*/']) {
    assert.ok(preset.checkRegexSafety(bad), `expected unsafe: ${bad}`);
  }
  for (const good of ['/<thinking>[\\s\\S]*?<\\/thinking>/gi', '/(foo|bar)+/g', '/“([^”]+)”/g']) {
    assert.equal(preset.checkRegexSafety(good), null, `expected safe: ${good}`);
  }

  const many = 'a'.repeat(600);
  const repRes = preset.applyRegexRuleWithMeta(
    many,
    { find_regex: '/a/g', replace_string: 'b' },
    {},
    { maxReplacements: 100 },
  );
  assert.equal(repRes.skipped, true);
  assert.equal(repRes.output, many);

  const outRes = preset.applyRegexRuleWithMeta(
    'aaaa',
    { find_regex: '/a/g', replace_string: 'X'.repeat(50) },
    {},
    { maxOutputChars: 120 },
  );
  assert.equal(outRes.skipped, true);
  assert.equal(outRes.output, 'aaaa');

  const msg = { id: 'm_skip', role: 'assistant', content: 'a'.repeat(550) };
  context.currentMessages = [msg];
  const displayOut = preset.formatDisplay(msg.content, msg, 0, [
    {
      id: 'rx_over_budget',
      name: '超限规则',
      find_regex: '/a/g',
      replace_string: 'b',
      placement: [2],
      markdown_only: true,
      prompt_only: false,
    },
  ]);
  assert.equal(displayOut, msg.content);
  assert.equal(preset._state.lastRegexSkipNotices.length, 1);
  assert.match(preset._state.lastRegexSkipNotices[0].reason, /上限/);

  // 匹配内受控时钟递增与步数预算中断：必须在扫完 2000 字符之前提前中止并返回原文
  let clockTicks = 0;
  const fakeClock = () => {
    clockTicks += 1;
    return clockTicks;
  };
  const longBenign = `${'x'.repeat(2000)}hello`;
  const midDeadlineRes = preset.applyRegexRuleWithMeta(
    longBenign,
    { find_regex: '/hello/g', replace_string: 'world' },
    {},
    { timeBudgetMs: 50, nowMs: fakeClock },
  );
  assert.equal(midDeadlineRes.skipped, true);
  assert.equal(midDeadlineRes.output, longBenign);
  assert.equal(clockTicks < 200, true);

  const stepAbortRes = preset.applyRegexRuleWithMeta(
    longBenign,
    { find_regex: '/hello/g', replace_string: 'world' },
    {},
    { maxSteps: 100 },
  );
  assert.equal(stepAbortRes.skipped, true);
  assert.equal(stepAbortRes.output, longBenign);

  // 直接验证 PikeVM 运行经典回溯型模式 /(a+)+b/ 为线性时间，且支持前瞻、明确拒绝后行断言
  const evilRe = preset.compilePikeRegex('/(a+)+b/');
  const t0 = Date.now();
  const evilSearch = evilRe.runSearch(`${'a'.repeat(3000)}c`);
  assert.equal(evilSearch.match, null);
  assert.equal(Date.now() - t0 < 500, true);

  assert.ok(preset.checkRegexSafety('/(?<=foo)bar/'));
  assert.ok(preset.checkRegexSafety('/(?=x+END)./'));
  assert.equal(
    preset.applyRegexRule('foo bar', { find_regex: '/(?!foo)b[a-z]+/g', replace_string: 'X' }),
    'foo X',
  );

  // 有界前瞻在线性步数内完成（2k/4k 倍增比 <= 2.1）
  const boundedLa = preset.compilePikeRegex('/(?=x{1,16}END)./');
  const la1k = boundedLa.runSearch('x'.repeat(1000), 0, { maxSteps: null, clock: () => 0 }).steps;
  const la2k = boundedLa.runSearch('x'.repeat(2000), 0, { maxSteps: null, clock: () => 0 }).steps;
  const la4k = boundedLa.runSearch('x'.repeat(4000), 0, { maxSteps: null, clock: () => 0 }).steps;
  assert.equal(la2k < 2.05 * la1k, true);
  assert.equal(la4k < 2.05 * la2k, true);

  // 与原生 JS RegExp 对照：ECMA-262 重复捕获清零与 /u 标志按码点步进
  const parityCases = [
    ['aba', '/(a(b)?)+/', /(a(b)?)+/, '<$2>'],
    ['ab', '/(a(b)?)+/', /(a(b)?)+/, '<$2>'],
    ['a', '/(a?)*/', /(a?)*/, '<$1>'],
    ['a', '/(a?){1,2}/', /(a?){1,2}/, '<$1>'],
    ['a', '/(a?){2}/', /(a?){2}/, '<$1>'],
    ['ab', '/(?:(a)|(b))+/', /(?:(a)|(b))+/, '$1|$2'],
    ['😀', '/./gu', /./gu, 'X'],
    ['a😀b', '/a.b/u', /a.b/u, 'OK'],
    ['😀', '/\\ud83d\\ude00/u', /\ud83d\ude00/u, 'X'],
    ['😀', '/[\\ud83d\\ude00]/u', /[\ud83d\ude00]/u, 'X'],
    ['😀', '/(?=\\ud83d\\ude00)./u', /(?=\ud83d\ude00)./u, 'X'],
  ];
  for (const [input, pat, nativeRe, repl] of parityCases) {
    const ruleRes = preset.applyRegexRuleWithMeta(input, { find_regex: pat, replace_string: repl });
    assert.equal(ruleRes.skipped, false, pat);
    assert.equal(ruleRes.output, input.replace(nativeRe, repl), `parity mismatch for ${pat}`);
  }
});
