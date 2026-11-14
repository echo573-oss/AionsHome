"""Persistent, bounded AI call diagnostics shared by background and chat calls."""

import asyncio
import copy
import inspect
import json
import logging
import platform
import re
import sqlite3
import sys
import time
import urllib.parse
import uuid
from functools import wraps
from contextlib import contextmanager
from contextvars import ContextVar

from fastapi import APIRouter, HTTPException
from config import BASE_DIR, DB_PATH

LOG_DB_PATH = DB_PATH.with_name("system_logs.db")
LIMIT = 100          # 每个分组各自保留的日志条数（私聊一组，每个聊天室房间各一组）
MAX_RAW_COMMAND_CHARS = 2000
MAX_TOOL_ARGS_CHARS = 2000
MAX_TOOL_RESULT_CHARS = 4000
MAX_ERROR_CHARS = 1500
STANDARD_GENERATION_PARAMS = ("temperature", "top_p", "max_tokens", "reasoning_effort", "seed")

log = logging.getLogger(__name__)
_active_call = ContextVar("system_log_call", default=None)
_tool_collector: ContextVar[list | None] = ContextVar("system_log_tool_collector", default=None)
_UNSET = object()
_active_room_id: ContextVar = ContextVar("system_log_room_id", default=_UNSET)
_active_category: ContextVar = ContextVar("system_log_category", default=_UNSET)
_PRIVATE_ROOM_SQL = "(room IS NULL OR room = '')"
_CHATROOM_ROOM_SQL = "(room IS NOT NULL AND room != '')"
LOG_CATEGORIES = ("chat", "sentinel", "memory", "proactive", "other")
_SENTINEL_PROVIDERS = frozenset({"codex_sentinel", "sentinel_text", "sentinel_vision"})
_CLI_VERSION_CACHE: dict[str, str] = {}
router = APIRouter()

_SENSITIVE_KEYS = frozenset({
    "api_key", "apikey", "authorization", "access_token", "refresh_token",
    "secret", "client_secret", "password", "passwd", "private_key",
    "token", "x-api-key", "x_api_key", "credentials", "amap_key",
})
_SENSITIVE_QUERY_KEYS = frozenset({
    "key", "api_key", "apikey", "token", "access_token", "refresh_token",
    "auth", "authorization", "secret", "password", "signature", "sig",
})
_URL_QUERY_SECRET_RE = re.compile(
    r"([?&](?:key|api_key|apikey|token|access_token|refresh_token|auth|authorization|secret|password|signature|sig)=)([^&\s\"'<>]+)",
    re.I,
)
_BEARER_RE = re.compile(r"(Bearer\s+)([A-Za-z0-9._~+/=-]{6,})", re.I)
_KEY_PREFIX_RE = re.compile(r"\b(sk-[A-Za-z0-9_-]{8,}|AIza[A-Za-z0-9_-]{10,}|ya29\.[A-Za-z0-9._-]{10,}|ghp_[A-Za-z0-9]{10,})")


def sanitize_log_text(value: object) -> str:
    """对日志文本中的 URL 查询密钥、Bearer Token 和常见 API Key 前缀做脱敏。"""
    text = str(value if value is not None else "")
    if not text:
        return ""
    text = _URL_QUERY_SECRET_RE.sub(r"\1***", text)
    text = _BEARER_RE.sub(r"\1***", text)
    text = _KEY_PREFIX_RE.sub("***", text)
    return text


def sanitize_endpoint_url(url: object) -> str:
    """脱敏接口 URL 中的查询参数密钥与用户名密码。"""
    raw = str(url or "").strip()
    if not raw:
        return "unavailable"
    try:
        parsed = urllib.parse.urlsplit(raw)
        if parsed.scheme and parsed.netloc:
            netloc = parsed.netloc
            if "@" in netloc:
                netloc = "***@" + netloc.split("@", 1)[1]
            if parsed.query:
                pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
                redacted = [
                    (k, "***" if k.lower() in _SENSITIVE_QUERY_KEYS else sanitize_log_text(v))
                    for k, v in pairs
                ]
                query = urllib.parse.urlencode(redacted)
            else:
                query = ""
            return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, query, ""))
    except Exception:
        pass
    return sanitize_log_text(raw)


def sanitize_log_value(value):
    """递归清洗字典、列表和字符串中的敏感凭证字段。"""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return sanitize_log_text(value)
    if isinstance(value, dict):
        cleaned = {}
        for k, v in value.items():
            key_str = str(k)
            lowered = key_str.strip().lower().replace("-", "_")
            if lowered in _SENSITIVE_KEYS or lowered.endswith(
                ("_api_key", "_token", "_secret", "_password")
            ):
                cleaned[key_str] = "***" if v not in (None, "") else v
            elif lowered in ("url", "endpoint", "base_url") and isinstance(v, str):
                cleaned[key_str] = sanitize_endpoint_url(v)
            else:
                cleaned[key_str] = sanitize_log_value(v)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [sanitize_log_value(item) for item in value]
    return sanitize_log_text(value)


def truncate_log_value(value, *, max_chars: int = MAX_TOOL_RESULT_CHARS) -> tuple[object, bool, int | None]:
    """先脱敏再按字符预算截断，超限时明确返回截断标记与原始字符数。"""
    sanitized = sanitize_log_value(value)
    if sanitized is None:
        return None, False, None
    if isinstance(sanitized, (dict, list)):
        try:
            serialized = json.dumps(sanitized, ensure_ascii=False, default=str)
        except Exception:
            serialized = sanitize_log_text(sanitized)
        total_len = len(serialized)
        if total_len <= max_chars:
            return sanitized, False, None
        return serialized[:max_chars] + "...[已截断]", True, total_len
    text = str(sanitized)
    total_len = len(text)
    if total_len <= max_chars:
        return text, False, None
    return text[:max_chars] + "...[已截断]", True, total_len


async def get_cli_version(cache_key: str, cmd: list[str] | tuple[str, ...]) -> str:
    """异步探测并缓存 CLI 版本号，失败或超时返回 unavailable，不阻塞主流程。"""
    import shutil
    import subprocess
    from pathlib import Path

    if cache_key in _CLI_VERSION_CACHE:
        return _CLI_VERSION_CACHE[cache_key]
    if not cmd or not (Path(str(cmd[0])).is_file() or shutil.which(str(cmd[0]))):
        _CLI_VERSION_CACHE[cache_key] = "unavailable"
        return "unavailable"
    if len(cmd) >= 2 and str(cmd[1]).endswith(".js") and not Path(str(cmd[1])).exists():
        _CLI_VERSION_CACHE[cache_key] = "unavailable"
        return "unavailable"

    def _run_probe() -> str:
        res = subprocess.run(
            list(cmd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=2.5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        text = (res.stdout or res.stderr or b"").decode("utf-8", errors="replace").strip()
        first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
        return sanitize_log_text(first_line)[:160] if first_line else "unavailable"

    try:
        version = await asyncio.to_thread(_run_probe)
    except Exception:
        version = "unavailable"
    _CLI_VERSION_CACHE[cache_key] = version
    return version


def current_log_id() -> str | None:
    entry = _active_call.get()
    return entry.get("log_id") if isinstance(entry, dict) else None


@contextmanager
def collect_turn_tools(bucket: list[dict]):
    """在主回复启动前暂存 MCP / 前置指令工具记录，待主调用产生 log_id 后统一挂载。"""
    token = _tool_collector.set(bucket)
    try:
        yield bucket
    finally:
        _tool_collector.reset(token)


def emit_turn_tool_record(record: dict, *, log_id: str | None = None) -> dict:
    """记录工具调用：优先写入指定/活跃模型调用，否则放入当前回合收集器。"""
    if not isinstance(record, dict):
        return record
    entry = _active_call.get()
    if log_id or isinstance(entry, dict):
        saved = record_tool_execution(record, log_id=log_id)
        if saved is not None:
            return saved
    bucket = _tool_collector.get()
    if isinstance(bucket, list):
        bucket.append(dict(record))
    return record


def build_generation_params(
    *,
    actual_sent: dict | None = None,
    unsupported: set[str] | tuple[str, ...] = (),
    unavailable: set[str] | tuple[str, ...] = (),
    field_aliases: dict[str, str] | None = None,
    notes: dict[str, str] | None = None,
) -> dict:
    """构造实际发送给模型的生成参数记录，严格区分已发送/未发送/不支持/无法获取。"""
    sent_clean = sanitize_log_value(dict(actual_sent or {}))
    unsupported_set = set(unsupported or ())
    unavailable_set = set(unavailable or ())
    aliases = dict(field_aliases or {})
    notes_map = dict(notes or {})
    fields: dict[str, dict] = {}
    used_wire_keys: set[str] = set()

    for std_key in STANDARD_GENERATION_PARAMS:
        wire_key = aliases.get(std_key, std_key)
        if std_key in unavailable_set:
            item = {"status": "unavailable", "value": None}
        elif std_key in unsupported_set:
            item = {"status": "unsupported", "value": None}
        elif wire_key in sent_clean and sent_clean[wire_key] is not None:
            item = {"status": "sent", "value": sent_clean[wire_key]}
            if wire_key != std_key:
                item["wire_key"] = wire_key
            used_wire_keys.add(wire_key)
        elif std_key in sent_clean and sent_clean[std_key] is not None:
            item = {"status": "sent", "value": sent_clean[std_key]}
            used_wire_keys.add(std_key)
        else:
            item = {"status": "not_sent", "value": None}
        if std_key in notes_map and notes_map[std_key]:
            item["note"] = str(notes_map[std_key])
        fields[std_key] = item

    for extra_key, extra_val in sent_clean.items():
        if extra_key in used_wire_keys or extra_key in fields:
            continue
        fields[extra_key] = {"status": "sent", "value": extra_val}

    return {"fields": fields, "actual_sent": sent_clean}


def record_generation_params(
    *,
    actual_sent: dict | None = None,
    unsupported: set[str] | tuple[str, ...] = (),
    unavailable: set[str] | tuple[str, ...] = (),
    field_aliases: dict[str, str] | None = None,
    notes: dict[str, str] | None = None,
    log_id: str | None = None,
) -> dict:
    params = build_generation_params(
        actual_sent=actual_sent,
        unsupported=unsupported,
        unavailable=unavailable,
        field_aliases=field_aliases,
        notes=notes,
    )
    entry = _active_call.get()
    if entry is not None and (log_id is None or entry.get("log_id") == log_id):
        entry["generation_params"] = params
    elif log_id:
        _patch_log_entry(log_id, lambda saved: {**saved, "generation_params": params})
    return params


def build_runtime_info(
    *,
    provider: str,
    model_key: str | None = None,
    model_id: str | None = None,
    endpoint: str | None = None,
    api_interface: str | None = None,
    model_version: str | None = None,
    response_model: str | None = None,
    system_fingerprint: str | None = None,
    response_id: str | None = None,
    environment: dict | None = None,
) -> dict:
    """构造模型运行环境与版本信息；服务端未提供版本号时明确记为 unknown。"""
    clean_version = str(model_version or "").strip()
    if not clean_version or clean_version.lower() in ("unknown", "unavailable", "none"):
        version_value = "unknown"
        version_status = "unknown"
    else:
        version_value = sanitize_log_text(clean_version)
        version_status = "available"

    env_payload = {
        "os": platform.system(),
        "python": platform.python_version(),
        **(sanitize_log_value(environment or {})),
    }
    return {
        "provider": str(provider or "unavailable"),
        "model_key": str(model_key) if model_key else "unavailable",
        "model_id": str(model_id) if model_id else "unavailable",
        "model_version": version_value,
        "model_version_status": version_status,
        "response_model": sanitize_log_text(response_model) if response_model else None,
        "system_fingerprint": sanitize_log_text(system_fingerprint) if system_fingerprint else None,
        "response_id": sanitize_log_text(response_id) if response_id else None,
        "endpoint": sanitize_endpoint_url(endpoint) if endpoint else "unavailable",
        "api_interface": str(api_interface or "unavailable"),
        "environment": env_payload,
    }


def record_runtime_info(
    *,
    provider: str,
    model_key: str | None = None,
    model_id: str | None = None,
    endpoint: str | None = None,
    api_interface: str | None = None,
    model_version: str | None = None,
    response_model: str | None = None,
    system_fingerprint: str | None = None,
    response_id: str | None = None,
    environment: dict | None = None,
    log_id: str | None = None,
) -> dict:
    entry = _active_call.get()
    if model_key is None and entry is not None and entry.get("model_key"):
        model_key = entry.get("model_key")
    info = build_runtime_info(
        provider=provider,
        model_key=model_key,
        model_id=model_id,
        endpoint=endpoint,
        api_interface=api_interface,
        model_version=model_version,
        response_model=response_model,
        system_fingerprint=system_fingerprint,
        response_id=response_id,
        environment=environment,
    )
    if entry is not None and (log_id is None or entry.get("log_id") == log_id):
        entry["runtime_info"] = info
    elif log_id:
        _patch_log_entry(log_id, lambda saved: {**saved, "runtime_info": info})
    return info


def update_runtime_info(updates: dict, *, log_id: str | None = None) -> None:
    if not updates:
        return
    clean_updates = sanitize_log_value(updates)

    def _merge(info: dict) -> dict:
        merged = dict(info or {})
        env_updates = clean_updates.get("environment")
        if isinstance(env_updates, dict):
            merged["environment"] = {**(merged.get("environment") or {}), **env_updates}
        for key, value in clean_updates.items():
            if key == "environment":
                continue
            if value is not None and value != "":
                merged[key] = value
        mv = str(merged.get("model_version") or "").strip()
        if mv and mv.lower() not in ("unknown", "unavailable", "none"):
            merged["model_version_status"] = "available"
        else:
            merged["model_version"] = "unknown"
            merged["model_version_status"] = "unknown"
        return merged

    entry = _active_call.get()
    if entry is not None and (log_id is None or entry.get("log_id") == log_id):
        entry["runtime_info"] = _merge(entry.get("runtime_info") or {})
    elif log_id:
        _patch_log_entry(log_id, lambda saved: {**saved, "runtime_info": _merge(saved.get("runtime_info") or {})})


def build_tool_execution(
    *,
    call_id: str | None = None,
    mechanism: str,
    tool_name: str,
    raw_command: object = "",
    parsed_action: str = "",
    arguments: object = None,
    result: object = None,
    status: str = "success",
    error: str | None = None,
    started_at: float | None = None,
    finished_at: float | None = None,
    duration_ms: float | None = None,
    sequence: int | None = None,
    log_id: str | None = None,
    msg_id: str | None = None,
    turn_id: str | None = None,
    round_index: int | None = None,
    extra: dict | None = None,
) -> dict:
    """构造单条工具执行记录，区分原始指令、解析参数与执行结果，并执行脱敏与截断。"""
    now = time.time()
    start_ts = float(started_at if started_at is not None else now)
    end_ts = float(finished_at if finished_at is not None else start_ts)
    if duration_ms is None:
        duration_ms = round(max(0.0, (end_ts - start_ts) * 1000.0), 2)
    else:
        duration_ms = round(max(0.0, float(duration_ms)), 2)

    raw_val, raw_truncated, raw_orig = truncate_log_value(raw_command, max_chars=MAX_RAW_COMMAND_CHARS)
    args_val, args_truncated, args_orig = truncate_log_value(arguments, max_chars=MAX_TOOL_ARGS_CHARS)
    res_val, res_truncated, res_orig = truncate_log_value(result, max_chars=MAX_TOOL_RESULT_CHARS)
    err_val, err_truncated, _ = truncate_log_value(error, max_chars=MAX_ERROR_CHARS) if error else (None, False, None)

    record = {
        "call_id": str(call_id or f"tc_{uuid.uuid4().hex[:12]}"),
        "sequence": int(sequence) if sequence is not None else None,
        "mechanism": str(mechanism or "unknown"),
        "tool_name": sanitize_log_text(tool_name or "unknown"),
        "raw_command": raw_val if raw_val is not None else "",
        "raw_truncated": raw_truncated,
        "parsed_action": sanitize_log_text(parsed_action or tool_name or "unknown"),
        "arguments": args_val,
        "arguments_truncated": args_truncated,
        "arguments_original_chars": args_orig,
        "result": res_val,
        "result_truncated": res_truncated,
        "result_original_chars": res_orig,
        "status": str(status or "success"),
        "error": err_val,
        "error_truncated": err_truncated,
        "started_at": start_ts,
        "finished_at": end_ts,
        "duration_ms": duration_ms,
        "log_id": log_id,
        "msg_id": msg_id,
        "turn_id": turn_id,
        "round_index": round_index,
    }
    if raw_truncated and raw_orig is not None:
        record["raw_original_chars"] = raw_orig
    if extra:
        record["extra"] = sanitize_log_value(extra)
    return record


def _merge_tool_records(existing: list[dict], incoming: list[dict]) -> list[dict]:
    merged = [dict(item) for item in (existing or []) if isinstance(item, dict)]
    by_id = {item.get("call_id"): idx for idx, item in enumerate(merged) if item.get("call_id")}
    for raw_item in incoming or []:
        if not isinstance(raw_item, dict):
            continue
        item = dict(raw_item)
        cid = item.get("call_id")
        if cid and cid in by_id:
            idx = by_id[cid]
            seq = merged[idx].get("sequence")
            merged[idx] = {**merged[idx], **item}
            if merged[idx].get("sequence") is None:
                merged[idx]["sequence"] = seq
        else:
            if item.get("sequence") is None:
                item["sequence"] = len(merged) + 1
            if cid:
                by_id[cid] = len(merged)
            merged.append(item)
    for idx, item in enumerate(merged, 1):
        if item.get("sequence") is None:
            item["sequence"] = idx
    return merged


def _patch_log_entry(log_id: str, updater) -> dict | None:
    if not log_id:
        return None
    with _connect() as db:
        row = db.execute("SELECT payload FROM logs WHERE id = ?", (log_id,)).fetchone()
        if not row:
            return None
        saved = json.loads(row[0])
        updated = updater(saved)
        if not isinstance(updated, dict):
            return None
        room = updated.get("room_id") or None
        db.execute(
            "UPDATE logs SET payload = ?, room = ? WHERE id = ?",
            (json.dumps(updated, ensure_ascii=False, default=str), room, log_id),
        )
        return updated


def record_tool_execution(record: dict, *, log_id: str | None = None) -> dict | None:
    """向当前活跃调用或指定 log_id 记录一条工具执行明细。"""
    if not isinstance(record, dict):
        return None
    entry = _active_call.get()
    target_log_id = log_id or (entry.get("log_id") if isinstance(entry, dict) else None)
    enriched = dict(record)
    if target_log_id and not enriched.get("log_id"):
        enriched["log_id"] = target_log_id
    if isinstance(entry, dict) and (log_id is None or entry.get("log_id") == target_log_id):
        if not enriched.get("turn_id") and entry.get("turn_id"):
            enriched["turn_id"] = entry["turn_id"]
        if not enriched.get("msg_id") and entry.get("msg_id"):
            enriched["msg_id"] = entry["msg_id"]
        entry["tool_executions"] = _merge_tool_records(entry.get("tool_executions") or [], [enriched])
        return entry["tool_executions"][-1]
    if target_log_id:
        updated = _patch_log_entry(
            target_log_id,
            lambda saved: {
                **saved,
                "tool_executions": _merge_tool_records(saved.get("tool_executions") or [], [enriched]),
            },
        )
        if updated:
            return (updated.get("tool_executions") or [enriched])[-1]
    return enriched


async def append_tool_executions(
    log_id: str | None,
    records: list[dict],
    *,
    msg_id: str | None = None,
    turn_id: str | None = None,
    publish: bool = True,
) -> dict | None:
    """批量将工具执行记录关联到指定模型请求，并按需广播最新日志。"""
    if not log_id or not records:
        return None
    prepared = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        item = dict(rec)
        item["log_id"] = log_id
        if msg_id and not item.get("msg_id"):
            item["msg_id"] = msg_id
        if turn_id and not item.get("turn_id"):
            item["turn_id"] = turn_id
        prepared.append(item)
    if not prepared:
        return None

    entry = _active_call.get()
    if isinstance(entry, dict) and entry.get("log_id") == log_id:
        entry["tool_executions"] = _merge_tool_records(entry.get("tool_executions") or [], prepared)
        if publish:
            await _publish(entry)
        return entry

    updated = _patch_log_entry(
        log_id,
        lambda saved: {
            **saved,
            **({"msg_id": msg_id} if msg_id and not saved.get("msg_id") else {}),
            **({"turn_id": turn_id} if turn_id and not saved.get("turn_id") else {}),
            "tool_executions": _merge_tool_records(saved.get("tool_executions") or [], prepared),
        },
    )
    if updated and publish:
        try:
            await _broadcast(updated)
        except Exception:
            log.exception("Unable to broadcast updated tool executions")
    return updated


async def update_tool_execution(
    log_id: str | None,
    call_id: str,
    *,
    result: object = None,
    status: str | None = None,
    error: str | None = None,
    started_at: float | None = None,
    finished_at: float | None = None,
    duration_ms: float | None = None,
    extra: dict | None = None,
    publish: bool = True,
) -> dict | None:
    """在异步后台工具完成后，按 call_id 原地回填结果、状态与耗时。"""
    if not log_id or not call_id:
        return None

    def _apply(saved: dict) -> dict:
        items = copy.deepcopy(saved.get("tool_executions") or [])
        target_idx = next((i for i, it in enumerate(items) if it.get("call_id") == call_id), None)
        if target_idx is None:
            return saved
        item = items[target_idx]
        now = time.time()
        end_ts = float(finished_at if finished_at is not None else now)
        start_ts = float(started_at if started_at is not None else item.get("started_at") or end_ts)
        if duration_ms is not None:
            item["duration_ms"] = round(max(0.0, float(duration_ms)), 2)
        else:
            item["duration_ms"] = round(max(0.0, (end_ts - start_ts) * 1000.0), 2)
        item["started_at"] = start_ts
        item["finished_at"] = end_ts
        if status is not None:
            item["status"] = str(status)
        if result is not None:
            res_val, res_truncated, res_orig = truncate_log_value(result, max_chars=MAX_TOOL_RESULT_CHARS)
            item["result"] = res_val
            item["result_truncated"] = res_truncated
            item["result_original_chars"] = res_orig
        if error is not None:
            err_val, err_truncated, _ = truncate_log_value(error, max_chars=MAX_ERROR_CHARS) if error else (None, False, None)
            item["error"] = err_val
            item["error_truncated"] = err_truncated
        if extra:
            item["extra"] = {**(item.get("extra") or {}), **sanitize_log_value(extra)}
        items[target_idx] = item
        return {**saved, "tool_executions": items}

    entry = _active_call.get()
    if isinstance(entry, dict) and entry.get("log_id") == log_id:
        updated = _apply(entry)
        entry["tool_executions"] = updated["tool_executions"]
        if publish:
            await _publish(entry)
        return entry

    updated = _patch_log_entry(log_id, _apply)
    if updated and publish:
        try:
            await _broadcast(updated)
        except Exception:
            log.exception("Unable to broadcast tool execution update")
    return updated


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
def log_category_context(category: str | None):
    """显式绑定当前协程树的系统日志分类（chat/sentinel/memory/proactive/other）。"""
    normalized = str(category or "").strip().lower()
    value = normalized if normalized in LOG_CATEGORIES else None
    token = _active_category.set(value)
    try:
        yield
    finally:
        _active_category.reset(token)


def classify_log_category(
    entry: dict,
    *,
    stack_sources: list[str] | tuple[str, ...] | None = None,
    ignore_existing: bool = False,
) -> str:
    """根据显式分类、调用栈与字段特征把系统日志归入统一分类。"""
    if not ignore_existing:
        explicit = str(entry.get("category") or "").strip().lower()
        if explicit in LOG_CATEGORIES:
            return explicit

    if entry.get("log_kind") == "ambient_voice":
        return "sentinel"

    source = str(entry.get("source") or "")
    candidates = [s for s in (stack_sources or ()) if s] or ([source] if source else [])

    # 环境语音 / 后置 / 做饭哨兵优先于通用聊天室模块前缀判定
    if any(
        c.startswith(("post_sentinel.", "kitchen_sentinel."))
        or c == "routes.chatroom._judge_ambient_voice"
        or "_judge_ambient_voice" in c
        for c in candidates
    ):
        return "sentinel"

    if any(
        c.startswith((
            "life_diary.",
            "memory_compression.",
            "river_digest.",
            "persona_evolution.",
            "profile_initialize.",
        ))
        or (
            c.startswith("memory.")
            and not c.startswith(("memory._call_sentinel_text", "memory._call_sentinel_vision"))
        )
        for c in candidates
    ):
        return "memory"

    if any(
        c == "kitchen_chat.generate_plan"
        or c.startswith((
            "routes.kitchen.",
            "routes.moments.",
            "english_corner.",
            "gift.",
            "image_gen.",
            "song_gen.",
            "routes.book.",
            "routes.date_theater.",
            "routes.theater.",
            "theater_studio.",
            "routes.doudizhu.",
            "routes.ghost_forest.",
            "routes.seeky.",
            "routes.playground.",
            "qq_social.",
            "fund.",
        ))
        for c in candidates
    ):
        return "other"

    if any(c.startswith(("schedule.", "camera.", "location.", "autonomy.")) for c in candidates):
        return "proactive"

    if any(
        c.startswith(("routes.chat.", "routes.chatroom.", "chatroom.stream_connor_cli", "mcp_chat."))
        for c in candidates
    ):
        return "chat"

    if any(c.startswith("chatroom.") for c in candidates):
        return "memory"

    provider = str(entry.get("provider") or "").strip().lower()
    if provider in _SENTINEL_PROVIDERS or any(
        c.startswith(("memory._call_sentinel_text", "memory._call_sentinel_vision"))
        or "sentinel" in c.lower()
        for c in candidates
    ):
        return "sentinel"

    if source.startswith("kitchen_chat."):
        if (
            entry.get("type") == "debug"
            or entry.get("actor")
            or entry.get("msg_id")
            or entry.get("turn_id")
            or entry.get("room_id")
        ):
            return "chat"
        return "other"

    if not source and entry.get("type") == "debug":
        return "chat"

    return "other"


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
        entries = []
        for row in rows:
            item = json.loads(row[0])
            if item.get("category") not in LOG_CATEGORIES:
                item["category"] = classify_log_category(item)
            entries.append(item)
        return entries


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
            result = {**details, "log_id": log_id}
            if result.get("category") not in LOG_CATEGORIES:
                result["category"] = classify_log_category(result)
            return result
        saved = json.loads(row[0])
        entry = {**saved, **details, "log_id": log_id}
        if "usage" in saved:
            entry["usage"] = saved["usage"]
        if "model" in saved:
            if data.get("model") and not entry.get("model_key"):
                entry["model_key"] = data.get("model")
            entry["model"] = saved["model"]
        if saved.get("generation_params") is not None:
            entry["generation_params"] = saved["generation_params"]
        if saved.get("runtime_info") is not None:
            entry["runtime_info"] = saved["runtime_info"]
        entry["tool_executions"] = _merge_tool_records(
            saved.get("tool_executions") or [],
            details.get("tool_executions") or [],
        )
        if entry.get("category") not in LOG_CATEGORIES or (
            str(entry.get("source") or "").startswith("kitchen_chat.")
            and entry.get("category") == "other"
            and (entry.get("type") == "debug" or entry.get("actor") or entry.get("msg_id") or entry.get("turn_id"))
        ):
            entry["category"] = classify_log_category(entry, ignore_existing=True)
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


def _collect_caller_frames(limit: int = 12) -> list[str]:
    frames: list[str] = []
    frame = inspect.currentframe()
    try:
        while frame:
            module = frame.f_globals.get("__name__", "")
            if module not in (__name__, "ai_providers") and (
                frame.f_code.co_filename.replace("\\", "/").startswith(str(BASE_DIR).replace("\\", "/"))
                or module.startswith("routes.")
                or module in ("camera", "schedule", "memory", "chatroom", "autonomy", "post_sentinel")
            ):
                frames.append(f"{module}.{frame.f_code.co_name}")
                if len(frames) >= limit:
                    break
            frame = frame.f_back
    finally:
        del frame
    return frames


def _resolve_entry_category(
    entry: dict,
    *,
    stack_sources: list[str] | tuple[str, ...] | None = None,
    meta: dict | None = None,
) -> str:
    if isinstance(meta, dict):
        meta_cat = str(meta.get("_log_category") or "").strip().lower()
        if meta_cat in LOG_CATEGORIES:
            return meta_cat
    ctx_cat = _active_category.get()
    if ctx_cat is not _UNSET and ctx_cat in LOG_CATEGORIES:
        return ctx_cat
    return classify_log_category(entry, stack_sources=stack_sources, ignore_existing=True)


def _new_entry_with_frames(arguments, provider):
    cfg = arguments.get("cfg") or arguments.get("scfg") or arguments.get("model_cfg") or {}
    model = arguments.get("model") or cfg.get("model") or provider
    messages = arguments.get("messages")
    if messages is None:
        messages = [{"role": "user", "content": arguments.get("prompt") or arguments.get("text") or ""}]
    frames = _collect_caller_frames()
    source = frames[0] if frames else provider
    entry = {
        "log_id": uuid.uuid4().hex, "started_at": time.time(),
        "model": model, "model_key": None, "provider": provider, "source": source,
        "status": "running", "has_error": False,
        "prompt_messages": _prompt_messages(messages),
        "prompt_count": len(messages), "usage": None,
        "tool_executions": [], "generation_params": None, "runtime_info": None,
    }
    entry["category"] = _resolve_entry_category(entry, stack_sources=frames)
    return entry, frames


def _new_entry(arguments, provider):
    entry, _ = _new_entry_with_frames(arguments, provider)
    return entry


def logged_ai_call(provider, *, model=None):
    """Instrument provider boundaries, including callers that omit usage meta."""
    def decorate(func):
        signature = inspect.signature(func)

        def prepare(args, kwargs):
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            entry, stack_sources = _new_entry_with_frames(bound.arguments, provider)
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
                if meta.get("_model_key"):
                    entry["model_key"] = str(meta["_model_key"])
                for link_key, meta_key in (
                    ("turn_id", "_turn_id"),
                    ("parent_log_id", "_parent_log_id"),
                    ("round_index", "_round_index"),
                    ("msg_id", "_msg_id"),
                ):
                    if meta.get(meta_key) is not None:
                        entry[link_key] = meta[meta_key]
                if meta.get("_room_log"):
                    meta["_call_number"] = meta.get("_call_number",0) + 1
                    entry.update(meta["_room_log"], call_number=meta["_call_number"])
            entry["category"] = _resolve_entry_category(entry, stack_sources=stack_sources, meta=meta)
            return bound, entry, meta

        async def finish(entry, meta, status, error=""):
            if error:
                clean_err, err_truncated, _ = truncate_log_value(error, max_chars=MAX_ERROR_CHARS)
            else:
                clean_err, err_truncated = None, False
            entry.update(status=status, has_error=status in ("error", "cancelled"),
                         error_text=clean_err, finished_at=time.time())
            if err_truncated:
                entry["error_truncated"] = True
            entry["duration_seconds"] = round(entry["finished_at"] - entry["started_at"], 3)
            if meta is not None:
                entry["usage"] = {k: v for k, v in meta.items() if not k.startswith("_") and k not in ("system_log_id", "reasoning_content")} or None
                for link_key, meta_key in (("turn_id", "_turn_id"), ("msg_id", "_msg_id")):
                    if not entry.get(link_key) and meta.get(meta_key) is not None:
                        entry[link_key] = meta[meta_key]
            if entry.get("runtime_info") is None:
                env_extra = (meta.get("_model_cfg_meta") if isinstance(meta, dict) else None) or None
                entry["runtime_info"] = build_runtime_info(
                    provider=str(entry.get("provider") or provider),
                    model_key=entry.get("model_key"),
                    model_id=str(entry.get("model") or provider),
                    api_interface="unavailable",
                    environment=env_extra,
                )
            elif isinstance(meta, dict) and isinstance(meta.get("_model_cfg_meta"), dict):
                entry["runtime_info"]["environment"] = {
                    **sanitize_log_value(meta["_model_cfg_meta"]),
                    **(entry["runtime_info"].get("environment") or {}),
                }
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
