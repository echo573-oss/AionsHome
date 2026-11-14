"""Persistent, bounded AI call diagnostics shared by background and chat calls."""

import asyncio
import inspect
import json
import logging
import re
import sqlite3
import time
import uuid
from functools import wraps
from contextlib import contextmanager
from contextvars import ContextVar

from fastapi import APIRouter, HTTPException
from config import BASE_DIR, DB_PATH

LOG_DB_PATH = DB_PATH.with_name("system_logs.db")
LIMIT = 100          # 每个分组各自保留的日志条数（私聊一组，每个聊天室房间各一组）
log = logging.getLogger(__name__)
_active_call = ContextVar("system_log_call", default=None)
_UNSET = object()
_active_room_id: ContextVar = ContextVar("system_log_room_id", default=_UNSET)
_PRIVATE_ROOM_SQL = "(room IS NULL OR room = '')"
_CHATROOM_ROOM_SQL = "(room IS NOT NULL AND room != '')"
router = APIRouter()


@contextmanager
def room_log_context(room_id: str | None):
    """显式绑定（或用 None 清除）当前协程树的聊天室 room_id 归属。"""
    normalized = str(room_id).strip() if room_id else None
    token = _active_room_id.set(normalized or None)
    try:
        yield
    finally:
        _active_room_id.reset(token)


@contextmanager
def _connect():
    db = sqlite3.connect(LOG_DB_PATH, timeout=5)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS logs (id TEXT PRIMARY KEY, started REAL, payload TEXT)")
            _ensure_room_column(db)
            yield db
    finally:
        db.close()


def _ensure_room_column(db):
    """幂等迁移：把 room_id 提成独立列。

    分组裁剪要按 room 分组，若每次都从 payload 里 json_extract，就得把每行
    上万字节的 prompt 全文解析一遍（实测 400 行约 23ms/次，落在每次 AI 调用上）。
    独立列 + 索引后裁剪只扫小字段，开销可以忽略。
    """
    columns = {row[1] for row in db.execute("PRAGMA table_info(logs)")}
    if "room" in columns:
        return
    db.execute("ALTER TABLE logs ADD COLUMN room TEXT")
    db.execute("UPDATE logs SET room = json_extract(payload, '$.room_id')")
    db.execute("CREATE INDEX IF NOT EXISTS idx_logs_room_started ON logs(room, started DESC)")


def save_log(entry):
    room = entry.get("room_id") or None
    with _connect() as db:
        db.execute("INSERT OR REPLACE INTO logs (id, started, payload, room) VALUES (?, ?, ?, ?)",
                   (entry["log_id"], entry["started_at"], json.dumps(entry, ensure_ascii=False, default=str),
                    room))
        # 按 room 分组裁剪：私聊（room 为空）一组，每个聊天室房间各一组，
        # 每组各自保留最近 LIMIT 条，互不挤占。
        db.execute(
            "DELETE FROM logs WHERE id NOT IN ("
            "  SELECT id FROM ("
            "    SELECT id, ROW_NUMBER() OVER ("
            "      PARTITION BY room ORDER BY started DESC"
            "    ) AS rn FROM logs"
            "  ) WHERE rn <= ?)", (LIMIT,))


def _normalize_scope(scope: str | None) -> str | None:
    value = (scope or "").strip().lower()
    if not value:
        return None
    if value not in ("private", "chatroom"):
        raise HTTPException(400, "scope 仅支持 private 或 chatroom")
    return value


@router.get("/api/system-logs")
def list_logs(room_id: str | None = None, scope: str | None = None):
    """按房间或范围返回最近 LIMIT 条系统日志：
    - 带非空 room_id：返回该聊天室房间最近 LIMIT 条
    - scope='private' 或 room_id=''：仅返回主私聊与非聊天室系统日志
    - scope='chatroom'：仅返回聊天室日志
    - 都不传：保持向后兼容，返回全局最近 LIMIT 条
    """
    scope_norm = _normalize_scope(scope)
    with _connect() as db:
        if room_id:
            if scope_norm == "private":
                return []
            rows = db.execute("SELECT payload FROM logs WHERE room=? "
                              "ORDER BY started DESC LIMIT ?", (room_id, LIMIT))
        elif scope_norm == "private" or room_id == "":
            rows = db.execute(f"SELECT payload FROM logs WHERE {_PRIVATE_ROOM_SQL} "
                              "ORDER BY started DESC LIMIT ?", (LIMIT,))
        elif scope_norm == "chatroom":
            rows = db.execute(f"SELECT payload FROM logs WHERE {_CHATROOM_ROOM_SQL} "
                              "ORDER BY started DESC LIMIT ?", (LIMIT,))
        else:
            rows = db.execute("SELECT payload FROM logs ORDER BY started DESC LIMIT ?", (LIMIT,))
        return [json.loads(row[0]) for row in rows]


@router.delete("/api/system-logs")
def clear_logs(room_id: str | None = None, scope: str | None = None):
    scope_norm = _normalize_scope(scope)
    with _connect() as db:
        if room_id:
            if scope_norm != "private":
                db.execute(
                    "DELETE FROM logs WHERE room=? OR json_extract(payload,'$.room_id')=?",
                    (room_id, room_id),
                )
        elif scope_norm == "private" or room_id == "":
            db.execute(
                f"DELETE FROM logs WHERE {_PRIVATE_ROOM_SQL} "
                "AND (json_extract(payload,'$.room_id') IS NULL OR json_extract(payload,'$.room_id') = '')"
            )
        elif scope_norm == "chatroom":
            db.execute(
                f"DELETE FROM logs WHERE {_CHATROOM_ROOM_SQL} "
                "OR (json_extract(payload,'$.room_id') IS NOT NULL AND json_extract(payload,'$.room_id') != '')"
            )
        else:
            db.execute("DELETE FROM logs")
    return {"ok": True}


def enrich_debug(data):
    """Attach the existing chat-only recall details to the underlying call."""
    log_id = data.get("log_id") or (data.get("usage") or {}).get("system_log_id")
    if not log_id:
        return data
    with _connect() as db:
        row = db.execute("SELECT payload FROM logs WHERE id = ?", (log_id,)).fetchone()
        details = {k:v for k,v in data.items() if k not in ("prompt_messages","prompt_count")}
        if not row:
            return {**details, "log_id": log_id}
        saved = json.loads(row[0])
        entry = {**saved, **details, "log_id": log_id}
        if "usage" in saved:
            entry["usage"] = saved["usage"]
        if "model" in saved:
            entry["model"] = saved["model"]
        room = entry.get("room_id") or None
        db.execute("UPDATE logs SET payload = ?, room = ? WHERE id = ?",
                   (json.dumps(entry, ensure_ascii=False, default=str), room, log_id))
    return entry


async def emit_chat_debug(queue, payload, manager):
    try:
        payload = enrich_debug(payload)
    except Exception:
        log.exception("Unable to attach call diagnostics")
    await queue.put(payload)
    await manager.broadcast({"type":"debug", "data":payload})


def _prompt_messages(messages):
    result = []
    for m in messages:
        content = m.get("content", m.get("parts", ""))
        if isinstance(content, list):
            parts = []
            for part in content:
                if not isinstance(part,dict):
                    parts.append(str(part))
                elif isinstance(part.get("text"),str):
                    parts.append(part["text"])
                else:
                    kind = part.get("type") or (part.get("inline_data") or {}).get("mime_type") or "media"
                    parts.append(f"[附件：{kind}]")
            content = "\n".join(parts)
        result.append({"role":m.get("role",""), "content":str(content)})
    return result


async def record_sent_messages(messages):
    entry = _active_call.get()
    if entry is not None:
        entry["prompt_messages"] = _prompt_messages(messages)
        entry["prompt_count"] = len(messages)
        entry["prompt_source"] = "dispatch"
        await _publish(entry)


async def record_cli_prompt(prompt, *, instructions_file=None, developer="", images=()):
    if _active_call.get() is None:
        return
    messages = []
    if instructions_file:
        try:
            instructions = instructions_file.read_text(encoding="utf-8")
        except (OSError,UnicodeError):
            instructions = f"[无法读取指令文件：{instructions_file.name}]"
        messages.append({"role":"system","content":instructions})
    if developer:
        messages.append({"role":"developer","content":developer})
    messages.append({"role":"user","content":prompt})
    if images:
        messages.append({"role":"附件","content":"\n".join(map(str,images))})
    await record_sent_messages(messages)


async def _broadcast(entry):
    from ws import manager
    await manager.broadcast({"type": "system_log", "data": entry})


async def _publish(entry):
    # Diagnostics must never prevent the original AI call or mask its error.
    try:
        save_log(entry)
    except Exception:
        log.exception("Unable to save AI system log")
    try:
        await _broadcast(entry)
    except Exception:
        log.exception("Unable to broadcast AI system log")


def _new_entry(arguments, provider):
    cfg = arguments.get("cfg") or arguments.get("scfg") or arguments.get("model_cfg") or {}
    model = arguments.get("model") or cfg.get("model") or provider
    messages = arguments.get("messages")
    if messages is None:
        messages = [{"role": "user", "content": arguments.get("prompt") or arguments.get("text") or ""}]
    source = provider
    frame = inspect.currentframe()
    try:
        while frame:
            module = frame.f_globals.get("__name__", "")
            if module not in (__name__, "ai_providers") and (
                frame.f_code.co_filename.replace("\\", "/").startswith(str(BASE_DIR).replace("\\", "/"))
                or module.startswith("routes.") or module in ("camera", "schedule", "memory", "chatroom", "autonomy", "post_sentinel")
            ):
                source = f"{module}.{frame.f_code.co_name}"
                break
            frame = frame.f_back
    finally:
        del frame
    return {
        "log_id": uuid.uuid4().hex, "started_at": time.time(),
        "model": model, "provider": provider, "source": source,
        "status": "running", "has_error": False,
        "prompt_messages": _prompt_messages(messages),
        "prompt_count": len(messages), "usage": None,
    }


def logged_ai_call(provider, *, model=None):
    """Instrument provider boundaries, including callers that omit usage meta."""
    def decorate(func):
        signature = inspect.signature(func)

        def prepare(args, kwargs):
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            entry = _new_entry(bound.arguments, provider)
            if model is not None:
                entry["model"] = model() if callable(model) else model
            meta = bound.arguments.get("meta")
            room_ctx = _active_room_id.get()
            if room_ctx is not _UNSET:
                if room_ctx:
                    entry["room_id"] = room_ctx
            else:
                from generation_control import current_generation
                generation = current_generation()
                if generation and generation.surface == "chatroom" and generation.target:
                    entry["room_id"] = generation.target
            if "meta" in signature.parameters:
                if meta is None:
                    meta = {}
                    bound.arguments["meta"] = meta
                meta["system_log_id"] = entry["log_id"]
                if meta.get("_room_log"):
                    meta["_call_number"] = meta.get("_call_number",0) + 1
                    entry.update(meta["_room_log"], call_number=meta["_call_number"])
            return bound, entry, meta

        async def finish(entry, meta, status, error=""):
            entry.update(status=status, has_error=status in ("error", "cancelled"),
                         error_text=error or None, finished_at=time.time())
            entry["duration_seconds"] = round(entry["finished_at"] - entry["started_at"], 3)
            if meta is not None:
                entry["usage"] = {k: v for k, v in meta.items() if not k.startswith("_") and k not in ("system_log_id", "reasoning_content")} or None
            try:
                await _publish(entry)
            except asyncio.CancelledError:
                # Saving happens before broadcasting, even during cancellation.
                pass

        if inspect.isasyncgenfunction(func):
            @wraps(func)
            async def stream(*args, **kwargs):
                bound, entry, meta = prepare(args, kwargs)
                status, error = "success", ""
                generator = func(*bound.args, **bound.kwargs)
                try:
                    await _publish(entry)
                    while True:
                        token = _active_call.set(entry)
                        try:
                            chunk = await anext(generator)
                        except StopAsyncIteration:
                            break
                        finally:
                            _active_call.reset(token)
                        if isinstance(chunk, str) and re.match(r"^\[[^\]\n]*(?:错误|error)[^\]\n]*\]", chunk, re.I):
                            status, error = "error", chunk
                        yield chunk
                except (asyncio.CancelledError, GeneratorExit):
                    status, error = "cancelled", "调用已中断"
                    raise
                except Exception as exc:
                    status, error = "error", f"{type(exc).__name__}: {exc}"
                    raise
                finally:
                    try:
                        await generator.aclose()
                    finally:
                        await finish(entry, meta, status, error)
            return stream

        @wraps(func)
        async def call(*args, **kwargs):
            bound, entry, meta = prepare(args, kwargs)
            # The Codex sentinel logs at its own boundary, also used directly.
            if (bound.arguments.get("scfg") or {}).get("provider") == "codex":
                return await func(*bound.args, **bound.kwargs)
            status, error = "success", ""
            token = _active_call.set(entry)
            try:
                await _publish(entry)
                result = await func(*bound.args, **bound.kwargs)
                if result is None:
                    status, error = "error", "模型未返回结果"
                return result
            except asyncio.CancelledError:
                status, error = "cancelled", "调用已中断"
                raise
            except Exception as exc:
                status, error = "error", f"{type(exc).__name__}: {exc}"
                raise
            finally:
                _active_call.reset(token)
                await finish(entry, meta, status, error)
        return call
    return decorate
