"""Lumi 记忆星云：每天读一次 知 与 Lumi 的私聊增量，由 Lumi 自己决定要不要点亮新的星星。

用法（在 memory-sky\\tools\\lumi_sky 目录下，用 aion-chat 的 .venv python）：
    python lumi_sky.py                 # 正式运行一次
    python lumi_sky.py --dry-run       # 只看 Lumi 会写什么，不写 sky.json、不推进游标
    python lumi_sky.py --fake-response 某文件.json   # 测试：不调模型，用文件里的回复
全程只读 aion-chat：聊天库先用 sqlite 备份接口拷到临时文件再读；不 import aion-chat 的代码。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import llm  # noqa: E402
import prompt as prompt_mod  # noqa: E402
import validate  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]                    # memory-sky\
DATA = Path(os.environ.get("LUMI_SKY_DATA") or ROOT / "data")
AION = Path(os.environ.get("LUMI_SKY_AION", r"D:\AionsHome\aion-chat"))
SKY_FILE, STATE_FILE, RUNS_LOG = DATA / "sky.json", DATA / "state.json", DATA / "runs.log"
SOURCE_ROOM_FILE = DATA / "source_room.json"
HISTORY, RAW, LOCK = DATA / "history", DATA / "raw", DATA / "run.lock"
FIRST_RUN_FROM = datetime(2026, 11, 15, 0, 0, 0)               # 本地时间，首次运行不早于这一刻
PER_MESSAGE_CHARS, BATCH_CHARS, MAX_BATCHES = 2200, 32000, 6


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def day_of(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def write_json_atomic(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def log_run(entry: dict) -> None:
    RUNS_LOG.parent.mkdir(parents=True, exist_ok=True)
    with RUNS_LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"time": now_iso(), **entry}, ensure_ascii=False) + "\n")


def load_state() -> dict:
    try:
        st = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(st, dict):
            return st
    except (OSError, ValueError):
        pass
    return {"last_ts": FIRST_RUN_FROM.timestamp() - 0.001, "last_ids_at_ts": [], "last_run_at": None, "last_decision": None}


def save_state(st: dict) -> None:
    write_json_atomic(STATE_FILE, st)


def load_sky() -> dict:
    if not SKY_FILE.exists():
        sky = validate.empty_sky()
        write_json_atomic(SKY_FILE, sky)
        return sky
    return validate.normalize_sky(json.loads(SKY_FILE.read_text(encoding="utf-8")))


def snapshot_history() -> Path | None:
    if not SKY_FILE.exists():
        return None
    HISTORY.mkdir(parents=True, exist_ok=True)
    target = HISTORY / f"sky-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    n = 1
    while target.exists():
        n += 1
        target = HISTORY / f"sky-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{n}.json"
    shutil.copy2(SKY_FILE, target)
    return target


class Lock:
    def __enter__(self):
        DATA.mkdir(parents=True, exist_ok=True)
        if LOCK.exists() and time.time() - LOCK.stat().st_mtime > 3600:
            LOCK.unlink(missing_ok=True)          # 一小时前的锁视为残留
        try:
            self.fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise SystemExit("已有一次运行在进行（data\\run.lock），本次退出")
        return self

    def __exit__(self, *exc):
        os.close(self.fd)
        LOCK.unlink(missing_ok=True)


# ── 读聊天 ────────────────────────────────────────────────────────────────
class SourceRoomError(RuntimeError):
    """私聊来源没配置或不再有效，不可当成无新增。"""


def load_source_room() -> str:
    try:
        settings = json.loads(SOURCE_ROOM_FILE.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise SourceRoomError("还没有指定要读的 Lumi 私聊窗口，请配置 data/source_room.json。") from None
    except (OSError, ValueError):
        raise SourceRoomError("无法读取 data/source_room.json，请检查窗口来源配置。") from None
    room_id = settings.get("room_id") if isinstance(settings, dict) else None
    if not isinstance(room_id, str) or not room_id.strip():
        raise SourceRoomError("data/source_room.json 里缺少有效的 room_id。")
    return room_id.strip()


def fetch_messages(db_path: Path, state: dict, room_id: str) -> tuple[list[dict], list[str], str]:
    """从同一只读快照取指定私聊的消息与房间模型；换模型不改变读取范围。"""
    tmp = Path(tempfile.gettempdir()) / f"lumi_sky_{os.getpid()}.db"
    src = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=30)
    try:
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    conn = sqlite3.connect(f"file:{tmp.as_posix()}?mode=ro", uri=True)
    try:
        room = conn.execute("SELECT connor_model FROM chatroom_rooms WHERE id=? AND type='connor_1v1'", (room_id,)).fetchone()
        if not room:
            raise SourceRoomError("已指定的窗口不存在或不是 Lumi 私聊；未读取其他窗口。")
        last_ts, seen = float(state["last_ts"]), set(state.get("last_ids_at_ts") or [])
        rows = conn.execute(
            "SELECT id, room_id, sender, content, created_at FROM chatroom_messages "
            "WHERE room_id=? AND sender IN ('user','connor') AND created_at >= ? ORDER BY created_at ASC, id ASC",
            (room_id, last_ts)).fetchall()
    finally:
        conn.close()
        for suffix in ("", "-journal"):
            Path(str(tmp) + suffix).unlink(missing_ok=True)
    msgs = [{"id": r[0], "room_id": r[1], "sender": r[2], "content": (r[3] or "").strip(), "created_at": float(r[4])}
            for r in rows if not (float(r[4]) == last_ts and r[0] in seen)]
    return [m for m in msgs if m["content"]], [room_id], str(room[0] or "").strip()


def make_batches(msgs: list[dict], lumi: str, user: str) -> list[dict]:
    """按时间顺序切批，每批文本不超过 BATCH_CHARS；单条超长会被截断。"""
    batches, cur, size = [], [], 0
    for m in msgs:
        text = m["content"]
        if len(text) > PER_MESSAGE_CHARS:
            text = text[:PER_MESSAGE_CHARS] + "…（过长已截断）"
        stamp = datetime.fromtimestamp(m["created_at"]).strftime("%Y-%m-%d %H:%M")
        line = f"[{stamp}] {lumi if m['sender'] == 'connor' else user}: {text}"
        if cur and size + len(line) + 1 > BATCH_CHARS:
            batches.append(cur)
            cur, size = [], 0
        cur.append({**m, "line": line})
        size += len(line) + 1
    if cur:
        batches.append(cur)
    return [{"msgs": b, "transcript": "\n".join(x["line"] for x in b),
             "date_min": day_of(b[0]["created_at"]), "date_max": day_of(b[-1]["created_at"])} for b in batches]


def advance_cursor(state: dict, batch_msgs: list[dict], decision: str) -> None:
    last = batch_msgs[-1]["created_at"]
    ids = [m["id"] for m in batch_msgs if m["created_at"] == last]
    if last == float(state["last_ts"]):
        ids = sorted(set(ids) | set(state.get("last_ids_at_ts") or []))
    state.update(last_ts=last, last_ids_at_ts=ids, last_run_at=now_iso(), last_decision=decision)


def summarize(rep: dict) -> str:
    parts = []
    if rep["new_nodes"]:
        parts.append("新星 " + "、".join(f"《{n['title']}》" for n in rep["new_nodes"]))
    if rep["new_families"]:
        parts.append("新星座 " + "、".join(f"《{f['title']}》" for f in rep["new_families"]))
    if rep["family_appends"]:
        parts.append(f"追加星座描述 {len(rep['family_appends'])} 处")
    if rep["core"]:
        parts.append(f"core {rep['core']['mode']}")
    if rep["links"] or rep["softlinks"]:
        parts.append(f"连线 {len(rep['links'])} 条 / 软连线 {len(rep['softlinks'])} 条")
    return "；".join(parts) or "无改动"


# ── 一批 ──────────────────────────────────────────────────────────────────
def process_batch(sky: dict, batch: dict, cfg: dict, user: str, args, index: int, total: int, generate):
    """返回 (status, new_sky|None, entry)。status: written / skipped / error。"""
    p = prompt_mod.build_prompt(lumi_name=cfg["name"], user_name=user, persona=cfg["persona"], sky=sky,
                                transcript=batch["transcript"], date_min=batch["date_min"], date_max=batch["date_max"])
    base = {"batch": f"{index}/{total}", "range": f"{batch['date_min']}~{batch['date_max']}",
            "messages": len(batch["msgs"]), "prompt_chars": len(p)}
    try:
        if args.fake_response:
            text, meta = Path(args.fake_response).read_text(encoding="utf-8"), {"model": "fake"}
        else:
            res = generate(p)
            text, meta = res["text"], {k: res[k] for k in ("model", "provider", "slug", "effort", "seconds", "usage")}
    except llm.LlmError as exc:
        return "error", None, {**base, "decision": "error", "reason": f"模型调用失败：{exc}"}
    RAW.mkdir(parents=True, exist_ok=True)
    raw_path = RAW / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-b{index}{'-dry' if args.dry_run else ''}.txt"
    raw_path.write_text(text, encoding="utf-8")
    base.update(meta, raw=str(raw_path.name))
    ops = validate.extract_json(text)
    if ops is None:
        return "error", None, {**base, "decision": "error", "reason": "Lumi 的回复不是可解析的 JSON，游标未推进"}
    reason = str(ops.get("reason") or "").strip()
    if ops.get("skip") is True:
        return "skipped", None, {**base, "decision": "skipped", "reason": reason or "（没写理由）"}
    new_sky, rep = validate.apply_operations(sky, ops, batch["date_min"], batch["date_max"], day_of(time.time()))
    if not validate.has_changes(rep):
        return "skipped", None, {**base, "decision": "skipped", "reason": reason or "没有有效改动",
                                 "rejected": rep["rejected"]}
    return "written", (new_sky, rep), {**base, "decision": "written", "reason": reason, "changed": summarize(rep),
                                       "report": rep}


def run(args) -> int:
    source_room = load_source_room()
    state = load_state()
    db = Path(args.db) if args.db else AION / "data" / "chat.db"
    msgs, rooms, room_model = fetch_messages(db, state, source_room)
    if not msgs:
        if not args.dry_run:
            state.update(last_run_at=now_iso(), last_decision="skipped")
            save_state(state)
            log_run({"decision": "skipped", "reason": "游标之后没有新的私聊消息", "rooms": rooms})
        print("没有新的私聊消息，跳过。")
        return 0
    cfg = llm.lumi_config(AION)
    # 一次运行沿用同一个模型；下一次运行重新读取这个房间的设置。
    try:
        generate = None if args.fake_response else llm.prepare_lumi_call(
            AION, DATA / "agy-workspace", room_model or cfg["model_key"],
        )
    except llm.LlmError as exc:
        reason = f"模型调用失败：{exc}"
        if not args.dry_run:
            log_run({"decision": "error", "reason": reason, "rooms": rooms, "messages": len(msgs)})
        print(f"出错，游标未推进：{reason}", file=sys.stderr)
        return 1
    user = llm.user_name(AION)
    sky = load_sky()
    batches = make_batches(msgs, cfg["name"], user)
    todo = batches[:MAX_BATCHES]
    print(f"读到 {len(msgs)} 条新消息，分 {len(batches)} 批，本次处理 {len(todo)} 批。")
    for i, batch in enumerate(todo, 1):
        status, result, entry = process_batch(sky, batch, cfg, user, args, i, len(todo), generate)
        entry["rooms"] = rooms
        print(f"[{i}/{len(todo)}] {entry['decision']}：{entry.get('changed') or entry['reason']}")
        if status == "error":
            if not args.dry_run:
                log_run(entry)
            print("出错，游标未推进：", entry["reason"], file=sys.stderr)
            return 1
        if status == "written":
            new_sky, rep = result
            if not args.dry_run:
                entry["history"] = (snapshot_history() or Path("")).name
                write_json_atomic(SKY_FILE, new_sky)
            sky = new_sky
        if not args.dry_run:
            advance_cursor(state, batch["msgs"], status)
            save_state(state)
            log_run(entry)
        else:
            print(json.dumps(entry, ensure_ascii=False, indent=2))
    if len(batches) > len(todo):
        print(f"还剩 {len(batches) - len(todo)} 批留到下次运行。")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Lumi 记忆星云每日写入")
    ap.add_argument("--dry-run", action="store_true", help="不写 sky.json / state.json / runs.log")
    ap.add_argument("--fake-response", help="测试用：不调模型，直接读这个文件作为模型回复")
    ap.add_argument("--db", help="测试用：指定聊天库路径（默认 aion-chat\\data\\chat.db，只读快照）")
    args = ap.parse_args(argv)
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    try:
        with Lock():
            return run(args)
    except SourceRoomError as exc:
        reason = f"私聊来源未启用：{exc}"
        if not args.dry_run:
            log_run({"decision": "error", "reason": reason})
        print(reason, file=sys.stderr)
        return 2
    except Exception as exc:   # 任何意外：记一条 error，游标保持原样
        log_run({"decision": "error", "reason": f"未预期的错误：{type(exc).__name__}: {exc}"})
        print("未预期的错误：", type(exc).__name__, exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
