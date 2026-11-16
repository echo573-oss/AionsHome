import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import review_ledger  # noqa: E402


def _make_issue(iid: str = "AH-20261116-01", **overrides) -> dict:
    item = {
        "id": iid,
        "title": "测试条目",
        "severity": "medium",
        "status": "open",
        "file": "aion-chat/routes/chat.py",
        "line": "10",
        "trigger": "触发场景",
        "impact": "影响描述",
        "fix_hint": "建议修法",
        "evidence": {"verification": "reproduced", "cmd": "pytest -q", "result": "ok"},
        "found_by": "reviewer",
        "commit": "",
        "fix_note": "",
    }
    item.update(overrides)
    return item


class ReviewLedgerSecurityTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ledger_path = Path(self._tmp.name) / "sample.issues.json"

    def tearDown(self):
        self._tmp.cleanup()

    def _run_check(self, data: dict, **extra_args) -> int:
        self.ledger_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        args = SimpleNamespace(
            ledger=self.ledger_path,
            only_closed=False,
            reseal=False,
            baseline_ref=extra_args.get("baseline_ref"),
            strict_verified=extra_args.get("strict_verified", False),
        )
        return review_ledger.cmd_check(args, data)

    def _seal(self, data: dict, *, reseal: bool = False) -> dict:
        args = SimpleNamespace(ledger=self.ledger_path, only_closed=False, reseal=reseal)
        review_ledger.cmd_seal(args, data)
        return json.loads(self.ledger_path.read_text(encoding="utf-8"))

    def test_seal_and_valid_check_passes(self):
        data = {"issues": [_make_issue()]}
        sealed = self._seal(data)
        self.assertEqual(0, self._run_check(sealed))

    def test_deleting_locked_digest_cannot_bypass_snapshot_check(self):
        sealed = self._seal({"issues": [_make_issue()]})
        sealed["issues"][0]["severity"] = "low"
        del sealed["issues"][0]["locked_digest"]
        self.assertEqual(1, self._run_check(sealed))

    def test_deleting_issue_from_sealed_ledger_is_caught(self):
        sealed = self._seal({"issues": [_make_issue("AH-20261116-01"), _make_issue("AH-20261116-02")]})
        sealed["issues"] = [sealed["issues"][0]]
        self.assertEqual(1, self._run_check(sealed))

    def test_unsealed_issue_in_sealed_ledger_is_rejected(self):
        sealed = self._seal({"issues": [_make_issue("AH-20261116-01")]})
        sealed["issues"].append(_make_issue("AH-20261116-02"))
        self.assertEqual(1, self._run_check(sealed))

    def test_zero_vs_false_type_tampering_is_detected(self):
        sealed = self._seal({"issues": [_make_issue(line=0)]})
        sealed["issues"][0]["line"] = False
        self.assertEqual(1, self._run_check(sealed))

    def test_verified_and_fixed_require_evidence_and_notes_without_crashing_on_bad_type(self):
        sealed = self._seal({"issues": [_make_issue(status="verified", evidence={"verification": "reproduced", "cmd": "", "result": ""})]})
        self.assertEqual(1, self._run_check(sealed))

        bad_type = self._seal({"issues": [_make_issue(status="open")]})
        bad_type["issues"][0]["evidence"] = "not-a-dict"
        self.assertEqual(1, self._run_check(bad_type))

        fixed_empty = self._seal({"issues": [_make_issue(status="fixed", commit="", fix_note="")]})
        self.assertEqual(1, self._run_check(fixed_empty))

    def test_baseline_ref_catches_synchronized_snapshot_and_reseal_tampering(self):
        original = self._seal({"issues": [_make_issue("AH-20261116-01")]})
        tampered = json.loads(json.dumps(original))
        tampered["issues"][0]["severity"] = "low"
        tampered["_locked_snapshot"]["AH-20261116-01"]["severity"] = "low"
        tampered["issues"][0]["locked_digest"] = review_ledger.locked_digest(tampered["issues"][0])
        # 以外部只读基线为真值时，同文件伪造快照+reseal 仍被拦截
        with patch.object(review_ledger, "_load_baseline_ledger", return_value=original):
            self.assertEqual(1, self._run_check(tampered, baseline_ref="85b14f1"))


if __name__ == "__main__":
    unittest.main()
