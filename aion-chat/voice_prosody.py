"""从短录音提取粗粒度韵律，不推断说话者的情绪。"""

import io
import re
import unicodedata
import wave

import numpy as np

_RATE = 16000
_FRAME = 400
_HOP = 160
_MIN_LAG = _RATE // 420
_MAX_LAG = (_RATE + 74) // 75
_LAGS = np.arange(_MIN_LAG - 1, _MAX_LAG + 2)
_PACE_TOKENS = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)*|[⺀-⿕぀-ヿ㐀-䶿一-鿿가-힣豈-﫿\U00020000-\U000323AF]")


def sanitize_prosody_label(prosody: dict | str | None) -> str:
    label = prosody.get("label") if isinstance(prosody, dict) else prosody
    if not isinstance(label, str):
        return ""
    return " ".join("".join(
        " " if ch.isspace() else ch
        for ch in label if ch.isspace() or not unicodedata.category(ch).startswith("C")
    ).split())[:80].rstrip()


def _decode(audio_bytes: bytes, sample_rate: int | None) -> tuple[bytes, int]:
    try:
        with wave.open(io.BytesIO(audio_bytes), "rb") as audio:
            if audio.getnchannels() == 1 and audio.getsampwidth() == 2:
                return audio.readframes(audio.getnframes()), sample_rate or audio.getframerate()
    except (wave.Error, EOFError):
        if sample_rate is not None and not audio_bytes.startswith((b"RIFF", b"RIFX")):
            return audio_bytes, sample_rate
    from asr import _to_pcm

    return _to_pcm(audio_bytes)


def _estimate_pitch(frames: np.ndarray) -> np.ndarray:
    # FFT 自相关按重叠窗口能量归一化，避免大延迟被窗口长度压低。
    spectrum = np.fft.rfft(frames, n=1024, axis=1)
    correlation = np.fft.irfft(abs(spectrum) ** 2, axis=1)[:, _LAGS]
    power = np.pad(np.cumsum(frames ** 2, axis=1), ((0, 0), (1, 0)))
    norm = np.sqrt(np.maximum(1e-12, power[:, _FRAME - _LAGS] * (power[:, -1:] - power[:, _LAGS])))
    values = correlation / norm
    middle = values[:, 1:-1]
    peaks = np.where((middle > values[:, :-2]) & (middle >= values[:, 2:]), middle, 0)
    strongest = peaks.max(axis=1, keepdims=True)
    # 找最早的近似最强峰，避免把多个周期误认为一个周期。
    candidates = peaks >= np.maximum(0.65, strongest * 0.9)
    rows = np.flatnonzero(candidates.any(axis=1))
    cols = candidates[rows].argmax(axis=1)
    left, center, right = values[rows, cols], middle[rows, cols], values[rows, cols + 2]
    offset = (left - right) / (2 * (left - 2 * center + right))
    hz = _RATE / (_MIN_LAG + cols + offset)
    return hz[(hz >= 74.5) & (hz <= 420.5)].clip(75, 420)


def analyze_prosody(audio_bytes: bytes, *, text: str = "", sample_rate: int | None = None) -> dict:
    try:
        pcm, rate = _decode(audio_bytes, sample_rate)
        if rate <= 0 or len(pcm) % 2 or len(pcm) < rate * 0.70:
            return {}
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        duration = len(samples) / rate
        if rate != _RATE:
            samples = np.interp(np.arange(round(duration * _RATE)) * (rate / _RATE),
                                np.arange(len(samples)), samples)

        frames = np.lib.stride_tricks.sliding_window_view(samples, _FRAME)[::_HOP]
        rms_parts = []
        for start in range(0, len(frames), 128):
            rms_parts.append(frames[start:start + 128].std(axis=1))
        rms = np.concatenate(rms_parts)
        voiced = rms >= max(0.003, float(np.percentile(rms, 90)) * 0.07)
        active = np.flatnonzero(voiced)
        if not active.size:
            return {}

        energy = float(np.clip((20 * np.log10(np.median(rms[active])) + 40) / 30, 0, 1))
        pauses = int(np.count_nonzero(np.diff(active) - 1 >= 30))
        pitches = []
        for start in range(0, len(active), 128):
            batch = frames[active[start:start + 128]]
            pitches.append(_estimate_pitch(batch - batch.mean(axis=1, keepdims=True)))
        pitch = np.concatenate(pitches)
        result = {"duration": round(duration, 2), "energy": round(energy, 2), "pauses": pauses}
        trend = ""
        if len(pitch) >= 3:
            n = max(1, len(pitch) // 3)
            change = np.median(pitch[-n:]) / np.median(pitch[:n]) - 1
            trend = "rising" if change > 0.08 else "falling" if change < -0.08 else "flat"
            result.update(pitch=round(float(np.median(pitch)), 1), pitch_trend=trend)

        labels = []
        if energy < 0.22:
            labels.append("声音偏轻")
        elif energy > 0.77:
            labels.append("声音偏响")
        if text.strip():
            pace = sum(1 for _ in _PACE_TOKENS.finditer(text)) / duration
            result["pace"] = round(pace, 1)
            if pace >= 5.5:
                labels.append("语速较快")
            elif 0 < pace < 2:
                labels.append("说得很慢")
        if trend == "rising":
            labels.append("尾音上扬")
        elif trend == "falling":
            labels.append("尾音往下沉")
        if pauses:
            labels.append("中间停顿较多" if pauses > 1 else "中间有停顿")
        result["label"] = "，".join(labels)

        try:
            import parselmouth

            harmonicity = parselmouth.Sound(samples, sampling_frequency=_RATE).to_harmonicity()
            hnr = harmonicity.values[harmonicity.values > -200]
            if hnr.size:
                result["hnr"] = round(float(np.median(hnr)), 1)
        except Exception:
            pass
        return result
    except Exception:
        return {}
