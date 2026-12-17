"""「寄往以后」核心领域模型、状态推导、视觉预设与完整性校验（零外部依赖）。

核心不变量：
1. 是否到期可拆（available）永远由服务端按当前真实时间即时推导，不信任外部时间参数。
2. 未拆信件（含已到期但尚未主动拆封）绝不在列表/信封摘要中暴露正文或附件内容。
3. 随机来信（random）在未解锁且未拆封前，绝不暴露真实 unlock_at，仅暴露区间描述。
4. 完整性哈希（integrity_sha256）绑定不可变历史身份与原文，身份迁移映射绝不改写原文。
"""
from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timezone
from typing import Any

UNLOCK_MODES = ("free", "scheduled", "random", "condition")
UNLOCK_MODE_LABELS: dict[str, str] = {
    "free": "自选信",
    "scheduled": "定时信",
    "random": "随机信",
    "condition": "情境信",
}
CATEGORY_LABEL_EXAMPLES: dict[str, tuple[str, ...]] = {
    "condition": ("拥抱信", "想念信", "成长信", "和好信", "日常信", "庆祝信"),
    "scheduled": ("生日信", "节日信", "纪念日信", "四季信", "远期信", "约定信"),
    "random": ("惊喜信", "彩蛋信", "恶作剧信", "漂流信"),
    "free": ("悄悄话", "睡前信", "故事信", "秘密信", "未完待续"),
}
WRITING_MODES = (
    "present_note",
    "revisit_branch",
    "random_memory",
    "free_roam",
    "quiet_solitude",
)
WRITING_MODE_LABELS: dict[str, str] = {
    "present_note": "当下随笔",
    "revisit_branch": "重访旧日",
    "random_memory": "随机回忆",
    "free_roam": "自由漫游",
    "quiet_solitude": "安静独处",
}
WRITING_MODE_GUIDANCE: dict[str, str] = {
    "present_note": "从此刻出发，看看这个念头会把你带到哪里。",
    "revisit_branch": "带着今天的理解，重新走进那段曾经的生活。",
    "random_memory": "看看偶然遇见的往事是否与此刻产生了新的联系。",
    "free_roam": "没有预定目的地，自主探索感兴趣的内容。",
    "quiet_solitude": "不依赖外部材料，自由思考和创作。",
}

ENVELOPE_COLORS: tuple[str, ...] = (
    "warm-cream",
    "sage-mist",
    "slate-blue",
    "ochre-linen",
    "rose-clay",
    "night-ink",
)
PAPER_STYLES: tuple[str, ...] = (
    "plain-cotton",
    "ruled-letter",
    "grid-journal",
    "botanical-edge",
)
WAX_SEALS: tuple[str, ...] = (
    "crimson-wax",
    "pine-wax",
    "amber-wax",
    "indigo-wax",
    "silver-wax",
)

INTEGRITY_VERSION = "fl-integrity-v1"
MAX_BODY_CHARS = 100_000
MAX_TITLE_CHARS = 120
MAX_EPIGRAPH_CHARS = 300
MAX_CONDITION_CHARS = 300
MAX_POSTMARK_CHARS = 80
MAX_CATEGORY_LABEL_CHARS = 24
MAX_VOICE_NOTE_CHARS = 4_000

AUDIO_KINDS: tuple[str, ...] = ("body", "voice_note")
AUDIO_FILENAMES: dict[str, str] = {
    "body": "__voice_body__.mp3",
    "voice_note": "__voice_note__.mp3",
}
INTERNAL_AUDIO_FILENAMES: frozenset[str] = frozenset(AUDIO_FILENAMES.values())
RAW_ARCHIVE_FILENAME_PREFIX = "__raw_archive__"
MAX_ILLUSTRATIONS_PER_LETTER = 6
MAX_ILLUSTRATION_TITLE_CHARS = 80
MAX_ILLUSTRATION_CAPTION_CHARS = 240
MAX_SLOT_KEY_CHARS = 48
ATTACHMENT_KINDS: tuple[str, ...] = (
    "illustration",
    "image",
    "history_image",
    "deferred_image",
    "file",
)


def is_internal_attachment_filename(filename: str | None) -> bool:
    """判断附件是否为内部受保护文件（音频缓存或原始创作源码档案），禁止通过公开附件接口直接提供。"""
    name = str(filename or "").strip()
    if not name:
        return False
    return name in INTERNAL_AUDIO_FILENAMES or name.startswith(RAW_ARCHIVE_FILENAME_PREFIX)


class LetterError(Exception):
    """领域统一异常，携带稳定错误码与 HTTP 状态建议。"""

    def __init__(self, code: str, message: str, *, status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_timestamp(value: str | None) -> float | None:
    """将 YYYY-MM-DD 或 ISO-8601 字符串解析为 UTC Epoch 秒。"""
    raw = str(value or "").strip()
    if not raw:
        return None
    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        try:
            dt = datetime.strptime(raw, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return None
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).timestamp()


def normalize_iso_datetime(value: str | None, *, end_of_day: bool = False) -> str | None:
    """标准化日期/时间为 UTC ISO-8601 字符串。"""
    raw = str(value or "").strip()
    if not raw:
        return None
    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        try:
            dt = datetime.strptime(raw, "%Y-%m-%d")
        except ValueError as exc:
            raise LetterError("letter:badDate", f"日期格式无效：{raw}", status_code=422) from exc
        if end_of_day:
            dt = dt.replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
        else:
            dt = dt.replace(hour=0, minute=0, second=0, tzinfo=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    ts = parse_iso_timestamp(raw)
    if ts is None:
        raise LetterError("letter:badDate", f"时间格式无效：{raw}", status_code=422)
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def pick_random_unlock_iso(window_start: str, window_end: str) -> tuple[str, str, str]:
    """在指定时间窗口内生成密码学随机解锁时刻（仅在封存时计算一次并持久化）。"""
    start_iso = normalize_iso_datetime(window_start, end_of_day=False)
    end_iso = normalize_iso_datetime(window_end, end_of_day=True)
    if not start_iso or not end_iso:
        raise LetterError("letter:badDate", "随机来信必须提供起始和结束时间范围", status_code=422)
    start_ts = int(parse_iso_timestamp(start_iso) or 0)
    end_ts = int(parse_iso_timestamp(end_iso) or 0)
    if end_ts <= start_ts:
        raise LetterError("letter:badDate", "随机来信的结束时间必须晚于起始时间", status_code=422)
    span = end_ts - start_ts
    chosen_ts = start_ts + secrets.randbelow(span + 1)
    chosen_iso = datetime.fromtimestamp(chosen_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return start_iso, end_iso, chosen_iso


def compute_letter_integrity(record: dict[str, Any]) -> str:
    """计算信件不可变核心载荷的 SHA-256 完整性摘要。

    注意：仅绑定原始历史身份（author_id/recipient_id）、原文、拆封契约与封存时刻，
    不绑定迁移后映射身份（mapped_*）或拆封后的 opened_at，确保迁移与拆封不破坏校验。
    """
    canonical_payload = {
        "v": INTEGRITY_VERSION,
        "id": str(record.get("id") or ""),
        "author_id": str(record.get("author_id") or ""),
        "recipient_id": str(record.get("recipient_id") or ""),
        "written_at": str(record.get("written_at") or ""),
        "sealed_at": str(record.get("sealed_at") or ""),
        "title": str(record.get("title") or ""),
        "epigraph": str(record.get("epigraph") or ""),
        "body": str(record.get("body") or ""),
        "unlock_mode": str(record.get("unlock_mode") or ""),
        "unlock_at": str(record.get("unlock_at") or ""),
        "unlock_window_start": str(record.get("unlock_window_start") or ""),
        "unlock_window_end": str(record.get("unlock_window_end") or ""),
        "unlock_condition": str(record.get("unlock_condition") or ""),
        "model_key": str(record.get("model_key") or ""),
        "model_id": str(record.get("model_id") or ""),
        "model_provider": str(record.get("model_provider") or ""),
    }
    voice_note = str(record.get("voice_note_script") or "")
    if voice_note:
        canonical_payload["voice_note_script"] = voice_note
    source_trace = record.get("source_trace")
    if isinstance(source_trace, dict):
        sealed_atts = source_trace.get("sealed_attachments")
        if isinstance(sealed_atts, list) and sealed_atts:
            normalized_digests = [
                {
                    "id": str(item.get("id") or ""),
                    "sha256": str(item.get("sha256") or "").lower(),
                    "role": str(item.get("role") or "public"),
                }
                for item in sealed_atts
                if isinstance(item, dict) and str(item.get("sha256") or "").strip()
            ]
            if normalized_digests:
                canonical_payload["sealed_attachments"] = normalized_digests
    blob = json.dumps(canonical_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def verify_letter_integrity(record: dict[str, Any]) -> bool:
    expected = str(record.get("integrity_sha256") or "").strip().lower()
    if not expected:
        return False
    return secrets.compare_digest(expected, compute_letter_integrity(record))


def sanitize_voice_note_script(raw: Any) -> str:
    """清理可选的独立语音留言文稿（剥离外层 [语音]...[/语音] 包裹，保留内部表演标记）。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    if text.startswith("[语音]") and text.endswith("[/语音]"):
        text = text[len("[语音]") : -len("[/语音]")].strip()
    elif text.startswith("【语音】") and text.endswith("【/语音】"):
        text = text[len("【语音】") : -len("【/语音】")].strip()
    return text[:MAX_VOICE_NOTE_CHARS]


def sanitize_category_label(raw: Any) -> str:
    """清理可选的信件展示细分类别（开放命名，不限制为封闭枚举）。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    cleaned = "".join(ch for ch in text if ch >= " " and ch != "\x7f").strip()
    return cleaned[:MAX_CATEGORY_LABEL_CHARS]


def resolve_display_category(unlock_mode: str, category_label: Any = "") -> str:
    """返回面向用户展示的信件类别：优先细分类别，未填写时回退至四种底层分类。"""
    custom = sanitize_category_label(category_label)
    if custom:
        return custom
    mode = str(unlock_mode or "free").strip().lower()
    return UNLOCK_MODE_LABELS.get(mode, "未来信")


def format_sealed_notice_text(
    author_name: str,
    *,
    unlock_mode: str,
    category_label: Any = "",
) -> str:
    """生成成功封存后的聊天轻提示文案（绝不含标题、正文、解锁时间或开启条件）。"""
    name = str(author_name or "").strip() or "AI"
    category = resolve_display_category(unlock_mode, category_label)
    return f"✉️ {name}给你寄了一封{category}"


def sanitize_visual_style(raw: dict[str, Any] | None) -> dict[str, str]:
    data = raw if isinstance(raw, dict) else {}
    color = str(data.get("envelope_color") or "warm-cream").strip().lower()
    if color not in ENVELOPE_COLORS:
        color = "warm-cream"
    paper = str(data.get("paper_style") or "plain-cotton").strip().lower()
    if paper not in PAPER_STYLES:
        paper = "plain-cotton"
    seal = str(data.get("wax_seal") or "crimson-wax").strip().lower()
    if seal not in WAX_SEALS:
        seal = "crimson-wax"
    postmark = str(data.get("postmark") or "").strip()[:MAX_POSTMARK_CHARS]
    return {
        "envelope_color": color,
        "paper_style": paper,
        "wax_seal": seal,
        "postmark": postmark,
    }


def evaluate_unlock_state(
    record: dict[str, Any],
    *,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """单点状态推导（借鉴 Wattle 设计）：
    基于服务端当前真实时间推导：
    - is_opened: 是否已被收信人主动拆封
    - is_available: 当前是否满足可拆条件（到期 != 已读）
    - state: 'opened' | 'ready' | 'condition_waiting' | 'sealed'
    """
    current_ts = float(now_ts) if now_ts is not None else datetime.now(timezone.utc).timestamp()
    opened_at = str(record.get("opened_at") or "").strip()
    mode = str(record.get("unlock_mode") or "free").strip().lower()

    if opened_at:
        return {
            "is_opened": True,
            "is_available": True,
            "state": "opened",
            "requires_condition_confirm": False,
        }

    if mode == "free":
        return {
            "is_opened": False,
            "is_available": True,
            "state": "ready",
            "requires_condition_confirm": False,
        }

    if mode == "condition":
        return {
            "is_opened": False,
            "is_available": True,
            "state": "condition_waiting",
            "requires_condition_confirm": True,
        }

    # scheduled / random
    unlock_ts = parse_iso_timestamp(record.get("unlock_at"))
    available = unlock_ts is not None and current_ts >= unlock_ts
    return {
        "is_opened": False,
        "is_available": available,
        "state": "ready" if available else "sealed",
        "requires_condition_confirm": False,
    }


def _unlock_hint_text(record: dict[str, Any], state_info: dict[str, Any]) -> str:
    mode = str(record.get("unlock_mode") or "free")
    if state_info["is_opened"]:
        return "已拆封"
    if mode == "free":
        return "随时可拆"
    if mode == "condition":
        cond = str(record.get("unlock_condition") or "").strip()
        return f"情境信：{cond}" if cond else "情境信：由收信人判断是否开启"
    if mode == "scheduled":
        if state_info["is_available"]:
            return "已到拆封日，等待亲手拆开"
        unlock_at = str(record.get("unlock_at") or "")
        return f"封存至 {unlock_at[:10]}" if unlock_at else "定时封存中"
    if mode == "random":
        if state_info["is_available"]:
            return "一封随机来信已悄悄抵达，等待拆封"
        w_start = str(record.get("unlock_window_start") or "")[:10]
        w_end = str(record.get("unlock_window_end") or "")[:10]
        if w_start and w_end:
            return f"随机来信（{w_start} 至 {w_end} 之间某天到来）"
        return "随机来信（静候到来）"
    return "封存中"


def to_envelope_dto(
    record: dict[str, Any],
    *,
    now_ts: float | None = None,
    viewer_id: str = "user",
) -> dict[str, Any]:
    """构造对外公开的信封 DTO。

    硬边界：
    - 永远不包含 body、正文摘录、写作思考过程或附件路径。
    - 随机信未解锁且未拆封前，绝不返回真实 unlock_at。
    """
    state_info = evaluate_unlock_state(record, now_ts=now_ts)
    mode = str(record.get("unlock_mode") or "free")
    effective_recipient = str(record.get("mapped_recipient_id") or record.get("recipient_id") or "user")
    can_open_role = viewer_id == effective_recipient or effective_recipient == "all"

    # 随机信在未解锁前隐藏精确 unlock_at
    visible_unlock_at: str | None = None
    if mode == "scheduled":
        visible_unlock_at = record.get("unlock_at") or None
    elif mode == "random" and (state_info["is_available"] or state_info["is_opened"]):
        visible_unlock_at = record.get("unlock_at") or None

    visual = sanitize_visual_style(record.get("visual_style"))
    source_trace = record.get("source_trace") or {}
    category_label = sanitize_category_label(
        record.get("category_label")
        or (source_trace.get("category_label") if isinstance(source_trace, dict) else "")
    )
    display_category = resolve_display_category(mode, category_label)
    model_audit = source_trace.get("model_audit") if isinstance(source_trace, dict) else {}
    if not isinstance(model_audit, dict):
        model_audit = {}
    tt_meta = source_trace.get("time_travel") if isinstance(source_trace, dict) else None
    is_reunion_letter = isinstance(tt_meta, dict) and bool(tt_meta.get("reunion_letter"))
    source_badge = "重逢来信" if is_reunion_letter else ""
    return {
        "id": record["id"],
        "author_id": record["author_id"],
        "author_name": record.get("author_name") or record["author_id"],
        "mapped_author_id": record.get("mapped_author_id") or record["author_id"],
        "recipient_id": record["recipient_id"],
        "recipient_name": record.get("recipient_name") or record["recipient_id"],
        "mapped_recipient_id": effective_recipient,
        "title": record.get("title") or "无题信笺",
        "epigraph": record.get("epigraph") or "",
        "visual_style": visual,
        "written_at": record.get("written_at") or "",
        "sealed_at": record.get("sealed_at") or "",
        "unlock_mode": mode,
        "category_label": category_label,
        "display_category": display_category,
        "is_reunion_letter": is_reunion_letter,
        "source_badge": source_badge,
        "unlock_at": visible_unlock_at,
        "unlock_window_start": record.get("unlock_window_start") or None,
        "unlock_window_end": record.get("unlock_window_end") or None,
        "unlock_condition": record.get("unlock_condition") or "",
        "unlock_hint": _unlock_hint_text(record, state_info),
        "state": state_info["state"],
        "is_available": state_info["is_available"],
        "is_opened": state_info["is_opened"],
        "requires_condition_confirm": state_info["requires_condition_confirm"],
        "can_open": bool(can_open_role and state_info["is_available"]),
        "opened_at": record.get("opened_at") or None,
        "opened_by": record.get("opened_by") or None,
        "model_key": record.get("model_key") or "",
        "model_provider": record.get("model_provider") or "",
        "model_id": record.get("model_id") or "",
        "confirmed_model_id": str(model_audit.get("confirmed_model_id") or ""),
        "confirmed_provider": str(model_audit.get("confirmed_provider") or ""),
        "model_verification": str(model_audit.get("model_verification") or ("unreported" if record.get("model_key") else "")),
        "persona_config_sha256": str(model_audit.get("persona_config_sha256") or ""),
        "persona_source": record.get("persona_source") or "",
        "writing_mode": record.get("writing_mode") or "",
        "source_trace": source_trace,
        "attachment_count": int(record.get("attachment_count") or 0),
        "integrity_ok": verify_letter_integrity(record),
    }


def to_opened_letter_dto(
    record: dict[str, Any],
    *,
    attachments: list[dict[str, Any]] | None = None,
    audio_state: dict[str, Any] | None = None,
    now_ts: float | None = None,
    viewer_id: str = "user",
) -> dict[str, Any]:
    """构造已拆封信件完整 DTO（仅允许在通过拆封门禁后调用）。"""
    envelope = to_envelope_dto(record, now_ts=now_ts, viewer_id=viewer_id)
    if not envelope["is_opened"]:
        raise LetterError("letter:notOpened", "信件尚未拆封，禁止读取正文", status_code=423)
    envelope["body"] = str(record.get("body") or "")
    envelope["char_count"] = len(envelope["body"])
    envelope["integrity_sha256"] = str(record.get("integrity_sha256") or "")
    envelope["attachments"] = list(attachments or [])
    has_voice_note = bool(str(record.get("voice_note_script") or "").strip())
    default_audio = {
        "body": {"ready": False, "url": None},
        "voice_note": {"has_script": has_voice_note, "ready": False, "url": None},
    }
    if isinstance(audio_state, dict):
        envelope["audio"] = audio_state
    else:
        envelope["audio"] = default_audio
    return envelope
