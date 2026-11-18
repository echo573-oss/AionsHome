"""Local, untracked configuration for the study room.

Everything sensitive stays outside git: ``data/study.json`` (data/ is ignored)
or environment variables. Example::

    {
      "password_file": "D:/path/to/coread-password.txt",
      "lumi_prefix": "【Lumi】"
    }

``AIONSHOME_COREAD_PASSWORD_FILE`` overrides ``password_file``. The password
itself is never logged, returned to the browser or written anywhere else.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

CONFIG_NAME = "study.json"
OAUTH_STATE_NAME = "study_coread_oauth.json"
DB_NAME = "study.db"

# Speaker keys follow the chatroom convention: user / aion / connor.
SPEAKERS = ("user", "aion", "connor")
AI_SPEAKERS = ("aion", "connor")
DEFAULT_LUMI_PREFIX = "【Lumi】"


def data_dir() -> Path:
    from config import DATA_DIR

    return Path(DATA_DIR)


def load() -> dict[str, Any]:
    path = data_dir() / CONFIG_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        data = {}
    return data if isinstance(data, dict) else {}


def password_file() -> Path | None:
    raw = os.environ.get("AIONSHOME_COREAD_PASSWORD_FILE") or load().get("password_file") or ""
    raw = str(raw).strip()
    return Path(raw) if raw else None


def read_password() -> str:
    path = password_file()
    if not path or not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def lumi_prefix() -> str:
    return str(load().get("lumi_prefix") or DEFAULT_LUMI_PREFIX)


def names() -> dict[str, str]:
    """Display names from the chatroom settings (知 / 岚 / Lumi by default)."""
    try:
        from chatroom import get_chatroom_names

        user, aion, connor = get_chatroom_names()
    except Exception:
        user, aion, connor = "知", "岚", "Lumi"
    return {"user": user or "知", "aion": aion or "岚", "connor": connor or "Lumi"}
