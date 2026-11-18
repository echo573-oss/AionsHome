(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const theme = localStorage.getItem('aion_chat_theme') || 'light';
  document.documentElement.dataset.theme = theme;
  document.body.dataset.theme = theme;

  const PERSONAL = ['user', 'aion', 'connor'];
  const POLL_MS = 5000;
  const state = {
    people: [], names: { user: '知', aion: '岚', connor: 'Lumi' }, books: [],
    tab: 'user', bookId: null, view: null, version: '', coreadUrl: '',
    drafts: {}, targets: {}, openComposer: null, focusKey: null, flash: null,
  };

  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const when = (t) => {
    if (!t) return '';
    const d = new Date(String(t).replace(' ', 'T') + (/[zZ]|[+-]\d\d:?\d\d$/.test(t) ? '' : 'Z'));
    if (isNaN(d)) return '';
    const p = (n) => String(n).padStart(2, '0');
    return `${d.getMonth() + 1}月${d.getDate()}日 ${p(d.getHours())}:${p(d.getMinutes())}`;
  };
  const status = (text) => { const el = $('status'); el.hidden = !text; el.textContent = text || ''; };

  async function api(path, opts) {
    const res = await fetch(path, { cache: 'no-store', headers: { 'Content-Type': 'application/json' }, ...(opts || {}) });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `请求失败 ${res.status}`);
    return data;
  }

  /* ── hash state ─────────────────────────────── */
  function readHash() {
    const q = new URLSearchParams(location.hash.slice(1));
    if (q.get('tab')) state.tab = q.get('tab');
    if (q.get('book')) state.bookId = Number(q.get('book'));
    state.flash = q.get('thread') || null;
  }
  function writeHash() {
    const q = new URLSearchParams({ tab: state.tab });
    if (state.bookId) q.set('book', state.bookId);
    history.replaceState(null, '', '#' + q.toString());
  }

  /* ── shelf ──────────────────────────────────── */
  const shelfOwner = () => (state.tab === 'discuss' ? 'user' : state.tab);
  const onShelf = (b, who) => b.owner === who || (b.members || []).includes(who);
  function shelfBooks() { return state.books.filter((b) => onShelf(b, shelfOwner())); }

  function renderShelf() {
    const list = shelfBooks();
    const sel = $('bookSelect');
    if (list.length && !list.some((b) => b.id === state.bookId)) {
      const all = state.books.find((b) => b.id === state.bookId);
      if (!all || state.tab === 'discuss' || !onShelf(all, shelfOwner())) state.bookId = list[0].id;
    }
    sel.innerHTML = list.length
      ? list.map((b) => `<option value="${b.id}" ${b.id === state.bookId ? 'selected' : ''}>${esc(b.title)}</option>`).join('')
      : `<option value="">${esc(state.names[shelfOwner()])} 的书架还是空的</option>`;
    sel.disabled = !list.length;
    const book = state.books.find((b) => b.id === state.bookId);
    const note = $('shelfNote');
    if (!book) { note.textContent = ''; return; }
    const others = (book.members || []).map((m) => state.names[m]).filter(Boolean);
    note.textContent = `${state.names[book.owner]}的书架` + (others.length ? ` · 和 ${others.join('、')} 共读` : ' · 还没邀请别人');
  }

  function renderInvite() {
    const panel = $('invitePanel');
    const book = state.books.find((b) => b.id === state.bookId);
    if (!book) { panel.hidden = true; return; }
    panel.innerHTML = PERSONAL.filter((p) => p !== book.owner).map((p) =>
      `<label><input type="checkbox" value="${p}" ${(book.members || []).includes(p) ? 'checked' : ''}> ${esc(state.names[p])}</label>`).join('') +
      '<button class="send" type="button" id="inviteSave">好了</button>';
    $('inviteSave').onclick = async () => {
      const members = [...panel.querySelectorAll('input:checked')].map((i) => i.value);
      try {
        const r = await api(`/api/study/shelf/${book.id}/members`, { method: 'POST', body: JSON.stringify({ members }) });
        book.members = r.members; panel.hidden = true; renderShelf(); render();
      } catch (e) { status(e.message); }
    };
  }

  /* ── rendering ──────────────────────────────── */
  function marksFor(id) { return (state.view.marks || []).filter((m) => m.comment_id === id && m.kind === 'reply'); }
  function markHtml(m) {
    const n = esc(state.names[m.speaker] || m.speaker);
    if (m.status === 'pending') return `<span class="mark pending">${n} 正在读…</span>`;
    if (m.status === 'read') return `<span class="mark">${n} 已读</span>`;
    if (m.status === 'error') return `<span class="mark" title="${esc(m.detail || '')}">${n} 没接上</span>`;
    return '';
  }
  function quoteHtml(c, idx) {
    const quote = c.selected_text || c.quote || '';
    if (quote) return `<p class="quote" data-open="1">「${esc(quote)}」</p>`;
    const ex = (state.view.excerpts || {})[idx];
    return ex ? `<p class="quote excerpt" data-open="1">${esc(ex)}${ex.length >= 240 ? '…' : ''}</p>` : '';
  }
  function whoHtml(c, extra) {
    return `<div class="who"><span class="dot ${c.speaker}"></span><b>${esc(state.names[c.speaker] || c.speaker)}</b><span>${when(c.created_at)}</span>${extra || ''}</div>`;
  }
  const privTag = (c) => (c.visibility && c.visibility !== 'shared' ? '<span class="tag">仅自己可见</span>' : '');

  function composerHtml(key, target) {
    const to = target ? state.names[target.speaker] : '';
    const quietSelf = target && target.speaker === 'user';
    const hint = quietSelf ? '回自己的批注不会发给别人；想让谁接话就 @岚 或 @Lumi' : `默认回给 ${esc(to)} · 想拉第三个人就 @${target.speaker === 'aion' ? esc(state.names.connor) : esc(state.names.aion)}`;
    return `<div class="composer" data-key="${key}">
      <div class="to"><span>回复 ${esc(to)}：${esc((target.content || '').slice(0, 26))}${(target.content || '').length > 26 ? '…' : ''}</span></div>
      <textarea data-draft="${key}" placeholder="写在页边…">${esc(state.drafts[key] || '')}</textarea>
      <div class="row"><span class="hint">${hint}</span><button class="send" type="button" data-send="${key}" data-target="${target.id}">发送</button></div>
    </div>`;
  }

  function personalCard(c) {
    const key = 'card-' + c.id;
    let foot = '';
    if (c.responses && c.thread) foot += `<button type="button" data-thread="${c.thread}">${c.responses} 条回应 ›</button>`;
    else if (c.thread) foot += `<button type="button" data-thread="${c.thread}">同段有讨论 ›</button>`;
    else foot += `<button type="button" data-compose="${key}" data-target="${c.id}">回复</button>`;
    const marks = marksFor(c.id).map(markHtml).join('');
    return `<article class="card" data-id="${c.id}">
      ${whoHtml(c, privTag(c))}
      ${quoteHtml(c, c.paragraph_idx)}
      <p class="text">${esc(c.content)}</p>
      ${marks ? `<div class="marks">${marks}</div>` : ''}
      <div class="foot">${foot}</div>
      ${state.openComposer === key ? composerHtml(key, c) : ''}
    </article>`;
  }

  function threadCard(t) {
    const key = 'thread-' + t.key;
    const byId = Object.fromEntries(t.messages.map((m) => [m.id, m]));
    const targetId = state.targets[key] || t.messages[t.messages.length - 1].id;
    const target = byId[targetId] || t.messages[t.messages.length - 1];
    const msgs = t.messages.map((m) => {
      const marks = marksFor(m.id).map(markHtml).join('');
      return `<div class="msg ${m.reply_to ? 'reply' : ''}">
        ${whoHtml(m, m.reply_to ? '' : privTag(m))}
        <p class="text">${esc(m.content)}</p>
        ${marks ? `<div class="marks">${marks}</div>` : ''}
        <div class="foot"><button type="button" data-pick="${key}" data-target="${m.id}">回复${m.id === target.id ? ' ✓' : ''}</button></div>
      </div>`;
    }).join('');
    return `<article class="card thread" id="t-${t.key}" data-thread-key="${t.key}">
      ${quoteHtml(t, t.paragraph_idx)}
      ${msgs}
      ${composerHtml(key, target)}
    </article>`;
  }

  function renderTabs() {
    const v = state.view;
    const count = (p) => (v ? (v.cards[p] || []).length : 0);
    const tabs = PERSONAL.map((p) => ({ key: p, label: state.names[p], n: count(p) }))
      .concat([{ key: 'discuss', label: '讨论', n: v ? v.threads.length : 0 }]);
    $('tabs').innerHTML = tabs.map((t) =>
      `<button class="tab" role="tab" type="button" data-tab="${t.key}" aria-selected="${t.key === state.tab}">${esc(t.label)}<span class="n">${t.n}</span></button>`).join('');
  }

  function render() {
    renderTabs();
    const list = $('list');
    const v = state.view;
    const book = state.books.find((b) => b.id === state.bookId);
    if (!book || !v) {
      const who = state.names[shelfOwner()];
      list.innerHTML = `<div class="empty">${esc(who)} 的书架上还没有书。<br>在共读室上传后，用「邀请共读」把书放到大家的书架上。</div>`;
      return;
    }
    if (state.tab !== 'discuss' && !onShelf(book, state.tab)) {
      list.innerHTML = `<div class="empty">《${esc(book.title)}》还不在 ${esc(state.names[state.tab])} 的书架上。<br><button class="ghost" type="button" data-invite="${state.tab}">邀请 ${esc(state.names[state.tab])} 一起读</button></div>`;
      return;
    }
    if (state.tab === 'discuss') {
      list.innerHTML = v.threads.length ? v.threads.map(threadCard).join('')
        : '<div class="empty">还没有人接话。<br>在任何一张批注卡片上点「回复」，就会在这里长出一串讨论。</div>';
    } else {
      const cards = v.cards[state.tab] || [];
      list.innerHTML = cards.length ? cards.map(personalCard).join('')
        : `<div class="empty">${esc(state.names[state.tab])} 还没在这本书里写批注。</div>`;
    }
    restoreFocus();
    if (state.flash && state.tab === 'discuss') {
      const el = document.getElementById('t-' + state.flash);
      if (el) { el.scrollIntoView({ block: 'start', behavior: 'smooth' }); el.classList.add('flash'); setTimeout(() => el.classList.remove('flash'), 1600); }
      state.flash = null;
    }
  }

  function restoreFocus() {
    if (!state.focusKey) return;
    const ta = document.querySelector(`textarea[data-draft="${state.focusKey}"]`);
    if (ta) { ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }
  }

  /* ── data ───────────────────────────────────── */
  async function loadShelf() {
    const data = await api('/api/study/shelf');
    state.people = data.people || [];
    for (const p of state.people) state.names[p.key] = p.label;
    state.books = data.books || [];
    renderShelf();
  }
  async function loadBook(force) {
    if (!state.bookId) { state.view = null; render(); return; }
    const data = await api(`/api/study/books/${state.bookId}`);
    const book = state.books.find((b) => b.id === state.bookId);
    if (book && data.shelf) { book.owner = data.shelf.owner; book.members = data.shelf.members; }
    if (!force && data.version === state.version) return;
    state.version = data.version;
    state.view = data;
    renderShelf();
    render();
  }

  async function send(key, targetId) {
    const ta = document.querySelector(`textarea[data-draft="${key}"]`);
    const content = (ta ? ta.value : '').trim();
    if (!content) return;
    const all = [...Object.values(state.view.cards).flat(), ...state.view.threads.flatMap((t) => t.messages)];
    const target = all.find((c) => c.id === Number(targetId));
    let share = false;
    const mentionsAi = new RegExp(`[@＠]\\s*(${state.names.aion}|${state.names.connor}|岚|Lumi)`, 'i').test(content);
    const addressed = target && (target.speaker !== 'user' || mentionsAi);
    const thread = state.view.threads.find((t) => t.messages.some((m) => m.id === target.id));
    const isPrivate = thread ? thread.private : target && target.visibility !== 'shared';
    if (addressed && isPrivate) {
      share = confirm('这一串现在只有你看得到。要分享给他们、让他们接话吗？\n（取消则只把回复写进书里）');
    }
    const btn = document.querySelector(`[data-send="${key}"]`);
    if (btn) btn.disabled = true;
    try {
      await api(`/api/study/books/${state.bookId}/reply`, { method: 'POST', body: JSON.stringify({ parent_id: target.id, content, share }) });
      delete state.drafts[key]; state.focusKey = null;
      if (key.startsWith('card-')) state.openComposer = null;
      delete state.targets[key];
      status('');
      await loadBook(true);
    } catch (e) { status(e.message); if (btn) btn.disabled = false; }
  }

  /* ── events ─────────────────────────────────── */
  document.addEventListener('input', (e) => {
    const key = e.target.dataset && e.target.dataset.draft;
    if (key) { state.drafts[key] = e.target.value; state.focusKey = key; }
  });
  document.addEventListener('focusin', (e) => { if (e.target.dataset && e.target.dataset.draft) state.focusKey = e.target.dataset.draft; });
  document.addEventListener('focusout', (e) => { if (e.target.dataset && e.target.dataset.draft) setTimeout(() => { if (!document.activeElement || !document.activeElement.dataset.draft) state.focusKey = null; }, 0); });
  document.addEventListener('click', async (e) => {
    const t = e.target.closest('button, [data-open]');
    if (!t) return;
    if (t.dataset.tab) { state.tab = t.dataset.tab; state.openComposer = null; renderShelf(); writeHash(); await loadBook(true).catch((x) => status(x.message)); return; }
    if (t.dataset.thread) { state.tab = 'discuss'; state.flash = t.dataset.thread; writeHash(); renderShelf(); render(); return; }
    if (t.dataset.compose) { state.openComposer = state.openComposer === t.dataset.compose ? null : t.dataset.compose; state.focusKey = t.dataset.compose; render(); return; }
    if (t.dataset.pick) { state.targets[t.dataset.pick] = Number(t.dataset.target); state.focusKey = t.dataset.pick; render(); return; }
    if (t.dataset.send) { send(t.dataset.send, t.dataset.target); return; }
    if (t.dataset.invite) {
      const book = state.books.find((b) => b.id === state.bookId);
      const members = [...new Set([...(book.members || []), t.dataset.invite])];
      try { const r = await api(`/api/study/shelf/${book.id}/members`, { method: 'POST', body: JSON.stringify({ members }) }); book.members = r.members; renderShelf(); render(); }
      catch (x) { status(x.message); }
      return;
    }
    if (t.dataset.open && state.coreadUrl) window.open(state.coreadUrl, '_blank', 'noopener');
  });
  $('bookSelect').addEventListener('change', async (e) => {
    state.bookId = Number(e.target.value) || null; state.version = ''; writeHash(); renderShelf();
    await loadBook(true).catch((x) => status(x.message));
  });
  $('inviteBtn').addEventListener('click', () => { const p = $('invitePanel'); renderInvite(); p.hidden = !p.hidden; });
  window.addEventListener('hashchange', () => { readHash(); renderShelf(); render(); });

  fetch('/api/coread-door', { cache: 'no-store' }).then((r) => (r.ok ? r.json() : null)).then((d) => {
    if (!d || !d.url) return;
    state.coreadUrl = d.url;
    const a = $('goRead'); a.href = d.url; a.removeAttribute('aria-disabled');
    a.title = d.via === 'lan' ? '从家里的局域网进入共读室' : '从公网入口进入共读室';
  }).catch(() => {});

  (async function start() {
    readHash();
    try {
      await loadShelf();
      if (!state.bookId && state.books.length) state.bookId = (shelfBooks()[0] || {}).id || null;
      renderShelf();
      await loadBook(true);
      writeHash();
    } catch (e) { status(e.message || '书房暂时连不上共读室'); render(); }
    setInterval(() => { if (!document.hidden) loadBook(false).catch(() => {}); }, POLL_MS);
  })();
})();
