"""digest 锚点的原子写与损坏回退。

锚点文件被写坏过一次：读取失败若当成「从未总结过」，整张 messages 表会重新
进入 digest 取数范围，造成大面积重复总结。所以这里锁定两条行为——
写入不留半截文件，读取损坏时回退到上一份备份值。
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config


def _temp_dir():
    # 跟随项目约定：测试临时目录优先走非系统盘，避免占满 C 盘
    return tempfile.TemporaryDirectory(dir=config._preferred_test_temp_dir())


class DigestAnchorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = _temp_dir()
        self.root = Path(self.tmp.name)
        self.anchor = self.root / "digest_anchor.json"
        self.backup = self.root / "digest_anchor.json.bak"
        patcher = patch.multiple(
            config,
            DIGEST_ANCHOR_PATH=self.anchor,
            DIGEST_ANCHOR_BACKUP_PATH=self.backup,
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_round_trip(self):
        config.save_digest_anchor(1234.5)
        self.assertEqual(config.load_digest_anchor(), 1234.5)

    def test_save_keeps_previous_value_as_backup(self):
        config.save_digest_anchor(100.0)
        config.save_digest_anchor(200.0)
        self.assertEqual(config.load_digest_anchor(), 200.0)
        backup = json.loads(self.backup.read_text(encoding="utf-8"))
        self.assertEqual(backup["last_digest_ts"], 100.0)

    def test_corrupted_primary_falls_back_to_backup(self):
        config.save_digest_anchor(100.0)
        config.save_digest_anchor(200.0)
        self.anchor.write_text("{ 这不是合法 JSON", encoding="utf-8")
        self.assertEqual(config.load_digest_anchor(), 100.0)

    def test_truncated_primary_falls_back_to_backup(self):
        config.save_digest_anchor(100.0)
        config.save_digest_anchor(200.0)
        self.anchor.write_text('{"last_digest_ts": 20', encoding="utf-8")
        self.assertEqual(config.load_digest_anchor(), 100.0)

    def test_no_backup_and_corrupted_primary_returns_zero(self):
        self.assertEqual(config.load_digest_anchor(), 0.0)
        self.anchor.write_text("{ 这不是合法 JSON", encoding="utf-8")
        self.assertEqual(config.load_digest_anchor(), 0.0)

    def test_save_leaves_no_temp_file_and_primary_is_parsable(self):
        config.save_digest_anchor(42.0)
        self.assertFalse((self.root / "digest_anchor.json.tmp").exists())
        self.assertTrue(self.anchor.exists())
        json.loads(self.anchor.read_text(encoding="utf-8"))

    def test_backup_write_also_leaves_no_temp_file(self):
        config.save_digest_anchor(1.0)
        config.save_digest_anchor(2.0)
        self.assertFalse((self.root / "digest_anchor.json.bak.tmp").exists())


if __name__ == "__main__":
    unittest.main()
