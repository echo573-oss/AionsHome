"""小剧场独立系统日志的本机只读入口。"""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Response

from database import get_db
from local_http import require_local_request
import theater_logs

router = APIRouter(dependencies=[Depends(require_local_request)])
_BASE = "/conversations/{conv_id}/system-logs"


async def _require_conversation(conv_id):
    async with get_db() as db:
        row = await (await db.execute(
            "SELECT 1 FROM theater_conversations WHERE id=?", (conv_id,)
        )).fetchone()
    if not row:
        raise HTTPException(404, "小剧场不存在")


@router.get(_BASE)
async def list_theater_logs(conv_id: str, response: Response):
    await _require_conversation(conv_id)
    response.headers["Cache-Control"] = "no-store"
    return {"logs": await asyncio.to_thread(theater_logs.recent, conv_id)}


@router.get(_BASE + "/{log_id}")
async def get_theater_log(conv_id: str, log_id: str, response: Response):
    await _require_conversation(conv_id)
    entry = await asyncio.to_thread(theater_logs.detail, conv_id, log_id)
    if entry is None:
        raise HTTPException(404, "这条系统日志不存在")
    response.headers["Cache-Control"] = "no-store"
    return entry
