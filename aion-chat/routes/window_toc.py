"""窗口滚动压缩目录（Window TOC）HTTP 路由。"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

import window_toc

router = APIRouter(
    prefix="/api/window-toc",
    tags=["window-toc"],
)


class TocStateUpdate(BaseModel):
    scope_type: str
    scope_id: str
    enabled: Optional[bool] = None
    inject_mode: Optional[str] = None


class TocTriggerBody(BaseModel):
    scope_type: str
    scope_id: str
    keep_recent: int = 30
    force: bool = True
    model_key: str = ""


class TocChapterUpdate(BaseModel):
    expected_version: str = Field(min_length=64, max_length=64)
    title: Optional[str] = None
    summary: Optional[str] = None


class TocRegenerateBody(BaseModel):
    model_key: str = ""


class TocMergeBody(BaseModel):
    scope_type: str
    scope_id: str
    chapter_ids: list[str]
    mode: str = "ai"
    title: str = ""
    summary: str = ""
    model_key: str = ""
    expected_versions: dict[str, str] | None = None


class TocBackfillBody(BaseModel):
    scope_type: str
    scope_id: str
    model_key: str
    range_mode: str = "last_100"


class TocBackfillStopBody(BaseModel):
    scope_type: str
    scope_id: str


@router.get("")
async def get_window_toc(
    scope_type: str = Query(...),
    scope_id: str = Query(...),
    context_limit: int = Query(30, ge=1, le=500),
):
    try:
        return await window_toc.get_scope_toc_payload(
            scope_type, scope_id, keep_recent=context_limit
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch("/state")
async def update_window_toc_state(body: TocStateUpdate):
    try:
        return await window_toc.update_scope_state(
            body.scope_type,
            body.scope_id,
            enabled=body.enabled,
            inject_mode=body.inject_mode,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/trigger")
async def trigger_window_toc(body: TocTriggerBody):
    try:
        return await window_toc.process_scope_incremental(
            body.scope_type,
            body.scope_id,
            keep_recent=body.keep_recent,
            force=body.force,
            model_key=body.model_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.patch("/chapters/{chapter_id}")
async def patch_toc_chapter(chapter_id: str, body: TocChapterUpdate):
    try:
        updated = await window_toc.update_chapter(
            chapter_id,
            title=body.title,
            summary=body.summary,
            expected_version=body.expected_version,
        )
    except window_toc.ChapterEditConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not updated:
        raise HTTPException(status_code=404, detail="章节不存在")
    return {"ok": True, "chapter": updated}


@router.delete("/chapters/{chapter_id}")
async def remove_toc_chapter(chapter_id: str):
    ok = await window_toc.delete_chapter(chapter_id)
    if not ok:
        raise HTTPException(status_code=404, detail="章节不存在")
    return {"ok": True}


@router.post("/chapters/{chapter_id}/regenerate")
async def regenerate_toc_chapter(chapter_id: str, body: Optional[TocRegenerateBody] = None):
    try:
        updated = await window_toc.regenerate_chapter(
            chapter_id,
            model_key=(body.model_key if body else ""),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    if not updated:
        raise HTTPException(status_code=404, detail="章节不存在")
    return {"ok": True, "chapter": updated}


@router.post("/merge")
async def merge_toc_chapters(body: TocMergeBody):
    manual = body.mode.strip().lower() == "manual"
    if manual and not body.expected_versions:
        raise HTTPException(status_code=400, detail="请刷新目录后重新打开合并框")
    try:
        merged = await window_toc.merge_chapters(
            body.scope_type,
            body.scope_id,
            body.chapter_ids,
            mode=body.mode,
            title=body.title,
            summary=body.summary,
            model_key=body.model_key,
            expected_versions=body.expected_versions if manual else None,
        )
        return {"ok": True, "chapter": merged}
    except window_toc.ChapterEditConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/chapters/{chapter_id}/jump")
async def jump_to_toc_chapter(chapter_id: str):
    result = await window_toc.resolve_jump_target(chapter_id)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("error") or "无法定位原话")
    return result


@router.get("/backfill/models")
async def list_toc_backfill_models():
    return {"models": window_toc.list_backfill_models()}


@router.post("/backfill")
async def start_toc_backfill(body: TocBackfillBody):
    try:
        return await window_toc.start_backfill(
            body.scope_type,
            body.scope_id,
            model_key=body.model_key,
            range_mode=body.range_mode,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/backfill/stop")
async def stop_toc_backfill(body: TocBackfillStopBody):
    try:
        return await window_toc.stop_backfill(body.scope_type, body.scope_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
