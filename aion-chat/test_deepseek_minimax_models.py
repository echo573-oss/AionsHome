"""DeepSeek V4.1 Flash 与 MiniMax M4 接入增量测试（隔离临时目录 + 模拟 SSE，不发外网）。"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

_TMP_BASE = Path(r"D:\Temp") if Path(r"D:\Temp").exists() else Path(tempfile.gettempdir())
if not os.environ.get("AIONSHOME_DATA_DIR"):
    os.environ["AIONSHOME_DATA_DIR"] = tempfile.mkdtemp(prefix="aionshome_ds_mm_", dir=str(_TMP_BASE))
_TMP_ROOT = Path(os.environ["AIONSHOME_DATA_DIR"]).resolve()
_TMP_ROOT.mkdir(parents=True, exist_ok=True)
_REAL_DATA_DIR = (Path(__file__).resolve().parent / "data").resolve()

_APP_DIR = Path(__file__).resolve().parent
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

import ai_providers
import capabilities
import config
import database
import native_working_memory as wm
import persona_lab_adapters  # noqa: F401
import persona_lab_autochat
import persona_lab_core
from fastapi import FastAPI
from fastapi.testclient import TestClient
from routes.settings import router as settings_router


def _assert_test_isolation():
    for label, p in (
        ("DATA_DIR", config.DATA_DIR),
        ("config.DB_PATH", config.DB_PATH),
        ("database.DB_PATH", database.DB_PATH),
    ):
        resolved = Path(p).resolve()
        assert not resolved.is_relative_to(_REAL_DATA_DIR), f"{label} 指向真实数据目录: {resolved}"
        assert resolved.is_relative_to(_TMP_ROOT), f"{label} 未位于隔离临时目录: {resolved}"


_assert_test_isolation()


class _FakeStreamResp:
    def __init__(self, lines: list[str], status_code: int = 200):
        self.status_code = status_code
        self._lines = lines

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def aiter_lines(self):
        for line in self._lines:
            yield line

    async def aread(self):
        return b"error"


class _FakeHttpClient:
    def __init__(self, resp: _FakeStreamResp):
        self._resp = resp
        self.calls: list[tuple[str, str, dict, dict]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def stream(self, method: str, url: str, json=None, headers=None):
        self.calls.append((method, url, json or {}, headers or {}))
        return self._resp


class TestDeepSeekAndMiniMaxModels(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _assert_test_isolation()
        self._case_dir = Path(tempfile.mkdtemp(prefix="case_dsmm_", dir=str(_TMP_ROOT)))
        self._orig_data_dir = config.DATA_DIR
        self._orig_config_db = config.DB_PATH
        self._orig_db_path = database.DB_PATH
        config.DATA_DIR = self._case_dir
        config.DB_PATH = self._case_dir / "chat.db"
        database.DB_PATH = config.DB_PATH
        wm.clear()
        await database.init_db()

        self._orig_settings = dict(config.SETTINGS)
        self._orig_models = dict(config.MODELS)
        config.SETTINGS[capabilities.CAPABILITY_SETTINGS_KEY] = {}
        config.refresh_custom_models()

    async def asyncTearDown(self):
        wm.clear()
        config.SETTINGS.clear()
        config.SETTINGS.update(self._orig_settings)
        config.MODELS.clear()
        config.MODELS.update(self._orig_models)
        config.DATA_DIR = self._orig_data_dir
        config.DB_PATH = self._orig_config_db
        database.DB_PATH = self._orig_db_path
        shutil.rmtree(self._case_dir, ignore_errors=True)

    async def test_models_registered_without_changing_default_and_lab_capabilities(self):
        self.assertIn("DeepSeek V4.1 Flash", config.MODELS)
        self.assertIn("MiniMax M4", config.MODELS)
        self.assertEqual(config.MODELS["DeepSeek V4.1 Flash"]["model"], "deepseek-flash")
        self.assertEqual(config.MODELS["MiniMax M4"]["model"], "MiniMax-M4")
        # 绝不修改默认模型
        self.assertNotIn(config.DEFAULT_MODEL, ("DeepSeek V4.1 Flash", "MiniMax M4"))

        for key in ("DeepSeek V4.1 Flash", "MiniMax M4"):
            caps = persona_lab_core.get_model_lab_capabilities(key)
            self.assertTrue(caps["allowed_in_lab"])
            self.assertFalse(caps["supports"]["base_instructions"])
            self.assertFalse(caps["supports"]["verbosity"])
            self.assertTrue(caps["supports"]["reasoning_effort"])
            self.assertTrue(caps["supports"]["temperature"])
            self.assertTrue(caps["supports"]["max_tokens"])

        # 岚、Lumi、代聊 Agent 均可直接选用
        win_a = await persona_lab_core.create_lab_window("aion", config_overrides={"model_key": "DeepSeek V4.1 Flash"})
        win_c = await persona_lab_core.create_lab_window("connor", config_overrides={"model_key": "MiniMax M4"})
        self.assertEqual(win_a["config_snapshot"]["model_id"], "deepseek-flash")
        self.assertEqual(win_c["config_snapshot"]["model_id"], "MiniMax-M4")

        auto_cfg = persona_lab_autochat.normalize_auto_chat_config({"agent_model_key": "DeepSeek V4.1 Flash", "max_rounds": 3})
        self.assertEqual(auto_cfg["agent_model_key"], "DeepSeek V4.1 Flash")

    async def test_deepseek_streaming_reasoning_cache_and_missing_key_error(self):
        # 两个 Key 均未配置时明确报错，不静默回退到其他模型
        config.SETTINGS["deepseek_key"] = ""
        config.SETTINGS["minimax_tts_key"] = ""
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "", "MINIMAX_API_KEY": ""}, clear=False):
            meta_empty = {}
            out = [c async for c in ai_providers.stream_ai(
                [{"role": "user", "content": "hi"}], "DeepSeek V4.1 Flash", meta=meta_empty, include_device_context=False
            )]
            self.assertTrue(any("未配置 MiniMax 或 DeepSeek API Key" in str(x) for x in out))

        # 未配独立 DeepSeek Key 但已配 MiniMax Key 时，自动复用 MiniMax Token Plan 走 DeepSeek-Flash
        config.SETTINGS["minimax_tts_key"] = "sk-cp-shared-minimax"
        mm_ds_client = _FakeHttpClient(_FakeStreamResp([
            'data: {"id":"ds_mm","model":"DeepSeek-Flash","choices":[{"delta":{"reasoning_content":"简短思考"},"finish_reason":null}]}',
            'data: {"id":"ds_mm","model":"DeepSeek-Flash","choices":[{"delta":{"content":"OK"},"finish_reason":"stop"}],"usage":{"prompt_tokens":41,"completion_tokens":20,"total_tokens":61}}',
            "data: [DONE]",
        ]))
        meta_mm = {"reasoning_effort": "low"}
        with (
            patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}, clear=False),
            patch.object(ai_providers, "acquire_http_client", return_value=mm_ds_client),
            patch("system_logs._publish"),
            patch("system_logs.save_log"),
        ):
            chunks_mm = [
                c async for c in ai_providers.stream_ai(
                    [{"role": "user", "content": "测试"}],
                    "DeepSeek V4.1 Flash",
                    meta=meta_mm,
                    include_device_context=False,
                )
            ]
        text_mm = [c for c in chunks_mm if isinstance(c, str) and not c.startswith(ai_providers.CLI_STATUS_PREFIX)]
        self.assertEqual("".join(text_mm), "OK")
        self.assertEqual(meta_mm.get("reasoning_content"), "简短思考")
        _m, mm_url, mm_payload, mm_headers = mm_ds_client.calls[0]
        self.assertIn("api.minimaxi.com/v1/chat/completions", mm_url)
        self.assertEqual(mm_payload["model"], "DeepSeek-Flash")
        self.assertTrue(mm_payload["reasoning_split"])
        self.assertEqual(mm_headers["Authorization"], "Bearer sk-cp-shared-minimax")

        # 配置独立 DeepSeek Key 后优先直连 DeepSeek 官方
        config.SETTINGS["deepseek_key"] = "sk-ds-fake-test"
        fake_client = _FakeHttpClient(_FakeStreamResp([
            'data: {"id":"ds1","model":"DeepSeek-V4.1-Flash-1214","choices":[{"delta":{"reasoning_content":"先想一下"},"finish_reason":null}]}',
            'data: {"id":"ds1","model":"DeepSeek-V4.1-Flash-1214","choices":[{"delta":{"content":"你好呀"},"finish_reason":"stop"}]}',
            'data: {"id":"ds1","model":"DeepSeek-V4.1-Flash-1214","choices":[],"usage":{"prompt_tokens":200,"completion_tokens":30,"total_tokens":230,"prompt_cache_hit_tokens":128}}',
            "data: [DONE]",
        ]))
        meta = {"reasoning_effort": "max"}
        with (
            patch.object(ai_providers, "acquire_http_client", return_value=fake_client),
            patch("system_logs._publish"),
            patch("system_logs.save_log"),
        ):
            chunks = [
                c async for c in ai_providers.stream_ai(
                    [{"role": "user", "content": "测试"}],
                    "DeepSeek V4.1 Flash",
                    meta=meta,
                    temperature=0.8,
                    max_tokens=1024,
                    include_device_context=False,
                )
            ]

        text_chunks = [c for c in chunks if isinstance(c, str) and not c.startswith(ai_providers.CLI_STATUS_PREFIX)]
        self.assertEqual("".join(text_chunks), "你好呀")
        self.assertEqual(meta.get("reasoning_content"), "先想一下")
        self.assertEqual(meta.get("prompt_tokens"), 200)
        self.assertEqual(meta.get("completion_tokens"), 30)
        self.assertEqual(meta.get("cached_tokens"), 128)
        self.assertEqual(len(fake_client.calls), 1)
        _method, url, payload, headers = fake_client.calls[0]
        self.assertIn("api.deepseek.com", url)
        self.assertEqual(payload["model"], "deepseek-flash")
        self.assertEqual(payload["thinking"], {"type": "enabled"})
        self.assertEqual(payload["reasoning_effort"], "max")
        self.assertEqual(payload["max_tokens"], 1024)
        self.assertNotIn("temperature", payload)  # 思考模式下不发无效 temperature
        self.assertEqual(headers["Authorization"], "Bearer sk-ds-fake-test")

    async def test_minimax_streaming_reasoning_split_temp_clamp_and_cache(self):
        config.SETTINGS["minimax_tts_key"] = "sk-cp-minimax-fake"
        fake_client = _FakeHttpClient(_FakeStreamResp([
            'data: {"id":"mm1","model":"MiniMax-M4","choices":[{"delta":{"reasoning_content":"梳理思路"},"finish_reason":null}]}',
            'data: {"id":"mm1","model":"MiniMax-M4","choices":[{"delta":{"content":"OK"},"finish_reason":"stop"}],"usage":{"prompt_tokens":90,"completion_tokens":15,"total_tokens":105,"prompt_tokens_details":{"cached_tokens":64}}}',
            "data: [DONE]",
        ]))
        meta = {"reasoning_effort": "high"}
        with (
            patch.object(ai_providers, "acquire_http_client", return_value=fake_client),
            patch("system_logs._publish"),
            patch("system_logs.save_log"),
        ):
            chunks = [
                c async for c in ai_providers.stream_ai(
                    [{"role": "user", "content": "回复OK"}],
                    "MiniMax M4",
                    meta=meta,
                    temperature=1.8,
                    max_tokens=2048,
                    include_device_context=False,
                )
            ]
        text_chunks = [c for c in chunks if isinstance(c, str) and not c.startswith(ai_providers.CLI_STATUS_PREFIX)]
        self.assertEqual("".join(text_chunks), "OK")
        self.assertEqual(meta.get("reasoning_content"), "梳理思路")
        self.assertEqual(meta.get("prompt_tokens"), 90)
        self.assertEqual(meta.get("cached_tokens"), 64)
        _method, url, payload, _headers = fake_client.calls[0]
        self.assertIn("api.minimaxi.com/v1/chat/completions", url)
        self.assertEqual(payload["model"], "MiniMax-M4")
        self.assertTrue(payload["reasoning_split"])
        self.assertEqual(payload["reasoning_effort"], "high")
        self.assertEqual(payload["temperature"], 1.0)  # 超过 1.0 安全钳制

    def test_settings_api_deepseek_key_roundtrip_and_mask(self):
        app = FastAPI()
        app.include_router(settings_router)
        client = TestClient(app)

        with patch("routes.settings.save_settings"):
            put_res = client.put("/api/settings", json={"deepseek_key": "sk-test-deepseek-9999"})
        self.assertEqual(put_res.status_code, 200)
        get_res = client.get("/api/settings")
        self.assertEqual(get_res.status_code, 200)
        data = get_res.json()
        self.assertEqual(data["deepseek_key"], "sk-test-deepseek-9999")
        self.assertIn("***", data["deepseek_key_masked"])
        self.assertNotIn("deepseek", data["deepseek_key_masked"])


if __name__ == "__main__":
    unittest.main()
