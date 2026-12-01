"""ElevenLabs provider; MP3 output shares the existing TTS queues and cache."""
import asyncio
import base64
import binascii
import json
import logging
import re
import urllib.request

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, ConnectionClosedOK, InvalidStatus, WebSocketException

from config import SETTINGS, get_key

log = logging.getLogger(__name__)


class ElevenLabsError(RuntimeError):
    """面向用户的 ElevenLabs 合成或接口错误，不自动重试。"""

VOICE_PREFIX = "elevenlabs:"
DEFAULT_MODEL = "eleven_v4"
WEBSOCKET_ONLY_MODELS = {"eleven_v4_turbo"}
DIALOGUE_MODELS = {DEFAULT_MODEL} | WEBSOCKET_ONLY_MODELS
MODELS = DIALOGUE_MODELS | {"eleven_v3"}
READ_MODEL_FIELD = "elevenlabs_tts_model"
EXPRESSIVE_MODEL_FIELD = "elevenlabs_expressive_model"
API = "https://api.elevenlabs.io"


def _is_non_retryable_ws_status(exc: BaseException) -> bool:
    if not isinstance(exc, InvalidStatus):
        return False
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return isinstance(status, int) and 400 <= status < 500


def _ws_error_detail(exc: BaseException) -> str:
    name = type(exc).__name__
    if isinstance(exc, InvalidStatus):
        status = getattr(getattr(exc, "response", None), "status_code", None)
        return f"{name}(status={status})"
    if isinstance(exc, ConnectionClosed):
        frame = exc.rcvd or exc.sent
        code = getattr(frame, "code", None)
        reason = str(getattr(frame, "reason", "") or "")[:120]
        return f"{name}(code={code}, reason={reason})"
    detail = str(exc).strip()[:160]
    return f"{name}: {detail}" if detail else name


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


def _prepare_dialogue_text(text: str) -> str:
    """避免 ElevenLabs WebSocket 按空格切块时把开头表演标签单独切成空台词。"""
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    # 表演标签后紧跟中日韩文字时去掉中间空格，防止服务端恰好在 `]` 后切块。
    cleaned = re.sub(r"\]\s+(?=[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af])", "]", cleaned)
    # 按官方实时对话示例在末尾补一个空格，让最后一段完整台词随本次一起刷出，不被误判为未完单词。
    return cleaned + " "


async def dialogue_audio(text: str, voice_id: str, model: str):
    """单段台词使用一条连接，收到上游音频就交付，仅握手失败可重试一次。"""
    if model not in DIALOGUE_MODELS:
        raise ValueError("ElevenLabs 流式模型无效")
    key = _audio_key(voice_id)
    payload_text = _prepare_dialogue_text(text)
    if not payload_text:
        raise ValueError("缺少可合成的台词")
    url = (f"wss://api.elevenlabs.io/v1/text-to-dialogue/stream-input"
           f"?model_id={model}&output_format=mp3_44100_128")
    received_audio = False
    audio_bytes = 0
    phase = "connect"
    sent_payload = False
    try:
        async with asyncio.timeout(180):
            for attempt in range(2):
                phase = "connect"
                try:
                    async with connect(
                        url, additional_headers={"xi-api-key": key},
                        proxy=urllib.request.getproxies().get("https") or True,
                        open_timeout=30, ping_interval=None, compression=None,
                        close_timeout=3, max_size=4 * 1024 * 1024,
                    ) as socket:
                        phase = "send"
                        sent_payload = True
                        await socket.send(json.dumps({"voices": [voice_id]}))
                        await socket.send(json.dumps({"inputs": [{"text": payload_text, "voice_id": voice_id}]}))
                        # 官方协议会先输出剩余音频，再发送 is_final；短句也不必等够缓冲字数。
                        await socket.send(json.dumps({"close_socket": True}))
                        phase = "recv"
                        while True:
                            try:
                                raw = await socket.recv()
                            except ConnectionClosedOK:
                                if received_audio:
                                    return
                                log.warning(
                                    "ElevenLabs WebSocket closed cleanly without audio: model=%s phase=%s",
                                    model, phase,
                                )
                                raise ElevenLabsError("ElevenLabs 未返回有效音频") from None
                            frame = json.loads(raw)
                            if not isinstance(frame, dict) or frame.get("error"):
                                err_info = {
                                    k: str(frame.get(k))[:200]
                                    for k in ("error", "message", "code")
                                    if frame.get(k) is not None
                                } if isinstance(frame, dict) else type(frame).__name__
                                log.warning("ElevenLabs WebSocket error frame: model=%s detail=%s", model, err_info)
                                err_code = str(frame.get("error") or "").strip() if isinstance(frame, dict) else ""
                                if err_code == "input_text_empty":
                                    raise ElevenLabsError("ElevenLabs 判定台词为空，请检查台词和表演标签")
                                if err_code:
                                    raise ElevenLabsError(f"ElevenLabs 未能合成语音（{err_code[:40]}），请检查 Key、额度和音色权限")
                                raise ElevenLabsError("ElevenLabs 未能合成语音，请检查 Key、额度和音色权限")
                            if frame.get("audio"):
                                chunk = base64.b64decode(frame["audio"], validate=True)
                                if chunk:
                                    received_audio = True
                                    audio_bytes += len(chunk)
                                    yield chunk
                            if frame.get("is_final") is True or frame.get("isFinal") is True:
                                if not received_audio:
                                    log.warning("ElevenLabs WebSocket final frame without audio: model=%s", model)
                                    raise ElevenLabsError("ElevenLabs 未返回有效音频")
                                return
                except (WebSocketException, TimeoutError, OSError) as exc:
                    if not sent_payload and attempt == 0 and not _is_non_retryable_ws_status(exc):
                        log.warning(
                            "ElevenLabs WebSocket handshake failed, retrying once: model=%s detail=%s",
                            model, _ws_error_detail(exc),
                        )
                        await asyncio.sleep(0.5)
                        continue
                    raise
    except (WebSocketException, TimeoutError, OSError, json.JSONDecodeError, binascii.Error, TypeError) as exc:
        log.warning(
            "ElevenLabs WebSocket failed: model=%s phase=%s received_audio=%s bytes=%d detail=%s",
            model, phase, received_audio, audio_bytes, _ws_error_detail(exc),
        )
        raise ElevenLabsError("ElevenLabs 连接或音频流中断，请先检查官方用量再重试") from None


async def request_audio(text: str, voice_id: str, *, model: str | None = None) -> bytes:
    model = model or model_for()
    if model not in MODELS:
        raise ValueError("ElevenLabs 模型无效")
    if model in WEBSOCKET_ONLY_MODELS:
        # Eleven v4 Turbo 官方仅通过 Text-to-Dialogue WebSocket 提供，走加固后的流式连接。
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
            detail = ""
            try:
                payload = response.json()
                if isinstance(payload, dict) and payload.get("detail") is not None:
                    detail = str(payload.get("detail"))[:200]
            except ValueError:
                pass
            log.warning("ElevenLabs HTTP failed: model=%s status=%s detail=%s", model, response.status_code, detail)
            raise ElevenLabsError(f"ElevenLabs HTTP {response.status_code}，请检查 Key、额度和音色权限")
        if not response.content or not response.headers.get("content-type", "").startswith(("audio/", "application/octet-stream")):
            log.warning(
                "ElevenLabs HTTP invalid audio: model=%s content_type=%s bytes=%d",
                model, response.headers.get("content-type", ""), len(response.content or b""),
            )
            raise ElevenLabsError("ElevenLabs 未返回有效音频")
        return response.content
    except httpx.HTTPError as exc:
        # A lost response can still be billed. Never automatically retry.
        log.warning("ElevenLabs HTTP transport failed: model=%s exc=%s detail=%s", model, type(exc).__name__, str(exc)[:160])
        raise ElevenLabsError("ElevenLabs 连接失败或超时，请先检查官方用量再重试") from None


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
                        raise ElevenLabsError(f"ElevenLabs 音色列表 HTTP {response.status_code}")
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
                        raise ElevenLabsError("ElevenLabs 音色分页不完整，请重新加载")
                    tokens.add(token)
                    params["next_page_token"] = token
    except (httpx.HTTPError, TimeoutError, ValueError):
        raise ElevenLabsError("ElevenLabs 音色列表暂时不可用，请检查网络和 Key 权限") from None
