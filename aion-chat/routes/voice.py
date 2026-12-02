"""
语音唤醒路由：开关控制 + 状态查询 + AI说话通知 + 远程ASR
"""

import asyncio
from typing import Optional

from fastapi import APIRouter, UploadFile, File
from pydantic import BaseModel, Field
from voice import voice
from asr import transcribe_audio
from tts import ack_message_tts_played, interrupt_message_tts
from voice_call_context import normalize_unheard_segments, record_interrupted_speech
from voice_prosody import analyze_prosody

router = APIRouter()


class VoiceToggle(BaseModel):
    enabled: bool
    wake_word: str = "老公"


class AISpeakingNotify(BaseModel):
    speaking: bool


class VoiceInterruptRequest(BaseModel):
    surface: str = ""
    target_id: str = ""
    msg_id: str = ""
    played_seq: Optional[int] = None
    unheard_segments: list[str] = Field(default_factory=list)


class VoiceTtsAckRequest(BaseModel):
    msg_id: str
    seq: int


@router.get("/api/voice/status")
async def voice_status():
    return {
        "enabled": voice.enabled,
        "in_call": voice.in_call,
        "ai_speaking": voice.ai_speaking,
        "wake_word": voice.wake_word,
    }


@router.post("/api/voice/toggle")
async def voice_toggle(body: VoiceToggle):
    if body.enabled:
        voice.start(body.wake_word)
    else:
        voice.stop()
    return {"ok": True, "enabled": voice.enabled}


@router.post("/api/voice/ai-speaking")
async def voice_ai_speaking(body: AISpeakingNotify):
    """前端通知：AI TTS 播放状态"""
    voice.notify_ai_speaking(body.speaking)
    return {"ok": True}


@router.post("/api/voice/cam-check-start")
async def voice_cam_check_start():
    """前端通知：AI 触发了 CAM_CHECK"""
    voice.notify_cam_check_start()
    return {"ok": True}


@router.post("/api/voice/remote-asr")
async def remote_asr(file: UploadFile = File(...)):
    """远程 ASR：手机端录音使用设置中选择的识别接口。"""
    content = await file.read()
    print(f"[RemoteASR] Received {len(content)} bytes, filename={file.filename}")
    try:
        text = await transcribe_audio(content, file.filename or 'audio.wav', file.content_type or 'audio/wav', timeout=15)
    except Exception as e:
        print(f"[RemoteASR] Error: {e}")
        return {"text": "", "prosody": {}, "error": str(e)}
    prosody = {}
    if text.strip():
        try:
            prosody = await asyncio.to_thread(analyze_prosody, content, text=text)
        except Exception:
            pass
    return {"text": text, "prosody": prosody}


@router.post("/api/voice/interrupt")
async def voice_interrupt(body: VoiceInterruptRequest):
    msg_id = body.msg_id.strip()
    backend_unheard = interrupt_message_tts(msg_id, played_seq=body.played_seq) if msg_id else []
    merged = normalize_unheard_segments(body.unheard_segments + backend_unheard)
    if body.surface in ("private", "chatroom") and body.target_id.strip() and merged:
        record_interrupted_speech(body.surface, body.target_id, msg_id=msg_id, unheard_segments=merged)
    return {"ok": True, "cancelled": bool(msg_id), "recorded_unheard": len(merged)}


@router.post("/api/voice/tts-ack")
async def voice_tts_ack(body: VoiceTtsAckRequest):
    acked = body.seq >= 0 and ack_message_tts_played(body.msg_id.strip(), body.seq)
    return {"ok": True, "acked": acked}


@router.post("/api/voice/transcribe")
async def transcribe_voice_message(file: UploadFile = File(...)):
    """语音消息转写：与通话、本机唤醒共用 ASR 配置。"""
    content = await file.read()
    mime = file.content_type or "audio/webm"
    print(f"[VoiceTranscribe] Received {len(content)} bytes, mime={mime}")
    try:
        text = await transcribe_audio(content, file.filename or 'voice.webm', mime)
        return {"text": text}
    except Exception as e:
        print(f"[VoiceTranscribe] Error: {e}")
        return {"text": "", "error": str(e)}
