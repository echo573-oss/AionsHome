(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.ChatMarginalia = api;
  }
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  const CLOSED_RE = /[\[【]\s*边注\s*[：:]\s*([^\]】]*?)[\]】]/g;
  const LINE_PRECEDED_RE = /(?:\r?\n)[ \t]*[\[【]\s*边注\s*[：:]\s*[^\]】]*?[\]】][ \t]*(?=\r?\n|$)/g;
  const LEADING_LINES_RE = /^(?:[ \t]*[\[【]\s*边注\s*[：:]\s*[^\]】]*?[\]】][ \t]*\r?\n)+/;
  const STREAMING_TAIL_RE = /(?:\r?\n)?[ \t]*[\[【]\s*边注(?:\s*[：:][^\]】]*)?$/;

  function escapeHtml(value) {
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function extract(raw, options = {}) {
    const source = String(raw || '');
    if (options && options.isUser) {
      return { text: source, note: '' };
    }
    let note = '';
    CLOSED_RE.lastIndex = 0;
    let match;
    while ((match = CLOSED_RE.exec(source)) !== null) {
      const candidate = String(match[1] || '').trim();
      if (candidate) {
        note = candidate;
        break;
      }
    }
    const text = source
      .replace(LINE_PRECEDED_RE, '')
      .replace(LEADING_LINES_RE, '')
      .replace(CLOSED_RE, '')
      .trim();
    return { text, note };
  }

  function strip(raw, options = {}) {
    return extract(raw, options).text;
  }

  function stripStreaming(raw, options = {}) {
    if (options && options.isUser) {
      return String(raw || '');
    }
    const closedStripped = strip(raw, options);
    return closedStripped.replace(STREAMING_TAIL_RE, '').trim();
  }

  function sanitizeId(value) {
    return String(value || '').replace(/[^A-Za-z0-9_-]/g, '');
  }

  function wrapHtml(mainHtml, note, options = {}) {
    const trimmedNote = String(note || '').trim();
    if (!trimmedNote) {
      return String(mainHtml || '');
    }
    const safeMsgId = sanitizeId(options.msgId);
    const panelId = safeMsgId ? `marginalia_${safeMsgId}` : '';
    const msgIdAttr = safeMsgId ? ` data-marginalia-msg-id="${escapeHtml(safeMsgId)}"` : '';
    const controlsAttr = panelId ? ` aria-controls="${escapeHtml(panelId)}"` : '';
    const panelIdAttr = panelId ? ` id="${escapeHtml(panelId)}"` : '';
    return (
      `<div class="msg-marginalia-stage" data-marginalia-state="collapsed"${msgIdAttr}>` +
        `<div class="msg-marginalia-main">${String(mainHtml || '')}</div>` +
        `<button type="button" class="msg-marginalia-toggle" aria-expanded="false"${controlsAttr} aria-label="展开边注" title="查看边注">` +
          `<svg class="msg-marginalia-fold" viewBox="0 0 12 12" aria-hidden="true" focusable="false"><path d="M0 0H12L0 12Z" fill="currentColor"/></svg>` +
        `</button>` +
        `<aside class="msg-marginalia-panel"${panelIdAttr} aria-label="边注" hidden>` +
          `<div class="msg-marginalia-text">${escapeHtml(trimmedNote)}</div>` +
        `</aside>` +
      `</div>`
    );
  }

  function findPanel(stage) {
    if (!stage || !stage.children) return null;
    for (let i = 0; i < stage.children.length; i += 1) {
      const child = stage.children[i];
      if (child.classList && child.classList.contains('msg-marginalia-panel')) {
        return child;
      }
    }
    return stage.querySelector ? stage.querySelector('.msg-marginalia-panel') : null;
  }

  function toggle(button) {
    if (!button || typeof button.closest !== 'function') return false;
    const stage = button.closest('.msg-marginalia-stage');
    if (!stage) return false;
    const panel = findPanel(stage);
    if (!panel) return false;
    const nextExpanded = stage.getAttribute('data-marginalia-state') !== 'expanded';
    stage.setAttribute('data-marginalia-state', nextExpanded ? 'expanded' : 'collapsed');
    button.setAttribute('aria-expanded', nextExpanded ? 'true' : 'false');
    button.setAttribute('aria-label', nextExpanded ? '收起边注' : '展开边注');
    button.setAttribute('title', nextExpanded ? '收起边注' : '查看边注');
    panel.hidden = !nextExpanded;
    return nextExpanded;
  }

  const doc = root && root.document;
  if (doc && typeof doc.addEventListener === 'function' && !doc.__aionMarginaliaBound) {
    doc.__aionMarginaliaBound = true;
    doc.addEventListener('click', (event) => {
      const target = event && event.target;
      const button = target && typeof target.closest === 'function'
        ? target.closest('.msg-marginalia-toggle')
        : null;
      if (!button) return;
      event.stopPropagation();
      toggle(button);
    });
  }

  return {
    extract,
    strip,
    stripStreaming,
    wrapHtml,
    toggle,
    escapeHtml,
  };
});
