"""US 路由测试：不读本机凭证，不请求 Google。"""

import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import vertex_route as route


class VertexUSRoutingTests(unittest.TestCase):
    def test_argon_us_uses_adc_and_streaming(self):
        legacy = Mock(side_effect=AssertionError("Unexpected legacy credentials"))
        credential = Mock(valid=False, token="test-access-token")
        with patch.object(route, "load_vertex_us_credentials", return_value=credential) as load:
            url, headers = route.vertex_endpoint(
                "gemini-4-argon", "test-express-key", legacy,
                stream=True, us_project="example-project",
            )
        self.assertEqual(url, "https://aiplatform.us.rep.googleapis.com/v1/projects/example-project/locations/us/publishers/google/models/gemini-4-argon:streamGenerateContent?alt=sse")
        self.assertEqual(headers, {"Authorization": "Bearer test-access-token", "x-goog-user-project": "example-project"})
        load.assert_called_once_with(route.VERTEX_US_ADC_PATH, "example-project")
        credential.refresh.assert_called_once()
        legacy.assert_not_called()

    def test_only_argon_uses_us_and_other_models_keep_express(self):
        for model, project in (("gemini-4-argon", None), ("other-model", "example-project")):
            with self.subTest(model=model):
                url, headers = route.vertex_endpoint(model, "test-express-key", Mock(), us_project=project)
                self.assertEqual(url, f"https://aiplatform.googleapis.com/v1/publishers/google/models/{model}:generateContent")
                self.assertEqual(headers, {"x-goog-api-key": "test-express-key"})

    def test_service_account_still_uses_global_without_opt_in(self):
        credentials = Mock(valid=True, project_id="example-project", token="test-access-token")
        url, headers = route.vertex_endpoint("gemini-4-argon", None, lambda: credentials)
        self.assertIn("/projects/example-project/locations/global/", url)
        self.assertEqual(headers, {"Authorization": "Bearer test-access-token"})

    def test_missing_switch_means_legacy(self):
        with patch.object(Path, "read_text", side_effect=FileNotFoundError):
            self.assertIsNone(route.vertex_us_project("gemini-4-argon"))
        with patch.object(Path, "read_text", return_value="example-project\n") as read:
            self.assertIsNone(route.vertex_us_project("other-model"))
            read.assert_not_called()

    def test_token_refresh_retries_once_on_transient_error(self):
        from google.auth.exceptions import TransportError

        credential = Mock(valid=False, project_id="example-project", token="fresh-token")
        credential.refresh.side_effect = [TransportError("hourly rotation race"), None]
        with patch.object(route.time, "sleep") as sleep_mock:
            url, headers = route.vertex_endpoint("gemini-4-argon", None, lambda: credential)
        self.assertIn("/projects/example-project/locations/global/", url)
        self.assertEqual(headers, {"Authorization": "Bearer fresh-token"})
        self.assertEqual(credential.refresh.call_count, 2)
        sleep_mock.assert_called_once_with(route._VERTEX_REFRESH_RETRY_DELAY)


class VertexUSChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_chat_entrypoint_preserves_vertex_behavior_in_us(self):
        from ai_providers import call_vertex
        from stream_safety import StreamActivity
        from test_vertex_express import _FakeAsyncClient, _FakeStreamResponse

        client = _FakeAsyncClient(_FakeStreamResponse([
            'data: {"candidates":[{"content":{"parts":[{"text":"你好"}]},"finishReason":"STOP"}],"usageMetadata":{"totalTokenCount":12}}',
        ]))
        with (
            patch("ai_providers.vertex_us_project", return_value="example-project"),
            patch("ai_providers.get_key", return_value="test-express-key"),
            patch("ai_providers.httpx.AsyncClient", return_value=client),
            patch.object(route, "load_vertex_us_credentials", return_value=Mock(valid=True, token="test-access-token")),
        ):
            chunks = [
                c async for c in call_vertex.__wrapped__(
                    [{"role": "user", "content": "hi"}], "gemini-4-argon", {},
                    reasoning_effort="low",
                )
                if isinstance(c, str) and not isinstance(c, StreamActivity)
            ]
        self.assertEqual(chunks, ["你好"])
        args, kwargs = client.calls[0]
        self.assertIn("aiplatform.us.rep.googleapis.com", args[1])
        self.assertNotIn("x-goog-api-key", kwargs["headers"])
        self.assertEqual(kwargs["json"]["generationConfig"]["thinkingConfig"]["thinkingLevel"], "LOW")
