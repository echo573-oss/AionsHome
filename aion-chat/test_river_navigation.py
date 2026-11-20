import json
import tempfile
import unittest
from pathlib import Path

from river_navigation import extract_navigation, load_navigation, write_navigation


class RiverNavigationTests(unittest.TestCase):
    def test_book_uses_explicit_volume_order_and_does_not_copy_manuscript(self):
        data = extract_navigation(
            "# 第一卷｜启程\n### 窗口\n## RAW-0003-RIVER-0002｜灯\n私密正文\n"
            "## 14-RIVER-0001｜门\n# 第二卷｜归来\n## 14-RIVER-0002｜雨",
            "## 天气\n- [[14-河#14-RIVER-0002｜雨]]\n"
            "## 回望\n- [[14-河#14-RIVER-0002｜雨]]",
        )
        self.assertEqual([["RAW-0003-RIVER-0002", "14-RIVER-0001"], ["14-RIVER-0002"]],
                         [volume["keys"] for volume in data["volumes"]])
        self.assertEqual([{"key": "14-RIVER-0002", "title": "雨"}], data["themes"][1]["entries"])
        self.assertNotIn("私密正文", json.dumps(data, ensure_ascii=False))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "river_navigation.json"
            self.assertEqual({"volumes": [], "themes": []}, load_navigation(path))
            write_navigation(path, data)
            self.assertEqual(data, load_navigation(path))

    def test_bad_echo_reference_is_not_silently_dropped(self):
        with self.assertRaises(ValueError):
            extract_navigation("# 第一卷｜启程\n## 1-RIVER-0002｜灯", "## 天气\n- [[没有编号的标题]]")
