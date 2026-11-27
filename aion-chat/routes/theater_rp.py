"""小剧场 · RP 核心增强路由（挂在 /api/theater 下）。"""

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from typing import Optional

from database import get_db
import theater_rp

router = APIRouter(tags=["theater-rp"])


class UserPersonaPayload(BaseModel):
    name: str
    description: str = ""


class UserPersonaUpdatePayload(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None


class ConvUserPersonaBind(BaseModel):
    user_persona_id: str = ""


class RpSettingsUpdate(BaseModel):
    reasoning_effort: str = ""


# ══════════════════════════════════════════════════
#  角色头像
# ══════════════════════════════════════════════════

@router.get("/personas/avatar/{filename}")
async def get_persona_avatar(filename: str):
    path = theater_rp.resolve_avatar_path(filename)
    if path is None:
        raise HTTPException(status_code=404, detail="头像不存在")
    return FileResponse(path, headers={"Cache-Control": "public, max-age=31536000, immutable"})


@router.post("/personas/{pid}/avatar")
async def upload_persona_avatar(pid: str, file: UploadFile = File(...)):
    from routes import theater as theater_routes

    personas = theater_routes._load_personas()
    target = next((p for p in personas if p.get("id") == pid), None)
    if target is None:
        raise HTTPException(status_code=404, detail="角色不存在")

    data = await file.read(theater_rp.MAX_AVATAR_BYTES + 1)
    if len(data) > theater_rp.MAX_AVATAR_BYTES:
        raise HTTPException(status_code=413, detail="图片太大（上限 15MB）")
    if not data:
        raise HTTPException(status_code=400, detail="图片文件是空的")

    try:
        url = theater_rp.save_persona_avatar(
            pid,
            data,
            file.filename or "",
            old_url=str(target.get("avatar") or ""),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    target["avatar"] = url
    theater_routes._save_personas(personas)
    return {"ok": True, "avatar": url, "persona": target}


@router.delete("/personas/{pid}/avatar")
async def remove_persona_avatar(pid: str):
    from routes import theater as theater_routes

    personas = theater_routes._load_personas()
    target = next((p for p in personas if p.get("id") == pid), None)
    if target is None:
        raise HTTPException(status_code=404, detail="角色不存在")

    old_url = str(target.get("avatar") or "")
    if old_url:
        theater_rp.delete_avatar_url(old_url)
    target["avatar"] = ""
    theater_routes._save_personas(personas)
    return {"ok": True, "persona": target}


# ══════════════════════════════════════════════════
#  独立玩家马甲（User Personas）
# ══════════════════════════════════════════════════

@router.get("/user-personas")
async def list_user_personas():
    return theater_rp.load_user_personas_store()


@router.post("/user-personas")
async def create_user_persona(body: UserPersonaPayload):
    try:
        item = theater_rp.create_user_persona(body.name, body.description)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "item": item}


@router.put("/user-personas/{uid}")
async def update_user_persona(uid: str, body: UserPersonaUpdatePayload):
    try:
        item = theater_rp.update_user_persona(
            uid,
            name=body.name,
            description=body.description,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if item is None:
        raise HTTPException(status_code=404, detail="玩家马甲不存在")
    return {"ok": True, "item": item}


@router.delete("/user-personas/{uid}")
async def delete_user_persona(uid: str):
    if not theater_rp.delete_user_persona(uid):
        raise HTTPException(status_code=404, detail="玩家马甲不存在")
    return {"ok": True}


@router.put("/conversations/{conv_id}/user-persona")
async def bind_conv_user_persona(conv_id: str, body: ConvUserPersonaBind):
    from ws import manager

    async with get_db() as db:
        cur = await db.execute("SELECT 1 FROM theater_conversations WHERE id=?", (conv_id,))
        if not await cur.fetchone():
            raise HTTPException(status_code=404, detail="剧场不存在")

    try:
        bound_id = theater_rp.bind_conv_user_persona(conv_id, body.user_persona_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    await manager.broadcast({
        "type": "theater_conv_updated",
        "data": {"id": conv_id, "user_persona_id": bound_id},
    })
    return {"ok": True, "user_persona_id": bound_id}


# ══════════════════════════════════════════════════
#  小剧场独立推理强度
# ══════════════════════════════════════════════════

@router.get("/rp-settings")
async def get_rp_settings():
    return theater_rp.load_rp_settings()


@router.put("/rp-settings")
async def update_rp_settings(body: RpSettingsUpdate):
    raw_val = str(body.reasoning_effort or "").strip().lower()
    if raw_val not in theater_rp.VALID_REASONING_EFFORTS:
        raise HTTPException(status_code=400, detail="不支持的推理强度选项")
    saved = theater_rp.save_rp_settings({"reasoning_effort": raw_val})
    return {"ok": True, **saved}
