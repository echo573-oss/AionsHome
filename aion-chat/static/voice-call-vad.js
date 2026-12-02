/* 浏览器端 Silero VAD v5 人声检测与重采样/滞回状态机 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.VoiceCallVad = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const TARGET_SAMPLE_RATE = 16000;
  const VAD_FRAME_SAMPLES = 512;
  const CONTEXT_SAMPLES = 64;
  const STATE_SIZE = 2 * 1 * 128;
  const MAX_QUEUE_FRAMES = 12;

  function downsampleTo16k(input, inputSampleRate) {
    if (!input || !input.length) return new Float32Array(0);
    const rate = Number(inputSampleRate || 0);
    if (!rate || rate === TARGET_SAMPLE_RATE) {
      return new Float32Array(input);
    }
    const outLen = Math.max(1, Math.round((input.length * TARGET_SAMPLE_RATE) / rate));
    const output = new Float32Array(outLen);
    const ratio = rate / TARGET_SAMPLE_RATE;
    const lastIdx = input.length - 1;
    for (let i = 0; i < outLen; i++) {
      const pos = i * ratio;
      const idx = Math.floor(pos);
      const nextIdx = idx < lastIdx ? idx + 1 : lastIdx;
      const frac = pos - idx;
      output[i] = input[idx] + (input[nextIdx] - input[idx]) * frac;
    }
    return output;
  }

  function createFrameChunker(frameSize = VAD_FRAME_SAMPLES) {
    const size = Math.max(1, Math.floor(Number(frameSize) || VAD_FRAME_SAMPLES));
    let pending = new Float32Array(0);

    return {
      push(samples) {
        if (!samples || !samples.length) return [];
        const total = pending.length + samples.length;
        const merged = new Float32Array(total);
        if (pending.length) merged.set(pending, 0);
        merged.set(samples, pending.length);

        const frames = [];
        let offset = 0;
        while (offset + size <= total) {
          frames.push(merged.slice(offset, offset + size));
          offset += size;
        }
        pending = offset < total ? merged.slice(offset) : new Float32Array(0);
        return frames;
      },
      reset() {
        pending = new Float32Array(0);
      },
    };
  }

  function createHysteresisGate({
    startProb = 0.55,
    continueProb = 0.35,
    minStartFrames = 3,
    preSpeechMaxFrames = 10,
    minVoicedFrames = 5,
  } = {}) {
    let active = false;
    let startStreak = 0;
    let voicedFrames = 0;
    let preRing = [];

    function reset() {
      active = false;
      startStreak = 0;
      voicedFrames = 0;
      preRing = [];
    }

    function process(prob, rawFrame) {
      const p = Number(prob || 0);
      if (!active) {
        if (rawFrame) {
          preRing.push(rawFrame);
          if (preRing.length > preSpeechMaxFrames) {
            preRing.shift();
          }
        }
        if (p >= startProb) {
          startStreak++;
          if (startStreak >= minStartFrames) {
            active = true;
            voicedFrames = startStreak;
            const preFrames = preRing.slice();
            preRing = [];
            return { event: 'start', preFrames, voicedFrames };
          }
        } else {
          startStreak = 0;
        }
        return { event: 'idle', startStreak };
      }

      if (p >= continueProb) {
        voicedFrames++;
        return { event: 'speech', voicedFrames };
      }
      return { event: 'silence', voicedFrames };
    }

    function finish() {
      const count = voicedFrames;
      const hasEnoughSpeech = count >= minVoicedFrames;
      reset();
      return { hasEnoughSpeech, voicedFrames: count };
    }

    function forceActive(voicedCount = minStartFrames) {
      active = true;
      startStreak = 0;
      voicedFrames = Math.max(minStartFrames, Math.floor(Number(voicedCount) || 0));
      preRing = [];
    }

    return {
      process,
      finish,
      forceActive,
      reset,
      isActive() {
        return active;
      },
    };
  }

  function loadOrtRuntime(assetBase) {
    if (root.ort && typeof root.ort.InferenceSession?.create === 'function') {
      return Promise.resolve(root.ort);
    }
    if (root.__aionOrtLoadPromise) return root.__aionOrtLoadPromise;
    if (typeof document === 'undefined') {
      return Promise.reject(new Error('当前环境缺少 DOM，无法加载 ONNX Runtime'));
    }
    root.__aionOrtLoadPromise = new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = `${assetBase}ort.wasm.min.js`;
      script.async = true;
      script.onload = () => {
        if (root.ort && typeof root.ort.InferenceSession?.create === 'function') {
          resolve(root.ort);
        } else {
          root.__aionOrtLoadPromise = null;
          reject(new Error('ONNX Runtime 初始化失败'));
        }
      };
      script.onerror = () => {
        root.__aionOrtLoadPromise = null;
        reject(new Error('加载 ONNX Runtime 脚本失败'));
      };
      document.head.appendChild(script);
    });
    return root.__aionOrtLoadPromise;
  }

  function createSileroVadSession({ assetBase = '/static/vendor/silero-vad-v5/' } = {}) {
    const base = assetBase.endsWith('/') ? assetBase : `${assetBase}/`;
    const chunker = createFrameChunker(VAD_FRAME_SAMPLES);
    const context = new Float32Array(CONTEXT_SAMPLES);
    const stateData = new Float32Array(STATE_SIZE);
    const queue = [];

    let ort = null;
    let session = null;
    let srTensor = null;
    let ready = false;
    let disposed = false;
    let failed = false;
    let running = false;
    let initPromise = null;

    async function init() {
      if (ready) return true;
      if (disposed || failed) return false;
      if (initPromise) return initPromise;
      initPromise = (async () => {
        try {
          ort = await loadOrtRuntime(base);
          if (disposed) return false;
          if (ort.env?.wasm) {
            ort.env.wasm.wasmPaths = base;
            ort.env.wasm.numThreads = 1;
            ort.env.wasm.proxy = false;
          }
          session = await ort.InferenceSession.create(`${base}silero_vad_v5.onnx`, {
            executionProviders: ['wasm'],
          });
          if (disposed) {
            try { await session.release?.(); } catch (_) {}
            session = null;
            return false;
          }
          srTensor = new ort.Tensor('int64', BigInt64Array.from([BigInt(TARGET_SAMPLE_RATE)]), [1]);
          ready = true;
          return true;
        } catch (err) {
          failed = true;
          ready = false;
          return false;
        }
      })();
      return initPromise;
    }

    async function drain() {
      if (running) return;
      running = true;
      try {
        while (queue.length && ready && !disposed && !failed) {
          const item = queue.shift();
          if (!item) continue;
          const { frame, onFrameResult } = item;
          const inputBuf = new Float32Array(CONTEXT_SAMPLES + VAD_FRAME_SAMPLES);
          inputBuf.set(context, 0);
          inputBuf.set(frame, CONTEXT_SAMPLES);

          const inputTensor = new ort.Tensor('float32', inputBuf, [1, CONTEXT_SAMPLES + VAD_FRAME_SAMPLES]);
          const stateTensor = new ort.Tensor('float32', stateData.slice(), [2, 1, 128]);
          let outputs = null;
          try {
            outputs = await session.run({
              input: inputTensor,
              state: stateTensor,
              sr: srTensor,
            });
            const prob = Number(outputs?.output?.data?.[0] || 0);
            const nextState = outputs?.stateN?.data;
            if (nextState && nextState.length === STATE_SIZE) {
              stateData.set(nextState);
            }
            context.set(frame.subarray(VAD_FRAME_SAMPLES - CONTEXT_SAMPLES));
            if (!disposed && typeof onFrameResult === 'function') {
              onFrameResult(prob, frame);
            }
          } finally {
            try { inputTensor.dispose?.(); } catch (_) {}
            try { stateTensor.dispose?.(); } catch (_) {}
            try { outputs?.output?.dispose?.(); } catch (_) {}
            try { outputs?.stateN?.dispose?.(); } catch (_) {}
          }
        }
      } catch (err) {
        failed = true;
        ready = false;
        queue.length = 0;
      } finally {
        running = false;
        if (queue.length && ready && !disposed && !failed) {
          drain();
        }
      }
    }

    function pushAudio(rawFloat32, sampleRate, onFrameResult) {
      if (!ready || disposed || failed) return false;
      const resampled = downsampleTo16k(rawFloat32, sampleRate);
      const frames = chunker.push(resampled);
      for (const frame of frames) {
        queue.push({ frame, onFrameResult });
      }
      if (queue.length > MAX_QUEUE_FRAMES) {
        queue.splice(0, queue.length - MAX_QUEUE_FRAMES);
      }
      if (queue.length && !running) {
        drain();
      }
      return true;
    }

    function reset() {
      queue.length = 0;
      chunker.reset();
      context.fill(0);
      stateData.fill(0);
    }

    function dispose() {
      disposed = true;
      ready = false;
      queue.length = 0;
      chunker.reset();
      try { srTensor?.dispose?.(); } catch (_) {}
      srTensor = null;
      if (session) {
        try { Promise.resolve(session.release?.()).catch(() => {}); } catch (_) {}
        session = null;
      }
    }

    return {
      init,
      pushAudio,
      reset,
      dispose,
      isReady() {
        return ready && !disposed && !failed;
      },
    };
  }

  return {
    TARGET_SAMPLE_RATE,
    VAD_FRAME_SAMPLES,
    downsampleTo16k,
    createFrameChunker,
    createHysteresisGate,
    createSileroVadSession,
  };
});
