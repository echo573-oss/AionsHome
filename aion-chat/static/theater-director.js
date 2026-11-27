/* 小剧场 · 轻量导演便签（Author's Note） */
window.TheaterDirector = (function () {
  const MAX_NOTE_CHARS = 4000;
  const SAVE_DEBOUNCE_MS = 450;

  const POV_OPTIONS = [
    { value: '', label: '默认' },
    { value: 'first', label: '第一人称' },
    { value: 'second', label: '第二人称' },
    { value: 'third', label: '第三人称' },
    { value: 'char_first', label: '角色第一人称' },
  ];

  const LENGTH_OPTIONS = [
    { value: '', label: '默认' },
    { value: 'short', label: '精炼 400–600' },
    { value: 'medium', label: '适中 800–1200' },
    { value: 'long', label: '详尽 1500–2200' },
  ];

  const SPEECH_OPTIONS = [
    { value: '', label: '默认' },
    { value: 'no_hijack', label: '不抢话' },
    { value: 'expand', label: '复述扩写' },
    { value: 'hijack', label: '适度抢话' },
  ];

  const POV_LABELS = Object.fromEntries(POV_OPTIONS.map(o => [o.value, o.label]));
  const LENGTH_LABELS = Object.fromEntries(LENGTH_OPTIONS.map(o => [o.value, o.label]));
  const SPEECH_LABELS = Object.fromEntries(SPEECH_OPTIONS.map(o => [o.value, o.label]));

  const state = {
    open: false,
    convId: '',
    draft: defaultNote(),
    saving: false,
    dirty: false,
    saveStatus: '',
    saveError: false,
    debounceTimer: null,
    pendingConvId: '',
    pendingPayload: null,
  };

  function defaultNote() {
    return { enabled: true, pov: '', length: '', speech: '', note: '', updated_at: 0 };
  }

  function esc(s) {
    return String(s ?? '').replace(/[&<>"']/g, c => ({
      '&': '&amp;',
      '<': '&lt;',
      '>': '&gt;',
      '"': '&quot;',
      "'": '&#39;',
    }[c]));
  }

  function normalize(raw) {
    if (!raw || typeof raw !== 'object') return defaultNote();
    const pov = typeof raw.pov === 'string' && Object.prototype.hasOwnProperty.call(POV_LABELS, raw.pov.trim())
      ? raw.pov.trim()
      : '';
    const length = typeof raw.length === 'string' && Object.prototype.hasOwnProperty.call(LENGTH_LABELS, raw.length.trim())
      ? raw.length.trim()
      : '';
    const speech = typeof raw.speech === 'string' && Object.prototype.hasOwnProperty.call(SPEECH_LABELS, raw.speech.trim())
      ? raw.speech.trim()
      : '';
    const noteRaw = raw.note == null ? '' : String(raw.note);
    const note = noteRaw.length > MAX_NOTE_CHARS ? noteRaw.slice(0, MAX_NOTE_CHARS) : noteRaw;
    const enabled = raw.enabled === undefined ? true : Boolean(raw.enabled);
    const updatedAt = Number(raw.updated_at) || 0;
    return { enabled, pov, length, speech, note, updated_at: updatedAt };
  }

  function hasContent(raw) {
    const n = normalize(raw);
    return Boolean(n.pov || n.length || n.speech || n.note.trim());
  }

  function buildSummary(raw) {
    const n = normalize(raw);
    if (!hasContent(n)) return '未设置（可快捷定人称 / 字数 / 氛围）';
    if (!n.enabled) return '已暂停（本轮不夹带）';
    const tags = [];
    if (n.pov) tags.push(POV_LABELS[n.pov]);
    if (n.length) tags.push(LENGTH_LABELS[n.length].replace(/^[^\d]+/, '').replace(/(.+)/, '$1字'));
    if (n.speech) tags.push(SPEECH_LABELS[n.speech]);
    const trimmed = n.note.trim().replace(/\s+/g, ' ');
    if (trimmed) {
      const preview = trimmed.length > 16 ? trimmed.slice(0, 16) + '…' : trimmed;
      tags.push(`便签：${preview}`);
    }
    return tags.join(' · ');
  }

  function getActiveConvId() {
    return typeof currentConvId !== 'undefined' && currentConvId ? String(currentConvId) : '';
  }

  function findConversation(convId) {
    if (!convId || typeof conversations === 'undefined' || !Array.isArray(conversations)) return null;
    return conversations.find(c => c && c.id === convId) || null;
  }

  function setConvNoteCache(convId, saved) {
    const conv = findConversation(convId);
    if (conv) conv.director_note = saved;
  }

  function renderChips(groupName, options, currentVal) {
    return options.map(opt => {
      const active = currentVal === opt.value;
      return `<button type="button" class="director-chip${active ? ' is-active' : ''}" data-dir-group="${groupName}" data-dir-val="${esc(opt.value)}" aria-pressed="${active ? 'true' : 'false'}">${esc(opt.label)}</button>`;
    }).join('');
  }

  function render() {
    const bar = document.getElementById('directorBar');
    if (!bar) return;
    const convId = getActiveConvId();
    bar.hidden = !convId;
    if (!convId) return;

    const n = state.draft;
    const configured = hasContent(n);
    const active = configured && n.enabled;
    bar.classList.toggle('is-active', active);

    const dotCls = !configured ? 'director-dot' : (n.enabled ? 'director-dot is-on' : 'director-dot is-paused');
    const summary = buildSummary(n);
    const quickToggle = configured
      ? `<button type="button" class="director-mini-btn${n.enabled ? '' : ' is-paused'}" data-dir-act="quick-toggle" title="${n.enabled ? '暂停本轮导演便签' : '恢复导演便签'}">${n.enabled ? '暂停' : '已暂停'}</button>`
      : '';

    const textareaEl = document.getElementById('directorTextarea');
    const keepFocus = document.activeElement && textareaEl && document.activeElement === textareaEl;
    const selStart = keepFocus ? textareaEl.selectionStart : null;
    const selEnd = keepFocus ? textareaEl.selectionEnd : null;

    bar.innerHTML = `
      <div class="director-head" data-dir-act="toggle-panel" role="button" tabindex="0" aria-expanded="${state.open ? 'true' : 'false'}">
        <span class="${dotCls}" aria-hidden="true"></span>
        <span class="director-title">🎬 导演便签</span>
        <span class="director-summary">${esc(summary)}</span>
        <span class="director-head-actions">
          ${quickToggle}
          <span class="director-chevron" aria-hidden="true">${state.open ? '▴' : '▾'}</span>
        </span>
      </div>
      <div class="director-panel" id="directorPanel" ${state.open ? '' : 'hidden'}>
        <div class="director-toolbar">
          <label class="director-enable-label">
            <input type="checkbox" id="directorEnabledCheck" ${n.enabled ? 'checked' : ''}>
            <span>本轮生效（仅后台发送，不入聊天记录）</span>
          </label>
          <div class="director-toolbar-right">
            <span class="director-save-state${state.saveError ? ' is-error' : ''}" id="directorSaveState">${esc(state.saveStatus)}</span>
            <button type="button" class="director-mini-btn" data-dir-act="clear">清空</button>
            <button type="button" class="director-mini-btn" data-dir-act="collapse">收起</button>
          </div>
        </div>
        <div class="director-row">
          <span class="director-row-label">视角</span>
          ${renderChips('pov', POV_OPTIONS, n.pov)}
        </div>
        <div class="director-row">
          <span class="director-row-label">篇幅</span>
          ${renderChips('length', LENGTH_OPTIONS, n.length)}
        </div>
        <div class="director-row">
          <span class="director-row-label">互动</span>
          ${renderChips('speech', SPEECH_OPTIONS, n.speech)}
        </div>
        <textarea class="director-textarea" id="directorTextarea" maxlength="${MAX_NOTE_CHARS}" placeholder="填写当前剧情方向、氛围、人物态度或转场提示（支持 {{char}} / {{user}}）…">${esc(n.note)}</textarea>
        <div class="director-hint">提示：发送和重新生成时自动夹带到最新消息附近，不影响前缀缓存。</div>
      </div>
    `;

    if (keepFocus && state.open) {
      const nextTa = document.getElementById('directorTextarea');
      if (nextTa) {
        nextTa.focus();
        if (selStart !== null && selEnd !== null) nextTa.setSelectionRange(selStart, selEnd);
      }
    }
  }

  function updateStatusUi(text, isError = false) {
    state.saveStatus = text;
    state.saveError = isError;
    const el = document.getElementById('directorSaveState');
    if (el) {
      el.textContent = text;
      el.classList.toggle('is-error', isError);
    }
  }

  function updateHeadSummaryUi() {
    const bar = document.getElementById('directorBar');
    if (!bar) return;
    const n = state.draft;
    const configured = hasContent(n);
    bar.classList.toggle('is-active', configured && n.enabled);
    const dot = bar.querySelector('.director-dot');
    if (dot) {
      dot.className = !configured ? 'director-dot' : (n.enabled ? 'director-dot is-on' : 'director-dot is-paused');
    }
    const summaryEl = bar.querySelector('.director-summary');
    if (summaryEl) summaryEl.textContent = buildSummary(n);
  }

  async function persistNote(convId, payload) {
    if (!convId) return;
    state.saving = true;
    updateStatusUi('保存中…', false);
    const body = {
      enabled: Boolean(payload.enabled),
      pov: payload.pov || '',
      length: payload.length || '',
      speech: payload.speech || '',
      note: payload.note || '',
    };
    setConvNoteCache(convId, normalize(body));
    try {
      const res = await fetch(`/api/theater/conversations/${encodeURIComponent(convId)}/director-note`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      const saved = normalize(data.director_note || body);
      setConvNoteCache(convId, saved);
      if (state.convId === convId && !state.dirty) {
        state.draft = saved;
      }
      state.saving = false;
      updateStatusUi('已保存', false);
      updateHeadSummaryUi();
      return saved;
    } catch (err) {
      state.saving = false;
      updateStatusUi('保存失败', true);
      if (typeof showToast === 'function') showToast('导演便签保存失败：' + (err?.message || '请重试'));
      return null;
    }
  }

  function clearDebounce() {
    if (state.debounceTimer) {
      clearTimeout(state.debounceTimer);
      state.debounceTimer = null;
    }
  }

  function scheduleSave(immediate = false) {
    const convId = state.convId || getActiveConvId();
    if (!convId) return;
    const snapshot = normalize(state.draft);
    setConvNoteCache(convId, snapshot);
    state.pendingConvId = convId;
    state.pendingPayload = snapshot;
    clearDebounce();
    if (immediate) {
      state.dirty = false;
      const cid = state.pendingConvId;
      const payload = state.pendingPayload;
      state.pendingConvId = '';
      state.pendingPayload = null;
      return persistNote(cid, payload);
    }
    state.dirty = true;
    updateStatusUi('未保存…', false);
    state.debounceTimer = setTimeout(() => {
      state.debounceTimer = null;
      state.dirty = false;
      const cid = state.pendingConvId;
      const payload = state.pendingPayload;
      state.pendingConvId = '';
      state.pendingPayload = null;
      if (cid && payload) persistNote(cid, payload);
    }, SAVE_DEBOUNCE_MS);
    return undefined;
  }

  function flushPendingSave() {
    if (!state.debounceTimer && !state.pendingConvId) return Promise.resolve();
    clearDebounce();
    state.dirty = false;
    const cid = state.pendingConvId;
    const payload = state.pendingPayload;
    state.pendingConvId = '';
    state.pendingPayload = null;
    if (cid && payload) return persistNote(cid, payload);
    return Promise.resolve();
  }

  function sync(fromRemote = false) {
    const convId = getActiveConvId();
    if (!fromRemote && state.convId && state.convId !== convId) {
      flushPendingSave();
    }
    if (fromRemote && state.convId === convId) {
      const ta = document.getElementById('directorTextarea');
      const isEditing = Boolean(ta && document.activeElement === ta);
      if (isEditing || state.dirty) return;
    }
    state.convId = convId;
    const conv = findConversation(convId);
    state.draft = normalize(conv?.director_note);
    if (!fromRemote) {
      state.dirty = false;
      state.saveStatus = '';
      state.saveError = false;
    }
    render();
  }

  function toggle(forceOpen) {
    state.open = forceOpen === undefined ? !state.open : Boolean(forceOpen);
    render();
    if (state.open) {
      const ta = document.getElementById('directorTextarea');
      if (ta && !ta.value) ta.focus();
    }
  }

  function handleClick(e) {
    const chip = e.target.closest('[data-dir-group]');
    if (chip) {
      const group = chip.dataset.dirGroup;
      const val = chip.dataset.dirVal || '';
      if (group === 'pov' || group === 'length' || group === 'speech') {
        state.draft[group] = state.draft[group] === val && val !== '' ? '' : val;
        render();
        scheduleSave(true);
      }
      return;
    }

    const actEl = e.target.closest('[data-dir-act]');
    if (!actEl) return;
    const act = actEl.dataset.dirAct;
    if (act === 'quick-toggle') {
      e.stopPropagation();
      state.draft.enabled = !state.draft.enabled;
      render();
      scheduleSave(true);
    } else if (act === 'toggle-panel') {
      toggle();
    } else if (act === 'collapse') {
      toggle(false);
    } else if (act === 'clear') {
      state.draft = defaultNote();
      render();
      scheduleSave(true);
    }
  }

  function handleChange(e) {
    if (e.target && e.target.id === 'directorEnabledCheck') {
      state.draft.enabled = e.target.checked;
      updateHeadSummaryUi();
      render();
      scheduleSave(true);
    }
  }

  function handleInput(e) {
    if (e.target && e.target.id === 'directorTextarea') {
      const val = e.target.value || '';
      state.draft.note = val.length > MAX_NOTE_CHARS ? val.slice(0, MAX_NOTE_CHARS) : val;
      updateHeadSummaryUi();
      scheduleSave(false);
    }
  }

  function handleKeydown(e) {
    const head = e.target.closest('.director-head');
    if (head && (e.key === 'Enter' || e.key === ' ')) {
      if (e.target.closest('button')) return;
      e.preventDefault();
      toggle();
    }
  }

  function mount() {
    const inputBox = document.querySelector('.input-box');
    if (inputBox && !document.getElementById('directorBar')) {
      inputBox.insertAdjacentHTML(
        'afterbegin',
        '<section class="director-bar" id="directorBar" aria-label="导演便签" hidden></section>'
      );
      const bar = document.getElementById('directorBar');
      bar.addEventListener('click', handleClick);
      bar.addEventListener('change', handleChange);
      bar.addEventListener('input', handleInput);
      bar.addEventListener('keydown', handleKeydown);
      bar.addEventListener('focusout', e => {
        if (e.target && e.target.id === 'directorTextarea') flushPendingSave();
      });
    }

    if (typeof selectConv === 'function' && !selectConv.__director) {
      const origSelectConv = selectConv;
      const wrapped = async function (...args) {
        await flushPendingSave();
        const res = await origSelectConv.apply(this, args);
        sync();
        return res;
      };
      wrapped.__director = true;
      selectConv = wrapped;
    }

    sync();
  }

  return {
    mount,
    sync,
    toggle,
    normalize,
    buildSummary,
    flushPendingSave,
    _state: state,
  };
})();
if (typeof document !== 'undefined' && document.querySelector?.('.input-box')) {
  TheaterDirector.mount();
}
