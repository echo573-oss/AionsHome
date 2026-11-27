"""私聊与聊天室共用的消息游标分页与跳转定位查询。"""

from __future__ import annotations

import aiosqlite

_ALLOWED_SCOPES = frozenset({
    ("messages", "conv_id"),
    ("chatroom_messages", "room_id"),
})


def _validate_scope(table: str, scope_col: str) -> None:
    if (table, scope_col) not in _ALLOWED_SCOPES:
        raise ValueError(f"不支持的消息分页表配置: {table}.{scope_col}")


async def _lookup_cursor(
    db: aiosqlite.Connection,
    table: str,
    scope_col: str,
    scope_id: str,
    msg_id: str | None,
) -> aiosqlite.Row | None:
    if not msg_id:
        return None
    cur = await db.execute(
        f"SELECT rowid, created_at FROM {table} WHERE {scope_col}=? AND id=?",
        (scope_id, msg_id),
    )
    return await cur.fetchone()


async def fetch_message_page(
    db: aiosqlite.Connection,
    *,
    table: str,
    scope_col: str,
    scope_id: str,
    limit: int,
    before: float | None = None,
    before_id: str | None = None,
    after: float | None = None,
    after_id: str | None = None,
    archive_order: bool = False,
) -> list[aiosqlite.Row]:
    """按时间正序返回指定窗口的一页消息，支持 before/before_id 与 after/after_id 游标。"""
    _validate_scope(table, scope_col)

    if before is not None or before_id:
        if archive_order and before_id:
            cur = await db.execute(
                f"SELECT * FROM {table} WHERE {scope_col}=? AND rowid<"
                f"COALESCE((SELECT rowid FROM {table} WHERE {scope_col}=? AND id=?),0) "
                "ORDER BY rowid DESC LIMIT ?",
                (scope_id, scope_id, before_id, limit),
            )
            rows = list(await cur.fetchall())
            rows.reverse()
            return rows

        cursor_row = await _lookup_cursor(db, table, scope_col, scope_id, before_id)
        if not archive_order and cursor_row is not None:
            cur = await db.execute(
                f"SELECT * FROM {table} WHERE {scope_col}=? AND (created_at,rowid)<(?,?) "
                "ORDER BY created_at DESC,rowid DESC LIMIT ?",
                (scope_id, cursor_row["created_at"], cursor_row["rowid"], limit),
            )
            rows = list(await cur.fetchall())
            rows.reverse()
            return rows

        if before is not None:
            cur = await db.execute(
                f"SELECT * FROM {table} WHERE {scope_col}=? AND created_at<? "
                "ORDER BY created_at DESC,rowid DESC LIMIT ?",
                (scope_id, before, limit),
            )
            rows = list(await cur.fetchall())
            rows.reverse()
            return rows

        return []

    if after is not None or after_id:
        cursor_row = await _lookup_cursor(db, table, scope_col, scope_id, after_id)
        cursor_rowid = cursor_row["rowid"] if cursor_row is not None else None
        cursor_ts = cursor_row["created_at"] if cursor_row is not None else after

        if archive_order:
            if cursor_rowid is not None:
                cur = await db.execute(
                    f"SELECT * FROM {table} WHERE {scope_col}=? AND rowid>? ORDER BY rowid ASC LIMIT ?",
                    (scope_id, cursor_rowid, limit),
                )
                return list(await cur.fetchall())
            if cursor_ts is not None:
                cur = await db.execute(
                    f"SELECT * FROM {table} WHERE {scope_col}=? AND created_at>? ORDER BY rowid ASC LIMIT ?",
                    (scope_id, cursor_ts, limit),
                )
                return list(await cur.fetchall())
            return []

        if cursor_ts is not None and cursor_rowid is not None:
            cur = await db.execute(
                f"SELECT * FROM {table} WHERE {scope_col}=? AND (created_at,rowid)>(?,?) "
                "ORDER BY created_at ASC,rowid ASC LIMIT ?",
                (scope_id, cursor_ts, cursor_rowid, limit),
            )
            return list(await cur.fetchall())
        if cursor_ts is not None:
            cur = await db.execute(
                f"SELECT * FROM {table} WHERE {scope_col}=? AND created_at>? "
                "ORDER BY created_at ASC,rowid ASC LIMIT ?",
                (scope_id, cursor_ts, limit),
            )
            return list(await cur.fetchall())
        return []

    order_desc = "rowid DESC" if archive_order else "created_at DESC,rowid DESC"
    cur = await db.execute(
        f"SELECT * FROM {table} WHERE {scope_col}=? ORDER BY {order_desc} LIMIT ?",
        (scope_id, limit),
    )
    rows = list(await cur.fetchall())
    rows.reverse()
    return rows


async def fetch_messages_around(
    db: aiosqlite.Connection,
    *,
    table: str,
    scope_col: str,
    scope_id: str,
    msg_id: str,
    before_count: int,
    after_count: int,
    archive_order: bool = False,
) -> tuple[list[aiosqlite.Row], bool, bool, bool]:
    """获取目标消息及其前后窗口片段，并返回 (rows, found, has_more_older, has_more_newer)。"""
    _validate_scope(table, scope_col)
    before_n = max(0, int(before_count))
    after_n = max(0, int(after_count))

    cur = await db.execute(
        f"SELECT rowid AS _seq, created_at FROM {table} WHERE {scope_col}=? AND id=?",
        (scope_id, msg_id),
    )
    target = await cur.fetchone()
    if target is None:
        return [], False, False, False

    if archive_order:
        order_expr = "rowid"
        placeholders = "?"
        cursor: tuple[object, ...] = (target["_seq"],)
        desc_expr = "rowid DESC"
        asc_expr = "rowid ASC"
    else:
        order_expr = "(created_at,rowid)"
        placeholders = "(?,?)"
        cursor = (target["created_at"], target["_seq"])
        desc_expr = "created_at DESC,rowid DESC"
        asc_expr = "created_at ASC,rowid ASC"

    older_cur = await db.execute(
        f"SELECT * FROM {table} WHERE {scope_col}=? AND {order_expr}<={placeholders} "
        f"ORDER BY {desc_expr} LIMIT ?",
        (scope_id, *cursor, before_n + 2),
    )
    older_rows = list(await older_cur.fetchall())
    has_more_older = len(older_rows) > before_n + 1
    older_rows = older_rows[: before_n + 1]
    older_rows.reverse()

    newer_cur = await db.execute(
        f"SELECT * FROM {table} WHERE {scope_col}=? AND {order_expr}>{placeholders} "
        f"ORDER BY {asc_expr} LIMIT ?",
        (scope_id, *cursor, after_n + 1),
    )
    newer_rows = list(await newer_cur.fetchall())
    has_more_newer = len(newer_rows) > after_n
    newer_rows = newer_rows[:after_n]

    return older_rows + newer_rows, True, has_more_older, has_more_newer
