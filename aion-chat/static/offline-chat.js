(function(root) {
  'use strict';
  const scopePattern = /^(?:private|room):[A-Za-z0-9_-]{1,160}$/;
  const voicePattern = /^\/(?:uploads\/|cr-uploads\/(?:\d{4}-\d{2}-\d{2}\/)?)[A-Za-z0-9_-]{1,100}\.[A-Za-z0-9]{2,8}$/;
  const expressivePattern = /^\/api\/tts\/audio\/[A-Za-z0-9_-]{1,150}_expressive$/;
  const prefetchedVoices = new Set();
  const requests = new Map();
  const reader = root.AionOfflineChatReadV2 || root.AionOfflineChatRead;
  let sequence = 0;
  let offline = false;
  let statusLabel = null;
  const savedStatus = '当前离线，显示这台手机已保存的消息';

  function setOffline() {
    if (offline) return;
    offline = true;
    const doc = root.document;
    doc?.documentElement?.classList.add('aion-chat-offline');
    const messages = doc?.getElementById('messages');
    if (!messages) return;
    const banner = doc.createElement('div');
    banner.className = 'offline-chat-banner';
    banner.setAttribute('role', 'status');
    const label = doc.createElement('span');
    label.textContent = savedStatus;
    statusLabel = label;
    const retry = doc.createElement('button');
    retry.type = 'button';
    retry.textContent = '重新连接';
    retry.onclick = () => root.location.reload();
    banner.append(label, retry);
    messages.before(banner);
  }

  function parseRead(path) {
    const parsed = new URL(path, 'https://local.invalid');
    if (parsed.origin !== 'https://local.invalid') return null;
    if (parsed.pathname === '/api/conversations') return { kind: 'private' };
    if (parsed.pathname === '/api/chatroom/rooms') return { kind: 'room' };
    const match = parsed.pathname.match(/^\/api\/(conversations|chatroom\/rooms)\/([A-Za-z0-9_-]{1,160})\/messages$/);
    if (!match) return null;
    const kind = match[1] === 'conversations' ? 'private' : 'room';
    const query = {
      kind, scope: kind + ':' + match[2], limit: Number(parsed.searchParams.get('limit') || 50),
      before: parsed.searchParams.get('before'), beforeId: parsed.searchParams.get('before_id') || '',
    };
    if (parsed.searchParams.has('after_id') && !parsed.searchParams.has('after')) return null;
    if (parsed.searchParams.has('after')) {
      if (!root.AionOfflineChatReadV2 || query.before !== null) return null;
      query.after = parsed.searchParams.get('after');
      query.afterId = parsed.searchParams.get('after_id') || '';
    }
    return query;
  }

  function readLocal(query) {
    if (!reader) return Promise.reject(new Error('本机聊天不可用'));
    return new Promise((resolve, reject) => {
      const id = String(++sequence);
      const timer = setTimeout(() => { requests.delete(id); reject(new Error('读取本机聊天超时')); }, 3000);
      requests.set(id, ({rows, error}) => {
        clearTimeout(timer);
        if (Array.isArray(rows)) resolve(rows);
        else reject(new Error(error || '这个连接地址没有本机聊天副本'));
      });
      try { reader.postMessage(JSON.stringify({ requestId: id, ...query })); }
      catch (error) { clearTimeout(timer); requests.delete(id); reject(error); }
    });
  }

  if (reader) {
    reader.onmessage = event => {
      try {
        const response = JSON.parse(event.data);
        const callback = requests.get(response.requestId);
        requests.delete(response.requestId);
        callback?.(response);
      } catch (_) {}
    };
    root.addEventListener?.('offline', setOffline);
    root.addEventListener?.('online', () => {
      if (offline && !root.document?.getElementById('input')?.value) root.location.reload();
    });
    if (root.navigator?.onLine === false) setOffline();
  }
  function clean(text) {
    return String(text || '').replace(/<(meta|autonomy_state)>[\s\S]*?(?:<\/\1>|$)/gi, '').trim();
  }
  function post(payload) {
    if (offline) return;
    try { root.AionOfflineChatSink?.postMessage(JSON.stringify(payload)); } catch (_) {}
  }
  function send(scope, title, rows, mode, all, roomType) {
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
        if (voices.length >= 6) continue;
        if (attachment?.type === 'voice' && voicePattern.test(attachment.url)) {
          voices.push(attachment.url);
          if (attachment.transcript) transcripts.push(clean(attachment.transcript));
        } else if (attachment?.type === 'expressive_voice' && attachment.status === 'ready'
            && expressivePattern.test(attachment.url)) {
          voices.push(attachment.url);
          if (attachment.text) transcripts.push(clean(attachment.text));
        }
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
    post({scope, title: String(title || '聊天').slice(0, 120), mode, all: !!all, messages, roomType});
    prefetchRecentVoices(messages);
  }
  function prefetchRecentVoices(messages) {
    if (offline) return;
    const bridge = root.AionTtsAudio;
    if (typeof bridge?.prefetch !== 'function') return;
    let queued = 0;
    for (let i = messages.length - 1; i >= 0 && queued < 6; i--) {
      for (const url of messages[i].voices || []) {
        if (queued >= 6) break;
        if (prefetchedVoices.has(url)) continue;
        prefetchedVoices.add(url);
        try { bridge.prefetch(url); } catch (_) {}
        queued++;
      }
    }
  }
  const api = {
    isOffline: () => offline,
    supported: () => !!reader,
    handles: path => !!reader && !!parseRead(path),
    async read(path, request) {
      const query = parseRead(path);
      if (!reader || !query) return request();
      if (!offline) {
        try {
          const result = await request();
          if (!Array.isArray(result)) throw Object.assign(new Error('聊天返回了非预期内容'), { status: 401 });
          return result;
        } catch (error) {
          // 权限拒绝、会话已不存在等明确响应，不用离线数据掩盖。
          if (error?.status && error.status < 500) throw error;
        }
      }
      setOffline();
      try {
        const rows = await readLocal(query);
        if (statusLabel) statusLabel.textContent = savedStatus;
        return rows;
      } catch (error) {
        if (statusLabel) statusLabel.textContent = '当前离线，暂时读不到本机聊天副本';
        throw error;
      }
    },
    page(scope, title, rows, {older = false, limit = 50, roomType} = {}) {
      send(scope, title, rows, older ? 'older' : 'head', !older && rows?.length < limit, roomType);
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
