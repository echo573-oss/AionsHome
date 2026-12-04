(function (root) {
  const target = '[data-favorite-url]';
  let press, menu, blocked;
  const bubble = event => event.target.closest?.(target);
  const escape = value => String(value).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

  function attributes(url, scope) {
    if (!url || !['private', 'chatroom'].includes(scope)) return '';
    return `data-favorite-scope="${scope}" data-favorite-url="${escape(url)}"`;
  }

  function cancelPress() {
    clearTimeout(press?.timer);
    press = null;
  }

  function close() {
    menu?.remove();
    menu = null;
  }

  function open(voice) {
    if (!voice.isConnected) return;
    const messageId = voice.closest('[data-msg-id]')?.dataset.msgId;
    if (!messageId || messageId.startsWith('temp_')) return;
    close();
    const actions = document.createElement('div');
    actions.className = 'voice-favorite-menu';
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = '收藏语音';
    button.onclick = () => save(button, messageId, voice.dataset);
    actions.append(button);
    document.body.append(actions);
    const rect = voice.getBoundingClientRect();
    actions.style.left = Math.max(8, Math.min(rect.left, root.innerWidth - actions.offsetWidth - 8)) + 'px';
    actions.style.top = (rect.top >= actions.offsetHeight + 12 ? rect.top - actions.offsetHeight - 6 : rect.bottom + 6) + 'px';
    menu = actions;
  }

  async function save(button, messageId, {favoriteScope: scope, favoriteUrl: url}) {
    button.disabled = true;
    try {
      const response = await fetch('/api/voice-favorites', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({scope, message_id: messageId, url}),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '语音收藏失败，请稍后再试');
      const link = document.createElement('a');
      link.href = '/voice-favorites#' + encodeURIComponent(result.id);
      link.textContent = '已收藏 · 听潮间 ↗';
      button.replaceWith(link);
      root.showToast?.('已放进听潮间');
    } catch (error) {
      root.showToast?.(error.message || '语音收藏失败，请稍后再试');
    } finally {
      button.disabled = false;
    }
  }

  document.addEventListener('pointerdown', event => {
    if (menu?.contains(event.target) || !event.isPrimary) return;
    close();
    cancelPress();
    blocked = null;
    const voice = bubble(event);
    if (!voice || event.button !== 0) return;
    const {pointerId, clientX, clientY} = event;
    press = {pointerId, clientX, clientY, timer: setTimeout(() => {
      blocked = voice;
      open(voice);
    }, 500)};
  }, true);
  document.addEventListener('pointermove', event => {
    if (press?.pointerId === event.pointerId && Math.hypot(event.clientX - press.clientX, event.clientY - press.clientY) > 10) cancelPress();
  }, {passive:true});
  for (const type of ['pointerup', 'pointercancel']) {
    document.addEventListener(type, event => {
      if (press?.pointerId === event.pointerId) cancelPress();
    }, true);
  }
  document.addEventListener('contextmenu', event => {
    const voice = bubble(event);
    if (!voice) return;
    event.preventDefault();
    cancelPress();
    blocked = voice;
    open(voice);
  });
  document.addEventListener('click', event => {
    if (!blocked || bubble(event) !== blocked) return;
    blocked = null;
    event.preventDefault();
    event.stopImmediatePropagation();
  }, true);
  document.addEventListener('scroll', () => { cancelPress(); close(); }, true);
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') close();
  });

  root.VoiceFavoriteAction = {attributes};
})(window);
