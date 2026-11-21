const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, 'static', 'theater-lore.js'), 'utf8');

function load() {
  const context = {
    console,
    CSS: { escape: s => s },
    document: { querySelector() { return null; }, getElementById() { return null; } },
    fetch: async () => ({ ok: true, json: async () => [] }),
    window: {},
  };
  vm.createContext(context);
  vm.runInContext(source.replace('window.TheaterLore =', 'globalThis.TheaterLore ='), context);
  return context.TheaterLore;
}

test('trigger line lists entries and escapes card/book text', () => {
  const lore = load();
  const html = lore.hitsHtml({
    id: 'tm_1', role: 'assistant',
    lore_hits: [
      { title: '<img src=x onerror=alert(1)>', book: '书"名', keys: ['<b>'], constant: false },
      { title: '世界观', book: 'b', keys: [], constant: true },
    ],
  });
  assert.match(html, /📖 触发：/);
  assert.doesNotMatch(html, /<img/);
  assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt;、世界观/);
  assert.match(html, /书&quot;名/);
  assert.match(html, /常驻/);
});

test('no trigger line for user messages or replies without hits', () => {
  const lore = load();
  assert.equal(lore.hitsHtml({ id: 'a', role: 'assistant', lore_hits: [] }), '');
  assert.equal(lore.hitsHtml({ id: 'u', role: 'user', lore_hits: [{ title: 'x' }] }), '');
  assert.equal(lore.hitsHtml({ id: 'a', role: 'assistant' }), '');
});
