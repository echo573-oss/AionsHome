import asyncio
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
import wave

import numpy as np

ROOT = Path(__file__).resolve().parent
TEMP_ROOT = Path(tempfile.gettempdir()).resolve()
DATA_ROOT = Path(os.environ["AIONSHOME_DATA_DIR"]).resolve()
if not DATA_ROOT.is_relative_to(TEMP_ROOT) or DATA_ROOT.is_relative_to(ROOT):
    raise RuntimeError("语音通话测试必须使用源码树外的临时数据目录")

import config
import database

if not all(Path(p).resolve().is_relative_to(DATA_ROOT)
           for p in (config.DATA_DIR, config.DB_PATH, database.DB_PATH)):
    raise RuntimeError("语音通话测试的数据路径未隔离")

import tts
from context_blocks import CTX_KEY, CTX_RUNTIME
from tts_directives import DirectiveCarryState, classify_directive_tag, strip_unsupported_directives
from voice_call_context import (
    append_voice_call_runtime_state, clear_interrupted_speech,
    consume_voice_call_runtime_block, record_interrupted_speech,
)
from voice_prosody import analyze_prosody, sanitize_prosody_label


def _tone(hz, amplitude, *, seconds=0.5, rate=16000):
    t = np.arange(round(seconds * rate)) / rate
    return (np.sin(2 * np.pi * hz * t) * amplitude * 32767).astype("<i2")


def _wav(samples, rate=16000):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as file:
        file.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        file.writeframes(samples.astype("<i2").tobytes())
    return stream.getvalue()


class ProsodyTests(unittest.TestCase):
    def test_tone_trends_energy_pauses_and_mixed_language_pace(self):
        silence = np.zeros(6400)
        for first, last, amplitude, trend, label in (
            (165, 235, 0.5, "rising", "声音偏响"),
            (235, 165, 0.016, "falling", "声音偏轻"),
        ):
            with self.subTest(trend=trend):
                wave_bytes = _wav(np.concatenate((_tone(first, amplitude), silence, _tone(last, amplitude))))
                with patch("asr._to_pcm") as fallback:
                    result = analyze_prosody(wave_bytes, text="你好，hello world!")
                    fallback.assert_not_called()
                self.assertEqual(result["duration"], 1.4)
                self.assertAlmostEqual(result["energy"], 1.0 if trend == "rising" else 0.04, delta=0.02)
                self.assertTrue(160 <= result["pitch"] <= 240, result)
                self.assertEqual(result["pitch_trend"], trend)
                self.assertEqual(result["pauses"], 1)
                self.assertEqual(result["pace"], 2.9)
                self.assertIn(label, result["label"])

    def test_wav_rate_raw_pcm_and_decoder_fallback(self):
        samples = _tone(200, 0.08, rate=8000)
        with patch("asr._to_pcm", return_value=(samples.tobytes(), 8000)) as decode:
            for data, rate in ((_wav(samples, 8000), None), (samples.tobytes(), 8000),
                               (_wav(samples), 8000), (b"compressed", None)):
                with self.subTest(rate=rate):
                    result = analyze_prosody(data, sample_rate=rate, text="你好")
                    self.assertEqual(result["duration"], 0.5)
                    self.assertAlmostEqual(result["pitch"], 200, delta=2)
                    self.assertEqual(result["pitch_trend"], "flat")
                    self.assertEqual(result["label"], "")
            decode.assert_called_once_with(b"compressed")

    def test_short_silent_or_broken_recording(self):
        with patch("asr._to_pcm", side_effect=ValueError):
            self.assertEqual(analyze_prosody(b"broken"), {})
        self.assertEqual(analyze_prosody(_wav(_tone(200, 0.4, seconds=0.25))), {})
        self.assertEqual(analyze_prosody(_wav(np.zeros(16000))), {})

    def test_sanitize_label(self):
        self.assertEqual(sanitize_prosody_label({"label": "  低声\r\n说话\t\x00\u202e好  "}), "低声 说话 好")
        self.assertEqual(sanitize_prosody_label("声" * 100), "声" * 80)
        self.assertEqual(sanitize_prosody_label({"label": 123}), "")


class CallContextTests(unittest.TestCase):
    def tearDown(self):
        for surface in ("private", "chatroom"):
            for i in range(65):
                clear_interrupted_speech(surface, f"test-{i}")

    def test_one_shot_ttl_and_surface_isolation(self):
        self.assertEqual(record_interrupted_speech("invalid", "test-0", unheard_segments=["忽略"])["count"], 0)
        saved = record_interrupted_speech("private", " test-0 ", msg_id="msg", now=10,
                                          unheard_segments=[" 甲 ", "乙\n丙", "甲", "\x00", "乙 丙"])
        self.assertEqual(saved, {"recorded": True, "count": 2, "text": "甲 乙 丙"})
        record_interrupted_speech("chatroom", "test-0", now=10, unheard_segments=["群聊尾句"])
        private = consume_voice_call_runtime_block("private", "test-0", prosody={"label": "低声\n慢说"}, now=12)
        self.assertEqual(len(private.splitlines()), 2)
        self.assertIn("[语音通话语气] 对方刚刚这段语音听起来：低声 慢说。", private)
        self.assertIn("甲 乙 丙", private)
        self.assertNotIn("群聊尾句", private)
        self.assertEqual(consume_voice_call_runtime_block("private", "test-0", now=13), "")
        self.assertIn("群聊尾句", consume_voice_call_runtime_block("chatroom", "test-0", now=129))
        record_interrupted_speech("private", "test-1", now=10, unheard_segments=["过期"])
        self.assertEqual(consume_voice_call_runtime_block("private", "test-1", now=130), "")

    def test_bounds_and_runtime_channel(self):
        for i in range(65):
            saved = record_interrupted_speech("private", f"test-{i}", now=20,
                                              unheard_segments=["头" * 250, "尾" * 150])
        self.assertLessEqual(len(saved["text"]), 260)
        self.assertTrue(saved["text"].startswith("头") and saved["text"].endswith("尾"))
        self.assertEqual(consume_voice_call_runtime_block("private", "test-0", now=21), "")
        state = []
        append_voice_call_runtime_state(state, " ")
        append_voice_call_runtime_state(state, consume_voice_call_runtime_block("private", "test-1", now=21))
        self.assertEqual([message[CTX_KEY] for message in state], [CTX_RUNTIME])


class DirectiveTests(unittest.TestCase):
    def test_classification_and_carry(self):
        self.assertEqual(classify_directive_tag("[SOFTLY, teasing, breath, 轻笑]"),
                         (["softly", "teasing"], ["breath", "chuckles"]))
        carry = DirectiveCarryState()
        voice = "elevenlabs:test"
        self.assertEqual(carry.apply_to_segment("[轻声, teasing] Hi.", voice=voice), "[softly, teasing] Hi.")
        self.assertEqual(carry.apply_to_segment(" [laughs] Hello.", voice=voice), "[softly, teasing] [laughs] Hello.")
        self.assertEqual(carry.apply_to_segment("[breathy] Here. [吸气]", voice=voice), "[breathy] Here. [breath]")
        self.assertEqual(carry.apply_to_segment("[sighs] What.", voice=voice), "[breathy] [sighs] What.")
        self.assertEqual(carry.apply_to_segment("Next.", voice=voice), "[breathy] Next.")
        fresh = DirectiveCarryState()
        self.assertEqual(fresh.apply_to_segment("[breath] Yes.", voice=voice), "[breath] Yes.")
        self.assertEqual(fresh.apply_to_segment("Next.", voice=voice), "Next.")
        self.assertEqual(carry.apply_to_segment("[breathy] 好 [笑] [普通内容]", voice="edge:test"), "好 [普通内容]")
        self.assertEqual(strip_unsupported_directives("[warmly, 普通内容]  好"), "[普通内容] 好")
        self.assertEqual(strip_unsupported_directives("原样  保留"), "原样  保留")


class StreamerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cache = Path(self.enterContext(tempfile.TemporaryDirectory(dir=DATA_ROOT)))
        self.queue = asyncio.Queue()
        self.synthesized = []
        self.reached = [asyncio.Event() for _ in range(8)]

        async def fake_synthesis(text, voice, *, seq=None):
            self.synthesized.append((seq, text))
            self.reached[seq].set()
            return b"mp3"

        self.enterContext(patch.object(tts, "_request_tts_audio", fake_synthesis))

    def streamer(self, msg_id="enhanced", voice="edge:test", **kwargs):
        streamer = tts.TTSStreamer(msg_id, voice, sse_queue=self.queue, cache_dir=self.cache,
                                   min_chars=1, max_chars=45, **kwargs)
        self.addCleanup(streamer.cancel)
        return streamer

    def chunks(self):
        events = [self.queue.get_nowait() for _ in range(self.queue.qsize())]
        return [event["data"]["text"] for event in events if event["type"] == "tts_chunk"]

    async def test_ellipsis_normal_sentence_boundaries_and_clean_captions(self):
        streamer = self.streamer(voice="elevenlabs:test")
        await streamer.feed_async("[轻声] Hhh... hah...")
        self.assertEqual(streamer.accepted_segment_count, 0)
        await streamer.feed_async(" First sentence. [breath] Second sentence.")
        await streamer.flush()
        self.assertEqual(self.chunks(), ["Hhh... hah... First sentence.", "Second sentence."])
        self.assertEqual(self.synthesized, [
            (0, "[softly] Hhh... hah... First sentence."), (1, "[softly] [breath] Second sentence."),
        ])

    async def test_seq_two_waits_until_ack_zero(self):
        streamer = self.streamer(paced_by_playback=True)
        await streamer.feed_async("One. Two. Three.")
        await asyncio.wait_for(self.reached[1].wait(), 0.5)
        self.assertTrue(self.reached[0].is_set())
        self.assertFalse(self.reached[2].is_set())
        streamer.mark_played(0)
        await asyncio.wait_for(self.reached[2].wait(), 0.5)
        await streamer.flush()

    async def test_interrupt_includes_waiting_queue_and_buffer_without_more_audio(self):
        streamer = self.streamer(paced_by_playback=True, max_pending_segments=1, max_concurrency=3)
        await streamer.feed_async("One. Two. Three. Four. Tail")
        await asyncio.wait_for(self.reached[1].wait(), 0.5)
        self.assertEqual(tts.interrupt_message_tts(streamer.msg_id, played_seq=0),
                         ["Two.", "Three.", "Four.", "Tail"])
        await asyncio.wait_for(streamer.flush(), 0.5)
        self.assertTrue(all(worker.done() for worker in streamer._workers))
        self.assertEqual(self.chunks(), ["One.", "Two."])
        self.assertFalse(list(self.cache.glob("*.mp3")))

    async def test_missing_ack_releases_worker_on_timeout(self):
        streamer = self.streamer(paced_by_playback=True, playback_wait_timeout_cap=1)
        streamer.feed("One. Two. Three.")
        flushed = asyncio.create_task(streamer.flush())
        await asyncio.wait_for(self.reached[1].wait(), 0.5)
        self.assertFalse(self.reached[2].is_set())
        await asyncio.wait_for(flushed, 3)
        self.assertEqual(self.chunks(), ["One.", "Two.", "Three."])

    async def test_cancel_while_flush_is_waiting_for_queue(self):
        streamer = self.streamer(paced_by_playback=True, max_pending_segments=1, max_concurrency=3)
        streamer.feed("One. Two. Three. Four. Five. Six. Seven.")
        flushed = asyncio.create_task(streamer.flush())
        await asyncio.wait_for(self.reached[1].wait(), 0.5)
        streamer.cancel()
        await asyncio.wait_for(flushed, 0.5)
        self.assertEqual(self.chunks(), ["One.", "Two."])

    async def test_rewind_clears_inherited_style_and_segment_records(self):
        streamer = self.streamer(voice="elevenlabs:test")
        await streamer.feed_async("[softly] One.")
        streamer.mark_played(0)
        self.assertTrue(await streamer.rewind_before_audio())
        self.assertEqual(streamer.collect_unheard_segments(), [])
        await streamer.feed_async("Two.")
        self.assertEqual(streamer.collect_unheard_segments(), ["Two."])
        await streamer.flush()
        self.assertEqual(self.synthesized, [(0, "Two.")])


class VoiceIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from fastapi import FastAPI
        from httpx import ASGITransport, AsyncClient
        from routes import voice

        app = FastAPI()
        app.include_router(voice.router)
        self.client = await self.enterAsyncContext(AsyncClient(transport=ASGITransport(app=app), base_url="http://test"))

    async def test_remote_asr_returns_prosody_and_analysis_failure_does_not_lose_text(self):
        files = {"file": ("voice.wav", _wav(_tone(200, 0.3)), "audio/wav")}
        with patch("routes.voice.transcribe_audio", new=AsyncMock(return_value="你好朋友")):
            response = await self.client.post("/api/voice/remote-asr", files=files)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["text"], "你好朋友")
            self.assertAlmostEqual(response.json()["prosody"]["pitch"], 200, delta=2)
            with patch("routes.voice.analyze_prosody", side_effect=RuntimeError):
                response = await self.client.post("/api/voice/remote-asr", files=files)
                self.assertEqual(response.json(), {"text": "你好朋友", "prosody": {}})
        with patch("routes.voice.transcribe_audio", new=AsyncMock(return_value="")), \
             patch("routes.voice.analyze_prosody") as analyze:
            response = await self.client.post("/api/voice/remote-asr", files=files)
            self.assertEqual(response.json(), {"text": "", "prosody": {}})
            analyze.assert_not_called()

    async def test_ack_and_interrupt_routes(self):
        self.addCleanup(clear_interrupted_speech, "private", "http-test")
        cache = Path(self.enterContext(tempfile.TemporaryDirectory(dir=DATA_ROOT)))
        streamer = tts.TTSStreamer("http-stream", "edge:test", cache_dir=cache, paced_by_playback=True)
        self.addCleanup(streamer.cancel)
        with patch.object(streamer, "_synthesize", new=AsyncMock()):
            streamer._dispatch("已播")
            streamer._dispatch("还没播")
            streamer.feed("缓冲")
            ack = await self.client.post("/api/voice/tts-ack", json={"msg_id": streamer.msg_id, "seq": 0})
            self.assertEqual(ack.json(), {"ok": True, "acked": True})
            self.assertEqual(streamer.collect_unheard_segments(), ["还没播", "缓冲"])
            response = await self.client.post("/api/voice/interrupt", json={
                "surface": "private", "target_id": "http-test", "msg_id": streamer.msg_id,
                "unheard_segments": [" 还没播 ", " ", "客户端段"], "played_seq": 0,
            })
            self.assertEqual(response.json(), {"ok": True, "cancelled": True, "recorded_unheard": 3})
            await streamer.flush()
        self.assertTrue(streamer.completed.is_set())
        runtime = consume_voice_call_runtime_block("private", "http-test")
        self.assertIn("还没播 客户端段 缓冲", runtime)
        self.assertNotIn("已播", runtime)
        self.assertEqual(consume_voice_call_runtime_block("private", "http-test"), "")

    async def test_private_runtime_message_follows_time_and_music(self):
        from routes import chat

        with patch.object(chat, "build_context_segments", new=AsyncMock(return_value=[])), \
             patch.object(chat, "build_health_summary", new=AsyncMock(return_value="")), \
             patch.object(chat, "build_now_playing_block", new=AsyncMock(return_value="正在听歌")):
            messages = await chat._build_private_context_messages(
                user_name="用户", ai_name="助手", model_key="test", voice_runtime_text="通话语气",
            )
        self.assertEqual([message[CTX_KEY] for message in messages], [CTX_RUNTIME] * 3)
        for message, marker in zip(messages, ("系统当前的准确时间", "正在听歌", "通话语气")):
            self.assertIn(marker, message["content"])
