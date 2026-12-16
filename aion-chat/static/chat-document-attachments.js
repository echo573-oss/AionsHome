// 通用聊天文档附件共享组件（私聊与聊天室共用，第一版支持 .md / .txt）
(function (root) {
  'use strict';

  const DOC_EXT_RE = /\.(md|txt)(?:[?#].*)?$/i;

  function escapeHtml(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function isDocumentFile(file) {
    if (!file) return false;
    const name = String(file.name || '').trim();
    if (DOC_EXT_RE.test(name)) return true;
    const mime = String(file.type || '').split(';')[0].trim().toLowerCase();
    return mime === 'text/markdown' || mime === 'text/x-markdown' || (mime === 'text/plain' && !/\.[a-z0-9]+$/i.test(name));
  }

  function isDocumentItem(item) {
    if (!item) return false;
    if (typeof item === 'string') return DOC_EXT_RE.test(item);
    if (typeof item === 'object') {
      if (String(item.type || '').toLowerCase() === 'document') return true;
      const name = String(item.name || '');
      const url = String(item.url || '');
      if (DOC_EXT_RE.test(name) || DOC_EXT_RE.test(url)) return true;
      const mime = String(item.type || item.mime || '').split(';')[0].trim().toLowerCase();
      return mime === 'text/markdown' || mime === 'text/x-markdown';
    }
    return false;
  }

  function formatSize(bytes) {
    const size = Math.max(0, Number(bytes) || 0);
    if (size < 1024) return `${size} B`;
    if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
    return `${(size / (1024 * 1024)).toFixed(2)} MB`;
  }

  function inferFormat(item) {
    if (item && typeof item === 'object' && item.format) {
      return String(item.format).toUpperCase();
    }
    const target = typeof item === 'string' ? item : String(item?.name || item?.url || '');
    const m = target.match(/\.(md|txt)(?:[?#].*)?$/i);
    return m ? m[1].toUpperCase() : 'DOC';
  }

  function inferName(item) {
    if (item && typeof item === 'object' && item.name) {
      return String(item.name);
    }
    const url = typeof item === 'string' ? item : String(item?.url || '');
    const clean = url.split('?')[0];
    const seg = clean.split('/').pop();
    return seg || '文档附件';
  }

  function serializePending(pendingAttachments) {
    return (pendingAttachments || []).map((a) => {
      if (isDocumentItem(a)) {
        return {
          type: 'document',
          doc_id: a.doc_id || '',
          url: a.url || '',
          name: inferName(a),
          ext: a.ext || `.${inferFormat(a).toLowerCase()}`,
          format: (a.format || inferFormat(a).toLowerCase()),
          mime: a.mime || (inferFormat(a) === 'MD' ? 'text/markdown' : 'text/plain'),
          size_bytes: Number(a.size_bytes || a.size || 0),
          char_count: Number(a.char_count || 0),
          line_count: Number(a.line_count || 0),
        };
      }
      return a.url;
    });
  }

  function renderPendingCard(item, index, removeFnName) {
    const fmt = escapeHtml(inferFormat(item));
    const name = escapeHtml(inferName(item));
    const sizeText = item.uploading
      ? escapeHtml(item.status || '上传中…')
      : escapeHtml(`${fmt} · ${formatSize(item.size_bytes || item.size || 0)}`);
    return (
      `<div class="preview-item doc-preview-item" data-doc-preview="1">` +
      `<span class="doc-preview-badge">${fmt}</span>` +
      `<div class="doc-preview-meta">` +
      `<span class="doc-preview-name" title="${name}">${name}</span>` +
      `<span class="doc-preview-sub">${sizeText}</span>` +
      `</div>` +
      `<button type="button" class="preview-remove" aria-label="移除文档" onclick="${removeFnName}(${index})">✕</button>` +
      `</div>`
    );
  }

  function renderMessageCard(item) {
    const url = typeof item === 'string' ? item : String(item?.url || '');
    const name = inferName(item);
    const fmt = inferFormat(item);
    const parts = [fmt];
    const sizeBytes = typeof item === 'object' ? Number(item.size_bytes || 0) : 0;
    const lineCount = typeof item === 'object' ? Number(item.line_count || 0) : 0;
    if (sizeBytes > 0) parts.push(formatSize(sizeBytes));
    if (lineCount > 0) parts.push(`${lineCount} 行`);
    const sub = parts.join(' · ');
    return (
      `<button type="button" class="chat-doc-card" ` +
      `data-doc-url="${escapeHtml(url)}" data-doc-name="${escapeHtml(name)}" ` +
      `onclick="window.ChatDocumentAttachments && window.ChatDocumentAttachments.openFromCard(this)">` +
      `<span class="doc-card-badge">${escapeHtml(fmt)}</span>` +
      `<span class="doc-card-body">` +
      `<span class="doc-card-name" title="${escapeHtml(name)}">${escapeHtml(name)}</span>` +
      `<span class="doc-card-sub">${escapeHtml(sub)}</span>` +
      `</span>` +
      `<span class="doc-card-chevron" aria-hidden="true">›</span>` +
      `</button>`
    );
  }

  let _activeOverlay = null;
  let _escHandler = null;

  function closeViewer() {
    if (_activeOverlay && _activeOverlay.parentNode) {
      _activeOverlay.parentNode.removeChild(_activeOverlay);
    }
    _activeOverlay = null;
    if (_escHandler && typeof document !== 'undefined') {
      document.removeEventListener('keydown', _escHandler);
      _escHandler = null;
    }
  }

  async function openViewer(url, name) {
    if (typeof document === 'undefined' || !url) return;
    closeViewer();

    const safeName = name || inferName(url);
    const overlay = document.createElement('div');
    overlay.className = 'doc-viewer-overlay';
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-modal', 'true');
    overlay.innerHTML =
      `<div class="doc-viewer-dialog">` +
      `<div class="doc-viewer-header">` +
      `<div class="doc-viewer-title-wrap">` +
      `<h3 class="doc-viewer-title">${escapeHtml(safeName)}</h3>` +
      `<div class="doc-viewer-meta" data-doc-viewer-meta>正在加载原文…</div>` +
      `</div>` +
      `<div class="doc-viewer-actions">` +
      `<a class="doc-viewer-download" href="${escapeHtml(url)}" download="${escapeHtml(safeName)}">下载</a>` +
      `<button type="button" class="doc-viewer-close" aria-label="关闭">×</button>` +
      `</div>` +
      `</div>` +
      `<div class="doc-viewer-body"><div class="doc-viewer-status">正在读取文档原文…</div></div>` +
      `</div>`;

    overlay.addEventListener('click', (e) => {
      if (e.target === overlay) closeViewer();
    });
    const closeBtn = overlay.querySelector('.doc-viewer-close');
    if (closeBtn) closeBtn.addEventListener('click', closeViewer);

    _escHandler = (e) => {
      if (e.key === 'Escape') closeViewer();
    };
    document.addEventListener('keydown', _escHandler);
    document.body.appendChild(overlay);
    _activeOverlay = overlay;

    const metaEl = overlay.querySelector('[data-doc-viewer-meta]');
    const bodyEl = overlay.querySelector('.doc-viewer-body');
    try {
      const apiUrl = `/api/documents/content?url=${encodeURIComponent(url)}&name=${encodeURIComponent(safeName)}`;
      const resp = await fetch(apiUrl);
      if (!resp.ok) throw new Error(`读取失败（HTTP ${resp.status}）`);
      const data = await resp.json();
      if (_activeOverlay !== overlay) return;
      const fmt = String(data.format || inferFormat(safeName)).toUpperCase();
      const metaParts = [fmt];
      if (data.size_bytes) metaParts.push(formatSize(data.size_bytes));
      if (data.line_count != null) metaParts.push(`${data.line_count} 行`);
      if (data.char_count != null) metaParts.push(`${data.char_count} 字`);
      if (metaEl) metaEl.textContent = metaParts.join(' · ');
      if (bodyEl) {
        const pre = document.createElement('pre');
        pre.className = 'doc-viewer-pre';
        pre.textContent = data.content || '';
        bodyEl.innerHTML = '';
        bodyEl.appendChild(pre);
      }
    } catch (err) {
      if (_activeOverlay !== overlay) return;
      if (metaEl) metaEl.textContent = '无法预览原文，可点击右侧下载';
      if (bodyEl) {
        bodyEl.innerHTML = `<div class="doc-viewer-status">${escapeHtml(err.message || '读取失败')}</div>`;
      }
    }
  }

  function openFromCard(btn) {
    if (!btn) return;
    openViewer(btn.getAttribute('data-doc-url') || '', btn.getAttribute('data-doc-name') || '');
  }

  function bindDropZone(targetEl, onFiles) {
    if (!targetEl || typeof onFiles !== 'function' || targetEl.dataset.docDropBound === '1') return;
    targetEl.dataset.docDropBound = '1';
    let dragDepth = 0;

    function hasFiles(e) {
      const types = e.dataTransfer && e.dataTransfer.types;
      return Boolean(types && Array.from(types).includes('Files'));
    }

    targetEl.addEventListener('dragenter', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      dragDepth += 1;
      targetEl.classList.add('chat-doc-drop-active');
    });

    targetEl.addEventListener('dragover', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
    });

    targetEl.addEventListener('dragleave', (e) => {
      if (!hasFiles(e)) return;
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) targetEl.classList.remove('chat-doc-drop-active');
    });

    targetEl.addEventListener('drop', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      dragDepth = 0;
      targetEl.classList.remove('chat-doc-drop-active');
      const files = Array.from(e.dataTransfer.files || []);
      if (files.length) onFiles(files);
    });
  }

  const api = {
    isDocumentFile,
    isDocumentItem,
    formatSize,
    serializePending,
    renderPendingCard,
    renderMessageCard,
    openViewer,
    openFromCard,
    closeViewer,
    bindDropZone,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.ChatDocumentAttachments = api;
  }
})(typeof window !== 'undefined' ? window : globalThis);
