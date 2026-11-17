"""QQ 群聊改为按需启动：不再随小家自动拉起。"""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

import config

ROOT = Path(__file__).parent


class QqSocialAutostartSwitchTests(unittest.TestCase):
    def test_switch_defaults_to_on(self):
        with patch.object(config, "SETTINGS", {}):
            self.assertTrue(config.qq_social_autostart_enabled())

    def test_switch_reads_the_setting(self):
        with patch.object(config, "SETTINGS", {"qq_social_autostart": False}):
            self.assertFalse(config.qq_social_autostart_enabled())
        with patch.object(config, "SETTINGS", {"qq_social_autostart": True}):
            self.assertTrue(config.qq_social_autostart_enabled())

    def test_main_skips_the_qq_supervisor_when_the_switch_is_off(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")

        self.assertIn("qq_social_autostart_enabled()", source)
        self.assertIn("supervise_qq_social()", source)

    def test_manual_qq_connect_still_starts_the_worker(self):
        source = (ROOT / "routes" / "qq_social.py").read_text(encoding="utf-8")

        self.assertIn("ensure_started", source)
        self.assertIn("reset_retries", source)

    def test_restart_script_no_longer_touches_qq(self):
        script = (ROOT / "restart-home-qq.ps1").read_text(encoding="utf-8")

        self.assertNotIn("/api/qq-social/status", script)
        self.assertNotIn("18788", script)
        self.assertNotIn("8788", script)

    def test_restart_banner_does_not_mention_qq(self):
        bat = (ROOT / "重启小家与QQ.bat").read_text(encoding="utf-8")

        self.assertNotIn("重启小家和 QQ", bat)
        self.assertIn("正在重启小家", bat)

    def test_settings_file_has_the_switch_disabled(self):
        settings_path = ROOT / "data" / "settings.json"
        if not settings_path.exists():
            self.skipTest("settings.json 不存在")

        data = json.loads(settings_path.read_text(encoding="utf-8"))
        self.assertIn("qq_social_autostart", data)
        self.assertFalse(data["qq_social_autostart"])


if __name__ == "__main__":
    unittest.main()
