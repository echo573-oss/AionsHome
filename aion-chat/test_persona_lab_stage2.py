"""阶段二验收测试：自动代聊、运行控制、人工接管、配置复制与维修室 Agent 结构化接口审批门禁。"""
from __future__ import annotations

import asyncio
import json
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
    os.environ["AIONSHOME_DATA_DIR"] = tempfile.mkdtemp(prefix="aionshome_plab_s2_", dir=str(_TMP_BASE))
_TMP_ROOT = Path(os.environ["AIONSHOME_DATA_DIR"]).resolve()
_TMP_ROOT.mkdir(parents=True, exist_ok=True)
_REAL_DATA_DIR = (Path(__file__).resolve().parent / "data").resolve()

_APP_DIR = Path(__file__).resolve().parent
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

import config
import database
import persona_lab_adapters  # noqa: F401
import persona_lab_autochat
import persona_lab_core
import repair_codex
import repair_persona_lab_tools
from fastapi import FastAPI
from fastapi.testclient import TestClient
from routes.persona_lab import router as persona_lab_router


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


class TestPersonaLabStage2(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _assert_test_isolation()
        self._case_dir = Path(tempfile.mkdtemp(prefix="case2_", dir=str(_TMP_ROOT)))
        self._orig_data_dir = config.DATA_DIR
        self._orig_config_db = config.DB_PATH
        self._orig_db_path = database.DB_PATH
        config.DATA_DIR = self._case_dir
        config.DB_PATH = self._case_dir / "chat.db"
        database.DB_PATH = config.DB_PATH
        await database.init_db()

        now = time.time()
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at) VALUES (?, 'event', ?, ?, 5, ?)",
                ("mem_secret_aion_1", "PRIVATE_AION_MEMORY_SHOULD_NOT_REACH_AGENT", "秘密", now - 100),
            )
            await db.commit()

        self._orig_models = dict(config.MODELS)
        config.MODELS.clear()
        config.MODELS.update({
            "Candidate-A": {"name": "Candidate A", "provider": "custom_openai", "model": "cand-a"},
            "Candidate-B": {"name": "Candidate B", "provider": "codex_cli", "model": "cand-b"},
            "Interviewer-Model": {"name": "Interviewer", "provider": "custom_openai", "model": "interviewer-1"},
        })

    async def asyncTearDown(self):
        await persona_lab_autochat.stop_all_auto_chats()
        config.MODELS.clear()
        config.MODELS.update(self._orig_models)
        config.DATA_DIR = self._orig_data_dir
        config.DB_PATH = self._orig_config_db
        database.DB_PATH = self._orig_db_path
        shutil.rmtree(self._case_dir, ignore_errors=True)

    async def test_auto_chat_free_mode_context_isolation_and_usage_separation(self):
        win = await persona_lab_core.create_lab_window(
            "aion",
            title="自动试聊测试",
            config_overrides={
                "model_key": "Candidate-A",
                "persona_mode": "replace",
                "persona_text": "SECRET_CANDIDATE_SYSTEM_PERSONA_XYZ",
                "include_memory_recall": False,
            },
        )
        agent_prompts_seen: list[str] = []
        round_counter = {"agent": 0, "cand": 0}

        async def _fake_stream(messages, model_key, meta=None, cancel_event=None, **kwargs):
            role = (meta or {}).get("_lab_caller_role")
            joined = "\n".join(str(m.get("content") or "") for m in messages)
            if role == "auto_agent":
                round_counter["agent"] += 1
                agent_prompts_seen.append(joined)
                if meta is not None:
                    meta["prompt_tokens"] = 50
                    meta["completion_tokens"] = 20
                yield f"代聊追问第{round_counter['agent']}句"
            else:
                round_counter["cand"] += 1
                if meta is not None:
                    meta["prompt_tokens"] = 100
                    meta["completion_tokens"] = 40
                yield f"候选回复第{round_counter['cand']}句"

        with (
            patch.object(persona_lab_core, "stream_ai", _fake_stream),
            patch.object(persona_lab_autochat, "stream_ai", _fake_stream),
        ):
            await persona_lab_autochat.start_auto_chat(
                win["id"],
                {
                    "agent_model_key": "Interviewer-Model",
                    "opening_message": "你好，今天我们随便聊聊秋天的散步路线吧。",
                    "guidance": "聊聊散步、咖啡和最近的心情",
                    "max_rounds": 3,
                },
            )
            # 等待后台任务完成 3 轮
            for _ in range(100):
                st = await persona_lab_autochat.get_auto_chat_status(win["id"])
                if not st["is_running"] and st["status"] == "completed":
                    break
                await asyncio.sleep(0.03)

        final_st = await persona_lab_autochat.get_auto_chat_status(win["id"])
        self.assertEqual(final_st["status"], "completed")
        self.assertEqual(final_st["auto_chat_state"]["completed_rounds"], 3)

        msgs = await persona_lab_core.list_lab_messages(win["id"])
        # 3 轮 = 6 条消息（3 条 user + 3 条 assistant）
        self.assertEqual(len(msgs), 6)
        # 第一条开场白原样发送，不经代聊模型改写
        self.assertEqual(msgs[0]["content"], "你好，今天我们随便聊聊秋天的散步路线吧。")
        self.assertEqual(msgs[0]["source"], "auto_agent")
        # 所有用户侧发言均为 auto_agent，绝不标记为 human
        self.assertTrue(all(m["source"] == "auto_agent" for m in msgs if m["role"] == "user"))
        self.assertTrue(all(m["source"] == "candidate_model" for m in msgs if m["role"] == "assistant"))
        # 开场白免掉一次代聊调用，所以 3 轮只有 2 次代聊模型调用 + 3 次候选模型调用
        self.assertEqual(round_counter["agent"], 2)
        self.assertEqual(round_counter["cand"], 3)

        # 代聊 Agent 绝不能看到被测人格的人设或私有记忆
        all_agent_ctx = "\n".join(agent_prompts_seen)
        self.assertNotIn("SECRET_CANDIDATE_SYSTEM_PERSONA_XYZ", all_agent_ctx)
        self.assertNotIn("PRIVATE_AION_MEMORY_SHOULD_NOT_REACH_AGENT", all_agent_ctx)
        self.assertIn("聊聊散步、咖啡和最近的心情", all_agent_ctx)

        # 候选模型与代聊 Agent 用量清晰分开统计
        usage = await persona_lab_core.get_window_usage_summary(win["id"])
        self.assertEqual(usage["candidate_model"]["calls"], 3)
        self.assertEqual(usage["candidate_model"]["input_tokens"], 300)
        self.assertEqual(usage["auto_agent"]["calls"], 2)
        self.assertEqual(usage["auto_agent"]["input_tokens"], 100)

        # 正式消息表仍为 0
        async with database.get_db() as db:
            cnt = (await (await db.execute("SELECT COUNT(*) FROM messages")).fetchone())[0]
            self.assertEqual(cnt, 0)

    async def test_pause_resume_duplicate_guard_and_human_takeover(self):
        win_a = await persona_lab_core.create_lab_window(
            "aion", config_overrides={"model_key": "Candidate-A", "include_memory_recall": False}
        )
        win_c = await persona_lab_core.create_lab_window(
            "connor", config_overrides={"model_key": "Candidate-A", "include_memory_recall": False}
        )
        first_round_started = asyncio.Event()

        async def _paced_stream(messages, model_key, meta=None, cancel_event=None, **kwargs):
            wid = (meta or {}).get("_lab_window_id")
            if wid == win_a["id"]:
                first_round_started.set()
            for _ in range(10):
                if cancel_event and cancel_event.is_set():
                    return
                await asyncio.sleep(0.015)
            role = (meta or {}).get("_lab_caller_role")
            yield f"{role}_reply_{wid}"

        with (
            patch.object(persona_lab_core, "stream_ai", _paced_stream),
            patch.object(persona_lab_autochat, "stream_ai", _paced_stream),
        ):
            await persona_lab_autochat.start_auto_chat(
                win_a["id"],
                {"agent_model_key": "Interviewer-Model", "opening_message": "开场A", "max_rounds": 4},
            )
            await persona_lab_autochat.start_auto_chat(
                win_c["id"],
                {"agent_model_key": "Interviewer-Model", "opening_message": "开场C", "max_rounds": 2},
            )

            # 防重复启动：正在运行中时再次 start 必须抛错
            with self.assertRaises(ValueError):
                await persona_lab_autochat.start_auto_chat(
                    win_a["id"],
                    {"agent_model_key": "Interviewer-Model", "max_rounds": 2},
                )

            await asyncio.wait_for(first_round_started.wait(), timeout=2.0)
            # 请求暂停岚的测试窗：应在当前轮结束后优雅暂停，同时不影响 Lumi 跑完
            await persona_lab_autochat.pause_auto_chat(win_a["id"])
            for _ in range(120):
                st_a = await persona_lab_autochat.get_auto_chat_status(win_a["id"])
                st_c = await persona_lab_autochat.get_auto_chat_status(win_c["id"])
                if not st_a["is_running"] and not st_c["is_running"]:
                    break
                await asyncio.sleep(0.02)

            self.assertEqual(st_a["status"], "paused")
            self.assertEqual(st_a["auto_chat_state"]["completed_rounds"], 1)
            self.assertEqual(st_c["status"], "completed")
            self.assertEqual(st_c["auto_chat_state"]["completed_rounds"], 2)

            # 恢复运行后再触发人工接管，必须阻止自动代聊继续发言并无缝插入真人发言
            await persona_lab_autochat.resume_auto_chat(win_a["id"])
            await asyncio.sleep(0.02)
            takeover_st = await persona_lab_autochat.human_takeover(win_a["id"])
            self.assertFalse(takeover_st["is_running"])
            self.assertIn(takeover_st["status"], ("paused", "stopped"))

            human_events = [
                ev async for ev in persona_lab_core.run_lab_turn_stream(win_a["id"], "现在由我亲自来聊", source="human")
            ]
            done_ev = next(e for e in human_events if e["type"] == "done")
            self.assertEqual(done_ev["status"], "ok")

        msgs_a = await persona_lab_core.list_lab_messages(win_a["id"])
        human_msgs = [m for m in msgs_a if m["source"] == "human"]
        self.assertEqual(len(human_msgs), 1)
        self.assertEqual(human_msgs[0]["content"], "现在由我亲自来聊")

    def test_repair_agent_tools_approval_boundary_and_e2e_orchestration(self):
        # 1. 验证维修室 TOOLS 已注册人格测试结构化工具
        tool_names = {t["name"] for t in repair_codex.TOOLS}
        self.assertTrue(repair_persona_lab_tools.ALL_PERSONA_LAB_TOOL_NAMES.issubset(tool_names))

        app = FastAPI()
        app.include_router(persona_lab_router)
        client = TestClient(app)

        def _testclient_http_caller(method: str, path: str, payload=None):
            resp = client.request(method, path, json=payload)
            if resp.status_code >= 400:
                raise RuntimeError(f"主服务返回错误 ({resp.status_code}): {resp.text}")
            return resp.json()

        # 2. 讨论阶段（writing=False）：只读工具放行，写入与启动工具必须被原生审批门禁拦截
        read_res = repair_persona_lab_tools.execute_persona_lab_tool(
            "persona_lab_list_personas_and_models",
            {},
            writing=False,
            http_caller=_testclient_http_caller,
        )
        self.assertGreaterEqual(len(read_res["personas"]), 2)

        for mut_tool, args in (
            ("persona_lab_create_window", {"persona_id": "aion", "title": "未授权创建"}),
            ("persona_lab_update_config", {"window_id": "plab_x", "config_overrides": {}}),
            ("persona_lab_clone_window", {"window_id": "plab_x"}),
            ("persona_lab_start_auto_chat", {"window_id": "plab_x", "agent_model_key": "Interviewer-Model"}),
            ("persona_lab_control_auto_chat", {"window_id": "plab_x", "action": "stop"}),
        ):
            with self.assertRaises(PermissionError, msg=f"{mut_tool} 在讨论阶段不应放行"):
                repair_persona_lab_tools.execute_persona_lab_tool(
                    mut_tool, args, writing=False, http_caller=_testclient_http_caller
                )

        # 3. 执行阶段（writing=True，即用户审核确认方案后）：Agent 可组合创建、复制、查询和读写记录
        created = repair_persona_lab_tools.execute_persona_lab_tool(
            "persona_lab_create_window",
            {
                "persona_id": "aion",
                "title": "Agent创建的候选A",
                "config_overrides": {"model_key": "Candidate-A", "include_memory_recall": False},
            },
            writing=True,
            http_caller=_testclient_http_caller,
        )
        wid = created["window"]["id"]

        cloned = repair_persona_lab_tools.execute_persona_lab_tool(
            "persona_lab_clone_window",
            {
                "window_id": wid,
                "title": "Agent复制的候选B",
                "config_overrides": {"model_key": "Candidate-B"},
            },
            writing=True,
            http_caller=_testclient_http_caller,
        )
        wid2 = cloned["window"]["id"]
        self.assertNotEqual(wid, wid2)
        self.assertEqual(cloned["window"]["config_snapshot"]["model_key"], "Candidate-B")

        listed = repair_persona_lab_tools.execute_persona_lab_tool(
            "persona_lab_list_windows",
            {"persona_id": "aion"},
            writing=False,
            http_caller=_testclient_http_caller,
        )
        self.assertEqual({w["id"] for w in listed["windows"]}, {wid, wid2})

        detail = repair_persona_lab_tools.execute_persona_lab_tool(
            "persona_lab_get_window",
            {"window_id": wid2},
            writing=False,
            http_caller=_testclient_http_caller,
        )
        self.assertEqual(detail["window"]["config_snapshot"]["provider"], "codex_cli")

        msgs = repair_persona_lab_tools.execute_persona_lab_tool(
            "persona_lab_read_messages",
            {"window_id": wid, "offset": 0, "limit": 20},
            writing=False,
            http_caller=_testclient_http_caller,
        )
        self.assertEqual(msgs["messages"], [])


if __name__ == "__main__":
    unittest.main()
