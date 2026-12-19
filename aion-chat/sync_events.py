"""Durable cross-device event helpers.

Legacy WebSocket event names stay intact so older clients keep working.  A
monotonic ``sync_seq`` is added to the same payload, and reconnecting clients
can replay those exact messages through ``/api/sync/changes``.
"""

from __future__ import annotations

from database import get_db
from sync_log import (
    append_sync_event, attach_sync_seq, is_sync_event_type, require_private_cursor, sanitize_sync_event,
)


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
