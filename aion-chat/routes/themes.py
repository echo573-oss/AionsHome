"""
皮肤与主题包 API 路由
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

import themes as theme_service
from ws import manager

router = APIRouter(prefix="/api/themes", tags=["themes"])


class ThemeCreateBody(BaseModel):
    name: str
    description: str = ""
    mode: str = "blank"
    source_theme_id: Optional[str] = None


class ThemeUpdateBody(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None


async def _broadcast_active_skin_if_needed(theme_id: Optional[str] = None) -> None:
    try:
        active_id = theme_service.get_active_theme_id()
        if theme_id is not None and theme_id != active_id:
            return
        payload = theme_service.get_active_theme_payload()
        await manager.broadcast({"type": "skin_changed", "data": payload})
    except Exception:
        pass


@router.get("")
async def api_list_themes():
    return JSONResponse(theme_service.list_themes(), headers={"Cache-Control": "no-store"})


@router.get("/active")
async def api_get_active_theme():
    return JSONResponse(theme_service.get_active_theme_payload(), headers={"Cache-Control": "no-store"})


@router.get("/{theme_id}")
async def api_get_theme(theme_id: str):
    try:
        return JSONResponse(theme_service.get_theme_detail(theme_id), headers={"Cache-Control": "no-store"})
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("")
async def api_create_theme(body: ThemeCreateBody):
    try:
        detail = theme_service.create_theme(
            name=body.name,
            description=body.description,
            mode=body.mode,
            source_theme_id=body.source_theme_id,
        )
        return {"ok": True, "theme": detail}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.put("/{theme_id}")
async def api_update_theme(theme_id: str, body: ThemeUpdateBody):
    try:
        detail = theme_service.update_theme_meta(theme_id, name=body.name, description=body.description)
        await _broadcast_active_skin_if_needed(theme_id)
        return {"ok": True, "theme": detail}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/{theme_id}/activate")
async def api_activate_theme(theme_id: str):
    try:
        active = theme_service.activate_theme(theme_id)
        await manager.broadcast({"type": "skin_changed", "data": active})
        return {"ok": True, "active": active}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/{theme_id}")
async def api_delete_theme(theme_id: str):
    try:
        theme_service.delete_theme(theme_id)
        return {"ok": True}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/{theme_id}/slots/{category}/{slot_key}")
async def api_upload_slot_asset(theme_id: str, category: str, slot_key: str, file: UploadFile = File(...)):
    try:
        content = await file.read()
        detail = theme_service.set_theme_slot_asset(
            theme_id=theme_id,
            category=category,
            slot_key=slot_key,
            filename=file.filename or "",
            content=content,
        )
        await _broadcast_active_skin_if_needed(theme_id)
        return {"ok": True, "theme": detail}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/{theme_id}/slots/{category}/{slot_key}")
async def api_clear_slot_asset(theme_id: str, category: str, slot_key: str):
    try:
        detail = theme_service.clear_theme_slot_asset(theme_id, category, slot_key)
        await _broadcast_active_skin_if_needed(theme_id)
        return {"ok": True, "theme": detail}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/{theme_id}/batch-upload")
async def api_batch_upload_assets(theme_id: str, files: list[UploadFile] = File(...)):
    try:
        loaded: list[tuple[str, bytes]] = []
        for f in files:
            loaded.append((f.filename or "", await f.read()))
        result = theme_service.batch_upload_assets(theme_id, loaded)
        if result["matched"]:
            await _broadcast_active_skin_if_needed(theme_id)
        return {"ok": True, **result}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/{theme_id}/export")
async def api_export_theme(theme_id: str):
    try:
        filename, payload = theme_service.export_theme_zip(theme_id)
        return Response(
            content=payload,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/import")
async def api_import_theme(file: UploadFile = File(...), name: Optional[str] = Form(default=None)):
    try:
        payload = await file.read()
        result = theme_service.import_theme_zip(payload, name=name)
        return {"ok": True, **result}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/{theme_id}/assets/{filename}")
async def api_get_theme_asset(theme_id: str, filename: str):
    try:
        file_path, media_type = theme_service.resolve_theme_asset_file(theme_id, filename)
        return FileResponse(
            file_path,
            media_type=media_type,
            headers={
                "Cache-Control": "public, max-age=86400, must-revalidate",
                "X-Content-Type-Options": "nosniff",
            },
        )
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="资源不存在")
    except ValueError:
        raise HTTPException(status_code=400, detail="非法请求")
