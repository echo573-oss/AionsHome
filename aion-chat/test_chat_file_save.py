import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from test_private_sync import FrameSink

from fastapi import HTTPException

import config
import database
from routes import files


class ChatFileSaveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.chats = root / "chats"
        self.chats.mkdir()
        self.enterContext(patch.object(database, "DB_PATH", root / "chat.db"))
        self.enterContext(patch.object(files, "CHATS_DIR", self.chats))
        self.enterContext(patch.object(config, "INDEX_PATH", self.chats / "_index.json"))
        self.enterContext(patch.object(files, "load_worldbook", return_value={"user_name": "你", "ai_name": "AI"}))
        self.socket = FrameSink()
        self.enterContext(patch.object(files.manager, "active", [self.socket]))
        await database.init_db()
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO conversations(id,title,model,created_at,updated_at) VALUES ('known','原对话','original',1,1)"
            )
            await db.execute(
                "INSERT INTO messages(id,conv_id,role,content,created_at) VALUES ('original','known','user','原消息',1700000000)"
            )
            await db.execute(
                "INSERT INTO messages(id,conv_id,role,content,created_at) VALUES ('camera','known','cam_log','后台记录',1700000001)"
            )
            await db.commit()
        await files.export_conversation("known")
        self.filename = config.load_file_index()["known"]
        self.original = (self.chats / self.filename).read_bytes()

    async def messages(self):
        async with database.get_db() as db:
            return await (await db.execute("SELECT role,content FROM messages ORDER BY created_at")).fetchall()

    def assert_file_unchanged(self):
        self.assertEqual((self.chats / self.filename).read_bytes(), self.original)
        self.assertEqual(config.load_file_index(), {"known": self.filename})
        self.assertFalse(self.socket.frames)

    async def test_unrecognized_markdown_does_not_replace_conversation(self):
        for content in (
            "# 标题\n正文没有消息",
            "# 标题\n### 你 · 不是日期\n错误消息\n### AI · 2026-11-18 12:34:56\n有效消息",
            "> ID: other\n### 你 · 2026-11-18 12:34:56\n这不是本对话",
        ):
            with self.subTest(content=content), self.assertRaises(HTTPException) as err:
                await files.save_chat_file("known", files.FileContent(content=content))
            self.assertEqual(err.exception.status_code, 422)
        self.assertEqual(await self.messages(), [("user", "原消息"), ("cam_log", "后台记录")])
        self.assert_file_unchanged()

    async def test_unknown_conversation_cannot_create_a_file(self):
        with self.assertRaises(HTTPException) as err:
            await files.save_chat_file("missing", files.FileContent(content="### 你 · 2026-11-18 12:34:56\n正文"))
        self.assertEqual(err.exception.status_code, 404)
        self.assertEqual(list(self.chats.glob("*.md")), [self.chats / self.filename])
        self.assert_file_unchanged()

    async def test_file_paths_are_confined_to_chat_directory(self):
        self.assertIsNone(files._chat_file_path(str(self.chats.parent / "other.md")))
        self.assertEqual(files._chat_file_path(self.filename), self.chats / self.filename)

    async def test_titleless_edit_reuses_file_and_preserves_hidden_rows(self):
        content = "### 你 · 2026-11-18 12:34:56\n改后的消息\n"
        response = await files.save_chat_file("known", files.FileContent(content=content))
        self.assertTrue(response["ok"])
        self.assertEqual(config.load_file_index(), {"known": self.filename})
        self.assertEqual((self.chats / self.filename).read_text(encoding="utf-8"), content)
        self.assertEqual(await self.messages(), [("cam_log", "后台记录"), ("user", "改后的消息")])

    async def test_write_failure_does_not_commit_message_replacement(self):
        content = "### 你 · 2026-11-18 12:34:56\n改后的消息\n"
        with patch.object(files, "_replace_chat_file", side_effect=PermissionError), self.assertRaises(PermissionError):
            await files.save_chat_file("known", files.FileContent(content=content))
        self.assertEqual(await self.messages(), [("user", "原消息"), ("cam_log", "后台记录")])
        self.assert_file_unchanged()
