import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parent
TEMP_ROOT = Path(tempfile.gettempdir()).resolve()
DATA_ROOT = Path(os.environ["AIONSHOME_DATA_DIR"]).resolve()
if not DATA_ROOT.is_relative_to(TEMP_ROOT) or DATA_ROOT.is_relative_to(ROOT):
    raise RuntimeError("ElevenLabs Agent 测试必须使用源码树外的临时数据目录")

import config
import database

if not all(Path(p).resolve().is_relative_to(DATA_ROOT)
           for p in (config.DATA_DIR, config.DB_PATH, database.DB_PATH)):
    raise RuntimeError("ElevenLabs Agent 测试的数据路径未隔离")

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from ai_providers import CLI_STATUS_PREFIX
from context_blocks import CTX_KEY, CTX_RUNTIME
import elevenlabs_agent
from home_authorization import AccessPolicy, HomeAuthorizationMiddleware
from routes import elevenlabs_agent as agent_routes


class ElevenLabsAgentAuthAndFilterTests(unittest.TestCase):
    def tearDown(self):
        elevenlabs_agent.clear_agent_sessions()

    def test_verify_custom_llm_headers_enforces_enabled_length_and_match(self):
        secret = "s" * 24
        with patch.object(elevenlabs_agent, "SETTINGS", {
            "elevenlabs_agent_enabled": False,
            "elevenlabs_agent_llm_secret": secret,
        }):
            self.assertFalse(elevenlabs_agent.verify_custom_llm_headers({"Authorization": f"Bearer {secret}"}))

        with patch.object(elevenlabs_agent, "SETTINGS", {
            "elevenlabs_agent_enabled": True,
            "elevenlabs_agent_llm_secret": "short-secret",
        }):
            self.assertFalse(elevenlabs_agent.verify_custom_llm_headers({"Authorization": "Bearer short-secret"}))

        with patch.object(elevenlabs_agent, "SETTINGS", {
            "elevenlabs_agent_enabled": True,
            "elevenlabs_agent_llm_secret": secret,
        }):
            self.assertFalse(elevenlabs_agent.verify_custom_llm_headers({}))
            self.assertFalse(elevenlabs_agent.verify_custom_llm_headers({"Authorization": "Bearer wrong"}))
            self.assertTrue(elevenlabs_agent.verify_custom_llm_headers({"Authorization": f"bearer {secret}"}))
            self.assertTrue(elevenlabs_agent.verify_custom_llm_headers({"X-ElevenLabs-LLM-Secret": secret}))

    def test_session_mapping_and_speech_tag_filter(self):
        sid = elevenlabs_agent.register_agent_session("conv_1", now=10.0)
        self.assertEqual(elevenlabs_agent.resolve_session_conv_id({"conv_id": "conv_2"}, now=11.0), "conv_2")
        self.assertEqual(elevenlabs_agent.resolve_session_conv_id({"session_id": sid}, now=11.0), "conv_1")
        self.assertEqual(elevenlabs_agent.resolve_session_conv_id({}, now=11.0), "conv_1")
        self.assertEqual(elevenlabs_agent.resolve_session_conv_id({}, now=2000.0), "")

        f = elevenlabs_agent.SpeechTagFilter()
        out = [
            f.feed(f"{CLI_STATUS_PREFIX}thinking"),
            f.feed("你好呀[CAM_"),
            f.feed("CHECK]，<meta>abc"),
            f.feed("</meta>[softly]今天开心吗？"),
            f.flush(),
        ]
        self.assertEqual("".join(out), "你好呀，今天开心吗？")


class ElevenLabsAgentRouteAndMiddlewareTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await database.init_db()
        elevenlabs_agent.clear_agent_sessions()

    async def asyncTearDown(self):
        elevenlabs_agent.clear_agent_sessions()

    async def test_middleware_allows_only_valid_secret_on_custom_llm_path(self):
        inner = FastAPI()
        inner.include_router(agent_routes.router)
        policy = AccessPolicy(
            cloudflare_host="home.example.com",
            team="team",
            audience="0" * 64,
            email="u@example.com",
        )
        wrapped = HomeAuthorizationMiddleware(inner, policy, cloudflare=object())
        secret = "valid-secret-1234567890123456"

        async with AsyncClient(transport=ASGITransport(app=wrapped), base_url="https://home.example.com") as client:
            with patch.object(elevenlabs_agent, "SETTINGS", {
                "elevenlabs_agent_enabled": True,
                "elevenlabs_agent_llm_secret": secret,
            }):
                denied = await client.post("/api/voice/elevenlabs-llm/chat/completions", json={"messages": []})
                self.assertEqual(denied.status_code, 403)

                other = await client.get("/api/voice/elevenlabs-agent/config")
                self.assertEqual(other.status_code, 403)

                with patch.object(agent_routes, "stream_private_voice_turn") as mocked_turn:
                    async def empty_gen(_conv, _text):
                        if False:
                            yield ""
                    mocked_turn.side_effect = empty_gen
                    allowed = await client.post(
                        "/api/voice/elevenlabs-llm/chat/completions",
                        headers={"Authorization": f"Bearer {secret}"},
                        json={"messages": [{"role": "user", "content": "喂"}], "stream": False},
                    )
                    self.assertEqual(allowed.status_code, 200)

    async def test_agent_endpoints_and_streaming_custom_llm_persist_messages(self):
        app = FastAPI()
        app.include_router(agent_routes.router)
        secret = "valid-secret-abcdef1234567890"
        cfg = {
            "elevenlabs_tts_key": "el-key",
            "elevenlabs_agent_enabled": True,
            "elevenlabs_agent_agent_id": "agent_test_01",
            "elevenlabs_agent_llm_secret": secret,
        }
        seen_history = []
        broadcasts = []

        async def fake_stream(history, model_key, usage_meta):
            seen_history.extend(history)
            yield "我在呢[CAM_CHECK]，"
            yield "刚在想你。"

        async def fake_broadcast(payload):
            broadcasts.append(payload)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            with patch.object(elevenlabs_agent, "SETTINGS", cfg), \
                 patch.object(agent_routes, "SETTINGS", cfg), \
                 patch.object(agent_routes, "save_settings") as save_mock, \
                 patch.object(elevenlabs_agent, "get_key", return_value="el-key"), \
                 patch.object(agent_routes, "list_agents", new=AsyncMock(return_value=[{"agent_id": "agent_test_01", "name": "岚"}])), \
                 patch.object(agent_routes, "request_conversation_token", new=AsyncMock(return_value="tok_123")), \
                 patch.object(elevenlabs_agent, "build_surfacing_memories", new=AsyncMock(return_value=([], set()))), \
                 patch.object(elevenlabs_agent, "recall_memories", new=AsyncMock(return_value=([], []))), \
                 patch.object(elevenlabs_agent, "stream_ai", side_effect=fake_stream), \
                 patch.object(elevenlabs_agent.manager, "broadcast", side_effect=fake_broadcast):

                rotate_resp = await client.post("/api/voice/elevenlabs-agent/rotate-secret")
                self.assertEqual(rotate_resp.status_code, 200)
                rotated = rotate_resp.json()["secret"]
                self.assertGreaterEqual(len(rotated), 24)
                save_mock.assert_called_once_with(cfg)
                secret = rotated

                agents_resp = await client.get("/api/voice/elevenlabs-agent/agents")
                self.assertEqual(agents_resp.status_code, 200)
                self.assertEqual(agents_resp.json()["agents"][0]["agent_id"], "agent_test_01")

                sess_resp = await client.post("/api/voice/elevenlabs-agent/session", json={"conv_id": ""})
                self.assertEqual(sess_resp.status_code, 200)
                sess = sess_resp.json()
                self.assertEqual(sess["token"], "tok_123")
                conv_id = sess["conv_id"]
                self.assertTrue(conv_id)

                llm_resp = await client.post(
                    "/api/voice/elevenlabs-llm/chat/completions",
                    headers={"Authorization": f"Bearer {secret}"},
                    json={
                        "model": "aionshome-voice",
                        "stream": True,
                        "elevenlabs_extra_body": {"conv_id": conv_id, "session_id": sess["session_id"]},
                        "messages": [{"role": "user", "content": "喂，听得到吗？"}],
                    },
                )
                self.assertEqual(llm_resp.status_code, 200)
                raw = llm_resp.text
                self.assertIn("我在呢，", raw)
                self.assertIn("刚在想你。", raw)
                self.assertNotIn("CAM_CHECK", raw)
                self.assertIn("data: [DONE]", raw)

        runtime_msgs = [m for m in seen_history if m.get(CTX_KEY) == CTX_RUNTIME]
        self.assertTrue(any("[实时语音通话中]" in m.get("content", "") for m in runtime_msgs))
        self.assertTrue(any(m.get("role") == "user" and m.get("content") == "喂，听得到吗？" for m in seen_history))

        async with database.get_db() as db:
            cur = await db.execute(
                "SELECT role, content FROM messages WHERE conv_id=? ORDER BY created_at ASC",
                (conv_id,),
            )
            rows = await cur.fetchall()
        self.assertEqual([(r[0], r[1]) for r in rows], [
            ("user", "喂，听得到吗？"),
            ("assistant", "我在呢，刚在想你。"),
        ])
        self.assertEqual(len(broadcasts), 2)

    async def test_cancelled_voice_turn_does_not_persist_user_message(self):
        conv_id = await elevenlabs_agent.ensure_private_conv_id("")
        async with database.get_db() as db:
            cur = await db.execute(
                "SELECT role, content FROM messages WHERE conv_id=? ORDER BY created_at ASC",
                (conv_id,),
            )
            before_rows = await cur.fetchall()

        async def cancelled_stream(_history, _model_key, _usage_meta):
            raise asyncio.CancelledError()
            yield ""

        with patch.object(elevenlabs_agent, "build_surfacing_memories", new=AsyncMock(return_value=([], set()))), \
             patch.object(elevenlabs_agent, "recall_memories", new=AsyncMock(return_value=([], []))), \
             patch.object(elevenlabs_agent, "stream_ai", side_effect=cancelled_stream), \
             patch.object(elevenlabs_agent.manager, "broadcast", new=AsyncMock()) as broadcast_mock:
            with self.assertRaises(asyncio.CancelledError):
                async for _ in elevenlabs_agent.stream_private_voice_turn(conv_id, "刚才那句被取消了"):
                    pass

        async with database.get_db() as db:
            cur = await db.execute(
                "SELECT role, content FROM messages WHERE conv_id=? ORDER BY created_at ASC",
                (conv_id,),
            )
            after_rows = await cur.fetchall()
        self.assertEqual(before_rows, after_rows)
        broadcast_mock.assert_not_called()

    async def test_streaming_custom_llm_emits_keepalive_chunks_while_model_thinks(self):
        app = FastAPI()
        app.include_router(agent_routes.router)
        secret = "valid-secret-keepalive-1234567890"

        async def slow_voice_turn(_conv_id, _user_text):
            await asyncio.sleep(0.07)
            yield "久等啦，我在呢。"

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            with patch.object(elevenlabs_agent, "SETTINGS", {
                "elevenlabs_agent_enabled": True,
                "elevenlabs_agent_llm_secret": secret,
            }), \
                 patch.object(agent_routes, "SSE_KEEPALIVE_INTERVAL", 0.02), \
                 patch.object(agent_routes, "stream_private_voice_turn", side_effect=slow_voice_turn):
                resp = await client.post(
                    "/api/voice/elevenlabs-llm/chat/completions",
                    headers={"Authorization": f"Bearer {secret}"},
                    json={
                        "model": "aionshome-voice",
                        "stream": True,
                        "messages": [{"role": "user", "content": "喂"}],
                    },
                )
        self.assertEqual(resp.status_code, 200)
        frames = []
        for line in resp.text.splitlines():
            if not line.startswith("data: "):
                continue
            payload = line[6:]
            if payload == "[DONE]":
                frames.append("[DONE]")
            else:
                frames.append(json.loads(payload))
        keepalive_idxs = [
            i for i, f in enumerate(frames)
            if isinstance(f, dict) and f["choices"][0]["delta"] == {"content": ""}
        ]
        text_idxs = [
            i for i, f in enumerate(frames)
            if isinstance(f, dict) and f["choices"][0]["delta"] == {"content": "久等啦，我在呢。"}
        ]
        stop_idxs = [
            i for i, f in enumerate(frames)
            if isinstance(f, dict) and f["choices"][0]["finish_reason"] == "stop"
        ]
        self.assertGreaterEqual(len(keepalive_idxs), 1)
        self.assertEqual(1, len(text_idxs))
        self.assertLess(keepalive_idxs[0], text_idxs[0])
        self.assertEqual(1, len(stop_idxs))
        self.assertEqual("[DONE]", frames[-1])


if __name__ == "__main__":
    unittest.main()
