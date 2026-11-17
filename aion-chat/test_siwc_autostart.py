"""SIWC sidecar 改成按需启动，功能保留。"""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

import config

ROOT = Path(__file__).parent
SCRIPT = ROOT / "restart-home-qq.ps1"


class SiwcAutostartTests(unittest.TestCase):
    def test_switch_defaults_to_on(self):
        with patch.object(config, "SETTINGS", {}):
            self.assertTrue(config.siwc_autostart_enabled())

    def test_switch_reads_the_setting(self):
        with patch.object(config, "SETTINGS", {"siwc_autostart": False}):
            self.assertFalse(config.siwc_autostart_enabled())
        with patch.object(config, "SETTINGS", {"siwc_autostart": True}):
            self.assertTrue(config.siwc_autostart_enabled())

    def test_restart_script_gates_the_sidecar_on_the_switch(self):
        script = SCRIPT.read_text(encoding="utf-8")

        self.assertIn("Get-SiwcAutostart", script)
        self.assertIn("siwc_autostart", script)
        self.assertIn("if ($script:SiwcAutostart)", script)

    def test_sidecar_launcher_is_kept_for_manual_use(self):
        launcher = ROOT.parent / "scripts" / "start-siwc-sidecar.ps1"

        self.assertTrue(launcher.is_file())

    def test_settings_file_has_the_switch_disabled(self):
        settings_path = ROOT / "data" / "settings.json"
        if not settings_path.exists():
            self.skipTest("settings.json 不存在")

        data = json.loads(settings_path.read_text(encoding="utf-8"))
        self.assertIn("siwc_autostart", data)
        self.assertFalse(data["siwc_autostart"])


if __name__ == "__main__":
    unittest.main()
