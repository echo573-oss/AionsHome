"""persona_evolution 的纯函数与时间窗口边界。

这个模块此前没有任何测试，而它决定"什么时候复盘、复盘什么"：
指纹算错会导致重复跑或漏跑，窗口边界算错会把昨天的内容算进今天。
"""
import unittest
from datetime import datetime, timedelta

from persona_evolution import (
    ACTOR_CONNOR,
    ACTOR_MAIN_AI,
    BEIJING_TZ,
    _evolution_input_fingerprint,
    _feedback_fingerprint,
    _json_list,
    _require_actor,
    _safe_short,
    _context_key,
    current_test_window,
    date_window,
    previous_closed_window,
)


def _feedback(source="private", message_id="m1", rating="good", reason="还行", updated=100.0):
    return {
        "source": source,
        "message_id": message_id,
        "rating": rating,
        "reason": reason,
        "feedback_updated_at": updated,
    }


class RequireActorTests(unittest.TestCase):
    def test_empty_falls_back_to_main_ai(self):
        self.assertEqual(_require_actor(""), ACTOR_MAIN_AI)
        self.assertEqual(_require_actor(None), ACTOR_MAIN_AI)
        self.assertEqual(_require_actor("   "), ACTOR_MAIN_AI)

    def test_known_actor_passes_through(self):
        self.assertEqual(_require_actor(ACTOR_MAIN_AI), ACTOR_MAIN_AI)
        self.assertEqual(_require_actor(ACTOR_CONNOR), ACTOR_CONNOR)

    def test_unknown_actor_is_rejected(self):
        with self.assertRaises(ValueError):
            _require_actor("someone_else")


class FeedbackFingerprintTests(unittest.TestCase):
    def test_empty_returns_empty_string(self):
        self.assertEqual(_feedback_fingerprint([]), "")

    def test_order_does_not_matter(self):
        a = _feedback(message_id="m1")
        b = _feedback(message_id="m2")
        self.assertEqual(_feedback_fingerprint([a, b]), _feedback_fingerprint([b, a]))

    def test_rating_change_changes_fingerprint(self):
        a = _feedback(rating="good")
        b = _feedback(rating="bad")
        self.assertNotEqual(_feedback_fingerprint([a]), _feedback_fingerprint([b]))

    def test_reason_change_changes_fingerprint(self):
        a = _feedback(reason="理由一")
        b = _feedback(reason="理由二")
        self.assertNotEqual(_feedback_fingerprint([a]), _feedback_fingerprint([b]))

    def test_feedback_updated_at_change_changes_fingerprint(self):
        """反馈被再次编辑后必须重跑，不能被当成同一份。"""
        a = _feedback(updated=100.0)
        b = _feedback(updated=200.0)
        self.assertNotEqual(_feedback_fingerprint([a]), _feedback_fingerprint([b]))

    def test_identical_input_is_stable(self):
        self.assertEqual(_feedback_fingerprint([_feedback()]), _feedback_fingerprint([_feedback()]))


class EvolutionInputFingerprintTests(unittest.TestCase):
    def test_empty_feedback_returns_empty_string(self):
        self.assertEqual(_evolution_input_fingerprint([], []), "")

    def test_daily_memory_change_changes_fingerprint(self):
        feedback = [_feedback()]
        base = _evolution_input_fingerprint(feedback, [])
        changed = _evolution_input_fingerprint(feedback, [{"id": "d1", "summary": "新的日记摘要"}])
        self.assertNotEqual(base, changed)

    def test_same_input_is_stable(self):
        feedback = [_feedback()]
        summaries = [{"id": "d1", "summary": "摘要", "source_start_ts": 1, "source_end_ts": 2}]
        self.assertEqual(
            _evolution_input_fingerprint(feedback, summaries),
            _evolution_input_fingerprint(feedback, summaries),
        )


class SafeShortTests(unittest.TestCase):
    def test_short_text_untouched(self):
        self.assertEqual(_safe_short("短文本"), "短文本")

    def test_long_text_is_truncated_with_marker(self):
        result = _safe_short("x" * 1000, limit=10)
        self.assertEqual(result, "x" * 10 + "...")

    def test_empty_and_none_are_safe(self):
        self.assertEqual(_safe_short(""), "")
        self.assertEqual(_safe_short(None), "")


class JsonListTests(unittest.TestCase):
    def test_list_passes_through(self):
        self.assertEqual(_json_list([1, 2]), [1, 2])

    def test_json_string_is_parsed(self):
        self.assertEqual(_json_list('["a", "b"]'), ["a", "b"])

    def test_invalid_json_returns_empty(self):
        self.assertEqual(_json_list("{不是 json"), [])

    def test_non_list_json_returns_empty(self):
        self.assertEqual(_json_list('{"a": 1}'), [])

    def test_falsy_returns_empty(self):
        self.assertEqual(_json_list(None), [])
        self.assertEqual(_json_list(""), [])


class ContextKeyTests(unittest.TestCase):
    def test_key_joins_source_and_message_id(self):
        self.assertEqual(_context_key("private", "m-1"), "private:m-1")


class WindowTests(unittest.TestCase):
    def test_current_window_starts_at_five_am(self):
        start_ts, end_ts, label = current_test_window()
        start = datetime.fromtimestamp(start_ts, BEIJING_TZ)
        end = datetime.fromtimestamp(end_ts, BEIJING_TZ)
        self.assertEqual((start.hour, start.minute), (5, 0))
        self.assertLessEqual(start_ts, end_ts)
        self.assertIn("~", label)

    def test_previous_closed_window_is_a_full_day(self):
        start_ts, end_ts, _ = previous_closed_window()
        span = datetime.fromtimestamp(end_ts, BEIJING_TZ) - datetime.fromtimestamp(start_ts, BEIJING_TZ)
        self.assertEqual(span, timedelta(days=1))

    def test_previous_window_ends_before_now(self):
        _, end_ts, _ = previous_closed_window()
        self.assertLess(end_ts, datetime.now(BEIJING_TZ).timestamp())

    def test_date_window_starts_at_five_am(self):
        start_ts, _, _ = date_window("2026-11-20")
        start = datetime.fromtimestamp(start_ts, BEIJING_TZ)
        self.assertEqual((start.year, start.month, start.day), (2026, 11, 20))
        self.assertEqual((start.hour, start.minute), (5, 0))

    def test_date_window_rejects_bad_format(self):
        with self.assertRaises(ValueError):
            date_window("2026/11/20")
        with self.assertRaises(ValueError):
            date_window("不是日期")

    def test_date_window_rejects_future_date(self):
        future = (datetime.now(BEIJING_TZ) + timedelta(days=3)).strftime("%Y-%m-%d")
        with self.assertRaises(ValueError):
            date_window(future)


if __name__ == "__main__":
    unittest.main()
