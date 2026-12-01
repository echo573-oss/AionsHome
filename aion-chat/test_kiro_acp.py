import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

import ai_providers
import config
import kiro_acp
from acp_stdio import AcpProtocolError

OPUS = "claude-opus-5.5"
KIMI = "kimi-k3"


def _stream(prompt, **kwargs):
    kwargs.setdefault("model", OPUS)
    return kiro_acp.stream(prompt, **kwargs)


class _Wire:
    def __init__(self, scenario):
        self.scenario = scenario
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        self.stdin = self
        self.returncode = None
        self.requests = []

    def answer(self, **fields):
        message = json.dumps({"jsonrpc": "2.0", **fields}, ensure_ascii=False) + "\n"
        self.stdout.feed_data(message.encode("utf-8"))

    def write(self, data):
        message = json.loads(data)
        self.requests.append(message)
        method = message.get("method")
        ident = message.get("id")
        if method == "initialize":
            self.answer(id=ident, result={"protocolVersion": 1})
        elif method == "session/new":
            if self.scenario == "auth":
                self.answer(id=ident, error={"code": -32000, "message": "Authentication required"})
                return
            mode = {"id": "mode", "currentValue": "vibe" if self.scenario == "wrong-mode" else "custom:home",
                    "options": [{"value": "custom:home", "name": "aionshome-chat"}]}
            model = {"id": "model", "currentValue": "auto",
                     "options": [{"value": OPUS}, {"value": KIMI}]}
            self.answer(id=ident, result={"sessionId": "aion", "configOptions": [mode]})
            self.answer(method="session/update", params={"sessionId": "aion", "update": {
                "sessionUpdate": "config_option_update", "configOptions": [mode, model],
            }})
        elif method == "session/set_config_option":
            key, value = (message["params"][k] for k in ("configId", "value"))
            if key == "model":
                selected = "auto" if self.scenario == "wrong-model" else value
                levels = ("low", "high", "max") if value == KIMI else ("low", "medium", "high", "xhigh", "max")
                options = [{"id": "model", "currentValue": selected}, {
                    "id": "effortLevel", "currentValue": "high", "options": [{"value": level} for level in levels],
                }]
            elif key == "effortLevel":
                options = [{"id": key, "currentValue": "high" if self.scenario == "wrong-effort" else value}]
            else:
                raise AssertionError(key)
            self.answer(id=ident, result={"configOptions": options})
        elif method == "session/prompt":
            if self.scenario == "permission":
                self.answer(id=155, method="session/request_permission", params={"sessionId": "aion"})
                return
            if self.scenario == "tool":
                self.answer(method="session/update", params={"sessionId": "aion", "update": {"sessionUpdate": "tool_call"}})
                return
            for session, kind, text in (("other", "agent_message_chunk", "不属于本会话"),
                                        ("aion", "agent_thought_chunk", "公开思考"),
                                        ("aion", "agent_message_chunk", "正文")):
                self.answer(method="session/update", params={"sessionId": session, "update": {
                    "sessionUpdate": kind, "content": {"type": "text", "text": text},
                }})
            if self.scenario != "pause":
                self.answer(id=ident, result={"stopReason": "end_turn"})

    async def drain(self):
        pass

    def close(self):
        pass


class KiroAcpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        local = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(kiro_acp, "find_binary", return_value="test-kiro"))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": local, "OPENAI_API_KEY": "mock-secret"}))

    def fake(self, scenario):
        wire = _Wire(scenario)

        async def launch(*args, **kwargs):
            self.assertEqual(args, ("test-kiro", "acp", "--agent-engine=v3", "--auth-method=cli"))
            self.assertNotIn("OPENAI_API_KEY", kwargs["env"])
            self.assertEqual(kwargs["env"]["KIRO_HOME"], str(kiro_acp.profile_home()))
            wire.workspace = Path(kwargs["cwd"])
            profile = json.loads((wire.workspace / ".kiro/agents/aionshome-chat.json").read_text(encoding="utf-8"))
            self.assertEqual(profile["tools"], [])
            self.assertEqual(profile["excludedTools"], ["*"])
            self.assertFalse(profile["includeMcpJson"])
            self.assertEqual(profile["mcpServers"], {})
            return wire

        async def stop(process):
            process.returncode = 0
            process.stdout.feed_eof()
            process.stderr.feed_eof()

        self.enterContext(patch.object(kiro_acp.asyncio, "create_subprocess_exec", side_effect=launch))
        self.enterContext(patch.object(kiro_acp, "terminate_process_tree", side_effect=stop))
        return wire

    async def test_verified_mode_streams_only_the_requested_session(self):
        wire = self.fake("ok")
        events = [item async for item in _stream("只用于测试", timeout=2)]
        self.assertEqual(events, [("model", OPUS), ("thought", "公开思考"), ("text", "正文")])
        create = wire.requests[1]["params"]
        self.assertEqual(create["mcpServers"], [])
        self.assertEqual(create["_meta"]["kiro"]["modeId"], "aionshome-chat")
        self.assertEqual(wire.requests[3]["params"]["prompt"], [{"type": "text", "text": "只用于测试"}])
        self.assertEqual(wire.returncode, 0)
        self.assertFalse(wire.workspace.exists())

    async def test_signed_out_does_not_send_prompt(self):
        wire = self.fake("auth")
        with self.assertRaisesRegex(AcpProtocolError, "需要登录"):
            [item async for item in _stream("不能发送", timeout=2)]
        self.assertFalse(any(item.get("method") == "session/prompt" for item in wire.requests))

    async def test_wrong_mode_does_not_send_prompt(self):
        wire = self.fake("wrong-mode")
        with self.assertRaisesRegex(AcpProtocolError, "未确认"):
            [item async for item in _stream("不能发送", timeout=2)]
        self.assertFalse(any(item.get("method") == "session/prompt" for item in wire.requests))

    async def test_explicit_model_is_confirmed_before_prompt(self):
        wire = self.fake("ok")
        events = [item async for item in _stream("测试", effort="xhigh", timeout=2)]
        self.assertEqual(events[:2], [("model", OPUS), ("effort", "xhigh")])
        self.assertEqual(wire.requests[2]["method"], "session/set_config_option")
        self.assertEqual(wire.requests[2]["params"], {"sessionId": "aion", "configId": "model", "value": OPUS})
        self.assertEqual(wire.requests[3]["params"], {"sessionId": "aion", "configId": "effortLevel", "value": "xhigh"})
        self.assertEqual(wire.requests[4]["method"], "session/prompt")

    async def test_kimi_uses_confirmed_supported_effort_for_shared_selector(self):
        for requested, applied in (("low", "low"), ("medium", "high"), ("high", "high"), ("xhigh", "max")):
            with self.subTest(requested=requested):
                wire = self.fake("ok")
                events = [item async for item in _stream("测试", model=KIMI, effort=requested, timeout=2)]
                self.assertEqual(events[:2], [("model", KIMI), ("effort", applied)])
                self.assertEqual(wire.requests[3]["params"]["value"], applied)

    async def test_unsupported_effort_does_not_send_prompt(self):
        wire = self.fake("ok")
        with self.assertRaisesRegex(AcpProtocolError, "不支持推理强度"):
            [item async for item in _stream("测试", effort="none", timeout=2)]
        self.assertEqual(wire.requests[-1]["params"]["configId"], "model")

    async def test_unconfirmed_effort_does_not_send_prompt(self):
        wire = self.fake("wrong-effort")
        with self.assertRaisesRegex(AcpProtocolError, "未确认推理强度"):
            [item async for item in _stream("测试", effort="low", timeout=2)]
        self.assertFalse(any(item.get("method") == "session/prompt" for item in wire.requests))

    async def test_unavailable_model_does_not_send_prompt(self):
        wire = self.fake("ok")
        with self.assertRaisesRegex(AcpProtocolError, "当前 Kiro 账号不能选择"):
            [item async for item in kiro_acp.stream("测试", model="unlisted", timeout=2)]
        self.assertEqual([item["method"] for item in wire.requests], ["initialize", "session/new"])

    async def test_unconfirmed_model_does_not_fall_back(self):
        wire = self.fake("wrong-model")
        with self.assertRaisesRegex(AcpProtocolError, "未确认选中"):
            [item async for item in _stream("测试", timeout=2)]
        self.assertFalse(any(item.get("method") == "session/prompt" for item in wire.requests))

    async def test_permission_is_cancelled_without_approval(self):
        wire = self.fake("permission")
        with self.assertRaisesRegex(AcpProtocolError, "不允许工具操作"):
            [item async for item in _stream("测试", timeout=2)]
        self.assertEqual(wire.requests[-1]["result"], {"outcome": {"outcome": "cancelled"}})

    async def test_unsolicited_tool_event_stops_session(self):
        wire = self.fake("tool")
        with self.assertRaisesRegex(AcpProtocolError, "不允许工具操作"):
            [item async for item in _stream("测试", timeout=2)]
        self.assertEqual(wire.returncode, 0)

    async def test_cancel_cleans_up_process(self):
        wire = self.fake("pause")
        stream = _stream("测试", timeout=2)
        self.assertEqual((await anext(stream))[0], "model")
        self.assertEqual((await anext(stream))[0], "thought")
        self.assertEqual((await anext(stream))[0], "text")
        await stream.aclose()
        self.assertEqual(wire.returncode, 0)
        self.assertFalse(wire.workspace.exists())

    async def test_chat_dispatch_keeps_model_and_thoughts_separate(self):
        wire = self.fake("ok")
        meta = {}
        model_key = "Kiro ACP · Kimi K3"
        self.assertEqual(config.MODELS[model_key]["provider"], "kiro_acp")
        self.assertNotEqual(config.resolve_model_key(None), model_key)
        with (patch.object(ai_providers, "record_cli_prompt", new_callable=AsyncMock),
              patch.object(ai_providers, "SETTINGS", {"siwc_reasoning_effort": "xhigh"}),
              patch.object(ai_providers, "record_generation_params") as params):
            chunks = [chunk async for chunk in ai_providers.stream_ai(
                [{"role": "user", "content": "测试"}], model_key, meta, include_device_context=False,
            )]
        self.assertIn("正文", chunks)
        self.assertNotIn("公开思考", chunks)
        self.assertEqual(meta["reasoning_content"], "公开思考")
        self.assertEqual(wire.requests[2]["params"]["value"], KIMI)
        self.assertEqual(wire.requests[3]["params"]["value"], "max")
        self.assertEqual(params.call_args.kwargs["actual_sent"], {"reasoning_effort": "max"})

    async def test_picker_catalog_only_exposes_the_two_kiro_models(self):
        from routes import settings

        with patch.object(settings, "ANTIGRAVITY_MODELS", {}), \
                patch.object(settings, "_refresh_antigravity_models", new_callable=AsyncMock):
            rows = await settings.list_models()
        self.assertEqual({row["key"] for row in rows if row["provider"] == "kiro_acp"}, {
            "Kiro ACP · Claude Opus 5.5", "Kiro ACP · Kimi K3",
        })
