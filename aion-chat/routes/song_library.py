"""拾音集：从现有歌曲卡片只读整理可播放的作品。"""

import json
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse

from chatroom import get_chatroom_names
from config import BASE_DIR, SONGS_DIR
from database import get_db


router = APIRouter()
_NO_STORE = {"Cache-Control": "private, no-store"}
_AUDIO_TYPES = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4"}
_SONG_FILENAME = re.compile(r"song_gen_[a-zA-Z0-9_-]{1,80}\.(mp3|wav|m4a)")


def _song_path(filename: str) -> Path | None:
    if not _SONG_FILENAME.fullmatch(filename):
        return None
    try:
        root = SONGS_DIR.resolve()
        path = (root / filename).resolve()
        if path == root / filename and path.is_file():
            return path
    except (OSError, RuntimeError):
        pass
    return None


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _download_name(title: str, suffix: str) -> str:
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', "_", title)[:64].strip(" .") or "未命名歌曲"
    if re.fullmatch(r"(?i)(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", stem):
        stem = f"歌曲_{stem}"
    return f"{stem}{suffix}"


async def _list_songs(filename: str | None = None) -> list[dict]:
    # 仅枚举仍留在对话里的作品，不把已删消息残留的音频重新显示出来。
    async with get_db() as db:
        async with db.execute(
            """
            SELECT m.attachments, m.created_at AS created_at, 'aion' AS author, 'private' AS source, m.id AS id
            FROM messages m JOIN conversations c ON c.id = m.conv_id
            WHERE m.role = 'assistant' AND instr(m.attachments, ?) > 0
            UNION ALL
            SELECT m.attachments, m.created_at, m.sender AS author,
                   CASE WHEN r.type = 'connor_1v1' THEN 'private' ELSE 'group' END AS source, m.id
            FROM chatroom_messages m JOIN chatroom_rooms r ON r.id = m.room_id
            WHERE m.sender IN ('aion', 'connor') AND instr(m.attachments, ?) > 0
            ORDER BY created_at DESC, id DESC
            """,
            (filename or "generated_song",) * 2,
        ) as cursor:
            rows = await cursor.fetchall()

    songs = {}
    for blob, created_at, author, source, _ in rows:
        try:
            attachments = json.loads(blob)
        except (TypeError, ValueError):
            continue
        if not isinstance(attachments, list):
            continue
        for attachment in attachments:
            if not isinstance(attachment, dict) or attachment.get("type") != "generated_song":
                continue
            url = _text(attachment.get("url"))
            if not url.startswith("/songs/"):
                continue
            name = url.removeprefix("/songs/")
            if filename is not None and name != filename:
                continue
            if name in songs or _song_path(name) is None:
                continue
            title = _text(attachment.get("title")) or "未命名歌曲"
            songs[name] = {
                "id": name,
                "title": title,
                "lyrics": _text(attachment.get("lyrics")),
                "author": author,
                "source": source,
                "created_at": created_at,
                "audio_url": url,
                "download_url": f"/api/song-library/{name}/download",
                "download_name": _download_name(title, Path(name).suffix),
            }
    return list(songs.values())


@router.get("/song-library", include_in_schema=False)
async def song_library_page():
    return FileResponse(BASE_DIR / "static" / "song-library.html", headers=_NO_STORE)


@router.get("/api/song-library")
async def song_library_index():
    _, aion, connor = get_chatroom_names()
    return JSONResponse(
        {"songs": await _list_songs(), "authors": {"aion": aion, "connor": connor}},
        headers=_NO_STORE,
    )


@router.get("/api/song-library/{filename}/download")
async def song_library_download(filename: str):
    path = _song_path(filename)
    songs = await _list_songs(filename) if path is not None else []
    if not songs:
        raise HTTPException(404, "这首歌的音频暂时找不到了", headers=_NO_STORE)
    return FileResponse(
        path, media_type=_AUDIO_TYPES[path.suffix], filename=songs[0]["download_name"], headers=_NO_STORE,
    )
