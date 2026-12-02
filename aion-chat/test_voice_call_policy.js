const assert = require('node:assert/strict');
const test = require('node:test');

const policy = require('./static/voice-call-policy.js');

test('short utterances finish after 800ms and longer utterances get 1200ms', () => {
  assert.equal(policy.silenceTimeoutMs(900), 800);
  assert.equal(policy.silenceTimeoutMs(2500), 1200);
});

test('tap-to-interrupt only stops TTS while the active call is speaking', () => {
  let stopped = 0;
  let stoppedMsgId = '';
  const adapter = { interruptTTS(msgId) { stopped += 1; stoppedMsgId = msgId; } };

  assert.equal(policy.requestInterruption({ active: true, speaking: true, adapter, msgId: 'msg_1' }), true);
  assert.equal(stopped, 1);
  assert.equal(stoppedMsgId, 'msg_1');
  assert.equal(policy.requestInterruption({ active: true, speaking: false, adapter }), false);
  assert.equal(stopped, 1);
});

test('dynamic silence timeout extends when speaker pauses mid-utterance', () => {
  assert.equal(policy.dynamicSilenceTimeoutMs({ segmentDurationMs: 900, pauseCount: 0 }), 800);
  assert.equal(policy.dynamicSilenceTimeoutMs({ segmentDurationMs: 900, pauseCount: 1 }), 1025);
  assert.equal(policy.dynamicSilenceTimeoutMs({ segmentDurationMs: 2500, pauseCount: 2 }), 1650);
  assert.equal(policy.dynamicSilenceTimeoutMs({ segmentDurationMs: 2500, pauseCount: 5 }), 1650);
});

test('handsfree auto-interruption requires sustained speech above noise threshold', () => {
  assert.equal(policy.shouldAutoInterrupt({
    active: true, speaking: true, muted: false, mode: 'handsfree',
    energy: 0.05, noiseFloor: 0.01, speechFrames: 6,
  }), true);
  assert.equal(policy.shouldAutoInterrupt({
    active: true, speaking: true, muted: false, mode: 'handsfree',
    energy: 0.02, noiseFloor: 0.01, speechFrames: 6,
  }), false);
  assert.equal(policy.shouldAutoInterrupt({
    active: true, speaking: true, muted: false, mode: 'handsfree',
    energy: 0.05, noiseFloor: 0.01, speechFrames: 5,
  }), false);
  assert.equal(policy.shouldAutoInterrupt({
    active: true, speaking: true, muted: true, mode: 'handsfree',
    energy: 0.05, noiseFloor: 0.01, speechFrames: 6,
  }), false);
  assert.equal(policy.shouldAutoInterrupt({
    active: true, speaking: true, muted: false, mode: 'push',
    energy: 0.05, noiseFloor: 0.01, speechFrames: 6,
  }), false);
});

test('collectUnheardChunkTexts gathers unplayed and queued segments in order without duplicates', () => {
  const chunkQueues = {
    msg_1: {
      nextPlay: 1,
      chunks: {
        0: { url: '/a', text: '已经播过的第一句' },
        1: { url: '/b', text: '正在播的第二句' },
        2: { url: '/c', text: '还没播的第三句' },
      },
    },
    msg_2: {
      nextPlay: 0,
      chunks: {
        0: { url: '/d', text: '还没播的第三句' },
        1: { url: '/e', text: '下一条第一句' },
      },
    },
  };
  assert.deepEqual(
    policy.collectUnheardChunkTexts(chunkQueues, ['msg_1', 'msg_2'], 'msg_1'),
    ['正在播的第二句', '还没播的第三句', '下一条第一句'],
  );
  assert.deepEqual(policy.collectUnheardChunkTexts(null, null), []);
});
