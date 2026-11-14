"""旧版 /api/diaries 兼容适配路由。

所有读取、写入与 TTS 权限均收口到 `rooms.py`，仅暴露对 `user` 开放的 `diary` 状态笔记，
防止未解锁的暗号页或私人页通过旧接口被旁路读取，也不允许绕过读后固定规则。
"""

import asyncio
import json
import re
import aiosqlite
from fastapi import APIRouter, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from config import DIARY_TTS_CACHE_DIR
from database import get_db
import rooms
from tts import synthesize_text_to_mp3

router = APIRouter(prefix="/api/diaries", tags=["diaries"])
DIARY_TTS_MIN_CHARS = 300
DIARY_TTS_MAX_CHARS = 500
DIARY_TTS_CONCURRENCY = 2
_diary_tts_locks: dict[str, asyncio.Lock] = {}


class DiaryCreate(BaseModel):
    title: str = ""
    content: str
    mood: str = ""


class DiaryUpdate(BaseModel):
    title: str = ""
    content: str
    mood: str = ""


def _safe_entry_id(entry_id: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_\-]", "", entry_id or "")


def _diary_tts_path(entry_id: str):
    safe_id = _safe_entry_id(entry_id)
    if not safe_id:
        return None
    return DIARY_TTS_CACHE_DIR / f"{safe_id}.mp3"


def _diary_tts_url(entry_id: str) -> str:
    return f"/api/diaries/{entry_id}/tts/audio"


def _delete_diary_tts_cache(entry_id: str):
    safe_id = _safe_entry_id(entry_id)
    if not safe_id:
        return
    paths = [
        DIARY_TTS_CACHE_DIR / f"{safe_id}.mp3",
        DIARY_TTS_CACHE_DIR / f"{safe_id}.tmp",
    ]
    paths.extend(DIARY_TTS_CACHE_DIR.glob(f"{safe_id}_s*.mp3"))
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _can_user_read_legacy_diary(row: aiosqlite.Row) -> bool:
    if str(row["status"]) != "diary":
        return False
    owner_id = str(row["owner_id"])
    if owner_id == "user":
        return True
    try:
        readers = json.loads(row["readers_json"] or "[]")
    except Exception:
        readers = []
    return isinstance(readers, list) and "user" in readers


def _to_legacy_diary_dict(row: aiosqlite.Row) -> dict:
    return {
        "id": row["id"],
        "author": row["owner_id"],
        "title": row["title"],
        "content": row["content"],
        "mood": row["mood"],
        "source_type": row["source_type"],
        "source_ref": row["source_ref"],
        "source_start_ts": row["source_start_ts"],
        "source_end_ts": row["source_end_ts"],
        "created_at": row["created_at"],
    }


async def _find_note_owner(entry_id: str) -> str | None:
    async with get_db() as db:
        await rooms._ensure_db(db)
        cur = await db.execute("SELECT owner_id FROM room_notes WHERE id=?", (entry_id,))
        row = await cur.fetchone()
    return str(row["owner_id"]) if row else None


@router.get("")
async def list_diaries(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    author: str = Query("", max_length=32),
):
    """兼容旧版分页列表：仅返回对 user 开放的 status='diary' 笔记。"""
    where = ["status='diary'"]
    params: list[object] = []
    if author:
        where.append("owner_id=?")
        params.append(author)

    async with get_db() as db:
        await rooms._ensure_db(db)
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT id, owner_id, status, readers_json, title, content, mood, source_type, "
            "source_ref, source_start_ts, source_end_ts, created_at "
            f"FROM room_notes WHERE {' AND '.join(where)} ORDER BY created_at DESC",
            params,
        )
        rows = [r for r in await cur.fetchall() if _can_user_read_legacy_diary(r)]

    total = len(rows)
    offset = (page - 1) * page_size
    items = [_to_legacy_diary_dict(r) for r in rows[offset: offset + page_size]]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.post("/{entry_id}/tts")
async def synthesize_diary_tts(entry_id: str):
    """按需为对 user 开放的 AI 日记生成缓存 TTS 音频。"""
    owner_id = await _find_note_owner(entry_id)
    if not owner_id:
        return JSONResponse({"error": "日记不存在"}, status_code=404)
    try:
        entry = await rooms.get_note_for_tts(owner_id, entry_id, viewer_id="user")
    except rooms.RoomError as exc:
        return JSONResponse({"error": exc.message}, status_code=exc.status_code)

    author = entry.get("owner_id")
    audio_path = _diary_tts_path(entry_id)
    if not audio_path:
        return JSONResponse({"error": "日记 ID 无效"}, status_code=400)
    if audio_path.exists():
        return {"ok": True, "cached": True, "url": _diary_tts_url(entry_id)}

    safe_id = _safe_entry_id(entry_id)
    lock = _diary_tts_locks.setdefault(safe_id, asyncio.Lock())
    async with lock:
        if audio_path.exists():
            return {"ok": True, "cached": True, "url": _diary_tts_url(entry_id)}

        from chatroom import load_chatroom_config

        cfg = load_chatroom_config()
        voice_key = "tts_aion_voice" if author == "aion" else "tts_connor_voice"
        voice = str(cfg.get(voice_key) or "").strip()
        if not voice:
            label = "岚" if author == "aion" else cfg.get("connor_name", "Lumi")
            return JSONResponse({"error": f"未配置 {label} 的 TTS 声线"}, status_code=400)

        title = str(entry.get("title") or "").strip()
        content = str(entry.get("content") or "").strip()
        tts_text = "\n\n".join(part for part in (title, content) if part)
        try:
            result = await synthesize_text_to_mp3(
                tts_text,
                voice,
                audio_path,
                min_chars=DIARY_TTS_MIN_CHARS,
                max_chars=DIARY_TTS_MAX_CHARS,
                concurrency=DIARY_TTS_CONCURRENCY,
                segment_prefix=safe_id,
                cleanup_segments=True,
            )
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        except Exception as e:
            try:
                audio_path.unlink(missing_ok=True)
            except OSError:
                pass
            return JSONResponse({"error": f"语音合成失败: {e}"}, status_code=502)

    return {"ok": True, "cached": False, "url": _diary_tts_url(entry_id), **result}


@router.head("/{entry_id}/tts/audio")
@router.get("/{entry_id}/tts/audio")
async def diary_tts_audio(entry_id: str):
    owner_id = await _find_note_owner(entry_id)
    if not owner_id:
        return Response(status_code=404)
    try:
        await rooms.get_note_for_tts(owner_id, entry_id, viewer_id="user")
    except rooms.RoomError as exc:
        return Response(status_code=exc.status_code)

    safe_id = _safe_entry_id(entry_id)
    audio_path = _diary_tts_path(entry_id)
    if not safe_id or not audio_path or not audio_path.exists():
        return Response(status_code=404)
    return FileResponse(audio_path, media_type="audio/mpeg", filename=f"{safe_id}.mp3")


@router.post("")
async def create_diary(body: DiaryCreate):
    """兼容旧接口新建日记：写入知的房间 status='diary'。"""
    content = body.content.strip()
    if not content:
        return {"error": "内容不能为空"}
    try:
        note = await rooms.create_room_note(
            "user",
            status="diary",
            title=body.title.strip(),
            content=content,
            mood=body.mood.strip(),
            readers=["aion", "connor"],
            commenters=["aion", "connor"],
            response_expectation="open",
            source_type="manual",
        )
    except rooms.RoomError as exc:
        return JSONResponse({"error": exc.message}, status_code=exc.status_code)
    return {
        "id": note["id"],
        "author": note["owner_id"],
        "title": note["title"],
        "content": note["content"],
        "mood": note["mood"],
        "source_type": "manual",
        "source_ref": "",
        "source_start_ts": None,
        "source_end_ts": None,
        "created_at": note["created_at"],
    }


@router.put("/{entry_id}")
async def update_diary(entry_id: str, body: DiaryUpdate):
    """兼容旧接口编辑：受 rooms 读后固定规则约束。"""
    content = body.content.strip()
    if not content:
        return {"error": "内容不能为空"}
    try:
        note = await rooms.update_room_note(
            "user",
            entry_id,
            title=body.title.strip(),
            content=content,
            mood=body.mood.strip(),
        )
    except rooms.RoomError as exc:
        return JSONResponse({"error": exc.message}, status_code=exc.status_code)
    _delete_diary_tts_cache(entry_id)
    return {
        "id": note["id"],
        "author": note["owner_id"],
        "title": note["title"],
        "content": note["content"],
        "mood": note["mood"],
        "source_type": note.get("source_type", ""),
        "source_ref": "",
        "source_start_ts": None,
        "source_end_ts": None,
        "created_at": note["created_at"],
    }


@router.delete("/{entry_id}")
async def delete_diary(entry_id: str):
    """兼容旧接口删除：受 rooms 读后固定规则约束。"""
    try:
        await rooms.delete_room_note("user", entry_id)
    except rooms.RoomError as exc:
        return JSONResponse({"error": exc.message}, status_code=exc.status_code)
    _delete_diary_tts_cache(entry_id)
    return {"ok": True}
