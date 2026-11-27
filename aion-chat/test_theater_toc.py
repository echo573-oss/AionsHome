import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

# 必须在业务模块导入前把运行数据指向隔离路径。
_ROOT = Path(tempfile.mkdtemp(prefix="aionshome-theater-toc-")).resolve()
os.environ.setdefault("AIONSHOME_DATA_DIR", str(_ROOT))
_SAFE_ROOT = Path(os.environ["AIONSHOME_DATA_DIR"]).resolve()
assert _SAFE_ROOT.is_relative_to(Path(tempfile.gettempdir()).resolve())

import aiosqlite
import config
import database
import theater_toc
import window_toc
from routes import theater, window_toc as toc_routes

assert Path(config.DATA_DIR).resolve() == _SAFE_ROOT
assert Path(config.DB_PATH).resolve().is_relative_to(_SAFE_ROOT)
assert Path(database.DB_PATH).resolve().is_relative_to(_SAFE_ROOT)


class TheaterTocTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db_path = _ROOT / f"{self._testMethodName}.db"
        self.db_patch = patch.object(database, "DB_PATH", self.db_path)
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.assertTrue(Path(database.DB_PATH).resolve().is_relative_to(_ROOT))
        await database.init_db()
        self.scheduled = self.enterContext(patch.object(window_toc, "schedule_check"))
        self.enterContext(patch.object(window_toc.manager, "broadcast", AsyncMock()))

    async def seed(self, count, *, conv="story", size=0, at=1000):
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO theater_conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (conv, "测试剧场", at, at),
            )
            await db.executemany(
                "INSERT INTO theater_messages (id, conv_id, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
                [(f"{conv}-{i}", conv, "user" if i % 2 else "assistant",
                  f"第{i}条|" + "文" * size + f"末尾物证{i}|", at) for i in range(1, count + 1)],
            )
            await db.commit()

    async def history(self, *, conv="story", before=None):
        async with database.get_db() as db:
            return await theater_toc.load_request_history(db, conv, 20, before=before)

    async def enable(self):
        return await toc_routes.update_window_toc_state(toc_routes.TocStateUpdate(
            scope_type="theater", scope_id="story", enabled=True,
        ))

    async def process(self, **kwargs):
        return await window_toc.process_scope_incremental("theater", "story", **kwargs)

    @staticmethod
    async def model(prompt, **_):
        if prompt.startswith("把以下连续剧情"):
            return json.dumps({"title": "失踪的钥匙", "summary": "只有守门人见过铜钥匙。"}, ensure_ascii=False)
        count = int(re.search(r"对话记录（共 (\d+) 条）", prompt)[1])
        first = re.search(r"第(\d+)条", prompt)[1]
        return json.dumps({"append_previous": None, "chapters": [{
            "start_idx": 1, "end_idx": count, "title": f"第{first}幕",
            "summary": f"来源第{first}幕；保留足够长的状态。" + "剧情" * 65,
        }]}, ensure_ascii=False)

    async def test_opt_in_independent_length_and_failure_preserves_gap(self):
        await self.seed(24, size=1500)
        await self.seed(24, conv="other")
        payload = await window_toc.get_scope_toc_payload("theater", "story")
        self.assertFalse(payload["state"]["enabled"])
        self.assertEqual(payload["state"]["keep_recent"], 12)
        with patch.object(window_toc, "_call_toc_model", AsyncMock(side_effect=RuntimeError("模拟失败"))) as model:
            self.assertEqual((await self.process(force=True))["skipped"], "disabled")
            model.assert_not_awaited()
            self.assertTrue((await self.enable())["enabled"])
            self.scheduled.assert_called_with("theater", "story", context_limit=12)
            self.assertFalse((await self.process())["ok"])
            sent = model.await_args.args[0]
            self.assertIn("末尾物证1|", sent)  # 首条长正文的末尾不能被旧 550 字规则截掉
            self.assertIn("剧情场记", sent)
            self.assertEqual((await self.process())["skipped"], "cooldown")
        original, recap = await self.history()
        self.assertLess(len(original), 12)
        self.assertTrue(original[-1]["content"].startswith("第24条|"))
        self.assertIn(f"末尾物证{24 - len(original)}|", recap)
        self.assertIn("较早资料有省略", recap)
        self.assertNotIn("末尾物证24|", recap)
        self.assertEqual((await window_toc.get_scope_toc_payload("theater", "story"))["state"]["anchor_msg_id"], "")
        self.assertEqual(await self.history(conv="other"), (
            [{"role": "user" if i % 2 else "assistant", "content": f"第{i}条|末尾物证{i}|", "attachments": []}
             for i in range(5, 25)], "",
        ))

    async def test_character_threshold_starts_with_four_overflow_messages(self):
        await self.seed(15, size=1090)  # 最近 10 条约 1.1 万字，溢出 5 条但未达 6000 字
        await self.enable()
        with patch.object(window_toc, "_call_toc_model", AsyncMock(side_effect=self.model)):
            self.assertEqual((await self.process())["skipped"], "below_threshold")
            async with database.get_db() as db:
                await db.execute("UPDATE theater_messages SET content=content||? WHERE id='story-1'", ("增" * 1000,))
                await db.commit()
            self.assertEqual((await self.process())["processed_messages"], 5)

    async def test_rollup_modes_replay_and_no_future_or_duplicate(self):
        await self.seed(120)
        await self.enable()
        with patch.object(window_toc, "_call_toc_model", AsyncMock(side_effect=self.model)):
            for _ in range(13):
                self.assertEqual((await self.process())["processed_messages"], 8)
        payload = await window_toc.get_scope_toc_payload("theater", "story")
        self.assertEqual(len(payload["chapters"]), 13)
        self.assertEqual(len(payload["volumes"]), 1)
        self.assertEqual(sum(bool(ch["parent_id"]) for ch in payload["chapters"]), 6)
        original, standard = await self.history()
        self.assertEqual(len(original), 12)
        self.assertIn("只有守门人见过铜钥匙", standard)
        self.assertIn("第97幕", standard)
        self.assertNotIn("来源第1幕", standard)  # 阶段与自己的子幕不重复
        self.assertIn("第108条", standard)  # 等下一批的四条原话仍在
        self.assertNotIn("第109条", standard)
        await window_toc.update_scope_state("theater", "story", inject_mode="detailed")
        _, detailed = await self.history()
        self.assertGreater(len(detailed), len(standard))
        await window_toc.update_scope_state("theater", "story", inject_mode="off")
        self.assertEqual(await self.history(), (original, ""))
        jump = await window_toc.resolve_jump_target(payload["chapters"][0]["id"])
        self.assertEqual(jump["msg_id"], "story-1")
        replay = await theater.replay_message("story", jump["msg_id"])
        self.assertEqual(replay["messages"][0]["id"], "story-1")
        self.assertEqual(replay["messages"][-1]["id"], "story-13")
        self.assertEqual(replay["newer_target"], "story-14")
        await window_toc.update_scope_state("theater", "story", inject_mode="standard")
        async with database.get_db() as db:
            before = await (await db.execute(
                "SELECT created_at, rowid FROM theater_messages WHERE id='story-15'"
            )).fetchone()
        raw, past = await self.history(before=before)
        self.assertTrue(raw[-1]["content"].startswith("第14条"))
        self.assertNotIn("失踪的钥匙", past)
        self.assertIn("末尾物证2|", past)  # 第一幕与原文窗口重叠，重新带回缺失的开头
        self.assertNotIn("末尾物证3|", past)

    async def test_edit_invalidates_stage_and_rewinds_and_fork_isolated(self):
        await self.seed(32)
        await self.enable()
        with patch.object(window_toc, "_call_toc_model", AsyncMock(side_effect=self.model)):
            await self.process()
            await self.process()
        payload = await window_toc.get_scope_toc_payload("theater", "story")
        ids = [ch["id"] for ch in payload["chapters"]]
        await theater.update_message("story-10", theater.MsgUpdate(content="新剧情：遗失的是车票"))
        after = await window_toc.get_scope_toc_payload("theater", "story")
        self.assertEqual([ch["id"] for ch in after["chapters"]], ids[:1])
        self.assertEqual(after["state"]["anchor_msg_id"], "story-8")
        self.assertIn("新剧情：遗失的是车票", (await self.history())[1])
        self.assertNotIn("来源第9幕", (await self.history())[1])
        with patch.object(theater.theater_director, "load_all_notes", return_value={}), \
             patch.object(theater.theater_rp, "copy_conv_bindings", return_value=""):
            branch = await theater.fork_conversation("story", theater.TheaterForkRequest(message_id="story-5"))
        branch_id = branch.get("id") or branch["conversation"]["id"]
        fork_raw, fork_recap = await self.history(conv=branch_id)
        self.assertEqual(len(fork_raw), 5)
        self.assertFalse(fork_recap)
        fork_payload = await window_toc.get_scope_toc_payload("theater", branch_id)
        self.assertFalse(fork_payload["state"]["enabled"])
        self.assertEqual(fork_payload["chapters"], [])

    async def test_replay_rejects_message_from_other_scene(self):
        await self.seed(4, conv="other")
        async with database.get_db() as db:
            db.row_factory = aiosqlite.Row
            self.assertIsNone(await theater_toc.read_replay(db, "story", "other-1"))

    async def test_manual_titles_and_summaries_preserve_links_and_version_checks(self):
        await self.seed(40)
        await self.enable()
        with patch.object(window_toc, "_call_toc_model", AsyncMock(side_effect=self.model)), \
             patch.object(theater_toc, "ROLLUP_THRESHOLD", 3), \
             patch.object(theater_toc, "ROLLUP_BATCH_SIZE", 2):
            for _ in range(3):
                await self.process()
        payload = await window_toc.get_scope_toc_payload("theater", "story")
        scene, stage = payload["chapters"][0], payload["volumes"][0]
        stage = await window_toc.update_chapter(
            stage["id"], title="手改阶段", summary="手改总览", expected_version=stage["edit_version"],
        )
        self.assertIn("手改总览", (await self.history())[1])
        scene = await window_toc.update_chapter(
            scene["id"], title="手改分幕", summary="手改子幕详情", expected_version=scene["edit_version"],
        )
        self.assertTrue(scene["user_edited"])
        self.assertEqual(scene["parent_id"], stage["id"])
        self.assertEqual((await window_toc.resolve_jump_target(stage["id"]))["msg_id"], "story-1")
        self.assertEqual((await theater.replay_message("story", "story-1"))["messages"][0]["content"], "第1条|末尾物证1|")
        with self.assertRaises(window_toc.ChapterEditConflict):
            await window_toc.update_chapter(stage["id"], summary="用旧版本覆盖", expected_version=stage["edit_version"])
        payload = await window_toc.get_scope_toc_payload("theater", "story")
        stage = payload["volumes"][0]
        self.assertEqual(stage["summary"], "手改总览")
        self.assertFalse(stage["ai_visible"])
        self.assertIn("手改子幕详情", (await self.history())[1])
        self.assertNotIn("手改总览", (await self.history())[1])
        stage = await window_toc.update_chapter(
            stage["id"], summary="修订后的总览", expected_version=stage["edit_version"],
        )
        self.assertTrue(stage["ai_visible"])
        self.assertIn("修订后的总览", (await self.history())[1])

    async def test_send_puts_recap_in_data_channel_not_worldbook_scan(self):
        await self.seed(24)
        await self.enable()
        with patch.object(window_toc, "_call_toc_model", AsyncMock(side_effect=self.model)):
            await self.process()
        seen = []

        async def fake_stream(messages, *_args, **_kwargs):
            seen.extend(messages)
            yield "新的剧情。"

        prefix = [{"role": "system", "content": "角色设定", "_ctx": "persona"}]
        build = AsyncMock(return_value=(prefix, "", []))
        with patch.object(theater, "_build_theater_context_blocks", build), \
             patch.object(theater, "stream_ai", fake_stream):
            response = await theater.send_message("story", theater.MsgCreate(content="我们现在去哪里？"))
            async for _ in response.body_iterator:
                pass
        scan_input = build.await_args.args[2]
        self.assertEqual(len(scan_input), 12)
        self.assertFalse(any("剧情前情" in m["content"] for m in scan_input))
        self.assertEqual(seen[0]["content"], "角色设定")
        self.assertEqual(seen[1]["_ctx"], "memory")
        self.assertIn("来源第1幕", seen[1]["content"])
        self.assertEqual(seen[-1]["content"], "我们现在去哪里？")
