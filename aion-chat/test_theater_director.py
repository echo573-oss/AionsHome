"""小剧场 · 导演便签（Author's Note）单元测试与路由集成测试。"""

import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import config
import theater_director as td
import theater_presets as tp


SCHEMA_WITH_PRESET = """
CREATE TABLE theater_conversations (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, persona_id TEXT,
    model TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
    lorebook_ids TEXT DEFAULT '[]', preset_id TEXT DEFAULT ''
);
CREATE TABLE theater_messages (
    id TEXT PRIMARY KEY, conv_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL,
    created_at REAL NOT NULL, attachments TEXT DEFAULT '[]', reasoning_content TEXT DEFAULT '',
    variants TEXT DEFAULT '', variant_index INTEGER DEFAULT 0, lore_hits TEXT DEFAULT ''
);
"""


class DirectorModuleTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.saved_data_dir = config.DATA_DIR
        config.DATA_DIR = self.root
        self.assertTrue(str(config.DATA_DIR).startswith(str(self.root)))

    def tearDown(self):
        config.DATA_DIR = self.saved_data_dir
        self.td.cleanup()

    def test_normalize_and_truncation(self):
        self.assertEqual(td.normalize_note(None), td.default_note())
        long_text = "x" * (td.MAX_NOTE_CHARS + 200)
        norm = td.normalize_note({
            "enabled": False,
            "pov": "invalid_pov",
            "length": "invalid_len",
            "speech": "expand",
            "note": long_text,
        })
        self.assertFalse(norm["enabled"])
        self.assertEqual(norm["pov"], "")
        self.assertEqual(norm["length"], "")
        self.assertEqual(norm["speech"], "expand")
        self.assertEqual(len(norm["note"]), td.MAX_NOTE_CHARS)

    def test_compile_director_note_macros_and_disabled(self):
        compiled = td.compile_director_note(
            {
                "enabled": True,
                "pov": "char_first",
                "length": "long",
                "speech": "no_hijack",
                "note": "{{char}}保持冷峻，试探{{user}}的反应。",
            },
            char_name="Raymond",
            user_name="知",
        )
        self.assertIn("由 Raymond 自称“我”", compiled)
        self.assertIn("称呼 知 为“你”", compiled)
        self.assertIn("1500～2200 字", compiled)
        self.assertIn("不抢话", compiled)
        self.assertIn("Raymond保持冷峻，试探知的反应。", compiled)

        disabled = td.compile_director_note(
            {"enabled": False, "pov": "first", "note": "气氛紧绷"},
            char_name="Raymond",
            user_name="知",
        )
        self.assertEqual(disabled, "")

        empty = td.compile_director_note({"enabled": True, "pov": "", "length": "", "speech": "", "note": "   "})
        self.assertEqual(empty, "")

    def test_store_save_load_delete_and_cap(self):
        saved = td.save_note("c1", {"pov": "first", "length": "short", "note": "测试便签"})
        self.assertGreater(saved["updated_at"], 0.0)
        loaded = td.get_note("c1")
        self.assertEqual(loaded["pov"], "first")
        self.assertEqual(loaded["note"], "测试便签")

        td.delete_note("c1")
        self.assertEqual(td.get_note("c1"), td.default_note())

        with patch.object(td, "MAX_RECORDS", 2):
            now = time.time()
            td.save_all_notes({
                "old": {"pov": "first", "updated_at": now - 10},
                "mid": {"pov": "second", "updated_at": now - 5},
                "new": {"pov": "third", "updated_at": now},
            })
            kept = td.load_all_notes()
            self.assertEqual(set(kept.keys()), {"mid", "new"})


class DirectorRouteAndIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import database
        from routes import theater as route

        self.database, self.route = database, route
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)

        conn = sqlite3.connect(self.root / "chat.db")
        conn.executescript(SCHEMA_WITH_PRESET)
        conn.commit()
        conn.close()

        self.saved = (
            config.DATA_DIR,
            database.DB_PATH,
            route.PERSONAS_PATH,
            tp.PRESETS_PATH,
            route.THEATER_TTS_CACHE_DIR,
        )
        config.DATA_DIR = self.root
        database.DB_PATH = self.root / "chat.db"
        route.PERSONAS_PATH = self.root / "theater_personas.json"
        tp.PRESETS_PATH = self.root / "theater_presets.json"
        route.THEATER_TTS_CACHE_DIR = self.root / "tts"
        self.assertTrue(str(config.DATA_DIR).startswith(str(self.root)))
        self.assertTrue(str(database.DB_PATH).startswith(str(self.root)))

        self.histories = []

        async def fake_stream_ai(history, model, usage_meta, **kw):
            self.histories.append(history)
            yield "他抬眼看向你。"

        self.broadcast = AsyncMock()
        self.patches = [
            patch.object(route, "stream_ai", new=fake_stream_ai),
            patch.object(route.manager, "broadcast", new=self.broadcast),
            patch.object(route, "load_worldbook", return_value={"user_name": "知", "ai_name": "岚"}),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        (
            config.DATA_DIR,
            self.database.DB_PATH,
            self.route.PERSONAS_PATH,
            tp.PRESETS_PATH,
            self.route.THEATER_TTS_CACHE_DIR,
        ) = self.saved
        self.td.cleanup()

    async def _drain(self, response):
        body = ""
        async for chunk in response.body_iterator:
            body += chunk.decode() if isinstance(chunk, bytes) else chunk
        return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]

    def test_director_note_http_crud_and_delete_cleanup(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        app = FastAPI()
        app.include_router(self.route.router)
        client = TestClient(app)

        create_res = client.post(
            "/api/theater/conversations",
            json={
                "title": "酒会线",
                "model": "m1",
                "director_note": {"enabled": True, "pov": "first", "length": "long", "note": "氛围冷峻"},
            },
        )
        self.assertEqual(create_res.status_code, 200, create_res.text)
        cid = create_res.json()["id"]
        self.assertEqual(create_res.json()["director_note"]["pov"], "first")

        list_res = client.get("/api/theater/conversations")
        self.assertEqual(list_res.status_code, 200)
        self.assertEqual(list_res.json()[0]["director_note"]["note"], "氛围冷峻")

        put_res = client.put(
            f"/api/theater/conversations/{cid}/director-note",
            json={"enabled": True, "pov": "second", "length": "medium", "speech": "expand", "note": "切到庄园"},
        )
        self.assertEqual(put_res.status_code, 200, put_res.text)
        self.assertEqual(put_res.json()["director_note"]["speech"], "expand")
        self.assertEqual(td.get_note(cid)["note"], "切到庄园")

        miss_res = client.put(
            "/api/theater/conversations/missing_conv/director-note",
            json={"enabled": True, "note": "nope"},
        )
        self.assertEqual(miss_res.status_code, 404)

        del_res = client.delete(f"/api/theater/conversations/{cid}")
        self.assertEqual(del_res.status_code, 200)
        self.assertNotIn(cid, td.load_all_notes())

    async def test_send_and_regenerate_inject_director_note_without_breaking_prefix(self):
        persona = await self.route.create_persona(
            self.route.PersonaCreate(name="Raymond", persona="冷面掌权者")
        )
        conv = await self.route.create_conversation(
            self.route.ConvCreate(
                title="t",
                persona_id=persona["id"],
                model="m1",
                director_note={
                    "enabled": True,
                    "pov": "first",
                    "length": "long",
                    "speech": "hijack",
                    "note": "{{char}}压住醋意，但语气更冷。",
                },
            )
        )

        # 1) 不带导演便签 vs 带导演便签：检查 prefix 完全一致
        raw_history = [{"role": "user", "content": "我把香槟放在桌上。"}]
        raw_copy = json.loads(json.dumps(raw_history))
        prepared, _, _ = await self.route._prepare_theater_request(
            conv["id"], persona["id"], "m1", raw_history
        )
        self.assertEqual(raw_history, raw_copy)
        self.assertEqual(prepared[0]["role"], "system")
        self.assertTrue(prepared[0]["content"].startswith("[角色设定]"))
        self.assertNotIn("[导演便签", prepared[0]["content"])
        self.assertIn("[导演便签 · 本轮即时指引]", prepared[-1]["content"])
        self.assertIn("Raymond压住醋意，但语气更冷。", prepared[-1]["content"])
        self.assertTrue(prepared[-1]["content"].endswith("我把香槟放在桌上。"))

        # 2) send_message 实测发送与数据库原文隔离
        await self._drain(await self.route.send_message(conv["id"], self.route.MsgCreate(content="你回来得挺快。")))
        sent_hist = self.histories[-1]
        self.assertEqual(sent_hist[0]["content"], prepared[0]["content"])
        self.assertIn("[导演便签 · 本轮即时指引]", sent_hist[-1]["content"])
        self.assertIn("你回来得挺快。", sent_hist[-1]["content"])

        saved_msgs = await self.route.list_messages(conv["id"], limit=50, before=None)
        user_saved = [m for m in saved_msgs if m["role"] == "user"][0]
        self.assertEqual(user_saved["content"], "你回来得挺快。")

        # 3) regenerate 也带入更新后的导演便签，且关闭开关时停止注入
        ai_msg_id = [m for m in saved_msgs if m["role"] == "assistant"][-1]["id"]
        await self.route.update_director_note(
            conv["id"],
            self.route.DirectorNoteUpdate(enabled=True, pov="third", note="改成第三人称冷眼旁观"),
        )
        await self._drain(await self.route.regenerate_message(
            conv["id"],
            self.route.TheaterRegenerateRequest(message_id=ai_msg_id, model="m1", persona_id=persona["id"]),
        ))
        self.assertIn("改成第三人称冷眼旁观", self.histories[-1][-1]["content"])

        await self.route.update_director_note(
            conv["id"],
            self.route.DirectorNoteUpdate(enabled=False, pov="third", note="改成第三人称冷眼旁观"),
        )
        await self._drain(await self.route.send_message(conv["id"], self.route.MsgCreate(content="第二句")))
        self.assertNotIn("[导演便签", "\n".join(m["content"] for m in self.histories[-1]))


if __name__ == "__main__":
    unittest.main()
