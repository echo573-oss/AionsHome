const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, 'static/date_theater.js'), 'utf8');

test('rainy date scenes keep their original IDs and request the refreshed background files', () => {
  const fnStart = source.indexOf('  function switchBackground(');
  const fnEnd = source.indexOf('\n  function ', fnStart + 1);
  const constStart = source.indexOf('  const RAIN_BACKGROUND_IDS');
  const setup = source.slice(constStart, source.indexOf('\n', constStart)) + '\n' +
    source.slice(fnStart, fnEnd);
  const layer = () => ({ style: {}, classList: { add() {}, remove() {} } });
  const layers = { '.date-bg-a': layer(), '.date-bg-b': layer() };
  const state = { bgLayer: 0 };
  const context = vm.createContext({
    URL, state, window: { location: { origin: 'http://localhost:8080' } },
    document: { querySelector: selector => layers[selector] },
    findBackground: id => ({ id, name: id, url: `/public/去约会小剧场素材/${id}.png` }),
    updateStageTitle() {},
  });
  vm.runInContext(setup, context);
  for (const [scene, version] of [['客厅', '20261121-rain'], ['书房', '20261121-rain'],
    ['阳台', '20261121-rain'], ['卧室', null]]) {
    const id = `背景-${scene}`;
    context.switchBackground(id, true);
    const active = layers[state.bgLayer ? '.date-bg-b' : '.date-bg-a'];
    const url = new URL(active.style.backgroundImage.slice(5, -2));
    assert.equal(state.currentBackground, id);
    assert.equal(decodeURIComponent(url.pathname), `/public/去约会小剧场素材/${id}.png`);
    assert.equal(url.searchParams.get('v'), version);
  }
});
