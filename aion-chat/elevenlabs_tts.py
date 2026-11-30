"""ElevenLabs provider; MP3 output shares the existing TTS queues and cache."""
import asyncio
import base64
import binascii
import json
import re
import urllib.request

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from config import SETTINGS, get_key

VOICE_PREFIX = "elevenlabs:"
DEFAULT_MODEL = "eleven_v4"
DIALOGUE_MODELS = {DEFAULT_MODEL, "eleven_v4_turbo"}
MODELS = DIALOGUE_MODELS | {"eleven_v3"}
READ_MODEL_FIELD = "elevenlabs_tts_model"
EXPRESSIVE_MODEL_FIELD = "elevenlabs_expressive_model"
API = "https://api.elevenlabs.io"


def client():
    # Windows desktop proxies may live in Internet Settings rather than env vars.
    proxy = urllib.request.getproxies().get("https")
    return httpx.AsyncClient(timeout=90, proxy=proxy or None)


def voice_for(sender):
    return str(SETTINGS.get(f"elevenlabs_{sender}_voice_id") or "").strip()


def model_for(*, expressive=False, settings=None):
    config = SETTINGS if settings is None else settings
    read_model = config.get(READ_MODEL_FIELD) or DEFAULT_MODEL
    # 升级前两边共用一项；独立保存之前保留原先的声音选择。
    selected = (config.get(EXPRESSIVE_MODEL_FIELD) or read_model) if expressive else read_model
    return selected if selected in MODELS else DEFAULT_MODEL


def _audio_key(voice_id):
    key = get_key("elevenlabs")
    if not key or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", voice_id):
        raise ValueError("请先在设置中配置 ElevenLabs Key 和音色")
    return key


async def dialogue_audio(text: str, voice_id: str, model: str):
    """单段台词使用一条连接，收到上游音频就交付，不重试付费请求。"""
    if model not in DIALOGUE_MODELS:
        raise ValueError("ElevenLabs 流式模型无效")
    key = _audio_key(voice_id)
    url = (f"wss://api.elevenlabs.io/v1/text-to-dialogue/stream-input"
           f"?model_id={model}&output_format=mp3_44100_128")
    try:
        async with asyncio.timeout(180), connect(
            url, additional_headers={"xi-api-key": key},
            proxy=urllib.request.getproxies().get("https") or True,
            close_timeout=3, max_size=4 * 1024 * 1024,
        ) as socket:
            await socket.send(json.dumps({"voices": [voice_id]}))
            await socket.send(json.dumps({"inputs": [{"text": text, "voice_id": voice_id}]}))
            # 官方协议会先输出剩余音频，再发送 is_final；短句也不必等够缓冲字数。
            await socket.send(json.dumps({"close_socket": True}))
            received_audio = False
            while True:
                frame = json.loads(await socket.recv())
                if not isinstance(frame, dict) or frame.get("error"):
                    raise RuntimeError("ElevenLabs 未能合成语音，请检查 Key、额度和音色权限")
                if frame.get("audio"):
                    chunk = base64.b64decode(frame["audio"], validate=True)
                    if chunk:
                        received_audio = True
                        yield chunk
                if frame.get("is_final") is True:
                    if not received_audio:
                        raise RuntimeError("ElevenLabs 未返回有效音频")
                    return
    except (WebSocketException, TimeoutError, OSError, json.JSONDecodeError, binascii.Error, TypeError):
        raise RuntimeError("ElevenLabs 连接或音频流中断，请先检查官方用量再重试") from None


async def request_audio(text: str, voice_id: str, *, model: str | None = None) -> bytes:
    model = model or model_for()
    if model not in MODELS:
        raise ValueError("ElevenLabs 模型无效")
    if model in DIALOGUE_MODELS:
        # 手动合成等只接受完整文件的调用方，复用同一套 WebSocket 请求。
        return b"".join([chunk async for chunk in dialogue_audio(text, voice_id, model)])
    key = _audio_key(voice_id)
    try:
        async with client() as conn:
            response = await conn.post(
                f"{API}/v1/text-to-speech/{voice_id}",
                params={"output_format": "mp3_44100_128"},
                headers={"xi-api-key": key},
                json={"text": text, "model_id": model},
            )
        if response.status_code != 200:
            raise RuntimeError(f"ElevenLabs HTTP {response.status_code}，请检查 Key、额度和音色权限")
        if not response.content or not response.headers.get("content-type", "").startswith(("audio/", "application/octet-stream")):
            raise RuntimeError("ElevenLabs 未返回有效音频")
        return response.content
    except httpx.HTTPError:
        # A lost response can still be billed. Never automatically retry.
        raise RuntimeError("ElevenLabs 连接失败或超时，请先检查官方用量再重试") from None


async def list_voices() -> list[dict]:
    key = get_key("elevenlabs")
    if not key:
        return []
    voices, tokens = {}, set()
    params = {"page_size": 100, "include_total_count": "false"}
    try:
        async with asyncio.timeout(35):
            async with client() as conn:
                while True:
                    response = await conn.get(f"{API}/v2/voices", headers={"xi-api-key": key}, params=params)
                    if response.status_code != 200:
                        raise RuntimeError(f"ElevenLabs 音色列表 HTTP {response.status_code}")
                    data = response.json()
                    for voice in data.get("voices", []):
                        voice_id = voice.get("voice_id")
                        if voice_id:
                            voices[voice_id] = {"uri": VOICE_PREFIX + voice_id,
                                "customName": voice.get("name") or voice_id, "provider": "elevenlabs"}
                    if not data.get("has_more"):
                        return list(voices.values())
                    token = data.get("next_page_token")
                    if not token or token in tokens:
                        raise RuntimeError("ElevenLabs 音色分页不完整，请重新加载")
                    tokens.add(token)
                    params["next_page_token"] = token
    except (httpx.HTTPError, TimeoutError, ValueError):
        raise RuntimeError("ElevenLabs 音色列表暂时不可用，请检查网络和 Key 权限") from None
