"""零依赖中文 FTS5 全文索引、作用域配置指纹守卫与分块增量预热。

设计原则：
1. 纯 Python CJK bigram + ASCII 词元分词，写入与查询严格使用同一套分词规则；
2. ``memory_index_meta`` 按作用域（``records`` / ``messages``）分别记录
   ``fts_*_version``，分词或格式变更时自动重建对应作用域 FTS；
3. 利用 ``database.py`` 触发器写入的 ``memory_fts_dirty`` 做分块增量同步，
   热路径带时间预算保护，冷库由后台预热分块消化，不阻塞聊天写入。
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import re
import time
from typing import Literal

FTS_TOKENIZER_KEY = "cjk-bigram-v1"
FTS_WRITE_FORMAT = "1"
FTS_VERSION = f"{FTS_TOKENIZER_KEY}:{FTS_WRITE_FORMAT}"

_MAX_TEXT_CHARS = 2500
_MAX_DOC_TOKENS = 512
_MAX_QUERY_GROUPS = 24

_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_RE = re.compile(r"[a-z0-9]+")
_DATE_YMD_RE = re.compile(r"(\d{4})[-/年](\d{1,2})(?:[-/月](\d{1,2})日?)?")

_EN_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "for", "nor", "so", "yet",
    "in", "on", "at", "by", "to", "from", "with", "of", "as", "into",
    "is", "am", "are", "was", "were", "be", "been", "being",
    "do", "does", "did", "have", "has", "had", "will", "would", "can", "could",
    "this", "that", "these", "those", "it", "its", "you", "your", "me", "my",
    "he", "she", "we", "they", "them", "not", "no", "if", "when", "what", "who",
})

_SCOPE_TABLES: dict[str, tuple[str, ...]] = {
    "records": ("memories", "chatroom_memories"),
    "messages": ("messages", "chatroom_messages"),
    "all": ("memories", "chatroom_memories", "messages", "chatroom_messages"),
}


def _date_index_tokens(ts: float | None) -> list[str]:
    if ts is None:
        return []
    try:
        val = float(ts)
        if val <= 0:
            return []
        dt = datetime.fromtimestamp(val)
    except (TypeError, ValueError, OverflowError, OSError):
        return []
    return [
        f"{dt.year}y{dt.month:02d}m{dt.day:02d}d",
        f"{dt.year}y{dt.month:02d}m",
        str(dt.year),
    ]


def _extract_query_date_tokens(text: str) -> list[str]:
    out: list[str] = []
    for match in _DATE_YMD_RE.finditer(text or ""):
        year = int(match.group(1))
        month = int(match.group(2))
        day = int(match.group(3)) if match.group(3) else None
        if not (1 <= month <= 12):
            continue
        if day is not None and 1 <= day <= 31:
            out.append(f"{year}y{month:02d}m{day:02d}d")
        out.append(f"{year}y{month:02d}m")
        out.append(str(year))
    return out


def _cjk_bigrams(segment: str) -> list[str]:
    if len(segment) < 2:
        return []
    return [segment[i : i + 2] for i in range(len(segment) - 1)]


def tokenize_for_fts(text: str, *, ts: float | None = None) -> list[str]:
    """把中英文文本与可选事件时间切成 FTS5 索引词元序列。"""
    raw = str(text or "")[:_MAX_TEXT_CHARS]
    tokens: list[str] = []
    seen: set[str] = set()

    for seg in _CJK_RE.findall(raw):
        if len(seg) == 1:
            if seg not in seen:
                seen.add(seg)
                tokens.append(seg)
        else:
            for bg in _cjk_bigrams(seg):
                if bg not in seen:
                    seen.add(bg)
                    tokens.append(bg)
                    if len(tokens) >= _MAX_DOC_TOKENS:
                        break
        if len(tokens) >= _MAX_DOC_TOKENS:
            break

    if len(tokens) < _MAX_DOC_TOKENS:
        for tok in _ASCII_RE.findall(raw.lower()):
            if len(tok) >= 2 and tok not in _EN_STOPWORDS and tok not in seen:
                seen.add(tok)
                tokens.append(tok)
                if len(tokens) >= _MAX_DOC_TOKENS:
                    break

    if len(tokens) < _MAX_DOC_TOKENS:
        for d_tok in _date_index_tokens(ts):
            if d_tok not in seen:
                seen.add(d_tok)
                tokens.append(d_tok)
                if len(tokens) >= _MAX_DOC_TOKENS:
                    break

    return tokens


def build_fts_match_query(query: str) -> str:
    """将自然查询转成安全 FTS5 查询表达式；纯单字等不适合 FTS 时返回空串。"""
    raw = str(query or "").strip()
    if not raw:
        return ""

    raw_parts = [part.strip() for part in raw.split() if part.strip()]
    groups: list[str] = []
    seen_groups: set[str] = set()
    has_single_cjk_only = False

    for part in raw_parts:
        part_cjk = _CJK_RE.findall(part)
        part_ascii = [t for t in _ASCII_RE.findall(part.lower()) if len(t) >= 2 and t not in _EN_STOPWORDS]

        if any(len(seg) == 1 for seg in part_cjk) and not part_ascii and all(len(seg) == 1 for seg in part_cjk):
            has_single_cjk_only = True
            continue

        for seg in part_cjk:
            if len(seg) < 2:
                continue
            bgs = _cjk_bigrams(seg)
            if 2 <= len(seg) <= 5:
                expr = '"' + " ".join(bgs) + '"'
                if expr not in seen_groups:
                    seen_groups.add(expr)
                    groups.append(expr)
            else:
                for bg in bgs:
                    expr = f'"{bg}"'
                    if expr not in seen_groups:
                        seen_groups.add(expr)
                        groups.append(expr)

        for tok in part_ascii:
            expr = f'"{tok}"'
            if expr not in seen_groups:
                seen_groups.add(expr)
                groups.append(expr)

    for d_tok in _extract_query_date_tokens(raw):
        expr = f'"{d_tok}"'
        if expr not in seen_groups:
            seen_groups.add(expr)
            groups.append(expr)

    if has_single_cjk_only and not groups:
        return ""
    if not groups:
        return ""
    return " OR ".join(groups[:_MAX_QUERY_GROUPS])


def _bm25_to_score(bm25_val: float | None) -> float:
    """SQLite FTS5 bm25() 越负越相关，映射到 [0, 1) 越大越好。"""
    if bm25_val is None:
        return 0.0
    val = float(bm25_val)
    if val >= 0.0:
        return 0.0
    return -val / (1.0 - val)


async def _has_fts_schema(db) -> bool:
    try:
        rows = await (
            await db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
                "('memory_index_meta','memory_fts_dirty','memory_fts_docmap','memory_fts_messages','memory_fts_records')"
            )
        ).fetchall()
        return len(rows) == 5
    except Exception:
        return False


async def _load_meta(db) -> dict[str, str]:
    rows = await (await db.execute("SELECT key, value FROM memory_index_meta")).fetchall()
    return {str(r[0]): str(r[1]) for r in rows}


async def _rebuild_scope_if_needed(db, scope: Literal["records", "messages", "all"]) -> bool:
    """按作用域校验写入设置版本，不匹配时仅清理并回填该作用域的 FTS 索引。"""
    meta = await _load_meta(db)
    targets: list[Literal["records", "messages"]] = []
    if scope in ("records", "all") and meta.get("fts_records_version") != FTS_VERSION:
        targets.append("records")
    if scope in ("messages", "all") and meta.get("fts_messages_version") != FTS_VERSION:
        targets.append("messages")
    if not targets:
        return False

    was_in_tx = bool(getattr(db, "in_transaction", False))
    try:
        for target in targets:
            tables = _SCOPE_TABLES[target]
            fts_table = "memory_fts_records" if target == "records" else "memory_fts_messages"
            meta_key = "fts_records_version" if target == "records" else "fts_messages_version"
            ph = ",".join("?" for _ in tables)
            await db.execute(f"DELETE FROM {fts_table}")
            await db.execute(f"DELETE FROM memory_fts_docmap WHERE source_table IN ({ph})", tables)
            await db.execute(f"DELETE FROM memory_fts_dirty WHERE source_table IN ({ph})", tables)

            for tbl in tables:
                exists = await (
                    await db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,))
                ).fetchone()
                if not exists:
                    continue
                await db.execute(
                    "INSERT INTO memory_fts_dirty(source_table, row_id, op, updated_at) "
                    f"SELECT ?, COALESCE(id, '__rowid:' || rowid), 'upsert', 0.0 FROM {tbl}",
                    (tbl,),
                )

            await db.execute(
                "INSERT INTO memory_index_meta(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (meta_key, FTS_VERSION),
            )
        if not was_in_tx:
            await db.commit()
        return True
    except Exception:
        if not was_in_tx:
            await db.rollback()
        raise


def _split_row_ids(row_ids: list[str]) -> tuple[list[str], list[int]]:
    named: list[str] = []
    rowids: list[int] = []
    for rid in row_ids:
        if rid.startswith("__rowid:"):
            try:
                rowids.append(int(rid[len("__rowid:") :]))
            except ValueError:
                pass
        else:
            named.append(rid)
    return named, rowids


async def _fetch_source_rows_for_dirty(db, source_table: str, row_ids: list[str]) -> dict[str, dict]:
    named, raw_rowids = _split_row_ids(row_ids)
    out: dict[str, dict] = {}
    if source_table == "messages":
        cols = "COALESCE(id, '__rowid:' || rowid) AS row_key, id, conv_id AS window_id, role AS speaker, content, created_at"
    elif source_table == "chatroom_messages":
        cols = "COALESCE(id, '__rowid:' || rowid) AS row_key, id, room_id AS window_id, sender AS speaker, content, created_at"
    elif source_table in ("memories", "chatroom_memories"):
        cols = "COALESCE(id, '__rowid:' || rowid) AS row_key, id, content, COALESCE(keywords,'') AS keywords, created_at, source_start_ts, source_end_ts"
    else:
        return out

    async def _query(where_clause: str, params: tuple) -> None:
        cur = await db.execute(f"SELECT {cols} FROM {source_table} WHERE {where_clause}", params)
        names = [d[0] for d in cur.description]
        for row in await cur.fetchall():
            rec = dict(zip(names, row))
            out[str(rec["row_key"])] = rec

    for offset in range(0, len(named), 400):
        batch = named[offset : offset + 400]
        ph = ",".join("?" for _ in batch)
        await _query(f"id IN ({ph})", tuple(batch))
    for offset in range(0, len(raw_rowids), 400):
        batch = raw_rowids[offset : offset + 400]
        ph = ",".join("?" for _ in batch)
        await _query(f"rowid IN ({ph})", tuple(batch))
    return out


async def _count_dirty(db, tables: tuple[str, ...]) -> int:
    ph = ",".join("?" for _ in tables)
    row = await (
        await db.execute(
            f"SELECT COUNT(*) FROM memory_fts_dirty WHERE source_table IN ({ph})",
            tables,
        )
    ).fetchone()
    return int(row[0] if row else 0)


async def _sync_dirty_chunk(db, tables: tuple[str, ...], batch_size: int) -> int:
    ph = ",".join("?" for _ in tables)
    dirty_rows = await (
        await db.execute(
            f"SELECT source_table, row_id, op FROM memory_fts_dirty "
            f"WHERE source_table IN ({ph}) ORDER BY updated_at ASC LIMIT ?",
            (*tables, max(1, int(batch_size))),
        )
    ).fetchall()
    if not dirty_rows:
        return 0

    by_table: dict[str, dict[str, str]] = {}
    for tbl, rid, op in dirty_rows:
        by_table.setdefault(str(tbl), {})[str(rid)] = str(op)

    was_in_tx = bool(getattr(db, "in_transaction", False))
    processed = 0
    try:
        need_msg_rowid = any(t in ("messages", "chatroom_messages") for t in by_table)
        need_rec_rowid = any(t in ("memories", "chatroom_memories") for t in by_table)
        next_msg_rowid = 1
        next_rec_rowid = 1
        if need_msg_rowid:
            row = await (
                await db.execute(
                    "SELECT COALESCE(MAX(fts_rowid), 0) FROM memory_fts_docmap WHERE source_table IN ('messages','chatroom_messages')"
                )
            ).fetchone()
            next_msg_rowid = int(row[0] if row else 0) + 1
        if need_rec_rowid:
            row = await (
                await db.execute(
                    "SELECT COALESCE(MAX(fts_rowid), 0) FROM memory_fts_docmap WHERE source_table IN ('memories','chatroom_memories')"
                )
            ).fetchone()
            next_rec_rowid = int(row[0] if row else 0) + 1

        for tbl, ops in by_table.items():
            row_ids = list(ops.keys())
            existing_map: dict[str, int] = {}
            for offset in range(0, len(row_ids), 400):
                batch = row_ids[offset : offset + 400]
                bph = ",".join("?" for _ in batch)
                mapped = await (
                    await db.execute(
                        f"SELECT row_id, fts_rowid FROM memory_fts_docmap WHERE source_table=? AND row_id IN ({bph})",
                        (tbl, *batch),
                    )
                ).fetchall()
                for rid, fts_rid in mapped:
                    existing_map[str(rid)] = int(fts_rid)

            is_msg = tbl in ("messages", "chatroom_messages")
            fts_table = "memory_fts_messages" if is_msg else "memory_fts_records"

            old_rowids = list(existing_map.values())
            for offset in range(0, len(old_rowids), 400):
                batch = old_rowids[offset : offset + 400]
                bph = ",".join("?" for _ in batch)
                await db.execute(f"DELETE FROM {fts_table} WHERE rowid IN ({bph})", tuple(batch))

            upsert_ids = [rid for rid, op in ops.items() if op == "upsert"]
            delete_ids = [rid for rid, op in ops.items() if op != "upsert"]
            fetched = await _fetch_source_rows_for_dirty(db, tbl, upsert_ids) if upsert_ids else {}

            insert_fts_rows: list[tuple] = []
            upsert_docmap_rows: list[tuple] = []
            remove_docmap_ids: list[str] = list(delete_ids)

            for rid in upsert_ids:
                rec = fetched.get(rid)
                if not rec:
                    remove_docmap_ids.append(rid)
                    continue
                if is_msg:
                    body = " ".join(
                        tokenize_for_fts(str(rec.get("content") or ""), ts=rec.get("created_at"))
                    )
                    if not body:
                        remove_docmap_ids.append(rid)
                        continue
                    fts_rowid = next_msg_rowid
                    next_msg_rowid += 1
                    kind = "private" if tbl == "messages" else "chatroom"
                    insert_fts_rows.append((
                        fts_rowid,
                        kind,
                        str(rec.get("id") or rid),
                        str(rec.get("window_id") or ""),
                        str(rec.get("speaker") or ""),
                        body,
                    ))
                    upsert_docmap_rows.append((tbl, rid, fts_rowid))
                else:
                    ts = rec.get("source_end_ts") or rec.get("source_start_ts") or rec.get("created_at")
                    raw_text = f"{rec.get('content') or ''} {rec.get('keywords') or ''}"
                    body = " ".join(tokenize_for_fts(raw_text, ts=ts))
                    if not body:
                        remove_docmap_ids.append(rid)
                        continue
                    fts_rowid = next_rec_rowid
                    next_rec_rowid += 1
                    store = "main" if tbl == "memories" else "chatroom"
                    insert_fts_rows.append((fts_rowid, store, str(rec.get("id") or rid), body))
                    upsert_docmap_rows.append((tbl, rid, fts_rowid))

            if insert_fts_rows:
                if is_msg:
                    await db.executemany(
                        "INSERT INTO memory_fts_messages(rowid, source_kind, raw_id, window_id, speaker, body) "
                        "VALUES (?,?,?,?,?,?)",
                        insert_fts_rows,
                    )
                else:
                    await db.executemany(
                        "INSERT INTO memory_fts_records(rowid, store, memory_id, body) VALUES (?,?,?,?)",
                        insert_fts_rows,
                    )
            if upsert_docmap_rows:
                await db.executemany(
                    "INSERT INTO memory_fts_docmap(source_table, row_id, fts_rowid) VALUES (?,?,?) "
                    "ON CONFLICT(source_table, row_id) DO UPDATE SET fts_rowid=excluded.fts_rowid",
                    upsert_docmap_rows,
                )
            for offset in range(0, len(remove_docmap_ids), 400):
                batch = remove_docmap_ids[offset : offset + 400]
                bph = ",".join("?" for _ in batch)
                await db.execute(
                    f"DELETE FROM memory_fts_docmap WHERE source_table=? AND row_id IN ({bph})",
                    (tbl, *batch),
                )
            for offset in range(0, len(row_ids), 400):
                batch = row_ids[offset : offset + 400]
                bph = ",".join("?" for _ in batch)
                await db.execute(
                    f"DELETE FROM memory_fts_dirty WHERE source_table=? AND row_id IN ({bph})",
                    (tbl, *batch),
                )
            processed += len(row_ids)

        if not was_in_tx:
            await db.commit()
        return processed
    except Exception:
        if not was_in_tx:
            await db.rollback()
        raise


async def sync_dirty_fts(
    db,
    *,
    scope: Literal["records", "messages", "all"] = "all",
    batch_size: int = 1000,
    time_budget_s: float | None = None,
) -> tuple[int, int]:
    """分块消化脏行并提交，返回 ``(processed, remaining)``。"""
    tables = _SCOPE_TABLES.get(scope, _SCOPE_TABLES["all"])
    deadline = (time.monotonic() + float(time_budget_s)) if time_budget_s is not None else None
    total_processed = 0
    while True:
        done = await _sync_dirty_chunk(db, tables, batch_size)
        total_processed += done
        if done < batch_size:
            break
        if deadline is not None and time.monotonic() >= deadline:
            break
    remaining = await _count_dirty(db, tables)
    return total_processed, remaining


async def ensure_fts_ready(
    db,
    *,
    scope: Literal["records", "messages", "all"] = "all",
    batch_size: int = 1000,
    time_budget_s: float | None = None,
) -> bool:
    """确认作用域 FTS5 版本一致且所有脏行已消化完毕；超预算未同步完时返回 False。"""
    if not await _has_fts_schema(db):
        return False
    await _rebuild_scope_if_needed(db, scope)
    _, remaining = await sync_dirty_fts(
        db, scope=scope, batch_size=batch_size, time_budget_s=time_budget_s
    )
    return remaining == 0


async def warmup_fts_background(
    db_getter,
    *,
    delay_s: float = 1.5,
    batch_size: int = 1000,
) -> None:
    """服务启动后分块后台预热 FTS5 索引（先记忆后聊天原文），每次提交后让出锁。"""
    try:
        if delay_s > 0:
            await asyncio.sleep(delay_s)
        for scope in ("records", "messages"):
            while True:
                async with db_getter() as db:
                    if not await _has_fts_schema(db):
                        return
                    await _rebuild_scope_if_needed(db, scope)  # type: ignore[arg-type]
                    _, remaining = await sync_dirty_fts(
                        db, scope=scope, batch_size=batch_size, time_budget_s=0.15
                    )
                if remaining <= 0:
                    break
                await asyncio.sleep(0.02)
    except asyncio.CancelledError:
        raise
    except Exception:
        pass


async def search_messages_fts(
    db,
    actor: str,
    query: str,
    *,
    start_ts: float | None = None,
    end_ts: float | None = None,
    mode: str = "relevant",
    limit: int = 20,
    sync_budget_s: float | None = 0.6,
) -> list[dict] | None:
    """使用 FTS5 BM25 检索历史聊天；不适用 FTS 或尚未预热完成时返回 None 交由上层回退。"""
    if actor not in ("aion", "connor"):
        raise ValueError("unsupported memory actor")
    if not await ensure_fts_ready(db, scope="messages", batch_size=1000, time_budget_s=sync_budget_s):
        return None
    fq = build_fts_match_query(query)
    if not fq:
        return None

    sources: list[tuple[str, str, str, str, str]] = []
    if actor == "aion":
        sources.append(("private", "JOIN messages m ON m.id = f.raw_id", "m.role", "m.conv_id", "1=1"))
    room_filter = "r.type='group'" if actor == "aion" else "r.type IN ('group','connor_1v1')"
    sources.append((
        "chatroom",
        "JOIN chatroom_messages m ON m.id = f.raw_id JOIN chatroom_rooms r ON r.id = m.room_id",
        "m.sender",
        "m.room_id",
        room_filter,
    ))

    results: list[dict] = []
    for kind, join_sql, speaker_expr, window_expr, scope_sql in sources:
        conds = ["memory_fts_messages MATCH ?", "f.source_kind = ?", scope_sql]
        params: list = [fq, kind]
        if start_ts is not None:
            conds.append("m.created_at >= ?")
            params.append(start_ts)
        if end_ts is not None:
            conds.append("m.created_at < ?")
            params.append(end_ts)
        order_col = "m.created_at ASC, m.rowid ASC" if mode == "earliest" else (
            "m.created_at DESC, m.rowid DESC" if mode == "latest" else "bm25(memory_fts_messages) ASC, m.created_at DESC"
        )
        sql = (
            f"SELECT m.*, m.rowid AS source_rowid, {speaker_expr} AS speaker, {window_expr} AS window_id, "
            f"bm25(memory_fts_messages) AS fts_bm25 "
            f"FROM memory_fts_messages f {join_sql} "
            f"WHERE {' AND '.join(conds)} ORDER BY {order_col} LIMIT ?"
        )
        params.append(max(1, int(limit)))
        try:
            cur = await db.execute(sql, tuple(params))
            names = [d[0] for d in cur.description]
            for raw in await cur.fetchall():
                row = dict(zip(names, raw))
                row["source_id"] = f"{kind}:{row['id']}"
                row["source_kind"] = kind
                row["fts_score"] = _bm25_to_score(row.pop("fts_bm25", 0.0))
                results.append(row)
        except Exception:
            return None
    return results


async def search_records_fts(
    db,
    store: Literal["main", "chatroom"],
    query: str,
    *,
    archive_state: str = "active",
    scope: str = "connor",
    limit: int = 50,
    sync_budget_s: float | None = 0.6,
) -> dict[str, float]:
    """用 FTS5 BM25 搜索记忆库摘要卡，返回 {memory_id: norm_bm25_score}。"""
    if store not in ("main", "chatroom"):
        raise ValueError(f"unsupported store: {store}")
    if not await ensure_fts_ready(db, scope="records", batch_size=1000, time_budget_s=sync_budget_s):
        return {}
    fq = build_fts_match_query(query)
    if not fq:
        return {}

    if store == "main":
        join_sql = "JOIN memories m ON m.id = f.memory_id"
        extra_where = ""
        extra_params: tuple = ()
    else:
        join_sql = "JOIN chatroom_memories m ON m.id = f.memory_id"
        extra_where = " AND m.scope = ?"
        extra_params = (scope,)

    sql = (
        f"SELECT m.id, bm25(memory_fts_records) AS fts_bm25 "
        f"FROM memory_fts_records f {join_sql} "
        f"WHERE memory_fts_records MATCH ? AND f.store = ? "
        f"AND COALESCE(m.archive_state,'active') = ?{extra_where} "
        f"ORDER BY bm25(memory_fts_records) ASC LIMIT ?"
    )
    try:
        rows = await (
            await db.execute(sql, (fq, store, archive_state, *extra_params, max(1, int(limit))))
        ).fetchall()
    except Exception:
        return {}
    return {str(row[0]): _bm25_to_score(row[1]) for row in rows if row[0]}
