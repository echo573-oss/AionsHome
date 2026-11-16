#!/usr/bin/env python
"""Review 台账工具（AionsHome Agent 间 Review 协作协议）。

台账是 JSON（venv 里没有 PyYAML，不要引新依赖），默认路径
``reviews/<date>-<scope>.issues.json``。所有 issue 只在台账里登记，
双方一律引用 ``AH-YYYYMMDD-NN``，不要写"上一轮第 X 节第 Y 条"。

用法::

    python scripts/review_ledger.py list [--status open] [--severity high]
    python scripts/review_ledger.py todo
    python scripts/review_ledger.py seal      # 锁定描述字段摘要（Review 方交付台账前跑一次；修订描述后用 --reseal）
    python scripts/review_ledger.py check     # 校验必填字段 / 状态合法 / 有没有被越权改描述（可用 --baseline-ref 对照 git 提交）
    python scripts/review_ledger.py stats
    python scripts/review_ledger.py new AH-20261116-01

约定（见 AGENTS.md「Review 协作协议」）:
* 修复方只允许改 ``status`` / ``commit`` / ``fix_note``；描述字段被改会被 check 报出来。
* ``status``: open -> fixing -> fixed -> verified；旁路 wontfix / needs-human。
* ``evidence.verification``: static-only（低，不能算修好） / reproduced（中） / mutation-tested（高）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_LEDGER_DIR = BASE_DIR / "reviews"

STATUSES = ("open", "fixing", "fixed", "verified", "wontfix", "needs-human")
SEVERITIES = ("high", "medium", "low")
VERIFICATIONS = ("static-only", "reproduced", "mutation-tested")
_ISSUE_ID_RE = re.compile(r"^AH-(?:\d{8}|\d{4})-\d{2,}$")

# 这些字段由 Review 方定义，修复方不得修改（seal 会把摘要锁进 locked_digest）
LOCKED_FIELDS = ("title", "severity", "file", "line", "trigger", "impact", "found_by", "fix_hint")
REQUIRED_FIELDS = ("id", "title", "severity", "status", "file", "line", "trigger", "impact", "found_by")


def find_ledger(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).resolve()
    candidates = sorted(DEFAULT_LEDGER_DIR.glob("*.issues.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not candidates:
        raise SystemExit(f"找不到台账：{DEFAULT_LEDGER_DIR}\\*.issues.json（用 --ledger 指定）")
    return candidates[0]


def load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"台账读取失败 {path}：{exc!r}")
    if not isinstance(data, dict) or not isinstance(data.get("issues"), list):
        raise SystemExit(f"台账格式不对 {path}：应为 {{'issues': [ ... ]}}")
    return data


def save(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def locked_digest(issue: dict) -> str:
    parts = []
    for key in LOCKED_FIELDS:
        value = issue.get(key)
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False, sort_keys=True)
        parts.append(f"{key}={value!r}")
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


def digest_of_values(values: dict) -> str:
    """由「封存时的字段值」重算摘要 —— 校验越权时以这份快照为准，不以当前字段为准。"""
    parts = []
    for key in LOCKED_FIELDS:
        value = values.get(key)
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False, sort_keys=True)
        parts.append(f"{key}={value!r}")
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


def cmd_list(args, data: dict) -> int:
    issues = data["issues"]
    if args.status:
        issues = [i for i in issues if i.get("status") == args.status]
    if args.severity:
        issues = [i for i in issues if i.get("severity") == args.severity]
    if not issues:
        print("（无匹配）")
        return 0
    order = {s: n for n, s in enumerate(STATUSES)}
    issues = sorted(issues, key=lambda i: (order.get(i.get("status"), 99), i.get("id", "")))
    for issue in issues:
        print(f"[{issue.get('severity','?'):6s}] {issue.get('id','?'):16s} {issue.get('status','?'):12s} {issue.get('title','')}")
        print(f"          {issue.get('file','')}:{issue.get('line','')}")
    print(f"\n共 {len(issues)} 条")
    return 0


def cmd_todo(args, data: dict) -> int:
    buckets = {
        "需要修（open / fixing）": lambda i: i.get("status") in ("open", "fixing"),
        "待复核（fixed）": lambda i: i.get("status") == "fixed",
        "要人裁决（needs-human）": lambda i: i.get("status") == "needs-human",
        "明确不改（wontfix）": lambda i: i.get("status") == "wontfix",
    }
    for title, pick in buckets.items():
        picked = [i for i in data["issues"] if pick(i)]
        if not picked:
            continue
        print(f"\n── {title} ──")
        for issue in picked:
            print(f"  {issue.get('id','?'):16s} [{issue.get('severity','?'):6s}] {issue.get('title','')}")
            if issue.get("fix_note"):
                print(f"      fix_note: {issue['fix_note']}")
    return 0


def _values_differ(a, b) -> bool:
    """区分类型与数值，避免 Python 里 0 == False 或 1 == True 掩盖篡改。"""
    return type(a) is not type(b) or a != b


def _load_baseline_ledger(ledger_path: Path, baseline_ref: str) -> dict:
    try:
        rel = ledger_path.resolve().relative_to(BASE_DIR.resolve()).as_posix()
    except ValueError as exc:
        raise SystemExit(f"台账不在仓库内，无法读取基线 {baseline_ref}：{exc!r}") from exc
    try:
        raw = subprocess.check_output(
            ["git", "-C", str(BASE_DIR), "show", f"{baseline_ref}:{rel}"],
            stderr=subprocess.PIPE,
        )
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode("utf-8", errors="replace").strip()
        raise SystemExit(f"读取基线提交 {baseline_ref}:{rel} 失败：{detail}") from exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise SystemExit(f"基线提交 {baseline_ref}:{rel} 不是合法 JSON：{exc!r}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("issues"), list):
        raise SystemExit(f"基线提交 {baseline_ref}:{rel} 格式非法")
    return data


def cmd_seal(args, data: dict) -> int:
    """锁定描述字段摘要。

    **Review 方在把台账交出去之前就该 seal 全部 issue**（不是只 seal 已关闭的）——
    否则修复方先把 status 从 open 改成 fixed、再改描述，就绕过了检测。
    """
    sealed = 0
    snapshot = data.setdefault("_locked_snapshot", {})
    if not isinstance(snapshot, dict):
        raise SystemExit("台账 _locked_snapshot 不是对象，无法 seal")
    for issue in data["issues"]:
        iid = str(issue.get("id") or "").strip()
        if not iid:
            continue
        if issue.get("locked_digest") and not args.reseal:
            continue
        if args.only_closed and issue.get("status") == "open":
            continue
        issue["locked_digest"] = locked_digest(issue)
        snapshot[iid] = {f: issue.get(f) for f in LOCKED_FIELDS}
        sealed += 1
    if sealed:
        save(args.ledger, data)
    print(f"已锁定 {sealed} 条的描述字段摘要")
    return 0


def cmd_check(args, data: dict) -> int:
    problems: list[str] = []
    seen: set[str] = set()
    raw_snapshots = data.get("_locked_snapshot")
    if raw_snapshots is not None and not isinstance(raw_snapshots, dict):
        problems.append("_locked_snapshot 必须为对象")
        snapshots: dict = {}
    else:
        snapshots = raw_snapshots or {}

    baseline_snapshots: dict[str, dict] | None = None
    if getattr(args, "baseline_ref", None):
        base_data = _load_baseline_ledger(args.ledger, args.baseline_ref)
        baseline_snapshots = {}
        base_snaps = base_data.get("_locked_snapshot") if isinstance(base_data.get("_locked_snapshot"), dict) else {}
        for base_issue in base_data["issues"]:
            bid = base_issue.get("id")
            if not bid:
                continue
            baseline_snapshots[bid] = (
                dict(base_snaps[bid])
                if isinstance(base_snaps.get(bid), dict)
                else {f: base_issue.get(f) for f in LOCKED_FIELDS}
            )

    has_any_seal = bool(snapshots) or any(bool(i.get("locked_digest")) for i in data["issues"])

    for issue in data["issues"]:
        iid = issue.get("id") or "<无 id>"
        if iid in seen:
            problems.append(f"{iid}: id 重复")
        seen.add(iid)
        if issue.get("id") and not _ISSUE_ID_RE.match(str(issue["id"])):
            problems.append(f"{iid}: id 格式建议为 AH-YYYYMMDD-NN（兼容历史 AH-MMDD-NN）")
        for field in REQUIRED_FIELDS:
            if field not in issue:
                problems.append(f"{iid}: 缺字段 {field}")
        if issue.get("severity") not in SEVERITIES:
            problems.append(f"{iid}: severity 非法（应为 {SEVERITIES}）")
        status = issue.get("status")
        if status not in STATUSES:
            problems.append(f"{iid}: status 非法（应为 {STATUSES}）")

        evidence = issue.get("evidence")
        verification = None
        if evidence is not None and not isinstance(evidence, dict):
            problems.append(f"{iid}: evidence 必须为对象（当前是 {type(evidence).__name__}）")
        elif isinstance(evidence, dict):
            verification = evidence.get("verification")
            if verification is not None and verification not in VERIFICATIONS:
                problems.append(f"{iid}: evidence.verification 非法（应为 {VERIFICATIONS}）")

        if status == "verified":
            if verification not in ("mutation-tested", "reproduced"):
                problems.append(f"{iid}: 标了 verified 但证据只有 {verification!r}，建议 mutation-tested")
            elif getattr(args, "strict_verified", False) and verification != "mutation-tested":
                problems.append(f"{iid}: strict-verified 要求 verification='mutation-tested'（当前 {verification!r}）")
            if not isinstance(evidence, dict) or not str(evidence.get("cmd") or "").strip() or not str(evidence.get("result") or "").strip():
                problems.append(f"{iid}: 标了 verified 必须填写非空的 evidence.cmd 与 evidence.result")
        elif status == "fixed":
            if not str(issue.get("commit") or "").strip() and not str(issue.get("fix_note") or "").strip():
                problems.append(f"{iid}: 标了 fixed 必须填写 commit 或 fix_note")
        elif status in ("wontfix", "needs-human"):
            if not str(issue.get("fix_note") or "").strip():
                problems.append(f"{iid}: 标了 {status} 必须在 fix_note 说明原因")

        digest = issue.get("locked_digest")
        snapshot = snapshots.get(iid)
        if digest or snapshot is not None:
            if digest and not isinstance(snapshot, dict):
                problems.append(
                    f"{iid}: 有 locked_digest 但缺少封存快照（_locked_snapshot），无法校验越权 —— 请 Review 方重新 seal"
                )
            elif snapshot is not None and not digest:
                problems.append(
                    f"{iid}: 存在 _locked_snapshot 快照但缺少 locked_digest（疑似被删掉或置空以逃避校验）"
                )
            else:
                # 以「封存时的快照」为准：既抓改字段，也抓「改字段后顺手把 locked_digest 也改掉」
                sealed_digest = digest_of_values(snapshot)
                current_digest = locked_digest(issue)
                if current_digest != sealed_digest:
                    changed = [f for f in LOCKED_FIELDS if _values_differ(snapshot.get(f), issue.get(f))]
                    problems.append(
                        f"{iid}: 描述字段被改（与封存快照不符）——修复方只应改 status/commit/fix_note"
                        + (f"；被改字段：{changed}" if changed else "")
                    )
                elif digest != sealed_digest:
                    problems.append(
                        f"{iid}: locked_digest 与封存快照不符（疑似被手工改过）——locked_digest 只由 Review 方 seal 生成"
                    )
        elif has_any_seal:
            problems.append(f"{iid}: 台账已启用 seal，但本条缺少 locked_digest 与 _locked_snapshot（请 Review 方先 seal）")

        if baseline_snapshots is not None and iid in baseline_snapshots:
            base_snap = baseline_snapshots[iid]
            base_digest = digest_of_values(base_snap)
            if locked_digest(issue) != base_digest:
                changed = [f for f in LOCKED_FIELDS if _values_differ(base_snap.get(f), issue.get(f))]
                problems.append(
                    f"{iid}: 描述字段相对基线提交 {args.baseline_ref} 被篡改（被改字段：{changed}）"
                )
            elif isinstance(snapshot, dict) and digest_of_values(snapshot) != base_digest:
                problems.append(f"{iid}: _locked_snapshot 相对基线提交 {args.baseline_ref} 被修改")

    if isinstance(snapshots, dict):
        deleted_from_snap = sorted(set(snapshots.keys()) - seen)
        for missing_id in deleted_from_snap:
            problems.append(f"{missing_id}: 存在于 _locked_snapshot 中但从 issues 列表被删除")

    if baseline_snapshots is not None:
        deleted_from_base = sorted(set(baseline_snapshots.keys()) - seen)
        for missing_id in deleted_from_base:
            problems.append(f"{missing_id}: 存在于基线提交 {args.baseline_ref} 但从当前 issues 列表被删除")

    if problems:
        print("发现 %d 个问题：" % len(problems))
        for item in problems:
            print("  -", item)
        return 1
    print(f"台账校验通过（{len(data['issues'])} 条）")
    return 0


def cmd_stats(args, data: dict) -> int:
    issues = data["issues"]
    print(f"台账：{args.ledger}")
    print(f"总条数：{len(issues)}")
    print("按状态：")
    for status in STATUSES:
        count = sum(1 for i in issues if i.get("status") == status)
        if count:
            print(f"  {status:14s} {count}")
    print("按严重度：")
    for severity in SEVERITIES:
        count = sum(1 for i in issues if i.get("severity") == severity)
        if count:
            print(f"  {severity:14s} {count}")
    print("按证据强度：")
    for level in VERIFICATIONS:
        count = sum(1 for i in issues if (i.get("evidence") or {}).get("verification") == level)
        if count:
            print(f"  {level:14s} {count}")
    return 0


def cmd_new(args, data: dict) -> int:
    template = {
        "id": args.issue_id,
        "title": "",
        "severity": "medium",
        "status": "open",
        "file": "",
        "line": 0,
        "trigger": "",
        "impact": "",
        "fix_hint": "",
        "evidence": {"verification": "static-only", "cmd": "", "result": ""},
        "found_by": "",
        "commit": "",
        "fix_note": "",
    }
    print(json.dumps(template, ensure_ascii=False, indent=2))
    print("\n（只打印模板，不写盘。确认后手动加进台账 issues 数组。）")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Review 台账工具")
    parser.add_argument("command", choices=["list", "todo", "seal", "check", "stats", "new"])
    parser.add_argument("--ledger", default=None, help="台账路径（默认取 reviews/ 下最新一个）")
    parser.add_argument("--status", default=None, help="list 过滤：status")
    parser.add_argument("--severity", default=None, help="list 过滤：severity")
    parser.add_argument("--only-closed", action="store_true", help="seal 只锁非 open 的 issue")
    parser.add_argument("--reseal", action="store_true", help="seal 重新锁定（会覆盖旧快照）")
    parser.add_argument("--baseline-ref", default=None, help="check 时以指定 git 提交中的台账作为外部只读基线")
    parser.add_argument("--strict-verified", action="store_true", help="check 要求 verified 必须为 mutation-tested")
    parser.add_argument("issue_id", nargs="?", default="AH-YYYYMMDD-01", help="new 的 issue id")
    args = parser.parse_args()

    if args.command == "new":
        args.ledger = find_ledger(args.ledger)
        data = load(args.ledger)
        return cmd_new(args, data)

    args.ledger = find_ledger(args.ledger)
    data = load(args.ledger)
    return {
        "list": cmd_list,
        "todo": cmd_todo,
        "seal": cmd_seal,
        "check": cmd_check,
        "stats": cmd_stats,
    }[args.command](args, data)


if __name__ == "__main__":
    sys.exit(main())
