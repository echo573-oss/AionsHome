"""独立的小剧场系统日志；沿用模型出站钩子，不进入私聊缓存及长期档案。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from threading import Lock

from config import DB_PATH

LOG_DB_PATH = DB_PATH.with_name("theater_system_logs.db")
LIMIT = 100
TOTAL_LIMIT = 2000
_WRITE_LOCK = Lock()
_DELETED = set()
_LIST_FIELDS = (
    "log_id", "started_at", "finished_at", "duration_seconds", "model", "model_key",
    "provider", "status", "prompt_source", "prompt_count", "theater",
)


@contextmanager
def _connect():
    with closing(sqlite3.connect(LOG_DB_PATH, timeout=5)) as db, db:  # guard: allow-bare-sqlite (theater_system_logs.db)
        db.execute(
            "CREATE TABLE IF NOT EXISTS theater_logs ("
            "id TEXT PRIMARY KEY, conv_id TEXT NOT NULL, started REAL NOT NULL, "
            "header TEXT NOT NULL, payload TEXT NOT NULL)"
        )
        db.execute("CREATE INDEX IF NOT EXISTS idx_theater_logs_conv ON theater_logs(conv_id, started DESC)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_theater_logs_started ON theater_logs(started DESC)")
        yield db


def strip_media(value):
    """保留出站结构与媒体类型，不把内联图片、音频、视频再落盘一份。"""
    if isinstance(value, dict):
        media_shape = (
            value.get("type") in ("input_audio", "input_video")
            or bool(value.get("mime_type") or value.get("mimeType"))
        )
        result = {}
        for key, v in value.items():
            if key == "image_url" and isinstance(v, str) and v.startswith("data:"):
                result[key] = v.partition(";")[0] + "（媒体数据未保存）"
            elif key in ("data", "base64") and (media_shape or isinstance(v, (bytes, bytearray))):
                result[key] = "（媒体数据未保存）"
            elif key in ("inline_data", "inlineData", "input_audio", "input_video") and isinstance(v, dict):
                result[key] = {k: ("（媒体数据未保存）" if k in ("data", "base64") else strip_media(x)) for k, x in v.items()}
            else:
                result[key] = strip_media(v)
        return result
    if isinstance(value, (tuple, list)):
        return [strip_media(item) for item in value]
    if isinstance(value, str) and value.startswith("data:") and ";base64," in value:
        return value.split(";base64,", 1)[0] + "（媒体数据未保存）"
    if isinstance(value, (bytes, bytearray)):
        return "（媒体数据未保存）"
    return value


def save(entry):
    """只收已脱敏的日志快照。按剧场留最近 100 条，总量也有上限。"""
    conv_id = entry["theater"]["conv_id"]
    # 主界面只需实际请求、模型、参数、用量和错误；不再保存另一份生成正文及思考。
    payload = {k: v for k, v in entry.items() if k not in ("output_data", "output_text", "reasoning_content")}
    header = {k: payload[k] for k in _LIST_FIELDS if k in payload}
    with _WRITE_LOCK:
        if conv_id in _DELETED:
            return
        with _connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO theater_logs(id, conv_id, started, header, payload) VALUES (?, ?, ?, ?, ?)",
                (entry["log_id"], conv_id, entry["started_at"],
                 json.dumps(header, ensure_ascii=False), json.dumps(payload, ensure_ascii=False, default=str)),
            )
            db.execute(
                "DELETE FROM theater_logs WHERE conv_id=? AND rowid IN ("
                "SELECT rowid FROM theater_logs WHERE conv_id=? ORDER BY started DESC, rowid DESC LIMIT -1 OFFSET ?)",
                (conv_id, conv_id, LIMIT),
            )
            db.execute(
                "DELETE FROM theater_logs WHERE rowid IN ("
                "SELECT rowid FROM theater_logs ORDER BY started DESC, rowid DESC LIMIT -1 OFFSET ?)",
                (TOTAL_LIMIT,),
            )


def recent(conv_id):
    if not LOG_DB_PATH.is_file():
        return []
    with _connect() as db:
        rows = db.execute(
            "SELECT header FROM theater_logs WHERE conv_id=? ORDER BY started DESC, rowid DESC LIMIT ?",
            (conv_id, LIMIT),
        )
        return [json.loads(r[0]) for r in rows]


def detail(conv_id, log_id):
    if not LOG_DB_PATH.is_file():
        return None
    with _connect() as db:
        row = db.execute(
            "SELECT payload FROM theater_logs WHERE conv_id=? AND id=?", (conv_id, log_id)
        ).fetchone()
    return json.loads(row[0]) if row else None


def purge_conversation(conv_id):
    # 禁止已被删除剧场中迟到的模型调用把日志写回来。
    with _WRITE_LOCK:
        _DELETED.add(conv_id)
        if not LOG_DB_PATH.is_file():
            return
        with _connect() as db:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("DELETE FROM theater_logs WHERE conv_id=?", (conv_id,))
