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

function setupRead({ online = true } = {}) {
  const reads = [], saves = [];
  const bridge = {
    postMessage(data) {
      const query = JSON.parse(data);
      reads.push(query);
      queueMicrotask(() => bridge.onmessage({data: JSON.stringify({requestId: query.requestId, rows: [{id: 'saved'}]})}));
    },
  };
  const window = {
    navigator: {onLine: online}, AionOfflineChatRead: bridge,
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
