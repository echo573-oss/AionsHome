const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { installAionTtsAudio } = require('./static/native-tts-audio.js');

const urls = ['/api/tts/audio/m_s0', '/api/tts/audio/m_s1'];

for (const room of [false, true]) {
  test(`${room ? '聊天室' : '私聊'}断网重听不探测服务器，也不预取`, async () => {
    const calls = [];
    const bridge = {
      play() { assert.fail('不应走可联网播放'); },
      prefetch() { assert.fail('不应预取'); },
      offlinePlaylist(id) {
        assert.equal(id, 'm');
        return JSON.stringify(urls);
      },
      playLocal(id, url) { calls.push({id, url}); return true; },
      rememberOfflineVoice() {},
      stop() {},
    };
    const root = {AionTtsAudio: bridge};
    installAionTtsAudio(root);
    const context = vm.createContext({
      window: root,
      document: {querySelector: () => null, querySelectorAll: () => []},
      fetch() { assert.fail('本地命中不能发 HTTP 请求'); },
      crCreateHiddenAudio: () => root.createAionTtsAudio(),
      crAmbientPauseForTts() {},
      crAmbientResumeAfterTts() {},
    });
    const source = fs.readFileSync(path.join(__dirname, 'static', room ? 'chatroom.js' : 'chat.js'), 'utf8');
    const start = source.indexOf(room ? 'let crReplayAudio = ' : 'let replayAudio = ');
    const end = source.indexOf(room ? '\nfunction onTtsToggleChange()' : '\nconst _homePopups', start);
    vm.runInContext(source.slice(start, end), context);
    await (room ? context.crReplayTTS('m') : context.replayTTS('m'));
    assert.deepEqual(calls.map(call => call.url), urls.slice(0, 1));
    root.onAionNativeTtsEvent({playerId: calls[0].id, type: 'ended'});
    assert.deepEqual(calls.map(call => call.url), urls);
    root.onAionNativeTtsEvent({playerId: calls[1].id, type: 'ended'});
    assert.equal(calls.length, 2);
  });
}

test('只登记收到结束信号、且每段都听完的在线朗读', () => {
  const saved = [];
  const root = {AionTtsAudio: {rememberOfflineVoice: (id, json) => saved.push([id, JSON.parse(json)])}};
  installAionTtsAudio(root);
  const {rememberFinished} = root.AionTtsReplayPlaylist;
  const q = {chunks: {0: {url: urls[0]}, 1: {url: urls[1]}}, offlinePlayed: new Set([0])};
  rememberFinished('m', q);
  q.offlineDone = true;
  rememberFinished('m', q);
  assert.deepEqual(saved, []);
  q.offlinePlayed.add(1);
  rememberFinished('m', q);
  assert.deepEqual(saved, [['m', urls]]);
});

test('录音消息听完才登记；外站音频保持原来的播放器', async () => {
  const saved = [];
  const started = [];
  class HtmlAudio {}
  const root = {
    Audio: HtmlAudio,
    location: {href: 'https://home.example/chat', origin: 'https://home.example'},
    AionTtsAudio: {
      play(id, url) { started.push([id, url]); return true; },
      rememberOfflineVoice(id, json) { saved.push([id, JSON.parse(json)]); },
      stop() {},
    },
  };
  installAionTtsAudio(root);
  const path = '/cr-uploads/2026-11-20/123.wav';
  const audio = root.createAionVoiceMessageAudio(path);
  await audio.play();
  assert.deepEqual(started, [[audio.playerId, path]]);
  assert.deepEqual(saved, []);
  root.onAionNativeTtsEvent({playerId: audio.playerId, type: 'ended'});
  assert.deepEqual(saved, [['', [path]]]);
  assert.ok(root.createAionVoiceMessageAudio('https://elsewhere.example' + path) instanceof HtmlAudio);
});

test('在原聊天离线点录音时只能走本机播放器', async () => {
  const local = [];
  const root = {
    location: {href: 'https://home.example/chat', origin: 'https://home.example'},
    AionOfflineChat: {isOffline: () => true},
    AionTtsAudio: {
      play() { assert.fail('离线录音不允许尝试下载'); },
      playLocal(id, path) { local.push(path); return true; },
      rememberOfflineVoice() {},
      stop() {},
    },
  };
  installAionTtsAudio(root);
  await root.createAionVoiceMessageAudio('/uploads/123.wav').play();
  assert.deepEqual(local, ['/uploads/123.wav']);
});

test('手动点播主动语音播完后按真实 *_expressive ID 登记到离线语音库', () => {
  const saved = [];
  const root = {AionTtsAudio: {rememberOfflineVoice: (id, json) => saved.push([id, JSON.parse(json)])}};
  installAionTtsAudio(root);
  const q = {
    chunks: {0: {url: '/api/tts/audio/msg_42_expressive'}},
    offlineDone: true,
    offlinePlayed: new Set([0]),
  };
  root.AionTtsReplayPlaylist.rememberFinished('ev_1700000000_1', q);
  assert.deepEqual(saved, [['msg_42_expressive', ['/api/tts/audio/msg_42_expressive']]]);
});

test('离线渲染主动语音时不插入网络时长探测 audio 标签', () => {
  const window = {AionOfflineChat: {isOffline: () => true}};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, 'static/expressive-voice.js'), 'utf8'), {window});
  const html = window.ExpressiveVoice.render({
    type: 'expressive_voice', status: 'ready', url: '/api/tts/audio/msg_42_expressive', text: '早安',
  });
  assert.equal(html.includes('<audio '), false);
  assert.ok(html.includes('data-voice-url="/api/tts/audio/msg_42_expressive"'));
});
