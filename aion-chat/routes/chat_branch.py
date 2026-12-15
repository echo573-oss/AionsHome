"""通用历史聊天分支 HTTP API（前端与具备权限的 Agent 统一调用）。

接口一览：
- GET  /api/chat-branch/targets                          查询当前支持的分支目标类型
- GET  /api/chat-branch/sources                          查询岚/Lumi 正式私聊窗口列表（只读）
- GET  /api/chat-branch/sources/{window_id}/messages     分页或按关键词查询正式私聊消息（只读）
- POST /api/chat-branch                                  从指定正式私聊消息创建分支窗口
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from chat_branching import (
    MAX_HISTORY_LIMIT,
    MIN_HISTORY_LIMIT,
    create_chat_branch,
    list_branch_targets,
    list_formal_private_messages,
    list_formal_private_windows,
)

router = APIRouter(prefix="/api/chat-branch", tags=["chat-branch"])


class CreateChatBranchBody(BaseModel):
    persona_id: str = Field(..., min_length=1, max_length=32)
    source_window_id: str = Field(..., min_length=1, max_length=128)
    source_message_id: str = Field(..., min_length=1, max_length=128)
    target_type: str = Field(default="persona_lab", min_length=1, max_length=32)
    title: str = Field(default="", max_length=100)
    history_limit: Optional[int] = Field(default=None, ge=MIN_HISTORY_LIMIT, le=MAX_HISTORY_LIMIT)
    config_overrides: dict[str, Any] = Field(default_factory=dict)
    trigger_reply: bool = Field(default=False)


@router.get("/targets")
async def api_list_branch_targets():
    return {"targets": list_branch_targets()}


@router.get("/sources")
async def api_list_branch_sources(
    persona_id: str = Query(..., min_length=1, max_length=32),
    query: str = Query(default="", max_length=200),
    limit: int = Query(default=20, ge=1, le=50),
):
    try:
        sources = await list_formal_private_windows(persona_id, query=query, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"persona_id": persona_id.strip().lower(), "sources": sources}


@router.get("/sources/{window_id}/messages")
async def api_list_branch_source_messages(
    window_id: str,
    persona_id: str = Query(..., min_length=1, max_length=32),
    query: str = Query(default="", max_length=200),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
):
    try:
        return await list_formal_private_messages(
            persona_id,
            window_id,
            query=query,
            offset=offset,
            limit=limit,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("")
async def api_create_chat_branch(body: CreateChatBranchBody):
    try:
        return await create_chat_branch(
            body.persona_id,
            body.source_window_id,
            body.source_message_id,
            target_type=body.target_type,
            title=body.title,
            history_limit=body.history_limit,
            config_overrides=body.config_overrides,
            trigger_reply=body.trigger_reply,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
