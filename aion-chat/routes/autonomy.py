from datetime import date
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from autonomy import ACTION_DEFS, idle_autonomy_mgr
from autonomy_niches import (
    delete_niche_card,
    list_niche_cards,
    set_niche_card_mentioned,
)
from autonomy_state import (
    ACTOR_IDS,
    ACTOR_ONLY_ACTIONS,
    autonomy_status_payload,
    get_actor_config,
    update_actor_config,
)
from autonomy_trace import get_wake_trace, list_wake_traces
from ws import manager
from recent_thoughts import list_recent_thoughts, archive_recent_thought, promote_recent_thought


router = APIRouter(prefix="/api/idle-autonomy", tags=["idle-autonomy"])


class ActorConfigUpdate(BaseModel):
    enabled: Optional[bool] = None
    min_interval_minutes: Optional[int] = None
    max_interval_minutes: Optional[int] = None
    actions: Optional[dict[str, bool]] = None
    # False = 自主醒来不拍摄摄像头画面，只给设备上下文
    monitor_enabled: Optional[bool] = None
    # False = 连电脑桌面 / 手机截屏这类设备上下文也不给
    device_context_enabled: Optional[bool] = None


class NicheCardUpdate(BaseModel):
    mentioned: bool


class RelationshipDateUpdate(BaseModel):
    started_on: date


class RecentThoughtPromoteBody(BaseModel):
    target: str = "memory_card"
    content: str = ""
    title: str = ""
    keywords: str = ""


def _actor(value: str) -> str:
    actor = str(value or "").strip().lower()
    if actor not in ACTOR_IDS:
        raise HTTPException(status_code=404, detail="unknown actor")
    return actor


@router.get("")
async def read_autonomy_status():
    payload = await autonomy_status_payload()
    payload["actions"] = [
        {
            "key": key,
            "label": label,
            **({"actors": list(ACTOR_ONLY_ACTIONS[key])} if key in ACTOR_ONLY_ACTIONS else {}),
        }
        for key, label in ACTION_DEFS.items()
    ]
    return payload


@router.get("/traces")
def read_wake_traces(actor: str = "", limit: int = 50, outcome: str = ""):
    actor = _actor(actor) if actor else None
    return {"items": list_wake_traces(actor, limit=limit, outcome=outcome.strip())}


@router.get("/traces/{trace_id}")
def read_wake_trace(trace_id: str):
    item = get_wake_trace(trace_id)
    if item is None:
        raise HTTPException(status_code=404, detail="trace not found")
    return {"trace": item}


@router.get("/recent-thoughts")
async def read_recent_thoughts(actor: str = "aion", limit: int = 30):
    actor = _actor(actor)
    return {"actor": actor, "items": await list_recent_thoughts(actor, limit=limit)}


@router.delete("/recent-thoughts/{thought_id}")
async def dismiss_recent_thought(thought_id: str, actor: str = "aion"):
    actor = _actor(actor)
    if not await archive_recent_thought(actor, thought_id):
        raise HTTPException(status_code=404, detail="thought not found")
    await manager.broadcast({"type": "recent_thoughts_changed", "data": {"actor": actor}})
    return {"ok": True, "id": thought_id}


@router.post("/recent-thoughts/{thought_id}/promote")
async def promote_recent_thought_endpoint(
    thought_id: str,
    body: RecentThoughtPromoteBody,
    actor: str = "aion",
):
    actor = _actor(actor)
    target = str(body.target or "memory_card").strip().lower()
    if target not in ("memory_card", "private_note"):
        raise HTTPException(status_code=422, detail="invalid promote target")
    result = await promote_recent_thought(
        actor,
        thought_id,
        target=target,
        content=body.content,
        title=body.title,
        keywords=body.keywords,
    )
    if not result:
        raise HTTPException(status_code=404, detail="thought not found or content invalid")
    return {"ok": True, **result}


@router.get("/niches")
async def read_niche_cards(actor: str, limit: int = 60):
    actor = _actor(actor)
    return {
        "actor": actor,
        "cards": await list_niche_cards(actor, limit=limit),
    }


@router.delete("/niches/{card_id}")
async def remove_niche_card(card_id: str, actor: str):
    actor = _actor(actor)
    if not await delete_niche_card(actor, card_id):
        raise HTTPException(status_code=404, detail="niche card not found")
    return {"ok": True, "id": card_id}


@router.patch("/niches/{card_id}")
async def update_niche_card(card_id: str, actor: str, body: NicheCardUpdate):
    actor = _actor(actor)
    card = await set_niche_card_mentioned(actor, card_id, body.mentioned)
    if not card:
        raise HTTPException(status_code=404, detail="niche card not found")
    return {"ok": True, "card": card}


@router.get("/{actor}/config")
async def read_actor_config(actor: str):
    return await get_actor_config(_actor(actor))


@router.put("/{actor}/relationship-date")
async def update_relationship_date(actor: str, body: RelationshipDateUpdate):
    actor = _actor(actor)
    if body.started_on > date.today():
        raise HTTPException(status_code=422, detail="relationship date cannot be in the future")
    config = await update_actor_config(
        actor,
        relationship_started_on=body.started_on.isoformat(),
    )
    payload = await autonomy_status_payload()
    await manager.broadcast({"type": "autonomy_state_changed", "data": payload})
    return {"ok": True, "config": config, "status": payload}


@router.put("/{actor}/config")
async def update_actor(actor: str, body: ActorConfigUpdate):
    actor = _actor(actor)
    config = await update_actor_config(
        actor,
        enabled=body.enabled,
        min_interval_minutes=body.min_interval_minutes,
        max_interval_minutes=body.max_interval_minutes,
        actions=body.actions,
        monitor_enabled=body.monitor_enabled,
        device_context_enabled=body.device_context_enabled,
    )
    payload = await autonomy_status_payload()
    await manager.broadcast({"type": "autonomy_state_changed", "data": payload})
    return {"ok": True, "config": config, "status": payload}


@router.post("/{actor}/run-once")
async def run_actor_once(actor: str):
    return await idle_autonomy_mgr.run_actor_once(_actor(actor), manual=True)
