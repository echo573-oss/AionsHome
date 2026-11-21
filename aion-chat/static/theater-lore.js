/* ══════════════════════════════════════════════════
   小剧场 · 关键词世界书 + 角色卡导入（对话模式）
   - 世界书管理弹窗：条目增删改、导入/导出 SillyTavern 世界书 JSON、试一试匹配
   - 挂到当前剧场 / 当前角色
   - 每条 AI 回复下显示「📖 触发：…」，方便发现误触发
   - 角色管理里导入 PNG / JSON 角色卡（只取文字，脚本一律丢弃）
   ══════════════════════════════════════════════════ */
window.TheaterLore = (function () {
  const LOGIC_LABELS = ['还需包含其中任一', '不能全部都包含', '不能包含其中任何一个（排除词）', '还需全部包含'];
  const state = { books: [], current: null, dirty: false, busy: false };

  function esc(s) {
    return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  async function req(url, method = 'GET', body, isForm = false) {
    const opts = { method, headers: {} };
    if (isForm) opts.body = body;
    else if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${res.status}`);
    return data;
  }
  function toast(msg) { (window.showToast || alert)(msg); }
  async function loadBooks() {
    state.books = await req('/api/theater/lorebooks');
    return state.books;
  }

  /* ── 触发记录 ── */
  function hitsHtml(m) {
    const hits = Array.isArray(m?.lore_hits) ? m.lore_hits : [];
    if (!hits.length || m.role !== 'assistant') return '';
    const names = hits.map(h => esc(h.title)).join('、');
    const items = hits.map(h => {
      const why = h.constant ? '常驻' : `命中「${(h.keys || []).map(esc).join('」「')}」`;
      return `<li><b>${esc(h.title)}</b><span> · ${esc(h.book)} · ${why}</span></li>`;
    }).join('');
    return `<details class="lore-hits" data-lore-for="${esc(m.id)}"><summary title="这条回复参考了哪些世界书条目">📖 触发：${names}</summary><ul>${items}</ul></details>`;
  }
  function updateHits(msgId, hits) {
    const msg = (typeof currentMessages !== 'undefined' ? currentMessages : []).find(x => x.id === msgId);
    if (msg) msg.lore_hits = hits;
    const row = document.querySelector(`.msg-row[data-id="${CSS.escape(msgId)}"]`);
    if (!row) return;
    row.querySelector('.lore-hits')?.remove();
    const html = hitsHtml({ id: msgId, role: 'assistant', lore_hits: hits });
    if (html) row.querySelector('.msg-bubbles')?.insertAdjacentHTML('afterend', html);
  }

  /* ── 世界书弹窗 ── */
  function dialog() {
    let d = document.getElementById('loreDialog');
    if (!d) {
      document.body.insertAdjacentHTML('beforeend', '<dialog class="studio-dialog lore-dialog" id="loreDialog" aria-labelledby="loreDialogTitle"></dialog>');
      d = document.getElementById('loreDialog');
      d.addEventListener('cancel', e => { if (!confirmDiscard()) e.preventDefault(); });
      d.addEventListener('input', onInput);
      d.addEventListener('change', onInput);
    }
    return d;
  }
  function confirmDiscard() {
    return !state.dirty || confirm('世界书有未保存的修改，放弃修改？');
  }
  function currentConv() {
    return (typeof conversations !== 'undefined' ? conversations : []).find(c => c.id === currentConvId);
  }
  function currentPersona() {
    return (typeof personas !== 'undefined' ? personas : []).find(p => p.id === currentPersonaId);
  }
  function keysText(keys) { return Array.isArray(keys) ? keys.join('\n') : String(keys || ''); }

  function entryHtml(e) {
    const tags = [e.constant ? '常驻' : '', e.disable ? '停用' : ''].filter(Boolean).map(t => `<em>${t}</em>`).join('');
    const summaryKeys = e.constant ? '始终放入' : ((e.key || []).slice(0, 4).map(esc).join('、') || '（还没有关键词）');
    return `<details class="lore-entry" data-uid="${e.uid}">
      <summary><span class="lore-entry-title">${esc(e.comment || (e.key || [])[0] || '未命名条目')}</span><small>${summaryKeys}</small>${tags}</summary>
      <label>标题 / 备注<input data-f="comment" maxlength="200" value="${esc(e.comment)}"></label>
      <label>主关键词（命中任一即触发；每行一个，或用逗号、顿号分隔；写成 /正则/ 也可以）<textarea data-f="key" rows="2">${esc(keysText(e.key))}</textarea></label>
      <div class="lore-grid">
        <label>次要关键词（可选）<textarea data-f="keysecondary" rows="2">${esc(keysText(e.keysecondary))}</textarea></label>
        <label>次要关键词的规则<select data-f="selectiveLogic">${LOGIC_LABELS.map((l, i) => `<option value="${i}" ${Number(e.selectiveLogic) === i ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
      </div>
      <label>内容（触发后放进提示词，可用 {{char}} / {{user}}）<textarea data-f="content" rows="5" maxlength="20000">${esc(e.content)}</textarea></label>
      <div class="lore-grid lore-grid-4">
        <label>顺序（越大越优先）<input data-f="order" type="number" value="${esc(e.order)}"></label>
        <label>触发概率 %<input data-f="probability" type="number" min="0" max="100" value="${esc(e.probability)}"></label>
        <label>扫描条数（空=跟随）<input data-f="scanDepth" type="number" min="0" max="100" value="${e.scanDepth ?? ''}"></label>
        <div class="lore-checks">
          <label><input type="checkbox" data-f="constant" ${e.constant ? 'checked' : ''}> 常驻</label>
          <label><input type="checkbox" data-f="disable" ${e.disable ? 'checked' : ''}> 停用</label>
        </div>
      </div>
      <div class="lore-entry-actions"><button type="button" class="studio-btn quiet" data-act="del-entry">删除条目</button></div>
    </details>`;
  }

  function render() {
    const d = dialog();
    const b = state.current;
    const conv = currentConv(), persona = currentPersona();
    const options = state.books.map(x => `<option value="${esc(x.id)}" ${b && x.id === b.id ? 'selected' : ''}>${esc(x.name)}（${x.entry_count} 条）</option>`).join('');
    const attach = b ? `<div class="lore-attach">
        <label><input type="checkbox" data-attach="conv" ${conv ? '' : 'disabled'} ${conv && (conv.lorebook_ids || []).includes(b.id) ? 'checked' : ''}> 用于当前剧场${conv ? `「${esc(conv.title)}」` : '（先打开一个剧场）'}</label>
        <label><input type="checkbox" data-attach="persona" ${persona ? '' : 'disabled'} ${persona && (persona.lorebook_ids || []).includes(b.id) ? 'checked' : ''}> 绑定到角色${persona ? `「${esc(persona.name)}」` : '（当前剧场没选角色）'}</label>
      </div>` : '';
    const body = b ? `
      ${attach}
      <div class="lore-grid">
        <label>名称<input data-book="name" maxlength="120" value="${esc(b.name)}"></label>
        <label>说明<input data-book="description" maxlength="2000" value="${esc(b.description)}"></label>
      </div>
      <div class="lore-grid lore-grid-3">
        <label>扫描最近几条消息<input data-book="scan_depth" type="number" min="1" max="100" value="${esc(b.scan_depth)}"></label>
        <label>每轮最多放入字数<input data-book="budget_chars" type="number" min="100" max="50000" value="${esc(b.budget_chars)}"></label>
        <div class="lore-checks"><label title="已触发条目的内容也能再触发别的条目"><input type="checkbox" data-book="recursive" ${b.recursive ? 'checked' : ''}> 递归触发</label></div>
      </div>
      <p class="field-help">关键词按「包含」匹配，不区分大小写，中文直接写词即可。常驻条目每轮都会放入；超出字数上限时，顺序数字大的优先。</p>
      <div class="lore-entries-head"><strong>条目 · ${b.entries.length}</strong><button type="button" class="studio-btn" data-act="add-entry">＋ 新条目</button></div>
      <div class="lore-entries">${b.entries.map(entryHtml).join('') || '<p class="field-help">还没有条目。</p>'}</div>
      <details class="lore-test"><summary>试一试：输入一句话，看会触发哪些条目</summary>
        <textarea id="loreTestText" rows="2" placeholder="例如：今天带团子回老家"></textarea>
        <button type="button" class="studio-btn" data-act="test">试一试</button>
        <div id="loreTestResult" class="lore-test-result"></div>
      </details>` : '<p class="field-help">还没有世界书。可以新建，或导入 SillyTavern 的世界书 JSON。</p>';
    d.innerHTML = `<form method="dialog" onsubmit="return false">
      <header><h2 id="loreDialogTitle">世界书</h2><button type="button" class="studio-btn quiet" data-act="close" aria-label="关闭">✕</button></header>
      <div class="lore-toolbar">
        <select id="loreBookSelect" aria-label="选择世界书" ${state.books.length ? '' : 'disabled'}>${options}</select>
        <button type="button" class="studio-btn" data-act="new">新建</button>
        <button type="button" class="studio-btn" data-act="import">导入</button>
        <button type="button" class="studio-btn" data-act="export" ${b ? '' : 'disabled'}>导出</button>
        <button type="button" class="studio-btn quiet" data-act="delete" ${b ? '' : 'disabled'}>删除</button>
        <input type="file" id="loreImportFile" accept=".json,application/json" hidden>
      </div>
      ${body}
      <footer><span class="lore-status" id="loreStatus">${state.dirty ? '未保存' : ''}</span><button type="button" class="studio-btn" data-act="close">关闭</button><button type="button" class="studio-btn primary" data-act="save" ${b ? '' : 'disabled'}>保存</button></footer>
    </form>`;
    d.querySelectorAll('[data-act]').forEach(el => el.addEventListener('click', onAction));
    d.querySelector('#loreBookSelect')?.addEventListener('change', e => { e.stopPropagation(); selectBook(e.target.value); });
    d.querySelector('#loreImportFile')?.addEventListener('change', e => { e.stopPropagation(); importFile(e.target); });
  }

  function markDirty() { state.dirty = true; const s = document.getElementById('loreStatus'); if (s) s.textContent = '未保存'; }

  function onInput(e) {
    const t = e.target;
    if (!state.current || t.id === 'loreBookSelect' || t.id === 'loreImportFile' || t.id === 'loreTestText') return;
    if (t.dataset.attach) { if (e.type === 'change') attach(t.dataset.attach, t.checked, t); return; }
    if (t.dataset.book) {
      const k = t.dataset.book;
      state.current[k] = t.type === 'checkbox' ? t.checked : (t.type === 'number' ? Number(t.value) : t.value);
      markDirty();
      return;
    }
    const f = t.dataset.f;
    const box = t.closest('.lore-entry');
    if (!f || !box) return;
    const entry = state.current.entries.find(x => String(x.uid) === box.dataset.uid);
    if (!entry) return;
    if (t.type === 'checkbox') entry[f] = t.checked;
    else if (f === 'scanDepth') entry[f] = t.value === '' ? null : Number(t.value);
    else if (t.type === 'number' || f === 'selectiveLogic') entry[f] = Number(t.value);
    else if (f === 'key' || f === 'keysecondary') entry[f] = t.value;  // 保存时由后端拆分
    else entry[f] = t.value;
    if (f === 'probability') entry.useProbability = Number(t.value) < 100;
    markDirty();
  }

  async function onAction(e) {
    const act = e.currentTarget.dataset.act;
    if (state.busy) return;
    try {
      if (act === 'close') { if (confirmDiscard()) { state.dirty = false; dialog().close(); } }
      else if (act === 'new') {
        if (!confirmDiscard()) return;
        const name = prompt('新世界书的名字', '新的世界书');
        if (name === null) return;
        const book = await req('/api/theater/lorebooks', 'POST', { name, entries: [] });
        await loadBooks();
        state.current = book; state.dirty = false; render();
      }
      else if (act === 'import') { if (confirmDiscard()) dialog().querySelector('#loreImportFile').click(); }
      else if (act === 'export') {
        if (state.dirty) { toast('先保存再导出'); return; }
        const a = document.createElement('a');
        a.href = `/api/theater/lorebooks/${encodeURIComponent(state.current.id)}/export`;
        a.download = `${state.current.name || 'worldbook'}.json`;
        document.body.appendChild(a); a.click(); a.remove();
      }
      else if (act === 'delete') {
        if (!confirm(`删除世界书「${state.current.name}」？绑定它的剧场和角色会自动解绑。`)) return;
        await req(`/api/theater/lorebooks/${encodeURIComponent(state.current.id)}`, 'DELETE');
        for (const p of (typeof personas !== 'undefined' ? personas : [])) if (p.lorebook_ids) p.lorebook_ids = p.lorebook_ids.filter(x => x !== state.current.id);
        await loadBooks();
        state.dirty = false;
        await selectBook(state.books[0]?.id || '', true);
        toast('已删除');
      }
      else if (act === 'add-entry') {
        const uid = Math.max(-1, ...state.current.entries.map(x => x.uid)) + 1;
        state.current.entries.push({ uid, comment: '', content: '', key: [], keysecondary: [], selectiveLogic: 0, constant: false, disable: false, order: 100, probability: 100, useProbability: false, scanDepth: null, position: 0, depth: 4 });
        markDirty(); render();
        const el = dialog().querySelector(`.lore-entry[data-uid="${uid}"]`);
        if (el) { el.open = true; el.scrollIntoView({ block: 'center' }); el.querySelector('input')?.focus(); }
      }
      else if (act === 'del-entry') {
        const uid = e.currentTarget.closest('.lore-entry')?.dataset.uid;
        state.current.entries = state.current.entries.filter(x => String(x.uid) !== uid);
        markDirty(); render();
      }
      else if (act === 'save') await save();
      else if (act === 'test') await runTest();
    } catch (err) {
      toast(err.message || '操作失败');
    }
  }

  async function save() {
    state.busy = true;
    try {
      const saved = await req(`/api/theater/lorebooks/${encodeURIComponent(state.current.id)}`, 'PUT', state.current);
      state.current = saved; state.dirty = false;
      await loadBooks();
      render();
      toast('世界书已保存');
    } finally { state.busy = false; }
  }

  async function runTest() {
    if (state.dirty) await save();
    const text = document.getElementById('loreTestText').value;
    const out = document.getElementById('loreTestResult');
    const data = await req('/api/theater/lorebooks/test', 'POST', { book_ids: [state.current.id], text });
    out.innerHTML = data.hits.length
      ? `<ul>${data.hits.map(h => `<li><b>${esc(h.title)}</b> · ${h.constant ? '常驻' : '命中「' + (h.keys || []).map(esc).join('」「') + '」'}</li>`).join('')}</ul>`
      : '<p class="field-help">没有条目被触发。</p>';
  }

  async function selectBook(id, force = false) {
    if (!force && !confirmDiscard()) { render(); return; }
    state.dirty = false;
    state.current = id ? await req(`/api/theater/lorebooks/${encodeURIComponent(id)}`) : null;
    render();
  }

  async function attach(kind, on, checkbox) {
    const id = state.current.id;
    try {
      if (kind === 'conv') {
        const conv = currentConv(); if (!conv) return;
        const ids = new Set(conv.lorebook_ids || []); on ? ids.add(id) : ids.delete(id);
        await req(`/api/theater/conversations/${encodeURIComponent(conv.id)}`, 'PUT', { lorebook_ids: [...ids] });
        conv.lorebook_ids = [...ids];
      } else {
        const p = currentPersona(); if (!p) return;
        const ids = new Set(p.lorebook_ids || []); on ? ids.add(id) : ids.delete(id);
        const saved = await req(`/api/theater/personas/${encodeURIComponent(p.id)}`, 'PUT', { lorebook_ids: [...ids] });
        p.lorebook_ids = saved.lorebook_ids || [...ids];
        syncPersonaRow();
      }
      toast(on ? '已挂上，下一条回复开始生效' : '已取下');
    } catch (err) {
      checkbox.checked = !on;
      toast('设置失败：' + err.message);
    }
  }

  async function importFile(input) {
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    const fd = new FormData(); fd.append('file', file);
    state.busy = true;
    try {
      const data = await req('/api/theater/lorebooks/import', 'POST', fd, true);
      await loadBooks();
      state.busy = false;
      await selectBook(data.book.id, true);
      toast(`已导入「${data.book.name}」，共 ${data.book.entry_count} 条` + (data.notes?.length ? '；' + data.notes.join('；') : ''));
    } catch (err) {
      toast('导入失败：' + err.message);
    } finally { state.busy = false; }
  }

  async function open(bookId) {
    try {
      await loadBooks();
      const want = bookId || state.current?.id || (currentPersona()?.lorebook_ids || [])[0] || (currentConv()?.lorebook_ids || [])[0] || state.books[0]?.id;
      state.dirty = false;
      state.current = want && state.books.some(b => b.id === want) ? await req(`/api/theater/lorebooks/${encodeURIComponent(want)}`) : null;
      render();
      document.getElementById('studioMenu')?.removeAttribute('open');
      if (!dialog().open) dialog().showModal();
    } catch (err) { toast('打开世界书失败：' + err.message); }
  }

  /* ── 角色管理里的角色卡导入 + 世界书绑定 ── */
  function mountPersonaUI() {
    const switcher = document.querySelector('#personaModalOverlay .persona-switcher');
    if (!switcher || document.getElementById('loreCardBtn')) return;
    switcher.insertAdjacentHTML('beforeend', '<button type="button" id="loreCardBtn" title="导入 SillyTavern / TavernAI 角色卡（PNG 或 JSON）">导入角色卡</button><input type="file" id="loreCardFile" accept=".png,.json,image/png,application/json" hidden>');
    document.getElementById('loreCardBtn').addEventListener('click', () => document.getElementById('loreCardFile').click());
    document.getElementById('loreCardFile').addEventListener('change', e => importCard(e.target));
    document.getElementById('personaName').insertAdjacentHTML('afterend', '<div class="lore-persona-row" id="lorePersonaRow"></div>');
  }

  async function syncPersonaRow() {
    const row = document.getElementById('lorePersonaRow');
    if (!row) return;
    const id = document.getElementById('personaEditId')?.value;
    const p = (typeof personas !== 'undefined' ? personas : []).find(x => x.id === id);
    if (!p) { row.innerHTML = '<span class="field-help">保存角色后可以绑定世界书。</span>'; return; }
    if (!state.books.length) { try { await loadBooks(); } catch (_) {} }
    const ids = p.lorebook_ids || [];
    const chips = state.books.map(b => `<label class="lore-chip"><input type="checkbox" value="${esc(b.id)}" ${ids.includes(b.id) ? 'checked' : ''}> ${esc(b.name)}</label>`).join('');
    const greetings = (p.greetings || []).length;
    const notes = p.card?.creator_notes ? `<details class="lore-card-notes"><summary>卡片作者说明</summary><div>${esc(p.card.creator_notes).replace(/\n/g, '<br>')}</div></details>` : '';
    row.innerHTML = `<span class="lore-row-label">世界书：</span>${chips || '<span class="field-help">还没有世界书</span>'}<button type="button" class="lore-link" data-open-lore>管理世界书</button>`
      + (greetings ? `<span class="lore-greet">开场白 ${greetings} 条：新开剧场会自动放上${greetings > 1 ? '，可用 ‹ › 切换' : ''}</span>` : '')
      + notes;
    row.querySelectorAll('.lore-chip input').forEach(cb => cb.addEventListener('change', async () => {
      const set = new Set(p.lorebook_ids || []); cb.checked ? set.add(cb.value) : set.delete(cb.value);
      try {
        const saved = await req(`/api/theater/personas/${encodeURIComponent(p.id)}`, 'PUT', { lorebook_ids: [...set] });
        p.lorebook_ids = saved.lorebook_ids || [...set];
        toast(cb.checked ? '已绑定世界书' : '已解绑世界书');
      } catch (err) { cb.checked = !cb.checked; toast('设置失败：' + err.message); }
    }));
    row.querySelector('[data-open-lore]')?.addEventListener('click', () => open());
  }

  async function importCard(input) {
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    const fd = new FormData(); fd.append('file', file);
    try {
      const data = await req('/api/theater/personas/import-card', 'POST', fd, true);
      if (typeof personas !== 'undefined') personas.push(data.persona);
      await loadBooks().catch(() => {});
      if (typeof openPersonaModal === 'function') openPersonaModal(data.persona.id);
      showImportResult(data);
    } catch (err) {
      toast('导入失败：' + err.message);
    }
  }

  function showImportResult(data) {
    let d = document.getElementById('loreImportResult');
    if (!d) {
      document.body.insertAdjacentHTML('beforeend', '<dialog class="studio-dialog" id="loreImportResult"></dialog>');
      d = document.getElementById('loreImportResult');
    }
    const p = data.persona;
    const list = arr => arr.length ? `<ul>${arr.map(x => `<li>${esc(x)}</li>`).join('')}</ul>` : '<p class="field-help">无</p>';
    d.innerHTML = `<form method="dialog"><header><h2>角色卡已导入</h2><button class="studio-btn quiet" value="cancel" aria-label="关闭">✕</button></header>
      <p>新角色「<b>${esc(p.name)}</b>」已加进角色列表。${(p.greetings || []).length ? `带有 ${p.greetings.length} 条开场白。` : ''}</p>
      ${data.lorebook ? `<p>卡片自带的世界书「${esc(data.lorebook.name)}」（${data.lorebook.entry_count} 条）已导入，并绑定到这个角色。</p>` : ''}
      <label>为了安全，已丢弃（不会运行也不会保存）</label>${list(data.dropped || [])}
      ${(data.notes || []).length ? `<label>提示</label>${list(data.notes)}` : ''}
      <p class="field-help">卡里的 {{char}} / {{user}} 会在发送时换成角色名和你在世界书里设置的称呼。</p>
      <footer><button class="studio-btn primary" value="ok">好</button></footer></form>`;
    d.showModal();
  }

  function mount() {
    const basics = document.querySelector('.studio-menu-basics');
    if (basics && !document.getElementById('loreMenuBtn')) {
      basics.insertAdjacentHTML('beforeend', '<button type="button" class="studio-btn" id="loreMenuBtn" title="关键词世界书：聊到相关内容时自动放入设定">世界书</button>');
      document.getElementById('loreMenuBtn').addEventListener('click', () => open());
    }
    mountPersonaUI();
    if (typeof openPersonaModal === 'function' && !openPersonaModal.__lore) {
      const orig = openPersonaModal;
      openPersonaModal = function (...args) { const r = orig.apply(this, args); syncPersonaRow(); return r; };
      openPersonaModal.__lore = true;
    }
    if (typeof savePersona === 'function' && !savePersona.__lore) {
      const origSave = savePersona;
      savePersona = async function (...args) { const r = await origSave.apply(this, args); syncPersonaRow(); return r; };
      savePersona.__lore = true;
    }
    loadBooks().catch(() => {});
  }

  return { hitsHtml, updateHits, open, mount, syncPersonaRow, _esc: esc, _state: state };
})();
TheaterLore.mount();
