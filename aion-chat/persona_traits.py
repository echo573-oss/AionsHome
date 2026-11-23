"""结构化人格习惯/雷点条目管理：观察区 → 累计确认转正（上限 10 条）。"""

from __future__ import annotations

import json
import re
import time
import uuid

import aiosqlite

from database import get_db

ACTOR_MAIN_AI = "main_ai"
ACTOR_CONNOR = "connor"
EVOLUTION_ACTORS = {ACTOR_MAIN_AI, ACTOR_CONNOR}

MAX_CONFIRMED_TRAITS = 10
MAX_OBSERVING_TRAITS = 20
PROMOTE_THRESHOLD = 2
OBSERVING_EXPIRE_SECONDS = 30 * 24 * 60 * 60
TRAIT_MAX_LEN = 80
VALID_CATEGORIES = ("habit", "boundary", "stance")
CATEGORY_LABELS = {
    "habit": "相处习惯",
    "boundary": "沟通雷点",
    "stance": "立场倾向",
}
TRAITS_PROMPT_HEADER = "[相处沉淀下来的习惯]"


def normalize_actor(actor: str | None) -> str:
    """将角色别名统一映射为 main_ai 或 connor。"""
    raw = (actor or "").strip().lower()
    if raw in ("", "ai", "aion", "main_ai", "main-ai"):
        return ACTOR_MAIN_AI
    if raw in ("connor", "lumi"):
        return ACTOR_CONNOR
    raise ValueError(f"Unsupported persona actor: {actor}")


def normalize_category(category: str | None) -> str:
    value = (category or "").strip().lower()
    return value if value in VALID_CATEGORIES else "habit"


def normalize_trait_text(text: str | None, *, max_len: int = TRAIT_MAX_LEN) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    cleaned = re.sub(r"^[\-\*•\d+.\s]+", "", cleaned).strip()
    return cleaned[:max_len].strip()


def _dedup_key(text: str) -> str:
    return re.sub(r"[\s，。！？、；：“”‘’\"'（）()]+", "", (text or "").lower())


def _safe_short(text: str, limit: int = 300) -> str:
    clean = str(text or "").strip()
    return clean if len(clean) <= limit else clean[:limit] + "..."


def _new_trait_id() -> str:
    return f"tr_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"


def _parse_evidence(raw) -> list[dict]:
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return [item for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []
    except Exception:
        return []


def _row_to_dict(row) -> dict:
    data = dict(row)
    evidence = _parse_evidence(data.get("evidence_json"))
    return {
        "id": data["id"],
        "actor": data["actor"],
        "text": data["text"],
        "category": normalize_category(data.get("category")),
        "category_label": CATEGORY_LABELS.get(normalize_category(data.get("category")), "相处习惯"),
        "status": data.get("status") or "observing",
        "evidence_count": int(data.get("evidence_count") or 1),
        "evidence": evidence,
        "evidence_json": json.dumps(evidence, ensure_ascii=False),
        "last_seen_at": data.get("last_seen_at"),
        "confirmed_at": data.get("confirmed_at"),
        "retired_at": data.get("retired_at"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }


async def ensure_persona_traits_table(db) -> None:
    """幂等确保 persona_traits 表及索引存在。"""
    await db.execute("""
        CREATE TABLE IF NOT EXISTS persona_traits (
            id TEXT PRIMARY KEY,
            actor TEXT NOT NULL,
            text TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'habit',
            status TEXT NOT NULL DEFAULT 'observing',
            evidence_count INTEGER NOT NULL DEFAULT 1,
            evidence_json TEXT NOT NULL DEFAULT '[]',
            last_seen_at REAL NOT NULL,
            confirmed_at REAL,
            retired_at REAL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
    """)
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_persona_traits_actor_status "
        "ON persona_traits(actor, status, updated_at DESC)"
    )


async def expire_stale_observing_traits(db, actor: str, now: float | None = None) -> int:
    """将超过 30 天未再触发的观察区条目标记为淡出。"""
    actor = normalize_actor(actor)
    ts = float(now if now is not None else time.time())
    cutoff = ts - OBSERVING_EXPIRE_SECONDS
    cur = await db.execute(
        "UPDATE persona_traits SET status='retired', retired_at=?, updated_at=? "
        "WHERE actor=? AND status='observing' AND last_seen_at < ?",
        (ts, ts, actor, cutoff),
    )
    return int(cur.rowcount or 0)


async def _fetch_actor_rows(db, actor: str, *, include_retired: bool = False) -> list[dict]:
    actor = normalize_actor(actor)
    if include_retired:
        cur = await db.execute(
            "SELECT * FROM persona_traits WHERE actor=? ORDER BY updated_at DESC, created_at DESC",
            (actor,),
        )
    else:
        cur = await db.execute(
            "SELECT * FROM persona_traits WHERE actor=? AND status IN ('confirmed', 'observing') "
            "ORDER BY CASE status WHEN 'confirmed' THEN 0 ELSE 1 END, "
            "COALESCE(confirmed_at, created_at) ASC, created_at ASC",
            (actor,),
        )
    return [_row_to_dict(row) for row in await cur.fetchall()]


async def list_actor_traits(actor: str, *, include_retired: bool = False, now: float | None = None) -> dict:
    """列出指定角色已转正、观察中（及可选已淡出）的习惯条目。"""
    actor = normalize_actor(actor)
    ts = float(now if now is not None else time.time())
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await ensure_persona_traits_table(db)
        expired = await expire_stale_observing_traits(db, actor, now=ts)
        if expired:
            await db.commit()
        rows = await _fetch_actor_rows(db, actor, include_retired=include_retired)
    confirmed = [item for item in rows if item["status"] == "confirmed"]
    observing = [item for item in rows if item["status"] == "observing"]
    result = {
        "actor": actor,
        "confirmed": confirmed,
        "observing": observing,
        "max_confirmed": MAX_CONFIRMED_TRAITS,
        "promote_threshold": PROMOTE_THRESHOLD,
    }
    if include_retired:
        result["retired"] = [item for item in rows if item["status"] == "retired"]
    return result


async def snapshot_actor_traits(actor: str) -> list[dict]:
    """获取当前活跃条目的完整快照，供复盘记录和一键回退使用。"""
    actor = normalize_actor(actor)
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await ensure_persona_traits_table(db)
        return await _fetch_actor_rows(db, actor, include_retired=False)


async def restore_actor_traits_snapshot(
    actor: str,
    snapshot: list[dict],
    *,
    after_snapshot: list[dict] | None = None,
) -> list[dict]:
    """将指定角色的活跃习惯条目恢复到某次快照状态（提供 after_snapshot 时走安全差量回退）。"""
    actor = normalize_actor(actor)
    if after_snapshot is not None:
        async with get_db() as db:
            db.row_factory = aiosqlite.Row
            await ensure_persona_traits_table(db)
            await db.execute("BEGIN IMMEDIATE")
            try:
                res = await rollback_actor_traits_diff(db, actor, snapshot or [], after_snapshot)
                if not res.get("ok"):
                    await db.rollback()
                    raise ValueError(res.get("message") or "无法回退习惯条目。")
                await db.commit()
                return res["rows"]
            except BaseException:
                await db.rollback()
                raise

    now = time.time()
    clean_rows = []
    for item in snapshot or []:
        if not isinstance(item, dict):
            continue
        trait_id = str(item.get("id") or "").strip() or _new_trait_id()
        text = normalize_trait_text(item.get("text"))
        if not text:
            continue
        status = str(item.get("status") or "observing").strip().lower()
        if status not in ("confirmed", "observing"):
            status = "observing"
        evidence = _parse_evidence(item.get("evidence") or item.get("evidence_json"))
        clean_rows.append(
            {
                "id": trait_id,
                "actor": actor,
                "text": text,
                "category": normalize_category(item.get("category")),
                "status": status,
                "evidence_count": max(1, int(item.get("evidence_count") or 1)),
                "evidence_json": json.dumps(evidence[-10:], ensure_ascii=False),
                "last_seen_at": float(item.get("last_seen_at") or now),
                "confirmed_at": item.get("confirmed_at"),
                "retired_at": None,
                "created_at": float(item.get("created_at") or now),
                "updated_at": float(item.get("updated_at") or now),
            }
        )

    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await ensure_persona_traits_table(db)
        await db.execute(
            "DELETE FROM persona_traits WHERE actor=? AND status IN ('confirmed', 'observing')",
            (actor,),
        )
        for row in clean_rows:
            await db.execute(
                "INSERT OR REPLACE INTO persona_traits ("
                "id, actor, text, category, status, evidence_count, evidence_json, "
                "last_seen_at, confirmed_at, retired_at, created_at, updated_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    row["id"],
                    row["actor"],
                    row["text"],
                    row["category"],
                    row["status"],
                    row["evidence_count"],
                    row["evidence_json"],
                    row["last_seen_at"],
                    row["confirmed_at"],
                    row["retired_at"],
                    row["created_at"],
                    row["updated_at"],
                ),
            )
        await db.commit()
        return await _fetch_actor_rows(db, actor, include_retired=False)


def _normalize_evidence_key(raw) -> tuple[tuple[str, str, float], ...]:
    items = []
    for entry in _parse_evidence(raw)[-10:]:
        items.append(
            (
                str(entry.get("date") or "").strip(),
                str(entry.get("reason") or "").strip(),
                round(float(entry.get("ts") or 0), 6),
            )
        )
    return tuple(items)


def _trait_state_key(row: dict) -> tuple:
    status = str(row.get("status") or "observing").strip().lower()
    if status not in ("confirmed", "observing"):
        status = "observing"
    return (
        normalize_trait_text(row.get("text")),
        normalize_category(row.get("category")),
        status,
        max(1, int(row.get("evidence_count") or 1)),
        _normalize_evidence_key(row.get("evidence") or row.get("evidence_json")),
    )


def _snapshot_row_for_restore(actor: str, item: dict, *, fallback_now: float) -> dict | None:
    if not isinstance(item, dict):
        return None
    trait_id = str(item.get("id") or "").strip()
    text = normalize_trait_text(item.get("text"))
    if not trait_id or not text:
        return None
    status = str(item.get("status") or "observing").strip().lower()
    if status not in ("confirmed", "observing"):
        status = "observing"
    evidence = _parse_evidence(item.get("evidence") or item.get("evidence_json"))[-10:]
    return {
        "id": trait_id,
        "actor": actor,
        "text": text,
        "category": normalize_category(item.get("category")),
        "status": status,
        "evidence_count": max(1, int(item.get("evidence_count") or 1)),
        "evidence_json": json.dumps(evidence, ensure_ascii=False),
        "last_seen_at": float(item.get("last_seen_at") or fallback_now),
        "confirmed_at": item.get("confirmed_at"),
        "retired_at": None,
        "created_at": float(item.get("created_at") or fallback_now),
        "updated_at": float(item.get("updated_at") or fallback_now),
    }


async def rollback_actor_traits_diff(
    db,
    actor: str,
    before_snapshot: list[dict],
    after_snapshot: list[dict],
    *,
    now: float | None = None,
) -> dict:
    """在调用方事务内，只精确撤销该次变更涉及且尚未被后续修改冲突的习惯条目。"""
    actor = normalize_actor(actor)
    ts = float(now if now is not None else time.time())
    await ensure_persona_traits_table(db)

    before_by_id = {
        str(item["id"]).strip(): dict(item)
        for item in (before_snapshot or [])
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }
    after_by_id = {
        str(item["id"]).strip(): dict(item)
        for item in (after_snapshot or [])
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }

    added_ids: list[str] = []
    modified_ids: list[str] = []
    removed_ids: list[str] = []
    for tid in after_by_id:
        if tid not in before_by_id:
            added_ids.append(tid)
        elif _trait_state_key(before_by_id[tid]) != _trait_state_key(after_by_id[tid]):
            modified_ids.append(tid)
    for tid in before_by_id:
        if tid not in after_by_id:
            removed_ids.append(tid)

    affected_ids = added_ids + modified_ids + removed_ids
    if not affected_ids:
        return {"ok": False, "conflict": False, "message": "这条记录没有可回退的习惯变更。"}

    cur = await db.execute("SELECT * FROM persona_traits WHERE actor=?", (actor,))
    all_live_rows = [_row_to_dict(row) for row in await cur.fetchall()]
    live_by_id = {row["id"]: row for row in all_live_rows}

    conflicts: list[dict] = []
    for tid in added_ids:
        live = live_by_id.get(tid)
        if not live or live["status"] not in ("confirmed", "observing"):
            conflicts.append({"trait_id": tid, "reason": "新增条目已被移除或淡出", "text": after_by_id[tid].get("text") or ""})
        elif _trait_state_key(live) != _trait_state_key(after_by_id[tid]):
            conflicts.append({"trait_id": tid, "reason": "新增条目之后被修改或继续印证", "text": live["text"]})

    for tid in modified_ids:
        live = live_by_id.get(tid)
        if not live or live["status"] not in ("confirmed", "observing"):
            conflicts.append({"trait_id": tid, "reason": "条目之后已被移除或淡出", "text": after_by_id[tid].get("text") or ""})
        elif _trait_state_key(live) != _trait_state_key(after_by_id[tid]):
            conflicts.append({"trait_id": tid, "reason": "条目之后再次被修改、强化或转正", "text": live["text"]})

    for tid in removed_ids:
        live = live_by_id.get(tid)
        if live and live["status"] in ("confirmed", "observing"):
            conflicts.append({"trait_id": tid, "reason": "原已淡出的条目当前又重新活跃", "text": live["text"]})

    confirmed_delta = 0
    for tid in added_ids:
        if str(after_by_id[tid].get("status") or "").lower() == "confirmed":
            confirmed_delta -= 1
    for tid in modified_ids:
        was_conf = str(before_by_id[tid].get("status") or "").lower() == "confirmed"
        now_conf = str(after_by_id[tid].get("status") or "").lower() == "confirmed"
        if was_conf != now_conf:
            confirmed_delta += 1 if was_conf else -1
    for tid in removed_ids:
        if str(before_by_id[tid].get("status") or "").lower() == "confirmed":
            confirmed_delta += 1

    current_confirmed = sum(1 for row in all_live_rows if row["status"] == "confirmed")
    if current_confirmed + confirmed_delta > MAX_CONFIRMED_TRAITS:
        conflicts.append({
            "trait_id": "",
            "reason": f"已转正条目恢复后将超过上限 {MAX_CONFIRMED_TRAITS} 条，请先手工腾出位置",
            "text": "",
        })

    if conflicts:
        return {
            "ok": False,
            "conflict": True,
            "conflicts": conflicts,
            "message": "无法安全回退：该次复盘涉及的习惯条目后来已被修改、强化或移除，为保留最新更改已取消回退。",
        }

    for tid in added_ids:
        await db.execute("DELETE FROM persona_traits WHERE actor=? AND id=?", (actor, tid))

    for tid in modified_ids:
        restored = _snapshot_row_for_restore(actor, before_by_id[tid], fallback_now=ts)
        if restored:
            await db.execute(
                "UPDATE persona_traits SET text=?, category=?, status=?, evidence_count=?, "
                "evidence_json=?, last_seen_at=?, confirmed_at=?, retired_at=NULL, updated_at=? "
                "WHERE actor=? AND id=?",
                (
                    restored["text"],
                    restored["category"],
                    restored["status"],
                    restored["evidence_count"],
                    restored["evidence_json"],
                    restored["last_seen_at"],
                    restored["confirmed_at"],
                    ts,
                    actor,
                    tid,
                ),
            )

    for tid in removed_ids:
        restored = _snapshot_row_for_restore(actor, before_by_id[tid], fallback_now=ts)
        if restored:
            await db.execute(
                "INSERT OR REPLACE INTO persona_traits ("
                "id, actor, text, category, status, evidence_count, evidence_json, "
                "last_seen_at, confirmed_at, retired_at, created_at, updated_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    restored["id"],
                    restored["actor"],
                    restored["text"],
                    restored["category"],
                    restored["status"],
                    restored["evidence_count"],
                    restored["evidence_json"],
                    restored["last_seen_at"],
                    restored["confirmed_at"],
                    None,
                    restored["created_at"],
                    ts,
                ),
            )

    rows = await _fetch_actor_rows(db, actor, include_retired=False)
    return {
        "ok": True,
        "conflict": False,
        "reverted_count": len(affected_ids),
        "rows": rows,
    }


def _append_evidence(existing: list[dict], *, feedback_date: str, reason: str, ts: float) -> list[dict]:
    items = list(existing or [])
    items.append(
        {
            "date": str(feedback_date or "").strip(),
            "reason": _safe_short(reason, 200),
            "ts": ts,
        }
    )
    return items[-10:]


def _op_name(item: dict) -> str:
    return str(item.get("op") or item.get("action") or "").strip().lower()


def _op_trait_id(item: dict) -> str:
    return str(item.get("trait_id") or item.get("id") or item.get("target_id") or "").strip()


async def apply_trait_operations_in_tx(
    db,
    actor: str,
    operations: list[dict],
    *,
    feedback_date: str = "",
    now: float | None = None,
) -> tuple[list[dict], list[dict], list[dict]]:
    """在调用方事务内执行习惯条目结构化更新（不提交），供与运行历史同事务原子落库。"""
    actor = normalize_actor(actor)
    ts = float(now if now is not None else time.time())
    valid_ops = [dict(op) for op in (operations or []) if isinstance(op, dict) and _op_name(op)]
    db.row_factory = aiosqlite.Row
    await ensure_persona_traits_table(db)
    await expire_stale_observing_traits(db, actor, now=ts)
    before_snapshot = await _fetch_actor_rows(db, actor, include_retired=False)
    if not valid_ops:
        return before_snapshot, before_snapshot, []

    active_by_id = {row["id"]: dict(row) for row in before_snapshot}
    diffs: list[dict] = []

    def _confirmed_count() -> int:
        return sum(1 for item in active_by_id.values() if item["status"] == "confirmed")

    def _find_by_text(text: str) -> dict | None:
        key = _dedup_key(text)
        if not key:
            return None
        for item in active_by_id.values():
            if _dedup_key(item["text"]) == key:
                return item
        return None

    async def _retire_row(row: dict, reason: str, *, record_diff: bool = True) -> None:
        await db.execute(
            "UPDATE persona_traits SET status='retired', retired_at=?, updated_at=? WHERE actor=? AND id=?",
            (ts, ts, actor, row["id"]),
        )
        active_by_id.pop(row["id"], None)
        if record_diff:
            diffs.append(
                {
                    "action": "retired",
                    "trait_id": row["id"],
                    "label": row["category_label"],
                    "before_preview": row["text"],
                    "after_preview": "",
                    "reason": _safe_short(reason, 300),
                }
            )

    async def _reinforce_row(row: dict, new_text: str, new_cat: str | None, reason: str) -> None:
        before_text = row["text"]
        next_text = new_text or before_text
        next_cat = normalize_category(new_cat) if new_cat else row["category"]
        next_count = int(row["evidence_count"] or 1) + 1
        evidence = _append_evidence(row["evidence"], feedback_date=feedback_date, reason=reason, ts=ts)
        next_status = row["status"]
        confirmed_at = row.get("confirmed_at")
        action = "reinforced"
        if (
            next_status == "observing"
            and next_count >= PROMOTE_THRESHOLD
            and _confirmed_count() < MAX_CONFIRMED_TRAITS
        ):
            next_status = "confirmed"
            confirmed_at = ts
            action = "promoted"
        await db.execute(
            "UPDATE persona_traits SET text=?, category=?, status=?, evidence_count=?, "
            "evidence_json=?, last_seen_at=?, confirmed_at=?, updated_at=? WHERE actor=? AND id=?",
            (
                next_text,
                next_cat,
                next_status,
                next_count,
                json.dumps(evidence, ensure_ascii=False),
                ts,
                confirmed_at,
                ts,
                actor,
                row["id"],
            ),
        )
        row.update(
            {
                "text": next_text,
                "category": next_cat,
                "category_label": CATEGORY_LABELS.get(next_cat, "相处习惯"),
                "status": next_status,
                "evidence_count": next_count,
                "evidence": evidence,
                "last_seen_at": ts,
                "confirmed_at": confirmed_at,
                "updated_at": ts,
            }
        )
        diffs.append(
            {
                "action": action,
                "trait_id": row["id"],
                "label": row["category_label"],
                "before_preview": before_text,
                "after_preview": next_text,
                "reason": _safe_short(reason, 300),
            }
        )

    # 1. 先执行淘汰与合并，为后续转正腾出名额
    for item in valid_ops:
        if _op_name(item) != "retire":
            continue
        row = active_by_id.get(_op_trait_id(item))
        if not row:
            continue
        await _retire_row(row, str(item.get("reason") or ""))

    for item in valid_ops:
        if _op_name(item) != "merge":
            continue
        raw_ids = item.get("source_ids") or item.get("ids") or []
        sources = [active_by_id[sid] for sid in (str(x).strip() for x in raw_ids) if sid in active_by_id]
        new_text = normalize_trait_text(item.get("text") or item.get("content") or "")
        if len(sources) < 2 or not new_text:
            continue
        reason = str(item.get("reason") or "")
        category = normalize_category(item.get("category") or sources[0]["category"])
        total_evidence = sum(int(src["evidence_count"] or 1) for src in sources)
        merged_evidence: list[dict] = []
        for src in sources:
            merged_evidence.extend(src.get("evidence") or [])
        merged_evidence = _append_evidence(merged_evidence, feedback_date=feedback_date, reason=reason, ts=ts)
        had_confirmed = any(src["status"] == "confirmed" for src in sources)
        before_preview = " / ".join(src["text"] for src in sources)
        for src in sources:
            await _retire_row(src, reason, record_diff=False)
        should_confirm = (had_confirmed or total_evidence >= PROMOTE_THRESHOLD) and _confirmed_count() < MAX_CONFIRMED_TRAITS
        new_status = "confirmed" if should_confirm else "observing"
        confirmed_at = ts if should_confirm else None
        new_id = _new_trait_id()
        await db.execute(
            "INSERT INTO persona_traits ("
            "id, actor, text, category, status, evidence_count, evidence_json, "
            "last_seen_at, confirmed_at, retired_at, created_at, updated_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                new_id,
                actor,
                new_text,
                category,
                new_status,
                total_evidence,
                json.dumps(merged_evidence, ensure_ascii=False),
                ts,
                confirmed_at,
                None,
                ts,
                ts,
            ),
        )
        active_by_id[new_id] = {
            "id": new_id,
            "actor": actor,
            "text": new_text,
            "category": category,
            "category_label": CATEGORY_LABELS.get(category, "相处习惯"),
            "status": new_status,
            "evidence_count": total_evidence,
            "evidence": merged_evidence,
            "last_seen_at": ts,
            "confirmed_at": confirmed_at,
            "retired_at": None,
            "created_at": ts,
            "updated_at": ts,
        }
        diffs.append(
            {
                "action": "merged",
                "trait_id": new_id,
                "label": CATEGORY_LABELS.get(category, "相处习惯"),
                "before_preview": before_preview,
                "after_preview": new_text,
                "reason": _safe_short(reason, 300),
            }
        )

    # 2. 修改单条措辞
    for item in valid_ops:
        if _op_name(item) != "update":
            continue
        row = active_by_id.get(_op_trait_id(item))
        new_text = normalize_trait_text(item.get("text") or item.get("content") or "")
        if not row or not new_text:
            continue
        before_text = row["text"]
        new_cat = normalize_category(item.get("category")) if item.get("category") else row["category"]
        if new_text == before_text and new_cat == row["category"]:
            continue
        await db.execute(
            "UPDATE persona_traits SET text=?, category=?, updated_at=? WHERE actor=? AND id=?",
            (new_text, new_cat, ts, actor, row["id"]),
        )
        row.update(
            {
                "text": new_text,
                "category": new_cat,
                "category_label": CATEGORY_LABELS.get(new_cat, "相处习惯"),
                "updated_at": ts,
            }
        )
        diffs.append(
            {
                "action": "modified",
                "trait_id": row["id"],
                "label": row["category_label"],
                "before_preview": before_text,
                "after_preview": new_text,
                "reason": _safe_short(str(item.get("reason") or ""), 300),
            }
        )

    # 3. 强化已有观察项或已转正条目
    for item in valid_ops:
        if _op_name(item) != "reinforce":
            continue
        new_text = normalize_trait_text(item.get("text") or item.get("content") or "")
        row = active_by_id.get(_op_trait_id(item)) or _find_by_text(new_text)
        if not row:
            continue
        new_cat = str(item.get("category") or "").strip() or None
        await _reinforce_row(row, new_text, new_cat, str(item.get("reason") or ""))

    # 4. 新增观察项（如已存在相同条文，转为强化）
    for item in valid_ops:
        if _op_name(item) != "observe":
            continue
        new_text = normalize_trait_text(item.get("text") or item.get("content") or "")
        if not new_text:
            continue
        reason = str(item.get("reason") or "")
        existing = _find_by_text(new_text)
        if existing:
            await _reinforce_row(existing, new_text, str(item.get("category") or "").strip() or None, reason)
            continue
        observing_rows = sorted(
            (r for r in active_by_id.values() if r["status"] == "observing"),
            key=lambda r: (float(r.get("last_seen_at") or 0), float(r.get("updated_at") or 0)),
        )
        while len(observing_rows) >= MAX_OBSERVING_TRAITS:
            oldest = observing_rows.pop(0)
            await _retire_row(oldest, "观察区已满，自动淡出旧条目", record_diff=False)

        category = normalize_category(item.get("category"))
        new_id = _new_trait_id()
        evidence = _append_evidence([], feedback_date=feedback_date, reason=reason, ts=ts)
        await db.execute(
            "INSERT INTO persona_traits ("
            "id, actor, text, category, status, evidence_count, evidence_json, "
            "last_seen_at, confirmed_at, retired_at, created_at, updated_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                new_id,
                actor,
                new_text,
                category,
                "observing",
                1,
                json.dumps(evidence, ensure_ascii=False),
                ts,
                None,
                None,
                ts,
                ts,
            ),
        )
        active_by_id[new_id] = {
            "id": new_id,
            "actor": actor,
            "text": new_text,
            "category": category,
            "category_label": CATEGORY_LABELS.get(category, "相处习惯"),
            "status": "observing",
            "evidence_count": 1,
            "evidence": evidence,
            "last_seen_at": ts,
            "confirmed_at": None,
            "retired_at": None,
            "created_at": ts,
            "updated_at": ts,
        }
        diffs.append(
            {
                "action": "observed",
                "trait_id": new_id,
                "label": CATEGORY_LABELS.get(category, "相处习惯"),
                "before_preview": "",
                "after_preview": new_text,
                "reason": _safe_short(reason, 300),
            }
        )

    after_snapshot = await _fetch_actor_rows(db, actor, include_retired=False)
    return before_snapshot, after_snapshot, diffs


async def apply_trait_operations(
    actor: str,
    operations: list[dict],
    *,
    feedback_date: str = "",
    now: float | None = None,
) -> tuple[list[dict], list[dict], list[dict]]:
    """按结构化操作更新习惯条目：先淘汰/合并腾出名额，再修改、强化晋升和新增观察。"""
    actor = normalize_actor(actor)
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await ensure_persona_traits_table(db)
        await db.execute("BEGIN IMMEDIATE")
        try:
            result = await apply_trait_operations_in_tx(
                db,
                actor,
                operations,
                feedback_date=feedback_date,
                now=now,
            )
            await db.commit()
            return result
        except BaseException:
            await db.rollback()
            raise


async def create_manual_trait(
    actor: str,
    text: str,
    *,
    category: str = "habit",
    status: str = "confirmed",
) -> dict:
    """手动新增一条习惯条目（支持直接写入转正区或观察区）。"""
    actor = normalize_actor(actor)
    clean_text = normalize_trait_text(text)
    if not clean_text:
        raise ValueError("条目内容不能为空。")
    clean_status = (status or "confirmed").strip().lower()
    if clean_status not in ("confirmed", "observing"):
        raise ValueError("条目状态只能是 confirmed 或 observing。")
    clean_cat = normalize_category(category)
    now = time.time()
    evidence_count = PROMOTE_THRESHOLD if clean_status == "confirmed" else 1
    confirmed_at = now if clean_status == "confirmed" else None
    trait_id = _new_trait_id()

    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await ensure_persona_traits_table(db)
        if clean_status == "confirmed":
            cur = await db.execute(
                "SELECT COUNT(*) FROM persona_traits WHERE actor=? AND status='confirmed'",
                (actor,),
            )
            count = int((await cur.fetchone())[0] or 0)
            if count >= MAX_CONFIRMED_TRAITS:
                raise ValueError(f"已转正条目最多保留 {MAX_CONFIRMED_TRAITS} 条，请先合并或删除旧条目。")
        evidence = _append_evidence([], feedback_date="", reason="手动添加", ts=now)
        await db.execute(
            "INSERT INTO persona_traits ("
            "id, actor, text, category, status, evidence_count, evidence_json, "
            "last_seen_at, confirmed_at, retired_at, created_at, updated_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                trait_id,
                actor,
                clean_text,
                clean_cat,
                clean_status,
                evidence_count,
                json.dumps(evidence, ensure_ascii=False),
                now,
                confirmed_at,
                None,
                now,
                now,
            ),
        )
        await db.commit()
        cur = await db.execute("SELECT * FROM persona_traits WHERE id=?", (trait_id,))
        return _row_to_dict(await cur.fetchone())


async def update_manual_trait(
    actor: str,
    trait_id: str,
    *,
    text: str | None = None,
    category: str | None = None,
) -> dict:
    """手动修改已有习惯条目的内容或分类。"""
    actor = normalize_actor(actor)
    now = time.time()
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await ensure_persona_traits_table(db)
        cur = await db.execute(
            "SELECT * FROM persona_traits WHERE actor=? AND id=? AND status IN ('confirmed', 'observing')",
            (actor, trait_id),
        )
        row = await cur.fetchone()
        if not row:
            raise KeyError("条目不存在或已删除。")
        next_text = normalize_trait_text(text) if text is not None else row["text"]
        if not next_text:
            raise ValueError("条目内容不能为空。")
        next_cat = normalize_category(category) if category is not None else row["category"]
        await db.execute(
            "UPDATE persona_traits SET text=?, category=?, updated_at=? WHERE actor=? AND id=?",
            (next_text, next_cat, now, actor, trait_id),
        )
        await db.commit()
        cur = await db.execute("SELECT * FROM persona_traits WHERE id=?", (trait_id,))
        return _row_to_dict(await cur.fetchone())


async def promote_trait_manually(actor: str, trait_id: str) -> dict:
    """将观察区条目手动提前转正。"""
    actor = normalize_actor(actor)
    now = time.time()
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await ensure_persona_traits_table(db)
        cur = await db.execute(
            "SELECT * FROM persona_traits WHERE actor=? AND id=? AND status IN ('confirmed', 'observing')",
            (actor, trait_id),
        )
        row = await cur.fetchone()
        if not row:
            raise KeyError("条目不存在或已删除。")
        if row["status"] != "confirmed":
            count_cur = await db.execute(
                "SELECT COUNT(*) FROM persona_traits WHERE actor=? AND status='confirmed'",
                (actor,),
            )
            if int((await count_cur.fetchone())[0] or 0) >= MAX_CONFIRMED_TRAITS:
                raise ValueError(f"已转正条目最多保留 {MAX_CONFIRMED_TRAITS} 条，请先合并或删除旧条目。")
            next_count = max(int(row["evidence_count"] or 1), PROMOTE_THRESHOLD)
            await db.execute(
                "UPDATE persona_traits SET status='confirmed', evidence_count=?, confirmed_at=?, updated_at=? "
                "WHERE actor=? AND id=?",
                (next_count, now, now, actor, trait_id),
            )
            await db.commit()
        cur = await db.execute("SELECT * FROM persona_traits WHERE id=?", (trait_id,))
        return _row_to_dict(await cur.fetchone())


async def delete_trait(actor: str, trait_id: str) -> dict:
    """将指定习惯条目标记为淡出移除。"""
    actor = normalize_actor(actor)
    now = time.time()
    async with get_db() as db:
        await ensure_persona_traits_table(db)
        cur = await db.execute(
            "UPDATE persona_traits SET status='retired', retired_at=?, updated_at=? "
            "WHERE actor=? AND id=? AND status IN ('confirmed', 'observing')",
            (now, now, actor, trait_id),
        )
        await db.commit()
        deleted = bool(cur.rowcount)
    return {
        "ok": deleted,
        "deleted": deleted,
        "message": "条目已移除。" if deleted else "条目不存在或已移除。",
    }


async def build_confirmed_traits_prompt(who: str) -> str:
    """构建注入指令通道的已转正习惯文本；无转正条目时返回空串。"""
    actor = normalize_actor(who)
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await ensure_persona_traits_table(db)
        cur = await db.execute(
            "SELECT text FROM persona_traits WHERE actor=? AND status='confirmed' "
            "ORDER BY COALESCE(confirmed_at, created_at) ASC, created_at ASC LIMIT ?",
            (actor, MAX_CONFIRMED_TRAITS),
        )
        rows = await cur.fetchall()
    lines = [f"- {normalize_trait_text(row['text'])}" for row in rows if normalize_trait_text(row["text"])]
    if not lines:
        return ""
    return f"{TRAITS_PROMPT_HEADER}\n" + "\n".join(lines)
