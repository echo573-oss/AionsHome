import sys
import unittest
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import memory
from memory import _format_raw_evidence_block, _memory_line_with_evidence


def local_ts(value: str) -> float:
    return datetime.strptime(value, "%Y-%m-%d %H:%M").timestamp()


class MemoryRecallTimeFormatTests(unittest.TestCase):
    def test_recalled_memory_includes_source_time_without_repeating_content_date(self):
        rendered = _memory_line_with_evidence(
            {
                "content": "2026-07-08，完成了值得保留的一件事。",
                "source_start_ts": local_ts("2026-07-08 05:00"),
                "source_end_ts": local_ts("2026-07-09 04:59"),
            }
        )

        self.assertEqual(
            rendered,
            "- 记忆（发生：2026-07-08 05:00 至 2026-07-09 04:59）：完成了值得保留的一件事。",
        )
        self.assertEqual(rendered.count("2026-07-08"), 1)

    def test_recalled_memory_uses_record_time_when_source_time_is_missing(self):
        rendered = _memory_line_with_evidence(
            {
                "content": "一条只有记录时间的旧记忆。",
                "created_at": local_ts("2026-06-03 12:30"),
            }
        )

        self.assertEqual(
            rendered,
            "- 记忆（记录：2026-06-03 12:30）：一条只有记录时间的旧记忆。",
        )

    def test_recalled_memory_without_any_time_keeps_plain_content(self):
        rendered = _memory_line_with_evidence({"content": "时间未知的旧记忆。"})

        self.assertEqual(rendered, "- 记忆：时间未知的旧记忆。")

    def test_shared_prompt_formatter_applies_time_labels_to_every_recalled_memory(self):
        self.assertTrue(
            hasattr(memory, "format_recalled_memories_for_prompt"),
            "召回入口需要一个统一的时间格式化函数",
        )

        rendered = memory.format_recalled_memories_for_prompt(
            [
                {
                    "content": "第一条记忆。",
                    "source_start_ts": local_ts("2026-05-01 09:00"),
                },
                {
                    "content": "第二条记忆。",
                    "created_at": local_ts("2026-05-02 10:30"),
                },
            ],
            limit=200,
        )

        self.assertEqual(
            rendered,
            "- 记忆（发生：2026-05-01 09:00）：第一条记忆。\n"
            "- 记忆（记录：2026-05-02 10:30）：第二条记忆。",
        )

    def test_source_evidence_block_does_not_repeat_content_date(self):
        rendered = _format_raw_evidence_block(
            {
                "content": "2026-04-12，去医院复查。",
                "source_start_ts": local_ts("2026-04-12 08:00"),
                "source_end_ts": local_ts("2026-04-12 09:00"),
            },
            [
                {
                    "created_at": local_ts("2026-04-12 08:15"),
                    "name": "用户",
                    "content": "今天去医院复查。",
                }
            ],
        )

        self.assertEqual(rendered.count("2026-04-12"), 1)
        self.assertTrue(rendered.startswith("- 记忆（发生：2026-04-12 08:00-09:00）：去医院复查。"))

    def test_recalled_memory_does_not_truncate_long_content_by_default(self):
        long_content = "知在很长的一段回忆里写道：" + "重要内容" * 100
        rendered = memory.format_recalled_memories_for_prompt([{"content": long_content}])
        self.assertIn(long_content, rendered)
        self.assertFalse(rendered.endswith("..."))

    def test_recalled_memory_with_explicit_limit_truncates_cleanly(self):
        long_content = "一二三四五六七八九十" * 30
        rendered = memory.format_recalled_memories_for_prompt([{"content": long_content}], limit=50)
        self.assertTrue(rendered.endswith("..."))
        self.assertLessEqual(len(rendered), 70)

    def test_thought_cards_render_identity_and_edit_time_points(self):
        created_ts = local_ts("2026-11-18 22:45")
        edit_1 = local_ts("2026-11-19 22:24")
        edit_2 = local_ts("2026-11-20 08:10")
        rendered = memory.format_recalled_memories_for_prompt(
            [
                {
                    "memory_kind": "lumi_thought",
                    "content": "记忆系统改造的核心是主体性。",
                    "created_at": created_ts,
                    "source_start_ts": created_ts,
                    "source_end_ts": created_ts,
                    "thought_edit_times": [],
                },
                {
                    "type": "lan_thought",
                    "content": "岚的想法：把长期想法和日常总结区分开。",
                    "created_at": created_ts,
                    "source_start_ts": created_ts,
                    "source_end_ts": edit_2,
                    "thought_edit_times": [edit_1, edit_2],
                },
                {
                    "memory_kind": "lumi_thought",
                    "content": "旧数据只有起止字段，也应退化成建于加改于。",
                    "created_at": created_ts,
                    "source_start_ts": created_ts,
                    "source_end_ts": edit_1,
                },
            ]
        )
        lines = rendered.splitlines()
        self.assertEqual(lines[0], "- 来自Lumi的长期想法（建于 2026-11-18 22:45）：记忆系统改造的核心是主体性。")
        self.assertEqual(lines[1], "- 来自岚的长期想法（建于 2026-11-18 22:45，改于 2026-11-19 22:24、2026-11-20 08:10）：把长期想法和日常总结区分开。")
        self.assertEqual(lines[2], "- 来自Lumi的长期想法（建于 2026-11-18 22:45，改于 2026-11-19 22:24）：旧数据只有起止字段，也应退化成建于加改于。")

        many_edits = [local_ts(f"2026-11-19 10:0{i}") for i in range(1, 7)]
        many_rendered = memory.format_recalled_memories_for_prompt([
            {
                "memory_kind": "lumi_thought",
                "content": "改了很多次。",
                "created_at": created_ts,
                "source_start_ts": created_ts,
                "source_end_ts": many_edits[-1],
                "thought_edit_times": many_edits,
            }
        ])
        self.assertIn("共改6次，近期改于 2026-11-19 10:03、2026-11-19 10:04、2026-11-19 10:05、2026-11-19 10:06", many_rendered)
        self.assertNotIn("至", many_rendered)

        # 同分钟多次修改也按真实次数计数，仅展示时按分钟去重
        same_min_edits = [
            local_ts("2026-11-19 10:01") + 5,
            local_ts("2026-11-19 10:01") + 20,
            local_ts("2026-11-19 10:01") + 40,
            local_ts("2026-11-19 10:02"),
            local_ts("2026-11-19 10:03"),
            local_ts("2026-11-19 10:04"),
        ]
        same_min_rendered = memory.format_recalled_memories_for_prompt([
            {
                "memory_kind": "lumi_thought",
                "content": "同一分钟连续改了三次。",
                "created_at": created_ts,
                "source_start_ts": created_ts,
                "source_end_ts": same_min_edits[-1],
                "thought_edit_times": same_min_edits,
            }
        ])
        self.assertIn("共改6次，近期改于 2026-11-19 10:01、2026-11-19 10:02、2026-11-19 10:03、2026-11-19 10:04", same_min_rendered)

        # 旧数据跨分钟但不足 60 秒不误判为修订，且 memory_time 与认定修订点一致
        sub60_start = local_ts("2026-11-18 22:45") + 50
        sub60_end = local_ts("2026-11-18 22:46") + 10
        sub60_mem = {
            "memory_kind": "lumi_thought",
            "content": "岚的想法：测试保留这段开头。",
            "created_at": sub60_start,
            "source_start_ts": sub60_start,
            "source_end_ts": sub60_end,
        }
        payload = memory._memory_time_payload(sub60_mem)
        self.assertEqual([], payload["thought_edit_times"])
        self.assertEqual(sub60_start, payload["memory_time"])
        lumi_rendered = memory.format_recalled_memories_for_prompt([sub60_mem])
        self.assertEqual(
            lumi_rendered,
            "- 来自Lumi的长期想法（建于 2026-11-18 22:45）：岚的想法：测试保留这段开头。",
        )


if __name__ == "__main__":
    unittest.main()
