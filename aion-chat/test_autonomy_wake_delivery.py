import json
import tempfile
import time
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import autonomy
import autonomy_state
import config
import database
from routes import chatroom, files


class WakeDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db_path = Path(tmp.name) / "chat.db"
        stack = self.enterContext(ExitStack())
        for owner in (config, database, autonomy_state):
            stack.enter_context(patch.object(owner, "DB_PATH", db_path))
        self.assertNotEqual(config.DATA_DIR.resolve(), config.LIVE_DATA_DIR.resolve())
        self.assertEqual(config.DB_PATH, database.DB_PATH)
        self.assertEqual(autonomy_state.DB_PATH, database.DB_PATH)
        await database.init_db()
        self.last_user = time.time() - 600
        await self._query(
            "INSERT INTO conversations(id,title,model,created_at,updated_at) VALUES('conv','测试','test',?,?)",
            (self.last_user, self.last_user),
        )
        await self._query(
            "INSERT INTO chatroom_rooms(id,title,type,created_at,updated_at) VALUES('room','测试','group',?,?)",
            (self.last_user, self.last_user),
        )
        await self._query(
            "INSERT INTO messages(id,conv_id,role,content,created_at) VALUES('u','conv','user','测试消息',?)",
            (self.last_user,),
        )
        await autonomy_state.update_actor_config(
            "aion", enabled=True, monitor_enabled=False, device_context_enabled=False,
            min_interval_minutes=5, max_interval_minutes=5,
            actions={key: key == "private_chat" for key in autonomy_state.ACTION_IDS},
        )
        await autonomy_state.schedule_actor_wake("aion", anchor_at=self.last_user)
        self.manager = autonomy.IdleAutonomyManager()
        self.broadcast = stack.enter_context(patch.object(autonomy.manager, "broadcast", new=AsyncMock()))
        stack.enter_context(patch.object(autonomy.manager, "get_aion_last_active", return_value=None))
        stack.enter_context(patch.object(autonomy.manager, "any_tts_enabled", return_value=False))
        stack.enter_context(patch.object(files, "export_conversation", new=AsyncMock()))

    async def _query(self, sql, args=()):
        async with database.get_db() as db:
            cur = await db.execute(sql, args)
            rows = await cur.fetchall()
            await db.commit()
            return rows

    async def _user_returns_in_group(self):
        now = time.time()
        await self._query(
            "INSERT INTO chatroom_messages(id,room_id,sender,content,created_at) VALUES('u2','room','user','回来了',?)",
            (now,),
        )
        return now

    async def _assert_not_delivered(self):
        self.assertEqual([], await self._query("SELECT content FROM messages WHERE role='assistant'"))
        self.assertEqual([], await self._query("SELECT content FROM chatroom_messages WHERE sender!='user'"))
        kinds = [call.args[0]["type"] for call in self.broadcast.await_args_list]
        self.assertNotIn("msg_created", kinds)
        self.assertNotIn("chatroom_msg_created", kinds)

    async def test_user_returns_during_model_call(self):
        returned_at = 0

        async def decide(*_args, **_kwargs):
            nonlocal returned_at
            returned_at = await self._user_returns_in_group()
            return {"action": "private_chat", "message": "这条不应发出"}

        with patch.object(autonomy, "_select_action", side_effect=decide):
            out = await self.manager.run_actor_once("aion")
        self.assertEqual("user_active", out["skipped"])
        self.assertEqual(returned_at + 300, (await autonomy_state.get_actor_config("aion"))["next_wake_at"])
        await self._assert_not_delivered()

    async def test_disable_during_model_call_stops_manual_wake_delivery_too(self):
        async def decide(*_args, **_kwargs):
            await autonomy_state.update_actor_config("aion", enabled=False)
            return {"action": "private_chat", "message": "这条不应发出"}

        with patch.object(autonomy, "_ask_actor_json", side_effect=decide):
            out = await self.manager.run_actor_once("aion", manual=True)
        self.assertEqual("disabled", out["skipped"])
        self.assertIsNone((await autonomy_state.get_actor_config("aion"))["next_wake_at"])
        await self._assert_not_delivered()

    async def test_private_rechecks_after_await_in_message_preparation(self):
        async def preview(*_args):
            await self._user_returns_in_group()
            return []

        with patch.object(autonomy, "_ask_actor_json", return_value={"action": "private_chat", "message": "已过时"}), \
             patch.object(autonomy, "_with_link_previews", side_effect=preview):
            out = await self.manager.run_actor_once("aion")
        self.assertEqual("user_active", out["skipped"])
        await self._assert_not_delivered()
        # 闲时上下文不能残留到后续正常调用。
        self.assertIsNotNone(await autonomy._save_private_message("aion", "正常消息"))

    async def test_group_reply_rechecks_at_sql_write(self):
        async def preview(*_args):
            await self._user_returns_in_group()
            return []

        with autonomy_state.wake_delivery_scope("aion", self.last_user), \
             patch.object(chatroom, "_with_link_previews", side_effect=preview):
            with self.assertRaisesRegex(autonomy_state.WakeDeliverySkipped, "user_active"):
                await chatroom._save_msg("room", "connor", "过时的群聊接话", auto_tts=False)
        await self._assert_not_delivered()

    async def test_main_private_action_stays_private_even_when_group_was_active(self):
        with patch.object(autonomy.manager, "get_aion_last_active", return_value="chatroom:room"), \
             patch.object(autonomy, "_ask_actor_json", return_value={"action": "private_chat", "message": "只在单聊"}):
            out = await self.manager.run_actor_once("aion")
        self.assertEqual([("只在单聊",)], await self._query("SELECT content FROM messages WHERE role='assistant'"))
        self.assertEqual([], await self._query("SELECT content FROM chatroom_messages"))
        self.assertTrue(out["ok"])
        self.assertEqual(["private"], out["event"]["metadata"]["deliveries"])
        self.assertTrue(out["event"]["metadata"]["shared"])

    async def test_lumi_private_action_uses_her_own_room_not_last_active_group(self):
        with patch.object(autonomy.manager, "get_connor_last_active", return_value="room"), \
             patch.object(chatroom, "_get_or_create_connor_private_room", return_value="lumi-private") as private_room, \
             patch.object(autonomy, "_save_autonomy_chatroom_message", return_value={"id": "cm_private"}) as save:
            await autonomy._run_private_chat("connor", {"message": "只在 Lumi 单聊"})
        private_room.assert_awaited_once()
        self.assertEqual(("lumi-private", "connor", "只在 Lumi 单聊"), save.await_args.args)

    async def test_disabling_private_action_during_preparation_stops_commit_and_records_cancellation(self):
        async def preview(*_args):
            await autonomy_state.update_actor_config("aion", actions={"private_chat": False})
            return []

        with patch.object(autonomy, "_ask_actor_json", return_value={"action": "private_chat", "message": "不该发出"}), \
             patch.object(autonomy, "_with_link_previews", side_effect=preview):
            out = await self.manager.run_actor_once("aion")
        self.assertEqual("action_disabled", out["skipped"])
        self.assertEqual("cancelled", out["event"]["metadata"]["outcome"])
        self.assertEqual([], out["event"]["metadata"]["deliveries"])
        await self._assert_not_delivered()

    async def test_model_sees_all_of_its_own_today_receipts_and_no_internal_content(self):
        tz = timezone(timedelta(hours=8))
        start = datetime(2026, 11, 28, tzinfo=tz).timestamp()
        now = start + 18 * 3600
        specs = [
            ("yesterday", "aion", "wake_summary", start-1, "wish_pool", "finished", False, ["active_chat"]),
            ("lumi", "connor", "wake_summary", start+60, "taobao_roam", "finished", False, []),
            ("internal", "aion", "select", start+61, "web_roam", "finished", False, []),
            ("private", "aion", "wake_summary", start+67, "private_chat", "finished", False, ["private"]),
            ("cancelled", "aion", "wake_summary", start+72, "friend_visit", "cancelled", True, []),
            ("hearttree", "aion", "wake_summary", start+180, "seeky_interaction", "summary_save_failed", False, []),
            ("future", "aion", "wake_summary", now+60, "billiards_play", "started", False, []),
        ]
        for row_id, actor, kind, created, action, outcome, manual, deliveries in specs:
            meta = {"selected_action": action, "outcome": outcome, "receipt_version": 1, "manual": manual,
                    "deliveries": deliveries, "action_trace": ["SYNTHETIC_PRIVATE_TRACE"]}
            await self._query(
                "INSERT INTO idle_events(id,actor,action,title,detail,metadata,created_at) VALUES(?,?,?,?,?,?,?)",
                (row_id, actor, kind, "SYNTHETIC_PRIVATE_TITLE", "SYNTHETIC_PRIVATE_CONTENT", json.dumps(meta), created),
            )
        with patch.object(autonomy.time, "time", return_value=now), \
             patch.object(autonomy, "_ask_actor_json", return_value={"action": "private_chat", "message": "测试"}) as ask:
            await autonomy._select_action("aion")
        prompt = ask.await_args.args[1]
        block = prompt.split("[你今天已做过的闲时行动]", 1)[1].split("reason 请保留", 1)[0]
        self.assertIn("00:01 给用户发私聊：已完成；已发私聊", block)
        self.assertIn("00:01〔测试〕拜访好友：没有执行", block)
        self.assertIn("00:03 进心树：聊完了，摘要没存上", block)
        self.assertEqual(3, block.count("\n- "))
        for forbidden in ("SYNTHETIC_PRIVATE", "逛淘宝", "上网冲浪", "看许愿池", "约台球"):
            self.assertNotIn(forbidden, block)
        ask.assert_awaited_once()

    async def test_disabled_followup_options_skip_the_model(self):
        await autonomy_state.update_actor_config("aion", actions={"private_chat": False, "role_chat": False})
        with autonomy_state.wake_delivery_scope("aion", self.last_user), \
             patch.object(autonomy, "_ask_actor_json", new=AsyncMock()) as ask:
            out = await autonomy._maybe_post_action_chat("aion", "river_browse", {"read_river_id": "test"})
        self.assertIsNone(out)
        ask.assert_not_awaited()
        await self._assert_not_delivered()

    async def test_followup_respects_action_switch_changed_during_generation(self):
        async def decide(_actor, instruction, **_kwargs):
            self.assertIn("- private_chat", instruction)
            self.assertNotIn("- role_chat", instruction)
            await autonomy_state.update_actor_config("aion", actions={"private_chat": False})
            return {"followup_action": "private_chat", "message": "不应发出"}

        with autonomy_state.wake_delivery_scope("aion", self.last_user), \
             patch.object(autonomy, "_ask_actor_json", side_effect=decide):
            out = await autonomy._maybe_post_action_chat("aion", "river_browse", {"read_river_id": "test"})
        self.assertIsNone(out)
        await self._assert_not_delivered()
