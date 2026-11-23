from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from chatroom import load_chatroom_config, save_chatroom_config
from config import load_worldbook, save_worldbook
from persona_evolution import (
    ACTOR_CONNOR,
    ACTOR_MAIN_AI,
    delete_evolution_run,
    list_evolution_runs,
    rollback_evolution_run,
    run_persona_evolution,
)
from persona_micro_anchor import (
    delete_micro_anchor_run,
    get_micro_anchor,
    is_micro_anchor_enabled,
    list_micro_anchor_runs,
    rollback_micro_anchor_run,
    run_micro_anchor_review,
    save_manual_micro_anchor,
    set_micro_anchor_enabled,
)
from persona_traits import (
    create_manual_trait,
    delete_trait,
    list_actor_traits,
    promote_trait_manually,
    update_manual_trait,
)


router = APIRouter(prefix="/api/persona-evolution", tags=["persona-evolution"])

_ACTOR_SLUGS = {
    "main-ai": ACTOR_MAIN_AI,
    "connor": ACTOR_CONNOR,
}


def _resolve_actor_slug(slug: str) -> str:
    actor = _ACTOR_SLUGS.get((slug or "").strip().lower())
    if not actor:
        raise HTTPException(status_code=404, detail=f"Unknown persona evolution actor: {slug}")
    return actor


def _get_evolution_enabled(actor: str) -> bool:
    if actor == ACTOR_CONNOR:
        return bool(load_chatroom_config().get("connor_persona_evolution_enabled"))
    return bool(load_worldbook().get("persona_evolution_enabled"))


def _set_evolution_enabled(actor: str, enabled: bool) -> bool:
    flag = bool(enabled)
    if actor == ACTOR_CONNOR:
        cfg = load_chatroom_config()
        cfg["connor_persona_evolution_enabled"] = flag
        save_chatroom_config(cfg)
    else:
        wb = load_worldbook()
        wb["persona_evolution_enabled"] = flag
        save_worldbook(wb)
    return flag


class RunTestRequest(BaseModel):
    date: Optional[str] = None


class ConfigUpdate(BaseModel):
    enabled: Optional[bool] = None
    micro_anchor_enabled: Optional[bool] = None


class MicroAnchorUpdate(BaseModel):
    content: str = ""


class MicroAnchorConfigUpdate(BaseModel):
    enabled: bool


class TraitCreateRequest(BaseModel):
    text: str
    category: str = "habit"
    status: str = "confirmed"


class TraitUpdateRequest(BaseModel):
    text: Optional[str] = None
    category: Optional[str] = None


@router.post("/{actor_slug}/run-test")
async def run_actor_test(actor_slug: str, body: Optional[RunTestRequest] = None):
    actor = _resolve_actor_slug(actor_slug)
    try:
        return await run_persona_evolution(
            actor,
            trigger="manual",
            window_mode="current",
            window_date=(body.date if body else None),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{actor_slug}/config")
async def get_actor_config(actor_slug: str):
    actor = _resolve_actor_slug(actor_slug)
    return {
        "enabled": _get_evolution_enabled(actor),
        "micro_anchor_enabled": is_micro_anchor_enabled(actor),
    }


@router.put("/{actor_slug}/config")
async def update_actor_config(actor_slug: str, body: ConfigUpdate):
    actor = _resolve_actor_slug(actor_slug)
    if body.enabled is not None:
        _set_evolution_enabled(actor, body.enabled)
    if body.micro_anchor_enabled is not None:
        set_micro_anchor_enabled(actor, body.micro_anchor_enabled)
    return {
        "ok": True,
        "enabled": _get_evolution_enabled(actor),
        "micro_anchor_enabled": is_micro_anchor_enabled(actor),
    }


@router.get("/{actor_slug}/runs")
async def list_actor_runs(actor_slug: str, limit: int = Query(30, ge=1, le=50)):
    actor = _resolve_actor_slug(actor_slug)
    return {"runs": await list_evolution_runs(actor, limit)}


@router.delete("/{actor_slug}/runs/{run_id}")
async def delete_actor_run(actor_slug: str, run_id: str):
    actor = _resolve_actor_slug(actor_slug)
    return await delete_evolution_run(actor, run_id)


@router.post("/{actor_slug}/runs/{run_id}/rollback")
async def rollback_actor_run(actor_slug: str, run_id: str):
    actor = _resolve_actor_slug(actor_slug)
    return await rollback_evolution_run(actor, run_id)


@router.get("/{actor_slug}/traits")
async def get_actor_traits_api(actor_slug: str):
    actor = _resolve_actor_slug(actor_slug)
    return await list_actor_traits(actor)


@router.post("/{actor_slug}/traits")
async def create_actor_trait_api(actor_slug: str, body: TraitCreateRequest):
    actor = _resolve_actor_slug(actor_slug)
    try:
        trait = await create_manual_trait(
            actor,
            body.text,
            category=body.category,
            status=body.status,
        )
        return {"ok": True, "trait": trait, "traits": await list_actor_traits(actor)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/{actor_slug}/traits/{trait_id}")
async def update_actor_trait_api(actor_slug: str, trait_id: str, body: TraitUpdateRequest):
    actor = _resolve_actor_slug(actor_slug)
    try:
        trait = await update_manual_trait(
            actor,
            trait_id,
            text=body.text,
            category=body.category,
        )
        return {"ok": True, "trait": trait, "traits": await list_actor_traits(actor)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{actor_slug}/traits/{trait_id}/promote")
async def promote_actor_trait_api(actor_slug: str, trait_id: str):
    actor = _resolve_actor_slug(actor_slug)
    try:
        trait = await promote_trait_manually(actor, trait_id)
        return {"ok": True, "trait": trait, "traits": await list_actor_traits(actor)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{actor_slug}/traits/{trait_id}")
async def delete_actor_trait_api(actor_slug: str, trait_id: str):
    actor = _resolve_actor_slug(actor_slug)
    result = await delete_trait(actor, trait_id)
    return {**result, "traits": await list_actor_traits(actor)}


@router.get("/{actor_slug}/micro-anchor")
async def get_actor_micro_anchor_api(actor_slug: str):
    actor = _resolve_actor_slug(actor_slug)
    return await get_micro_anchor(actor)


@router.put("/{actor_slug}/micro-anchor")
async def save_actor_micro_anchor_api(actor_slug: str, body: MicroAnchorUpdate):
    actor = _resolve_actor_slug(actor_slug)
    anchor = await save_manual_micro_anchor(actor, body.content)
    return {"ok": True, "micro_anchor": anchor}


@router.put("/{actor_slug}/micro-anchor/config")
async def update_actor_micro_anchor_config_api(actor_slug: str, body: MicroAnchorConfigUpdate):
    actor = _resolve_actor_slug(actor_slug)
    enabled = set_micro_anchor_enabled(actor, body.enabled)
    return {"ok": True, "enabled": enabled}


@router.post("/{actor_slug}/micro-anchor/run-test")
async def run_actor_micro_anchor_test_api(actor_slug: str, body: Optional[RunTestRequest] = None):
    actor = _resolve_actor_slug(actor_slug)
    try:
        return await run_micro_anchor_review(
            actor,
            trigger="manual",
            window_mode="current",
            window_date=(body.date if body else None),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{actor_slug}/micro-anchor/runs")
async def list_actor_micro_anchor_runs_api(actor_slug: str, limit: int = Query(30, ge=1, le=50)):
    actor = _resolve_actor_slug(actor_slug)
    return {"runs": await list_micro_anchor_runs(actor, limit)}


@router.delete("/{actor_slug}/micro-anchor/runs/{run_id}")
async def delete_actor_micro_anchor_run_api(actor_slug: str, run_id: str):
    actor = _resolve_actor_slug(actor_slug)
    return await delete_micro_anchor_run(actor, run_id)


@router.post("/{actor_slug}/micro-anchor/runs/{run_id}/rollback")
async def rollback_actor_micro_anchor_run_api(actor_slug: str, run_id: str):
    actor = _resolve_actor_slug(actor_slug)
    return await rollback_micro_anchor_run(actor, run_id)
