"""Small local sqlite store (data/study.db): shelves, AI authorship, read marks.

Books and comments are never copied here; only coread ids are referenced.
Columns reserved for later phases: shelf.source/source_url/added_by/snapshot_at
(article import) and marks.kind (read-ahead / sent-to-chat).
"""
from __future__ import annotations

import json
import sqlite3
import secrets
import threading
import time

from . import config as study_config

_lock = threading.Lock()
_ready = False

SCHEMA = """
CREATE TABLE IF NOT EXISTS shelf(
  book_id INTEGER PRIMARY KEY,
  owner TEXT NOT NULL DEFAULT 'user',
  members TEXT NOT NULL DEFAULT '[]',
  source TEXT NOT NULL DEFAULT 'book',
  source_url TEXT,
  added_by TEXT,
  added_at REAL,
  snapshot_at REAL,
  updated_at REAL
);
CREATE TABLE IF NOT EXISTS authorship(
  comment_id INTEGER PRIMARY KEY,
  book_id INTEGER NOT NULL,
  speaker TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_references(
  token TEXT PRIMARY KEY,
  book_id INTEGER NOT NULL,
  note_id INTEGER NOT NULL,
  library_generation TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS marks(
  comment_id INTEGER NOT NULL,
  speaker TEXT NOT NULL,
  book_id INTEGER NOT NULL,
  kind TEXT NOT NULL DEFAULT 'reply',
  status TEXT NOT NULL,
  reply_id INTEGER,
  detail TEXT,
  updated_at REAL NOT NULL,
  PRIMARY KEY(comment_id, speaker, kind)
);
"""


def _connect() -> sqlite3.Connection:
    global _ready
    db = sqlite3.connect(study_config.data_dir() / study_config.DB_NAME, timeout=5)
    db.row_factory = sqlite3.Row
    if not _ready:
        with _lock:
            db.executescript(SCHEMA)
            _ready = True
    return db


def _members(raw) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        value = []
    return [m for m in value if m in study_config.SPEAKERS]


def shelf_records(book_ids) -> dict[int, dict]:
    """Shelf info for each coread book; books without a record belong to 知."""
    with _connect() as db:
        rows = {r["book_id"]: r for r in db.execute("SELECT * FROM shelf")}
    out = {}
    for bid in book_ids:
        r = rows.get(int(bid))
        owner = r["owner"] if r and r["owner"] in study_config.SPEAKERS else "user"
        members = [m for m in (_members(r["members"]) if r else []) if m != owner]
        out[int(bid)] = {"owner": owner, "members": members,
                         "source": (r["source"] if r else "book"),
                         "source_url": (r["source_url"] if r else None)}
    return out


def set_members(book_id: int, members, owner: str | None = None) -> dict:
    current = shelf_records([book_id])[int(book_id)]
    owner = owner if owner in study_config.SPEAKERS else current["owner"]
    clean = sorted({m for m in members if m in study_config.SPEAKERS and m != owner})
    with _connect() as db:
        db.execute(
            "INSERT INTO shelf(book_id, owner, members, updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(book_id) DO UPDATE SET owner=excluded.owner, members=excluded.members, updated_at=excluded.updated_at",
            (int(book_id), owner, json.dumps(clean), time.time()))
    return {"owner": owner, "members": clean}


def on_shelf(record: dict, speaker: str) -> bool:
    return record["owner"] == speaker or speaker in record["members"]


def record_author(comment_id: int, book_id: int, speaker: str) -> None:
    with _connect() as db:
        db.execute("INSERT OR REPLACE INTO authorship VALUES(?,?,?,?)",
                   (int(comment_id), int(book_id), speaker, time.time()))


def authors(book_id: int) -> dict[int, str]:
    with _connect() as db:
        return {r["comment_id"]: r["speaker"]
                for r in db.execute("SELECT comment_id, speaker FROM authorship WHERE book_id=?", (int(book_id),))}


def forget_author(comment_id: int) -> None:
    with _connect() as db:
        db.execute("DELETE FROM authorship WHERE comment_id=?", (int(comment_id),))
        db.execute("DELETE FROM marks WHERE comment_id=? OR reply_id=?", (int(comment_id), int(comment_id)))


def set_mark(comment_id: int, speaker: str, book_id: int, status: str,
             reply_id: int | None = None, detail: str = "", kind: str = "reply") -> None:
    with _connect() as db:
        db.execute("INSERT OR REPLACE INTO marks VALUES(?,?,?,?,?,?,?,?)",
                   (int(comment_id), speaker, int(book_id), kind, status, reply_id, detail[:300], time.time()))


def marks(book_id: int) -> list[dict]:
    with _connect() as db:
        return [dict(r) for r in db.execute(
            "SELECT comment_id, speaker, kind, status, reply_id, detail, updated_at FROM marks WHERE book_id=?",
            (int(book_id),))]

def save_chat_reference(book_id: int, note_id: int, generation: str) -> str:
    token = secrets.token_hex(16)
    with _connect() as db:
        db.execute("INSERT INTO chat_references VALUES (?,?,?,?)", (token, book_id, note_id, generation))
    return token


def chat_reference(token: str) -> dict | None:
    with _connect() as db:
        row = db.execute("SELECT * FROM chat_references WHERE token=?", (token,)).fetchone()
    return dict(row) if row else None
