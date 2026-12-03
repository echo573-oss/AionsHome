(() => {
  const node = (tag, className, text) => {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text) el.textContent = text;
    return el;
  };
  function safeUrl(value) {
    try {
      const url = new URL(value);
      return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password && !url.port &&
        ['xhslink.com', 'xhslink.cn', 'xiaohongshu.com', 'www.xiaohongshu.com'].includes(url.hostname) ? url.href : '';
    } catch { return ''; }
  }
  function photo(data, alt, className) {
    if (typeof data !== 'string' || data.length > 1_100_000 || !/^\/9j\/[A-Za-z0-9+/=]+$/.test(data)) return null;
    const image = node('img', className);
    image.src = `data:image/jpeg;base64,${data}`;
    image.alt = alt;
    image.loading = 'lazy';
    return image;
  }
  function render(item) {
    const href = safeUrl(item.url);
    if (!href) return '';
    const card = node('button', 'xhs-share-card');
    card.type = 'button';
    card.dataset.xhsShare = href;
    const top = node('span', 'xhs-share-top');
    top.append(node('span', 'xhs-share-badge', '小红书'));
    if (Number.isInteger(item.photo_total) && item.photo_total > 0) top.append(node('span', '', `图集 · ${item.photo_total} 张`));
    const middle = node('span', 'xhs-share-middle');
    const cover = photo(item.cover, '笔记封面', 'xhs-share-cover');
    if (cover) middle.append(cover);
    const summary = node('span', 'xhs-share-preview');
    summary.append(node('strong', 'xhs-share-title', item.title || '小红书笔记'));
    if (typeof item.author === 'string' && item.author) {
      summary.append(node('span', 'xhs-share-author', item.author.startsWith('@') ? item.author : `@${item.author}`));
    }
    if (item.description) summary.append(node('span', 'xhs-share-summary', item.description));
    middle.append(summary);
    card.append(top, middle, node('span', 'xhs-share-footer', '查看图文 ›'));
    return card.outerHTML;
  }

  function speakAbout(href, dialog) {
    const input = document.getElementById('input');
    if (!input) return;
    const separator = input.value && !input.value.endsWith('\n') ? '\n' : '';
    input.value += `${separator}接着聊这篇小红书：${href}\n`;
    dialog.close();
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.focus();
  }

  async function open(href) {
    const dialog = node('dialog', 'xhs-share-dialog');
    dialog.setAttribute('aria-label', '小红书图文');
    const head = node('header', 'xhs-share-head');
    const title = node('strong', '', '小红书图文');
    const close = node('button', '', '关闭');
    close.type = 'button';
    close.addEventListener('click', () => dialog.close());
    head.append(title, close);
    const body = node('section', 'xhs-share-detail');
    body.append(node('p', 'xhs-share-status', '正在读取图文…'));
    const footer = node('footer', 'xhs-share-actions');
    const original = node('a', '', '打开原帖');
    original.href = href;
    original.target = '_blank';
    original.rel = 'noopener noreferrer';
    original.addEventListener('click', event => {
      const direct = window.openExternalLink || window.crOpenExternalLink;
      if (typeof direct === 'function') direct(event, href);
    });
    footer.append(original);
    dialog.append(head, body, footer);
    document.body.append(dialog);
    const abort = new AbortController();
    dialog.addEventListener('close', () => { abort.abort(); dialog.remove(); }, { once: true });
    dialog.showModal();
    try {
      const response = await fetch('/api/xhs-lite/shared-note', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url: href }), signal: abort.signal,
      });
      const post = await response.json();
      if (!response.ok || post.status !== 'ok') {
        const message = post.status === 'login_required' ? '请先在小家电脑的专用浏览器登录小红书。'
          : response.status === 403 ? '请从已验证的小家入口查看图文。' : '暂时没能读取这篇笔记。';
        body.replaceChildren(node('p', 'xhs-share-status', message));
        return;
      }
      title.textContent = post.headline || '小红书图文';
      body.replaceChildren();
      if (post.author) body.append(node('p', 'xhs-share-author', post.author.startsWith('@') ? post.author : `@${post.author}`));
      if (post.body) body.append(node('p', 'xhs-share-body', post.body));
      if (post.body_truncated) body.append(node('p', 'xhs-share-status', '正文较长，剩余内容请打开原帖查看。'));
      const gallery = node('div', 'xhs-share-gallery');
      const pages = [];
      for (const item of Array.isArray(post.photos) ? post.photos : []) {
        if (!Number.isInteger(item.page) || item.page < 1) continue;
        const image = photo(item.data, `第 ${item.page} 张`);
        if (!image) continue;
        pages.push(item.page);
        const figure = node('figure');
        figure.append(image, node('figcaption', '', `第 ${item.page} 张`));
        gallery.append(figure);
      }
      const total = Number.isInteger(post.total) && post.total > 0 ? post.total : null;
      if (total || pages.length) {
        const missing = total ? Array.from({ length: Math.min(total, 100) }, (_, i) => i + 1).filter(i => !pages.includes(i)) : [];
        const label = total ? `已读 ${pages.length} / ${total} 张` : `已读 ${pages.length} 张，网页未提供总数`;
        body.append(node('p', 'xhs-share-status', missing.length ? `${label} · 缺第 ${missing.join('、')} 张` : label), gallery);
      } else body.append(node('p', 'xhs-share-status', '未读到配图'));
      const discuss = node('button', '', '接着聊这篇');
      discuss.type = 'button';
      discuss.addEventListener('click', () => speakAbout(href, dialog));
      footer.prepend(discuss);
    } catch (error) {
      if (error.name !== 'AbortError') body.replaceChildren(node('p', 'xhs-share-status', '暂时没能读取这篇笔记。'));
    }
  }

  document.addEventListener('click', event => {
    const href = safeUrl(event.target.closest?.('[data-xhs-share]')?.dataset.xhsShare);
    if (href) void open(href);
  });
  window.XhsShareCard = { render };
})();
