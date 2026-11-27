"""主题记忆整理业务核：共享主题配置、日历压缩分流入箱、历史旧卡只读回溯、纯折叠合并与一键撤销。

原则：
1. 第一版纯折叠、不改动原记忆 `memories` / `chatroom_memories` 的 `archive_state`、`superseded_by` 与正文。
2. 岚（main）与 Lumi（chatroom）共用同一套主题基础设施与表结构，但产出的活卡、碎片与溯源严格按库隔离。
3. 严禁把「归入主题」写入 `memory_message_coverage`，以免干扰正常自动总结锚点。
"""
from __future__ import annotations

import json
import math
import re
import time
import uuid
from typing import Sequence

import aiosqlite

from database import ensure_memory_topics_schema, get_db
from memory_fts import search_records_fts
from memory_store import (
    fetch_memories_by_ids,
    has_active_memories_before,
    list_active_memories_for_scan,
    require_store,
    search_active_memories_literal,
    topic_applies_to_store,
)


class ConflictError(RuntimeError):
    """乐观并发版本号或目标状态冲突异常（对应 HTTP 409）。"""

TOPIC_MODES = frozenset({"collection", "thought"})
TOPIC_SCOPE_MODES = frozenset({"shared_per_store", "main", "chatroom", "personal"})
VOLUME_MAX_CHARS = 1400
MAX_SCAN_CANDIDATES = 40


def _clean_text(value, limit: int) -> str:
    return str(value or "").strip()[:limit]


def _parse_json_list(raw) -> list[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x or "").strip()]
    text = str(raw or "").strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x or "").strip()]
    except Exception:
        pass
    return [part.strip() for part in re.split(r"[,，、;；\s]+", text) if part.strip()]


def _parse_json_dict(raw) -> dict:
    if isinstance(raw, dict):
        return dict(raw)
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _row_to_topic(row) -> dict:
    data = dict(row)
    return {
        "id": str(data["id"]),
        "name": str(data["name"]),
        "mode": str(data["mode"] or "collection"),
        "scope_mode": str(data["scope_mode"] or "shared_per_store"),
        "description": str(data["description"] or ""),
        "compression_enabled": bool(data["compression_enabled"]),
        "enabled": bool(data["enabled"]),
        "created_at": float(data["created_at"] or 0.0),
        "updated_at": float(data["updated_at"] or 0.0),
    }


def _row_to_card(row) -> dict:
    data = dict(row)
    return {
        "id": str(data["id"]),
        "topic_id": str(data["topic_id"]),
        "store": str(data["store"]),
        "volume_index": int(data["volume_index"] or 1),
        "version": int(data.get("version") or 1),
        "title": str(data["title"]),
        "summary": str(data["summary"] or ""),
        "keywords": _parse_json_list(data.get("keywords_json")),
        "status": str(data["status"] or "active"),
        "allow_recall": bool(data["allow_recall"]),
        "created_at": float(data["created_at"] or 0.0),
        "updated_at": float(data["updated_at"] or 0.0),
    }


async def _ensure_schema(db) -> None:
    await ensure_memory_topics_schema(db)


async def list_topics(
    *,
    store: str | None = None,
    enabled_only: bool = False,
    mode: str | None = None,
) -> list[dict]:
    checked_store = require_store(store) if store is not None else None
    where, params = ["1=1"], []
    if enabled_only:
        where.append("enabled=1")
    if mode:
        if mode not in TOPIC_MODES:
            raise ValueError("非法主题模式")
        where.append("mode=?")
        params.append(mode)
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await _ensure_schema(db)
        rows = await (await db.execute(
            f"SELECT * FROM memory_topics WHERE {' AND '.join(where)} ORDER BY updated_at DESC, created_at DESC",
            tuple(params),
        )).fetchall()
        topics = [_row_to_topic(row) for row in rows]
        if checked_store is not None:
            topics = [t for t in topics if topic_applies_to_store(t, checked_store)]
            if topics:
                card_counts = {
                    str(r["topic_id"]): int(r["cnt"] or 0)
                    for r in await (await db.execute(
                        "SELECT topic_id, COUNT(*) AS cnt FROM memory_topic_cards "
                        "WHERE store=? AND status='active' GROUP BY topic_id",
                        (checked_store,),
                    )).fetchall()
                }
                inbox_counts = {
                    str(r["topic_id"]): int(r["cnt"] or 0)
                    for r in await (await db.execute(
                        "SELECT topic_id, COUNT(*) AS cnt FROM memory_topic_links "
                        "WHERE source_store=? AND target_kind='topic_inbox' AND status='active' GROUP BY topic_id",
                        (checked_store,),
                    )).fetchall()
                }
                member_counts = {
                    str(r["topic_id"]): int(r["cnt"] or 0)
                    for r in await (await db.execute(
                        "SELECT topic_id, COUNT(DISTINCT source_id) AS cnt FROM memory_topic_links "
                        "WHERE source_store=? AND target_kind='topic_card' AND status='folded' GROUP BY topic_id",
                        (checked_store,),
                    )).fetchall()
                }
                for topic in topics:
                    tid = topic["id"]
                    topic["card_count"] = card_counts.get(tid, 0)
                    topic["inbox_count"] = inbox_counts.get(tid, 0)
                    topic["member_count"] = member_counts.get(tid, 0)
        return topics


async def list_compression_topics_for_store(store: str, limit: int = 24) -> list[dict]:
    """返回某库启用日历顺手分流的主题清单，供每日压缩 Prompt 使用。"""
    checked = require_store(store)
    topics = await list_topics(store=checked, enabled_only=True)
    picked = [
        {
            "id": t["id"],
            "name": t["name"],
            "mode": t["mode"],
            "description": t["description"],
        }
        for t in topics
        if t["compression_enabled"]
    ]
    return picked[: max(1, int(limit))]


async def get_topic(topic_id: str) -> dict | None:
    tid = str(topic_id or "").strip()
    if not tid:
        return None
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await _ensure_schema(db)
        row = await (await db.execute("SELECT * FROM memory_topics WHERE id=?", (tid,))).fetchone()
        return _row_to_topic(row) if row else None


async def create_topic(
    *,
    name: str,
    mode: str = "collection",
    scope_mode: str = "shared_per_store",
    description: str = "",
    compression_enabled: bool = True,
) -> dict:
    clean_name = _clean_text(name, 80)
    if not clean_name:
        raise ValueError("主题名称不能为空")
    if mode not in TOPIC_MODES:
        raise ValueError("不支持的主题模式")
    if scope_mode not in TOPIC_SCOPE_MODES:
        raise ValueError("不支持的主题作用域")
    topic_id = f"top_{uuid.uuid4().hex[:12]}"
    now = time.time()
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await _ensure_schema(db)
        await db.execute(
            "INSERT INTO memory_topics "
            "(id, name, mode, scope_mode, description, compression_enabled, enabled, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (
                topic_id,
                clean_name,
                mode,
                scope_mode,
                _clean_text(description, 400),
                1 if compression_enabled else 0,
                1,
                now,
                now,
            ),
        )
        await db.commit()
        row = await (await db.execute("SELECT * FROM memory_topics WHERE id=?", (topic_id,))).fetchone()
        return _row_to_topic(row)


async def update_topic(
    topic_id: str,
    *,
    name: str | None = None,
    description: str | None = None,
    scope_mode: str | None = None,
    compression_enabled: bool | None = None,
    enabled: bool | None = None,
) -> dict:
    tid = str(topic_id or "").strip()
    if not tid:
        raise ValueError("缺少主题编号")
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await _ensure_schema(db)
        existing = await (await db.execute("SELECT * FROM memory_topics WHERE id=?", (tid,))).fetchone()
        if not existing:
            raise LookupError("主题不存在或已删除")
        fields, params = ["updated_at=?"], [time.time()]
        if name is not None:
            clean_name = _clean_text(name, 80)
            if not clean_name:
                raise ValueError("主题名称不能为空")
            fields.append("name=?")
            params.append(clean_name)
        if description is not None:
            fields.append("description=?")
            params.append(_clean_text(description, 400))
        if scope_mode is not None:
            if scope_mode not in TOPIC_SCOPE_MODES:
                raise ValueError("不支持的主题作用域")
            fields.append("scope_mode=?")
            params.append(scope_mode)
        if compression_enabled is not None:
            fields.append("compression_enabled=?")
            params.append(1 if compression_enabled else 0)
        if enabled is not None:
            fields.append("enabled=?")
            params.append(1 if enabled else 0)
        params.append(tid)
        await db.execute(f"UPDATE memory_topics SET {', '.join(fields)} WHERE id=?", tuple(params))
        await db.commit()
        row = await (await db.execute("SELECT * FROM memory_topics WHERE id=?", (tid,))).fetchone()
        return _row_to_topic(row)


async def delete_topic(topic_id: str) -> dict:
    """停用/归档主题；绝不修改任何原有 memories / chatroom_memories 记录。"""
    return await update_topic(topic_id, enabled=False, compression_enabled=False)


async def save_compression_topic_extracts(
    db,
    *,
    store: str,
    batch_id: str,
    extracts: Sequence[dict],
    valid_topic_ids: set[str] | None = None,
    valid_source_ids: set[str] | None = None,
) -> int:
    """在日历压缩同一写事务内保存主题待整理碎片，畸形条目静默跳过且绝不写 coverage。"""
    checked = require_store(store)
    if not extracts:
        return 0
    await _ensure_schema(db)
    now = time.time()
    saved = 0
    for item in extracts:
        if not isinstance(item, dict):
            continue
        topic_id = str(item.get("topic_id") or "").strip()
        content = _clean_text(item.get("content"), 1200)
        if not topic_id or not content:
            continue
        if valid_topic_ids is not None and topic_id not in valid_topic_ids:
            continue
        src_ids = [
            str(s).strip()
            for s in (item.get("source_memory_ids") or [])
            if isinstance(s, str) and str(s).strip()
        ]
        if valid_source_ids is not None:
            src_ids = [s for s in src_ids if s in valid_source_ids]
        if not src_ids:
            continue
        payload = json.dumps(
            {
                "content": content,
                "keywords": _parse_json_list(item.get("keywords"))[:8],
                "source_memory_ids": src_ids,
                "batch_id": batch_id,
            },
            ensure_ascii=False,
        )
        link_id = f"tl_{uuid.uuid4().hex[:12]}"
        await db.execute(
            "INSERT INTO memory_topic_links "
            "(id, topic_id, target_kind, target_id, source_store, source_type, source_id, "
            "source_status, excerpt, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                link_id,
                topic_id,
                "topic_inbox",
                batch_id,
                checked,
                "memory",
                src_ids[0],
                "valid",
                payload,
                "active",
                now,
                now,
            ),
        )
        saved += 1
    return saved


def _hydrate_inbox_link(row) -> dict:
    data = dict(row)
    meta = _parse_json_dict(data.get("excerpt"))
    return {
        "link_id": str(data["id"]),
        "topic_id": str(data["topic_id"]),
        "store": str(data["source_store"]),
        "batch_id": str(meta.get("batch_id") or data.get("target_id") or ""),
        "primary_source_id": str(data["source_id"]),
        "source_memory_ids": list(meta.get("source_memory_ids") or ([data["source_id"]] if data.get("source_id") else [])),
        "content": str(meta.get("content") or ""),
        "keywords": list(meta.get("keywords") or []),
        "source_status": str(data.get("source_status") or "valid"),
        "status": str(data.get("status") or "active"),
        "created_at": float(data.get("created_at") or 0.0),
    }


async def list_topic_inbox(topic_id: str, store: str) -> list[dict]:
    checked = require_store(store)
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await _ensure_schema(db)
        rows = await (await db.execute(
            "SELECT * FROM memory_topic_links "
            "WHERE topic_id=? AND source_store=? AND target_kind='topic_inbox' AND status='active' "
            "ORDER BY created_at DESC",
            (str(topic_id or "").strip(), checked),
        )).fetchall()
        return [_hydrate_inbox_link(row) for row in rows]


async def dismiss_topic_inbox_items(topic_id: str, store: str, link_ids: Sequence[str]) -> int:
    checked = require_store(store)
    clean_ids = list(dict.fromkeys(str(lid or "").strip() for lid in link_ids if str(lid or "").strip()))
    if not clean_ids:
        return 0
    placeholders = ",".join("?" for _ in clean_ids)
    async with get_db() as db:
        await _ensure_schema(db)
        cur = await db.execute(
            f"UPDATE memory_topic_links SET status='dismissed', updated_at=? "
            f"WHERE topic_id=? AND source_store=? AND target_kind='topic_inbox' AND status='active' "
            f"AND id IN ({placeholders})",
            (time.time(), str(topic_id or "").strip(), checked, *clean_ids),
        )
        await db.commit()
        return int(cur.rowcount or 0)


def _cjk_bigrams(text: str) -> set[str]:
    clean = re.sub(r"\s+", "", str(text or "").casefold())
    if len(clean) < 2:
        return {clean} if clean else set()
    return {clean[i : i + 2] for i in range(len(clean) - 1)}


def _lexical_score(query_text: str, query_terms: list[str], content: str, keywords: list[str]) -> float:
    hay = f"{content} {' '.join(keywords)}".casefold()
    term_hits = sum(1 for t in query_terms if len(t) >= 2 and t.casefold() in hay)
    term_score = min(1.0, term_hits / max(1, min(len(query_terms), 4))) if query_terms else 0.0
    q_bg = _cjk_bigrams(query_text)
    if not q_bg:
        return term_score
    d_bg = _cjk_bigrams(hay)
    overlap = len(q_bg & d_bg) / max(1, min(len(q_bg), 12))
    return max(term_score, min(1.0, overlap))


def _within_cursor(row: dict, before_ts: float | None, before_id: str | None) -> bool:
    """判断候选项是否严格位于当前历史游标（时间倒序、ID 倒序）之后。"""
    if before_ts is None:
        return True
    ts = float(row.get("occurred_ts") or 0.0)
    target_ts = float(before_ts)
    if ts < target_ts:
        return True
    if before_id and ts == target_ts and str(row.get("id") or "") < str(before_id):
        return True
    return False


async def scan_historical_candidates(
    topic_id: str,
    store: str,
    *,
    query: str = "",
    limit: int = 30,
    include_scanned: bool = False,
    before_ts: float | None = None,
    before_id: str | None = None,
    exclude_ids: Sequence[str] = (),
) -> dict:
    """从已有长期单卡与日/周/月日历卡中只读回溯候选；同库全文/字面命中直接并入候选池，不受 600 条时间窗口限制。"""
    checked = require_store(store)
    topic = await get_topic(topic_id)
    if not topic:
        raise LookupError("主题不存在")
    if not topic_applies_to_store(topic, checked):
        raise ValueError("该主题不适用于当前记忆库")

    from memory import batch_cosine_similarities, get_embedding
    from memory_ranking import _MAIN_SELF_EN_TOKENS, _CHATROOM_SELF_EN_TOKENS, sanitize_fts_query_for_recall
    from memory_vectors import current_embedding_model_key, embedding_model_compatible, embedding_model_of

    clean_query = query.strip()
    if clean_query:
        seed_text = clean_query
        query_terms = [
            t for t in re.split(r"[\s,，、;；。！？《》【】]+", clean_query)
            if len(t.strip()) >= 2
        ] or [clean_query]
    else:
        seed_text = " ".join(part for part in (topic["name"], topic["description"]) if part).strip()
        query_terms = [
            t for t in re.split(r"[\s,，、;；。！？《》【】]+", f"{topic['name']} {topic['description']}")
            if len(t.strip()) >= 2
        ]

    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await _ensure_schema(db)
        linked_rows = await (await db.execute(
            "SELECT DISTINCT source_id FROM memory_topic_links "
            "WHERE topic_id=? AND source_store=? AND target_kind='topic_card' AND status IN ('active','folded')",
            (topic["id"], checked),
        )).fetchall()
        already_linked = {str(r["source_id"]) for r in linked_rows}
        mark_rows = await (await db.execute(
            "SELECT DISTINCT source_id FROM memory_topic_links "
            "WHERE topic_id=? AND source_store=? AND target_kind='scan_mark' AND status='active'",
            (topic["id"], checked),
        )).fetchall()
        already_scanned = {str(r["source_id"]) for r in mark_rows}
        clean_exclude_ids = list(dict.fromkeys(str(x or "").strip() for x in exclude_ids if str(x or "").strip()))[:200]
        skip_ids = already_linked | (set() if include_scanned else already_scanned) | set(clean_exclude_ids)

        recent_raw = await list_active_memories_for_scan(
            db, checked, include_calendar=True, limit=601, before_ts=before_ts, before_id=before_id
        )
        has_more_in_window = len(recent_raw) > 600
        rows_window = recent_raw[:600]
        window_id_set = {r["id"] for r in rows_window}
        win_tail = (rows_window[-1]["occurred_ts"], rows_window[-1]["id"]) if rows_window else None
        rows = list(rows_window)
        rows_by_id = {r["id"]: r for r in rows}

        def _filter_pending_excludes(
            candidate_ids: Sequence[str],
            cursor_ts: float | None,
            cursor_id: str | None,
        ) -> list[str]:
            if cursor_ts is None:
                return []
            kept: list[str] = []
            for eid in dict.fromkeys(candidate_ids):
                row = rows_by_id.get(eid)
                if row is None or _within_cursor(row, cursor_ts, cursor_id):
                    kept.append(eid)
                if len(kept) >= 200:
                    break
            return kept

        exclude_en = _MAIN_SELF_EN_TOKENS if checked == "main" else _CHATROOM_SELF_EN_TOKENS
        fts_query = sanitize_fts_query_for_recall(seed_text[:160], query_terms[:6], exclude_en_tokens=exclude_en)
        fts_scores: dict[str, float] = {}
        if fts_query:
            try:
                fts_scores = await search_records_fts(
                    db, checked, fts_query, archive_state="active", limit=120, sync_budget_s=0.6
                ) or {}
            except Exception:
                fts_scores = {}

        # 同库全文命中独立并入候选池，突破最近 600 条截断
        missing_fts_ids = [
            mid for mid in fts_scores
            if mid not in rows_by_id and mid not in skip_ids
        ]
        if missing_fts_ids:
            extra_fts = await fetch_memories_by_ids(db, checked, missing_fts_ids, include_cold=False)
            for mid, erow in extra_fts.items():
                if not erow["superseded_by"] and mid not in rows_by_id and mid not in skip_ids and _within_cursor(erow, before_ts, before_id):
                    rows.append(erow)
                    rows_by_id[mid] = erow

        # 有明确查询词时，再并入全库活跃记录字面匹配兜底（即使 FTS 未就绪/超短词也找得到）
        if query.strip():
            literal_terms = list(dict.fromkeys([query.strip(), *(t for t in re.split(r"[\s,，、;；。！？《》【】]+", query.strip()) if len(t) >= 2)]))
            for lrow in await search_active_memories_literal(
                db, checked, literal_terms, limit=80, before_ts=before_ts, before_id=before_id
            ):
                lid = lrow["id"]
                if lid not in rows_by_id and lid not in skip_ids:
                    rows.append(lrow)
                    rows_by_id[lid] = lrow

        pool = [r for r in rows if r["id"] not in skip_ids]
        if not pool:
            if has_more_in_window and win_tail:
                empty_more = await has_active_memories_before(
                    db, checked, before_ts=win_tail[0], before_id=win_tail[1], exclude_ids=skip_ids
                )
            else:
                empty_more = False
            empty_excl = _filter_pending_excludes(clean_exclude_ids, win_tail[0], win_tail[1]) if empty_more else []
            return {
                "topic": topic,
                "store": checked,
                "standalone_candidates": [],
                "calendar_candidates": [],
                "has_more_history": empty_more,
                "next_before_ts": win_tail[0] if empty_more else None,
                "next_before_id": win_tail[1] if empty_more else None,
                "next_exclude_ids": empty_excl,
            }

    model_key = current_embedding_model_key()
    q_vec = None
    try:
        q_vec = await get_embedding(seed_text[:400], timeout=2)
        if q_vec:
            model_key = embedding_model_of(q_vec, model_key)
    except Exception:
        q_vec = None

    blobs = [
        r["embedding"] if (r["embedding"] and embedding_model_compatible(r["embedding_model"], model_key)) else None
        for r in pool
    ]
    vec_sims = batch_cosine_similarities(q_vec, blobs) if q_vec else [0.0] * len(pool)

    scored: list[dict] = []
    min_threshold = 0.05 if query.strip() else 0.14
    for idx, row in enumerate(pool):
        vsim = max(0.0, float(vec_sims[idx]))
        fts = min(1.0, float(fts_scores.get(row["id"], 0.0)))
        lex = _lexical_score(seed_text, query_terms, row["content"], row["keywords"])
        score = max(vsim * 0.65 + max(fts, lex) * 0.35, max(fts, lex) * 0.90)
        if score < min_threshold:
            continue
        item = {
            "id": row["id"],
            "store": checked,
            "content": row["content"],
            "keywords": row["keywords"],
            "memory_kind": row["memory_kind"],
            "period_kind": row["period_kind"],
            "is_calendar": row["is_calendar"],
            "read_only_excerpt": row["is_calendar"],
            "occurred_ts": row["occurred_ts"],
            "already_scanned": row["id"] in already_scanned,
            "score": round(score, 4),
        }
        scored.append(item)

    scored.sort(key=lambda x: (float(x["occurred_ts"]), str(x["id"])), reverse=True)
    cap = max(1, min(int(limit), MAX_SCAN_CANDIDATES))
    capped = scored[:cap]
    in_window_scored = [x for x in scored if x["id"] in window_id_set]
    capped_deep_ids = [x["id"] for x in capped if x["id"] not in window_id_set]
    if len(in_window_scored) > cap:
        has_more_history = True
        next_before_ts = capped[-1]["occurred_ts"]
        next_before_id = capped[-1]["id"]
        next_exclude_ids = _filter_pending_excludes(clean_exclude_ids, next_before_ts, next_before_id)
    elif not has_more_in_window or not win_tail:
        has_more_history = False
        next_before_ts = None
        next_before_id = None
        next_exclude_ids = []
    else:
        next_excl = _filter_pending_excludes([*clean_exclude_ids, *capped_deep_ids], win_tail[0], win_tail[1])
        async with get_db() as db:
            db.row_factory = aiosqlite.Row
            has_more_history = await has_active_memories_before(
                db,
                checked,
                before_ts=win_tail[0],
                before_id=win_tail[1],
                exclude_ids=skip_ids | set(capped_deep_ids),
            )
        if has_more_history:
            next_before_ts, next_before_id = win_tail
            next_exclude_ids = next_excl
        else:
            next_before_ts, next_before_id, next_exclude_ids = None, None, []

    return {
        "topic": topic,
        "store": checked,
        "standalone_candidates": [c for c in capped if not c["is_calendar"]],
        "calendar_candidates": [c for c in capped if c["is_calendar"]],
        "has_more_history": has_more_history,
        "next_before_ts": next_before_ts,
        "next_before_id": next_before_id,
        "next_exclude_ids": next_exclude_ids,
    }


async def mark_historical_scanned(topic_id: str, store: str, source_ids: Sequence[str]) -> int:
    """登记历史卡片已扫过，下次点击回溯时自动跳过，避免重复打扰。"""
    checked = require_store(store)
    topic = await get_topic(topic_id)
    if not topic:
        raise LookupError("主题不存在")
    if not topic_applies_to_store(topic, checked):
        raise ValueError("该主题不适用于当前记忆库")
    clean_ids = list(dict.fromkeys(str(sid or "").strip() for sid in source_ids if str(sid or "").strip()))
    if not clean_ids:
        return 0
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await _ensure_schema(db)
        await db.execute("BEGIN IMMEDIATE")
        try:
            topic_row = await (await db.execute("SELECT * FROM memory_topics WHERE id=?", (topic["id"],))).fetchone()
            if not topic_row:
                raise LookupError("主题不存在")
            live_topic = _row_to_topic(topic_row)
            if not topic_applies_to_store(live_topic, checked):
                raise ValueError("该主题不适用于当前记忆库")
            inserted = await _mark_scanned_in_tx(db, live_topic["id"], checked, clean_ids)
            await db.commit()
            return inserted
        except Exception:
            await db.rollback()
            raise


async def _mark_scanned_in_tx(db, topic_id: str, store: str, source_ids: Sequence[str], *, now: float | None = None) -> int:
    stamp = time.time() if now is None else float(now)
    inserted = 0
    for sid in source_ids:
        clean_sid = str(sid or "").strip()
        if not clean_sid:
            continue
        cur = await db.execute(
            "INSERT OR IGNORE INTO memory_topic_links "
            "(id, topic_id, target_kind, target_id, source_store, source_type, source_id, "
            "source_status, excerpt, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"tl_{uuid.uuid4().hex[:12]}", topic_id, "scan_mark", topic_id, store, "memory", clean_sid, "valid", "", "active", stamp, stamp),
        )
        inserted += int(cur.rowcount or 0)
    return inserted


def _build_draft_summary(existing_summary: str, snippets: list[str]) -> str:
    blocks = [existing_summary.strip()] if existing_summary.strip() else []
    for text in snippets:
        clean = str(text or "").strip()
        if clean and clean not in blocks:
            blocks.append(clean)
    return "\n\n".join(blocks).strip()


async def preview_topic_consolidation(
    topic_id: str,
    store: str,
    *,
    memory_ids: Sequence[str] = (),
    inbox_link_ids: Sequence[str] = (),
    title: str | None = None,
    custom_summary: str | None = None,
) -> dict:
    """预览将选定散卡/碎片归拢到主题活卡的结果（支持只读预览与编辑）。"""
    checked = require_store(store)
    topic = await get_topic(topic_id)
    if not topic:
        raise LookupError("主题不存在")
    if not topic_applies_to_store(topic, checked):
        raise ValueError("该主题不适用于当前记忆库")
    if not topic["enabled"]:
        raise ValueError("主题已停用")

    clean_mids = list(dict.fromkeys(str(m or "").strip() for m in memory_ids if str(m or "").strip()))
    clean_lids = list(dict.fromkeys(str(l or "").strip() for l in inbox_link_ids if str(l or "").strip()))

    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await _ensure_schema(db)
        mem_map = await fetch_memories_by_ids(db, checked, clean_mids, include_cold=True)
        missing_mids = [mid for mid in clean_mids if mid not in mem_map]
        if missing_mids:
            raise ValueError(f"部分所选记忆不存在或不属于当前记忆库: {', '.join(missing_mids[:3])}")

        inbox_items: list[dict] = []
        if clean_lids:
            ph = ",".join("?" for _ in clean_lids)
            rows = await (await db.execute(
                f"SELECT * FROM memory_topic_links WHERE topic_id=? AND source_store=? AND target_kind='topic_inbox' AND status='active' AND id IN ({ph})",
                (topic["id"], checked, *clean_lids),
            )).fetchall()
            inbox_items = [_hydrate_inbox_link(r) for r in rows]

        active_card_row = await (await db.execute(
            "SELECT * FROM memory_topic_cards WHERE topic_id=? AND store=? AND status='active' ORDER BY volume_index DESC LIMIT 1",
            (topic["id"], checked),
        )).fetchone()
        active_card = _row_to_card(active_card_row) if active_card_row else None

    if not mem_map and not inbox_items and not (custom_summary and custom_summary.strip()):
        raise ValueError("请至少选择一条记忆或待整理碎片")

    ordered_mems = sorted(mem_map.values(), key=lambda m: (m["occurred_ts"], m["id"]))
    snippets = [m["content"] for m in ordered_mems] + [it["content"] for it in inbox_items if it["content"]]
    kw_pool: list[str] = list(active_card["keywords"]) if active_card else []
    for m in ordered_mems:
        for kw in m["keywords"]:
            if kw not in kw_pool:
                kw_pool.append(kw)
    for it in inbox_items:
        for kw in it["keywords"]:
            if kw not in kw_pool:
                kw_pool.append(kw)

    base_summary = active_card["summary"] if active_card else ""
    candidate_summary = custom_summary.strip() if (custom_summary and custom_summary.strip()) else _build_draft_summary(base_summary, snippets)
    will_roll_volume = bool(
        active_card
        and len(base_summary) > 0
        and len(candidate_summary) > VOLUME_MAX_CHARS
        and not (custom_summary and custom_summary.strip())
    )
    if will_roll_volume:
        draft_summary = _build_draft_summary("", snippets)
        next_vol = active_card["volume_index"] + 1
    else:
        draft_summary = candidate_summary
        next_vol = active_card["volume_index"] if active_card else 1

    suggested_title = (title or "").strip() or (
        f"{topic['name']}（第{next_vol}卷）" if next_vol > 1 else topic["name"]
    )
    target_card_id = None if will_roll_volume or not active_card else active_card["id"]
    return {
        "topic": topic,
        "store": checked,
        "target_card_id": target_card_id,
        "expected_card_version": active_card["version"] if target_card_id else (None if will_roll_volume else 0),
        "base_card_id": active_card["id"] if active_card else None,
        "base_card_version": active_card["version"] if active_card else 0,
        "will_roll_volume": will_roll_volume,
        "volume_index": next_vol,
        "title": suggested_title,
        "summary": draft_summary,
        "keywords": kw_pool[:24],
        "members": ordered_mems,
        "inbox_items": inbox_items,
    }


async def commit_topic_consolidation(
    topic_id: str,
    store: str,
    *,
    title: str,
    summary: str,
    keywords: Sequence[str] = (),
    memory_ids: Sequence[str] = (),
    inbox_link_ids: Sequence[str] = (),
    mark_scanned_ids: Sequence[str] = (),
    target_card_id: str | None = None,
    expected_card_version: int | None = None,
    base_card_id: str | None = None,
    base_card_version: int | None = None,
) -> dict:
    """确认生成或追加主题活卡：严格校验目标卡活跃状态与版本号，冲突拒绝写入，绝不修改或冷藏原有记忆。"""
    checked = require_store(store)
    clean_title = _clean_text(title, 120)
    clean_summary = _clean_text(summary, 12000)
    if not clean_title or not clean_summary:
        raise ValueError("主题卡标题与摘要不能为空")

    topic = await get_topic(topic_id)
    if not topic:
        raise LookupError("主题不存在")
    if not topic_applies_to_store(topic, checked):
        raise ValueError("该主题不适用于当前记忆库")
    if not topic["enabled"]:
        raise ValueError("主题已停用")

    clean_mids = list(dict.fromkeys(str(m or "").strip() for m in memory_ids if str(m or "").strip()))
    clean_lids = list(dict.fromkeys(str(l or "").strip() for l in inbox_link_ids if str(l or "").strip()))
    clean_kw = list(dict.fromkeys(str(k or "").strip() for k in keywords if str(k or "").strip()))[:24]

    # 先在事务外算向量，避免 SQLite 写锁持锁期间等待网络请求。
    from memory import _pack_embedding, get_embedding
    from memory_vectors import current_embedding_model_key, embedding_model_of

    pre_model = current_embedding_model_key()
    vec = None
    try:
        vec = await get_embedding(f"{clean_title}\n{clean_summary}"[:2000], timeout=3)
    except Exception:
        vec = None
    packed_vec = _pack_embedding(vec) if vec else None
    emb_model = embedding_model_of(vec, pre_model) if vec else ""

    now = time.time()
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await _ensure_schema(db)
        await db.execute("BEGIN IMMEDIATE")
        try:
            topic_row = await (await db.execute("SELECT * FROM memory_topics WHERE id=?", (topic["id"],))).fetchone()
            if not topic_row:
                raise ConflictError("主题已不存在，请刷新页面")
            live_topic = _row_to_topic(topic_row)
            if not live_topic["enabled"]:
                raise ConflictError("主题已被停用，请刷新页面")
            if not topic_applies_to_store(live_topic, checked):
                raise ConflictError("主题适用范围已变更，不再适用于当前记忆库")

            mem_map = await fetch_memories_by_ids(db, checked, clean_mids, include_cold=True)
            if len(mem_map) != len(clean_mids):
                raise ValueError("部分所选记忆不存在或不属于当前记忆库")

            inbox_rows = []
            if clean_lids:
                ph = ",".join("?" for _ in clean_lids)
                inbox_rows = await (await db.execute(
                    f"SELECT * FROM memory_topic_links WHERE topic_id=? AND source_store=? AND target_kind='topic_inbox' AND status='active' AND id IN ({ph})",
                    (topic["id"], checked, *clean_lids),
                )).fetchall()
                if len(inbox_rows) != len(clean_lids):
                    raise ValueError("部分待整理碎片已处理或不属于当前记忆库")

            if not clean_mids and not inbox_rows:
                raise ValueError("请至少保留一条关联记忆或碎片作为依据")

            card_row = None
            if target_card_id:
                card_row = await (await db.execute(
                    "SELECT * FROM memory_topic_cards WHERE id=? AND topic_id=? AND store=?",
                    (target_card_id, topic["id"], checked),
                )).fetchone()
                if not card_row or str(card_row["status"] or "") != "active":
                    raise ConflictError("目标主题卡已被撤销或归档，请刷新后重新预览")
                if expected_card_version is None or int(card_row["version"] or 1) != int(expected_card_version):
                    raise ConflictError("目标主题卡已被更新，请刷新后重新预览")
            else:
                latest_active = await (await db.execute(
                    "SELECT id, version FROM memory_topic_cards WHERE topic_id=? AND store=? AND status='active' "
                    "ORDER BY volume_index DESC, created_at DESC LIMIT 1",
                    (topic["id"], checked),
                )).fetchone()
                if base_card_id:
                    if (
                        not latest_active
                        or str(latest_active["id"]) != str(base_card_id)
                        or int(latest_active["version"] or 1) != int(base_card_version or 0)
                    ):
                        raise ConflictError("原主题活卡已被修改或撤销，请刷新后重新预览")
                elif expected_card_version is not None and int(expected_card_version) == 0 and latest_active is not None:
                    raise ConflictError("该主题已有新生成的活卡，请刷新后重新预览")

            max_vol_row = await (await db.execute(
                "SELECT COALESCE(MAX(volume_index), 0) AS max_v FROM memory_topic_cards WHERE topic_id=? AND store=?",
                (topic["id"], checked),
            )).fetchone()
            next_vol = int((max_vol_row["max_v"] if max_vol_row else 0) or 0) + 1

            if card_row:
                card_id = str(card_row["id"])
                await db.execute(
                    "UPDATE memory_topic_cards SET title=?, summary=?, keywords_json=?, embedding=?, embedding_model=?, "
                    "version=COALESCE(version,1)+1, updated_at=? WHERE id=?",
                    (clean_title, clean_summary, json.dumps(clean_kw, ensure_ascii=False), packed_vec, emb_model, now, card_id),
                )
            else:
                card_id = f"tc_{uuid.uuid4().hex[:12]}"
                await db.execute(
                    "INSERT INTO memory_topic_cards "
                    "(id, topic_id, store, volume_index, version, title, summary, keywords_json, status, embedding, embedding_model, allow_recall, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (card_id, topic["id"], checked, next_vol, 1, clean_title, clean_summary, json.dumps(clean_kw, ensure_ascii=False), "active", packed_vec, emb_model, 1, now, now),
                )

            existing_folded = {
                str(r[0])
                for r in await (await db.execute(
                    "SELECT source_id FROM memory_topic_links "
                    "WHERE target_kind='topic_card' AND target_id=? AND source_store=? AND status='folded'",
                    (card_id, checked),
                )).fetchall()
            }

            all_member_ids = list(clean_mids)
            for ir in inbox_rows:
                meta = _parse_json_dict(ir["excerpt"])
                for sid in meta.get("source_memory_ids") or ([ir["source_id"]] if ir["source_id"] else []):
                    if sid and sid not in all_member_ids:
                        all_member_ids.append(sid)
                meta["merged_card_id"] = card_id
                await db.execute(
                    "UPDATE memory_topic_links SET status='merged', excerpt=?, updated_at=? WHERE id=?",
                    (json.dumps(meta, ensure_ascii=False), now, ir["id"]),
                )

            all_mem_map = await fetch_memories_by_ids(db, checked, all_member_ids, include_cold=True)
            for mid in all_member_ids:
                if mid in existing_folded or mid not in all_mem_map:
                    continue
                excerpt_text = _clean_text(all_mem_map[mid]["content"], 200)
                await db.execute(
                    "INSERT INTO memory_topic_links "
                    "(id, topic_id, target_kind, target_id, source_store, source_type, source_id, "
                    "source_status, excerpt, status, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f"tl_{uuid.uuid4().hex[:12]}", topic["id"], "topic_card", card_id, checked, "memory", mid, "valid", excerpt_text, "folded", now, now),
                )
                existing_folded.add(mid)

            scan_targets = list(dict.fromkeys([*all_member_ids, *(str(s or "").strip() for s in mark_scanned_ids if str(s or "").strip())]))
            if scan_targets:
                await _mark_scanned_in_tx(db, topic["id"], checked, scan_targets, now=now)

            await db.execute("UPDATE memory_topics SET updated_at=? WHERE id=?", (now, topic["id"]))
            saved_row = await (await db.execute("SELECT * FROM memory_topic_cards WHERE id=?", (card_id,))).fetchone()
            await db.commit()
            return _row_to_card(saved_row)
        except Exception:
            if getattr(db, "in_transaction", False):
                await db.rollback()
            raise


async def undo_topic_card(card_id: str, store: str) -> dict:
    """一键撤销某张主题活卡：归档该卡、解除成员折叠，并恢复曾被合入的待整理碎片。"""
    checked = require_store(store)
    cid = str(card_id or "").strip()
    if not cid:
        raise ValueError("缺少主题卡编号")
    now = time.time()
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await _ensure_schema(db)
        await db.execute("BEGIN IMMEDIATE")
        try:
            card = await (await db.execute(
                "SELECT * FROM memory_topic_cards WHERE id=? AND store=?",
                (cid, checked),
            )).fetchone()
            if not card:
                raise LookupError("主题卡不存在或不属于当前记忆库")
            await db.execute(
                "UPDATE memory_topic_cards SET status='archived', allow_recall=0, version=COALESCE(version,1)+1, updated_at=? WHERE id=?",
                (now, cid),
            )
            cur_links = await db.execute(
                "UPDATE memory_topic_links SET status='reverted', updated_at=? "
                "WHERE target_kind='topic_card' AND target_id=? AND source_store=? AND status IN ('active','folded')",
                (now, cid, checked),
            )
            merged_inbox = await (await db.execute(
                "SELECT id, excerpt FROM memory_topic_links "
                "WHERE topic_id=? AND source_store=? AND target_kind='topic_inbox' AND status='merged'",
                (card["topic_id"], checked),
            )).fetchall()
            restored_inbox = 0
            for row in merged_inbox:
                meta = _parse_json_dict(row["excerpt"])
                if meta.get("merged_card_id") != cid:
                    continue
                meta.pop("merged_card_id", None)
                await db.execute(
                    "UPDATE memory_topic_links SET status='active', excerpt=?, updated_at=? WHERE id=?",
                    (json.dumps(meta, ensure_ascii=False), now, row["id"]),
                )
                restored_inbox += 1
            await db.commit()
            return {
                "ok": True,
                "card_id": cid,
                "reverted_links": int(cur_links.rowcount or 0),
                "restored_inbox": restored_inbox,
            }
        except Exception:
            if getattr(db, "in_transaction", False):
                await db.rollback()
            raise


async def get_topic_detail(topic_id: str, store: str) -> dict:
    """读取主题详情：活卡列表、按发生时间排序的折叠成员卡，以及待整理碎片箱。"""
    checked = require_store(store)
    topic = await get_topic(topic_id)
    if not topic:
        raise LookupError("主题不存在")
    if not topic_applies_to_store(topic, checked):
        raise ValueError("该主题不适用于当前记忆库")

    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        await _ensure_schema(db)
        card_rows = await (await db.execute(
            "SELECT * FROM memory_topic_cards WHERE topic_id=? AND store=? AND status='active' ORDER BY volume_index ASC, created_at ASC",
            (topic["id"], checked),
        )).fetchall()
        cards = [_row_to_card(r) for r in card_rows]

        member_links = await (await db.execute(
            "SELECT * FROM memory_topic_links "
            "WHERE topic_id=? AND source_store=? AND target_kind='topic_card' AND status='folded' ORDER BY created_at DESC",
            (topic["id"], checked),
        )).fetchall()
        member_ids = [str(r["source_id"]) for r in member_links]
        mem_map = await fetch_memories_by_ids(db, checked, member_ids, include_cold=True)

        inbox_rows = await (await db.execute(
            "SELECT * FROM memory_topic_links "
            "WHERE topic_id=? AND source_store=? AND target_kind='topic_inbox' AND status='active' ORDER BY created_at DESC",
            (topic["id"], checked),
        )).fetchall()

    members_by_card: dict[str, list[dict]] = {}
    for link in member_links:
        mid = str(link["source_id"])
        m = mem_map.get(mid)
        entry = {
            "link_id": str(link["id"]),
            "card_id": str(link["target_id"]),
            "memory_id": mid,
            "source_status": str(link["source_status"] or "valid"),
            "content": m["content"] if m else str(link["excerpt"] or ""),
            "keywords": m["keywords"] if m else [],
            "occurred_ts": m["occurred_ts"] if m else float(link["created_at"] or 0.0),
            "is_calendar": m["is_calendar"] if m else False,
            "archive_state": m["archive_state"] if m else "missing",
            "period_kind": m["period_kind"] if m else "",
        }
        members_by_card.setdefault(entry["card_id"], []).append(entry)

    for card in cards:
        items = members_by_card.get(card["id"], [])
        items.sort(key=lambda x: (x["occurred_ts"], x["memory_id"]))
        card["members"] = items

    return {
        "topic": topic,
        "store": checked,
        "cards": cards,
        "inbox": [_hydrate_inbox_link(r) for r in inbox_rows],
    }


async def linked_topics_for_memories(db, store: str, memory_ids: Sequence[str]) -> dict[str, list[dict]]:
    """批量查出一组记忆关联到的有效主题（供记忆库列表与周/月卡详情展示跳转入口）。"""
    checked = require_store(store)
    clean_ids = list(dict.fromkeys(str(mid or "").strip() for mid in memory_ids if str(mid or "").strip()))
    if not clean_ids:
        return {}
    try:
        exists = await (await db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_topic_links'"
        )).fetchone()
        if not exists:
            return {}
        ph = ",".join("?" for _ in clean_ids)
        rows = await (await db.execute(
            "SELECT l.source_id, l.topic_id, l.target_id, t.name, t.mode "
            "FROM memory_topic_links l "
            "JOIN memory_topics t ON t.id = l.topic_id "
            "JOIN memory_topic_cards c ON c.id = l.target_id AND c.store = l.source_store AND c.status = 'active' "
            f"WHERE l.source_store=? AND l.target_kind='topic_card' AND l.status='folded' "
            f"AND t.enabled=1 AND t.scope_mode IN ('shared_per_store','personal',?) AND l.source_id IN ({ph}) "
            "ORDER BY t.updated_at DESC",
            (checked, checked, *clean_ids),
        )).fetchall()
    except Exception:
        return {}

    grouped: dict[str, list[dict]] = {}
    seen: dict[str, set[str]] = {}
    for row in rows:
        sid = str(row[0])
        tid = str(row[1])
        if tid in seen.setdefault(sid, set()):
            continue
        seen[sid].add(tid)
        grouped.setdefault(sid, []).append({
            "topic_id": tid,
            "card_id": str(row[2]),
            "name": str(row[3]),
            "mode": str(row[4] or "collection"),
        })
    return grouped
