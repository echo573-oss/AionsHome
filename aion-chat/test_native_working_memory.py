"""只使用隔离数据库和模拟 Vertex 流，不向供应商发送请求。"""
import asyncio
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ai_providers
import capabilities
import config
import database
import native_working_memory as wm
import system_logs
from context_blocks import CTX_MEMORY, CTX_PERSONA, CTX_RUNTIME, apply_prompt_cache_layout, context_message
from memory import format_recalled_memories_for_prompt
from test_vertex_express import _FakeAsyncClient, _FakeStreamResponse


MODEL = "Vertex · 4 Argon"
CARD = {"id": "same", "content": "铜铃", "created_at": 1700000000}


def prompt(*cards, persona="策展人"):
    items = [context_message(CTX_PERSONA, persona), context_message(CTX_RUNTIME, "现在是周二"),
             {"role": "user", "_timeline_sender": "user", "content": "当前用户消息 - 甲：风声"}]
    if cards:
        lines = [format_recalled_memories_for_prompt([m]) for m in cards]
        block = context_message(CTX_MEMORY, "[相关记忆]\n" + "\n".join(lines))
        block["_recalled_memory_entries"] = lines
        items.append(block)
    return items


def meta(i, actor="", room="r"):
    if actor:
        return {"_turn_id": str(i), "_room_log": {"actor": actor, "msg_id": str(i), "room_id": room}}
    return {"_turn_id": str(i), "_msg_id": str(i), "_conv_id": "p"}


def history(i, sender="assistant"):
    return [{"sender": sender, "id": str(i), "content": "答复"}]


class NativeWorkingMemoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"AIONSHOME_DATA_DIR": str(root)}))
        self.enterContext(patch.object(config, "DATA_DIR", root))
        self.enterContext(patch.object(config, "DB_PATH", root / "chat.db"))
        self.enterContext(patch.object(database, "DB_PATH", config.DB_PATH))
        assert all(Path(p).resolve().is_relative_to(root)
                   for p in (config.DATA_DIR, config.DB_PATH, database.DB_PATH))
        self.enterContext(patch.dict(config.SETTINGS, {capabilities.CAPABILITY_SETTINGS_KEY: {}}))
        self.enterContext(patch.dict(config.MODELS, {MODEL: {"model": "gemini-4-argon",
                                                            "provider": "vertex", "working_memory": True}}))
        self.enterContext(patch.object(capabilities, "save_settings"))
        self.addCleanup(wm.clear)
        await database.init_db()
        await self.sql("INSERT INTO conversations(id,title,created_at,updated_at) VALUES ('p','测试',1,1)")
        await self.sql("INSERT INTO chatroom_rooms(id,title,created_at,updated_at) VALUES ('r','测试',1,1)")
        await self.sql("INSERT INTO memories(id,content,created_at) VALUES ('same','铜铃',1700000000)")
        await self.sql("INSERT INTO chatroom_memories(id,room_id,scope,content,created_at) "
                       "VALUES ('same','r','connor','雨棚',1700000000)")

    async def sql(self, statement):
        async with database.get_db() as db:
            await db.execute(statement)
            await db.commit()

    async def send(self, m, cards=(), previous=1, *, accept=True, persona="策展人", surfaced=()):
        room = m.get("_room_log")
        if room:
            wm.begin_room(m, MODEL, {"timeline_messages": history(previous, room["actor"]),
                                    "recalled_memories": cards, "surfaced_memories": surfaced}, False)
        else:
            wm.begin(m, MODEL, history(previous), cards, surfaced)
        msgs, env = await wm.prepare(apply_prompt_cache_layout(prompt(*cards, persona=persona)), m)
        if accept:
            wm.completed(m)
            wm.commit(m, "答复")
        return env["working_memory"]

    async def test_real_gemini_payload_log_and_scope(self):
        client = _FakeAsyncClient(_FakeStreamResponse([
            'data: {"candidates":[{"content":{"parts":[{"text":"答复"}]},"finishReason":"STOP"}],"usageMetadata":{"promptTokenCount":123}}'
        ]))
        self.enterContext(patch("ai_providers._vertex_endpoint", return_value=(
            "https://aiplatform.googleapis.com/v1/publishers/google/models/gemini-4-argon:streamGenerateContent", {})))
        self.enterContext(patch("ai_providers.httpx.AsyncClient", return_value=client))
        self.enterContext(patch("ai_providers.with_current_device_context", side_effect=lambda m: m))
        publish = self.enterContext(patch("system_logs._publish"))
        self.enterContext(patch("system_logs.save_log"))
        with patch("ai_providers.record_runtime_info", wraps=ai_providers.record_runtime_info) as info:
            for i, cards in enumerate([(CARD,), ()], 1):
                m = meta(i)
                wm.begin(m, MODEL, history(i-1), cards, [])
                chunks = [x async for x in ai_providers.stream_ai(prompt(*cards), MODEL, m)]
                self.assertIn("答复", chunks)
                wm.commit(m, "答复")
                self.assertEqual(m["prompt_tokens"], 123)
        payload = client.calls[-1][1]["json"]
        texts = [part["text"] for msg in payload["contents"] for part in msg["parts"]]
        self.assertIn("风声", texts[0])
        self.assertIn("铜铃", texts[1])
        self.assertIn("现在是周二", texts[2])
        self.assertNotIn("铜铃", str(payload["systemInstruction"]))
        log = info.call_args.kwargs["environment"]["working_memory"]
        self.assertEqual((log["count"], log["chars"]), (1, len(texts[1])))
        saved = publish.call_args.args[0]
        self.assertEqual(saved["runtime_info"]["environment"]["working_memory"], log)
        self.assertEqual(saved["prompt_source"], "dispatch")
        self.assertIn("铜铃", saved["prompt_messages"][2]["content"])
        self.assertNotIn("铜铃", repr(wm._windows))
        self.assertNotIn("铜铃", repr(m))
        self.assertIn("铜铃", str(await self.send(meta(3), previous=2)))

    async def test_correct_delete_archive_and_current_priority(self):
        await self.send(meta(1), [CARD])
        await self.sql("UPDATE memories SET content='修订后的木铃'")
        corrected = await self.send(meta(2))
        self.assertIn("木铃", str(corrected))
        self.assertNotIn("铜铃", str(corrected))
        current = dict(CARD, content="修订后的木铃")
        self.assertEqual((await self.send(meta(3), [current], 2))["count"], 0)
        await self.sql("UPDATE memories SET archive_state='cold'")
        self.assertEqual((await self.send(meta(4), previous=3))["removed"], {"unavailable": 1})
        await self.sql("UPDATE memories SET archive_state='active'")
        self.assertEqual((await self.send(meta(5), previous=4))["count"], 0)
        await self.send(meta(6), [current], 5)
        await self.sql("DELETE FROM memories")
        self.assertEqual((await self.send(meta(7), previous=6))["count"], 0)

    async def test_room_and_persona_isolation_and_revocation(self):
        rain = dict(CARD, content="雨棚")
        await self.send(meta(1, "connor"), [rain])
        self.assertEqual((await self.send(meta(2, "aion")))["count"], 0)
        self.assertEqual((await self.send(meta(3, "connor", "other")))["count"], 0)
        self.assertIn("雨棚", str(await self.send(meta(4, "connor"))))
        await self.sql("UPDATE chatroom_rooms SET include_cross_messages=0")
        self.assertEqual((await self.send(meta(5, "connor"), previous=4))["count"], 0)
        await self.send(meta(6, "connor"), [rain], 5)
        await self.sql("UPDATE chatroom_memories SET scope='group'")
        self.assertEqual((await self.send(meta(7, "connor"), previous=6))["count"], 0)

    async def test_not_sent_failed_disabled_and_history_mismatch(self):
        m = meta(1)
        wm.begin(m, MODEL, history(0), [CARD], [])
        await wm.prepare(apply_prompt_cache_layout(prompt()), m)
        wm.completed(m)
        wm.commit(m, "答复")
        self.assertEqual((await self.send(meta(2)))["count"], 0)
        await self.send(meta(3), [CARD], 2, accept=False)
        self.assertEqual((await self.send(meta(4), previous=2))["count"], 0)
        await self.send(meta(5), [CARD], 4)
        self.assertEqual((await self.send(meta(6), previous=4))["count"], 0)
        await self.send(meta(7), [CARD], 6)
        self.assertEqual((await self.send(meta(8), previous=7, persona="另一人"))["count"], 0)
        await self.send(meta(9), [CARD], 8)
        capabilities.set_capability_enabled("native_working_memory", False)
        self.assertFalse(wm._windows)
        capabilities.set_capability_enabled("native_working_memory", True)
        self.assertEqual((await self.send(meta(10), previous=9))["count"], 0)

    async def test_late_query_cannot_advance_newer_branch_or_tool(self):
        await self.send(meta(1), [CARD])
        old, new = meta(2), meta(3)
        wm.begin(old, MODEL, history(1), [], [])
        ready, release = asyncio.Event(), asyncio.Event()
        query = wm._snapshot

        async def delayed(*args):
            ready.set()
            await release.wait()
            return await query(*args)

        msgs = apply_prompt_cache_layout(prompt())
        with patch.object(wm, "_snapshot", delayed):
            task = asyncio.create_task(wm.prepare(msgs, old))
            await asyncio.wait_for(ready.wait(), 2)
            wm.begin(new, MODEL, history(1), [], [])
            release.set()
            self.assertEqual(await task, (msgs, {}))
        wm.completed(old)
        wm.commit(old, "迟到")
        self.assertEqual((await wm.prepare(msgs, new))[1]["working_memory"]["count"], 1)
        self.assertEqual(await wm.prepare(msgs, new), (msgs, {}))
        wm.completed(new)
        wm.commit(new, "答复")
        self.assertEqual((await self.send(meta(4), previous=3))["count"], 1)

    async def test_limits_and_no_background_duplication(self):
        await self.send(meta(1), [CARD])
        self.assertEqual((await self.send(meta(2), surfaced=[CARD]))["count"], 0)
        await self.send(meta(3), [CARD], 2)
        with patch.object(wm, "MAX_CHARS", 3):
            self.assertEqual((await self.send(meta(4), previous=3))["removed"], {"budget": 1})
        self.assertEqual((wm.MAX_ITEMS, wm.MAX_CHARS), (16, 3200))
        wm.begin(meta(5), "other", history(4), [CARD], [])
        self.assertFalse(wm._windows)
        self.assertNotIn("raw-secret-key", str(system_logs.sanitize_log_value(
            {"working_memory": {"entries": ["https://example.org/?api_key=raw-secret-key"]}})))

    async def test_recent_sixteen_then_correction_during_dispatch(self):
        cards = [dict(CARD, id=str(i), content=chr(0x4e00+i)*6) for i in range(17)]
        async with database.get_db() as db:
            await db.executemany("INSERT INTO memories(id,content,created_at) VALUES(:id,:content,:created_at)", cards)
            await db.commit()
        await self.send(meta(1), cards)
        m = meta(2)
        log = await self.send(m, accept=False)
        self.assertEqual(log["count"], 16)
        self.assertNotIn(cards[0]["content"], str(log))
        self.assertIn(cards[-1]["content"], str(log))
        self.assertTrue(await wm.still_current(m, log["entries"]))
        await self.sql("UPDATE memories SET content='修正' WHERE id='16'")
        self.assertFalse(await wm.still_current(m, log["entries"]))

    async def test_switch_api_and_layout_off(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from routes.capabilities import router
        app = FastAPI()
        app.include_router(router)
        await self.send(meta(1), [CARD])
        with patch("routes.capabilities.manager.broadcast"), TestClient(app) as client:
            items = [item for group in client.get("/api/capabilities").json()["groups"]
                     for item in group["items"] if item["key"] == "native_working_memory"]
            self.assertTrue(items[0]["enabled"])
            for enabled in (False, True):
                reply = client.put("/api/capabilities/native_working_memory", json={"enabled": enabled})
                self.assertEqual(reply.json()["capability"]["enabled"], enabled)
                self.assertFalse(wm._windows)
        capabilities.set_capability_enabled("prompt_cache_layout", False)
        wm.begin(meta(2), MODEL, history(1), [CARD], [])
        self.assertFalse(wm._windows)
