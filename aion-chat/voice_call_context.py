"""仅在进程内保留通话打断信息，供同一会话的下一轮消费。"""

from collections import OrderedDict
from threading import Lock
from time import monotonic
import unicodedata

from context_blocks import CTX_RUNTIME, context_message
from voice_prosody import sanitize_prosody_label

_TTL = 120.0
_CAPACITY = 64
_LIMIT = 260
_records: OrderedDict[tuple[str, str], tuple[float, str, str]] = OrderedDict()
_lock = Lock()


def _key(surface: str, target_id: str) -> tuple[str, str] | None:
    target_id = target_id.strip()
    return (surface, target_id) if surface in ("private", "chatroom") and target_id else None


def _expire(now: float) -> None:
    for key, (expires, _, _) in list(_records.items()):
        if expires <= now:
            del _records[key]


def normalize_unheard_segments(segments: list[str]) -> list[str]:
    items = []
    seen = set()
    for segment in segments:
        if not isinstance(segment, str):
            continue
        cleaned = " ".join("".join(
            " " if ch.isspace() else ch
            for ch in segment if ch.isspace() or not unicodedata.category(ch).startswith("C")
        ).split())
        if cleaned and cleaned not in seen:
            items.append(cleaned)
            seen.add(cleaned)
    return items


def record_interrupted_speech(
    surface: str, target_id: str, *, msg_id: str = "",
    unheard_segments: list[str] | None = None, now: float | None = None,
) -> dict:
    key = _key(surface, target_id)
    items = normalize_unheard_segments(unheard_segments or []) if key else []
    if not items:
        return {"recorded": False, "count": 0, "text": ""}
    text = " ".join(items)
    if len(text) > _LIMIT:
        text = text[:160].rstrip() + "…" + text[-99:].lstrip()
    with _lock:
        stamp = monotonic() if now is None else now
        _expire(stamp)
        _records[key] = (stamp + _TTL, msg_id, text)
        _records.move_to_end(key)
        if len(_records) > _CAPACITY:
            _records.popitem(last=False)
    return {"recorded": True, "count": len(items), "text": text}


def consume_voice_call_runtime_block(
    surface: str, target_id: str, *, prosody: dict | str | None = None, now: float | None = None,
) -> str:
    key = _key(surface, target_id)
    if key is None:
        return ""
    with _lock:
        _expire(monotonic() if now is None else now)
        record = _records.pop(key, None)
    blocks = []
    label = sanitize_prosody_label(prosody)
    if label:
        blocks.append(f"[语音通话语气] 对方刚刚这段语音听起来：{label}。")
    if record:
        unheard = record[2].rstrip("。")
        blocks.append(
            f"[语音通话打断] 你上一轮回复在语音播报中途被对方打断，以下内容对方没有听到：{unheard}。"
            "不要重复念刚才没说完的话，顺着对方的新话自然接下去。"
        )
    return "\n".join(blocks)


def clear_interrupted_speech(surface: str, target_id: str) -> None:
    key = _key(surface, target_id)
    if key is not None:
        with _lock:
            _records.pop(key, None)


def append_voice_call_runtime_state(state: list, runtime_text: str) -> None:
    if runtime_text.strip():
        message = context_message(CTX_RUNTIME, runtime_text)
        if message is not None:
            state.append(message)
