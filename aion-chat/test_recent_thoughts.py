import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import aiosqlite

import chatroom
import memory
import recent_thoughts
import autonomy
import rooms
from memory import memory_kind_for_type, memory_kind_label


CREATE_MEMORY_TABLE = """
CREATE TABLE memories (
    id TEXT PRIMARY KEY, content TEXT NOT NULL, type TEXT DEFAULT 'event',
    created_at REAL NOT NULL, source_conv TEXT, embedding BLOB,
    keywords TEXT DEFAULT '', importance REAL DEFAULT 0.5,
    source_start_ts REAL, source_end_ts REAL, unresolved INTEGER DEFAULT 0,
    source_msg_id TEXT, evidence_summary TEXT DEFAULT '',
    evidence_detail_level TEXT DEFAULT 'summary',
    archive_state TEXT DEFAULT 'active', archived_at REAL
)
"""

CREATE_CHATROOM_MEMORY_TABLE = """
CREATE TABLE chatroom_memories (
    id TEXT PRIMARY KEY, room_id TEXT, scope TEXT DEFAULT 'connor',
    content TEXT NOT NULL, keywords TEXT DEFAULT '', importance REAL DEFAULT 0.5,
    created_at REAL NOT NULL, embedding BLOB,
    source_start_ts REAL, source_end_ts REAL, unresolved INTEGER DEFAULT 0,
    source_msg_id TEXT, memory_kind TEXT DEFAULT 'long_term',
    evidence_summary TEXT DEFAULT '', evidence_detail_level TEXT DEFAULT 'summary',
    archive_state TEXT DEFAULT 'active', archived_at REAL,
    compression_stage INTEGER DEFAULT 0, period_kind TEXT DEFAULT '',
    compression_batch_id TEXT DEFAULT '', source_memory_ids TEXT
)
"""


class LanThoughtMemoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "thoughts.db"
        async with aiosqlite.connect(self.db_path) as db:
            await db.executescript(CREATE_MEMORY_TABLE + ";" + CREATE_CHATROOM_MEMORY_TABLE + """;
                CREATE TABLE messages (id TEXT, conv_id TEXT, role TEXT, content TEXT, created_at REAL);
                CREATE TABLE chatroom_messages (id TEXT, room_id TEXT, sender TEXT, content TEXT, created_at REAL);
            """)
            await db.commit()
        self.connect = lambda: aiosqlite.connect(self.db_path)
        self.db_patches = [
            patch.object(recent_thoughts, "get_db", side_effect=self.connect),
            patch.object(memory, "get_db", side_effect=self.connect),
            patch.object(chatroom, "get_db", side_effect=self.connect),
        ]
        for p in self.db_patches:
            p.start()
        self.vector_patches = [
            patch("memory.get_embedding", new=AsyncMock(return_value=[0.1, 0.2, 0.3])),
            patch.object(chatroom, "get_embedding", new=AsyncMock(return_value=[0.1, 0.2, 0.3])),
        ]
        self.embedding = self.vector_patches[0].start()
        self.chatroom_embedding = self.vector_patches[1].start()
        self.notify_short_patch = patch.object(
            recent_thoughts, "_broadcast_recent_thoughts_changed", new=AsyncMock()
        )
        self.notify_card_patch = patch.object(
            recent_thoughts, "_broadcast_long_term_card", new=AsyncMock()
        )
        self.notify_short = self.notify_short_patch.start()
        self.notify_card = self.notify_card_patch.start()

    async def asyncTearDown(self):
        self.notify_card_patch.stop()
        self.notify_short_patch.stop()
        for p in reversed(self.vector_patches):
            p.stop()
        for p in reversed(self.db_patches):
            p.stop()
        self.temp.cleanup()

    async def test_thought_card_kinds_are_registered_for_both_actors(self):
        self.assertEqual("lan_thought", memory_kind_for_type("lan_thought"))
        self.assertEqual("岚的想法", memory_kind_label("lan_thought"))
        self.assertEqual("long_term", memory_kind_for_type("important"))

        lumi_id = await chatroom.save_chatroom_memory(
            "connor_unified", "connor", "Lumi 记下的一个长期想法。", memory_kind="lumi_thought"
        )
        other_id = await chatroom.save_chatroom_memory(
            "connor_unified", "connor", "未声明特殊种类的普通长期记忆。", memory_kind="unknown_kind"
        )
        async with aiosqlite.connect(self.db_path) as db:
            lumi_kind = (await (await db.execute(
                "SELECT memory_kind FROM chatroom_memories WHERE id=?", (lumi_id,)
            )).fetchone())[0]
            other_kind = (await (await db.execute(
                "SELECT memory_kind FROM chatroom_memories WHERE id=?", (other_id,)
            )).fetchone())[0]
        self.assertEqual("lumi_thought", lumi_kind)
        self.assertEqual("long_term", other_kind)

    async def test_short_term_thoughts_pool_supports_both_actors_and_chat_injection(self):
        t_aion = await recent_thoughts.save_recent_thought(
            "aion", "我想记住那篇旧日记里提到的湖边风声。",
            source_action="diary_browse", source_ref="di_aion_1",
        )
        t_connor = await recent_thoughts.save_recent_thought(
            "connor", "昨天在相册看到那只橘猫，下次想问问它近况。",
            source_action="album_browse", source_ref="alb_1",
        )
        self.assertIsNotNone(t_aion)
        self.assertIsNotNone(t_connor)
        # 3 天内重复内容去重
        self.assertIsNone(await recent_thoughts.save_recent_thought(
            "aion", "我想记住那篇旧日记里提到的湖边风声。", source_action="diary_browse",
        ))
        # 短期池不再直接写 memories 表
        async with aiosqlite.connect(self.db_path) as db:
            mem_count = (await (await db.execute("SELECT COUNT(*) FROM memories")).fetchone())[0]
        self.assertEqual(0, mem_count)

        aion_prompt = await recent_thoughts.take_recent_thoughts_for_chat("aion", limit=5)
        connor_prompt = await recent_thoughts.take_recent_thoughts_for_chat("connor", limit=5)
        self.assertIn("[你近期留在心里的想法]", aion_prompt)
        self.assertIn("湖边风声", aion_prompt)
        self.assertNotIn("橘猫", aion_prompt)
        self.assertIn("[你近期留在心里的想法]", connor_prompt)
        self.assertIn("橘猫", connor_prompt)
        self.assertIn("不要重复再提", aion_prompt)

    async def test_five_way_thought_review_and_fallback_scheduling(self):
        t_keep = await recent_thoughts.save_recent_thought("aion", "刚才只聊了个开头的电影名字，想再看看。", source_action="web_roam")
        t_upd = await recent_thoughts.save_recent_thought("aion", "想研究一下手冲咖啡的水温。", source_action="web_roam")
        t_done = await recent_thoughts.save_recent_thought("aion", "好奇昨晚为什么突然停电了。", source_action="home_dynamics")
        t_fade = await recent_thoughts.save_recent_thought("aion", "三天前随手看到的一条热搜八卦。", source_action="web_roam")
        t_card = await recent_thoughts.save_recent_thought("aion", "以后我们每次周末散步都要带一壶热茶。", source_action="room_visit")
        t_priv = await recent_thoughts.save_recent_thought("aion", "我自己在房间里悄悄记下的一个小执念。", source_action="diary_browse")

        prep = await recent_thoughts.prepare_thought_review("aion")
        self.assertIsNotNone(prep)
        self.assertIn("thought_reviews", prep["prompt"])
        self.assertIn("memory_card", prep["prompt"])
        self.assertIn("private_note", prep["prompt"])

        fake_create_note = AsyncMock(return_value={"id": "rn_private_1", "status": "private"})
        with patch.object(rooms, "create_room_note", new=fake_create_note):
            stats = await recent_thoughts.apply_thought_reviews(
                "aion",
                [
                    {"id": t_keep["id"], "action": "keep", "reason": "只聊了开头"},
                    {"id": t_upd["id"], "action": "update", "updated_content": "想试一下 90 度浅烘手冲咖啡的口感。"},
                    {"id": t_done["id"], "action": "done", "reason": "已经聊透"},
                    {"id": t_fade["id"], "action": "fade", "reason": "过时了"},
                    {"id": t_card["id"], "action": "promote", "promote_target": "memory_card", "promoted_content": "和对方周末散步记得带一壶热茶。", "keywords": ["散步", "热茶"]},
                    {"id": t_priv["id"], "action": "promote", "promote_target": "private_note", "promoted_content": "只写给自己房间私人页的心事反思。", "promoted_title": "私人小记"},
                ],
                reviewed_ids=prep["ids"],
            )

        self.assertEqual(stats, {
            "kept": 1, "updated": 1, "done": 1, "faded": 1, "promoted_cards": 1, "promoted_private": 1,
        })
        fake_create_note.assert_awaited_once()
        self.assertEqual(fake_create_note.await_args.kwargs["status"], "private")
        self.assertEqual(fake_create_note.await_args.kwargs["readers"], [])

        active = await recent_thoughts.list_active_recent_thoughts("aion")
        self.assertEqual({x["id"] for x in active}, {t_keep["id"], t_upd["id"]})
        upd_row = next(x for x in active if x["id"] == t_upd["id"])
        self.assertIn("90 度浅烘", upd_row["content"])

        cards = await recent_thoughts.list_long_term_thought_cards("aion")
        self.assertEqual(1, len(cards))
        self.assertEqual("和对方周末散步记得带一壶热茶。", cards[0]["content"])

        # 刚 review 过 0 秒内不应触发兜底
        self.assertEqual([], await recent_thoughts.list_thoughts_needing_fallback_review("aion"))

        # 拨回 5 小时前且没有新聊天 -> 仍等待；加入新聊天后立刻到期
        old_ts = time.time() - 5 * 3600
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("UPDATE recent_thoughts SET last_reviewed_at=?, updated_at=? WHERE id=?", (old_ts, old_ts, t_keep["id"]))
            await db.commit()
        self.assertEqual([], await recent_thoughts.list_thoughts_needing_fallback_review("aion"))

        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("INSERT INTO messages VALUES ('m1','c1','user','聊一下刚才那部电影',?)", (old_ts + 60,))
            await db.commit()
        due = await recent_thoughts.list_thoughts_needing_fallback_review("aion")
        self.assertEqual([t_keep["id"]], [d["id"] for d in due])

        # autonomy 闲时兜底调用能正确消费 JSON 并把条目标记为 done
        with patch.object(autonomy, "_actor_context", new=AsyncMock(return_value=[{"role": "user", "content": "聊电影"}])), \
             patch.object(autonomy, "_call_actor", new=AsyncMock(return_value=f'{{"thought_reviews":[{{"id":"{t_keep["id"]}","action":"done","reason":"聊完了"}}]}}')):
            res = await autonomy._maybe_fallback_review_thoughts("aion")
        self.assertEqual(res["done"], 1)
        self.assertEqual([t_upd["id"]], [x["id"] for x in await recent_thoughts.list_active_recent_thoughts("aion")])

    async def test_long_term_cards_crud_vector_recall_and_stage3_exclusion_for_both_actors(self):
        a_card = await recent_thoughts.create_long_term_thought_card(
            "aion", "记忆应当保留理解变化的过程，而不仅是当时的结论。", keywords="记忆,理解",
        )
        c_card = await recent_thoughts.create_long_term_thought_card(
            "connor", "周末想和对方一起去海边听傍晚的潮声。", keywords="海边,散步",
        )
        self.assertTrue(a_card["embedding_ready"])
        self.assertTrue(c_card["embedding_ready"])
        self.assertEqual("main", a_card["store"])
        self.assertEqual("chatroom", c_card["store"])

        # 语义召回可命中，Stage 3 近期条数补足必须跳过 lan_thought / lumi_thought
        a_recalled, _ = await memory.recall_memories("记忆和理解怎样变化", query_keywords=[], threshold=0.45)
        a_recent, _ = await memory.build_surfacing_memories(topic="", keywords=[], max_total=8)
        self.assertIn(a_card["id"], [m["id"] for m in a_recalled])
        self.assertNotIn(a_card["id"], [m["id"] for m in a_recent])

        c_recalled = await chatroom.recall_chatroom_memories("去海边听潮声", "connor_unified", "connor", [], threshold=0.45)
        c_recent, _ = await chatroom.build_surfacing_chatroom_memories(topic="", keywords=[], max_total=8)
        self.assertIn(c_card["id"], [m["id"] for m in c_recalled])
        self.assertNotIn(c_card["id"], [m["id"] for m in c_recent])

        # 原地修改并重算向量 + 归档同步从 active 列表移除
        updated_c = await recent_thoughts.update_long_term_thought_card(
            "connor", c_card["id"], "挑个晴朗傍晚一起去海边堤坝看日落。", keywords="海边,日落",
        )
        self.assertEqual("挑个晴朗傍晚一起去海边堤坝看日落。", updated_c["content"])
        self.assertEqual("海边,日落", updated_c["keywords"])
        self.assertTrue(await recent_thoughts.archive_long_term_thought_card("aion", a_card["id"]))
        self.assertFalse(await recent_thoughts.archive_long_term_thought_card("aion", a_card["id"]))
        self.assertEqual([], await recent_thoughts.list_long_term_thought_cards("aion"))
        self.assertEqual(1, len(await recent_thoughts.list_long_term_thought_cards("connor")))


class DiaryBrowseTests(unittest.IsolatedAsyncioTestCase):
    async def test_home_dynamics_can_choose_silence(self):
        with patch.object(autonomy, "_home_dynamics_snapshot", new=AsyncMock(return_value=("今天很安静", []))), \
             patch.object(autonomy, "_ask_actor_json", new=AsyncMock(return_value={
                 "after_read_action": "none", "reason": "暂时没有想说的",
             })), \
             patch.object(autonomy, "append_idle_event", new=AsyncMock(return_value={"id": "quiet_event"})), \
             patch("diary.save_diary_entry", new=AsyncMock()) as save:
            result = await autonomy._run_home_dynamics("aion")

        self.assertEqual("quiet_event", result["event"]["id"])
        save.assert_not_awaited()

    async def test_blank_home_dynamics_diary_is_not_filled_with_boilerplate(self):
        with patch("diary.save_diary_entry", new=AsyncMock()) as save:
            result = await autonomy._write_home_dynamics_diary(
                "aion", {"diary_title": "", "diary_content": ""}, "家庭时间轴"
            )
        self.assertIsNone(result)
        save.assert_not_awaited()

    async def test_actor_may_read_full_personal_diary_without_sharing(self):
        class Cursor:
            async def fetchone(self):
                return {
                    "id": "di_aion_1", "title": "旧日子", "mood": "平静",
                    "content": "这是我写给自己的一篇旧日记，里面有真正的正文。",
                    "created_at": 100000,
                }

        class Db:
            row_factory = None

            async def execute(self, sql, params):
                self_params = params
                assert self_params == ("aion",)
                assert "WHERE author=?" in sql
                return Cursor()

        class Context:
            async def __aenter__(self):
                return Db()

            async def __aexit__(self, *_args):
                return False

        with patch.object(autonomy, "get_db", return_value=Context()), \
             patch.object(autonomy, "_ask_actor_json", new=AsyncMock(return_value={
                 "reflection": "还记得这个时刻。", "recent_thought": "",
             })) as read, \
             patch.object(autonomy, "append_idle_event", new=AsyncMock(return_value={"id": "event_1"})):
            result = await autonomy._run_diary_browse("aion")

        self.assertEqual(result["read_diary_id"], "di_aion_1")
        self.assertEqual("", result["recent_thought"])
        prompt = read.await_args.args[1]
        self.assertIn("真正的正文", prompt)
        self.assertIn("不必把读后感发给用户", prompt)


if __name__ == "__main__":
    unittest.main()
