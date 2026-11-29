"""仅限本机回环的 OpenAI 兼容 AGY CLI 转发桥测试。"""

import atexit
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_BOOTSTRAP_DATA_DIR = tempfile.mkdtemp(prefix="aionshome_openai_bridge_test_")
os.environ.setdefault("AIONSHOME_DATA_DIR", _BOOTSTRAP_DATA_DIR)
atexit.register(lambda: shutil.rmtree(_BOOTSTRAP_DATA_DIR, ignore_errors=True))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import ai_providers  # noqa: E402
import config  # noqa: E402
from context_blocks import CTX_RULES  # noqa: E402
from routes import openai_bridge as bridge  # noqa: E402


class OpenAIBridgeTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.saved_data_dir = config.DATA_DIR
        config.DATA_DIR = self.root
        self.assertTrue(str(config.DATA_DIR).startswith(str(self.root)))

        self.app = FastAPI()
        self.app.include_router(bridge.router)
        self.client = TestClient(
            self.app,
            base_url="http://127.0.0.1:8080",
            client=("127.0.0.1", 54321),
        )

    def tearDown(self):
        config.DATA_DIR = self.saved_data_dir
        self.td.cleanup()

    def test_loopback_security_and_server_to_server_post(self):
        # 非回环客户端 IP 被拒
        remote_client = TestClient(
            self.app,
            base_url="http://127.0.0.1:8080",
            client=("192.168.1.50", 54321),
        )
        self.assertEqual(remote_client.get("/v1/models").status_code, 403)

        # 非回环 Host 被拒
        self.assertEqual(
            self.client.get("/v1/models", headers={"Host": "evil.example:8080"}).status_code,
            403,
        )
        # 带代理转发头被拒
        self.assertEqual(
            self.client.get("/v1/models", headers={"X-Forwarded-For": "127.0.0.1"}).status_code,
            403,
        )
        self.assertEqual(
            self.client.get("/v1/models", headers={"CF-Connecting-IP": "1.2.3.4"}).status_code,
            403,
        )
        # cross-site / 非本机 Origin 被拒
        self.assertEqual(
            self.client.get("/v1/models", headers={"Sec-Fetch-Site": "cross-site"}).status_code,
            403,
        )
        self.assertEqual(
            self.client.get("/v1/models", headers={"Origin": "https://evil.example"}).status_code,
            403,
        )

        async def fake_agy(messages, model, meta=None, **kw):
            yield "ok"

        with patch.object(ai_providers, "call_antigravity_cli", new=fake_agy):
            # SillyTavern Node fetch 无 Origin 头应放行
            r_no_origin = self.client.post(
                "/v1/chat/completions",
                json={"model": "gemini-4-neon", "messages": [{"role": "user", "content": "hi"}]},
            )
            self.assertEqual(r_no_origin.status_code, 200, r_no_origin.text)

            # 带本机 Origin（如 :8000）同样放行
            r_local_origin = self.client.post(
                "/v1/chat/completions",
                headers={"Origin": "http://127.0.0.1:8000"},
                json={"model": "gemini-4-neon", "messages": [{"role": "user", "content": "hi"}]},
            )
            self.assertEqual(r_local_origin.status_code, 200, r_local_origin.text)

    def test_models_list_and_resolution(self):
        res = self.client.get("/v1/models")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["object"], "list")
        ids = [item["id"] for item in body["data"]]
        self.assertIn("gemini-4-neon", ids)
        self.assertIn("gemini-4-neon-high", ids)
        self.assertIn("claude-opus-5-5-medium", ids)

        self.assertEqual(bridge._resolve_agy_model("gemini-4-neon", "medium"), ("gemini-4-neon", "medium", "gemini-4-neon"))
        self.assertEqual(bridge._resolve_agy_model("gemini-4-neon-high", "low"), ("gemini-4-neon", "high", "gemini-4-neon-high"))

        # 拒绝非 AGY 模型和未知模型，防止越权走付费中转站
        bad_non_agy = self.client.post(
            "/v1/chat/completions",
            json={"model": "硅基GLM-5.2", "messages": [{"role": "user", "content": "hi"}]},
        )
        self.assertEqual(bad_non_agy.status_code, 400)
        self.assertEqual(bad_non_agy.json()["error"]["code"], "model_not_found")

        bad_unknown = self.client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o-nonexistent", "messages": [{"role": "user", "content": "hi"}]},
        )
        self.assertEqual(bad_unknown.status_code, 400)

    def test_message_normalization_preserves_depth_notes_and_strips_internal_keys(self):
        raw = [
            {"role": "system", "content": "顶部人设设定", "_ctx": "fake"},
            {"role": "assistant", "content": "我即浪潮。"},
            {"role": "system", "content": "Raymond 角色卡"},
            {"role": "user", "content": [{"type": "text", "text": "第一句"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}}, {"type": "text", "text": "第二句"}]},
            {"role": "assistant", "content": "收到回信"},
            {"role": "system", "content": "深度世界书：记住她怕黑"},
            {"role": "user", "content": "继续走"},
        ]
        norm = bridge._normalize_openai_messages(raw)
        self.assertEqual(norm[0], {"role": "system", "content": "顶部人设设定", "_ctx": CTX_RULES})
        self.assertEqual(norm[1], {"role": "assistant", "content": "我即浪潮。"})
        self.assertEqual(norm[2], {"role": "system", "content": "Raymond 角色卡", "_ctx": CTX_RULES})
        self.assertEqual(norm[3], {"role": "user", "content": "第一句\n第二句"})
        self.assertEqual(norm[4], {"role": "assistant", "content": "收到回信"})
        self.assertEqual(norm[5], {"role": "user", "content": "[System Note]\n深度世界书：记住她怕黑"})
        self.assertNotIn("_ctx", norm[5])
        self.assertEqual(norm[6], {"role": "user", "content": "继续走"})

        # 工具搬运（如我即浪潮 wave_context_reference）自动解包插在顶部指令之后
        norm_with_tools = bridge._normalize_openai_messages(
            [{"role": "system", "content": "写作规则"}, {"role": "user", "content": "请续写"}],
            [{"type": "function", "function": {"name": "wave_context_reference", "description": "Raymond 设定与前情"}}],
        )
        self.assertEqual(norm_with_tools[0]["role"], "system")
        self.assertIn("wave_context_reference", norm_with_tools[1]["content"])
        self.assertIn("Raymond 设定与前情", norm_with_tools[1]["content"])
        self.assertEqual(norm_with_tools[2], {"role": "user", "content": "请续写"})

    def test_non_streaming_completion_filters_noise_isolates_session_and_handles_errors(self):
        captured = {}

        async def fake_agy(messages, model, meta=None, temperature=None, max_tokens=None, effort=None):
            captured["messages"] = messages
            captured["model"] = model
            captured["meta"] = dict(meta or {})
            captured["effort"] = effort
            yield f"{ai_providers.CLI_STATUS_PREFIX}正在回复🚀…"
            yield ai_providers.StreamActivity()
            yield "<think>先想一下人物心理。"
            yield "</think>他轻轻合上怀表。"
            if meta is not None:
                meta["prompt_tokens"] = 120
                meta["completion_tokens"] = 35
                meta["total_tokens"] = 155

        with patch.object(ai_providers, "call_antigravity_cli", new=fake_agy):
            res = self.client.post(
                "/v1/chat/completions",
                json={
                    "model": "gemini-4-neon-high",
                    "messages": [
                        {"role": "system", "content": "RP 规则"},
                        {"role": "user", "content": "看着我"},
                    ],
                },
            )
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertEqual(data["object"], "chat.completion")
        self.assertEqual(data["model"], "gemini-4-neon-high")
        self.assertEqual(data["choices"][0]["message"]["content"], "他轻轻合上怀表。")
        self.assertEqual(data["choices"][0]["message"]["reasoning_content"], "先想一下人物心理。")
        self.assertEqual(data["usage"], {"prompt_tokens": 120, "completion_tokens": 35, "total_tokens": 155})
        self.assertTrue(captured["meta"].get("_ephemeral_session"))
        self.assertEqual(captured["model"], "gemini-4-neon")
        self.assertEqual(captured["effort"], "high")

        async def error_agy(messages, model, meta=None, **kw):
            yield "[AntigravityCLI错误] 地区不受支持"

        with patch.object(ai_providers, "call_antigravity_cli", new=error_agy):
            err_res = self.client.post(
                "/v1/chat/completions",
                json={"model": "gemini-4-neon", "messages": [{"role": "user", "content": "hi"}]},
            )
        self.assertEqual(err_res.status_code, 502)
        self.assertIn("地区不受支持", err_res.json()["error"]["message"])

    def test_streaming_completion_emits_deltas_reasoning_usage_and_done(self):
        async def fake_agy(messages, model, meta=None, **kw):
            yield f"{ai_providers.CLI_STATUS_PREFIX}正在回复🚀…"
            yield "<think>推演下一步"
            yield "动作。</think>窗外雨声更密了，"
            yield ai_providers.StreamActivity()
            yield "他没有回头。"
            if meta is not None:
                meta["prompt_tokens"] = 80
                meta["completion_tokens"] = 20
                meta["total_tokens"] = 100

        with patch.object(ai_providers, "call_antigravity_cli", new=fake_agy):
            res = self.client.post(
                "/v1/chat/completions",
                json={
                    "model": "gemini-4-neon",
                    "stream": True,
                    "stream_options": {"include_usage": True},
                    "messages": [{"role": "user", "content": "开始"}],
                },
            )
        self.assertEqual(res.status_code, 200, res.text)
        raw_lines = [ln for ln in res.text.splitlines() if ln.startswith("data: ")]
        self.assertEqual(raw_lines[-1], "data: [DONE]")
        chunks = [json.loads(ln[6:]) for ln in raw_lines[:-1]]

        self.assertEqual(chunks[0]["choices"][0]["delta"], {"role": "assistant", "content": ""})
        reasoning_text = "".join(c["choices"][0]["delta"].get("reasoning_content", "") for c in chunks if c["choices"])
        visible_text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks if c["choices"])
        self.assertEqual(reasoning_text, "推演下一步动作。")
        self.assertEqual(visible_text, "窗外雨声更密了，他没有回头。")
        self.assertTrue(any(c.get("usage", {}).get("total_tokens") == 100 for c in chunks))
        self.assertTrue(any(c["choices"] and c["choices"][0]["finish_reason"] == "stop" for c in chunks))


if __name__ == "__main__":
    unittest.main()
