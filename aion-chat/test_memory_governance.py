"""记忆治理综合回归测试：覆盖向量治理、中文 FTS5、RRF/降级/时间排序、过期替代链及离线标尺。"""

from __future__ import annotations

import atexit
from datetime import datetime, timedelta
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

_BOOT_TMP = tempfile.TemporaryDirectory(prefix="aion_gov_boot_")
atexit.register(_BOOT_TMP.cleanup)
os.environ["AIONSHOME_DATA_DIR"] = _BOOT_TMP.name

import aiosqlite
from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
import database

for _label, _path in (
    ("config.DATA_DIR", config.DATA_DIR),
    ("config.DB_PATH", config.DB_PATH),
    ("database.DB_PATH", database.DB_PATH),
):
    _abs_p = os.path.abspath(str(_path))
    _abs_r = os.path.abspath(_BOOT_TMP.name)
    assert os.path.commonpath([_abs_p, _abs_r]) == _abs_r, f"{_label} 未隔离到临时目录: {_abs_p}"

import active_memory_search
import chatroom
import eval_memory_ruler
import memory
import memory_fts
import memory_ranking
import memory_vectors
from routes import memory_library


class _IsolatedDbMixin:
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="aion_gov_case_")
        self.tmp_dir = self.tmp.name
        self.db_path = Path(self.tmp_dir) / "test_gov.db"
        self.patches = [
            patch.object(config, "DATA_DIR", Path(self.tmp_dir)),
            patch.object(config, "DB_PATH", self.db_path),
            patch.object(database, "DB_PATH", self.db_path),
        ]
        for p in self.patches:
            p.start()
        self.assertEqual(
            os.path.commonpath([os.path.abspath(str(database.DB_PATH)), os.path.abspath(self.tmp_dir)]),
            os.path.abspath(self.tmp_dir),
        )
        memory.clear_embedding_cache()
        memory.clear_vector_index_cache()
        await database.init_db()

    async def asyncTearDown(self):
        memory.clear_vector_index_cache()
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()


class MemoryVectorGovernanceTests(_IsolatedDbMixin, unittest.IsolatedAsyncioTestCase):
    async def test_model_fingerprint_and_compatibility_never_leak_secret(self):
        cfg = {
            "use_openai": True,
            "base_url": "https://api.Example.COM/v1/embeddings",
            "model": "text-embedding-3-large",
            "api_key": "sk-super-secret-value",
        }
        key = memory_vectors.current_embedding_model_key(cfg)
        self.assertEqual(key, "openai:api.example.com:text-embedding-3-large")
        self.assertNotIn("secret", key)
        self.assertTrue(memory_vectors.embedding_model_compatible("", key))
        self.assertTrue(memory_vectors.embedding_model_compatible(key, key))
        self.assertFalse(memory_vectors.embedding_model_compatible("gemini:text-embedding-004", key))

    async def test_vector_index_generation_invalidation_and_model_isolation(self):
        cfg = {"use_openai": True, "base_url": "https://v.test/v1", "model": "v1", "api_key": "k"}
        m_key = memory_vectors.current_embedding_model_key(cfg)
        now = time.time()
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, content, type, created_at, embedding, embedding_model, archive_state) "
                "VALUES ('m1', '龙井茶真好喝', 'daily', ?, ?, ?, 'active')",
                (now, memory._pack_embedding([1.0, 0.0]), m_key),
            )
            await db.execute(
                "INSERT INTO memories (id, content, type, created_at, embedding, embedding_model, archive_state) "
                "VALUES ('m_old', '旧模型向量噪声', 'daily', ?, ?, ?, 'active')",
                (now, memory._pack_embedding([1.0, 0.0]), "openai:v.test:legacy-v0"),
            )
            await db.commit()

        fetch_calls = 0

        async def fetch(db):
            nonlocal fetch_calls
            fetch_calls += 1
            cur = await db.execute(
                "SELECT id, content, embedding, embedding_model FROM memories WHERE COALESCE(archive_state,'active')='active'"
            )
            return [dict(zip([d[0] for d in cur.description], r)) for r in await cur.fetchall()]

        idx = memory_vectors.MemoryVectorIndex()
        async with database.get_db() as db:
            rows1, sims1, miss1 = await idx.load_and_score(
                db, store_key="main", current_model=m_key, query_vec=[1.0, 0.0], fetch_rows_fn=fetch
            )
            rows2, sims2, _ = await idx.load_and_score(
                db, store_key="main", current_model=m_key, query_vec=[1.0, 0.0], fetch_rows_fn=fetch
            )
        self.assertEqual(fetch_calls, 1)
        self.assertEqual(miss1, 1)
        sim_map = {r["id"]: s for r, s in zip(rows1, sims1)}
        self.assertAlmostEqual(sim_map["m1"], 1.0, places=4)
        self.assertEqual(sim_map["m_old"], 0.0)
        self.assertEqual(sims1, sims2)

        # 插入新记忆应由 SQLite 触发器递增 memory_index_generations.gen 并自动使缓存失效
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, content, type, created_at, embedding, embedding_model, archive_state) "
                "VALUES ('m2', '新增桂花乌龙茶', 'daily', ?, ?, ?, 'active')",
                (now + 10, memory._pack_embedding([0.0, 1.0]), m_key),
            )
            await db.commit()
            rows3, _, _ = await idx.load_and_score(
                db, store_key="main", current_model=m_key, query_vec=[1.0, 0.0], fetch_rows_fn=fetch
            )
        self.assertEqual(fetch_calls, 2)
        self.assertEqual({r["id"] for r in rows3}, {"m1", "m_old", "m2"})

    async def test_pending_vectors_backfill_and_concurrent_edit_guard(self):
        now = time.time()
        m_key = "openai:local:m1"
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, content, type, created_at, embedding, embedding_model, archive_state) "
                "VALUES ('m_miss', '待补算原始内容', 'daily', ?, NULL, '', 'active')",
                (now,),
            )
            await db.execute(
                "INSERT INTO memories (id, content, type, created_at, embedding, embedding_model, archive_state) "
                "VALUES ('m_conc', '将被并发修改的内容', 'daily', ?, NULL, '', 'active')",
                (now - 5,),
            )
            await db.commit()

        async def embed_with_concurrent_edit(text: str):
            if "并发修改" in text:
                async with database.get_db() as db2:
                    await db2.execute("UPDATE memories SET content='已被用户中途改写' WHERE id='m_conc'")
                    await db2.commit()
            return [0.6, 0.8]

        res = await memory_vectors.backfill_missing_vectors(
            database.get_db, "main", embed_fn=embed_with_concurrent_edit, current_model=m_key, max_items=4, time_budget_s=2.0
        )
        self.assertEqual(res["filled"], 1)

        async with database.get_db() as db:
            db.row_factory = aiosqlite.Row
            row_miss = await (await db.execute("SELECT embedding, embedding_model FROM memories WHERE id='m_miss'")).fetchone()
            row_conc = await (await db.execute("SELECT content, embedding FROM memories WHERE id='m_conc'")).fetchone()
        self.assertIsNotNone(row_miss["embedding"])
        self.assertEqual(row_miss["embedding_model"], m_key)
        self.assertEqual(row_conc["content"], "已被用户中途改写")
        self.assertIsNone(row_conc["embedding"])


class MemoryFtsGovernanceTests(_IsolatedDbMixin, unittest.IsolatedAsyncioTestCase):
    async def test_fts_tokenization_triggers_cascade_delete_and_version_rebuild(self):
        self.assertEqual(memory_fts.build_fts_match_query("喝"), "")
        fq = memory_fts.build_fts_match_query("咖啡机 2026-11-10")
        self.assertIn('"咖啡 啡机"', fq)
        self.assertIn('"2026y11m10d"', fq)

        now = time.time()
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO conversations (id, title, created_at, updated_at) VALUES ('c1', '测试会话', ?, ?)",
                (now, now),
            )
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at) VALUES ('msg1', 'c1', 'user', '把铜钥匙放进红木抽屉里了', ?)",
                (now,),
            )
            # 无 id 插入（兼容旧单测习惯）不得被触发器 NOT NULL 约束拒掉
            await db.execute(
                "INSERT INTO chatroom_memories (room_id, scope, content, keywords, created_at) VALUES ('r1', 'connor', '旧式无主键值记录', '兼容', ?)",
                (now,),
            )
            await db.execute(
                "INSERT INTO chatroom_memories (id, room_id, scope, content, keywords, created_at) VALUES ('cr_lamp1', 'r1', 'connor', '书房台灯换了灯泡', '台灯', ?)",
                (now,),
            )
            await db.commit()

            hits = await memory_fts.search_messages_fts(db, "aion", "红木抽屉")
            self.assertEqual([r["id"] for r in hits], ["msg1"])

            rec_hits = await memory_fts.search_records_fts(db, "chatroom", "台灯")
            self.assertIn("cr_lamp1", rec_hits)

            # ON DELETE CASCADE 删会话时，BEFORE DELETE 触发器必须清理对应 FTS 消息
            await db.execute("DELETE FROM conversations WHERE id='c1'")
            await db.commit()
            after_cascade = await memory_fts.search_messages_fts(db, "aion", "红木抽屉")
            self.assertEqual(after_cascade, [])

            # 篡改 records 版本指纹时只重建 records 作用域并写回新版本
            await db.execute(
                "UPDATE memory_index_meta SET value='old-tokenizer:0' WHERE key='fts_records_version'"
            )
            await db.commit()
            ok = await memory_fts.ensure_fts_ready(db, scope="records", time_budget_s=5.0)
            self.assertTrue(ok)
            ver = await (
                await db.execute("SELECT value FROM memory_index_meta WHERE key='fts_records_version'")
            ).fetchone()
            self.assertEqual(ver[0], memory_fts.FTS_VERSION)


class MemoryRankingAndDegradedTests(_IsolatedDbMixin, unittest.IsolatedAsyncioTestCase):
    async def test_time_window_parser_and_noise_guarded_degraded_recall(self):
        ref = datetime(2026, 11, 25, 14, 0, 0)
        y_start, y_end = memory_ranking.extract_query_time_window("昨天发生了什么", now=ref)
        self.assertIsNotNone(y_start)
        self.assertEqual(datetime.fromtimestamp(y_start).day, 24)
        self.assertGreater(y_end, y_start)
        self.assertEqual(memory_ranking.extract_query_time_window("2026-02-30", now=ref), (None, None))

        now = ref.timestamp()
        yesterday = (ref - timedelta(days=1)).timestamp()
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, embedding, archive_state) "
                "VALUES ('m_cam', 'important', '昨天下午把徕卡旁轴相机送去做快门保养', '[\"徕卡相机\",\"快门保养\"]', 0.7, ?, ?, ?, ?, 'active')",
                (yesterday, yesterday, yesterday, memory._pack_embedding([1.0, 0.0])),
            )
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, embedding, archive_state) "
                "VALUES ('m_hi', 'daily', '普通晚安天气闲聊记录', '[\"日常\"]', 0.4, ?, ?, 'active')",
                (now, memory._pack_embedding([0.0, 1.0])),
            )
            await db.commit()

        with patch.object(memory, "get_embedding", new=AsyncMock(return_value=None)):
            recalled, _ = await memory.recall_memories("昨天送修的徕卡相机和快门保养怎么样了", top_k=3)
            self.assertEqual([m["id"] for m in recalled], ["m_cam"])
            self.assertTrue(recalled[0]["degraded_recall"])
            self.assertGreater(recalled[0]["time_bonus"], 0.0)

            empty_noise, _ = await memory.recall_memories("晚安好梦哈哈今天天气不错", top_k=3)
            self.assertEqual(empty_noise, [])


class SupersedeWorkflowAndSearchTests(_IsolatedDbMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.app = FastAPI()
        self.app.include_router(memory_library.router)
        self.client = TestClient(self.app)

    async def asyncTearDown(self):
        self.client.close()
        await super().asyncTearDown()

    async def test_supersede_api_validation_detail_delete_and_anti_staleness_search(self):
        now = time.time()
        b_p = patch.object(memory_library, "_broadcast", new=AsyncMock())
        b_p.start()
        self.addCleanup(b_p.stop)

        cfg = {"use_openai": True, "base_url": "https://api.local/v1", "model": "m1", "api_key": "k"}
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, embedding, embedding_model, archive_state, review_state, unresolved) "
                "VALUES ('m_old1', 'important', '坚决不吃折耳根，闻到味道都受不了', '[\"折耳根\",\"忌口\"]', 0.8, ?, ?, 'openai:api.local:m1', 'active', 'pending', 1)",
                (now - 2000, memory._pack_embedding([1.0, 0.0])),
            )
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, embedding, embedding_model, archive_state, review_state) "
                "VALUES ('m_new', 'important', '最近去贵州出差竟然习惯并喜欢上凉拌折耳根了', '[\"折耳根\",\"饮食变化\"]', 0.9, ?, ?, 'openai:api.local:m1', 'active', 'pending')",
                (now - 100, memory._pack_embedding([0.96, 0.28])),
            )
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, embedding, embedding_model, archive_state, superseded_by) "
                "VALUES ('m_anc0', 'important', '最初试吃凉拌草根觉得怪', '[\"最初试吃\"]', 0.5, ?, NULL, '', 'cold', 'm_old1')",
                (now - 5000,),
            )
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, embedding, embedding_model, archive_state) "
                "VALUES ('m_cold_target', 'important', '早已冷藏的旧卡片', '[]', 0.5, ?, NULL, '', 'cold')",
                (now - 6000,),
            )
            await db.commit()

        with patch.object(memory_vectors, "get_embedding_config", return_value=cfg):
            cand_resp = self.client.get("/api/memory-library/main/m_new/supersede-candidates")
            self.assertEqual(cand_resp.status_code, 200)
            cands = cand_resp.json()["candidates"]
            self.assertEqual([c["id"] for c in cands], ["m_old1"])

        # 自替代 400
        self.assertEqual(
            400,
            self.client.post("/api/memory-library/main/m_new/supersede", json={"old_ids": ["m_new"]}).status_code,
        )
        # 冷卡不可作为新事实去替代 409
        self.assertEqual(
            409,
            self.client.post("/api/memory-library/main/m_cold_target/supersede", json={"old_ids": ["m_old1"]}).status_code,
        )

        # 正式替代 + 同时签收新记忆
        sup_resp = self.client.post(
            "/api/memory-library/main/m_new/supersede",
            json={"old_ids": ["m_old1"], "confirm_new": True},
        )
        self.assertEqual(sup_resp.status_code, 200)
        body = sup_resp.json()
        self.assertEqual(body["item"]["review_state"], "confirmed")
        self.assertEqual(body["archived"][0]["archive_state"], "cold")
        self.assertEqual(body["archived"][0]["superseded_by"], "m_new")
        self.assertEqual(body["archived"][0]["unresolved"], 0)

        # detail 接口两边互查
        old_detail = self.client.get("/api/memory-library/main/m_old1").json()
        self.assertEqual(old_detail["superseded_by_item"]["id"], "m_new")
        new_detail = self.client.get("/api/memory-library/main/m_new").json()
        self.assertEqual([s["id"] for s in new_detail["supersedes"]], ["m_old1"])

        # 构造一条 active -> m_new 指针，再试图用该卡反标替代 m_new 应触发循环替代 409
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, archive_state, superseded_by) "
                "VALUES ('m_cycle_head', 'important', '中间活跃卡', '[]', 0.5, ?, 'active', 'm_new')",
                (now - 50,),
            )
            await db.commit()
        cyc_resp = self.client.post(
            "/api/memory-library/main/m_cycle_head/supersede",
            json={"old_ids": ["m_new"]},
        )
        self.assertEqual(cyc_resp.status_code, 409)
        self.assertIn("循环", cyc_resp.json()["detail"])

        # 主动搜索命中冷卡 m_anc0 时沿 2 跳链 (m_anc0 -> m_old1 -> m_new) 解析并带出已过期旧事实警告
        with patch.object(active_memory_search, "get_embedding", new=AsyncMock(return_value=[0.0, 1.0])):
            search_res = await active_memory_search.search_actor_memories(
                "aion", [active_memory_search.MemorySearchRequest("最初试吃")]
            )
        self.assertEqual(search_res[0].memory_id, "m_anc0")
        self.assertTrue(search_res[0].raw.get("superseded"))
        self.assertIn("已被新记忆替代", search_res[0].hit_reasons[0])
        ctx_text = active_memory_search.format_memory_search_context(search_res, "以前吃不吃折耳根")
        self.assertIn("已过期旧事实", ctx_text)
        self.assertIn("最新替代事实（memory:m_new", ctx_text)

        # 删除新卡时清理冷卡上的悬空 superseded_by
        del_resp = self.client.delete("/api/memory-library/main/m_new")
        self.assertEqual(del_resp.status_code, 200)
        old_after = self.client.get("/api/memory-library/main/m_old1").json()["item"]
        self.assertEqual(old_after["superseded_by"], "")


class OfflineMemoryRulerGateTest(unittest.IsolatedAsyncioTestCase):
    async def test_offline_memory_ruler_passes_all_benchmarks(self):
        report = await eval_memory_ruler.run_ruler()
        self.assertGreaterEqual(report["total"], 25)
        self.assertEqual(report["failed"], 0, msg=f"Ruler failures: {report['failures']}")
        self.assertEqual(report["pass_rate"], 1.0)


if __name__ == "__main__":
    unittest.main()
