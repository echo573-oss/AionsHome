"""主题记忆整理接口（主库与聊天室共用，强制作用域隔离）。"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from memory_topics import (
    ConflictError,
    commit_topic_consolidation,
    create_topic,
    delete_topic,
    dismiss_topic_inbox_items,
    get_topic_detail,
    list_topics,
    mark_historical_scanned,
    preview_topic_consolidation,
    scan_historical_candidates,
    undo_topic_card,
    update_topic,
)

router = APIRouter(prefix="/api/memory-topics")
Store = Literal["main", "chatroom"]


class TopicCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    mode: Literal["collection", "thought"] = "collection"
    scope_mode: Literal["shared_per_store", "main", "chatroom", "personal"] = "shared_per_store"
    description: str = Field(default="", max_length=400)
    compression_enabled: bool = True


class TopicUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=400)
    scope_mode: Literal["shared_per_store", "main", "chatroom", "personal"] | None = None
    compression_enabled: bool | None = None
    enabled: bool | None = None


class ScanHistoryRequest(BaseModel):
    store: Store
    query: str = Field(default="", max_length=200)
    limit: int = Field(default=30, ge=1, le=40)
    include_scanned: bool = False
    before_ts: float | None = None
    before_id: str | None = Field(default=None, max_length=128)
    exclude_ids: list[str] = Field(default_factory=list, max_length=200)


class MarkScannedRequest(BaseModel):
    store: Store
    source_ids: list[str] = Field(min_length=1, max_length=100)


class PreviewConsolidateRequest(BaseModel):
    store: Store
    memory_ids: list[str] = Field(default_factory=list, max_length=60)
    inbox_link_ids: list[str] = Field(default_factory=list, max_length=60)
    title: str | None = Field(default=None, max_length=120)
    summary: str | None = Field(default=None, max_length=12000)


class CommitConsolidateRequest(BaseModel):
    store: Store
    title: str = Field(min_length=1, max_length=120)
    summary: str = Field(min_length=1, max_length=12000)
    keywords: list[str] = Field(default_factory=list, max_length=24)
    memory_ids: list[str] = Field(default_factory=list, max_length=60)
    inbox_link_ids: list[str] = Field(default_factory=list, max_length=60)
    mark_scanned_ids: list[str] = Field(default_factory=list, max_length=100)
    target_card_id: str | None = Field(default=None, max_length=64)
    expected_card_version: int | None = None
    base_card_id: str | None = Field(default=None, max_length=64)
    base_card_version: int | None = None


class StoreOnlyRequest(BaseModel):
    store: Store


class DismissInboxRequest(BaseModel):
    store: Store
    link_ids: list[str] = Field(min_length=1, max_length=60)


def _http_err(exc: Exception) -> HTTPException:
    if isinstance(exc, ConflictError):
        return HTTPException(409, str(exc))
    if isinstance(exc, LookupError):
        return HTTPException(404, str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(400, str(exc))
    return HTTPException(500, str(exc))


@router.get("")
async def api_list_topics(
    store: Store | None = Query(None),
    mode: Literal["collection", "thought"] | None = Query(None),
    enabled_only: bool = Query(False),
):
    try:
        items = await list_topics(store=store, enabled_only=enabled_only, mode=mode)
        return {"items": items}
    except Exception as exc:
        raise _http_err(exc)


@router.post("")
async def api_create_topic(body: TopicCreate):
    try:
        topic = await create_topic(
            name=body.name,
            mode=body.mode,
            scope_mode=body.scope_mode,
            description=body.description,
            compression_enabled=body.compression_enabled,
        )
        return {"ok": True, "topic": topic}
    except Exception as exc:
        raise _http_err(exc)


@router.put("/{topic_id}")
async def api_update_topic(topic_id: str, body: TopicUpdate):
    try:
        topic = await update_topic(
            topic_id,
            name=body.name,
            description=body.description,
            scope_mode=body.scope_mode,
            compression_enabled=body.compression_enabled,
            enabled=body.enabled,
        )
        return {"ok": True, "topic": topic}
    except Exception as exc:
        raise _http_err(exc)


@router.delete("/{topic_id}")
async def api_delete_topic(topic_id: str):
    try:
        topic = await delete_topic(topic_id)
        return {"ok": True, "topic": topic}
    except Exception as exc:
        raise _http_err(exc)


@router.get("/{topic_id}/detail")
async def api_topic_detail(topic_id: str, store: Store = Query(...)):
    try:
        return await get_topic_detail(topic_id, store)
    except Exception as exc:
        raise _http_err(exc)


@router.post("/{topic_id}/scan-history")
async def api_scan_history(topic_id: str, body: ScanHistoryRequest):
    try:
        return await scan_historical_candidates(
            topic_id,
            body.store,
            query=body.query,
            limit=body.limit,
            include_scanned=body.include_scanned,
            before_ts=body.before_ts,
            before_id=body.before_id,
            exclude_ids=body.exclude_ids,
        )
    except Exception as exc:
        raise _http_err(exc)


@router.post("/{topic_id}/mark-scanned")
async def api_mark_scanned(topic_id: str, body: MarkScannedRequest):
    try:
        marked = await mark_historical_scanned(topic_id, body.store, body.source_ids)
        return {"ok": True, "marked": marked}
    except Exception as exc:
        raise _http_err(exc)


@router.post("/{topic_id}/preview")
async def api_preview_consolidate(topic_id: str, body: PreviewConsolidateRequest):
    try:
        return await preview_topic_consolidation(
            topic_id,
            body.store,
            memory_ids=body.memory_ids,
            inbox_link_ids=body.inbox_link_ids,
            title=body.title,
            custom_summary=body.summary,
        )
    except Exception as exc:
        raise _http_err(exc)


@router.post("/{topic_id}/consolidate")
async def api_commit_consolidate(topic_id: str, body: CommitConsolidateRequest):
    try:
        card = await commit_topic_consolidation(
            topic_id,
            body.store,
            title=body.title,
            summary=body.summary,
            keywords=body.keywords,
            memory_ids=body.memory_ids,
            inbox_link_ids=body.inbox_link_ids,
            mark_scanned_ids=body.mark_scanned_ids,
            target_card_id=body.target_card_id,
            expected_card_version=body.expected_card_version,
            base_card_id=body.base_card_id,
            base_card_version=body.base_card_version,
        )
        return {"ok": True, "card": card}
    except Exception as exc:
        raise _http_err(exc)


@router.post("/cards/{card_id}/undo")
async def api_undo_card(card_id: str, body: StoreOnlyRequest):
    try:
        return await undo_topic_card(card_id, body.store)
    except Exception as exc:
        raise _http_err(exc)


@router.post("/{topic_id}/inbox/dismiss")
async def api_dismiss_inbox(topic_id: str, body: DismissInboxRequest):
    try:
        dismissed = await dismiss_topic_inbox_items(topic_id, body.store, body.link_ids)
        return {"ok": True, "dismissed": dismissed}
    except Exception as exc:
        raise _http_err(exc)
