/* 他们俩：每次对话各占一条，闭门窗口只显示门牌。 */
(() => {
  const entriesEl = document.getElementById('peerDmEntries');
  const invite = document.getElementById('peerDmInvite');
  const older = document.getElementById('peerDmOlder');
  const title = document.getElementById('peerDmTitle');
  const messages = document.getElementById('peerDmMessages');
  const status = document.getElementById('peerDmStatus');
  const thread = document.getElementById('peerDmThread');
  if (!entriesEl || !invite || !older || !title || !messages || !status || !thread) return;

  const endpoint = '/api/chatroom/peer-dm';
  const entries = new Map();
  let selectedId = '', before = null, timer = null, active = false;
  let loading = false, inviting = false, dirty = false, paged = false;
  let listSignature = '', threadSignature = '';

  function add(container, tag, text, className) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    el.textContent = text;
    container.append(el);
    return el;
  }

  function heading(item) {
    if (item.mode === 'closed') return item.sign || '私人谈话';
    return item.mode === 'open' ? '开门对话' : '他们俩';
  }

  function modeLabel(item) {
    return { closed: '闭门', open: '开门' }[item.mode] || '双人';
  }

  function dateLabel(item) {
    return new Date(1000 * item.created_at).toLocaleString(undefined, {
      month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit',
    });
  }

  function statusLabel(item) {
    return { running: '聊着', failed: '没能聊完', interrupted: '已中断' }[item.state] || '';
  }

  function orderedEntries() {
    return [...entries.values()].sort((a, b) => b.created_at - a.created_at || b.id.localeCompare(a.id));
  }

  function renderList() {
    const rows = orderedEntries();
    window.WindowTocUI?.setListCount?.(rows.length);
    const signature = JSON.stringify(rows.map(item => [
      item.id, item.mode, item.sign, item.state, item.created_at, item.id === selectedId,
    ]));
    if (signature === listSignature) return;
    listSignature = signature;
    const focused = document.activeElement?.dataset.peerExchange;
    entriesEl.replaceChildren();
    for (const item of rows) {
      const current = item.id === selectedId;
      const row = add(entriesEl, 'button', '', 'room-item peer-dm-room-item' + (current ? ' active' : ''));
      row.type = 'button';
      row.dataset.peerExchange = item.id;
      if (current) row.setAttribute('aria-current', 'true');
      add(row, 'span', modeLabel(item), 'type-badge group');
      add(row, 'span', heading(item), 'title');
      add(row, 'span', statusLabel(item) || dateLabel(item), 'msg-count');
      row.addEventListener('click', () => {
        selectedId = item.id;
        renderList();
        renderThread();
        window.closeSidebar?.();
        title.focus({ preventScroll: true });
      });
      if (item.id === focused) row.focus({ preventScroll: true });
    }
    if (!rows.length) add(entriesEl, 'p', '暂无对话', 'peer-dm-status');
  }

  function renderThread() {
    const item = entries.get(selectedId);
    const visible = item?.mode === 'open' ? item.messages || [] : [];
    const signature = JSON.stringify([selectedId, item?.mode, item?.sign, item?.state, visible]);
    if (signature === threadSignature) return;
    const stickToBottom = thread.dataset.exchange !== selectedId
      || messages.scrollHeight - messages.clientHeight - messages.scrollTop < 48;
    threadSignature = signature;
    thread.dataset.exchange = selectedId;
    title.textContent = item ? heading(item) : '他们俩';
    thread.replaceChildren();
    if (!item) {
      add(thread, 'p', '在列表上方点「请他们聊」，他们会自行决定开门还是闭门。', 'peer-dm-thread-meta');
      return;
    }
    add(thread, 'p', [modeLabel(item), dateLabel(item), statusLabel(item)].filter(Boolean).join(' · '), 'peer-dm-thread-meta');
    for (const message of visible) {
      const bubble = add(thread, 'div', '', 'peer-dm-message');
      const speaker = message.sender === 'aion' ? '岚' : 'Lumi';
      add(bubble, 'strong', window.crName?.(message.sender) || speaker);
      add(bubble, 'p', message.content);
    }
    if (stickToBottom) messages.scrollTop = messages.scrollHeight;
  }

  async function refresh(append = false) {
    if (!active || document.hidden || window.frameElement?.dataset?.aionSubPageVisible === '0') return;
    if (loading) { if (!append) dirty = true; return; }
    if (append && !before) return;
    loading = true;
    older.disabled = true;
    try {
      const url = endpoint + (append ? '?before=' + encodeURIComponent(before) : '');
      const response = await fetch(url, { cache: 'no-store' });
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (!active) return;
      const rows = data.items || [];
      for (const item of rows) entries.set(item.id, item);
      if (append || !paged) before = data.next_before;
      if (append) paged = true;
      if (!selectedId) selectedId = orderedEntries()[0]?.id || '';
      older.hidden = !before;
      invite.disabled = inviting || [...entries.values()].some(item => item.state === 'running');
      if (status.dataset.loadError) {
        status.textContent = '';
        delete status.dataset.loadError;
      }
      renderList();
      renderThread();
    } catch (_) {
      if (append || !entries.size) {
        status.textContent = append ? '暂时没能加载更早的对话。' : '暂时没能加载对话。';
        status.dataset.loadError = '1';
      }
    } finally {
      loading = false;
      older.disabled = false;
      if (dirty) { dirty = false; void refresh(); }
    }
  }

  function setVisible(visible) {
    if (active === visible) return;
    active = visible;
    clearInterval(timer);
    if (!visible) return;
    renderList();
    renderThread();
    void refresh();
    timer = setInterval(() => void refresh(), 5000);
  }

  window.PeerDmRoom = { setVisible };
  window.onPeerDmUpdated = () => void refresh();
  older.addEventListener('click', () => void refresh(true));
  invite.addEventListener('click', async () => {
    inviting = true;
    invite.disabled = true;
    status.textContent = '正在邀请他们…';
    delete status.dataset.loadError;
    try {
      const response = await fetch(endpoint, { method: 'POST' });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(typeof data.detail === 'string' ? data.detail : '暂时没能发出邀请。');
      }
      if (data.id) selectedId = data.id;
      status.textContent = '';
      window.closeSidebar?.();
    } catch (error) {
      status.textContent = error.message || '暂时没能发出邀请。';
      invite.disabled = false;
    } finally {
      inviting = false;
      void refresh();
    }
  });
  if (document.body.classList.contains('peer-dm-surface')) setVisible(true);
})();
