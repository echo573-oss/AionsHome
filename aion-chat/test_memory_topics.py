"""主题记忆整理 M1 回归测试：5 张共享新表、双库强隔离、日历压缩顺手分流、历史只读回溯、纯折叠与一键撤销。"""
from __future__ import annotations

import asyncio
import atexit
import json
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

_BOOT_TMP = None
if "config" not in sys.modules and not os.environ.get("AIONSHOME_DATA_DIR"):
    _BOOT_TMP = tempfile.TemporaryDirectory(prefix="aion_topics_boot_")
    atexit.register(_BOOT_TMP.cleanup)
    os.environ["AIONSHOME_DATA_DIR"] = _BOOT_TMP.name

from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
import database
import memory
import memory_compression
import memory_coverage
import memory_store
import memory_topics
from routes import memory_library, memory_topics as memory_topics_routes


class _IsolatedDbMixin:
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="aion_topics_test_")
        self._prev_env = os.environ.get("AIONSHOME_DATA_DIR")
        os.environ["AIONSHOME_DATA_DIR"] = self._tmp.name
        self._orig_paths = (
            config.DATA_DIR,
            config.DB_PATH,
            database.DB_PATH,
        )
        new_dir = Path(self._tmp.name)
        new_db = new_dir / "chat.db"
        config.DATA_DIR = new_dir
        config.DB_PATH = new_db
        database.DB_PATH = new_db

        # 断言全部路径处于临时隔离目录，绝不碰真实 data/
        tmp_resolved = str(new_dir.resolve())
        assert str(config.DATA_DIR.resolve()).startswith(tmp_resolved)
        assert str(config.DB_PATH.resolve()).startswith(tmp_resolved)
        assert str(database.DB_PATH.resolve()).startswith(tmp_resolved)

        await database.init_db()
        await memory_compression.ensure_calendar_compression_schema()

    async def asyncTearDown(self):
        config.DATA_DIR, config.DB_PATH, database.DB_PATH = self._orig_paths
        if self._prev_env is None:
            os.environ.pop("AIONSHOME_DATA_DIR", None)
        else:
            os.environ["AIONSHOME_DATA_DIR"] = self._prev_env
        try:
            self._tmp.cleanup()
        except Exception:
            pass


class MemoryTopicsInfrastructureTests(_IsolatedDbMixin, unittest.IsolatedAsyncioTestCase):
    async def test_five_new_tables_created_and_store_isolation_strict(self):
        async with database.get_db() as db:
            tables = {
                row[0]
                for row in await (await db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )).fetchall()
            }
            for expected in (
                "memory_topics",
                "memory_topic_cards",
                "memory_thought_nodes",
                "memory_thought_edges",
                "memory_topic_links",
            ):
                self.assertIn(expected, tables)

        with self.assertRaises(ValueError):
            memory_store.require_store("")
        with self.assertRaises(ValueError):
            memory_store.require_store("invalid")
        with self.assertRaises(ValueError):
            await memory_topics.list_topics(store="unknown")

        now = time.time()
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, archive_state) "
                "VALUES ('m_only', 'important', '主库专属记忆', '[\"测试\"]', 0.8, ?, 'active')",
                (now,),
            )
            await db.execute(
                "INSERT INTO chatroom_memories (id, room_id, scope, memory_kind, content, keywords, importance, created_at, archive_state) "
                "VALUES ('c_connor', 'r1', 'connor', 'long_term', 'Connor专属记忆', '[\"测试\"]', 0.8, ?, 'active')",
                (now,),
            )
            await db.execute(
                "INSERT INTO chatroom_memories (id, room_id, scope, memory_kind, content, keywords, importance, created_at, archive_state) "
                "VALUES ('c_other', 'r1', 'other_actor', 'long_term', '非Connor作用域记忆', '[\"测试\"]', 0.8, ?, 'active')",
                (now,),
            )
            await db.commit()

            m_rows = await memory_store.list_active_memories_for_scan(db, "main")
            c_rows = await memory_store.list_active_memories_for_scan(db, "chatroom")
            self.assertEqual([r["id"] for r in m_rows], ["m_only"])
            self.assertEqual([r["id"] for r in c_rows], ["c_connor"])

    async def test_shared_topic_crud_and_cross_store_scoping(self):
        shared = await memory_topics.create_topic(
            name="一起读过的书",
            mode="collection",
            scope_mode="shared_per_store",
            description="收聊过的书名、书评与想读书单",
        )
        main_only = await memory_topics.create_topic(
            name="和岚的相处指南",
            mode="collection",
            scope_mode="main",
            description="只属于主记忆库",
        )
        chatroom_only = await memory_topics.create_topic(
            name="Lumi的咖啡笔记",
            mode="collection",
            scope_mode="chatroom",
            description="只属于聊天室记忆库",
        )

        main_topics = await memory_topics.list_topics(store="main", enabled_only=True)
        cr_topics = await memory_topics.list_topics(store="chatroom", enabled_only=True)
        self.assertEqual({t["id"] for t in main_topics}, {shared["id"], main_only["id"]})
        self.assertEqual({t["id"] for t in cr_topics}, {shared["id"], chatroom_only["id"]})

        updated = await memory_topics.update_topic(shared["id"], description="更新后的读书说明", compression_enabled=False)
        self.assertEqual(updated["description"], "更新后的读书说明")
        self.assertFalse(updated["compression_enabled"])
        self.assertEqual(await memory_topics.list_compression_topics_for_store("chatroom"), [
            {"id": chatroom_only["id"], "name": chatroom_only["name"], "mode": "collection", "description": chatroom_only["description"]}
        ])

        await memory_topics.delete_topic(main_only["id"])
        self.assertNotIn(main_only["id"], {t["id"] for t in await memory_topics.list_topics(store="main", enabled_only=True)})


class DailyCompressionSplitAndBackfillTests(_IsolatedDbMixin, unittest.IsolatedAsyncioTestCase):
    async def test_daily_compression_splits_topic_extracts_with_tolerance_and_no_coverage(self):
        topic = await memory_topics.create_topic(
            name="一起读过的书",
            mode="collection",
            scope_mode="shared_per_store",
            description="聊过的书名与书评细节",
        )
        old_day = (time.time() - 86400 * 10)
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, source_msg_id, archive_state, compression_stage) "
                "VALUES ('d_book_1', 'daily', '今天泡茶时聊了《三体》，特别喜欢第二部黑暗森林法则的压迫感。', '[\"三体\"]', 0.6, ?, ?, ?, '[\"private:msg_b1\"]', 'active', 0)",
                (old_day, old_day, old_day),
            )
            await db.commit()

        model_payload = {
            "periods": [{
                "period": memory_compression.memory_day_for_ts(old_day),
                "memories": [{
                    "content": "这天泡茶时一起聊起《三体》，聊得很投入。",
                    "keywords": ["三体", "读书"],
                    "importance": 0.5,
                    "source_memory_ids": ["M1"],
                }],
                "keep_ids": [],
            }],
            "durable_facts": [],
            "topic_extracts": [
                {
                    "topic_id": topic["id"],
                    "content": "《三体》：偏爱第二部黑暗森林法则带来的宇宙社会学压迫感。",
                    "keywords": ["三体", "黑暗森林"],
                    "source_memory_ids": ["M1"],
                },
                # 故意塞一条畸形条目（无效 topic_id）和一条空正文，验证不阻断整批压缩
                {"topic_id": "nonexistent_topic", "content": "无效主题", "source_memory_ids": ["M1"]},
                {"topic_id": topic["id"], "content": "   ", "source_memory_ids": ["M1"]},
            ],
            "reflection": "那天茶都快凉了还在聊三体。",
        }

        with (
            patch.object(memory_compression, "MODELS", {"mock-model": {"provider": "test"}}),
            patch.object(memory_compression, "_call_compression_model", AsyncMock(return_value=model_payload)),
            patch.object(memory_compression, "_embedding_for_content", AsyncMock(return_value=None)),
            patch.object(memory_compression, "_notify_compression_completed", AsyncMock()),
        ):
            res = await memory_compression.run_calendar_compression("main", "daily", "mock-model")

        self.assertTrue(res["ok"], msg=res)
        self.assertEqual(res["topic_extract_count"], 1)

        inbox = await memory_topics.list_topic_inbox(topic["id"], "main")
        self.assertEqual(len(inbox), 1)
        self.assertIn("黑暗森林", inbox[0]["content"])
        self.assertEqual(inbox[0]["source_memory_ids"], ["d_book_1"])

        # 绝不误写入 memory_message_coverage，也不在 chatroom 泄露
        self.assertEqual(await memory_topics.list_topic_inbox(topic["id"], "chatroom"), [])
        async with database.get_db() as db:
            await memory_coverage.ensure_coverage_schema(db)
            cov_rows = await (await db.execute("SELECT * FROM memory_message_coverage")).fetchall()
            self.assertEqual(cov_rows, [])

    async def test_historical_backfill_pure_fold_volume_rollover_and_undo(self):
        topic = await memory_topics.create_topic(
            name="一起读过的书",
            mode="collection",
            scope_mode="shared_per_store",
            description="记录聊过的书名、书评与阅读体验",
        )
        now = time.time()
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, archive_state, period_kind) "
                "VALUES ('lt_book', 'important', '一起读完了《三体》，觉得第二部最精彩。', '[\"三体\",\"一起读过的书\"]', 0.85, ?, ?, ?, 'active', '')",
                (now - 3600, now - 3600, now - 3600),
            )
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, archive_state, period_kind) "
                "VALUES ('wk_book', 'daily', '上周晚上在读《三体》，聊得很深，生活节奏很放松。', '[\"三体\"]', 0.6, ?, ?, ?, 'active', 'week')",
                (now - 7200, now - 7200, now - 7200),
            )
            await db.commit()

        with patch.object(memory, "get_embedding", AsyncMock(return_value=None)):
            scan = await memory_topics.scan_historical_candidates(topic["id"], "main", query="三体")
        self.assertEqual([c["id"] for c in scan["standalone_candidates"]], ["lt_book"])
        self.assertEqual([c["id"] for c in scan["calendar_candidates"]], ["wk_book"])
        self.assertTrue(scan["calendar_candidates"][0]["read_only_excerpt"])

        preview = await memory_topics.preview_topic_consolidation(
            topic["id"], "main", memory_ids=["lt_book", "wk_book"]
        )
        self.assertEqual(len(preview["members"]), 2)
        with patch.object(memory, "get_embedding", AsyncMock(return_value=[1.0, 0.0])):
            card1 = await memory_topics.commit_topic_consolidation(
                topic["id"],
                "main",
                title=preview["title"],
                summary="《三体》：第二部最精彩（含周卡摘录）。",
                keywords=preview["keywords"],
                memory_ids=["lt_book", "wk_book"],
                target_card_id=preview["target_card_id"],
                expected_card_version=preview["expected_card_version"],
                base_card_id=preview["base_card_id"],
                base_card_version=preview["base_card_version"],
            )
        self.assertEqual(card1["volume_index"], 1)

        # 纯折叠不改动原有单卡与日历周卡的任何状态或正文
        async with database.get_db() as db:
            db.row_factory = sqlite3.Row
            rows = await (await db.execute("SELECT id, content, archive_state, superseded_by FROM memories WHERE id IN ('lt_book', 'wk_book')")).fetchall()
            by_id = {r[0]: r for r in rows}
            self.assertEqual(by_id["lt_book"][2], "active")
            self.assertEqual(by_id["lt_book"][3] or "", "")
            self.assertEqual(by_id["wk_book"][2], "active")
            self.assertEqual(by_id["wk_book"][1], "上周晚上在读《三体》，聊得很深，生活节奏很放松。")

        # 第二次扫描不再重复出现已经合并/扫描过的卡片
        with patch.object(memory, "get_embedding", AsyncMock(return_value=None)):
            rescan = await memory_topics.scan_historical_candidates(topic["id"], "main", query="三体")
        self.assertEqual(rescan["standalone_candidates"], [])
        self.assertEqual(rescan["calendar_candidates"], [])

        # 超出单卷阈值时自动开第 2 卷防向量稀释
        big_text = "超长书评细节" * 260
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, archive_state) "
                "VALUES ('lt_book_2', 'important', ?, '[\"百年孤独\"]', 0.8, ?, 'active')",
                (big_text, now - 100),
            )
            await db.commit()
        preview2 = await memory_topics.preview_topic_consolidation(topic["id"], "main", memory_ids=["lt_book_2"])
        self.assertTrue(preview2["will_roll_volume"])
        self.assertEqual(preview2["volume_index"], 2)
        with patch.object(memory, "get_embedding", AsyncMock(return_value=[0.0, 1.0])):
            card2 = await memory_topics.commit_topic_consolidation(
                topic["id"],
                "main",
                title=preview2["title"],
                summary=preview2["summary"],
                keywords=preview2["keywords"],
                memory_ids=["lt_book_2"],
                target_card_id=preview2["target_card_id"],
                expected_card_version=preview2["expected_card_version"],
                base_card_id=preview2["base_card_id"],
                base_card_version=preview2["base_card_version"],
            )
        self.assertEqual(card2["volume_index"], 2)

        # 测试从日历分流碎片合并 + 一键撤销恢复碎片
        async with database.get_db() as db:
            saved = await memory_topics.save_compression_topic_extracts(
                db,
                store="main",
                batch_id="mcb_test_undo",
                extracts=[{"topic_id": topic["id"], "content": "《基地》读书碎片", "keywords": ["基地"], "source_memory_ids": ["lt_book"]}],
                valid_topic_ids={topic["id"]},
                valid_source_ids={"lt_book"},
            )
            await db.commit()
            self.assertEqual(saved, 1)
        inbox = await memory_topics.list_topic_inbox(topic["id"], "main")
        self.assertEqual(len(inbox), 1)
        with patch.object(memory, "get_embedding", AsyncMock(return_value=[0.5, 0.5])):
            card3 = await memory_topics.commit_topic_consolidation(
                topic["id"],
                "main",
                title="一起读过的书（第3卷）",
                summary="《基地》读书记录",
                keywords=["基地"],
                inbox_link_ids=[inbox[0]["link_id"]],
            )
        self.assertEqual(await memory_topics.list_topic_inbox(topic["id"], "main"), [])
        undo_res = await memory_topics.undo_topic_card(card3["id"], "main")
        self.assertEqual(undo_res["restored_inbox"], 1)
        self.assertEqual(len(await memory_topics.list_topic_inbox(topic["id"], "main")), 1)


class MemoryTopicsApiRoutesTests(_IsolatedDbMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        app = FastAPI()
        app.include_router(memory_library.router)
        app.include_router(memory_topics_routes.router)
        self.client = TestClient(app)

    async def test_http_topics_and_library_linked_topics_badge(self):
        now = time.time()
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, archive_state, period_kind) "
                "VALUES ('wk_api', 'daily', '上周聊过《局外人》。', '[\"局外人\"]', 0.6, ?, ?, ?, 'active', 'week')",
                (now, now, now),
            )
            await db.commit()

        created = self.client.post("/api/memory-topics", json={
            "name": "书单档案",
            "mode": "collection",
            "scope_mode": "shared_per_store",
            "description": "一起聊过的书",
        })
        self.assertEqual(created.status_code, 200)
        topic_id = created.json()["topic"]["id"]

        with patch.object(memory, "get_embedding", AsyncMock(return_value=None)):
            scan = self.client.post(f"/api/memory-topics/{topic_id}/scan-history", json={"store": "main", "query": "局外人"})
            self.assertEqual(scan.status_code, 200)
            self.assertEqual([c["id"] for c in scan.json()["calendar_candidates"]], ["wk_api"])

            con = self.client.post(f"/api/memory-topics/{topic_id}/consolidate", json={
                "store": "main",
                "title": "书单档案",
                "summary": "《局外人》讨论摘录。",
                "keywords": ["局外人"],
                "memory_ids": ["wk_api"],
            })
            self.assertEqual(con.status_code, 200)

        # 验证周卡详情与列表均带出 linked_topics，且 chatroom 完全隔离
        lib_list = self.client.get("/api/memory-library/main").json()
        self.assertEqual(lib_list["items"][0]["linked_topics"][0]["topic_id"], topic_id)
        detail = self.client.get("/api/memory-library/main/wk_api").json()
        self.assertEqual(detail["linked_topics"][0]["name"], "书单档案")

        cr_detail = self.client.get(f"/api/memory-topics/{topic_id}/detail?store=chatroom").json()
        self.assertEqual(cr_detail["cards"], [])

        # AH-20261127-08: 主题改为仅第二库后，主库周卡详情与列表均不再返回无效关联徽标
        upd = self.client.put(f"/api/memory-topics/{topic_id}", json={"scope_mode": "chatroom"})
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(self.client.get("/api/memory-library/main").json()["items"][0]["linked_topics"], [])
        self.assertEqual(self.client.get("/api/memory-library/main/wk_api").json()["linked_topics"], [])

    async def test_malformed_topic_extracts_and_wrong_explicit_refs_in_daily_compression(self):
        topic = await memory_topics.create_topic(
            name="压缩容错主题", mode="collection", scope_mode="shared_per_store", description="测试"
        )
        old_day = time.time() - 86400 * 10
        for idx, extra_payload in enumerate((
            # AH-20261127-01: topic_extracts 为 JSON 对象而非数组
            {"topic_id": topic["id"], "content": "单对象错误格式", "source_memory_ids": ["M1"]},
            # AH-20261127-07: 单源批次显式给出不存在的 M99，以及显式为 null
            [{"topic_id": topic["id"], "content": "错误引用摘录", "source_memory_ids": ["M99"]}],
            [{"topic_id": topic["id"], "content": "显式空引用摘录", "source_memory_ids": None}],
        )):
            async with database.get_db() as db:
                await db.execute(
                    "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, archive_state, compression_stage) "
                    "VALUES (?, 'daily', ?, '[\"测试\"]', 0.5, ?, ?, ?, 'active', 0)",
                    (f"d_edge_{idx}", f"输入日常 {idx}", old_day - idx * 86400, old_day - idx * 86400, old_day - idx * 86400),
                )
                await db.commit()
            payload = {
                "periods": [{
                    "period": memory_compression.memory_day_for_ts(old_day - idx * 86400),
                    "memories": [{"content": f"正常日卡 {idx}", "keywords": ["测试"], "importance": 0.5, "source_memory_ids": ["M1"]}],
                    "keep_ids": [],
                }],
                "durable_facts": [],
                "topic_extracts": extra_payload,
            }
            with (
                patch.object(memory_compression, "MODELS", {"mock-model": {"provider": "test"}}),
                patch.object(memory_compression, "_call_compression_model", AsyncMock(return_value=payload)),
                patch.object(memory_compression, "_embedding_for_content", AsyncMock(return_value=None)),
                patch.object(memory_compression, "_notify_compression_completed", AsyncMock()),
            ):
                res = await memory_compression.run_calendar_compression("main", "daily", "mock-model")
            self.assertTrue(res["ok"], msg=res)
            self.assertEqual(res["topic_extract_count"], 0)
            self.assertEqual(await memory_topics.list_topic_inbox(topic["id"], "main"), [])
            # 确认前一日其余未压样本转为 cold，验证日压缩照常完成
            async with database.get_db() as db:
                st = (await (await db.execute("SELECT archive_state FROM memories WHERE id=?", (f"d_edge_{idx}",))).fetchone())[0]
                self.assertEqual(st, "cold")

    async def test_stale_preview_conflict_and_mark_scanned_and_beyond_600_scan(self):
        topic = await memory_topics.create_topic(
            name="并发与深历史测试", mode="collection", scope_mode="shared_per_store", description="读书"
        )
        now = time.time()
        async with database.get_db() as db:
            for i in range(605):
                ts = now - i * 10
                await db.execute(
                    "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, archive_state) "
                    "VALUES (?, 'important', ?, '[\"日常\"]', 0.5, ?, ?, ?, 'active')",
                    (f"m_pad_{i}", f"较近记录 {i}", ts, ts, ts),
                )
            old_ts = now - 90000
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, archive_state, period_kind) "
                "VALUES ('wk_deep_601', 'daily', '很久以前聊过《卡拉马佐夫兄弟》的震撼片段。', '[\"卡拉马佐夫兄弟\"]', 0.7, ?, ?, ?, 'active', 'week')",
                (old_ts, old_ts, old_ts),
            )
            await db.commit()

        # AH-20261127-06: 超过 600 条仍能精确搜回旧周卡；空查询支持 next_before_ts 翻页
        with patch.object(memory, "get_embedding", AsyncMock(return_value=None)):
            deep_scan = self.client.post(
                f"/api/memory-topics/{topic['id']}/scan-history",
                json={"store": "main", "query": "卡拉马佐夫兄弟"},
            )
            self.assertEqual(deep_scan.status_code, 200)
            self.assertEqual([c["id"] for c in deep_scan.json()["calendar_candidates"]], ["wk_deep_601"])

            page1 = self.client.post(f"/api/memory-topics/{topic['id']}/scan-history", json={"store": "main", "query": ""}).json()
            self.assertTrue(page1["has_more_history"])
            self.assertIsNotNone(page1["next_before_ts"])

        # AH-20261127-03: mark-scanned 真正提交持久化且重复调用返回 marked=0
        m1 = self.client.post(
            f"/api/memory-topics/{topic['id']}/mark-scanned",
            json={"store": "main", "source_ids": ["wk_deep_601"]},
        )
        self.assertEqual(m1.status_code, 200)
        self.assertEqual(m1.json()["marked"], 1)
        m2 = self.client.post(
            f"/api/memory-topics/{topic['id']}/mark-scanned",
            json={"store": "main", "source_ids": ["wk_deep_601"]},
        )
        self.assertEqual(m2.json()["marked"], 0)
        with patch.object(memory, "get_embedding", AsyncMock(return_value=None)):
            after_mark = self.client.post(
                f"/api/memory-topics/{topic['id']}/scan-history",
                json={"store": "main", "query": "卡拉马佐夫兄弟"},
            ).json()
            self.assertEqual(after_mark["calendar_candidates"], [])

        # AH-20261127-02: 双页并发预览版本冲突拒绝覆写 + 撤销后旧预览返回 409
        with patch.object(memory, "get_embedding", AsyncMock(return_value=None)):
            r_init = self.client.post(f"/api/memory-topics/{topic['id']}/consolidate", json={
                "store": "main", "title": "书单", "summary": "初版摘要", "keywords": ["书"], "memory_ids": ["m_pad_0"],
            })
            self.assertEqual(r_init.status_code, 200)
            card_id = r_init.json()["card"]["id"]

            prev_a = self.client.post(f"/api/memory-topics/{topic['id']}/preview", json={"store": "main", "memory_ids": ["m_pad_1"]}).json()
            prev_b = self.client.post(f"/api/memory-topics/{topic['id']}/preview", json={"store": "main", "memory_ids": ["m_pad_2"]}).json()

            ok_a = self.client.post(f"/api/memory-topics/{topic['id']}/consolidate", json={
                "store": "main",
                "title": prev_a["title"],
                "summary": "人工润色 A",
                "keywords": prev_a["keywords"],
                "memory_ids": ["m_pad_1"],
                "target_card_id": prev_a["target_card_id"],
                "expected_card_version": prev_a["expected_card_version"],
            })
            self.assertEqual(ok_a.status_code, 200)

            stale_b = self.client.post(f"/api/memory-topics/{topic['id']}/consolidate", json={
                "store": "main",
                "title": prev_b["title"],
                "summary": "过期覆写 B",
                "keywords": prev_b["keywords"],
                "memory_ids": ["m_pad_2"],
                "target_card_id": prev_b["target_card_id"],
                "expected_card_version": prev_b["expected_card_version"],
            })
            self.assertEqual(stale_b.status_code, 409)
            detail_now = self.client.get(f"/api/memory-topics/{topic['id']}/detail?store=main").json()
            self.assertEqual(detail_now["cards"][0]["summary"], "人工润色 A")

            prev_before_undo = self.client.post(f"/api/memory-topics/{topic['id']}/preview", json={"store": "main", "memory_ids": ["m_pad_3"]}).json()
            self.assertEqual(self.client.post(f"/api/memory-topics/cards/{card_id}/undo", json={"store": "main"}).status_code, 200)
            stale_after_undo = self.client.post(f"/api/memory-topics/{topic['id']}/consolidate", json={
                "store": "main",
                "title": prev_before_undo["title"],
                "summary": prev_before_undo["summary"],
                "keywords": prev_before_undo["keywords"],
                "memory_ids": ["m_pad_3"],
                "target_card_id": prev_before_undo["target_card_id"],
                "expected_card_version": prev_before_undo["expected_card_version"],
            })
            self.assertEqual(stale_after_undo.status_code, 409)

    async def test_commit_revalidates_topic_scope_and_enabled_in_write_tx(self):
        topic = await memory_topics.create_topic(
            name="并发改作用域测试", mode="collection", scope_mode="shared_per_store", description="测试"
        )
        now = time.time()
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, archive_state) "
                "VALUES ('m_scope_1', 'important', '一条待归拢的记忆。', '[\"测试\"]', 0.6, ?, ?, ?, 'active')",
                (now, now, now),
            )
            await db.commit()

        # AH-20261127-02: embedding 等待期间如果主题被改为仅限另一库或停用，写入事务内必须以 409 拒绝
        async def _flip_scope_during_embedding(*_args, **_kwargs):
            await memory_topics.update_topic(topic["id"], scope_mode="chatroom")
            return None

        with patch.object(memory, "get_embedding", AsyncMock(side_effect=_flip_scope_during_embedding)):
            conflict_resp = self.client.post(f"/api/memory-topics/{topic['id']}/consolidate", json={
                "store": "main",
                "title": "并发测试卡片",
                "summary": "不应落库的内容",
                "keywords": ["测试"],
                "memory_ids": ["m_scope_1"],
            })
        self.assertEqual(conflict_resp.status_code, 409)
        self.assertEqual(self.client.get(f"/api/memory-topics/{topic['id']}/detail?store=main").status_code, 400)
        async with database.get_db() as db:
            card_cnt = (await (await db.execute(
                "SELECT COUNT(*) FROM memory_topic_cards WHERE topic_id=?",
                (topic["id"],),
            )).fetchone())[0]
        self.assertEqual(card_cnt, 0)

        await memory_topics.update_topic(topic["id"], scope_mode="shared_per_store", enabled=False)
        self.assertEqual(
            self.client.post(f"/api/memory-topics/{topic['id']}/preview", json={"store": "main", "memory_ids": ["m_scope_1"]}).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(f"/api/memory-topics/{topic['id']}/consolidate", json={
                "store": "main",
                "title": "已停用主题卡片",
                "summary": "不应写入",
                "memory_ids": ["m_scope_1"],
            }).status_code,
            400,
        )

    async def test_concurrent_mark_scanned_deduplicated_atomically(self):
        topic = await memory_topics.create_topic(
            name="并发标记已扫描", mode="collection", scope_mode="shared_per_store", description="测试"
        )
        # AH-20261127-03: 并发两次标记同一张记忆，数据库唯一约束 + INSERT OR IGNORE 保证只落 1 条
        counts = await asyncio.gather(
            memory_topics.mark_historical_scanned(topic["id"], "main", ["m_dup_1"]),
            memory_topics.mark_historical_scanned(topic["id"], "main", ["m_dup_1"]),
        )
        self.assertEqual(sum(counts), 1)
        async with database.get_db() as db:
            row_cnt = (await (await db.execute(
                "SELECT COUNT(*) FROM memory_topic_links WHERE topic_id=? AND source_store='main' AND target_kind='scan_mark' AND source_id='m_dup_1' AND status='active'",
                (topic["id"],),
            )).fetchone())[0]
        self.assertEqual(row_cnt, 1)

    async def test_scan_history_same_second_cursor_and_query_pagination(self):
        topic = await memory_topics.create_topic(
            name="同秒翻页测试", mode="collection", scope_mode="shared_per_store", description="核对关键字"
        )
        same_ts = time.time() - 5000
        async with database.get_db() as db:
            # 601 条完全同时间戳的卡片，按 id DESC 排序时 m_tie_0000 排在第 601 条
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, archive_state) "
                "VALUES ('m_tie_0000', 'important', '第601条同秒记录 核对关键字', '[\"核对关键字\"]', 0.8, ?, ?, ?, 'active')",
                (same_ts, same_ts, same_ts),
            )
            for i in range(1, 601):
                await db.execute(
                    "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, archive_state) "
                    "VALUES (?, 'important', ?, ?, 0.5, ?, ?, ?, 'active')",
                    (
                        f"m_tie_{i:04d}",
                        f"同秒填充 {i}" + (" 核对关键字" if i == 600 else ""),
                        '["核对关键字"]' if i == 600 else '["日常"]',
                        same_ts,
                        same_ts,
                        same_ts,
                    ),
                )
            await db.commit()

        # AH-20261127-06: 同秒 601 条
        with patch.object(memory, "get_embedding", AsyncMock(return_value=None)):
            # 1) 默认 limit=40 带词查询：首页同时返回第 600 与第 601 张命中卡且 has_more_history=False
            full_q = self.client.post(f"/api/memory-topics/{topic['id']}/scan-history", json={
                "store": "main", "query": "核对关键字", "limit": 40,
            }).json()
            self.assertEqual([c["id"] for c in full_q["standalone_candidates"]], ["m_tie_0600", "m_tie_0000"])
            self.assertFalse(full_q["has_more_history"])
            self.assertIsNone(full_q["next_before_id"])

            # 2) limit=1 带词游标翻页：第 1 页返回 m_tie_0600，第 2 页返回 m_tie_0000，绝不跨页重复
            p1 = self.client.post(f"/api/memory-topics/{topic['id']}/scan-history", json={
                "store": "main", "query": "核对关键字", "limit": 1,
            }).json()
            self.assertTrue(p1["has_more_history"])
            self.assertEqual([c["id"] for c in p1["standalone_candidates"]], ["m_tie_0600"])
            p2 = self.client.post(f"/api/memory-topics/{topic['id']}/scan-history", json={
                "store": "main",
                "query": "核对关键字",
                "limit": 1,
                "before_ts": p1["next_before_ts"],
                "before_id": p1["next_before_id"],
            }).json()
            self.assertEqual([c["id"] for c in p2["standalone_candidates"]], ["m_tie_0000"])
            self.assertFalse(p2["has_more_history"])

            # 3) 禁用 FTS + 空查询同秒 601 条窗口翻页：第 1 页游标指向第 600 条(m_tie_0001)，第 2 页找回 m_tie_0000
            with patch.object(memory_topics, "search_records_fts", AsyncMock(return_value={})):
                e1 = self.client.post(f"/api/memory-topics/{topic['id']}/scan-history", json={
                    "store": "main", "query": "",
                }).json()
                self.assertTrue(e1["has_more_history"])
                self.assertEqual(e1["next_before_id"], "m_tie_0001")
                self.assertEqual([c["id"] for c in e1["standalone_candidates"]], ["m_tie_0600"])
                e2 = self.client.post(f"/api/memory-topics/{topic['id']}/scan-history", json={
                    "store": "main",
                    "query": "",
                    "before_ts": e1["next_before_ts"],
                    "before_id": e1["next_before_id"],
                }).json()
                self.assertEqual([c["id"] for c in e2["standalone_candidates"]], ["m_tie_0000"])
                self.assertFalse(e2["has_more_history"])

        # 4) 增加第 602 张更早旧卡并开启 FTS，确认带词回溯跨页严格互斥
        older_ts = same_ts - 60
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, archive_state) "
                "VALUES ('m_tie_older', 'important', '第602条更早记录 核对关键字', '[\"核对关键字\"]', 0.8, ?, ?, ?, 'active')",
                (older_ts, older_ts, older_ts),
            )
            await db.commit()
        with patch.object(memory, "get_embedding", AsyncMock(return_value=None)):
            q1 = self.client.post(f"/api/memory-topics/{topic['id']}/scan-history", json={
                "store": "main", "query": "核对关键字", "limit": 2,
            }).json()
            self.assertTrue(q1["has_more_history"])
            q2 = self.client.post(f"/api/memory-topics/{topic['id']}/scan-history", json={
                "store": "main",
                "query": "核对关键字",
                "limit": 2,
                "before_ts": q1["next_before_ts"],
                "before_id": q1["next_before_id"],
                "exclude_ids": q1["next_exclude_ids"],
            }).json()
        q1_ids = {c["id"] for c in q1["standalone_candidates"]}
        q2_ids = {c["id"] for c in q2["standalone_candidates"]}
        self.assertEqual(q1_ids, {"m_tie_0600", "m_tie_0000"})
        self.assertEqual(q2_ids, {"m_tie_older"})
        self.assertTrue(q1_ids.isdisjoint(q2_ids))

    async def test_scan_history_cross_window_never_skips_gap_or_repeats(self):
        topic = await memory_topics.create_topic(
            name="书单脉络", mode="collection", scope_mode="shared_per_store", description="读书思考"
        )
        base_ts = time.time() - 2000
        async with database.get_db() as db:
            # 600 张无关近卡构成第一窗口，win_tail 为 m_recent_001
            for i in range(1, 601):
                ts = base_ts + i * 10
                await db.execute(
                    "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, archive_state) "
                    "VALUES (?, 'important', ?, '[\"日常\"]', 0.5, ?, ?, ?, 'active')",
                    (f"m_recent_{i:03d}", f"普通日常记录 {i}", ts, ts, ts),
                )
            # 窗口外第 601 张：仅匹配部分词面/向量的中间卡（位于 win_tail 与精确旧周卡之间）
            gap_ts = base_ts - 100
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, archive_state) "
                "VALUES ('m_gap_mid', 'important', '昨晚重温了关于读书的小记。', '[\"读书\"]', 0.7, ?, ?, ?, 'active')",
                (gap_ts, gap_ts, gap_ts),
            )
            # 窗口外第 602 张（更早）：精确包含整句检索词的旧周卡
            week_ts = base_ts - 200
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, archive_state, period_kind) "
                "VALUES ('wk_deep_exact', 'daily', '很久前聊过沉默读书那晚的体会。', '[\"沉默读书\"]', 0.8, ?, ?, ?, 'active', 'week')",
                (week_ts, week_ts, week_ts),
            )
            # 窗口外第 603 张（更早）：无关噪音卡
            tail_ts = base_ts - 300
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, archive_state) "
                "VALUES ('m_deep_noise', 'important', '今天买菜花了二十块。', '[\"买菜\"]', 0.4, ?, ?, ?, 'active')",
                (tail_ts, tail_ts, tail_ts),
            )
            await db.commit()

        # 1) 禁用 FTS 与向量（中文词面匹配，gaplex 场景）
        with (
            patch.object(memory, "get_embedding", AsyncMock(return_value=None)),
            patch.object(memory_topics, "search_records_fts", AsyncMock(return_value={})),
        ):
            p1 = self.client.post(f"/api/memory-topics/{topic['id']}/scan-history", json={
                "store": "main", "query": "沉默读书", "limit": 30,
            }).json()
            self.assertEqual([c["id"] for c in p1["calendar_candidates"]], ["wk_deep_exact"])
            self.assertTrue(p1["has_more_history"])
            # 游标必须停在第一窗口末尾，绝不能跳过 m_gap_mid 跳去 wk_deep_exact
            self.assertEqual(p1["next_before_id"], "m_recent_001")
            self.assertIn("wk_deep_exact", p1["next_exclude_ids"])

            p2 = self.client.post(f"/api/memory-topics/{topic['id']}/scan-history", json={
                "store": "main",
                "query": "沉默读书",
                "limit": 30,
                "before_ts": p1["next_before_ts"],
                "before_id": p1["next_before_id"],
                "exclude_ids": p1["next_exclude_ids"],
            }).json()
            self.assertEqual([c["id"] for c in p2["standalone_candidates"]], ["m_gap_mid"])
            self.assertEqual(p2["calendar_candidates"], [])
            self.assertFalse(p2["has_more_history"])

        # 2) 开启真实 SQLite FTS + 向量（gap 场景）：向量仅命中 m_gap_mid，FTS 命中 wk_deep_exact
        async with database.get_db() as db:
            blob = memory._pack_embedding([1.0, 0.0])
            await db.execute("UPDATE memories SET embedding=?, embedding_model='test-vec' WHERE id='m_gap_mid'", (blob,))
            await db.commit()
        with (
            patch("memory_vectors.current_embedding_model_key", return_value="test-vec"),
            patch("memory_vectors.embedding_model_of", return_value="test-vec"),
            patch("memory_vectors.embedding_model_compatible", return_value=True),
            patch.object(memory, "get_embedding", AsyncMock(return_value=[1.0, 0.0])),
        ):
            v1 = self.client.post(f"/api/memory-topics/{topic['id']}/scan-history", json={
                "store": "main", "query": "沉默读书", "limit": 30,
            }).json()
            self.assertEqual([c["id"] for c in v1["calendar_candidates"]], ["wk_deep_exact"])
            self.assertTrue(v1["has_more_history"])
            self.assertEqual(v1["next_before_id"], "m_recent_001")
            v2 = self.client.post(f"/api/memory-topics/{topic['id']}/scan-history", json={
                "store": "main",
                "query": "沉默读书",
                "limit": 30,
                "before_ts": v1["next_before_ts"],
                "before_id": v1["next_before_id"],
                "exclude_ids": v1["next_exclude_ids"],
            }).json()
            self.assertEqual([c["id"] for c in v2["standalone_candidates"]], ["m_gap_mid"])
            self.assertEqual(v2["calendar_candidates"], [])
            self.assertFalse(v2["has_more_history"])

    async def test_scan_history_three_page_gap_preserves_exclude_until_cursor_passes(self):
        topic = await memory_topics.create_topic(
            name="三页跨窗书单", mode="collection", scope_mode="shared_per_store", description="读书脉络"
        )
        base_ts = time.time() - 5000
        vec_blob = memory._pack_embedding([1.0, 0.0])
        async with database.get_db() as db:
            for i in range(1, 601):
                ts = base_ts + i * 10
                await db.execute(
                    "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, archive_state) "
                    "VALUES (?, 'important', ?, '[\"日常\"]', 0.5, ?, ?, ?, 'active')",
                    (f"m3_recent_{i:03d}", f"普通日常 {i}", ts, ts, ts),
                )
            # 31 张介于窗口末尾与精确旧周卡之间的相关卡（每页 30 条时会跨第 2/3 两页）
            for g in range(1, 32):
                gts = base_ts - g * 10
                await db.execute(
                    "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, archive_state, embedding, embedding_model) "
                    "VALUES (?, 'important', ?, '[\"读书\"]', 0.7, ?, ?, ?, 'active', ?, 'test-vec')",
                    (f"m3_gap_{g:02d}", f"昨晚重温读书随笔第{g}段。", gts, gts, gts, vec_blob),
                )
            week_ts = base_ts - 500
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, archive_state, period_kind) "
                "VALUES ('wk3_deep_exact', 'daily', '很久前聊过沉默读书那晚的体会。', '[\"沉默读书\"]', 0.8, ?, ?, ?, 'active', 'week')",
                (week_ts, week_ts, week_ts),
            )
            noise_ts = base_ts - 700
            await db.execute(
                "INSERT INTO memories (id, type, content, keywords, importance, created_at, source_start_ts, source_end_ts, archive_state) "
                "VALUES ('m3_tail_noise', 'important', '今天买菜花了二十块。', '[\"买菜\"]', 0.4, ?, ?, ?, 'active')",
                (noise_ts, noise_ts, noise_ts),
            )
            await db.commit()

        async def _assert_three_pages():
            p1 = self.client.post(f"/api/memory-topics/{topic['id']}/scan-history", json={
                "store": "main", "query": "沉默读书", "limit": 30,
            }).json()
            self.assertEqual([c["id"] for c in p1["calendar_candidates"]], ["wk3_deep_exact"])
            self.assertEqual(p1["standalone_candidates"], [])
            self.assertTrue(p1["has_more_history"])
            self.assertIn("wk3_deep_exact", p1["next_exclude_ids"])

            p2 = self.client.post(f"/api/memory-topics/{topic['id']}/scan-history", json={
                "store": "main",
                "query": "沉默读书",
                "limit": 30,
                "before_ts": p1["next_before_ts"],
                "before_id": p1["next_before_id"],
                "exclude_ids": p1["next_exclude_ids"],
            }).json()
            p2_ids = [c["id"] for c in p2["standalone_candidates"]]
            self.assertEqual(len(p2_ids), 30)
            self.assertEqual(p2["calendar_candidates"], [])
            self.assertTrue(p2["has_more_history"])
            # 游标停在第 30 张中间卡，尚未越过 wk3_deep_exact，排除列表必须继续保留 wk3_deep_exact
            self.assertIn("wk3_deep_exact", p2["next_exclude_ids"])

            p3 = self.client.post(f"/api/memory-topics/{topic['id']}/scan-history", json={
                "store": "main",
                "query": "沉默读书",
                "limit": 30,
                "before_ts": p2["next_before_ts"],
                "before_id": p2["next_before_id"],
                "exclude_ids": p2["next_exclude_ids"],
            }).json()
            self.assertEqual([c["id"] for c in p3["standalone_candidates"]], ["m3_gap_31"])
            self.assertEqual(p3["calendar_candidates"], [])
            self.assertFalse(p3["has_more_history"])
            seen = set(p2_ids) | {"m3_gap_31", "wk3_deep_exact"}
            self.assertEqual(len(seen), 32)

        with (
            patch.object(memory, "get_embedding", AsyncMock(return_value=None)),
            patch.object(memory_topics, "search_records_fts", AsyncMock(return_value={})),
        ):
            await _assert_three_pages()

        with (
            patch("memory_vectors.current_embedding_model_key", return_value="test-vec"),
            patch("memory_vectors.embedding_model_of", return_value="test-vec"),
            patch("memory_vectors.embedding_model_compatible", return_value=True),
            patch.object(memory, "get_embedding", AsyncMock(return_value=[1.0, 0.0])),
        ):
            await _assert_three_pages()


if __name__ == "__main__":
    unittest.main()
