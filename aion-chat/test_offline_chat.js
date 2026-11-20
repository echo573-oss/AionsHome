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
