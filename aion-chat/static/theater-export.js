/* Portable novel and conversation exports, including through the native attachment bridge. */
const TheaterExport = (() => {
  function _safeFilename(title, fallbackBase, format) {
    const base = String(title || '')
      .replace(/[\\/:*?"<>|\x00-\x1f]/g, '_')
      .replace(/[. ]+$/g, '')
      .slice(0, 100) || fallbackBase;
    return `${base}.${format}`;
  }

  async function _downloadFromUrl(url, title, fallbackBase, format, { bridgeCheck, unsupportedMsg, successMsg }) {
    let native = null, inApp = false;
    for (const frame of [window, window.parent, window.top]) {
      try {
        inApp ||= !!frame.AionImageSaver;
        if (bridgeCheck(frame.AionRepairFiles)) {
          native = frame.AionRepairFiles;
          break;
        }
      } catch (_) {}
    }
    const name = _safeFilename(title, fallbackBase, format);
    if (native) {
      const uniqueName = name.slice(0, -format.length - 1) + '-' + Date.now() + '.' + format;
      native.save(url.href, uniqueName);
      showToast('已开始导出，可在下载通知中查看文件');
      return;
    }
    if (inApp) throw Error(unsupportedMsg);
    const response = await fetch(url.href);
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw Error(typeof error.detail === 'string' ? error.detail : '导出失败，请重试');
    }
    const blob = await response.blob();
    const objectUrl = URL.createObjectURL(blob), link = document.createElement('a');
    const disposition = response.headers.get('Content-Disposition') || '';
    const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i);
    let filename = name;
    if (encoded) {
      try { filename = decodeURIComponent(encoded[1]); } catch (_) {}
    }
    link.href = objectUrl;
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(objectUrl), 60000);
    showToast(successMsg);
  }

  async function download(cid, title, format = 'docx', includeDrafts = false) {
    const url = new URL(`/api/theater/studio/books/${encodeURIComponent(cid)}/export`, location.href);
    url.searchParams.set('format', format);
    url.searchParams.set('include_drafts', String(includeDrafts));
    return _downloadFromUrl(url, title, '小剧场小说', format, {
      bridgeCheck: files => files?.supportsTheaterExport?.(),
      unsupportedMsg: '当前 App 版本暂不支持小说文件下载，请更新 App，或用浏览器打开小家后导出',
      successMsg: '小说已导出，可在下载文件中找到',
    });
  }

  async function downloadChat(cid, title, options = {}) {
    const {
      format = 'jsonl',
      characterName = '',
      userName = '',
      includeSwipes = true,
      includeReasoning = false,
    } = options;
    const url = new URL(`/api/theater/conversations/${encodeURIComponent(cid)}/export`, location.href);
    url.searchParams.set('format', format);
    url.searchParams.set('include_swipes', String(Boolean(includeSwipes)));
    url.searchParams.set('include_reasoning', String(Boolean(includeReasoning)));
    const charTrimmed = String(characterName || '').trim();
    const userTrimmed = String(userName || '').trim();
    if (charTrimmed) url.searchParams.set('character_name', charTrimmed);
    if (userTrimmed) url.searchParams.set('user_name', userTrimmed);
    return _downloadFromUrl(url, title, '小剧场对话', format, {
      bridgeCheck: files => files?.supportsTheaterChatExport?.(),
      unsupportedMsg: '当前 App 版本暂不支持导出对话文件，请更新 App，或用浏览器打开小家后导出',
      successMsg: '对话已导出，可在下载文件中找到',
    });
  }

  function _resolveChatDefaults() {
    const cid = typeof currentConvId !== 'undefined' && currentConvId ? String(currentConvId) : '';
    const convList = typeof conversations !== 'undefined' && Array.isArray(conversations) ? conversations : [];
    const conv = cid ? convList.find(c => c.id === cid) : null;
    const title = (conv && conv.title) ? String(conv.title) : '小剧场对话';
    let characterName = '';
    if (typeof TheaterRP !== 'undefined' && TheaterRP?.getActivePersona) {
      characterName = String(TheaterRP.getActivePersona()?.name || '').trim();
    } else if (conv?.persona_id && typeof personas !== 'undefined' && Array.isArray(personas)) {
      characterName = String(personas.find(p => p.id === conv.persona_id)?.name || '').trim();
    }
    let userName = '';
    if (typeof TheaterRP !== 'undefined' && TheaterRP?.getActiveUserPersona) {
      userName = String(TheaterRP.getActiveUserPersona()?.name || '').trim();
    }
    return { cid, title, characterName, userName };
  }

  function _ensureChatExportDialog() {
    let dialog = document.getElementById('theaterChatExportDialog');
    if (dialog) return dialog;
    document.body.insertAdjacentHTML('beforeend', `
      <dialog id="theaterChatExportDialog" class="studio-dialog" aria-labelledby="chatExportTitle">
        <header>
          <h2 id="chatExportTitle">导出对话</h2>
          <button type="button" class="studio-btn" id="chatExportClose" aria-label="关闭导出对话">✕</button>
        </header>
        <form id="chatExportForm">
          <label for="chatExportFormat">文件格式</label>
          <select id="chatExportFormat">
            <option value="jsonl">酒馆聊天记录（.jsonl，可直接导入 SillyTavern）</option>
            <option value="txt">纯文本对话（.txt）</option>
          </select>
          <label for="chatExportCharName">酒馆角色名</label>
          <input type="text" id="chatExportCharName" placeholder="例如：Raymond，留空使用当前角色名">
          <label for="chatExportUserName">玩家称呼</label>
          <input type="text" id="chatExportUserName" placeholder="留空使用当前玩家称呼">
          <div id="chatExportJsonlOptions">
            <label style="display:flex;align-items:center;gap:8px">
              <input type="checkbox" id="chatExportSwipes" checked style="width:auto">
              <span>保留多版本回复（swipes）</span>
            </label>
            <label style="display:flex;align-items:center;gap:8px">
              <input type="checkbox" id="chatExportReasoning" style="width:auto">
              <span>保留思考过程（reasoning）</span>
            </label>
          </div>
          <p class="field-help">导入 SillyTavern：打开目标角色（如 Raymond）的聊天界面 → 打开「管理聊天文件」→ 点击「导入」选择导出的 .jsonl 文件即可。</p>
          <footer>
            <button type="button" class="studio-btn" id="chatExportCancel">取消</button>
            <button type="submit" class="studio-btn primary" id="chatExportSubmit">导出文件</button>
          </footer>
        </form>
      </dialog>
    `);
    dialog = document.getElementById('theaterChatExportDialog');
    const formatSel = document.getElementById('chatExportFormat');
    const jsonlOpts = document.getElementById('chatExportJsonlOptions');
    const syncOpts = () => {
      if (jsonlOpts && formatSel) jsonlOpts.hidden = formatSel.value !== 'jsonl';
    };
    formatSel?.addEventListener('change', syncOpts);
    document.getElementById('chatExportClose')?.addEventListener('click', () => dialog.close());
    document.getElementById('chatExportCancel')?.addEventListener('click', () => dialog.close());
    document.getElementById('chatExportForm')?.addEventListener('submit', async e => {
      e.preventDefault();
      const { cid, title } = _resolveChatDefaults();
      if (!cid) {
        if (typeof showToast === 'function') showToast('请先选择一个剧场对话');
        dialog.close();
        return;
      }
      const submitBtn = document.getElementById('chatExportSubmit');
      if (submitBtn) submitBtn.disabled = true;
      try {
        await downloadChat(cid, title, {
          format: formatSel?.value || 'jsonl',
          characterName: document.getElementById('chatExportCharName')?.value || '',
          userName: document.getElementById('chatExportUserName')?.value || '',
          includeSwipes: Boolean(document.getElementById('chatExportSwipes')?.checked),
          includeReasoning: Boolean(document.getElementById('chatExportReasoning')?.checked),
        });
        dialog.close();
      } catch (err) {
        if (typeof showToast === 'function') showToast(err?.message || '导出失败，请重试');
      } finally {
        if (submitBtn) submitBtn.disabled = false;
      }
    });
    return dialog;
  }

  function openChatExportDialog() {
    const defaults = _resolveChatDefaults();
    if (!defaults.cid) {
      if (typeof showToast === 'function') showToast('请先选择一个剧场对话');
      return;
    }
    const menu = document.getElementById('studioMenu');
    if (menu) menu.open = false;
    const dialog = _ensureChatExportDialog();
    const formatSel = document.getElementById('chatExportFormat');
    const jsonlOpts = document.getElementById('chatExportJsonlOptions');
    const charInput = document.getElementById('chatExportCharName');
    const userInput = document.getElementById('chatExportUserName');
    const swipesBox = document.getElementById('chatExportSwipes');
    const reasoningBox = document.getElementById('chatExportReasoning');
    if (formatSel) formatSel.value = 'jsonl';
    if (jsonlOpts) jsonlOpts.hidden = false;
    if (charInput) charInput.value = defaults.characterName;
    if (userInput) userInput.value = defaults.userName;
    if (swipesBox) swipesBox.checked = true;
    if (reasoningBox) reasoningBox.checked = false;
    dialog.showModal();
  }

  function syncChatExportButton() {
    const btn = document.getElementById('theaterExportChatBtn');
    if (!btn) return;
    const hasConv = typeof currentConvId !== 'undefined' && Boolean(currentConvId);
    btn.disabled = !hasConv;
  }

  function mountChatExport() {
    if (typeof document === 'undefined' || !document.querySelector) return false;
    const basics = document.querySelector('#studioMenu .studio-menu-basics');
    if (!basics) return false;
    if (!document.getElementById('theaterExportChatBtn')) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'studio-btn';
      btn.id = 'theaterExportChatBtn';
      btn.textContent = '导出对话';
      btn.addEventListener('click', () => openChatExportDialog());
      basics.append(btn);
    }
    const menu = document.getElementById('studioMenu');
    if (menu && !menu.dataset.chatExportBound) {
      menu.dataset.chatExportBound = '1';
      menu.addEventListener('toggle', syncChatExportButton);
    }
    if (typeof selectConv === 'function' && !selectConv.__chatExport) {
      const orig = selectConv;
      selectConv = async function (...args) {
        const result = await orig.apply(this, args);
        syncChatExportButton();
        return result;
      };
      selectConv.__chatExport = true;
    }
    syncChatExportButton();
    return true;
  }

  if (typeof document !== 'undefined') {
    if (!mountChatExport() && typeof document.addEventListener === 'function') {
      document.addEventListener('DOMContentLoaded', () => { mountChatExport(); }, { once: true });
    }
  }

  return {
    download,
    downloadChat,
    openChatExportDialog,
    mountChatExport,
    syncChatExportButton,
  };
})();
