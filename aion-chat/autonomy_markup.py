"""纯文本协议：解析和移除隐藏状态，不接触调度、数据库和网络。"""
import json
import re


_STATE_BLOCK_RE = re.compile(
    r"\s*<autonomy_state>\s*(.*?)\s*</autonomy_state>\s*",
    re.IGNORECASE | re.DOTALL,
)
_STATE_OPEN_RE = re.compile(r"\s*<autonomy_state>\s*", re.IGNORECASE)
_STATE_MARKER_RE = re.compile(r"\s*<autonomy_state\b", re.IGNORECASE)


def consume_state_block(text: str) -> tuple[str, dict | None, str]:
    source = str(text or "")
    matches = list(_STATE_BLOCK_RE.finditer(source))
    if matches:
        raw = matches[-1].group(1).strip()
        clean = _STATE_BLOCK_RE.sub("", source).strip()
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            return clean, None, f"invalid autonomy state: {exc.msg}"
        if not isinstance(payload, dict):
            return clean, None, "autonomy state must be an object"
        return clean, payload, ""

    open_matches = list(_STATE_OPEN_RE.finditer(source))
    if open_matches:
        opening = open_matches[-1]
        clean = source[:opening.start()].strip()
        raw = source[opening.end():].lstrip()
        try:
            payload, _end = json.JSONDecoder().raw_decode(raw)
        except json.JSONDecodeError as exc:
            return clean, None, f"invalid unclosed autonomy state: {exc.msg}"
        if not isinstance(payload, dict):
            return clean, None, "unclosed autonomy state must be an object"
        return clean, payload, "recovered unclosed autonomy state"

    marker_matches = list(_STATE_MARKER_RE.finditer(source))
    if marker_matches:
        return source[:marker_matches[-1].start()].strip(), None, "invalid unclosed autonomy state tag"
    return source, None, "missing autonomy state"


def strip_autonomy_state(text: str) -> str:
    clean, _payload, _error = consume_state_block(text)
    return clean
