"""通用人格测试窗口 HTTP / SSE 路由（岚与 Lumi 共用同一套实验核心接口）。"""
from __future__ import annotations

import json
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

import persona_lab_adapters  # noqa: F401 - 确保内置人格适配器完成注册
from persona_lab_core import (
    cancel_lab_generation,
    clone_lab_window,
    create_lab_window,
    delete_lab_window,
    get_lab_window,
    get_model_lab_capabilities,
    get_persona_adapter,
    get_window_usage_summary,
    is_lab_generating,
    list_lab_logs,
    list_lab_messages,
    list_lab_models,
    list_lab_windows,
    list_persona_adapters,
    regenerate_lab_last_turn_stream,
    rename_lab_window,
    run_lab_turn_stream,
    update_lab_window_config,
)

router = APIRouter(prefix="/api/persona-lab", tags=["persona-lab"])


class CreateWindowBody(BaseModel):
    persona_id: str = Field(..., min_length=1, max_length=64)
    title: str = Field(default="", max_length=100)
    config_overrides: dict[str, Any] = Field(default_factory=dict)


class UpdateConfigBody(BaseModel):
    config_overrides: dict[str, Any] = Field(default_factory=dict)


class RenameWindowBody(BaseModel):
    title: str = Field(..., min_length=1, max_length=100)


class CloneWindowBody(BaseModel):
    title: str = Field(default="", max_length=100)
    config_overrides: dict[str, Any] = Field(default_factory=dict)


class SendLabMessageBody(BaseModel):
    content: str = Field(..., min_length=1, max_length=40000)


@router.get("/personas")
async def api_list_personas():
    return {
        "personas": list_persona_adapters(),
        "models": list_lab_models(),
    }


@router.get("/models")
async def api_list_models():
    return {"models": list_lab_models()}


@router.get("/models/{model_key}/capabilities")
async def api_model_capabilities(model_key: str):
    return get_model_lab_capabilities(model_key)


@router.get("/windows")
async def api_list_windows(persona_id: Optional[str] = Query(default=None)):
    if persona_id:
        try:
            get_persona_adapter(persona_id)
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    windows = await list_lab_windows(persona_id=persona_id)
    for w in windows:
        w["is_generating"] = is_lab_generating(w["id"])
    return {"windows": windows}


@router.post("/windows")
async def api_create_window(body: CreateWindowBody):
    try:
        window = await create_lab_window(
            body.persona_id,
            title=body.title,
            config_overrides=body.config_overrides,
        )
    except KeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"window": window}


@router.get("/windows/{window_id}")
async def api_get_window(window_id: str):
    window = await get_lab_window(window_id)
    if not window:
        raise HTTPException(status_code=404, detail="测试窗口不存在")
    adapter = get_persona_adapter(window["persona_id"])
    window["is_generating"] = is_lab_generating(window_id)
    usage_summary = await get_window_usage_summary(window_id)
    return {
        "window": window,
        "display_name": adapter.get_display_name(),
        "formal_config": adapter.get_formal_config(),
        "usage_summary": usage_summary,
    }


@router.put("/windows/{window_id}/config")
async def api_update_config(window_id: str, body: UpdateConfigBody):
    try:
        window = await update_lab_window_config(window_id, body.config_overrides)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"window": window}


@router.put("/windows/{window_id}/title")
async def api_rename_window(window_id: str, body: RenameWindowBody):
    try:
        window = await rename_lab_window(window_id, body.title)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"window": window}


@router.post("/windows/{window_id}/clone")
async def api_clone_window(window_id: str, body: CloneWindowBody):
    try:
        window = await clone_lab_window(
            window_id,
            title=body.title,
            config_overrides=body.config_overrides,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"window": window}


@router.delete("/windows/{window_id}")
async def api_delete_window(window_id: str):
    deleted = await delete_lab_window(window_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="测试窗口不存在")
    return {"ok": True}


@router.get("/windows/{window_id}/messages")
async def api_list_messages(
    window_id: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
):
    window = await get_lab_window(window_id)
    if not window:
        raise HTTPException(status_code=404, detail="测试窗口不存在")
    messages = await list_lab_messages(window_id, offset=offset, limit=limit)
    return {
        "window_id": window_id,
        "messages": messages,
        "total": window.get("message_count", len(messages)),
    }


@router.get("/windows/{window_id}/logs")
async def api_list_logs(window_id: str, limit: int = Query(default=100, ge=1, le=300)):
    window = await get_lab_window(window_id)
    if not window:
        raise HTTPException(status_code=404, detail="测试窗口不存在")
    logs = await list_lab_logs(window_id, limit=limit)
    usage_summary = await get_window_usage_summary(window_id)
    return {
        "window_id": window_id,
        "logs": logs,
        "usage_summary": usage_summary,
    }


def _sse_pack(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


@router.post("/windows/{window_id}/messages/stream")
async def api_send_message_stream(window_id: str, body: SendLabMessageBody):
    window = await get_lab_window(window_id)
    if not window:
        raise HTTPException(status_code=404, detail="测试窗口不存在")

    async def _gen():
        try:
            async for ev in run_lab_turn_stream(window_id, body.content, source="human"):
                yield _sse_pack(ev)
        except ValueError as exc:
            yield _sse_pack({"type": "error", "error": str(exc)})
        except Exception as exc:
            yield _sse_pack({"type": "error", "error": str(exc)})

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/windows/{window_id}/regenerate/stream")
async def api_regenerate_stream(window_id: str):
    window = await get_lab_window(window_id)
    if not window:
        raise HTTPException(status_code=404, detail="测试窗口不存在")

    async def _gen():
        try:
            async for ev in regenerate_lab_last_turn_stream(window_id):
                yield _sse_pack(ev)
        except ValueError as exc:
            yield _sse_pack({"type": "error", "error": str(exc)})
        except Exception as exc:
            yield _sse_pack({"type": "error", "error": str(exc)})

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/windows/{window_id}/abort")
async def api_abort_generation(window_id: str):
    window = await get_lab_window(window_id)
    if not window:
        raise HTTPException(status_code=404, detail="测试窗口不存在")
    cancelled = cancel_lab_generation(window_id)
    return {"ok": True, "cancelled": cancelled}
