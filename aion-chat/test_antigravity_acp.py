import asyncio
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

import antigravity_acp as acp
import config
from ai_providers import call_antigravity_acp
from system_logs import _extract_entry_token_counts


class _Wire:
    def __init__(self, number):
        self.number = number
        self.session_id = f"session-{number}"
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        self.stdin = self
        self.returncode = None
        self.requests = []
        self.model = "initial"
        self.effort = "high"

    def _message(self, **message):
        self.stdout.feed_data((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))

    def _update(self, **update):
        self._message(method="session/update", params={"sessionId": self.session_id, "update": update})

    def _options(self):
        return [{"id": "model", "currentValue": self.model}, {"id": "thought_level", "currentValue": self.effort}]

    def write(self, wire):
        request = json.loads(wire)
        self.requests.append(request)
        params = request.get("params") or {}
        method = request.get("method")
        if method == "initialize":
            result = {"protocolVersion": 1}
        elif method == "session/new":
            self._update(sessionUpdate="available_commands_update", availableCommands=[])
            result = {"sessionId": self.session_id, "configOptions": self._options()}
        elif method == "session/set_config_option":
            if params["configId"] == "model":
                self.model = params["value"]
            else:
                self.effort = params["value"]
            result = {"configOptions": self._options()}
        elif method == "session/prompt":
            assert params["sessionId"] == self.session_id
            prompt = params["prompt"][0]["text"]
            if prompt == "tool":
                self._message(id=41, method="session/request_permission", params={})
                self._update(sessionUpdate="tool_call", toolCallId="unexpected")
                return
            self._message(method="session/update", params={"sessionId": "another", "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "串窗"},
            }})
            self._update(sessionUpdate="agent_thought_chunk", content={"type": "text", "text": "已公开的思考片段"})
            self._update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": "正文"})
            if prompt == "pause":
                return
            result = {"stopReason": "end_turn", "usage": {"inputTokens": 9}}
        else:
            return
        self._message(id=request["id"], result=result)

    async def drain(self):
        pass

    def close(self):
        pass

    async def terminate(self):
        self.returncode = 0
        self.stdout.feed_eof()
        self.stderr.feed_eof()


class AcpExperimentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        box = self.enterContext(TemporaryDirectory())
        stack = self.enterContext(ExitStack())
        self.wires = []

        async def spawn(*args, **kwargs):
            assert "--include-default-customizations=false" in args
            assert "--dangerously-skip-permissions" not in args
            wire = _Wire(len(self.wires))
            self.wires.append(wire)
            return wire

        async def terminate(wire):
            await wire.terminate()

        stack.enter_context(patch.object(acp.agy, "find_binary", return_value="agy"))
        stack.enter_context(patch.object(acp.agy, "require_chat_permissions"))
        stack.enter_context(patch.object(acp.agy, "prepare_chat_workspace", return_value=Path(box)))
        stack.enter_context(patch.object(acp.agy, "_cli_env", return_value={}))
        stack.enter_context(patch.object(acp.asyncio, "create_subprocess_exec", side_effect=spawn))
        stack.enter_context(patch.object(acp, "terminate_process_tree", side_effect=terminate))
        stack.enter_context(patch.object(acp, "record_cli_prompt", new_callable=AsyncMock))
        self.addAsyncCleanup(acp.close_sessions)

    def turn(self, prompt, scope="one", *, refresh=False):
        def resolve(active):
            reuse = active is not None and not refresh
            if reuse:
                self.assertEqual(active["last_reply_text"], "正文")
            return prompt, [], reuse, {"turn_count": 2 if reuse else 1}

        return acp.stream(prompt, "gemini-4-hydrogen", "low", timeout=3, scope=scope, resolve_turn=resolve)

    async def test_warm_scope_reuses_worker_then_isolates_other_window_and_refresh(self):
        first = [event async for event in self.turn("first")]
        second = [event async for event in self.turn("second")]
        third = [event async for event in self.turn("different", "two")]
        self.assertEqual([first[0][1][0], second[0][1][0], third[0][1][0]], [False, True, False])
        self.assertEqual(first[1:], [("thought", "已公开的思考片段"), ("text", "正文"), ("usage", {"inputTokens": 9})])
        self.assertEqual(len(self.wires), 2)
        prompts = [r for r in self.wires[0].requests if r.get("method") == "session/prompt"]
        self.assertEqual([r["params"]["prompt"][0]["text"] for r in prompts], ["first", "second"])
        [event async for event in self.turn("edited history", refresh=True)]
        self.assertEqual(self.wires[0].returncode, 0)
        self.assertEqual(len(self.wires), 3)

    async def test_cancelled_turn_is_never_reused(self):
        [event async for event in self.turn("first")]
        turn = self.turn("pause")
        self.assertEqual((await anext(turn))[0], "session")
        self.assertEqual((await anext(turn))[0], "thought")
        self.assertEqual((await anext(turn))[0], "text")
        wait = asyncio.create_task(anext(turn))
        await asyncio.sleep(0)
        wait.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await wait
        self.assertEqual(self.wires[0].returncode, 0)
        next_turn = [event async for event in self.turn("fresh")]
        self.assertFalse(next_turn[0][1][0])

    async def test_background_is_disposable_and_tool_request_is_refused(self):
        [event async for event in self.turn("background", scope=None)]
        self.assertEqual(self.wires[0].returncode, 0)
        with self.assertRaisesRegex(acp.agy.AntigravityError, "不允许原生工具"):
            [event async for event in self.turn("tool")]
        self.assertEqual(self.wires[1].returncode, 0)
        self.assertIn({"jsonrpc": "2.0", "id": 41, "result": {"outcome": {"outcome": "cancelled"}}},
                      self.wires[1].requests)

    def test_catalog_preserves_the_normal_default(self):
        with patch.dict(config.MODELS, clear=True), patch.dict(config.ANTIGRAVITY_MODELS, clear=True):
            hydrogen = "AGY ACP · 实验（Hydrogen）"
            argon = "AGY ACP · 实验（Argon）"
            normal = {"provider": "antigravity_cli", "model": "gemini-4-hydrogen"}
            official_argon = {"provider": "antigravity_cli", "model": "gemini-4-argon"}
            config.replace_antigravity_models({config.DEFAULT_MODEL: normal, "AGY · Gemini 4 Argon": official_argon})
            self.assertEqual(config.resolve_model_key(None), config.DEFAULT_MODEL)
            self.assertEqual(config.MODELS[config.DEFAULT_MODEL]["provider"], "antigravity_cli")
            self.assertEqual(config.MODELS[hydrogen]["provider"], "antigravity_acp")
            self.assertEqual(config.MODELS[argon]["provider"], "antigravity_acp")
            self.assertEqual(config.MODELS[argon]["model"], "gemini-4-argon")
            self.assertFalse(config.MODELS[argon]["vision"])
            config.refresh_custom_models()
            self.assertIn(argon, config.MODELS)
            config.replace_antigravity_models({config.DEFAULT_MODEL: normal})
            self.assertNotIn(argon, config.MODELS)
            self.assertIn(hydrogen, config.MODELS)
            config.replace_antigravity_models({})
            self.assertNotIn(hydrogen, config.MODELS)

    async def test_usage_counts_cached_reads_in_total_input_and_preserves_wire_fields(self):
        cases = (
            ({"inputTokens": 2441, "cachedReadTokens": 5362, "cachedWriteTokens": 0,
              "outputTokens": 29, "thoughtTokens": 22, "totalTokens": 7832}, (7803, 5362)),
            ({"inputTokens": 2917, "cachedReadTokens": 0, "outputTokens": 36, "totalTokens": 2953}, (2917, 0)),
            ({"inputTokens": 9, "outputTokens": 2}, (9, 0)),
        )
        for wire_usage, expected in cases:
            with self.subTest(wire_usage=wire_usage):
                async def fake_stream(*args, **kwargs):
                    yield "text", "正文"
                    yield "usage", wire_usage

                meta = {}
                with patch.object(acp, "stream", fake_stream):
                    [part async for part in call_antigravity_acp.__wrapped__([], "gemini-4-hydrogen", meta)]
                self.assertEqual(_extract_entry_token_counts({"usage": meta}), expected)
                self.assertEqual(meta["raw"]["prompt_tokens"], expected[0])
                self.assertEqual(meta["raw"]["inputTokens"], wire_usage["inputTokens"])
                self.assertEqual(meta["total_tokens"], expected[0] + wire_usage["outputTokens"])
