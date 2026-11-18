"""HTTP routes for 书房 (/study)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config as study_config
from . import passage, store, threads
from .coread_client import CoreadError, client

log = logging.getLogger("study")
router = APIRouter()
STATIC = Path(__file__).with_name("static")
NO_CACHE = {"Cache-Control": "no-cache, no-store, must-revalidate"}
_paragraphs: dict[tuple[int, int], str] = {}
_tasks: set[asyncio.Task] = set()


class StudyAssets(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if Path(path).suffix in {".js", ".css"}:
            response.headers["Cache-Control"] = "no-cache"
        return response


class ReplyBody(BaseModel):
    parent_id: int
    content: str
    share: bool = False


class MembersBody(BaseModel):
    members: list[str]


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


@router.get("/api/study/shelf")
async def shelf():
    data = await _owner("/v1/books")
    books = (data or {}).get("books") or []
    records = await asyncio.to_thread(store.shelf_records, [b["id"] for b in books])
    out = []
    for b in books:
        rec = records[int(b["id"])]
        out.append({"id": b["id"], "title": b.get("title") or f"#{b['id']}",
                    "last_opened_at": b.get("last_opened_at"), "comment_count": b.get("comment_count", 0),
                    "owner": rec["owner"], "members": rec["members"], "source": rec["source"]})
    return JSONResponse({"people": _people(), "books": out}, headers=NO_CACHE)


@router.post("/api/study/shelf/{book_id}/members")
async def set_members(book_id: int, body: MembersBody):
    return await asyncio.to_thread(store.set_members, book_id, body.members)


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
    return {"book": {"id": book.get("id", book_id), "title": book.get("title") or ""},
            "cards": built["cards"], "threads": built["threads"], "excerpts": excerpts,
            "marks": marks, "version": version, "_comments": comments, "_root_of": built["root_of"]}


@router.get("/api/study/books/{book_id}")
async def book_view(book_id: int):
    state = await _book_state(book_id)
    records = await asyncio.to_thread(store.shelf_records, [book_id])
    state.pop("_comments"); state.pop("_root_of")
    state["shelf"] = records[int(book_id)]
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
    if not parent:
        raise HTTPException(404, "找不到这条批注")
    root = by_id[state["_root_of"][parent["id"]]]
    names = study_config.names()
    targets = threads.addressees(parent["speaker"], content, names)
    shared = root["visibility"] == "shared"
    if targets and not shared:
        if not body.share:
            targets = []
        else:
            await _owner(f"/v1/books/comment/{root['id']}/visibility", "PATCH", {"visibility": "shared"})
            shared = True
    result = await _owner(f"/v1/books/{book_id}/comment", "POST",
                          {"paragraph_idx": parent["paragraph_idx"], "content": content, "reply_to": parent["id"]})
    if not (result or {}).get("ok"):
        raise HTTPException(400, "共读室没有收下这条回复")
    new_id = int(result["id"])
    await asyncio.to_thread(store.record_author, new_id, book_id, "user")
    for speaker in targets:
        await asyncio.to_thread(store.set_mark, new_id, speaker, book_id, "pending")
    if targets:
        task = asyncio.create_task(_answer(book_id, new_id, targets))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    return {"ok": True, "id": new_id, "addressed": targets,
            "skipped_private": bool(threads.addressees(parent["speaker"], content, names)) and not targets}


async def _answer(book_id: int, comment_id: int, speakers: list[str]) -> None:
    """Run each addressed AI in turn; later speakers see earlier replies."""
    from .ai_reply import compose

    names = study_config.names()
    for speaker in speakers:
        try:
            state = await _book_state(book_id)
            by_id = {c["id"]: c for c in state["_comments"]}
            target = by_id.get(comment_id)
            if not target:
                await asyncio.to_thread(store.set_mark, comment_id, speaker, book_id, "error", detail="回复已被删除")
                continue
            root_id = state["_root_of"][comment_id]
            thread = next((t for t in state["threads"] if any(m["id"] == root_id for m in t["messages"])), None)
            msgs = thread["messages"] if thread else [by_id[root_id], target]
            quote = (thread or {}).get("quote") or by_id[root_id]["selected_text"]
            paragraph = await _paragraph(book_id, target["paragraph_idx"])
            text, info = await compose(speaker, book_title=state["book"]["title"], paragraph=paragraph,
                                       quote=quote or paragraph[:120], thread_msgs=msgs, names=names)
            if not text:
                await asyncio.to_thread(store.set_mark, comment_id, speaker, book_id, "read")
                continue
            reply_id = await _write_ai(book_id, target, speaker, text, names)
            await asyncio.to_thread(store.set_mark, comment_id, speaker, book_id, "replied", reply_id)
        except Exception as exc:  # keep the page alive; show a quiet error mark
            log.warning("[study] AI reply failed speaker=%s: %s", speaker, type(exc).__name__)
            await asyncio.to_thread(store.set_mark, comment_id, speaker, book_id, "error",
                                    detail=str(exc)[:200] if isinstance(exc, (CoreadError, RuntimeError)) else type(exc).__name__)


async def _write_ai(book_id: int, target: dict, speaker: str, text: str, names: dict) -> int:
    content = (study_config.lumi_prefix() + text) if speaker == "connor" else text
    args = {"book_id": int(book_id), "paragraph_idx": int(target["paragraph_idx"]),
            "content": content, "reply_to": int(target["id"])}
    try:
        result = await asyncio.to_thread(client().ai_tool, "add_comment", args)
        new_id = int((result or {})["id"])
    except (CoreadError, KeyError, TypeError, ValueError) as exc:
        # Fallback: write through the owner session, clearly labelled with the speaker.
        log.warning("[study] MCP write failed, using owner fallback: %s", exc)
        result = await _owner(f"/v1/books/{book_id}/comment", "POST", {
            "paragraph_idx": args["paragraph_idx"], "reply_to": args["reply_to"],
            "content": f"【{names[speaker]}】{text}"})
        new_id = int(result["id"])
    await asyncio.to_thread(store.record_author, new_id, book_id, speaker)
    return new_id


@router.delete("/api/study/comments/{comment_id}")
async def delete_comment(comment_id: int):
    result = await _owner(f"/v1/books/comment/{comment_id}", "DELETE")
    await asyncio.to_thread(store.forget_author, comment_id)
    return result or {"ok": True}


def install(app):
    app.include_router(router)
    app.mount("/study-assets", StudyAssets(directory=str(STATIC)), name="study-assets")
