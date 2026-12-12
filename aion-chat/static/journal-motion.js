'use strict';
/* 手账主页动效层（开发版）：五枚书签按压反馈。
   与底图、热区、导航完全独立：只给五枚书签的按钮加一个按压态 class；
   点击与跳转逻辑一律不改、不延迟，尺寸与热区不变。
   关闭条件：系统开启「减少动态效果」，或地址带 ?motion=0 —— 此时什么都不挂载。
   芦苇摆动与河面光影都已按验收意见撤掉，本层不再包含任何环境动效。 */
(function () {
  const params = new URLSearchParams(location.search);
  const reduceQuery = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : null;
  const reduced = !!(reduceQuery && reduceQuery.matches);
  const enabled = params.get('motion') !== '0' && !reduced;

  const zones = document.querySelector('.zones');
  const devbar = document.getElementById('devbar');

  /* 书签按压态：符号中心（相对按钮框的百分比）与按压时显出的墨色 */
  const TABS = {
    lan: { x: 43.2, y: 43.2, ink: '47, 85, 96' },
    lumi: { x: 42.2, y: 52.4, ink: '92, 74, 99' },
    us: { x: 41.4, y: 43.2, ink: '122, 75, 50' },
    circulate: { x: 43.8, y: 42.8, ink: '52, 73, 107' },
    contents: { x: 44.1, y: 45.8, ink: '60, 48, 38' },
  };

  function renderDevbar() {
    if (!devbar || params.get('bar') === '0') return;
    devbar.hidden = false;
    devbar.textContent = '';
    const label = document.createElement('span');
    label.textContent = enabled ? '动效：开（书签按压）' : (reduced ? '动效：关（系统已开启减少动态效果）' : '动效：关');
    const link = document.createElement('a');
    const next = new URL(location.href);
    if (enabled) next.searchParams.set('motion', '0');
    else next.searchParams.delete('motion');
    link.href = next.pathname + next.search;
    link.textContent = enabled ? '关掉看静态' : '打开动效';
    devbar.append(label, link);
    const heart = document.querySelector('.pen-tail-proof');
    const toggle = document.createElement('input');
    toggle.type = 'checkbox';
    toggle.checked = !heart.hidden;
    toggle.addEventListener('change', () => { heart.hidden = !toggle.checked; });
    const heartLabel = document.createElement('label');
    heartLabel.append(toggle, '私人页未读');
    devbar.append(heartLabel);
  }

  if (!enabled || !zones) { renderDevbar(); return; }

  /* ── 书签按压反馈：只加 class，不碰 click，不改尺寸与热区 ── */
  function bindPress(button) {
    const tab = TABS[button.dataset.targetId];
    if (!tab || button.querySelector('.press')) return;
    button.style.setProperty('--mark-x', tab.x + '%');
    button.style.setProperty('--mark-y', tab.y + '%');
    button.style.setProperty('--ink', tab.ink);
    const press = document.createElement('span');
    press.className = 'press';
    press.setAttribute('aria-hidden', 'true');
    button.append(press);
    const down = () => button.classList.add('is-pressed');
    const up = () => button.classList.remove('is-pressed');
    button.addEventListener('pointerdown', down);
    button.addEventListener('pointerup', up);
    button.addEventListener('pointercancel', up);
    button.addEventListener('pointerleave', up);
  }

  function bindAll() {
    for (const b of zones.querySelectorAll('.hot')) bindPress(b);
  }
  bindAll();
  if (!zones.querySelector('.hot')) {
    const observer = new MutationObserver(() => {
      bindAll();
      if (zones.querySelector('.hot')) observer.disconnect();
    });
    observer.observe(zones, { childList: true });
  }

  renderDevbar();
})();
