"""系统模型运行日志长期归档：持久化 Outbox、崩溃恢复、幂等迁移、精准脱敏、检索导出与确认清理。"""

from __future__ import annotations

import copy
import datetime as _dt
import json
import logging
import math
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.parse
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from fastapi import Depends, HTTPException
from fastapi.responses import StreamingResponse

from config import DB_PATH, _is_test_process
from local_http import require_local_request

log = logging.getLogger(__name__)

_DEFAULT_LOG_DB_PATH = DB_PATH.with_name("system_logs.db")
_DEFAULT_ARCHIVE_DB_PATH = DB_PATH.with_name("system_logs_archive.db")

LOG_ARCHIVE_DB_PATH = _DEFAULT_ARCHIVE_DB_PATH
ARCHIVE_CLEAR_CONFIRM_PHRASE = "CLEAR_ARCHIVE"

# 保护 log_archive 与 log_archive_outbox 消费之间的串行一致性（不影响实时 save_log 写 cache + outbox）
_ARCHIVE_WRITE_LOCK = threading.RLock()
_WORKER_LOCK = threading.Lock()
_OUTBOX_WAKE = threading.Event()
_WORKER_STOP = threading.Event()
_WORKER_THREAD: threading.Thread | None = None
_PENDING_TARGETS: set[tuple[str, str]] = set()

# ── 脱敏规则与白名单 ────────────────────────────────────────

_SENSITIVE_KEYS = frozenset({
    "api_key", "apikey", "authorization", "access_token", "refresh_token",
    "secret", "client_secret", "password", "passwd", "private_key",
    "token", "x-api-key", "x_api_key", "credentials", "amap_key",
    "bot_token", "auth_token", "gateway_token", "bridge_token",
    "mcp_token", "session_token", "csrf_token", "oauth_token",
})

# 模型推理或分页参数中合法包含 _token 后缀的非敏感键，避免误脱敏正常字段
_SAFE_TOKEN_KEYS = frozenset({
    "stop_token", "next_page_token", "page_token", "continuation_token",
    "bos_token", "eos_token", "pad_token", "unk_token",
})

_SENSITIVE_QUERY_KEYS = frozenset({
    "key", "api_key", "apikey", "token", "access_token", "refresh_token",
    "auth", "authorization", "secret", "password", "signature", "sig",
})

_URL_QUERY_SECRET_RE = re.compile(
    r"([?&](?:key|api_key|apikey|token|access_token|refresh_token|auth|authorization|secret|password|signature|sig)=)([^&\s\"'<>]+)",
    re.I,
)
_AUTH_HEADER_BEARER_RE = re.compile(
    r"(authorization\s*[:=]\s*[\"']?\s*Bearer\s+)([A-Za-z0-9._~+/=-]{6,})",
    re.I,
)
# 注意：严格区分大小写 Bearer，并要求凭证形态（含数字/符号/大小写混合或长度>=12），
# 避免误伤自然语言句子（如 "the bearer yesterday told me"）
_STRICT_BEARER_RE = re.compile(
    r"\b(Bearer\s+)([A-Za-z0-9._~+/=-]*(?:[0-9._~+/=-]|[A-Z])[A-Za-z0-9._~+/=-]{4,}|[A-Za-z0-9._~+/=-]{12,})"
)
_KEY_PREFIX_RE = re.compile(
    r"\b(sk-[A-Za-z0-9_-]{8,}|AIza[A-Za-z0-9_-]{10,}|ya29\.[A-Za-z0-9._-]{10,}|gh[pousr]_[A-Za-z0-9_]{10,}|xox[baprs]-[A-Za-z0-9-]{10,})\b"
)
_KV_SECRET_RE = re.compile(
    r"(?i)\b(api_?key|access_token|refresh_token|client_secret|private_key|amap_key|bot_token|auth_token|gateway_token|bridge_token|secret_key)\b(\s*[:=]\s*[\"']?)([A-Za-z0-9._~+/=-]{6,})"
)
_CN_MOBILE_RE = re.compile(r"(?<![0-9A-Za-z_.])(1[3-9]\d)\d{4}(\d{4})(?![0-9A-Za-z_])")
_CN_ID_CARD_RE = re.compile(
    r"(?<![0-9A-Za-z_])([1-9]\d{5})(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}([0-9Xx])(?![0-9A-Za-z_])"
)
_LOCAL_HOME_PATH_RE = re.compile(
    r"([A-Za-z]:[/\\]Users[/\\]|(?<![:/A-Za-z0-9_])/(?:Users|home)/)([^/\\\s\"'`<>|]+)"
)


def sanitize_text_with_meta(value: object) -> tuple[str, list[str]]:
    """脱敏文本中的 URL 查询密钥、Bearer Token、API Key 前缀、key=value 凭证与常见个人隐私字段，返回触发规则名。"""
    text = str(value if value is not None else "")
    if not text:
        return "", []
    rules: list[str] = []

    def _sub_url(match: re.Match[str]) -> str:
        if match.group(2) == "***":
            return match.group(0)
        rules.append("url_query_secret")
        return f"{match.group(1)}***"

    def _sub_bearer(match: re.Match[str]) -> str:
        if match.group(2) == "***":
            return match.group(0)
        rules.append("bearer_token")
        return f"{match.group(1)}***"

    def _sub_key_prefix(match: re.Match[str]) -> str:
        rules.append("api_key_prefix")
        return "***"

    def _sub_kv(match: re.Match[str]) -> str:
        if match.group(3) == "***":
            return match.group(0)
        rules.append("key_value_secret")
        return f"{match.group(1)}{match.group(2)}***"

    def _sub_mobile(match: re.Match[str]) -> str:
        rules.append("cn_mobile")
        return f"{match.group(1)}****{match.group(2)}"

    def _sub_id_card(match: re.Match[str]) -> str:
        rules.append("cn_id_card")
        return f"{match.group(1)}**********{match.group(2)}"

    def _sub_home_path(match: re.Match[str]) -> str:
        if match.group(2) == "[REDACTED]":
            return match.group(0)
        rules.append("local_user_path")
        return f"{match.group(1)}[REDACTED]"

    text = _URL_QUERY_SECRET_RE.sub(_sub_url, text)
    text = _AUTH_HEADER_BEARER_RE.sub(_sub_bearer, text)
    text = _STRICT_BEARER_RE.sub(_sub_bearer, text)
    text = _KEY_PREFIX_RE.sub(_sub_key_prefix, text)
    text = _KV_SECRET_RE.sub(_sub_kv, text)
    text = _CN_MOBILE_RE.sub(_sub_mobile, text)
    text = _CN_ID_CARD_RE.sub(_sub_id_card, text)
    text = _LOCAL_HOME_PATH_RE.sub(_sub_home_path, text)
    return text, rules


def sanitize_endpoint_url_with_meta(url: object) -> tuple[str, list[str]]:
    """脱敏接口 URL 中的用户凭证与查询密钥，返回清洗后 URL 与触发规则名。"""
    raw = str(url or "").strip()
    if not raw:
        return "unavailable", []
    rules: list[str] = []
    try:
        parsed = urllib.parse.urlsplit(raw)
        if parsed.scheme and parsed.netloc:
            netloc = parsed.netloc
            if "@" in netloc:
                userinfo, host = netloc.split("@", 1)
                if userinfo != "***":
                    rules.append("url_userinfo")
                netloc = "***@" + host
            if parsed.query:
                pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
                redacted = []
                for k, v in pairs:
                    if k.lower() in _SENSITIVE_QUERY_KEYS:
                        if v and v != "***":
                            rules.append("url_query_secret")
                        redacted.append((k, "***" if v else ""))
                    else:
                        cleaned_v, v_rules = sanitize_text_with_meta(v)
                        rules.extend(v_rules)
                        redacted.append((k, cleaned_v))
                query = urllib.parse.urlencode(redacted)
            else:
                query = ""
            return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, query, "")), rules
    except Exception:
        pass
    return sanitize_text_with_meta(raw)


def sanitize_value_with_meta(value, *, path: str = "") -> tuple[object, list[tuple[str, str]]]:
    """递归清洗字典、列表与字符串中的敏感凭证字段，并记录 (rule, field_path) 脱敏事件。"""
    if value is None or isinstance(value, (bool, int, float)):
        return value, []
    if isinstance(value, str):
        cleaned, rules = sanitize_text_with_meta(value)
        return cleaned, [(r, path or "text") for r in rules]
    if isinstance(value, dict):
        cleaned: dict = {}
        events: list[tuple[str, str]] = []
        for k, v in value.items():
            key_str = str(k)
            if key_str in ("redacted", "redaction_info", "_redactions"):
                cleaned[key_str] = copy.deepcopy(v)
                continue
            field_path = f"{path}.{key_str}" if path else key_str
            lowered = key_str.strip().lower().replace("-", "_")
            is_sensitive_key = (
                lowered not in _SAFE_TOKEN_KEYS
                and (
                    lowered in _SENSITIVE_KEYS
                    or lowered.endswith(("_api_key", "_token", "_secret", "_password"))
                )
            )
            if is_sensitive_key:
                if v not in (None, "", "***"):
                    cleaned[key_str] = "***"
                    events.append(("sensitive_field", field_path))
                else:
                    cleaned[key_str] = v
            elif lowered in ("url", "endpoint", "base_url") and isinstance(v, str):
                cleaned_url, url_rules = sanitize_endpoint_url_with_meta(v)
                cleaned[key_str] = cleaned_url
                events.extend((r, field_path) for r in url_rules)
            else:
                cleaned_v, sub_events = sanitize_value_with_meta(v, path=field_path)
                cleaned[key_str] = cleaned_v
                events.extend(sub_events)
        return cleaned, events
    if isinstance(value, (list, tuple)):
        out_list = []
        events: list[tuple[str, str]] = []
        for idx, item in enumerate(value):
            item_path = f"{path}[{idx}]" if path else f"[{idx}]"
            cleaned_item, item_events = sanitize_value_with_meta(item, path=item_path)
            out_list.append(cleaned_item)
            events.extend(item_events)
        return out_list, events
    cleaned, rules = sanitize_text_with_meta(value)
    return cleaned, [(r, path or "value") for r in rules]


def _normalize_field_bucket(field_path: str) -> str:
    """把深层路径聚合为清晰可读字段标签，避免脱敏摘要爆炸。"""
    clean = re.sub(r"\[\d+\]", "[]", field_path or "").strip(".")
    if not clean:
        return "payload"
    parts = clean.split(".")
    if len(parts) <= 2:
        return clean
    return ".".join(parts[:2])


def merge_redaction_events(entry: dict, events: list[tuple[str, str]]) -> None:
    """将脱敏事件幂等合并到 entry['redacted'] 与 entry['redaction_info']。"""
    if not isinstance(entry, dict) or not events:
        return
    existing = entry.get("redaction_info") if isinstance(entry.get("redaction_info"), dict) else {}
    rules = set(existing.get("rules") or [])
    fields = set(existing.get("fields") or [])
    prev_count = int(existing.get("count") or 0)
    added = 0
    for rule, field_path in events:
        if not rule:
            continue
        rules.add(str(rule))
        fields.add(_normalize_field_bucket(str(field_path)))
        added += 1
    if added or existing:
        entry["redacted"] = True
        entry["redaction_info"] = {
            "count": prev_count + added,
            "rules": sorted(rules),
            "fields": sorted(fields),
        }


def sanitize_entry_for_storage(entry: dict) -> dict:
    """在写库和归档前对日志条目执行最后一道脱敏扫描，并落盘脱敏标记。"""
    if not isinstance(entry, dict):
        return entry
    buffered = entry.pop("_redactions", None)
    if isinstance(buffered, list) and buffered:
        merge_redaction_events(entry, buffered)

    cleaned, events = sanitize_value_with_meta(entry, path="")
    if isinstance(cleaned, dict):
        entry.clear()
        entry.update(cleaned)
    if events:
        merge_redaction_events(entry, events)
    return entry


# ── 数据库路径解析与建表 ────────────────────────────────────

def resolve_log_db_path(log_db_path: Path | str | None = None) -> Path:
    if log_db_path is not None:
        return Path(log_db_path)
    sl = sys.modules.get("system_logs")
    if sl is not None:
        return Path(getattr(sl, "LOG_DB_PATH", _DEFAULT_LOG_DB_PATH))
    return _DEFAULT_LOG_DB_PATH


def resolve_archive_db_path(
    archive_db_path: Path | str | None = None,
    *,
    log_db_path: Path | str | None = None,
) -> Path:
    if archive_db_path is not None:
        return Path(archive_db_path)
    sl = sys.modules.get("system_logs")
    resolved_log = resolve_log_db_path(log_db_path)
    if sl is not None:
        arc_attr = getattr(sl, "LOG_ARCHIVE_DB_PATH", None)
        default_arc = getattr(sl, "_DEFAULT_LOG_ARCHIVE_DB_PATH", _DEFAULT_ARCHIVE_DB_PATH)
        default_log = getattr(sl, "_DEFAULT_LOG_DB_PATH", _DEFAULT_LOG_DB_PATH)
        if arc_attr is not None and Path(arc_attr) != Path(default_arc):
            return Path(arc_attr)
        if resolved_log != Path(default_log):
            return resolved_log.with_name("system_logs_archive.db")
    elif resolved_log != _DEFAULT_LOG_DB_PATH:
        return resolved_log.with_name("system_logs_archive.db")
    if Path(LOG_ARCHIVE_DB_PATH) != Path(_DEFAULT_ARCHIVE_DB_PATH):
        return Path(LOG_ARCHIVE_DB_PATH)
    return _DEFAULT_ARCHIVE_DB_PATH


def ensure_outbox_table(db: sqlite3.Connection) -> None:
    """在 system_logs.db 中创建持久化 Outbox 表。"""
    db.execute(
        "CREATE TABLE IF NOT EXISTS log_archive_outbox ("
        "task_id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "log_id TEXT NOT NULL, "
        "op TEXT NOT NULL DEFAULT 'upsert', "
        "payload TEXT NOT NULL, "
        "created_at REAL NOT NULL, "
        "attempts INTEGER NOT NULL DEFAULT 0, "
        "last_error TEXT)"
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_outbox_log_id ON log_archive_outbox(log_id, task_id)")


def ensure_archive_schema(db: sqlite3.Connection) -> None:
    """在 system_logs_archive.db 中幂等建表与建索引。"""
    db.execute(
        "CREATE TABLE IF NOT EXISTS log_archive ("
        "id TEXT PRIMARY KEY, "
        "started_at REAL NOT NULL, "
        "finished_at REAL, "
        "duration_seconds REAL, "
        "scope TEXT NOT NULL, "
        "room_id TEXT, "
        "conv_id TEXT, "
        "provider TEXT NOT NULL DEFAULT 'unknown', "
        "model TEXT NOT NULL DEFAULT 'unknown', "
        "model_key TEXT NOT NULL DEFAULT 'unknown', "
        "source TEXT NOT NULL DEFAULT 'unknown', "
        "category TEXT NOT NULL DEFAULT 'unknown', "
        "status TEXT NOT NULL DEFAULT 'unknown', "
        "has_error INTEGER NOT NULL DEFAULT 0, "
        "msg_id TEXT, "
        "turn_id TEXT, "
        "redacted INTEGER NOT NULL DEFAULT 0, "
        "migrated_from_cache INTEGER NOT NULL DEFAULT 0, "
        "payload TEXT NOT NULL, "
        "archived_at REAL NOT NULL, "
        "updated_at REAL NOT NULL)"
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_archive_started ON log_archive(started_at DESC, id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_archive_scope_started ON log_archive(scope, started_at DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_archive_room_started ON log_archive(room_id, started_at DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_archive_conv_started ON log_archive(conv_id, started_at DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_archive_provider_started ON log_archive(provider, started_at DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_archive_model_started ON log_archive(model, started_at DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_archive_model_key_started ON log_archive(model_key, started_at DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_archive_status_started ON log_archive(status, started_at DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_archive_category_started ON log_archive(category, started_at DESC)")

    db.execute(
        "CREATE TABLE IF NOT EXISTS log_archive_tools ("
        "log_id TEXT NOT NULL, "
        "seq INTEGER NOT NULL, "
        "tool_name TEXT NOT NULL DEFAULT 'unknown', "
        "mechanism TEXT NOT NULL DEFAULT 'unknown', "
        "status TEXT NOT NULL DEFAULT 'unknown', "
        "PRIMARY KEY (log_id, seq))"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_archive_tools_name_status "
        "ON log_archive_tools(tool_name, status, log_id)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_archive_tools_status "
        "ON log_archive_tools(status, log_id)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS archive_meta ("
        "key TEXT PRIMARY KEY, "
        "value TEXT NOT NULL)"
    )


@contextmanager
def connect_archive(
    archive_db_path: Path | str | None = None,
    *,
    log_db_path: Path | str | None = None,
):
    path = resolve_archive_db_path(archive_db_path, log_db_path=log_db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    try:
        with db:
            ensure_archive_schema(db)
            yield db
    finally:
        db.close()


@contextmanager
def connect_cache(log_db_path: Path | str | None = None):
    path = resolve_log_db_path(log_db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS logs (id TEXT PRIMARY KEY, started REAL, payload TEXT)")
            cols = {row[1] for row in db.execute("PRAGMA table_info(logs)")}
            if "room" not in cols:
                db.execute("ALTER TABLE logs ADD COLUMN room TEXT")
                db.execute("UPDATE logs SET room = json_extract(payload, '$.room_id')")
                db.execute("CREATE INDEX IF NOT EXISTS idx_logs_room_started ON logs(room, started DESC)")
            ensure_outbox_table(db)
            yield db
    finally:
        db.close()


# ── Outbox 写入、提取与后台消费 ───────────────────────────────

def enqueue_outbox_task(
    db: sqlite3.Connection,
    log_id: str,
    payload_json: str,
    *,
    op: str = "upsert",
    created_at: float | None = None,
) -> int:
    ensure_outbox_table(db)
    ts = float(time.time() if created_at is None else created_at)
    cur = db.execute(
        "INSERT INTO log_archive_outbox (log_id, op, payload, created_at) VALUES (?, ?, ?, ?)",
        (log_id, op, payload_json, ts),
    )
    return int(cur.lastrowid)


def _safe_float(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _clean_str_or_none(value) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s or None


def extract_archive_fields(
    entry: dict,
    *,
    fallback_id: str = "",
    fallback_started: float = 0.0,
    fallback_room: str | None = None,
) -> tuple[dict, list[tuple[str, int, str, str, str]]]:
    """从原始 JSON 中只读提取检索索引列；历史缺失字段一律保留为 unknown，绝不推断或补造。"""
    log_id = _clean_str_or_none(entry.get("log_id")) or _clean_str_or_none(fallback_id) or ""
    started_at = _safe_float(entry.get("started_at"))
    if started_at is None:
        started_at = float(fallback_started or 0.0)
    finished_at = _safe_float(entry.get("finished_at"))
    duration_seconds = _safe_float(entry.get("duration_seconds"))

    room_id = _clean_str_or_none(entry.get("room_id")) or _clean_str_or_none(fallback_room)
    conv_id = _clean_str_or_none(entry.get("conv_id"))
    scope = "chatroom" if room_id else "private"

    runtime_info = entry.get("runtime_info") if isinstance(entry.get("runtime_info"), dict) else None
    provider = _clean_str_or_none(entry.get("provider")) or (
        _clean_str_or_none(runtime_info.get("provider")) if runtime_info else None
    ) or "unknown"
    model = _clean_str_or_none(entry.get("model")) or "unknown"
    model_key = _clean_str_or_none(entry.get("model_key")) or (
        _clean_str_or_none(runtime_info.get("model_key")) if runtime_info else None
    ) or "unknown"
    source = _clean_str_or_none(entry.get("source")) or "unknown"
    category = _clean_str_or_none(entry.get("category")) or "unknown"
    status = _clean_str_or_none(entry.get("status")) or "unknown"
    has_error = 1 if entry.get("has_error") else 0
    msg_id = _clean_str_or_none(entry.get("msg_id"))
    turn_id = _clean_str_or_none(entry.get("turn_id"))
    redacted = 1 if entry.get("redacted") else 0

    tools_rows: list[tuple[str, int, str, str, str]] = []
    raw_tools = entry.get("tool_executions")
    if isinstance(raw_tools, list):
        for idx, rec in enumerate(raw_tools, 1):
            if not isinstance(rec, dict):
                continue
            seq_val = rec.get("sequence")
            try:
                seq = int(seq_val) if seq_val is not None else idx
            except (TypeError, ValueError):
                seq = idx
            # 保证同 log 内 (log_id, seq) 唯一不撞主键
            if any(r[1] == seq for r in tools_rows):
                seq = len(tools_rows) + 1
            t_name = _clean_str_or_none(rec.get("tool_name")) or _clean_str_or_none(rec.get("parsed_action")) or "unknown"
            t_mech = _clean_str_or_none(rec.get("mechanism")) or "unknown"
            t_status = _clean_str_or_none(rec.get("status")) or "unknown"
            tools_rows.append((log_id, seq, t_name, t_mech, t_status))

    fields = {
        "id": log_id,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_seconds": duration_seconds,
        "scope": scope,
        "room_id": room_id,
        "conv_id": conv_id,
        "provider": provider,
        "model": model,
        "model_key": model_key,
        "source": source,
        "category": category,
        "status": status,
        "has_error": has_error,
        "msg_id": msg_id,
        "turn_id": turn_id,
        "redacted": redacted,
    }
    return fields, tools_rows


def _update_coverage_start(archive_db: sqlite3.Connection, candidate_ts: float | None) -> None:
    if candidate_ts is None or candidate_ts <= 0:
        return
    row = archive_db.execute("SELECT value FROM archive_meta WHERE key = 'coverage_start_ts'").fetchone()
    if row is None:
        archive_db.execute(
            "INSERT OR REPLACE INTO archive_meta (key, value) VALUES ('coverage_start_ts', ?)",
            (repr(float(candidate_ts)),),
        )
        return
    try:
        current = float(row[0])
    except (TypeError, ValueError):
        current = 0.0
    if current <= 0 or float(candidate_ts) < current:
        archive_db.execute(
            "INSERT OR REPLACE INTO archive_meta (key, value) VALUES ('coverage_start_ts', ?)",
            (repr(float(candidate_ts)),),
        )


def _upsert_archive_row(
    archive_db: sqlite3.Connection,
    log_id: str,
    payload_json: str,
    *,
    fallback_started: float = 0.0,
    fallback_room: str | None = None,
    migrated: int = 0,
    ignore_if_exists: bool = False,
    now: float | None = None,
) -> bool:
    """将单条日志幂等写入 log_archive 与 log_archive_tools。返回是否实际写入。"""
    if ignore_if_exists:
        exists = archive_db.execute("SELECT 1 FROM log_archive WHERE id = ?", (log_id,)).fetchone()
        if exists:
            return False

    try:
        parsed = json.loads(payload_json)
        if not isinstance(parsed, dict):
            parsed = {"raw_value": parsed}
    except Exception:
        parsed = {"log_id": log_id, "raw_payload": payload_json}

    fields, tools_rows = extract_archive_fields(
        parsed,
        fallback_id=log_id,
        fallback_started=fallback_started,
        fallback_room=fallback_room,
    )
    ts = float(time.time() if now is None else now)

    archive_db.execute(
        "INSERT INTO log_archive ("
        "id, started_at, finished_at, duration_seconds, scope, room_id, conv_id, "
        "provider, model, model_key, source, category, status, has_error, "
        "msg_id, turn_id, redacted, migrated_from_cache, payload, archived_at, updated_at"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET "
        "started_at = excluded.started_at, "
        "finished_at = excluded.finished_at, "
        "duration_seconds = excluded.duration_seconds, "
        "scope = excluded.scope, "
        "room_id = excluded.room_id, "
        "conv_id = excluded.conv_id, "
        "provider = excluded.provider, "
        "model = excluded.model, "
        "model_key = excluded.model_key, "
        "source = excluded.source, "
        "category = excluded.category, "
        "status = excluded.status, "
        "has_error = excluded.has_error, "
        "msg_id = excluded.msg_id, "
        "turn_id = excluded.turn_id, "
        "redacted = excluded.redacted, "
        "migrated_from_cache = MIN(log_archive.migrated_from_cache, excluded.migrated_from_cache), "
        "payload = excluded.payload, "
        "updated_at = excluded.updated_at",
        (
            fields["id"],
            fields["started_at"],
            fields["finished_at"],
            fields["duration_seconds"],
            fields["scope"],
            fields["room_id"],
            fields["conv_id"],
            fields["provider"],
            fields["model"],
            fields["model_key"],
            fields["source"],
            fields["category"],
            fields["status"],
            fields["has_error"],
            fields["msg_id"],
            fields["turn_id"],
            fields["redacted"],
            int(migrated),
            payload_json,
            ts,
            ts,
        ),
    )

    archive_db.execute("DELETE FROM log_archive_tools WHERE log_id = ?", (fields["id"],))
    if tools_rows:
        archive_db.executemany(
            "INSERT INTO log_archive_tools (log_id, seq, tool_name, mechanism, status) VALUES (?, ?, ?, ?, ?)",
            tools_rows,
        )
    _update_coverage_start(archive_db, fields["started_at"])
    return True


def read_base_entry_from_outbox_or_archive(
    log_id: str,
    *,
    log_db_path: Path | str | None = None,
    archive_db_path: Path | str | None = None,
) -> dict | None:
    """当缓存已被 100 条上限淘汰或清空时，从 Outbox（优先最新）或长期归档中找回基线载荷用于原地更新。"""
    if not log_id:
        return None
    l_path = resolve_log_db_path(log_db_path)
    a_path = resolve_archive_db_path(archive_db_path, log_db_path=l_path)
    with _ARCHIVE_WRITE_LOCK:
        if l_path.exists():
            with connect_cache(l_path) as ldb:
                row = ldb.execute(
                    "SELECT payload FROM log_archive_outbox WHERE log_id = ? AND op != 'delete' ORDER BY task_id DESC LIMIT 1",
                    (log_id,),
                ).fetchone()
                if row and row[0]:
                    try:
                        parsed = json.loads(row[0])
                        if isinstance(parsed, dict):
                            return parsed
                    except Exception:
                        pass
        if a_path.exists():
            with connect_archive(a_path, log_db_path=l_path) as adb:
                row = adb.execute("SELECT payload FROM log_archive WHERE id = ?", (log_id,)).fetchone()
                if row and row[0]:
                    try:
                        parsed = json.loads(row[0])
                        if isinstance(parsed, dict):
                            return parsed
                    except Exception:
                        pass
    return None


def drain_outbox(
    *,
    log_db_path: Path | str | None = None,
    archive_db_path: Path | str | None = None,
    batch_size: int = 100,
) -> int:
    """按 task_id 顺序消费 Outbox：必须先提交 system_logs_archive.db，再删除已完成 Outbox 任务。"""
    l_path = resolve_log_db_path(log_db_path)
    a_path = resolve_archive_db_path(archive_db_path, log_db_path=l_path)
    if not l_path.exists():
        return 0

    processed = 0
    with _ARCHIVE_WRITE_LOCK:
        while True:
            if not l_path.exists():
                break
            with connect_cache(l_path) as ldb:
                rows = ldb.execute(
                    "SELECT task_id, log_id, op, payload FROM log_archive_outbox "
                    "ORDER BY task_id ASC LIMIT ?",
                    (int(batch_size),),
                ).fetchall()
            if not rows:
                break

            task_ids = [int(r[0]) for r in rows]
            try:
                with connect_archive(a_path, log_db_path=l_path) as adb:
                    now = time.time()
                    for _task_id, log_id, op, payload in rows:
                        if op == "delete":
                            adb.execute("DELETE FROM log_archive_tools WHERE log_id = ?", (log_id,))
                            adb.execute("DELETE FROM log_archive WHERE id = ?", (log_id,))
                        else:
                            _upsert_archive_row(adb, str(log_id), str(payload), migrated=0, now=now)
                with connect_cache(l_path) as ldb:
                    placeholders = ",".join("?" for _ in task_ids)
                    ldb.execute(
                        f"DELETE FROM log_archive_outbox WHERE task_id IN ({placeholders})",
                        task_ids,
                    )
                processed += len(rows)
            except Exception as exc:
                log.warning("Drain log archive outbox failed; tasks preserved for recovery: %s", exc)
                try:
                    with connect_cache(l_path) as ldb:
                        placeholders = ",".join("?" for _ in task_ids)
                        ldb.execute(
                            f"UPDATE log_archive_outbox SET attempts = attempts + 1, last_error = ? "
                            f"WHERE task_id IN ({placeholders})",
                            [f"{type(exc).__name__}: {exc}"[:500], *task_ids],
                        )
                except Exception:
                    pass
                break
    return processed


def flush_archive_outbox(
    *,
    log_db_path: Path | str | None = None,
    archive_db_path: Path | str | None = None,
    timeout: float = 5.0,
) -> int:
    """同步冲刷待归档 Outbox（用于测试、备份前一致性同步及关停前收尾）。"""
    _ = timeout
    return drain_outbox(log_db_path=log_db_path, archive_db_path=archive_db_path)


def _archive_worker_loop() -> None:
    while not _WORKER_STOP.is_set():
        _OUTBOX_WAKE.wait(timeout=0.5)
        _OUTBOX_WAKE.clear()
        with _WORKER_LOCK:
            targets = list(_PENDING_TARGETS)
            _PENDING_TARGETS.clear()
        if not targets:
            try:
                l_path = resolve_log_db_path()
                if l_path.exists():
                    targets = [(str(l_path), str(resolve_archive_db_path(log_db_path=l_path)))]
            except Exception:
                targets = []
        for l_str, a_str in targets:
            if _WORKER_STOP.is_set():
                break
            l_path = Path(l_str)
            if not l_path.parent.exists() or not l_path.exists():
                continue
            try:
                drain_outbox(log_db_path=l_path, archive_db_path=Path(a_str))
            except Exception:
                log.exception("Archive background worker pass failed")


def notify_outbox_worker(
    *,
    log_db_path: Path | str | None = None,
    archive_db_path: Path | str | None = None,
) -> None:
    """通知后台归档线程异步消费；测试进程默认按需或手动启动后台线程，避免临时目录清理竞争。"""
    l_path = resolve_log_db_path(log_db_path)
    a_path = resolve_archive_db_path(archive_db_path, log_db_path=l_path)
    with _WORKER_LOCK:
        running = _WORKER_THREAD is not None and _WORKER_THREAD.is_alive()
    if not running:
        if _is_test_process():
            return
        start_archive_worker()
    with _WORKER_LOCK:
        _PENDING_TARGETS.add((str(l_path), str(a_path)))
    _OUTBOX_WAKE.set()


def start_archive_worker() -> None:
    """启动或确保后台归档工作线程正在运行。"""
    global _WORKER_THREAD
    with _WORKER_LOCK:
        if _WORKER_THREAD is not None and _WORKER_THREAD.is_alive():
            return
        _WORKER_STOP.clear()
        _WORKER_THREAD = threading.Thread(
            target=_archive_worker_loop,
            name="system-logs-archive-worker",
            daemon=True,
        )
        _WORKER_THREAD.start()
    _OUTBOX_WAKE.set()


def stop_archive_worker(timeout: float = 5.0) -> None:
    """冲刷当前 Outbox 后停止后台归档线程。"""
    global _WORKER_THREAD
    _WORKER_STOP.set()
    _OUTBOX_WAKE.set()
    with _WORKER_LOCK:
        thread = _WORKER_THREAD
        pending = list(_PENDING_TARGETS)
        _PENDING_TARGETS.clear()
    if thread is not None and thread.is_alive():
        thread.join(timeout=timeout)
    with _WORKER_LOCK:
        if _WORKER_THREAD is thread and (thread is None or not thread.is_alive()):
            _WORKER_THREAD = None
    for l_str, a_str in pending:
        l_path = Path(l_str)
        if l_path.exists():
            drain_outbox(log_db_path=l_path, archive_db_path=Path(a_str))
    try:
        l_default = resolve_log_db_path()
        if l_default.exists():
            drain_outbox(log_db_path=l_default, archive_db_path=resolve_archive_db_path(log_db_path=l_default))
    except Exception:
        pass


@contextmanager
def archive_snapshot_guard(
    log_db_path: Path | str | None = None,
    archive_db_path: Path | str | None = None,
):
    """备份前一致性保护：冲刷待归档 Outbox 并在双库快照期间持有写锁，防止任务删除与归档跨快照错位。"""
    l_path = Path(log_db_path) if log_db_path is not None else resolve_log_db_path()
    a_path = Path(archive_db_path) if archive_db_path is not None else resolve_archive_db_path(log_db_path=l_path)
    with _ARCHIVE_WRITE_LOCK:
        if l_path.exists():
            drain_outbox(log_db_path=l_path, archive_db_path=a_path)
        yield {"log_db_path": l_path, "archive_db_path": a_path}


# ── 历史数据幂等迁移 ────────────────────────────────────────

def migrate_cache_logs_to_archive(
    *,
    log_db_path: Path | str | None = None,
    archive_db_path: Path | str | None = None,
) -> dict:
    """将 system_logs.db 中现存全部缓存日志原样幂等迁移到长期归档库并校验数量与内容。"""
    l_path = resolve_log_db_path(log_db_path)
    a_path = resolve_archive_db_path(archive_db_path, log_db_path=l_path)

    with _ARCHIVE_WRITE_LOCK:
        # 若服务异常退出留有未完成 Outbox，先恢复消费，避免旧缓存覆盖最新更新
        if l_path.exists():
            drain_outbox(log_db_path=l_path, archive_db_path=a_path)
            with connect_cache(l_path) as ldb:
                cache_rows = ldb.execute(
                    "SELECT id, started, payload, room FROM logs ORDER BY started ASC, id ASC"
                ).fetchall()
        else:
            cache_rows = []

        newly_migrated = 0
        already_archived = 0
        earliest_cache_ts: float | None = None
        latest_cache_ts: float | None = None

        with connect_archive(a_path, log_db_path=l_path) as adb:
            now = time.time()
            for row_id, started, raw_payload, room in cache_rows:
                s_val = _safe_float(started)
                if s_val is not None and s_val > 0:
                    earliest_cache_ts = s_val if earliest_cache_ts is None else min(earliest_cache_ts, s_val)
                    latest_cache_ts = s_val if latest_cache_ts is None else max(latest_cache_ts, s_val)
                inserted = _upsert_archive_row(
                    adb,
                    str(row_id),
                    str(raw_payload),
                    fallback_started=float(started or 0.0),
                    fallback_room=_clean_str_or_none(room),
                    migrated=1,
                    ignore_if_exists=True,
                    now=now,
                )
                if inserted:
                    newly_migrated += 1
                else:
                    already_archived += 1

            # 核对迁移前后记录数量与原始内容一致性
            cache_by_id = {str(r[0]): str(r[2]) for r in cache_rows}
            verified_count = 0
            mismatch_ids: list[str] = []
            missing_ids: list[str] = []
            if cache_by_id:
                ids = list(cache_by_id.keys())
                for start_i in range(0, len(ids), 400):
                    chunk = ids[start_i:start_i + 400]
                    placeholders = ",".join("?" for _ in chunk)
                    arc_rows = adb.execute(
                        f"SELECT id, payload, migrated_from_cache FROM log_archive WHERE id IN ({placeholders})",
                        chunk,
                    ).fetchall()
                    arc_map = {str(r[0]): (str(r[1]), int(r[2])) for r in arc_rows}
                    for cid in chunk:
                        if cid not in arc_map:
                            missing_ids.append(cid)
                            continue
                        arc_payload, is_migrated = arc_map[cid]
                        if is_migrated == 1:
                            try:
                                if json.loads(arc_payload) != json.loads(cache_by_id[cid]):
                                    mismatch_ids.append(cid)
                                    continue
                            except Exception:
                                if arc_payload != cache_by_id[cid]:
                                    mismatch_ids.append(cid)
                                    continue
                        verified_count += 1

            cov_row = adb.execute("SELECT MIN(started_at), MAX(started_at), COUNT(*) FROM log_archive WHERE started_at > 0").fetchone()
            coverage_start = _safe_float(cov_row[0]) if cov_row else earliest_cache_ts
            coverage_end = _safe_float(cov_row[1]) if cov_row else latest_cache_ts
            if coverage_start is not None:
                _update_coverage_start(adb, coverage_start)
            total_archived = int(adb.execute("SELECT COUNT(*) FROM log_archive").fetchone()[0])

            verified = not missing_ids and not mismatch_ids
            now_repr = repr(now)
            adb.execute(
                "INSERT OR IGNORE INTO archive_meta (key, value) VALUES ('initial_migration_at', ?)",
                (now_repr,),
            )
            adb.execute(
                "INSERT OR REPLACE INTO archive_meta (key, value) VALUES ('last_migration_at', ?)",
                (now_repr,),
            )
            total_migrated_rows = int(
                adb.execute("SELECT COUNT(*) FROM log_archive WHERE migrated_from_cache = 1").fetchone()[0]
            )
            adb.execute(
                "INSERT OR REPLACE INTO archive_meta (key, value) VALUES ('migrated_count', ?)",
                (str(total_migrated_rows),),
            )
            adb.execute(
                "INSERT OR REPLACE INTO archive_meta (key, value) VALUES ('last_migration_verified', ?)",
                ("true" if verified else "false",),
            )

        return {
            "cache_total": len(cache_rows),
            "newly_migrated": newly_migrated,
            "already_archived": already_archived,
            "verified_count": verified_count,
            "verified": verified,
            "missing_ids": missing_ids,
            "mismatch_ids": mismatch_ids,
            "total_archived": total_archived,
            "total_migrated_rows": total_migrated_rows,
            "coverage_start_ts": coverage_start,
            "coverage_end_ts": coverage_end,
        }


def init_and_migrate_archive(
    *,
    log_db_path: Path | str | None = None,
    archive_db_path: Path | str | None = None,
    start_worker: bool = True,
) -> dict:
    """服务启动初始化：恢复未完成 Outbox、幂等迁移现有日志并按需拉起后台归档线程。"""
    summary = migrate_cache_logs_to_archive(
        log_db_path=log_db_path,
        archive_db_path=archive_db_path,
    )
    if start_worker:
        start_archive_worker()
    return summary


# ── 查询、筛选、详情、流式导出与手动删除 ───────────────────────

def _normalize_scope_filter(scope: str | None) -> str | None:
    val = str(scope or "").strip().lower()
    if not val or val == "all":
        return None
    if val not in ("private", "chatroom"):
        raise HTTPException(400, "scope 仅支持 private、chatroom 或留空")
    return val


def _build_archive_where(
    *,
    start_ts: float | None = None,
    end_ts: float | None = None,
    scope: str | None = None,
    conv_id: str | None = None,
    room_id: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    category: str | None = None,
    tool_name: str | None = None,
    tool_status: str | None = None,
    status: str | None = None,
    q: str | None = None,
) -> tuple[str, list]:
    clauses: list[str] = []
    params: list = []

    scope_norm = _normalize_scope_filter(scope)
    if start_ts is not None:
        clauses.append("a.started_at >= ?")
        params.append(float(start_ts))
    if end_ts is not None:
        clauses.append("a.started_at <= ?")
        params.append(float(end_ts))
    if scope_norm:
        clauses.append("a.scope = ?")
        params.append(scope_norm)
    if room_id and room_id.strip():
        clauses.append("a.room_id = ?")
        params.append(room_id.strip())
    if conv_id and conv_id.strip():
        clauses.append("a.conv_id = ?")
        params.append(conv_id.strip())
    if provider and provider.strip():
        clauses.append("a.provider = ?")
        params.append(provider.strip())
    if model and model.strip():
        m = model.strip()
        clauses.append("(a.model = ? OR a.model_key = ?)")
        params.extend([m, m])
    if category and category.strip():
        cat = category.strip().lower()
        if cat == "error":
            clauses.append("(a.has_error = 1 OR a.status IN ('error', 'cancelled'))")
        else:
            clauses.append("a.category = ?")
            params.append(category.strip())
    if status and status.strip():
        st = status.strip()
        if st == "has_error":
            clauses.append("(a.has_error = 1 OR a.status IN ('error', 'cancelled'))")
        else:
            clauses.append("a.status = ?")
            params.append(st)
    if (tool_name and tool_name.strip()) or (tool_status and tool_status.strip()):
        sub = ["t.log_id = a.id"]
        if tool_name and tool_name.strip():
            sub.append("t.tool_name = ?")
            params.append(tool_name.strip())
        if tool_status and tool_status.strip():
            sub.append("t.status = ?")
            params.append(tool_status.strip())
        clauses.append(f"EXISTS (SELECT 1 FROM log_archive_tools t WHERE {' AND '.join(sub)})")
    if q and q.strip():
        like = f"%{q.strip()}%"
        clauses.append(
            "(a.id LIKE ? OR a.model LIKE ? OR a.model_key LIKE ? OR a.provider LIKE ? "
            "OR a.source LIKE ? OR COALESCE(a.conv_id, '') LIKE ? OR COALESCE(a.room_id, '') LIKE ? "
            "OR COALESCE(a.msg_id, '') LIKE ? OR COALESCE(a.turn_id, '') LIKE ? "
            "OR COALESCE(a.payload, '') LIKE ? "
            "OR EXISTS (SELECT 1 FROM log_archive_tools q_tools WHERE q_tools.log_id = a.id AND q_tools.tool_name LIKE ?))"
        )
        params.extend([like] * 11)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where_sql, params


def _lookup_conversation_and_room_titles() -> tuple[dict[str, str], dict[str, str]]:
    conv_titles: dict[str, str] = {}
    room_titles: dict[str, str] = {}
    if not DB_PATH.exists():
        return conv_titles, room_titles
    try:
        con = sqlite3.connect(DB_PATH, timeout=3)
        try:
            for table, dest in (("conversations", conv_titles), ("chatroom_rooms", room_titles)):
                exists = con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone()
                if not exists:
                    continue
                cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
                label_col = "title" if "title" in cols else ("name" if "name" in cols else None)
                if not label_col:
                    continue
                for row_id, label in con.execute(f"SELECT id, {label_col} FROM {table}"):
                    if row_id:
                        dest[str(row_id)] = str(label or row_id)
        finally:
            con.close()
    except Exception:
        pass
    return conv_titles, room_titles


def _read_archive_summary_meta(
    adb: sqlite3.Connection,
    *,
    log_db_path: Path | None = None,
) -> dict:
    meta_rows = dict(adb.execute("SELECT key, value FROM archive_meta").fetchall())
    row = adb.execute(
        "SELECT COUNT(*), MIN(CASE WHEN started_at > 0 THEN started_at END), MAX(started_at) FROM log_archive"
    ).fetchone()
    total_archived = int(row[0] or 0) if row else 0
    min_started = _safe_float(row[1]) if row else None
    max_started = _safe_float(row[2]) if row else None
    cov_meta = _safe_float(meta_rows.get("coverage_start_ts"))
    if cov_meta is not None and min_started is not None:
        coverage_start = min(cov_meta, min_started)
    else:
        coverage_start = cov_meta if cov_meta is not None else min_started

    pending_outbox = 0
    l_path = resolve_log_db_path(log_db_path)
    if l_path.exists():
        try:
            with connect_cache(l_path) as ldb:
                pending_outbox = int(ldb.execute("SELECT COUNT(*) FROM log_archive_outbox").fetchone()[0])
        except Exception:
            pending_outbox = 0

    return {
        "total_archived": total_archived,
        "coverage_start_ts": coverage_start,
        "coverage_end_ts": max_started,
        "migrated_count": int(meta_rows.get("migrated_count") or 0),
        "initial_migration_at": _safe_float(meta_rows.get("initial_migration_at")),
        "last_migration_at": _safe_float(meta_rows.get("last_migration_at")),
        "last_migration_verified": meta_rows.get("last_migration_verified") == "true",
        "pending_outbox": pending_outbox,
    }


def _summarize_paged_row(row: tuple, conv_titles: dict[str, str], room_titles: dict[str, str]) -> dict:
    (
        log_id, started_at, finished_at, duration_seconds, scope, room_id, conv_id,
        provider, model, model_key, source, category, status, has_error,
        msg_id, turn_id, redacted, migrated_from_cache, archived_at, updated_at,
        payload_json, payload_bytes,
    ) = row
    try:
        parsed = json.loads(payload_json)
        if not isinstance(parsed, dict):
            parsed = {}
    except Exception:
        parsed = {}

    tool_execs = parsed.get("tool_executions")
    tool_count = len(tool_execs) if isinstance(tool_execs, list) else 0
    tool_names = [
        str(t.get("tool_name") or t.get("parsed_action") or "?")
        for t in (tool_execs or [])
        if isinstance(t, dict)
    ]
    recalled = parsed.get("recalled_memories")
    recalled_count = len(recalled) if isinstance(recalled, list) else 0
    err_raw = parsed.get("error_text")
    err_preview = str(err_raw)[:240] if err_raw else None
    out_raw = parsed.get("output_text") or parsed.get("final_output")
    out_preview = str(out_raw)[:200] if isinstance(out_raw, str) and out_raw else None
    runtime_info = parsed.get("runtime_info")
    env = runtime_info.get("environment") if isinstance(runtime_info, dict) else None
    raw_credits = env.get("kiro_credits") if isinstance(env, dict) else None
    kiro_credits = (
        raw_credits
        if type(raw_credits) in (int, float) and math.isfinite(raw_credits) and raw_credits >= 0
        else None
    )

    return {
        "log_id": log_id,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_seconds": duration_seconds,
        "scope": scope,
        "room_id": room_id,
        "room_title": room_titles.get(room_id) if room_id else None,
        "conv_id": conv_id,
        "conv_title": conv_titles.get(conv_id) if conv_id else None,
        "provider": provider,
        "model": model,
        "model_key": model_key,
        "source": source,
        "category": category,
        "status": status,
        "has_error": bool(has_error),
        "error_text": err_preview,
        "msg_id": msg_id,
        "turn_id": turn_id,
        "redacted": bool(redacted),
        "redaction_info": parsed.get("redaction_info"),
        "migrated_from_cache": bool(migrated_from_cache),
        "archived_at": archived_at,
        "updated_at": updated_at,
        "usage": parsed.get("usage"),
        "kiro_credits": kiro_credits,
        "prompt_count": parsed.get("prompt_count") or (len(parsed.get("prompt_messages") or []) if isinstance(parsed.get("prompt_messages"), list) else 0),
        "recalled_count": recalled_count,
        "tool_count": tool_count,
        "tool_names": tool_names,
        "has_runtime_info": parsed.get("runtime_info") is not None,
        "has_generation_params": parsed.get("generation_params") is not None,
        "has_output": out_raw is not None or parsed.get("output_data") is not None,
        "output_preview": out_preview,
        "payload_bytes": int(payload_bytes or len(payload_json or "")),
    }


def query_archive_logs(
    *,
    page: int = 1,
    page_size: int = 20,
    start_ts: float | None = None,
    end_ts: float | None = None,
    scope: str | None = None,
    conv_id: str | None = None,
    room_id: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    category: str | None = None,
    tool_name: str | None = None,
    tool_status: str | None = None,
    status: str | None = None,
    q: str | None = None,
    log_db_path: Path | str | None = None,
    archive_db_path: Path | str | None = None,
) -> dict:
    """按索引条件分页查询长期归档日志（避免扫描与解析非本页的历史 JSON 正文）。"""
    l_path = resolve_log_db_path(log_db_path)
    a_path = resolve_archive_db_path(archive_db_path, log_db_path=l_path)
    flush_archive_outbox(log_db_path=l_path, archive_db_path=a_path)

    page = max(1, int(page or 1))
    page_size = min(200, max(1, int(page_size or 20)))
    where_sql, params = _build_archive_where(
        start_ts=start_ts,
        end_ts=end_ts,
        scope=scope,
        conv_id=conv_id,
        room_id=room_id,
        model=model,
        provider=provider,
        category=category,
        tool_name=tool_name,
        tool_status=tool_status,
        status=status,
        q=q,
    )

    with connect_archive(a_path, log_db_path=l_path) as adb:
        total = int(adb.execute(f"SELECT COUNT(*) FROM log_archive a {where_sql}", params).fetchone()[0])
        offset = (page - 1) * page_size
        rows = adb.execute(
            "SELECT a.id, a.started_at, a.finished_at, a.duration_seconds, a.scope, a.room_id, a.conv_id, "
            "a.provider, a.model, a.model_key, a.source, a.category, a.status, a.has_error, "
            "a.msg_id, a.turn_id, a.redacted, a.migrated_from_cache, a.archived_at, a.updated_at, "
            f"a.payload, LENGTH(a.payload) FROM log_archive a {where_sql} "
            "ORDER BY a.started_at DESC, a.id DESC LIMIT ? OFFSET ?",
            [*params, page_size, offset],
        ).fetchall()
        meta = _read_archive_summary_meta(adb, log_db_path=l_path)

    conv_titles, room_titles = _lookup_conversation_and_room_titles()
    items = [_summarize_paged_row(row, conv_titles, room_titles) for row in rows]
    total_pages = max(1, (total + page_size - 1) // page_size) if total else 0
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "meta": meta,
    }


def get_archive_filter_options(
    *,
    log_db_path: Path | str | None = None,
    archive_db_path: Path | str | None = None,
) -> dict:
    """获取长期归档的可用筛选项（对话、聊天室、Provider、模型、工具名、执行状态等）。"""
    l_path = resolve_log_db_path(log_db_path)
    a_path = resolve_archive_db_path(archive_db_path, log_db_path=l_path)
    flush_archive_outbox(log_db_path=l_path, archive_db_path=a_path)

    conv_titles, room_titles = _lookup_conversation_and_room_titles()
    with connect_archive(a_path, log_db_path=l_path) as adb:
        conv_ids = [
            r[0] for r in adb.execute(
                "SELECT DISTINCT conv_id FROM log_archive WHERE conv_id IS NOT NULL AND conv_id != '' ORDER BY conv_id"
            ).fetchall()
        ]
        room_ids = [
            r[0] for r in adb.execute(
                "SELECT DISTINCT room_id FROM log_archive WHERE room_id IS NOT NULL AND room_id != '' ORDER BY room_id"
            ).fetchall()
        ]
        providers = [
            r[0] for r in adb.execute("SELECT DISTINCT provider FROM log_archive ORDER BY provider").fetchall() if r[0]
        ]
        models_raw = adb.execute(
            "SELECT DISTINCT model, model_key FROM log_archive ORDER BY model, model_key"
        ).fetchall()
        models = sorted({str(m) for m, _ in models_raw if m})
        model_keys = sorted({str(mk) for _, mk in models_raw if mk and mk != "unknown"})
        statuses = [
            r[0] for r in adb.execute("SELECT DISTINCT status FROM log_archive ORDER BY status").fetchall() if r[0]
        ]
        categories = [
            r[0] for r in adb.execute("SELECT DISTINCT category FROM log_archive ORDER BY category").fetchall() if r[0]
        ]
        tools = [
            r[0] for r in adb.execute("SELECT DISTINCT tool_name FROM log_archive_tools ORDER BY tool_name").fetchall() if r[0]
        ]
        tool_statuses = [
            r[0] for r in adb.execute("SELECT DISTINCT status FROM log_archive_tools ORDER BY status").fetchall() if r[0]
        ]
        meta = _read_archive_summary_meta(adb, log_db_path=l_path)

    return {
        "conversations": [{"id": cid, "title": conv_titles.get(cid, cid)} for cid in conv_ids],
        "rooms": [{"id": rid, "title": room_titles.get(rid, rid)} for rid in room_ids],
        "providers": providers,
        "models": models,
        "model_keys": model_keys,
        "statuses": statuses,
        "categories": categories,
        "tools": tools,
        "tool_statuses": tool_statuses,
        "meta": meta,
    }


def get_archive_log_detail(
    log_id: str,
    *,
    log_db_path: Path | str | None = None,
    archive_db_path: Path | str | None = None,
) -> dict | None:
    """返回单条长期归档日志的完整原始运行现场（不改写原数据结构）。"""
    l_path = resolve_log_db_path(log_db_path)
    a_path = resolve_archive_db_path(archive_db_path, log_db_path=l_path)
    flush_archive_outbox(log_db_path=l_path, archive_db_path=a_path)

    with connect_archive(a_path, log_db_path=l_path) as adb:
        row = adb.execute("SELECT payload FROM log_archive WHERE id = ?", (log_id,)).fetchone()
    if not row or not row[0]:
        return None
    parsed = json.loads(row[0])
    return parsed if isinstance(parsed, dict) else {"log_id": log_id, "raw_value": parsed}


def iter_archive_export(
    *,
    fmt: str = "jsonl",
    start_ts: float | None = None,
    end_ts: float | None = None,
    scope: str | None = None,
    conv_id: str | None = None,
    room_id: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    category: str | None = None,
    tool_name: str | None = None,
    tool_status: str | None = None,
    status: str | None = None,
    q: str | None = None,
    batch_size: int = 100,
    log_db_path: Path | str | None = None,
    archive_db_path: Path | str | None = None,
) -> Iterator[str]:
    """流式导出完整嵌套 JSON 或 JSONL，避免大归档一次性载入内存，也不改变原始数据结构。"""
    norm_fmt = str(fmt or "jsonl").strip().lower()
    if norm_fmt not in ("json", "jsonl"):
        raise HTTPException(400, "export format 仅支持 json 或 jsonl")

    l_path = resolve_log_db_path(log_db_path)
    a_path = resolve_archive_db_path(archive_db_path, log_db_path=l_path)
    flush_archive_outbox(log_db_path=l_path, archive_db_path=a_path)

    where_sql, params = _build_archive_where(
        start_ts=start_ts,
        end_ts=end_ts,
        scope=scope,
        conv_id=conv_id,
        room_id=room_id,
        model=model,
        provider=provider,
        category=category,
        tool_name=tool_name,
        tool_status=tool_status,
        status=status,
        q=q,
    )

    if norm_fmt == "json":
        yield "[\n"
    first = True
    offset = 0
    while True:
        with connect_archive(a_path, log_db_path=l_path) as adb:
            rows = adb.execute(
                f"SELECT a.payload FROM log_archive a {where_sql} "
                "ORDER BY a.started_at DESC, a.id DESC LIMIT ? OFFSET ?",
                [*params, int(batch_size), offset],
            ).fetchall()
        if not rows:
            break
        for (raw_payload,) in rows:
            try:
                compact = json.dumps(json.loads(raw_payload), ensure_ascii=False)
            except Exception:
                compact = json.dumps({"raw_payload": raw_payload}, ensure_ascii=False)
            if norm_fmt == "jsonl":
                yield compact + "\n"
            else:
                if first:
                    yield "  " + compact
                    first = False
                else:
                    yield ",\n  " + compact
        if len(rows) < int(batch_size):
            break
        offset += len(rows)
    if norm_fmt == "json":
        yield "\n]\n" if not first else "]\n"


def delete_archive_log(
    log_id: str,
    *,
    confirm: bool = False,
    log_db_path: Path | str | None = None,
    archive_db_path: Path | str | None = None,
) -> dict:
    """确认后手动删除单条长期归档记录，不自动触发且不修改 100 条缓存。"""
    if not confirm:
        raise HTTPException(400, "删除单条长期归档需要明确确认（confirm=true）")
    l_path = resolve_log_db_path(log_db_path)
    a_path = resolve_archive_db_path(archive_db_path, log_db_path=l_path)

    with _ARCHIVE_WRITE_LOCK:
        if l_path.exists():
            drain_outbox(log_db_path=l_path, archive_db_path=a_path)
            with connect_cache(l_path) as ldb:
                ldb.execute("DELETE FROM log_archive_outbox WHERE log_id = ?", (log_id,))
        with connect_archive(a_path, log_db_path=l_path) as adb:
            adb.execute("DELETE FROM log_archive_tools WHERE log_id = ?", (log_id,))
            cur = adb.execute("DELETE FROM log_archive WHERE id = ?", (log_id,))
            deleted = int(cur.rowcount or 0)
    if deleted == 0:
        raise HTTPException(404, f"未找到归档日志：{log_id}")
    return {"ok": True, "deleted": deleted, "log_id": log_id}


def clear_archive_logs(
    *,
    confirm: bool = False,
    confirm_phrase: str = "",
    scope: str | None = None,
    conv_id: str | None = None,
    room_id: str | None = None,
    before_ts: float | None = None,
    log_db_path: Path | str | None = None,
    archive_db_path: Path | str | None = None,
) -> dict:
    """确认后手动清空全部或指定条件的长期归档数据（强制校验 confirm 与确认短语）。"""
    if not confirm or str(confirm_phrase or "").strip() != ARCHIVE_CLEAR_CONFIRM_PHRASE:
        raise HTTPException(
            400,
            f"清空长期归档需要确认参数 confirm=true 且 confirm_phrase={ARCHIVE_CLEAR_CONFIRM_PHRASE}",
        )

    l_path = resolve_log_db_path(log_db_path)
    a_path = resolve_archive_db_path(archive_db_path, log_db_path=l_path)
    where_sql, params = _build_archive_where(
        end_ts=before_ts,
        scope=scope,
        conv_id=conv_id,
        room_id=room_id,
    )

    with _ARCHIVE_WRITE_LOCK:
        snapshot_max_id = 0
        if l_path.exists():
            with connect_cache(l_path) as ldb:
                ensure_outbox_table(ldb)
                row = ldb.execute("SELECT COALESCE(MAX(task_id), 0) FROM log_archive_outbox").fetchone()
                snapshot_max_id = int(row[0] or 0) if row else 0
            drain_outbox(log_db_path=l_path, archive_db_path=a_path)
            if not where_sql and snapshot_max_id > 0:
                with connect_cache(l_path) as ldb:
                    ensure_outbox_table(ldb)
                    stuck = ldb.execute(
                        "SELECT COUNT(*) FROM log_archive_outbox WHERE task_id <= ?",
                        (snapshot_max_id,),
                    ).fetchone()
                    if stuck and int(stuck[0] or 0) > 0:
                        raise HTTPException(
                            500,
                            "Outbox 仍有待归档记录未落盘，已中止全量清空以避免丢数",
                        )
        with connect_archive(a_path, log_db_path=l_path) as adb:
            if not where_sql:
                deleted = int(adb.execute("SELECT COUNT(*) FROM log_archive").fetchone()[0])
                adb.execute("DELETE FROM log_archive_tools")
                adb.execute("DELETE FROM log_archive")
                adb.execute("DELETE FROM archive_meta WHERE key = 'coverage_start_ts'")
            else:
                target_ids = [
                    r[0]
                    for r in adb.execute(f"SELECT a.id FROM log_archive a {where_sql}", params).fetchall()
                ]
                deleted = len(target_ids)
                for i in range(0, len(target_ids), 400):
                    chunk = target_ids[i:i + 400]
                    placeholders = ",".join("?" for _ in chunk)
                    adb.execute(f"DELETE FROM log_archive_tools WHERE log_id IN ({placeholders})", chunk)
                    adb.execute(f"DELETE FROM log_archive WHERE id IN ({placeholders})", chunk)
                if l_path.exists() and target_ids and snapshot_max_id > 0:
                    with connect_cache(l_path) as ldb:
                        ensure_outbox_table(ldb)
                        for i in range(0, len(target_ids), 400):
                            chunk = target_ids[i:i + 400]
                            placeholders = ",".join("?" for _ in chunk)
                            ldb.execute(
                                f"DELETE FROM log_archive_outbox WHERE log_id IN ({placeholders}) AND task_id <= ?",
                                [*chunk, snapshot_max_id],
                            )
                # 重新计算剩余数据的覆盖起点
                rem = adb.execute("SELECT MIN(started_at) FROM log_archive WHERE started_at > 0").fetchone()
                if rem and rem[0] is not None:
                    adb.execute(
                        "INSERT OR REPLACE INTO archive_meta (key, value) VALUES ('coverage_start_ts', ?)",
                        (repr(float(rem[0])),),
                    )
                else:
                    adb.execute("DELETE FROM archive_meta WHERE key = 'coverage_start_ts'")
    return {"ok": True, "deleted": deleted}


def _month_key_for_ts(started_at: float | None) -> str:
    """按 Asia/Shanghai 时区把时间戳归入 YYYY-MM；无有效时间戳归入 legacy。"""
    if started_at is None or started_at <= 0:
        return "legacy"
    from zoneinfo import ZoneInfo

    return _dt.datetime.fromtimestamp(float(started_at), ZoneInfo("Asia/Shanghai")).strftime("%Y-%m")


def list_archive_months(
    *,
    log_db_path: Path | str | None = None,
    archive_db_path: Path | str | None = None,
) -> list[dict]:
    """统计长期归档中各自然月（Asia/Shanghai）的条目数与起止时间。"""
    l_path = resolve_log_db_path(log_db_path)
    a_path = resolve_archive_db_path(archive_db_path, log_db_path=l_path)
    if l_path.exists():
        flush_archive_outbox(log_db_path=l_path, archive_db_path=a_path)
    if not a_path.exists():
        return []

    buckets: dict[str, dict] = {}
    with connect_archive(a_path, log_db_path=l_path) as adb:
        rows = adb.execute("SELECT started_at, updated_at FROM log_archive").fetchall()
    for started_at, updated_at in rows:
        ts = _safe_float(started_at)
        upd_ts = _safe_float(updated_at)
        key = _month_key_for_ts(ts)
        info = buckets.get(key)
        if info is None:
            info = {"month": key, "count": 0, "min_ts": ts, "max_ts": ts, "max_updated_at": upd_ts}
            buckets[key] = info
        info["count"] += 1
        if ts is not None:
            if info["min_ts"] is None or ts < info["min_ts"]:
                info["min_ts"] = ts
            if info["max_ts"] is None or ts > info["max_ts"]:
                info["max_ts"] = ts
        if upd_ts is not None:
            if info["max_updated_at"] is None or upd_ts > info["max_updated_at"]:
                info["max_updated_at"] = upd_ts
    return sorted(buckets.values(), key=lambda x: (x["month"] == "legacy", x["month"]))


def export_month_archive_bundle(
    month: str,
    output_zip: Path | str,
    *,
    sealed: bool = False,
    log_db_path: Path | str | None = None,
    archive_db_path: Path | str | None = None,
) -> dict:
    """在一致性快照保护下，将指定自然月的归档日志切片导出为独立 zip（含 SQLite 分片与 manifest.json）。"""
    import hashlib
    import tempfile
    import zipfile

    l_path = resolve_log_db_path(log_db_path)
    a_path = resolve_archive_db_path(archive_db_path, log_db_path=l_path)
    out_path = Path(output_zip)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    db_member = f"system_logs_archive_{month}.db"

    with archive_snapshot_guard(l_path, a_path):
        if not a_path.exists():
            return {"ok": False, "month": month, "count": 0, "reason": "archive_db_missing"}
        with connect_archive(a_path, log_db_path=l_path) as adb:
            all_rows = adb.execute(
                "SELECT id, started_at, finished_at, duration_seconds, scope, room_id, conv_id, "
                "provider, model, model_key, source, category, status, has_error, "
                "msg_id, turn_id, redacted, migrated_from_cache, payload, archived_at, updated_at "
                "FROM log_archive ORDER BY started_at ASC, id ASC"
            ).fetchall()
            matched_rows = [r for r in all_rows if _month_key_for_ts(_safe_float(r[1])) == month]
            if not matched_rows:
                return {"ok": False, "month": month, "count": 0, "reason": "empty_month"}
            matched_ids = [str(r[0]) for r in matched_rows]
            tool_rows: list[tuple] = []
            for start_i in range(0, len(matched_ids), 400):
                chunk = matched_ids[start_i:start_i + 400]
                placeholders = ",".join("?" for _ in chunk)
                tool_rows.extend(
                    adb.execute(
                        f"SELECT log_id, seq, tool_name, mechanism, status FROM log_archive_tools WHERE log_id IN ({placeholders})",
                        chunk,
                    ).fetchall()
                )

    min_ts = min((_safe_float(r[1]) for r in matched_rows if _safe_float(r[1]) is not None), default=None)
    max_ts = max((_safe_float(r[1]) for r in matched_rows if _safe_float(r[1]) is not None), default=None)

    with tempfile.TemporaryDirectory(prefix=f"log-month-{month}-") as staging:
        slice_db_path = Path(staging) / db_member
        sdb = sqlite3.connect(str(slice_db_path))
        try:
            with sdb:
                ensure_archive_schema(sdb)
                sdb.executemany(
                    "INSERT INTO log_archive ("
                    "id, started_at, finished_at, duration_seconds, scope, room_id, conv_id, "
                    "provider, model, model_key, source, category, status, has_error, "
                    "msg_id, turn_id, redacted, migrated_from_cache, payload, archived_at, updated_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    matched_rows,
                )
                if tool_rows:
                    sdb.executemany(
                        "INSERT INTO log_archive_tools (log_id, seq, tool_name, mechanism, status) VALUES (?, ?, ?, ?, ?)",
                        tool_rows,
                    )
                if min_ts is not None:
                    sdb.execute(
                        "INSERT OR REPLACE INTO archive_meta (key, value) VALUES ('coverage_start_ts', ?)",
                        (repr(float(min_ts)),),
                    )
                sdb.execute(
                    "INSERT OR REPLACE INTO archive_meta (key, value) VALUES ('slice_month', ?)",
                    (month,),
                )
        finally:
            sdb.close()

        db_digest = hashlib.sha256(slice_db_path.read_bytes()).hexdigest()
        manifest = {
            "format": 1,
            "kind": "system_logs_monthly_archive",
            "month": month,
            "sealed": bool(sealed),
            "count": len(matched_rows),
            "min_ts": min_ts,
            "max_ts": max_ts,
            "created_at": time.time(),
            "files": [
                {
                    "name": db_member,
                    "size": slice_db_path.stat().st_size,
                    "sha256": db_digest,
                }
            ],
        }
        tmp_zip = out_path.with_name(f".tmp-{out_path.name}")
        try:
            with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                zf.write(slice_db_path, db_member)
                zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            os.replace(tmp_zip, out_path)
        finally:
            if tmp_zip.exists():
                tmp_zip.unlink(missing_ok=True)

    zip_sha = hashlib.sha256(out_path.read_bytes()).hexdigest()
    return {
        "ok": True,
        "month": month,
        "sealed": bool(sealed),
        "count": len(matched_rows),
        "min_ts": min_ts,
        "max_ts": max_ts,
        "path": out_path,
        "sha256": zip_sha,
        "size_bytes": out_path.stat().st_size,
    }


def merge_archive_bundle_into_db(
    bundle_zip: Path | str,
    *,
    log_db_path: Path | str | None = None,
    archive_db_path: Path | str | None = None,
) -> dict:
    """校验月度日志归档包并幂等合并进目标 system_logs_archive.db（已存在记录不覆盖）。"""
    import hashlib
    import tempfile
    import zipfile

    b_path = Path(bundle_zip)
    l_path = resolve_log_db_path(log_db_path)
    a_path = resolve_archive_db_path(archive_db_path, log_db_path=l_path)

    with zipfile.ZipFile(b_path) as zf:
        names = zf.namelist()
        if "manifest.json" not in names:
            raise ValueError(f"月度归档包缺少 manifest.json：{b_path.name}")
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        db_entries = [f for f in manifest.get("files", []) if str(f.get("name", "")).endswith(".db")]
        if not db_entries:
            raise ValueError(f"月度归档包未登记 .db 文件：{b_path.name}")
        target_member = db_entries[0]["name"]
        expected_sha = db_entries[0].get("sha256")
        if target_member not in names:
            raise ValueError(f"月度归档包缺失成员：{target_member}")
        if "/" in target_member or "\\" in target_member or ".." in target_member:
            raise ValueError(f"月度归档包成员路径非法：{target_member}")

        with tempfile.TemporaryDirectory(prefix="log-month-merge-") as staging:
            extracted_db = Path(staging) / target_member
            extracted_db.write_bytes(zf.read(target_member))
            if expected_sha and hashlib.sha256(extracted_db.read_bytes()).hexdigest() != expected_sha:
                raise ValueError(f"月度归档包 SHA-256 校验失败：{b_path.name}")

            sdb = sqlite3.connect(str(extracted_db))
            try:
                src_rows = sdb.execute(
                    "SELECT id, started_at, finished_at, duration_seconds, scope, room_id, conv_id, "
                    "provider, model, model_key, source, category, status, has_error, "
                    "msg_id, turn_id, redacted, migrated_from_cache, payload, archived_at, updated_at "
                    "FROM log_archive"
                ).fetchall()
                src_tools = sdb.execute(
                    "SELECT log_id, seq, tool_name, mechanism, status FROM log_archive_tools"
                ).fetchall()
            finally:
                sdb.close()

    tools_by_id: dict[str, list[tuple]] = {}
    for t in src_tools:
        tools_by_id.setdefault(str(t[0]), []).append(t)

    inserted = 0
    skipped = 0
    with _ARCHIVE_WRITE_LOCK:
        with connect_archive(a_path, log_db_path=l_path) as adb:
            for row in src_rows:
                lid = str(row[0])
                exists = adb.execute("SELECT 1 FROM log_archive WHERE id = ?", (lid,)).fetchone()
                if exists:
                    skipped += 1
                    continue
                adb.execute(
                    "INSERT INTO log_archive ("
                    "id, started_at, finished_at, duration_seconds, scope, room_id, conv_id, "
                    "provider, model, model_key, source, category, status, has_error, "
                    "msg_id, turn_id, redacted, migrated_from_cache, payload, archived_at, updated_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    row,
                )
                t_rows = tools_by_id.get(lid) or []
                if t_rows:
                    adb.executemany(
                        "INSERT OR IGNORE INTO log_archive_tools (log_id, seq, tool_name, mechanism, status) VALUES (?, ?, ?, ?, ?)",
                        t_rows,
                    )
                _update_coverage_start(adb, _safe_float(row[1]))
                inserted += 1

    return {"month": manifest.get("month"), "inserted": inserted, "skipped": skipped}


def register_archive_routes(router) -> None:
    """将长期归档查询、详情、导出、迁移与确认删除端点注册到系统日志路由器。"""

    @router.get("/api/system-logs/archive/filters", dependencies=[Depends(require_local_request)])
    def api_archive_filters():
        return get_archive_filter_options()

    @router.get("/api/system-logs/archive/export", dependencies=[Depends(require_local_request)])
    def api_archive_export(
        format: str = "jsonl",
        start_ts: float | None = None,
        end_ts: float | None = None,
        scope: str | None = None,
        conv_id: str | None = None,
        room_id: str | None = None,
        model: str | None = None,
        provider: str | None = None,
        category: str | None = None,
        tool_name: str | None = None,
        tool_status: str | None = None,
        status: str | None = None,
        q: str | None = None,
    ):
        norm_fmt = str(format or "jsonl").strip().lower()
        if norm_fmt not in ("json", "jsonl"):
            raise HTTPException(400, "format 仅支持 json 或 jsonl")
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        ext = "json" if norm_fmt == "json" else "jsonl"
        media = "application/json; charset=utf-8" if norm_fmt == "json" else "application/x-ndjson; charset=utf-8"
        stream = iter_archive_export(
            fmt=norm_fmt,
            start_ts=start_ts,
            end_ts=end_ts,
            scope=scope,
            conv_id=conv_id,
            room_id=room_id,
            model=model,
            provider=provider,
            category=category,
            tool_name=tool_name,
            tool_status=tool_status,
            status=status,
            q=q,
        )
        return StreamingResponse(
            stream,
            media_type=media,
            headers={
                "Content-Disposition": f'attachment; filename="system-logs-archive-{stamp}.{ext}"',
                "Cache-Control": "no-store",
            },
        )

    @router.get("/api/system-logs/archive", dependencies=[Depends(require_local_request)])
    def api_archive_list(
        page: int = 1,
        page_size: int = 20,
        start_ts: float | None = None,
        end_ts: float | None = None,
        scope: str | None = None,
        conv_id: str | None = None,
        room_id: str | None = None,
        model: str | None = None,
        provider: str | None = None,
        category: str | None = None,
        tool_name: str | None = None,
        tool_status: str | None = None,
        status: str | None = None,
        q: str | None = None,
    ):
        return query_archive_logs(
            page=page,
            page_size=page_size,
            start_ts=start_ts,
            end_ts=end_ts,
            scope=scope,
            conv_id=conv_id,
            room_id=room_id,
            model=model,
            provider=provider,
            category=category,
            tool_name=tool_name,
            tool_status=tool_status,
            status=status,
            q=q,
        )

    @router.post("/api/system-logs/archive/migrate", dependencies=[Depends(require_local_request)])
    def api_archive_migrate():
        return migrate_cache_logs_to_archive()

    @router.get("/api/system-logs/archive/{log_id}", dependencies=[Depends(require_local_request)])
    def api_archive_detail(log_id: str):
        detail = get_archive_log_detail(log_id)
        if detail is None:
            raise HTTPException(404, f"未找到归档日志：{log_id}")
        return detail

    @router.delete("/api/system-logs/archive/{log_id}", dependencies=[Depends(require_local_request)])
    def api_archive_delete_one(log_id: str, confirm: bool = False):
        return delete_archive_log(log_id, confirm=confirm)

    @router.delete("/api/system-logs/archive", dependencies=[Depends(require_local_request)])
    def api_archive_clear(
        confirm: bool = False,
        confirm_phrase: str = "",
        scope: str | None = None,
        conv_id: str | None = None,
        room_id: str | None = None,
        before_ts: float | None = None,
    ):
        return clear_archive_logs(
            confirm=confirm,
            confirm_phrase=confirm_phrase,
            scope=scope,
            conv_id=conv_id,
            room_id=room_id,
            before_ts=before_ts,
        )
