"""
服务端流式 TTS 模块
- 按句子边界切分 AI 回复文本
- 异步并行调用所选线路（硅基流动 / MiniMax / Edge 免费）合成
- 通过 WebSocket 推送音频 URL 给前端顺序播放
"""

from generation_control import current_generation, spawn_generation_task

import re, asyncio, logging, time
import urllib.request
from collections import deque
from pathlib import Path
import httpx
import weakref

from http_pool import acquire_http_client

from config import SETTINGS, get_key, TTS_CACHE_DIR, TTS_CACHE_MAX_BYTES
from expressive_voice_markup import VOICE_SPAN, strip_voice_blocks
from link_preview import strip_urls_for_message
from tts_directives import DirectiveCarryState, strip_unsupported_directives

log = logging.getLogger("tts")
_message_streamers = weakref.WeakValueDictionary()


def ack_message_tts_played(msg_id: str, seq: int) -> bool:
    streamer = _message_streamers.get(msg_id)
    if streamer is None:
        return False
    streamer.mark_played(seq)
    return True


def interrupt_message_tts(msg_id: str, *, played_seq: int | None = None) -> list[str]:
    streamer = _message_streamers.get(msg_id)
    if streamer is None:
        return []
    unheard = streamer.collect_unheard_segments(played_seq=played_seq)
    streamer.cancel()
    return unheard


async def wait_message_tts(msg_id: str):
    streamer = _message_streamers.get(msg_id)
    if streamer:
        await asyncio.wait_for(streamer.completed.wait(), timeout=180)

# Chinese voices verified against Edge's voice list. Keeping this small catalog
# local lets the free route remain selectable when another provider is offline.
EDGE_VOICES = [
    {"uri": f"edge:{voice}", "customName": f"Edge 免费 · {name}", "provider": "edge"}
    for voice, name in (
        ("zh-CN-XiaoxiaoNeural", "晓晓 · 女声"),
        ("zh-CN-YunxiNeural", "云希 · 男声"),
        ("zh-CN-XiaoyiNeural", "晓伊 · 女声"),
        ("zh-CN-YunjianNeural", "云健 · 男声"),
        ("zh-CN-YunyangNeural", "云扬 · 男声"),
        ("zh-CN-YunxiaNeural", "云夏 · 男声"),
        ("zh-CN-liaoning-XiaobeiNeural", "晓北 · 东北话女声"),
        ("zh-CN-shaanxi-XiaoniNeural", "晓妮 · 陕西话女声"),
        ("zh-HK-HiuGaaiNeural", "晓佳 · 粤语女声"),
        ("zh-HK-HiuMaanNeural", "晓曼 · 粤语女声"),
        ("zh-HK-WanLungNeural", "云龙 · 粤语男声"),
        ("zh-TW-HsiaoChenNeural", "晓臻 · 台湾女声"),
        ("zh-TW-HsiaoYuNeural", "晓雨 · 台湾女声"),
        ("zh-TW-YunJheNeural", "云哲 · 台湾男声"),
    )
]

MINIMAX_VOICE_PREFIX = "minimax:"
FISH_VOICE_PREFIX = "fish:"
# Fish Audio 朗读线路：音色用 reference_id（声音模型 ID），模型走请求头。
FISH_TTS_MODELS = {"s3-pro-free", "s3-pro"}
FISH_TTS_URL = "https://api.fish.audio/v1/tts"
MINIMAX_TTS_MODELS = {
    "speech-2.8-hd",
    "speech-2.8-turbo",
    "speech-2.6-hd",
    "speech-2.6-turbo",
}
# 官方 emotion 取值；不在表里的值会被忽略，不影响合成。
MINIMAX_EMOTIONS = {
    "happy", "sad", "angry", "fearful", "disgusted", "surprised", "calm", "fluent", "whisper",
}


def minimax_tts_model() -> str:
    """当前配置的 MiniMax 语音模型；非法值回落到 speech-2.8-hd。"""
    model = str(SETTINGS.get("minimax_tts_model") or "speech-2.8-hd").strip()
    return model if model in MINIMAX_TTS_MODELS else "speech-2.8-hd"


def fish_tts_model() -> str:
    """当前配置的 Fish Audio 语音模型；非法值回落到 s3-pro-free。"""
    model = str(SETTINGS.get("fish_tts_model") or "s3-pro-free").strip()
    return model if model in FISH_TTS_MODELS else "s3-pro-free"
MINIMAX_VOICES_URL = "https://api.minimax.cn/v1/get_voice"
# 官方预置音色清单变化很慢，缓存一小时，避免每次打开设置页都打接口。
MINIMAX_SYSTEM_VOICES_TTL = 3600
_minimax_system_voices_cache: dict = {"at": 0.0, "voices": []}


async def list_minimax_system_voices(*, force: bool = False) -> list[dict]:
    """读取 MiniMax 预置系统音色；接口不可用时返回空列表，不抛异常。"""
    now = time.monotonic()
    if not force and _minimax_system_voices_cache["voices"] and now - _minimax_system_voices_cache["at"] < MINIMAX_SYSTEM_VOICES_TTL:
        return list(_minimax_system_voices_cache["voices"])
    key = get_key("minimax")
    if not key:
        return []
    try:
        # api.minimax.cn 是国内域名，直连即可；不读环境代理，避免系统里
        # 残留的 HTTP(S)_PROXY 指向已关闭的本地代理端口时连不上。
        async with acquire_http_client(httpx, timeout=30, trust_env=False) as client:
            resp = await client.post(
                MINIMAX_VOICES_URL,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"voice_type": "system"},
            )
        if resp.status_code != 200:
            log.warning("MiniMax 音色列表 HTTP %s", resp.status_code)
            return list(_minimax_system_voices_cache["voices"])
        payload = resp.json()
        base_resp = payload.get("base_resp") or {}
        if base_resp.get("status_code") not in (None, 0):
            log.warning("MiniMax 音色列表错误: %s %s", base_resp.get("status_code"), base_resp.get("status_msg"))
            return list(_minimax_system_voices_cache["voices"])
    except httpx.HTTPError as exc:
        log.warning("MiniMax 音色列表连接失败: %s", exc)
        return list(_minimax_system_voices_cache["voices"])
    voices = []
    for item in payload.get("system_voice") or []:
        voice_id = str(item.get("voice_id") or "").strip()
        if not voice_id:
            continue
        voices.append({"voice_id": voice_id, "voice_name": str(item.get("voice_name") or voice_id).strip()})
    _minimax_system_voices_cache["voices"] = voices
    _minimax_system_voices_cache["at"] = now
    return list(voices)


def _log_background_tts_failure(task: asyncio.Task):
    try:
        task.result()
    except asyncio.CancelledError:
        pass
    except Exception as e:
        log.warning("background TTS synthesis failed: %s", e)


def cleanup_tts_cache_dir(cache_dir: Path = TTS_CACHE_DIR, max_bytes: int = TTS_CACHE_MAX_BYTES, *, skip: set[Path] | None = None):
    """Delete oldest cached MP3 files until the directory is under max_bytes."""
    skip_resolved = {p.resolve() for p in (skip or set())}
    files = []
    total = 0
    for path in cache_dir.glob("*.mp3"):
        # Legacy directed recordings remain protected until/after archival.
        if path.stem.endswith('_expressive'):
            continue
        try:
            resolved = path.resolve()
            stat = path.stat()
        except OSError:
            continue
        total += stat.st_size
        if resolved not in skip_resolved:
            files.append((stat.st_mtime, stat.st_size, path))

    if total <= max_bytes:
        return

    for _mtime, size, path in sorted(files, key=lambda item: item[0]):
        try:
            path.unlink()
            total -= size
            log.info("TTS cache cleanup removed %s", path.name)
        except OSError as e:
            log.warning("TTS cache cleanup failed for %s: %s", path, e)
        if total <= max_bytes:
            break

# 需要从 TTS 文本中剥除的特殊标签
_WIDGET_TTS_COMMAND = re.compile(r'[【\[]\s*(?:小组件|横幅)\s*[:：][^】\]]*(?:[】\]]|$)')
_STRIP_PATTERNS = [
    VOICE_SPAN,
    _WIDGET_TTS_COMMAND,
    re.compile(r'\[CAM_CHECK\]'),
    re.compile(r'\[POI_SEARCH:[^\]]*\]'),
    re.compile(r'\[WEATHER\s*[：:][^\]]*\]', re.IGNORECASE),
    re.compile(r'\[MUSIC:[^\]]*\]'),
    re.compile(r'\[ALARM:[^\]]*\]'),
    re.compile(r'\[REMINDER:[^\]]*\]'),
    re.compile(r'\[Monitor:[^\]]*\]'),
    re.compile(r'\[SCHEDULE_DEL:[^\]]*\]'),
    re.compile(r'\[SCHEDULE_LIST\]'),
    re.compile(r'[\[［]\s*NEXT_CHAT\s*[:：]\s*[^\]］]+\s*[\]］]', re.IGNORECASE),
    re.compile(r'\[LUCKIN:[^\]]*\]', re.IGNORECASE),
    re.compile(r'\[TOY:[^\]]*\]'),
    re.compile(r'\[(?:SVAKOM|ANKNI)\b[^\]]*(?:\]|$)', re.IGNORECASE),
    re.compile(r'\[MOMENT:[^\]]*\]'),
    re.compile(r'\[MEMORY:[^\]]*\]'),
    re.compile(r'\[微信消息[：:][^\]]*\]'),
    re.compile(r'\[拍拍抱枕:(?:拍打开关|拍拍调慢|拍拍调快)\]'),
    re.compile(r'\[PAT\s*[：:][^\]]*\]', re.IGNORECASE),
    re.compile(r'\[\s*猜拳\s*[：:][^\]]*(?:\]|$)'),
    re.compile(r'\[\s*小游戏\s*[：:][^\]]*(?:\]|$)'),
    re.compile(r'[\[【]心里嘀咕\s*[：:]\s*[^\]】]*[\]】]'),
    re.compile(r'[\[【]\s*边注\s*[：:]\s*[^\]】]*[\]】]'),
    re.compile(r'\[查看动态:\d+\]'),
    re.compile(r'\[SELFIE:[^\]]*\]'),
    re.compile(r'\[DRAW:[^\]]*\]'),
    re.compile(r'\[DATE_(?:BACKGROUND|BG|STATE|ACTION)\s*:\s*[^\]]*\]', re.IGNORECASE),
    re.compile(r'\[DATE_END_READY\]', re.IGNORECASE),
    re.compile(r'\[悄悄话[：:][^\]]*\]'),
    re.compile(r'[\[［]\s*ROOM_NOTE\s*[\]］][\s\S]*?(?:[\[［]\s*/\s*ROOM_NOTE\s*[\]］]|$)', re.IGNORECASE),
    re.compile(r'<meta>[\s\S]*?</meta>'),
    re.compile(r'<autonomy_state>[\s\S]*?</autonomy_state>', re.IGNORECASE),
    re.compile(r'<autonomy_state\b[\s\S]*$', re.IGNORECASE),
]

# 句子结束符（用于切分）
_SENTENCE_ENDS = set('。！？…!?')
_COMMA_CHARS = set('，,、；;：:')

_SENTENCE_ENDS |= set('.!?')
_COMMA_CHARS |= set(',;:')

# Match formatting separately from content: keep hyphens/minus signs and
# underscores inside names such as PATCH_01. Reuse these spans when splitting
# so a long divider or a numbered-list prefix cannot be cut into spoken pieces.
_MARKDOWN_MARKUP_RE = re.compile(
    r'^[ \t]*(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,}|={2,}[ \t]*)\r?$'
    r'|^[ \t]*(?:`{3,}|~{3,})[^\r\n]*'
    r'|^[ \t]*(?:>[ \t]*|#{1,6}(?:[ \t]+|$)|(?:[-+*]|\d{1,9}[.)])[ \t]+(?:\[[ xX]\][ \t]*)?)+'
    r'|\*+|`+|~{2,}|(?<!\w)_+|_+(?!\w)',
    re.MULTILINE,
)
_MARKDOWN_PENDING_PREFIX_RE = re.compile(r'[ \t]*(?:[-+*>#`~_]+|\d{1,9}[.)]?)[ \t]*')


def _strip_tags(text: str) -> str:
    """去除特殊标签、Markdown 排版和网址，保留可朗读正文。"""
    for p in _STRIP_PATTERNS:
        text = p.sub('', text)
    text = _MARKDOWN_MARKUP_RE.sub('', text)
    return strip_urls_for_message(text)


def _has_unclosed_tag(text: str) -> bool:
    """检查是否有未闭合的特殊标签。"""
    # 检查 [TAG:... 没有闭合的 ]
    last_open = max(text.rfind('['), text.rfind('【'))
    if last_open >= 0 and not any(close in text[last_open:] for close in (']', '】')):
        return True
    # 检查 <meta> 没有闭合的 </meta>
    meta_opens = text.count('<meta>')
    meta_closes = text.count('</meta>')
    if meta_opens > meta_closes:
        return True
    lowered = text.lower()
    if lowered.count('<autonomy_state>') > lowered.count('</autonomy_state>'):
        return True
    if (
        lowered.count('[room_note]') > lowered.count('[/room_note]')
        or lowered.count('［room_note］') > lowered.count('［/room_note］')
    ):
        return True
    return False


def _find_cut_position_for_text(buffer: str, min_chars: int, max_chars: int) -> int | None:
    clean_count = 0
    in_bracket = False
    in_meta = False
    best_comma_cut = None
    markdown_ends = {match.start(): match.end() for match in _MARKDOWN_MARKUP_RE.finditer(buffer)}
    voice_ends = {match.start(): match.end() for match in VOICE_SPAN.finditer(buffer)}
    last_line_start = buffer.rfind('\n') + 1
    pending_prefix = _MARKDOWN_PENDING_PREFIX_RE.fullmatch(buffer[last_line_start:])

    i = 0
    while i < len(buffer):
        if i in voice_ends:
            i = voice_ends[i]
            continue
        # A streamed "1." may still become "1. item"; wait for its content
        # instead of mistaking the list marker for the end of a sentence.
        if pending_prefix and i >= last_line_start:
            return None
        if i in markdown_ends and not in_bracket and not in_meta:
            i = markdown_ends[i]
            continue
        ch = buffer[i]

        if ch in '[【' and not in_meta:
            in_bracket = True
        elif ch in ']】' and in_bracket:
            in_bracket = False
            i += 1
            continue
        elif buffer[i:i+6] == '<meta>':
            in_meta = True
            i += 6
            continue
        elif buffer[i:i+7] == '</meta>':
            in_meta = False
            i += 7
            continue

        if in_bracket or in_meta:
            i += 1
            continue

        clean_count += 1

        if ch == "." and buffer[i:i + 2] == ".." and i > 0 and (
            "a" <= buffer[i - 1].lower() <= "z"
        ):
            end = i + 2
            while end < len(buffer) and buffer[end] == ".":
                end += 1
            clean_count += end - i - 1
            i = end
            continue

        if clean_count >= min_chars:
            if ch in _SENTENCE_ENDS:
                return i
            if ch in _COMMA_CHARS:
                best_comma_cut = i

        if clean_count >= max_chars:
            if best_comma_cut is not None:
                return best_comma_cut
            return i

        i += 1

    return None


def split_text_for_tts(text: str, *, min_chars: int = 300, max_chars: int = 500) -> list[str]:
    """Split long text into TTS-sized chunks, preferring sentence boundaries."""
    remaining = strip_voice_blocks(text or "").strip()
    segments: list[str] = []
    min_chars = max(1, min_chars)
    max_chars = max(min_chars, max_chars)

    while remaining:
        cleaned = _strip_tags(remaining).strip()
        if not cleaned:
            break
        if len(cleaned) <= max_chars:
            segments.append(cleaned)
            break
        if _has_unclosed_tag(remaining):
            segments.append(cleaned)
            break

        cut_pos = _find_cut_position_for_text(remaining, min_chars, max_chars)
        if cut_pos is None:
            cut_pos = min(len(remaining), max_chars) - 1

        part = _strip_tags(remaining[:cut_pos + 1]).strip()
        remaining = remaining[cut_pos + 1:].strip()
        if part:
            segments.append(part)

    return segments


def _read_aloud_text(text: str) -> str:
    # Every ordinary entry point, including background and manual TTS, excludes
    # the complete expressive block. Only the voice attachment calls its provider directly.
    return _WIDGET_TTS_COMMAND.sub('', strip_voice_blocks(text)).strip()


async def _request_tts_audio(text: str, voice: str, *, seq: int | None = None) -> bytes | None:
    text = _read_aloud_text(text)
    if not text:
        return None
    if voice.startswith("elevenlabs:"):
        from elevenlabs_tts import request_audio
        return await request_audio(text, voice[len("elevenlabs:"):])
    if voice.startswith("edge:"):
        return await _request_edge_tts_audio(text, voice[5:])
    if voice.startswith(MINIMAX_VOICE_PREFIX):
        return await _request_minimax_tts_audio(text, voice[len(MINIMAX_VOICE_PREFIX):], seq=seq)
    if voice.startswith(FISH_VOICE_PREFIX):
        return await _request_fish_tts_audio(text, voice[len(FISH_VOICE_PREFIX):], seq=seq)

    key = get_key("siliconflow")
    if not key:
        log.warning("TTS: 无硅基流动 API Key，跳过合成 seq=%s", seq)
        return None

    resp = None
    for attempt in range(3):
        async with acquire_http_client(httpx, timeout=30) as client:
            resp = await client.post(
                "https://api.siliconflow.cn/v1/audio/speech",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={
                    "model": "FunAudioLLM/CosyVoice2-0.5B",
                    "input": text,
                    "voice": voice,
                    "response_format": "mp3",
                    "speed": 1.0,
                    "gain": 0
                }
            )
        if resp.status_code == 200:
            return resp.content
        log.warning("TTS API 错误: status=%d seq=%s attempt=%d", resp.status_code, seq, attempt + 1)
        await asyncio.sleep(0.5 * (attempt + 1))
    return None


async def _request_minimax_tts_audio(text: str, voice_id: str, *, seq: int | None = None,
                                     emotion: str | None = None) -> bytes | None:
    """Synthesize one MP3 segment through the independent MiniMax pipeline."""
    key = get_key("minimax")
    if not key:
        log.warning("TTS: 无 MiniMax 订阅 Key，跳过合成 seq=%s", seq)
        return None
    if not voice_id:
        log.warning("TTS: MiniMax 音色 ID 为空 seq=%s", seq)
        return None

    model = minimax_tts_model()
    voice_setting = {
        "voice_id": voice_id,
        "speed": 1,
        "vol": 1,
        "pitch": 0,
    }
    if emotion in MINIMAX_EMOTIONS:
        voice_setting["emotion"] = emotion
    payload = {
        "model": model,
        "text": text,
        "stream": False,
        "voice_setting": voice_setting,
        "audio_setting": {
            "sample_rate": 32000,
            "bitrate": 128000,
            "format": "mp3",
            "channel": 1,
        },
        "language_boost": "Chinese",
        "subtitle_enable": False,
        "output_format": "hex",
        "aigc_watermark": False,
    }

    for attempt in range(3):
        try:
            # 与音色清单一致：走国内直连，不吃环境里的代理变量。
            async with acquire_http_client(httpx, timeout=60, trust_env=False) as client:
                resp = await client.post(
                    "https://api.minimax.cn/v1/t2a_v2",
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json=payload,
                )
        except httpx.HTTPError as exc:
            log.warning("MiniMax TTS 连接失败: seq=%s attempt=%d error=%s", seq, attempt + 1, exc)
            await asyncio.sleep(0.5 * (attempt + 1))
            continue

        if resp.status_code == 200:
            try:
                result = resp.json()
                base_resp = result.get("base_resp") or {}
                audio_hex = (result.get("data") or {}).get("audio")
                if base_resp.get("status_code") in (None, 0) and audio_hex:
                    audio = bytes.fromhex(audio_hex)
                    if audio:
                        return audio
                log.warning(
                    "MiniMax TTS 错误: status=%s msg=%s seq=%s",
                    base_resp.get("status_code"),
                    base_resp.get("status_msg") or "empty audio",
                    seq,
                )
            except (ValueError, TypeError, AttributeError) as exc:
                log.warning("MiniMax TTS 返回解析失败: seq=%s error=%s", seq, exc)
        else:
            log.warning("MiniMax TTS HTTP 错误: status=%d seq=%s attempt=%d", resp.status_code, seq, attempt + 1)

        if resp.status_code < 500 and resp.status_code != 429:
            break
        await asyncio.sleep(0.5 * (attempt + 1))
    return None


async def _request_fish_tts_audio(text: str, reference_id: str, *, seq: int | None = None) -> bytes | None:
    """Synthesize one MP3 segment through Fish Audio; the model is picked by a request header."""
    key = get_key("fish")
    if not key:
        log.warning("TTS: 无 Fish Audio Key，跳过合成 seq=%s", seq)
        return None
    if not reference_id:
        log.warning("TTS: Fish Audio 音色 ID 为空 seq=%s", seq)
        return None

    model = fish_tts_model()
    payload = {"text": text, "reference_id": reference_id, "format": "mp3"}
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "model": model,
    }
    # 海外接口：跟随系统代理（Clash 等装在系统设置里，不一定有环境变量）。
    proxy = urllib.request.getproxies().get("https") or None

    for attempt in range(3):
        try:
            async with acquire_http_client(httpx, timeout=90, proxy=proxy) as client:
                resp = await client.post(FISH_TTS_URL, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            log.warning("Fish Audio TTS 连接失败: seq=%s attempt=%d error=%s", seq, attempt + 1, exc)
            await asyncio.sleep(0.5 * (attempt + 1))
            continue

        if resp.status_code == 200:
            audio = resp.content
            content_type = resp.headers.get("content-type", "")
            if audio and content_type.startswith(("audio/", "application/octet-stream")):
                return audio
            log.warning("Fish Audio TTS 未返回音频: seq=%s content_type=%s bytes=%d",
                        seq, content_type, len(audio or b""))
        else:
            log.warning("Fish Audio TTS HTTP 错误: status=%d seq=%s attempt=%d", resp.status_code, seq, attempt + 1)

        if resp.status_code < 500 and resp.status_code != 429:
            break
        await asyncio.sleep(0.5 * (attempt + 1))
    return None


async def _request_edge_tts_audio(text: str, voice: str) -> bytes:
    """Return MP3 bytes to the existing cache/queue pipeline; never use a paid fallback."""
    import edge_tts

    if not re.fullmatch(r"[a-z]{2}-[A-Za-z0-9-]+Neural", voice):
        raise ValueError("Edge 音色名称无效")
    audio = bytearray()
    async with asyncio.timeout(45):
        communicate = edge_tts.Communicate(text=text, voice=voice, connect_timeout=10, receive_timeout=30)
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                audio.extend(chunk["data"])
    if not audio:
        raise RuntimeError("Edge 未返回音频，请稍后重试")
    return bytes(audio)


async def synthesize_text_to_mp3(
    text: str,
    voice: str,
    output_path: Path,
    *,
    min_chars: int = 300,
    max_chars: int = 500,
    concurrency: int = 2,
    segment_prefix: str | None = None,
    cleanup_segments: bool = True,
) -> dict:
    """Synthesize long text into one MP3 file by chunking and merging segments."""
    segments = split_text_for_tts(text, min_chars=min_chars, max_chars=max_chars)
    if not segments:
        raise ValueError("TTS text is empty")
    if not voice:
        raise ValueError("TTS voice is empty")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    prefix = re.sub(r'[^a-zA-Z0-9_\-]', '', segment_prefix or output_path.stem) or "tts"
    semaphore = asyncio.Semaphore(max(1, concurrency))
    created_paths: list[Path] = []

    async def _synthesize_segment(seq: int, segment: str) -> Path:
        async with semaphore:
            audio_data = await _request_tts_audio(segment, voice, seq=seq)
            if not audio_data:
                raise RuntimeError(f"TTS segment {seq} failed")
            path = output_path.parent / f"{prefix}_s{seq}.mp3"
            path.write_bytes(audio_data)
            created_paths.append(path)
            return path

    results = await asyncio.gather(
        *[_synthesize_segment(seq, segment) for seq, segment in enumerate(segments)],
        return_exceptions=True,
    )
    failures = [item for item in results if isinstance(item, Exception)]
    paths = [item for item in results if isinstance(item, Path)]
    if failures:
        for path in created_paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise RuntimeError(f"TTS failed for {len(failures)} segment(s)") from failures[0]

    try:
        await asyncio.to_thread(TTSStreamer._merge_mp3_files, paths, output_path)
    finally:
        if cleanup_segments:
            for path in created_paths:
                try:
                    path.unlink(missing_ok=True)
                except OSError as e:
                    log.warning("TTS segment cleanup failed for %s: %s", path, e)

    log.info("TTS long text merged: path=%s segments=%d", output_path.name, len(paths))
    return {"segments": len(paths), "chars": len(_strip_tags(text))}


async def synthesize_message_tts(msg_id: str, text: str, voice: str, ws_manager=None):
    """Synthesize an already-complete message and push normal tts_chunk events."""
    text = (text or "").strip()
    if not msg_id or not text or not voice:
        return
    streamer = TTSStreamer(msg_id, voice, ws_manager)
    streamer.feed(text)
    await streamer.flush()


def synthesize_message_tts_later(msg_id: str, text: str, voice: str, ws_manager=None):
    """Fire-and-forget TTS for messages created outside the normal streaming path."""
    text = (text or "").strip()
    if not msg_id or not text or not voice:
        return None
    task = spawn_generation_task(synthesize_message_tts(msg_id, text, voice, ws_manager))
    task.add_done_callback(_log_background_tts_failure)
    return task


class TTSStreamer:
    """服务端流式 TTS：积累文本 → 按句子切分 → 异步合成 → WS/Queue 推送"""

    def __init__(
        self,
        msg_id: str,
        voice: str,
        ws_manager=None,
        *,
        sse_queue: asyncio.Queue | None = None,
        min_chars: int = 100,
        max_chars: int = 200,
        cache_dir: Path | None = None,
        audio_url_prefix: str = "/api/tts/audio",
        merge_segments: bool = False,
        delete_segments_after_seconds: int | None = None,
        cache_max_bytes: int | None = TTS_CACHE_MAX_BYTES,
        event_data: dict | None = None,
        max_concurrency: int = 2,
        max_pending_segments: int = 6,
        max_segments: int = 40,
        low_latency_first_chunk: bool = False,
        paced_by_playback: bool = False,
        playback_ahead_segments: int = 1,
        playback_wait_timeout_cap: float = 18.0,
    ):
        self.msg_id = msg_id
        self.completed = asyncio.Event()
        _message_streamers[msg_id] = self
        self.voice = voice
        self._ws = ws_manager
        self._sse_queue = sse_queue
        if low_latency_first_chunk:
            min_chars, max_chars = 60, 100
        self._min_chars = max(1, min_chars)
        self._max_chars = max(self._min_chars, max_chars)
        self._first_min_chars = 12 if low_latency_first_chunk else self._min_chars
        self._first_max_chars = 24 if low_latency_first_chunk else self._max_chars
        self._cache_dir = cache_dir or TTS_CACHE_DIR
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._audio_url_prefix = audio_url_prefix.rstrip("/")
        self._buffer = ""       # 原始文本缓冲
        self._seq = 0           # 分段序号
        self._max_concurrency = max(1, int(max_concurrency))
        self._max_pending_segments = max(1, int(max_pending_segments))
        self._max_segments = max(1, int(max_segments))
        self._queue: asyncio.Queue | None = None
        self._directive_state = DirectiveCarryState()
        self._paced_by_playback = bool(paced_by_playback)
        self._playback_ahead_segments = max(1, int(playback_ahead_segments))
        self._playback_wait_timeout_cap = max(1.0, float(playback_wait_timeout_cap))
        self._played_seq = -1
        self._playback_event = asyncio.Event()
        self._segment_texts: dict[int, str] = {}
        self._workers: list[asyncio.Task] = []
        self._deferred_segments: deque[tuple[str, int, str]] = deque()
        self._segment_limit_reached = False
        self._segment_paths: dict[int, Path] = {}
        self._merge_segments = merge_segments
        self._merge_task: asyncio.Task | None = None
        self._delete_segments_after_seconds = delete_segments_after_seconds
        self._cache_max_bytes = cache_max_bytes
        self._event_data = dict(event_data or {})
        self._cancelled = False
        self._emitted_audio_segments = 0
        scope = current_generation()
        if scope:
            scope.message_ids.add(msg_id)
            scope.on_cancel.append(self.cancel)

    @property
    def worker_task_count(self) -> int:
        return len(self._workers)

    @property
    def pending_segment_count(self) -> int:
        return self._queue.qsize() if self._queue is not None else 0

    @property
    def accepted_segment_count(self) -> int:
        return self._seq

    @property
    def segment_limit_reached(self) -> bool:
        return self._segment_limit_reached

    @property
    def has_emitted_audio(self) -> bool:
        return self._emitted_audio_segments > 0

    def discard_pending_text(self) -> None:
        """Drop text that has not crossed the synthesis checkpoint."""
        if self._seq == 0 and not self.has_emitted_audio:
            self._buffer = ""
            self._deferred_segments.clear()

    async def rewind_before_audio(self) -> bool:
        """Cancel unplayed synthesis and make this streamer reusable for one retry."""
        if self.has_emitted_audio or self._cancelled:
            return False
        self._cancelled = True
        self._buffer = ""
        self._deferred_segments.clear()
        if self._queue is not None:
            while True:
                try:
                    self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                else:
                    self._queue.task_done()
        for task in self._workers:
            if not task.done():
                task.cancel()
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
        if self.has_emitted_audio or self.completed.is_set():
            self._cleanup_owned_files()
            return False
        self._cleanup_owned_files()
        self._queue = None
        self._workers = []
        self._deferred_segments.clear()
        self._segment_paths.clear()
        self._directive_state = DirectiveCarryState()
        self._segment_texts.clear()
        self._played_seq = -1
        self._playback_event.clear()
        self._seq = 0
        self._segment_limit_reached = False
        self._merge_task = None
        self._cancelled = False
        return True

    def _with_event_data(self, data: dict) -> dict:
        return {**self._event_data, **data}

    def cancel(self):
        """Suppress notifications and remove every file owned by this streamer."""
        self._cancelled = True
        self.completed.set()
        self._playback_event.set()
        self._buffer = ""
        self._segment_texts.clear()
        self._deferred_segments.clear()
        if self._queue is not None:
            while True:
                try:
                    self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                else:
                    self._queue.task_done()
        for task in self._workers:
            if not task.done():
                task.cancel()
        self._cleanup_owned_files()

    def mark_played(self, seq: int) -> None:
        if seq is not None:
            self._played_seq = max(self._played_seq, int(seq))
            self._playback_event.set()

    def collect_unheard_segments(self, *, played_seq: int | None = None) -> list[str]:
        cutoff = self._played_seq if played_seq is None else max(self._played_seq, int(played_seq))
        unheard = [text for seq, text in sorted(self._segment_texts.items()) if seq > cutoff and text]
        remaining = strip_unsupported_directives(_strip_tags(self._buffer)).strip()
        if remaining:
            unheard.append(remaining)
        return unheard

    def _cleanup_owned_files(self):
        safe_id = re.sub(r'[^a-zA-Z0-9_\-]', '', self.msg_id)
        if not safe_id:
            return
        paths = set(self._segment_paths.values())
        paths.update(
            path for path in self._cache_dir.glob(f"{safe_id}_s*.mp3")
            if re.fullmatch(rf"{re.escape(safe_id)}_s\d+\.mp3", path.name)
        )
        paths.add(self._cache_dir / f"{safe_id}.mp3")
        paths.add(self._cache_dir / f"{safe_id}.tmp")
        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except OSError as e:
                log.warning("TTS cancellation cleanup failed for %s: %s", path, e)

    async def abort(self):
        """Stop synthesis and invalidate audio already queued on a client."""
        self.cancel()
        await self._notify({"type": "tts_cancel", "data": {"msg_id": self.msg_id}})

    async def _notify(self, payload: dict):
        """通过 WebSocket 或 SSE Queue 推送事件"""
        if self._cancelled and payload.get("type") != "tts_cancel":
            return
        if self._ws:
            if payload.get("type") in {"tts_chunk", "tts_done", "tts_merged"} and hasattr(self._ws, "send_tts_event"):
                routed_payload = await self._ws.send_tts_event(payload)
                if isinstance(routed_payload, dict):
                    # SSE and WS must name the same device; otherwise the HTTP
                    # sender also plays an unaddressed copy of every segment.
                    payload = routed_payload
            else:
                await self._ws.broadcast(payload)
        if self._sse_queue and (not self._cancelled or payload.get("type") == "tts_cancel"):
            await self._sse_queue.put(payload)

    def feed(self, chunk: str):
        """Buffer text for synthesis during ``flush``.

        Streaming callers should use ``feed_async`` so queue backpressure can
        pause the producer without creating one task per segment.
        """
        if self._cancelled:
            return
        self._append_to_buffer(chunk)

    def _append_to_buffer(self, chunk: str) -> None:
        remaining_segments = max(0, self._max_segments - self._seq)
        buffer_limit = (remaining_segments + 1) * self._max_chars
        available = max(0, buffer_limit - len(self._buffer))
        if len(chunk) > available:
            self._segment_limit_reached = True
        if available:
            self._buffer += chunk[:available]

    def _take_ready_segment(self) -> str | None:
        """Remove and return one complete TTS segment from the buffer."""
        if self._cancelled or _has_unclosed_tag(self._buffer):
            return None
        clean = _strip_tags(self._buffer)
        min_chars, _ = self._current_segment_limits()
        if len(clean) < min_chars:
            return None
        cut_pos = self._find_cut_position()
        if cut_pos is None:
            return None
        segment = self._buffer[:cut_pos + 1]
        self._buffer = self._buffer[cut_pos + 1:]
        cleaned = _strip_tags(segment).strip()
        return cleaned or None

    async def feed_async(self, chunk: str):
        """Feed validated streaming text through the bounded worker queue."""
        if self._cancelled:
            return
        self._append_to_buffer(chunk)
        while True:
            segment = self._take_ready_segment()
            if segment is None:
                break
            await self._enqueue_segment(segment)

    def _find_cut_position(self) -> int | None:
        """
        在原始 buffer 中找到切分位置。
        逻辑：纯文本到达 min_chars 后，开始找句号；最远到 max_chars，找逗号；还没有就强切。
        返回原始 buffer 中的切分索引。
        """
        min_chars, max_chars = self._current_segment_limits()
        return _find_cut_position_for_text(self._buffer, min_chars, max_chars)

    def _current_segment_limits(self) -> tuple[int, int]:
        if self._seq == 0:
            return self._first_min_chars, self._first_max_chars
        return self._min_chars, self._max_chars

    def _dispatch(self, text: str):
        """Compatibility hook for one-off callers and existing tests."""
        if self._cancelled:
            return
        item = self._new_segment(text)
        if item is None:
            return
        self._ensure_workers()
        try:
            self._queue.put_nowait(item)
        except asyncio.QueueFull:
            self._deferred_segments.append(item)

    def _new_segment(self, text: str) -> tuple[str, int, str] | None:
        if self._cancelled:
            return None
        if self._seq >= self._max_segments:
            if not self._segment_limit_reached:
                log.warning(
                    "TTS segment limit reached: msg=%s limit=%d",
                    self.msg_id,
                    self._max_segments,
                )
            self._segment_limit_reached = True
            return None
        caption_text = strip_unsupported_directives(text).strip()
        synth_text = self._directive_state.apply_to_segment(text, voice=self.voice).strip()
        if not synth_text:
            return None
        seq = self._seq
        self._seq += 1
        self._segment_texts[seq] = caption_text
        safe_id = re.sub(r'[^a-zA-Z0-9_\-]', '', self.msg_id)
        return synth_text, seq, safe_id

    def _ensure_workers(self) -> None:
        if self._workers:
            return
        self._queue = asyncio.Queue(maxsize=self._max_pending_segments)
        self._workers = [
            spawn_generation_task(self._worker())
            for _ in range(self._max_concurrency)
        ]

    async def _enqueue_segment(self, text: str) -> None:
        item = self._new_segment(text)
        if item is None:
            return
        self._ensure_workers()
        await self._queue.put(item)
        if self._cancelled:
            while True:
                try:
                    self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                else:
                    self._queue.task_done()

    async def _worker(self) -> None:
        while True:
            item = await self._queue.get()
            try:
                text, seq, safe_id = item
                if self._paced_by_playback and seq:
                    await self._wait_for_playback(seq)
                if not self._cancelled:
                    await self._synthesize(text, seq, safe_id)
            finally:
                if self._deferred_segments and not self._cancelled:
                    try:
                        self._queue.put_nowait(self._deferred_segments[0])
                    except asyncio.QueueFull:
                        pass
                    else:
                        self._deferred_segments.popleft()
                self._queue.task_done()
            # 停播与 ACK 事件可能同时唤醒 wait_for；即使取消未传播也不能再取队列。
            if self._cancelled:
                return

    async def _wait_for_playback(self, seq: int) -> None:
        prev_chars = len(self._segment_texts.get(seq - 1, ""))
        timeout = min(self._playback_wait_timeout_cap, max(3.0, prev_chars * 0.22 + 1.5))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        # ACK 表示上一段播放结束；可以预合成当前待播段及其之后的若干段。
        while not self._cancelled and seq > self._played_seq + 1 + self._playback_ahead_segments:
            self._playback_event.clear()
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            try:
                await asyncio.wait_for(self._playback_event.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                break

    async def flush(self, *, wait_for_merge: bool = False):
        """流结束后，处理 buffer 中剩余文本并等待所有合成任务完成"""
        if self._cancelled:
            self._buffer = ""
            if self._workers:
                await asyncio.gather(*self._workers, return_exceptions=True)
            self._cleanup_owned_files()
            return

        while True:
            segment = self._take_ready_segment()
            if segment is None:
                break
            await self._enqueue_segment(segment)

        remaining = _strip_tags(self._buffer).strip()
        self._buffer = ""
        if remaining:
            await self._enqueue_segment(remaining)

        if self._workers:
            await self._queue.join()
            # 队列已空；不再塞结束标记，避免打断后 worker 已退出而队列写满。
            for worker in self._workers:
                worker.cancel()
            await asyncio.gather(*self._workers, return_exceptions=True)
        if self._cancelled:
            return

        # 通知前端该消息的 TTS 分段已全部推送完毕
        await self._notify({
            "type": "tts_done",
            "data": self._with_event_data({"msg_id": self.msg_id, "created_at": time.time()})
        })
        self.completed.set()

        if self._merge_segments:
            self._merge_task = spawn_generation_task(self._finalize_merged_audio())
            if wait_for_merge:
                await self._merge_task

    async def _finalize_merged_audio(self):
        if self._cancelled:
            self._cleanup_owned_files()
            return
        safe_id = re.sub(r'[^a-zA-Z0-9_\-]', '', self.msg_id)
        if not safe_id:
            return
        expected = list(range(self._seq))
        if not expected:
            return
        paths = [self._segment_paths.get(seq) for seq in expected]
        if any(path is None or not path.exists() for path in paths):
            log.warning("TTS merge skipped for %s: missing one or more segments", self.msg_id)
            return

        merged_path = self._cache_dir / f"{safe_id}.mp3"
        try:
            await asyncio.to_thread(self._merge_mp3_files, paths, merged_path)
            if self._cancelled:
                self._cleanup_owned_files()
                return
            await self._notify({
                "type": "tts_merged",
                "data": self._with_event_data({
                    "msg_id": self.msg_id,
                    "url": f"{self._audio_url_prefix}/{safe_id}",
                    "created_at": time.time(),
                })
            })
            log.info("TTS merged audio ready: msg=%s segments=%d", self.msg_id, len(paths))
        except Exception as e:
            log.error("TTS merge failed for %s: %s", self.msg_id, e)
            return

        if self._delete_segments_after_seconds is not None:
            spawn_generation_task(self._delete_segments_later(paths, self._delete_segments_after_seconds))

    @staticmethod
    def _merge_mp3_files(paths: list[Path], merged_path: Path):
        tmp_path = merged_path.with_suffix(".tmp")
        with tmp_path.open("wb") as out:
            for path in paths:
                out.write(path.read_bytes())
        tmp_path.replace(merged_path)

    async def _delete_segments_later(self, paths: list[Path], delay_seconds: int):
        await asyncio.sleep(max(0, delay_seconds))
        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except OSError as e:
                log.warning("TTS delayed segment cleanup failed for %s: %s", path, e)

    async def _synthesize(self, text: str, seq: int, safe_id: str):
        """合成普通朗读；支持流式的线路在第一批音频到达后通知播放器。"""
        chunk_name = f"{safe_id}_s{seq}"
        try:
            if self._cancelled:
                return
            cache_path = self._cache_dir / f"{chunk_name}.mp3"
            async def notify_chunk():
                if self._cancelled:
                    return
                # 客户端可能已经收到分段，通知前就标记为不可自动重试。
                self._emitted_audio_segments += 1
                await self._notify({
                    "type": "tts_chunk",
                    "data": self._with_event_data({
                        "msg_id": self.msg_id, "seq": seq,
                        "url": f"{self._audio_url_prefix}/{chunk_name}",
                        "text": self._segment_texts.get(seq) or text, "created_at": time.time(),
                    }),
                })

            live_model = None
            if (self.voice.startswith("elevenlabs:") and (self._ws or self._sse_queue)
                    and self._audio_url_prefix == "/api/tts/audio"
                    and self._cache_dir.resolve() == TTS_CACHE_DIR.resolve()):
                from elevenlabs_tts import DIALOGUE_MODELS, dialogue_audio, model_for
                model = model_for()
                if model in DIALOGUE_MODELS:
                    live_model = model

            if live_model:
                from tts_live_audio import save_streamed_audio
                speech = _read_aloud_text(text)
                if not speech:
                    return
                voice_id = self.voice.removeprefix("elevenlabs:")
                await save_streamed_audio(cache_path, dialogue_audio(speech, voice_id, live_model), notify_chunk)
            else:
                audio_data = await _request_tts_audio(text, self.voice, seq=seq)
                if not audio_data or self._cancelled:
                    return
                cache_path.write_bytes(audio_data)
            self._segment_paths[seq] = cache_path
            if self._cancelled:
                self._cleanup_owned_files()
                return
            if self._cache_max_bytes and self._cache_dir.resolve() == TTS_CACHE_DIR.resolve():
                await asyncio.to_thread(cleanup_tts_cache_dir, self._cache_dir, self._cache_max_bytes, skip={cache_path})

            if not live_model:
                await notify_chunk()
            log.info("TTS chunk pushed: msg=%s seq=%d len=%d", self.msg_id, seq, len(text))

        except Exception as e:
            log.error("TTS 合成失败 seq=%d: %s", seq, e)
