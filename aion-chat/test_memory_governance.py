"""记忆治理综合回归测试：覆盖向量治理、中文 FTS5、RRF/降级/时间排序、过期替代链及离线标尺。"""

from __future__ import annotations

import asyncio
import atexit
from datetime import datetime, timedelta
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

# 仅在独立启动且尚未加载 config / 未指定隔离目录时初始化临时数据目录，兼容组合测试与 unittest discover
_BOOT_TMP = None
if "config" not in sys.modules and not os.environ.get("AIONSHOME_DATA_DIR"):
    _BOOT_TMP = tempfile.TemporaryDirectory(prefix="aion_gov_boot_")
    atexit.register(_BOOT_TMP.cleanup)
    os.environ["AIONSHOME_DATA_DIR"] = _BOOT_TMP.name

import aiosqlite
from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
import database

_REAL_DATA_DIR = os.path.abspath(str((_HERE / "data").resolve()))
for _label, _path in (
    ("config.DATA_DIR", config.DATA_DIR),
    ("config.DB_PATH", config.DB_PATH),
    ("database.DB_PATH", database.DB_PATH),
):
    _abs_p = os.path.abspath(str(_path))
    if _BOOT_TMP is not None:
        _abs_r = os.path.abspath(_BOOT_TMP.name)
        assert os.path.commonpath([_abs_p, _abs_r]) == _abs_r, f"{_label} 未隔离到临时目录: {_abs_p}"
    assert os.path.commonpath([_abs_p, _REAL_DATA_DIR]) != _REAL_DATA_DIR, f"{_label} 禁止指向真实 data/: {_abs_p}"

import active_memory_search
import chatroom
import eval_memory_ruler
import memory
import memory_fts
import memory_ranking
import memory_vectors
from routes import memories as mem_routes
from routes import memory_library


class _IsolatedDbMixin:
    async def asyncSetUp(self):
        self._prev_data_dir_env = os.environ.get("AIONSHOME_DATA_DIR")
        self.tmp = tempfile.TemporaryDirectory(prefix="aion_gov_case_")
        self.tmp_dir = self.tmp.name
        self.db_path = Path(self.tmp_dir) / "test_gov.db"
        os.environ["AIONSHOME_DATA_DIR"] = self.tmp_dir
        self.patches = [
            patch.object(config, "DATA_DIR", Path(self.tmp_dir)),
            patch.object(config, "DB_PATH", self.db_path),
            patch.object(database, "DB_PATH", self.db_path),
        ]
        for p in self.patches:
            p.start()
        for p_val in (config.DATA_DIR, config.DB_PATH, database.DB_PATH):
            self.assertEqual(
                os.path.commonpath([os.path.abspath(str(p_val)), os.path.abspath(self.tmp_dir)]),
                os.path.abspath(self.tmp_dir),
            )
        memory.clear_embedding_cache()
        memory.clear_vector_index_cache()
        await database.init_db()

    async def asyncTearDown(self):
        memory.clear_vector_index_cache()
        memory.clear_embedding_cache()
        for p in reversed(self.patches):
            p.stop()
        if self._prev_data_dir_env is None:
            os.environ.pop("AIONSHOME_DATA_DIR", None)
        else:
            os.environ["AIONSHOME_DATA_DIR"] = self._prev_data_dir_env
        self.tmp.cleanup()


class MemoryVectorGovernanceTests(_IsolatedDbMixin, unittest.IsolatedAsyncioTestCase):
    async def test_model_fingerprint_and_compatibility_never_leak_secret(self):
        cfg = {
            "use_openai": True,
            "base_url": "https://user:top-secret-pw@api.Example.COM/v1/embeddings?k=1",
            "model": "text-embedding-3-large",
            "api_key": "sk-super-secret-value",
        }
        key = memory_vectors.current_embedding_model_key(cfg)
        self.assertEqual(key, "openai:api.example.com/v1/embeddings:text-embedding-3-large")
        self.assertNotIn("secret", key)
        self.assertNotIn("user", key)
        self.assertNotEqual(
            memory_vectors.current_embedding_model_key({**cfg, "base_url": "https://api.Example.COM/v2/embeddings"}),
            key,
        )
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

    async def test_model_identity_path_isolation_and_inflight_config_switch(self):
        cfgs = [
            {"use_openai": True, "base_url": "https://gw.test/route-a", "model": "same-alias", "api_key": "k1"},
            {"use_openai": True, "base_url": "https://gw.test/route-b", "model": "same-alias", "api_key": "k2"},
        ]
        key_a = memory_vectors.current_embedding_model_key(cfgs[0])
        key_b = memory_vectors.current_embedding_model_key(cfgs[1])
        self.assertNotEqual(key_a, key_b)

        cur = {"idx": 0}

        async def racing_fetch(ecfg, text, proxy, **kw):
            vec = [1.0, 0.0] if ecfg is cfgs[0] else [0.0, 1.0]
            cur["idx"] = 1
            return vec

        with (
            patch.object(memory_vectors, "get_embedding_config", side_effect=lambda: cfgs[cur["idx"]]),
            patch.object(memory, "get_embedding_config", side_effect=lambda: cfgs[cur["idx"]]),
            patch.object(memory_library, "_broadcast", AsyncMock()),
            patch.object(memory_vectors, "_fetch_embedding_once", side_effect=racing_fetch),
        ):
            created = await memory_library.create_memory("main", memory_library.MemoryWrite(content="写入中切模型"))
            self.assertTrue(created["embedding_ready"])
            cur["idx"] = 0
            updated = await memory_library.update_memory(
                "main", created["id"], memory_library.MemoryWrite(content="编辑中切模型")
            )
            self.assertTrue(updated["embedding_ready"])
            cur["idx"] = 0
            rebuilt = await memory_library.rebuild("main")
            self.assertEqual(rebuilt["success"], 1)

        async with database.get_db() as db:
            row = await (await db.execute("SELECT embedding, embedding_model FROM memories WHERE id=?", (created["id"],))).fetchone()
            self.assertEqual(row[1], key_a)
            self.assertEqual(memory_vectors._unpack_embedding(row[0]), [1.0, 0.0])

            await db.execute(
                "INSERT INTO memories (id, type, content, created_at, embedding, embedding_model, archive_state) "
                "VALUES ('m_legacy_blank', 'daily', '无指纹旧卡', ?, ?, '', 'active')",
                (time.time(), memory._pack_embedding([1.0, 0.0])),
            )
            await db.commit()

        with (
            patch.object(memory_vectors, "get_embedding_config", return_value=cfgs[1]),
            patch.object(memory, "get_embedding_config", return_value=cfgs[1]),
            patch.object(memory_vectors, "_fetch_embedding_once", AsyncMock(return_value=[1.0, 0.0])),
        ):
            res = await active_memory_search.search_actor_memories("aion", [active_memory_search.MemorySearchRequest("无关词")])
        self.assertIn("m_legacy_blank", [r.memory_id for r in res])

        # 路径大小写区分：/Route 与 /route 绝不共用向量空间
        cfg_upper = {"use_openai": True, "base_url": "https://gw.test/Route", "model": "same-alias", "api_key": "k1"}
        cfg_lower = {"use_openai": True, "base_url": "https://gw.test/route", "model": "same-alias", "api_key": "k1"}
        k_upper = memory_vectors.current_embedding_model_key(cfg_upper)
        k_lower = memory_vectors.current_embedding_model_key(cfg_lower)
        self.assertNotEqual(k_upper, k_lower)
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, type, content, created_at, embedding, embedding_model, archive_state) "
                "VALUES ('case_other', 'important', '大小写隔离他空间卡', ?, ?, ?, 'active')",
                (time.time(), memory._pack_embedding([1.0, 0.0]), k_upper),
            )
            await db.commit()
        with (
            patch.object(memory_vectors, "get_embedding_config", return_value=cfg_lower),
            patch.object(memory, "get_embedding_config", return_value=cfg_lower),
            patch.object(memory_vectors, "_fetch_embedding_once", AsyncMock(return_value=[1.0, 0.0])),
        ):
            recalled_case, _ = await memory.recall_memories("毫无关系的词", top_k=5)
            searched_case = await active_memory_search.search_actor_memories("aion", [active_memory_search.MemorySearchRequest("毫无关系的词")])
        self.assertNotIn("case_other", [r["id"] for r in recalled_case])
        self.assertNotIn("case_other", [r.memory_id for r in searched_case])

    async def test_backfill_skips_cold_superseded_and_deleted_and_clears_pending(self):
        now = time.time()
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, type, content, created_at, archive_state) VALUES ('bf_sup', 'important', '补算中被替代', ?, 'active')",
                (now,),
            )
            await db.execute(
                "INSERT INTO memories (id, type, content, created_at, archive_state) VALUES ('bf_cold', 'important', '补算中变冷藏', ?, 'active')",
                (now - 1,),
            )
            await db.execute(
                "INSERT INTO memories (id, type, content, created_at, archive_state) VALUES ('bf_del', 'important', '补算中被删除', ?, 'active')",
                (now - 2,),
            )
            await memory_vectors.record_pending_vector(db, "main", "bf_sup", "init", now=now - 600)
            await memory_vectors.record_pending_vector(db, "main", "bf_cold", "init", now=now - 600)
            await memory_vectors.record_pending_vector(db, "main", "bf_del", "init", now=now - 600)
            await db.commit()

        async def racing_embed(text: str):
            async with database.get_db() as d2:
                if "替代" in text:
                    await d2.execute("UPDATE memories SET archive_state='cold', superseded_by='other' WHERE id='bf_sup'")
                    await d2.commit()
                    return [0.0, 1.0]
                if "冷藏" in text:
                    await d2.execute("UPDATE memories SET archive_state='cold' WHERE id='bf_cold'")
                    await d2.commit()
                    return None
                if "删除" in text:
                    await d2.execute("DELETE FROM memories WHERE id='bf_del'")
                    await d2.commit()
                    return [1.0, 0.0]
            return [1.0, 0.0]

        await memory_vectors.backfill_missing_vectors(
            database.get_db, "main", embed_fn=racing_embed, current_model="openai:local:m1", max_items=10, time_budget_s=2.0
        )
        async with database.get_db() as db:
            sup = await (await db.execute("SELECT archive_state, embedding, embedding_model FROM memories WHERE id='bf_sup'")).fetchone()
            cold = await (await db.execute("SELECT archive_state, embedding, embedding_model FROM memories WHERE id='bf_cold'")).fetchone()
            pend = await (await db.execute("SELECT memory_id FROM memory_pending_vectors WHERE memory_id IN ('bf_sup','bf_cold','bf_del')")).fetchall()
        self.assertEqual(sup[0], "cold")
        self.assertIsNone(sup[1])
        self.assertEqual(sup[2] or "", "")
        self.assertEqual(cold[0], "cold")
        self.assertIsNone(cold[1])
        self.assertEqual(pend, [])

        # 失败分支：记录 pending 前若记录已被删除，原子校验绝不写出孤儿 pending
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, type, content, created_at, archive_state) VALUES ('bf_del_fail', 'important', '失败删卡测试', ?, 'active')",
                (now - 3,),
            )
            await db.commit()

        async def embed_none_and_delete(text: str):
            async with database.get_db() as d2:
                await d2.execute("DELETE FROM memories WHERE id='bf_del_fail'")
                await d2.commit()
            return None

        await memory_vectors.backfill_missing_vectors(
            database.get_db, "main", embed_fn=embed_none_and_delete, current_model="openai:local:m1", max_items=10, time_budget_s=2.0
        )
        async with database.get_db() as db:
            orphan = await (await db.execute("SELECT memory_id FROM memory_pending_vectors WHERE memory_id='bf_del_fail'")).fetchall()
        self.assertEqual(orphan, [])

        # 旧编辑接口 /api/memories/{id} 等待期间并发被替代为 cold 时，绝不能写回向量或模型
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, type, content, created_at, archive_state) VALUES ('legacy_edit_target', 'daily', '旧版正文字段', ?, 'active')",
                (now - 4,),
            )
            await db.commit()

        async def supersede_while_editing(_text: str, **_kw):
            async with database.get_db() as d2:
                await d2.execute(
                    "UPDATE memories SET archive_state='cold', superseded_by='new_card', embedding=NULL, embedding_model='' "
                    "WHERE id='legacy_edit_target'"
                )
                await d2.commit()
            return [0.0, 1.0]

        with (
            patch.object(mem_routes, "get_embedding", side_effect=supersede_while_editing),
            patch.object(mem_routes.manager, "broadcast", AsyncMock()),
        ):
            await mem_routes.update_memory("legacy_edit_target", mem_routes.MemoryUpdate(content="更新后文案"))
        async with database.get_db() as db:
            le_row = await (await db.execute("SELECT archive_state, embedding, embedding_model FROM memories WHERE id='legacy_edit_target'")).fetchone()
        self.assertEqual(le_row[0], "cold")
        self.assertIsNone(le_row[1])
        self.assertEqual(le_row[2] or "", "")

    async def test_vector_index_hard_budget_rejects_oversized_snapshot_and_keeps_smaller(self):
        idx = memory_vectors.MemoryVectorIndex(budget_bytes=800)
        async with database.get_db() as db:
            async def small_rows(_):
                return [{"id": "s1", "content": "ok", "embedding": memory._pack_embedding([1.0, 0.0]), "embedding_model": "m"}]

            async def big_rows(_):
                return [{"id": "b1", "content": "X" * 2000, "embedding": memory._pack_embedding([0.0, 1.0]), "embedding_model": "m"}]

            await idx.load_and_score(db, store_key="main", current_model="m", query_vec=[1.0, 0.0], fetch_rows_fn=small_rows)
            kept_bytes = idx._total_bytes
            self.assertGreater(kept_bytes, 0)
            self.assertLessEqual(kept_bytes, 800)

            _, sims, _ = await idx.load_and_score(
                db, store_key="chatroom", current_model="m", query_vec=[0.0, 1.0], fetch_rows_fn=big_rows
            )
            self.assertEqual(idx._total_bytes, kept_bytes)
            self.assertLessEqual(idx._total_bytes, idx._budget_bytes)
            self.assertAlmostEqual(sims[0], 1.0, places=4)

        tiny = memory_vectors.MemoryVectorIndex(budget_bytes=4)
        async with database.get_db() as db:
            async def one_vec(_):
                return [{"id": "v1", "embedding": memory._pack_embedding([0.0, 1.0]), "embedding_model": "m"}]

            _, sims2, _ = await tiny.load_and_score(
                db, store_key="main", current_model="m", query_vec=[0.0, 1.0], fetch_rows_fn=one_vec
            )
            self.assertEqual(tiny._total_bytes, 0)
            self.assertLessEqual(tiny._total_bytes, tiny._budget_bytes)
            self.assertAlmostEqual(sims2[0], 1.0, places=4)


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

            self.assertTrue(await memory_fts.ensure_fts_ready(db, scope="all", time_budget_s=5.0))
            hits = await memory_fts.search_messages_fts(db, "aion", "红木抽屉", sync_budget_s=5.0)
            self.assertIsNotNone(hits)
            self.assertEqual([r["id"] for r in hits], ["msg1"])

            rec_hits = await memory_fts.search_records_fts(db, "chatroom", "台灯", sync_budget_s=5.0)
            self.assertIn("cr_lamp1", rec_hits)

            # ON DELETE CASCADE 删会话时，BEFORE DELETE 触发器必须清理对应 FTS 消息
            await db.execute("DELETE FROM conversations WHERE id='c1'")
            await db.commit()
            after_cascade = await memory_fts.search_messages_fts(db, "aion", "红木抽屉", sync_budget_s=5.0)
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

    async def test_concurrent_fts_sync_and_dual_sync_preserve_latest_edit(self):
        now = time.time()
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, content, created_at, importance, archive_state) VALUES ('race_m1', '我们在冰川喝茶。', ?, 0.8, 'active')",
                (now,),
            )
            await db.commit()
            self.assertTrue(await memory_fts.ensure_fts_ready(db, scope="records"))
            await db.execute("UPDATE memories SET content='我们在冰川看日出。' WHERE id='race_m1'")
            await db.commit()

        orig_fetch = memory_fts._fetch_source_rows_for_dirty
        raced = False

        async def racing_fetch(db_arg, tbl, ids):
            nonlocal raced
            rows = await orig_fetch(db_arg, tbl, ids)
            if not raced:
                raced = True
                async with database.get_db() as db2:
                    await db2.execute("UPDATE memories SET content='我们改去长白山温泉。' WHERE id='race_m1'")
                    await db2.commit()
            return rows

        async with database.get_db() as db:
            with patch.object(memory_fts, "_fetch_source_rows_for_dirty", side_effect=racing_fetch):
                proc, rem = await memory_fts.sync_dirty_fts(db, scope="records")
            self.assertEqual(rem, 0)
            self.assertGreaterEqual(proc, 1)
            self.assertIn("race_m1", await memory_fts.search_records_fts(db, "main", "长白山", read_only=True))
            self.assertNotIn("race_m1", await memory_fts.search_records_fts(db, "main", "冰川", read_only=True))

    async def test_message_fts_repeated_bigram_long_tail_and_null_id_with_normal_hits(self):
        now = time.time()
        async with database.get_db() as db:
            await db.execute("INSERT INTO conversations (id, title, created_at, updated_at) VALUES ('conv_h', '历史', ?, ?)", (now, now))
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at) VALUES ('msg_ha', 'conv_h', 'user', '太逗了哈哈哈哈真开心', ?)",
                (now - 30,),
            )
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at) VALUES ('msg_sw_norm', 'conv_h', 'user', '提到过瑞士火车站', ?)",
                (now - 25,),
            )
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at) VALUES ('msg_long_tail', 'conv_h', 'user', ?, ?)",
                (("铺垫段落。" * 520) + "后来我们在瑞士火车站买票", now - 20),
            )
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at) VALUES ('msg_hk_norm', 'conv_h', 'user', '普通北海道明信片', ?)",
                (now - 12,),
            )
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at) VALUES (NULL, 'conv_h', 'user', '旧消息没有ID但去了北海道', ?)",
                (now - 10,),
            )
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at) VALUES (NULL, 'conv_h', 'assistant', '那天北海道大雪', ?)",
                (now - 9,),
            )
            await db.commit()
            self.assertTrue(await memory_fts.ensure_fts_ready(db, scope="messages"))

        r_ha = await active_memory_search.search_chat_history("aion", [active_memory_search.MemorySearchRequest("哈哈哈哈")])
        self.assertIn("private:msg_ha", [r.memory_id for r in r_ha])

        r_sw = await active_memory_search.search_chat_history("aion", [active_memory_search.MemorySearchRequest("瑞士火车站")])
        sw_ids = [r.memory_id for r in r_sw]
        self.assertIn("private:msg_sw_norm", sw_ids)
        self.assertIn("private:msg_long_tail", sw_ids)

        r_hk = await active_memory_search.search_chat_history("aion", [active_memory_search.MemorySearchRequest("北海道")])
        hk_ids = [r.memory_id for r in r_hk]
        rowid_hits = [mid for mid in hk_ids if mid.startswith("private:__rowid:")]
        self.assertIn("private:msg_hk_norm", hk_ids)
        self.assertTrue(rowid_hits)
        opened = await active_memory_search.open_memory_source("aion", rowid_hits[0], "北海道")
        self.assertTrue(opened and "北海道" in opened[0].content)

    async def test_pure_date_edit_triggers_fts_reindex_for_both_stores(self):
        old_ts = datetime(2024, 5, 7, 12, 0).timestamp()
        new_ts = datetime(2025, 6, 8, 12, 0).timestamp()
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, content, created_at, source_start_ts, source_end_ts, archive_state) VALUES ('md_1', '海边散步', ?, ?, ?, 'active')",
                (old_ts, old_ts, old_ts),
            )
            await db.execute(
                "INSERT INTO chatroom_memories (id, room_id, scope, content, created_at, source_start_ts, source_end_ts, archive_state) VALUES ('cmd_1', 'r1', 'connor', '山顶观星', ?, ?, ?, 'active')",
                (old_ts, old_ts, old_ts),
            )
            await db.commit()
            self.assertTrue(await memory_fts.ensure_fts_ready(db, scope="records"))
            await db.execute("UPDATE memories SET source_start_ts=?, source_end_ts=? WHERE id='md_1'", (new_ts, new_ts))
            await db.execute("UPDATE chatroom_memories SET source_start_ts=?, source_end_ts=? WHERE id='cmd_1'", (new_ts, new_ts))
            await db.commit()
            await memory_fts.sync_dirty_fts(db, scope="records")
            toks_m = (await (await db.execute("SELECT body FROM memory_fts_records WHERE memory_id='md_1' AND store='main'")).fetchone())[0]
            toks_c = (await (await db.execute("SELECT body FROM memory_fts_records WHERE memory_id='cmd_1' AND store='chatroom'")).fetchone())[0]
        self.assertIn("2025y06m08d", toks_m)
        self.assertNotIn("2024y05m07d", toks_m)
        self.assertIn("2025y06m08d", toks_c)
        self.assertNotIn("2024y05m07d", toks_c)

    async def test_search_messages_fts_returns_none_when_deadline_exhausted(self):
        now = time.time()
        async with database.get_db() as db:
            await db.execute("INSERT INTO conversations (id, title, created_at, updated_at) VALUES ('conv_dl', '超时会话', ?, ?)", (now, now))
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at) VALUES ('msg_dl', 'conv_dl', 'user', '超时降级验证句子', ?)",
                (now,),
            )
            await db.commit()
            await db.execute("UPDATE memory_index_meta SET value='stale:0' WHERE key='fts_messages_version'")
            await db.commit()

            ticks = iter([100.0, 100.0, 100.7, 100.7, 100.8, 100.9])
            orig_monotonic = time.monotonic

            def _fts_only_monotonic():
                frame = sys._getframe(1)
                if frame.f_code.co_filename.endswith("memory_fts.py"):
                    return next(ticks, 101.0)
                return orig_monotonic()

            with patch.object(memory_fts.time, "monotonic", new=_fts_only_monotonic):
                res = await memory_fts.search_messages_fts(db, "aion", "超时降级", sync_budget_s=0.6)
            self.assertIsNone(res)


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

    async def test_recall_degraded_write_lock_budget_and_version_mismatch_stay_fast(self):
        now = time.time()
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, type, content, created_at, archive_state) VALUES ('timed_lock', 'important', '火山岩石地质标本笔记', ?, 'active')",
                (now,),
            )
            await db.execute("UPDATE memory_index_meta SET value='old-stale-ver' WHERE key='fts_records_version'")
            await db.commit()

        q_wait = asyncio.Event()

        def hold_lock():
            con = sqlite3.connect(str(database.DB_PATH), timeout=15)
            con.isolation_level = None
            con.execute("BEGIN IMMEDIATE")
            time.sleep(1.5)
            con.rollback()
            con.close()

        async def hold_writer():
            await q_wait.wait()
            await asyncio.sleep(3.8)
            await asyncio.to_thread(hold_lock)

        async def slow_emb(text, timeout=None):
            q_wait.set()
            await asyncio.sleep(min(timeout or 10, 4.0))
            return None

        t0 = time.monotonic()
        with patch.object(memory, "get_embedding", side_effect=slow_emb):
            bg = asyncio.create_task(hold_writer())
            items, _ = await memory.recall_memories("火山岩石")
        dur = time.monotonic() - t0
        await bg
        self.assertLess(dur, 4.5)
        self.assertIn("timed_lock", [it["id"] for it in items])

    async def test_explicit_two_char_query_without_keywords_survives_degraded_df_guard(self):
        now = time.time()
        async with database.get_db() as db:
            for idx in range(20):
                content = (
                    "护照续签材料在书架"
                    if idx == 0
                    else ("出差护照已取回" if idx == 1 else f"其它日常记录编号{idx}")
                )
                await db.execute(
                    "INSERT INTO memories (id, type, content, keywords, created_at, archive_state) VALUES (?, 'important', ?, '[]', ?, 'active')",
                    (f"short_{idx}", content, now - idx),
                )
            await db.commit()
            await memory_fts.ensure_fts_ready(db, scope="records")

        with patch.object(memory, "get_embedding", new=AsyncMock(return_value=None)):
            matched, _ = await memory.recall_memories("护照")
            self.assertEqual({it["id"] for it in matched}, {"short_0", "short_1"})

            long_noise, _ = await memory.recall_memories("昨天闲聊提到街头商店以及护照旁边咖啡杯样式和故事")
            self.assertNotIn("short_1", [it["id"] for it in long_noise])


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
                "VALUES ('m_old1', 'important', '坚决不吃折耳根，闻到味道都受不了', '[\"折耳根\",\"忌口\"]', 0.8, ?, ?, 'openai:api.local/v1:m1', 'active', 'pending', 1)",
                (now - 2000, memory._pack_embedding([1.0, 0.0])),
            )
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, embedding, embedding_model, archive_state, review_state) "
                "VALUES ('m_new', 'important', '最近去贵州出差竟然习惯并喜欢上凉拌折耳根了', '[\"折耳根\",\"饮食变化\"]', 0.9, ?, ?, 'openai:api.local/v1:m1', 'active', 'pending')",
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

        # 删除末端新卡后保留冷卡的过期状态标记，避免旧事实变回当前真相
        del_resp = self.client.delete("/api/memory-library/main/m_new")
        self.assertEqual(del_resp.status_code, 200)
        old_detail_after = self.client.get("/api/memory-library/main/m_old1").json()
        self.assertEqual(old_detail_after["item"]["superseded_by"], "__deleted__")
        self.assertTrue(old_detail_after["is_superseded"])
        self.assertEqual(old_detail_after["supersede_status"], "deleted")
        self.assertIsNone(old_detail_after["superseded_by_item"])

        with patch.object(active_memory_search, "get_embedding", new=AsyncMock(return_value=None)):
            stale_after = await active_memory_search.search_actor_memories(
                "aion", [active_memory_search.MemorySearchRequest("折耳根")]
            )
        self.assertTrue(stale_after and stale_after[0].raw.get("superseded"))
        ctx_deleted = active_memory_search.format_memory_search_context(stale_after, "折耳根")
        self.assertIn("已过期旧事实", ctx_deleted)
        self.assertIn("未找到当前有效的最新替代记忆", ctx_deleted)

    async def test_five_hop_chain_explicit_open_terminal_delete_cycle_and_scope(self):
        now = time.time()
        async with database.get_db() as db:
            for idx, txt in enumerate(["特有代号钨钼合金最早方案", "版本VA1", "版本VA2", "版本VA3", "最新版本VA4"]):
                await db.execute(
                    "INSERT INTO memories (id, type, content, keywords, importance, created_at, archive_state) "
                    "VALUES (?, 'important', ?, '[]', 0.8, ?, 'active')",
                    (f"ch{idx}", txt, now + idx),
                )
            await db.execute(
                "INSERT INTO chatroom_memories (id, room_id, scope, content, created_at, archive_state, superseded_by) "
                "VALUES ('cr_s1', 'r1', 'connor', '跨scope过期样本', ?, 'cold', 'cr_other_scope')",
                (now + 10,),
            )
            await db.execute(
                "INSERT INTO chatroom_memories (id, room_id, scope, content, created_at, archive_state) "
                "VALUES ('cr_other_scope', 'r1', 'group', '不应跨scope读取', ?, 'active')",
                (now + 11,),
            )
            await db.commit()

        with (
            patch.object(memory_library, "_broadcast", AsyncMock()),
            patch.object(active_memory_search, "get_embedding", AsyncMock(return_value=None)),
            patch.object(mem_routes.manager, "broadcast", AsyncMock()),
        ):
            for idx in range(1, 5):
                resp = self.client.post(f"/api/memory-library/main/ch{idx}/supersede", json={"old_ids": [f"ch{idx - 1}"]})
                self.assertEqual(resp.status_code, 200)

            auto = await active_memory_search.search_actor_memories(
                "aion", [active_memory_search.MemorySearchRequest("钨钼合金")]
            )
            self.assertIn("最新替代事实（memory:ch4", active_memory_search.format_memory_search_context(auto, "钨钼合金"))

            opened = await active_memory_search.open_memory_source("aion", "memory:ch0", "钨钼合金")
            self.assertTrue(opened and opened[0].raw.get("superseded"))
            ctx_open = active_memory_search.format_memory_search_context(opened, "钨钼合金")
            self.assertIn("已过期旧事实", ctx_open)
            self.assertIn("最新替代事实（memory:ch4", ctx_open)

            # 删除末端 ch4 后，ch3 与 ch0 均保留过期提示且绝不把 ch3 称作最新事实
            self.assertEqual(200, self.client.delete("/api/memory-library/main/ch4").status_code)
            ctx_open_after = active_memory_search.format_memory_search_context(
                await active_memory_search.open_memory_source("aion", "memory:ch0", "钨钼合金"),
                "钨钼合金",
            )
            self.assertIn("已过期旧事实", ctx_open_after)
            self.assertIn("未找到当前有效的最新替代记忆", ctx_open_after)
            self.assertNotIn("最新替代事实（memory:ch3", ctx_open_after)

            # 跨 scope 隔离
            cr_res = await active_memory_search.search_actor_memories(
                "connor", [active_memory_search.MemorySearchRequest("跨scope过期样本")]
            )
            self.assertEqual(cr_res[0].raw.get("supersede_status"), "missing")
            self.assertNotIn("不应跨scope读取", active_memory_search.format_memory_search_context(cr_res, "跨scope"))

    async def test_memory_detail_never_returns_cold_terminal_on_concurrent_supersede(self):
        now = time.time()
        async with database.get_db() as db:
            for mid, content in [("det_a", "初始A"), ("det_b", "替代B"), ("det_c", "最新C")]:
                await db.execute(
                    "INSERT INTO memories (id, type, content, keywords, importance, created_at, archive_state) "
                    "VALUES (?, 'important', ?, '[]', 0.8, ?, 'active')",
                    (mid, content, now),
                )
            await db.commit()

        with patch.object(memory_library, "_broadcast", AsyncMock()):
            self.assertEqual(200, self.client.post("/api/memory-library/main/det_b/supersede", json={"old_ids": ["det_a"]}).status_code)

            orig_resolve = memory_library.resolve_supersede_chain
            calls = 0

            async def racing_resolve(db_arg, tbl, start_id, first_target_id, **kwargs):
                nonlocal calls
                res = await orig_resolve(db_arg, tbl, start_id, first_target_id, **kwargs)
                calls += 1
                if calls == 1 and res.get("latest_id") == "det_b":
                    async with database.get_db() as db2:
                        await db2.execute(
                            "UPDATE memories SET archive_state='cold', superseded_by='det_c' WHERE id='det_b'"
                        )
                        await db2.commit()
                return res

            with patch.object(memory_library, "resolve_supersede_chain", side_effect=racing_resolve):
                det = self.client.get("/api/memory-library/main/det_a").json()
        sup_item = det.get("superseded_by_item")
        self.assertIsNotNone(sup_item)
        self.assertEqual(sup_item["archive_state"], "active")
        self.assertEqual(sup_item["id"], "det_c")
        self.assertTrue(det["is_superseded"])


class OfflineMemoryRulerGateTest(unittest.IsolatedAsyncioTestCase):
    async def test_offline_memory_ruler_passes_all_benchmarks(self):
        report = await eval_memory_ruler.run_ruler()
        self.assertGreaterEqual(report["total"], 25)
        self.assertEqual(report["failed"], 0, msg=f"Ruler failures: {report['failures']}")
        self.assertEqual(report["pass_rate"], 1.0)


if __name__ == "__main__":
    unittest.main()
