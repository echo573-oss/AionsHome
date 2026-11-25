(function() {
  const CATEGORY_LABELS = {
    all: '全部',
    week: '周卡',
    month: '月卡',
    fact: '提炼事实',
    important: '长期重要',
  };

  const state = {
    store: 'main',
    status: 'pending',
    category: 'all',
    q: '',
    page: 1,
    limit: 20,
    totalPages: 1,
    items: [],
    counts: { week: 0, month: 0, fact: 0, important: 0 },
    editingItem: null,
    forwardingItem: null,
    supersedeTarget: null,
    supersedeStore: 'main',
    supersedePool: new Map(),
    supersedePicked: new Set(),
    supersedeToken: 0,
    supersedeSearchSeq: 0,
    sourcesCache: new Map(),
    expandedSources: new Set(),
    requestSeq: 0,
  };

  const $ = id => document.getElementById(id);
  let searchTimer = null;
  let toastTimer = null;

  function showToast(msg) {
    const el = $('toast');
    if (!el) return;
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, 2400);
  }

  function esc(str) {
    const d = document.createElement('div');
    d.textContent = String(str == null ? '' : str);
    return d.innerHTML;
  }

  function formatTime(item) {
    if (item.memory_time_label) return item.memory_time_label;
    const ts = Number(item.memory_time || item.source_end_ts || item.source_start_ts || item.created_at || 0);
    if (!ts) return '时间未知';
    const d = new Date(ts * 1000);
    const pad = n => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function formatTs(ts) {
    const val = Number(ts || 0);
    if (!val) return '';
    const d = new Date(val * 1000);
    const pad = n => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
      ...opts,
    });
    if (!res.ok) {
      let detail = `请求失败 (${res.status})`;
      try {
        const data = await res.json();
        if (data?.detail) detail = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail);
      } catch (_) {}
      throw new Error(detail);
    }
    return res.json();
  }

  async function refreshUnread() {
    try {
      const data = await api('/api/memory-library/mailbox/unread');
      $('unreadMain').textContent = `待确认 ${data.main || 0}`;
      $('unreadChatroom').textContent = `待确认 ${data.chatroom || 0}`;
    } catch (_) {}
  }

  function renderCategoryChips() {
    document.querySelectorAll('#categoryChips .chip').forEach(btn => {
      const cat = btn.dataset.cat;
      btn.setAttribute('aria-pressed', cat === state.category ? 'true' : 'false');
      if (cat === 'all') {
        const sum = Object.values(state.counts).reduce((a, b) => a + Number(b || 0), 0);
        btn.textContent = `全部 (${sum})`;
      } else {
        btn.textContent = `${CATEGORY_LABELS[cat] || cat} (${state.counts[cat] || 0})`;
      }
    });
  }

  function renderSourcesBlock(item) {
    const itemStore = item._store || state.store;
    const key = `${itemStore}:${item.id}`;
    if (!state.expandedSources.has(key)) return '';
    const cached = state.sourcesCache.get(key);
    if (!cached) {
      return '<div class="mailbox-sources"><div class="note">正在加载来源记忆与对话原文…</div></div>';
    }
    if (cached.error) {
      return `<div class="mailbox-sources"><div class="dialog-error">${esc(cached.error)}</div></div>`;
    }
    const parts = [];
    const originals = cached.detail?.originals || [];
    const related = cached.detail?.related || [];
    const messages = cached.sources?.messages || [];

    if (originals.length) {
      parts.push(`
        <div class="mailbox-sources-section">
          <div class="mailbox-sources-title">合并来源记忆 (${originals.length})</div>
          ${originals.map(o => `
            <div class="mailbox-source-item">
              <div class="mailbox-source-meta">${esc(formatTime(o))}${o.lineage_exact === false ? ' · 同批推测来源' : ''}</div>
              <div class="mailbox-source-body">${esc(o.content || '')}</div>
            </div>
          `).join('')}
        </div>
      `);
    }

    if (messages.length) {
      parts.push(`
        <div class="mailbox-sources-section">
          <div class="mailbox-sources-title">关联对话原文 (${messages.length})</div>
          ${messages.map(m => `
            <div class="mailbox-source-item">
              <div class="mailbox-source-meta">${esc(m.sender_label || m.speaker || m.role || '对话')} · ${esc(formatTs(m.created_at))}</div>
              <div class="mailbox-source-body">${esc(m.content || '')}</div>
            </div>
          `).join('')}
        </div>
      `);
    }

    if (related.length) {
      parts.push(`
        <div class="mailbox-sources-section">
          <div class="mailbox-sources-title">已汇总到上层卡片 (${related.length})</div>
          ${related.map(r => `
            <div class="mailbox-source-item">
              <div class="mailbox-source-meta">${esc(r.mailbox_category_label || '记忆卡')} · ${esc(formatTime(r))}</div>
              <div class="mailbox-source-body">${esc(r.content || '')}</div>
            </div>
          `).join('')}
        </div>
      `);
    }

    if (!parts.length) {
      parts.push('<div class="note">这条记忆没有记录可回溯的子记忆或聊天原文（可能是手动录入或早期自动提炼）。</div>');
    }
    return `<div class="mailbox-sources">${parts.join('')}</div>`;
  }

  function renderList() {
    const listEl = $('mailboxList');
    if (!state.items.length) {
      const tip = state.status === 'pending'
        ? '信箱里暂时没有待确认的高阶记忆，安心去聊天吧。'
        : '当前筛选下还没有已签收记忆。';
      listEl.innerHTML = `<div class="empty">${esc(tip)}</div>`;
      return;
    }

    listEl.innerHTML = state.items.map(item => {
      const itemStore = item._store || state.store;
      const cat = item.mailbox_category || 'important';
      const catLabel = item.mailbox_category_label || CATEGORY_LABELS[cat] || '记忆';
      const confirmed = item.review_state === 'confirmed';
      const sourceOpen = state.expandedSources.has(`${itemStore}:${item.id}`);
      const rangeStr = item.source_start_ts && item.source_end_ts && Math.abs(item.source_end_ts - item.source_start_ts) >= 3600
        ? `${formatTs(item.source_start_ts)} ～ ${formatTs(item.source_end_ts)}`
        : formatTime(item);
      const confirmBtn = confirmed
        ? ''
        : `<button class="mb-btn confirm" type="button" data-action="confirm" data-id="${esc(item.id)}" data-store="${esc(itemStore)}">✓ 确认</button>`;

      return `
        <article class="mailbox-card" data-id="${esc(item.id)}" data-store="${esc(itemStore)}">
          <div class="mailbox-head">
            <span class="mailbox-cat ${esc(cat)}">${esc(catLabel)}</span>
            <span class="mailbox-status ${confirmed ? 'confirmed' : ''}">${confirmed ? '已签收' : '待确认'}</span>
            ${item.unresolved ? '<span class="pill">待解线索</span>' : ''}
            <span class="end">
              <span>${esc(rangeStr)}</span>
              <span>重要度 ${Number(item.importance ?? 0.5).toFixed(2)}</span>
            </span>
          </div>
          <div class="mailbox-content">${esc(item.content || '')}</div>
          <div class="mailbox-meta">
            ${item.keywords ? `<span>关键词：${esc(item.keywords)}</span>` : ''}
          </div>
          ${item.evidence_summary ? `<div class="mailbox-evidence">依据：${esc(item.evidence_summary)}</div>` : ''}
          <div class="mailbox-actions">
            ${confirmBtn}
            <button class="mb-btn" type="button" data-action="edit" data-id="${esc(item.id)}" data-store="${esc(itemStore)}">✎ 修改</button>
            <button class="mb-btn" type="button" data-action="downgrade_daily" data-id="${esc(item.id)}" data-store="${esc(itemStore)}">↓ 降为日常</button>
            <button class="mb-btn" type="button" data-action="cold_archive" data-id="${esc(item.id)}" data-store="${esc(itemStore)}">❄ 冷藏</button>
            <button class="mb-btn" type="button" data-action="supersede" data-id="${esc(item.id)}" data-store="${esc(itemStore)}">⇄ 替代旧记忆</button>
            <button class="mb-btn" type="button" data-action="forward" data-id="${esc(item.id)}" data-store="${esc(itemStore)}">💬 转发聊天</button>
            <button class="mb-btn sources" type="button" data-action="sources" data-id="${esc(item.id)}" data-store="${esc(itemStore)}">${sourceOpen ? '收起来源' : '查看来源'}</button>
          </div>
          ${renderSourcesBlock(item)}
        </article>
      `;
    }).join('');
  }

  async function loadMailbox() {
    const seq = ++state.requestSeq;
    const snap = {
      store: state.store,
      status: state.status,
      category: state.category,
      q: state.q,
      page: state.page,
    };
    const params = new URLSearchParams({
      status: snap.status,
      category: snap.category,
      q: snap.q,
      page: String(snap.page),
      limit: String(state.limit),
    });
    const data = await api(`/api/memory-library/${snap.store}/mailbox?${params.toString()}`);
    if (
      seq !== state.requestSeq ||
      snap.store !== state.store ||
      snap.status !== state.status ||
      snap.category !== state.category ||
      snap.q !== state.q ||
      snap.page !== state.page
    ) {
      return;
    }
    state.items = (data.items || []).map(item => ({ ...item, _store: snap.store }));
    state.page = data.page || 1;
    state.totalPages = Math.max(1, Math.ceil((data.total || 0) / (data.limit || state.limit)));
    state.counts = data.counts || { week: 0, month: 0, fact: 0, important: 0 };

    $('countPending').textContent = `(${data.pending_total ?? 0})`;
    $('countConfirmed').textContent = `(${data.confirmed_total ?? 0})`;
    $('listCount').textContent = `${data.total ?? 0} 条`;
    $('pageInfo').textContent = `第 ${state.page} / ${state.totalPages} 页`;
    $('prevPage').disabled = state.page <= 1;
    $('nextPage').disabled = state.page >= state.totalPages;

    renderCategoryChips();
    renderList();
    refreshUnread();
  }

  async function handleAction(action, id, btnStore) {
    const targetStore = btnStore || state.store;
    const item = state.items.find(x => x.id === id && (x._store || state.store) === targetStore);
    if (!item) return;
    const itemStore = item._store || targetStore;

    if (action === 'sources') {
      const key = `${itemStore}:${id}`;
      if (state.expandedSources.has(key)) {
        state.expandedSources.delete(key);
        renderList();
        return;
      }
      state.expandedSources.add(key);
      renderList();
      if (!state.sourcesCache.has(key)) {
        try {
          const [detail, sources] = await Promise.all([
            api(`/api/memory-library/${itemStore}/${encodeURIComponent(id)}`),
            api(`/api/memory-library/${itemStore}/${encodeURIComponent(id)}/sources`),
          ]);
          state.sourcesCache.set(key, { detail, sources });
        } catch (err) {
          state.sourcesCache.set(key, { error: err.message });
        }
        renderList();
      }
      return;
    }

    if (action === 'edit') {
      openEditDialog(item, itemStore);
      return;
    }

    if (action === 'forward') {
      openForwardDialog(item);
      return;
    }

    if (action === 'supersede') {
      openSupersedeDialog(item, itemStore);
      return;
    }

    if (action === 'cold_archive' && !confirm('确定将这条记忆冷藏吗？冷藏后不再参与向量召回，仍可在需要时通过关键词回溯。')) {
      return;
    }
    if (action === 'downgrade_daily' && !confirm('确定将这条记忆降为日常吗？降级后将保留为日常记录并从记忆信箱移出。')) {
      return;
    }

    try {
      await api(`/api/memory-library/${itemStore}/${encodeURIComponent(id)}/mailbox-action`, {
        method: 'POST',
        body: JSON.stringify({ action }),
      });
      const labels = {
        confirm: '已签收确认',
        downgrade_daily: '已降为日常并签收',
        cold_archive: '已冷藏并移出信箱',
      };
      showToast(labels[action] || '操作完成');
      await loadMailbox();
    } catch (err) {
      showToast(err.message);
    }
  }

  function populateKindOptions(store, currentKind) {
    const options = store === 'main'
      ? [
          ['long_term', '长期重要'],
          ['daily', '日常回忆'],
          ['friend', '朋友相关'],
          ['lan_thought', '岚的想法'],
        ]
      : [
          ['long_term', '长期重要'],
          ['daily', '日常回忆'],
          ['friend', '朋友相关'],
          ['lumi_thought', 'Lumi的想法'],
        ];
    const select = $('editKind');
    select.innerHTML = options.map(([val, text]) => `<option value="${val}">${text}</option>`).join('');
    select.value = options.some(([v]) => v === currentKind) ? currentKind : options[0][0];
  }

  function isLongTermPromotion() {
    return $('editKind').value === 'long_term'
      && !['long_term', 'important'].includes(state.editingItem?.memory_kind);
  }

  function updateEditButton() {
    $('saveEditBtn').textContent = isLongTermPromotion() ? '保存，待签收' : '保存并签收';
  }

  function openEditDialog(item, itemStore) {
    const targetStore = itemStore || item._store || state.store;
    state.editingItem = { ...item, _store: targetStore };
    $('editContent').value = item.content || '';
    $('editKeywords').value = item.keywords || '';
    $('editImportance').value = Number(item.importance ?? 0.5).toFixed(2);
    $('editEvidence').value = item.evidence_summary || '';
    $('editUnresolved').checked = Boolean(item.unresolved);
    $('editError').textContent = '';
    populateKindOptions(targetStore, item.memory_kind || 'long_term');
    updateEditButton();
    $('editDialog').showModal();
  }

  function openForwardDialog(item) {
    state.forwardingItem = item;
    const catLabel = item.mailbox_category_label || CATEGORY_LABELS[item.mailbox_category] || '记忆';
    const timeLabel = formatTime(item);
    $('forwardText').value = `[记忆信箱·${catLabel}] (${timeLabel})\n${item.content || ''}\n\n想和你聊聊这条记忆：`;
    const errEl = $('forwardError');
    if (errEl) errEl.textContent = '';
    $('forwardDialog').showModal();
  }

  function dispatchForwardTarget(target) {
    const text = ($('forwardText').value || '').trim();
    if (!text) {
      showToast('转发内容不能为空');
      return;
    }
    const errEl = $('forwardError');
    if (errEl) errEl.textContent = '';
    const payload = JSON.stringify({
      target,
      memory_id: state.forwardingItem?.id || '',
      text,
      created_at: Date.now(),
    });
    let saved = false;
    try {
      localStorage.setItem('aion_memory_forward_draft', payload);
      if (typeof localStorage.getItem !== 'function' || localStorage.getItem('aion_memory_forward_draft') === payload) {
        saved = true;
      }
    } catch (_) {
      saved = false;
    }
    if (!saved) {
      if (errEl) {
        errEl.textContent = '无法保存草稿到浏览器本地存储，原文已保留在上方输入框中，请手动复制后再前往聊天页。';
      }
      $('forwardText').focus();
      $('forwardText').select?.();
      showToast('草稿保存失败，已保留原文请手动复制');
      return;
    }
    $('forwardDialog').close();

    if (window.parent && window.parent !== window) {
      if (target === 'chat' && typeof window.parent.closeSubPage === 'function') {
        window.parent.closeSubPage(true);
        return;
      }
      if (target === 'chatroom' && typeof window.parent.openSubPage === 'function') {
        window.parent.openSubPage('/chatroom');
        return;
      }
    }
    location.href = target === 'chat' ? '/chat' : '/chatroom';
  }

  function renderSupersedeCandidates(rows) {
    const listEl = $('supersedeList');
    if (!listEl) return;
    if (!rows.length) {
      listEl.innerHTML = '<div class="note">暂无匹配候选，可输入关键词搜索其他活跃记忆。</div>';
      return;
    }
    listEl.innerHTML = rows.map(c => `
      <label class="sup-item">
        <input type="checkbox" data-sup-id="${esc(c.id)}" ${state.supersedePicked.has(c.id) ? 'checked' : ''}>
        <div>
          <div class="sup-item-meta">${esc(c.match_reason || '活跃记忆')} · ${esc(formatTime(c))}</div>
          <div class="sup-item-body">${esc(c.content || '')}</div>
        </div>
      </label>
    `).join('');
  }

  function isSupersedeActive(token, targetId, targetStore) {
    const dlg = $('supersedeDialog');
    if (dlg && dlg.open === false) return false;
    return (state.supersedeToken || 0) === token
      && state.supersedeTarget?.id === targetId
      && (state.supersedeStore || state.store) === targetStore;
  }

  function resetSupersedeDialogState() {
    state.supersedeToken = (state.supersedeToken || 0) + 1;
    state.supersedeSearchSeq = (state.supersedeSearchSeq || 0) + 1;
    state.supersedeTarget = null;
    state.supersedeStore = state.store;
    state.supersedePool = new Map();
    state.supersedePicked = new Set();
    state.supersedeActiveQuery = '';
    state.supersedeAutoLoading = false;
    state.supersedeAutoError = '';
    const btn = $('saveSupersedeBtn');
    if (btn) btn.disabled = false;
    const errEl = $('supersedeError');
    if (errEl) errEl.textContent = '';
  }

  function closeSupersedeDialog() {
    resetSupersedeDialogState();
    const dlg = $('supersedeDialog');
    if (dlg && dlg.open !== false && typeof dlg.close === 'function') dlg.close();
  }

  async function openSupersedeDialog(item, itemStore) {
    const targetStore = itemStore || item._store || state.store;
    const token = state.supersedeToken = (state.supersedeToken || 0) + 1;
    state.supersedeSearchSeq = (state.supersedeSearchSeq || 0) + 1;
    state.supersedeTarget = { ...item, _store: targetStore };
    state.supersedeStore = targetStore;
    state.supersedePool = new Map();
    state.supersedePicked = new Set();
    state.supersedeActiveQuery = '';
    state.supersedeAutoLoading = true;
    state.supersedeAutoError = '';
    if ($('saveSupersedeBtn')) $('saveSupersedeBtn').disabled = false;
    $('supersedeNewPreview').textContent = item.content || '';
    $('supersedeSearchInput').value = '';
    $('supersedeConfirmNew').checked = item.review_state === 'pending';
    $('supersedeError').textContent = '';
    $('supersedeList').innerHTML = '<div class="note">正在查找可能被替代的旧记忆…</div>';
    $('supersedeDialog').showModal();
    try {
      const data = await api(`/api/memory-library/${targetStore}/${encodeURIComponent(item.id)}/supersede-candidates`);
      if (!isSupersedeActive(token, item.id, targetStore)) return;
      state.supersedeAutoLoading = false;
      state.supersedeAutoError = '';
      (data.candidates || []).forEach(c => state.supersedePool.set(c.id, c));
      if (state.supersedeActiveQuery) return;
      renderSupersedeCandidates([...state.supersedePool.values()]);
      if ($('supersedeError')) $('supersedeError').textContent = '';
    } catch (err) {
      if (!isSupersedeActive(token, item.id, targetStore)) return;
      state.supersedeAutoLoading = false;
      state.supersedeAutoError = err.message || '';
      if (state.supersedeActiveQuery) return;
      if ($('supersedeError')) $('supersedeError').textContent = err.message;
      if (state.supersedePool.size === 0) $('supersedeList').innerHTML = '';
    }
  }

  async function searchSupersedeCandidates() {
    const item = state.supersedeTarget;
    if (!item) return;
    const token = state.supersedeToken || 0;
    const targetStore = state.supersedeStore || state.store;
    const targetId = item.id;
    const q = ($('supersedeSearchInput').value || '').trim();
    state.supersedeActiveQuery = q;
    const seq = state.supersedeSearchSeq = (state.supersedeSearchSeq || 0) + 1;
    if (!q) {
      if (!isSupersedeActive(token, targetId, targetStore)) return;
      if (state.supersedeAutoLoading && state.supersedePool.size === 0) {
        $('supersedeList').innerHTML = '<div class="note">正在查找可能被替代的旧记忆…</div>';
        if ($('supersedeError')) $('supersedeError').textContent = '';
      } else if (!state.supersedeAutoLoading && state.supersedeAutoError && state.supersedePool.size === 0) {
        if ($('supersedeError')) $('supersedeError').textContent = state.supersedeAutoError;
        $('supersedeList').innerHTML = '';
      } else {
        renderSupersedeCandidates([...state.supersedePool.values()]);
        if ($('supersedeError')) $('supersedeError').textContent = '';
      }
      return;
    }
    try {
      const res = await api(`/api/memory-library/${targetStore}?view=memories&limit=8&q=${encodeURIComponent(q)}`);
      if (!isSupersedeActive(token, targetId, targetStore) || state.supersedeSearchSeq !== seq) return;
      const rows = (res.items || []).filter(r => r.id !== targetId && r.archive_state !== 'cold');
      rows.forEach(r => { if (!state.supersedePool.has(r.id)) state.supersedePool.set(r.id, r); });
      renderSupersedeCandidates(rows);
      if ($('supersedeError')) $('supersedeError').textContent = '';
    } catch (err) {
      if (!isSupersedeActive(token, targetId, targetStore) || state.supersedeSearchSeq !== seq) return;
      if ($('supersedeError')) $('supersedeError').textContent = err.message;
    }
  }

  async function submitSupersede() {
    const item = state.supersedeTarget;
    if (!item) return;
    const token = state.supersedeToken || 0;
    const targetStore = state.supersedeStore || state.store;
    const targetId = item.id;
    const oldIds = [...state.supersedePicked];
    if (!oldIds.length) {
      $('supersedeError').textContent = '请先勾选至少一条要替代的旧记忆';
      return;
    }
    const btn = $('saveSupersedeBtn');
    if (btn) btn.disabled = true;
    $('supersedeError').textContent = '';
    try {
      await api(`/api/memory-library/${targetStore}/${encodeURIComponent(targetId)}/supersede`, {
        method: 'POST',
        body: JSON.stringify({
          old_ids: oldIds,
          confirm_new: Boolean($('supersedeConfirmNew')?.checked),
        }),
      });
      if (isSupersedeActive(token, targetId, targetStore)) {
        closeSupersedeDialog();
      }
      if (state.sourcesCache) state.sourcesCache.delete(`${targetStore}:${targetId}`);
      if (typeof showToast === 'function') showToast(`已将 ${oldIds.length} 条旧记忆标为已过期`);
      if (typeof loadMailbox === 'function') await loadMailbox();
    } catch (err) {
      if (!isSupersedeActive(token, targetId, targetStore)) return;
      if ($('supersedeError')) $('supersedeError').textContent = err.message;
    } finally {
      if (btn && isSupersedeActive(token, targetId, targetStore)) btn.disabled = false;
    }
  }

  $('back').addEventListener('click', () => {
    if (history.length > 1) {
      history.back();
    } else if (window.parent && window.parent !== window && typeof window.parent.navigateToHome === 'function') {
      window.parent.navigateToHome();
    } else {
      location.href = '/';
    }
  });

  ['storeMain', 'storeChatroom'].forEach(btnId => {
    $(btnId).addEventListener('click', () => {
      const next = $(btnId).dataset.store;
      if (state.store === next) return;
      closeSupersedeDialog();
      state.store = next;
      state.page = 1;
      $('storeMain').setAttribute('aria-pressed', next === 'main' ? 'true' : 'false');
      $('storeChatroom').setAttribute('aria-pressed', next === 'chatroom' ? 'true' : 'false');
      loadMailbox().catch(err => showToast(err.message));
    });
  });

  ['tabPending', 'tabConfirmed'].forEach(tabId => {
    $(tabId).addEventListener('click', () => {
      const next = $(tabId).dataset.status;
      if (state.status === next) return;
      state.status = next;
      state.page = 1;
      $('tabPending').setAttribute('aria-selected', next === 'pending' ? 'true' : 'false');
      $('tabConfirmed').setAttribute('aria-selected', next === 'confirmed' ? 'true' : 'false');
      loadMailbox().catch(err => showToast(err.message));
    });
  });

  $('categoryChips').addEventListener('click', ev => {
    const btn = ev.target.closest('.chip');
    if (!btn) return;
    state.category = btn.dataset.cat || 'all';
    state.page = 1;
    loadMailbox().catch(err => showToast(err.message));
  });

  $('searchInput').addEventListener('input', () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.q = $('searchInput').value.trim();
      state.page = 1;
      loadMailbox().catch(err => showToast(err.message));
    }, 240);
  });

  $('refreshBtn').addEventListener('click', () => {
    state.sourcesCache.clear();
    loadMailbox().catch(err => showToast(err.message));
  });

  $('prevPage').addEventListener('click', () => {
    if (state.page <= 1) return;
    state.page -= 1;
    loadMailbox().catch(err => showToast(err.message));
  });

  $('nextPage').addEventListener('click', () => {
    if (state.page >= state.totalPages) return;
    state.page += 1;
    loadMailbox().catch(err => showToast(err.message));
  });

  $('mailboxList').addEventListener('click', ev => {
    const btn = ev.target.closest('[data-action][data-id]');
    if (!btn) return;
    handleAction(btn.dataset.action, btn.dataset.id, btn.dataset.store);
  });

  $('closeEditDialog').addEventListener('click', () => $('editDialog').close());
  $('cancelEditBtn').addEventListener('click', () => $('editDialog').close());
  $('closeForwardDialog').addEventListener('click', () => $('forwardDialog').close());
  $('closeSupersedeDialog').addEventListener('click', closeSupersedeDialog);
  $('cancelSupersedeBtn').addEventListener('click', closeSupersedeDialog);
  $('supersedeDialog').addEventListener('close', () => {
    const dlg = $('supersedeDialog');
    if (dlg && dlg.open) return;
    if (state.supersedeTarget) resetSupersedeDialogState();
  });
  $('supersedeSearchBtn').addEventListener('click', () => {
    searchSupersedeCandidates();
  });
  $('supersedeList').addEventListener('change', ev => {
    const cb = ev.target.closest('[data-sup-id]');
    if (!cb) return;
    if (cb.checked) state.supersedePicked.add(cb.dataset.supId);
    else state.supersedePicked.delete(cb.dataset.supId);
  });
  $('supersedeForm').addEventListener('submit', ev => {
    ev.preventDefault();
    submitSupersede();
  });

  $('forwardDialog').addEventListener('click', ev => {
    const btn = ev.target.closest('[data-forward-target]');
    if (!btn) return;
    dispatchForwardTarget(btn.dataset.forwardTarget);
  });

  $('editKind').addEventListener('change', updateEditButton);
  $('editForm').addEventListener('submit', async ev => {
    ev.preventDefault();
    const item = state.editingItem;
    if (!item) return;
    const targetStore = item._store || state.store;
    const content = $('editContent').value.trim();
    if (!content) {
      $('editError').textContent = '内容不能为空';
      return;
    }
    const saveBtn = $('saveEditBtn');
    saveBtn.disabled = true;
    $('editError').textContent = '';
    try {
      const kind = $('editKind').value;
      const result = await api(`/api/memory-library/${targetStore}/${encodeURIComponent(item.id)}`, {
        method: 'PUT',
        body: JSON.stringify({
          content,
          keywords: $('editKeywords').value.trim(),
          memory_kind: kind,
          confirm_review: !isLongTermPromotion(),
          importance: Math.min(1, Math.max(0, Number($('editImportance').value) || 0.5)),
          unresolved: $('editUnresolved').checked,
          evidence_summary: $('editEvidence').value.trim(),
        }),
      });
      $('editDialog').close();
      state.sourcesCache.delete(`${targetStore}:${item.id}`);
      showToast(result.review_state === 'pending' ? '已标为长期重要，待签收' : '已保存修改并签收');
      await loadMailbox();
    } catch (err) {
      $('editError').textContent = err.message;
    } finally {
      saveBtn.disabled = false;
    }
  });

  window.onAionSubPageVisibilityChanged = function(visible) {
    if (visible) loadMailbox().catch(() => {});
  };

  loadMailbox().catch(err => {
    $('mailboxList').innerHTML = `<div class="empty">${esc(err.message)}</div>`;
  });
})();
