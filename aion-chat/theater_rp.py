"""
小剧场 · RP 核心增强后端模块。

负责三项独立能力的持久化与校验（均动态读取 config.DATA_DIR，不改动 chat.db 表结构）：
1. 角色头像：安全解码、去元数据、缩放并原子存储为 WebP（回退 PNG）。
2. 独立玩家马甲（User Persona）：小剧场专属玩家身份管理与对话绑定。
3. 小剧场独立推理强度：不连累主聊天全局配置的独立 reasoning_effort 设置。
"""

from __future__ import annotations

import io
import json
import os
import re
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from PIL import Image, ImageOps

import config

MAX_AVATAR_BYTES = 15 * 1024 * 1024
MAX_AVATAR_DIM = 1024
AVATAR_URL_PREFIX = "/api/theater/personas/avatar/"
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_SAFE_PID_RE = re.compile(r"[^A-Za-z0-9_-]+")

MAX_USER_PERSONAS = 100
MAX_USER_PERSONA_NAME = 80
MAX_USER_PERSONA_DESC = 8000

VALID_REASONING_EFFORTS = ("", "low", "medium", "high")


def _avatars_dir() -> Path:
    return config.DATA_DIR / "theater_avatars"


def _user_personas_path() -> Path:
    return config.DATA_DIR / "theater_user_personas.json"


def _rp_settings_path() -> Path:
    return config.DATA_DIR / "theater_rp_settings.json"


def _atomic_write_json(path: Path, payload_obj: Any, prefix: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload_obj, ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _atomic_write_bytes(path: Path, data: bytes, prefix: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ══════════════════════════════════════════════════
#  1. 角色头像处理与安全读取
# ══════════════════════════════════════════════════

def resolve_avatar_path(filename: str) -> Optional[Path]:
    name = str(filename or "").strip()
    if not name or "/" in name or "\\" in name or ".." in name:
        return None
    if not _SAFE_FILENAME_RE.match(name):
        return None
    root = _avatars_dir().resolve()
    try:
        candidate = (root / name).resolve()
    except OSError:
        return None
    if not candidate.is_relative_to(root) or not candidate.is_file():
        return None
    return candidate


def delete_avatar_url(avatar_url: str) -> None:
    url = str(avatar_url or "").strip()
    if not url.startswith(AVATAR_URL_PREFIX):
        return
    fname = url[len(AVATAR_URL_PREFIX):].strip()
    path = resolve_avatar_path(fname)
    if path is not None:
        try:
            path.unlink()
        except OSError:
            pass


def _encode_avatar_image(data: bytes) -> tuple[bytes, str]:
    if not data:
        raise ValueError("图片文件是空的")
    if len(data) > MAX_AVATAR_BYTES:
        raise ValueError("图片太大（上限 15MB）")

    try:
        with Image.open(io.BytesIO(data)) as probe:
            probe.verify()
        with Image.open(io.BytesIO(data)) as img:
            img = ImageOps.exif_transpose(img)
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                converted = img.convert("RGBA")
            else:
                converted = img.convert("RGB")
            if max(converted.size) > MAX_AVATAR_DIM:
                resampling = getattr(Image, "Resampling", Image).LANCZOS
                converted.thumbnail((MAX_AVATAR_DIM, MAX_AVATAR_DIM), resampling)
            # 创建无 EXIF/tEXt/chara 冗余块的新画布
            clean = Image.frombytes(converted.mode, converted.size, converted.tobytes())
            buf = io.BytesIO()
            try:
                clean.save(buf, format="WEBP", quality=88, method=4)
                return buf.getvalue(), "webp"
            except Exception:
                buf = io.BytesIO()
                clean.save(buf, format="PNG", optimize=True)
                return buf.getvalue(), "png"
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("无法识别的图片文件，请上传 PNG / JPG / WebP 图片") from exc


def save_persona_avatar(
    persona_id: str,
    data: bytes,
    filename: str = "",
    old_url: str = "",
) -> str:
    encoded, ext = _encode_avatar_image(data)
    safe_pid = _SAFE_PID_RE.sub("", str(persona_id or "")).strip()[:32] or "role"
    fname = f"{safe_pid}_{uuid.uuid4().hex[:8]}.{ext}"
    target = _avatars_dir() / fname
    _atomic_write_bytes(target, encoded, ".theater_avatar.")
    new_url = f"{AVATAR_URL_PREFIX}{fname}"
    if old_url and old_url != new_url:
        delete_avatar_url(old_url)
    return new_url


# ══════════════════════════════════════════════════
#  2. 独立玩家马甲（User Personas）
# ══════════════════════════════════════════════════

def _normalize_user_persona_item(raw: Any) -> Optional[dict]:
    if not isinstance(raw, dict):
        return None
    uid = str(raw.get("id") or "").strip()
    name = str(raw.get("name") or "").strip()[:MAX_USER_PERSONA_NAME]
    if not uid or not name:
        return None
    desc = str(raw.get("description") or "")[:MAX_USER_PERSONA_DESC]
    now = time.time()
    try:
        created_at = float(raw.get("created_at") or now)
    except (TypeError, ValueError):
        created_at = now
    try:
        updated_at = float(raw.get("updated_at") or created_at)
    except (TypeError, ValueError):
        updated_at = created_at
    return {
        "id": uid,
        "name": name,
        "description": desc,
        "created_at": created_at,
        "updated_at": updated_at,
    }


def load_user_personas_store() -> dict:
    path = _user_personas_path()
    empty = {"items": [], "bindings": {}}
    if not path.exists():
        return empty
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return empty
    if not isinstance(raw, dict):
        return empty

    items: list[dict] = []
    seen_ids: set[str] = set()
    for row in (raw.get("items") or [])[:MAX_USER_PERSONAS]:
        norm = _normalize_user_persona_item(row)
        if norm and norm["id"] not in seen_ids:
            seen_ids.add(norm["id"])
            items.append(norm)

    bindings: dict[str, str] = {}
    raw_bindings = raw.get("bindings") or {}
    if isinstance(raw_bindings, dict):
        for cid, uid in raw_bindings.items():
            c_key = str(cid or "").strip()
            u_val = str(uid or "").strip()
            if c_key and u_val in seen_ids:
                bindings[c_key] = u_val

    return {"items": items, "bindings": bindings}


def save_user_personas_store(store: dict) -> dict:
    items: list[dict] = []
    seen_ids: set[str] = set()
    for row in (store.get("items") or [])[:MAX_USER_PERSONAS]:
        norm = _normalize_user_persona_item(row)
        if norm and norm["id"] not in seen_ids:
            seen_ids.add(norm["id"])
            items.append(norm)

    bindings: dict[str, str] = {}
    for cid, uid in (store.get("bindings") or {}).items():
        c_key = str(cid or "").strip()
        u_val = str(uid or "").strip()
        if c_key and u_val in seen_ids:
            bindings[c_key] = u_val

    clean = {"items": items, "bindings": bindings}
    _atomic_write_json(_user_personas_path(), clean, ".theater_up.")
    return clean


def list_user_personas() -> list[dict]:
    return load_user_personas_store()["items"]


def get_user_persona(uid: str) -> Optional[dict]:
    target = str(uid or "").strip()
    if not target:
        return None
    for item in list_user_personas():
        if item["id"] == target:
            return item
    return None


def create_user_persona(name: str, description: str = "") -> dict:
    clean_name = str(name or "").strip()[:MAX_USER_PERSONA_NAME]
    if not clean_name:
        raise ValueError("玩家马甲名字不能为空")
    store = load_user_personas_store()
    if len(store["items"]) >= MAX_USER_PERSONAS:
        raise ValueError("玩家马甲数量已达上限")
    now = time.time()
    item = {
        "id": "up_" + uuid.uuid4().hex[:8],
        "name": clean_name,
        "description": str(description or "")[:MAX_USER_PERSONA_DESC],
        "created_at": now,
        "updated_at": now,
    }
    store["items"].append(item)
    save_user_personas_store(store)
    return item


def update_user_persona(
    uid: str,
    *,
    name: Optional[str] = None,
    description: Optional[str] = None,
) -> Optional[dict]:
    target = str(uid or "").strip()
    if not target:
        return None
    store = load_user_personas_store()
    for item in store["items"]:
        if item["id"] == target:
            if name is not None:
                clean_name = str(name).strip()[:MAX_USER_PERSONA_NAME]
                if not clean_name:
                    raise ValueError("玩家马甲名字不能为空")
                item["name"] = clean_name
            if description is not None:
                item["description"] = str(description)[:MAX_USER_PERSONA_DESC]
            item["updated_at"] = time.time()
            save_user_personas_store(store)
            return item
    return None


def delete_user_persona(uid: str) -> bool:
    target = str(uid or "").strip()
    if not target:
        return False
    store = load_user_personas_store()
    before = len(store["items"])
    store["items"] = [it for it in store["items"] if it["id"] != target]
    if len(store["items"]) == before:
        return False
    store["bindings"] = {
        cid: bound_uid for cid, bound_uid in store["bindings"].items() if bound_uid != target
    }
    save_user_personas_store(store)
    return True


def get_conv_user_persona_id(conv_id: str) -> str:
    cid = str(conv_id or "").strip()
    if not cid:
        return ""
    return load_user_personas_store()["bindings"].get(cid, "")


def get_conv_user_persona(conv_id: str) -> Optional[dict]:
    uid = get_conv_user_persona_id(conv_id)
    return get_user_persona(uid) if uid else None


def bind_conv_user_persona(conv_id: str, user_persona_id: str = "") -> str:
    cid = str(conv_id or "").strip()
    uid = str(user_persona_id or "").strip()
    if not cid:
        return ""
    store = load_user_personas_store()
    if uid:
        if not any(it["id"] == uid for it in store["items"]):
            raise ValueError("玩家马甲不存在")
        store["bindings"][cid] = uid
    else:
        store["bindings"].pop(cid, None)
    save_user_personas_store(store)
    return uid


def copy_conv_bindings(src_conv_id: str, dst_conv_id: str) -> str:
    src = str(src_conv_id or "").strip()
    dst = str(dst_conv_id or "").strip()
    if not src or not dst:
        return ""
    store = load_user_personas_store()
    uid = store["bindings"].get(src, "")
    if uid:
        store["bindings"][dst] = uid
        save_user_personas_store(store)
    return uid


def cleanup_conversation(conv_id: str) -> None:
    cid = str(conv_id or "").strip()
    if not cid:
        return
    store = load_user_personas_store()
    if cid in store["bindings"]:
        store["bindings"].pop(cid, None)
        save_user_personas_store(store)


# ══════════════════════════════════════════════════
#  3. 小剧场独立推理强度
# ══════════════════════════════════════════════════

def normalize_effort(raw: Any) -> str:
    val = str(raw or "").strip().lower()
    return val if val in VALID_REASONING_EFFORTS else ""


def load_rp_settings() -> dict:
    path = _rp_settings_path()
    if not path.exists():
        return {"reasoning_effort": ""}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"reasoning_effort": ""}
    if not isinstance(raw, dict):
        return {"reasoning_effort": ""}
    return {"reasoning_effort": normalize_effort(raw.get("reasoning_effort"))}


def save_rp_settings(raw: dict) -> dict:
    clean = {"reasoning_effort": normalize_effort((raw or {}).get("reasoning_effort"))}
    _atomic_write_json(_rp_settings_path(), clean, ".theater_rp_cfg.")
    return clean


def resolve_effort(explicit: Optional[str] = None) -> str:
    norm_explicit = normalize_effort(explicit)
    if norm_explicit:
        return norm_explicit
    return load_rp_settings()["reasoning_effort"]
