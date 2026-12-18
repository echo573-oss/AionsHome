/* 即兴互动 SVG 小动画卡片：支持独立 .svg 文件附件与内联源码，
   通过 Shadow DOM + 白名单清洗安全渲染，并支持重来、改名、改动画与下载保存。 */
(() => {
  const sources = new Map();
  const svgTextCache = new Map();
  const pending = new Set();

  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));

  const SVG_NS = 'http://www.w3.org/2000/svg';
  const TAGS = new Map((
    'svg g defs symbol use title desc style path rect circle ellipse line polyline polygon text tspan ' +
    'textPath linearGradient radialGradient stop pattern clipPath mask marker filter feBlend feColorMatrix ' +
    'feComponentTransfer feComposite feDropShadow feFlood feFuncA feFuncB feFuncG feFuncR feGaussianBlur feMerge ' +
    'feMergeNode feMorphology feOffset feTurbulence feDisplacementMap animate animateMotion animateTransform set mpath'
  ).split(' ').map(name => [name.toLowerCase(), name]));
  const ANIMATIONS = new Set(['animate', 'animateMotion', 'animateTransform', 'set']);
  const EXTERNAL = /url\((?!\s*['"]?\s*#)|image-set\(|src\(|javascript:|\\/i;
  const SCOPE_ESCAPE = /:host|::slotted|@font-face|@import/i;
  const ART_STYLE =
    ':host>svg{display:block!important;width:100%!important;height:100%!important;position:static!important}' +
    ':host(.paused) *{animation-play-state:paused!important}';

  function cleanCss(css) {
    try {
      const sheet = new CSSStyleSheet();
      sheet.replaceSync(css);
      return [...sheet.cssRules]
        .map(rule => rule.cssText)
        .filter(text => !EXTERNAL.test(text) && !SCOPE_ESCAPE.test(text))
        .join('\n');
    } catch {
      return '';
    }
  }

  function copyAttributes(from, to) {
    for (const { name, value } of from.attributes) {
      const lower = name.toLowerCase();
      if (lower.startsWith('on') || EXTERNAL.test(value)) continue;
      if (lower === 'href' || lower === 'xlink:href') {
        if (value.trim().startsWith('#')) to.setAttribute('href', value.trim());
        continue;
      }
      if (lower.includes(':') || lower.startsWith('xmlns')) continue;
      try { to.setAttribute(name, value); } catch {}
    }
  }

  function cleanChildren(from, to) {
    for (const node of from.childNodes) {
      if (node.nodeType === Node.TEXT_NODE || node.nodeType === Node.CDATA_SECTION_NODE) {
        to.append(node.data);
        continue;
      }
      const name = node.nodeType === Node.ELEMENT_NODE && TAGS.get(node.localName.toLowerCase());
      if (!name) continue;
      if (ANIMATIONS.has(name) && /^(?:on|href|xlink:href|style)$/i.test(node.getAttribute('attributeName') || '')) continue;
      const el = document.createElementNS(SVG_NS, name);
      copyAttributes(node, el);
      if (name === 'style') el.textContent = cleanCss(node.textContent || '');
      else cleanChildren(node, el);
      to.append(el);
    }
  }

  function parseSvgSource(svgText) {
    try {
      const doc = new DOMParser().parseFromString(String(svgText || ''), 'image/svg+xml');
      const src = doc.documentElement;
      if (!src || src.localName.toLowerCase() !== 'svg' || doc.querySelector('parsererror')) {
        return { root: null, ratio: '4 / 3' };
      }
      const root = document.createElementNS(SVG_NS, 'svg');
      copyAttributes(src, root);
      cleanChildren(src, root);
      let ratio = '4 / 3';
      const vb = (root.getAttribute('viewBox') || '').trim().split(/[\s,]+/).map(Number);
      if (vb.length === 4 && vb[2] > 0 && vb[3] > 0) {
        ratio = `${vb[2]} / ${vb[3]}`;
      } else {
        const w = parseFloat(root.getAttribute('width') || '');
        const h = parseFloat(root.getAttribute('height') || '');
        if (w > 0 && h > 0) {
          root.setAttribute('viewBox', `0 0 ${w} ${h}`);
          ratio = `${w} / ${h}`;
        }
      }
      root.removeAttribute('width');
      root.removeAttribute('height');
      return { root, ratio };
    } catch {
      return { root: null, ratio: '4 / 3' };
    }
  }

  async function loadSvgText(item) {
    if (typeof item.html === 'string' && item.html.trim()) return item.html;
    const url = String(item.url || '').trim();
    if (!url) return '';
    if (svgTextCache.has(url)) return svgTextCache.get(url);
    const res = await fetch(url, { credentials: 'same-origin' });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const text = await res.text();
    svgTextCache.set(url, text);
    return text;
  }

  function render(attachments) {
    const items = (Array.isArray(attachments) ? attachments : []).filter(
      a => a && a.type === 'web_card' && a.format === 'svg' && /^[a-f0-9]{32}$/.test(String(a.id || ''))
    );
    if (!items.length) return '';
    return items.map(item => {
      const known = sources.get(item.id);
      if (!known || (Number(known.revision) || 1) <= (Number(item.revision) || 1)) {
        sources.set(item.id, item);
      }
      const current = sources.get(item.id);
      const title = escapeHtml(current.title || '小动画');
      const dlUrl = current.url ? escapeHtml(current.url) : '';
      const dlName = escapeHtml(`${(current.title || '小动画').replace(/[\\/:*?"<>|]/g, '_')}.svg`);
      const downloadBtn = dlUrl
        ? `<a class="web-card-download" href="${dlUrl}" download="${dlName}" title="保存独立 SVG 动画">↓</a>`
        : '';
      return (
        `<chat-web-card class="chat-web-card svg-card" data-web-card="${item.id}" data-web-rev="${Number(current.revision) || 1}">` +
        `<header>` +
        `<button type="button" class="web-card-title" data-web-action="rename" title="改标题" aria-label="改标题：${title}"><strong>${title}</strong> ✎</button>` +
        `<button type="button" data-web-action="replay" title="重播动画">重来</button>` +
        `<button type="button" data-web-action="edit" title="让 AI 修改动画">改动画</button>` +
        `${downloadBtn}` +
        `</header>` +
        `<div class="web-card-art" style="aspect-ratio:4 / 3"></div>` +
        `<small role="status" aria-live="polite"></small>` +
        `</chat-web-card>`
      );
    }).join('');
  }

  function detectScopeAndMsgId(el) {
    const row = el.closest('[data-msg-id], [data-id], .msg-row, .cr-msg');
    const msgId =
      row?.dataset?.msgId ||
      row?.dataset?.id ||
      row?.id?.replace(/^(?:msg-|cr-msg-)/, '') ||
      '';
    const isChatroom = location.pathname.includes('chatroom') || Boolean(document.getElementById('crMessages'));
    return { scope: isChatroom ? 'chatroom' : 'private', msgId };
  }

  async function askInput(title, placeholder, defaultValue = '') {
    if (typeof window.aionPrompt === 'function') {
      return await window.aionPrompt({ title, placeholder, defaultValue });
    }
    // 兜底轻量自定义弹窗，避免使用原生 prompt
    return await new Promise(resolve => {
      const dialog = document.createElement('dialog');
      dialog.style.cssText = 'border:1px solid rgba(128,128,128,.25);border-radius:14px;padding:16px;max-width:340px;width:90vw;background:var(--card-bg,#fff);color:var(--text,#222);';
      dialog.innerHTML =
        `<form method="dialog" style="display:flex;flex-direction:column;gap:10px">` +
        `<strong style="font-size:15px">${escapeHtml(title)}</strong>` +
        `<input type="text" style="padding:8px 10px;border-radius:8px;border:1px solid rgba(128,128,128,.35);font:inherit;background:transparent;color:inherit" placeholder="${escapeHtml(placeholder)}" value="${escapeHtml(defaultValue)}" />` +
        `<div style="display:flex;justify-content:flex-end;gap:8px">` +
        `<button type="button" value="cancel" style="padding:6px 12px;border-radius:8px;border:0;background:rgba(128,128,128,.15);color:inherit;cursor:pointer">取消</button>` +
        `<button type="submit" value="ok" style="padding:6px 14px;border-radius:8px;border:0;background:#695077;color:#fff;cursor:pointer">确定</button>` +
        `</div></form>`;
      const input = dialog.querySelector('input');
      dialog.querySelector('button[value="cancel"]').onclick = () => { dialog.close('cancel'); };
      dialog.onclose = () => {
        const val = dialog.returnValue === 'ok' ? input.value : null;
        dialog.remove();
        resolve(val);
      };
      document.body.appendChild(dialog);
      dialog.showModal();
      input.focus();
      input.select();
    });
  }

  const pauseObserver = typeof IntersectionObserver === 'function'
    ? new IntersectionObserver(entries => {
        for (const entry of entries) {
          const host = entry.target;
          host.classList.toggle('paused', !entry.isIntersecting);
          const svg = host.shadowRoot?.querySelector('svg');
          if (svg && typeof svg.pauseAnimations === 'function') {
            try {
              if (entry.isIntersecting) svg.unpauseAnimations();
              else svg.pauseAnimations();
            } catch {}
          }
        }
      }, { threshold: 0.05 })
    : null;

  class ChatWebCardElement extends HTMLElement {
    connectedCallback() {
      this._renderArt();
      if (!this._boundClick) {
        this._boundClick = true;
        this.addEventListener('click', e => this._onClick(e));
      }
    }

    disconnectedCallback() {
      const stage = this.querySelector('.web-card-art');
      if (stage && pauseObserver) pauseObserver.unobserve(stage);
    }

    async _renderArt() {
      const id = this.dataset.webCard;
      const item = sources.get(id);
      const stage = this.querySelector('.web-card-art');
      const status = this.querySelector('small[role="status"]');
      if (!item || !stage) return;
      try {
        const svgText = await loadSvgText(item);
        const { root, ratio } = parseSvgSource(svgText);
        if (!root) {
          if (status) status.textContent = '这段动画没法显示，可以点「改动画」重画。';
          return;
        }
        stage.style.aspectRatio = ratio;
        const shadow = stage.shadowRoot || stage.attachShadow({ mode: 'open' });
        shadow.innerHTML = '';
        const style = document.createElement('style');
        style.textContent = ART_STYLE;
        shadow.append(style, root);
        if (status) status.textContent = '';
        if (pauseObserver) pauseObserver.observe(stage);
      } catch {
        if (status) status.textContent = '小动画加载失败，可稍后重试。';
      }
    }

    async _onClick(event) {
      const btn = event.target.closest('button[data-web-action]');
      if (!btn) return;
      const action = btn.dataset.webAction;
      const id = this.dataset.webCard;
      const item = sources.get(id);
      const status = this.querySelector('small[role="status"]');
      if (!item) return;

      if (action === 'replay') {
        await this._renderArt();
        return;
      }

      if (pending.has(id)) return;
      const { scope, msgId } = detectScopeAndMsgId(this);
      if (!msgId) {
        if (status) status.textContent = '无法定位所属消息，请刷新后重试。';
        return;
      }

      let body = null;
      if (action === 'rename') {
        const nextTitle = await askInput('修改小动画标题', '输入新标题', item.title || '小动画');
        if (!nextTitle || !nextTitle.trim() || nextTitle.trim() === item.title) return;
        body = { revision: Number(item.revision) || 1, title: nextTitle.trim() };
      } else if (action === 'edit') {
        const instruction = await askInput('修改这个小动画', '例如：把灯光改成暖黄色，再加一只打盹的小猫');
        if (!instruction || !instruction.trim()) return;
        body = { revision: Number(item.revision) || 1, instruction: instruction.trim() };
      } else {
        return;
      }

      pending.add(id);
      if (status) status.textContent = action === 'rename' ? '正在更新标题…' : '正在重画小动画…';
      try {
        const res = await fetch(`/api/web-cards/${scope}/${encodeURIComponent(msgId)}/${encodeURIComponent(id)}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.card) {
          if (status) status.textContent = data.detail || '更新失败，请稍后再试。';
          return;
        }
        sources.set(id, data.card);
        const titleEl = this.querySelector('.web-card-title strong');
        if (titleEl) titleEl.textContent = data.card.title || '小动画';
        const dlEl = this.querySelector('a.web-card-download');
        if (dlEl && data.card.url) {
          dlEl.href = data.card.url;
          dlEl.download = `${(data.card.title || '小动画').replace(/[\\/:*?"<>|]/g, '_')}.svg`;
        }
        this.dataset.webRev = String(data.card.revision || 1);
        await this._renderArt();
      } catch {
        if (status) status.textContent = '网络异常，更新失败。';
      } finally {
        pending.delete(id);
      }
    }
  }

  if (typeof customElements !== 'undefined' && !customElements.get('chat-web-card')) {
    customElements.define('chat-web-card', ChatWebCardElement);
  }

  window.ChatWebCards = {
    render,
    parseSvgSource,
  };
})();
