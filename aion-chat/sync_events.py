"""Durable cross-device event helpers.

Legacy WebSocket event names stay intact so older clients keep working.  A
monotonic ``sync_seq`` is added to the same payload, and reconnecting clients
can replay those exact messages through ``/api/sync/changes``.
"""

from __future__ import annotations

import json
import copy
import time
from typing import Any

from database import get_db


_ENTITY_BY_EVENT = {
    "conv_created": "conversation",
    "conv_updated": "conversation",
    "conv_deleted": "conversation",
    "msg_created": "message",
    "msg_updated": "message",
    "msg_deleted": "message",
    "chatroom_msg_created": "chatroom_message",
    "chatroom_msg_updated": "chatroom_message",
    "chatroom_msg_deleted": "chatroom_message",
    "chatroom_room_created": "chatroom_room",
    "chatroom_room_updated": "chatroom_room",
    "chatroom_room_deleted": "chatroom_room",
    "memory_added": "memory",
    "memory_updated": "memory",
    "memory_deleted": "memory",
    "memory_collection_changed": "memory",
    "moment_new": "moment",
    "moment_updated": "moment",
    "moment_deleted": "moment",
    "moment_comment": "moment_comment",
    "moment_comment_deleted": "moment_comment",
    "moment_reaction": "moment_reaction",
    "moment_reaction_removed": "moment_reaction",
    "chatroom_settings_updated": "chatroom_settings",
}


def is_sync_event_type(event_type: str) -> bool:
    return event_type in _ENTITY_BY_EVENT


def require_private_cursor(event: dict) -> None:
    # 私聊不能回到“先提交消息、广播时再补事件”。重发既有消息显式带空游标。
    if _ENTITY_BY_EVENT.get(event.get("type")) == "message" and "sync_seq" not in event:
        raise ValueError("私聊消息必须在写入事务中登记同步事件")


def sanitize_sync_event(event: dict) -> dict:
    """Keep hidden persona metadata out of durable reconnect payloads."""
    cleaned = copy.deepcopy(event)
    data = cleaned.get("data") if isinstance(cleaned.get("data"), dict) else None
    if data is not None and isinstance(data.get("content"), str):
        from autonomy_state import strip_autonomy_state
        data["content"] = strip_autonomy_state(data["content"])
    return cleaned


def _entity_id(event_type: str, data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    for key in ("id", "message_id", "comment_id", "moment_id", "room_id", "conv_id"):
        value = data.get(key)
        if value is not None and str(value):
            return str(value)
    return ""


async def append_sync_event(db, event: dict) -> int | None:
    """Append a supported event using the caller's transaction."""
    event = sanitize_sync_event(event)
    event_type = str(event.get("type") or "")
    entity_type = _ENTITY_BY_EVENT.get(event_type)
    if not entity_type:
        return None
    data = event.get("data")
    cursor = await db.execute(
        "INSERT INTO sync_events (event_type, entity_type, entity_id, payload, created_at) "
        "VALUES (?,?,?,?,?)",
        (
            event_type,
            entity_type,
            _entity_id(event_type, data),
            json.dumps(data, ensure_ascii=False, separators=(",", ":")),
            time.time(),
        ),
    )
    lastrowid = getattr(cursor, "lastrowid", None)
    if lastrowid is None or cursor.rowcount == 0:
        raise RuntimeError("同步事件缺少持久游标")
    seq = int(lastrowid)
    # 同事务和独立提交共用同一个补读窗口，不能只靠后者触发清理。
    if seq % 100 == 0:
        await db.execute("DELETE FROM sync_events WHERE seq <= ?", (seq - 20_000,))
    return seq


def attach_sync_seq(event: dict, seq: int | None) -> dict:
    payload = dict(event)
    payload["sync_seq"] = int(seq) if seq is not None else None
    return payload


async def persist_sync_event(event: dict) -> int | None:
    """Persist an event when the caller cannot share its write transaction."""
    async with get_db() as db:
        seq = await append_sync_event(db, event)
        if seq is not None:
            await db.commit()
        return seq


async def broadcast_synced(broadcaster, event: dict, seq: int | None = None) -> dict:
    """Broadcast once, preserving the legacy type and adding a durable cursor."""
    if seq is None:
        require_private_cursor(event)
    from expressive_voice import prepare_message
    await prepare_message(event)
    if seq is None and "sync_seq" not in event:
        try:
            seq = await persist_sync_event(event)
        except Exception:
            # Startup migrations and isolated tests may briefly precede the
            # table.  Live delivery still works; foreground refresh is the
            # final safety net until the table is available.
            seq = None
    payload = attach_sync_seq(event, seq if seq is not None else event.get("sync_seq"))
    await broadcaster.broadcast(payload)
    return payload
