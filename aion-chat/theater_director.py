"""
小剧场 · 导演便签（Author's Note）存储与编译。

每个对话独立保存轻量级写作指引（视角 / 篇幅 / 互动权限 + 一句话氛围/剧情方向），
发送或重新生成时在后台夹带到最新用户消息附近，不污染数据库原文与前端气泡，也不破坏前缀缓存。
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

import config
import theater_lore

MAX_NOTE_CHARS = 4000
MAX_RECORDS = 1000

POV_OPTIONS = {
    "": "",
    "first": "叙述视角：使用第一人称，以“我”亲历叙述主角（{user_name}）的所见所感，其他人物用姓名或他/她。",
    "second": "叙述视角：使用第二人称，以“你”叙述主角（{user_name}）视角，其他人物用姓名或他/她。",
    "third": "叙述视角：使用第三人称视角，用姓名或他/她称呼各位人物。",
    "char_first": "叙述视角：由 {char_name} 自称“我”进行第一人称叙述，称呼 {user_name} 为“你”。",
}

LENGTH_OPTIONS = {
    "": "",
    "short": "篇幅目标：本轮正文约 400～600 字，节奏干脆利落。",
    "medium": "篇幅目标：本轮正文约 800～1200 字，细节与对话均衡展开。",
    "long": "篇幅目标：本轮正文约 1500～2200 字，充分展开环境氛围、神态动作与对话拉扯。",
}

SPEECH_OPTIONS = {
    "": "",
    "no_hijack": "互动权限：不抢话，绝不替主角（{user_name}）擅自开口说话、行动或做决定，将回应空间留给玩家。",
    "expand": "互动权限：复述并扩写，将玩家发来的简短意图或动作自然扩写成有细节、神态和交锋的完整场面，但不代做重大决定。",
    "hijack": "互动权限：适度抢话，在自然对话往来中可顺手替主角补写自然台词与微反应以保持流场连贯，重大立场与决定仍交还玩家。",
}


def _notes_path() -> Path:
    return config.DATA_DIR / "theater_director_notes.json"


def default_note() -> dict:
    return {
        "enabled": True,
        "pov": "",
        "length": "",
        "speech": "",
        "note": "",
        "updated_at": 0.0,
    }


def _coerce_bool(value: Any, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("false", "0", "no", "off"):
            return False
        if low in ("true", "1", "yes", "on"):
            return True
    return default


def _coerce_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def normalize_note(raw: Any) -> dict:
    if not isinstance(raw, dict):
        return default_note()
    pov = str(raw.get("pov") or "").strip()
    if pov not in POV_OPTIONS:
        pov = ""
    length = str(raw.get("length") or "").strip()
    if length not in LENGTH_OPTIONS:
        length = ""
    speech = str(raw.get("speech") or "").strip()
    if speech not in SPEECH_OPTIONS:
        speech = ""
    note_raw = raw.get("note")
    note = "" if note_raw is None else str(note_raw)
    if len(note) > MAX_NOTE_CHARS:
        note = note[:MAX_NOTE_CHARS]
    return {
        "enabled": _coerce_bool(raw.get("enabled"), True),
        "pov": pov,
        "length": length,
        "speech": speech,
        "note": note,
        "updated_at": _coerce_float(raw.get("updated_at"), 0.0),
    }


def has_active_content(raw: Any) -> bool:
    norm = normalize_note(raw)
    if not norm["enabled"]:
        return False
    return bool(norm["pov"] or norm["length"] or norm["speech"] or norm["note"].strip())


def load_all_notes() -> dict[str, dict]:
    path = _notes_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    result: dict[str, dict] = {}
    for cid, raw in data.items():
        key = str(cid or "").strip()
        if key and isinstance(raw, dict):
            result[key] = normalize_note(raw)
    return result


def save_all_notes(data: dict) -> None:
    path = _notes_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    cleaned: list[tuple[str, dict]] = []
    for cid, raw in (data or {}).items():
        key = str(cid or "").strip()
        if not key or not isinstance(raw, dict):
            continue
        cleaned.append((key, normalize_note(raw)))
    if len(cleaned) > MAX_RECORDS:
        cleaned.sort(key=lambda item: item[1]["updated_at"], reverse=True)
        cleaned = cleaned[:MAX_RECORDS]
    payload = json.dumps(dict(cleaned), ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(prefix=".theater_director.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def get_note(conv_id: str) -> dict:
    cid = str(conv_id or "").strip()
    if not cid:
        return default_note()
    return load_all_notes().get(cid) or default_note()


def save_note(conv_id: str, raw: Any) -> dict:
    cid = str(conv_id or "").strip()
    if not cid:
        return default_note()
    norm = normalize_note(raw)
    norm["updated_at"] = time.time()
    all_notes = load_all_notes()
    all_notes[cid] = norm
    save_all_notes(all_notes)
    return norm


def delete_note(conv_id: str) -> None:
    cid = str(conv_id or "").strip()
    if not cid:
        return
    all_notes = load_all_notes()
    if cid in all_notes:
        all_notes.pop(cid, None)
        save_all_notes(all_notes)


def compile_director_note(raw: Any, *, char_name: str = "", user_name: str = "") -> str:
    norm = normalize_note(raw)
    if not norm["enabled"]:
        return ""
    c_name = (char_name or "").strip() or "角色"
    u_name = (user_name or "").strip() or "玩家"
    parts: list[str] = []
    if norm["pov"]:
        parts.append(POV_OPTIONS[norm["pov"]].format(char_name=c_name, user_name=u_name))
    if norm["length"]:
        parts.append(LENGTH_OPTIONS[norm["length"]])
    if norm["speech"]:
        parts.append(SPEECH_OPTIONS[norm["speech"]].format(char_name=c_name, user_name=u_name))
    note_text = norm["note"].strip()
    if note_text:
        applied = theater_lore.apply_macros(note_text, c_name, u_name)
        if applied:
            parts.append(f"当前剧情与氛围要求：{applied}")
    return "\n".join(parts)
