"""ElevenLabs Agents 实时语音通话与 Custom LLM 回调路由。"""

from __future__ import annotations

import json
import time
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from config import SETTINGS, save_settings
from elevenlabs_agent import (
    ElevenLabsAgentError,
    agent_config_status,
    generate_llm_secret,
    list_agents,
    register_agent_session,
    request_conversation_token,
    resolve_session_conv_id,
    stream_private_voice_turn,
    verify_custom_llm_headers,
    ensure_private_conv_id,
)

router = APIRouter()


class AgentSessionRequest(BaseModel):
    conv_id: str = ""


class ChatCompletionRequest(BaseModel):
    model: str = "aionshome-voice"
    messages: list[dict[str, Any]] = Field(default_factory=list)
    stream: bool = True
    elevenlabs_extra_body: Optional[dict[str, Any]] = None
    extra_body: Optional[dict[str, Any]] = None


def _extract_last_user_text(messages: list[dict[str, Any]]) -> str:
    for item in reversed(messages or []):
        if not isinstance(item, dict) or item.get("role") != "user":
            continue
        content = item.get("content")
        if isinstance(content, str):
            text = content.strip()
            if text:
                return text
        elif isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    parts.append(str(part.get("text") or ""))
            text = " ".join(parts).strip()
            if text:
                return text
    return ""


@router.get("/api/voice/elevenlabs-agent/config")
async def get_elevenlabs_agent_config():
    return agent_config_status()


@router.get("/api/voice/elevenlabs-agent/agents")
async def get_elevenlabs_agents():
    try:
        return {"ok": True, "agents": await list_agents()}
    except ElevenLabsAgentError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/voice/elevenlabs-agent/rotate-secret")
async def rotate_elevenlabs_agent_secret():
    secret = generate_llm_secret()
    SETTINGS["elevenlabs_agent_llm_secret"] = secret
    save_settings(SETTINGS)
    return {"ok": True, "secret": secret}


@router.post("/api/voice/elevenlabs-agent/session")
async def create_elevenlabs_agent_session(body: AgentSessionRequest):
    status = agent_config_status()
    if not status["enabled"]:
        raise HTTPException(status_code=400, detail="ElevenLabs 实时语音通话尚未开启")
    if not status["configured"]:
        raise HTTPException(status_code=400, detail="请先在设置中填写 ElevenLabs API Key、Agent ID 和回调密钥")
    conv_id = await ensure_private_conv_id(body.conv_id)
    try:
        token = await request_conversation_token(status["agent_id"])
    except ElevenLabsAgentError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    session_id = register_agent_session(conv_id)
    return {
        "ok": True,
        "token": token,
        "agent_id": status["agent_id"],
        "conv_id": conv_id,
        "session_id": session_id,
    }


@router.post("/api/voice/elevenlabs-llm/chat/completions")
async def elevenlabs_custom_llm_completions(body: ChatCompletionRequest, request: Request):
    if not verify_custom_llm_headers(request.headers):
        raise HTTPException(status_code=401, detail="Invalid or disabled ElevenLabs Custom LLM secret")

    extra = body.elevenlabs_extra_body
    if not extra and isinstance(body.extra_body, dict):
        extra = body.extra_body.get("elevenlabs_extra_body") or body.extra_body
    conv_id = resolve_session_conv_id(extra)
    user_text = _extract_last_user_text(body.messages)
    completion_id = f"chatcmpl-el-{int(time.time() * 1000)}"
    created = int(time.time())
    model_name = body.model or "aionshome-voice"

    if not body.stream:
        parts = [chunk async for chunk in stream_private_voice_turn(conv_id, user_text)]
        return JSONResponse({
            "id": completion_id,
            "object": "chat.completion",
            "created": created,
            "model": model_name,
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": "".join(parts)},
                "finish_reason": "stop",
            }],
        })

    async def sse_stream():
        first_chunk = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model_name,
            "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
        }
        yield f"data: {json.dumps(first_chunk, ensure_ascii=False)}\n\n"

        async for chunk in stream_private_voice_turn(conv_id, user_text):
            payload = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model_name,
                "choices": [{"index": 0, "delta": {"content": chunk}, "finish_reason": None}],
            }
            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

        end_chunk = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model_name,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        }
        yield f"data: {json.dumps(end_chunk, ensure_ascii=False)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        sse_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
