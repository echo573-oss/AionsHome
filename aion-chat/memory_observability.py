"""只观察候选的去留，不参与排序或拼装模型提示词。"""
from __future__ import annotations

import logging
import time
from collections import Counter, deque
from copy import deepcopy

from session_cache_helpers import memory_entry_fingerprint

log = logging.getLogger(__name__)
STORES = ("main", "chatroom")
STATES = {
    "injected": "已送入本轮对话",
    "backfilled": "有重复记忆跳过后补上",
    "session_deduped": "这段对话近期已用过",
    "rewoken": "隔了多轮，再次送入",
    "cap_cut": "达标，但本轮没有位置",
    "dropoff_cut": "与最相关的记忆分差较大",
    "salience_filtered": "在这批记忆里不够突出",
    "content_deduped": "与另一条候选或背景记忆重复",
    "low_score": "相关度没达到门槛",
}
SENT_STATES = frozenset(("injected", "backfilled", "rewoken"))
MAX_ENTRIES = 20
_RECENT = {store: deque(maxlen=30) for store in STORES}
STAT_FIELDS = ("matched_count", "injected_count", "session_deduped_count",
               "last_matched_at", "last_injected_at", "updated_at")


class RecallTrace:
    """一轮、一个库。低分只保留少量样例；达标卡片全量计数。"""

    def __init__(self, store: str):
        if store not in STORES:
            raise ValueError("未知记忆库")
        self.store = store
        self._entries: dict[str, dict] = {}
        self._extra_low = 0
        self._matched: set[str] = set()
        self._primary: list[tuple[str, str]] = []
        self._backup: list[tuple[str, str]] = []
        self._session: tuple[dict, set] | None = None
        self.attempted = False
        self.dispatched = False
        self.completed = False

    def mark(self, items, state: str, *, matched: bool = False):
        for item in items:
            mid = str(item.get("id") or "")
            if not mid:
                continue
            if matched:
                self._matched.add(mid)
            if mid not in self._entries:
                self._entries[mid] = {
                    "id": mid,
                    "memory_kind": item.get("memory_kind") or item.get("type") or "",
                    "score": item.get("score"),
                    "preview": " ".join(str(item.get("content") or "")[:240].split())[:120],
                }
            self._entries[mid]["final_state"] = state

    def mark_low(self, items):
        # 低于门槛的语料可能很多；不为全库保存快照。
        samples = []
        for item in items:
            if not item.get("id"):
                continue
            if len(samples) < MAX_ENTRIES:
                samples.append(item)
            else:
                self._extra_low += 1
        self.mark(samples, "low_score")

    def bind_prompt(self, selected, lines, backups=(), backup_lines=()):
        self.attempted = True
        self.mark(selected, "cap_cut", matched=True)
        self.mark(backups, "cap_cut", matched=True)
        self._primary = [(str(item["id"]), memory_entry_fingerprint(line))
                         for item, line in zip(selected, lines) if item.get("id")]
        self._backup = [(str(item["id"]), memory_entry_fingerprint(line))
                        for item, line in zip(backups, backup_lines) if item.get("id")]

    def outcomes(self) -> dict[str, dict]:
        entries = {mid: dict(item) for mid, item in self._entries.items()}
        if self._session is None:
            for mid, _ in self._primary:
                entries[mid]["final_state"] = "injected"
            return entries
        sent, skipped = self._session
        for mid, fp in (*self._primary, *self._backup):
            if fp in sent:
                backfilled, rewoken = sent[fp]
                entries[mid]["final_state"] = "rewoken" if rewoken else "backfilled" if backfilled else "injected"
                if backfilled:
                    entries[mid]["backfilled"] = True
            elif fp in skipped:
                entries[mid]["final_state"] = "session_deduped"
        return entries

    def verdict(self, entries: dict[str, dict], now: float, turn_id=None) -> dict:
        counts = Counter(item["final_state"] for item in entries.values())
        counts["low_score"] += self._extra_low
        order = {state: rank for rank, state in enumerate(STATES)}
        top = sorted(entries.values(), key=lambda item: (
            order[item["final_state"]], -(item["score"] or 0),
        ))[:MAX_ENTRIES]
        return {
            "store": self.store, "turn_id": turn_id, "created_at": now,
            "counts": {state: counts[state] for state in STATES},
            "sent_count": sum(counts[state] for state in SENT_STATES),
            "backfilled_count": sum(bool(item.get("backfilled")) for item in entries.values()),
            "entries": [{**item, "reason": STATES[item["final_state"]]} for item in top],
        }

    def stat_rows(self, entries: dict[str, dict], now: float) -> list[tuple]:
        rows = []
        for mid in self._matched:
            state = entries[mid]["final_state"]
            sent = state in SENT_STATES
            rows.append((self.store, mid, 1, int(sent), int(state == "session_deduped"),
                         now, now if sent else None, now, mid))
        return rows


def begin_recall_dispatch(meta: dict):
    trace = meta.get("_recall_trace")
    if isinstance(trace, RecallTrace):
        trace.dispatched = True
        trace._session = None


def note_session_recall(meta: dict | None, state: dict | None):
    trace = (meta or {}).get("_recall_trace")
    if isinstance(trace, RecallTrace) and isinstance(state, dict) and "_recall_sent_flags" in state:
        trace._session = (state["_recall_sent_flags"], set(state.get("_recall_skipped_fps") or ()))


async def init_recall_stats(db):
    statements = ("""
        CREATE TABLE IF NOT EXISTS memory_recall_stats (
            store TEXT NOT NULL CHECK (store IN ('main', 'chatroom')),
            memory_id TEXT NOT NULL,
            matched_count INTEGER NOT NULL DEFAULT 0,
            injected_count INTEGER NOT NULL DEFAULT 0,
            session_deduped_count INTEGER NOT NULL DEFAULT 0,
            last_matched_at REAL,
            last_injected_at REAL,
            updated_at REAL NOT NULL,
            PRIMARY KEY (store, memory_id)
        )
    """, """
        CREATE INDEX IF NOT EXISTS idx_memory_recall_stats_store_injected
            ON memory_recall_stats(store, injected_count DESC, last_injected_at DESC)
    """, """
        CREATE TRIGGER IF NOT EXISTS memory_recall_stats_delete_main
        AFTER DELETE ON memories BEGIN
            DELETE FROM memory_recall_stats WHERE store='main' AND memory_id=OLD.id;
        END
    """, """
        CREATE TRIGGER IF NOT EXISTS memory_recall_stats_delete_chatroom
        AFTER DELETE ON chatroom_memories WHEN OLD.scope='connor' BEGIN
            DELETE FROM memory_recall_stats WHERE store='chatroom' AND memory_id=OLD.id;
        END
    """)
    for statement in statements:
        await db.execute(statement)


async def persist_recall_stats(store: str, rows: list[tuple]):
    # 与删除串行；若召回后、统计落库前卡片已删除或归档，不重新登记。
    if store not in STORES or any(row[0] != store for row in rows):
        raise ValueError("记忆统计的库不一致")
    if not rows:
        return
    from database import get_db

    table = "memories" if store == "main" else "chatroom_memories"
    scope = "" if store == "main" else "AND scope='connor'"
    async with get_db() as db:
        await db.execute("PRAGMA busy_timeout=120")
        await db.executemany(f"""
            INSERT INTO memory_recall_stats(
                store, memory_id, matched_count, injected_count, session_deduped_count,
                last_matched_at, last_injected_at, updated_at
            )
            SELECT ?,?,?,?,?,?,?,?
            WHERE EXISTS (SELECT 1 FROM {table} WHERE id=? {scope}
                          AND COALESCE(archive_state,'active')='active')
            ON CONFLICT(store, memory_id) DO UPDATE SET
                matched_count = matched_count + excluded.matched_count,
                injected_count = injected_count + excluded.injected_count,
                session_deduped_count = session_deduped_count + excluded.session_deduped_count,
                last_matched_at = MAX(COALESCE(last_matched_at, 0), excluded.last_matched_at),
                last_injected_at = CASE WHEN excluded.last_injected_at IS NULL THEN last_injected_at
                    ELSE MAX(COALESCE(last_injected_at, 0), excluded.last_injected_at) END,
                updated_at = MAX(updated_at, excluded.updated_at)
        """, rows)
        await db.commit()


def recent_verdicts(store: str, limit: int = 8) -> list[dict]:
    if store not in STORES:
        raise ValueError("未知记忆库")
    return deepcopy(list(reversed(_RECENT[store]))[:limit])


async def finish_recall(meta: dict | None) -> dict | None:
    trace = (meta or {}).get("_recall_trace")
    if not isinstance(trace, RecallTrace) or not trace.attempted or not trace.dispatched or trace.completed:
        return None
    trace.completed = True
    try:
        from system_logs_archive import sanitize_entry_for_storage

        now = time.time()
        entries = trace.outcomes()
        verdict = trace.verdict(entries, now, meta.get("_turn_id"))
        verdict = sanitize_entry_for_storage({"recall_verdict": verdict})["recall_verdict"]
        _RECENT[trace.store].append(verdict)
    except Exception:
        log.exception("无法整理本轮召回记录")
        return None
    try:
        await persist_recall_stats(trace.store, trace.stat_rows(entries, now))
    except Exception:
        log.exception("无法写入本轮召回统计（%s）", trace.store)
    return verdict
