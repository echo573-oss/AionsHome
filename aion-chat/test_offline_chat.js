const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function setup() {
  const saved = [];
  const window = {AionOfflineChatSink: {postMessage: data => saved.push(JSON.parse(data))}};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, 'static/offline-chat.js'), 'utf8'), {window});
  return [window.AionOfflineChat, saved];
}

test('保存正文及本地录音引用，不保存内部注释和其他附件', () => {
  const [archive, saved] = setup();
  archive.page('private:abc', '家', [{
    id: 'msg-a', conv_id: 'abc', role: 'assistant', created_at: 100,
    content: '<meta>内部信息</meta>你好<autonomy_state>内部状态</autonomy_state>',
    attachments: [
      {type: 'voice', url: '/uploads/123.wav', transcript: '语音转写'},
      {type: 'voice', url: 'https://example.test/uploads/124.wav'},
      {type: 'image', url: '/uploads/private.png'},
    ],
  }]);
  assert.deepEqual(saved, [{
    scope: 'private:abc', title: '家', mode: 'head', all: true,
    messages: [{id: 'msg-a', sender: '岚', text: '你好\n语音转写', time: 100, voices: ['/uploads/123.wav']}],
  }]);
});

test('旧消息页不清除已有副本，错会话或临时消息不当成权威快照', () => {
  const [archive, saved] = setup();
  const record = {id: 'm', room_id: 'a', sender: 'connor', content: '文字', created_at: 100};
  archive.page('room:a', '房间', [{...record, room_id: 'b'}]);
  archive.page('room:a', '房间', [{...record, id: 'temp_user'}]);
  assert.equal(saved.length, 0);
  archive.page('room:a', '房间', [record], {older: true});
  archive.page('room:a', '房间', [record], {limit: 1});
  archive.live('room:a', '房间', {...record, content: '编辑后'});
  archive.remove('room:a', 'm');
  archive.remove('room:a');
  assert.deepEqual(saved.map(x => [x.mode, x.all]), [
    ['older', false], ['head', false], ['live', false], ['removeMessage', undefined], ['removeChat', undefined],
  ]);
  assert.equal(saved[2].messages[0].text, '编辑后');
});

function setupRead({ online = true, v2 = false, fail = false } = {}) {
  const reads = [], saves = [];
  const bridge = {
    postMessage(data) {
      const query = JSON.parse(data);
      reads.push(query);
      const response = fail ? {error: '暂时读不到本机聊天副本'} : {rows: [{id: 'saved'}]};
      queueMicrotask(() => bridge.onmessage({data: JSON.stringify({requestId: query.requestId, ...response})}));
    },
  };
  const window = {
    navigator: {onLine: online}, [v2 ? 'AionOfflineChatReadV2' : 'AionOfflineChatRead']: bridge,
    AionOfflineChatSink: {postMessage: data => saves.push(JSON.parse(data))},
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, 'static/offline-chat.js'), 'utf8'),
    {window, URL, setTimeout, clearTimeout});
  return {archive: window.AionOfflineChat, reads, saves};
}

test('原聊天读不到网络才读本机，离线副本不会回写成权威快照', async () => {
  const {archive, reads, saves} = setupRead();
  assert.deepEqual(await archive.read('/api/conversations', async () => [{id: 'net'}]), [{id: 'net'}]);
  assert.equal(reads.length, 0);
  const local = await archive.read('/api/conversations', async () => { throw new TypeError('断网'); });
  assert.equal(local.length, 1);
  assert.equal(local[0].id, 'saved');
  assert.ok(archive.isOffline());
  await archive.read('/api/conversations/m/messages?limit=50&before=123&before_id=aa', () => assert.fail('不能联网'));
  assert.deepEqual(reads.map(({requestId, ...query}) => query), [
    {kind: 'private'}, {kind: 'private', scope: 'private:m', limit: 50, before: '123', beforeId: 'aa'},
  ]);
  archive.page('private:m', '标题', []);
  assert.deepEqual(saves, []);
});

test('仅新版本本机桥接收向后翻页，不把旧版返回的最新一页当成后续消息', async () => {
  const path = '/api/chatroom/rooms/room0/messages?limit=50&after=123&after_id=m1';
  assert.equal(setupRead({online: false}).archive.handles(path), false);
  const {archive, reads} = setupRead({online: false, v2: true});
  assert.ok(archive.handles(path));
  await archive.read(path, () => assert.fail('不能联网'));
  assert.equal(reads[0].after, '123');
  assert.equal(reads[0].afterId, 'm1');
});

test('本机副本读取失败不会让聊天继续看起来像在线', async () => {
  const {archive} = setupRead({fail: true});
  await assert.rejects(archive.read('/api/conversations', () => { throw new TypeError('断网'); }), /读不到本机/);
  assert.ok(archive.isOffline());
});

test('手机私聊不必等世界书请求，就能打开本机会话', async () => {
  const source = fs.readFileSync(path.join(__dirname, 'static/chat.js'), 'utf8');
  const start = source.indexOf('async function init() {');
  const body = source.slice(start, source.indexOf('  // 恢复温度设置', start));
  let opened;
  const context = {
    window: {AionOfflineChat: {supported: () => true, isOffline: () => true}},
    api: async (_method, p) => p === '/api/worldbook' ? new Promise(() => {}) : p === '/api/conversations' ? [{id: 'saved'}] : [],
    $: () => ({}), localStorage: {getItem: () => null}, currentConvId: null, conversations: [],
    loadProactiveCompanionshipStatus() {}, renderModelSelect() {}, consumeLaunchQueryParams: () => ({}),
    selectConv: async id => { opened = id; }, console,
  };
  vm.runInNewContext(body + '}', context);
  const pending = context.init();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(opened, 'saved');
  await pending;
});

test('手机客户端聊天室不必等设置请求，就能显示本机会话列表', async () => {
  const source = fs.readFileSync(path.join(__dirname, 'static/chatroom.js'), 'utf8');
  const start = source.indexOf('(async function init() {');
  const body = source.slice(start, source.indexOf('function consumeLaunchQueryParams', start));
  let shown;
  const context = {
    window: {AionOfflineChat: {supported: () => true}}, rooms: [],
    api: async p => p === '/config' ? new Promise(() => {}) : [{id: 'saved'}],
    crAmbientRefreshListenerState: async () => {}, crAmbientSyncRunning() {},
    fetchCurrentModel: async () => {}, crLoadProactiveCompanionshipStatus: async () => {},
    renderRoomList() { shown = context.rooms[0]?.id; },
  };
  vm.runInNewContext(body + '})();', context);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(shown, 'saved');
});

test('已断网时从原聊天室分页，鉴权失败时不暴露本机数据', async () => {
  const cold = setupRead({online: false});
  await cold.archive.read('/api/chatroom/rooms/room0/messages?limit=100', () => assert.fail('不能联网'));
  assert.equal(cold.reads[0].scope, 'room:room0');
  assert.equal(cold.reads[0].limit, 100);
  const locked = setupRead();
  await assert.rejects(locked.archive.read('/api/conversations', () => {
    throw Object.assign(new Error('拒绝'), {status: 403});
  }), /拒绝/);
  await assert.rejects(locked.archive.read('/api/conversations', async () => ({detail: '<html>登录</html>'})), /非预期/);
  assert.equal(locked.reads.length, 0);
});

test('保存就绪的主动语音并在联网加载时预缓存最近语音', () => {
  const saved = [];
  const prefetched = [];
  const window = {
    AionOfflineChatSink: {postMessage: data => saved.push(JSON.parse(data))},
    AionTtsAudio: {prefetch: url => prefetched.push(url)},
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, 'static/offline-chat.js'), 'utf8'), {window});
  window.AionOfflineChat.page('private:abc', '家', [{
    id: 'msg-ev', conv_id: 'abc', role: 'assistant', created_at: 200,
    content: '文字正文',
    attachments: [
      {type: 'expressive_voice', status: 'ready', url: '/api/tts/audio/msg-ev_expressive', text: '语音台词'},
      {type: 'expressive_voice', status: 'pending', url: '/api/tts/audio/msg-wait_expressive', text: '未完成'},
      {type: 'voice', url: '/uploads/999.wav'},
    ],
  }]);
  assert.deepEqual(saved[0].messages[0].voices, ['/api/tts/audio/msg-ev_expressive', '/uploads/999.wav']);
  assert.equal(saved[0].messages[0].text, '文字正文\n语音台词');
  assert.deepEqual(prefetched, ['/api/tts/audio/msg-ev_expressive', '/uploads/999.wav']);
});
