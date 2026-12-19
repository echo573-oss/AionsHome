/* ==========================================================================
   共享聊天空间交互增强：
   - 顶栏次级动作收纳进右上 ··· 轻弹层 + 「纯净阅读」一键隐藏与点击顶部恢复
   - 《余烬与光缝》输入态/聚焦态/滚动羽化态/主动思考态同步 + 空态紧凑单行重置
   - 移动端 visualViewport 软键盘高度同步与贴底滚动（对齐微信使用习惯）
   - 渐进增强：未加载本脚本时原顶栏保持静态平铺，不破坏隔离单测
   ========================================================================== */
(function (root) {
  const PURE_STORAGE_KEY = 'aion_pure_reading_v1';

  function readPureReading(storage) {
    try {
      const store = storage || root.localStorage;
      return store && store.getItem(PURE_STORAGE_KEY) === '1';
    } catch (_) {
      return false;
    }
  }

  function savePureReading(enabled, storage) {
    try {
      const store = storage || root.localStorage;
      if (store) store.setItem(PURE_STORAGE_KEY, enabled ? '1' : '0');
    } catch (_) {}
  }

  function hasPreviewFiles(previewEl) {
    if (!previewEl) return false;
    if (previewEl.classList && previewEl.classList.contains('has-files')) return true;
    return !!(previewEl.children && previewEl.children.length > 0);
  }

  function computeHasContent(inputEl, previewEl, sendBtn) {
    const text = inputEl && typeof inputEl.value === 'string' ? inputEl.value.trim() : '';
    if (text.length > 0) return true;
    if (hasPreviewFiles(previewEl)) return true;
    if (sendBtn && sendBtn.classList && sendBtn.classList.contains('stop-mode')) return true;
    return false;
  }

  function isThinkingActive(hostEl) {
    if (!hostEl || typeof hostEl.querySelectorAll !== 'function') return false;
    const orbs = hostEl.querySelectorAll('.proactive-orb');
    for (const orb of orbs) {
      if (!orb.hidden && orb.getAttribute('hidden') === null) return true;
    }
    return false;
  }

  function computeKeyboardOpen(innerHeight, viewportHeight) {
    if (!innerHeight || !viewportHeight) return false;
    return innerHeight - viewportHeight > 120;
  }

  function createMenuRow(label, childEl) {
    const row = document.createElement('div');
    row.className = 'ember-menu-row';
    const textSpan = document.createElement('span');
    textSpan.textContent = label;
    row.appendChild(textSpan);
    row.appendChild(childEl);
    return row;
  }

  function initViewportKeyboardSync(doc, win) {
    const targetWin = win || root;
    if (!doc || !doc.documentElement || !doc.body) return null;

    // Android APK (AionChatApp) 沉浸式 edge-to-edge 标识同步，确保顶栏与纯净阅读避开状态栏
    try {
      const ua = String((targetWin && targetWin.navigator && targetWin.navigator.userAgent) || '');
      if (ua.includes('AionChatApp')) {
        doc.documentElement.classList.add('aion-app');
        if (targetWin.parent && targetWin.parent !== targetWin) {
          doc.documentElement.classList.add('aion-iframe');
        }
      }
    } catch (_) {}

    const vv = targetWin && targetWin.visualViewport;
    if (!vv) return null;

    let lastKeyboardOpen = false;
    const msgEl = doc.getElementById('messages');

    function resetWindowScroll() {
      try {
        if (targetWin.scrollY || targetWin.scrollX) targetWin.scrollTo(0, 0);
      } catch (_) {}
      try {
        if (targetWin.parent && targetWin.parent !== targetWin) {
          if (targetWin.parent.scrollY || targetWin.parent.scrollX) {
            targetWin.parent.scrollTo(0, 0);
          }
        }
      } catch (_) {}
    }

    function syncViewport() {
      const height = Math.round(vv.height || 0);
      const offsetTop = Math.max(0, Math.round(vv.offsetTop || 0));
      if (height > 0) {
        doc.documentElement.style.setProperty('--ember-app-height', height + 'px');
      }
      doc.documentElement.style.setProperty('--ember-app-top', offsetTop + 'px');
      const isKbOpen = computeKeyboardOpen(targetWin.innerHeight, height);
      doc.body.classList.toggle('ember-keyboard-open', isKbOpen);

      if (isKbOpen) {
        resetWindowScroll();
      }

      // 软键盘刚弹起且原本在底部附近时，自动保持最新消息在输入框正上方
      if (isKbOpen && !lastKeyboardOpen && msgEl) {
        const distFromBottom = msgEl.scrollHeight - msgEl.scrollTop - msgEl.clientHeight;
        if (distFromBottom < 180) {
          requestAnimationFrame(() => {
            msgEl.scrollTop = msgEl.scrollHeight;
          });
        }
      }
      lastKeyboardOpen = isKbOpen;
    }

    vv.addEventListener('resize', syncViewport);
    vv.addEventListener('scroll', syncViewport);
    targetWin.addEventListener('scroll', resetWindowScroll, { passive: true });
    const inputEl = doc.getElementById('input');
    if (inputEl) {
      inputEl.addEventListener('focus', () => {
        resetWindowScroll();
        setTimeout(() => { resetWindowScroll(); syncViewport(); }, 80);
        setTimeout(() => { resetWindowScroll(); syncViewport(); }, 280);
      });
    }
    syncViewport();
    return { syncViewport, resetWindowScroll };
  }

  function initHeaderChrome(doc, storage) {
    const chatArea = doc.querySelector('.chat-area');
    const header = chatArea && chatArea.querySelector(':scope > .chat-header');
    if (!chatArea || !header || header.dataset.emberChromeBound === '1') return null;
    header.dataset.emberChromeBound = '1';

    const moreBtn = doc.createElement('button');
    moreBtn.type = 'button';
    moreBtn.className = 'ember-header-more-btn';
    moreBtn.textContent = '···';
    moreBtn.setAttribute('aria-label', '更多操作');
    moreBtn.setAttribute('title', '更多操作');
    moreBtn.setAttribute('aria-haspopup', 'menu');
    moreBtn.setAttribute('aria-expanded', 'false');

    const popover = doc.createElement('div');
    popover.className = 'ember-header-popover';
    popover.setAttribute('role', 'menu');
    popover.hidden = true;

    const slot = doc.createElement('div');
    slot.className = 'ember-menu-slot';

    const headerActions = header.querySelector('#headerActions');
    if (headerActions) {
      slot.appendChild(headerActions);
      // 去掉「让他们聊」文案前的 emoji 小图标（如 💬 / ⏳），同步监听动态更新
      const aiChatBtn = headerActions.querySelector('#aiChatBtn');
      if (aiChatBtn) {
        const stripLeadingIcon = () => {
          const raw = aiChatBtn.textContent || '';
          const cleaned = raw.replace(/^\s*(?:💬|⏳)\s*/, '');
          if (cleaned && cleaned !== raw) aiChatBtn.textContent = cleaned;
        };
        stripLeadingIcon();
        if (typeof root.MutationObserver === 'function') {
          new root.MutationObserver(stripLeadingIcon).observe(aiChatBtn, { childList: true, characterData: true, subtree: true });
        }
      }
    } else {
      const ttsToggle = header.querySelector('.tts-toggle');
      const quotaTrigger = header.querySelector('[data-chat-quota]');
      const configBtn = header.querySelector('.config-btn');
      if (ttsToggle) slot.appendChild(createMenuRow('自动朗读', ttsToggle));
      if (quotaTrigger) slot.appendChild(quotaTrigger);
      if (configBtn) slot.appendChild(configBtn);
    }

    popover.appendChild(slot);

    const sep = doc.createElement('div');
    sep.className = 'ember-menu-sep';
    popover.appendChild(sep);

    const pureBtn = doc.createElement('button');
    pureBtn.type = 'button';
    pureBtn.className = 'ember-menu-btn';
    pureBtn.setAttribute('role', 'menuitemcheckbox');
    pureBtn.dataset.emberPureToggle = '1';
    const pureLabel = doc.createElement('span');
    pureLabel.textContent = '纯净阅读';
    const pureSub = doc.createElement('span');
    pureSub.className = 'ember-menu-sub';
    pureBtn.appendChild(pureLabel);
    pureBtn.appendChild(pureSub);
    popover.appendChild(pureBtn);

    const restoreZone = doc.createElement('button');
    restoreZone.type = 'button';
    restoreZone.className = 'ember-pure-restore-zone';
    restoreZone.setAttribute('aria-label', '恢复顶部栏');
    restoreZone.setAttribute('title', '点击恢复顶部栏');

    header.appendChild(moreBtn);
    chatArea.appendChild(popover);
    chatArea.appendChild(restoreZone);

    function setMenuOpen(open) {
      popover.hidden = !open;
      moreBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
    }

    function applyPureReading(enabled, persist) {
      doc.body.classList.toggle('ember-pure-reading', !!enabled);
      pureBtn.setAttribute('aria-checked', enabled ? 'true' : 'false');
      pureSub.textContent = enabled ? '已开启' : '隐藏顶角';
      if (persist) savePureReading(!!enabled, storage);
      if (enabled) setMenuOpen(false);
    }

    moreBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      setMenuOpen(popover.hidden);
    });

    popover.addEventListener('click', (e) => {
      const target = e.target;
      if (!target || typeof target.closest !== 'function') return;
      if (target.closest('.tts-toggle')) return;
      const btn = target.closest('button');
      if (btn && btn !== pureBtn) {
        setMenuOpen(false);
      }
    });

    pureBtn.addEventListener('click', () => {
      const next = !doc.body.classList.contains('ember-pure-reading');
      applyPureReading(next, true);
    });

    restoreZone.addEventListener('click', () => {
      applyPureReading(false, true);
    });

    doc.addEventListener('click', (e) => {
      if (!popover.hidden && !popover.contains(e.target) && e.target !== moreBtn) {
        setMenuOpen(false);
      }
    });

    doc.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;
      if (!popover.hidden) {
        setMenuOpen(false);
        return;
      }
      if (doc.body.classList.contains('ember-pure-reading')) {
        applyPureReading(false, true);
      }
    });

    const msgContainer = doc.getElementById('messages');
    if (msgContainer) {
      msgContainer.addEventListener('scroll', () => {
        if (!popover.hidden) setMenuOpen(false);
      }, { passive: true });
    }

    doc.body.classList.add('ember-chrome-ready');
    applyPureReading(readPureReading(storage), false);

    return { setMenuOpen, applyPureReading, moreBtn, popover, pureBtn, restoreZone };
  }

  function initComposerChrome(doc) {
    const chatArea = doc.querySelector('.chat-area');
    if (!chatArea) return null;
    const host = chatArea.querySelector(':scope > .input-area') || chatArea.querySelector(':scope > form.composer');
    const inputEl = doc.getElementById('input');
    const sendBtn = doc.getElementById('sendBtn');
    const previewEl = doc.getElementById('previewArea');
    if (!host || !inputEl || host.dataset.emberComposerBound === '1') return null;
    host.dataset.emberComposerBound = '1';

    function syncHeight() {
      if (!inputEl.value) {
        inputEl.style.height = '';
        inputEl.classList.remove('ember-scrollable');
        return;
      }
      inputEl.style.height = 'auto';
      const next = Math.min(Math.max(inputEl.scrollHeight, 32), 136);
      inputEl.style.height = next + 'px';
      inputEl.classList.toggle('ember-scrollable', inputEl.scrollHeight > 136);
    }

    function sync() {
      const hasContent = computeHasContent(inputEl, previewEl, sendBtn);
      host.classList.toggle('ember-has-content', hasContent);
      host.classList.toggle('ember-thinking', isThinkingActive(host));
      syncHeight();
    }

    inputEl.addEventListener('focus', () => {
      host.classList.add('ember-focused');
      sync();
    });
    inputEl.addEventListener('blur', () => {
      host.classList.remove('ember-focused');
      sync();
    });
    inputEl.addEventListener('input', sync);
    inputEl.addEventListener('change', sync);

    if (host.tagName === 'FORM') {
      host.addEventListener('submit', () => setTimeout(sync, 0));
    }
    if (sendBtn) {
      sendBtn.addEventListener('click', () => setTimeout(sync, 0));
    }

    if (typeof root.MutationObserver === 'function') {
      if (previewEl) {
        new root.MutationObserver(sync).observe(previewEl, {
          childList: true,
          subtree: true,
          attributes: true,
          attributeFilter: ['class'],
        });
      }
      if (sendBtn) {
        new root.MutationObserver(sync).observe(sendBtn, {
          attributes: true,
          attributeFilter: ['class', 'disabled'],
        });
      }
      const orbit = host.querySelector('.proactive-orbit');
      if (orbit) {
        new root.MutationObserver(sync).observe(orbit, {
          subtree: true,
          attributes: true,
          attributeFilter: ['hidden'],
        });
      }
    }

    sync();
    return { sync, syncHeight, host };
  }

  function init(doc, storage, win) {
    const targetDoc = doc || root.document;
    if (!targetDoc || !targetDoc.body) return null;
    const headerCtrl = initHeaderChrome(targetDoc, storage);
    const composerCtrl = initComposerChrome(targetDoc);
    const viewportCtrl = initViewportKeyboardSync(targetDoc, win || root);
    return { header: headerCtrl, composer: composerCtrl, viewport: viewportCtrl };
  }

  const api = {
    PURE_STORAGE_KEY,
    readPureReading,
    savePureReading,
    computeHasContent,
    isThinkingActive,
    computeKeyboardOpen,
    init,
  };

  if (typeof module === 'object' && module.exports) {
    module.exports = api;
  } else {
    root.AionEmberChrome = api;
    if (root.document) {
      if (root.document.readyState === 'loading') {
        root.document.addEventListener('DOMContentLoaded', () => init(root.document));
      } else {
        init(root.document);
      }
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);
