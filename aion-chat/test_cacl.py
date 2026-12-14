import asyncio
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import cacl
import config
import database
from context_blocks import apply_prompt_cache_layout
from routes.capabilities import router


class Cognition(unittest.IsolatedAsyncioTestCase):
    key = ("private", "p", "aion")

    async def asyncSetUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, AIONSHOME_DATA_DIR=str(root)))
        for module, attr, value in [(config, "DATA_DIR", root), (config, "DB_PATH", root / "chat.db"),
                                    (database, "DB_PATH", root / "chat.db"), (cacl, "ROOT", root / "cacl"),
                                    (cacl, "_quiet", 0), (cacl, "_deadline", 2), (cacl, "_serial", asyncio.Lock())]:
            self.enterContext(patch.object(module, attr, value))
        assert all(p.resolve().is_relative_to(root) for p in (config.DATA_DIR, config.DB_PATH, database.DB_PATH))
        self.model = self.enterContext(patch.object(cacl, "infer", AsyncMock(return_value=({}, {}))))
        await database.init_db()
        await self.sql("""
            INSERT INTO conversations(id,title,created_at,updated_at) VALUES ('p','测试',1,1);
            INSERT INTO chatroom_rooms(id,title,type,created_at,updated_at) VALUES
                ('l','测试','connor_1v1',1,1),('g','测试','group',1,1);
            INSERT INTO messages(id,conv_id,role,content,created_at) VALUES
                ('1','p','user','又加班错过末班车，就坐「月亮班车」吧',1),
                ('2','p','user','晚安，末班车已经开走了',2),
                ('3','p','user','末班车，又加班了',3),
                ('4','p','user','想知道光污染会怎样改变昆虫',4),
                ('5','p','user','路灯新装的白灯，让人想到萤火虫',5);
            INSERT INTO chatroom_messages(id,room_id,sender,content,created_at) VALUES
                ('6','l','user','给云取名「透明棉花糖」',6),('7','g','user','透明棉花糖',7);
            INSERT INTO memories(id,source_conv,content,created_at,source_msg_id) VALUES
                ('a','p','等车',1,NULL),('b','p','看海',1,'private:5'),('c','other','秘密',1,NULL);
            INSERT INTO memories(id,type,content,created_at) VALUES ('t','lan_thought','萤火虫的航线',1);
        """)

    async def sql(self, script):
        async with database.get_db() as db:
            await db.executescript(script)
            await db.commit()

    async def send(self, i, hits="", skip=False, wait=True):
        async with database.get_db() as db:
            text = (await (await db.execute("SELECT content FROM messages WHERE id=?", (str(i),))).fetchone())[0]
        history = [dict(role="system", content="不变"), dict(role="user", content=text, _timeline_sender="user")]
        await cacl.turn(history, {"_conv_id": "p"}, str(i), text, [dict(id=m) for m in hits], skip)
        if cacl._pending:
            await asyncio.gather(*cacl._pending)
        if wait and cacl._jobs:
            await asyncio.gather(*cacl._jobs.values())
        return history

    async def test_shadow_chat_prefix_cooling_and_revoke(self):
        opt = cacl.Options(shadow=True, examples="晚安|写成被子")
        cacl.configure(opt)
        self.assertEqual(len(await self.send(1)), 2)
        baseline = await self.send(2)
        self.assertEqual(len(baseline), 2)
        self.assertIn("影子匹配", str(cacl.report()))
        opt.chat = True
        cacl.configure(opt)
        hist = await self.send(2)
        self.assertEqual(hist[1]["_ctx"], "external")
        self.assertIn("月亮班车", hist[1]["content"])
        self.assertIn("写成被子", hist[1]["content"])
        self.assertEqual(apply_prompt_cache_layout(hist)[0], baseline[0])
        self.assertEqual(len(await self.send(3)), 2)
        await self.sql("UPDATE messages SET content='改了' WHERE id='1'")
        self.assertNotIn("月亮班车", str(cacl.report()))
        self.model.assert_not_called()

    async def test_bridge_repeated_pair_and_source_version(self):
        cacl.configure(cacl.Options(shadow=True, chat=True, callback=False))
        await self.send(1, "abc")
        self.assertNotIn("mc", cacl.load_book(self.key)["events"][0]["refs"])
        self.assertEqual(len(await self.send(2, "a")), 2)
        await self.send(3, "ab")
        self.assertIn("看海", str(await self.send(4, "a")))
        await self.sql("DELETE FROM messages WHERE id='5'")
        self.assertNotIn("看海", str(cacl.report()))
        await self.sql("UPDATE memories SET archive_state='archived' WHERE id='a'")
        self.assertFalse(cacl.snapshot(self.key)[0]["events"])

    async def test_scope_whisper_and_group(self):
        cacl.configure(cacl.Options(shadow=True, chat=True))
        await self.send(1, skip=True)
        self.assertFalse(cacl.book_path(self.key).exists())
        for actor, scope, mid, text in [("connor", "l", "6", "给云取名「透明棉花糖」"),
                                        ("connor", "g", "7", "透明棉花糖"), ("aion", "g", "7", "透明棉花糖")]:
            hist = []
            await cacl.room(hist, {"_room_log": dict(actor=actor, room_id=scope)},
                            [dict(id=mid, sender="user")], text, {"recalled_memories": [dict(id="a")]}, False)
            await asyncio.gather(*cacl._pending)
            self.assertFalse(hist)
            self.assertNotIn("ma", cacl.load_book(("room", scope, actor))["events"][0]["refs"])
        self.assertFalse(cacl.sources(("room", "l", "aion"), ["u6"])[0])

    async def test_deep_search_revision_share_budget_and_revoke(self):
        cacl.configure(cacl.Options(deep=True, deep_limit=3, context=2000))
        self.model.side_effect = [({"search": "萤火虫"}, {}),
                                  (dict(topic="夜光", idea="主观想法", article="私人稿", share=False), {}),
                                  (dict(topic="夜光", idea="修正", article="公开稿", share=True), {})]
        await self.send(4)
        self.assertIn("萤火虫的航线", self.model.call_args.args[0])
        self.assertNotIn("私人稿", str(cacl.report()))
        cacl._locks.clear()
        await self.send(5)
        self.assertIn("私人稿", self.model.call_args.args[0])
        self.assertIn("公开稿", str(cacl.report()))
        await self.send(1)
        self.assertEqual(self.model.await_count, 3)
        self.assertEqual(cacl.today()["deep"], 3)
        await self.sql("DELETE FROM memories WHERE id='t'")
        self.assertNotIn("公开稿", str(cacl.report()))
        self.assertFalse(cacl.snapshot(self.key)[0]["revisions"])

    async def test_interruption_and_off(self):
        entered = asyncio.Event()
        async def slow(*args):
            entered.set()
            try:
                await asyncio.sleep(3)
            except asyncio.CancelledError:
                pass
            return dict(idea="过期草稿"), {}
        self.model.side_effect = slow
        cacl.configure(cacl.Options(shadow=True, light_limit=2))
        await self.send(1, wait=False)
        await asyncio.wait_for(entered.wait(), 2)
        pending = list(cacl._jobs.values())
        await self.send(2, skip=True)
        await asyncio.gather(*pending)
        self.assertNotIn("过期草稿", str(cacl.report()))
        cacl.configure(cacl.Options())
        self.assertEqual(len(await self.send(3)), 2)
        self.assertEqual(self.model.await_count, 1)

    async def test_untrusted_callback_and_no_duplicate_trigger(self):
        self.model.return_value = (dict(callback="伪造原话", cue="末班车", idea="也许喜欢散步"), {})
        cacl.configure(cacl.Options(shadow=True, light_limit=2))
        await self.send(1)
        await self.send(1)
        self.assertEqual(self.model.await_count, 1)
        self.assertNotIn("伪造原话", str(cacl.report()))
        self.assertIn("也许喜欢散步", str(cacl.report()))

    async def test_revoke_while_searching_stops_followup(self):
        async def revoke(*args):
            await self.sql("DELETE FROM messages WHERE id='4'")
            return {"search": "萤火虫"}, {}
        self.model.side_effect = revoke
        cacl.configure(cacl.Options(deep=True))
        await self.send(4)
        self.assertEqual(self.model.await_count, 1)
        self.assertFalse(cacl.snapshot(self.key)[0]["revisions"])

    async def test_correction_suppresses_link_and_difficult_context_stays_empty(self):
        cacl.configure(cacl.Options(shadow=True, chat=True, examples="末班车|轻松一刻"))
        await self.send(1)
        await self.sql("UPDATE messages SET content='末班车上有人要去急诊' WHERE id='2'")
        self.assertEqual(len(await self.send(2)), 2)
        await self.sql("UPDATE messages SET content='不是原来的话' WHERE id='1'")
        self.assertNotIn("月亮班车", str(await self.send(3)))

    async def test_no_wait_or_late_delivery(self):
        cacl.configure(cacl.Options(shadow=True, chat=True, examples="晚安|测试灵感"))
        with patch.object(cacl, "_deadline", 0):
            hist = await self.send(2)
        self.assertEqual(len(hist), 2)
        self.assertFalse(cacl.load_book(self.key)["last"]["sent"])
        self.assertFalse(cacl.load_book(self.key)["used"])

    def test_loopback_and_validation(self):
        app = FastAPI()
        app.include_router(router)
        url = "http://localhost:8080"
        with TestClient(app, base_url=url, client=("127.0.0.1", 1)) as client:
            self.assertFalse(client.get("/api/cacl").json()["options"]["shadow"])
            self.assertEqual(client.put("/api/cacl", json={"chat": True}).status_code, 403)
            client.headers["origin"] = url
            self.assertEqual(client.put("/api/cacl", json={"deep_limit": 100}).status_code, 422)
            self.assertEqual(client.put("/api/cacl", json={"chat": True}).status_code, 200)
            self.assertTrue(client.get("/api/cacl").json()["options"]["chat"])
        self.assertEqual(TestClient(app, base_url=url).get("/api/cacl").status_code, 403)


class Matching(unittest.TestCase):
    def test_shared_word_is_not_a_shared_scene(self):
        rows = {"u1": ("v", "又加班错过末班车，就坐「月亮班车」吧")}
        event = dict(shadow=True, user="u1", callback="月亮班车", cue="月亮班车", refs={"u1": "v"})
        opt = cacl.Options(examples="晚安 困了|夜色像被子")
        for query, expected in [
            ("又错过末班车", ["callback"]), ("末班车发生车祸了", []),
            ("月亮好圆啊", []), ("今天想早点睡，晚安", ["style"]),
            ("这份晚安文案写得如何", []), ("帮我看看读书清单", []),
        ]:
            with self.subTest(query=query):
                matches = cacl.select(dict(events=[event], used={}), rows, "u9", query, set(), opt, 100000)
                self.assertEqual([c["kind"] for c in matches], expected)
