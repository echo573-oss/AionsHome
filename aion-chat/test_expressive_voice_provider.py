"""主动语音线路：ElevenLabs 与 MiniMax 二选一，含表演指导翻译。"""
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import aiosqlite

import expressive_voice as voice
import tts
from routes import settings


async def save_voice_reply(connect, event):
    from private_reply import prepare_private_reply
    from private_messages import insert_private_message
    data, _ = prepare_private_reply(dict(event["data"], conv_id="test", created_at=1))
    async with connect() as db:
        event.update(await insert_private_message(db, data, touch=False))
        await db.commit()


class DirectiveTranslationTests(unittest.TestCase):
    def test_known_tags_become_minimax_round_bracket_labels(self):
        text, emotion = voice.translate_minimax_directives(
            "[breathy] 你好。[chuckles] 在吗。[sighs] 唉。", model="speech-2.8-hd")
        self.assertEqual(text, "(breath) 你好。(chuckle) 在吗。(sighs) 唉。")
        self.assertIsNone(emotion)

    def test_unknown_tags_are_dropped_and_whispers_becomes_emotion(self):
        text, emotion = voice.translate_minimax_directives(
            "[soft moan] 嗯…[whispers]晚安", model="speech-2.6-hd")
        self.assertEqual(text, "嗯…晚安")
        self.assertEqual(emotion, "whisper")

    def test_old_models_without_tag_support_drop_every_directive(self):
        text, emotion = voice.translate_minimax_directives("[breathy]你好", model="speech-2.6-hd")
        self.assertEqual(text, "你好")
        self.assertIsNone(emotion)

    def test_plain_text_is_untouched(self):
        text, emotion = voice.translate_minimax_directives("只是普通一句话。", model="speech-2.8-hd")
        self.assertEqual(text, "只是普通一句话。")
        self.assertIsNone(emotion)

    def test_native_round_bracket_tags_are_kept(self):
        text, emotion = voice.translate_minimax_directives("(sighs)唉。(laughs)我一直在。", model="speech-2.8-hd")
        self.assertEqual(text, "(sighs)唉。(laughs)我一直在。")
        self.assertIsNone(emotion)

    def test_round_bracket_whisper_becomes_emotion(self):
        text, emotion = voice.translate_minimax_directives("(whispers)晚安。", model="speech-2.6-hd")
        self.assertEqual(text, "晚安。")
        self.assertEqual(emotion, "whisper")

    def test_whisper_is_dropped_on_models_that_reject_it(self):
        # speech-2.8 的接口明确返回 2013 不支持 whisper
        text, emotion = voice.translate_minimax_directives("(whispers)晚安。", model="speech-2.8-hd")
        self.assertEqual(text, "晚安。")
        self.assertIsNone(emotion)

    def test_minimax_prompt_does_not_teach_unsupported_whisper(self):
        with patch.dict(voice.SETTINGS, {"expressive_voice_provider": "minimax"}), \
             patch.dict(tts.SETTINGS, {"minimax_tts_model": "speech-2.8-hd"}):
            self.assertNotIn("(whispers)", voice.prompt())
        with patch.dict(voice.SETTINGS, {"expressive_voice_provider": "minimax"}), \
             patch.dict(tts.SETTINGS, {"minimax_tts_model": "speech-2.6-hd"}):
            self.assertIn("(whispers)", voice.prompt())

    def test_minimax_prompt_lists_only_bare_tags(self):
        text = voice.PROMPT_MINIMAX
        for tag in ("(laughs)", "(sighs)", "(breath)", "(clear-throat)", "(lip-smacking)"):
            self.assertIn(tag, text)
        # 括号后面不要跟中文解释，免得模型误解
        for gloss in ("笑声", "叹气", "换气", "清嗓子", "咂嘴"):
            self.assertNotIn(gloss, text)

    def test_unknown_english_parenthesis_is_dropped_but_chinese_stays(self):
        text, emotion = voice.translate_minimax_directives("(soft moan)嗯…(笑)", model="speech-2.8-hd")
        self.assertEqual(text, "嗯…(笑)")
        self.assertIsNone(emotion)


class ProviderSelectionTests(unittest.TestCase):
    def test_default_provider_is_elevenlabs(self):
        with patch.dict(voice.SETTINGS, {}, clear=False):
            voice.SETTINGS.pop("expressive_voice_provider", None)
            self.assertEqual(voice.provider(), "elevenlabs")

    def test_provider_reads_setting_and_falls_back_on_unknown_value(self):
        with patch.dict(voice.SETTINGS, {"expressive_voice_provider": "minimax"}):
            self.assertEqual(voice.provider(), "minimax")
        with patch.dict(voice.SETTINGS, {"expressive_voice_provider": "other"}):
            self.assertEqual(voice.provider(), "elevenlabs")

    def test_minimax_voice_and_ready_follow_the_selected_provider(self):
        with patch.dict(voice.SETTINGS, {"expressive_voice_provider": "minimax",
                                         "minimax_aion_voice_id": "male-qn-qingse"}):
            with patch.object(voice, "get_key", return_value="fixture"):
                self.assertEqual(voice.voice_for("aion"), "male-qn-qingse")
                self.assertTrue(voice.ready("aion"))
                self.assertFalse(voice.ready("connor"))
            with patch.object(voice, "get_key", return_value=""):
                self.assertFalse(voice.ready("aion"))

    def test_elevenlabs_voice_and_ready_follow_the_selected_provider(self):
        with patch.dict(voice.SETTINGS, {"expressive_voice_provider": "elevenlabs"}):
            with patch.object(voice, "get_key", return_value="fixture"), \
                 patch.object(voice.elevenlabs_tts, "voice_for", return_value="el-voice"):
                self.assertEqual(voice.voice_for("aion"), "el-voice")
                self.assertTrue(voice.ready("aion"))
            with patch.object(voice, "get_key", return_value=""), \
                 patch.object(voice.elevenlabs_tts, "voice_for", return_value="el-voice"):
                self.assertFalse(voice.ready("aion"))
                self.assertIn("ElevenLabs", voice.missing_hint())

    def test_missing_hint_follows_the_selected_provider(self):
        with patch.dict(voice.SETTINGS, {"expressive_voice_provider": "minimax"}):
            self.assertIn("MiniMax", voice.missing_hint())


class SettingsRoundTripTests(unittest.IsolatedAsyncioTestCase):
    async def test_provider_setting_saves_and_rejects_unknown_line(self):
        configured = {}
        with patch.object(settings, "SETTINGS", configured), patch.object(settings, "save_settings"):
            result = await settings.update_settings(
                settings.SettingsUpdate(expressive_voice_provider="minimax"))
            self.assertEqual(result, {"ok": True})
            self.assertEqual(configured["expressive_voice_provider"], "minimax")

            with self.assertRaises(settings.HTTPException):
                await settings.update_settings(settings.SettingsUpdate(expressive_voice_provider="other"))


class MiniMaxRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "messages.db"

        @asynccontextmanager
        async def connect():
            async with aiosqlite.connect(self.path) as db:
                yield db

        self.connect = connect
        async with connect() as db:
            from database import ensure_sync_events
            await ensure_sync_events(db)
            await db.execute("CREATE TABLE messages (id TEXT PRIMARY KEY, content TEXT, attachments TEXT, conv_id TEXT, role TEXT, created_at REAL)")
            await db.commit()
        self.db_patch = patch.object(voice, "get_db", connect)
        self.db_patch.start()
        self.keepsakes = Path(self.tmp.name) / "voice_keepsakes"
        self.keepsakes.mkdir()
        self.keepsakes_patch = patch.object(voice, "EXPRESSIVE_VOICE_DIR", self.keepsakes, create=True)
        self.keepsakes_patch.start()

    async def asyncTearDown(self):
        self.keepsakes_patch.stop()
        self.db_patch.stop()
        self.tmp.cleanup()

    async def _message(self, script):
        data = {"id": "fixture", "role": "assistant",
                "content": f"正文。【语音】{script}【/语音】", "attachments": []}
        return {"type": "msg_created", "data": data}

    async def test_minimax_line_translates_directives_before_synthesis(self):
        event = await self._message("[breathy]先歇一会儿。")
        manager = AsyncMock()
        with patch.object(voice, "enabled", return_value=True), \
             patch.object(voice, "get_key", return_value="fixture"), \
             patch.dict(voice.SETTINGS, {"expressive_voice_provider": "minimax",
                                         "minimax_aion_voice_id": "male-qn-qingse"}), \
             patch.dict(tts.SETTINGS, {"minimax_tts_model": "speech-2.8-hd"}), \
             patch.object(tts, "_request_minimax_tts_audio", new_callable=AsyncMock,
                          return_value=b"mp3") as synth:
            await save_voice_reply(self.connect, event)
            self.assertEqual(event["data"]["attachments"][0]["status"], "pending")
            await voice._produce(("messages", "aion"), event["data"], manager, False)

        synth.assert_awaited_once()
        self.assertEqual(synth.await_args.args[0], "(breath)先歇一会儿。")
        self.assertEqual(synth.await_args.args[1], "male-qn-qingse")
        self.assertIsNone(synth.await_args.kwargs["emotion"])
        clip = event["data"]["attachments"][0]
        self.assertEqual(clip["status"], "ready")
        self.assertEqual(clip["tts_provider"], "minimax")
        self.assertEqual(clip["tts_model"], "speech-2.8-hd")
        self.assertEqual((self.keepsakes / "fixture_expressive.mp3").read_bytes(), b"mp3")

    async def test_minimax_line_passes_whispers_as_emotion(self):
        event = await self._message("[whispers]晚安。")
        with patch.object(voice, "enabled", return_value=True), \
             patch.object(voice, "get_key", return_value="fixture"), \
             patch.dict(voice.SETTINGS, {"expressive_voice_provider": "minimax",
                                         "minimax_aion_voice_id": "male-qn-qingse"}), \
             patch.dict(tts.SETTINGS, {"minimax_tts_model": "speech-2.6-hd"}), \
             patch.object(tts, "_request_minimax_tts_audio", new_callable=AsyncMock,
                          return_value=b"mp3") as synth:
            await save_voice_reply(self.connect, event)
            await voice._produce(("messages", "aion"), event["data"], AsyncMock(), False)

        self.assertEqual(synth.await_args.args[0], "晚安。")
        self.assertEqual(synth.await_args.kwargs["emotion"], "whisper")

    async def test_minimax_line_never_sends_whisper_to_speech_28(self):
        event = await self._message("[whispers]晚安。")
        with patch.object(voice, "enabled", return_value=True), \
             patch.object(voice, "get_key", return_value="fixture"), \
             patch.dict(voice.SETTINGS, {"expressive_voice_provider": "minimax",
                                         "minimax_aion_voice_id": "male-qn-qingse"}), \
             patch.dict(tts.SETTINGS, {"minimax_tts_model": "speech-2.8-hd"}), \
             patch.object(tts, "_request_minimax_tts_audio", new_callable=AsyncMock,
                          return_value=b"mp3") as synth:
            await save_voice_reply(self.connect, event)
            await voice._produce(("messages", "aion"), event["data"], AsyncMock(), False)

        self.assertIsNone(synth.await_args.kwargs["emotion"])

    async def test_minimax_line_without_key_stays_unavailable(self):
        event = await self._message("[breathy]先歇一会儿。")
        with patch.object(voice, "enabled", return_value=True), \
             patch.object(voice, "get_key", return_value=""), \
             patch.dict(voice.SETTINGS, {"expressive_voice_provider": "minimax",
                                         "minimax_aion_voice_id": "male-qn-qingse"}):
            await save_voice_reply(self.connect, event)
        attachment = event["data"]["attachments"][0]
        self.assertEqual(attachment["status"], "unavailable")
        self.assertIn("MiniMax", attachment["error"])

    async def test_elevenlabs_line_keeps_using_its_own_voice(self):
        event = await self._message("[breathy]先歇一会儿。")
        with patch.object(voice, "enabled", return_value=True), \
             patch.object(voice, "get_key", return_value="fixture"), \
             patch.dict(voice.SETTINGS, {"expressive_voice_provider": "elevenlabs"}), \
             patch.object(voice.elevenlabs_tts, "voice_for", return_value="el-voice"), \
             patch.object(voice.elevenlabs_tts, "model_for", return_value="eleven_v4") as model_for, \
             patch.object(voice.elevenlabs_tts, "request_audio", new_callable=AsyncMock,
                          return_value=b"mp3") as synth:
            await save_voice_reply(self.connect, event)
            await voice._produce(("messages", "aion"), event["data"], AsyncMock(), False)

        model_for.assert_called_with(expressive=True)
        synth.assert_awaited_once_with("[breathy]先歇一会儿。", "el-voice", model="eleven_v4")
        clip = event["data"]["attachments"][0]
        self.assertEqual(clip["tts_provider"], "elevenlabs")
        self.assertEqual(clip["tts_model"], "eleven_v4")


if __name__ == "__main__":
    unittest.main()
