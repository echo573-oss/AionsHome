"""小剧场 · SillyTavern 对话预设管理、中文体检、宏预览与纯文本正则路由（挂在 /api/theater 下）。"""

import asyncio
import json
import random
import time
from typing import Any, List, Optional
from urllib.parse import quote

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from database import get_db
import theater_presets as tp

router = APIRouter(tags=["theater-presets"])  # 前缀来自 routes/theater.py 的 /api/theater


class ModelDefaultRequest(BaseModel):
    model: str = ""
    preset_id: str = ""


class PresetPreviewRequest(BaseModel):
    preset_id: str = ""
    preset: Optional[dict] = None
    persona_id: str = ""
    conv_id: str = ""
    sample_input: str = ""


class RegexTestRequest(BaseModel):
    find_regex: str = ""
    replace_string: str = ""
    trim_strings: List[str] = []
    text: str = ""
    markdown_only: bool = False
    prompt_only: bool = False
    char_name: str = ""
    user_name: str = ""


def _preset_summary(preset: dict) -> dict:
    ins = tp.inspect_preset(preset)
    warn_count = sum(ins["enabled_warnings"].values())
    return {
        "id": preset["id"],
        "name": preset["name"],
        "description": preset.get("description", ""),
        "entry_count": ins["total_entries"],
        "enabled_count": ins["enabled_count"],
        "effective_count": ins["effective_count"],
        "warning_count": warn_count,
        "created_at": preset.get("created_at"),
        "updated_at": preset.get("updated_at"),
    }


async def _read_upload(file: UploadFile, limit: int) -> bytes:
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(status_code=413, detail=f"文件太大（上限 {limit // (1024 * 1024)}MB）")
    if not data:
        raise HTTPException(status_code=400, detail="文件是空的")
    return data


# ══════════════════════════════════════════════════
#  模型默认预设绑定（必须在 PUT /presets/{preset_id} 之前注册）
# ══════════════════════════════════════════════════

@router.put("/presets/model-default")
async def set_model_default_preset(body: ModelDefaultRequest):
    model_key = body.model.strip()
    if not model_key:
        raise HTTPException(status_code=400, detail="请先选择一个模型")
    pid = body.preset_id.strip()
    if pid and pid != tp.PRESET_DISABLED_SENTINEL and not tp.get_preset(pid):
        raise HTTPException(status_code=404, detail="预设不存在")
    defaults = tp.set_model_default(model_key, pid)
    return {"ok": True, "model_defaults": defaults}


# ══════════════════════════════════════════════════
#  预设 CRUD / 导入导出 / 预览
# ══════════════════════════════════════════════════

@router.get("/presets")
async def list_presets():
    store = tp.load_store()
    return {
        "presets": [_preset_summary(p) for p in store["presets"]],
        "model_defaults": store["model_defaults"],
    }


@router.post("/presets/import")
async def import_preset(file: UploadFile = File(...)):
    data = await _read_upload(file, tp.MAX_PRESET_JSON_BYTES)
    try:
        payload = json.loads(data.decode("utf-8-sig"))
    except Exception:
        raise HTTPException(status_code=400, detail="不是有效的 JSON 文件")

    name_hint = (file.filename or "").rsplit(".", 1)[0]
    try:
        preset, extracted_rules, report = tp.import_st_preset(payload, name_hint=name_hint)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    store = tp.load_store()
    if len(store["presets"]) >= tp.MAX_PRESETS:
        raise HTTPException(status_code=400, detail="预设数量已达上限")

    available_slots = max(0, tp.MAX_REGEX_RULES - len(store["regex_rules"]))
    kept_rules = extracted_rules[:available_slots]
    if len(extracted_rules) > len(kept_rules):
        report["notes"].append(f"正则总数已达上限，本次仅保留前 {len(kept_rules)} 条")

    store["presets"].append(preset)
    store["regex_rules"].extend(kept_rules)
    tp.save_store(store)

    return {
        "preset": preset,
        "inspection": report["inspection"],
        "regex_rules": kept_rules,
        "dropped": report["dropped"],
        "dropped_regex": report["dropped_regex"],
        "notes": report["notes"],
    }


@router.post("/presets/preview")
async def preview_preset(body: PresetPreviewRequest):
    from routes import theater as theater_routes

    preset = None
    if body.preset and isinstance(body.preset, dict):
        preset = tp.normalize_preset(body.preset)
    elif body.preset_id:
        preset = tp.get_preset(body.preset_id)
        if not preset:
            raise HTTPException(status_code=404, detail="预设不存在")
    else:
        raise HTTPException(status_code=400, detail="缺少预设内容")

    persona_id = body.persona_id.strip()
    last_user = body.sample_input.strip()
    last_char = ""
    last_msg = last_user

    if body.conv_id:
        try:
            async with get_db() as db:
                if not persona_id:
                    cur = await db.execute(
                        "SELECT persona_id FROM theater_conversations WHERE id=?",
                        (body.conv_id,),
                    )
                    row = await cur.fetchone()
                    if row and row[0]:
                        persona_id = str(row[0])
                cur = await db.execute(
                    "SELECT role, content FROM theater_messages WHERE conv_id=? AND role IN ('user','assistant') "
                    "ORDER BY created_at DESC LIMIT 10",
                    (body.conv_id,),
                )
                rows = list(reversed(await cur.fetchall()))
                if rows:
                    if not last_user:
                        for r, c in reversed(rows):
                            if r == "user":
                                last_user = str(c or "")
                                break
                    for r, c in reversed(rows):
                        if r == "assistant":
                            last_char = str(c or "")
                            break
                    if not last_msg:
                        last_msg = str(rows[-1][1] or "")
        except Exception:
            pass

    persona = theater_routes._find_persona(persona_id)
    char_name, user_name = theater_routes._theater_names(persona)

    compiled = tp.compile_preset(
        preset,
        char_name=char_name,
        user_name=user_name,
        last_user_message=last_user,
        last_char_message=last_char,
        last_message=last_msg or last_user or last_char,
        rng=random.Random(0),
    )
    return {
        **compiled,
        "inspection": tp.inspect_preset(preset),
    }


@router.get("/presets/{preset_id}")
async def get_preset(preset_id: str):
    preset = tp.get_preset(preset_id)
    if not preset:
        raise HTTPException(status_code=404, detail="预设不存在")
    return {
        "preset": preset,
        "inspection": tp.inspect_preset(preset),
        "regex_rules": tp.list_regex_rules(preset_id=preset_id),
    }


@router.post("/presets")
async def create_preset(body: dict):
    store = tp.load_store()
    if len(store["presets"]) >= tp.MAX_PRESETS:
        raise HTTPException(status_code=400, detail="预设数量已达上限")
    preset = tp.normalize_preset({
        **(body or {}),
        "id": tp.new_preset_id(),
        "created_at": None,
        "updated_at": None,
    })
    store["presets"].append(preset)
    tp.save_store(store)
    return {
        "preset": preset,
        "inspection": tp.inspect_preset(preset),
        "regex_rules": [],
    }


@router.put("/presets/{preset_id}")
async def update_preset(preset_id: str, body: dict):
    store = tp.load_store()
    for idx, existing in enumerate(store["presets"]):
        if existing["id"] == preset_id:
            payload: dict[str, Any] = {
                **existing,
                **(body or {}),
                "id": preset_id,
                "created_at": existing.get("created_at"),
                "updated_at": time.time(),
            }
            if "raw_meta" not in (body or {}):
                payload["raw_meta"] = existing.get("raw_meta", {})
            updated = tp.normalize_preset(payload)
            store["presets"][idx] = updated
            tp.save_store(store)
            linked = [r for r in store["regex_rules"] if r.get("preset_id") == preset_id]
            return {
                "preset": updated,
                "inspection": tp.inspect_preset(updated),
                "regex_rules": linked,
            }
    raise HTTPException(status_code=404, detail="预设不存在")


@router.delete("/presets/{preset_id}")
async def delete_preset(preset_id: str):
    store = tp.load_store()
    remaining = [p for p in store["presets"] if p["id"] != preset_id]
    if len(remaining) == len(store["presets"]):
        raise HTTPException(status_code=404, detail="预设不存在")
    store["presets"] = remaining
    store["model_defaults"] = {k: v for k, v in store["model_defaults"].items() if v != preset_id}
    store["regex_rules"] = [r for r in store["regex_rules"] if r.get("preset_id") != preset_id]
    tp.save_store(store)
    return {"ok": True}


@router.get("/presets/{preset_id}/export")
async def export_preset(preset_id: str):
    preset = tp.get_preset(preset_id)
    if not preset:
        raise HTTPException(status_code=404, detail="预设不存在")
    exported = tp.export_st_preset(preset)
    exported["name"] = preset["name"]
    if preset.get("description"):
        exported["description"] = preset["description"]
    filename = f"{preset['name'] or 'preset'}.json"
    return JSONResponse(
        exported,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


# ══════════════════════════════════════════════════
#  纯文本正则 CRUD / 导入 / 测试
# ══════════════════════════════════════════════════

@router.get("/regex-rules")
async def list_regex_rules():
    return {"rules": tp.list_regex_rules()}


@router.post("/regex-rules/import")
async def import_regex_rules(file: UploadFile = File(...)):
    data = await _read_upload(file, tp.MAX_PRESET_JSON_BYTES)
    try:
        payload = json.loads(data.decode("utf-8-sig"))
    except Exception:
        raise HTTPException(status_code=400, detail="不是有效的 JSON 文件")

    if isinstance(payload, dict) and isinstance(payload.get("regex_scripts"), list):
        items = payload["regex_scripts"]
    elif isinstance(payload, dict) and isinstance(payload.get("extensions"), dict) and isinstance(payload["extensions"].get("regex_scripts"), list):
        items = payload["extensions"]["regex_scripts"]
    elif isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict) and ("findRegex" in payload or "find_regex" in payload):
        items = [payload]
    else:
        raise HTTPException(status_code=400, detail="没有找到 regex_scripts，可能不是 SillyTavern 正则文件")

    store = tp.load_store()
    imported = []
    dropped = []
    for item in items:
        if len(store["regex_rules"]) + len(imported) >= tp.MAX_REGEX_RULES:
            dropped.append({"name": str((item or {}).get("scriptName") or "规则"), "reason": "正则规则数量已达上限"})
            continue
        rule, reason = tp.parse_st_regex_rule(item, scope="global", preset_id="")
        if rule:
            imported.append(rule)
        else:
            dropped.append({
                "name": str((item or {}).get("scriptName") or (item or {}).get("name") or "未命名正则"),
                "reason": reason or "不受支持的正则",
            })

    if imported:
        store["regex_rules"].extend(imported)
        tp.save_store(store)
    return {"imported": imported, "dropped": dropped}


@router.post("/regex-rules/test")
async def test_regex_rule(body: RegexTestRequest):
    unsafe_reason = tp.check_regex_safety(body.find_regex)
    if unsafe_reason:
        return {"output": body.text, "matched": False, "error": unsafe_reason, "skipped": True}
    compiled, _ = tp.compile_js_regex(body.find_regex)
    if compiled is None:
        return {"output": body.text, "matched": False, "error": "正则表达式格式有误", "skipped": False}
    if tp.is_unsafe_html_replacement(
        body.replace_string,
        markdown_only=body.markdown_only,
        prompt_only=body.prompt_only,
    ):
        return {
            "output": body.text,
            "matched": False,
            "error": "替换内容包含 HTML / 样式 / 脚本美化片段（仅支持纯文本与 Markdown 清洗）",
            "skipped": True,
        }
    rule = {
        "find_regex": body.find_regex,
        "replace_string": body.replace_string,
        "trim_strings": body.trim_strings,
    }
    res = await asyncio.to_thread(
        tp.apply_single_regex_with_meta,
        body.text,
        rule,
        char_name=body.char_name or "角色",
        user_name=body.user_name or "你",
    )
    return {
        "output": res["output"],
        "matched": res["matched"],
        "error": res["reason"] if res["skipped"] else "",
        "skipped": res["skipped"],
    }


@router.post("/regex-rules")
async def create_regex_rule(body: dict):
    store = tp.load_store()
    if len(store["regex_rules"]) >= tp.MAX_REGEX_RULES:
        raise HTTPException(status_code=400, detail="正则规则数量已达上限")
    payload = dict(body or {})
    payload["id"] = tp.new_regex_id()
    if payload.get("scope") == "preset" and payload.get("preset_id"):
        if not any(p["id"] == payload["preset_id"] for p in store["presets"]):
            raise HTTPException(status_code=404, detail="关联的预设不存在")
    rule, reason = tp.normalize_regex_rule(payload)
    if reason or not rule:
        raise HTTPException(status_code=400, detail=reason or "正则格式不对")
    store["regex_rules"].append(rule)
    tp.save_store(store)
    return rule


@router.put("/regex-rules/{rule_id}")
async def update_regex_rule(rule_id: str, body: dict):
    store = tp.load_store()
    for idx, existing in enumerate(store["regex_rules"]):
        if existing["id"] == rule_id:
            payload = {**existing, **(body or {}), "id": rule_id}
            if payload.get("scope") == "preset" and payload.get("preset_id"):
                if not any(p["id"] == payload["preset_id"] for p in store["presets"]):
                    raise HTTPException(status_code=404, detail="关联的预设不存在")
            rule, reason = tp.normalize_regex_rule(payload)
            if reason or not rule:
                raise HTTPException(status_code=400, detail=reason or "正则格式不对")
            store["regex_rules"][idx] = rule
            tp.save_store(store)
            return rule
    raise HTTPException(status_code=404, detail="正则规则不存在")


@router.delete("/regex-rules/{rule_id}")
async def delete_regex_rule(rule_id: str):
    store = tp.load_store()
    remaining = [r for r in store["regex_rules"] if r["id"] != rule_id]
    if len(remaining) == len(store["regex_rules"]):
        raise HTTPException(status_code=404, detail="正则规则不存在")
    store["regex_rules"] = remaining
    tp.save_store(store)
    return {"ok": True}
