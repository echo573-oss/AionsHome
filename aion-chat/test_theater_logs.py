import asyncio
import os
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

_TEMP = Path(tempfile.gettempdir()).resolve()
_WORK = Path(tempfile.mkdtemp(prefix="aion-theater-logs-")).resolve()
os.environ.setdefault("AIONSHOME_DATA_DIR", str(_WORK))
_SAFE = Path(os.environ["AIONSHOME_DATA_DIR"]).resolve()
assert _SAFE.is_relative_to(_TEMP)

import httpx
from fastapi import FastAPI

import ai_providers
import config
import database
import system_logs
import theater_logs
import window_toc
from routes import theater

assert Path(config.DATA_DIR).resolve() == _SAFE
assert all(Path(value).resolve().is_relative_to(_SAFE) for value in (config.DB_PATH, database.DB_PATH))


class TheaterLogsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = _WORK / self._testMethodName
        tmp.mkdir()
        self.enterContext(patch.object(theater_logs, "LOG_DB_PATH", tmp / "theater_system_logs.db"))
        self.enterContext(patch.object(theater_logs, "_DELETED", set()))
        self.enterContext(patch.object(database, "DB_PATH", tmp / "chat.db"))
        self.save_shared = self.enterContext(patch.object(system_logs, "save_log"))
        self.broadcast_shared = self.enterContext(patch.object(system_logs, "_broadcast", AsyncMock()))
        await database.init_db()
        async with database.get_db() as db:
            await db.executemany(
                "INSERT INTO theater_conversations(id,title,created_at,updated_at) VALUES(?,?,1,1)",
                [("stage-a", "甲"), ("stage-b", "乙")],
            )
            await db.commit()

    async def test_http_request_uses_real_outbound_payload_shape_and_is_private(self):
        sent = []

        async def handler(request):
            sent.append(request)
            return httpx.Response(200, content=(
                'data: {"choices":[{"delta":{"content":"继续"},"finish_reason":"stop"}]}\n\n'
                'data: [DONE]\n\n'
            ).encode())

        @asynccontextmanager
        async def fake_http(*args, **kwargs):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                yield client

        messages = [
            {"role": "system", "content": "角色卡"},
            {"role": "user", "content": [
                {"type": "text", "text": "前情摘要：旧物归还。"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,MEDIA_BYTES_DO_NOT_SAVE"}},
            ]},
        ]
        cfg = {"base_url": "https://not-used.example/v1", "model": "test-model",
               "api_key": "sk-secret_example123", "use_default_reasoning_effort": False}
        with patch.object(ai_providers, "acquire_http_client", fake_http), \
             patch.object(ai_providers, "build_multimodal_messages", return_value=messages), \
             system_logs.theater_log_context("stage-a", "reply"):
            chunks = [c async for c in ai_providers.call_custom_openai(messages, cfg, {}, .35, 123)]
        self.assertTrue(sent)
        self.assertIn("继续", "".join(chunks))
        rows = theater_logs.recent("stage-a")
        self.assertEqual(len(rows), 1)
        self.assertNotIn("dispatched_request", rows[0])
        entry = theater_logs.detail("stage-a", rows[0]["log_id"])
        payload = entry["dispatched_request"]
        self.assertEqual(entry["prompt_source"], "dispatch")
        self.assertEqual(payload["temperature"], .35)
        self.assertEqual(payload["max_tokens"], 123)
        self.assertEqual(payload["reasoning_effort"], "high")
        self.assertEqual(payload["messages"][0]["content"], "角色卡")
        self.assertIn("前情摘要", payload["messages"][1]["content"][0]["text"])
        self.assertNotIn("MEDIA_BYTES_DO_NOT_SAVE", str(entry))
        self.assertNotIn(cfg["api_key"], str(entry))
        self.assertNotIn("output_text", entry)
        self.assertIsNone(theater_logs.detail("stage-b", entry["log_id"]))
        self.save_shared.assert_not_called()
        self.broadcast_shared.assert_not_awaited()

    async def test_cli_full_text_persists_and_requires_local_scope(self):
        text = "这是真正发出的提示词\n" + "甲" * 16000 + "\napi_key=SECRET_TO_REDACT123"
        instr = theater_logs.LOG_DB_PATH.parent / "instructions.md"
        instr.write_text("指令文件原文", encoding="utf-8")
        @system_logs.logged_ai_call("codex_sentinel", model="test-luna")
        async def fake(prompt):
            await system_logs.record_cli_prompt(text, instructions_file=instr, developer="传给线路的开发指令")
            return "{}"

        with system_logs.theater_log_context("stage-a", "compress", source_count=8, first_id="m1", last_id="m8"):
            await fake("不是实际发送的文本")
        head = theater_logs.recent("stage-a")[0]
        self.save_shared.assert_not_called()
        self.assertEqual(head["theater"]["source_count"], 8)
        app = FastAPI()
        app.include_router(theater.router)
        root = "/api/theater/conversations/stage-a/system-logs"
        path = root + "/" + head["log_id"]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
            base_url="http://localhost:8080",
        ) as client:
            good = await client.get(path)
            self.assertEqual(good.status_code, 200)
            self.assertEqual(good.headers["cache-control"], "no-store")
            self.assertNotIn("SECRET_TO_REDACT123", good.text)
            sent = good.json()["dispatched_request"]["messages"]
            self.assertEqual(sent[0]["content"], "指令文件原文")
            self.assertEqual(sent[1]["content"], "传给线路的开发指令")
            self.assertIn("甲" * 16000, sent[2]["content"])
            self.assertNotIn("不是实际发送", good.text)
            wrong_scope = await client.get(path.replace("stage-a", "stage-b"))
            self.assertEqual(wrong_scope.status_code, 404)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("10.1.2.3", 50000)),
            base_url="http://localhost:8080",
        ) as remote:
            self.assertEqual((await remote.get(path)).status_code, 403)

        await asyncio.to_thread(theater_logs.purge_conversation, "stage-a")
        self.assertEqual(theater_logs.recent("stage-a"), [])
        with system_logs.theater_log_context("stage-a", "compress"):
            await fake("删除后的迟到提交")
        self.assertEqual(theater_logs.recent("stage-a"), [])

    async def test_reply_and_background_compression_reach_same_theater_log(self):
        async with database.get_db() as db:
            await db.executemany(
                "INSERT INTO theater_messages(id,conv_id,role,content,created_at) VALUES(?,'stage-a','user',?,?)",
                [(f"m{i:02}", f"旧剧情第{i}条", i + 1) for i in range(20)],
            )
            await db.commit()

        @system_logs.logged_ai_call("test-sentinel")
        async def compress(prompt, *, model_key=""):
            await system_logs.record_cli_prompt(prompt)
            return '{"chapters":[{"start_idx":1,"end_idx":8,"title":"雨夜","summary":"带伞去见面。"}]}'

        @system_logs.logged_ai_call("test-reply")
        async def stream(messages, model, meta=None, **kwargs):
            await system_logs.record_sent_messages(messages, payload={"messages": messages, "model": model})
            yield "下一幕开始。"

        with patch.object(window_toc, "schedule_check"), patch.object(window_toc, "_call_toc_model", compress), \
             patch.object(theater, "stream_ai", stream), patch.object(theater.manager, "broadcast", AsyncMock()):
            await window_toc.update_scope_state("theater", "stage-a", enabled=True)
            self.assertTrue((await window_toc.process_scope_incremental("theater", "stage-a"))["ok"])
            response = await theater.send_message("stage-a", theater.MsgCreate(content="接下来呢？"))
            async for _ in response.body_iterator:
                pass
        reply, compressed = theater_logs.recent("stage-a")
        self.assertEqual(reply["theater"]["operation"], "reply")
        self.assertTrue(reply["theater"]["recap"])
        self.assertIn("带伞去见面", str(theater_logs.detail("stage-a", reply["log_id"])["dispatched_request"]))
        self.assertEqual(compressed["theater"]["operation"], "compress")
        self.assertEqual(compressed["theater"]["first_id"], "m00")
        self.assertEqual(compressed["theater"]["last_id"], "m07")
        self.assertEqual(theater_logs.recent("stage-b"), [])
