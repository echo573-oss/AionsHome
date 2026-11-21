"""三人独立房间与笔记 API 路由（/api/rooms）。

Web/App 端访问者身份固定为 `"user"`，不接受客户端伪造 viewer 参数。
"""

import asyncio
import re
from typing import Optional

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from config import DIARY_TTS_CACHE_DIR
import rooms
from tts import synthesize_text_to_mp3

router = APIRouter(prefix="/api/rooms", tags=["rooms"])

ROOM_TTS_MIN_CHARS = 300
ROOM_TTS_MAX_CHARS = 500
ROOM_TTS_CONCURRENCY = 2
_room_tts_locks: dict[str, asyncio.Lock] = {}


class RoomNoteCreateBody(BaseModel):
    status: str = "private"
    title: str = ""
    content: str
    mood: str = ""
    readers: Optional[list[str]] = None
    commenters: Optional[list[str]] = None
    response_expectation: str = "open"
    passphrase: str = ""
    passphrase_hint: str = ""
    referenced_note_id: Optional[str] = None


class RoomNoteUpdateBody(BaseModel):
    status: Optional[str] = None
    title: Optional[str] = None
    content: Optional[str] = None
    mood: Optional[str] = None
    readers: Optional[list[str]] = None
    commenters: Optional[list[str]] = None
    response_expectation: Optional[str] = None
    passphrase: Optional[str] = None
    passphrase_hint: Optional[str] = None
    referenced_note_id: Optional[str] = None


class UnlockNoteBody(BaseModel):
    passphrase: str = ""


class CommentCreateBody(BaseModel):
    content: str
    reply_to_comment_id: Optional[str] = None


class CommentEditBody(BaseModel):
    content: str


class ThoughtCardBody(BaseModel):
    content: str
    keywords: str = ""


def _thought_card_actor(room_owner: str) -> str:
    owner = str(room_owner or "").strip().lower()
    if owner not in ("aion", "connor"):
        raise rooms.RoomError("只有岚和 Lumi 的房间有长期想法映射区", 400)
    return owner


def _err(exc: rooms.RoomError) -> JSONResponse:
    return JSONResponse({"error": exc.message}, status_code=exc.status_code)


def _safe_note_id(note_id: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_\-]", "", note_id or "")


def _room_tts_path(note_id: str):
    safe_id = _safe_note_id(note_id)
    if not safe_id:
        return None
    return DIARY_TTS_CACHE_DIR / f"{safe_id}.mp3"


def _room_tts_url(room_owner: str, note_id: str) -> str:
    return f"/api/rooms/{room_owner}/notes/{note_id}/tts/audio"


@router.get("/overview")
async def rooms_overview():
    """获取三个房间的总览信息、红点计数与待查看提醒。"""
    try:
        return await rooms.get_rooms_overview(viewer_id="user")
    except rooms.RoomError as exc:
        return _err(exc)


@router.get("/unread")
async def rooms_unread():
    """供首页桌面图标角标与红点轮询使用。"""
    try:
        return await rooms.get_rooms_unread_badge(viewer_id="user")
    except rooms.RoomError as exc:
        return _err(exc)


@router.get("/{room_owner}/notes")
async def list_room_notes_endpoint(
    room_owner: str,
    filter: str = Query("all", max_length=24),
    month: str = Query("", max_length=12),
    date: str = Query("", max_length=16),
    q: str = Query("", max_length=120),
    record_visit: bool = Query(True),
):
    """按房间与筛选条件返回当前可展示列表与迷你日历亮灯日期。"""
    try:
        return await rooms.list_room_notes(
            room_owner,
            viewer_id="user",
            filter_kind=filter,
            month=month,
            date=date,
            q=q,
            record_visit=record_visit,
        )
    except rooms.RoomError as exc:
        return _err(exc)


@router.get("/{room_owner}/notes/{note_id}")
async def get_room_note_endpoint(
    room_owner: str,
    note_id: str,
    mark_opened: bool = Query(True),
):
    """打开单篇笔记详情；首次实际阅读正文会触发原文固定。"""
    try:
        return await rooms.get_room_note_detail(
            room_owner,
            note_id,
            viewer_id="user",
            mark_opened=mark_opened,
        )
    except rooms.RoomError as exc:
        return _err(exc)


@router.post("/user/notes")
async def create_user_room_note(body: RoomNoteCreateBody):
    """在知的房间新建笔记（日记 / 暗号页 / 私人页）。"""
    try:
        note = await rooms.create_room_note(
            "user",
            status=body.status,
            title=body.title,
            content=body.content,
            mood=body.mood,
            readers=body.readers,
            commenters=body.commenters,
            response_expectation=body.response_expectation,
            passphrase=body.passphrase,
            passphrase_hint=body.passphrase_hint,
            referenced_note_id=body.referenced_note_id,
        )
        return {"ok": True, "note": note}
    except rooms.RoomError as exc:
        return _err(exc)


@router.put("/user/notes/{note_id}")
async def update_user_room_note(note_id: str, body: RoomNoteUpdateBody):
    """编辑知的房间里的笔记，支持未读前自由流转与读后仅扩权规则。"""
    try:
        fields = body.model_fields_set
        note = await rooms.update_room_note(
            "user",
            note_id,
            status=body.status if "status" in fields else None,
            title=body.title if "title" in fields else None,
            content=body.content if "content" in fields else None,
            mood=body.mood if "mood" in fields else None,
            readers=body.readers if "readers" in fields else None,
            commenters=body.commenters if "commenters" in fields else None,
            response_expectation=body.response_expectation if "response_expectation" in fields else None,
            passphrase=body.passphrase if "passphrase" in fields else None,
            passphrase_hint=body.passphrase_hint if "passphrase_hint" in fields else None,
            referenced_note_id=body.referenced_note_id if "referenced_note_id" in fields else None,
        )
        return {"ok": True, "note": note}
    except rooms.RoomError as exc:
        return _err(exc)


@router.delete("/user/notes/{note_id}")
async def delete_user_room_note(note_id: str):
    """删除未被任何受邀者读过正文的笔记。"""
    try:
        return await rooms.delete_room_note("user", note_id)
    except rooms.RoomError as exc:
        return _err(exc)


@router.post("/user/events/ack")
async def ack_user_room_events():
    """确认知的房间来访与留言提醒已读。"""
    try:
        return await rooms.ack_owner_events("user")
    except rooms.RoomError as exc:
        return _err(exc)


@router.post("/{room_owner}/notes/{note_id}/unlock")
async def unlock_room_note_endpoint(room_owner: str, note_id: str, body: UnlockNoteBody):
    """尝试用暗号打开受邀的暗号页；猜错仅返回“还没打开”。"""
    try:
        return await rooms.unlock_room_note(
            room_owner,
            note_id,
            body.passphrase,
            viewer_id="user",
        )
    except rooms.RoomError as exc:
        return _err(exc)


@router.post("/{room_owner}/notes/{note_id}/comments")
async def add_note_comment_endpoint(room_owner: str, note_id: str, body: CommentCreateBody):
    """在有权限留言的笔记下新增留言或回复。"""
    try:
        return await rooms.add_note_comment(
            room_owner,
            note_id,
            body.content,
            author_id="user",
            reply_to_comment_id=body.reply_to_comment_id,
        )
    except rooms.RoomError as exc:
        return _err(exc)


@router.put("/{room_owner}/notes/{note_id}/comments/{comment_id}")
async def edit_note_comment_endpoint(
    room_owner: str,
    note_id: str,
    comment_id: str,
    body: CommentEditBody,
):
    """编辑自己发出的留言，并标记为已编辑。"""
    try:
        return await rooms.edit_note_comment(
            room_owner,
            note_id,
            comment_id,
            body.content,
            editor_id="user",
        )
    except rooms.RoomError as exc:
        return _err(exc)


@router.post("/{room_owner}/notes/{note_id}/tts")
async def synthesize_room_note_tts(room_owner: str, note_id: str):
    """按需为已获正文读取权限的 AI 笔记生成/返回缓存 TTS 音频。"""
    try:
        note = await rooms.get_note_for_tts(room_owner, note_id, viewer_id="user")
    except rooms.RoomError as exc:
        return _err(exc)

    author = note.get("owner_id")
    audio_path = _room_tts_path(note_id)
    if not audio_path:
        return JSONResponse({"error": "笔记 ID 无效"}, status_code=400)
    tts_url = _room_tts_url(room_owner, note_id)
    if audio_path.exists():
        return {"ok": True, "cached": True, "url": tts_url}

    safe_id = _safe_note_id(note_id)
    lock = _room_tts_locks.setdefault(safe_id, asyncio.Lock())
    async with lock:
        if audio_path.exists():
            return {"ok": True, "cached": True, "url": tts_url}

        from chatroom import load_chatroom_config

        cfg = load_chatroom_config()
        voice_key = "tts_aion_voice" if author == "aion" else "tts_connor_voice"
        voice = str(cfg.get(voice_key) or "").strip()
        if not voice:
            label = "岚" if author == "aion" else cfg.get("connor_name", "Lumi")
            return JSONResponse({"error": f"未配置 {label} 的 TTS 声线"}, status_code=400)

        title = str(note.get("title") or "").strip()
        content = str(note.get("content") or "").strip()
        tts_text = "\n\n".join(part for part in (title, content) if part)
        try:
            result = await synthesize_text_to_mp3(
                tts_text,
                voice,
                audio_path,
                min_chars=ROOM_TTS_MIN_CHARS,
                max_chars=ROOM_TTS_MAX_CHARS,
                concurrency=ROOM_TTS_CONCURRENCY,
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

    return {"ok": True, "cached": False, "url": tts_url, **result}


@router.head("/{room_owner}/notes/{note_id}/tts/audio")
@router.get("/{room_owner}/notes/{note_id}/tts/audio")
async def room_note_tts_audio(room_owner: str, note_id: str):
    """读取缓存的笔记语音文件，同样受正文读取权限约束。"""
    try:
        await rooms.get_note_for_tts(room_owner, note_id, viewer_id="user")
    except rooms.RoomError as exc:
        return _err(exc)

    safe_id = _safe_note_id(note_id)
    audio_path = _room_tts_path(note_id)
    if not safe_id or not audio_path or not audio_path.exists():
        return Response(status_code=404)
    return FileResponse(audio_path, media_type="audio/mpeg", filename=f"{safe_id}.mp3")


@router.get("/{room_owner}/thought-cards")
async def list_room_thought_cards(room_owner: str, limit: int = Query(40, ge=1, le=100)):
    """读取房间内「长期想法映射区」（与记忆库 lan_thought / lumi_thought 同源）。"""
    try:
        actor = _thought_card_actor(room_owner)
    except rooms.RoomError as exc:
        return _err(exc)
    from recent_thoughts import list_long_term_thought_cards
    cards = await list_long_term_thought_cards(actor, limit=limit)
    return {"actor": actor, "cards": cards}


@router.post("/{room_owner}/thought-cards")
async def create_room_thought_card(room_owner: str, body: ThoughtCardBody):
    """在房间「长期想法映射区」新建一条长期想法卡并写入记忆库。"""
    try:
        actor = _thought_card_actor(room_owner)
    except rooms.RoomError as exc:
        return _err(exc)
    from recent_thoughts import create_long_term_thought_card
    card = await create_long_term_thought_card(actor, body.content, keywords=body.keywords)
    if not card:
        return JSONResponse({"error": "想法内容至少需要 4 个字"}, status_code=422)
    return {"ok": True, "card": card}


@router.put("/{room_owner}/thought-cards/{card_id}")
async def update_room_thought_card(room_owner: str, card_id: str, body: ThoughtCardBody):
    """原地修改房间「长期想法映射区」卡片，直接同步记忆库并重算向量。"""
    try:
        actor = _thought_card_actor(room_owner)
    except rooms.RoomError as exc:
        return _err(exc)
    if len(str(body.content or "").strip()) < 4:
        return JSONResponse({"error": "想法内容至少需要 4 个字"}, status_code=422)
    from recent_thoughts import ThoughtCardConflictError, update_long_term_thought_card
    try:
        card = await update_long_term_thought_card(actor, card_id, body.content, keywords=body.keywords)
    except ThoughtCardConflictError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    if not card:
        return JSONResponse({"error": "长期想法卡片不存在"}, status_code=404)
    return {"ok": True, "card": card}


@router.delete("/{room_owner}/thought-cards/{card_id}")
async def delete_room_thought_card(room_owner: str, card_id: str):
    """归档房间「长期想法映射区」卡片（与记忆库同步归档）。"""
    try:
        actor = _thought_card_actor(room_owner)
    except rooms.RoomError as exc:
        return _err(exc)
    from recent_thoughts import archive_long_term_thought_card
    if not await archive_long_term_thought_card(actor, card_id):
        return JSONResponse({"error": "长期想法卡片不存在"}, status_code=404)
    return {"ok": True, "id": card_id}
