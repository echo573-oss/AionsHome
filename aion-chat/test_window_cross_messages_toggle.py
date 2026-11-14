import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import chatroom
import context_builder
import database
from routes import chat as chat_routes
from routes import chatroom as chatroom_routes


class ContextBuilderCrossMessageToggleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await database.init_db()
        async with database.get_db() as db:
            await db.execute("DELETE FROM messages")
            await db.execute("DELETE FROM conversations")
            await db.execute("DELETE FROM chatroom_messages")
            await db.execute("DELETE FROM chatroom_rooms")

            await db.execute(
                "INSERT INTO conversations(id, title, model, created_at, updated_at, include_group_messages) VALUES(?, ?, ?, ?, ?, ?)",
                ("conv-a", "私聊A", "m", 100.0, 100.0, 1),
            )
            await db.execute(
                "INSERT INTO conversations(id, title, model, created_at, updated_at, include_group_messages) VALUES(?, ?, ?, ?, ?, ?)",
                ("conv-b", "私聊B", "m", 101.0, 101.0, 0),
            )
            await db.execute(
                "INSERT INTO messages(id, conv_id, role, content, created_at) VALUES(?, ?, ?, ?, ?)",
                ("m-conv-a", "conv-a", "user", "来自私聊A", 200.0),
            )
            await db.execute(
                "INSERT INTO messages(id, conv_id, role, content, created_at) VALUES(?, ?, ?, ?, ?)",
                ("m-conv-b", "conv-b", "user", "来自私聊B", 201.0),
            )

            await db.execute(
                "INSERT INTO chatroom_rooms(id, title, type, context_minutes, include_cross_messages, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
                ("connor-1", "副私聊1", "connor_1v1", 30, 1, 100.0, 100.0),
            )
            await db.execute(
                "INSERT INTO chatroom_rooms(id, title, type, context_minutes, include_cross_messages, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
                ("connor-2", "副私聊2", "connor_1v1", 30, 0, 101.0, 101.0),
            )
            await db.execute(
                "INSERT INTO chatroom_rooms(id, title, type, context_minutes, include_cross_messages, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
                ("group-1", "群聊1", "group", 30, 1, 102.0, 102.0),
            )
            await db.execute(
                "INSERT INTO chatroom_rooms(id, title, type, context_minutes, include_cross_messages, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
                ("group-2", "群聊2", "group", 30, 0, 103.0, 103.0),
            )

            await db.execute(
                "INSERT INTO chatroom_messages(id, room_id, sender, content, created_at) VALUES(?, ?, ?, ?, ?)",
                ("m-c1", "connor-1", "user", "来自副私聊1", 202.0),
            )
            await db.execute(
                "INSERT INTO chatroom_messages(id, room_id, sender, content, created_at) VALUES(?, ?, ?, ?, ?)",
                ("m-c2", "connor-2", "user", "来自副私聊2", 203.0),
            )
            await db.execute(
                "INSERT INTO chatroom_messages(id, room_id, sender, content, created_at) VALUES(?, ?, ?, ?, ?)",
                ("m-g1", "group-1", "user", "来自群聊1", 204.0),
            )
            await db.execute(
                "INSERT INTO chatroom_messages(id, room_id, sender, content, created_at) VALUES(?, ?, ?, ?, ?)",
                ("m-g2", "group-2", "user", "来自群聊2", 205.0),
            )
            await db.commit()

    async def test_private_chat_include_group_flag(self):
        with_group = await context_builder.fetch_merged_timeline(
            "aion", limit=20, conv_id="conv-a", include_group=True
        )
        self.assertEqual(
            [m["content"] for m in with_group],
            ["来自私聊A", "来自群聊1", "来自群聊2"],
        )
        self.assertEqual(
            await context_builder.count_merged_timeline("aion", conv_id="conv-a", include_group=True),
            3,
        )

        without_group = await context_builder.fetch_merged_timeline(
            "aion", limit=20, conv_id="conv-a", include_group=False
        )
        self.assertEqual([m["content"] for m in without_group], ["来自私聊A"])
        self.assertEqual(
            await context_builder.count_merged_timeline("aion", conv_id="conv-a", include_group=False),
            1,
        )

    async def test_connor_1v1_include_group_flag(self):
        with_group = await context_builder.fetch_merged_timeline(
            "connor", limit=20, connor_room_id="connor-1", include_group=True
        )
        self.assertEqual(
            [m["content"] for m in with_group],
            ["来自副私聊1", "来自群聊1", "来自群聊2"],
        )
        self.assertEqual(
            await context_builder.count_merged_timeline("connor", connor_room_id="connor-1", include_group=True),
            3,
        )

        without_group = await context_builder.fetch_merged_timeline(
            "connor", limit=20, connor_room_id="connor-1", include_group=False
        )
        self.assertEqual([m["content"] for m in without_group], ["来自副私聊1"])
        self.assertEqual(
            await context_builder.count_merged_timeline("connor", connor_room_id="connor-1", include_group=False),
            1,
        )

    async def test_group_room_include_cross_flags(self):
        shared = await context_builder.fetch_merged_timeline(
            "aion", limit=20
        )
        self.assertEqual(
            [m["content"] for m in shared],
            ["来自私聊A", "来自私聊B", "来自群聊1", "来自群聊2"],
        )

        isolated = await context_builder.fetch_merged_timeline(
            "aion", limit=20, room_id="group-1", include_private=False
        )
        self.assertEqual([m["content"] for m in isolated], ["来自群聊1"])
        self.assertEqual(
            await context_builder.count_merged_timeline(
                "aion", room_id="group-1", include_private=False
            ),
            1,
        )


class ChatroomContextCrossToggleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await database.init_db()
        async with database.get_db() as db:
            await db.execute("DELETE FROM chatroom_rooms")
            await db.execute(
                "INSERT INTO chatroom_rooms(id, title, type, context_minutes, include_cross_messages, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
                ("connor-on", "副私聊开", "connor_1v1", 30, 1, 100.0, 100.0),
            )
            await db.execute(
                "INSERT INTO chatroom_rooms(id, title, type, context_minutes, include_cross_messages, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
                ("connor-off", "副私聊关", "connor_1v1", 30, 0, 100.0, 100.0),
            )
            await db.execute(
                "INSERT INTO chatroom_rooms(id, title, type, context_minutes, include_cross_messages, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
                ("group-on", "群聊开", "group", 30, 1, 100.0, 100.0),
            )
            await db.execute(
                "INSERT INTO chatroom_rooms(id, title, type, context_minutes, include_cross_messages, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
                ("group-off", "群聊关", "group", 30, 0, 100.0, 100.0),
            )
            await db.commit()

    def _context_patches(self, timeline_mock):
        return [
            patch.object(chatroom, "load_worldbook", return_value={"aion": {}, "connor": {}}),
            patch.object(chatroom, "get_chatroom_names", return_value=("用户", "主AI", "副AI")),
            patch.object(chatroom, "_read_connor_persona", return_value="Persona"),
            patch.object(chatroom, "build_context_segments", AsyncMock(return_value=[])),
            patch.object(chatroom, "append_intimacy_prompt"),
            patch.object(chatroom, "with_current_device_context", side_effect=lambda m, **kw: m),
            patch.object(chatroom, "fetch_merged_timeline", timeline_mock),
            patch.object(chatroom, "build_memory_blocks", AsyncMock(return_value={
                "runtime_block": "time",
                "background_block": "",
                "memory_block": "",
                "digest_result": {},
            })),
        ]

    async def test_connor_1v1_reads_include_cross_messages_and_updates_note(self):
        timeline_mock = AsyncMock(return_value=[])
        ps = self._context_patches(timeline_mock)
        with ps[0], ps[1], ps[2], ps[3], ps[4], ps[5], ps[6], ps[7]:
            msgs_off, _ = await chatroom.build_connor_1v1_context("connor-off", [])
            self.assertEqual(timeline_mock.await_args.kwargs.get("connor_room_id"), "connor-off")
            self.assertIs(timeline_mock.await_args.kwargs.get("include_group"), False)
            joined_off = "\n".join(m["content"] for m in msgs_off)
            self.assertIn("未混入群聊消息", joined_off)

            msgs_on, _ = await chatroom.build_connor_1v1_context("connor-on", [])
            self.assertEqual(timeline_mock.await_args.kwargs.get("connor_room_id"), "connor-on")
            self.assertIs(timeline_mock.await_args.kwargs.get("include_group"), True)
            joined_on = "\n".join(m["content"] for m in msgs_on)
            self.assertNotIn("未混入群聊消息", joined_on)

    async def test_group_builders_read_include_cross_messages(self):
        for builder, who in (
            (chatroom.build_aion_group_context, "aion"),
            (chatroom.build_connor_group_context, "connor"),
        ):
            with self.subTest(builder=builder.__name__):
                timeline_mock = AsyncMock(return_value=[])
                ps = self._context_patches(timeline_mock)
                with ps[0], ps[1], ps[2], ps[3], ps[4], ps[5], ps[6], ps[7]:
                    await builder("group-off", [])
                    self.assertEqual(timeline_mock.await_args.args[0], who)
                    self.assertEqual(timeline_mock.await_args.kwargs.get("room_id"), "group-off")
                    self.assertIs(timeline_mock.await_args.kwargs.get("include_private"), False)

                    timeline_mock.reset_mock()
                    await builder("group-on", [])
                    self.assertEqual(timeline_mock.await_args.args[0], who)
                    self.assertIsNone(timeline_mock.await_args.kwargs.get("room_id"))
                    self.assertIsNone(timeline_mock.await_args.kwargs.get("include_private"))

    async def test_minimal_room_table_without_column_defaults_to_true(self):
        import aiosqlite

        class _ConnCtx:
            def __init__(self, conn):
                self.conn = conn

            async def __aenter__(self):
                return self.conn

            async def __aexit__(self, exc_type, exc, tb):
                return False

        async with aiosqlite.connect(":memory:") as mem_db:
            await mem_db.execute("CREATE TABLE chatroom_rooms(id TEXT PRIMARY KEY, type TEXT)")
            await mem_db.execute("INSERT INTO chatroom_rooms(id, type) VALUES('legacy-1', 'connor_1v1')")
            await mem_db.commit()
            with patch.object(context_builder, "get_db", return_value=_ConnCtx(mem_db)):
                self.assertIs(await chatroom._load_room_include_cross_messages("legacy-1"), True)
                self.assertIs(await chatroom._load_room_include_cross_messages("missing"), True)


class ConversationsAndRoomsToggleApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await database.init_db()
        async with database.get_db() as db:
            await db.execute("DELETE FROM messages")
            await db.execute("DELETE FROM conversations")
            await db.execute("DELETE FROM chatroom_rooms")
            await db.commit()

    async def test_conversation_crud_defaults_and_toggles_include_group_messages(self):
        broadcast = AsyncMock()
        with patch.object(chat_routes.manager, "broadcast", new=broadcast):
            created_default = await chat_routes.create_conversation(chat_routes.ConvCreate(title="默认对话"))
            self.assertIs(created_default["include_group_messages"], True)

            created_off = await chat_routes.create_conversation(
                chat_routes.ConvCreate(title="纯私聊", include_group_messages=False)
            )
            self.assertIs(created_off["include_group_messages"], False)

            listed = await chat_routes.list_conversations()
            by_id = {c["id"]: c for c in listed}
            self.assertIs(by_id[created_default["id"]]["include_group_messages"], True)
            self.assertIs(by_id[created_off["id"]]["include_group_messages"], False)

            updated = await chat_routes.update_conversation(
                created_default["id"],
                chat_routes.ConvUpdate(include_group_messages=False),
            )
            self.assertTrue(updated["ok"])
            listed_after = await chat_routes.list_conversations()
            by_id_after = {c["id"]: c for c in listed_after}
            self.assertIs(by_id_after[created_default["id"]]["include_group_messages"], False)
            self.assertTrue(any(
                call.args and call.args[0].get("type") == "conv_updated"
                and call.args[0]["data"].get("include_group_messages") is False
                for call in broadcast.await_args_list
            ))

    async def test_regenerate_passes_include_group_from_conversation(self):
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO conversations(id, title, model, created_at, updated_at, include_group_messages) VALUES(?, ?, ?, ?, ?, ?)",
                ("conv-isolated", "纯私聊", "unit-model", 100.0, 100.0, 0),
            )
            await db.execute(
                "INSERT INTO messages(id, conv_id, role, content, created_at, attachments) VALUES(?, ?, ?, ?, ?, ?)",
                ("u-1", "conv-isolated", "user", "测试纯私聊", 101.0, "[]"),
            )
            await db.commit()

        fetch_mock = AsyncMock(return_value=[])

        async def fake_stream_ai(*args, **kwargs):
            yield "ok"

        patches = [
            patch("routes.chat.resolve_model_key", return_value="unit-model"),
            patch("routes.chat.resolve_model_transport_mode", return_value="buffered"),
            patch("routes.chat.fetch_merged_timeline", new=fetch_mock),
            patch("routes.chat.render_merged_timeline", return_value=[
                {"role": "user", "content": "测试纯私聊", "attachments": []}
            ]),
            patch("routes.chat.load_worldbook", return_value={}),
            patch("routes.chat._build_private_context_messages", new=AsyncMock(return_value=[])),
            patch("routes.chat.instant_digest", new=AsyncMock(return_value={
                "keywords": [], "topic": "", "is_search_needed": False, "status": "ok",
            })),
            patch("routes.chat.build_health_summary", new=AsyncMock(return_value="")),
            patch("routes.chat.build_surfacing_memories", new=AsyncMock(return_value=([], set()))),
            patch("routes.chat._build_recall_query", return_value="q"),
            patch("routes.chat.recall_memories", new=AsyncMock(return_value=([], []))),
            patch("routes.chat.stream_ai", new=fake_stream_ai),
            patch("routes.chat.process_schedule_commands", new=AsyncMock(side_effect=lambda text, *a, **k: text)),
            patch("routes.chat._process_home_commands", new=AsyncMock(side_effect=lambda text: text)),
            patch("routes.chat.handle_luckin_commands", new=AsyncMock(side_effect=lambda text: (text, []))),
            patch("routes.chat._process_wish_commands", new=AsyncMock(side_effect=lambda text, **k: text)),
            patch("routes.chat._extract_reply_image_attachments", side_effect=lambda text: (text, [])),
            patch("routes.chat.luckin_payment_attachments", return_value=[]),
            patch("routes.chat.with_band_vibration_attachment", new=AsyncMock(side_effect=lambda _id, attachments: attachments)),
            patch("routes.chat.export_conversation", new=AsyncMock()),
            patch.object(chat_routes.manager, "broadcast", new=AsyncMock()),
            patch.object(chat_routes.manager, "set_tts_fallback", new=Mock()),
        ]
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            resp = await chat_routes.regenerate_message("conv-isolated", context_limit=10)
            async for _ in resp.body_iterator:
                pass

        fetch_mock.assert_awaited_once()
        self.assertIs(fetch_mock.await_args.kwargs.get("include_group"), False)
        self.assertEqual(fetch_mock.await_args.kwargs.get("conv_id"), "conv-isolated")

    async def test_chatroom_room_crud_and_settings_persist_include_cross_messages(self):
        broadcast = AsyncMock()
        synced = AsyncMock()
        with (
            patch.object(chatroom_routes.manager, "broadcast", new=broadcast),
            patch.object(chatroom_routes, "broadcast_synced", new=synced),
            patch.object(chatroom_routes, "load_chatroom_config", return_value={
                "context_limit": 30,
                "ai_chat_rounds": 1,
                "aion_model": "m1",
                "connor_model": "m2",
                "tts_enabled": False,
                "tts_aion_voice": "v1",
                "tts_connor_voice": "v2",
                "reply_order": "random",
                "ambient_voice_enabled": False,
                "ambient_min_minutes": 10,
                "ambient_max_minutes": 30,
            }),
            patch.object(chatroom_routes, "save_chatroom_config"),
        ):
            created_priv = await chatroom_routes.create_room(
                chatroom_routes.RoomCreate(title="副私聊", type="connor_1v1")
            )
            self.assertIs(created_priv["include_cross_messages"], True)

            created_group = await chatroom_routes.create_room(
                chatroom_routes.RoomCreate(title="独立群", type="group", include_cross_messages=False)
            )
            self.assertIs(created_group["include_cross_messages"], False)

            fetched_priv = await chatroom_routes.get_room(created_priv["id"])
            self.assertIs(fetched_priv["include_cross_messages"], True)
            fetched_group = await chatroom_routes.get_room(created_group["id"])
            self.assertIs(fetched_group["include_cross_messages"], False)

            rooms = await chatroom_routes.list_rooms()
            by_id = {r["id"]: r for r in rooms}
            self.assertIs(by_id[created_priv["id"]]["include_cross_messages"], True)
            self.assertIs(by_id[created_group["id"]]["include_cross_messages"], False)

            settings_res = await chatroom_routes.patch_room_settings(
                created_priv["id"],
                chatroom_routes.ChatroomSettingsUpdate(include_cross_messages=False),
            )
            self.assertIs(settings_res["room"]["include_cross_messages"], False)

            got_settings = await chatroom_routes.get_room_settings(created_priv["id"])
            self.assertIs(got_settings["room"]["include_cross_messages"], False)

            updated_group = await chatroom_routes.update_room(
                created_group["id"],
                chatroom_routes.RoomUpdate(include_cross_messages=True),
            )
            self.assertTrue(updated_group["ok"])
            fetched_after = await chatroom_routes.get_room(created_group["id"])
            self.assertIs(fetched_after["include_cross_messages"], True)


if __name__ == "__main__":
    unittest.main()
