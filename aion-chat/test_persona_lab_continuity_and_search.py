"""测试窗口上下文连续性（热会话隔离 + 通用滚动工作记忆）与只读主动记忆搜索验收测试。"""
from __future__ import annotations

import asyncio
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
    os.environ["AIONSHOME_DATA_DIR"] = tempfile.mkdtemp(prefix="aionshome_plab_cont_", dir=str(_TMP_BASE))
_TMP_ROOT = Path(os.environ["AIONSHOME_DATA_DIR"]).resolve()
_TMP_ROOT.mkdir(parents=True, exist_ok=True)
_REAL_DATA_DIR = (Path(__file__).resolve().parent / "data").resolve()

_APP_DIR = Path(__file__).resolve().parent
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

import active_memory_search
import ai_providers
import capabilities
import chatroom
import config
import context_builder
import database
import memory
import native_working_memory as wm
import persona_lab_adapters
import persona_lab_autochat
import persona_lab_core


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


class TestPersonaLabContinuityAndSearch(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _assert_test_isolation()
        self._case_dir = Path(tempfile.mkdtemp(prefix="case_cont_", dir=str(_TMP_ROOT)))
        self._orig_data_dir = config.DATA_DIR
        self._orig_config_db = config.DB_PATH
        self._orig_db_path = database.DB_PATH
        config.DATA_DIR = self._case_dir
        config.DB_PATH = self._case_dir / "chat.db"
        database.DB_PATH = config.DB_PATH
        wm.clear()
        await database.init_db()

        now = time.time()
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO conversations(id, title, created_at, updated_at) VALUES ('formal_conv', '正式窗', ?, ?)",
                (now - 5000, now - 5000),
            )
            await db.execute(
                "INSERT INTO memories(id, type, content, keywords, importance, created_at) VALUES (?, 'event', ?, ?, 3, ?)",
                ("mem_aion_silver", "岚和知在青石巷旧书店淘到一本绝版诗集", "青石巷,旧书店,绝版诗集", now - 30 * 86400),
            )
            await db.execute(
                "INSERT INTO chatroom_memories(id, room_id, scope, content, keywords, importance, created_at) "
                "VALUES (?, 'room_c1', 'connor', ?, ?, 3, ?)",
                ("mem_connor_vinyl", "Lumi在天台修好了老式磁带随身听", "天台,磁带随身听", now - 30 * 86400),
            )
            await db.commit()

        self._orig_models = dict(config.MODELS)
        self._orig_settings = dict(config.SETTINGS)
        config.SETTINGS[capabilities.CAPABILITY_SETTINGS_KEY] = {}
        config.MODELS.clear()
        config.MODELS.update({
            "Codex-Hot": {"name": "Codex Hot", "provider": "codex_cli", "model": "gpt-hot"},
            "HTTP-Rolling": {
                "name": "HTTP Rolling",
                "provider": "custom_openai",
                "model": "http-roll-1",
                "base_url": "https://example.invalid/v1",
                "api_key": "fake",
            },
        })

    async def asyncTearDown(self):
        wm.clear()
        config.MODELS.clear()
        config.MODELS.update(self._orig_models)
        config.SETTINGS.clear()
        config.SETTINGS.update(self._orig_settings)
        config.DATA_DIR = self._orig_data_dir
        config.DB_PATH = self._orig_config_db
        database.DB_PATH = self._orig_db_path
        shutil.rmtree(self._case_dir, ignore_errors=True)

    async def test_hot_session_isolation_per_window_and_role(self):
        win_a1 = await persona_lab_core.create_lab_window("aion", config_overrides={"model_key": "Codex-Hot"})
        win_a2 = await persona_lab_core.create_lab_window("aion", config_overrides={"model_key": "Codex-Hot"})
        win_c1 = await persona_lab_core.create_lab_window("connor", config_overrides={"model_key": "Codex-Hot"})

        _, meta_a1_cand, _, _ = persona_lab_core._build_provider_call_args(win_a1, win_a1["config_snapshot"], caller_role="candidate_model")
        _, meta_a1_agent, _, _ = persona_lab_core._build_provider_call_args(win_a1, win_a1["config_snapshot"], caller_role="auto_agent")
        _, meta_a2_cand, _, _ = persona_lab_core._build_provider_call_args(win_a2, win_a2["config_snapshot"], caller_role="candidate_model")
        _, meta_c1_cand, _, _ = persona_lab_core._build_provider_call_args(win_c1, win_c1["config_snapshot"], caller_role="candidate_model")
        formal_meta = {"_conv_id": "formal_conv"}

        for m in (meta_a1_cand, meta_a1_agent, meta_a2_cand, meta_c1_cand):
            self.assertTrue(ai_providers._should_use_persistent_cli_session(m))

        scopes = {
            ai_providers._codex_session_scope_key(m)
            for m in (meta_a1_cand, meta_a1_agent, meta_a2_cand, meta_c1_cand, formal_meta)
        }
        self.assertEqual(len(scopes), 5)

        # 二次回复带 _parent_log_id 必须走一次性进程
        followup_meta = {**meta_a1_cand, "_parent_log_id": "log_123"}
        self.assertFalse(ai_providers._should_use_persistent_cli_session(followup_meta))

        # 覆盖 Base Instructions 改变 instructions_file，不会污染正式文件
        f_default = ai_providers._resolve_codex_instructions_file({})
        f_override = ai_providers._resolve_codex_instructions_file({"_codex_base_instructions_override": "LAB_ONLY_BASE_V2"})
        self.assertNotEqual(f_default, f_override)

    async def test_general_api_rolling_working_memory_reused_and_isolated(self):
        # 1. 第一轮召回岚的正式记忆，第二轮无新召回时应通过通用 native_working_memory 滚动保留进上下文
        win_a = await persona_lab_core.create_lab_window(
            "aion", config_overrides={"model_key": "HTTP-Rolling", "include_memory_recall": True}
        )
        win_c = await persona_lab_core.create_lab_window(
            "connor", config_overrides={"model_key": "HTTP-Rolling", "include_memory_recall": True}
        )

        sent_payloads: list[list[dict]] = []

        async def _fake_custom_openai(messages, cfg, meta=None, temperature=None, max_tokens=None, request_timeout=120):
            sent_payloads.append(list(messages))
            if meta is not None:
                meta["prompt_tokens"] = 80
                meta["completion_tokens"] = 20
                meta["cached_tokens"] = 40
            yield "收到啦"

        async def _fake_embed(_text, **_kwargs):
            return None

        round_idx = {"n": 0}

        async def _fake_digest(_recent):
            round_idx["n"] += 1
            if round_idx["n"] == 1:
                return {"keywords": ["青石巷", "旧书店", "绝版诗集"], "topic": "旧书店", "is_search_needed": False}
            return {"keywords": ["天气"], "topic": "闲聊", "is_search_needed": False}

        with (
            patch.object(memory, "get_embedding", _fake_embed),
            patch.object(chatroom, "get_embedding", _fake_embed),
            patch.object(persona_lab_adapters, "instant_digest", _fake_digest),
            patch.object(ai_providers, "call_custom_openai", _fake_custom_openai),
            patch.object(ai_providers, "with_current_device_context", side_effect=lambda m: m),
        ):
            _ = [e async for e in persona_lab_core.run_lab_turn_stream(win_a["id"], "还记得青石巷旧书店的绝版诗集吗？")]
            _ = [e async for e in persona_lab_core.run_lab_turn_stream(win_a["id"], "今天天气不错")]

        self.assertEqual(len(sent_payloads), 2)
        turn2_text = "\n".join(str(m.get("content") or "") for m in sent_payloads[1])
        # 第二轮没有命中新记忆，但通用 native_working_memory 滚动保留了第一轮召回的正式记忆
        self.assertIn("本次谈话先前想起的经历", turn2_text)
        self.assertIn("青石巷旧书店", turn2_text)
        # 缓存命中统计正确传递
        logs = await persona_lab_core.list_lab_logs(win_a["id"])
        self.assertEqual(logs[0]["usage"]["cached_tokens"], 40)
        self.assertTrue(logs[0]["usage"]["cache_hit"])

        # 确认正式窗口和 Lumi 测试窗口的工作记忆均未受到岚测试窗口的影响
        self.assertNotIn(("private", "formal_conv", "aion"), wm._windows)
        self.assertNotIn(("lab", f"{win_c['id']}:candidate_model", "connor"), wm._windows)
        self.assertIn(("lab", f"{win_a['id']}:candidate_model", "aion"), wm._windows)

        # 删除测试窗口自动清理该实验窗口的工作记忆
        await persona_lab_core.delete_lab_window(win_a["id"])
        self.assertNotIn(("lab", f"{win_a['id']}:candidate_model", "aion"), wm._windows)

    async def test_readonly_active_memory_search_and_side_effect_blocking(self):
        win_a = await persona_lab_core.create_lab_window(
            "aion", config_overrides={"model_key": "HTTP-Rolling", "include_memory_recall": False}
        )
        win_c = await persona_lab_core.create_lab_window(
            "connor", config_overrides={"model_key": "HTTP-Rolling", "include_memory_recall": False}
        )

        call_records: list[dict] = []

        async def _fake_stream_ai(messages, model_key, meta=None, cancel_event=None, **kwargs):
            call_records.append({"messages": list(messages), "meta": dict(meta or {})})
            if not (meta or {}).get("_parent_log_id"):
                pid = (meta or {}).get("_lab_persona_id")
                if pid == "aion":
                    # 岚主动搜索自己的记忆，并尝试越权搜 Lumi 记忆
                    yield "[MEMORY_SEARCH:青石巷|detail][MEMORY_SEARCH:磁带随身听|detail]"
                else:
                    # Lumi 主动搜索自己的记忆，并尝试越权搜岚记忆
                    yield "[MEMORY_SEARCH:磁带随身听|detail][MEMORY_SEARCH:青石巷|detail]"
            else:
                # 二次回复拿到检索回执，同时混入一个有副作用的 [MEMORY:...] 写入指令测试拦截
                yield "查到了！[MEMORY:FORBIDDEN_WRITE_IN_FOLLOWUP][HOME:开客厅灯] 我已经确认细节。"

        async def _fake_embed(_text, **_kwargs):
            return None

        with (
            patch.object(active_memory_search, "get_embedding", _fake_embed),
            patch.object(persona_lab_core, "stream_ai", _fake_stream_ai),
        ):
            ev_a = [e async for e in persona_lab_core.run_lab_turn_stream(win_a["id"], "帮我查查青石巷旧书店的事")]
            ev_c = [e async for e in persona_lab_core.run_lab_turn_stream(win_c["id"], "帮我查查天台随身听的事")]

        done_a = next(e for e in ev_a if e["type"] == "done")
        done_c = next(e for e in ev_c if e["type"] == "done")
        self.assertEqual(done_a["status"], "ok")
        self.assertEqual(done_c["status"], "ok")

        # 验证产生了首轮 + 二次回复共 4 次调用，且二次回复带 _parent_log_id（一次性进程）
        self.assertEqual(len(call_records), 4)
        aion_followup_prompt = "\n".join(str(m.get("content") or "") for m in call_records[1]["messages"])
        connor_followup_prompt = "\n".join(str(m.get("content") or "") for m in call_records[3]["messages"])
        self.assertTrue(call_records[1]["meta"].get("_parent_log_id"))
        self.assertTrue(call_records[3]["meta"].get("_parent_log_id"))

        # 权限隔离验证：岚搜到了青石巷诗集但搜不到 Lumi 磁带随身听；Lumi 搜到了磁带随身听但搜不到岚青石巷诗集
        self.assertIn("绝版诗集", aion_followup_prompt)
        self.assertNotIn("老式磁带随身听", aion_followup_prompt)
        self.assertIn("老式磁带随身听", connor_followup_prompt)
        self.assertNotIn("绝版诗集", connor_followup_prompt)

        # 有副作用的写入与设备指令在二次回复里依然被严格拦截
        self.assertIn("memory_write", {b["kind"] for b in done_a["blocked_tools"]})
        self.assertIn("smart_home", {b["kind"] for b in done_a["blocked_tools"]})
        self.assertNotIn("[MEMORY:", done_a["message"]["content"])
        self.assertTrue(any(str(r.get("store", "")).startswith("active_memory_search") for r in done_a["recalled_memories"]))

        # 正式记忆库未被写入任何副作用内容
        async with database.get_db() as db:
            rows = await (await db.execute("SELECT content FROM memories")).fetchall()
            self.assertNotIn("FORBIDDEN_WRITE_IN_FOLLOWUP", " ".join(r[0] for r in rows))

    async def test_rename_preserves_rolling_working_memory(self):
        win_a = await persona_lab_core.create_lab_window(
            "aion", title="原窗口名", config_overrides={"model_key": "HTTP-Rolling", "include_memory_recall": True}
        )
        sent_payloads: list[list[dict]] = []

        async def _fake_custom_openai(messages, cfg, meta=None, temperature=None, max_tokens=None, request_timeout=120):
            sent_payloads.append(list(messages))
            yield "好的"

        async def _fake_embed(_text, **_kwargs):
            return None

        round_idx = {"n": 0}

        async def _fake_digest(_recent):
            round_idx["n"] += 1
            if round_idx["n"] == 1:
                return {"keywords": ["青石巷", "旧书店", "绝版诗集"], "topic": "旧书店", "is_search_needed": False}
            return {"keywords": ["天气"], "topic": "闲聊", "is_search_needed": False}

        with (
            patch.object(memory, "get_embedding", _fake_embed),
            patch.object(persona_lab_adapters, "instant_digest", _fake_digest),
            patch.object(ai_providers, "call_custom_openai", _fake_custom_openai),
            patch.object(ai_providers, "with_current_device_context", side_effect=lambda m: m),
        ):
            _ = [e async for e in persona_lab_core.run_lab_turn_stream(win_a["id"], "青石巷旧书店那本诗集")]
            wm_key = ("lab", f"{win_a['id']}:candidate_model", "aion")
            self.assertIn(wm_key, wm._windows)

            # 单纯重命名测试窗口，绝不清空滚动工作记忆
            renamed = await persona_lab_core.rename_lab_window(win_a["id"], "改名后的窗口")
            self.assertEqual(renamed["title"], "改名后的窗口")
            self.assertIn(wm_key, wm._windows)

            _ = [e async for e in persona_lab_core.run_lab_turn_stream(win_a["id"], "今天风挺舒服")]

        turn2_text = "\n".join(str(m.get("content") or "") for m in sent_payloads[1])
        self.assertIn("本次谈话先前想起的经历", turn2_text)
        self.assertIn("青石巷旧书店", turn2_text)

    async def test_active_search_followup_usage_accounting_and_cancellation(self):
        win_u = await persona_lab_core.create_lab_window(
            "aion", config_overrides={"model_key": "HTTP-Rolling", "include_memory_recall": False}
        )

        # 1. 验证首轮 + 二次回复模型用量全部准确计入且不重复统计
        async def _fake_stream_with_usage(messages, model_key, meta=None, cancel_event=None, **kwargs):
            if not (meta or {}).get("_parent_log_id"):
                if meta is not None:
                    meta["prompt_tokens"] = 100
                    meta["completion_tokens"] = 15
                    meta["cached_tokens"] = 20
                    meta["system_log_id"] = "syslog_first"
                yield "[MEMORY_SEARCH:青石巷|detail]"
            else:
                if meta is not None:
                    meta["prompt_tokens"] = 220
                    meta["completion_tokens"] = 45
                    meta["cached_tokens"] = 80
                    meta["system_log_id"] = "syslog_followup"
                    meta["reasoning_content"] = "核对检索结果"
                yield "找到了，是在青石巷旧书店淘到的绝版诗集。"

        async def _fake_embed(_text, **_kwargs):
            return None

        with (
            patch.object(active_memory_search, "get_embedding", _fake_embed),
            patch.object(persona_lab_core, "stream_ai", _fake_stream_with_usage),
        ):
            evs = [e async for e in persona_lab_core.run_lab_turn_stream(win_u["id"], "查一下旧书店")]

        done = next(e for e in evs if e["type"] == "done")
        self.assertEqual(done["status"], "ok")
        self.assertEqual(done["usage"]["input_tokens"], 320)
        self.assertEqual(done["usage"]["output_tokens"], 60)
        self.assertEqual(done["usage"]["cached_tokens"], 100)
        self.assertEqual(done["usage"]["call_count"], 2)

        logs = await persona_lab_core.list_lab_logs(win_u["id"])
        self.assertEqual(len(logs), 2)
        summary = await persona_lab_core.get_window_usage_summary(win_u["id"])
        self.assertEqual(summary["candidate_model"]["calls"], 2)
        self.assertEqual(summary["candidate_model"]["input_tokens"], 320)
        self.assertEqual(summary["candidate_model"]["output_tokens"], 60)
        self.assertEqual(summary["candidate_model"]["cached_tokens"], 100)

        # 2. 验证检索期间停止/取消立即中止，不再发二次回复请求
        win_c1 = await persona_lab_core.create_lab_window(
            "aion", config_overrides={"model_key": "HTTP-Rolling", "include_memory_recall": False}
        )
        search_entered = asyncio.Event()
        followup_called = {"count": 0}

        async def _slow_search(*args, **kwargs):
            search_entered.set()
            await asyncio.sleep(5)
            return []

        async def _stream_trigger_search(messages, model_key, meta=None, cancel_event=None, **kwargs):
            if not (meta or {}).get("_parent_log_id"):
                yield "[MEMORY_SEARCH:青石巷|detail]"
            else:
                followup_called["count"] += 1
                yield "不应执行"

        async def _collect(wid, text):
            return [e async for e in persona_lab_core.run_lab_turn_stream(wid, text)]

        with (
            patch.object(persona_lab_core, "search_actor_memories", _slow_search),
            patch.object(persona_lab_core, "stream_ai", _stream_trigger_search),
        ):
            t1 = asyncio.create_task(_collect(win_c1["id"], "慢检索取消测试"))
            await asyncio.wait_for(search_entered.wait(), timeout=2.0)
            self.assertTrue(persona_lab_core.cancel_lab_generation(win_c1["id"]))
            evs_c1 = await asyncio.wait_for(t1, timeout=2.0)

        done_c1 = next(e for e in evs_c1 if e["type"] == "done")
        self.assertEqual(done_c1["status"], "cancelled")
        self.assertEqual(followup_called["count"], 0)

        # 3. 验证二次回复生成期间人工接管可立即中断并记为 cancelled
        win_c2 = await persona_lab_core.create_lab_window(
            "aion", config_overrides={"model_key": "HTTP-Rolling", "include_memory_recall": False}
        )
        followup_entered = asyncio.Event()

        async def _stream_slow_followup(messages, model_key, meta=None, cancel_event=None, **kwargs):
            if not (meta or {}).get("_parent_log_id"):
                yield "[MEMORY_SEARCH:青石巷|detail]"
            else:
                followup_entered.set()
                for _ in range(40):
                    if cancel_event and cancel_event.is_set():
                        return
                    await asyncio.sleep(0.02)
                yield "不应完成"

        with (
            patch.object(active_memory_search, "get_embedding", _fake_embed),
            patch.object(persona_lab_core, "stream_ai", _stream_slow_followup),
        ):
            t2 = asyncio.create_task(_collect(win_c2["id"], "二次回复人工接管取消测试"))
            await asyncio.wait_for(followup_entered.wait(), timeout=2.0)
            await persona_lab_autochat.human_takeover(win_c2["id"])
            evs_c2 = await asyncio.wait_for(t2, timeout=2.0)

        done_c2 = next(e for e in evs_c2 if e["type"] == "done")
        self.assertEqual(done_c2["status"], "cancelled")
        summary_c2 = await persona_lab_core.get_window_usage_summary(win_c2["id"])
        self.assertEqual(summary_c2["candidate_model"]["cancelled_calls"], 1)


if __name__ == "__main__":
    unittest.main()
