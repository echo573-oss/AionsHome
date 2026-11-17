"""电脑桌面在屏幕关闭时是否还要截。"""

import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import camera


class DesktopScreenOffTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.previous = camera.cam.cfg.get("capture_desktop_when_screen_off")

    def tearDown(self):
        if self.previous is None:
            camera.cam.cfg.pop("capture_desktop_when_screen_off", None)
        else:
            camera.cam.cfg["capture_desktop_when_screen_off"] = self.previous

    def test_screen_off_skips_the_desktop_by_default(self):
        camera.cam.cfg["capture_desktop_when_screen_off"] = False

        with patch("activity.pc_display_tracker.should_capture_screen", return_value=False):
            self.assertFalse(camera._should_capture_device_desktop())

    def test_screen_on_grabs_the_desktop(self):
        camera.cam.cfg["capture_desktop_when_screen_off"] = False

        with patch("activity.pc_display_tracker.should_capture_screen", return_value=True):
            self.assertTrue(camera._should_capture_device_desktop())

    def test_opt_in_keeps_grabbing_even_when_the_screen_is_off(self):
        camera.cam.cfg["capture_desktop_when_screen_off"] = True

        with patch("activity.pc_display_tracker.should_capture_screen", return_value=False):
            self.assertTrue(camera._should_capture_device_desktop())

    async def test_device_capture_skips_desktop_when_the_screen_is_off(self):
        camera.cam.cfg["capture_desktop_when_screen_off"] = False

        with patch.object(camera.manager, "broadcast", new=AsyncMock()), \
             patch.object(camera, "cam") as cam, \
             patch("activity.pc_display_tracker.should_capture_screen", return_value=False), \
             patch("phone_screen.wait_for_phone_screen_after", new=AsyncMock()):
            cam.cfg = {"active_source": "local", "include_pc_screen": False}
            cam.get_screen_only_jpeg.return_value = None

            await camera.acquire_prompt_monitor_context(
                "autonomy_wake",
                alert_content="岚自主醒来查看实时情况",
                camera_enabled=False,
            )

        kwargs = cam.get_screen_only_jpeg.call_args.kwargs
        self.assertFalse(kwargs["force_desktop"])
        self.assertFalse(kwargs["force_pc_screen"])

    async def test_device_capture_grabs_desktop_when_the_screen_is_on(self):
        camera.cam.cfg["capture_desktop_when_screen_off"] = False

        with patch.object(camera.manager, "broadcast", new=AsyncMock()), \
             patch.object(camera, "cam") as cam, \
             patch("activity.pc_display_tracker.should_capture_screen", return_value=True), \
             patch("phone_screen.wait_for_phone_screen_after", new=AsyncMock()):
            cam.cfg = {"active_source": "local", "include_pc_screen": False}
            cam.get_screen_only_jpeg.return_value = b"desktop"

            await camera.acquire_prompt_monitor_context(
                "autonomy_wake",
                alert_content="岚自主醒来查看实时情况",
                camera_enabled=False,
            )

        kwargs = cam.get_screen_only_jpeg.call_args.kwargs
        self.assertTrue(kwargs["force_desktop"])
        self.assertTrue(kwargs["force_pc_screen"])


class DesktopScreenOffUiTests(unittest.TestCase):
    def test_camera_page_offers_the_screen_off_switch(self):
        page = (Path(__file__).parent / "static" / "camera.html").read_text(
            encoding="utf-8"
        )

        self.assertIn('id="desktopWhenScreenOffToggle"', page)
        self.assertIn("capture_desktop_when_screen_off", page)
        self.assertIn("屏幕关闭时仍截桌面", page)


if __name__ == "__main__":
    unittest.main()
