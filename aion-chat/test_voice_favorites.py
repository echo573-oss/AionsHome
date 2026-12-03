import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import config
import database
from routes import voice_favorites as favorites


class VoiceFavoritesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.uploads = root / "uploads"
        self.rooms = root / "connor_uploads"
        self.voice = root / "voice_keepsakes"
        self.cache = root / "tts_cache"
        for folder in (self.uploads, self.rooms, self.voice, self.cache):
            folder.mkdir()
        self.stack = [
            patch.object(config, "DATA_DIR", root), patch.object(config, "DB_PATH", root / "test.db"),
            patch.object(database, "DB_PATH", root / "test.db"),
            patch.multiple(favorites, _ROOT=self.voice / "favorites", UPLOADS_DIR=self.uploads,
                           CODEX_UPLOADS_DIR=self.rooms, EXPRESSIVE_VOICE_DIR=self.voice, TTS_CACHE_DIR=self.cache),
            patch.object(favorites, "get_chatroom_names", return_value=("小F", "岚", "Lumi")),
        ]
        for mock in self.stack:
            mock.start()
            self.addCleanup(mock.stop)
        assert all(path.is_relative_to(root) for path in (config.DATA_DIR, config.DB_PATH, database.DB_PATH))
        await database.init_db()
        self.recording = self.uploads / "1234.ogg"
        self.recording.write_bytes(b"OggS" * 10)
        (self.voice / "m2_expressive.mp3").write_bytes(b"ID3" * 10)
        self.private = {"scope": "private", "message_id": "m1", "url": "/uploads/1234.ogg"}
        self.room = {"scope": "chatroom", "message_id": "m2", "url": "/api/tts/audio/m2_expressive"}
        async with database.get_db() as db:
            await db.execute("INSERT INTO conversations(id,title,created_at,updated_at) VALUES ('c1','私聊',1,1)")
            await db.execute("INSERT INTO messages(id,conv_id,role,content,created_at,attachments) VALUES "
                             "('m1','c1','user','',1,?)", (json.dumps([{
                                 "type":"voice", "url":self.private["url"], "transcript":"雨还没有停。",
                                 "duration":18,
                             }]),))
            await db.execute("INSERT INTO chatroom_rooms(id,title,type,created_at,updated_at) "
                             "VALUES ('r1','私聊','connor_1v1',2,2)")
            await db.execute("INSERT INTO chatroom_messages(id,room_id,sender,content,created_at,attachments) "
                             "VALUES ('m2','r1','connor','',2,?)", (json.dumps([{
                                 "type":"expressive_voice", "status":"ready", "url":self.room["url"],
                                 "text":"你听，窗台上慢了。", "synthesis_text":"[whisper]私人表演指令",
                             }]),))
            await db.commit()
        self.app = FastAPI()
        self.app.include_router(favorites.router)
        self.http = AsyncClient(transport=ASGITransport(app=self.app), base_url="http://localhost:8080",
                                headers={"Origin":"http://localhost:8080"})
        self.addAsyncCleanup(self.http.aclose)
        self.api = "/api/voice-favorites"

    async def test_capture_is_idempotent_and_range_replays_even_after_source_disappears(self):
        response = await self.http.post(self.api, json=self.private)
        self.assertEqual(response.status_code, 200, response.text)
        item = response.json()
        self.assertEqual(item["source_url"], "/chat?conv=c1&msg=m1")
        self.assertEqual(item["duration"], 18)
        self.recording.unlink()
        self.assertEqual((await self.http.post(self.api, json=self.private)).json(), item)
        response = await self.http.get(item["audio_url"], headers={"Range":"bytes=4-7"})
        self.assertEqual((response.status_code, response.content), (206, b"OggS"))
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual((await self.http.get(self.api)).json()["items"], [item])

    async def test_expressive_uses_spoken_words_and_bookmarks_delete_without_touching_original(self):
        item = (await self.http.post(self.api, json=self.room)).json()
        self.assertEqual(item["speaker"], "Lumi")
        self.assertEqual(item["source_url"], "/chatroom?room=r1&msg=m2&view=lumi")
        self.assertEqual(item["transcript"], "你听，窗台上慢了。")
        mark_url = f"{self.api}/{item['id']}/marks"
        for second in [7.15, 3, 7.15]:
            marks = await self.http.post(mark_url, json={"seconds":second})
        self.assertEqual(marks.json(), {"marks":[3, 7.2]})
        self.assertEqual((await self.http.post(mark_url, json={"seconds":-1})).status_code, 422)
        self.assertEqual((await self.http.delete(f"{self.api}/{item['id']}")).status_code, 200)
        self.assertEqual((await self.http.get(item["audio_url"])).status_code, 404)
        self.assertTrue((self.voice / "m2_expressive.mp3").is_file())
        self.assertEqual((await self.http.get(self.api)).json(), {"items":[]})

    async def test_rejects_unmatched_media_external_urls_and_cross_origin_writes(self):
        for bad in ("https://example.invalid/a.mp3", "/uploads/../worldbook.json", self.room["url"]):
            self.assertEqual((await self.http.post(self.api, json=self.private | {"url":bad})).status_code, 404)
        resp = await self.http.post(self.api, json=self.private, headers={"Origin":"https://example.invalid"})
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(favorites._source_file(self.private["url"], "voice")[0], self.recording.resolve())
        with self.assertRaises(favorites.HTTPException):
            favorites._source_file("/uploads/../1234.ogg", "voice")
        self.assertEqual((await self.http.get(self.api)).json(), {"items":[]})

    async def test_authorized_entry_still_requires_same_origin_on_writes(self):
        @self.app.middleware("http")
        async def verified(request, call_next):
            request.state.home_verified_origin = "https://home.test"
            return await call_next(request)

        self.assertEqual((await self.http.post(self.api, json=self.private)).status_code, 403)
        response = await self.http.post(self.api, json=self.private, headers={"Origin":"https://home.test"})
        self.assertEqual(response.status_code, 200, response.text)

    async def test_chatroom_voice_storage_and_missing_original(self):
        folder = self.rooms / "2026-12-03"
        folder.mkdir()
        target = folder / "42.webm"
        target.write_bytes(b"test")
        body = self.room | {"url":"/cr-uploads/2026-12-03/42.webm"}
        async with database.get_db() as db:
            await db.execute("UPDATE chatroom_messages SET attachments=? WHERE id='m2'", (json.dumps([{
                "type":"voice", "url":body["url"], "transcript":"晚安",
            }]),))
            await db.commit()
        target.unlink()
        self.assertEqual((await self.http.post(self.api, json=body)).status_code, 404)
        target.write_bytes(b"test")
        self.assertEqual((await self.http.post(self.api, json=body)).status_code, 200)
