"""聊天页共用额度接口。查询会启动本机 CLI，只允许本机访问。"""
from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from chat_quota import QuotaMonitor, query_agy_quota, query_codex_quota, query_kiro_quota
from local_http import require_local_request

router = APIRouter(prefix="/api/chat-quota", dependencies=[Depends(require_local_request)])
monitors = {
    "codex": QuotaMonitor(query_codex_quota), "agy": QuotaMonitor(query_agy_quota),
    "kiro": QuotaMonitor(query_kiro_quota),
}


@router.get("")
async def read_quota():
    return JSONResponse({key: monitor.snapshot for key, monitor in monitors.items()},
                        headers={"Cache-Control": "no-store"})


@router.post("/{source}/refresh")
async def refresh_quota(source: Literal["codex", "agy", "kiro"]):
    return JSONResponse(await monitors[source].refresh(), headers={"Cache-Control": "no-store"})
