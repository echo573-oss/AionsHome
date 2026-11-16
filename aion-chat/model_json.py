import json
from typing import Any, Callable


def extract_json_value(
    raw: str,
    *,
    expected_type: type | tuple[type, ...] | None = None,
    predicate: Callable[[Any], bool] | None = None,
) -> Any | None:
    """Return the first valid JSON value embedded in a model response."""
    text = str(raw or "").strip()
    if not text:
        return None

    decoder = json.JSONDecoder(strict=False)
    for start, char in enumerate(text):
        if char not in "{[":
            continue
        try:
            data, _ = decoder.raw_decode(text[start:])
        except (json.JSONDecodeError, ValueError):
            continue
        if expected_type is not None and not isinstance(data, expected_type):
            continue
        if predicate is not None and not predicate(data):
            continue
        return data
    return None


def extract_json_object(
    raw: str,
    *,
    predicate: Callable[[Any], bool] | None = None,
) -> dict[str, Any] | None:
    data = extract_json_value(raw, expected_type=dict, predicate=predicate)
    return data if isinstance(data, dict) else None


def extract_digest_json_object(raw: str) -> dict[str, Any] | None:
    """Extract the digest summary object and merge standalone thought_reviews JSON if emitted separately."""
    primary = extract_json_object(
        raw,
        predicate=lambda obj: "memories" in obj or "discard_summary" in obj,
    )
    if primary is None:
        review_only = extract_json_object(
            raw,
            predicate=lambda obj: "thought_reviews" in obj,
        )
        return review_only if review_only is not None else extract_json_object(raw)
    if "thought_reviews" not in primary:
        review_obj = extract_json_object(
            raw,
            predicate=lambda obj: "thought_reviews" in obj,
        )
        if isinstance(review_obj, dict):
            merged = dict(primary)
            merged["thought_reviews"] = review_obj["thought_reviews"]
            if "reviewed_ids" in review_obj and "reviewed_ids" not in merged:
                merged["reviewed_ids"] = review_obj["reviewed_ids"]
            return merged
    return primary


def _find_unescaped_quote_pos(candidate: str, exc: json.JSONDecodeError) -> int:
    """Locate an unescaped inner double quote from a JSONDecodeError position."""
    if exc.msg == "Expecting ',' delimiter":
        if exc.pos < len(candidate) and candidate[exc.pos] == '"':
            return exc.pos
        if exc.pos > 0 and candidate[exc.pos - 1] == '"':
            return exc.pos - 1
    elif exc.msg in {
        "Expecting property name enclosed in double quotes",
        "Expecting value",
    }:
        cursor = exc.pos - 1
        while cursor >= 0 and candidate[cursor].isspace():
            cursor -= 1
        if cursor >= 0 and candidate[cursor] == ",":
            cursor -= 1
            while cursor >= 0 and candidate[cursor].isspace():
                cursor -= 1
            if cursor >= 0 and candidate[cursor] == '"':
                return cursor
    return -1


def repair_unescaped_json_quotes(
    candidate: str,
    *,
    predicate: Callable[[dict[str, Any]], bool] | None = None,
    max_repairs: int = 32,
) -> dict[str, Any] | None:
    """Limited repair for model JSON strings that leave inner double quotes unescaped."""
    repaired = candidate
    for _ in range(max_repairs + 1):
        try:
            data = json.loads(repaired, strict=False)
            if not isinstance(data, dict):
                return None
            if predicate is not None and not predicate(data):
                return None
            return data
        except json.JSONDecodeError as exc:
            quote_pos = _find_unescaped_quote_pos(repaired, exc)
            if quote_pos < 0:
                return None
            repaired = repaired[:quote_pos] + "\\" + repaired[quote_pos:]
    return None


def extract_json_object_with_repair(
    raw: str,
    *,
    predicate: Callable[[dict[str, Any]], bool] | None = None,
    max_repairs: int = 32,
) -> dict[str, Any] | None:
    """Extract a matching JSON object from model output, repairing unescaped inner quotes if needed."""
    text = str(raw or "").strip()
    if not text:
        return None
    data = extract_json_object(text, predicate=predicate)
    if data is not None:
        return data
    final_brace = text.rfind("}")
    if final_brace < 0:
        return None
    for start, char in enumerate(text[:final_brace]):
        if char != "{":
            continue
        data = repair_unescaped_json_quotes(
            text[start:final_brace + 1],
            predicate=predicate,
            max_repairs=max_repairs,
        )
        if data is not None:
            return data
    return None
