import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

import ai_providers
import anthropic_messages as api
import mcp_chat
import system_logs

MODEL = "Claude Fable 5.2"
CFG = ai_providers.MODELS[MODEL]
USER = {"role": "user", "content": "小灯喜欢什么？"}


class MessagesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.object(system_logs, "LOG_DB_PATH", Path(folder.name) / "logs.db"))
        self.enterContext(patch.object(system_logs, "_broadcast", new=AsyncMock()))
        self.enterContext(patch.object(api, "get_key", return_value="fake-local-only"))

    async def test_wire_and_log(self):
        async def respond(request):
            self.assertEqual(str(request.url), api.URL)
            self.assertEqual(request.headers["x-api-key"], "fake-local-only")
            payload = json.loads(request.content)
            self.assertEqual(payload["system"], [{"type": "text", "text": "你是小灯"}])
            self.assertEqual(payload["thinking"], {"type": "adaptive", "display": "summarized"})
            self.assertEqual(payload["model"], "sale/claude-fable-5-2")
            self.assertEqual(payload["cache_control"]["type"], "ephemeral")
            self.assertFalse({"temperature", "top_p", "budget_tokens"} & payload.keys())
            self.assertEqual(payload["messages"][-1]["content"][0]["text"], USER["content"])
            events = [
                dict(type="message_start", message=dict(model="claude-fable-5-2", usage=dict(
                    input_tokens=10, cache_creation_input_tokens=20, cache_read_input_tokens=30, output_tokens=1))),
                dict(type="content_block_delta", delta=dict(type="thinking_delta", thinking="想一想")),
                dict(type="content_block_delta", delta=dict(type="text_delta", text="蓝莓")),
                dict(type="message_delta", delta=dict(stop_reason="end_turn"), usage=dict(output_tokens=4)),
                dict(type="message_stop"),
            ]
            return httpx.Response(200, text="".join("data: " + json.dumps(e) + "\n\n" for e in events))

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False)
        meta = {}
        messages = [dict(role="system", content="你是小灯", _ctx="persona"), USER]
        with patch.object(api.httpx, "AsyncClient", return_value=client):
            chunks = [c async for c in ai_providers.stream_ai(
                messages, MODEL, meta, temperature=.6, include_device_context=False, cancel_event=asyncio.Event())]
        self.assertEqual("".join(chunks), "蓝莓")
        self.assertEqual(meta["reasoning_content"], "想一想")
        entry = next(e for e in system_logs.list_logs() if e["log_id"] == meta["system_log_id"])
        self.assertNotIn("fake-local-only", str(entry))
        self.assertEqual(entry["usage"]["total_tokens"], 64)
        self.assertAlmostEqual(entry["usage"]["estimated_usd"], .0003791)
        self.assertIsNone(meta["reasoning_tokens"])

    def test_history_and_effort(self):
        for level in ("low", "medium", "high", "xhigh", "max"):
            with patch.dict(api.SETTINGS, ai302_effort=level):
                body = api.build_request([dict(role="system", content=""), USER,
                    dict(role="assistant", content="蓝莓", reasoning_content="不应重放"),
                    dict(role="system", content="虚构记忆"), USER], CFG, {}, 100)
            self.assertNotIn("system", body)
            self.assertNotIn("不应重放", str(body))
            self.assertEqual(body["output_config"]["effort"], level)
            self.assertEqual([m["role"] for m in body["messages"]], ["user", "assistant", "user", "system"])
        image = dict(role="user", content=[dict(type="image_url", image_url=dict(url="data:image/png;base64,YQ=="))])
        block = api.build_request([image], CFG, {}, 20)["messages"][0]["content"][0]
        self.assertEqual(block["source"]["media_type"], "image/png")

    async def test_cancel_while_waiting(self):
        started, closed, cancel = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def blocked(*args):
            try:
                started.set()
                await asyncio.Future()
                yield {}
            finally:
                closed.set()

        async def consume():
            return [c async for c in api.call_302([USER], CFG, meta, cancel_event=cancel)]

        meta = {}
        with patch.object(api, "_events", blocked):
            task = asyncio.create_task(consume())
            await asyncio.wait_for(started.wait(), 2)
            cancel.set()
            self.assertEqual(await asyncio.wait_for(task, 2), [])
        self.assertTrue(closed.is_set())
        self.assertFalse(meta["complete"])
        self.assertIsNone(meta["estimated_usd"])

    async def test_catalog_and_settings(self):
        from routes import settings
        with patch.object(settings.antigravity_cli, "catalog_needs_refresh", return_value=False):
            row = next(r for r in await settings.list_models() if r["key"] == MODEL)
        self.assertEqual(row["provider"], "302.ai")
        self.assertNotIn("api_key", row)
        with self.assertRaises(ValueError):
            settings.SettingsUpdate(ai302_effort="invalid")
        self.assertEqual(settings.SettingsUpdate(ai302_effort="max").ai302_effort, "max")

    async def test_missing_key(self):
        with patch.object(api, "get_key", return_value=""), patch.object(api, "_events") as events:
            with self.assertRaisesRegex(RuntimeError, "未设置"):
                await anext(api.call_302([USER], CFG, {}))
            events.assert_not_called()

    async def test_incomplete(self):
        async def truncated(*args):
            yield dict(type="ping")
        with patch.object(api, "_events", truncated), self.assertRaisesRegex(RuntimeError, "提前断开"):
            await anext(api.call_302([USER], CFG, {}))

    async def test_native_mcp(self):
        async def tool(body, *_):
            self.assertEqual([t["name"] for t in body["tools"]], ["vault_list"])
            yield dict(type="content_block_start", index=0, content_block=dict(
                type="tool_use", id="abc", name="vault_list", input={}))
            yield dict(type="content_block_delta", index=0, delta=dict(type="input_json_delta", partial_json='{"path":"/"}'))
            yield dict(type="message_delta", delta=dict(stop_reason="tool_use"))
            yield dict(type="message_stop")

        text = "从 @Vault 列出目录"
        history = [dict(role="user", content=text)]
        with patch.object(api, "_events", tool), patch.object(mcp_chat, "is_capability_enabled", return_value=True), \
                patch.object(mcp_chat, "mcp_manager") as manager:
            manager.list_servers.return_value = [dict(name="Vault", enabled=True,
                chat_read_grants={"aion": ["vault_list"]}, chat_read_tools=["vault_list"])]
            manager.connect = AsyncMock(return_value=[dict(name="vault_list"), dict(name="vault_write")])
            manager.call_tool = AsyncMock(return_value=[dict(type="text", text="虚构文件")])
            await mcp_chat.inject_mcp_context(history, text, MODEL)
            manager.call_tool.assert_awaited_once_with("Vault", "vault_list", {"path": "/"})
        body = api.build_request(history, CFG, {}, 100)
        self.assertEqual(body["messages"][-1]["content"][0]["tool_use_id"], "abc")
        self.assertEqual(str(body).count("虚构文件"), 1)
