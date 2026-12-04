import unittest
from pathlib import Path
from unittest.mock import patch

import config
from ai_providers import StreamActivity, call_vertex, stream_ai
from routes.settings import SettingsUpdate, get_settings, update_settings


class _FakeStreamResponse:
    def __init__(self, lines, status_code=200):
        self._lines = list(lines)
        self.status_code = status_code

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def aiter_lines(self):
        for line in self._lines:
            yield line

    async def aread(self):
        return b""


class _FakeAsyncClient:
    def __init__(self, response):
        self.response = response
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def stream(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.response


class VertexExpressTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._orig_vertex_key = config.SETTINGS.get("vertex_key")
        self._orig_effort = config.SETTINGS.get("siwc_reasoning_effort")

    def tearDown(self):
        if self._orig_vertex_key is None:
            config.SETTINGS.pop("vertex_key", None)
        else:
            config.SETTINGS["vertex_key"] = self._orig_vertex_key
        if self._orig_effort is None:
            config.SETTINGS.pop("siwc_reasoning_effort", None)
        else:
            config.SETTINGS["siwc_reasoning_effort"] = self._orig_effort
        config.refresh_custom_models()

    def test_refresh_custom_models_registers_only_argon_for_express_key(self):
        missing_path = Path("D:/Temp/__nonexistent_vertex_credentials__.json")
        with patch.object(config, "VERTEX_CREDENTIALS_PATH", missing_path):
            config.SETTINGS["vertex_key"] = ""
            config.refresh_custom_models()
            self.assertNotIn("Vertex · 4 Argon", config.MODELS)
            self.assertNotIn("Vertex · 3.8 Flash", config.MODELS)

            config.SETTINGS["vertex_key"] = "AQ.test-express-key-1234"
            config.refresh_custom_models()
            self.assertIn("Vertex · 4 Argon", config.MODELS)
            self.assertEqual(config.MODELS["Vertex · 4 Argon"]["provider"], "vertex")
            self.assertEqual(config.MODELS["Vertex · 4 Argon"]["model"], "gemini-4-argon")
            self.assertNotIn("Vertex · 3.8 Flash", config.MODELS)

    async def test_call_vertex_express_mode_header_and_thinking_levels(self):
        config.SETTINGS["vertex_key"] = "AQ.secret-express-token-9999"
        lines = [
            'data: {"candidates":[{"content":{"parts":[{"text":"先想一下","thought":true}]}}]}',
            'data: {"candidates":[{"content":{"parts":[{"text":"你好世界"}]},"finishReason":"STOP"}],"usageMetadata":{"totalTokenCount":12,"thoughtsTokenCount":4}}',
        ]
        for effort, expected_level in (
            ("low", "LOW"),
            ("medium", "MEDIUM"),
            ("high", "HIGH"),
            ("xhigh", "HIGH"),
        ):
            client = _FakeAsyncClient(_FakeStreamResponse(lines))
            meta = {}
            with patch("ai_providers.httpx.AsyncClient", side_effect=lambda *a, **kw: client):
                chunks = [
                    c async for c in call_vertex.__wrapped__(
                        [{"role": "user", "content": "hi"}],
                        "gemini-4-argon",
                        meta,
                        reasoning_effort=effort,
                    )
                    if isinstance(c, str) and not isinstance(c, StreamActivity)
                ]
            self.assertEqual(chunks, ["你好世界"])
            self.assertEqual(meta["reasoning_content"], "先想一下")
            self.assertEqual(meta["total_tokens"], 12)
            args, kwargs = client.calls[0]
            url = args[1]
            self.assertEqual(
                url,
                "https://aiplatform.googleapis.com/v1/publishers/google/models/gemini-4-argon:streamGenerateContent?alt=sse",
            )
            self.assertNotIn("AQ.secret-express-token-9999", url)
            self.assertEqual(kwargs["headers"], {"x-goog-api-key": "AQ.secret-express-token-9999"})
            self.assertEqual(
                kwargs["json"]["generationConfig"]["thinkingConfig"],
                {"thinkingLevel": expected_level, "includeThoughts": True},
            )

    async def test_call_ai_forwards_reasoning_effort_to_vertex(self):
        missing_path = Path("D:/Temp/__nonexistent_vertex_credentials__.json")
        config.SETTINGS["vertex_key"] = "AQ.forward-test-key-5678"
        config.SETTINGS["siwc_reasoning_effort"] = "high"
        with patch.object(config, "VERTEX_CREDENTIALS_PATH", missing_path):
            config.refresh_custom_models()
            client = _FakeAsyncClient(_FakeStreamResponse([
                'data: {"candidates":[{"content":{"parts":[{"text":"ok"}]},"finishReason":"STOP"}],"usageMetadata":{"totalTokenCount":5}}',
            ]))
            with patch("ai_providers.httpx.AsyncClient", side_effect=lambda *a, **kw: client):
                chunks = [
                    c async for c in stream_ai(
                        [{"role": "user", "content": "hi"}],
                        model_key="Vertex · 4 Argon",
                        meta={},
                        include_device_context=False,
                    )
                    if isinstance(c, str) and not isinstance(c, StreamActivity)
                ]
            self.assertEqual(chunks, ["ok"])
            _, kwargs = client.calls[0]
            self.assertEqual(
                kwargs["json"]["generationConfig"]["thinkingConfig"],
                {"thinkingLevel": "HIGH", "includeThoughts": True},
            )

    async def test_settings_api_saves_and_masks_vertex_key(self):
        missing_path = Path("D:/Temp/__nonexistent_vertex_credentials__.json")
        with (
            patch.object(config, "VERTEX_CREDENTIALS_PATH", missing_path),
            patch("routes.settings.save_settings"),
        ):
            await update_settings(SettingsUpdate(vertex_key="  AQ.1234567890abcd  "))
            self.assertEqual(config.SETTINGS["vertex_key"], "AQ.1234567890abcd")
            self.assertIn("Vertex · 4 Argon", config.MODELS)

            data = await get_settings()
            self.assertEqual(data["vertex_key"], "AQ.1234567890abcd")
            self.assertEqual(data["vertex_key_masked"], "AQ.1*********abcd")


if __name__ == "__main__":
    unittest.main()
