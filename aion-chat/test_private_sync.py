"""私聊事务边界：只用临时库、合成消息、假客户端，不调用模型。"""
import ast
import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import aiosqlite

import database
import rps
import sync_events
import ws
from private_messages import insert_private_message
from routes import chat, sync


class FrameSink:
    """只替代客户端连接；服务端事务和 WS 管线照常运行。"""
    headers = {"origin": "http://localhost:8080"}

    def __init__(self):
        self.frames = []

    async def send_text(self, text):
        self.frames.append(json.loads(text))


class PrivateSyncTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "synthetic.db"
        self.socket = FrameSink()
        self.frames = self.socket.frames
        for item in (patch.object(chat, "get_db", self.db),
                     patch.object(sync, "get_db", self.db),
                     patch.object(rps, "get_db", self.db),
                     patch.object(chat.manager, "active", [self.socket]),
                     patch("ws._offer_wechat_mode_event"),
                     patch("sentinel_dispatch.observe_message_event"),
                     patch("proactive_companionship.connect_db", lambda path: self.db()),
                     patch.object(chat, "export_conversation", AsyncMock()),
                     patch.object(chat, "record_aion_private_active", AsyncMock()),
                     patch.object(chat, "_with_link_previews", AsyncMock(return_value=[])),
                     patch.object(chat, "fill_shared_preview", AsyncMock(return_value=[])),
                     patch("window_toc.apply_messages_changed_in_tx", AsyncMock(return_value=False))):
            item.start()
            self.addCleanup(item.stop)
        async with self.db() as db:
            await db.executescript("""
                CREATE TABLE schedules(id,type,trigger_at,content,created_at,status,origin,origin_room_id);
                CREATE TABLE conversations(id TEXT PRIMARY KEY, updated_at REAL);
                INSERT INTO conversations VALUES ('desk',0);
                CREATE TABLE messages(id TEXT PRIMARY KEY,conv_id TEXT,role TEXT,content TEXT,
                    created_at REAL,attachments TEXT,reasoning_content TEXT,starred INTEGER DEFAULT 0,
                    ai_feedback_rating TEXT,ai_feedback_reason TEXT,ai_feedback_created_at REAL,
                    ai_feedback_updated_at REAL);
                CREATE TABLE memories(id TEXT PRIMARY KEY,source_msg_id TEXT);
                CREATE TABLE post_sentinel_jobs(message_id TEXT);
                CREATE TABLE moments(source_msg_id TEXT);
                CREATE TABLE heart_whispers(msg_id TEXT);
            """)
            await database.ensure_sync_events(db)
            await database.ensure_message_ingress_dedupe_table(db)
            await rps.ensure_rps_tables(db)
            await db.commit()

    def db(self):
        return aiosqlite.connect(self.path)

    async def rows(self, sql):
        async with self.db() as db:
            return await (await db.execute(sql)).fetchall()

    async def break_event(self, kind):
        async with self.db() as db:
            await db.execute(f"""CREATE TRIGGER fail BEFORE INSERT ON sync_events
                WHEN NEW.event_type='{kind}' BEGIN SELECT RAISE(ABORT,'sync failed'); END""")
            await db.commit()

    async def send_until_broadcast(self, **kwargs):
        # 在首个实时投递点模拟掉线，不继续进入模型/工具流程。
        with patch("expressive_voice.start_message", side_effect=ConnectionError("offline")):
            with self.assertRaises(ConnectionError):
                await chat.send_message("desk", chat.MsgCreate(content="example", **kwargs))

    async def test_user_rollback_includes_dedupe_and_timestamp(self):
        await self.break_event("msg_created")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "sync failed"):
            await chat.send_message("desk", chat.MsgCreate(content="example"))
        self.assertEqual(self.frames, [])
        for table in ("messages", "sync_events", "message_ingress_dedupe"):
            self.assertEqual(await self.rows(f"SELECT * FROM {table}"), [])
        self.assertEqual(await self.rows("SELECT updated_at FROM conversations"), [(0,)])

    async def test_post_commit_disconnect_replay_and_duplicate(self):
        await self.send_until_broadcast()
        event = self.frames[-1]
        page = await sync.sync_changes(after=0, limit=1)
        self.assertEqual(page["events"], [{**event, "created_at": page["events"][0]["created_at"]}])
        self.assertEqual(event["sync_seq"], 1)
        response = await chat.send_message("desk", chat.MsgCreate(content="example"))
        self.assertEqual(response.media_type, "text/event-stream")
        self.assertTrue(self.frames[-1]["data"]["duplicate"])
        self.assertIsNone(self.frames[-1]["sync_seq"])
        self.assertEqual((await sync.sync_changes(after=1, limit=1))["events"], [])
        self.assertEqual(await self.rows("SELECT id FROM messages"), [(event["data"]["id"],)])

    async def test_invitation_and_final_user_attachments_share_transaction(self):
        async with self.db() as db:
            await db.execute("""INSERT INTO rps_rounds(id,scope,source_id,actor,initiator,status,
                created_at,updated_at) VALUES('round','private','desk','aion','user','draft',1,1)""")
            await db.commit()
        with patch.object(rps, "_names", return_value={"aion": "A", "user": "B"}):
            await self.send_until_broadcast(rps_round_id="round")
        rows = await self.rows("SELECT id,attachments FROM messages ORDER BY rowid")
        events = (await sync.sync_changes(after=0, limit=5))["events"]
        self.assertEqual(len(events), 2)
        self.assertEqual([(e["data"]["id"], e["data"]["attachments"]) for e in events],
                         [(mid, json.loads(atts)) for mid, atts in rows])
        self.assertEqual(events[-1]["data"]["attachments"][-1]["type"], "rps_context")

    async def test_reply_memory_failure_rolls_back_event(self):
        async def fail(db, *args):
            self.assertTrue(db.in_transaction)
            await db.execute("INSERT INTO memories VALUES ('temp','[]')")
            raise RuntimeError("memory failed")
        with patch.object(chat, "_insert_private_memory_records", fail):
            with self.assertRaisesRegex(RuntimeError, "memory failed"):
                await chat._commit_private_reply("desk", "u", "r", "reply", [], "", [])
        for table in ("messages", "sync_events", "memories"):
            self.assertEqual(await self.rows(f"SELECT * FROM {table}"), [])
        self.assertEqual(self.frames, [])

    async def test_live_voice_projection_matches_replay_no_second_write(self):
        raw = "hello [NEXT_CHAT:7] <autonomy_state>{}</autonomy_state>"
        with patch("expressive_voice.enabled", return_value=False):
            event, _, next_chat = await chat._commit_private_reply(
                "desk", "u", "r", raw + " [语音|方向=自然|内容=hello]", [], "reason", [])
        manager = ws.ConnectionManager()
        manager.active.append(self.socket)
        with (patch("sync_events.persist_sync_event", wraps=sync_events.persist_sync_event) as second,
              patch("proactive_companionship.connect_db", side_effect=RuntimeError("offline")),
              patch("ws._offer_wechat_mode_event"), patch("sentinel_dispatch.observe_message_event")):
            await manager.broadcast(event, next_chat=next_chat)
        second.assert_not_awaited()
        live, = self.frames
        replay, = (await sync.sync_changes(after=0, limit=10))["events"]
        self.assertEqual(live["data"], replay["data"])
        self.assertEqual(live["sync_seq"], replay["sync_seq"])
        self.assertNotIn("_next_chat_minutes", live)
        body = replay["data"]
        self.assertEqual(body["content"], "hello")
        self.assertEqual(body["reasoning_content"], "reason")
        self.assertEqual(body["attachments"][0]["type"], "expressive_voice")
        self.assertEqual(body["sender"], body["sender_name"])
        text, attachments = (await self.rows("SELECT content,attachments FROM messages"))[0]
        self.assertEqual((text, json.loads(attachments)), (body["content"], body["attachments"]))

    async def test_edit_star_feedback_delete_replay(self):
        await chat._save_private_message("desk", "r", "assistant", "reply", 1)
        await chat.update_message("r", chat.MsgUpdate(content="edited"))
        await chat.toggle_star_message("r")
        await chat.update_message_feedback("r", chat.MessageFeedbackUpdate(rating="like", reason="example"))
        with patch("post_sentinel.prune_sources", AsyncMock()):
            await chat.delete_message("r")
        replay = (await sync.sync_changes(after=0, limit=10))["events"]
        self.assertEqual([e["type"] for e in replay],
                         ["msg_created", "msg_updated", "msg_updated", "msg_updated", "msg_deleted"])
        self.assertEqual([e["sync_seq"] for e in replay], list(range(1, 6)))
        messages = [f for f in self.frames if f["type"].startswith("msg_")]
        for frame, event in zip(messages, replay, strict=True):
            self.assertEqual(frame, {k: v for k, v in event.items() if k != "created_at"})
        self.assertEqual(replay[2]["data"]["starred"], 1)
        self.assertEqual(replay[3]["data"]["ai_feedback_rating"], "like")

    async def test_resend_delete_failure_rolls_back_whole_batch(self):
        await self.send_until_broadcast()
        uid, stamp = (await self.rows("SELECT id,created_at FROM messages"))[0]
        await chat._save_private_message("desk", "r", "assistant", "reply", stamp+1)
        self.frames.clear()
        await self.break_event("msg_deleted")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "sync failed"):
            await chat.edit_resend_message(uid, chat.MsgEditResend(content="changed"))
        self.assertEqual(await self.rows("SELECT content FROM messages ORDER BY created_at"),
                         [("example",), ("reply",)])
        self.assertEqual(await self.rows("SELECT count(*) FROM sync_events"), [(2,)])
        self.assertEqual(self.frames, [])

    async def test_ignore_trigger_cannot_reuse_a_stale_cursor(self):
        async with self.db() as db:
            await db.execute("""CREATE TRIGGER ignore_event BEFORE INSERT ON sync_events
                                BEGIN SELECT RAISE(IGNORE); END""")
            await db.commit()
        with self.assertRaisesRegex(RuntimeError, "游标"):
            await chat._save_private_message("desk", "r", "assistant", "reply", 1)
        self.assertEqual(self.frames, [])
        self.assertEqual(await self.rows("SELECT * FROM messages"), [])

    async def test_ignored_insert_cannot_create_a_phantom_replay(self):
        async with self.db() as db:
            await db.execute("""CREATE TRIGGER ignore_message BEFORE INSERT ON messages
                                BEGIN SELECT RAISE(IGNORE); END""")
        with self.assertRaisesRegex(RuntimeError, "未写入"):
            await chat._save_private_message("desk", "r", "assistant", "reply", 1)
        self.assertEqual(self.frames, [])
        self.assertEqual(await self.rows("SELECT * FROM sync_events"), [])

    async def test_broadcast_refuses_private_write_without_cursor(self):
        event = {"type": "msg_created", "data": {"id": "bare"}}
        with patch("sync_events.persist_sync_event", wraps=sync_events.persist_sync_event) as persist:
            with self.assertRaisesRegex(ValueError, "事务"):
                await ws.ConnectionManager().broadcast(event)
            with self.assertRaisesRegex(ValueError, "事务"):
                await sync_events.broadcast_synced(ws.ConnectionManager(), event)
            persist.assert_not_called()

    async def test_two_clients_retry_one_turn(self):
        # 两请求并发；在收到消息后的首个广播处停止，不触发模型。
        self.enterContext(patch("expressive_voice.start_message", side_effect=ConnectionError("offline")))
        results = await asyncio.gather(*[
            chat.send_message("desk", chat.MsgCreate(content="same")) for _ in range(2)
        ], return_exceptions=True)
        self.assertTrue(all(isinstance(exc, ConnectionError) for exc in results), results)
        self.assertEqual(await self.rows("SELECT count(*) FROM messages"), [(1,)])
        self.assertEqual(await self.rows("SELECT count(*) FROM sync_events"), [(1,)])
        self.assertEqual(len(self.frames), 2)
        self.assertCountEqual([c["sync_seq"] for c in self.frames], [1, None])

    async def test_reconnect_http_contract_after_live_failure(self):
        import httpx
        from fastapi import FastAPI

        await self.send_until_broadcast()
        await chat._save_private_message("desk", "r", "assistant", "reply", 5)
        app = FastAPI()
        app.include_router(sync.router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            page = (await client.get("/api/sync/changes?after=0&limit=1")).json()
            self.assertTrue(page["has_more"])
            self.assertEqual(page["events"][0]["data"]["role"], "user")
            page = (await client.get("/api/sync/changes?after=1&limit=1")).json()
            self.assertFalse(page["has_more"])
            self.assertEqual(page["events"][0]["data"]["id"], "r")
            self.assertEqual(page["events"][0]["sync_seq"], 2)

    async def test_live_timer_is_not_part_of_replay_or_a_second_content_write(self):
        event, _, next_chat = await chat._commit_private_reply("desk", "u", "r", "text [NEXT_CHAT:7]", [], "", [])
        self.assertEqual(await self.rows("SELECT attachments FROM messages"), [("",)])
        self.assertEqual(event["data"]["attachments"], [])
        await chat.update_message("r", chat.MsgUpdate(content="edited"))
        manager = ws.ConnectionManager()
        with (patch("proactive_companionship.connect_db", side_effect=lambda path: self.db()),
              patch("proactive_companionship.is_proactive_enabled", return_value=True),
              patch("proactive_companionship.proactive_status_event", AsyncMock(return_value={"type": "status"})),
              patch("ws._offer_wechat_mode_event"), patch("sentinel_dispatch.observe_message_event")):
            await manager.broadcast(event, next_chat=next_chat)
        self.assertEqual(await self.rows("SELECT content FROM messages"), [("edited",)])
        self.assertEqual(await self.rows("SELECT count(*) FROM schedules"), [(1,)])
        page = await sync.sync_changes(after=0, limit=5)
        self.assertEqual([e["data"]["content"] for e in page["events"]], ["text", "edited"])

    async def test_transactional_cursor_retention_and_reset(self):
        async with self.db() as db:
            await db.execute("INSERT INTO sync_events(seq,event_type,entity_type,payload,created_at) VALUES (1,'msg_created','message','{}',0)")
            await db.execute("UPDATE sqlite_sequence SET seq=20099 WHERE name='sync_events'")
            await insert_private_message(db, dict(id="t", conv_id="desk", role="user", content="x", created_at=1))
            await db.commit()
        self.assertEqual(await self.rows("SELECT seq FROM sync_events"), [(20100,)])
        self.assertTrue((await sync.sync_changes(after=1, limit=5))["reset_required"])


class PrivateWriteBoundary(unittest.TestCase):
    def test_route_has_no_direct_insert_and_store_has_no_commit_or_delivery(self):
        root = Path(__file__).parent
        route = ast.parse((root / "routes/chat.py").read_text("utf-8"))
        for node in ast.walk(route):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                self.assertNotRegex(node.value, r"(?i)\b(?:insert(?:\s+or\s+\w+)?|replace)\s+into\s+messages\b")
        store = ast.parse((root / "private_messages.py").read_text("utf-8"))
        for node in ast.walk(store):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                self.assertNotIn(node.func.attr, {"commit", "broadcast", "rollback"})
            if isinstance(node, ast.ImportFrom):
                self.assertNotIn(node.module, {"ws", "routes.chat", "routes.chatroom", "ai_providers"})
