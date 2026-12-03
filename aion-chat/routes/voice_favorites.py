"""听潮间：收藏聊天真音频，不重新合成，也不依赖原录音一直存在。"""
import hashlib
import json
import re
import shutil
import threading
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import urlencode

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from chatroom import get_chatroom_names
from config import BASE_DIR, CODEX_UPLOADS_DIR, EXPRESSIVE_VOICE_DIR, TTS_CACHE_DIR, UPLOADS_DIR, atomic_write_json
from database import get_db
from local_http import require_local_request


_ROOT = EXPRESSIVE_VOICE_DIR / "favorites"
_LOCK = threading.Lock()
_PRIVATE = {"Cache-Control": "private, no-store, no-transform"}
_ID = re.compile(r"[0-9a-f]{32}")
_FORMATS = {
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".webm": "audio/webm",
    ".mp4": "audio/mp4", ".m4a": "audio/mp4", ".ogg": "audio/ogg",
}


async def require_access(request: Request):
    verified = getattr(request.state, "home_verified_origin", None)
    if verified is None:
        await require_local_request(request)
    elif request.method not in {"GET", "HEAD"} and request.headers.getlist("origin") != [verified]:
        raise HTTPException(403, "跨站请求已拒绝")


router = APIRouter(dependencies=[Depends(require_access)])
_API = "/api/voice-favorites"


class SaveVoice(BaseModel):
    scope: Literal["private", "chatroom"]
    message_id: str = Field(min_length=1, max_length=160)
    url: str = Field(min_length=1, max_length=250)


class SaveMark(BaseModel):
    seconds: float = Field(ge=0, le=86400, allow_inf_nan=False)


def _read_index():
    try:
        return json.loads((_ROOT / "index.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _write_index(index):
    atomic_write_json(_ROOT / "index.json", index)


def _source_file(url, kind):
    # 附件经过原消息匹配后，仍只接受现有语音文件的命名及目录。
    if kind == "expressive_voice":
        match = re.fullmatch(r"/api/tts/audio/([a-zA-Z0-9_-]+_expressive)", url)
        if match:
            name = match[1] + ".mp3"
            for root in (EXPRESSIVE_VOICE_DIR, TTS_CACHE_DIR):
                candidate = (root / name).resolve()
                if candidate.is_relative_to(root.resolve()) and candidate.is_file():
                    return candidate, ".mp3"
    elif kind == "voice":
        match = re.fullmatch(r"/(?:uploads/(\d+)|cr-uploads/(\d{4}-\d{2}-\d{2}/\d+))(\.[a-z0-9]+)", url)
        if match and match[3] in _FORMATS:
            root = UPLOADS_DIR if match[1] else CODEX_UPLOADS_DIR
            candidate = (root / ((match[1] or match[2]) + match[3])).resolve()
            if candidate.is_relative_to(root.resolve()) and candidate.is_file():
                return candidate, match[3]
    raise HTTPException(404, "原语音文件已不可用")


async def _get_source(body):
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        if body.scope == "private":
            sql = "SELECT conv_id AS target, role AS speaker, created_at, attachments, '' AS room_type FROM messages WHERE id=?"
        else:
            sql = ("SELECT m.room_id AS target, m.sender AS speaker, m.created_at, m.attachments, r.type AS room_type "
                   "FROM chatroom_messages m JOIN chatroom_rooms r ON r.id=m.room_id WHERE m.id=?")
        row = await (await db.execute(sql, (body.message_id,))).fetchone()
    if row:
        try:
            attachments = json.loads(row["attachments"] or "[]")
        except ValueError:
            attachments = []
        for item in attachments if isinstance(attachments, list) else []:
            if not isinstance(item, dict) or item.get("url") != body.url:
                continue
            if item.get("type") == "voice" or (
                item.get("type") == "expressive_voice" and item.get("status") == "ready"
            ):
                return row, item
    raise HTTPException(404, "没有找到这条聊天语音")


def _audio_path(item):
    return _ROOT / (item["id"] + item["suffix"])


def _public(item):
    return {key: value for key, value in item.items() if key != "suffix"} | {
        "audio_url": f"{_API}/{item['id']}/audio",
    }


def _save(body, row, attachment):
    key = hashlib.sha256(f"{body.scope}\0{body.message_id}\0{body.url}".encode()).hexdigest()[:32]
    with _LOCK:
        index = _read_index()
        if key in index and _audio_path(index[key]).is_file():
            return _public(index[key])
        source, suffix = _source_file(body.url, attachment["type"])
        user, aion, lumi = get_chatroom_names()
        names = {"user": user or "我", "assistant": aion or "伴侣", "aion": aion or "伴侣", "connor": lumi or "Lumi"}
        private = body.scope == "private"
        path = "/chat" if private else "/chatroom"
        query = {"conv" if private else "room": row["target"], "msg": body.message_id}
        if row["room_type"] == "connor_1v1":
            query["view"] = "lumi"
        transcript = attachment.get("transcript") if attachment["type"] == "voice" else attachment.get("text")
        duration = attachment.get("duration")
        duration = duration if type(duration) in (int, float) and 0 < duration <= 86400 else None
        item = index.get(key) or {
            "id": key, "suffix": suffix, "speaker": names.get(row["speaker"], row["speaker"]),
            "transcript": transcript.strip() if isinstance(transcript, str) else "", "duration": duration,
            "source_url": path + "?" + urlencode(query), "created_at": row["created_at"],
            "saved_at": datetime.now(timezone.utc).isoformat(), "marks": [],
        }
        target = _audio_path(item)
        part = target.with_suffix(".part")
        _ROOT.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copyfile(source, part)
            part.replace(target)
            index[key] = item
            _write_index(index)
        finally:
            part.unlink(missing_ok=True)
        return _public(item)


def _item(index, key):
    if not _ID.fullmatch(key) or key not in index:
        raise HTTPException(404, "这段收藏已不在听潮间")
    return index[key]


@router.get("/voice-favorites", include_in_schema=False)
def page():
    return FileResponse(BASE_DIR / "static" / "voice-favorites.html", headers=_PRIVATE)


@router.get(_API)
def list_favorites():
    return JSONResponse({"items": [_public(item) for item in sorted(
        _read_index().values(), key=lambda item: item["saved_at"], reverse=True
    )]}, headers=_PRIVATE)


@router.post(_API)
async def save_favorite(body: SaveVoice):
    row, item = await _get_source(body)
    saved = await run_in_threadpool(_save, body, row, item)
    return JSONResponse(saved, headers=_PRIVATE)


@router.get(_API + "/{key}/audio")
@router.head(_API + "/{key}/audio")
def play_favorite(key: str):
    item = _item(_read_index(), key)
    path = _audio_path(item)
    if not path.is_file():
        raise HTTPException(404, "收藏的音频文件缺失")
    return FileResponse(path, media_type=_FORMATS[item["suffix"]], headers=_PRIVATE)


@router.post(_API + "/{key}/marks")
def add_mark(key: str, body: SaveMark):
    with _LOCK:
        index = _read_index()
        item = _item(index, key)
        at = round(body.seconds, 1)
        if at not in item["marks"]:
            if len(item["marks"]) >= 50:
                raise HTTPException(409, "这一段已存满 50 个书签")
            item["marks"] = sorted([*item["marks"], at])
            _write_index(index)
        return JSONResponse({"marks": item["marks"]}, headers=_PRIVATE)


@router.delete(_API + "/{key}")
def delete_favorite(key: str):
    with _LOCK:
        index = _read_index()
        item = _item(index, key)
        # 先移除索引：即使手机仍在播放，移除的也只是听潮间副本的入口。
        del index[key]
        _write_index(index)
        try:
            _audio_path(item).unlink(missing_ok=True)
        except PermissionError:
            # Windows 正播放时文件可能暂时被占用；此副本不再由接口提供。
            pass
    return JSONResponse({"ok": True}, headers=_PRIVATE)
