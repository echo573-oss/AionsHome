/* 心树 hearttree：属于知自己的一棵倾诉空间。
   - 每次进来先看"你留下的、还没结束的事"，再决定接着聊还是说点别的；
   - 上次摘要由本人写，心树不代写；
   - 带走与否由本人决定：一律另存成新的一篇，不覆盖原来的笔记。 */

const $ = (id) => document.getElementById(id);
const HEART_TREE_FONT_KEY = 'aion_hearttree_font_size';

let config = null;
let threads = [];
let current = null;
let previous = null;
let messages = [];
let selected = new Set();
let sending = false;
let switchingThread = false;
let messageViewVersion = 0;
const retryableSends = new Map();
let pollTimer = null;
let toastTimer = null;
let pendingMode = 'normal'; // normal | park
let summaryExpanded = false;
let pendingExtract = null;

// ── 基础工具 ────────────────────────────────────────────

function esc(text) {
  const div = document.createElement('div');
  div.textContent = text == null ? '' : String(text);
  return div.innerHTML;
}

async function api(method, url, body) {
  const opts = { method, headers: { 'Content-Type': 'application/json' } };
  if (body !== undefined) opts.body = JSON.stringify(body);
  const res = await fetch(url, opts);
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const data = await res.json();
      msg = data.detail || data.error || msg;
    } catch {}
    throw new Error(msg);
  }
  return res.json();
}

function showToast(text) {
  const toast = $('toast');
  toast.textContent = text;
  toast.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('show'), 2200);
}

function fmtTime(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  const pad = (n) => String(n).padStart(2, '0');
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fmtDay(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function autoSizeInput() {
  const input = $('messageInput');
  input.style.height = 'auto';
  input.style.height = `${Math.min(input.scrollHeight, window.innerHeight * 0.4)}px`;
}

function setHeartTreeFontSize(raw, remember = false) {
  const n = Number(raw);
  const size = raw == null || raw === '' || !Number.isFinite(n) ? 15 : Math.min(24, Math.max(12, Math.round(n)));
  const scroll = $('chatScroll');
  const atBottom = scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop < 40;
  document.documentElement.style.setProperty('--hearttree-font-size', `${size}px`);
  $('heartTreeFontSize').value = String(size);
  $('heartTreeFontSizeValue').textContent = `${size} px`;
  autoSizeInput();
  if (atBottom) scrollToBottom();
  if (remember) {
    try { localStorage.setItem(HEART_TREE_FONT_KEY, String(size)); } catch (_) {}
  }
}

function initHeartTreeFontSize() {
  let saved = null;
  try { saved = localStorage.getItem(HEART_TREE_FONT_KEY); } catch (_) {}
  setHeartTreeFontSize(saved);
}

// ── 载入 ────────────────────────────────────────────────

async function loadBootstrap() {
  const data = await api('GET', '/api/hearttree/bootstrap');
  config = data.config;
  threads = data.threads || [];
  current = data.current;
  previous = data.previous || null;
  messages = data.messages || [];
  renderPending(data.unfinished || [], data.unfinished_total || 0);
  renderThread();
  renderChat();
  await loadModels();
}

async function loadModels() {
  try {
    const list = await api('GET', '/api/models');
    const models = Array.isArray(list) ? list : (list.models || []);
    const select = $('configModelSelect');
    select.innerHTML = '';
    models.forEach((m) => {
      const key = m.key || m.name || '';
      if (!key) return;
      const option = document.createElement('option');
      option.value = key;
      option.textContent = key;
      select.appendChild(option);
    });
    if (config) {
      select.value = config.model;
      $('effortSelect').value = config.effort || 'medium';
      $('nameInput').value = config.name || '';
      $('contextInput').value = config.context_limit || 40;
      $('personaInput').value = config.persona || '';
    }
  } catch (err) {
    showToast(`模型列表读取失败：${err.message}`);
  }
}

// ── 未完结清单 ──────────────────────────────────────────

function renderPending(items, total) {
  const panel = $('pendingPanel');
  const list = $('pendingList');
  list.innerHTML = '';
  // 当前这棵树的摘要已经显示在下面的「上次摘要」卡里，不在这里重复列一遍。
  const currentId = current ? current.id : '';
  const shown = (items || []).filter((item) => item.id !== currentId);
  if (!shown.length) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  shown.forEach((item) => {
    const card = document.createElement('div');
    card.className = 'pending-card';
    const meta = document.createElement('div');
    meta.className = 'pending-meta';
    meta.textContent = `${fmtDay(item.summary_updated_at || item.updated_at)} · ${item.title || '这棵树'}`;
    const text = document.createElement('div');
    text.className = 'pending-text';
    text.textContent = item.summary || '';
    const actions = document.createElement('div');
    actions.className = 'pending-actions';

    const resume = document.createElement('button');
    resume.className = 'ghost-btn small';
    resume.type = 'button';
    resume.textContent = '接着聊';
    resume.addEventListener('click', () => resumeThread(item.id));

    const done = document.createElement('button');
    done.className = 'ghost-btn small';
    done.type = 'button';
    done.textContent = '已经结束了';
    done.addEventListener('click', () => closeThread(item.id));

    actions.appendChild(resume);
    actions.appendChild(done);
    card.appendChild(meta);
    card.appendChild(text);
    card.appendChild(actions);
    list.appendChild(card);
  });
  const more = $('pendingMore');
  if (total > items.length) {
    more.hidden = false;
    more.textContent = `还有 ${total - items.length} 件旧事没标结束，可以在「话题记录」里翻。`;
  } else {
    more.hidden = true;
  }
}

async function refreshPending() {
  try {
    const data = await api('GET', '/api/hearttree/threads');
    threads = data.threads || [];
    previous = data.previous || null;
    renderThread();
    renderPending(data.unfinished || [], data.unfinished_total || 0);
  } catch {}
}

// ── 当前话题与摘要 ──────────────────────────────────────

function setSummaryExpanded(expanded) {
  summaryExpanded = expanded;
  const card = $('summaryCard');
  const toggle = $('summaryToggleBtn');
  const park = $('parkBtn');
  const restoreFocus = !expanded && card.contains(document.activeElement);
  card.hidden = !expanded;
  toggle.setAttribute('aria-expanded', String(expanded));
  toggle.textContent = expanded ? '收起摘要' : '摘要';
  $('messageInput').placeholder = pendingMode === 'park' ? '下一条不带旧对话和摘要…' : '在心树里说点什么…';
  park.textContent = pendingMode === 'park' ? '改为带上' : '不带上次';
  park.title = pendingMode === 'park' ? '撤销：下一条会带上旧对话和摘要' : '仅下一条消息不带旧对话和摘要';
  if (restoreFocus) $('menuBtn').focus();
}

function renderThread() {
  const thread = current || {};
  $('threadTitle').textContent = thread.title || '这棵树';
  const summary = (thread.summary || '').trim();
  const box = $('summaryText');
  box.textContent = summary || '还没有摘要。聊完可以自己写一段，下次回来还能找到。';
  box.classList.toggle('empty', !summary);
  $('editSummaryBtn').textContent = summary ? '改摘要' : '写摘要';
  setSummaryExpanded(summaryExpanded);
  // 「继续上次话题」是常驻入口：不依赖清单里有没有未完结的事
  const prevBtn = $('continuePrevBtn');
  if (prevBtn) {
    prevBtn.hidden = !previous || !previous.id || previous.id === (current || {}).id;
    if (!prevBtn.hidden) {
      prevBtn.title = `接上次：${previous.title || '上一棵树'}`;
      prevBtn.setAttribute('aria-label', prevBtn.title);
    }
  }
}

function openSummaryEditor(prefill) {
  if (!current) return;
  $('summaryInput').value = prefill || current.summary || '';
  $('summaryModal').showModal();
}

async function draftSummary() {
  if (!current) return;
  const btn = $('summaryDraftBtn');
  btn.disabled = true;
  btn.textContent = '心树正在写…';
  try {
    const res = await api('POST', '/api/hearttree/summary-draft', { thread_id: current.id });
    if (res && res.draft) {
      $('summaryInput').value = res.draft;
      $('summaryInput').focus();
      showToast('草稿好了，改一改再存');
    }
  } catch (err) {
    showToast(`没写出来：${err.message}`);
  } finally {
    btn.disabled = false;
    btn.textContent = '让心树起个草稿';
  }
}

function writeSummaryFromSelection() {
  if (!selected.size) return;
  const picked = messages.filter((m) => selected.has(m.id));
  const content = picked.map((m) => m.content).filter(Boolean).join('\n\n').trim();
  if (!content) {
    showToast('选中的内容是空的');
    return;
  }
  openSummaryEditor(content);
}

async function saveSummary() {
  if (!current) return;
  const text = $('summaryInput').value.trim();
  try {
    const updated = await api('PUT', `/api/hearttree/threads/${encodeURIComponent(current.id)}`, {
      summary: text,
    });
    current = updated;
    setSummaryExpanded(false);
    renderThread();
    await refreshPending();
    showToast(text ? '摘要已保存' : '摘要已清空');
  } catch (err) {
    showToast(`保存失败：${err.message}`);
  }
}

function beginThreadChange() {
  if (sending || switchingThread) {
    showToast(sending ? '等这条回复结束再切换话题' : '正在切换话题，请稍等');
    return false;
  }
  switchingThread = true;
  messageViewVersion++;
  return true;
}

async function resumeThread(threadId) {
  if (!beginThreadChange()) return;
  try {
    current = await api('POST', `/api/hearttree/threads/${encodeURIComponent(threadId)}/resume`);
    closeDrawers();
    pendingMode = 'normal';
    setSummaryExpanded(false);
    threads = threads.map((t) => (t.id === threadId ? current : t));
    messages = [];
    selected.clear();
    updateExtractBar();
    renderThread();
    renderChat();
    await loadThreadMessages();
    await refreshPending();
    showToast('接着上次聊');
  } catch (err) {
    showToast(`打不开：${err.message}`);
  } finally {
    switchingThread = false;
  }
}

async function continuePrevious() {
  if (!previous || !previous.id) {
    showToast('还没有别的话题可以接着聊');
    return;
  }
  await resumeThread(previous.id);
}

async function closeThread(threadId) {
  if (!beginThreadChange()) return;
  try {
    await api('POST', `/api/hearttree/threads/${encodeURIComponent(threadId)}/close`);
    showToast('这件事已经收起来了');
    if (current && current.id === threadId) {
      current = null;
      messages = [];
      selected.clear();
      updateExtractBar();
      renderChat();
      pendingMode = 'normal';
      setSummaryExpanded(false);
    }
    await loadBootstrap();
  } catch (err) {
    showToast(`操作失败：${err.message}`);
  } finally {
    switchingThread = false;
  }
}

async function newThread() {
  if (!beginThreadChange()) return;
  try {
    current = await api('POST', '/api/hearttree/threads', { title: '新话题' });
    pendingMode = 'normal';
    setSummaryExpanded(false);
    messages = [];
    selected.clear();
    renderThread();
    renderChat();
    updateExtractBar();
    await refreshPending();
    showToast('开了新的一棵，旧的已经封存');
  } catch (err) {
    showToast(`开新话题失败：${err.message}`);
  } finally {
    switchingThread = false;
  }
}

function parkThread() {
  // 当前这棵树保持开着，只影响下一次发送。
  pendingMode = pendingMode === 'park' ? 'normal' : 'park';
  setSummaryExpanded(false);
  showToast(pendingMode === 'park' ? '下一条不带旧对话和摘要' : '下一条会带上旧对话和摘要');
  $('messageInput').focus();
}

// ── 对话 ────────────────────────────────────────────────

async function loadThreadMessages() {
  if (!current) return;
  const { id } = current;
  const version = messageViewVersion;
  const data = await api('GET', `/api/hearttree/messages?thread_id=${encodeURIComponent(id)}&limit=300`);
  if (current?.id !== id || messageViewVersion !== version) return;
  messages = data.messages || [];
  renderChat();
}

function messageName(role) {
  if (role === 'user') return '知';
  if (role === 'source') return '带进来的';
  return (config && config.name) || '心树';
}

function splitMessageParagraphs(content) {
  const text = (content || '').replace(/\r\n?/g, '\n').trim();
  return text ? text.split(/\n(?:[^\S\n]*\n)+/) : [''];
}

function renderChat() {
  const list = $('chatList');
  list.innerHTML = '';
  if (!messages.length) {
    const empty = document.createElement('div');
    empty.className = 'chat-empty';
    empty.textContent = '这棵树还是空的。\n想说什么都行，这里没有别人。';
    list.appendChild(empty);
    return;
  }
  messages.forEach((item) => {
    const row = document.createElement('div');
    row.className = `chat-row ${item.role === 'user' ? 'user' : (item.role === 'source' ? 'source' : 'tree')}`;
    if (selected.has(item.id)) row.classList.add('selected');
    const meta = document.createElement('div');
    meta.className = 'row-meta';
    meta.textContent = `${messageName(item.role)} · ${fmtTime(item.created_at)}`;
    row.appendChild(meta);
    // 分段只改变显示；选中和另存仍按原消息 ID。
    for (const paragraph of splitMessageParagraphs(item.content)) {
      const bubble = document.createElement('div');
      bubble.className = 'chat-bubble';
      bubble.textContent = paragraph;
      row.appendChild(bubble);
    }
    row.addEventListener('click', () => toggleSelect(item.id));
    list.appendChild(row);
  });
  scrollToBottom();
}

function scrollToBottom() {
  const box = $('chatScroll');
  box.scrollTop = box.scrollHeight;
}

function toggleSelect(id) {
  if (selected.has(id)) selected.delete(id);
  else selected.add(id);
  renderChat();
  updateExtractBar();
}

function updateExtractBar() {
  const bar = $('extractBar');
  bar.hidden = selected.size === 0;
  $('extractCount').textContent = `已选 ${selected.size} 条消息`;
}

// ── 发送 ────────────────────────────────────────────────

async function sendMessage(event) {
  event.preventDefault();
  if (sending || switchingThread) return;
  const input = $('messageInput');
  const text = input.value.trim();
  if (!text) return;
  if (!current) {
    showToast('心树还没载入，请稍后再发送');
    return;
  }
  const threadId = current.id;
  const pending = retryableSends.get(threadId);
  const request = pending && pending.content === text ? pending : {
    thread_id: threadId,
    content: text,
    include_summary: pendingMode !== 'park',
    include_history: pendingMode !== 'park',
    // getRandomValues 在家庭局域网的 HTTP 页面也可用。
    request_id: Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join(''),
  };
  retryableSends.set(threadId, request);

  input.value = '';
  autoSizeInput();
  sending = true;
  messageViewVersion++;
  $('sendBtn').disabled = true;

  pendingMode = 'normal';
  setSummaryExpanded(false);

  const userId = `htree_send_user_${request.request_id}`;
  const addedUserBubble = !messages.some((item) => item.id === userId);
  if (addedUserBubble) messages.push({
    id: userId,
    role: 'user',
    content: text,
    created_at: Date.now() / 1000,
  });
  renderChat();

  const assistantId = `local_${Date.now()}_a`;
  let assistantText = '';
  messages.push({
    id: assistantId,
    role: 'assistant',
    content: '',
    created_at: Date.now() / 1000,
  });
  renderChat();

  let rejected = false;
  try {
    const res = await fetch('/api/hearttree/send', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(request),
    });
    if (!res.ok || !res.body) {
      rejected = res.status >= 400 && res.status < 500;
      throw new Error(`${res.status} ${res.statusText}`);
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let completed = false;
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let idx;
      while ((idx = buffer.indexOf('\n\n')) >= 0) {
        const raw = buffer.slice(0, idx).trim();
        buffer = buffer.slice(idx + 2);
        if (!raw.startsWith('data:')) continue;
        let payload;
        try {
          payload = JSON.parse(raw.slice(5).trim());
        } catch {
          continue;
        }
        if (payload.type === 'chunk') {
          assistantText += payload.content || '';
          const row = messages.find((m) => m.id === assistantId);
          if (row) row.content = assistantText;
          renderChat();
        } else if (payload.type === 'assistant_done' && payload.message) {
          completed = true;
          retryableSends.delete(threadId);
          const row = messages.find((m) => m.id === assistantId);
          if (messages.some((m) => m.id === payload.message.id && m !== row)) {
            messages = messages.filter((m) => m !== row);
          } else if (row) {
            Object.assign(row, payload.message);
          }
          renderChat();
        } else if (payload.type === 'error') {
          throw new Error(payload.content || '心树没有回话');
        }
      }
    }
    if (!completed) throw new Error('连接结束前未收到完成确认');
  } catch (err) {
    if (rejected) retryableSends.delete(threadId);
    if (!input.value) input.value = text;
    if (!request.include_history) pendingMode = 'park';
    setSummaryExpanded(false);
    autoSizeInput();
    messages = messages.filter((m) => m.id !== assistantId && (!addedUserBubble || m.id !== userId));
    renderChat();
    showToast(rejected ? `发送未被接受：${err.message}` : '没有收到完整回复；原句不改，重新发送不会重复保存');
  } finally {
    try {
      await loadThreadMessages();
      await refreshPending();
    } catch {
      // 网络未恢复时，保留当前画面和发送结果提示。
    } finally {
      sending = false;
      $('sendBtn').disabled = false;
    }
  }
}

// ── 带走（自己写，存成新的一篇） ────────────────────────────

const EXTRACT_TARGETS = {
  private_note: {
    title: '存进私人页',
    hint: '私人页只有你自己看得到。',
  },
  diary: {
    title: '存成日记页',
    hint: '日记页是写给岚或 Lumi 读的，他们读完就定住，之后不能再改。',
  },
  locked: {
    title: '存成暗号页',
    hint: '暗号页要设一个暗号，只有说出暗号的人能打开正文。',
  },
  todo: {
    title: '存进最近惦记的事',
    hint: '这会进岚的聊天上下文，他以后跟你说话时会带着这件事。',
  },
};

function extractSelected(target) {
  if (target === 'stay') {
    // 留在树里：什么也不存，只把选中取消掉
    selected.clear();
    updateExtractBar();
    renderChat();
    showToast('留在树里了');
    return;
  }
  if (!selected.size) return;
  const picked = messages.filter((m) => selected.has(m.id));
  const content = picked.map((m) => m.content).filter(Boolean).join('\n\n').trim();
  if (!content) {
    showToast('选中的内容是空的');
    return;
  }
  const meta = EXTRACT_TARGETS[target];
  $('extractModalTitle').textContent = meta ? meta.title : '带走这一段';
  $('extractModalHint').textContent = meta
    ? `${meta.hint}\n下面预填的是你选中的原话。存之前可以自己改写：只留一句、重写一遍、删掉不想留的都可以。存进去的是你写的这版，原树里的对话一个字都不会动。`
    : '下面预填的是你选中的原话。存之前可以自己改写。存进去的是你写的这版，原树里的对话一个字都不会动。';
  $('extractTextInput').value = content;
  const locked = target === 'locked';
  $('extractPassphraseBlock').hidden = !locked;
  if (locked) {
    $('passphraseInput').value = '';
    $('passphraseHintInput').value = '';
  }
  pendingExtract = {
    target,
    content,
    title: (current && current.title) || '从心树带出来的',
    thread_id: current ? current.id : '',
  };
  $('extractModal').showModal();
}

async function doExtract(payload, target) {
  try {
    await api('POST', '/api/hearttree/extract', payload);
    selected.clear();
    updateExtractBar();
    renderChat();
    const label = {
      private_note: '私人页',
      diary: '日记页',
      locked: '暗号页',
      todo: '最近惦记的事',
    }[target] || target;
    showToast(`已另存到${label}（新的一篇，原来的没动）`);
  } catch (err) {
    showToast(`没能存进去：${err.message}`);
  }
}

async function saveExtract() {
  if (!pendingExtract) return;
  const text = $('extractTextInput').value.trim();
  if (!text) {
    showToast('写点什么再存吧');
    return;
  }
  const payload = { ...pendingExtract, content: text };
  if (payload.target === 'locked') {
    const passphrase = $('passphraseInput').value.trim();
    if (!passphrase) {
      showToast('暗号页要设一个暗号');
      return;
    }
    payload.passphrase = passphrase;
    payload.passphrase_hint = $('passphraseHintInput').value.trim();
  }
  pendingExtract = null;
  $('extractModal').close();
  await doExtract(payload, payload.target);
}

// ── 话题记录 ────────────────────────────────────────────

function renderHistory() {
  const list = $('historyList');
  list.innerHTML = '';
  threads.forEach((item) => {
    const card = document.createElement('div');
    card.className = `history-item${current && item.id === current.id ? ' current' : ''}`;
    const title = document.createElement('div');
    title.className = 'history-title';
    title.textContent = `${item.status === 'open' ? '当前 · ' : ''}${item.title || '这棵树'} · ${fmtDay(item.updated_at)}`;
    const summary = document.createElement('div');
    summary.className = 'history-summary';
    summary.textContent = item.summary || '（没有摘要）';
    card.appendChild(title);
    card.appendChild(summary);
    card.addEventListener('click', () => {
      resumeThread(item.id);
      closeDrawers();
    });
    list.appendChild(card);
  });
}

// ── 设置 ────────────────────────────────────────────────

async function saveConfig() {
  try {
    config = await api('PUT', '/api/hearttree/config', {
      name: $('nameInput').value.trim() || '心树',
      persona: $('personaInput').value,
      model: $('configModelSelect').value,
      effort: $('effortSelect').value,
      context_limit: Number($('contextInput').value) || 40,
    });
    showToast('设置已保存');
  } catch (err) {
    showToast(`保存失败：${err.message}`);
  }
}

// ── 抽屉 ────────────────────────────────────────────────

function closeDrawers() {
  $('sideDrawer').classList.remove('open');
  $('historyPanel').classList.remove('open');
  $('configPanel').classList.remove('open');
  $('drawerBackdrop').classList.remove('show');
  $('menuBtn').setAttribute('aria-expanded', 'false');
}

function openDrawer(id) {
  closeDrawers();
  $(id).classList.add('open');
  $('drawerBackdrop').classList.add('show');
  if (id === 'historyPanel') renderHistory();
  $('menuBtn').setAttribute('aria-expanded', String(id === 'sideDrawer'));
}

function returnToHome(event) {
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const destination = event.currentTarget.getAttribute('href');
  if (window.parent !== window && typeof window.parent.openSubPage === 'function') {
    event.preventDefault();
    window.parent.openSubPage(destination);
  }
}

// ── 轮询：闲时可能有人往这棵树里说话 ───────────────────

async function pollMessages() {
  if (sending || switchingThread || !current) return;
  const { id } = current;
  const version = messageViewVersion;
  try {
    const data = await api('GET', `/api/hearttree/messages?thread_id=${encodeURIComponent(id)}&limit=300`);
    if (sending || switchingThread || current?.id !== id || messageViewVersion !== version) return;
    const fresh = data.messages || [];
    if (fresh.length !== messages.length || fresh.some((item, i) => item.id !== messages[i].id || item.content !== messages[i].content)) {
      messages = fresh;
      renderChat();
    }
  } catch {}
}

function bindEvents() {
  $('menuBtn').addEventListener('click', () => openDrawer('sideDrawer'));
  $('closeMenuBtn').addEventListener('click', closeDrawers);
  $('drawerHistoryBtn').addEventListener('click', () => openDrawer('historyPanel'));
  $('closeHistoryBtn').addEventListener('click', closeDrawers);
  $('drawerSettingsBtn').addEventListener('click', () => openDrawer('configPanel'));
  $('closeSettingsBtn').addEventListener('click', closeDrawers);
  $('drawerBackdrop').addEventListener('click', closeDrawers);
  $('homeBtn').addEventListener('click', returnToHome);
  $('saveConfigBtn').addEventListener('click', () => saveConfig());
  $('heartTreeFontSize').addEventListener('input', (event) => setHeartTreeFontSize(event.target.value, true));
  $('composer').addEventListener('submit', sendMessage);
  $('messageInput').addEventListener('input', autoSizeInput);
  $('messageInput').addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) sendMessage(event);
  });
  $('newThreadBtn').addEventListener('click', () => {
    closeDrawers();
    newThread();
  });
  $('summaryToggleBtn').addEventListener('click', () => {
    closeDrawers();
    setSummaryExpanded(!summaryExpanded);
    $(summaryExpanded ? 'summaryCloseBtn' : 'menuBtn').focus();
  });
  $('summaryCloseBtn').addEventListener('click', () => setSummaryExpanded(false));
  $('editSummaryBtn').addEventListener('click', () => openSummaryEditor());
  $('continuePrevBtn').addEventListener('click', continuePrevious);
  $('summaryDraftBtn').addEventListener('click', draftSummary);
  $('writeSummaryBtn').addEventListener('click', writeSummaryFromSelection);
  $('parkBtn').addEventListener('click', parkThread);
  $('finishBtn').addEventListener('click', () => current && closeThread(current.id));
  $('extractCancelBtn').addEventListener('click', () => {
    selected.clear();
    updateExtractBar();
    renderChat();
  });
  document.querySelectorAll('[data-extract]').forEach((button) => {
    button.addEventListener('click', () => extractSelected(button.dataset.extract));
  });
  $('summaryModal').addEventListener('close', (event) => {
    if (event.target.returnValue === 'save') saveSummary();
  });
  $('extractModal').addEventListener('submit', (event) => {
    event.preventDefault();
    const submitter = event.submitter;
    if (submitter && submitter.value === 'cancel') {
      pendingExtract = null;
      $('extractModal').close();
      return;
    }
    saveExtract();
  });
  $('extractModal').addEventListener('close', () => {
    pendingExtract = null;
  });
}

bindEvents();
initHeartTreeFontSize();
loadBootstrap()
  .then(() => {
    pollTimer = setInterval(pollMessages, 12000);
  })
  .catch((err) => showToast(`心树没有开起来：${err.message}`));
