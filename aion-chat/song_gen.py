"""
ElevenLabs 歌曲生成。
"""

import re
from uuid import uuid4

import httpx

from config import get_key, SONGS_DIR
from system_logs import logged_ai_call, record_generation_params, record_runtime_info, update_runtime_info

SONG_CMD_PATTERN = re.compile(r"\[SONG\]\s*([\s\S]*?)\s*\[/SONG\]", re.IGNORECASE)
SONG_VISIBLE_SECTION_PATTERN = re.compile(
    r"(?im)^\s*\[(?:Intro|Verse|Pre[- ]?Chorus|Chorus|Hook|Post[- ]?Chorus|Bridge|Final Chorus|Outro|"
    r"主歌|副歌|预副歌|桥段|间奏|尾声|前奏)[^\]]*\]\s*$"
)
SONG_GEN_MODEL = "music_v2_5"
SONG_GEN_URL = "https://api.elevenlabs.io/v1/music"
SONG_GEN_TIMEOUT = 300


def build_song_gen_ability_text(user_name: str) -> str:
    return (
        f"[SONG]...[/SONG] - When {user_name} explicitly asks you to write, compose, or generate a song, "
        "reply outside the block only with a brief acknowledgement and the song title; do not put full lyrics outside the block. "
        "Then append exactly one [SONG] block for the local music generator. "
        "The block must contain a complete English music-generation prompt, including title, genre/style, mood, tempo or BPM if known, "
        "duration target, singer/vocal style, instrumentation notes, production notes, and a Lyrics section. "
        "Always include a Singer/Vocal line. Infer it from the request and make it explicit, such as male baritone, male bass, "
        "male tenor, female alto, female mezzo-soprano, female soprano, duet, choir, spoken vocal, or instrumental only. "
        "If the user asks for a male singer or writes from a male-singer point of view, specify a male vocal range and avoid female vocals. "
        "If the user asks for a female singer, specify a suitable female vocal range and avoid male vocals. "
        "Use this lyrics format inside the block: Lyrics:\\n[Verse 1]\\n...\\n[Pre-Chorus]\\n...\\n[Chorus]\\n...\\n[Verse 2]\\n...\\n[Bridge]\\n...\\n[Final Chorus]\\n...\\n[Outro]\\n... "
        "Omit sections that do not fit the song, but keep bracketed section labels. "
        "Do not request a specific real artist's voice or copy copyrighted lyrics. "
        "If the user asks for instrumental music, write 'Instrumental only, no vocals' and omit the Lyrics section. "
        "The lyrics should be visible later in the generated song player, not as ordinary chat text. "
        "Example block format: [SONG]\\nTitle: ...\\nStyle: dream pop, warm synths\\nSinger/Vocal: male baritone, intimate Mandarin vocal\\nDuration: about 2 minutes\\nPrompt: Create a complete song...\\nLyrics:\\n[Verse 1]\\n...\\n[Chorus]\\n...\\n[/SONG]"
    )


def clean_song_visible_reply(text: str) -> str:
    """Keep lyrics inside the generated song player instead of the chat bubble."""
    raw = (text or "").strip()
    if not raw:
        return ""
    match = SONG_VISIBLE_SECTION_PATTERN.search(raw)
    if not match:
        return raw
    intro = raw[:match.start()].strip()
    return intro or "歌已经写好，正在生成音频。"


def _extract_title(prompt: str) -> str:
    match = re.search(r"^\s*Title\s*:\s*(.+?)\s*$", prompt or "", re.IGNORECASE | re.MULTILINE)
    if not match:
        return ""
    return match.group(1).strip().strip('"')


def _extract_lyrics(prompt: str) -> str:
    match = re.search(r"^\s*Lyrics\s*:\s*([\s\S]+)$", prompt or "", re.IGNORECASE | re.MULTILINE)
    if not match:
        return ""
    lyrics = match.group(1).strip()
    lyrics = re.sub(r"\n\s*(?:Prompt|Production notes?|Style|Duration|Tempo|BPM|Mood)\s*:\s*[\s\S]*$", "", lyrics, flags=re.IGNORECASE)
    return lyrics.strip()


def _duration_ms(prompt: str) -> int | None:
    match = re.search(r"^\s*Duration\s*:\s*([^\r\n]+)", prompt, re.I | re.M)
    if not match:
        return None
    duration = match.group(1)
    clock = re.search(r"\b(\d{1,3}):([0-5]\d)\b", duration)
    if clock:
        seconds = int(clock[1]) * 60 + int(clock[2])
    else:
        amount = re.search(r"\b(\d{1,5}(?:\.\d{1,3})?)\s*(min(?:ute)?s?|sec(?:ond)?s?|m|s)\b", duration, re.I)
        if not amount:
            return None
        seconds = float(amount[1]) * (60 if amount[2].lower().startswith("m") else 1)
    return max(3000, min(round(seconds * 1000), 600000))


class SongGenerationError(RuntimeError):
    """仅包含可安全写入系统日志的错误信息。"""


@logged_ai_call("song", model=lambda: SONG_GEN_MODEL)
async def _generate_song_file(song_request: str) -> str:
    # 不把歌词或原始请求、响应写入这条 API 调用日志。
    record_runtime_info(
        provider="elevenlabs",
        model_id=SONG_GEN_MODEL,
        endpoint=SONG_GEN_URL,
        api_interface="elevenlabs_music_compose",
    )
    api_key = get_key("elevenlabs").strip()
    if not api_key:
        raise SongGenerationError("未配置 ElevenLabs API Key")
    if not song_request:
        raise SongGenerationError("歌曲生成提示词为空")
    if len(song_request) > 4100:
        raise SongGenerationError("歌曲提示词超出 ElevenLabs 的 4100 字符限制")

    directions, *lyrics = re.split(r"^\s*Lyrics\s*:", song_request, maxsplit=1, flags=re.I | re.M)
    payload = {"model_id": SONG_GEN_MODEL, "prompt": song_request}
    duration = _duration_ms(directions)
    if duration is not None:
        payload["music_length_ms"] = duration
    if not any(part.strip() for part in lyrics) and re.search(r"\binstrumental only\b|\bno vocals\b", directions, re.I):
        payload["force_instrumental"] = True
    record_generation_params(
        actual_sent={key: value for key, value in payload.items() if key != "prompt"},
        unsupported=("reasoning_effort",),
    )
    headers = {"xi-api-key": api_key, "Accept": "audio/mpeg"}

    try:
        async with httpx.AsyncClient(timeout=SONG_GEN_TIMEOUT) as client:
            response = await client.post(SONG_GEN_URL, headers=headers, json=payload)
            response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        hint = {
            401: "检查 API Key 是否有效、是否允许访问 Music",
            403: "检查 API Key 或账号的 Music 权限",
            422: "歌曲请求格式或参数不符合接口要求",
            429: "检查 ElevenLabs 额度或调用频率",
        }.get(status)
        if hint is None and 500 <= status < 600:
            hint = "ElevenLabs 服务端异常"
        raise SongGenerationError(f"ElevenLabs 返回 HTTP {status}" + (f"：{hint}" if hint else "")) from None
    except httpx.TimeoutException:
        raise SongGenerationError("ElevenLabs 歌曲请求超时") from None
    except httpx.RequestError:
        raise SongGenerationError("连接 ElevenLabs 音乐接口失败") from None

    audio = response.content
    mime = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    has_mp3_header = audio.startswith(b"ID3") or (len(audio) >= 2 and audio[0] == 0xFF and audio[1] & 0xE0 == 0xE0)
    if not has_mp3_header or mime not in ("audio/mpeg", "audio/mp3", "application/octet-stream"):
        raise SongGenerationError("ElevenLabs 没有返回可用的 MP3 音频")
    update_runtime_info({"response_id": response.headers.get("song-id") or response.headers.get("request-id")})

    filename = f"song_gen_{uuid4().hex}.mp3"
    try:
        (SONGS_DIR / filename).write_bytes(audio)
    except OSError:
        raise SongGenerationError("音频生成成功，但无法保存到小家") from None
    return filename


async def generate_song(prompt: str) -> dict | None:
    prompt = (prompt or "").strip()
    try:
        filename = await _generate_song_file(prompt)
    except SongGenerationError:
        # 保留现有失败分支（包括自主写歌的愿望保留与通知）。
        return None
    return {
        "filename": filename,
        "url": f"/songs/{filename}",
        "mime_type": "audio/mpeg",
        "model": SONG_GEN_MODEL,
        "title": _extract_title(prompt),
        "lyrics": _extract_lyrics(prompt),
        "prompt": prompt,
        "text": "",
    }
