const assert = require('node:assert/strict');
const test = require('node:test');

const vad = require('./static/voice-call-vad.js');

test('downsampleTo16k preserves 16kHz audio and linearly resamples 48kHz to 16kHz', () => {
  const input16 = new Float32Array([0.1, -0.2, 0.3, -0.4]);
  const out16 = vad.downsampleTo16k(input16, 16000);
  assert.equal(out16.length, 4);
  assert.notEqual(out16, input16);
  assert.ok(Math.abs(out16[2] - 0.3) < 1e-6);

  const input48 = new Float32Array(480);
  for (let i = 0; i < input48.length; i++) {
    input48[i] = i / 480;
  }
  const out48 = vad.downsampleTo16k(input48, 48000);
  assert.equal(out48.length, 160);
  assert.ok(Math.abs(out48[0] - 0) < 1e-6);
  assert.ok(Math.abs(out48[80] - 0.5) < 1e-2);
});

test('createFrameChunker slices arbitrary audio blocks into exact 512-sample frames and resets cleanly', () => {
  const chunker = vad.createFrameChunker(512);
  const block1 = new Float32Array(682).fill(0.25);
  const block2 = new Float32Array(400).fill(0.5);

  const frames1 = chunker.push(block1);
  assert.equal(frames1.length, 1);
  assert.equal(frames1[0].length, 512);

  // 残余 170 + 新到 400 = 570 -> 再切出 1 帧，留 58 个样本
  const frames2 = chunker.push(block2);
  assert.equal(frames2.length, 1);
  assert.equal(frames2[0].length, 512);
  assert.ok(Math.abs(frames2[0][0] - 0.25) < 1e-6);
  assert.ok(Math.abs(frames2[0][170] - 0.5) < 1e-6);

  chunker.reset();
  assert.equal(chunker.push(new Float32Array(500)).length, 0);
});

test('createHysteresisGate filters transient noise, keeps pre-speech buffer, and drops too-short clips', () => {
  const gate = vad.createHysteresisGate({
    startProb: 0.55,
    continueProb: 0.35,
    minStartFrames: 3,
    preSpeechMaxFrames: 5,
    minVoicedFrames: 5,
  });

  // 1-2 帧突发高概率杂音不应触发开始
  assert.equal(gate.process(0.8, new Float32Array(512).fill(1)).event, 'idle');
  assert.equal(gate.process(0.75, new Float32Array(512).fill(2)).event, 'idle');
  assert.equal(gate.process(0.1, new Float32Array(512).fill(3)).event, 'idle');

  // 连续 3 帧 >= 0.55 才触发 start，且携带前导缓冲
  assert.equal(gate.process(0.6, new Float32Array(512).fill(4)).event, 'idle');
  assert.equal(gate.process(0.65, new Float32Array(512).fill(5)).event, 'idle');
  const start = gate.process(0.7, new Float32Array(512).fill(6));
  assert.equal(start.event, 'start');
  assert.equal(start.preFrames.length, 5);
  assert.equal(start.preFrames[0][0], 2);
  assert.equal(start.preFrames[4][0], 6);

  // 录音中 0.40 >= 0.35 仍算说话中，0.20 算静音
  assert.equal(gate.process(0.4, new Float32Array(512)).event, 'speech');
  assert.equal(gate.process(0.2, new Float32Array(512)).event, 'silence');

  // 已达到 4 帧有效人声 (< 5) 时 finish 应判定为不够长
  const shortSummary = gate.finish();
  assert.equal(shortSummary.hasEnoughSpeech, false);
  assert.equal(shortSummary.voicedFrames, 4);
  assert.equal(gate.isActive(), false);

  // 强制激活后至少有 5 帧有效人声
  gate.forceActive(5);
  assert.equal(gate.isActive(), true);
  assert.equal(gate.finish().hasEnoughSpeech, true);
});
