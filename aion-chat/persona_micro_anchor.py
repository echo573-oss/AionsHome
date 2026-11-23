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
    """幂等确保微锚点主表与历史记录表存在。"""
    await db.execute("""
        CREATE TABLE IF NOT EXISTS persona_micro_anchors (
            actor TEXT PRIMARY KEY,
            content TEXT NOT NULL DEFAULT '',
            updated_by TEXT NOT NULL DEFAULT 'manual',
            last_reason TEXT NOT NULL DEFAULT '',
            updated_at REAL NOT NULL
        )
    """)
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
            created_at REAL NOT NULL,
            rolled_back_at REAL
        )
    """)
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_micro_anchor_runs_actor_created "
        "ON persona_micro_anchor_runs(actor, created_at DESC)"
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_micro_anchor_runs_window "
        "ON persona_micro_anchor_runs(actor, window_start_ts, window_end_ts)"
    )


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


async def get_micro_anchor(actor: str) -> dict:
    """读取角色当前随身微锚点与开关状态。"""
    actor = normalize_actor(actor)
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await ensure_persona_micro_anchor_tables(db)
        cur = await db.execute(
            "SELECT * FROM persona_micro_anchors WHERE actor=?",
            (actor,),
        )
        row = await cur.fetchone()
    content = normalize_micro_anchor(row["content"]) if row else ""
    return {
        "actor": actor,
        "content": content,
        "char_count": len(content),
        "max_chars": MICRO_ANCHOR_MAX_CHARS,
        "enabled": is_micro_anchor_enabled(actor),
        "updated_by": (row["updated_by"] if row else "") or "manual",
        "last_reason": (row["last_reason"] if row else "") or "",
        "updated_at": float(row["updated_at"]) if row and row["updated_at"] else None,
    }


async def _upsert_micro_anchor(
    db,
    actor: str,
    content: str,
    *,
    updated_by: str,
    reason: str,
    now: float,
) -> str:
    clean = normalize_micro_anchor(content)
    await db.execute(
        "INSERT INTO persona_micro_anchors(actor, content, updated_by, last_reason, updated_at) "
        "VALUES(?,?,?,?,?) "
        "ON CONFLICT(actor) DO UPDATE SET content=excluded.content, updated_by=excluded.updated_by, "
        "last_reason=excluded.last_reason, updated_at=excluded.updated_at",
        (actor, clean, updated_by, _safe_short(reason, 600), now),
    )
    return clean


async def save_manual_micro_anchor(actor: str, content: str, *, reason: str = "手动编辑") -> dict:
    """手动保存随身微锚点，并记入历史以便随时回退。"""
    actor = normalize_actor(actor)
    now = time.time()
    clean_after = normalize_micro_anchor(content)
    run_id = _run_id()
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await ensure_persona_micro_anchor_tables(db)
        cur = await db.execute(
            "SELECT content FROM persona_micro_anchors WHERE actor=?",
            (actor,),
        )
        row = await cur.fetchone()
        before = normalize_micro_anchor(row["content"]) if row else ""
        await _upsert_micro_anchor(
            db, actor, clean_after, updated_by="manual", reason=reason, now=now,
        )
        if before != clean_after:
            await db.execute(
                "INSERT INTO persona_micro_anchor_runs ("
                "id, actor, trigger, status, model, window_start_ts, window_end_ts, window_label, "
                "summary_count, feedback_count, before_content, after_content, reason, user_message, "
                "raw_response, error, input_fingerprint, created_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
                    now,
                ),
            )
        await db.commit()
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
            "SELECT * FROM persona_micro_anchor_runs WHERE actor=? ORDER BY created_at DESC LIMIT ?",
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
    """将微锚点回退到某条记录修改前的内容。"""
    actor = normalize_actor(actor)
    now = time.time()
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await ensure_persona_micro_anchor_tables(db)
        cur = await db.execute(
            "SELECT * FROM persona_micro_anchor_runs WHERE actor=? AND id=? LIMIT 1",
            (actor, run_id),
        )
        row = await cur.fetchone()
        if not row:
            return {"ok": False, "message": "记录不存在或已删除。"}
        if row["rolled_back_at"]:
            return {"ok": False, "message": "这条记录已经回退过了。"}
        before_content = normalize_micro_anchor(row["before_content"])
        await _upsert_micro_anchor(
            db,
            actor,
            before_content,
            updated_by="rollback",
            reason=f"回退记录 {run_id}",
            now=now,
        )
        await db.execute(
            "UPDATE persona_micro_anchor_runs SET rolled_back_at=? WHERE actor=? AND id=?",
            (now, actor, run_id),
        )
        await db.commit()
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

    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await ensure_persona_micro_anchor_tables(db)
        if trigger == "scheduled":
            dup_cur = await db.execute(
                "SELECT id FROM persona_micro_anchor_runs "
                "WHERE actor=? AND trigger='scheduled' AND window_start_ts=? AND window_end_ts=? LIMIT 1",
                (actor, start_ts, end_ts),
            )
            if await dup_cur.fetchone():
                return {
                    "ok": True,
                    "status": "duplicate",
                    "window_label": label,
                    "message": "该窗口微锚点已经回顾过。",
                }

    current_anchor = await get_micro_anchor(actor)
    before_content = current_anchor["content"]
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
    if daily_memory_summaries or feedback_items:
        async with get_db() as db:
            db.row_factory = aiosqlite.Row
            dup_fp_cur = await db.execute(
                "SELECT id, window_label FROM persona_micro_anchor_runs "
                "WHERE actor=? AND input_fingerprint=? AND status IN ('applied', 'unchanged') "
                "AND rolled_back_at IS NULL "
                "ORDER BY created_at DESC LIMIT 1",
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
    now = time.time()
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

        if should_update and candidate and candidate != before_content:
            status = "applied"
            after_content = candidate
        else:
            status = "unchanged"
            after_content = before_content

        async with get_db() as db:
            await ensure_persona_micro_anchor_tables(db)
            if status == "applied":
                await _upsert_micro_anchor(
                    db,
                    actor,
                    after_content,
                    updated_by="auto" if trigger == "scheduled" else "manual_review",
                    reason=reason or "随身微锚点自维护更新",
                    now=now,
                )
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
                    status,
                    model_key,
                    start_ts,
                    end_ts,
                    label,
                    len(daily_memory_summaries),
                    len(feedback_items),
                    before_content,
                    after_content,
                    reason,
                    user_message,
                    raw_response,
                    "",
                    fingerprint,
                    now,
                ),
            )
            await db.commit()

        updated_anchor = await get_micro_anchor(actor)
        return {
            "ok": True,
            "status": status,
            "run_id": run_id,
            "window_label": label,
            "summary_count": len(daily_memory_summaries),
            "feedback_count": len(feedback_items),
            "before_content": before_content,
            "after_content": after_content,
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
        async with get_db() as db:
            await ensure_persona_micro_anchor_tables(db)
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
                    before_content,
                    before_content,
                    "",
                    "",
                    raw_response,
                    str(exc),
                    fingerprint,
                    now,
                ),
            )
            await db.commit()
        return {
            "ok": False,
            "status": "failed",
            "run_id": run_id,
            "window_label": label,
            "error": str(exc),
            "micro_anchor": current_anchor,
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
