'use strict';
/* 「墨迹醒来」未读标记 · 独立样张脚本。
   本页只做视觉确认：不接任何真实未读接口，不动正式主页。
   - 「新消息」按钮：模拟新未读抵达，播放一次完整的墨迹扩散；
   - 点书签本身 / 「已读」：模拟打开对应页面并完成已读，墨痕淡去；
   - 已处于未读时再点「新消息」：不重复堆叠，也不重播。 */
(function () {
  const viewport = document.getElementById('viewport');
  const paper = document.getElementById('paper');
  const zones = document.getElementById('zones');
  const inks = document.getElementById('inks');
  const status = document.getElementById('inkStatus');
  const panel = document.getElementById('inkPanel');

  let plan = null;
  let zoom = 1;

  /* 四枚书签的墨色与落点（母图像素：书签左缘、符号下方） */
  const INK = {
    lan: { name: '岚', color: '47, 85, 96', at: [727, 321] },
    lumi: { name: 'Lumi', color: '92, 74, 99', at: [724, 495] },
    us: { name: '我们', color: '104, 60, 38', at: [725, 669] },
    circulate: { name: '传阅栏', color: '52, 73, 107', at: [725, 839] },
  };

  /* 一枚墨痕由几团羽化墨点组成：[dx, dy, 直径, 最终浓度, 起始缩放, 时长, 延迟, 横向拉伸, 旋转]
     后三团更小、更晚、沿纤维方向拉长，读起来像墨顺着纸纤维往外洇。 */
  const LOBES = [
    [0, 0, 11, 11, .40, .22, 900, 0, 0],
    [4, -2, 17, 15, .26, .28, 1400, 60, -6],
    [-4, 3, 14, 13, .24, .32, 1600, 110, 8],
    [2, 5, 11, 9, .20, .30, 1900, 200, 4],
    [11, 0, 20, 5, .17, .15, 2100, 300, -5],
    [-10, -2, 17, 4, .16, .15, 2300, 380, 7],
    [19, -3, 12, 3, .13, .15, 2600, 520, -9],
    [22, 4, 3, 3, .22, .2, 2700, 600, 0],
    [-14, 5, 2, 2, .20, .2, 2800, 700, 0],
    [1, 0, 32, 26, .09, .5, 2400, 100, 0],
  ];
  const SETTLE_MS = Math.max(...LOBES.map(l => l[6] + l[7])) + 60;

  const live = new Map(); // tab -> { el, timer }

  function say(text) { if (status) status.textContent = text; }

  function describe() {
    const parts = [];
    for (const tab of Object.keys(INK)) {
      const item = live.get(tab);
      if (!item) continue;
      parts.push(INK[tab].name + (item.el.dataset.state === 'bloom' ? '（扩散中）' : item.el.dataset.state === 'fading' ? '（淡去中）' : '（未读）'));
    }
    say(parts.length ? '当前有墨痕：' + parts.join('、') : '当前没有墨痕，书签是原始外观。点上面的「新消息」看一次完整扩散；点书签本身看已读淡去。');
  }

  function arrive(tab) {
    const cfg = INK[tab];
    if (!cfg || !plan) return;
    if (live.has(tab)) { say(INK[tab].name + ' 已经是未读状态：不多叠一枚，也不重播。'); return; }
    const [w, h] = plan.space;
    const el = document.createElement('div');
    el.className = 'ink';
    el.dataset.tab = tab;
    el.dataset.state = 'bloom';
    el.setAttribute('aria-hidden', 'true');
    el.style.left = (cfg.at[0] / w * 100) + '%';
    el.style.top = (cfg.at[1] / h * 100) + '%';
    el.style.setProperty('--ink', cfg.color);
    for (const [dx, dy, w, h, o, s0, dur, delay, rot] of LOBES) {
      const i = document.createElement('i');
      i.style.width = w + 'em';
      i.style.height = h + 'em';
      i.style.marginLeft = dx + 'em';
      i.style.marginTop = dy + 'em';
      i.style.setProperty('--o', String(o));
      i.style.setProperty('--s0', String(s0));
      i.style.setProperty('--dur', dur + 'ms');
      i.style.setProperty('--delay', delay + 'ms');
      i.style.setProperty('--tf', `translate(-50%, -50%) rotate(${rot}deg)`);
      el.append(i);
    }
    inks.append(el);
    const timer = setTimeout(() => {
      if (el.isConnected) el.dataset.state = 'settled';
      describe();
    }, SETTLE_MS);
    live.set(tab, { el, timer });
    describe();
  }

  function read(tab) {
    const item = live.get(tab);
    if (!item) { say(INK[tab] ? INK[tab].name + ' 本来就没有墨痕。' : ''); return; }
    clearTimeout(item.timer);
    item.el.dataset.state = 'fading';
    live.delete(tab);
    setTimeout(() => item.el.remove(), 950);
    describe();
  }

  function replayAll() {
    for (const [tab, item] of [...live]) { clearTimeout(item.timer); item.el.remove(); live.delete(tab); }
    setTimeout(() => { for (const tab of Object.keys(INK)) arrive(tab); }, 80);
  }

  function fit() {
    if (!plan) return;
    const [w, h] = plan.space;
    const s = getComputedStyle(viewport);
    const a = viewport.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight);
    const b = viewport.clientHeight - parseFloat(s.paddingTop) - parseFloat(s.paddingBottom);
    const k = Math.min(a / w, b / h) * zoom;
    paper.style.width = (w * k) + 'px';
    paper.style.height = (h * k) + 'px';
    paper.style.setProperty('--u', k + 'px');
  }

  function setZoom(next) {
    zoom = next;
    document.body.classList.toggle('zoom', zoom !== 1);
    fit();
    if (zoom !== 1) {
      // 直接把视野放到右侧书签列的中段
      viewport.scrollLeft = paper.offsetWidth - viewport.clientWidth;
      viewport.scrollTop = Math.max(0, paper.offsetHeight * 0.34 - viewport.clientHeight * 0.35);
    }
  }

  function buildHotspots() {
    const [w, h] = plan.space;
    for (const t of plan.targets) {
      const [l, top, r, bottom] = t.rect;
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'hot';
      b.dataset.targetId = t.id;
      b.setAttribute('aria-label', t.name + (INK[t.id] ? '（点一下模拟已读）' : '（样张不跳转）'));
      b.style.left = ((r + l) / 2 / w * 100) + '%';
      b.style.top = ((bottom + top) / 2 / h * 100) + '%';
      b.style.width = ((r - l) / w * 100) + '%';
      b.style.height = ((bottom - top) / h * 100) + '%';
      b.addEventListener('click', event => {
        event.preventDefault();
        if (INK[t.id]) read(t.id);
      });
      zones.append(b);
    }
  }

  if (panel) {
    panel.addEventListener('click', event => {
      const b = event.target.closest('button[data-act]');
      if (!b) return;
      const act = b.dataset.act;
      if (act === 'arrive') arrive(b.dataset.tab);
      else if (act === 'read-all') { for (const tab of Object.keys(INK)) read(tab); }
      else if (act === 'replay') replayAll();
      else if (act === 'zoom') setZoom(zoom === 1 ? 3 : 1);
    });
  }

  (async function init() {
    try {
      const res = await fetch('journal-plan.json', { cache: 'no-store' });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      plan = await res.json();
    } catch (e) {
      say('读不到 journal-plan.json，样张无法铺开。');
      return;
    }
    buildHotspots();
    fit();
    new ResizeObserver(fit).observe(viewport);
    describe();
  })();
})();
