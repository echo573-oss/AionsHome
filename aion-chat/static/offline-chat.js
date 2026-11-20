(function(root) {
  'use strict';
  const scopePattern = /^(?:private|room):[A-Za-z0-9_-]{1,160}$/;
  const voicePattern = /^\/(?:uploads\/|cr-uploads\/(?:\d{4}-\d{2}-\d{2}\/)?)[A-Za-z0-9_-]{1,100}\.[A-Za-z0-9]{2,8}$/;
  function clean(text) {
    return String(text || '').replace(/<(meta|autonomy_state)>[\s\S]*?(?:<\/\1>|$)/gi, '').trim();
  }
  function post(payload) {
    try { root.AionOfflineChatSink?.postMessage(JSON.stringify(payload)); } catch (_) {}
  }
  function send(scope, title, rows, mode, all) {
    if (!root.AionOfflineChatSink || !scopePattern.test(scope) || !Array.isArray(rows) || rows.length > 100) return;
    const ownerField = scope.startsWith('room:') ? 'room_id' : 'conv_id';
    const owner = scope.slice(scope.indexOf(':') + 1);
    const messages = [];
    for (const row of rows) {
      if (!row || row[ownerField] !== owner || typeof row.id !== 'string' || row.id.startsWith('temp_')
          || !Number.isFinite(row.created_at) || row.created_at < 0) continue;
      const voices = [];
      const transcripts = [];
      for (const attachment of Array.isArray(row.attachments) ? row.attachments : []) {
        if (attachment?.type !== 'voice' || voices.length >= 6 || !voicePattern.test(attachment.url)) continue;
        voices.push(attachment.url);
        if (attachment.transcript) transcripts.push(clean(attachment.transcript));
      }
      const sender = ({user: '我', assistant: '岚', aion: '岚', connor: 'Connor', system: '系统'})[row.sender || row.role] || '消息';
      let text = [clean(row.content), ...transcripts].filter(Boolean).join('\n');
      if (!text && !voices.length && row.attachments?.length) text = '［附件：未保存到离线聊天］';
      if (text.length > 8000) text = text.slice(0, 8000).replace(/[\uD800-\uDBFF]$/, '') + '…（离线副本截断）';
      messages.push({id: row.id, sender, text, time: row.created_at, voices});
    }
    // 若来源包含不完整记录，不把部分结果当成完整会话来清理旧副本。
    if (messages.length !== rows.length && mode === 'head') return;
    if (mode !== 'head' && !messages.length) return;
    post({scope, title: String(title || '聊天').slice(0, 120), mode, all: !!all, messages});
  }
  const api = {
    page(scope, title, rows, {older = false, limit = 50} = {}) {
      send(scope, title, rows, older ? 'older' : 'head', !older && rows?.length < limit);
    },
    live(scope, title, row) { send(scope, title, [row], 'live', false); },
    remove(scope, id) {
      if (!scopePattern.test(scope) || (id != null && typeof id !== 'string')) return;
      post(id == null ? {scope, mode: 'removeChat'} : {scope, id, mode: 'removeMessage'});
    },
  };
  root.AionOfflineChat = api;
  if (typeof module !== 'undefined') module.exports = api;
})(typeof window === 'undefined' ? globalThis : window);
