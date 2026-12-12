"""HTTP routes for 书房 (/study)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from urllib.parse import quote, urlencode
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from local_http import require_local_request

from . import config as study_config
from . import passage, store, threads, recaps
from .coread_client import CoreadError, client

log = logging.getLogger("study")
STATIC = Path(__file__).with_name("static")
NO_CACHE = {"Cache-Control": "no-cache, no-store, must-revalidate"}
_paragraphs: dict[tuple[int, int], str] = {}
_tasks: set[asyncio.Task] = set()


async def require_study_access(request: Request) -> None:
    # 书房代理带 COREAD 所有者凭据：只接受经过小家入口校验的设备，或直接在本机访问。
    verified = getattr(request.state, "home_verified_origin", None)
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "跨站请求已拒绝")
    if verified is None:
        await require_local_request(request)
    elif request.method not in {"GET", "HEAD"} and request.headers.getlist("origin") != [verified]:
        raise HTTPException(403, "跨站请求已拒绝")


router = APIRouter(dependencies=[Depends(require_study_access)])


class StudyAssets(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if Path(path).suffix in {".js", ".css"}:
            response.headers["Cache-Control"] = "no-cache"
        return response


class ReplyBody(BaseModel):
    parent_id: int
    content: str
    invite_discussion: bool = False


class ShelfAction(BaseModel):
    action: str
    target: str | None = None
    reason: str | None = Field(default=None, max_length=300)


class ClipBody(BaseModel):
    kind: str
    source_url: str | None = Field(default=None, max_length=3000)
    title: str | None = Field(default=None, max_length=200)
    author: str | None = Field(default=None, max_length=120)
    reason: str | None = Field(default=None, max_length=300)
    content: str | None = Field(default=None, max_length=800000)


class SaveClipBody(BaseModel):
    token: str = Field(max_length=64)


class ChatReferenceBody(BaseModel):
    book_id: int
    note_id: int | None = None
    target: str


@router.post("/api/study/chat-reference")
async def chat_reference(body: ChatReferenceBody):
    targets = {"aion": ("/chat", "chat", None, ("aion",)),
               "connor": ("/chatroom?view=lumi", "chatroom", "connor_1v1", ("connor",)),
               "group": ("/chatroom", "chatroom", "group", ("aion", "connor"))}
    if body.target not in targets:
        raise HTTPException(400, "请选择一个聊天去向")
    location, draft_target, view, _participants = targets[body.target]
    data = await _owner(f"/v1/books/{body.book_id}/slice?start=0&count=1")
    book = data.get("book") or {}
    params = {"shelf": "user", "book": body.book_id}
    # 草稿只写不可猜的引用，不把草稿阶段的权限当成发送时的权限。
    if body.note_id:
        source = await _owner(f"/v1/books/{body.book_id}/study-reference", "POST",
                              {"note_id": body.note_id, "readers": []})
        if source.get("available") and source.get("generation"):
            params["ref"] = await asyncio.to_thread(
                store.save_chat_reference, body.book_id, body.note_id, source["generation"],
            )
    title = "".join(c for c in str(book.get("title") or "一本书")
                    if c not in ("[", "]", chr(92), chr(10), chr(13)))[:160]
    url = "/study#" + urlencode(params)
    return JSONResponse({"location": location, "draft": {"target": draft_target, "view": view,
                         "text": f"想聊聊《{title}》。[回到书页]({url})"},
                         "book_only": bool(body.note_id and "ref" not in params)}, headers=NO_CACHE)


@router.get("/api/study/chat-reference/{token}")
async def chat_reference_destination(token: str):
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        raise HTTPException(404)
    link = await asyncio.to_thread(store.chat_reference, token)
    if not link:
        raise HTTPException(404)
    book_id = link["book_id"]
    source = await _owner(f"/v1/books/{book_id}/study-reference", "POST",
                          {"note_id": link["note_id"], "readers": [], "generation": link["library_generation"]})
    result = {"book_id": book_id}
    if source.get("available"):
        result["paragraph_idx"] = source["paragraph_idx"]
    return JSONResponse(result, headers=NO_CACHE)


@router.get("/api/study/shelf-notes")
async def shelf_notes(author: str, limit: int = 5, offset: int = 0):
    if author not in study_config.SPEAKERS or not 1 <= limit <= 30 or not 0 <= offset <= 50000:
        raise HTTPException(400, "页边便笺筛选无效")
    # 书架显示谁与当前访问者的权限无关：继续使用当前人的 COREAD 会话。
    query = urlencode({"author": author, "limit": limit, "offset": offset})
    return JSONResponse(await _owner("/v1/shelf-notes?" + query), headers=NO_CACHE)


@router.get("/api/study/journal")
async def journal(reader: str | None = None, limit: int = 40):
    if reader is not None and reader not in study_config.SPEAKERS:
        raise HTTPException(400, "没有这个人的阅读手记")
    values = {"limit": max(1, min(60, limit))}
    if reader:
        values["reader"] = reader
    data = await _owner("/v1/reading-journal?" + urlencode(values))
    return JSONResponse(data, headers=NO_CACHE)


@router.get("/api/study/discussion-invites")
async def discussion_invites():
    return JSONResponse(await _owner("/v1/discussion-invites"), headers=NO_CACHE)


@router.post("/api/study/clip/preview")
async def preview_clip(body: ClipBody):
    return JSONResponse(await _owner("/v1/clips/preview", "POST", body.model_dump(exclude_none=True)), headers=NO_CACHE)


@router.post("/api/study/clip")
async def save_clip(body: SaveClipBody):
    return JSONResponse(await _owner("/v1/clips", "POST", body.model_dump()), headers=NO_CACHE)



async def _owner(path: str, method: str = "GET", body=None):
    try:
        return await asyncio.to_thread(client().owner, path, method, body)
    except CoreadError as exc:
        raise HTTPException(status_code=502 if exc.status in (0, 401, 403) else exc.status, detail=str(exc))


async def _paragraph(book_id: int, idx: int) -> str:
    key = (int(book_id), int(idx))
    if key not in _paragraphs:
        data = await _owner(f"/v1/books/{book_id}/slice?start={idx}&count=1")
        paras = (data or {}).get("paragraphs") or []
        _paragraphs[key] = str(paras[0].get("content") or "") if paras and paras[0].get("idx") == idx else ""
    return _paragraphs[key]


def _people():
    names = study_config.names()
    return [{"key": k, "label": names[k]} for k in study_config.SPEAKERS]


@router.get("/study")
async def study_page():
    return FileResponse(STATIC / "index.html", headers=NO_CACHE)


@router.get("/api/study/recaps")
async def recap_settings():
    return JSONResponse({"config": recaps.current().model_dump(), "models": recaps.options()}, headers=NO_CACHE)


@router.post("/api/study/recaps")
async def save_recaps(body: recaps.RecapConfig):
    from config import SETTINGS, save_settings
    if body.mode != "off" and body.model not in recaps.options():
        raise HTTPException(400, "请先选一条可用的整理线路")
    value = body.model_dump()
    save_settings({**SETTINGS, recaps.KEY: value})
    SETTINGS[recaps.KEY] = value
    return {"ok": True}


class StudyQuery(BaseModel):
    query: str = Field("", max_length=120)
    source: str | None = Field(None, max_length=140)


@router.post("/api/study/search")
async def search_study(body: StudyQuery):
    result = await _owner("/v1/reading/search_study", "POST", body.model_dump(exclude_none=True))
    return JSONResponse(result, headers=NO_CACHE)


@router.get("/api/study/shelf")
async def shelf():
    data = await _owner("/v1/shelves")
    return JSONResponse({"people": _people(), **data}, headers=NO_CACHE)


@router.post("/api/study/shelf/{book_id}")
async def shelf_action(book_id: int, body: ShelfAction):
    return await _owner(f"/v1/shelves/{book_id}", "POST", body.model_dump(exclude_none=True))


@router.get("/api/study/cover/{book_id}/{filename}")
async def cover(book_id: int, filename: str):
    if book_id < 1 or not re.fullmatch(r"[^/\\:%\x00-\x1f]{1,160}\.(?:png|jpe?g|gif|webp|bmp)", filename, re.IGNORECASE):
        raise HTTPException(404)
    path = f"/v1/book-images/{book_id}/{quote(filename, safe='')}?thumb=1"
    try:
        media, image = await asyncio.to_thread(client().owner, path, asset=True)
    except CoreadError:
        raise HTTPException(404) from None
    if media.split(";")[0].lower() not in {"image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"} or len(image) > 8 * 1024 * 1024:
        raise HTTPException(404)
    return Response(image, media_type=media, headers={**NO_CACHE, "X-Content-Type-Options": "nosniff"})


async def _book_state(book_id: int) -> dict:
    data = await _owner(f"/v1/books/{book_id}")
    book = (data or {}).get("book") or {}
    authorship = await asyncio.to_thread(store.authors, book_id)
    comments = threads.normalize((data or {}).get("comments") or [], authorship, study_config.lumi_prefix())
    built = threads.build(comments)
    # Paragraph text for quote-less notes and thread heads (cached; book text is immutable).
    need = {c["paragraph_idx"] for lst in built["cards"].values() for c in lst if not c["selected_text"]}
    need |= {t["paragraph_idx"] for t in built["threads"] if not t["quote"]}
    excerpts = {}
    for idx in sorted(need)[:40]:
        try:
            excerpts[idx] = (await _paragraph(book_id, idx))[:240]
        except HTTPException:
            excerpts[idx] = ""
    marks = await asyncio.to_thread(store.marks, book_id)
    version = hashlib.sha1(json.dumps([[c["id"], c["content"], c["visibility"]] for c in comments]
                                      + [[m["comment_id"], m["speaker"], m["status"]] for m in marks]).encode()).hexdigest()[:16]
    return {"book": {"id": book.get("id", book_id), "title": book.get("title") or "",
                     "source": book.get("source")},
            "cards": built["cards"], "threads": built["threads"], "excerpts": excerpts,
            "marks": marks, "version": version, "_comments": comments, "_root_of": built["root_of"]}


@router.get("/api/study/books/{book_id}")
async def book_view(book_id: int):
    state = await _book_state(book_id)
    state.pop("_comments"); state.pop("_root_of")
    state["people"] = _people()
    return JSONResponse(state, headers=NO_CACHE)



@router.get("/api/study/books/{book_id}/context")
async def context(book_id: int, focus: int = 0, start: int | None = None, count: int | None = None):
    """A short passage around one paragraph, or an exact slice for incremental loading."""
    if start is None or count is None:
        probe = await _owner(f"/v1/books/{book_id}/slice?start=0&count=1")
        total = int((probe or {}).get("total") or ((probe or {}).get("book") or {}).get("total_paragraphs") or 0)
        start, count = passage.initial_window(focus, total)
    else:
        start = max(0, int(start))
        count = max(1, min(int(count), passage.MAX_SLICE))
    data = await _owner(f"/v1/books/{book_id}/slice?start={start}&count={count}")
    book = (data or {}).get("book") or {}
    total = int((data or {}).get("total") or book.get("total_paragraphs") or 0)
    paras = (data or {}).get("paragraphs") or []
    for row in paras:
        _paragraphs[(int(book_id), int(row["idx"]))] = str(row.get("content") or "")
    authorship = await asyncio.to_thread(store.authors, book_id)
    comments = threads.normalize((data or {}).get("comments") or [], authorship, study_config.lumi_prefix())
    built = threads.build(comments)
    thread_of = {}
    for t in built["threads"]:
        thread_of.setdefault(t["paragraph_idx"], []).append(t["key"])
    replies_of = {}
    for card in (item for lst in built["cards"].values() for item in lst):
        replies_of[card["id"]] = card["responses"]
    out = []
    for row in paras:
        idx = int(row["idx"])
        text = str(row.get("content") or "")
        notes = [c for c in comments if c["paragraph_idx"] == idx and c["reply_to"] is None]
        out.append({
            "idx": idx,
            "content": text,
            "marks": passage.highlight_ranges(idx, text, comments),
            "notes": [{
                "id": n["id"], "speaker": n["speaker"], "content": n["content"],
                "selected_text": n["selected_text"], "visibility": n["visibility"],
                "created_at": n["created_at"], "responses": replies_of.get(n["id"], 0),
            } for n in notes],
            "threads": thread_of.get(idx, []),
            "thread": (thread_of.get(idx) or [None])[0],
        })
    first = int(paras[0]["idx"]) if paras else start
    last = int(paras[-1]["idx"]) if paras else start - 1
    flags = passage.edges(first, last, total)
    return JSONResponse({
        "book": {"id": book.get("id", book_id), "title": book.get("title") or "", "total": total},
        "focus": passage.clamp_focus(focus, total),
        "start": first,
        "last": last,
        "paragraphs": out,
        **flags,
    }, headers=NO_CACHE)


@router.post("/api/study/books/{book_id}/reply")
async def reply(book_id: int, body: ReplyBody):
    content = body.content.strip()
    if not content or len(content) > 4000:
        raise HTTPException(400, "回复内容为空或过长")
    state = await _book_state(book_id)
    by_id = {c["id"]: c for c in state["_comments"]}
    parent = by_id.get(body.parent_id)
    root_id = state["_root_of"].get(body.parent_id)
    if not parent or root_id is None:
        raise HTTPException(404, "找不到这条批注")
    targets = []
    if body.invite_discussion:
        shared = threads.build([c for c in by_id.values() if c["visibility"] == "shared"])
        if parent["id"] not in shared["root_of"]:
            raise HTTPException(409, "这条批注没有共读分享，不能邀请讨论")
        targets = threads.addressees(parent["speaker"], content, study_config.names())
        if not targets:
            raise HTTPException(400, "请用 @ 选一位想邀请的人")
    result = await _owner(f"/v1/books/{book_id}/comment", "POST",
                          {"paragraph_idx": parent["paragraph_idx"], "content": content, "reply_to": parent["id"]})
    if not (result or {}).get("ok"):
        raise HTTPException(400, "共读室没有收下这条回复")
    new_id = int(result["id"])
    for speaker in targets:
        await asyncio.to_thread(store.set_mark, new_id, speaker, book_id, "pending")
    if targets:
        task = asyncio.create_task(_answer(book_id, new_id, targets))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    return {"ok": True, "id": new_id, "addressed": targets}


async def _answer(book_id: int, comment_id: int, speakers: list[str]) -> None:
    """Run each addressed AI in turn; later speakers see earlier replies."""
    from .ai_reply import compose

    names = study_config.names()
    for speaker in speakers:
        try:
            state = await _book_state(book_id)
            # 按受邀者自己的书架和已读范围读取，不自动揭开未读内容。
            data = await asyncio.to_thread(
                client().ai_tool, "get_thread", {"book_id": book_id, "comment_id": comment_id}, reader=speaker,
            )
            allowed = threads.normalize((data or {}).get("comments") or [], {}, "")
            target = next((c for c in allowed if c["id"] == comment_id), None)
            if not target:
                await _owner("/v1/discussion-invites", "POST",
                             {"book_id": book_id, "comment_id": comment_id, "target": speaker})
                await asyncio.to_thread(store.set_mark, comment_id, speaker, book_id, "invited")
                continue
            root = next((c for c in allowed if c["reply_to"] is None), None)
            if not root:
                continue
            msgs = allowed
            quote = root["selected_text"]
            meta = await _owner(f"/v1/books/{book_id}/slice?start={root['paragraph_idx']}&count=1")
            title = (meta.get("book") or {}).get("title", "")
            paragraph = await _paragraph(book_id, target["paragraph_idx"])
            text, info = await compose(speaker, book_title=title, paragraph=paragraph,
                                       quote=quote or paragraph[:120], thread_msgs=msgs, names=names)
            if not text:
                await asyncio.to_thread(store.set_mark, comment_id, speaker, book_id, "read")
                continue
            reply_id = await _write_ai(book_id, target, speaker, text)
            await asyncio.to_thread(store.set_mark, comment_id, speaker, book_id, "replied", reply_id)
        except Exception as exc:  # keep the page alive; show a quiet error mark
            log.warning("[study] AI reply failed speaker=%s: %s", speaker, type(exc).__name__)
            await asyncio.to_thread(store.set_mark, comment_id, speaker, book_id, "error",
                                    detail=str(exc)[:200] if isinstance(exc, (CoreadError, RuntimeError)) else type(exc).__name__)


async def _write_ai(book_id: int, target: dict, speaker: str, text: str) -> int:
    content = text
    args = {"book_id": int(book_id), "paragraph_idx": int(target["paragraph_idx"]),
            "content": content, "reply_to": int(target["id"])}
    # MCP 拒绝后不换成知的身份重试；作者和可见性由共读室检查。
    result = await asyncio.to_thread(client().ai_tool, "add_comment", args, reader=speaker)
    new_id = int((result or {})["id"])
    return new_id


@router.delete("/api/study/comments/{comment_id}")
async def delete_comment(comment_id: int):
    result = await _owner(f"/v1/books/comment/{comment_id}", "DELETE")
    await asyncio.to_thread(store.forget_author, comment_id)
    return result or {"ok": True}


def install(app):
    app.include_router(router)
    app.mount("/study-assets", StudyAssets(directory=str(STATIC)), name="study-assets")
