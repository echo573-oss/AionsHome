(function(root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.VoiceCallPolicy = api;
})(typeof window !== 'undefined' ? window : globalThis, function() {
  function silenceTimeoutMs(segmentDurationMs) {
    return Number(segmentDurationMs || 0) < 2000 ? 800 : 1200;
  }

  function dynamicSilenceTimeoutMs({ segmentDurationMs = 0, pauseCount = 0 } = {}) {
    const base = silenceTimeoutMs(segmentDurationMs);
    const pauses = Math.max(0, Math.floor(Number(pauseCount) || 0));
    return base + Math.min(450, pauses * 225);
  }

  function shouldAutoInterrupt({ active, speaking, muted, mode, energy, noiseFloor, speechFrames } = {}) {
    if (!active || !speaking || muted || mode !== 'handsfree') return false;
    const threshold = Math.max((Number(noiseFloor) || 0.006) * 2.5, 0.032);
    return Number(energy || 0) > threshold && Number(speechFrames || 0) >= 6;
  }

  function collectUnheardChunkTexts(chunkQueues, playOrder, targetMsgId = '') {
    if (!chunkQueues || !Array.isArray(playOrder)) return [];
    const seen = new Set();
    const collected = [];
    const startIdx = targetMsgId && playOrder.includes(targetMsgId) ? playOrder.indexOf(targetMsgId) : 0;
    for (let i = startIdx; i < playOrder.length; i++) {
      const msgId = playOrder[i];
      const q = chunkQueues[msgId];
      if (!q || !q.chunks) continue;
      const nextPlay = Number(q.nextPlay || 0);
      const seqs = Object.keys(q.chunks).map(Number).filter(Number.isFinite).sort((a, b) => a - b);
      for (const seq of seqs) {
        if (seq < nextPlay) continue;
        const item = q.chunks[seq];
        const text = String((item && typeof item === 'object' ? item.text : '') || '').trim();
        if (text && !seen.has(text)) {
          seen.add(text);
          collected.push(text);
        }
      }
    }
    return collected;
  }

  function requestInterruption({ active, speaking, adapter, msgId } = {}) {
    if (!active || !speaking || typeof adapter?.interruptTTS !== 'function') return false;
    adapter.interruptTTS(msgId);
    return true;
  }

  return {
    silenceTimeoutMs,
    dynamicSilenceTimeoutMs,
    shouldAutoInterrupt,
    collectUnheardChunkTexts,
    requestInterruption,
  };
});
