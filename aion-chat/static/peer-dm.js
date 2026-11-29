/* 他们俩：此窗口只展示服务端明确公开的正文和门牌。 */
(() => {
  const dialog = document.getElementById('peerDmDialog');
  const open = document.getElementById('peerDmOpen');
  const invite = document.getElementById('peerDmInvite');
  const status = document.getElementById('peerDmStatus');
  const list = document.getElementById('peerDmList');
  const older = document.getElementById('peerDmOlder');
  if (!dialog || !open || !invite || !status || !list || !older) return;
  const endpoint = '/api/chatroom/peer-dm';
  let before = null, timer = null, loading = false, inviting = false, dirty = false;

  function add(container, tag, text, className) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    el.textContent = text;
    container.append(el);
    return el;
  }

  function article(item) {
    const el = document.createElement('article');
    el.className = 'peer-dm-exchange';
    el.dataset.exchange = item.id;
    const heading = item.mode === 'closed' ? '闭门 · ' + (item.sign || '私人谈话')
      : item.mode === 'open' ? '开门对话' : '他们俩';
    const stage = { running: ' · 聊着', failed: ' · 没能聊完', interrupted: ' · 已中断' }[item.state] || '';
    add(el, 'h3', heading + stage);
    const when = new Date(1000 * item.created_at);
    add(el, 'time', when.toLocaleString()).dateTime = when.toISOString();
    if (item.mode === 'open') {
      for (const message of item.messages || []) {
        const bubble = add(el, 'div', '', 'peer-dm-message');
        const speaker = message.sender === 'aion' ? '岚' : 'Lumi';
        add(bubble, 'strong', window.crName?.(message.sender) || speaker);
        add(bubble, 'p', message.content);
      }
    }
    return el;
  }

  async function refresh(append = false) {
    if (!dialog.open) return;
    if (loading) { if (!append) dirty = true; return; }
    loading = true;
    older.disabled = true;
    try {
      const url = endpoint + (append && before ? '?before=' + encodeURIComponent(before) : '');
      const response = await fetch(url, { cache: 'no-store' });
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (!dialog.open) return;
      const entries = data.items || [];
      const known = new Map([...list.children].map(el => [el.dataset.exchange, el]));
      for (const entry of [...entries].reverse()) {
        const el = article(entry);
        if (known.has(entry.id)) known.get(entry.id).replaceWith(el);
        else if (!append) list.prepend(el);
      }
      if (append) for (const entry of entries) if (!known.has(entry.id)) list.append(article(entry));
      if (append || before === null || known.size <= entries.length) before = data.next_before;
      older.hidden = !before;
      invite.disabled = inviting || entries.some(item => item.state === 'running');
      if (!entries.length && !append) status.textContent = '他们还没有在这里聊过。';
    } catch (_) {
      if (!append && !list.childElementCount) status.textContent = '暂时没能加载对话。';
    } finally {
      loading = false;
      older.disabled = false;
      if (dirty) { dirty = false; void refresh(); }
    }
  }

  open.addEventListener('click', () => {
    dialog.showModal();
    status.textContent = '';
    void refresh();
    timer = setInterval(() => void refresh(), 5000);
  });
  dialog.addEventListener('close', () => clearInterval(timer));
  older.addEventListener('click', () => void refresh(true));
  window.onPeerDmUpdated = () => { if (dialog.open) void refresh(); };
  invite.addEventListener('click', async () => {
    inviting = true;
    invite.disabled = true;
    status.textContent = '正在邀请他们…';
    try {
      const response = await fetch(endpoint, { method: 'POST' });
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(typeof data.detail === 'string' ? data.detail : '暂时没能发出邀请。');
      }
      status.textContent = '';
    } catch (error) {
      status.textContent = error.message || '暂时没能发出邀请。';
      invite.disabled = false;
    } finally {
      inviting = false;
      void refresh();
    }
  });
})();
