"""聊天页共用额度接口：只允许本机或已验证的小家入口。"""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from chat_quota import QuotaMonitor, query_agy_quota, query_codex_quota, query_kiro_quota
from local_http import require_local_request

async def require_quota_access(request: Request) -> None:
    # 此值只由小家入口授权中间件在验证通过后写入，不从请求头读取。
    origin = getattr(request.state, "home_verified_origin", None)
    if origin is None:
        await require_local_request(request)
    elif request.method == "POST" and request.headers.getlist("origin") != [origin]:
        raise HTTPException(403, "额度刷新只接受从聊天页发出的请求")


router = APIRouter(prefix="/api/chat-quota", dependencies=[Depends(require_quota_access)])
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
