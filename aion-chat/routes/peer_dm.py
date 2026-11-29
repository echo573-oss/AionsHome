"""双人对话的邀请和只读窗口。"""

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from local_http import require_local_request
from peer_dm import list_exchanges, start_exchange

router = APIRouter(prefix="/peer-dm")


@router.get("")
async def list_peer_dm(response: Response, before: float | None = Query(None, gt=0)):
    response.headers["Cache-Control"] = "no-store"
    return await list_exchanges(before)


@router.post("", status_code=202, dependencies=[Depends(require_local_request)])
async def invite_peer_dm():
    exchange_id = await start_exchange()
    if exchange_id is None:
        raise HTTPException(409, "他们正在聊，等这次聊完再邀请吧。")
    return {"id": exchange_id}
