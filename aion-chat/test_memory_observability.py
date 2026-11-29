"""只用临时数据库验证召回观测，不调用外部模型。"""
import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
import database
import memory_observability as obs
from ai_providers import _dedup_incremental_recalled_memories
from context_blocks import CTX_MEMORY, context_message
from memory_ranking import _filter_salient_recall, score_and_rank_memories, select_recalled_memories
from routes.memory_library import router
from session_cache_helpers import extract_carried_memories, memory_entry_fingerprint, merge_session_recalled_memories
from system_logs import _connect, emit_chat_debug, logged_ai_call, save_log


def card(mid, score=0.8, vec=0.8, lexical=0.5, content=None):
    return dict(id=mid, type="daily", content=content or mid, keywords="测试词",
                score=score, vec_sim=vec, kw_score=lexical)


def prompt(*lines, backups=()):
    header = "[相关记忆]\n与当前话题相关："
    msg = context_message(CTX_MEMORY, header + "\n" + "\n".join(lines))
    msg.update(_recalled_memory_entries=list(lines), _recalled_memory_header=header,
               _backup_memory_lines=list(backups))
    return [msg]


class RecallTraceTests(unittest.TestCase):
    def test_window_boundary_refresh_and_legacy(self):
        line = "- 早先聊过的事"
        msgs = prompt(line)
        fp = memory_entry_fingerprint(line)
        prev = [{"fp": fp, "turn": 1, "content": line}]

        def run(turn, records=prev, **opts):
            return _dedup_incremental_recalled_memories(msgs, records, current_turn=turn, enabled=True, **opts)

        self.assertEqual(run(12)[3], 1)
        self.assertEqual(extract_carried_memories(prev, current_turn=12)[0]["turn"], 1)
        self.assertEqual(extract_carried_memories(prev, current_turn=13), [])
        self.assertEqual(extract_carried_memories(prev, current_turn=30, dedup_window_turns=None)[0]["turn"], 1)
        wake = run(13)
        self.assertTrue(wake[1][0]["rewoken"])
        self.assertEqual(wake[2][0]["turn"], 13)
        merged = merge_session_recalled_memories(prev, wake[2])
        self.assertEqual(merged[0]["turn"], 13)
        self.assertEqual(run(14, merged)[3], 1)
        self.assertEqual(run(25, merged)[3], 0)
        for disabled in (None, 0, -1):
            self.assertEqual(run(50, dedup_window_turns=disabled)[3], 1)
        overflow = [{"fp": str(i), "turn": i, "content": str(i)} for i in range(32)]
        capped = merge_session_recalled_memories(prev + overflow, wake[2])
        self.assertEqual(len(capped), 32)
        self.assertEqual(capped[-1]["fp"], fp)
        self.assertEqual(sum(x["fp"] == fp for x in capped), 1)

    def test_real_filter_reasons_selection_and_dispatch_are_observational(self):
        rows = [card("top", .94, .95), card("plain", .92, .91),
                card("recent", .91, .88), card("standby", .90, .86),
                card("wake", .89, .84), card("cap", .88, .82),
                card("not_salient", .87, .1), card("drop", .76, .82)]
        rows += [card(f"low-{i}", .02, .1, 0) for i in range(30)]
        trace = obs.RecallTrace("main")
        passed = _filter_salient_recall(rows, recall_trace=trace)
        self.assertEqual(passed, _filter_salient_recall(rows))
        self.assertEqual([m["id"] for m in passed], ["top","plain","recent","standby","wake","cap"])
        args = dict(surfaced=[dict(id="other", content="top")], surfaced_ids={"top"}, limit=3)
        selected = select_recalled_memories(passed, **args, recall_trace=trace)
        self.assertEqual(selected, select_recalled_memories(passed, **args))
        # 去掉背景重复后选中 plain/recent/standby，recent 被热轮去重，由旧 wake 补上。
        lines = ["- " + row["content"] for row in selected]
        wake_line = "- wake"
        trace.bind_prompt(selected, lines, [passed[4]], [wake_line])
        meta = {"_recall_trace": trace}
        obs.begin_recall_dispatch(meta)
        prev = [{"fp": memory_entry_fingerprint("- recent"), "turn": 7},
                {"fp": memory_entry_fingerprint(wake_line), "turn": 1}]
        skipped = set()
        delta = _dedup_incremental_recalled_memories(
            prompt(*lines, backups=[wake_line]), prev, current_turn=13, enabled=True, skipped_fps=skipped,
        )
        sent = {x["fp"]: (x["backfilled"], x.get("rewoken", False)) for x in delta[1]}
        obs.note_session_recall(meta, {"_recall_sent_flags": sent, "_recall_skipped_fps": skipped})
        entries = trace.outcomes()
        self.assertEqual({k: entries[k]["final_state"] for k in ("top","plain","recent","standby","wake","cap","not_salient","drop","low-0")}, {
            "top":"content_deduped", "plain":"injected", "recent":"session_deduped", "standby":"injected",
            "wake":"rewoken", "cap":"cap_cut", "not_salient":"salience_filtered", "drop":"dropoff_cut", "low-0":"low_score",
        })
        v = trace.verdict(entries, 100)
        self.assertEqual((v["sent_count"], v["backfilled_count"], v["counts"]["low_score"]), (3, 1, 30))
        self.assertEqual(len(v["entries"]), 20)
        self.assertEqual(len(trace.stat_rows(entries, 100)), 6)
        # 普通补位与重连全量发送：后一次模型尝试覆盖旧热轮状态。
        sent[memory_entry_fingerprint(wake_line)] = (True, False)
        self.assertEqual(trace.outcomes()["wake"]["final_state"], "backfilled")
        obs.begin_recall_dispatch(meta)
        self.assertEqual(trace.outcomes()["recent"]["final_state"], "injected")
        self.assertEqual(trace.outcomes()["wake"]["final_state"], "cap_cut")

        kwargs = dict(clean_query="测试词", query_keywords=["测试词"], query_vec=[1.0],
                      vec_sims=[.9, .6], threshold=.45)
        self.assertEqual(
            score_and_rank_memories(rows[:2], **kwargs),
            score_and_rank_memories(rows[:2], **kwargs, recall_trace=obs.RecallTrace("main")),
        )


class RecallStatsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        db_path = root / "chat.db"
        self.enterContext(patch.dict(os.environ, {"AIONSHOME_DATA_DIR": str(root)}))
        self.enterContext(patch.object(config, "DATA_DIR", root))
        self.enterContext(patch.object(config, "DB_PATH", db_path))
        self.enterContext(patch.object(database, "DB_PATH", db_path))
        for path in (config.DATA_DIR, config.DB_PATH, database.DB_PATH):
            self.assertTrue(Path(path).resolve().is_relative_to(root))
        self.enterContext(patch("routes.memory_library._broadcast", AsyncMock()))
        self.enterContext(patch("routes.memory_library._names", return_value=("用户", "岚", "Lumi")))
        self.enterContext(patch.object(obs, "_RECENT", {store: obs.deque(maxlen=30) for store in obs.STORES}))
        await database.init_db()
        async with database.get_db() as db:
            old = time.time() - 30 * 86400
            await db.executemany("INSERT INTO memories (id,content,type,created_at,archive_state) VALUES (?,?,?,?,?)", [
                ("same", "主库卡", "daily", old, "active"), ("runner", "主库候补", "daily", old, "active"),
                ("old", "旧卡", "daily", old, "active"), ("cold", "归档卡", "daily", old, "cold"),
                ("new", "新卡", "daily", time.time(), "active"),
            ])
            await db.executemany("INSERT INTO chatroom_memories (id,room_id,scope,content,created_at) VALUES (?,?,?,?,?)", [
                ("same","r","connor","第二库卡",old), ("other","r","group","旧范围卡",old),
            ])
            await db.commit()
        app = FastAPI()
        app.include_router(router)
        self.client = self.enterContext(TestClient(app))

    async def record(self, store, selected, unsent=(), skipped=False):
        trace = obs.RecallTrace(store)
        trace.mark(unsent, "cap_cut", matched=True)
        trace.bind_prompt([selected], ["- card"])
        meta = {"_recall_trace": trace, "_turn_id": f"{store}-turn"}
        obs.begin_recall_dispatch(meta)
        if skipped:
            obs.note_session_recall(meta, {"_recall_sent_flags": {}, "_recall_skipped_fps": [memory_entry_fingerprint("- card")]})
        v = await obs.finish_recall(meta)
        self.assertIsNone(await obs.finish_recall(meta))
        return v

    async def test_scope_stats_http_detail_and_delete(self):
        await self.record("main", card("same", content="私聊预览"), [card("runner"), card("cold")])
        await self.record("main", card("same"), [card("runner")], skipped=True)
        await self.record("chatroom", card("same", content="第二库预览"), [card("other")])
        url = "/api/memory-library"
        main = self.client.get(url + "/recall-stats").json()
        room = self.client.get(url + "/recall-stats?store=chatroom").json()
        self.assertEqual(main["summary"], dict(active_total=4, ever_matched=2, ever_injected=1,
            dormant_count=1, total_matched=4, total_injected=1, total_session_deduped=1))
        self.assertEqual([m["id"] for m in main["dormant"]], ["old"])
        self.assertEqual([m["id"] for m in main["runner_up"]], ["runner", "same"])
        self.assertEqual(main["frequent"][0]["preview"], "主库卡")
        self.assertEqual(room["summary"]["active_total"], 1)
        self.assertEqual(room["frequent"][0]["preview"], "第二库卡")
        self.assertEqual(len(main["recent_verdicts"]), 2)
        self.assertEqual(len(room["recent_verdicts"]), 1)
        self.assertTrue(all(v["store"] == "chatroom" for v in room["recent_verdicts"]))
        self.assertTrue(all(m["id"] != "other" for m in room["recent_verdicts"][0]["entries"]))
        self.assertEqual(self.client.get(url + "/recall-stats?store=other").status_code, 422)
        self.assertEqual(self.client.get(url + "/chatroom/other").status_code, 404)
        detail = self.client.get(url + "/main/same").json()["item"]["recall_stats"]
        self.assertEqual((detail["matched_count"], detail["injected_count"], detail["session_deduped_count"]), (2,1,1))
        self.assertGreaterEqual(detail["last_matched_at"], detail["last_injected_at"])
        blank = self.client.get(url + "/main/old").json()["item"]["recall_stats"]
        self.assertEqual(blank["matched_count"], 0)
        self.assertIsNone(blank["last_injected_at"])

        self.assertEqual(self.client.delete(url + "/main/same").status_code, 200)
        await self.record("main", card("same"))  # 已删除卡不会被并发的迟到写重新创建。
        main = self.client.get(url + "/recall-stats").json()
        self.assertEqual(main["frequent"], [])
        self.assertTrue(all(m["id"] != "same" for v in main["recent_verdicts"] for m in v["entries"]))
        async with database.get_db() as db:
            rows = await (await db.execute("SELECT store,memory_id FROM memory_recall_stats ORDER BY store,memory_id")).fetchall()
        self.assertEqual(rows, [("chatroom","same"), ("main","runner")])
        with self.assertRaises(ValueError):
            await obs.persist_recall_stats("other", [])

    async def test_log_enrichment_uses_final_dispatch_and_write_failure_is_nonfatal(self):
        trace = obs.RecallTrace("chatroom")
        trace.bind_prompt([card("same")], ["- card"])
        meta = {"_recall_trace": trace, "_turn_id": "turn"}

        @logged_ai_call("test")
        async def fake_model(messages, meta=None):
            obs.note_session_recall(meta, {"_recall_sent_flags": {}, "_recall_skipped_fps": [memory_entry_fingerprint("- card")]})
            return "回复"

        queue = asyncio.Queue()
        manager = AsyncMock()
        log_db = Path(self.tmp.name) / "system_logs.db"
        async def publish(entry):
            save_log(entry)

        with patch("system_logs.LOG_DB_PATH", log_db), patch("system_logs.notify_outbox_worker"), patch("system_logs._publish", publish):
            self.assertEqual(await fake_model([], meta), "回复")
            with patch.object(obs, "persist_recall_stats", side_effect=RuntimeError("模拟写入失败")), self.assertLogs(obs.log):
                await emit_chat_debug(queue, {"usage": {"system_log_id": meta["system_log_id"]}}, manager, recall_meta=meta)
            with _connect() as db:
                saved = db.execute("SELECT payload FROM logs WHERE id=?", (meta["system_log_id"],)).fetchone()
            self.assertEqual(json.loads(saved[0])["recall_verdict"]["counts"]["session_deduped"], 1)
        event = await queue.get()
        self.assertEqual(event["recall_verdict"]["counts"]["session_deduped"], 1)
        self.assertEqual(event["recall_verdict"]["sent_count"], 0)
        self.assertEqual(manager.broadcast.await_count, 1)
        self.assertEqual(len(obs.recent_verdicts("chatroom")), 1)
        self.assertEqual(obs.recent_verdicts("main"), [])
