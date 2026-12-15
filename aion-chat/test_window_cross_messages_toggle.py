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


class AutonomyContextWindowToggleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await database.init_db()
        async with database.get_db() as db:
            await db.execute("DELETE FROM messages")
            await db.execute("DELETE FROM conversations")
            await db.execute("DELETE FROM chatroom_messages")
            await db.execute("DELETE FROM chatroom_rooms")
            await db.execute("DELETE FROM peer_dm_exchanges")

            await db.execute(
                "INSERT INTO conversations(id, title, model, created_at, updated_at, include_group_messages, include_peer_dm) VALUES(?, ?, ?, ?, ?, ?, ?)",
                ("conv-old", "旧私聊", "m", 100.0, 100.0, 1, 1),
            )
            await db.execute(
                "INSERT INTO conversations(id, title, model, created_at, updated_at, include_group_messages, include_peer_dm) VALUES(?, ?, ?, ?, ?, ?, ?)",
                ("conv-latest", "最新私聊", "m", 200.0, 200.0, 0, 0),
            )
            await db.execute(
                "INSERT INTO messages(id, conv_id, role, content, created_at) VALUES(?, ?, ?, ?, ?)",
                ("m-old", "conv-old", "user", "来自旧私聊", 200.0),
            )
            await db.execute(
                "INSERT INTO messages(id, conv_id, role, content, created_at) VALUES(?, ?, ?, ?, ?)",
                ("m-latest", "conv-latest", "user", "来自最新私聊", 201.0),
            )

            await db.execute(
                "INSERT INTO chatroom_rooms(id, title, type, context_minutes, include_cross_messages, include_peer_dm, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                ("connor-off", "副私聊关", "connor_1v1", 30, 0, 0, 100.0, 100.0),
            )
            await db.execute(
                "INSERT INTO chatroom_rooms(id, title, type, context_minutes, include_cross_messages, include_peer_dm, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                ("connor-on", "副私聊开", "connor_1v1", 30, 1, 1, 101.0, 101.0),
            )
            await db.execute(
                "INSERT INTO chatroom_rooms(id, title, type, context_minutes, include_cross_messages, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
                ("group-off", "群聊关", "group", 30, 0, 102.0, 102.0),
            )
            await db.execute(
                "INSERT INTO chatroom_rooms(id, title, type, context_minutes, include_cross_messages, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
                ("group-on", "群聊开", "group", 30, 1, 103.0, 103.0),
            )

            await db.execute(
                "INSERT INTO chatroom_messages(id, room_id, sender, content, created_at) VALUES(?, ?, ?, ?, ?)",
                ("m-c-off", "connor-off", "user", "来自副私聊关", 202.0),
            )
            await db.execute(
                "INSERT INTO chatroom_messages(id, room_id, sender, content, created_at) VALUES(?, ?, ?, ?, ?)",
                ("m-c-on", "connor-on", "user", "来自副私聊开", 203.0),
            )
            await db.execute(
                "INSERT INTO chatroom_messages(id, room_id, sender, content, created_at) VALUES(?, ?, ?, ?, ?)",
                ("m-g-off", "group-off", "user", "来自群聊关", 204.0),
            )
            await db.execute(
                "INSERT INTO chatroom_messages(id, room_id, sender, content, created_at) VALUES(?, ?, ?, ?, ?)",
                ("m-g-on", "group-on", "user", "来自群聊开", 205.0),
            )
            import json
            open_msgs = json.dumps([
                {"id": "auto-pdm-1", "sender": "aion", "content": "闲时开门Aion", "created_at": 206.0},
                {"id": "auto-pdm-2", "sender": "connor", "content": "闲时开门Connor", "created_at": 207.0},
            ], ensure_ascii=False)
            await db.execute(
                "INSERT INTO peer_dm_exchanges(id, opener, mode, sign, state, messages_json, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                ("auto-ex-open", "aion", "open", "", "done", open_msgs, 206.0, 207.0),
            )
            await db.execute(
                "INSERT INTO peer_dm_exchanges(id, opener, mode, sign, state, messages_json, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                ("auto-ex-closed", "connor", "closed", "闲时保密", "done", "[]", 208.0, 208.0),
            )
            await db.commit()

    def _autonomy_patches(self):
        import autonomy

        stack = ExitStack()
        stack.enter_context(patch.object(autonomy, "load_worldbook", return_value={
            "ai_name": "Sol", "user_name": "Mira",
            "ai_persona": "AI persona", "user_persona": "User profile",
        }))
        stack.enter_context(patch.object(autonomy, "_names", return_value=("Mira", "Sol", "Nova")))
        stack.enter_context(patch.object(chatroom, "_read_connor_persona", return_value="Connor persona"))
        return autonomy, stack

    async def test_aion_private_respects_include_group_messages(self):
        autonomy, stack = self._autonomy_patches()
        with stack:
            with patch.object(autonomy.manager, "get_aion_last_active", return_value="private"):
                msgs_off = await autonomy._actor_context("aion", limit=20)
                joined_off = "\n".join(m["content"] for m in msgs_off)
                self.assertIn("来自最新私聊", joined_off)
                self.assertNotIn("来自旧私聊", joined_off)
                self.assertNotIn("来自群聊", joined_off)

                async with database.get_db() as db:
                    await db.execute(
                        "UPDATE conversations SET include_group_messages=1 WHERE id='conv-latest'"
                    )
                    await db.commit()

                msgs_on = await autonomy._actor_context("aion", limit=20)
                joined_on = "\n".join(m["content"] for m in msgs_on)
                self.assertIn("来自最新私聊", joined_on)
                self.assertIn("来自群聊开", joined_on)

    async def test_aion_group_respects_include_cross_messages(self):
        autonomy, stack = self._autonomy_patches()
        with stack:
            with patch.object(autonomy.manager, "get_aion_last_active", return_value="chatroom:group-off"):
                msgs_off = await autonomy._actor_context("aion", limit=20)
                joined_off = "\n".join(m["content"] for m in msgs_off)
                self.assertIn("来自群聊关", joined_off)
                self.assertNotIn("来自最新私聊", joined_off)
                self.assertNotIn("来自旧私聊", joined_off)
                self.assertNotIn("来自群聊开", joined_off)

    async def test_connor_1v1_and_group_respect_include_cross_messages(self):
        autonomy, stack = self._autonomy_patches()
        with stack:
            with patch.object(autonomy.manager, "get_connor_last_active", return_value="connor-off"):
                msgs_off = await autonomy._actor_context("connor", limit=20)
                joined_off = "\n".join(m["content"] for m in msgs_off)
                self.assertIn("来自副私聊关", joined_off)
                self.assertNotIn("来自群聊", joined_off)

            with patch.object(autonomy.manager, "get_connor_last_active", return_value="connor-on"):
                msgs_on = await autonomy._actor_context("connor", limit=20)
                joined_on = "\n".join(m["content"] for m in msgs_on)
                self.assertIn("来自副私聊开", joined_on)
                self.assertIn("来自群聊开", joined_on)

            with patch.object(autonomy.manager, "get_connor_last_active", return_value="group-off"):
                msgs_group_off = await autonomy._actor_context("connor", limit=20)
                joined_group_off = "\n".join(m["content"] for m in msgs_group_off)
                self.assertIn("来自群聊关", joined_group_off)
                self.assertNotIn("来自副私聊", joined_group_off)
                self.assertNotIn("来自群聊开", joined_group_off)

    async def test_autonomy_private_four_combinations_and_group_peer_dm(self):
        autonomy, stack = self._autonomy_patches()
        cases = [
            (1, 1, True, True),
            (1, 0, True, False),
            (0, 1, False, True),
            (0, 0, False, False),
        ]
        with stack:
            for inc_group, inc_peer, exp_group, exp_peer in cases:
                with self.subTest(actor="aion", inc_group=inc_group, inc_peer=inc_peer):
                    async with database.get_db() as db:
                        await db.execute(
                            "UPDATE conversations SET include_group_messages=?, include_peer_dm=? WHERE id='conv-latest'",
                            (inc_group, inc_peer),
                        )
                        await db.commit()
                    with patch.object(autonomy.manager, "get_aion_last_active", return_value="private"):
                        msgs = await autonomy._actor_context("aion", limit=20)
                    joined = "\n".join(m["content"] for m in msgs)
                    self.assertIn("来自最新私聊", joined)
                    self.assertEqual("来自群聊开" in joined, exp_group)
                    self.assertEqual("闲时开门Aion" in joined, exp_peer)
                    self.assertEqual("闲时开门Connor" in joined, exp_peer)
                    self.assertNotIn("闲时保密", joined)

                with self.subTest(actor="connor", inc_group=inc_group, inc_peer=inc_peer):
                    async with database.get_db() as db:
                        await db.execute(
                            "UPDATE chatroom_rooms SET include_cross_messages=?, include_peer_dm=? WHERE id='connor-on'",
                            (inc_group, inc_peer),
                        )
                        await db.commit()
                    with patch.object(autonomy.manager, "get_connor_last_active", return_value="connor-on"):
                        msgs = await autonomy._actor_context("connor", limit=20)
                    joined = "\n".join(m["content"] for m in msgs)
                    self.assertIn("来自副私聊开", joined)
                    self.assertEqual("来自群聊开" in joined, exp_group)
                    self.assertEqual("闲时开门Aion" in joined, exp_peer)
                    self.assertEqual("闲时开门Connor" in joined, exp_peer)
                    self.assertNotIn("闲时保密", joined)

            with patch.object(autonomy.manager, "get_aion_last_active", return_value="chatroom:group-off"):
                joined = "\n".join(m["content"] for m in await autonomy._actor_context("aion", limit=20))
                self.assertIn("来自群聊关", joined)
                self.assertNotIn("闲时开门", joined)

            with patch.object(autonomy.manager, "get_aion_last_active", return_value="chatroom:group-on"):
                joined = "\n".join(m["content"] for m in await autonomy._actor_context("aion", limit=20))
                self.assertIn("来自群聊开", joined)
                self.assertIn("闲时开门Aion", joined)

            with patch.object(autonomy.manager, "get_connor_last_active", return_value="group-off"):
                joined = "\n".join(m["content"] for m in await autonomy._actor_context("connor", limit=20))
                self.assertIn("来自群聊关", joined)
                self.assertNotIn("闲时开门", joined)

            with patch.object(autonomy.manager, "get_connor_last_active", return_value="group-on"):
                joined = "\n".join(m["content"] for m in await autonomy._actor_context("connor", limit=20))
                self.assertIn("来自群聊开", joined)
                self.assertIn("闲时开门Connor", joined)


class IndependentPeerDmToggleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await database.init_db()
        async with database.get_db() as db:
            for table in (
                "messages",
                "conversations",
                "chatroom_messages",
                "chatroom_rooms",
                "peer_dm_exchanges",
            ):
                await db.execute(f"DELETE FROM {table}")

            await db.execute(
                "INSERT INTO conversations(id, title, model, created_at, updated_at, include_group_messages, include_peer_dm) VALUES(?, ?, ?, ?, ?, ?, ?)",
                ("conv-1", "主私聊1", "unit-model", 100.0, 100.0, 1, 1),
            )
            await db.execute(
                "INSERT INTO messages(id, conv_id, role, content, created_at, attachments) VALUES(?, ?, ?, ?, ?, ?)",
                ("m-a1", "conv-1", "user", "主私聊1原文", 200.0, "[]"),
            )

            await db.execute(
                "INSERT INTO chatroom_rooms(id, title, type, context_minutes, include_cross_messages, include_peer_dm, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                ("connor-1", "副私聊1", "connor_1v1", 30, 1, 1, 100.0, 100.0),
            )
            await db.execute(
                "INSERT INTO chatroom_rooms(id, title, type, context_minutes, include_cross_messages, include_peer_dm, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                ("group-1", "家庭群聊1", "group", 30, 1, 1, 101.0, 101.0),
            )
            await db.execute(
                "INSERT INTO chatroom_messages(id, room_id, sender, content, created_at) VALUES(?, ?, ?, ?, ?)",
                ("m-c1", "connor-1", "user", "副私聊1原文", 201.0),
            )
            await db.execute(
                "INSERT INTO chatroom_messages(id, room_id, sender, content, created_at) VALUES(?, ?, ?, ?, ?)",
                ("m-g1", "group-1", "user", "群聊1原文", 202.0),
            )

            import json
            open_msgs = json.dumps([
                {"id": "pdm-1", "sender": "aion", "content": "双人开门Aion", "created_at": 203.0},
                {"id": "pdm-2", "sender": "connor", "content": "双人开门Connor", "created_at": 204.0},
            ], ensure_ascii=False)
            await db.execute(
                "INSERT INTO peer_dm_exchanges(id, opener, mode, sign, state, messages_json, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                ("ex-open", "aion", "open", "", "done", open_msgs, 203.0, 204.0),
            )
            await db.execute(
                "INSERT INTO peer_dm_exchanges(id, opener, mode, sign, state, messages_json, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                ("ex-closed", "connor", "closed", "保密", "done", "[]", 205.0, 205.0),
            )
            await db.commit()

    async def test_legacy_migration_inherits_group_toggle_and_is_idempotent(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            legacy_db = Path(tmp) / "legacy.db"
            async with database.connect_db(legacy_db) as db:
                await db.execute("""
                    CREATE TABLE conversations (
                        id TEXT PRIMARY KEY,
                        title TEXT NOT NULL,
                        model TEXT NOT NULL DEFAULT 'gemini-3-flash',
                        include_group_messages INTEGER NOT NULL DEFAULT 1,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    )
                """)
                await db.execute("""
                    CREATE TABLE chatroom_rooms (
                        id TEXT PRIMARY KEY,
                        title TEXT NOT NULL,
                        type TEXT NOT NULL DEFAULT 'group',
                        context_minutes INTEGER DEFAULT 30,
                        ai_chat_rounds INTEGER DEFAULT 3,
                        include_cross_messages INTEGER NOT NULL DEFAULT 1,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    )
                """)
                await db.execute(
                    "INSERT INTO conversations(id, title, model, include_group_messages, created_at, updated_at) VALUES('c-on', '开', 'm', 1, 1, 1)"
                )
                await db.execute(
                    "INSERT INTO conversations(id, title, model, include_group_messages, created_at, updated_at) VALUES('c-off', '关', 'm', 0, 1, 1)"
                )
                await db.execute(
                    "INSERT INTO chatroom_rooms(id, title, type, include_cross_messages, created_at, updated_at) VALUES('r-on', '开', 'connor_1v1', 1, 1, 1)"
                )
                await db.execute(
                    "INSERT INTO chatroom_rooms(id, title, type, include_cross_messages, created_at, updated_at) VALUES('r-off', '关', 'connor_1v1', 0, 1, 1)"
                )
                await db.commit()

            with patch.object(database, "DB_PATH", legacy_db):
                await database.init_db()
                async with database.connect_db(legacy_db) as db:
                    conv_rows = dict(await db.execute_fetchall(
                        "SELECT id, include_peer_dm FROM conversations"
                    ))
                    room_rows = dict(await db.execute_fetchall(
                        "SELECT id, include_peer_dm FROM chatroom_rooms"
                    ))
                    self.assertEqual(conv_rows, {"c-on": 1, "c-off": 0})
                    self.assertEqual(room_rows, {"r-on": 1, "r-off": 0})

                    # 用户后续独立修改后，再次 init_db() 不应覆盖。
                    await db.execute("UPDATE conversations SET include_peer_dm=0 WHERE id='c-on'")
                    await db.execute("UPDATE conversations SET include_peer_dm=1 WHERE id='c-off'")
                    await db.execute("UPDATE chatroom_rooms SET include_peer_dm=0 WHERE id='r-on'")
                    await db.execute("UPDATE chatroom_rooms SET include_peer_dm=1 WHERE id='r-off'")
                    await db.commit()

                await database.init_db()
                async with database.connect_db(legacy_db) as db:
                    conv_after = dict(await db.execute_fetchall(
                        "SELECT id, include_peer_dm FROM conversations"
                    ))
                    room_after = dict(await db.execute_fetchall(
                        "SELECT id, include_peer_dm FROM chatroom_rooms"
                    ))
                    self.assertEqual(conv_after, {"c-on": 0, "c-off": 1})
                    self.assertEqual(room_after, {"r-on": 0, "r-off": 1})

    async def test_four_combinations_for_aion_and_connor_timelines(self):
        cases = [
            (True, True, True, True),
            (True, False, True, False),
            (False, True, False, True),
            (False, False, False, False),
        ]
        for inc_group, inc_peer, expect_group, expect_peer in cases:
            with self.subTest(who="aion", inc_group=inc_group, inc_peer=inc_peer):
                rows = await context_builder.fetch_merged_timeline(
                    "aion",
                    limit=20,
                    conv_id="conv-1",
                    include_group=inc_group,
                    include_peer_dm=inc_peer,
                )
                contents = [r["content"] for r in rows]
                self.assertIn("主私聊1原文", contents)
                self.assertEqual("群聊1原文" in contents, expect_group)
                self.assertEqual("双人开门Aion" in contents, expect_peer)
                self.assertEqual("双人开门Connor" in contents, expect_peer)
                self.assertNotIn("保密", str(rows))

            with self.subTest(who="connor", inc_group=inc_group, inc_peer=inc_peer):
                rows = await context_builder.fetch_merged_timeline(
                    "connor",
                    limit=20,
                    connor_room_id="connor-1",
                    include_group=inc_group,
                    include_peer_dm=inc_peer,
                )
                contents = [r["content"] for r in rows]
                self.assertIn("副私聊1原文", contents)
                self.assertEqual("群聊1原文" in contents, expect_group)
                self.assertEqual("双人开门Aion" in contents, expect_peer)
                self.assertEqual("双人开门Connor" in contents, expect_peer)
                self.assertNotIn("保密", str(rows))

    async def test_connor_1v1_reads_independent_flags_and_notes(self):
        cases = [
            (1, 1, True, True, "混合了私聊、群聊和双人开门聊天"),
            (1, 0, True, False, "未混入双人开门聊天"),
            (0, 1, False, True, "仅包含本次私聊与双人开门聊天，未混入群聊消息"),
            (0, 0, False, False, "未混入群聊消息与双人开门聊天"),
        ]
        for db_group, db_peer, exp_group, exp_peer, note_snippet in cases:
            with self.subTest(db_group=db_group, db_peer=db_peer):
                async with database.get_db() as db:
                    await db.execute(
                        "UPDATE chatroom_rooms SET include_cross_messages=?, include_peer_dm=? WHERE id='connor-1'",
                        (db_group, db_peer),
                    )
                    await db.commit()
                timeline_mock = AsyncMock(return_value=[])
                with (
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
                ):
                    msgs, _ = await chatroom.build_connor_1v1_context("connor-1", [])
                self.assertIs(timeline_mock.await_args.kwargs.get("include_group"), exp_group)
                self.assertIs(timeline_mock.await_args.kwargs.get("include_peer_dm"), exp_peer)
                self.assertIn(note_snippet, "\n".join(m["content"] for m in msgs))

    async def test_aion_private_entrypoints_pass_independent_flags(self):
        async def fake_stream_ai(*args, **kwargs):
            yield "ok"

        for inc_group, inc_peer in ((True, False), (False, True)):
            async with database.get_db() as db:
                await db.execute(
                    "UPDATE conversations SET include_group_messages=?, include_peer_dm=? WHERE id='conv-1'",
                    (int(inc_group), int(inc_peer)),
                )
                await db.commit()

            for entry in ("send", "voice_call", "edit_resend", "regenerate"):
                with self.subTest(entry=entry, inc_group=inc_group, inc_peer=inc_peer):
                    fetch_mock = AsyncMock(return_value=[])
                    patches = [
                        patch("routes.chat.resolve_model_key", return_value="unit-model"),
                        patch("routes.chat.resolve_model_transport_mode", return_value="buffered"),
                        patch("routes.chat.fetch_merged_timeline", new=fetch_mock),
                        patch("routes.chat.render_merged_timeline", return_value=[
                            {"role": "user", "content": "测试消息", "attachments": []}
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
                        patch("routes.chat.record_aion_private_active", new=AsyncMock()),
                        patch.object(chat_routes.manager, "broadcast", new=AsyncMock()),
                        patch.object(chat_routes.manager, "set_tts_fallback", new=Mock()),
                    ]
                    with ExitStack() as stack:
                        for item in patches:
                            stack.enter_context(item)
                        if entry == "send":
                            resp = await chat_routes.send_message(
                                "conv-1",
                                chat_routes.MsgCreate(content="普通发送", context_limit=10),
                            )
                        elif entry == "voice_call":
                            resp = await chat_routes.send_message(
                                "conv-1",
                                chat_routes.MsgCreate(content="语音通话发送", context_limit=10, voice_call=True),
                            )
                        elif entry == "edit_resend":
                            resp = await chat_routes.edit_resend_message(
                                "m-a1",
                                chat_routes.MsgEditResend(content="编辑重发", context_limit=10),
                            )
                        else:
                            resp = await chat_routes.regenerate_message("conv-1", context_limit=10)
                        async for _ in resp.body_iterator:
                            pass

                    fetch_mock.assert_awaited_once()
                    self.assertIs(fetch_mock.await_args.kwargs.get("include_group"), inc_group)
                    self.assertIs(fetch_mock.await_args.kwargs.get("include_peer_dm"), inc_peer)

    async def test_crud_and_sync_persist_include_peer_dm_independently(self):
        broadcast = AsyncMock()
        with (
            patch.object(chat_routes.manager, "broadcast", new=broadcast),
            patch.object(chatroom_routes.manager, "broadcast", new=broadcast),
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
            conv = await chat_routes.create_conversation(chat_routes.ConvCreate(title="新私聊"))
            self.assertIs(conv["include_group_messages"], True)
            self.assertIs(conv["include_peer_dm"], True)

            await chat_routes.update_conversation(conv["id"], chat_routes.ConvUpdate(include_peer_dm=False))
            convs = {c["id"]: c for c in await chat_routes.list_conversations()}
            self.assertIs(convs[conv["id"]]["include_group_messages"], True)
            self.assertIs(convs[conv["id"]]["include_peer_dm"], False)

            room = await chatroom_routes.create_room(chatroom_routes.RoomCreate(title="Lumi私聊", type="connor_1v1"))
            self.assertIs(room["include_cross_messages"], True)
            self.assertIs(room["include_peer_dm"], True)

            res = await chatroom_routes.patch_room_settings(
                room["id"],
                chatroom_routes.ChatroomSettingsUpdate(include_cross_messages=False, include_peer_dm=True),
            )
            self.assertIs(res["room"]["include_cross_messages"], False)
            self.assertIs(res["room"]["include_peer_dm"], True)

            got = await chatroom_routes.get_room_settings(room["id"])
            self.assertIs(got["room"]["include_cross_messages"], False)
            self.assertIs(got["room"]["include_peer_dm"], True)

            await chatroom_routes.update_room(room["id"], chatroom_routes.RoomUpdate(include_peer_dm=False))
            got_room = await chatroom_routes.get_room(room["id"])
            self.assertIs(got_room["include_cross_messages"], False)
            self.assertIs(got_room["include_peer_dm"], False)


if __name__ == "__main__":
    unittest.main()
