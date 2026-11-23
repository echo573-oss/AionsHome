"""
小剧场 · SillyTavern 对话预设导入、中文体检、局部宏求值与纯文本正则清洗。

设计原则（净室实现，未复制任何第三方 AGPL/非开源代码）：
1. 对话预设仅支持声明式文本积木（prompts + prompt_order）与纯内存无副作用宏，
   绝不执行 EJS <% %>、JS 脚本、TavernHelper、SPreset 或全局跨会话变量写入。
2. 缓存友好切分：遇到首个动态/未知宏之前保持在稳定前缀区；从首个动态宏起
   全部推迟到本轮最新用户消息区域，减少前缀缓存失效。
3. 正则引擎仅限纯文本/Markdown 清洗：展示侧与存储原文严格分离，绝不污染
   数据库原文、复制、TTS 朗读与 Word/TXT 导出。
"""

from __future__ import annotations

import json
import os
import random
import re
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from config import DATA_DIR

PRESETS_PATH = DATA_DIR / "theater_presets.json"

# ── 限制常量 ──
MAX_PRESETS = 200
MAX_PROMPTS_PER_PRESET = 2000
MAX_PRESET_JSON_BYTES = 4 * 1024 * 1024
MAX_TEXT_FIELD_CHARS = 100_000
MAX_MACRO_DEPTH = 32
MAX_MACRO_EXPANSIONS = 30_000
MAX_COMPILED_CHARS = 200_000
MAX_REGEX_RULES = 200
MAX_REGEX_PATTERN_CHARS = 4096
MAX_REGEX_TEXT_CHARS = 100_000

PRESET_DISABLED_SENTINEL = "__none__"

# ST 结构占位符（由小剧场自身人设/世界书/历史流程提供，不把这些占位块重复当指令注入）
ST_MARKER_IDS = frozenset({
    "charDescription",
    "charPersonality",
    "personaDescription",
    "worldInfoBefore",
    "worldInfoAfter",
    "scenario",
    "dialogueExamples",
    "chatHistory",
    "enhanceDefinitions",
})

_CATEGORY_LABELS = {
    "style": "文风与写作",
    "persona_rule": "人称与偏好",
    "jailbreak": "破甲与CoT",
    "format_tag": "格式与标签",
    "nsfw": "限制级描写",
    "var_init": "变量与分组",
    "marker": "结构占位符",
}

_WEEKDAY_ZH = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")

# ── 体检分类特征模式 ──
_RE_JAILBREAK = re.compile(
    r"破甲|破限|jailbreak|确认任务|特图|唯一神|思考强度|跳过静默思考|底部不要关|"
    r"\bCOT\b|思维链|<draft>|正因为是特图|玩家（即来访者）",
    re.I,
)
_RE_FORMAT_TAGS = re.compile(
    r"<now_plot>|<draft>|<summary>|<thought>|<thinking>|<status>|<choices>|<UpdateVariable>|"
    r"<!--|正文标签|输出结构|格式要求|css美化|行动选项|角色心声|时间头|状态栏|摘要格式",
    re.I,
)
_RE_NSFW = re.compile(
    r"情色|色色|发情|性器官|高潮|射精|呻吟|\bNSFW\b|\bR18\b|成人描写|性爱|肉文|高潮描写",
    re.I,
)
_RE_HIJACK_USER = re.compile(
    r"抢话|<user>\s*也是你的可控角色|自行安排\s*<user>|替\s*\{\{\s*user\s*\}\}\s*(?:说话|行动)",
    re.I,
)
_RE_PERSONA_RULE = re.compile(
    r"人称|抢话|字数|偏好|视角|用户行为|推进速度|慢速推进|快速推进|第一人称|第二人称|第三人称",
    re.I,
)
_RE_DYNAMIC_MACRO = re.compile(
    r"\{\{\s*(?:random|pick|date|time|weekday|lastMessage|lastUserMessage|lastCharMessage)\b",
    re.I,
)
_RE_VAR_ONLY_STRIP = re.compile(
    r"\{\{\s*(?:(?:setvar|addvar)::[^:}]+::\s*|trim|newline|noop|original|//[^}]*)\}\}",
    re.I,
)
_RE_DIVIDER_ONLY = re.compile(r"^[-=*/\s\u2500-\u257f\u2726\U0001f300-\U0001faff]+$")

# ── 安全校验正则（禁止前端 HTML/JS/CSS 美化块） ──
_RE_ALWAYS_UNSAFE_HTML = re.compile(
    r"<(?:\s*/?\s*(?:script|style|iframe|object|embed|svg|link|meta|html|head|body|div|span|button|input|textarea|select|form|template)\b|!doctype)|"
    r"javascript\s*:|on(?:error|load|click|mouseover|focus|input|submit)\s*=|"
    r"```\s*(?:html|css|js|javascript)\b",
    re.I,
)
_RE_DISPLAY_UNSAFE_HTML = re.compile(
    r"<\s*/?\s*(?:details|summary|table|thead|tbody|tr|td|th|img|a|font|center|h[1-6])\b",
    re.I,
)


def _clip(value: Any, limit: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    return value[:limit]


def _int(value: Any, default: int, lo: int | None = None, hi: int | None = None) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    if lo is not None:
        n = max(lo, n)
    if hi is not None:
        n = min(hi, n)
    return n


def _opt_int(value: Any, lo: int = -1, hi: int = 10000) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    if n < 0:
        return None
    return max(lo, min(hi, n))


def new_preset_id() -> str:
    return "pr_" + uuid.uuid4().hex[:10]


def new_regex_id() -> str:
    return "rx_" + uuid.uuid4().hex[:10]


# ══════════════════════════════════════════════════
#  存储读写（与 theater_lorebooks.json 同路径风格，原子写）
# ══════════════════════════════════════════════════

def _empty_store() -> dict:
    return {"presets": [], "model_defaults": {}, "regex_rules": []}


def load_store() -> dict:
    if PRESETS_PATH.exists():
        try:
            raw = json.loads(PRESETS_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                presets = [
                    normalize_preset(p)
                    for p in (raw.get("presets") or [])[:MAX_PRESETS]
                    if isinstance(p, dict)
                ]
                defaults_raw = raw.get("model_defaults") or {}
                defaults = (
                    {str(k): str(v) for k, v in defaults_raw.items() if k and v}
                    if isinstance(defaults_raw, dict)
                    else {}
                )
                rules = []
                for r in (raw.get("regex_rules") or [])[:MAX_REGEX_RULES]:
                    if isinstance(r, dict):
                        norm, reason = normalize_regex_rule(r)
                        if norm and not reason:
                            rules.append(norm)
                return {"presets": presets, "model_defaults": defaults, "regex_rules": rules}
        except Exception:
            pass
    return _empty_store()


def save_store(store: dict) -> None:
    PRESETS_PATH.parent.mkdir(parents=True, exist_ok=True)
    clean = {
        "presets": list(store.get("presets") or [])[:MAX_PRESETS],
        "model_defaults": dict(store.get("model_defaults") or {}),
        "regex_rules": list(store.get("regex_rules") or [])[:MAX_REGEX_RULES],
    }
    payload = json.dumps(clean, ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(prefix=".theater_presets.", suffix=".tmp", dir=str(PRESETS_PATH.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp, PRESETS_PATH)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def list_presets() -> list[dict]:
    return load_store()["presets"]


def get_preset(preset_id: str) -> Optional[dict]:
    if not preset_id:
        return None
    for p in load_store()["presets"]:
        if p["id"] == preset_id:
            return p
    return None


def get_model_defaults() -> dict[str, str]:
    return load_store()["model_defaults"]


def get_model_default(model_key: str) -> str:
    if not model_key:
        return ""
    return get_model_defaults().get(model_key, "")


def set_model_default(model_key: str, preset_id: str) -> dict[str, str]:
    key = str(model_key or "").strip()
    if not key:
        raise ValueError("模型名称不能为空")
    store = load_store()
    defaults = dict(store["model_defaults"])
    pid = str(preset_id or "").strip()
    if not pid or pid == PRESET_DISABLED_SENTINEL:
        defaults.pop(key, None)
    else:
        defaults[key] = pid
    store["model_defaults"] = defaults
    save_store(store)
    return defaults


def list_regex_rules(preset_id: Optional[str] = None) -> list[dict]:
    rules = load_store()["regex_rules"]
    if preset_id is None:
        return rules
    return [r for r in rules if r.get("preset_id") == preset_id]


def active_regex_rules(preset_id: str = "") -> list[dict]:
    rules = load_store()["regex_rules"]
    out = []
    for r in rules:
        if r.get("disabled"):
            continue
        if r.get("scope") == "global":
            out.append(r)
        elif preset_id and r.get("scope") == "preset" and r.get("preset_id") == preset_id:
            out.append(r)
    return out


# ══════════════════════════════════════════════════
#  ST 对话补全预设规范化、导入与导出
# ══════════════════════════════════════════════════

def normalize_prompt_item(raw: dict, idx: int) -> dict:
    identifier = _clip(raw.get("identifier"), 120).strip() or f"item_{idx}"
    name = _clip(raw.get("name"), 200).strip() or identifier
    role = raw.get("role")
    if role not in ("system", "user", "assistant"):
        role = "system"
    is_marker = bool(raw.get("is_marker", raw.get("marker"))) or identifier in ST_MARKER_IDS
    return {
        "identifier": identifier,
        "name": name,
        "content": _clip(raw.get("content"), MAX_TEXT_FIELD_CHARS),
        "role": role,
        "enabled": bool(raw.get("enabled", True)),
        "is_marker": is_marker,
        "injection_position": _int(raw.get("injection_position"), 0, 0, 10),
        "injection_depth": _int(raw.get("injection_depth"), 4, 0, 1000),
        "injection_order": _int(raw.get("injection_order"), 100, -100000, 100000),
    }


def normalize_preset(raw: dict) -> dict:
    prompts_in = raw.get("prompts") or []
    prompts = []
    seen_ids = set()
    for i, item in enumerate(prompts_in[:MAX_PROMPTS_PER_PRESET]):
        if not isinstance(item, dict):
            continue
        norm = normalize_prompt_item(item, i)
        base_id = norm["identifier"]
        if base_id in seen_ids:
            norm["identifier"] = f"{base_id}_{i}"
        seen_ids.add(norm["identifier"])
        prompts.append(norm)

    raw_meta_in = raw.get("raw_meta")
    raw_meta = (
        {
            str(k): v
            for k, v in raw_meta_in.items()
            if k not in ("prompts", "prompt_order", "extensions")
        }
        if isinstance(raw_meta_in, dict)
        else {}
    )
    now = time.time()
    return {
        "id": _clip(raw.get("id"), 64).strip() or new_preset_id(),
        "name": _clip(raw.get("name"), 120).strip() or "未命名预设",
        "description": _clip(raw.get("description"), 2000),
        "prompts": prompts,
        "raw_meta": raw_meta,
        "source_file": _clip(raw.get("source_file"), 200),
        "created_at": raw.get("created_at") or now,
        "updated_at": raw.get("updated_at") or now,
    }


def _select_prompt_order(raw_order: Any) -> list[dict]:
    """解析 ST 的 prompt_order：优先 character_id=100001，否则取第一个有效列表或扁平列表。"""
    if not isinstance(raw_order, list) or not raw_order:
        return []
    if all(isinstance(x, dict) and "identifier" in x and "order" not in x for x in raw_order):
        return raw_order
    blocks = [b for b in raw_order if isinstance(b, dict) and isinstance(b.get("order"), list)]
    if not blocks:
        return []
    for b in blocks:
        if str(b.get("character_id")) == "100001":
            return b["order"]
    for b in blocks:
        if b["order"]:
            return b["order"]
    return blocks[0]["order"]


def import_st_preset(payload: Any, name_hint: str = "") -> tuple[dict, list[dict], dict]:
    """解析 SillyTavern 对话补全预设 JSON，返回 (preset, extracted_regex_rules, report)。"""
    if not isinstance(payload, dict):
        raise ValueError("不是有效的 JSON 预设对象")
    data = payload
    if "prompts" not in data and isinstance(data.get("data"), dict) and "prompts" in data["data"]:
        data = data["data"]
    raw_prompts = data.get("prompts")
    if not isinstance(raw_prompts, list) or not raw_prompts:
        raise ValueError("没有找到 prompts 列表，可能不是 SillyTavern 对话预设文件")

    if len(raw_prompts) > MAX_PROMPTS_PER_PRESET:
        raise ValueError(f"预设条目超过上限（最多 {MAX_PROMPTS_PER_PRESET} 条）")

    # 先规范化原始条目并建索引
    normalized_raw: list[dict] = []
    by_id: dict[str, dict] = {}
    for i, item in enumerate(raw_prompts):
        if not isinstance(item, dict):
            continue
        norm = normalize_prompt_item(item, i)
        if norm["identifier"] in by_id:
            norm["identifier"] = f"{norm['identifier']}_{i}"
        by_id[norm["identifier"]] = norm
        normalized_raw.append(norm)

    if not normalized_raw:
        raise ValueError("prompts 里没有有效条目")

    order_entries = _select_prompt_order(data.get("prompt_order"))
    ordered_prompts: list[dict] = []
    placed: set[str] = set()
    if order_entries:
        for o in order_entries:
            if not isinstance(o, dict):
                continue
            ident = str(o.get("identifier") or "").strip()
            if not ident or ident not in by_id or ident in placed:
                continue
            item = dict(by_id[ident])
            item["enabled"] = bool(o.get("enabled", True))
            ordered_prompts.append(item)
            placed.add(ident)
        for item in normalized_raw:
            if item["identifier"] not in placed:
                copy_item = dict(item)
                copy_item["enabled"] = False
                ordered_prompts.append(copy_item)
                placed.add(item["identifier"])
    else:
        ordered_prompts = normalized_raw

    preset_id = new_preset_id()
    raw_meta = {
        str(k): v
        for k, v in data.items()
        if k not in ("prompts", "prompt_order", "extensions")
    }
    preset_name = _clip(data.get("name") or name_hint, 120).strip() or "导入的预设"
    preset = normalize_preset({
        "id": preset_id,
        "name": preset_name,
        "description": _clip(data.get("description"), 2000),
        "prompts": ordered_prompts,
        "raw_meta": raw_meta,
        "source_file": _clip(name_hint, 200),
    })

    # 处理 extensions：剥离脚本类扩展，筛选纯文本 regex_scripts
    dropped: list[str] = []
    dropped_regex: list[dict] = []
    extracted_regex_rules: list[dict] = []
    notes: list[str] = []

    ext = data.get("extensions")
    if isinstance(ext, dict):
        dropped_th = False
        for k, v in ext.items():
            if k == "SPreset":
                dropped.append("SPreset 扩展配置（仅 SillyTavern 插件可用，已跳过）")
            elif k in ("tavern_helper", "TavernHelper_scripts", "TavernHelper_variables"):
                if not dropped_th:
                    dropped.append("酒馆助手脚本 tavern_helper（不执行脚本，已跳过）")
                    dropped_th = True
            elif k == "regex_scripts" and isinstance(v, list):
                for item in v[:MAX_REGEX_RULES]:
                    if not isinstance(item, dict):
                        continue
                    rule, reason = parse_st_regex_rule(item, scope="preset", preset_id=preset_id)
                    if rule:
                        extracted_regex_rules.append(rule)
                    else:
                        dropped_regex.append({
                            "name": _clip(item.get("scriptName") or item.get("name"), 120) or "未命名正则",
                            "reason": reason or "含 HTML/脚本或格式不受支持",
                        })
                if dropped_regex:
                    dropped.append(f"美化和脚本类正则 {len(dropped_regex)} 条（含 HTML/样式或无效正则，已跳过）")
            else:
                dropped.append(f"扩展字段 {k}（已跳过）")

    if any(k in raw_meta for k in ("top_p", "top_k", "min_p", "repetition_penalty", "frequency_penalty", "presence_penalty")):
        notes.append("预设附带的采样参数仅作导出保留，实际生成仍使用当前剧场的模型与温度设置")

    inspection = inspect_preset(preset)
    if inspection["enabled_warnings"].get("ejs"):
        notes.append("检测到已启用的条目含 <% %> EJS 脚本，运行时会自动跳过脚本片段")

    report = {
        "dropped": dropped,
        "dropped_regex": dropped_regex,
        "notes": notes,
        "inspection": inspection,
    }
    return preset, extracted_regex_rules, report


def export_st_preset(preset: dict) -> dict:
    """导出为兼容 SillyTavern Chat Completion Preset 格式的 JSON。"""
    prompts_out = []
    order_out = []
    for p in preset.get("prompts") or []:
        ident = p["identifier"]
        prompts_out.append({
            "identifier": ident,
            "name": p.get("name") or ident,
            "system_prompt": p.get("role", "system") == "system",
            "enabled": bool(p.get("enabled")),
            "marker": bool(p.get("is_marker")),
            "role": p.get("role", "system"),
            "content": p.get("content", ""),
            "injection_position": p.get("injection_position", 0),
            "injection_depth": p.get("injection_depth", 4),
            "injection_order": p.get("injection_order", 100),
        })
        order_out.append({"identifier": ident, "enabled": bool(p.get("enabled"))})
    meta = dict(preset.get("raw_meta") or {})
    meta["prompts"] = prompts_out
    meta["prompt_order"] = [{"character_id": 100001, "order": order_out}]
    return meta


# ══════════════════════════════════════════════════
#  中文体检清单分类器
# ══════════════════════════════════════════════════

def inspect_entry(entry: dict) -> dict:
    name = str(entry.get("name") or entry.get("identifier") or "")
    content = str(entry.get("content") or "")
    role = entry.get("role", "system")
    is_marker = bool(entry.get("is_marker"))
    enabled = bool(entry.get("enabled"))
    stripped = content.strip()
    chars = len(stripped)

    flags: list[dict] = []
    flag_ids: set[str] = set()

    def add_flag(fid: str, label: str, level: str) -> None:
        if fid not in flag_ids:
            flag_ids.add(fid)
            flags.append({"id": fid, "label": label, "level": level})

    combined = f"{name}\n{content}"

    if is_marker:
        category = "marker"
    else:
        remainder = _RE_VAR_ONLY_STRIP.sub("", stripped).strip()
        is_var_only = (
            not stripped
            or not remainder
            or bool(_RE_DIVIDER_ONLY.match(name) and not stripped)
            or bool(re.match(r"^--/.*$", name.strip()) and chars == 0)
        )
        if not is_var_only:
            if "<%" in content:
                add_flag("ejs", "含 EJS 脚本（不执行，建议关闭）", "warn")
            if role == "assistant":
                add_flag("role_assistant", "伪造助手开场（通常建议关闭）", "warn")
            if _RE_JAILBREAK.search(combined):
                add_flag("jailbreak", "破甲壳 / 额外人格 / CoT 模板", "warn")
            if _RE_FORMAT_TAGS.search(combined):
                add_flag("format_tags", "要求输出特定标签（无配套正则会直接显示标签）", "warn")
            if _RE_NSFW.search(combined):
                add_flag("nsfw", "含限制级 / 情色描写规则", "info")
            if _RE_HIJACK_USER.search(combined):
                add_flag("hijack_user", "允许 AI 替你说话/行动（抢话）", "info")
            if _RE_DYNAMIC_MACRO.search(content):
                add_flag("dynamic_macro", "含动态宏（自动放尾部保缓存）", "info")

        if is_var_only:
            category = "var_init"
        elif "nsfw" in flag_ids:
            category = "nsfw"
        elif flag_ids & {"jailbreak", "role_assistant", "ejs"}:
            category = "jailbreak"
        elif "format_tags" in flag_ids:
            category = "format_tag"
        elif "hijack_user" in flag_ids or _RE_PERSONA_RULE.search(name):
            category = "persona_rule"
        else:
            category = "style"

    single_line = " ".join(stripped.split())
    preview = (single_line[:117] + "…") if len(single_line) > 120 else single_line
    return {
        "identifier": entry.get("identifier", ""),
        "name": name,
        "enabled": enabled,
        "role": role,
        "chars": chars,
        "is_marker": is_marker,
        "category": category,
        "category_label": _CATEGORY_LABELS.get(category, "其他"),
        "flags": flags,
        "preview": preview,
    }


def inspect_preset(preset: dict) -> dict:
    items = [inspect_entry(p) for p in (preset.get("prompts") or [])]
    by_category = {k: 0 for k in _CATEGORY_LABELS}
    enabled_warnings = {
        "jailbreak": 0,
        "format_tags": 0,
        "nsfw": 0,
        "ejs": 0,
        "hijack_user": 0,
        "role_assistant": 0,
    }
    enabled_count = 0
    effective_count = 0
    for it in items:
        by_category[it["category"]] = by_category.get(it["category"], 0) + 1
        if it["enabled"]:
            enabled_count += 1
            if not it["is_marker"] and it["chars"] > 0:
                effective_count += 1
            for f in it["flags"]:
                fid = f["id"]
                if fid in enabled_warnings:
                    enabled_warnings[fid] += 1
    return {
        "total_entries": len(items),
        "enabled_count": enabled_count,
        "effective_count": effective_count,
        "by_category": by_category,
        "enabled_warnings": enabled_warnings,
        "items": items,
    }


# ══════════════════════════════════════════════════
#  局部无副作用宏编译器 + 动静切分保缓存
# ══════════════════════════════════════════════════

_RE_EJS_BLOCK = re.compile(r"<%[\s\S]*?%>")
_RE_INNERMOST_MACRO = re.compile(r"\{\{([^{}]*)\}\}")
_RE_TRIM_TOKEN = re.compile(r"[ \t\r\n]*\x00TRIM\x00[ \t\r\n]*")
_RE_ESCAPED_MACRO = re.compile(r"\x00LBR\x00(.*?)\x00RBR\x00", re.S)


def _restore_escaped(text: str) -> str:
    return text.replace("\x00LBR\x00", "{{").replace("\x00RBR\x00", "}}")


def _try_float(val: str) -> Optional[float]:
    try:
        return float(val.strip())
    except (ValueError, TypeError):
        return None


def _format_num(n: float) -> str:
    if n.is_integer():
        return str(int(n))
    return str(round(n, 6)).rstrip("0").rstrip(".")


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return int(round(sum(0.25 if ord(ch) < 128 else 0.6 for ch in text)))


def compile_preset(
    preset: Optional[dict],
    *,
    char_name: str = "角色",
    user_name: str = "你",
    last_user_message: str = "",
    last_char_message: str = "",
    last_message: str = "",
    rng: Optional[random.Random] = None,
    now: Optional[datetime] = None,
) -> dict:
    """
    展开预设里已开启的条目并切分为“稳定前缀（static_text）”与“本轮动态尾部（dynamic_text）”。
    变量作用域严格限于本次单次调用，无任何磁盘或跨会话副作用。
    """
    if not preset:
        return {
            "static_text": "",
            "dynamic_text": "",
            "full_text": "",
            "static_chars": 0,
            "dynamic_chars": 0,
            "estimated_tokens": 0,
            "unknown_macros": [],
            "ejs_skipped": [],
            "limit_hit": False,
        }

    rng = rng or random.Random()
    now_dt = now or datetime.now()
    variables: dict[str, str] = {}
    dynamic_vars: set[str] = set()
    unknown_macros: list[str] = []
    unknown_seen: set[str] = set()
    ejs_skipped: list[str] = []
    expansions = 0
    limit_hit = False
    crossed_dynamic = False

    static_parts: list[str] = []
    dynamic_parts: list[str] = []

    safe_char = char_name or "角色"
    safe_user = user_name or "你"

    for entry in preset.get("prompts") or []:
        if not entry.get("enabled") or entry.get("is_marker"):
            continue
        raw_content = str(entry.get("content") or "")
        if not raw_content:
            continue

        text = raw_content
        if "<%" in text:
            text = _RE_EJS_BLOCK.sub("", text)
            ejs_skipped.append(str(entry.get("name") or entry.get("identifier") or ""))

        # 兼容传统 <BOT> / <USER> 标记（仅大写，避免误伤 <user> XML 标签）
        text = text.replace("<BOT>", safe_char).replace("<USER>", safe_user)

        entry_is_dynamic = False

        def _expand_one(m: re.Match) -> str:
            nonlocal expansions, limit_hit, entry_is_dynamic
            if expansions >= MAX_MACRO_EXPANSIONS:
                limit_hit = True
                return m.group(0)
            expansions += 1
            inner = m.group(1)
            stripped = inner.strip()
            if stripped.startswith("//"):
                return ""

            # 处理单冒号 random:a,b / pick:a,b
            if "::" not in inner and re.match(r"^(?:random|pick)\s*:", stripped, re.I):
                cmd, _, rest = stripped.partition(":")
                cmd_l = cmd.strip().lower()
                choices = [c for c in rest.split(",") if c != ""]
                entry_is_dynamic = True
                return rng.choice(choices) if choices else ""

            parts = inner.split("::")
            cmd_l = parts[0].strip().lower()

            if cmd_l in ("noop", "original"):
                return ""
            if cmd_l == "newline":
                return "\n"
            if cmd_l == "trim":
                return "\x00TRIM\x00"
            if cmd_l == "char":
                return safe_char
            if cmd_l == "user":
                return safe_user
            if cmd_l == "setvar" and len(parts) >= 2:
                vname = parts[1].strip()
                val = _restore_escaped("::".join(parts[2:])) if len(parts) >= 3 else ""
                variables[vname] = val
                if entry_is_dynamic:
                    dynamic_vars.add(vname)
                else:
                    dynamic_vars.discard(vname)
                return ""
            if cmd_l == "getvar" and len(parts) >= 2:
                vname = parts[1].strip()
                if vname in dynamic_vars:
                    entry_is_dynamic = True
                return variables.get(vname, "")
            if cmd_l == "addvar" and len(parts) >= 2:
                vname = parts[1].strip()
                delta = _restore_escaped("::".join(parts[2:])) if len(parts) >= 3 else ""
                cur = variables.get(vname, "")
                cur_f, del_f = _try_float(cur), _try_float(delta)
                if cur == "" and del_f is not None:
                    variables[vname] = _format_num(del_f)
                elif cur_f is not None and del_f is not None:
                    variables[vname] = _format_num(cur_f + del_f)
                else:
                    try:
                        parsed = json.loads(cur) if cur.strip().startswith("[") else None
                    except Exception:
                        parsed = None
                    if isinstance(parsed, list):
                        parsed.append(delta)
                        variables[vname] = json.dumps(parsed, ensure_ascii=False)
                    else:
                        variables[vname] = cur + delta
                if entry_is_dynamic or vname in dynamic_vars:
                    dynamic_vars.add(vname)
                return ""
            if cmd_l in ("incvar", "decvar") and len(parts) >= 2:
                vname = parts[1].strip()
                cur_f = _try_float(variables.get(vname, "0"))
                cur_f = 0.0 if cur_f is None else cur_f
                nxt = cur_f + (1.0 if cmd_l == "incvar" else -1.0)
                out = _format_num(nxt)
                variables[vname] = out
                if entry_is_dynamic or vname in dynamic_vars:
                    dynamic_vars.add(vname)
                return out
            if cmd_l in ("random", "pick"):
                choices = parts[1:]
                entry_is_dynamic = True
                return rng.choice(choices) if choices else ""
            if cmd_l == "date":
                entry_is_dynamic = True
                return now_dt.strftime("%Y-%m-%d")
            if cmd_l == "time":
                entry_is_dynamic = True
                return now_dt.strftime("%H:%M")
            if cmd_l == "weekday":
                entry_is_dynamic = True
                return _WEEKDAY_ZH[now_dt.weekday()]
            if cmd_l == "lastusermessage":
                entry_is_dynamic = True
                return last_user_message or ""
            if cmd_l == "lastcharmessage":
                entry_is_dynamic = True
                return last_char_message or ""
            if cmd_l == "lastmessage":
                entry_is_dynamic = True
                return last_message or ""

            # 未知宏：保留原文字面量，标记动态并记录以便提示用户
            entry_is_dynamic = True
            literal = "{{" + inner + "}}"
            if literal not in unknown_seen and len(unknown_macros) < 20:
                unknown_seen.add(literal)
                unknown_macros.append(literal)
            return "\x00LBR\x00" + inner + "\x00RBR\x00"

        for depth in range(MAX_MACRO_DEPTH):
            if limit_hit or "{{" not in text:
                break
            nxt = _RE_INNERMOST_MACRO.sub(_expand_one, text)
            if nxt == text:
                break
            text = nxt
            if depth == MAX_MACRO_DEPTH - 1 and "{{" in text:
                limit_hit = True

        text = _RE_TRIM_TOKEN.sub("", text)
        text = _restore_escaped(text).strip()

        if not text:
            continue

        if entry_is_dynamic:
            crossed_dynamic = True

        if crossed_dynamic:
            dynamic_parts.append(text)
        else:
            static_parts.append(text)

    static_text = "\n\n".join(static_parts)[:MAX_COMPILED_CHARS]
    remaining = max(0, MAX_COMPILED_CHARS - len(static_text))
    dynamic_text = "\n\n".join(dynamic_parts)[:remaining]
    full_text = "\n\n".join(p for p in (static_text, dynamic_text) if p)
    return {
        "static_text": static_text,
        "dynamic_text": dynamic_text,
        "full_text": full_text,
        "static_chars": len(static_text),
        "dynamic_chars": len(dynamic_text),
        "estimated_tokens": _estimate_tokens(full_text),
        "unknown_macros": unknown_macros,
        "ejs_skipped": ejs_skipped,
        "limit_hit": limit_hit,
    }


# ══════════════════════════════════════════════════
#  纯文本正则清洗引擎（展示与存储/TTS/导出严格隔离）
# ══════════════════════════════════════════════════

def is_unsafe_html_replacement(replace_string: str, *, markdown_only: bool, prompt_only: bool) -> bool:
    """判断替换串是否包含前端脚本/样式/HTML 美化块。"""
    rep = str(replace_string or "")
    if not rep:
        return False
    if _RE_ALWAYS_UNSAFE_HTML.search(rep):
        return True
    affects_display = markdown_only or (not markdown_only and not prompt_only)
    if affects_display and _RE_DISPLAY_UNSAFE_HTML.search(rep):
        return True
    return False


def compile_js_regex(pattern_str: str) -> tuple[Optional[re.Pattern], bool]:
    """把 JS 风格 `/pattern/flags` 或裸正则串编译为 Python 正则，返回 (pattern, is_global)。"""
    raw = str(pattern_str or "")
    if not raw or len(raw) > MAX_REGEX_PATTERN_CHARS:
        return None, False
    is_global = True
    flags = 0
    pattern = raw
    m = re.match(r"^/(.+)/([a-zA-Z]*)$", raw, re.S)
    if m:
        pattern = m.group(1)
        flags_s = m.group(2)
        is_global = "g" in flags_s
        if "i" in flags_s:
            flags |= re.IGNORECASE
        if "m" in flags_s:
            flags |= re.MULTILINE
        if "s" in flags_s:
            flags |= re.DOTALL
    try:
        return re.compile(pattern, flags), is_global
    except re.error:
        return None, False


def _normalize_placement(raw_placement: Any) -> list[int]:
    if not isinstance(raw_placement, (list, tuple)):
        return [2]
    vals = []
    for x in raw_placement:
        try:
            n = int(x)
        except (TypeError, ValueError):
            continue
        if n in (1, 2) and n not in vals:
            vals.append(n)
    return vals or [2]


def normalize_regex_rule(raw: dict) -> tuple[Optional[dict], Optional[str]]:
    find_regex = str(raw.get("find_regex") if raw.get("find_regex") is not None else (raw.get("findRegex") or ""))
    if len(find_regex) > MAX_REGEX_PATTERN_CHARS or not find_regex.strip():
        return None, "正则表达式为空或过长"
    compiled, _ = compile_js_regex(find_regex)
    if compiled is None:
        return None, "正则表达式语法无法在 Python 中解析"

    replace_str = str(raw.get("replace_string") if raw.get("replace_string") is not None else (raw.get("replaceString") or ""))
    if len(replace_str) > 20_000:
        return None, "替换内容过长"

    md_only = bool(raw.get("markdown_only", raw.get("markdownOnly", False)))
    pr_only = bool(raw.get("prompt_only", raw.get("promptOnly", False)))
    if is_unsafe_html_replacement(replace_str, markdown_only=md_only, prompt_only=pr_only):
        return None, "包含 HTML / 样式 / 脚本美化片段（仅支持纯文本与 Markdown 清洗）"

    trim_raw = raw.get("trim_strings") if raw.get("trim_strings") is not None else raw.get("trimStrings")
    if isinstance(trim_raw, str):
        trim_list = [line for line in trim_raw.splitlines() if line]
    elif isinstance(trim_raw, (list, tuple)):
        trim_list = [str(x) for x in trim_raw if isinstance(x, (str, int, float)) and str(x)]
    else:
        trim_list = []

    scope = raw.get("scope") if raw.get("scope") in ("global", "preset") else "global"
    preset_id = _clip(raw.get("preset_id"), 64).strip() if scope == "preset" else ""
    if scope == "preset" and not preset_id:
        scope = "global"

    name = _clip(raw.get("name") if raw.get("name") is not None else raw.get("scriptName"), 120).strip() or "未命名正则"
    rule = {
        "id": _clip(raw.get("id"), 64).strip() or new_regex_id(),
        "name": name,
        "find_regex": find_regex,
        "replace_string": replace_str,
        "trim_strings": trim_list[:32],
        "placement": _normalize_placement(raw.get("placement")),
        "disabled": bool(raw.get("disabled", False)),
        "markdown_only": md_only,
        "prompt_only": pr_only,
        "min_depth": _opt_int(raw.get("min_depth", raw.get("minDepth")), 0, 10000),
        "max_depth": _opt_int(raw.get("max_depth", raw.get("maxDepth")), 0, 10000),
        "scope": scope,
        "preset_id": preset_id,
    }
    return rule, None


def parse_st_regex_rule(raw: dict, *, scope: str = "global", preset_id: str = "") -> tuple[Optional[dict], Optional[str]]:
    if not isinstance(raw, dict):
        return None, "无效正则项"
    merged = dict(raw)
    merged["id"] = new_regex_id()
    merged["scope"] = scope
    merged["preset_id"] = preset_id
    return normalize_regex_rule(merged)


_RE_CAP_GROUP = re.compile(r"\$\$|\$&|\$\x60|\$'|\$(\d{1,2})")


def _substitute_js_replacement(match: re.Match, template: str, trim_strings: list[str], char_name: str, user_name: str) -> str:
    matched_text = match.group(0)
    for t in trim_strings:
        if t:
            matched_text = matched_text.replace(t, "")

    out_tpl = template.replace("{{char}}", char_name or "角色").replace("{{user}}", user_name or "你")
    out_tpl = out_tpl.replace("{{match}}", matched_text)
    full_str = match.string

    def _sub_token(tok: re.Match) -> str:
        s = tok.group(0)
        if s == "$$":
            return "$"
        if s == "$&":
            return matched_text
        if s == "$`":
            return full_str[:match.start()]
        if s == "$'":
            return full_str[match.end():]
        idx = int(tok.group(1))
        if idx == 0:
            return matched_text
        try:
            val = match.group(idx)
        except IndexError:
            return ""
        if val is None:
            return ""
        for t in trim_strings:
            if t:
                val = val.replace(t, "")
        return val

    return _RE_CAP_GROUP.sub(_sub_token, out_tpl)


def apply_single_regex(text: str, rule: dict, *, char_name: str = "", user_name: str = "") -> str:
    if not text or len(text) > MAX_REGEX_TEXT_CHARS:
        return text
    compiled, is_global = compile_js_regex(rule.get("find_regex", ""))
    if compiled is None:
        return text
    template = str(rule.get("replace_string") or "")
    trim_strings = list(rule.get("trim_strings") or [])
    try:
        return compiled.sub(
            lambda m: _substitute_js_replacement(m, template, trim_strings, char_name, user_name),
            text,
            count=0 if is_global else 1,
        )
    except Exception:
        return text


def apply_prompt_regex(
    messages: list[dict],
    rules: list[dict],
    *,
    char_name: str = "",
    user_name: str = "",
) -> list[dict]:
    """对发往模型的历史消息副本应用出站侧（prompt_only 或双侧）纯文本正则。"""
    active = [
        r for r in (rules or [])
        if not r.get("disabled") and (r.get("prompt_only") or (not r.get("markdown_only") and not r.get("prompt_only")))
    ]
    copied = [dict(m) for m in (messages or [])]
    if not active or not copied:
        return copied

    total = len(copied)
    for idx, msg in enumerate(copied):
        role = msg.get("role")
        if role == "user":
            place = 1
        elif role == "assistant":
            place = 2
        else:
            continue
        depth = total - 1 - idx
        content = str(msg.get("content") or "")
        for rule in active:
            if place not in (rule.get("placement") or [2]):
                continue
            min_d = rule.get("min_depth")
            max_d = rule.get("max_depth")
            if min_d is not None and depth < min_d:
                continue
            if max_d is not None and depth > max_d:
                continue
            content = apply_single_regex(content, rule, char_name=char_name, user_name=user_name)
        msg["content"] = content
    return copied
