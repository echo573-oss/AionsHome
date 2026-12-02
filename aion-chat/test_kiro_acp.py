import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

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
                self.answer(method="session/update", params={"sessionId": "aion", "update": {
                    "sessionUpdate": "session_info_update", "_meta": {"kiro": {
                        "kind": "turn_completion", "promptTurnSummaries": [{"unit": "credit", "usage": 0.25}],
                    }},
                }})
                usage = {"inputTokens": 80, "cachedReadTokens": 0} if self.scenario == "with-tokens" else None
                self.answer(id=ident, result={"stopReason": "end_turn", "usage": usage})

    async def drain(self):
        pass

    def close(self):
        pass


class KiroAcpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        local = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(kiro_acp, "find_binary", return_value="test-kiro"))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": local, "OPENAI_API_KEY": "mock-secret"}))

    async def asyncTearDown(self):
        await kiro_acp.close_sessions()

    def fake(self, scenario, spawned=None):
        wire = _Wire(scenario)

        async def launch(*args, **kwargs):
            self.assertEqual(args, ("test-kiro", "acp", "--agent-engine=v3", "--auth-method=cli"))
            self.assertNotIn("OPENAI_API_KEY", kwargs["env"])
            self.assertEqual(kwargs["env"]["KIRO_HOME"], str(kiro_acp.profile_home()))
            process = wire if spawned is None else _Wire(scenario)
            if spawned is not None:
                spawned.append(process)
            process.workspace = Path(kwargs["cwd"])
            profile = json.loads((process.workspace / ".kiro/agents/aionshome-chat.json").read_text(encoding="utf-8"))
            self.assertEqual(profile["tools"], [])
            self.assertEqual(profile["excludedTools"], ["*"])
            self.assertFalse(profile["includeMcpJson"])
            self.assertEqual(profile["mcpServers"], {})
            return process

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
        self.assertEqual(events[0][0], "session")
        self.assertEqual(events[1:], [("model", OPUS), ("thought", "公开思考"), ("text", "正文"),
                                     ("usage", {"kiro_cache_tokens_reported": False, "kiro_credits": 0.25})])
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
        self.assertEqual(events[1:3], [("model", OPUS), ("effort", "xhigh")])
        self.assertEqual(wire.requests[2]["method"], "session/set_config_option")
        self.assertEqual(wire.requests[2]["params"], {"sessionId": "aion", "configId": "model", "value": OPUS})
        self.assertEqual(wire.requests[3]["params"], {"sessionId": "aion", "configId": "effortLevel", "value": "xhigh"})
        self.assertEqual(wire.requests[4]["method"], "session/prompt")

    async def test_kimi_uses_confirmed_supported_effort_for_shared_selector(self):
        for requested, applied in (("low", "low"), ("medium", "high"), ("high", "high"), ("xhigh", "max")):
            with self.subTest(requested=requested):
                wire = self.fake("ok")
                events = [item async for item in _stream("测试", model=KIMI, effort=requested, timeout=2)]
                self.assertEqual(events[1:3], [("model", KIMI), ("effort", applied)])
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
        self.assertEqual((await anext(stream))[0], "session")
        self.assertEqual((await anext(stream))[0], "model")
        self.assertEqual((await anext(stream))[0], "thought")
        self.assertEqual((await anext(stream))[0], "text")
        await stream.aclose()
        self.assertEqual(wire.returncode, 0)
        self.assertFalse(wire.workspace.exists())

    async def test_actual_zero_is_distinct_from_missing_cache_tokens(self):
        self.fake("with-tokens")
        events = [item async for item in _stream("测试", timeout=2)]
        self.assertEqual(events[-1], ("usage", {
            "kiro_cache_tokens_reported": True,
            "kiro_usage_tokens": {"inputTokens": 80, "cachedReadTokens": 0}, "kiro_credits": 0.25,
        }))

    async def test_main_chat_uses_shared_delta_and_isolates_windows_and_followups(self):
        spawned = []
        self.fake("ok", spawned)
        timeline = [{"role": "user", "_timeline_sender": "user", "content": "首轮 " * 100}]
        continued = timeline + [
            {"role": "assistant", "_timeline_sender": "aion", "content": "正文"},
            {"role": "user", "_timeline_sender": "user", "content": "下一条"},
        ]

        async def turn(messages, **meta):
            async for _ in ai_providers.call_kiro_acp(messages, OPUS, {"reasoning_effort": "low", **meta}):
                pass

        with (patch.object(ai_providers, "record_cli_prompt", new_callable=AsyncMock),
              patch("capabilities.is_capability_enabled", return_value=True),
              patch.object(ai_providers, "update_runtime_info") as log):
            await turn(timeline, _conv_id="first")
            await turn(continued, _conv_id="first", _parent_log_id="background")
            await turn(continued, _conv_id="another")
            await turn(continued, _conv_id="first")
        self.assertEqual(len(spawned), 3)
        self.assertEqual(spawned[1].returncode, 0)
        sent = [r["params"]["prompt"][0]["text"] for r in spawned[0].requests if r["method"] == "session/prompt"]
        self.assertEqual(len(sent), 2)
        self.assertIn("首轮", sent[0])
        self.assertNotIn("首轮", sent[1])
        self.assertIn("下一条", sent[1])
        records = [call.args[0]["environment"] for call in log.call_args_list if "environment" in call.args[0]]
        self.assertTrue(any(item.get("session_reuse") and item["prompt_saved_chars"] > 0 for item in records))
        self.assertTrue(any("acp_first_text_ms" in item for item in records))

    async def test_logs_kiro_ready_and_first_body_as_separate_timings(self):
        self.fake("ok")
        clock = Mock(wraps=ai_providers.time)
        clock.monotonic.side_effect = [100.0, 100.25, 101.5]
        with (patch.object(ai_providers, "time", clock),
              patch.object(ai_providers, "record_cli_prompt", new_callable=AsyncMock),
              patch.object(ai_providers, "update_runtime_info") as log):
            chunks = [chunk async for chunk in ai_providers.call_kiro_acp(
                [{"role": "user", "content": "合成测试"}], OPUS, {"reasoning_effort": "low"},
            )]
        self.assertIn("正文", chunks)
        timings = [c.args[0]["environment"] for c in log.call_args_list
                   if {"kiro_ready_ms", "acp_first_text_ms"} & c.args[0].get("environment", {}).keys()]
        self.assertEqual(timings, [
            {"kiro_ready_ms": 250},
            {"acp_first_text_ms": 1500, "kiro_ready_to_first_text_ms": 1250},
        ])

    async def test_selection_change_retires_previous_worker_and_expiry_closes_idle(self):
        spawned = []
        self.fake("ok", spawned)

        def resolve(active):
            return "测试", (), bool(active), {"turn_count": 1}

        async def run(effort):
            return [item async for item in _stream("测试", scope="window", resolve_turn=resolve, effort=effort, timeout=2)]

        await run("low")
        events = await run("high")
        self.assertFalse(events[0][1][0])
        self.assertEqual(events[0][1][1]["cache_miss_reason"], "model_or_effort_changed")
        self.assertEqual(len(spawned), 2)
        self.assertEqual(spawned[0].returncode, 0)
        worker = kiro_acp._idle["window"]
        kiro_acp._expire("window", worker)
        await kiro_acp.close_sessions()
        self.assertEqual(spawned[1].returncode, 0)
        self.assertNotIn("window", kiro_acp._idle)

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

    async def test_call_kiro_acp_maps_tokens_only_when_reported(self):
        self.fake("with-tokens")
        meta_with_tokens = {}
        with patch.object(ai_providers, "record_cli_prompt", new_callable=AsyncMock):
            async for _ in ai_providers.call_kiro_acp([{"role": "user", "content": "测试"}], OPUS, meta_with_tokens):
                pass
        self.assertEqual(meta_with_tokens["prompt_tokens"], 80)
        self.assertEqual(meta_with_tokens["total_tokens"], 80)
        self.assertEqual(meta_with_tokens["raw"]["cachedReadTokens"], 0)

        self.fake("ok")
        meta_credits_only = {}
        with patch.object(ai_providers, "record_cli_prompt", new_callable=AsyncMock):
            async for _ in ai_providers.call_kiro_acp([{"role": "user", "content": "测试"}], OPUS, meta_credits_only):
                pass
        self.assertNotIn("prompt_tokens", meta_credits_only)
