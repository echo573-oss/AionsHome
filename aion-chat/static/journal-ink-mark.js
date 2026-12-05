'use strict';
/* 「墨迹醒来」未读标记 · 正式主页用。
   四枚书签（岚 / Lumi / 我们 / 传阅栏）有未读时，在书签边缘洇出一枚墨痕；已读后淡去。
   - 未读状态由 journal.js 的 applyUnread() 传进来，本模块不自己请求任何接口；
   - 已在未读状态时不重复堆叠、也不重播；只有从已读变未读才播放一次扩散；
   - 位置与大小都按母图像素换算，纸面等比缩放后墨痕跟着走。 */
(function () {
  /* 四枚书签的墨色与落点（母图像素：书签左缘、符号下方） */
  const INK = {
    lan: { color: '47, 85, 96', at: [727, 321] },
    lumi: { color: '92, 74, 99', at: [724, 495] },
    us: { color: '104, 60, 38', at: [725, 669] },
    circulate: { color: '52, 73, 107', at: [725, 839] },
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
  const FADE_MS = 950;

  const live = new Map(); // tab -> { el, timer }
  let paper = null;
  let layer = null;
  let space = null;

  /* 母图 1 像素 = 多少 CSS 像素；墨痕的尺寸全部用 em 跟着它走 */
  function unit() {
    if (!paper || !space) return;
    const width = paper.clientWidth;
    if (width > 0) paper.style.setProperty('--u', (width / space[0]) + 'px');
  }

  function bloom(tab) {
    const cfg = INK[tab];
    if (!cfg || !layer || !space) return;
    const [w, h] = space;
    const el = document.createElement('div');
    el.className = 'ink';
    el.dataset.tab = tab;
    el.dataset.state = 'bloom';
    el.setAttribute('aria-hidden', 'true');
    el.style.left = (cfg.at[0] / w * 100) + '%';
    el.style.top = (cfg.at[1] / h * 100) + '%';
    el.style.setProperty('--ink', cfg.color);
    for (const [dx, dy, lw, lh, o, s0, dur, delay, rot] of LOBES) {
      const i = document.createElement('i');
      i.style.width = lw + 'em';
      i.style.height = lh + 'em';
      i.style.marginLeft = dx + 'em';
      i.style.marginTop = dy + 'em';
      i.style.setProperty('--o', String(o));
      i.style.setProperty('--s0', String(s0));
      i.style.setProperty('--dur', dur + 'ms');
      i.style.setProperty('--delay', delay + 'ms');
      i.style.setProperty('--tf', `translate(-50%, -50%) rotate(${rot}deg)`);
      el.append(i);
    }
    layer.append(el);
    const timer = setTimeout(() => {
      if (el.isConnected) el.dataset.state = 'settled';
    }, SETTLE_MS);
    live.set(tab, { el, timer });
  }

  function fade(tab) {
    const item = live.get(tab);
    if (!item) return;
    clearTimeout(item.timer);
    live.delete(tab);
    item.el.dataset.state = 'fading';
    setTimeout(() => item.el.remove(), FADE_MS);
  }

  /* 挂到纸面上：墨痕层夹在母图与热区之间，不拦点击。 */
  function mount(paperEl, plan) {
    if (!paperEl || !plan || !Array.isArray(plan.space) || layer) return;
    paper = paperEl;
    space = plan.space;
    layer = document.createElement('div');
    layer.className = 'inks';
    layer.setAttribute('aria-hidden', 'true');
    paper.insertBefore(layer, paper.querySelector('.zones') || null);
    unit();
    if (typeof ResizeObserver === 'function') new ResizeObserver(unit).observe(paper);
  }

  /* unread：journal.js 的未读表；map：书签 → 未读来源。 */
  function sync(unread, map) {
    if (!layer || !unread || !map) return;
    for (const tab of Object.keys(INK)) {
      const key = map[tab];
      const want = Boolean(key && unread[key]);
      if (want && !live.has(tab)) bloom(tab);
      else if (!want && live.has(tab)) fade(tab);
    }
  }

  window.JournalInkMark = { mount, sync };
})();
