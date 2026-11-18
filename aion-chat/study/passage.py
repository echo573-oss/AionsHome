"""Windowing and in-text highlight ranges for the in-page context view."""
from __future__ import annotations

NEIGHBORS = 5
STEP = 5
MAX_SLICE = 40  # per request only; the page can keep extending


def clamp_focus(focus, total) -> int:
    try:
        focus = int(focus)
    except (TypeError, ValueError):
        focus = 0
    if total is None or int(total) <= 0:
        return max(0, focus)
    return max(0, min(focus, int(total) - 1))


def initial_window(focus, total, neighbors: int = NEIGHBORS) -> tuple[int, int]:
    """Return (start, count) covering `neighbors` paragraphs on each side of focus."""
    focus = clamp_focus(focus, total)
    start = max(0, focus - neighbors)
    end = focus + neighbors
    if total is not None and int(total) > 0:
        end = min(end, int(total) - 1)
    return start, end - start + 1


def extend_window(start: int, last: int, total, direction: str, step: int = STEP) -> tuple[int, int] | None:
    """Return (start, count) for the *new* slice only, or None when already at that edge.

    `last` is the inclusive index of the last paragraph already loaded.
    """
    start, last = int(start), int(last)
    if direction == "before":
        if start <= 0:
            return None
        new_start = max(0, start - step)
        return new_start, start - new_start
    if total is not None and int(total) > 0 and last >= int(total) - 1:
        return None
    new_start = last + 1
    end = last + step
    if total is not None and int(total) > 0:
        end = min(end, int(total) - 1)
    if end < new_start:
        return None
    return new_start, end - new_start + 1


def edges(start: int, last: int, total) -> dict:
    at_end = total is not None and int(total) > 0 and int(last) >= int(total) - 1
    return {"at_start": int(start) <= 0, "at_end": at_end}


def _offsets(comment: dict, idx: int, text: str) -> tuple[int, int] | None:
    """Character range of a comment inside paragraph `idx`, or None if it doesn't land here."""
    start_p = int(comment.get("paragraph_idx") or 0)
    end_p = comment.get("sel_end_para_idx")
    end_p = start_p if end_p is None else int(end_p)
    if not (start_p <= idx <= end_p):
        return None
    length = len(text)
    sel_s, sel_e = comment.get("sel_start_idx"), comment.get("sel_end_idx")
    if start_p == end_p == idx:
        if sel_s is not None and sel_e is not None:
            try:
                s, e = int(sel_s), int(sel_e)
            except (TypeError, ValueError):
                return None
        else:
            quote = str(comment.get("selected_text") or "")
            if not quote or quote not in text:
                return None
            s = text.index(quote)
            e = s + len(quote)
    elif idx == start_p:
        s = int(sel_s) if sel_s is not None else 0
        e = length
    elif idx == end_p:
        s = 0
        e = int(sel_e) if sel_e is not None else length
    else:
        s, e = 0, length
    s = max(0, min(s, length))
    e = max(s, min(e, length))
    return (s, e) if e > s else None


def highlight_ranges(idx: int, text: str, comments: list[dict]) -> list[dict]:
    """In-text highlight ranges for one paragraph, in reading order."""
    marks = []
    for comment in comments:
        span = _offsets(comment, idx, text or "")
        if not span:
            continue
        marks.append({"start": span[0], "end": span[1], "comment_id": int(comment["id"]),
                      "speaker": comment.get("speaker") or "user"})
    marks.sort(key=lambda m: (m["start"], -m["end"], m["comment_id"]))
    return marks
