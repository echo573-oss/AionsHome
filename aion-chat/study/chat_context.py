"""Resolve exactly one explicit book link at each provider dispatch, never in stored history."""
from __future__ import annotations

import asyncio
import re
import sqlite3

from context_blocks import CTX_EXTERNAL, context_message
from system_logs import private_model_call
from . import store
from .coread_client import CoreadError, client

_LINK = re.compile(r"\[回到书页\]\(/study#shelf=user&book=(\d{1,15})&ref=([a-f0-9]{32})\)")


def chatroom_audience(room_type: str) -> tuple[str, ...]:
    return {"group": ("aion", "connor"), "connor_1v1": ("connor",)}.get(room_type, ())


async def resolve_study_context(text: str, audience: tuple[str, ...]):
    link = _LINK.search(text or "")
    if not link or not audience or any(person not in {"aion", "connor"} for person in audience):
        return None
    try:
        async with asyncio.timeout(3.2):
            record = await asyncio.to_thread(store.chat_reference, link[2])
            if not record or record["book_id"] != int(link[1]):
                return None
            data = await asyncio.to_thread(
                client().owner, f"/v1/books/{record['book_id']}/study-reference", "POST",
                {"note_id": record["note_id"], "readers": sorted(set(audience)),
                 "generation": record["library_generation"]},
            )
    except (CoreadError, TimeoutError, OSError, sqlite3.Error):
        return None
    if not isinstance(data, dict) or not data.get("available"):
        return None
    parts = [f"[当前消息引用的书房讨论] 《{data.get('title', '')}》\n"
             "这些是这次谈话参与者都能查看的书页材料。自然接着聊，不把原话整段搬进回复。"]
    if data.get("original"):
        parts.append(f"原文片段：\n{str(data['original'])[:1300]}")
    for note in (data.get("notes") or [])[:8]:
        mark = "（用户选中）" if note.get("id") == data.get("selected_id") else ""
        parts.append(f"{note.get('display_name') or '共读者'}{mark}：{str(note.get('content') or '')[:420]}")
    return context_message(CTX_EXTERNAL, "\n\n".join(parts)[:5000])


async def stream_with_study_reference(prompts, text, audience, meta, generate):
    context = await resolve_study_context(text, audience)
    if context is None:
        async for chunk in generate(prompts):
            yield chunk
        return

    # 不改真实对话、召回输入或共享日志；热 CLI 会话也不留下一份可继续读取的正文。
    dispatch = list(prompts)
    index = next((i for i, msg in enumerate(dispatch) if not msg.get("_ctx") and msg.get("role") != "system"), len(dispatch))
    dispatch.insert(index, context)
    sentinel = object()
    previous = meta.get("_ephemeral_session", sentinel)
    meta["_ephemeral_session"] = True
    try:
        with private_model_call():
            async for chunk in generate(dispatch):
                yield chunk
    finally:
        if previous is sentinel:
            meta.pop("_ephemeral_session", None)
        else:
            meta["_ephemeral_session"] = previous
