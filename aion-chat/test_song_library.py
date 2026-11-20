import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

import database
from routes import song_library


def song(filename, **extra):
    return {"type": "generated_song", "url": f"/songs/{filename}", **extra}


class SongLibraryTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.song_dir = root / "songs"
        self.song_dir.mkdir()
        self.enterContext(patch.object(database, "DB_PATH", root / "chat.db"))
        self.enterContext(patch.object(song_library, "SONGS_DIR", self.song_dir))
        self.enterContext(patch.object(song_library, "get_chatroom_names", return_value=("用户", "岚", "另一位")))
        asyncio.run(database.init_db())
        asyncio.run(self.seed_rooms())
        app = FastAPI()
        app.include_router(song_library.router)
        app.mount("/songs", StaticFiles(directory=self.song_dir))
        self.client = self.enterContext(TestClient(app))

    async def seed_rooms(self):
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO conversations (id, title, created_at, updated_at) VALUES ('private', '私密标题', 0, 0)"
            )
            await db.executemany(
                "INSERT INTO chatroom_rooms (id, title, type, created_at, updated_at) VALUES (?, '房间名', ?, 0, 0)",
                [("group", "group"), ("connor", "connor_1v1")],
            )
            await db.commit()

    def add_message(self, msg_id, where, created, attachments, author=None):
        async def write():
            async with database.get_db() as db:
                payload = json.dumps(attachments) if not isinstance(attachments, str) else attachments
                if where == "private":
                    sql = "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?, ?, ?, ?, ?, ?)"
                    author_name = author or "assistant"
                else:
                    sql = "INSERT INTO chatroom_messages (id, room_id, sender, content, created_at, attachments) VALUES (?, ?, ?, ?, ?, ?)"
                    author_name = author or "connor"
                await db.execute(sql, (msg_id, where, author_name, "原始聊天内容", created, payload))
                await db.commit()
        asyncio.run(write())

    def audio(self, name):
        data = b"test-original-audio"
        (self.song_dir / name).write_bytes(data)
        return data

    def test_lists_both_chats_newest_first_without_private_metadata_or_duplicates(self):
        self.audio("song_gen_100.mp3")
        self.audio("song_gen_a1b2.wav")
        self.audio("song_gen_300.m4a")
        self.audio("song_gen_unlinked.mp3")
        self.add_message("old", "private", 10, [song("song_gen_100.mp3", title="最初的歌", prompt="旧提示"), None])
        self.add_message("duplicate", "group", 1, [song("song_gen_100.mp3", title="重复作品")])
        self.add_message("private_other", "connor", 20, [song("song_gen_a1b2.wav", title="另一首", lyrics="第一行\n第二行")])
        self.add_message("group", "group", 30, [song("song_gen_300.m4a", title="新歌", description="多余信息")], "aion")
        self.add_message("bad", "private", 40, '[{"type": "generated_song"')
        self.add_message("missing", "group", 50, [
            song("song_gen_missing.mp3"), song("../settings.json"), song("song_gen_100.mp3?alt=1"),
            {"type": "generated_song", "url": "https://example.test/song.mp3"},
        ])
        self.add_message("user", "group", 60, [song("song_gen_unlinked.mp3")], "user")

        response = self.client.get("/api/song-library")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["cache-control"])
        catalog = response.json()
        self.assertEqual(catalog["authors"], {"aion": "岚", "connor": "另一位"})
        self.assertEqual([(s["title"], s["source"], s["author"]) for s in catalog["songs"]], [
            ("新歌", "group", "aion"), ("另一首", "private", "connor"), ("最初的歌", "private", "aion"),
        ])
        self.assertEqual(catalog["songs"][1]["lyrics"], "第一行\n第二行")
        self.assertNotIn("prompt", catalog["songs"][2])
        self.assertNotIn("原始聊天内容", response.text)
        self.assertNotIn("私密标题", response.text)

    def test_page_playback_and_named_download_then_delete_message(self):
        filename = "song_gen_123.mp3"
        original = self.audio(filename)
        self.add_message("saved", "private", 10, [song(filename, title="雨后/夜曲")])
        self.assertIn("拾音集", self.client.get("/song-library").text)
        entry, = self.client.get("/api/song-library").json()["songs"]
        stream = self.client.get(entry["audio_url"], headers={"Range": "bytes=0-3"})
        self.assertEqual((stream.status_code, stream.content), (206, original[:4]))
        response = self.client.get(entry["download_url"])
        self.assertEqual((response.status_code, response.content), (200, original))
        self.assertEqual(response.headers["content-type"], "audio/mpeg")
        self.assertIn("attachment", response.headers["content-disposition"])
        self.assertIn("雨后_夜曲.mp3", unquote(response.headers["content-disposition"]))

        async def remove_message():
            async with database.get_db() as db:
                await db.execute("DELETE FROM messages WHERE id = 'saved'")
                await db.commit()

        asyncio.run(remove_message())
        self.assertEqual(self.client.get("/api/song-library").json()["songs"], [])
        self.assertEqual(self.client.get(entry["download_url"]).status_code, 404)
        self.assertTrue((self.song_dir / filename).is_file())

    def test_download_rejects_unlisted_and_non_song_files(self):
        for filename in ("settings.json", "song_gen_unlisted.mp3"):
            self.audio(filename)
            self.assertEqual(self.client.get(f"/api/song-library/{filename}/download").status_code, 404)
