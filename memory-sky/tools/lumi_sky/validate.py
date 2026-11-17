"""解析并校验 Lumi 的输出，再把合法的部分并进 sky。非法的条目只丢那一条，其余照写。纯函数，不碰磁盘。"""
from __future__ import annotations

import copy
import difflib
import json
import re
from datetime import date

CORE_ID = "core"
CORE_TITLE = "灵魂核心"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_TITLE, MIN_CONTENT, MAX_CONTENT = 30, 10, 1500
MAX_NEW_NODES, MAX_NEW_LINKS = 8, 10
CORE_MAX = 4000
DEDUP_DAYS = 3          # 72 小时
SIMILARITY = 0.85
RECENT_FOR_SIMILARITY = 30


def empty_sky() -> dict:
    return {"nodes": [{"id": CORE_ID, "kind": "core", "title": CORE_TITLE, "content": ""}],
            "links": [], "softlinks": [], "families": []}


def normalize_sky(sky) -> dict:
    """容错：缺的键补上，保证一定有 core。"""
    if not isinstance(sky, dict):
        return empty_sky()
    out = {"nodes": [n for n in sky.get("nodes", []) if isinstance(n, dict) and isinstance(n.get("id"), str)],
           "links": [list(p) for p in sky.get("links", []) if isinstance(p, (list, tuple)) and len(p) == 2],
           "softlinks": [list(p) for p in sky.get("softlinks", []) if isinstance(p, (list, tuple)) and len(p) == 2],
           "families": [f for f in sky.get("families", []) if isinstance(f, dict) and isinstance(f.get("id"), str)]}
    if not any(n.get("kind") == "core" for n in out["nodes"]):
        out["nodes"].insert(0, empty_sky()["nodes"][0])
    return out


def extract_json(text: str):
    """从模型回复里取出 JSON 对象：兼容 ```json 围栏和前后多余文字；多个对象时取最像结果的那个。"""
    if not isinstance(text, str) or not text.strip():
        return None
    body = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", body, re.S)
    candidates = [body] + ([fence.group(1).strip()] if fence else [])
    for cand in candidates:
        try:
            data = json.loads(cand)
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
    decoder, found = json.JSONDecoder(), []
    for m in re.finditer(r"\{", body):
        try:
            obj, _ = decoder.raw_decode(body[m.start():])
        except ValueError:
            continue
        if isinstance(obj, dict):
            found.append(obj)
    keyed = [o for o in found if {"skip", "new_nodes", "core"} & set(o)]
    pool = keyed or found
    return max(pool, key=lambda o: len(json.dumps(o, ensure_ascii=False))) if pool else None


def _norm(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", str(text or "")).lower()


def _num(value, lo, hi):
    if isinstance(value, bool) or value is None:
        return None
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if lo <= x <= hi and x == x else None


def _days(d: str) -> int:
    y, m, dd = (int(p) for p in d.split("-"))
    return date(y, m, dd).toordinal()


def _valid_date(value, date_min, date_max):
    if not isinstance(value, str) or not DATE_RE.match(value):
        return None
    try:
        _days(value)
    except ValueError:
        return None
    return value if date_min <= value <= date_max else None


def _next_id(prefix: str, taken: set) -> str:
    i = 1
    while f"{prefix}-{i:02d}" in taken:
        i += 1
    return f"{prefix}-{i:02d}"


def apply_operations(sky: dict, ops: dict, date_min: str, date_max: str, today: str):
    """返回 (新的 sky, 报告)。报告里 rejected 列出被丢掉的条目和原因。"""
    sky = normalize_sky(copy.deepcopy(sky))
    rej: list[str] = []
    rep = {"new_nodes": [], "new_families": [], "family_appends": [], "core": None,
           "links": [], "softlinks": [], "rejected": rej}
    if not isinstance(ops, dict):
        rej.append("输出不是对象")
        return sky, rep

    nodes_by_id = {n["id"]: n for n in sky["nodes"]}
    taken_ids = set(nodes_by_id)
    fam_by_id = {f["id"]: f for f in sky["families"]}
    taken_fids = set(fam_by_id)
    existing_titles = {_norm(f.get("title")) for f in sky["families"]}
    today_compact = today.replace("-", "")

    # ── 新星座（先登记，之后没有成员的会被清掉）──
    fkey2id: dict[str, str] = {}
    new_fam_ids: list[str] = []
    for nf in ops.get("new_families") or []:
        if not isinstance(nf, dict):
            rej.append("new_families 项不是对象")
            continue
        key, title = nf.get("key"), str(nf.get("title") or "").strip()
        desc = str(nf.get("description") or "").strip()
        if not isinstance(key, str) or not key or key in fkey2id:
            rej.append(f"星座 key 缺失或重复：{key!r}")
            continue
        if not title or len(title) > MAX_TITLE:
            rej.append(f"星座《{title[:12]}》名字为空或太长")
            continue
        if _norm(title) in existing_titles:
            rej.append(f"星座《{title}》与已有星座重名")
            continue
        fid = _next_id(f"f-{today_compact}", taken_fids)
        taken_fids.add(fid)
        existing_titles.add(_norm(title))
        fkey2id[key] = fid
        new_fam_ids.append(fid)
        fam = {"id": fid, "title": title, "members": [], "description": desc[:3000]}
        sky["families"].append(fam)
        fam_by_id[fid] = fam

    # ── 新星 ──
    key2id: dict[str, str] = {}
    events = [n for n in sky["nodes"] if n.get("kind") != "core"]
    recent_for_sim = sorted(events, key=lambda n: (n.get("date", ""), n["id"]))[-RECENT_FOR_SIMILARITY:]
    accepted_nodes: list[dict] = []
    raw_nodes = ops.get("new_nodes") or []
    if not isinstance(raw_nodes, list):
        rej.append("new_nodes 不是数组")
        raw_nodes = []
    for nn in raw_nodes[:MAX_NEW_NODES]:
        if not isinstance(nn, dict):
            rej.append("new_nodes 项不是对象")
            continue
        key = nn.get("key")
        title = str(nn.get("title") or "").strip()
        content = str(nn.get("content") or "").strip()
        label = f"星星《{title[:12] or key}》"
        if not isinstance(key, str) or not key or key in key2id:
            rej.append(f"{label} key 缺失或重复")
            continue
        if not title or len(title) > MAX_TITLE:
            rej.append(f"{label} 名字为空或超过 {MAX_TITLE} 字")
            continue
        if not (MIN_CONTENT <= len(content) <= MAX_CONTENT):
            rej.append(f"{label} 正文长度 {len(content)} 不在 {MIN_CONTENT}–{MAX_CONTENT}")
            continue
        d = _valid_date(nn.get("date"), date_min, date_max)
        if not d:
            rej.append(f"{label} 日期 {nn.get('date')!r} 不合法或不在 {date_min}~{date_max}")
            continue
        imp_raw = _num(nn.get("importance"), 0.5, 5.49)
        val = _num(nn.get("valence"), -1, 1)
        aro = _num(nn.get("arousal"), 0, 1)
        if imp_raw is None or val is None or aro is None:
            rej.append(f"{label} importance/valence/arousal 缺失或超出范围")
            continue
        imp = int(round(imp_raw))
        dup = None
        for other in recent_for_sim + accepted_nodes:
            near = abs(_days(d) - _days(other["date"])) <= DEDUP_DAYS if other.get("date") else False
            if near and _norm(other.get("title")) == _norm(title):
                dup = f"72 小时内已有同名星星《{other['title']}》"
                break
            if difflib.SequenceMatcher(None, _norm(content)[:400], _norm(other.get("content"))[:400]).ratio() >= SIMILARITY:
                dup = f"正文与《{other.get('title')}》相似度≥{SIMILARITY}"
                break
        if dup:
            rej.append(f"{label} 重复：{dup}")
            continue
        nid = _next_id(f"n-{d.replace('-', '')}", taken_ids)
        taken_ids.add(nid)
        key2id[key] = nid
        node = {"id": nid, "title": title, "date": d, "importance": imp,
                "valence": round(val, 2), "arousal": round(aro, 2), "content": content}
        accepted_nodes.append(node)
        # 星座归属：只认已有 id 或本次新建的 key，认不出的那一项丢掉，星星本身照留
        for ref in nn.get("families") or []:
            fid = fam_by_id.get(ref, {}).get("id") if isinstance(ref, str) and ref in fam_by_id else fkey2id.get(ref)
            if not fid:
                rej.append(f"{label} 的星座引用 {ref!r} 不存在，已忽略该引用")
                continue
            if nid not in fam_by_id[fid]["members"]:
                fam_by_id[fid]["members"].append(nid)
    if len(raw_nodes) > MAX_NEW_NODES:
        rej.append(f"new_nodes 超过 {MAX_NEW_NODES} 颗，多出的被忽略")
    sky["nodes"].extend(accepted_nodes)
    rep["new_nodes"] = [{"id": n["id"], "title": n["title"], "date": n["date"], "importance": n["importance"],
                         "valence": n["valence"], "arousal": n["arousal"], "content": n["content"]} for n in accepted_nodes]
    nodes_by_id.update({n["id"]: n for n in accepted_nodes})

    # ── 没有成员的新星座丢掉 ──
    for fid in new_fam_ids:
        if not fam_by_id[fid]["members"]:
            sky["families"] = [f for f in sky["families"] if f["id"] != fid]
            rej.append(f"新星座《{fam_by_id[fid]['title']}》没有有效成员，已丢弃")
        else:
            rep["new_families"].append({"id": fid, "title": fam_by_id[fid]["title"]})

    # ── 给已有星座追加描述 ──
    for ap in ops.get("family_description_appends") or []:
        if not isinstance(ap, dict):
            rej.append("family_description_appends 项不是对象")
            continue
        fid, text = ap.get("family_id"), str(ap.get("text") or "").strip()
        fam = next((f for f in sky["families"] if f["id"] == fid and fid not in new_fam_ids), None) if isinstance(fid, str) else None
        if not fam:
            rej.append(f"追加描述的星座 id {fid!r} 不存在")
            continue
        if len(text) < 8:
            rej.append(f"《{fam['title']}》的追加描述太短")
            continue
        fam["description"] = (fam.get("description", "").rstrip() + "\n\n" + text[:1500]).strip()
        rep["family_appends"].append({"family_id": fam["id"], "title": fam["title"], "text": text[:1500]})

    # ── core ──
    core_op = ops.get("core")
    if isinstance(core_op, dict) and str(core_op.get("mode") or "none").lower() != "none":
        mode = str(core_op.get("mode")).lower()
        text, reason = str(core_op.get("text") or "").strip(), str(core_op.get("reason") or "").strip()
        core = next(n for n in sky["nodes"] if n.get("kind") == "core")
        if mode not in {"append", "rewrite"}:
            rej.append(f"core.mode {mode!r} 不认识")
        elif not reason:
            rej.append("core 改动没有写理由，已忽略")
        elif len(text) < (20 if mode == "rewrite" else 6):
            rej.append("core 文本太短，已忽略")
        else:
            new_content = text if mode == "rewrite" else ((core.get("content", "").rstrip() + "\n\n" + text).strip())
            if len(new_content) > CORE_MAX:
                rej.append(f"core 超过 {CORE_MAX} 字，已忽略")
            else:
                rep["core"] = {"mode": mode, "reason": reason, "text": text, "before_len": len(core.get("content", ""))}
                core["content"] = new_content

    # ── 连线 ──
    def resolve(token):
        if not isinstance(token, str):
            return None
        return key2id.get(token) or (token if token in nodes_by_id else None)

    seen = {frozenset(p) for p in sky["links"] + sky["softlinks"]}
    budget = MAX_NEW_LINKS
    for field, bucket in (("links", sky["links"]), ("softlinks", sky["softlinks"])):
        for pair in ops.get(field) or []:
            if budget <= 0:
                rej.append("本次新增连线超过上限，多出的被忽略")
                break
            if not (isinstance(pair, (list, tuple)) and len(pair) == 2):
                rej.append(f"{field} 项不是一对 id")
                continue
            a, b = resolve(pair[0]), resolve(pair[1])
            if not a or not b or a == b:
                rej.append(f"{field} 连线 {list(pair)!r} 引用了不存在的 id 或自连")
                continue
            if CORE_ID in (a, b):
                rej.append(f"{field} 连线涉及 core，已忽略")
                continue
            if frozenset((a, b)) in seen:
                continue
            seen.add(frozenset((a, b)))
            bucket.append([a, b])
            rep[field].append([a, b])
            budget -= 1

    # ── 成员按时间序（日期，再按 id）──
    order = {n["id"]: (n.get("date", ""), n["id"]) for n in sky["nodes"]}
    for fam in sky["families"]:
        fam["members"] = sorted(dict.fromkeys(m for m in fam.get("members", []) if m in order), key=lambda m: order[m])
    return sky, rep


def has_changes(rep: dict) -> bool:
    return bool(rep["new_nodes"] or rep["new_families"] or rep["family_appends"] or rep["core"]
                or rep["links"] or rep["softlinks"])
