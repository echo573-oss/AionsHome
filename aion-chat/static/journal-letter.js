'use strict';
(function () {
  const viewport = document.getElementById('viewport');
  const paper = document.getElementById('paper');
  const zones = document.getElementById('zones');
  const marks = document.getElementById('letterMarks');
  const status = document.getElementById('letterStatus');
  const panel = document.getElementById('letterPanel');

  let plan = null;

  function showLetter(unread) {
    marks.hidden = !unread;
    status.textContent = unread ? 'C · 鼠尾草笺：有新信。点信封可模拟已读。' : '已读，显示原始信封。';
  }
  function fit() {
    if (!plan) return;
    const [w, h] = plan.space;
    const s = getComputedStyle(viewport);
    const a = viewport.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight);
    const b = viewport.clientHeight - parseFloat(s.paddingTop) - parseFloat(s.paddingBottom);
    const k = Math.min(a / w, b / h);
    paper.style.width = (w * k) + 'px';
    paper.style.height = (h * k) + 'px';
  }

  function buildHotspots() {
    const [w, h] = plan.space;
    for (const t of plan.targets) {
      const [l, top, r, bottom] = t.rect;
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'hot';
      b.id = 'go-' + t.id;
      b.dataset.targetId = t.id;
      b.setAttribute('aria-label', t.name + (t.id === 'letter' ? '（点一下模拟已读）' : '（样张不跳转）'));
      b.style.left = ((r + l) / 2 / w * 100) + '%';
      b.style.top = ((bottom + top) / 2 / h * 100) + '%';
      b.style.width = ((r - l) / w * 100) + '%';
      b.style.height = ((bottom - top) / h * 100) + '%';
      b.addEventListener('click', event => {
        event.preventDefault();
        if (t.id === 'letter') showLetter(false);
      });
      zones.append(b);
    }
  }

  if (panel) {
    panel.addEventListener('click', event => {
      const b = event.target.closest('button[data-act]');
      if (!b) return;
      const act = b.dataset.act;
      if (act === 'arrive') showLetter(true);
      else if (act === 'read') showLetter(false);
      else if (act === 'detail') document.getElementById('paperDetail').showModal();
    });
  }

  (async function init() {
    try {
      const res = await fetch('journal-plan.json', { cache: 'no-store' });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      plan = await res.json();
    } catch (e) {
      status.textContent = '书页暂时打不开，请重新进入。';
      return;
    }
    buildHotspots();
    fit();
    new ResizeObserver(fit).observe(viewport);
    showLetter(true);
  })();
})();
