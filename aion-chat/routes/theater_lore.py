"""小剧场 · 关键词世界书管理 + 角色卡导入路由（由 routes/theater.py 挂到 /api/theater 下）"""

import json
import time
import uuid
from typing import List, Optional
from urllib.parse import quote

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import theater_lore as lore

router = APIRouter(tags=["theater-lore"])  # 前缀来自 routes/theater.py 的 /api/theater


class LoreTestRequest(BaseModel):
    book_ids: List[str] = []
    text: str = ""


def _summary(book: dict) -> dict:
    return {k: book[k] for k in ("id", "name", "description", "scan_depth", "budget_chars", "recursive",
                                 "created_at", "updated_at")} | {"entry_count": len(book["entries"])}


async def _read_upload(file: UploadFile, limit: int) -> bytes:
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(status_code=413, detail=f"文件太大（上限 {limit // (1024 * 1024)}MB）")
    if not data:
        raise HTTPException(status_code=400, detail="文件是空的")
    return data


# ══════════════════════════════════════════════════
#  世界书 CRUD
# ══════════════════════════════════════════════════

@router.get("/lorebooks")
async def list_lorebooks():
    return [_summary(b) for b in lore.load_books()]


@router.get("/lorebooks/{book_id}")
async def get_lorebook(book_id: str):
    book = lore.get_book(book_id)
    if not book:
        raise HTTPException(status_code=404, detail="世界书不存在")
    return book


@router.post("/lorebooks")
async def create_lorebook(body: dict):
    books = lore.load_books()
    if len(books) >= lore.MAX_BOOKS:
        raise HTTPException(status_code=400, detail="世界书数量已达上限")
    book = lore.normalize_book({**(body or {}), "id": lore.new_book_id(), "created_at": None, "updated_at": None})
    books.append(book)
    lore.save_books(books)
    return book


@router.put("/lorebooks/{book_id}")
async def update_lorebook(book_id: str, body: dict):
    books = lore.load_books()
    for i, b in enumerate(books):
        if b["id"] == book_id:
            updated = lore.normalize_book({**(body or {}), "id": book_id, "created_at": b["created_at"],
                                           "updated_at": time.time()})
            books[i] = updated
            lore.save_books(books)
            return updated
    raise HTTPException(status_code=404, detail="世界书不存在")


@router.delete("/lorebooks/{book_id}")
async def delete_lorebook(book_id: str):
    books = lore.load_books()
    remaining = [b for b in books if b["id"] != book_id]
    if len(remaining) == len(books):
        raise HTTPException(status_code=404, detail="世界书不存在")
    lore.save_books(remaining)
    # 同时从角色上解绑（剧场上残留的 id 会被自动忽略）
    from routes import theater as theater_routes
    personas = theater_routes._load_personas()
    changed = False
    for p in personas:
        ids = p.get("lorebook_ids") or []
        if book_id in ids:
            p["lorebook_ids"] = [x for x in ids if x != book_id]
            changed = True
    if changed:
        theater_routes._save_personas(personas)
    return {"ok": True}


@router.post("/lorebooks/import")
async def import_lorebook(file: UploadFile = File(...)):
    data = await _read_upload(file, lore.MAX_WORLDBOOK_JSON_BYTES)
    try:
        payload = json.loads(data.decode("utf-8-sig"))
    except Exception:
        raise HTTPException(status_code=400, detail="不是有效的 JSON 文件")
    name_hint = (file.filename or "").rsplit(".", 1)[0]
    try:
        book, notes = lore.import_worldbook(payload, name_hint)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    books = lore.load_books()
    if len(books) >= lore.MAX_BOOKS:
        raise HTTPException(status_code=400, detail="世界书数量已达上限")
    books.append(book)
    lore.save_books(books)
    return {"book": _summary(book), "notes": notes}


@router.get("/lorebooks/{book_id}/export")
async def export_lorebook(book_id: str):
    book = lore.get_book(book_id)
    if not book:
        raise HTTPException(status_code=404, detail="世界书不存在")
    filename = f"{book['name'] or 'worldbook'}.json"
    return JSONResponse(
        lore.export_worldbook(book),
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.post("/lorebooks/test")
async def test_lorebooks(body: LoreTestRequest):
    """试一试：输入一段话，看看会触发哪些条目（常驻条目也会列出）。"""
    books = {b["id"]: b for b in lore.load_books()}
    selected = [books[i] for i in body.book_ids if i in books]
    import random
    _entries, hits = lore.activate(selected, [{"role": "user", "content": body.text[:20000]}], rng=random.Random(0))
    return {"hits": hits}


# ══════════════════════════════════════════════════
#  角色卡导入
# ══════════════════════════════════════════════════

@router.post("/personas/import-card")
async def import_character_card(file: UploadFile = File(...)):
    data = await _read_upload(file, lore.MAX_CARD_PNG_BYTES)
    try:
        raw = lore.read_card_bytes(data, file.filename or "")
        card = lore.parse_card(raw)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        raise HTTPException(status_code=400, detail="角色卡解析失败")

    from routes import theater as theater_routes
    import theater_rp

    notes = []
    persona_id = str(uuid.uuid4())[:8]
    avatar_url = ""
    if data.startswith(lore._PNG_SIG):
        try:
            avatar_url = theater_rp.save_persona_avatar(persona_id, data, file.filename or "")
        except Exception as exc:
            notes.append(f"角色卡图片没能存成头像：{exc}")

    persona_text = lore.compose_persona_text(card)
    if not persona_text:
        notes.append("卡片里没有人设描述，角色设定为空，可以手动补写")
    greetings = [g for g in [card["first_mes"], *card["alternate_greetings"]] if g][: theater_routes.THEATER_MAX_VARIANTS]
    if len(card["alternate_greetings"]) + (1 if card["first_mes"] else 0) > len(greetings):
        notes.append(f"开场白太多，只保留前 {len(greetings)} 条")

    book_summary = None
    lorebook_ids = []
    if card["character_book"]:
        try:
            book, book_notes = lore.import_worldbook(card["character_book"], f"{card['name']} 的世界书")
            if not card["character_book"].get("name"):
                book["name"] = f"{card['name']} 的世界书"
            books = lore.load_books()
            books.append(book)
            lore.save_books(books)
            lorebook_ids.append(book["id"])
            book_summary = _summary(book)
            notes.extend(book_notes)
        except ValueError as e:
            notes.append(f"角色卡自带的世界书没能导入：{e}")

    persona = {
        "id": persona_id,
        "name": card["name"][:200],
        "persona": persona_text,
        "avatar": avatar_url,
        "created_at": time.time(),
        "greetings": greetings,
        "lorebook_ids": lorebook_ids,
        "card": {
            "spec": card["spec"][:40],
            "creator": card["creator"],
            "creator_notes": card["creator_notes"][:20000],
            "character_version": card["character_version"],
            "source_file": (file.filename or "")[:200],
        },
    }
    personas = theater_routes._load_personas()
    personas.append(persona)
    theater_routes._save_personas(personas)

    dropped = list(card["dropped"])
    if card["sanitized"]:
        dropped.append(f"HTML / 脚本片段 {card['sanitized']} 处（只保留文字）")
    return {"persona": persona, "lorebook": book_summary, "dropped": dropped, "notes": notes}
