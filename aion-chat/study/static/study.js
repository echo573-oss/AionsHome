(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const theme = localStorage.getItem('aion_chat_theme') || 'light';
  document.documentElement.dataset.theme = theme;
  document.body.dataset.theme = theme;

  const PERSONAL = ['user', 'aion', 'connor'];
  const POLL_MS = 5000;
  const STEP = 5;
  const state = {
    people: [], names: { user: '知', aion: '岚', connor: 'Lumi' }, books: [], shelves: {}, shelfTab: 'user', removedBook: null, journalFilter: 'all', journalEntries: [], journalKey: '', journalLoading: false, noteFocus: null, shelfNoteState: null,
    tab: 'user', bookId: null, view: null, version: '', coreadUrl: '',
    drafts: {}, targets: {}, sending: new Set(), openComposer: null, focusKey: null, flash: null,
    contextFocus: null, returnTo: {}, listScroll: 0,
  };
  const ctx = { focus: null, start: 0, last: -1, total: 0, title: '', paragraphs: [], at_start: true, at_end: false, loading: false };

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

  /* ── hash / history ─────────────────────────── */
  function readHash() {
    const q = new URLSearchParams(location.hash.slice(1));
    if (q.get('tab')) state.tab = q.get('tab');
    state.shelfTab = PERSONAL.includes(q.get('shelf')) || q.get('shelf') === 'journal' ? q.get('shelf') : 'user';
    state.noteFocus = Number(q.get("note")) || null;
    state.bookId = Number(q.get('book')) || null;
    state.flash = q.get('thread') || null;
    state.returnTo = {};
    if (q.get('thread')) state.returnTo.thread = q.get('thread');
    if (q.get('card')) state.returnTo.card = q.get('card');
    state.contextFocus = q.get('p') != null && q.get('p') !== '' ? Number(q.get('p')) : null;
  }
  function listHash() {
    const q = new URLSearchParams({ shelf: state.shelfTab, tab: state.tab });
    if (state.bookId) q.set('book', state.bookId);
    if (state.noteFocus) q.set('note', state.noteFocus);
    if (state.returnTo.thread) q.set('thread', state.returnTo.thread);
    if (state.returnTo.card) q.set('card', state.returnTo.card);
    return '#' + q.toString();
  }
  function contextHash(focus) {
    const q = new URLSearchParams({ shelf: state.shelfTab, tab: state.tab, p: String(focus) });
    if (state.bookId) q.set('book', state.bookId);
    if (state.noteFocus) q.set('note', state.noteFocus);
    if (state.returnTo.thread) q.set('thread', state.returnTo.thread);
    if (state.returnTo.card) q.set('card', state.returnTo.card);
    return '#' + q.toString();
  }
  function writeListHash() {
    history.replaceState({ study: 'list', scroll: state.listScroll, returnTo: state.returnTo }, '', listHash());
  }

  function inContext() { return !$('context').hidden; }

  function showBrowse() {
    $('context').hidden = true;
    $('browse').hidden = false;
  }
  function showContextShell() {
    $('browse').hidden = true;
    $('context').hidden = false;
  }

  async function attachReferencePosition() {
    const token = new URLSearchParams(location.hash.slice(1)).get('ref');
    if (!token || !/^[a-f0-9]{32}$/.test(token) || !state.bookId) return;
    try {
      const row = await api('/api/study/chat-reference/' + token);
      if (row.book_id === state.bookId && Number.isSafeInteger(row.paragraph_idx)) state.contextFocus = row.paragraph_idx;
    } catch {}
  }

  function restorePlace() {
    const thread = state.returnTo.thread || state.flash;
    const card = state.returnTo.card;
    let el = null;
    if (state.tab === 'discuss' && thread) el = document.getElementById('t-' + thread);
    if (!el && card) el = document.querySelector('#list [data-id="' + card + '"]');
    if (el) {
      el.scrollIntoView({ block: 'start', behavior: 'auto' });
      el.classList.add('flash');
      setTimeout(() => el.classList.remove('flash'), 1600);
    } else if (state.listScroll) {
      window.scrollTo(0, state.listScroll);
    }
    state.flash = null;
  }

  async function syncFromLocation() {
    const wasContext = inContext();
    const prevFocus = ctx.focus;
    readHash();
    await attachReferencePosition();
    renderShelf();
    if (state.contextFocus != null && state.bookId) {
      showContextShell();
      if (!wasContext || prevFocus !== state.contextFocus || !ctx.paragraphs.length) {
        await loadContext(state.contextFocus);
      }
      return;
    }
    showBrowse();
    render();
    restorePlace();
  }

  function openContext(idx, from) {
    state.returnTo = from || {};
    state.listScroll = window.scrollY;
    writeListHash();
    state.contextFocus = idx;
    history.pushState({ study: 'context', focus: idx }, '', contextHash(idx));
    showContextShell();
    loadContext(idx).catch((e) => { status(e.message); showBrowse(); });
  }

  function closeContext() {
    if (history.state && history.state.study === 'context') {
      history.back();
      return;
    }
    state.contextFocus = null;
    writeListHash();
    showBrowse();
    render();
    restorePlace();
  }

  /* ── shelf ──────────────────────────────────── */
  const journalVerbs = {read:'读了',saved:'收藏了',invited:'邀请共读',finished:'读完了',annotation:'留下共读笔记',discussion:'参与了讨论'};
  const safeLink = value => {
    try { const url=new URL(value);return ['http:','https:'].includes(url.protocol) ? url.href : ''; }
    catch { return ''; }
  };
  function journalHref(row) {
    const q=new URLSearchParams({shelf: state.shelfTab, tab: row.kind==='discussion'?'discuss':row.reader, book:String(row.book_id)});
    if(row.kind==='discussion' && row.root_id)q.set('thread','c'+row.root_id);
    else if(row.comment_id)q.set('card',String(row.comment_id));
    return '#'+q.toString();
  }
  function journalRows(entries) {
    return entries.map(row=>`<li class="journal-line"><time>${esc(when(row.occurred_at))}</time>
      <div><span class="journal-ink ${row.reader}">${esc(state.names[row.reader]||'')}</span> ${esc(journalVerbs[row.kind]||'记录了')}
      ${row.target?` ${esc(state.names[row.target]||'')}`:''} <a href="${esc(journalHref(row))}" data-journal-link="${row.book_id}">《${esc(row.title)}》</a>
      ${row.reason?`<p>${esc(row.reason)}</p>`:''}</div></li>`).join('');
  }
  let journalRequest=0;
  async function loadJournal() {
    if(state.shelfTab!=='journal')return;
    const key=state.journalFilter;
    const id=++journalRequest;
    state.journalLoading=true;state.journalKey=key;state.journalEntries=[];
    if(!state.bookId)paintJournal();
    const q=new URLSearchParams({limit:'45'});
    if(key!=='all')q.set('reader',key);
    try{
      const data=await api('/api/study/journal?'+q.toString());
      if(id===journalRequest)state.journalEntries=data.entries||[];
    }catch(e){if(id===journalRequest)showShelfStatus(e.message);}
    finally{if(id===journalRequest){state.journalLoading=false;if(!state.bookId&&state.shelfTab==='journal')paintJournal();}}
  }
  function paintJournal(){
    const box=$('shelfGrid'),key=state.journalFilter;
    const rows=key===state.journalKey?state.journalEntries:[];
    const filter=`<nav class="journal-filter" aria-label="按人物查看">${['all',...PERSONAL].map(p=>
      `<button type="button" class="ghost" data-journal-filter="${p}" aria-pressed="${p===key}">${esc(p==='all'?'三个人':state.names[p])}</button>`).join('')}</nav>`;
    box.innerHTML=`<section class="journal-sheet"><h2>阅读手记</h2>${filter}
      ${rows.length?`<ol class="journal-lines">${journalRows(rows)}</ol>`:
        `<p class="shelf-empty">${state.journalLoading?'正在翻手记…':'还没有阅读记录。读过、收藏或参与共读后，会在这里留下记录。'}</p>`}</section>`;
  }

  let notesRequest=0;
  let notesQuiet=false;
  async function loadShelfNotes({more=false,all=false,quiet=false}={}){
    if(!PERSONAL.includes(state.shelfTab)||state.bookId)return;
    const author=state.shelfTab;
    const prior=state.shelfNoteState?.author===author?state.shelfNoteState:null;
    if(quiet&&(prior?.loading||notesQuiet))return;
    const id=++notesRequest;
    const previous=more&&prior?prior.rows:[];
    const expanded=all||more||(quiet&&!!prior?.all);
    const wanted=expanded?(quiet?Math.max(20,prior?.rows.length||0):20):5;
    if(quiet)notesQuiet=true;
    if(!quiet){
      state.shelfNoteState={author,rows:previous,loading:true,all:expanded,hasMore:false};
      paintShelfNotes();
    }
    try{
      const rows=[...previous];
      let remaining=wanted,hasMore=true;
      while(remaining>0&&hasMore&&id===notesRequest){
        const limit=Math.min(30,remaining);
        const q=new URLSearchParams({author,limit:String(limit),offset:String(rows.length)});
        const data=await api('/api/study/shelf-notes?'+q);
        const batch=data.notes||[];
        rows.push(...batch);
        remaining-=batch.length;
        hasMore=batch.length>0&&!!data.has_more;
      }
      if(id!==notesRequest||state.shelfTab!==author)return;
      if(quiet&&prior&&!prior.error&&JSON.stringify(prior.rows)===JSON.stringify(rows)&&prior.hasMore===hasMore)return;
      state.shelfNoteState={author,rows,loading:false,all:expanded,hasMore};
    }catch{
      if(id!==notesRequest||state.shelfTab!==author)return;
      state.shelfNoteState={author,rows:[],error:true,all:expanded,hasMore:false};
    }finally{if(quiet)notesQuiet=false;}
    if(!state.bookId)paintShelfNotes();
  }
  function paintShelfNotes(){
    const box=$('shelfNotes'), data=state.shelfNoteState?.author===state.shelfTab?state.shelfNoteState:null;
    const links=(data?.rows||[]).map(note=>{
      const q=new URLSearchParams({shelf:state.shelfTab,tab:state.shelfTab,book:String(note.book_id),
        p:String(note.paragraph_idx),note:String(note.id)});
      const text=String(note.content||''), cut=Array.from(text);
      const body=cut.length>115?`<details class="margin-more"><summary>${esc(cut.slice(0,115).join(''))}… <span>展开</span></summary>
        <div>${esc(text)}</div></details>`:`<p>${esc(text)}</p>`;
      return `<li>${body}<footer><a href="#${esc(q.toString())}" data-journal-link="${note.book_id}">《${esc(note.title)}》 · 回到页边</a>
        <time>${esc(when(note.created_at))}</time></footer></li>`;
    }).join('');
    box.innerHTML=`<section class="margin-sheet"><header><h2>页边便笺</h2>
      ${data?.rows.length?`<button type="button" class="ghost" data-shelf-notes="${data.all?'recent':'all'}">${data.all?'只看最近':'查看全部'}</button>`:''}</header>
      ${links?`<ol class="margin-notes">${links}</ol>`:`<p class="paper-empty">${data?.error?'暂时读不到便笺。':!data||data.loading?'正在翻便笺…':'还没有可见的页边便笺。'}</p>`}
      ${data?.all&&data.hasMore?'<button type="button" class="ghost" data-shelf-notes="more">继续翻看</button>':''}</section>`;
  }
  async function loadInvites() {
    try{
      const data=await api('/api/study/discussion-invites'), box=$('discussionInvites');
      const invites=(data.invites||[]).filter(row=>readingUrl({id:row.book_id}));
      box.hidden=!invites.length;
      box.innerHTML=invites.length?`<details><summary>有 ${invites.length} 条共读讨论邀请</summary>${invites.map(row=>
        `<p>${esc(state.names[row.sender]||'共读者')}邀你聊《${esc(row.title)}》。<a href="${esc(readingUrl({id:row.book_id},row.root_id))}" target="_blank" rel="noopener">打开原书</a></p>`).join('')}</details>`:'';
    }catch{}
  }
  const shelfBooks = () => state.shelves[state.shelfTab] || [];
  const onShelf = (b, who) => (b.members || []).includes(who);
  const readingUrl = (book, invite) => {
    if (!state.coreadUrl) return '';
    const url = new URL(state.coreadUrl);
    if (book) url.searchParams.set('book', String(book.id));
    if (invite) url.searchParams.set('invite', String(invite));
    return url.href;
  };
  function bookCover(book) {
    const style = book.source_kind==='article'?'clipping':book.source_kind==='text'?'manuscript':'';
    const cover = /\.(png|jpe?g|gif|webp|bmp)$/i.test(book.cover_image || '')
      ? `<img loading="lazy" alt="" src="/api/study/cover/${book.id}/${encodeURIComponent(book.cover_image)}">` : '';
    return `<span class="book-cover ${style}"><span>${esc(book.title)}</span>${cover}</span>`;
  }
  function ribbons(book) {
    return `<span class="silk" aria-label="共读：${esc((book.members || []).map(p=>state.names[p]).join('、'))}">${(book.members || []).map(p=>`<i class="${p}" aria-hidden="true"></i>`).join('')}</span>`;
  }
  function showShelfStatus(message, undo = false) {
    const box = $('shelfStatus');
    box.replaceChildren(document.createTextNode(message));
    if (undo) {
      const button = document.createElement('button');
      button.type = 'button'; button.className = 'ghost'; button.dataset.undoRemoval = '1'; button.textContent = '撤销';
      box.append(' ', button);
    }
    box.hidden = !message;
  }
  async function shelfAction(book, action, target, button) {
    if (button) button.disabled = true;
    try {
      await api(`/api/study/shelf/${book}`, { method: 'POST', body: JSON.stringify({action, target}) });
      await loadShelf();
      if (action === 'remove') { state.removedBook = book; showShelfStatus('已从你的书架移出，书签和笔记仍保留。', true); }
      else { state.removedBook = null; showShelfStatus(action === 'invite' ? `这本书已放到${state.names[target]}的书架。` : '已放到你的书架。'); }
    } catch (e) { showShelfStatus(e.message); }
    finally { if (button) button.disabled = false; }
  }
  function renderShelf() {
    $('libraryTabs').innerHTML = ['journal', ...PERSONAL].map(p =>
      `<button type="button" class="${p === 'journal' ? 'journal-tab' : ''}" data-library-tab="${p}" aria-pressed="${p === state.shelfTab}">${p === 'journal' ? '阅读手记' : esc(state.names[p])}</button>`).join('');
    const list = shelfBooks();
    const book = state.books.find(b=>b.id===state.bookId);
    $('library').hidden = !!book;
    $('bookDetail').hidden = !book;
    const href = readingUrl(book);
    if (href) { $('goRead').href = href; $('goRead').removeAttribute('aria-disabled'); }
    if (book) {
      $('bookSelect').innerHTML = list.concat(list.some(item=>item.id===book.id)?[]:[book]).map(b=>
        `<option value="${b.id}" ${b.id === state.bookId ? 'selected' : ''}>${esc(b.title)}</option>`).join('');
      $('shelfNote').textContent = `在${(book.members || []).map(p=>state.names[p]).join('、')}的书架上`;
      $('inviteBtn').hidden = !onShelf(book,'user');
      return;
    }
    $('invitePanel').hidden = true;
    $('clippings').replaceChildren();$('shelfNotes').replaceChildren();
    const current = list.filter(b=>b.last_read_at && !b.finished_at).sort((a,b)=>b.last_read_at.localeCompare(a.last_read_at))[0];
    $('shelfContinue').innerHTML = current ? `<article class="shelf-continue">${bookCover(current)}
      <div><p class="eyebrow">${state.shelfTab === 'user' ? '读到这里' : `${esc(state.names[state.shelfTab])}最近在读`}</p><h2>${esc(current.title)}</h2>
      ${state.shelfTab === 'user' && readingUrl(current) ? `<a class="continue-link" href="${esc(readingUrl(current))}" target="_blank" rel="noopener">继续阅读 <span aria-hidden="true">→</span></a>` : ''}</div></article>` : '';
    if (state.shelfTab === 'journal') {
      paintJournal();
      return;
    }
    const books=list.filter(b=>!b.source_kind||b.source_kind==='book');
    const articles=list.filter(b=>b.source_kind==='article'||b.source_kind==='text');
    const bookActions=b=>`<details class="book-menu"><summary aria-label="《${esc(b.title)}》更多操作">⋯</summary>
        <div>${readingUrl(b) ? `<a href="${esc(readingUrl(b))}" target="_blank" rel="noopener">打开阅读器</a>` : ''}
          <button type="button" data-shelf-action="${onShelf(b,'user') ? 'remove' : 'save'}" data-book-id="${b.id}">${onShelf(b,'user') ? '从我的书架移出' : '放到我的书架'}</button></div>
      </details>`;
    $('shelfGrid').innerHTML = `<header class="shelf-heading"><h2>藏书</h2><span>${books.length} 本 ${state.shelfTab==='user'?'<button type="button" class="ghost" id="openClip">放到书架</button>':''}</span></header>` +
      (books.length ? `<div class="book-grid">${books.map(b=>`<article class="book-tile"><div class="book-visual">
        <button type="button" class="book-link" data-shelf-book="${b.id}" aria-label="查看《${esc(b.title)}》的笔记">
          ${bookCover(b)}${ribbons(b)}
        </button>${bookActions(b)}</div><span class="book-title">${esc(b.title)}</span>${b.finished_at?'<span class="eyebrow">已读完</span>':''}</article>`).join('')}</div>`
       : '<p class="paper-empty">这里还没有电子书。</p>');
    $('clippings').innerHTML=`<section class="clipping-section"><header class="shelf-heading"><h2>长文与剪藏</h2><span>${articles.length} 篇</span></header>
      ${articles.length?`<ul class="clipping-list">${articles.map(article=>{
        const source=safeLink(article.source_url), href=readingUrl(article), people=(article.members||[]).map(p=>state.names[p]).join('、');
        const who=state.names[article.source_added_by]||'';
        const kind=article.source_kind==='article'?'网页剪藏':'手稿';
        return `<li><div class="clipping-info">
          ${href?`<a class="clipping-title" href="${esc(href)}" target="_blank" rel="noopener">${esc(article.title)}</a>`:`<strong>${esc(article.title)}</strong>`}
          <p>${source?`<a href="${esc(source)}" rel="noopener noreferrer" target="_blank">${esc(article.source_site||'原网页')}</a>`:esc(kind)}
            ${article.source_author?' · '+esc(article.source_author):''}
            ${who?' · '+esc(who)+'上架':''} ${esc(when(article.source_added_at||article.added_at))}
            ${(article.members||[]).length>1?' · '+esc(people)+'共读':''}</p></div>
          <button class="ghost" type="button" data-shelf-book="${article.id}">批注</button>
          ${bookActions(article)}</li>`;
      }).join('')}</ul>`:'<p class="paper-empty">还没有长文或剪藏。</p>'}</section>`;
    paintShelfNotes();
  }
  function renderInvite() {
    const panel = $('invitePanel'), book = state.books.find(b=>b.id===state.bookId);
    if (!book || !onShelf(book,'user')) { panel.hidden=true; return; }
    panel.innerHTML = PERSONAL.filter(p=>p!=='user').map(p=>onShelf(book,p)
      ? `<span>${esc(state.names[p])}的书架上已有</span>`
      : `<button class="ghost" type="button" data-shelf-invite="${p}" data-book-id="${book.id}">邀请 ${esc(state.names[p])}</button>`).join('');
  }

  /* ── rendering ──────────────────────────────── */
  function marksFor(id) { return (state.view.marks || []).filter((m) => m.comment_id === id && m.kind === 'reply'); }
  function markHtml(m) {
    const n = esc(state.names[m.speaker] || m.speaker);
    if (m.status === 'invited') return `<span class="mark">已给${n}留下邀请</span>`;
    if (m.status === 'unread') return `<span class="mark">${esc(state.names[m.speaker])}还没读到这里</span>`;
    if (m.status === 'pending') return `<span class="mark pending">${n} 正在读…</span>`;
    if (m.status === 'read') return `<span class="mark">${n} 已读</span>`;
    if (m.status === 'error') return `<span class="mark" title="${esc(m.detail || '')}">${n} 没接上</span>`;
    return '';
  }
  function quoteHtml(c, idx, from) {
    const quote = c.selected_text || c.quote || '';
    const attrs = `class="quote${quote ? '' : ' excerpt'}" data-open="${idx}" title="看上下文"`
      + (from && from.thread ? ` data-from-thread="${esc(from.thread)}"` : '')
      + (from && from.card ? ` data-from-card="${esc(from.card)}"` : '');
    if (quote) return `<p ${attrs}>「${esc(quote)}」</p>`;
    const ex = (state.view.excerpts || {})[idx];
    return ex ? `<p ${attrs}>${esc(ex)}${ex.length >= 240 ? '…' : ''}</p>` : '';
  }
  function whoHtml(c, extra) {
    return `<div class="who"><span class="dot ${c.speaker}"></span><b>${esc(state.names[c.speaker] || c.speaker)}</b><span>${when(c.created_at)}</span>${extra || ''}</div>`;
  }
  const privTag = (c) => (c.visibility && c.visibility !== 'shared' ? '<span class="tag">仅自己可见</span>' : '');

  function composerHtml(key, target, isPrivate = target.visibility !== 'shared') {
    const to = state.names[target.speaker] || target.speaker;
    const busy = state.sending.has(key) ? ' disabled' : '';
    const invite = !isPrivate && target.visibility === 'shared'
      ? `<button class="ghost" type="button" data-send="${key}" data-target="${target.id}" data-discussion="1"${busy}>邀请讨论</button>` : '';
    const hint = invite && target.speaker === 'user' ? '<p class="hint">想请谁来聊？在回复里 @ 那个人。</p>' : '';
    return `<div class="composer" data-key="${key}">
      <div class="to"><span>回复 ${esc(to)}：${esc((target.content || '').slice(0, 26))}${(target.content || '').length > 26 ? '…' : ''}</span></div>
      <textarea data-draft="${key}" placeholder="写在页边…">${esc(state.drafts[key] || '')}</textarea>
      ${hint}
      <div class="row">${invite}<button class="send" type="button" data-send="${key}" data-target="${target.id}"${busy}>留下回复</button></div>
    </div>`;
  }

  function carryMenu(id) {
    return `<details class="carry-menu"><summary>带去聊天</summary><div>
      ${[['aion',state.names.aion+'的私聊'],['connor',state.names.connor+'的私聊'],['group','三人群聊']].map(([key,label])=>
        `<button type="button" data-carry-target="${key}" data-carry-note="${id}">${esc(label)}</button>`).join('')}
    </div></details>`;
  }
  async function carryToChat(button) {
    button.disabled=true;
    try {
      const data=await api('/api/study/chat-reference',{method:'POST',body:JSON.stringify({
        book_id:state.bookId,note_id:Number(button.dataset.carryNote),target:button.dataset.carryTarget,
      })});
      if(!['/chat','/chatroom?view=lumi','/chatroom'].includes(data.location))throw new Error('找不到对应聊天');
      localStorage.setItem('aion_memory_forward_draft',JSON.stringify({...data.draft,created_at:Date.now()}));
      location.assign(data.location);
    }catch(e){status(e.message);button.disabled=false;}
  }

  function personalCard(c) {
    const key = 'card-' + c.id;
    let foot = '';
    if (c.responses && c.thread) foot += `<button type="button" data-thread="${c.thread}">${c.responses} 条回应 ›</button>`;
    else foot += `<button type="button" data-compose="${key}" data-target="${c.id}">回复</button>`;
    const marks = marksFor(c.id).map(markHtml).join('');
    const from = { card: String(c.id) };
    if (c.thread) from.thread = c.thread;
    return `<article class="card" data-id="${c.id}">
      ${whoHtml(c, privTag(c))}
      ${quoteHtml(c, c.paragraph_idx, from)}
      <p class="text">${esc(c.content)}</p>
      ${marks ? `<div class="marks">${marks}</div>` : ''}
      <div class="foot">${foot}${carryMenu(c.id)}</div>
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
      ${quoteHtml(t, t.paragraph_idx, { thread: t.key })}
      ${msgs}
      <div class="foot">${carryMenu(target.id)}</div>
      ${composerHtml(key, target, t.private)}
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
      const who = state.names[PERSONAL.includes(state.shelfTab) ? state.shelfTab : 'user'];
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
    if (state.flash && state.tab === 'discuss' && !inContext()) {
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

  /* ── context view ───────────────────────────── */
  function markedText(text, marks) {
    if (!marks || !marks.length) return esc(text);
    const cuts = marks
      .map((m) => ({ start: Math.max(0, m.start), end: Math.min(text.length, m.end), speaker: m.speaker }))
      .filter((m) => m.end > m.start)
      .sort((a, b) => a.start - b.start || b.end - a.end);
    let out = '', i = 0;
    for (const m of cuts) {
      if (m.start < i) continue;
      out += esc(text.slice(i, m.start));
      out += `<mark class="hl ${esc(m.speaker || '')}">${esc(text.slice(m.start, m.end))}</mark>`;
      i = m.end;
    }
    return out + esc(text.slice(i));
  }

  function renderContext() {
    const bookLabel = ctx.title ? `《${ctx.title}》` : '';
    const pos = ctx.total ? `${ctx.start + 1}–${ctx.last + 1} / ${ctx.total} 段` : '';
    $('ctxTitle').textContent = [bookLabel, pos].filter(Boolean).join(' · ');
    const before = $('ctxBefore');
    const after = $('ctxAfter');
    before.disabled = ctx.at_start || ctx.loading;
    after.disabled = ctx.at_end || ctx.loading;
    before.textContent = ctx.at_start ? '已经到开头了' : '再往前';
    after.textContent = ctx.at_end ? '已经到结尾了' : '再往后';
    $('ctxParas').innerHTML = ctx.paragraphs.map((p) => {
      const notes = (p.notes || []).map((n) => {
        const q = n.selected_text ? `<p class="q">「${esc(n.selected_text)}」</p>` : '';
        const more = n.responses ? `<span class="tag">${n.responses} 条回应</span>` : '';
        return `<div class="ctx-note${state.noteFocus===n.id?' is-selected':''}" id="ctx-note-${n.id}">${whoHtml(n, (n.visibility !== 'shared' ? privTag(n) : '') + more)}${q}<p class="text">${esc(n.content)}</p></div>`;
      }).join('');
      const go = p.thread ? `<div class="ctx-actions"><button type="button" class="linkish" data-goto-thread="${esc(p.thread)}">去讨论 ›</button></div>` : '';
      return `<article class="ctx-para${p.idx === ctx.focus ? ' is-focus' : ''}" data-idx="${p.idx}" id="ctx-p-${p.idx}">
        <div class="ctx-idx">第 ${p.idx + 1} 段</div>
        <div class="text">${markedText(p.content, p.marks)}</div>
        ${notes ? `<div class="ctx-notes">${notes}</div>` : ''}
        ${p.idx === ctx.focus ? go : ''}
      </article>`;
    }).join('') || '<div class="empty">这一段暂时读不到。</div>';
  }

  function scrollToFocus() {
    const el = document.getElementById('ctx-p-' + ctx.focus);
    if (el) el.scrollIntoView({ block: 'center', behavior: 'auto' });
  }

  function applySlice(data, mode) {
    ctx.title = (data.book || {}).title || '';
    ctx.total = (data.book || {}).total || 0;
    ctx.focus = data.focus;
    if (mode === 'before') {
      const seen = new Set(ctx.paragraphs.map((p) => p.idx));
      ctx.paragraphs = data.paragraphs.filter((p) => !seen.has(p.idx)).concat(ctx.paragraphs);
      ctx.start = data.start;
      ctx.at_start = data.at_start;
    } else if (mode === 'after') {
      const seen = new Set(ctx.paragraphs.map((p) => p.idx));
      ctx.paragraphs = ctx.paragraphs.concat(data.paragraphs.filter((p) => !seen.has(p.idx)));
      ctx.last = data.last;
      ctx.at_end = data.at_end;
    } else {
      ctx.paragraphs = data.paragraphs;
      ctx.start = data.start;
      ctx.last = data.last;
      ctx.at_start = data.at_start;
      ctx.at_end = data.at_end;
    }
  }

  async function loadContext(focus) {
    ctx.loading = true;
    ctx.focus = focus;
    renderContext();
    try {
      const data = await api(`/api/study/books/${state.bookId}/context?focus=${focus}`);
      applySlice(data, 'reset');
      renderContext();
      scrollToFocus();
    } finally {
      ctx.loading = false;
      renderContext();
    }
  }

  async function extendContext(direction) {
    if (ctx.loading) return;
    if (direction === 'before' && ctx.at_start) return;
    if (direction === 'after' && ctx.at_end) return;
    const start = direction === 'before' ? Math.max(0, ctx.start - STEP) : ctx.last + 1;
    const count = direction === 'before' ? ctx.start - start : STEP;
    if (count <= 0) return;
    ctx.loading = true;
    renderContext();
    const anchor = direction === 'before' ? $('ctxParas').firstElementChild : null;
    const top = anchor ? anchor.getBoundingClientRect().top : 0;
    try {
      const data = await api(`/api/study/books/${state.bookId}/context?focus=${ctx.focus}&start=${start}&count=${count}`);
      if (!data.paragraphs || !data.paragraphs.length) {
        if (direction === 'before') ctx.at_start = true;
        else ctx.at_end = true;
      } else {
        applySlice(data, direction);
      }
      renderContext();
      if (anchor && direction === 'before') {
        window.scrollBy(0, anchor.getBoundingClientRect().top - top);
      }
    } catch (e) {
      status(e.message);
    } finally {
      ctx.loading = false;
      renderContext();
    }
  }

  function goToThread(key) {
    state.returnTo = { thread: key };
    state.tab = 'discuss';
    state.flash = key;
    state.contextFocus = null;
    ctx.paragraphs = [];
    writeListHash();
    showBrowse();
    render();
    restorePlace();
  }

  /* ── data ───────────────────────────────────── */
  async function loadShelf() {
    const data = await api('/api/study/shelf');
    state.people = data.people || [];
    for (const p of state.people) state.names[p.key] = p.label;
    state.shelves = data.shelves || {};
    const items = [...(state.shelves.user || []), ...(state.shelves.aion || []), ...(state.shelves.connor || [])];
    state.books = [...new Map(items.slice().reverse().map(b=>[b.id,b])).values()];
    renderShelf();
    if(state.shelfTab==='journal')void loadJournal();else void loadShelfNotes();
  }
  async function loadBook(force) {
    if (!state.bookId) { state.view = null; if (!inContext()) render(); return; }
    const bookId = state.bookId;
    let data;
    try { data = await api(`/api/study/books/${bookId}`); }
    catch (e) {
      if (state.bookId === bookId) {
        state.view = null; state.version = '';
        if (!inContext()) render();
      }
      throw e;
    }
    if (bookId !== state.bookId) return;
    if (!force && data.version === state.version) return;
    state.version = data.version;
    state.view = data;
    const source=data.book?.source, meta=$('bookSource');
    const original=safeLink(source?.source_url);
    meta.hidden=!source;
    meta.innerHTML=source?`${esc(source.author||'')}${source.author?' · ':''}${esc(state.names[source.added_by]||'')}收藏于${esc(when(source.added_at))}${original?` · <a href="${esc(original)}" target="_blank" rel="noopener noreferrer">原文链接</a>`:''}`:'';
    renderShelf();
    if (!inContext()) render();
  }

  async function send(key, targetId, inviteDiscussion) {
    const ta = document.querySelector(`textarea[data-draft="${key}"]`);
    const content = (ta ? ta.value : '').trim();
    if (!content || state.sending.has(key) || !state.view) return;
    const all = [...Object.values(state.view.cards).flat(), ...state.view.threads.flatMap((t) => t.messages)];
    const target = all.find((c) => c.id === Number(targetId));
    if (!target) { status('这条批注已经不在书页上了。'); return; }
    state.sending.add(key);
    const buttons = document.querySelectorAll(`[data-send="${key}"]`);
    buttons.forEach((button) => { button.disabled = true; });
    try {
      await api(`/api/study/books/${state.bookId}/reply`, {
        method: 'POST', body: JSON.stringify({ parent_id: target.id, content, invite_discussion: inviteDiscussion }),
      });
      delete state.drafts[key]; state.focusKey = null;
      if (key.startsWith('card-')) state.openComposer = null;
      delete state.targets[key];
      status('');
      await loadBook(true);
    } catch (e) { status(e.message); }
    finally {
      state.sending.delete(key);
      document.querySelectorAll(`[data-send="${key}"]`).forEach((button) => { button.disabled = false; });
    }
  }

  let clipToken=null;
  function openClip(){
    clipToken=null;$('clipForm').reset();$('clipForm').hidden=false;$('clipPreview').hidden=true;$('clipStatus').textContent='';
    $('clipForm').elements.kind.dispatchEvent(new Event('change'));
    $('clipDialog').showModal();
  }
  const review = $('studyReview'), recapForm = $('recapForm');
  $('openReview').onclick = async () => {
    review.showModal();
    $('recapOptions').open = false;
    $('recapStatus').textContent = '';
    const submit = recapForm.querySelector('button');
    submit.disabled = true;
    try {
      const {config, models} = await api('/api/study/recaps');
      const select = recapForm.elements.namedItem('model');
      select.replaceChildren(new Option('未选择', ''));
      for (const [key, provider] of Object.entries(models)) select.add(new Option(provider + ' · ' + key, key));
      if (config.model && !models[config.model]) select.add(new Option('已不可用 · ' + config.model, config.model));
      for (const [key, value] of Object.entries(config)) recapForm.elements.namedItem(key).value = value;
      submit.disabled = false;
    } catch (err) { $('recapStatus').textContent = err.message; }
  };
  $('closeReview').onclick = () => review.close();
  review.onclose = () => {
    $('studyHits').replaceChildren(); $('reviewSearch').reset(); $('reviewStatus').textContent = '';
  };
  recapForm.onsubmit = async (e) => {
    e.preventDefault();
    const submit = recapForm.querySelector('button');
    submit.disabled = true;
    try {
      await api('/api/study/recaps',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(recapForm)))});
      $('recapStatus').textContent = '已保存。已有前情会保留。';
      $('recapStatus').scrollIntoView({block:'nearest'});
    } catch(err) { $('recapStatus').textContent = err.message; }
    finally { submit.disabled = false; }
  };
  async function recall(query) {
    const button = $('reviewSearch').querySelector('button');
    button.disabled = true;
    $('reviewStatus').textContent = '查找中…';
    $('studyHits').replaceChildren();
    try {
      const payload = query.startsWith('cr:') ? {source:query} : {query};
      const {hits} = await api('/api/study/search',{method:'POST',body:JSON.stringify(payload)});
      if (!review.open) return;
      $('reviewStatus').textContent = hits.length ? '以知的身份查阅' : '没有找到仍可查阅的记录。';
      const names = {bookmark:'书签',stop:'停点',thread:'私人脉络',journal:'手记',comment:'页边',recap:'前情',text:'原文'};
      for (const hit of hits) {
        const box = document.createElement('article');
        const link = document.createElement('a');
        link.target='_blank';link.rel='noopener';link.href=readingUrl({id:hit.book_id});
        link.textContent='《'+hit.title+'》 · '+names[hit.source.split(':')[2]]+' ↗';
        const p=document.createElement('p');
        p.textContent=hit.content;
        box.append(link,p);
        const original=document.createElement('button');
        original.className='ghost'; original.textContent='查看原件';
        if (!payload.source) { original.onclick=()=>recall(hit.source);box.append(original); }
        else {
          const ref=document.createElement('small');
          ref.textContent='来源引用 · '+hit.source;box.append(ref);
        }
        $('studyHits').append(box);
      }
    } catch(err) { $('reviewStatus').textContent=err.message; }
    finally { button.disabled=false; }
  }
  $('reviewSearch').onsubmit = e => {e.preventDefault();void recall(e.target.elements.query.value.trim());};
  $('closeClip').addEventListener('click',()=>$('clipDialog').close());
  $('clipForm').elements.kind.addEventListener('change',event=>{
    const manual=event.target.value==='text';
    $('clipTextLabel').hidden=!manual;
    $('clipUrlLabel').firstChild.textContent=manual?'原网页链接（可不填）':'原网页链接';
  });
  $('clipForm').addEventListener('submit',async event=>{
    event.preventDefault();
    const form=event.currentTarget, button=form.querySelector('button[type=submit]'), fields=Object.fromEntries(new FormData(form));
    if(button.disabled)return;
    if(fields.kind!=='text')delete fields.content;
    button.disabled=true;$('clipStatus').textContent='正在提取原文…';
    try {
      const data=await api('/api/study/clip/preview',{method:'POST',body:JSON.stringify(fields)});
      clipToken=data.token;
      $('clipForm').hidden=true;
      $('clipPreview').hidden=false;
      $('clipPreview').innerHTML=`<article><h3>${esc(data.title)}</h3>
        <p>${esc([data.author,data.site].filter(Boolean).join(' · '))} · ${data.paragraphs} 段${data.images?` · ${data.images} 张已保存图片`:''}</p>
        <div class="clip-excerpt">${esc(data.excerpt)}</div><p class="eyebrow">末段</p><div class="clip-excerpt clip-end">${esc(data.ending)}</div>
        <p>${esc((data.warnings||[]).join('；'))}</p></article>
        <button type="button" class="ghost" id="clipBack">返回修改</button> <button type="button" class="send" id="saveClip">确认上架</button>`;
      $('clipStatus').textContent='请核对开头和末段；如果内容不全，返回改为粘贴完整正文。';
      $('clipBack').onclick=()=>{clipToken=null;form.hidden=false;$('clipPreview').hidden=true;$('clipStatus').textContent='';};
      $('saveClip').onclick=async(event)=>{
        const save=event.currentTarget; if(!clipToken||save.disabled)return;
        save.disabled=true;
        try {
          await api('/api/study/clip',{method:'POST',body:JSON.stringify({token:clipToken})});
          clipToken=null;$('clipDialog').close();await loadShelf();showShelfStatus('已将正文和来源保存到书架。');
        }catch(e){$('clipStatus').textContent=e.message;save.disabled=false;}
      };
    }catch(e){
      $('clipStatus').textContent=e.message+'；也可以选择「粘贴长文」。';
    }finally{button.disabled=false;}
  });

  /* ── events ─────────────────────────────────── */
  document.addEventListener('input', (e) => {
    const key = e.target.dataset && e.target.dataset.draft;
    if (key) { state.drafts[key] = e.target.value; state.focusKey = key; }
  });
  document.addEventListener('focusin', (e) => { if (e.target.dataset && e.target.dataset.draft) state.focusKey = e.target.dataset.draft; });
  document.addEventListener('focusout', (e) => { if (e.target.dataset && e.target.dataset.draft) setTimeout(() => { if (!document.activeElement || !document.activeElement.dataset.draft) state.focusKey = null; }, 0); });
  document.addEventListener('click', async (e) => {
    const t = e.target.closest('button, [data-open], [data-goto-thread], [data-journal-link]');
    if (!t) return;
    if (t.id === 'ctxBack') { closeContext(); return; }
    if (t.id === 'ctxBefore') { extendContext('before'); return; }
    if (t.id === 'ctxAfter') { extendContext('after'); return; }
    if (t.dataset.gotoThread) { goToThread(t.dataset.gotoThread); return; }
    if(t.dataset.carryTarget){await carryToChat(t);return;}
    if(t.id==='openClip'){openClip();return;}
    if(t.dataset.shelfNotes){void loadShelfNotes({all:t.dataset.shelfNotes==='all',more:t.dataset.shelfNotes==='more'});return;}
    if(t.dataset.journalFilter){state.journalFilter=t.dataset.journalFilter;void loadJournal();return;}
    if(t.dataset.journalLink){e.preventDefault();history.pushState({},'',t.href);await syncFromLocation();await loadBook(true);restorePlace();return;}
    if (t.dataset.libraryTab || t.id === 'backToShelf') {
      if(t.dataset.libraryTab) state.shelfTab=t.dataset.libraryTab;
      state.bookId=null; state.noteFocus=null; state.view=null; state.returnTo={}; state.contextFocus=null;state.version='';
      showShelfStatus('');writeListHash();renderShelf();if(state.shelfTab==='journal')void loadJournal();else void loadShelfNotes();return;
    }
    if (t.dataset.shelfBook) {
      state.bookId=Number(t.dataset.shelfBook);state.noteFocus=null;state.tab='user';state.returnTo={};
      $('invitePanel').hidden=true;writeListHash();renderShelf();
      await loadBook(true).catch(e=>status(e.message));return;
    }
    if (t.dataset.shelfAction || t.dataset.shelfInvite || t.dataset.undoRemoval) {
      const action=t.dataset.shelfAction || (t.dataset.shelfInvite?'invite':'save');
      const book=Number(t.dataset.bookId || state.removedBook);
      await shelfAction(book,action,t.dataset.shelfInvite,t);
      if(action==='invite')renderInvite();
      return;
    }
    if (t.dataset.tab) {
      state.tab = t.dataset.tab; state.openComposer = null; state.returnTo = {};
      renderShelf(); writeListHash(); await loadBook(true).catch((x) => status(x.message)); return;
    }
    if (t.dataset.thread) { state.tab = 'discuss'; state.flash = t.dataset.thread; state.returnTo = { thread: t.dataset.thread }; writeListHash(); renderShelf(); render(); restorePlace(); return; }
    if (t.dataset.compose) { state.openComposer = state.openComposer === t.dataset.compose ? null : t.dataset.compose; state.focusKey = t.dataset.compose; render(); return; }
    if (t.dataset.pick) { state.targets[t.dataset.pick] = Number(t.dataset.target); state.focusKey = t.dataset.pick; render(); return; }
    if (t.dataset.send) { send(t.dataset.send, t.dataset.target, t.dataset.discussion === '1'); return; }
    if (t.dataset.open != null && t.dataset.open !== '') {
      const from = {};
      if (t.dataset.fromThread) from.thread = t.dataset.fromThread;
      if (t.dataset.fromCard) from.card = t.dataset.fromCard;
      openContext(Number(t.dataset.open), from);
    }
  });
  $('bookSelect').addEventListener('change', async (e) => {
    state.bookId = Number(e.target.value) || null; state.version = ''; state.returnTo = {};
    writeListHash(); renderShelf();
    await loadBook(true).catch((x) => status(x.message));
  });
  document.addEventListener('error', (e) => { if(e.target.matches?.('.book-cover img')) e.target.remove(); }, true);
  $('inviteBtn').addEventListener('click', () => { const p = $('invitePanel'); renderInvite(); p.hidden = !p.hidden; });
  window.addEventListener('pageshow',e=>{if(e.persisted)void loadShelf().then(loadInvites).catch(()=>{});});
  window.addEventListener('popstate', () => { syncFromLocation().catch((e) => status(e.message)); });

  fetch('/api/coread-door', { cache: 'no-store' }).then((r) => (r.ok ? r.json() : null)).then((d) => {
    if (!d || !d.url) return;
    state.coreadUrl = d.url;
    const a = $('goRead'); renderShelf();void loadInvites();
    a.title = d.via === 'lan' ? '从家里的局域网进入共读室' : '从公网入口进入共读室';
  }).catch(() => {});

  (async function start() {
    readHash();
    try {
      await loadShelf();
      await attachReferencePosition();
      renderShelf();
      await loadBook(true);
      if (state.contextFocus != null && state.bookId) {
        showContextShell();
        await loadContext(state.contextFocus);
      } else {
        writeListHash();
        restorePlace();
      }
    } catch (e) { status(e.message || '书房暂时连不上共读室'); render(); }
    setInterval(() => {
      if(document.hidden)return;
      if(state.bookId)loadBook(false).catch(()=>{});
      else if(state.shelfTab!=='journal')void loadShelfNotes({quiet:true});
    }, POLL_MS);
  })();
})();
