"""「寄往以后」AionsHome 真实调用链隔离与集成回归测试。

验证：
1. 真实 private_model_call() + stream_ai() 链路：写信内容 0 写入 system_logs.db、chat.db 与 persona_lab_* 表；
2. 复用 chat_branching（7d662a9）：注册 target_type="future_letter" 适配器 + 跨月份分层均匀随机抽样；
3. 正式聊天 [FUTURE_LETTER_REQUEST:...] 零正文泄露桥接（私聊与聊天室对称）；
4. FastAPI 路由端到端：423 拆封门禁、列表零正文、本机回环/Origin 保护；
5. 备份与恢复白名单同步登记校验。
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# 在 import 任何业务模块前隔离数据目录，绝不碰真实 aion-chat/data
_TMP_DIR = tempfile.TemporaryDirectory()
_TMP_PATH = Path(_TMP_DIR.name)
os.environ.setdefault("AIONSHOME_DATA_DIR", str(_TMP_PATH))
os.environ["AIONSHOME_LIFE_DIARY_ROOT"] = str(_TMP_PATH / "life_diary")

import backup_service
import config
import database
import system_logs
from chat_branching import create_chat_branch, list_branch_targets
from database import get_db, init_db
from future_letters.aionshome_adapter import (
    get_host,
    get_store,
    process_formal_chat_letter_requests,
)
from future_letters.campaign import WritingCampaignManager
from scripts import restore_backup


class TestFutureLettersAionsHomeIntegration(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # 严格断言隔离目录（AGENTS.md 硬规则：绝不指向仓库真实 aion-chat/data）
        live_repo_data = (Path(__file__).resolve().parent / "data").resolve()
        expected_dir = Path(os.environ["AIONSHOME_DATA_DIR"]).resolve()
        assert Path(config.DATA_DIR).resolve() == expected_dir
        assert Path(config.DATA_DIR).resolve() != live_repo_data
        assert Path(config.DB_PATH).resolve().is_relative_to(expected_dir)
        assert Path(database.DB_PATH).resolve().is_relative_to(expected_dir)

    async def asyncSetUp(self) -> None:
        await init_db()

    def test_backup_and_restore_whitelists_include_future_letters(self):
        self.assertIn("future_letters.db", backup_service.EXTRA_DBS)
        self.assertIn("future_letters_attachments", backup_service.EXTRA_DIRS)
        self.assertIn("future_letters.db", restore_backup._DB_FILENAMES)

    async def test_real_stream_ai_private_isolation_zero_system_log_and_zero_chat_db_leak(self):
        secret_body = "ULTRA_SECRET_FUTURE_LETTER_BODY_88421"
        observed: list[dict] = []

        async def _fake_call_vertex(messages, model, meta, temperature=None, max_tokens=None, **kwargs):
            observed.append({
                "in_private": system_logs.is_private_model_call(),
                "ephemeral": meta.get("_ephemeral_session"),
                "sandbox_no_tools": meta.get("_sandbox_no_tools"),
                "model_key": meta.get("_model_key"),
            })
            yield json.dumps({
                "action": "seal_letter",
                "letter": {
                    "recipient_id": "user",
                    "title": "私密链路校验信",
                    "body": secret_body,
                    "unlock_mode": "scheduled",
                    "unlock_at": "2029-01-01",
                },
                "continue": False,
            }, ensure_ascii=False)

        fake_models = {
            "test-locked-vertex": {
                "name": "Test Locked Vertex",
                "provider": "vertex",
                "model": "gemini-test-locked",
                "vision": False,
            }
        }
        with patch.dict(config.MODELS, fake_models, clear=False), \
             patch("ai_providers.MODELS", config.MODELS), \
             patch("persona_lab_core.MODELS", config.MODELS), \
             patch("ai_providers.call_vertex", side_effect=_fake_call_vertex):
            host = get_host()
            store = get_store()
            mgr = WritingCampaignManager(store, host)
            camp = mgr.create_campaign(
                title="真实隔离验证",
                actor_id="aion",
                locked_model_key="test-locked-vertex",
                explicit_opportunities=[{"writing_mode": "quiet_solitude"}],
            )
            done = await mgr.run_campaign_inline(camp["id"])

        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["letters_sealed"], 1)
        self.assertEqual(len(observed), 1)
        self.assertTrue(observed[0]["in_private"])
        self.assertTrue(observed[0]["ephemeral"])
        self.assertTrue(observed[0]["sandbox_no_tools"])
        self.assertEqual(observed[0]["model_key"], "test-locked-vertex")

        # 确认 system_logs.db 中没有任何本次私密写信内容
        log_db = Path(system_logs.LOG_DB_PATH)
        if log_db.exists():
            con = sqlite3.connect(str(log_db))
            try:
                rows = con.execute("SELECT prompt_messages, output_text FROM logs").fetchall()
                blob = json.dumps(rows, ensure_ascii=False)
                self.assertNotIn(secret_body, blob)
            finally:
                con.close()

        # 确认 chat.db 的正式聊天表与记忆表中均零泄露
        async with get_db() as db:
            for sql in (
                "SELECT content FROM messages",
                "SELECT content FROM memories",
                "SELECT content FROM chatroom_messages",
                "SELECT content FROM persona_lab_messages",
            ):
                cur = await db.execute(sql)
                rows = await cur.fetchall()
                self.assertNotIn(secret_body, json.dumps([r[0] for r in rows], ensure_ascii=False))

    async def test_chat_branch_target_and_stratified_random_sampling(self):
        self.assertIn("future_letter", list_branch_targets())

        # 构造两个不同月份的历史私聊窗口
        ts_old = 1704067200.0  # 2024-01-01
        ts_recent = 1764547200.0  # 2025-12-01
        async with get_db() as db:
            await db.execute(
                "INSERT OR REPLACE INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                ("conv_old", "旧日冬天", ts_old, ts_old),
            )
            await db.execute(
                "INSERT OR REPLACE INTO messages (id, conv_id, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
                ("m_old_1", "conv_old", "user", "那天雪很大", ts_old),
            )
            await db.execute(
                "INSERT OR REPLACE INTO messages (id, conv_id, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
                ("m_old_2", "conv_old", "assistant", "嗯，我们喝了热可可。", ts_old + 5),
            )
            await db.execute(
                "INSERT OR REPLACE INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                ("conv_recent", "最近日常", ts_recent, ts_recent),
            )
            await db.execute(
                "INSERT OR REPLACE INTO messages (id, conv_id, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
                ("m_rec_1", "conv_recent", "user", "今天买了橘子", ts_recent),
            )
            await db.commit()

        fake_models = {
            "test-branch-model": {"name": "Branch Model", "provider": "vertex", "model": "v-branch"},
        }
        with patch.dict(config.MODELS, fake_models, clear=False), \
             patch("persona_lab_core.MODELS", config.MODELS):
            branched = await create_chat_branch(
                "aion",
                "conv_old",
                "m_old_2",
                target_type="future_letter",
                title="重访那场雪",
                config_overrides={"model_key": "test-branch-model"},
            )
        self.assertEqual(branched["target_type"], "future_letter")
        self.assertFalse(branched["auto_started"])
        opp = branched["opportunity"]
        self.assertEqual(opp["writing_mode"], "revisit_branch")
        self.assertEqual(opp["branch_spec"]["source_window_id"], "conv_old")
        self.assertEqual(opp["branch_spec"]["source_message_id"], "m_old_2")

        # 排除 conv_recent 后随机回忆必命中 conv_old
        host = get_host()
        excerpt = await host.sample_random_memory_excerpt("aion", exclude_window_ids={"conv_recent"})
        self.assertIsNotNone(excerpt)
        self.assertEqual(excerpt.source_window_id, "conv_old")

    async def test_formal_chat_zero_body_writing_request_bridge(self):
        raw = "晚安，祝你好梦。[FUTURE_LETTER_REQUEST:今晚聊到海边灯塔很有感触|free_roam]"
        cleaned, created = await process_formal_chat_letter_requests(
            raw, actor="aion", source_window_id="conv_live_1"
        )
        self.assertEqual(cleaned, "晚安，祝你好梦。")
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["origin"], "formal_chat_request")
        self.assertEqual(created[0]["writing_mode"], "free_roam")
        self.assertEqual(created[0]["status"], "pending")

    async def test_fastapi_routes_and_local_guard(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from routes.future_letters import router as fl_router

        app = FastAPI()
        app.include_router(fl_router)

        with TestClient(app, base_url="http://127.0.0.1:8080") as client:
            # 1. 封存一封定时信：返回公开信封不含正文
            resp = client.post(
                "/api/future-letters/letters",
                json={
                    "author_id": "user",
                    "recipient_id": "user",
                    "title": "API 定时信",
                    "body": "API_SECRET_TEXT_443",
                    "unlock_mode": "scheduled",
                    "unlock_at": "2030-05-01",
                    "idempotency_key": "api-idem-1",
                },
            )
            self.assertEqual(resp.status_code, 201)
            data = resp.json()
            self.assertNotIn("body", data["envelope"])
            lid = data["envelope"]["id"]

            # 2. 未到期拆封与重读均返回 423 Locked
            r_open = client.post(f"/api/future-letters/letters/{lid}/open", json={"viewer_id": "user"})
            self.assertEqual(r_open.status_code, 423)
            r_read = client.get(f"/api/future-letters/letters/{lid}/content?viewer_id=user")
            self.assertEqual(r_read.status_code, 423)

            # 3. 列表不含正文
            r_list = client.get("/api/future-letters/letters?viewer_id=user")
            self.assertEqual(r_list.status_code, 200)
            self.assertNotIn("API_SECRET_TEXT_443", r_list.text)

            # 4. 本机校验保护：跨站 Origin 调 /campaigns POST 必须被 403 拒绝
            r_csrf = client.post(
                "/api/future-letters/campaigns",
                headers={"Origin": "https://evil.example"},
                json={"actor_id": "aion", "locked_model_key": "x"},
            )
            self.assertEqual(r_csrf.status_code, 403)


if __name__ == "__main__":
    unittest.main()
