/* ── 私聊与聊天室共用的历史切片向下分页 + 回到最新按钮 ── */
(function (root) {
  'use strict';

  function computeAroundBounds(messages, targetId, aroundLimit) {
    const limit = Number(aroundLimit) || 25;
    if (!Array.isArray(messages) || messages.length === 0) {
      return { hasOlder: true, hasNewer: true };
    }
    const targetIdx = messages.findIndex(m => m && m.id === targetId);
    if (targetIdx < 0) {
      return { hasOlder: true, hasNewer: true };
    }
    return {
      hasOlder: targetIdx + 1 >= limit,
      hasNewer: (messages.length - 1 - targetIdx) >= limit,
    };
  }

  function create(options) {
    const opts = options || {};
    const pageSize = Number(opts.pageSize) || 50;
    const olderThreshold = Number(opts.olderThreshold ?? 80);
    const newerThreshold = Number(opts.newerThreshold ?? 120);
    const showButtonDistance = Number(opts.showButtonDistance ?? 600);
    const useDomNewerBar = Boolean(opts.useDomNewerBar);
    const loadNewerOnClick = String(opts.loadNewerOnClick || 'loadNewerMessages()');

    let hasNewer = false;
    let loadingNewer = false;
    let pendingNewerCount = 0;
    let seq = 0;
    let backSeq = 0;
    let jumping = false;

    function currentScopeId() {
      return String(opts.getScopeId?.() || '');
    }

    function syncNewerBar() {
      if (!useDomNewerBar) return;
      const container = opts.getContainer?.();
      if (!container) return;
      container.querySelectorAll?.('.load-newer-bar')?.forEach(node => node.remove());
      if (!hasNewer) return;
      const doc = container.ownerDocument || (typeof document !== 'undefined' ? document : null);
      if (!doc || typeof doc.createElement !== 'function') return;
      const bar = doc.createElement('div');
      bar.className = 'load-more-bar load-newer-bar';
      bar.textContent = '⬇ 加载更新的消息';
      bar.onclick = () => { pager.loadNewer(); };
      container.appendChild(bar);
    }

    function getNewerBarHtml() {
      if (!hasNewer) return '';
      return `<div class="load-more-bar load-newer-bar" onclick="${loadNewerOnClick}">⬇ 加载更新的消息</div>`;
    }

    function updateButton() {
      const btn = opts.getButton?.();
      if (!btn) return;
      const scopeId = currentScopeId();
      const container = opts.getContainer?.();
      const hasMsgs = opts.hasMessages
        ? Boolean(opts.hasMessages())
        : Boolean(container?.children?.length);
      if (!scopeId || !hasMsgs || !container) {
        btn.hidden = true;
        btn.classList?.remove?.('has-unread');
        return;
      }
      const distFromBottom = Number(container.scrollHeight || 0)
        - Number(container.scrollTop || 0)
        - Number(container.clientHeight || 0);
      const show = hasNewer || distFromBottom > showButtonDistance;
      btn.hidden = !show;
      if (!show) {
        btn.classList?.remove?.('has-unread');
        return;
      }
      if (hasNewer && pendingNewerCount > 0) {
        btn.textContent = `⬇ 回到最新（${pendingNewerCount}条新消息）`;
        btn.classList?.add?.('has-unread');
      } else if (hasNewer) {
        btn.textContent = '⬇ 回到最新';
        btn.classList?.remove?.('has-unread');
      } else {
        btn.textContent = '⬇ 回到底部';
        btn.classList?.remove?.('has-unread');
      }
    }

    function resetToLatest({ bumpSeq = true, fromLatestFetch = false } = {}) {
      hasNewer = false;
      loadingNewer = false;
      pendingNewerCount = 0;
      if (bumpSeq) seq++;
      if (!fromLatestFetch) backSeq++;
      syncNewerBar();
      updateButton();
    }

    function enterHistorySlice({ hasNewer: nextHasNewer = true, bumpSeq = true } = {}) {
      hasNewer = Boolean(nextHasNewer);
      loadingNewer = false;
      pendingNewerCount = 0;
      if (bumpSeq) seq++;
      backSeq++;
      syncNewerBar();
      updateButton();
    }

    function setJumping(flag) {
      jumping = Boolean(flag);
    }

    function onLiveMessageWhileInHistory() {
      if (!hasNewer) return false;
      pendingNewerCount++;
      updateButton();
      return true;
    }

    function handleScroll() {
      const container = opts.getContainer?.();
      if (!container) return;
      if (!jumping && !opts.isScrollSuppressed?.()) {
        if (Number(container.scrollTop || 0) < olderThreshold) {
          opts.onLoadOlder?.();
        }
        const distFromBottom = Number(container.scrollHeight || 0)
          - Number(container.scrollTop || 0)
          - Number(container.clientHeight || 0);
        if (hasNewer && distFromBottom < newerThreshold) {
          pager.loadNewer();
        }
      }
      updateButton();
    }

    async function loadNewer() {
      const scopeId = currentScopeId();
      if (!scopeId || !hasNewer || loadingNewer) return false;
      const cursor = opts.getNewestCursor?.();
      if (!cursor || cursor.ts == null || !cursor.id) return false;
      loadingNewer = true;
      const reqSeq = seq;
      let rows;
      try {
        rows = await opts.fetchNewer(scopeId, cursor);
      } catch (err) {
        if (reqSeq === seq) loadingNewer = false;
        opts.onError?.(err);
        return false;
      }
      if (reqSeq !== seq || scopeId !== currentScopeId()) {
        if (reqSeq === seq) loadingNewer = false;
        return false;
      }
      loadingNewer = false;
      const list = Array.isArray(rows) ? rows : [];
      if (list.length === 0) {
        hasNewer = false;
        pendingNewerCount = 0;
        opts.onNewerExhausted?.();
        syncNewerBar();
        updateButton();
        return true;
      }
      hasNewer = list.length >= pageSize;
      if (!hasNewer) pendingNewerCount = 0;
      await opts.applyNewer(list, { hasNewer });
      syncNewerBar();
      updateButton();
      return true;
    }

    async function backToLatest() {
      const scopeId = currentScopeId();
      if (!scopeId) return false;
      const container = opts.getContainer?.();
      if (!hasNewer) {
        if (container) {
          if (typeof container.scrollTo === 'function') {
            container.scrollTo({ top: container.scrollHeight, behavior: 'smooth' });
          } else {
            container.scrollTop = container.scrollHeight;
          }
        }
        updateButton();
        return true;
      }
      const reqBackSeq = ++backSeq;
      seq++;
      loadingNewer = false;
      opts.onCancelJump?.();
      let applied;
      try {
        applied = await opts.fetchAndApplyLatest(scopeId, reqBackSeq);
      } catch (err) {
        opts.onError?.(err);
        updateButton();
        return false;
      }
      if (reqBackSeq !== backSeq || scopeId !== currentScopeId() || applied === false) {
        updateButton();
        return false;
      }
      hasNewer = false;
      loadingNewer = false;
      pendingNewerCount = 0;
      syncNewerBar();
      updateButton();
      return true;
    }

    async function ensureLatestBeforeAction() {
      if (!hasNewer) return true;
      return await backToLatest();
    }

    const pager = {
      get hasNewer() { return hasNewer; },
      get loadingNewer() { return loadingNewer; },
      get pendingNewerCount() { return pendingNewerCount; },
      get jumping() { return jumping; },
      resetToLatest,
      enterHistorySlice,
      setJumping,
      onLiveMessageWhileInHistory,
      getNewerBarHtml,
      syncNewerBar,
      updateButton,
      handleScroll,
      loadNewer,
      backToLatest,
      ensureLatestBeforeAction,
    };
    return pager;
  }

  const api = { computeAroundBounds, create };
  root.ChatHistoryPager = api;
  if (typeof module !== 'undefined') module.exports = api;
})(typeof window === 'undefined' ? globalThis : window);
