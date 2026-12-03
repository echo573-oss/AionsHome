(function (root) {
  const escape = value => String(value).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

  function render(url, scope) {
    if (!url || !['private', 'chatroom'].includes(scope)) return '';
    return `<button type="button" class="voice-favorite-action" data-favorite-scope="${scope}" data-favorite-url="${escape(url)}" onclick="event.stopPropagation();VoiceFavoriteAction.save(this)">收藏语音</button>`;
  }

  async function save(button) {
    const messageId = button.closest('[data-msg-id]')?.dataset.msgId;
    if (!messageId || messageId.startsWith('temp_')) {
      root.showToast?.('请等这条消息发出后再收藏');
      return;
    }
    const {favoriteScope: scope, favoriteUrl: url} = button.dataset;
    button.disabled = true;
    try {
      const response = await fetch('/api/voice-favorites', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({scope, message_id: messageId, url}),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '语音收藏失败，请稍后再试');
      const link = document.createElement('a');
      link.className = button.className;
      link.href = '/voice-favorites#' + encodeURIComponent(result.id);
      link.textContent = '已收藏 · 听潮间 ↗';
      link.onclick = event => event.stopPropagation();
      button.replaceWith(link);
      root.showToast?.('已放进听潮间');
    } catch (error) {
      root.showToast?.(error.message || '语音收藏失败，请稍后再试');
    } finally {
      button.disabled = false;
    }
  }
  root.VoiceFavoriteAction = {render, save};
})(window);
