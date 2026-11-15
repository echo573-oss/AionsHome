import sys
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ai_providers
import config
from codex_app_server import CodexAppServerEvent
from routes import chatroom as chatroom_routes
from routes import settings as settings_routes


class CodexVerbosityNormalizationTests(unittest.TestCase):
    def test_normalizes_supported_values_and_defaults_to_high(self):
        self.assertEqual(config.normalize_codex_verbosity(None), "high")
        self.assertEqual(config.normalize_codex_verbosity(""), "high")
        self.assertEqual(config.normalize_codex_verbosity("invalid"), "high")
        self.assertEqual(config.normalize_codex_verbosity(" LOW "), "low")
        self.assertEqual(config.normalize_codex_verbosity("Medium"), "medium")
        self.assertEqual(config.normalize_codex_verbosity("HIGH"), "high")


class CodexVerbosityCommandAndLoggingTests(unittest.IsolatedAsyncioTestCase):
    def test_build_codex_chat_command_reads_settings_and_explicit_override(self):
        with patch.object(ai_providers, "SETTINGS", {"codex_verbosity": "low"}):
            cmd_from_settings = ai_providers._build_codex_chat_command(
                "node", "codex.js", "workspace", "gpt-5.6-sol"
            )
            self.assertIn('model_verbosity="low"', cmd_from_settings)

            cmd_explicit = ai_providers._build_codex_chat_command(
                "node", "codex.js", "workspace", "gpt-5.6-sol", verbosity="medium"
            )
            self.assertIn('model_verbosity="medium"', cmd_explicit)

        with patch.object(ai_providers, "SETTINGS", {"codex_verbosity": "bogus"}):
            cmd_fallback = ai_providers._build_codex_chat_command(
                "node", "codex.js", "workspace", "gpt-5.6-sol"
            )
            self.assertIn('model_verbosity="high"', cmd_fallback)

    async def test_call_codex_cli_passes_configured_verbosity_and_logs_actual_sent(self):
        seen = {}

        async def fake_stream(command, **_kwargs):
            seen["command"] = list(command)
            yield CodexAppServerEvent("text_delta", text="ok")
            yield CodexAppServerEvent("completed")

        def fake_record_gen(**kwargs):
            seen["actual_sent"] = kwargs.get("actual_sent")

        with (
            patch.object(ai_providers, "_CODEX_SCRIPT", "codex.js"),
            patch.object(ai_providers, "_CODEX_COMPANION_INSTRUCTIONS_FILE", Path(__file__)),
            patch.object(ai_providers, "SETTINGS", {"codex_verbosity": "medium", "siwc_reasoning_effort": "low"}),
            patch.object(ai_providers, "stream_codex_app_server", fake_stream),
            patch.object(ai_providers, "_build_codex_chat_environment", return_value={}),
            patch.object(ai_providers, "get_cli_version", return_value="0.167.0"),
            patch.object(ai_providers, "record_runtime_info"),
            patch.object(ai_providers, "record_cli_prompt"),
            patch.object(ai_providers, "record_generation_params", side_effect=fake_record_gen),
        ):
            chunks = [
                c
                async for c in ai_providers.call_codex_cli(
                    [{"role": "user", "content": "hi"}],
                    "gpt-5.6-sol",
                )
            ]

        self.assertEqual(chunks, ["ok"])
        self.assertIn('model_verbosity="medium"', seen["command"])
        self.assertEqual(seen["actual_sent"]["model_verbosity"], "medium")

    async def test_stream_ai_forwards_codex_verbosity_setting(self):
        seen = {}

        async def fake_call_codex_cli(messages, model, meta=None, temperature=None, max_tokens=None,
                                      reasoning_effort=None, verbosity=None):
            seen["reasoning_effort"] = reasoning_effort
            seen["verbosity"] = verbosity
            yield "hi"

        with (
            patch.dict(ai_providers.MODELS, {"Codex-5.6-Sol": {"provider": "codex_cli", "model": "gpt-5.6-sol"}}),
            patch.object(ai_providers, "SETTINGS", {"codex_verbosity": "low", "siwc_reasoning_effort": "high"}),
            patch.object(ai_providers, "call_codex_cli", fake_call_codex_cli),
        ):
            chunks = [
                c
                async for c in ai_providers.stream_ai(
                    [{"role": "user", "content": "hello"}],
                    "Codex-5.6-Sol",
                )
            ]

        self.assertEqual(chunks, ["hi"])
        self.assertEqual(seen["reasoning_effort"], "high")
        self.assertEqual(seen["verbosity"], "low")


class CodexVerbositySettingsApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_settings_endpoints_read_update_and_expose_chatroom_config(self):
        stored = {}
        with (
            patch.object(settings_routes, "SETTINGS", stored),
            patch.object(settings_routes, "save_settings"),
            patch.object(config, "SETTINGS", stored),
        ):
            initial = await settings_routes.get_settings()
            self.assertEqual(initial["codex_verbosity"], "high")

            res = await settings_routes.update_codex_verbosity(
                settings_routes.CodexVerbosityUpdate(codex_verbosity="low")
            )
            self.assertEqual(res, {"ok": True, "codex_verbosity": "low"})
            self.assertEqual(stored["codex_verbosity"], "low")

            after = await settings_routes.get_settings()
            self.assertEqual(after["codex_verbosity"], "low")

            invalid_res = await settings_routes.update_codex_verbosity(
                settings_routes.CodexVerbosityUpdate(codex_verbosity="unexpected")
            )
            self.assertEqual(invalid_res, {"ok": True, "codex_verbosity": "high"})
            self.assertEqual(stored["codex_verbosity"], "high")

            await settings_routes.update_settings(settings_routes.SettingsUpdate(codex_verbosity="medium"))
            self.assertEqual(stored["codex_verbosity"], "medium")

            pub = chatroom_routes._public_chatroom_config({})
            self.assertEqual(pub["codex_verbosity"], "medium")


if __name__ == "__main__":
    unittest.main()
