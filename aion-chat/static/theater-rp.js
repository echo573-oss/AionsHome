/* 小剧场 · RP 核心增强（头像/背景、AI 续写/停止/分叉、独立思考强度、玩家马甲） */
window.TheaterRP = (function () {
  const BACKDROP_STORAGE_KEY = 'theater_backdrop_enabled';
  const EFFORT_OPTIONS = [
    { value: '', label: '跟随全局默认' },
    { value: 'low', label: '低（快速响应）' },
    { value: 'medium', label: '中（均衡推理）' },
    { value: 'high', label: '高（深度推演）' },
  ];

  const state = {
    rpSettings: { reasoning_effort: '' },
    userPersonas: [],
    pendingAvatarFile: null,
    pendingAvatarPreviewUrl: '',
    activeUpEditId: '',
    streaming: false,
  };

  function esc(s) {
    return String(s ?? '').replace(/[&<>"']/g, c => ({
      '&': '&amp;',
      '<': '&lt;',
      '>': '&gt;',
      '"': '&quot;',
      "'": '&#39;',
    }[c]));
  }

  function safeReadConversations() {
    return typeof conversations !== 'undefined' && Array.isArray(conversations) ? conversations : [];
  }

  function safeReadPersonas() {
    return typeof personas !== 'undefined' && Array.isArray(personas) ? personas : [];
  }

  function safeReadConvId() {
    return typeof currentConvId !== 'undefined' && currentConvId ? String(currentConvId) : '';
  }

  function safeReadPersonaId() {
    const pid = typeof currentPersonaId !== 'undefined' && currentPersonaId ? String(currentPersonaId) : '';
    if (pid) return pid;
    const convId = safeReadConvId();
    const conv = convId ? safeReadConversations().find(c => c.id === convId) : null;
    return conv && conv.persona_id ? String(conv.persona_id) : '';
  }

  function safeReadMessages() {
    return typeof currentMessages !== 'undefined' && Array.isArray(currentMessages) ? currentMessages : [];
  }

  function toast(msg) {
    if (typeof showToast === 'function') showToast(msg);
  }

  async function requestJson(url, opts) {
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || data.error || `HTTP ${res.status}`);
    }
    return data;
  }

  function getActivePersona() {
    const pid = safeReadPersonaId();
    if (!pid) return null;
    return safeReadPersonas().find(p => p.id === pid) || null;
  }

  function getActiveUserPersona() {
    const convId = safeReadConvId();
    if (!convId) return null;
    const conv = safeReadConversations().find(c => c.id === convId);
    const upId = conv && conv.user_persona_id ? String(conv.user_persona_id) : '';
    if (!upId) return null;
    return state.userPersonas.find(u => u.id === upId) || null;
  }

  function getAssistantDisplay() {
    const p = getActivePersona();
    const fallbackAvatar = (typeof window !== 'undefined' && window.AionSkin)
      ? window.AionSkin.getAvatar('aion_private', '/public/AIIcon.png')
      : '/public/AIIcon.png';
    const customAvatar = p && p.avatar ? String(p.avatar) : '';
    return {
      name: (p && p.name) ? String(p.name) : '🎭',
      avatar: customAvatar || fallbackAvatar,
      hasCustomAvatar: Boolean(customAvatar),
      persona: p,
    };
  }

  function getUserDisplay() {
    const up = getActiveUserPersona();
    const fallbackAvatar = (typeof window !== 'undefined' && window.AionSkin)
      ? window.AionSkin.getAvatar('user', '/public/UserIcon.png')
      : '/public/UserIcon.png';
    return {
      name: (up && up.name) ? String(up.name) : '你',
      avatar: fallbackAvatar,
      userPersona: up,
    };
  }

  function isBackdropEnabled() {
    try {
      return localStorage.getItem(BACKDROP_STORAGE_KEY) !== 'false';
    } catch (_) {
      return true;
    }
  }

  function setBackdropEnabled(enabled) {
    try {
      localStorage.setItem(BACKDROP_STORAGE_KEY, enabled ? 'true' : 'false');
    } catch (_) {}
    syncBackdrop();
  }

  function syncBackdrop() {
    const el = document.getElementById('theaterBackdrop');
    if (!el) return;
    const display = getAssistantDisplay();
    if (display.hasCustomAvatar && isBackdropEnabled()) {
      const safeUrl = display.avatar.replace(/["\\\n\r]/g, encodeURIComponent);
      el.style.backgroundImage = `url("${safeUrl}")`;
      el.classList.add('is-active');
    } else {
      el.style.backgroundImage = '';
      el.classList.remove('is-active');
    }
  }

  function refreshMessageDisplays() {
    if (typeof document === 'undefined' || !document.querySelectorAll) return;
    const ai = getAssistantDisplay();
    const usr = getUserDisplay();
    document.querySelectorAll('#messages .msg-row.assistant').forEach(row => {
      const img = row.querySelector('.msg-header .msg-avatar');
      if (img && img.getAttribute('src') !== ai.avatar) img.setAttribute('src', ai.avatar);
      const rn = row.querySelector('.msg-header .msg-role-name');
      if (rn && rn.textContent !== ai.name) rn.textContent = ai.name;
    });
    document.querySelectorAll('#messages .msg-row.user').forEach(row => {
      const img = row.querySelector('.msg-header .msg-avatar');
      if (img && img.getAttribute('src') !== usr.avatar) img.setAttribute('src', usr.avatar);
      const rn = row.querySelector('.msg-header .msg-role-name');
      if (rn && rn.textContent !== usr.name) rn.textContent = usr.name;
    });
  }

  function setStreamingUi(active) {
    state.streaming = Boolean(active);
    const stopBtn = document.getElementById('theaterStopBtn');
    const contBtn = document.getElementById('theaterContinueBtn');
    const hasConv = Boolean(safeReadConvId());
    const hasMsgs = safeReadMessages().length > 0;
    if (stopBtn) {
      stopBtn.hidden = !state.streaming;
      stopBtn.disabled = false;
    }
    if (contBtn) {
      contBtn.hidden = state.streaming;
      contBtn.disabled = state.streaming || !hasConv || !hasMsgs;
    }
  }

  function sync() {
    syncBackdrop();
    refreshMessageDisplays();
    setStreamingUi(typeof isStreaming !== 'undefined' ? Boolean(isStreaming) : state.streaming);
    syncPersonaAvatarUI();
  }

  /* ── 独立思考强度 ── */
  async function loadRpSettings() {
    try {
      const data = await requestJson('/api/theater/rp-settings');
      state.rpSettings = { reasoning_effort: String(data.reasoning_effort || '') };
      const sel = document.getElementById('theaterEffortSelect');
      if (sel) sel.value = state.rpSettings.reasoning_effort;
    } catch (_) {}
    return state.rpSettings;
  }

  async function saveReasoningEffort(value) {
    const nextVal = String(value || '');
    const data = await requestJson('/api/theater/rp-settings', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reasoning_effort: nextVal }),
    });
    state.rpSettings = { reasoning_effort: String(data.reasoning_effort || '') };
    const sel = document.getElementById('theaterEffortSelect');
    if (sel) sel.value = state.rpSettings.reasoning_effort;
    toast('剧场思考强度已保存');
    return state.rpSettings;
  }

  /* ── 角色头像管理 ── */
  function revokePendingPreview() {
    if (state.pendingAvatarPreviewUrl) {
      try { URL.revokeObjectURL(state.pendingAvatarPreviewUrl); } catch (_) {}
      state.pendingAvatarPreviewUrl = '';
    }
  }

  function syncPersonaAvatarUI() {
    const row = document.getElementById('rpAvatarRow');
    if (!row) return;
    const editId = document.getElementById('personaEditId')?.value || '';
    const persona = editId ? safeReadPersonas().find(p => p.id === editId) : null;
    const previewUrl = state.pendingAvatarPreviewUrl || (persona && persona.avatar ? String(persona.avatar) : '');
    const img = document.getElementById('rpAvatarPreview');
    const ph = document.getElementById('rpAvatarPlaceholder');
    const clearBtn = document.getElementById('rpAvatarClearBtn');
    const toggle = document.getElementById('rpBackdropToggle');
    if (img && ph) {
      if (previewUrl) {
        img.src = previewUrl;
        img.style.display = 'block';
        ph.style.display = 'none';
      } else {
        img.removeAttribute('src');
        img.style.display = 'none';
        ph.style.display = '';
      }
    }
    if (clearBtn) {
      clearBtn.disabled = !previewUrl;
    }
    if (toggle) {
      toggle.checked = isBackdropEnabled();
    }
  }

  async function uploadAvatarFile(pid, file) {
    const fd = new FormData();
    fd.append('file', file);
    const data = await requestJson(`/api/theater/personas/${encodeURIComponent(pid)}/avatar`, {
      method: 'POST',
      body: fd,
    });
    const idx = safeReadPersonas().findIndex(p => p.id === pid);
    if (idx >= 0 && data.persona) {
      safeReadPersonas()[idx] = { ...safeReadPersonas()[idx], ...data.persona };
    }
    sync();
    return data;
  }

  async function handleAvatarPicked(file) {
    if (!file) return;
    const editId = document.getElementById('personaEditId')?.value || '';
    if (!editId) {
      revokePendingPreview();
      state.pendingAvatarFile = file;
      if (typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
        state.pendingAvatarPreviewUrl = URL.createObjectURL(file);
      }
      syncPersonaAvatarUI();
      toast('已选头像，点击保存后自动上传');
      return;
    }
    try {
      await uploadAvatarFile(editId, file);
      toast('头像已更新');
    } catch (err) {
      toast('上传头像失败: ' + err.message);
    }
  }

  async function removeCurrentAvatar() {
    const editId = document.getElementById('personaEditId')?.value || '';
    if (!editId) {
      state.pendingAvatarFile = null;
      revokePendingPreview();
      syncPersonaAvatarUI();
      return;
    }
    try {
      const data = await requestJson(`/api/theater/personas/${encodeURIComponent(editId)}/avatar`, {
        method: 'DELETE',
      });
      const idx = safeReadPersonas().findIndex(p => p.id === editId);
      if (idx >= 0 && data.persona) {
        safeReadPersonas()[idx] = { ...safeReadPersonas()[idx], ...data.persona };
      }
      sync();
      toast('已移除角色头像');
    } catch (err) {
      toast('移除头像失败: ' + err.message);
    }
  }

  /* ── 续写 / 停止 / 分叉 ── */
  async function continueStream() {
    const convId = safeReadConvId();
    if (!convId || (typeof isStreaming !== 'undefined' && isStreaming)) return;
    if (!safeReadMessages().length) {
      toast('当前对话还没有消息，无法续写');
      return;
    }

    const requestConvId = convId;
    if (typeof isStreaming !== 'undefined') isStreaming = true;
    const sendBtn = document.getElementById('sendBtn');
    if (sendBtn) sendBtn.disabled = true;
    setStreamingUi(true);

    const ctx = parseInt(document.getElementById('contextSlider')?.value || '20', 10) || 20;
    const tempRaw = parseFloat(document.getElementById('tempSlider')?.value || '0.8');
    const temp = Number.isFinite(tempRaw) ? tempRaw : null;
    const voice = typeof ttsVoice !== 'undefined' ? ttsVoice : '';

    let aiMsgId = null;
    let aiText = '';
    try {
      const res = await fetch(`/api/theater/conversations/${encodeURIComponent(requestConvId)}/continue`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          context_limit: ctx,
          temperature: temp,
          tts_enabled: false,
          tts_voice: voice,
          reasoning_effort: state.rpSettings.reasoning_effort || null,
        }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || `HTTP ${res.status}`);
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = '';

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const lines = buf.split('\n');
        buf = lines.pop();

        for (const line of lines) {
          if (!line.startsWith('data: ')) continue;
          let data;
          try { data = JSON.parse(line.slice(6)); } catch (_) { continue; }

          if (data.type === 'start') {
            aiMsgId = data.id;
            if (safeReadConvId() === requestConvId && typeof currentMessages !== 'undefined') {
              currentMessages.push({
                id: aiMsgId,
                conv_id: requestConvId,
                role: 'assistant',
                content: '',
                reasoning_content: '',
                created_at: Date.now() / 1000,
                attachments: [],
                _streaming: true,
              });
              if (typeof renderMessages === 'function') renderMessages();
            }
            const row = document.querySelector(`.msg-row[data-id="${aiMsgId}"] .msg-bubbles`);
            if (row) {
              row.innerHTML = '<div class="msg-bubble msg-body-bubble"><div class="typing-bubble"><span class="typing-text">正在续写</span><span class="typing-dots"><span></span><span></span><span></span></span></div></div>';
            }
            if (typeof scrollBottom === 'function') scrollBottom();
          } else if (data.type === 'lore' && aiMsgId) {
            window.TheaterLore?.updateHits?.(aiMsgId, data.hits || []);
          } else if (data.type === 'reasoning' && aiMsgId && typeof updateStreamingReasoning === 'function') {
            updateStreamingReasoning(aiMsgId, data.content || '');
          } else if (data.type === 'chunk' && aiMsgId && typeof updateStreamingBody === 'function') {
            aiText += data.content || '';
            updateStreamingBody(aiMsgId, aiText);
          } else if (data.type === 'error' && data.message) {
            toast(data.message);
            if (aiMsgId && !aiText && typeof currentMessages !== 'undefined') {
              currentMessages = currentMessages.filter(m => m.id !== aiMsgId);
              if (typeof renderMessages === 'function') renderMessages();
            }
          } else if (data.type === 'stopped') {
            const targetId = data.msg_id || aiMsgId;
            if (data.empty && !aiText) {
              if (targetId && typeof currentMessages !== 'undefined') {
                currentMessages = currentMessages.filter(m => m.id !== targetId);
                if (typeof renderMessages === 'function') renderMessages();
              }
              toast('已停止生成');
            } else if (targetId && typeof finishStreamingMessage === 'function') {
              finishStreamingMessage(targetId);
              if (!aiText && typeof renderMessages === 'function') renderMessages();
              toast('已停止并保留已生成内容');
            }
          } else if (data.type === 'debug' && aiMsgId && typeof finishStreamingMessage === 'function') {
            finishStreamingMessage(aiMsgId);
          }
        }
      }
    } catch (e) {
      if (aiMsgId && !aiText && typeof currentMessages !== 'undefined') {
        currentMessages = currentMessages.filter(m => m.id !== aiMsgId);
        if (typeof renderMessages === 'function') renderMessages();
      }
      toast('续写失败: ' + e.message);
    } finally {
      if (typeof isStreaming !== 'undefined') isStreaming = false;
      if (sendBtn) sendBtn.disabled = false;
      setStreamingUi(false);
    }
  }

  async function stopGeneration() {
    const convId = safeReadConvId();
    if (!convId) return;
    const stopBtn = document.getElementById('theaterStopBtn');
    if (stopBtn) stopBtn.disabled = true;
    try {
      await requestJson(`/api/theater/conversations/${encodeURIComponent(convId)}/stop`, {
        method: 'POST',
      });
    } catch (err) {
      toast('停止失败: ' + err.message);
      if (stopBtn) stopBtn.disabled = false;
    }
  }

  async function forkFromMessage(msgId) {
    if (typeof document !== 'undefined' && document.querySelectorAll) {
      document.querySelectorAll('.msg-menu.show').forEach(m => m.classList.remove('show'));
    }
    const convId = safeReadConvId();
    if (!convId || !msgId || (typeof isStreaming !== 'undefined' && isStreaming)) return;
    try {
      const data = await requestJson(`/api/theater/conversations/${encodeURIComponent(convId)}/fork`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message_id: msgId }),
      });
      const newConv = data.conversation;
      if (!newConv || !newConv.id) throw new Error('返回分支信息异常');
      if (typeof conversations !== 'undefined' && Array.isArray(conversations)) {
        if (!conversations.some(c => c.id === newConv.id)) {
          conversations.unshift(newConv);
        }
      }
      if (typeof renderConvList === 'function') renderConvList();
      if (typeof selectConv === 'function') await selectConv(newConv.id);
      toast('已从该处分叉为新对话');
      return newConv;
    } catch (err) {
      toast('分叉失败: ' + err.message);
      return null;
    }
  }

  /* ── 玩家马甲管理 ── */
  async function loadUserPersonas() {
    try {
      const data = await requestJson('/api/theater/user-personas');
      const items = Array.isArray(data) ? data : (Array.isArray(data?.items) ? data.items : []);
      state.userPersonas = items;
      if (data && data.bindings && typeof data.bindings === 'object') {
        safeReadConversations().forEach(c => {
          if (!c) return;
          const serverBound = data.bindings[c.id];
          if (serverBound && !c.user_persona_id) {
            c.user_persona_id = String(serverBound);
          } else if (c.user_persona_id === undefined) {
            c.user_persona_id = '';
          }
        });
      }
    } catch (_) {}
    sync();
    return state.userPersonas;
  }

  function renderUserPersonaDialog() {
    const d = document.getElementById('userPersonaDialog');
    if (!d) return;
    const convId = safeReadConvId();
    const conv = convId ? safeReadConversations().find(c => c.id === convId) : null;
    const boundId = conv && conv.user_persona_id ? String(conv.user_persona_id) : '';
    const list = state.userPersonas || [];
    if (state.activeUpEditId && !list.some(u => u.id === state.activeUpEditId)) {
      state.activeUpEditId = '';
    }
    const editing = state.activeUpEditId ? list.find(u => u.id === state.activeUpEditId) : null;

    const bindOptions = [
      '<option value="">使用世界书默认称呼</option>',
      ...list.map(u => `<option value="${esc(u.id)}"${u.id === boundId ? ' selected' : ''}>${esc(u.name)}</option>`),
    ].join('');

    const itemsHtml = list.length
      ? list.map(u => `<button type="button" class="rp-up-item${u.id === state.activeUpEditId ? ' is-active' : ''}" data-up-id="${esc(u.id)}">${esc(u.name)}</button>`).join('')
      : '<p class="field-help">还没有保存的马甲，在右侧填一个称呼和背景就行。</p>';

    d.innerHTML = `<header class="settings-heading" style="padding:14px 20px;margin:0;border-bottom:1px solid var(--border)">
        <h3 style="font-size:16px">玩家马甲</h3>
        <button type="button" class="settings-close" id="rpUpCloseBtn" aria-label="关闭">✕</button>
      </header>
      <div class="rp-dialog-body">
        <div class="rp-bind-bar">
          <label for="rpUpBindSelect">${conv ? `当前剧场（${esc(conv.title || '未命名')}）` : '未选择剧场'}</label>
          <select id="rpUpBindSelect"${conv ? '' : ' disabled'}>${bindOptions}</select>
        </div>
        <div class="rp-up-layout">
          <div>
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
              <span style="font-size:12px;color:var(--text2)">马甲列表</span>
              <button type="button" class="studio-btn" id="rpUpNewBtn" style="padding:4px 8px;font-size:12px">＋ 新建</button>
            </div>
            <div class="rp-up-list">${itemsHtml}</div>
          </div>
          <div class="rp-up-editor">
            <label for="rpUpNameInput">马甲称呼（替换 {{user}}）</label>
            <input type="text" id="rpUpNameInput" placeholder="例如：林澈 / 侦探" value="${esc(editing?.name || '')}">
            <label for="rpUpDescInput">玩家身份设定（静态注入前缀，不破坏缓存）</label>
            <textarea id="rpUpDescInput" placeholder="身份背景、外貌、与角色的关系等（可选）">${esc(editing?.description || '')}</textarea>
            <div class="rp-up-actions">
              <button type="button" class="studio-btn danger" id="rpUpDeleteBtn"${editing ? '' : ' disabled'}>删除</button>
              <button type="button" class="studio-btn" id="rpUpUseBtn"${conv && editing ? '' : ' disabled'}>用于当前剧场</button>
              <button type="button" class="studio-btn primary" id="rpUpSaveBtn">保存马甲</button>
            </div>
          </div>
        </div>
      </div>`;
  }

  async function bindConvUserPersona(convId, userPersonaId) {
    const data = await requestJson(`/api/theater/conversations/${encodeURIComponent(convId)}/user-persona`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user_persona_id: userPersonaId || '' }),
    });
    const conv = safeReadConversations().find(c => c.id === convId);
    if (conv) conv.user_persona_id = data.user_persona_id || '';
    if (typeof renderMessages === 'function' && safeReadConvId() === convId) {
      renderMessages();
    }
    sync();
    toast(data.user_persona_id ? '已切换本场玩家马甲' : '已切回默认称呼');
    return data;
  }

  async function saveActiveUserPersona() {
    const name = (document.getElementById('rpUpNameInput')?.value || '').trim();
    const description = document.getElementById('rpUpDescInput')?.value || '';
    if (!name) {
      toast('请填写马甲称呼');
      return;
    }
    try {
      let rawResp;
      if (state.activeUpEditId) {
        rawResp = await requestJson(`/api/theater/user-personas/${encodeURIComponent(state.activeUpEditId)}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name, description }),
        });
        const item = (rawResp && rawResp.item) ? rawResp.item : rawResp;
        if (item && item.id) {
          const idx = state.userPersonas.findIndex(u => u.id === item.id);
          if (idx >= 0) state.userPersonas[idx] = item;
          else state.userPersonas.push(item);
        }
      } else {
        rawResp = await requestJson('/api/theater/user-personas', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name, description }),
        });
        const item = (rawResp && rawResp.item) ? rawResp.item : rawResp;
        if (item && item.id) {
          state.userPersonas.push(item);
          state.activeUpEditId = item.id;
        }
      }
      renderUserPersonaDialog();
      sync();
      toast('马甲已保存');
    } catch (err) {
      toast('保存失败: ' + err.message);
    }
  }

  async function deleteActiveUserPersona() {
    const id = state.activeUpEditId;
    if (!id) return;
    try {
      await requestJson(`/api/theater/user-personas/${encodeURIComponent(id)}`, { method: 'DELETE' });
      state.userPersonas = state.userPersonas.filter(u => u.id !== id);
      safeReadConversations().forEach(c => {
        if (c.user_persona_id === id) c.user_persona_id = '';
      });
      state.activeUpEditId = state.userPersonas[0]?.id || '';
      if (typeof renderMessages === 'function') renderMessages();
      renderUserPersonaDialog();
      sync();
      toast('已删除马甲');
    } catch (err) {
      toast('删除失败: ' + err.message);
    }
  }

  async function openUserPersonaDialog() {
    await loadUserPersonas();
    let d = document.getElementById('userPersonaDialog');
    if (!d) {
      document.body.insertAdjacentHTML('beforeend', '<dialog class="rp-dialog" id="userPersonaDialog"></dialog>');
      d = document.getElementById('userPersonaDialog');
      d.addEventListener('click', async e => {
        const closeBtn = e.target.closest('#rpUpCloseBtn');
        if (closeBtn) {
          d.close();
          return;
        }
        const item = e.target.closest('.rp-up-item[data-up-id]');
        if (item) {
          state.activeUpEditId = item.getAttribute('data-up-id') || '';
          renderUserPersonaDialog();
          return;
        }
        if (e.target.closest('#rpUpNewBtn')) {
          state.activeUpEditId = '';
          renderUserPersonaDialog();
          document.getElementById('rpUpNameInput')?.focus();
          return;
        }
        if (e.target.closest('#rpUpSaveBtn')) {
          await saveActiveUserPersona();
          return;
        }
        if (e.target.closest('#rpUpDeleteBtn')) {
          await deleteActiveUserPersona();
          return;
        }
        if (e.target.closest('#rpUpUseBtn')) {
          const cid = safeReadConvId();
          if (cid && state.activeUpEditId) {
            await bindConvUserPersona(cid, state.activeUpEditId);
            renderUserPersonaDialog();
          }
        }
      });
      d.addEventListener('change', async e => {
        if (e.target && e.target.id === 'rpUpBindSelect') {
          const cid = safeReadConvId();
          if (cid) {
            try {
              await bindConvUserPersona(cid, e.target.value);
            } catch (err) {
              toast('切换失败: ' + err.message);
            }
          }
        }
      });
    }
    const activeUp = getActiveUserPersona();
    state.activeUpEditId = activeUp?.id || state.userPersonas[0]?.id || '';
    renderUserPersonaDialog();
    d.showModal();
  }

  /* ── 挂载与扩展原有函数 ── */
  function mountDom() {
    const chatArea = document.querySelector('.chat-area');
    if (chatArea && !document.getElementById('theaterBackdrop')) {
      chatArea.insertAdjacentHTML('afterbegin', '<div class="theater-backdrop" id="theaterBackdrop" aria-hidden="true"></div>');
    }

    const sendBtn = document.getElementById('sendBtn');
    const inputRow = document.querySelector('.input-row');
    if (inputRow && sendBtn && !document.getElementById('theaterContinueBtn')) {
      sendBtn.insertAdjacentHTML(
        'beforebegin',
        '<button type="button" class="theater-rp-btn theater-continue-btn" id="theaterContinueBtn" title="让 AI 紧接上文继续写">▶ 续写</button>' +
        '<button type="button" class="theater-rp-btn theater-stop-btn" id="theaterStopBtn" title="立即停止当前生成" hidden>■ 停止</button>'
      );
      document.getElementById('theaterContinueBtn')?.addEventListener('click', () => continueStream());
      document.getElementById('theaterStopBtn')?.addEventListener('click', () => stopGeneration());
    }

    const configPopup = document.getElementById('configPopup');
    const modelSel = document.getElementById('modelSelect');
    if (configPopup && modelSel && !document.getElementById('theaterEffortSelect')) {
      const optionsHtml = EFFORT_OPTIONS
        .map(o => `<option value="${esc(o.value)}">${esc(o.label)}</option>`)
        .join('');
      modelSel.insertAdjacentHTML(
        'afterend',
        '<label for="theaterEffortSelect">剧场思考强度（独立于主聊天）</label>' +
        `<select id="theaterEffortSelect">${optionsHtml}</select>`
      );
      const effSel = document.getElementById('theaterEffortSelect');
      effSel.value = state.rpSettings.reasoning_effort || '';
      effSel.addEventListener('change', e => {
        saveReasoningEffort(e.target.value).catch(err => toast('保存失败: ' + err.message));
      });
    }

    const switcher = document.querySelector('#personaModalOverlay .persona-switcher');
    if (switcher && !document.getElementById('rpAvatarRow')) {
      switcher.insertAdjacentHTML(
        'afterend',
        `<div class="rp-avatar-row" id="rpAvatarRow">
          <div class="rp-avatar-preview-wrap">
            <img class="rp-avatar-preview" id="rpAvatarPreview" alt="角色头像" style="display:none">
            <span class="rp-avatar-placeholder" id="rpAvatarPlaceholder">🎭</span>
          </div>
          <div class="rp-avatar-controls">
            <div class="rp-avatar-btns">
              <button type="button" id="rpAvatarUploadBtn">上传头像</button>
              <button type="button" class="danger" id="rpAvatarClearBtn" disabled>清除头像</button>
              <input type="file" id="rpAvatarFileInput" accept="image/*" style="display:none">
            </div>
            <label class="rp-backdrop-toggle">
              <input type="checkbox" id="rpBackdropToggle">
              <span>把角色头像作为聊天柔焦背景</span>
            </label>
          </div>
        </div>`
      );
      const fileInput = document.getElementById('rpAvatarFileInput');
      document.getElementById('rpAvatarUploadBtn')?.addEventListener('click', () => fileInput?.click());
      fileInput?.addEventListener('change', async () => {
        const f = fileInput.files && fileInput.files[0];
        fileInput.value = '';
        if (f) await handleAvatarPicked(f);
      });
      document.getElementById('rpAvatarClearBtn')?.addEventListener('click', () => removeCurrentAvatar());
      document.getElementById('rpBackdropToggle')?.addEventListener('change', e => {
        setBackdropEnabled(Boolean(e.target.checked));
      });
    }

    const basics = document.querySelector('.studio-menu-basics');
    if (basics && !document.getElementById('rpUserPersonasBtn')) {
      basics.insertAdjacentHTML(
        'beforeend',
        '<button type="button" class="studio-btn" id="rpUserPersonasBtn" title="管理你自己的角色马甲，并在不同剧场切换身份">玩家马甲</button>'
      );
      document.getElementById('rpUserPersonasBtn')?.addEventListener('click', () => openUserPersonaDialog());
    }
  }

  function installHooks() {
    if (typeof selectConv === 'function' && !selectConv.__rp) {
      const orig = selectConv;
      selectConv = async function (...args) {
        const r = await orig.apply(this, args);
        sync();
        return r;
      };
      selectConv.__rp = true;
    }
    if (typeof selectPersona === 'function' && !selectPersona.__rp) {
      const orig = selectPersona;
      selectPersona = async function (...args) {
        const r = await orig.apply(this, args);
        if (typeof renderMessages === 'function' && safeReadMessages().length) renderMessages();
        sync();
        return r;
      };
      selectPersona.__rp = true;
    }
    if (typeof renderPersonaList === 'function' && !renderPersonaList.__rp) {
      const orig = renderPersonaList;
      renderPersonaList = function (...args) {
        const r = orig.apply(this, args);
        sync();
        return r;
      };
      renderPersonaList.__rp = true;
    }
    if (typeof openPersonaModal === 'function' && !openPersonaModal.__rp) {
      const orig = openPersonaModal;
      openPersonaModal = function (...args) {
        state.pendingAvatarFile = null;
        revokePendingPreview();
        const r = orig.apply(this, args);
        syncPersonaAvatarUI();
        return r;
      };
      openPersonaModal.__rp = true;
    }
    if (typeof savePersona === 'function' && !savePersona.__rp) {
      const orig = savePersona;
      savePersona = async function (...args) {
        const r = await orig.apply(this, args);
        const editId = document.getElementById('personaEditId')?.value || '';
        const pending = state.pendingAvatarFile;
        if (editId && pending) {
          state.pendingAvatarFile = null;
          revokePendingPreview();
          try {
            await uploadAvatarFile(editId, pending);
          } catch (err) {
            toast('保存后上传头像失败: ' + err.message);
          }
        }
        sync();
        return r;
      };
      savePersona.__rp = true;
    }
    if (typeof deletePersona === 'function' && !deletePersona.__rp) {
      const orig = deletePersona;
      deletePersona = async function (...args) {
        const r = await orig.apply(this, args);
        state.pendingAvatarFile = null;
        revokePendingPreview();
        sync();
        return r;
      };
      deletePersona.__rp = true;
    }
    if (typeof send === 'function' && !send.__rp) {
      const orig = send;
      send = async function (...args) {
        setStreamingUi(true);
        try {
          return await orig.apply(this, args);
        } finally {
          setStreamingUi(false);
          sync();
        }
      };
      send.__rp = true;
    }
    if (typeof regenerateMsg === 'function' && !regenerateMsg.__rp) {
      const orig = regenerateMsg;
      regenerateMsg = async function (...args) {
        setStreamingUi(true);
        try {
          return await orig.apply(this, args);
        } finally {
          setStreamingUi(false);
          sync();
        }
      };
      regenerateMsg.__rp = true;
    }
  }

  function mount() {
    mountDom();
    installHooks();
    sync();
    loadRpSettings();
    loadUserPersonas();
  }

  return {
    mount,
    sync,
    getActivePersona,
    getActiveUserPersona,
    getAssistantDisplay,
    getUserDisplay,
    syncBackdrop,
    continueStream,
    stopGeneration,
    forkFromMessage,
    openUserPersonaDialog,
    loadRpSettings,
    saveReasoningEffort,
    loadUserPersonas,
    bindConvUserPersona,
    _state: state,
  };
})();

if (typeof document !== 'undefined' && document.querySelector?.('.input-box')) {
  TheaterRP.mount();
}
