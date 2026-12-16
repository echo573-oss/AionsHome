import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import sleep_resume_guard


class SleepResumeGuardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sleep_resume_guard.reset_for_tests()

    def tearDown(self):
        sleep_resume_guard.reset_for_tests()

    def test_detects_sleep_gap_and_computes_cooldown(self):
        self.assertFalse(sleep_resume_guard.note_sleep_elapsed(1000.0, 60.0, now_wall=1065.0))
        self.assertIsNone(sleep_resume_guard.last_resume_at())
        self.assertEqual(sleep_resume_guard.cooldown_remaining(600.0, now_wall=1065.0), 0.0)

        # 预期睡 60 秒，实际墙钟过了 400 秒（多出 340 秒 >= 180 秒）
        self.assertTrue(sleep_resume_guard.note_sleep_elapsed(1000.0, 60.0, now_wall=1400.0))
        self.assertEqual(sleep_resume_guard.last_resume_at(), 1400.0)
        self.assertTrue(sleep_resume_guard.resumed_since(1200.0))
        self.assertFalse(sleep_resume_guard.resumed_since(1400.0))
        self.assertEqual(sleep_resume_guard.cooldown_remaining(600.0, now_wall=1500.0), 500.0)
        self.assertEqual(sleep_resume_guard.cooldown_remaining(600.0, now_wall=2100.0), 0.0)

    async def test_compression_loop_waits_resume_cooldown_after_sleep(self):
        import memory_compression_scheduler as scheduler

        sleeps = []
        now_box = [1000.0]

        def fake_time():
            return now_box[0]

        async def fake_sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) == 1:
                # 首次启动 600s 正常结束
                now_box[0] += seconds
            elif len(sleeps) == 2:
                # 正常 120s 定时睡眠期间电脑休眠了 7 小时
                now_box[0] += seconds + 7 * 3600
            elif len(sleeps) == 3:
                # 检测到休眠后补睡的 600s 冷静期
                now_box[0] += seconds
            else:
                raise asyncio.CancelledError()

        run_due = AsyncMock()
        with patch.object(scheduler.time, "time", side_effect=fake_time), patch.object(
            sleep_resume_guard.time, "time", side_effect=fake_time
        ), patch.object(scheduler.asyncio, "sleep", side_effect=fake_sleep), patch.object(
            scheduler, "ensure_calendar_compression_schema", AsyncMock()
        ), patch.object(scheduler, "ensure_schedule_schema", AsyncMock()), patch.object(
            scheduler, "recover_interrupted_jobs", AsyncMock()
        ), patch.object(scheduler, "run_due_compression", run_due), patch.object(
            scheduler, "next_check_delay", AsyncMock(return_value=120)
        ):
            with self.assertRaises(asyncio.CancelledError):
                await scheduler.auto_calendar_compression_loop()

        self.assertEqual(sleeps[:3], [600, 120, 600])
        self.assertEqual(run_due.await_count, 2)

    async def test_autonomy_loop_waits_cooldown_and_defers_during_compression(self):
        import autonomy

        mgr = autonomy.IdleAutonomyManager()
        run_once = AsyncMock(return_value={"ok": True, "outcome": "finished"})
        record_status = AsyncMock()
        tick = [0]

        async def fake_sleep(_seconds):
            tick[0] += 1
            if tick[0] >= 4:
                raise asyncio.CancelledError()

        cooldowns = [300.0, 0.0, 0.0]
        comp_active = [True, False]

        with patch.object(autonomy.asyncio, "sleep", side_effect=fake_sleep), patch.object(
            autonomy, "note_sleep_elapsed", return_value=False
        ), patch.object(autonomy, "cooldown_remaining", side_effect=cooldowns), patch.object(
            autonomy, "_is_memory_compression_active", side_effect=comp_active
        ), patch.object(mgr, "run_actor_once", run_once), patch(
            "automatic_task_status.record", record_status
        ):
            await mgr._loop("aion")

        # 第 1 轮因休眠冷静期跳过，第 2 轮因记忆压缩运行中避让，第 3 轮才真正执行
        self.assertEqual(run_once.await_count, 1)
        statuses = [call.args[1] for call in record_status.await_args_list]
        self.assertEqual(statuses, ["waiting", "waiting", "success"])

    async def test_stale_decision_after_sleep_is_cancelled_without_executing(self):
        import autonomy

        now_box = [1000.0]

        def fake_time():
            return now_box[0]

        async def slow_select(*_args, **_kwargs):
            # 模拟凌晨触发决策后电脑休眠 7 小时才返回
            now_box[0] += 7 * 3600
            sleep_resume_guard.mark_resumed(now_box[0])
            return {
                "action": "private_chat",
                "reason": "已经凌晨两点，知大概睡熟了。",
                "available_actions": ["rest", "private_chat"],
                "filtered_out": [],
            }

        run_private = AsyncMock()
        events = []

        async def fake_append_event(actor, action, title, detail="", **kwargs):
            events.append({"actor": actor, "action": action, "title": title, "detail": detail, **kwargs})
            return {"id": "evt_1"}

        with patch.object(autonomy.time, "time", side_effect=fake_time), patch.object(
            autonomy, "_select_action", side_effect=slow_select
        ), patch.object(autonomy, "_run_private_chat", run_private), patch.object(
            autonomy, "append_idle_event", side_effect=fake_append_event
        ), patch.object(autonomy, "append_wake_trace", lambda *_a, **_kw: None), patch.object(
            autonomy, "_maybe_fallback_review_thoughts", AsyncMock()
        ), patch.object(autonomy, "_maybe_save_autonomous_thought", AsyncMock(return_value=None)):
            payload = await autonomy._run_actor_once("aion", manual=False, idle_minutes=190)

        run_private.assert_not_awaited()
        self.assertEqual(payload["outcome"], "cancelled")
        self.assertEqual(payload["action"], "")
        summary_events = [e for e in events if e["action"] == "wake_summary"]
        self.assertEqual(len(summary_events), 1)
        self.assertIn("休眠期间唤醒已过期", summary_events[0]["title"])
        self.assertEqual(summary_events[0]["detail"], "")


if __name__ == "__main__":
    unittest.main()
