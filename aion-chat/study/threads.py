"""Pure helpers: who wrote what, personal cards, discussion threads, addressing."""
from __future__ import annotations

import re
from collections import defaultdict

AI_SPEAKERS = ("aion", "connor")


def speaker_of(comment: dict, authorship: dict[int, str], lumi_prefix: str) -> str:
    known = authorship.get(int(comment["id"]))
    if known:
        return known
    role = comment.get("author_role") or ("ai" if str(comment.get("from_who", "")).lower() in ("ai", "assistant", "claude") else "human")
    if role != "ai":
        return "user"
    text = str(comment.get("content") or "").lstrip()
    if lumi_prefix and text.startswith(lumi_prefix):
        return "connor"
    return "aion"


def strip_prefix(text: str, lumi_prefix: str) -> str:
    text = str(text or "")
    if lumi_prefix and text.lstrip().startswith(lumi_prefix):
        return text.lstrip()[len(lumi_prefix):].lstrip()
    return text


def normalize(comments: list[dict], authorship: dict[int, str], lumi_prefix: str) -> list[dict]:
    out = []
    for c in comments:
        speaker = speaker_of(c, authorship, lumi_prefix)
        out.append({
            "id": int(c["id"]),
            "paragraph_idx": int(c.get("paragraph_idx") or 0),
            "selected_text": c.get("selected_text") or "",
            "sel_start_idx": c.get("sel_start_idx"),
            "sel_end_idx": c.get("sel_end_idx"),
            "sel_end_para_idx": c.get("sel_end_para_idx"),
            "content": strip_prefix(c.get("content"), lumi_prefix) if speaker == "connor" else str(c.get("content") or ""),
            "reply_to": int(c["reply_to"]) if c.get("reply_to") is not None else None,
            "speaker": speaker,
            "visibility": c.get("visibility") or "shared",
            "created_at": c.get("created_at") or "",
        })
    out.sort(key=lambda c: (c["created_at"], c["id"]))
    return out


def build(comments: list[dict]) -> dict:
    """Return personal cards per speaker and discussion threads.

    A thread is either a top-level comment with at least one reply, or a
    paragraph where two or more people left top-level annotations.
    """
    by_id = {c["id"]: c for c in comments}

    def root_of(c):
        seen = set()
        while c["reply_to"] is not None and c["reply_to"] in by_id and c["id"] not in seen:
            seen.add(c["id"])
            c = by_id[c["reply_to"]]
        return c["id"]

    roots = [c for c in comments if c["reply_to"] is None or c["reply_to"] not in by_id]
    descendants: dict[int, list[dict]] = defaultdict(list)
    for c in comments:
        r = root_of(c)
        if r != c["id"]:
            descendants[r].append(c)

    para_roots: dict[int, list[dict]] = defaultdict(list)
    for r in roots:
        para_roots[r["paragraph_idx"]].append(r)

    threads, thread_of = [], {}
    used = set()
    for idx, group in para_roots.items():
        if len({r["speaker"] for r in group}) >= 2:
            key = f"p{idx}"
            members = sorted(group, key=lambda r: (r["created_at"], r["id"]))
            msgs = []
            for r in members:
                used.add(r["id"])
                thread_of[r["id"]] = key
                msgs.append(r)
                msgs.extend(descendants.get(r["id"], []))
            threads.append(_thread(key, idx, members[0], msgs))
    for r in roots:
        if r["id"] in used or not descendants.get(r["id"]):
            continue
        key = f"c{r['id']}"
        thread_of[r["id"]] = key
        threads.append(_thread(key, r["paragraph_idx"], r, [r] + descendants[r["id"]]))
    threads.sort(key=lambda t: t["last_at"], reverse=True)

    cards = {s: [] for s in ("user",) + AI_SPEAKERS}
    for r in roots:
        cards.setdefault(r["speaker"], []).append({
            **r,
            "responses": len(descendants.get(r["id"], [])),
            "thread": thread_of.get(r["id"]),
        })
    for lst in cards.values():
        lst.sort(key=lambda c: (c["paragraph_idx"], c["created_at"], c["id"]))
    return {"cards": cards, "threads": threads, "root_of": {c["id"]: root_of(c) for c in comments}}


def _thread(key, idx, head, msgs):
    msgs = sorted(msgs, key=lambda m: (m["created_at"], m["id"]))
    quote = next((m["selected_text"] for m in msgs if m["reply_to"] is None and m["selected_text"]), "")
    private = any(m["visibility"] != "shared" for m in msgs if m["reply_to"] is None)
    return {"key": key, "paragraph_idx": idx, "quote": quote, "head_id": head["id"],
            "messages": msgs, "last_at": msgs[-1]["created_at"] if msgs else "", "private": private}


def mentions(text: str, names: dict[str, str]) -> set[str]:
    found = set()
    for speaker in AI_SPEAKERS:
        for alias in {names.get(speaker, ""), {"aion": "岚", "connor": "Lumi"}[speaker]}:
            if alias and re.search(r"[@＠]\s*" + re.escape(alias), text, flags=re.I):
                found.add(speaker)
    return found


def addressees(parent_speaker: str, text: str, names: dict[str, str]) -> list[str]:
    """Default to the author of the comment being replied to; @ adds others.

    Replying under your own note addresses nobody unless someone is @-ed.
    Order: the original author first, then 岚, then Lumi.
    """
    picked = []
    if parent_speaker in AI_SPEAKERS:
        picked.append(parent_speaker)
    for s in AI_SPEAKERS:
        if s in mentions(text, names) and s not in picked:
            picked.append(s)
    return picked
