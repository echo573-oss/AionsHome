"""小剧场重新生成多版本（swipes）：保留版本、左右翻、发送后锁定、旧库迁移。"""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

LEGACY_SCHEMA = """
CREATE TABLE theater_conversations (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, persona_id TEXT,
    model TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE theater_messages (
    id TEXT PRIMARY KEY, conv_id TEXT NOT NULL, role TEXT NOT NULL,
    content TEXT NOT NULL, created_at REAL NOT NULL,
    attachments TEXT DEFAULT '[]', reasoning_content TEXT DEFAULT ''
);
INSERT INTO theater_conversations VALUES ('tc', 't', '', 'm', 1, 1);
INSERT INTO theater_messages (id, conv_id, role, content, created_at) VALUES ('u1', 'tc', 'user', 'hello', 2);
INSERT INTO theater_messages (id, conv_id, role, content, created_at, reasoning_content)
    VALUES ('a1', 'tc', 'assistant', 'v1 text', 3, 'think1');
"""


async def _drain(response):
    body = ""
    async for chunk in response.body_iterator:
        body += chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk
    return body


class TheaterSwipeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import database
        from routes import theater as route
        self.database, self.route = database, route
        self.td = tempfile.TemporaryDirectory()
        root = Path(self.td.name)
        self.db_path = root / "chat.db"
        conn = sqlite3.connect(self.db_path)
        conn.executescript(LEGACY_SCHEMA)
        # 迁移后的列（真实环境由 init_db 补上）
        conn.execute("ALTER TABLE theater_messages ADD COLUMN variants TEXT DEFAULT ''")
        conn.execute("ALTER TABLE theater_messages ADD COLUMN variant_index INTEGER DEFAULT 0")
        conn.execute("ALTER TABLE theater_messages ADD COLUMN lore_hits TEXT DEFAULT ''")
        conn.commit()
        conn.close()
        self.cache = root / "tts"
        self.cache.mkdir()
        self._old = (database.DB_PATH, route.THEATER_TTS_CACHE_DIR)
        database.DB_PATH = self.db_path
        route.THEATER_TTS_CACHE_DIR = self.cache
        self.replies = iter(["v2 text", "v3 text", "v4 text"])
        self.histories = []

        async def fake_stream_ai(history, model, usage_meta, **kwargs):
            self.histories.append(history)
            yield next(self.replies)

        self.patches = [
            patch.object(route, "stream_ai", new=fake_stream_ai),
            patch.object(route, "_load_personas", return_value=[]),
            patch.object(route.manager, "broadcast", new=AsyncMock()),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.database.DB_PATH, self.route.THEATER_TTS_CACHE_DIR = self._old
        self.td.cleanup()

    async def _regen(self, msg_id="a1"):
        req = self.route.TheaterRegenerateRequest(message_id=msg_id, model="m2", persona_id="")
        return await _drain(await self.route.regenerate_message("tc", body=req, context_limit=20))

    async def _messages(self):
        return await self.route.list_messages("tc", limit=50, before=None)

    async def test_versions_accumulate_and_switch_changes_context(self):
        await self._regen()
        await self._regen()
        msgs = await self._messages()
        a1 = msgs[-1]
        self.assertEqual((a1["content"], a1["variant_count"], a1["variant_index"]), ("v3 text", 3, 2))
        self.assertNotIn("variants", a1)
        # 重新生成的上下文只含这条之前的消息，不包含旧回复
        self.assertEqual([h["content"] for h in self.histories[0]], ["hello"])

        res = await self.route.select_message_variant("a1", self.route.VariantSelect(index=0))
        self.assertEqual((res["content"], res["reasoning_content"], res["variant_index"]), ("v1 text", "think1", 0))
        res = await self.route.select_message_variant("a1", self.route.VariantSelect(index=1))
        self.assertEqual(res["content"], "v2 text")
        # 持久化：重新读取仍是第 2 版
        self.assertEqual((await self._messages())[-1]["content"], "v2 text")

        with self.assertRaises(HTTPException) as ctx:
            await self.route.select_message_variant("a1", self.route.VariantSelect(index=5))
        self.assertEqual(ctx.exception.status_code, 400)

    async def test_send_after_reply_locks_shown_version(self):
        await self._regen()
        await self.route.select_message_variant("a1", self.route.VariantSelect(index=0))
        conn = sqlite3.connect(self.db_path)
        conn.execute("INSERT INTO theater_messages (id, conv_id, role, content, created_at) VALUES ('u2','tc','user','next',4)")
        conn.commit()
        conn.close()
        with self.assertRaises(HTTPException) as ctx:
            await self.route.select_message_variant("a1", self.route.VariantSelect(index=1))
        self.assertEqual(ctx.exception.status_code, 409)
        # 发送时用的上下文就是当前显示的版本（content 列）
        conn = sqlite3.connect(self.db_path)
        rows = conn.execute("SELECT content FROM theater_messages WHERE conv_id='tc' AND role IN ('user','assistant') ORDER BY created_at").fetchall()
        conn.close()
        self.assertEqual([r[0] for r in rows], ["hello", "v1 text", "next"])

    async def test_edit_updates_current_version(self):
        await self._regen()
        await self.route.select_message_variant("a1", self.route.VariantSelect(index=0))
        await self.route.update_message("a1", self.route.MsgUpdate(content="v1 edited"))
        res = await self.route.select_message_variant("a1", self.route.VariantSelect(index=1))
        self.assertEqual(res["content"], "v2 text")
        res = await self.route.select_message_variant("a1", self.route.VariantSelect(index=0))
        self.assertEqual(res["content"], "v1 edited")

    async def test_legacy_message_lists_as_single_version(self):
        msgs = await self._messages()
        self.assertEqual((msgs[-1]["variant_count"], msgs[-1]["variant_index"]), (1, 0))
        res = await self.route.select_message_variant("a1", self.route.VariantSelect(index=0))
        self.assertEqual(res["content"], "v1 text")


class TheaterSwipeMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_init_db_adds_columns_idempotently(self):
        import database
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "chat.db"
            conn = sqlite3.connect(db_path)
            conn.executescript(LEGACY_SCHEMA)
            conn.commit()
            conn.close()
            old = database.DB_PATH
            database.DB_PATH = db_path
            try:
                await database.init_db()
                await database.init_db()
            finally:
                database.DB_PATH = old
            conn = sqlite3.connect(db_path)
            cols = [r[1] for r in conn.execute("PRAGMA table_info(theater_messages)")]
            row = conn.execute("SELECT content, variants, variant_index FROM theater_messages WHERE id='a1'").fetchone()
            conn.close()
            self.assertIn("variants", cols)
            self.assertIn("variant_index", cols)
            self.assertEqual(row, ("v1 text", "", 0))


if __name__ == "__main__":
    unittest.main()
