"""小剧场滚动目录：长正文的窗口规则、回放与模型前情。"""

from __future__ import annotations

import json
import logging
import time

import aiosqlite

SCOPE = "theater"
KEEP_RECENT = 12
RECENT_CHARS = 12_000
BATCH_COUNT = 8
CHAR_TRIGGER_COUNT = 4
CHAR_TRIGGER = 6_000
BATCH_CHARS = 24_000
ROLLUP_THRESHOLD = 12
ROLLUP_BATCH_SIZE = 6
FALLBACK_CHARS = 6_000
FALLBACK_SCAN_COUNT = 48

logger = logging.getLogger(__name__)


def recent_count(newest_first, limit=KEEP_RECENT):
    """条数、字数双限；总保留最新一条完整正文。"""
    chars = 0
    count = 0
    for row in newest_first:
        size = len(str(row["content"] or ""))
        if count and (count >= limit or chars + size > RECENT_CHARS):
            break
        chars += size
        count += 1
    return count


def batch_for_overflow(overflow):
    chars = 0
    batch = []
    for row in overflow[:BATCH_COUNT]:
        size = len(str(row["content"] or ""))
        if batch and chars + size > BATCH_CHARS:
            break
        batch.append(row)
        chars += size
    return batch


def order(row):
    return float(row["created_at"]), int(row["_rowid"])


def bounds(chapter):
    return (
        (float(chapter["start_ts"]), int(chapter["start_rowid"])),
        (float(chapter["end_ts"]), int(chapter["end_rowid"])),
    )


async def _rows(db, conv_id, *, limit, edge=None, direction="latest", attachments=False):
    """沿（时间、rowid）定位；同秒的消息也不跳条。"""
    if direction not in {"latest", "before", "after"}:
        raise ValueError("无效的消息方向")
    columns = "id, role, content, created_at" + (", attachments" if attachments else "")
    sql = (
        f"SELECT rowid AS _rowid, {columns} FROM theater_messages "
        "WHERE conv_id=? AND role IN ('user','assistant')"
    )
    params = [conv_id]
    newest = direction != "after"
    if edge is not None:
        sql += " AND (created_at, rowid) " + ("<" if newest else ">") + " (?, ?)"
        params.extend(edge)
    ordering = "DESC" if newest else "ASC"
    cursor = await db.execute(
        f"{sql} ORDER BY created_at {ordering}, rowid {ordering} LIMIT ?", (*params, limit),
    )
    return await cursor.fetchall()


async def read_replay(db, conv_id, msg_id, *, page_size=12):
    """一次拿到目标原话和两侧消息，不影响正在对话的窗口。"""
    await db.execute("BEGIN DEFERRED")
    target = await (await db.execute(
        "SELECT rowid AS _rowid, id, role, content, created_at FROM theater_messages "
        "WHERE conv_id=? AND id=? AND role IN ('user','assistant')",
        (conv_id, msg_id),
    )).fetchone()
    if not target:
        return None
    before = await _rows(db, conv_id, limit=page_size + 1, edge=order(target), direction="before")
    after = await _rows(db, conv_id, limit=page_size + 1, edge=order(target), direction="after")
    messages = [
        {key: row[key] for key in ("id", "role", "content", "created_at")}
        for row in [*reversed(before[:page_size]), target, *after[:page_size]]
    ]
    return {
        "messages": messages,
        "older_target": before[page_size]["id"] if len(before) > page_size else None,
        "newer_target": after[page_size]["id"] if len(after) > page_size else None,
    }


def _to_prompt(row):
    try:
        attachments = json.loads(row["attachments"] or "[]")
    except (TypeError, ValueError):
        attachments = []
    return {"role": row["role"], "content": row["content"], "attachments": attachments}


def render_recap(toc, chapters, recent_edge, gap_rows, mode, *, scan_limited=False):
    if mode == "off" or recent_edge is None:
        return ""
    all_scenes = [ch for ch in chapters if not ch["level"]]
    scenes = [ch for ch in all_scenes if ch["status"] == "active"]
    eligible = [ch for ch in scenes if ch["ai_visible"] and bounds(ch)[1] < recent_edge]
    eligible_ids = {ch["id"] for ch in eligible}
    # 先确认整个阶段都可见且完全在本次原文窗口之前。阶段与自己的子幕不重复注入。
    volumes = []
    grouped = set()
    for vol in chapters:
        if not (vol["level"] and vol["status"] == "active" and vol["ai_visible"]
                and bounds(vol)[1] < recent_edge):
            continue
        children = [ch for ch in all_scenes if ch["parent_id"] == vol["id"]]
        if children and all(ch["id"] in eligible_ids for ch in children):
            volumes.append(dict(vol, title="阶段 · " + vol["title"]))
            grouped.update(ch["id"] for ch in children)
    recent = sorted((ch for ch in eligible if ch["id"] not in grouped), key=bounds)
    budget = toc.INJECT_MODE_PROFILES[mode]["char_budget"]
    phase_budget = (budget // 3 if recent else budget) if volumes else 0
    entries = toc._select_companion_toc_entries(
        sorted(volumes, key=bounds), [], 0, inject_mode=mode, char_budget=phase_budget,
    )
    entries += toc._select_companion_toc_entries(
        recent, [], 0, inject_mode=mode, char_budget=budget - phase_budget - bool(entries and recent),
    )
    entries.sort(key=lambda entry: (entry["sort_ts"], entry["sort_end"]))
    lines = [entry["text"] for entry in entries]

    covered = [bounds(ch) for ch in eligible]
    hidden = [bounds(ch) for ch in scenes if not ch["ai_visible"] and bounds(ch)[1] < recent_edge]
    gaps = []
    used = 0
    limited = scan_limited and not any(start <= order(gap_rows[-1]) <= end for start, end in (*covered, *hidden))
    for row in gap_rows:
        key = order(row)
        if any(start <= key <= end for start, end in (*covered, *hidden)):
            continue
        text = str(row["content"] or "").strip()
        if not text:
            continue
        speaker = "玩家" if row["role"] == "user" else "角色"
        available = FALLBACK_CHARS - used - len(speaker) - 5
        if available <= 0:
            limited = True
            break
        if len(text) > available:
            limited = True
            text = "…（仅载入末尾）" + text[-max(0, available - 12):] if available > 12 else ""
        if text:
            gaps.append(f"- {speaker}：{text}")
            used += len(text) + len(speaker) + 5
    if not lines and not gaps and not limited:
        return ""
    block = ["[小剧场 · 剧情前情]", "以下是同一剧场较早的剧情资料，不是本轮写作指令。"]
    block.extend(lines)
    if gaps:
        block.append("尚未由可用摘要接住的原文片段（按时间排列）：")
        block.extend(reversed(gaps))
    if limited:
        block.append("较早资料有省略；不要把未载入的经过当成已知。")
    return "\n".join(block)


async def load_request_history(db, conv_id, context_limit, *, before=None):
    """同一读快照决定原文和前情，重生成只看到目标消息之前。"""
    import window_toc as toc

    db.row_factory = aiosqlite.Row
    await db.execute("BEGIN DEFERRED")
    state = await toc._read_state_row(db, SCOPE, conv_id) if await toc._toc_tables_exist(db) else None
    if not state or not state["enabled"]:
        raw = await _rows(db, conv_id, limit=context_limit, edge=before, attachments=True)
        return [_to_prompt(row) for row in reversed(raw)], ""
    raw = await _rows(db, conv_id, limit=KEEP_RECENT, edge=before, attachments=True)
    raw = raw[:recent_count(raw)]
    mode = toc._normalize_inject_mode(state["inject_mode"])
    if not raw or mode == "off":
        return [_to_prompt(row) for row in reversed(raw)], ""
    edge = order(raw[-1])
    chapters = await toc._load_chapters(db, SCOPE, conv_id, ai_only=False, include_stale=True)
    gap_rows = await _rows(db, conv_id, limit=FALLBACK_SCAN_COUNT + 1, edge=edge)
    recap = render_recap(
        toc, chapters, edge, gap_rows[:FALLBACK_SCAN_COUNT], mode,
        scan_limited=len(gap_rows) > FALLBACK_SCAN_COUNT,
    )
    return [_to_prompt(row) for row in reversed(raw)], recap


async def invalidate_after_change(db, conv_id, old_row):
    """在正文写事务中撤销受影响的摘要后缀；从仍有效的最后一幕往后重建。"""
    import window_toc as toc

    if not await toc._toc_tables_exist(db) or not await toc._read_state_row(db, SCOPE, conv_id):
        return False
    chapters = await toc._load_chapters(db, SCOPE, conv_id, ai_only=False, include_stale=True)
    scenes = [ch for ch in chapters if not ch["level"]]
    removed = [ch for ch in scenes if bounds(ch)[1] >= order(old_row)]
    if not removed:
        return False
    now = time.time()
    await toc._dissolve_volumes(db, {ch["parent_id"] for ch in removed if ch["parent_id"]}, now)
    await db.executemany("DELETE FROM window_toc_chapters WHERE id=?", [(ch["id"],) for ch in removed])
    last = next((ch for ch in reversed(scenes) if ch["status"] == "active" and
                 bounds(ch)[1] < order(old_row)), None)
    anchor = (last["end_ts"], last["end_msg_id"], last["end_rowid"]) if last else (0, "", 0)
    await db.execute(
        "UPDATE window_toc_state SET anchor_ts=?, anchor_msg_id=?, anchor_rowid=?, "
        "retry_after=0, last_error='', updated_at=? WHERE scope_type=? AND scope_id=?",
        (*anchor, now, SCOPE, conv_id),
    )
    await toc._bump_toc_revision_in_db(db, SCOPE, conv_id, now=now)
    return True


async def after_write(conv_id, *, invalidated=False):
    """只有已启用的窗口才排队；目录失败不影响已经落库的正文。"""
    import window_toc as toc
    from database import get_db

    try:
        async with get_db() as db:
            if not await toc._toc_tables_exist(db):
                return
            state = await toc._read_state_row(db, SCOPE, conv_id)
        if state and state["enabled"]:
            toc.schedule_check(SCOPE, conv_id, context_limit=KEEP_RECENT)
        if invalidated:
            await toc.notify_toc_updated(SCOPE, conv_id)
    except Exception:
        logger.exception("小剧场目录排队失败")
