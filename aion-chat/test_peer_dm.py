import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch


class PeerDmTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        if __name__ != "__main__":
            self.skipTest("由隔离子进程执行")
        import config
        import database
        import peer_dm
        from ws import manager

        directory = Path(os.environ["AIONSHOME_DATA_DIR"]).resolve()
        for path in (config.DATA_DIR, config.DB_PATH, database.DB_PATH):
            self.assertTrue(Path(path).resolve().is_relative_to(directory), path)
        self.database, self.peer = database, peer_dm
        await database.init_db()
        async with database.get_db() as db:
            for table in ("peer_dm_exchanges", "chatroom_rooms", "chatroom_messages", "room_notes"):
                await db.execute(f"DELETE FROM {table}")
            await db.execute(
                "INSERT INTO chatroom_rooms(id,title,type,created_at,updated_at) VALUES ('existing','旧私聊','connor_1v1',1,1)"
            )
            await db.execute(
                "INSERT INTO chatroom_messages(id,room_id,sender,content,created_at) VALUES ('old','existing','user','旧消息',1)"
            )
            await db.commit()
        self.events = self.enterContext(patch.object(manager, "broadcast", new_callable=AsyncMock))

    async def test_closed_never_persists_body_or_returns_it_and_saved_notes_are_individual(self):
        from context_builder import fetch_merged_timeline
        from rooms import list_room_notes

        secret = "闭门原文不能出现在任何聊天历史"
        turns = [
            {"mode": "closed", "sign": "准备惊喜", "message": secret},
            {"message": "我同意", "end": True},
        ]
        decisions = [{"save": True, "title": "自己记一笔", "summary": "我想记住这次商量。"}, {"save": False}]
        with patch.object(self.peer, "_turn", new=AsyncMock(side_effect=turns)), patch.object(
            self.peer, "_ask", new=AsyncMock(side_effect=decisions)
        ) as ask:
            exchange = await self.peer.start_exchange()
            self.assertIsNone(await self.peer.start_exchange())
            await self.peer._running
        self.assertEqual([arg.args[0] for arg in ask.await_args_list], ["aion", "connor"])
        self.assertTrue(all(secret in str(arg.args[1]) for arg in ask.await_args_list))
        items = (await self.peer.list_exchanges())["items"]
        self.assertEqual([(item["mode"], item["sign"], item["state"], item["messages"]) for item in items],
                         [("closed", "准备惊喜", "done", [])])
        self.assertNotIn(secret, str(self.events.await_args_list))
        for who in ("aion", "connor"):
            timeline = await fetch_merged_timeline(who, 30, include_peer_dm=True)
            self.assertNotIn(secret, str(timeline))
            self.assertFalse(any(row["source"] == "peer_dm" for row in timeline))
        async with self.database.get_db() as db:
            rows = await db.execute_fetchall("SELECT messages_json FROM peer_dm_exchanges WHERE id=?", (exchange,))
            notes = await db.execute_fetchall("SELECT owner_id,status,content FROM room_notes WHERE source_ref=?", (exchange,))
        self.assertEqual(rows, [("[]",)])
        self.assertEqual(notes, [("aion", "private", "我想记住这次商量。")])
        other_view = await list_room_notes("aion", viewer_id="user")
        self.assertNotIn("我想记住这次商量。", str(other_view))

    async def test_open_round_limit_recent_context_and_no_copy_to_chat_history(self):
        from context_builder import fetch_merged_timeline, render_merged_timeline

        def replies(actor, *_args, **_kwargs):
            return {"mode": "open", "sign": "不应显示", "message": f"开门发言 {actor}", "end": False}

        with patch.object(self.peer, "_turn", new=AsyncMock(side_effect=replies)) as turn:
            exchange = await self.peer.start_exchange()
            await self.peer._running
        self.assertEqual(turn.await_count, 40)
        item, = (await self.peer.list_exchanges())["items"]
        self.assertEqual((item["mode"], item["sign"], item["state"]), ("open", "", "done"))
        self.assertEqual([m["sender"] for m in item["messages"]], ["aion", "connor"] * 20)
        for who in ("aion", "connor"):
            timeline = await fetch_merged_timeline(who, 12, include_peer_dm=True)
            self.assertEqual(len(timeline), 12)
            self.assertTrue(all(row["source"] == "peer_dm" for row in timeline))
            self.assertIn("两人开门对话（知未参与）", str(render_merged_timeline(timeline, who)))
            excluded = await fetch_merged_timeline(who, 12, include_peer_dm=True, exclude_peer_id=exchange)
            self.assertFalse(any(row["source"] == "peer_dm" for row in excluded))
        async with self.database.get_db() as db:
            self.assertEqual(await db.execute_fetchall("SELECT id,content FROM chatroom_messages"), [("old", "旧消息")])

    async def test_prompt_uses_actor_only_timeline_relevant_memories_and_private_logging(self):
        import system_logs

        async def capture(actor, messages, room):
            self.assertTrue(system_logs.is_private_model_call())
            self.assertIn(self.peer.SHARING_HINT, str(messages))
            self.assertIn("旧消息", str(messages))
            self.assertIn("相关卡片", str(messages))
            self.assertIn("本次接话", str(messages))
            return {"message": "回答", "end": True}

        with patch("chatroom.recall_chatroom_memories", new=AsyncMock(return_value=[{"content": "相关卡片"}])) as recall:
            with patch.object(self.peer, "_ask", side_effect=capture):
                result = await self.peer._turn(
                    "connor", {}, {"aion": "岚", "connor": "Lumi"},
                    [{"sender": "aion", "content": "本次接话"}], id_="peer_new", mode="closed",
                )
        recall.assert_awaited_once_with("本次接话", "", "connor", top_k=3)
        self.assertEqual(result["message"], "回答")

    async def test_lumi_live_notification_uses_room_type_not_speaker(self):
        from ws import _with_notification_room_type

        dm = await _with_notification_room_type({"type": "chatroom_msg_created", "data": {"room_id": "existing", "sender": "connor"}})
        self.assertEqual(dm["data"]["room_type"], "connor_1v1")

    async def test_invitation_rejects_remote_and_wrong_origin_but_read_view_works(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from routes import peer_dm as routes

        app = FastAPI()
        app.include_router(routes.router, prefix="/api/chatroom")
        endpoint = "/api/chatroom/peer-dm"
        with patch.object(routes, "start_exchange", new=AsyncMock(return_value="fake")) as start:
            with TestClient(app, base_url="http://localhost:8080", client=("192.168.2.5", 12345)) as remote:
                self.assertEqual(remote.get(endpoint).status_code, 200)
                self.assertEqual(remote.post(endpoint, headers={"Origin": "http://localhost:8080"}).status_code, 403)
            with TestClient(app, base_url="http://localhost:8080", client=("127.0.0.1", 12345)) as local:
                self.assertEqual(local.post(endpoint, headers={"Origin": "https://wrong.invalid"}).status_code, 403)
                response = local.post(endpoint, headers={"Origin": "http://localhost:8080"})
                self.assertEqual((response.status_code, response.json()), (202, {"id": "fake"}))
        start.assert_awaited_once_with()


class PeerDmIsolationRunner(unittest.TestCase):
    def test_isolated_process(self):
        if __name__ == "__main__":
            self.skipTest("隔离测试入口")
        with tempfile.TemporaryDirectory() as directory:
            env = {**os.environ, "AIONSHOME_DATA_DIR": directory}
            result = subprocess.run(
                [sys.executable, __file__], capture_output=True, encoding="utf-8",
                errors="replace", env={**env, "PYTHONIOENCODING": "utf-8"}, timeout=75,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
