"""
小剧场 · 关键词世界书（Lorebook）与角色卡导入

自己实现（未复制 SillyTavern 代码），但设计与导入/导出格式对齐 SillyTavern World Info：
- 条目：key（主关键词，任一命中）、keysecondary + selectiveLogic（次要关键词逻辑，含“排除词”）、
  constant（常驻）、disable（停用）、order（优先级/插入顺序）、scanDepth（单条扫描深度）、
  probability/useProbability、comment（备注/标题）、content、position/depth（原样保留以便导出）。
- 关键词默认不区分大小写的“子串匹配”，适合中文；写成 /正则/flags 则按正则匹配。
- 扫描最近 N 条消息（含刚发的用户消息），按字数预算截断，常驻条目优先，其余按 order 从高到低。

角色卡导入只读取文字字段；extensions 里的正则脚本、酒馆助手脚本等一律丢弃，HTML/脚本片段会被剥掉。
"""

from __future__ import annotations

import base64
import json
import os
import random
import re
import struct
import tempfile
import time
import uuid
import zlib
from pathlib import Path
from typing import Iterable, Optional

from config import DATA_DIR

LOREBOOKS_PATH = DATA_DIR / "theater_lorebooks.json"

# ── 限制 ──
MAX_BOOKS = 200
MAX_ENTRIES_PER_BOOK = 2000
MAX_KEYS_PER_ENTRY = 64
MAX_KEY_CHARS = 200
MAX_ENTRY_CONTENT_CHARS = 20000
MAX_TEXT_FIELD_CHARS = 100_000
MAX_REGEX_SCAN_CHARS = 20000
MAX_CARD_PNG_BYTES = 15 * 1024 * 1024
MAX_CARD_JSON_BYTES = 5 * 1024 * 1024
MAX_WORLDBOOK_JSON_BYTES = 10 * 1024 * 1024

DEFAULT_SCAN_DEPTH = 4
DEFAULT_BUDGET_CHARS = 2000
MAX_RECURSION_STEPS = 3

# SillyTavern selectiveLogic 数值
LOGIC_AND_ANY = 0
LOGIC_NOT_ALL = 1
LOGIC_NOT_ANY = 2
LOGIC_AND_ALL = 3


# ══════════════════════════════════════════════════
#  存储（JSON，与 theater_personas.json 一致放在 data/ 下）
# ══════════════════════════════════════════════════

def load_books() -> list:
    if LOREBOOKS_PATH.exists():
        try:
            data = json.loads(LOREBOOKS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [normalize_book(b) for b in data if isinstance(b, dict)]
        except Exception:
            pass
    return []


def save_books(books: list) -> None:
    LOREBOOKS_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(books, ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(prefix=".theater_lorebooks.", suffix=".tmp", dir=str(LOREBOOKS_PATH.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp, LOREBOOKS_PATH)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def get_book(book_id: str) -> Optional[dict]:
    for b in load_books():
        if b["id"] == book_id:
            return b
    return None


def new_book_id() -> str:
    return "lb_" + uuid.uuid4().hex[:10]


# ══════════════════════════════════════════════════
#  规范化
# ══════════════════════════════════════════════════

def _clip(value, limit: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    return value[:limit]


def _int(value, default: int, lo: int | None = None, hi: int | None = None) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    if lo is not None:
        n = max(lo, n)
    if hi is not None:
        n = min(hi, n)
    return n


def _opt_int(value, lo: int, hi: int) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return None


def split_keys(value) -> list:
    """关键词可以是列表，也可以是用 , ， 、 ; 换行 分隔的字符串。正则 /…/ 原样保留。"""
    if value is None:
        return []
    if isinstance(value, str):
        parts = []
        for line in value.splitlines():
            line = line.strip()
            if re.fullmatch(r"/.+/[a-z]*", line):
                parts.append(line)
            else:
                parts.extend(re.split(r"[,，、;；]", line))
        value = parts
    if not isinstance(value, (list, tuple)):
        return []
    out = []
    for k in value:
        if not isinstance(k, (str, int, float)):
            continue
        k = str(k).strip()[:MAX_KEY_CHARS]
        if k and k not in out:
            out.append(k)
        if len(out) >= MAX_KEYS_PER_ENTRY:
            break
    return out


def normalize_entry(e: dict, uid: int) -> dict:
    logic = _int(e.get("selectiveLogic"), LOGIC_AND_ANY, 0, 3)
    prob = _int(e.get("probability"), 100, 0, 100)
    return {
        "uid": uid,
        "comment": _clip(e.get("comment"), 200),
        "content": _clip(e.get("content"), MAX_ENTRY_CONTENT_CHARS),
        "key": split_keys(e.get("key")),
        "keysecondary": split_keys(e.get("keysecondary")),
        "selectiveLogic": logic,
        "constant": bool(e.get("constant")),
        "disable": bool(e.get("disable")),
        "order": _int(e.get("order"), 100, -100000, 100000),
        "position": _int(e.get("position"), 0, 0, 7),
        "depth": _int(e.get("depth"), 4, 0, 1000),
        "scanDepth": _opt_int(e.get("scanDepth"), 0, 1000),
        "probability": prob,
        "useProbability": bool(e.get("useProbability", prob < 100)),
        "caseSensitive": bool(e.get("caseSensitive")) if e.get("caseSensitive") is not None else False,
        "matchWholeWords": bool(e.get("matchWholeWords")) if e.get("matchWholeWords") is not None else False,
        "excludeRecursion": bool(e.get("excludeRecursion")),
        "preventRecursion": bool(e.get("preventRecursion")),
    }


def normalize_book(b: dict) -> dict:
    entries_in = b.get("entries") or []
    if isinstance(entries_in, dict):
        entries_in = list(entries_in.values())
    entries = []
    for i, e in enumerate(entries_in[:MAX_ENTRIES_PER_BOOK]):
        if isinstance(e, dict):
            entries.append(normalize_entry(e, _int(e.get("uid"), i, 0)))
    # uid 去重
    seen, next_uid = set(), (max([e["uid"] for e in entries], default=-1) + 1)
    for e in entries:
        if e["uid"] in seen:
            e["uid"] = next_uid
            next_uid += 1
        seen.add(e["uid"])
    now = time.time()
    return {
        "id": _clip(b.get("id"), 64) or new_book_id(),
        "name": _clip(b.get("name"), 120).strip() or "未命名世界书",
        "description": _clip(b.get("description"), 2000),
        "scan_depth": _int(b.get("scan_depth"), DEFAULT_SCAN_DEPTH, 1, 100),
        "budget_chars": _int(b.get("budget_chars"), DEFAULT_BUDGET_CHARS, 100, 50000),
        "recursive": bool(b.get("recursive")),
        "entries": entries,
        "created_at": b.get("created_at") or now,
        "updated_at": b.get("updated_at") or now,
    }


# ══════════════════════════════════════════════════
#  SillyTavern World Info 导入 / 导出
# ══════════════════════════════════════════════════

_ST_POSITION_NAMES = {"before_char": 0, "after_char": 1}


def _from_card_book_entry(e: dict, i: int) -> dict:
    """角色卡 V2/V3 character_book 条目 → 内部条目。"""
    ext = e.get("extensions") if isinstance(e.get("extensions"), dict) else {}
    selective = bool(e.get("selective"))
    pos = e.get("position")
    position = _ST_POSITION_NAMES.get(pos, ext.get("position", 0)) if isinstance(pos, str) else _int(pos, 0, 0, 7)
    return {
        "uid": _int(e.get("id"), i, 0),
        "comment": e.get("comment") or e.get("name") or "",
        "content": e.get("content", ""),
        "key": e.get("keys", []),
        "keysecondary": e.get("secondary_keys", []) if selective else [],
        "selectiveLogic": ext.get("selectiveLogic", LOGIC_AND_ANY),
        "constant": e.get("constant", False),
        "disable": not e.get("enabled", True),
        "order": e.get("insertion_order", e.get("priority", 100)),
        "position": position,
        "depth": ext.get("depth", 4),
        "scanDepth": ext.get("scan_depth"),
        "probability": ext.get("probability", 100),
        "useProbability": ext.get("useProbability", False),
        "caseSensitive": e.get("case_sensitive", ext.get("case_sensitive")),
        "matchWholeWords": ext.get("match_whole_words"),
        "excludeRecursion": ext.get("exclude_recursion", False),
        "preventRecursion": ext.get("prevent_recursion", False),
    }


def _from_st_entry(e: dict, i: int) -> dict:
    """SillyTavern 世界书文件条目 → 内部条目（字段同名，只挑我们支持的）。"""
    out = {k: e.get(k) for k in (
        "uid", "comment", "content", "key", "keysecondary", "selectiveLogic", "constant", "disable",
        "order", "position", "depth", "scanDepth", "probability", "useProbability",
        "caseSensitive", "matchWholeWords", "excludeRecursion", "preventRecursion",
    )}
    if out["uid"] is None:
        out["uid"] = i
    if e.get("selective") is False:
        out["keysecondary"] = []
    if out["keysecondary"] is None and e.get("secondary_keys"):
        out["keysecondary"] = e.get("secondary_keys")
    if out["key"] is None and e.get("keys"):
        out["key"] = e.get("keys")
    if e.get("enabled") is False:
        out["disable"] = True
    if out["useProbability"] is None:
        out["useProbability"] = _int(e.get("probability"), 100) < 100
    return out


def import_worldbook(data, name_hint: str = "") -> tuple[dict, list]:
    """解析 ST 世界书 JSON（或角色卡 character_book），返回 (book, notes)。"""
    notes = []
    if not isinstance(data, dict):
        raise ValueError("不是有效的世界书 JSON")
    # 有些导出包在 originalData / data 里
    if "entries" not in data and isinstance(data.get("data"), dict) and isinstance(data["data"].get("character_book"), dict):
        data = data["data"]["character_book"]
    if "entries" not in data:
        for k in ("data", "character_book", "originalData"):
            if isinstance(data.get(k), dict) and "entries" in data[k]:
                data = data[k]
                break
    entries = data.get("entries")
    if entries is None:
        raise ValueError("没有找到 entries，可能不是世界书文件")
    if isinstance(entries, dict):
        items = list(entries.values())
    elif isinstance(entries, list):
        items = entries
    else:
        raise ValueError("entries 格式不对")
    if len(items) > MAX_ENTRIES_PER_BOOK:
        notes.append(f"条目超过 {MAX_ENTRIES_PER_BOOK} 条，只导入前 {MAX_ENTRIES_PER_BOOK} 条")
        items = items[:MAX_ENTRIES_PER_BOOK]
    card_style = any(isinstance(e, dict) and ("keys" in e or "insertion_order" in e) for e in items)
    raw = []
    dropped_ext = 0
    for i, e in enumerate(items):
        if not isinstance(e, dict):
            continue
        if isinstance(e.get("extensions"), dict) and set(e["extensions"]) - {
            "position", "depth", "selectiveLogic", "scan_depth", "probability", "useProbability",
            "case_sensitive", "match_whole_words", "exclude_recursion", "prevent_recursion",
        }:
            dropped_ext += 1
        raw.append(_from_card_book_entry(e, i) if card_style else _from_st_entry(e, i))
    if dropped_ext:
        notes.append(f"{dropped_ext} 个条目带有扩展字段（如自动化 / 脚本相关），已忽略，只保留文字")
    book = normalize_book({
        "name": data.get("name") or name_hint or "导入的世界书",
        "description": data.get("description") or "",
        "scan_depth": data.get("scan_depth", DEFAULT_SCAN_DEPTH),
        "budget_chars": DEFAULT_BUDGET_CHARS,
        "recursive": bool(data.get("recursive_scanning", False)),
        "entries": raw,
    })
    book["id"] = new_book_id()
    return book, notes


def export_worldbook(book: dict) -> dict:
    """导出为 SillyTavern World Info 文件格式（entries 以 uid 字符串为键）。"""
    entries = {}
    for e in book.get("entries", []):
        entries[str(e["uid"])] = {
            "uid": e["uid"],
            "key": list(e["key"]),
            "keysecondary": list(e["keysecondary"]),
            "comment": e["comment"],
            "content": e["content"],
            "constant": e["constant"],
            "vectorized": False,
            "selective": bool(e["keysecondary"]),
            "selectiveLogic": e["selectiveLogic"],
            "addMemo": True,
            "order": e["order"],
            "position": e["position"],
            "disable": e["disable"],
            "excludeRecursion": e["excludeRecursion"],
            "preventRecursion": e["preventRecursion"],
            "delayUntilRecursion": False,
            "probability": e["probability"],
            "useProbability": e["useProbability"],
            "depth": e["depth"],
            "group": "",
            "groupOverride": False,
            "groupWeight": 100,
            "scanDepth": e["scanDepth"],
            "caseSensitive": e["caseSensitive"],
            "matchWholeWords": e["matchWholeWords"],
            "useGroupScoring": None,
            "automationId": "",
            "role": None,
            "sticky": 0,
            "cooldown": 0,
            "delay": 0,
            "displayIndex": e["uid"],
        }
    return {"name": book.get("name", ""), "description": book.get("description", ""), "entries": entries}


# ══════════════════════════════════════════════════
#  匹配
# ══════════════════════════════════════════════════

_REGEX_KEY = re.compile(r"^/(.+)/([a-z]*)$", re.S)


def _key_matches(key: str, text: str, folded: str, case_sensitive: bool, whole_words: bool) -> bool:
    m = _REGEX_KEY.match(key)
    if m:
        pattern, flags_s = m.group(1), m.group(2)
        if len(pattern) > MAX_KEY_CHARS:
            return False
        flags = 0
        if "i" in flags_s or not case_sensitive:
            flags |= re.IGNORECASE
        if "s" in flags_s:
            flags |= re.DOTALL
        if "m" in flags_s:
            flags |= re.MULTILINE
        try:
            return re.search(pattern, text[-MAX_REGEX_SCAN_CHARS:], flags) is not None
        except re.error:
            return False
    if case_sensitive:
        hay, needle = text, key
    else:
        hay, needle = folded, key.casefold()
    if not needle:
        return False
    if whole_words and re.fullmatch(r"[\w\s'-]+", needle, re.ASCII):
        # 只有纯西文关键词才按整词；中文本身没有词边界，仍按子串
        return re.search(r"(?<![A-Za-z0-9_])" + re.escape(needle) + r"(?![A-Za-z0-9_])", hay) is not None
    return needle in hay


def _matched_keys(keys: Iterable[str], text: str, folded: str, e: dict) -> list:
    return [k for k in keys if _key_matches(k, text, folded, e["caseSensitive"], e["matchWholeWords"])]


def _entry_hit(e: dict, text: str, folded: str) -> Optional[list]:
    """返回命中的主关键词列表；不命中返回 None。"""
    primary = _matched_keys(e["key"], text, folded, e)
    if not primary:
        return None
    secondary = e["keysecondary"]
    if secondary:
        hits = _matched_keys(secondary, text, folded, e)
        logic = e["selectiveLogic"]
        if logic == LOGIC_AND_ANY and not hits:
            return None
        if logic == LOGIC_AND_ALL and len(hits) < len(secondary):
            return None
        if logic == LOGIC_NOT_ANY and hits:
            return None
        if logic == LOGIC_NOT_ALL and len(hits) == len(secondary):
            return None
    return primary


def scan_text(messages: list, depth: int) -> str:
    """messages：按时间顺序的 {role, content}；取最后 depth 条拼成扫描文本。"""
    picked = [str(m.get("content") or "") for m in messages if m.get("role") in ("user", "assistant")]
    if depth > 0:
        picked = picked[-depth:]
    else:
        picked = []
    return "\n".join(picked)


def activate(books: list, messages: list, rng: Optional[random.Random] = None) -> tuple[list, list]:
    """
    返回 (要注入的条目列表(按插入顺序), 触发记录列表)。
    每个触发记录：{book_id, book, uid, title, keys, constant}
    """
    rng = rng or random
    candidates = []  # (book, entry, keys)
    for book in books:
        book_depth = book.get("scan_depth", DEFAULT_SCAN_DEPTH)
        live = [e for e in book.get("entries", []) if not e["disable"] and (e["content"] or "").strip()]
        activated = {}
        texts = {}

        def text_for(e):
            d = e["scanDepth"] if e["scanDepth"] is not None else book_depth
            if d not in texts:
                t = scan_text(messages, d)
                texts[d] = (t, t.casefold())
            return texts[d]

        for e in live:
            if e["constant"]:
                activated[e["uid"]] = (e, [])
                continue
            t, f = text_for(e)
            keys = _entry_hit(e, t, f)
            if keys is not None:
                activated[e["uid"]] = (e, keys)
        # 可选：递归——已触发条目的正文也能触发别的条目
        if book.get("recursive"):
            for _ in range(MAX_RECURSION_STEPS):
                rec_text = "\n".join(e["content"] for e, _k in activated.values() if not e["preventRecursion"])
                rec_fold = rec_text.casefold()
                added = False
                for e in live:
                    if e["uid"] in activated or e["excludeRecursion"] or e["constant"]:
                        continue
                    keys = _entry_hit(e, rec_text, rec_fold)
                    if keys is not None:
                        activated[e["uid"]] = (e, keys)
                        added = True
                if not added:
                    break
        # 概率
        for uid, (e, keys) in list(activated.items()):
            if e["useProbability"] and e["probability"] < 100 and rng.random() * 100 >= e["probability"]:
                activated.pop(uid)
        # 预算：真正固定常驻优先，其次概率常驻，其余 order 高的优先（确保概率条目永不挤掉静态前缀）
        ranked = sorted(
            activated.values(),
            key=lambda x: (
                not is_static_constant_entry(x[0]),
                not x[0]["constant"],
                -x[0]["order"],
                x[0]["uid"],
            ),
        )
        used = 0
        budget = book.get("budget_chars", DEFAULT_BUDGET_CHARS)
        for e, keys in ranked:
            size = len(e["content"])
            if used + size > budget:
                continue
            used += size
            candidates.append((book, e, keys))
    # 插入顺序：order 小的在前（越靠后越贴近对话，与 ST 一致）
    candidates.sort(key=lambda x: (x[1]["order"], x[1]["uid"]))
    hits = [{
        "book_id": b["id"],
        "book": b["name"],
        "uid": e["uid"],
        "title": e["comment"] or (e["key"][0] if e["key"] else f"条目 {e['uid']}"),
        "keys": keys[:5],
        "constant": e["constant"],
    } for b, e, keys in candidates]
    return [e for _b, e, _k in candidates], hits


# ══════════════════════════════════════════════════
#  宏：{{char}} / {{user}}
# ══════════════════════════════════════════════════

_MACRO_CHAR = re.compile(r"\{\{\s*char\s*\}\}|<BOT>", re.I)
_MACRO_USER = re.compile(r"\{\{\s*user\s*\}\}|<USER>", re.I)
_MACRO_DROP = re.compile(r"\{\{\s*(?:original|trim)\s*\}\}", re.I)


def apply_macros(text: str, char_name: str, user_name: str) -> str:
    if not text:
        return text or ""
    text = _MACRO_DROP.sub("", text)
    text = _MACRO_CHAR.sub(lambda _m: char_name or "角色", text)
    return _MACRO_USER.sub(lambda _m: user_name or "你", text)


CONSTANT_LORE_HEADER = (
    "[世界书 · 常驻设定]\n"
    "以下是本剧场固定生效的世界观与基础设定，请在扮演时始终保持一致："
)


def is_static_constant_entry(entry: dict) -> bool:
    """判断条目是否为确定性的静态常驻条目（不含概率抽选常驻条目）。"""
    if not isinstance(entry, dict) or not entry.get("constant"):
        return False
    return not (bool(entry.get("useProbability")) and int(entry.get("probability", 100)) < 100)


def split_lore_entries(entries: list) -> tuple[list, list]:
    """将激活的世界书条目拆分为（常驻静态条目, 动态触发条目）。

    带随机概率抽选（useProbability=True 且 probability < 100）的常驻条目
    每轮可能随机出现或消失，归入动态尾块以免打穿静态前缀缓存。
    """
    constant_entries = []
    dynamic_entries = []
    for entry in entries or ():
        if is_static_constant_entry(entry):
            constant_entries.append(entry)
        else:
            dynamic_entries.append(entry)
    return constant_entries, dynamic_entries


def format_lore_block(
    entries: list,
    char_name: str,
    user_name: str,
    *,
    header: str | None = None,
) -> str:
    parts = []
    for e in entries:
        body = apply_macros(e["content"].strip(), char_name, user_name)
        title = e["comment"].strip()
        parts.append(f"【{title}】\n{body}" if title else body)
    if not parts:
        return ""
    title_header = (
        header
        if header is not None
        else "[世界书 · 本轮触发的设定]\n以下是与当前剧情相关的设定资料，请在扮演时保持一致："
    )
    return f"{title_header}\n\n" + "\n\n".join(parts)


# ══════════════════════════════════════════════════
#  角色卡解析（PNG tEXt chara / ccv3，或 JSON）
# ══════════════════════════════════════════════════

_PNG_SIG = b"\x89PNG\r\n\x1a\n"

_HTML_BLOCK = re.compile(r"<(script|style|iframe|object|embed|template)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_HTML_OPEN_BLOCK = re.compile(r"<(script|style|iframe|object|embed|template)\b[^>]*>.*\Z", re.I | re.S)
_HTML_TAG_NAMES = (
    "html|head|body|div|span|p|br|hr|img|a|font|center|b|i|u|s|em|strong|small|big|sup|sub|"
    "table|thead|tbody|tfoot|tr|td|th|ul|ol|li|dl|dt|dd|details|summary|section|article|aside|header|footer|nav|main|"
    "button|input|textarea|select|option|form|label|svg|path|g|circle|rect|canvas|video|audio|source|link|meta|"
    "script|style|iframe|object|embed|template|pre|code|blockquote|h[1-6]|marquee|progress|meter"
)
_HTML_TAG = re.compile(rf"</?(?:{_HTML_TAG_NAMES})\b[^>]*?/?>", re.I)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
_CODE_FENCE_HTML = re.compile(r"```(?:html|js|javascript|css)\b.*?```", re.I | re.S)


def sanitize_card_text(text, limit: int = MAX_TEXT_FIELD_CHARS) -> tuple[str, int]:
    """剥掉 HTML / 脚本片段，返回 (纯文字, 移除处数)。<START> 等酒馆标记不受影响。"""
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    removed = 0
    for pattern in (_CODE_FENCE_HTML, _HTML_BLOCK, _HTML_OPEN_BLOCK, _HTML_COMMENT, _HTML_TAG):
        text, n = pattern.subn("", text)
        removed += n
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:limit], removed


def _inflate(blob: bytes) -> bytes:
    """解压 zTXt/iTXt，限制解压后大小，防止压缩炸弹。"""
    d = zlib.decompressobj()
    out = d.decompress(blob, MAX_CARD_JSON_BYTES + 1)
    if len(out) > MAX_CARD_JSON_BYTES or d.unconsumed_tail:
        raise ValueError("角色卡数据过大")
    return out


def _png_text_chunks(data: bytes) -> dict:
    if not data.startswith(_PNG_SIG):
        raise ValueError("不是 PNG 文件")
    pos, chunks = 8, {}
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if len(body) < length:
            break
        pos += 12 + length
        try:
            if ctype == b"tEXt":
                k, _, v = body.partition(b"\x00")
                chunks[k.decode("latin-1").lower()] = v.decode("latin-1")
            elif ctype == b"zTXt":
                k, _, rest = body.partition(b"\x00")
                chunks[k.decode("latin-1").lower()] = _inflate(rest[1:]).decode("latin-1")
            elif ctype == b"iTXt":
                k, _, rest = body.partition(b"\x00")
                comp_flag = rest[0]
                rest = rest[2:]
                _lang, _, rest = rest.partition(b"\x00")
                _tkey, _, text = rest.partition(b"\x00")
                if comp_flag:
                    text = _inflate(text)
                chunks[k.decode("latin-1").lower()] = text.decode("utf-8")
        except Exception:
            continue
        if ctype == b"IEND":
            break
    return chunks


def _decode_card_payload(raw: str) -> dict:
    raw = raw.strip()
    try:
        decoded = base64.b64decode(raw, validate=False)
        if len(decoded) > MAX_CARD_JSON_BYTES:
            raise ValueError("角色卡数据过大")
        return json.loads(decoded.decode("utf-8"))
    except ValueError:
        raise
    except Exception:
        return json.loads(raw)


def read_card_bytes(data: bytes, filename: str = "") -> dict:
    """返回原始卡片 JSON（dict）。优先 ccv3，其次 chara。"""
    if data.startswith(_PNG_SIG):
        if len(data) > MAX_CARD_PNG_BYTES:
            raise ValueError("PNG 角色卡超过 15MB")
        chunks = _png_text_chunks(data)
        for key in ("ccv3", "chara"):
            if key in chunks:
                card = _decode_card_payload(chunks[key])
                if isinstance(card, dict):
                    return card
        raise ValueError("这张 PNG 里没有角色卡数据（缺少 chara / ccv3）")
    if len(data) > MAX_CARD_JSON_BYTES:
        raise ValueError("JSON 角色卡超过 5MB")
    try:
        card = json.loads(data.decode("utf-8-sig"))
    except Exception:
        raise ValueError("无法识别的文件：请上传 PNG 角色卡或 JSON")
    if not isinstance(card, dict):
        raise ValueError("JSON 角色卡格式不对")
    return card


_TEXT_FIELDS = (
    "name", "description", "personality", "scenario", "first_mes", "mes_example",
    "system_prompt", "post_history_instructions", "creator_notes", "creator", "character_version",
)


def parse_card(card: dict) -> dict:
    """
    规范化 V1/V2/V3 卡片为纯文字结构：
    {spec, name, description, personality, scenario, first_mes, alternate_greetings[], mes_example,
     system_prompt, post_history_instructions, creator_notes, character_book(dict|None), dropped[], sanitized}
    """
    spec = str(card.get("spec") or "")
    data = card.get("data") if isinstance(card.get("data"), dict) else card
    if not spec:
        spec = "chara_card_v1"
    dropped = []
    sanitized = 0
    out = {"spec": spec}
    for f in _TEXT_FIELDS:
        text, n = sanitize_card_text(data.get(f), 200 if f in ("name", "creator", "character_version") else MAX_TEXT_FIELD_CHARS)
        sanitized += n
        out[f] = text
    greetings = []
    for g in (data.get("alternate_greetings") or [])[:50]:
        text, n = sanitize_card_text(g)
        sanitized += n
        if text:
            greetings.append(text)
    out["alternate_greetings"] = greetings
    out["name"] = out["name"].strip() or "导入的角色"
    # 扩展字段：只认文字型的 depth_prompt，其余全部丢弃并告知
    ext = data.get("extensions") if isinstance(data.get("extensions"), dict) else {}
    depth_prompt = ext.get("depth_prompt") if isinstance(ext.get("depth_prompt"), dict) else None
    out["depth_prompt"] = ""
    if depth_prompt and isinstance(depth_prompt.get("prompt"), str):
        text, n = sanitize_card_text(depth_prompt["prompt"], 20000)
        sanitized += n
        out["depth_prompt"] = text
    labels = {
        "regex_scripts": "正则脚本 regex_scripts",
        "TavernHelper_scripts": "酒馆助手脚本",
        "tavern_helper": "酒馆助手脚本",
        "TavernHelper_variables": "酒馆助手变量",
    }
    for k in ext:
        if k == "depth_prompt":
            continue
        dropped.append(labels.get(k, f"扩展字段 {k}"))
    for k in ("assets", "group_only_greetings"):
        if data.get(k):
            dropped.append({"assets": "资源列表 assets（不下载外部资源）", "group_only_greetings": "群聊专用开场白"}[k])
    book = data.get("character_book")
    out["character_book"] = book if isinstance(book, dict) and book.get("entries") else None
    out["dropped"] = dropped
    out["sanitized"] = sanitized
    return out


def compose_persona_text(card: dict) -> str:
    """把卡片字段拼成小剧场人设文本；{{char}}/{{user}} 保留原样，发送时再替换。"""
    parts = []
    if card.get("description"):
        parts.append(card["description"])
    for label, key in (
        ("性格", "personality"),
        ("场景", "scenario"),
        ("对话示例", "mes_example"),
        ("系统提示", "system_prompt"),
        ("补充指令", "post_history_instructions"),
        ("角色备注", "depth_prompt"),
    ):
        if card.get(key):
            parts.append(f"【{label}】\n{card[key]}")
    return "\n\n".join(parts).strip()
