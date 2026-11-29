"""自主醒来的「不拍摄像头、只看设备上下文」独立开关。"""

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import aiosqlite
import cv2
import numpy as np

import autonomy
import autonomy_state
import camera


class MonitorOptOutConfigTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = await aiosqlite.connect(":memory:")
        self.db.row_factory = aiosqlite.Row
        await autonomy_state.ensure_autonomy_tables(self.db)

    async def asyncTearDown(self):
        await self.db.close()

    async def test_monitor_enabled_defaults_to_true(self):
        for actor in autonomy_state.ACTOR_IDS:
            config = await autonomy_state.get_actor_config(actor, db=self.db)
            self.assertTrue(config["monitor_enabled"])

    async def test_monitor_enabled_persists_per_actor(self):
        await autonomy_state.update_actor_config(
            "connor", monitor_enabled=False, db=self.db
        )

        self.assertFalse(
            (await autonomy_state.get_actor_config("connor", db=self.db))["monitor_enabled"]
        )
        self.assertTrue(
            (await autonomy_state.get_actor_config("aion", db=self.db))["monitor_enabled"]
        )

    async def test_device_context_switch_defaults_on_and_persists(self):
        for actor in autonomy_state.ACTOR_IDS:
            config = await autonomy_state.get_actor_config(actor, db=self.db)
            self.assertTrue(config["device_context_enabled"])

        await autonomy_state.update_actor_config(
            "aion", device_context_enabled=False, db=self.db
        )

        self.assertFalse(
            (await autonomy_state.get_actor_config("aion", db=self.db))["device_context_enabled"]
        )
        self.assertTrue(
            (await autonomy_state.get_actor_config("connor", db=self.db))["device_context_enabled"]
        )

    async def test_other_updates_keep_the_monitor_switch(self):
        await autonomy_state.update_actor_config(
            "aion", monitor_enabled=False, db=self.db
        )
        await autonomy_state.update_actor_config("aion", enabled=True, db=self.db)

        self.assertFalse(
            (await autonomy_state.get_actor_config("aion", db=self.db))["monitor_enabled"]
        )


class MonitorOptOutWakeTests(unittest.IsolatedAsyncioTestCase):
    async def _run_wake(self, monitor_enabled: bool):
        manager = autonomy.IdleAutonomyManager()
        timer = {
            "actor": "aion",
            "enabled": True,
            "timer_started_at": 1_000,
            "next_wake_at": 1_300,
            "monitor_enabled": monitor_enabled,
        }
        calls: list[bool] = []

        async def capture(_actor, *, camera_enabled=True, device_context_enabled=True):
            calls.append(camera_enabled)
            return camera.MonitorPromptContext(
                image_result=camera.MonitorImageResult(
                    status="ready",
                    source="device",
                    jpeg=b"desktop",
                    device_only=not camera_enabled,
                ),
            )

        with patch.object(autonomy.time, "time", return_value=1_600), \
             patch.object(autonomy, "get_actor_config", new=AsyncMock(return_value=timer)), \
             patch.object(autonomy, "_latest_user_message_ts", new=AsyncMock(return_value=1_000)), \
             patch.object(autonomy, "refresh_actor_wake_for_user", new=AsyncMock(return_value=False)), \
             patch.object(autonomy, "claim_due_wake", new=AsyncMock(return_value=timer)), \
             patch.object(autonomy, "_capture_autonomy_monitor_context", new=capture), \
             patch.object(autonomy, "_save_autonomy_monitor_card", new=AsyncMock()), \
             patch.object(autonomy, "_run_actor_once", new=AsyncMock(return_value={"ok": True})), \
             patch.object(autonomy, "schedule_actor_wake", new=AsyncMock()):
            result = await manager.run_actor_once("aion", manual=False)

        self.assertTrue(result["ok"])
        return calls

    async def test_wake_without_the_switch_still_grabs_the_camera(self):
        calls = await self._run_wake(monitor_enabled=True)
        self.assertEqual([True], calls)

    async def test_wake_with_the_switch_off_never_grabs_the_camera(self):
        calls = await self._run_wake(monitor_enabled=False)
        self.assertEqual([False], calls)


class MonitorOptOutPromptTests(unittest.IsolatedAsyncioTestCase):
    async def _ask(self, image_result):
        model_calls = []

        async def call_actor(_actor, messages):
            model_calls.append(messages)
            return '{"action":"rest"}'

        monitor_context = camera.MonitorPromptContext(
            image_result=image_result,
            prompt_attachment="/screenshots/autonomy-device.jpg",
        )
        token = autonomy._AUTONOMY_WAKE_MONITOR_CONTEXT.set(monitor_context)
        try:
            with patch.object(autonomy, "_actor_context", new=AsyncMock(return_value=[])), \
                 patch.object(autonomy, "_call_actor", new=call_actor):
                await autonomy._ask_actor_json("aion", "选择本次行动")
        finally:
            autonomy._AUTONOMY_WAKE_MONITOR_CONTEXT.reset(token)

        return model_calls[0]

    async def test_device_only_wake_tells_the_model_no_camera_frame(self):
        messages = await self._ask(
            camera.MonitorImageResult(
                status="ready",
                source="device",
                jpeg=b"desktop",
                device_only=True,
            )
        )

        prompt = "\n".join(str(m.get("content") or "") for m in messages)
        self.assertIn("本次自主醒来实时环境", prompt)
        self.assertIn("不拍摄摄像头画面", prompt)
        self.assertNotIn("CAMERA VIEW", prompt)

    async def test_no_frame_wake_tells_the_model_there_is_no_picture(self):
        messages = await self._ask(
            camera.MonitorImageResult(
                status="unavailable",
                source="none",
                device_only=True,
                no_image_context="[本次没有任何画面] 本次自主醒来没有取得任何画面。",
            )
        )

        prompt = "\n".join(str(m.get("content") or "") for m in messages)
        self.assertIn("没有取得任何画面", prompt)
        self.assertNotIn("CAMERA VIEW", prompt)
        self.assertNotIn("不拍摄摄像头画面", prompt)

    async def test_camera_wake_still_explains_the_camera_layout(self):
        messages = await self._ask(
            camera.MonitorImageResult(
                status="ready",
                source="camera",
                jpeg=b"combined",
                camera_jpeg=b"camera",
            )
        )

        prompt = "\n".join(str(m.get("content") or "") for m in messages)
        self.assertIn("CAMERA VIEW", prompt)
        self.assertNotIn("不拍摄摄像头画面", prompt)


class MonitorOptOutCardTests(unittest.IsolatedAsyncioTestCase):
    async def test_camera_only_without_a_frame_does_not_insert_a_monitor_card(self):
        context = camera.MonitorPromptContext(
            image_result=camera.MonitorImageResult(status="unavailable", source="camera"),
            device_context_enabled=False,
        )
        with patch.object(autonomy, "get_db") as db:
            self.assertIsNone(await autonomy._save_autonomy_monitor_card("aion", context))
        db.assert_not_called()

    async def test_no_monitor_card_without_a_camera_frame(self):
        context = camera.MonitorPromptContext(
            image_result=camera.MonitorImageResult(
                status="ready",
                source="device",
                jpeg=b"desktop",
                device_only=True,
            ),
        )

        result = await autonomy._save_autonomy_monitor_card("aion", context)

        self.assertIsNone(result)


class MonitorOptOutCaptureTests(unittest.IsolatedAsyncioTestCase):
    async def test_camera_only_does_not_request_read_or_fall_back_to_device_screens(self):
        frame = np.full((24, 40, 3), 60, dtype=np.uint8)
        ok, encoded = cv2.imencode(".jpg", frame)
        self.assertTrue(ok)
        jpeg = encoded.tobytes()
        for source, available in (("local", True), ("local", False), ("phone", True), ("phone", False)):
            with self.subTest(source=source, available=available):
                cam = camera.CameraMonitor()
                cam.cfg = {"active_source": source, "include_pc_screen": True}
                if available:
                    cam._latest_frame = frame
                phone_result = SimpleNamespace(
                    status="ready" if available else "timeout", request_id="fixture", error="",
                    path=Mock(is_file=Mock(return_value=True), read_bytes=Mock(return_value=jpeg)),
                )
                with patch.object(camera, "cam", cam), \
                     patch.object(cam, "_combine_with_screen") as combine, \
                     patch.object(cam, "get_screen_only_jpeg") as screen_only, \
                     patch.object(camera.phone_camera, "request_capture", new=AsyncMock(return_value=phone_result)) as phone, \
                     patch("phone_screen.wait_for_phone_screen_after", new=AsyncMock()) as wait, \
                     patch.object(camera.manager, "broadcast", new=AsyncMock()) as broadcast, \
                     patch.object(camera, "save_monitor_screenshot") as save, \
                     patch.object(camera, "save_monitor_camera_snapshot"):
                    context = await camera.acquire_prompt_monitor_context(
                        "autonomy_wake", alert_content="仅摄像头", device_context_enabled=False,
                    )
                self.assertFalse(context.device_context_enabled)
                self.assertIs(broadcast.await_args.args[0]["data"]["device_context_enabled"], False)
                combine.assert_not_called()
                screen_only.assert_not_called()
                wait.assert_not_awaited()
                self.assertEqual(bool(context.prompt_attachment), available)
                if available:
                    self.assertEqual(context.image_result.jpeg, jpeg)
                    self.assertEqual(context.image_result.camera_jpeg, jpeg)
                    self.assertEqual(save.call_args.args[0], jpeg)
                else:
                    save.assert_not_called()
                if source == "phone":
                    self.assertIs(phone.await_args.kwargs["device_context_enabled"], False)
                else:
                    phone.assert_not_awaited()

    async def test_no_capture_at_all_when_device_context_is_off(self):
        with patch.object(camera.manager, "broadcast", new=AsyncMock()) as broadcast, \
             patch.object(camera, "cam") as cam, \
             patch("phone_screen.wait_for_phone_screen_after", new=AsyncMock()) as wait:
            cam.cfg = {"active_source": "local", "include_pc_screen": False}

            context = await camera.acquire_prompt_monitor_context(
                "autonomy_wake",
                alert_content="岚自主醒来查看实时情况",
                camera_enabled=False,
                device_context_enabled=False,
            )

        self.assertEqual("none", context.image_result.source)
        self.assertEqual("unavailable", context.image_result.status)
        self.assertEqual("", context.prompt_attachment)
        self.assertIsNone(context.snapshot_attachment)
        cam.get_screen_only_jpeg.assert_not_called()
        wait.assert_not_awaited()
        broadcast.assert_not_awaited()

    async def test_device_only_capture_never_reads_a_camera_frame(self):
        with patch.object(camera.manager, "broadcast", new=AsyncMock()) as broadcast, \
             patch.object(camera, "cam") as cam, \
             patch("phone_screen.wait_for_phone_screen_after", new=AsyncMock()):
            cam.cfg = {"active_source": "local", "include_pc_screen": False}
            cam.get_screen_only_jpeg.return_value = b"desktop"
            cam.get_capture_jpegs.side_effect = AssertionError("不应读取摄像头画面")

            context = await camera.acquire_prompt_monitor_context(
                "autonomy_wake",
                alert_content="岚自主醒来查看实时情况",
                camera_enabled=False,
            )

        self.assertTrue(context.image_result.device_only)
        self.assertEqual("device", context.image_result.source)
        self.assertEqual("ready", context.image_result.status)
        cam.get_capture_jpegs.assert_not_called()
        # 不看监控就不该再弹监控提醒（桌面提示音 / 手机通知）
        broadcast.assert_not_awaited()

    async def test_normal_capture_still_read_the_camera_and_alerts(self):
        with patch.object(camera.manager, "broadcast", new=AsyncMock()) as broadcast, \
             patch.object(camera, "cam") as cam, \
             patch("phone_screen.wait_for_phone_screen_after", new=AsyncMock()):
            cam.cfg = {"active_source": "local", "include_pc_screen": False}
            cam.get_capture_jpegs.return_value = (b"combined", b"camera")

            context = await camera.acquire_prompt_monitor_context(
                "autonomy_wake",
                alert_content="岚自主醒来查看实时情况",
            )

        self.assertFalse(context.image_result.device_only)
        self.assertEqual("camera", context.image_result.source)
        broadcast.assert_awaited_once()
        self.assertEqual("monitor_alert", broadcast.await_args.args[0]["type"])


class MonitorOptOutUiTests(unittest.TestCase):
    def test_family_dynamics_offers_the_monitor_switch(self):
        page = (Path(__file__).parent / "static" / "family-dynamics.html").read_text(
            encoding="utf-8"
        )

        self.assertIn('data-monitor="1"', page)
        self.assertIn('data-device-context="1"', page)
        self.assertIn("monitor_enabled", page)
        self.assertIn("device_context_enabled", page)
        self.assertIn("醒来时查看摄像头画面", page)


if __name__ == "__main__":
    unittest.main()
