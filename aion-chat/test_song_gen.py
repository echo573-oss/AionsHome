import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

import song_gen


class ElevenLabsSongTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.songs_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(song_gen, "SONGS_DIR", self.songs_dir))
        self.get_key = self.enterContext(patch.object(song_gen, "get_key", return_value="test-key"))
        self.entries = []
        self.requests = []
        self.response = httpx.Response(200, headers={"content-type": "audio/mpeg", "song-id": "test-song"},
                                       content=b"\xff\xfb" + b"x" * 1024)
        async_client = httpx.AsyncClient

        def respond(request):
            self.requests.append(request)
            if isinstance(self.response, Exception):
                raise self.response
            return self.response

        async def capture(entry):
            self.entries.append(dict(entry))

        self.enterContext(patch.object(song_gen.httpx, "AsyncClient", side_effect=lambda **kwargs: async_client(
            transport=httpx.MockTransport(respond), **kwargs,
        )))
        self.enterContext(patch("system_logs._publish", side_effect=capture))

    async def test_replaces_google_and_preserves_player_attachment(self):
        prompt = "Title: 留一盏灯\nDuration: about 2 minutes\nNo vocals in intro\nLyrics:\n[Verse]\n留一盏灯"
        result = await song_gen.generate_song(prompt)
        self.get_key.assert_called_once_with("elevenlabs")
        request, = self.requests
        self.assertEqual(str(request.url), "https://api.elevenlabs.io/v1/music")
        self.assertEqual(request.headers["xi-api-key"], "test-key")
        self.assertEqual(json.loads(request.content), {
            "model_id": "music_v2_5", "prompt": prompt, "music_length_ms": 120000,
        })
        self.assertEqual(result["url"], f"/songs/{result['filename']}")
        self.assertEqual(result["mime_type"], "audio/mpeg")
        self.assertEqual(result["model"], "music_v2_5")
        self.assertEqual(result["title"], "留一盏灯")
        self.assertEqual(result["lyrics"], "[Verse]\n留一盏灯")
        self.assertEqual(result["prompt"], prompt)
        self.assertEqual((self.songs_dir / result["filename"]).read_bytes(), self.response.content)
        entry = self.entries[-1]
        self.assertEqual(entry["status"], "success")
        self.assertEqual(entry["runtime_info"]["response_id"], "test-song")
        self.assertNotIn("留一盏灯", json.dumps(entry, ensure_ascii=False))

    async def test_instrumental_uses_explicit_flag(self):
        await song_gen.generate_song("Title: 无词\nSinger/Vocal: Instrumental only, no vocals\nDuration: 0:30")
        payload = json.loads(self.requests[0].content)
        self.assertTrue(payload["force_instrumental"])
        self.assertEqual(payload["music_length_ms"], 30000)

    async def test_http_error_records_status_without_raw_response_or_retry(self):
        self.response = httpx.Response(403, json={"detail": "private upstream content test-key"})
        self.assertIsNone(await song_gen.generate_song("测试歌词"))
        self.assertEqual(len(self.requests), 1)
        entry = self.entries[-1]
        self.assertEqual(entry["status"], "error")
        self.assertIn("HTTP 403", entry["error_text"])
        self.assertNotIn("test-key", json.dumps(entry))
        self.assertNotIn("private upstream content", json.dumps(entry))
        self.assertEqual(list(self.songs_dir.iterdir()), [])

    async def test_timeout_and_missing_audio_are_distinguished(self):
        self.response = httpx.ReadTimeout("未公开内容")
        self.assertIsNone(await song_gen.generate_song("测试"))
        self.assertIn("超时", self.entries[-1]["error_text"])
        self.response = httpx.Response(200, json={"message": "no audio"})
        self.assertIsNone(await song_gen.generate_song("测试"))
        self.assertIn("没有返回可用的 MP3", self.entries[-1]["error_text"])
        self.assertEqual(list(self.songs_dir.iterdir()), [])

    async def test_missing_key_and_invalid_prompt_do_not_call_provider(self):
        self.get_key.return_value = ""
        self.assertIsNone(await song_gen.generate_song("测试"))
        self.assertIn("未配置", self.entries[-1]["error_text"])
        self.get_key.return_value = "test-key"
        self.assertIsNone(await song_gen.generate_song("x" * 4101))
        self.assertIn("4100", self.entries[-1]["error_text"])
        self.assertIsNone(await song_gen.generate_song(" "))
        self.assertIn("为空", self.entries[-1]["error_text"])
        self.assertEqual(self.requests, [])
