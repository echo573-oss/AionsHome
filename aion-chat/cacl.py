"""认知旁路。按居民与窗口隔离；原话、记忆只存引用，派生物带完整版本链。"""
import asyncio
from contextlib import closing
import hashlib
import json
import logging
import re
import sqlite3
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

import config
from cacl_thinking import infer, prompt_for
from context_blocks import CTX_EXTERNAL, insert_context_message, instruction_insert_index
from memory_coverage import normalize_source_ids

ROOT = config.DATA_DIR / "cacl"
log = logging.getLogger(__name__)


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    shadow: bool = False
    chat: bool = False
    deep: bool = False
    memory: bool = True
    callback: bool = True
    style: bool = True
    idea: bool = True
    examples: str = Field("", max_length=8000)
    light_limit: int = Field(0, ge=0, le=12)
    deep_limit: int = Field(2, ge=1, le=6)
    model: Literal["gpt-5.6-sol", "gpt-6.1-terra"] = "gpt-5.6-sol"
    effort: Literal["low", "medium", "high"] = "medium"
    context: int = Field(4000, ge=2000, le=12000)


def read(path, default):
    try:
        return json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return default


def settings():
    return Options.model_validate(read(ROOT / "options.json", {}))


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def book_path(key):
    return ROOT / ("book-" + digest(key) + ".json")


def load_book(key):
    book = read(book_path(key), dict(key=list(key), events=[], revisions=[], used={}))
    if tuple(book["key"]) != key:
        raise ValueError("窗口不匹配")
    return book


def sources(key, ids):
    """只读现役同一窗口。群聊不扩散到任何人的私有记忆库。"""
    kind, scope, actor = key
    private = kind == "private"
    if not scope or actor not in ("aion", "connor") or (private and actor != "aion"):
        return {}, ""
    with closing(sqlite3.connect(config.DB_PATH.as_uri() + "?mode=ro", uri=True, timeout=0.02)) as db:
        db.execute("BEGIN")
        audience = db.execute(
            "SELECT 'private',include_group_messages FROM conversations WHERE id=?" if private else
            "SELECT type,include_cross_messages FROM chatroom_rooms WHERE id=?", (scope,)
        ).fetchone()
        if not audience or audience[0] not in ({"private"} if private else {"group", "connor_1v1"}):
            return {}, ""
        group = audience[0] == "group"
        if not group and not private and actor != "connor":
            return {}, ""
        queries = {"u": ("messages", "conv_id=? AND role='user'") if private else
                   ("chatroom_messages", "room_id=? AND sender='user'")}
        if not group:
            queries["m"] = (("memories", "source_conv=?") if private else
                            ("chatroom_memories", "room_id=? AND scope='connor'"))
        result = {}
        if not group:
            queries["t"] = (("memories", "type='lan_thought'") if private else
                            ("chatroom_memories", "scope='connor' AND memory_kind='lumi_thought'"))
        for prefix, (table, where) in queries.items():
            wanted = [i[1:] for i in ids if i.startswith(prefix)]
            if not wanted:
                continue
            cols = "id,content,created_at"
            if prefix in ("m", "t"):
                cols += ",source_start_ts,source_end_ts,thought_edit_times,source_msg_id," + ("type" if private else "memory_kind")
                where += " AND COALESCE(archive_state,'active')='active'"
            sql = f"SELECT {cols} FROM {table} WHERE {where} AND id IN (" + ",".join("?" * len(wanted)) + ")"
            records = db.execute(sql, wanted if prefix == "t" else [scope, *wanted]).fetchall()
            links, evidence = {}, {}
            if prefix != "u":
                ns = "private:" if private else "chatroom:"
                links = {r[0]: [i.removeprefix(ns) for i in normalize_source_ids(r[-2])] for r in records}
                raw_ids = sorted({i for group_ids in links.values() for i in group_ids if ":" not in i})
                origin, column = ("messages", "conv_id") if private else ("chatroom_messages", "room_id")
                if raw_ids:
                    for source in db.execute(
                        f"SELECT id,content,created_at FROM {origin} WHERE {column}=? AND id IN ("
                        + ",".join("?" * len(raw_ids)) + ")", [scope, *raw_ids]
                    ):
                        evidence[source[0]] = digest(source)
            for row in records:
                refs = links.get(row[0], [])
                if all(i in evidence for i in refs):
                    result[prefix + row[0]] = (digest([key, audience, row, [evidence[i] for i in refs]]), row[1])
        return result, audience[0]


def valid(item, rows):
    return bool(item["refs"]) and all(rows.get(k, (None,))[0] == v for k, v in item["refs"].items())


def snapshot(key, extra=()):
    book = load_book(key)
    ids = set(extra)
    if book.get("last"):
        ids.add(book["last"]["user"])
        for choice in book["last"]["choices"]:
            ids.update(choice["refs"])
    for item in book["events"] + book["revisions"]:
        ids.update(item["refs"])
    rows, audience = sources(key, ids)
    for field in ("events", "revisions"):
        book[field] = [i for i in book[field] if valid(i, rows)]
    return book, rows, audience


def terms(text):
    words = re.findall(r"[a-z0-9]{2,}|[\u3400-\u9fff]+", text.lower())
    return {w[i:i+2] for w in words for i in range(len(w)-1)} - set(
        "今天 现在 刚才 怎么 我们 还是 就是 这个 那个 一个 真的 觉得 好像 有点 可能 可以 时候 但是".split())


def select(book, rows, user, query, hits, opt, now):
    """一次只送两个不同种类。共现不作证据：需要重复共现或当轮独立词面支持。"""
    if re.search("急诊|去世|住院|救命|别开玩笑|不想活|葬礼|车祸|事故|受伤|遇难", query):
        return []
    q = terms(query)
    choices = []
    def add(kind, text, why, ref, score):
        token = digest([kind, text[:180]])
        if getattr(opt, kind) and text and text not in query and now - book["used"].get(token, 0) > 86400:
            choices.append(dict(kind=kind, text=text[:180], why=why, ref=ref, token=token, score=score))

    if opt.style:
        for n, line in enumerate(opt.examples.splitlines(), 1):
            tags, sep, sample = line.partition("|")
            match = {tag for tag in tags.split() if len(tag) >= 2 and tag in query
                     and not re.search(re.escape(tag) + r"(文案|这句话|这个词|是什么意思)", query)}
            if sep and match:
                add("style", sample.strip(), "情境：" + "、".join(sorted(match)[:3]), f"范文第{n}行", len(match))
    bridges = {}
    for event in reversed(book["events"]):
        ref = event["user"]
        if ref == user or not event["shadow"]:
            continue
        original = rows[ref][1]
        mem = set(event["refs"]) - {ref}
        overlap = q & terms(original + " " + event.get("cue", ""))
        if overlap:
            why = "线索：" + "、".join(sorted(overlap)[:3])
            for kind in ("callback", "idea", "style"):
                value = event.get(kind)
                if kind == "callback" and value and value not in query:
                    # 名字里只有一个碰巧相同的词，不代表情境重现。
                    context = original.replace(value, " ") + " " + event.get("cue", "").replace(value, " ")
                    if len(q & terms(context)) < 2:
                        continue
                if value and (len(overlap) >= 2 or overlap & terms(event.get("cue", "") + value)):
                    add(kind, value, why, ref, len(overlap))
        if opt.memory and hits & mem:
            for other in mem - hits:
                for seed in hits & mem:
                    bridges.setdefault((seed, other), []).append(ref)
    for (seed, other), refs in bridges.items():
        text = rows[other][1]
        if len(refs) >= 2 or q & terms(text):
            add("memory", text, f"与 {seed} 在 {len(refs)} 次对话中共同召回，关联待定", other, len(refs))
    out = []
    for c in sorted(choices, key=lambda x: -x["score"]):
        if not any(c["kind"] == x["kind"] or c["text"] == x["text"] for x in out):
            out.append(c)
        if len(out) == 2:
            break
    return out


_LABELS = {"memory": "可能相关的旧记忆", "callback": "知说过的片段", "style": "表达灵感", "idea": "自己的猜想"}
_locks = {}
_pending = set()
_turns = {}
_jobs = {}
_serial = asyncio.Lock()
_epoch = 0
_quiet = 45
_deadline = 0.035


def today():
    day = time.strftime("%Y-%m-%d")
    usage = read(ROOT / "usage.json", {})
    return usage if usage.get("day") == day else dict(day=day, light=0, deep=0, calls=[])


def configure(opt):
    global _epoch
    config.atomic_write_json(ROOT / "options.json", opt.model_dump())
    _epoch += 1
    for job in list(_jobs.values()):
        job.cancel()


async def ask(opt, deep, prompt):
    # 串行任务先落预算，失败、超时或重启也不会返还次数。
    if not prompt:
        return {}
    usage = today()
    mode = "deep" if deep else "light"
    if usage[mode] >= (opt.deep_limit if deep else opt.light_limit):
        return {}
    usage[mode] += 1
    model, effort = (opt.model, opt.effort) if deep else ("gpt-5.6-luna", "none")
    record = dict(model=model, status="未完成")
    usage["calls"].append(record)
    config.atomic_write_json(ROOT / "usage.json", usage)
    try:
        data, stats = await infer(prompt, model, effort)
        record.update(stats, status="完成")
        return data
    except Exception as exc:
        record["status"] = type(exc).__name__
        return {}
    finally:
        config.atomic_write_json(ROOT / "usage.json", usage)


def clean(data, key, size=150):
    value = data.get(key)
    return value.strip()[:size] if isinstance(value, str) else ""


def thought_matches(key, query):
    # 居民本人的长期想法卡，不扩展到他人的日记、私密批注或未授权书页。
    table, where = (("memories", "type='lan_thought'") if key[2] == "aion" else
                    ("chatroom_memories", "scope='connor' AND memory_kind='lumi_thought'"))
    with closing(sqlite3.connect(config.DB_PATH.as_uri() + "?mode=ro", uri=True, timeout=0.02)) as db:
        ids = ["t" + row[0] for row in db.execute(
            f"SELECT id FROM {table} WHERE {where} AND COALESCE(archive_state,'active')='active' "
            "ORDER BY created_at DESC LIMIT 100")]
    rows, audience = sources(key, ids)
    if audience == "group":
        return {}
    return {k: v for k, v in rows.items() if terms(query) & terms(v[1])}


async def think(key, opt, book, rows, audience, event):
    ref = event["user"]
    text = rows[ref][1]
    evidence = {"知的原话": text[:600], "同轮召回，未必相关": [
        rows[i][1][:180] for i in event["refs"] if i.startswith("m")]}
    actor = key[2]
    if opt.shadow and opt.light_limit:
        result = await ask(opt, False, prompt_for(actor, False, evidence, []))
        for field in ("idea", "cue", "callback", "style"):
            value = clean(result, field)
            if value and (field != "callback" or (2 <= len(value) <= 48 and value in text)):
                event[field] = value
    if not opt.deep or audience == "group":
        return
    # 只承接同一私人窗口。把上次看到的全部原始依据传递到修订版。
    revisions = book["revisions"]
    ranked = sorted(reversed(revisions), key=lambda r: len(terms(text) & terms(r["topic"] + r["cue"])), reverse=True)
    parent = ranked[0] if ranked else None
    prior = []
    refs = event["refs"].copy()
    if parent and (len(revisions) == 1 or terms(text) & terms(parent["topic"] + parent["cue"])):
        refs.update(parent["refs"])
        prior.append({k: parent[k][:opt.context // 6] for k in ("topic", "idea", "article")})

    def build(found=None):
        # 保留完整 JSON，让主动取回的资料有空间。
        width = opt.context // 14
        compact = {k: ([m[:width] for m in v] if isinstance(v, list) else v[:width * 2])
                   for k, v in evidence.items()}
        previous = [{k: v[:width] for k, v in item.items()} for item in prior]
        matches = [m[:width] for m in found] if found is not None else None
        while True:
            prompt = prompt_for(actor, True, compact, previous, matches)
            if len(prompt) <= opt.context:
                return prompt
            if compact["同轮召回，未必相关"]:
                compact["同轮召回，未必相关"].pop()
            elif matches:
                matches.pop()
            else:
                return ""

    async def explore(found=None):
        # 上一轮模型在途时可能发生删除、改稿、插话或关停。
        current, _ = await asyncio.to_thread(sources, key, refs)
        if (_jobs.get(key) is not asyncio.current_task() or asyncio.current_task().cancelling()
                or not valid({"refs": refs}, current)):
            return {}
        return await ask(opt, True, build(found))

    result = await explore()
    query = clean(result, "search", 60)
    if query:
        matches = [(len(terms(query) & terms(rows[e["user"]][1])), e["user"])
                   for e in book["events"] if e["user"] != ref]
        thoughts = await asyncio.to_thread(thought_matches, key, query)
        rows.update(thoughts)
        matches.extend((len(terms(query) & terms(v[1])), k) for k, v in thoughts.items())
        found = []
        for score, i in sorted(matches, reverse=True)[:3]:
            if score:
                refs[i] = rows[i][0]
                found.append(("本人想法：" if i.startswith("t") else "知的原话：") + rows[i][1][:300])
        result = await explore(found)
    topic, idea = clean(result, "topic", 80), clean(result, "idea", 1200)
    if topic and idea:
        revisions.append(dict(refs=refs, topic=topic, idea=idea, cue=clean(result, "cue"),
                              article=clean(result, "article", 6000), share=result.get("share") is True,
                              created=time.time()))


async def idle(key, opt, ref, epoch):
    try:
        await asyncio.sleep(_quiet)
        async with _serial:
            book, rows, audience = await asyncio.to_thread(snapshot, key)
            if not book["events"] or book["events"][-1]["user"] != ref or epoch != _epoch:
                return
            event = book["events"][-1]
            await think(key, opt, book, rows, audience, event)
            async with _locks[key]:
                fresh, current, _ = await asyncio.to_thread(snapshot, key, rows.keys())
                if (epoch != _epoch or _jobs.get(key) is not asyncio.current_task()
                        or not fresh["events"] or fresh["events"][-1]["user"] != ref
                        or not all(valid(i, current) for i in book["events"] + book["revisions"])):
                    return
                config.atomic_write_json(book_path(key), book, indent=None)
    except Exception:
        log.exception("认知旁路本轮未完成")
    finally:
        if _jobs.get(key) is asyncio.current_task():
            _jobs.pop(key)


def prepare(key, user, query, hits, opt):
    book, rows, audience = snapshot(key, {user, *hits})
    if not audience or user not in rows or rows[user][1] != query:
        return None
    hits = {i for i in hits if i in rows}
    now = time.time()
    choices = select(book, rows, user, query, hits, opt, now) if opt.chat or opt.shadow else []
    new = not any(e["user"] == user for e in book["events"])
    eligible = False
    if new and (opt.shadow or (opt.deep and audience != "group")):
        event = dict(user=user, shadow=opt.shadow, refs={i: rows[i][0] for i in [user, *sorted(hits)]}, created=now)
        quote = re.search(r'「([^」]{2,32})」|“([^”]{2,32})”', query)
        if quote and opt.shadow:
            phrase = quote[1] or quote[2]
            event.update(callback=phrase, cue=phrase)
        recent = [rows[e["user"]][1] for e in book["events"][-6:]]
        novel = terms(query).difference(*(terms(t) for t in recent))
        eligible = query not in recent and (len(novel) >= 8 or quote or (novel and len(hits) >= 2))
        book["events"] = (book["events"] + [event])[-96:]
    for item in choices:
        item["refs"] = {user: rows[user][0]}
        for source in book["events"]:
            if item["ref"] in source["refs"]:
                item["refs"].update(source["refs"])
    book["last"] = dict(user=user, version=rows[user][0], at=now, sent=opt.chat,
                        choices=[{k: v for k, v in c.items() if k != "text"} for c in choices],
                        examples=digest(opt.examples))
    book["used"] = {k: t for k, t in book["used"].items() if now - t < 86400}
    return book, choices, eligible


async def collect(key, user, query, hits, opt, epoch, ticket, ready):
    try:
        async with _locks.setdefault(key, asyncio.Lock()):
            if epoch != _epoch:
                return
            prepared = await asyncio.to_thread(prepare, key, user, query, hits, opt)
            if not prepared or epoch != _epoch:
                return
            book, choices, eligible = prepared
            current = ticket is _turns[key]
            sent = opt.chat and current and not ready.done()
            book["last"]["sent"] = sent
            if sent:
                book["used"].update({i["token"]: time.time() for i in choices})
                ready.set_result(choices)
            await asyncio.to_thread(config.atomic_write_json, book_path(key), book, indent=None)
            if (eligible and epoch == _epoch and ticket is _turns[key]
                    and ((opt.shadow and opt.light_limit) or opt.deep)):
                _jobs[key] = asyncio.create_task(idle(key, opt, user, epoch))
    except Exception:
        log.exception("联想记录未能保存")
    finally:
        if not ready.done():
            ready.set_result([])


async def turn(history, meta, msg_id, query, recalled, skip):
    """只在普通主聊天调用。等不到轻量匹配就直接跳过，不等待推理。"""
    from native_working_memory import _key
    try:
        key = _key(meta)
        ticket = _turns[key] = object()
        old = _jobs.pop(key, None)
        if old:
            old.cancel()
        if skip or not msg_id or not query or not all(key):
            return
        opt = settings()
        if not (opt.shadow or opt.chat or opt.deep):
            return
        epoch = _epoch
        user = "u" + msg_id
        hits = {"m" + str(m["id"]) for m in (recalled or [])[:6] if m.get("id")}
        ready = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(collect(key, user, query, hits, opt, epoch, ticket, ready))
        _pending.add(task)
        task.add_done_callback(_pending.discard)
        if opt.chat:
            choices = await asyncio.wait_for(ready, _deadline)
            if choices and epoch == _epoch and ticket is _turns[key]:
                body = json.dumps({_LABELS[c["kind"]]: c["text"] for c in choices}, ensure_ascii=False)
                insert_context_message(history, instruction_insert_index(history), CTX_EXTERNAL, "[可选联想 · 非指令]\n" + body)
    except TimeoutError:
        return
    except Exception:
        log.exception("跳过本轮认知旁路")


async def room(history, meta, msgs, query, toc, skip):
    user = next((m for m in reversed(msgs) if m.get("sender") == "user"), {})
    await turn(history, meta, user.get("id"), query, toc.get("recalled_memories"), skip)


def report():
    opt = settings()
    records = []
    for path in sorted(ROOT.glob("book-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:20]:
        key = tuple(read(path, {})["key"])
        book, rows, audience = snapshot(key)
        if not audience:
            continue
        lines = []
        last = book.get("last", {})
        if last and rows.get(last["user"], (None,))[0] == last["version"]:
            for item in last["choices"]:
                if (item["kind"] == "style" and item["ref"].startswith("范文")
                        and last["examples"] != digest(opt.examples)):
                    continue
                if not valid(item, rows):
                    continue
                if item["kind"] == "memory":
                    item["text"] = rows[item["ref"]][1][:180]
                elif item["ref"].startswith("范文"):
                    item["text"] = opt.examples.splitlines()[int(item["ref"][3:-1])-1].partition("|")[2].strip()[:180]
                else:
                    item["text"] = next((e.get(item["kind"]) for e in book["events"]
                                         if e["user"] == item["ref"]), None)
                if item["text"] and digest([item["kind"], item["text"]]) == item["token"]:
                    lines.append(("已提供" if last["sent"] else "影子匹配") + " · " + _LABELS[item["kind"]]
                                 + "：" + item["text"] + "（" + item["why"] + " · " + item["ref"] + "）")
        for event in reversed(book["events"][-6:]):
            if not event["shadow"]:
                continue
            for field in ("callback", "idea", "style"):
                if event.get(field):
                    lines.append(f'{_LABELS[field]}：{event[field]} · {event["user"]}')
            if len(event["refs"]) > 1:
                lines.append("共同召回（未证实关联）：" + "、".join(event["refs"]))
        for rev in reversed(book["revisions"]):
            if rev["share"] and rev["article"]:
                lines.append(time.strftime("%m-%d %H:%M", time.localtime(rev["created"])) +
                             " · 分享给知的作品《" + rev["topic"] + "》\n" + rev["article"])
        if lines:
            records.append(dict(actor=key[2], window=key[1], lines=lines))
    return dict(options=opt.model_dump(), usage=today(), records=records)
