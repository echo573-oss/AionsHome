"""180 字随身微锚点：常驻生成前最末尾的当下心境与熟度小卡。"""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid

import aiosqlite

from config import load_worldbook, save_worldbook
from database import get_db
from persona_traits import ACTOR_CONNOR, ACTOR_MAIN_AI, list_actor_traits, normalize_actor

MICRO_ANCHOR_MAX_CHARS = 180
MICRO_ANCHOR_HEADER = "[此刻自己的感觉]"
MICRO_ANCHOR_RETENTION_SECONDS = 30 * 24 * 60 * 60
_SENTENCE_END_CHARS = ("。", "！", "？", "；", ".", "!", "?")
_CLAUSE_END_CHARS = ("，", ",", "、", "：", ":")


def normalize_micro_anchor(text: str | None, max_chars: int = MICRO_ANCHOR_MAX_CHARS) -> str:
    """规范化微锚点文本，剥离代码块/标题噪音并严格限制在 max_chars 字以内。"""
    raw = str(text or "").replace("\r\n", "\n").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:text|markdown|md)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```$", "", raw)
    lines = []
    for line in raw.splitlines():
        cleaned_line = re.sub(r"[ \t]+", " ", line).strip()
        if not cleaned_line:
            continue
        if cleaned_line == MICRO_ANCHOR_HEADER:
            continue
        if cleaned_line.startswith(MICRO_ANCHOR_HEADER):
            cleaned_line = cleaned_line[len(MICRO_ANCHOR_HEADER):].lstrip(" ：:").strip()
        if cleaned_line:
            lines.append(cleaned_line)
    cleaned = "\n".join(lines).strip()
    if len(cleaned) <= max_chars:
        return cleaned

    head = cleaned[:max_chars]
    min_sentence_idx = min(max_chars // 2, max(1, max_chars - 1))
    best_sentence = max((head.rfind(ch) for ch in _SENTENCE_END_CHARS), default=-1)
    if best_sentence >= min_sentence_idx:
        return head[: best_sentence + 1].strip()

    min_clause_idx = (max_chars * 2) // 3
    best_clause = max((head.rfind(ch) for ch in _CLAUSE_END_CHARS), default=-1)
    if best_clause >= min_clause_idx:
        return head[:best_clause].rstrip("，,、；;：: \n").strip()

    return head.rstrip("，,、；;：: \n").strip()


def _run_id() -> str:
    return f"ma_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"


def _safe_short(text: str, limit: int = 600) -> str:
    clean = str(text or "").strip()
    return clean if len(clean) <= limit else clean[:limit] + "..."


async def ensure_persona_micro_anchor_tables(db) -> None:
    """幂等确保微锚点主表与历史记录表存在（先只读快检，缺列/缺索引时进入 BEGIN IMMEDIATE 双检序列化迁移）。"""
    async def _needs_migration() -> bool:
        t_cur = await db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name IN ('persona_micro_anchors', 'persona_micro_anchor_runs')"
        )
        tables = {row[0] for row in await t_cur.fetchall()}
        if not {"persona_micro_anchors", "persona_micro_anchor_runs"}.issubset(tables):
            return True
        cols_cur = await db.execute("PRAGMA table_info(persona_micro_anchors)")
        anchor_cols = {row[1] for row in await cols_cur.fetchall()}
        run_cols_cur = await db.execute("PRAGMA table_info(persona_micro_anchor_runs)")
        run_cols = {row[1] for row in await run_cols_cur.fetchall()}
        idx_cur = await db.execute(
            "SELECT name FROM sqlite_master WHERE type='index' "
            "AND name IN ('idx_micro_anchor_runs_actor_created', 'idx_micro_anchor_runs_window')"
        )
        indexes = {row[0] for row in await idx_cur.fetchall()}
        return (
            "version" not in anchor_cols
            or "before_version" not in run_cols
            or "after_version" not in run_cols
            or not {"idx_micro_anchor_runs_actor_created", "idx_micro_anchor_runs_window"}.issubset(indexes)
        )

    if not await _needs_migration():
        return

    started_tx = False
    if not getattr(db, "in_transaction", False):
        await db.execute("BEGIN IMMEDIATE")
        started_tx = True
    try:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS persona_micro_anchors (
                actor TEXT PRIMARY KEY,
                content TEXT NOT NULL DEFAULT '',
                updated_by TEXT NOT NULL DEFAULT 'manual',
                last_reason TEXT NOT NULL DEFAULT '',
                updated_at REAL NOT NULL,
                version INTEGER NOT NULL DEFAULT 0
            )
        """)
        cols_cur = await db.execute("PRAGMA table_info(persona_micro_anchors)")
        cols = {row[1] for row in await cols_cur.fetchall()}
        if "version" not in cols:
            try:
                await db.execute("ALTER TABLE persona_micro_anchors ADD COLUMN version INTEGER NOT NULL DEFAULT 0")
            except aiosqlite.OperationalError as exc:
                if "duplicate column name" not in str(exc).lower():
                    raise
        await db.execute("""
            CREATE TABLE IF NOT EXISTS persona_micro_anchor_runs (
                id TEXT PRIMARY KEY,
                actor TEXT NOT NULL,
                trigger TEXT NOT NULL DEFAULT 'manual',
                status TEXT NOT NULL DEFAULT 'reviewed',
                model TEXT NOT NULL DEFAULT '',
                window_start_ts REAL NOT NULL,
                window_end_ts REAL NOT NULL,
                window_label TEXT NOT NULL DEFAULT '',
                summary_count INTEGER NOT NULL DEFAULT 0,
                feedback_count INTEGER NOT NULL DEFAULT 0,
                before_content TEXT NOT NULL DEFAULT '',
                after_content TEXT NOT NULL DEFAULT '',
                reason TEXT NOT NULL DEFAULT '',
                user_message TEXT NOT NULL DEFAULT '',
                raw_response TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                input_fingerprint TEXT NOT NULL DEFAULT '',
                before_version INTEGER,
                after_version INTEGER,
                created_at REAL NOT NULL,
                rolled_back_at REAL
            )
        """)
        run_cols_cur = await db.execute("PRAGMA table_info(persona_micro_anchor_runs)")
        run_cols = {row[1] for row in await run_cols_cur.fetchall()}
        for col_name, col_type in (("before_version", "INTEGER"), ("after_version", "INTEGER")):
            if col_name not in run_cols:
                try:
                    await db.execute(f"ALTER TABLE persona_micro_anchor_runs ADD COLUMN {col_name} {col_type}")
                except aiosqlite.OperationalError as exc:
                    if "duplicate column name" not in str(exc).lower():
                        raise
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_micro_anchor_runs_actor_created "
            "ON persona_micro_anchor_runs(actor, created_at DESC)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_micro_anchor_runs_window "
            "ON persona_micro_anchor_runs(actor, window_start_ts, window_end_ts)"
        )
        if started_tx:
            await db.commit()
    except BaseException:
        if started_tx:
            await db.rollback()
        raise


def _chatroom_config() -> dict:
    from chatroom import load_chatroom_config

    return load_chatroom_config()


def _save_chatroom_config(cfg: dict) -> None:
    from chatroom import save_chatroom_config

    save_chatroom_config(cfg)


def is_micro_anchor_enabled(actor: str) -> bool:
    """读取角色是否启用每日微锚点自动回顾。"""
    actor = normalize_actor(actor)
    if actor == ACTOR_CONNOR:
        return bool(_chatroom_config().get("connor_persona_micro_anchor_enabled"))
    return bool(load_worldbook().get("persona_micro_anchor_enabled"))


def set_micro_anchor_enabled(actor: str, enabled: bool) -> bool:
    """更新角色每日微锚点自动回顾开关。"""
    actor = normalize_actor(actor)
    flag = bool(enabled)
    if actor == ACTOR_CONNOR:
        cfg = _chatroom_config()
        cfg["connor_persona_micro_anchor_enabled"] = flag
        _save_chatroom_config(cfg)
    else:
        wb = load_worldbook()
        wb["persona_micro_anchor_enabled"] = flag
        save_worldbook(wb)
    return flag


async def _read_anchor_row(db, actor: str) -> dict:
    db.row_factory = aiosqlite.Row
    cur = await db.execute(
        "SELECT actor, content, updated_by, last_reason, updated_at, version "
        "FROM persona_micro_anchors WHERE actor=?",
        (actor,),
    )
    row = await cur.fetchone()
    if not row:
        return {
            "exists": False,
            "content": "",
            "updated_by": "manual",
            "last_reason": "",
            "updated_at": None,
            "version": 0,
        }
    return {
        "exists": True,
        "content": normalize_micro_anchor(row["content"]),
        "updated_by": row["updated_by"] or "manual",
        "last_reason": row["last_reason"] or "",
        "updated_at": float(row["updated_at"]) if row["updated_at"] else None,
        "version": int(row["version"] or 0),
    }


def _anchor_payload(actor: str, row_info: dict) -> dict:
    content = row_info.get("content") or ""
    return {
        "actor": actor,
        "content": content,
        "char_count": len(content),
        "max_chars": MICRO_ANCHOR_MAX_CHARS,
        "enabled": is_micro_anchor_enabled(actor),
        "updated_by": row_info.get("updated_by") or "manual",
        "last_reason": row_info.get("last_reason") or "",
        "updated_at": row_info.get("updated_at"),
        "version": int(row_info.get("version") or 0),
    }


async def get_micro_anchor(actor: str) -> dict:
    """读取角色当前随身微锚点与开关状态。"""
    actor = normalize_actor(actor)
    async with get_db() as db:
        await ensure_persona_micro_anchor_tables(db)
        row_info = await _read_anchor_row(db, actor)
    return _anchor_payload(actor, row_info)


async def _upsert_micro_anchor(
    db,
    actor: str,
    content: str,
    *,
    updated_by: str,
    reason: str,
    now: float,
    expected_version: int | None = None,
) -> tuple[bool, str, int]:
    clean = normalize_micro_anchor(content)
    short_reason = _safe_short(reason, 600)
    if expected_version is not None:
        if expected_version == 0:
            cur = await db.execute(
                "INSERT INTO persona_micro_anchors(actor, content, updated_by, last_reason, updated_at, version) "
                "VALUES(?,?,?,?,?,1) ON CONFLICT(actor) DO NOTHING",
                (actor, clean, updated_by, short_reason, now),
            )
            ok = int(cur.rowcount or 0) == 1
            return ok, clean, 1 if ok else 0
        cur = await db.execute(
            "UPDATE persona_micro_anchors SET content=?, updated_by=?, last_reason=?, updated_at=?, version=version+1 "
            "WHERE actor=? AND version=?",
            (clean, updated_by, short_reason, now, actor, expected_version),
        )
        ok = int(cur.rowcount or 0) == 1
        return ok, clean, (expected_version + 1) if ok else expected_version

    await db.execute(
        "INSERT INTO persona_micro_anchors(actor, content, updated_by, last_reason, updated_at, version) "
        "VALUES(?,?,?,?,?,1) "
        "ON CONFLICT(actor) DO UPDATE SET content=excluded.content, updated_by=excluded.updated_by, "
        "last_reason=excluded.last_reason, updated_at=excluded.updated_at, "
        "version=COALESCE(persona_micro_anchors.version, 0) + 1",
        (actor, clean, updated_by, short_reason, now),
    )
    live = await _read_anchor_row(db, actor)
    return True, clean, int(live.get("version") or 1)


async def save_manual_micro_anchor(actor: str, content: str, *, reason: str = "手动编辑") -> dict:
    """手动保存随身微锚点，并记入历史以便随时回退。"""
    actor = normalize_actor(actor)
    clean_after = normalize_micro_anchor(content)
    run_id = _run_id()
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await ensure_persona_micro_anchor_tables(db)
        await db.execute("BEGIN IMMEDIATE")
        try:
            now = time.time()
            live = await _read_anchor_row(db, actor)
            before = live["content"]
            before_version = int(live["version"] or 0) if live["exists"] else 0
            _, _, after_version = await _upsert_micro_anchor(
                db, actor, clean_after, updated_by="manual", reason=reason, now=now,
            )
            if before != clean_after:
                await db.execute(
                    "INSERT INTO persona_micro_anchor_runs ("
                    "id, actor, trigger, status, model, window_start_ts, window_end_ts, window_label, "
                    "summary_count, feedback_count, before_content, after_content, reason, user_message, "
                    "raw_response, error, input_fingerprint, before_version, after_version, created_at"
                    ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        actor,
                        "manual_edit",
                        "applied",
                        "manual",
                        now,
                        now,
                        "手动编辑",
                        0,
                        0,
                        before,
                        clean_after,
                        _safe_short(reason, 600),
                        "",
                        "",
                        "",
                        "",
                        before_version,
                        after_version,
                        now,
                    ),
                )
            await db.commit()
        except BaseException:
            await db.rollback()
            raise
    return await get_micro_anchor(actor)


async def cleanup_old_micro_anchor_runs(
    actor: str = ACTOR_MAIN_AI,
    max_age_seconds: int = MICRO_ANCHOR_RETENTION_SECONDS,
) -> int:
    actor = normalize_actor(actor)
    cutoff = time.time() - max_age_seconds
    async with get_db() as db:
        await ensure_persona_micro_anchor_tables(db)
        cur = await db.execute(
            "DELETE FROM persona_micro_anchor_runs WHERE actor=? AND created_at < ?",
            (actor, cutoff),
        )
        await db.commit()
        return int(cur.rowcount or 0)


async def list_micro_anchor_runs(actor: str = ACTOR_MAIN_AI, limit: int = 30) -> list[dict]:
    actor = normalize_actor(actor)
    await cleanup_old_micro_anchor_runs(actor)
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await ensure_persona_micro_anchor_tables(db)
        cur = await db.execute(
            "SELECT * FROM persona_micro_anchor_runs WHERE actor=? "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (actor, limit),
        )
        rows = await cur.fetchall()
    return [dict(row) for row in rows]


async def delete_micro_anchor_run(actor: str, run_id: str) -> dict:
    actor = normalize_actor(actor)
    async with get_db() as db:
        await ensure_persona_micro_anchor_tables(db)
        cur = await db.execute(
            "DELETE FROM persona_micro_anchor_runs WHERE actor=? AND id=?",
            (actor, run_id),
        )
        await db.commit()
        deleted = bool(cur.rowcount)
    return {
        "ok": deleted,
        "deleted": deleted,
        "message": "记录已删除。" if deleted else "记录不存在或已删除。",
    }


async def rollback_micro_anchor_run(actor: str, run_id: str) -> dict:
    """将微锚点回退到某条记录修改前的内容（同一事务内按写入版本号与内容双重校验，无版本旧记录保守拒绝）。"""
    actor = normalize_actor(actor)
    now = time.time()
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await ensure_persona_micro_anchor_tables(db)
        await db.execute("BEGIN IMMEDIATE")
        try:
            cur = await db.execute(
                "SELECT * FROM persona_micro_anchor_runs WHERE actor=? AND id=? LIMIT 1",
                (actor, run_id),
            )
            row = await cur.fetchone()
            if not row:
                await db.rollback()
                return {"ok": False, "message": "记录不存在或已删除。"}
            if row["rolled_back_at"]:
                await db.rollback()
                return {"ok": False, "message": "这条记录已经回退过了。"}
            if row["status"] != "applied":
                await db.rollback()
                return {"ok": False, "message": "这条记录没有实际改动微锚点，无需回退。"}
            before_content = normalize_micro_anchor(row["before_content"])
            expected_after = normalize_micro_anchor(row["after_content"])
            raw_after_version = row["after_version"] if "after_version" in row.keys() else None
            live = await _read_anchor_row(db, actor)
            if raw_after_version is None:
                await db.rollback()
                return {
                    "ok": False,
                    "status": "conflict",
                    "conflict": True,
                    "message": "无法安全回退：该历史记录缺少写入版本号，不能仅凭文本一致确认未被后续修改。",
                    "micro_anchor": _anchor_payload(actor, live),
                }
            expected_version = int(raw_after_version)
            if not live["exists"] or int(live["version"]) != expected_version or live["content"] != expected_after:
                await db.rollback()
                return {
                    "ok": False,
                    "status": "conflict",
                    "conflict": True,
                    "message": "无法安全回退：微锚点在这条记录之后已被修改过，为保留最新内容已取消回退。",
                    "micro_anchor": _anchor_payload(actor, live),
                }
            ok_cas, _, _ = await _upsert_micro_anchor(
                db,
                actor,
                before_content,
                updated_by="rollback",
                reason=f"回退记录 {run_id}",
                now=now,
                expected_version=expected_version,
            )
            if not ok_cas:
                live = await _read_anchor_row(db, actor)
                await db.rollback()
                return {
                    "ok": False,
                    "status": "conflict",
                    "conflict": True,
                    "message": "无法安全回退：微锚点版本已变化，为保留最新内容已取消回退。",
                    "micro_anchor": _anchor_payload(actor, live),
                }
            upd = await db.execute(
                "UPDATE persona_micro_anchor_runs SET rolled_back_at=? "
                "WHERE actor=? AND id=? AND rolled_back_at IS NULL",
                (now, actor, run_id),
            )
            if int(upd.rowcount or 0) != 1:
                await db.rollback()
                return {"ok": False, "message": "这条记录已经回退过了。"}
            await db.commit()
        except BaseException:
            await db.rollback()
            raise
    anchor = await get_micro_anchor(actor)
    return {"ok": True, "message": "微锚点已回退到修改前。", "micro_anchor": anchor}


def _input_fingerprint(
    before_content: str,
    daily_memory_summaries: list[dict],
    feedback_items: list[dict],
) -> str:
    payload = {
        "before_content": before_content,
        "daily_memory_summaries": [
            {
                "id": item.get("id") or "",
                "source_start_ts": item.get("source_start_ts") or 0,
                "source_end_ts": item.get("source_end_ts") or 0,
                "summary": item.get("summary") or "",
            }
            for item in daily_memory_summaries
        ],
        "feedback": [
            {
                "source": item.get("source") or "",
                "message_id": item.get("message_id") or "",
                "rating": item.get("rating") or "",
                "reason": item.get("reason") or "",
                "feedback_updated_at": item.get("feedback_updated_at") or 0,
            }
            for item in feedback_items
        ],
    }
    payload["daily_memory_summaries"].sort(key=lambda item: (item["source_start_ts"], item["id"]))
    payload["feedback"].sort(key=lambda item: (item["source"], item["message_id"]))
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _build_micro_anchor_prompt(
    *,
    actor: str,
    ai_name: str,
    user_name: str,
    persona_text: str,
    before_content: str,
    recent_runs: list[dict],
    traits: dict,
    recent_thoughts: list[dict],
    daily_memory_summaries: list[dict],
    feedback_items: list[dict],
    window_label: str,
) -> list[dict]:
    payload = {
        "target_actor": actor,
        "window": window_label,
        "ai_name": ai_name,
        "user_name": user_name,
        "base_persona_readonly": _safe_short(persona_text, 2000),
        "current_micro_anchor": before_content,
        "recent_micro_anchor_runs": [
            {
                "window": run.get("window_label") or "",
                "status": run.get("status") or "",
                "reason": _safe_short(run.get("reason") or "", 240),
                "after_content": run.get("after_content") or "",
            }
            for run in recent_runs
        ],
        "confirmed_traits": [t["text"] for t in traits.get("confirmed") or []],
        "observing_traits": [
            f"{t['text']}（确认 {t['evidence_count']} 次）"
            for t in (traits.get("observing") or [])[:8]
        ],
        "recent_thoughts": [t.get("content") or "" for t in recent_thoughts if t.get("content")],
        "daily_memory_summaries": daily_memory_summaries,
        "feedback": [
            {
                "source": item.get("source") or "",
                "room": item.get("room_title") or "",
                "rating": item.get("rating") or "",
                "reason": item.get("reason") or "",
                "message": _safe_short(item.get("message_content") or "", 500),
            }
            for item in feedback_items
        ],
    }
    instruction = f"""
你是 {ai_name}。现在请用你自己的第一人称，轻看一眼你随身带着的那张「180 字随身微锚点」小卡片（用于让你在日常闲聊、没命中记忆或长对话时，依然稳住此刻自己的熟度、站位和活人手感）。

这张卡和正式人设、习惯列表的分工不同：
1. 你自己底层的人设（base_persona_readonly）保持留白，不要搬运原文。
2. 这张微锚点只写三样东西：
   - 此刻我和 {user_name} 相处的熟度与日常氛围；
   - 我自己这段时间的立场倾向、说话质感与分寸（不是规定句式，而是我自己长出来的态度）；
   - 最近刚磨合或心里顺带着留意的 1～2 件小事（翻篇就自然放下，让位给新感受）。
3. 严禁写成「1. 必须… 2. 禁止…」的客服规则清单，也严禁写具体台词示范或固定口癖例句，避免套路化。
4. 总长度严格不超过 {MICRO_ANCHOR_MAX_CHARS} 个中文字符，建议 90～170 字、自然松弛的一小段第一人称心里话。
5. 如果当前卡片（current_micro_anchor）已经很贴合当下的状态、今天并没有明显的新变化或需要吸收的反馈，请直接设 should_update=false 并原样保持，不要为了改而硬改。
6. 当天若有赞/踩反馈，请重点参考其中点出的“舒服处”或“出戏开关”，用你自己的感受轻揉进去，不要照抄用户原话。

只返回 JSON，不要 Markdown：
{{
  "should_update": true,
  "content": "不超过 {MICRO_ANCHOR_MAX_CHARS} 字的第一人称微锚点正文；若 should_update 为 false 可留空",
  "reason": "简短说明为什么微调或为什么保持不变",
  "user_message": "给 {user_name} 看的一句简短心声（可为空）"
}}
"""
    return [
        {"role": "user", "content": instruction.strip()},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, indent=2)},
    ]


async def _scheduled_micro_anchor_gate(db, actor: str, start_ts: float, end_ts: float, label: str) -> dict | None:
    from persona_evolution import (
        SCHEDULED_MAX_RETRY_ATTEMPTS,
        _format_retry_wait,
        check_scheduled_window_gate,
    )

    decision, info = await check_scheduled_window_gate(
        db,
        table="persona_micro_anchor_runs",
        actor=actor,
        start_ts=start_ts,
        end_ts=end_ts,
        terminal_success_statuses=("applied", "unchanged", "skipped", "conflict"),
    )
    if decision == "ready":
        return None
    if decision == "done":
        return {
            "ok": True,
            "status": "duplicate",
            "run_id": (info or {}).get("id") or "",
            "window_label": label,
            "message": "该窗口微锚点已经回顾过。",
        }
    if decision == "backoff":
        retry_after = float((info or {}).get("retry_after_seconds") or 0)
        return {
            "ok": True,
            "status": "retry_pending",
            "retry_after_seconds": round(retry_after, 1),
            "retry_count": int((info or {}).get("failed_count") or 0),
            "max_retries": SCHEDULED_MAX_RETRY_ATTEMPTS,
            "window_label": label,
            "message": f"微锚点上次自动回顾失败，将在 {_format_retry_wait(retry_after)} 后自动重试。",
        }
    return {
        "ok": False,
        "status": "retry_exhausted",
        "retry_count": int((info or {}).get("failed_count") or 0),
        "max_retries": SCHEDULED_MAX_RETRY_ATTEMPTS,
        "window_label": label,
        "message": "微锚点自动重试次数已达上限或遇到不可恢复配置错误，可手动点击「立即回顾」。",
    }


async def run_micro_anchor_review(
    actor: str = ACTOR_MAIN_AI,
    *,
    trigger: str = "manual",
    window_mode: str = "current",
    window_date: str | None = None,
    _window_override: tuple[float, float, str] | None = None,
) -> dict:
    """执行一次 180 字随身微锚点回顾（支持定时补跑与手动触发）。"""
    from persona_evolution import (
        _actor_display_names,
        _actor_model,
        _call_actor_model,
        _compile_ai_persona_sections,
        _current_actor_sections,
        _extract_json,
        acquire_inflight_lock,
        current_test_window,
        date_window,
        fetch_actor_daily_memory_summaries,
        fetch_actor_feedback,
        previous_closed_window,
    )
    from recent_thoughts import list_active_recent_thoughts

    actor = normalize_actor(actor)
    names = _actor_display_names(actor)
    target_name = names["target_name"]
    user_name = names["user_name"]
    await cleanup_old_micro_anchor_runs(actor)

    if _window_override is not None:
        start_ts, end_ts, label = _window_override
    elif window_date:
        start_ts, end_ts, label = date_window(window_date)
    elif window_mode == "previous":
        start_ts, end_ts, label = previous_closed_window()
    else:
        start_ts, end_ts, label = current_test_window()

    if trigger == "scheduled":
        async with get_db() as db:
            await ensure_persona_micro_anchor_tables(db)
            gated = await _scheduled_micro_anchor_gate(db, actor, start_ts, end_ts, label)
        if gated is not None:
            return gated

    current_anchor = await get_micro_anchor(actor)
    before_content = current_anchor["content"]
    before_version = int(current_anchor.get("version") or 0)
    before_updated_at = current_anchor.get("updated_at")
    daily_memory_summaries = await fetch_actor_daily_memory_summaries(actor, start_ts, end_ts)
    feedback_items = await fetch_actor_feedback(actor, start_ts, end_ts)
    thought_actor = "connor" if actor == ACTOR_CONNOR else "aion"
    try:
        recent_thoughts = await list_active_recent_thoughts(thought_actor, limit=5)
    except Exception:
        recent_thoughts = []

    if not daily_memory_summaries and not feedback_items:
        if trigger == "scheduled":
            return {
                "ok": True,
                "status": "skipped",
                "window_label": label,
                "message": "本窗口没有新聊天摘要或赞/踩反馈，微锚点已跳过。",
            }
        # 手动触发允许冷启动生成初版或根据最近想法回顾；若毫无素材则记录 skipped
        if before_content and not recent_thoughts:
            run_id = _run_id()
            now = time.time()
            async with get_db() as db:
                await ensure_persona_micro_anchor_tables(db)
                await db.execute(
                    "INSERT INTO persona_micro_anchor_runs ("
                    "id, actor, trigger, status, model, window_start_ts, window_end_ts, window_label, "
                    "summary_count, feedback_count, before_content, after_content, reason, created_at"
                    ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        actor,
                        trigger,
                        "skipped",
                        "",
                        start_ts,
                        end_ts,
                        label,
                        0,
                        0,
                        before_content,
                        before_content,
                        "本窗口没有新的聊天摘要或赞/踩反馈，微锚点保持不变。",
                        now,
                    ),
                )
                await db.commit()
            return {
                "ok": True,
                "status": "skipped",
                "run_id": run_id,
                "window_label": label,
                "micro_anchor": current_anchor,
                "message": "这个窗口里还没有新的聊天摘要或赞/踩反馈，微锚点已跳过。",
            }

    fingerprint = _input_fingerprint(before_content, daily_memory_summaries, feedback_items)
    lock_key = ("micro_anchor", actor, fingerprint if (daily_memory_summaries or feedback_items) else f"{start_ts}:{end_ts}")

    async with acquire_inflight_lock(lock_key):
        if trigger == "scheduled":
            async with get_db() as db:
                await ensure_persona_micro_anchor_tables(db)
                gated = await _scheduled_micro_anchor_gate(db, actor, start_ts, end_ts, label)
            if gated is not None:
                return gated

        current_anchor = await get_micro_anchor(actor)
        before_content = current_anchor["content"]
        before_version = int(current_anchor.get("version") or 0)
        before_updated_at = current_anchor.get("updated_at")
        fingerprint = _input_fingerprint(before_content, daily_memory_summaries, feedback_items)

        if daily_memory_summaries or feedback_items:
            async with get_db() as db:
                db.row_factory = aiosqlite.Row
                dup_fp_cur = await db.execute(
                    "SELECT id, window_label FROM persona_micro_anchor_runs "
                    "WHERE actor=? AND input_fingerprint=? AND status IN ('applied', 'unchanged', 'conflict') "
                    "AND rolled_back_at IS NULL "
                    "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                    (actor, fingerprint),
                )
                dup_fp = await dup_fp_cur.fetchone()
            if dup_fp:
                return {
                    "ok": True,
                    "status": "duplicate",
                    "run_id": dup_fp["id"],
                    "window_label": dup_fp["window_label"] or label,
                    "micro_anchor": current_anchor,
                    "message": "这一批窗口材料已经回顾过，微锚点保持最新。",
                }

        model_key = await _actor_model(actor)
        run_id = _run_id()
        recent_runs = await list_micro_anchor_runs(actor, limit=2)
        traits = await list_actor_traits(actor)
        persona_sections = _current_actor_sections(actor)
        persona_text = _compile_ai_persona_sections(persona_sections, actor=actor)
        messages = _build_micro_anchor_prompt(
            actor=actor,
            ai_name=target_name,
            user_name=user_name,
            persona_text=persona_text,
            before_content=before_content,
            recent_runs=recent_runs,
            traits=traits,
            recent_thoughts=recent_thoughts,
            daily_memory_summaries=daily_memory_summaries,
            feedback_items=feedback_items,
            window_label=label,
        )

        raw_response = ""
        try:
            raw_response = await _call_actor_model(actor, messages, model_key)
            parsed = _extract_json(raw_response)
            should_update = bool(parsed.get("should_update"))
            candidate = normalize_micro_anchor(parsed.get("content") or "")
            reason = _safe_short(str(parsed.get("reason") or ""), 600)
            user_message = _safe_short(str(parsed.get("user_message") or ""), 600)
            want_update = bool(should_update and candidate and candidate != before_content)

            commit_now = time.time()
            scheduled_gate_in_tx: dict | None = None
            conflict = False
            live_content = before_content
            run_before = before_content
            run_after = candidate if want_update else before_content
            status = "applied" if want_update else "unchanged"
            error_msg = ""
            run_before_version: int | None = before_version if want_update else None
            run_after_version: int | None = None

            async with get_db() as db:
                db.row_factory = aiosqlite.Row
                await ensure_persona_micro_anchor_tables(db)
                await db.execute("BEGIN IMMEDIATE")
                try:
                    if trigger == "scheduled":
                        scheduled_gate_in_tx = await _scheduled_micro_anchor_gate(db, actor, start_ts, end_ts, label)
                    if scheduled_gate_in_tx is not None:
                        await db.rollback()
                    else:
                        live = await _read_anchor_row(db, actor)
                        live_content = live["content"]
                        changed_while_waiting = (
                            live["version"] != before_version
                            or live["content"] != before_content
                            or live["updated_at"] != before_updated_at
                        )
                        if want_update:
                            if changed_while_waiting:
                                conflict = True
                                status = "conflict"
                                run_before = live_content
                                run_after = candidate
                                run_before_version = int(live["version"] or 0)
                                run_after_version = None
                                error_msg = "等待回顾期间微锚点已有新保存，已保留当前内容，未覆盖。"
                            else:
                                ok_cas, saved_content, saved_version = await _upsert_micro_anchor(
                                    db,
                                    actor,
                                    candidate,
                                    updated_by="auto" if trigger == "scheduled" else "manual_review",
                                    reason=reason or "随身微锚点自维护更新",
                                    now=commit_now,
                                    expected_version=before_version if live["exists"] else 0,
                                )
                                if not ok_cas:
                                    live = await _read_anchor_row(db, actor)
                                    conflict = True
                                    status = "conflict"
                                    live_content = live["content"]
                                    run_before = live_content
                                    run_after = candidate
                                    run_before_version = int(live["version"] or 0)
                                    run_after_version = None
                                    error_msg = "等待回顾期间微锚点已有新保存，已保留当前内容，未覆盖。"
                                else:
                                    status = "applied"
                                    run_before = before_content
                                    run_after = saved_content
                                    run_before_version = before_version if live["exists"] else 0
                                    run_after_version = saved_version
                        else:
                            status = "unchanged"
                            run_before = live_content
                            run_after = live_content
                            run_before_version = int(live["version"] or 0)
                            run_after_version = None

                        await db.execute(
                            "INSERT INTO persona_micro_anchor_runs ("
                            "id, actor, trigger, status, model, window_start_ts, window_end_ts, window_label, "
                            "summary_count, feedback_count, before_content, after_content, reason, user_message, "
                            "raw_response, error, input_fingerprint, before_version, after_version, created_at"
                            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                run_id,
                                actor,
                                trigger,
                                status,
                                model_key,
                                start_ts,
                                end_ts,
                                label,
                                len(daily_memory_summaries),
                                len(feedback_items),
                                run_before,
                                run_after,
                                reason,
                                user_message,
                                raw_response,
                                error_msg,
                                fingerprint,
                                run_before_version,
                                run_after_version,
                                commit_now,
                            ),
                        )
                        await db.commit()
                except BaseException:
                    await db.rollback()
                    raise

            if scheduled_gate_in_tx is not None:
                return scheduled_gate_in_tx

            updated_anchor = await get_micro_anchor(actor)
            if conflict:
                return {
                    "ok": True,
                    "status": "conflict",
                    "conflict": True,
                    "run_id": run_id,
                    "window_label": label,
                    "summary_count": len(daily_memory_summaries),
                    "feedback_count": len(feedback_items),
                    "before_content": before_content,
                    "current_content": updated_anchor["content"],
                    "candidate_content": candidate,
                    "after_content": candidate,
                    "reason": reason,
                    "user_message": user_message,
                    "micro_anchor": updated_anchor,
                    "message": "等待回顾期间已有手改保存，已保留你的修改并保留候选稿在记录中。",
                }

            return {
                "ok": True,
                "status": status,
                "run_id": run_id,
                "window_label": label,
                "summary_count": len(daily_memory_summaries),
                "feedback_count": len(feedback_items),
                "before_content": run_before,
                "after_content": run_after,
                "reason": reason,
                "user_message": user_message,
                "micro_anchor": updated_anchor,
                "message": (
                    f"{target_name} 已轻调了随身微锚点。"
                    if status == "applied"
                    else f"{target_name} 回顾后觉得当前手感正好，微锚点保持不变。"
                ),
            }
        except Exception as exc:
            fail_now = time.time()
            try:
                async with get_db() as db:
                    await ensure_persona_micro_anchor_tables(db)
                    live = await _read_anchor_row(db, actor)
                    await db.execute(
                        "INSERT INTO persona_micro_anchor_runs ("
                        "id, actor, trigger, status, model, window_start_ts, window_end_ts, window_label, "
                        "summary_count, feedback_count, before_content, after_content, reason, user_message, "
                        "raw_response, error, input_fingerprint, created_at"
                        ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            run_id,
                            actor,
                            trigger,
                            "failed",
                            model_key,
                            start_ts,
                            end_ts,
                            label,
                            len(daily_memory_summaries),
                            len(feedback_items),
                            live["content"],
                            live["content"],
                            "",
                            "",
                            raw_response,
                            str(exc),
                            fingerprint,
                            fail_now,
                        ),
                    )
                    await db.commit()
            except Exception:
                pass
            return {
                "ok": False,
                "status": "failed",
                "run_id": run_id,
                "window_label": label,
                "error": str(exc),
                "micro_anchor": await get_micro_anchor(actor),
                "message": f"{target_name} 随身微锚点回顾失败。",
            }


async def build_micro_anchor_prompt(who: str) -> str:
    """构建注入状态通道末尾的随身微锚点文本；未填写时返回空串。"""
    actor = normalize_actor(who)
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await ensure_persona_micro_anchor_tables(db)
        cur = await db.execute(
            "SELECT content FROM persona_micro_anchors WHERE actor=?",
            (actor,),
        )
        row = await cur.fetchone()
    content = normalize_micro_anchor(row["content"]) if row else ""
    if not content:
        return ""
    return f"{MICRO_ANCHOR_HEADER}\n{content}"
