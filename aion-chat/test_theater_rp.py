"""小剧场 · RP 核心增强测试（头像提取/上传、编辑与续写、中止、分叉、独立思考强度、玩家马甲）。"""

import atexit
import asyncio
import base64
import io
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

_BOOTSTRAP_DATA_DIR = tempfile.mkdtemp(prefix="aionshome_theater_rp_test_")
os.environ.setdefault("AIONSHOME_DATA_DIR", _BOOTSTRAP_DATA_DIR)
atexit.register(lambda: shutil.rmtree(_BOOTSTRAP_DATA_DIR, ignore_errors=True))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image, PngImagePlugin  # noqa: E402

import config  # noqa: E402
import database  # noqa: E402
import theater_presets as tp  # noqa: E402
import theater_rp  # noqa: E402
from routes import theater as route  # noqa: E402


SCHEMA_WITH_PRESET = """
CREATE TABLE theater_conversations (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, persona_id TEXT,
    model TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
    lorebook_ids TEXT DEFAULT '[]', preset_id TEXT DEFAULT ''
);
CREATE TABLE theater_messages (
    id TEXT PRIMARY KEY, conv_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL,
    created_at REAL NOT NULL, attachments TEXT DEFAULT '[]', reasoning_content TEXT DEFAULT '',
    variants TEXT DEFAULT '', variant_index INTEGER DEFAULT 0, lore_hits TEXT DEFAULT ''
);
"""


def _make_card_png(payload: dict, size=(320, 480), color=(90, 120, 210, 255)) -> bytes:
    img = Image.new("RGBA", size, color)
    meta = PngImagePlugin.PngInfo()
    encoded = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
    meta.add_text("chara", encoded)
    buf = io.BytesIO()
    img.save(buf, format="PNG", pnginfo=meta)
    return buf.getvalue()


class TheaterRPTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)

        conn = sqlite3.connect(self.root / "chat.db")
        conn.executescript(SCHEMA_WITH_PRESET)
        conn.commit()
        conn.close()

        self.saved = (
            config.DATA_DIR,
            config.DB_PATH,
            database.DB_PATH,
            route.PERSONAS_PATH,
            tp.PRESETS_PATH,
            route.THEATER_TTS_CACHE_DIR,
        )
        self.saved_effort = config.SETTINGS.get("siwc_reasoning_effort")
        config.DATA_DIR = self.root
        config.DB_PATH = self.root / "chat.db"
        database.DB_PATH = self.root / "chat.db"
        route.PERSONAS_PATH = self.root / "theater_personas.json"
        tp.PRESETS_PATH = self.root / "theater_presets.json"
        route.THEATER_TTS_CACHE_DIR = self.root / "tts"

        self.assertTrue(str(config.DATA_DIR).startswith(str(self.root)))
        self.assertTrue(str(config.DB_PATH).startswith(str(self.root)))
        self.assertTrue(str(database.DB_PATH).startswith(str(self.root)))
        self.assertTrue(str(route.PERSONAS_PATH).startswith(str(self.root)))

        self.broadcast = AsyncMock()
        self.app = FastAPI()
        self.app.include_router(route.router)
        self.client = TestClient(self.app)

    def tearDown(self):
        route._active_generations.clear()
        if self.saved_effort is None:
            config.SETTINGS.pop("siwc_reasoning_effort", None)
        else:
            config.SETTINGS["siwc_reasoning_effort"] = self.saved_effort
        (
            config.DATA_DIR,
            config.DB_PATH,
            database.DB_PATH,
            route.PERSONAS_PATH,
            tp.PRESETS_PATH,
            route.THEATER_TTS_CACHE_DIR,
        ) = self.saved
        self.td.cleanup()

    async def _drain_sse(self, response) -> list[dict]:
        events = []
        buf = ""
        async for chunk in response.body_iterator:
            text = chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk
            buf += text
            while "\n\n" in buf:
                frame, buf = buf.split("\n\n", 1)
                for line in frame.splitlines():
                    if line.startswith("data: "):
                        events.append(json.loads(line[6:]))
        return events

    def test_avatar_card_import_manual_upload_and_path_traversal(self):
        card_bytes = _make_card_png({
            "spec": "chara_card_v2",
            "data": {
                "name": "Raymond",
                "description": "冷静克制的审讯官。",
                "first_mes": "坐吧。",
            },
        }, size=(1400, 1400))

        import_res = self.client.post(
            "/api/theater/personas/import-card",
            files={"file": ("raymond.png", card_bytes, "image/png")},
        )
        self.assertEqual(import_res.status_code, 200, import_res.text)
        persona = import_res.json()["persona"]
        pid = persona["id"]
        avatar_url = persona.get("avatar", "")
        self.assertTrue(avatar_url.startswith(theater_rp.AVATAR_URL_PREFIX), persona)

        avatar_fname = avatar_url[len(theater_rp.AVATAR_URL_PREFIX):]
        saved_file = self.root / "theater_avatars" / avatar_fname
        self.assertTrue(saved_file.is_file())
        with Image.open(saved_file) as avatar_img:
            self.assertLessEqual(max(avatar_img.size), theater_rp.MAX_AVATAR_DIM)
            self.assertNotIn("chara", avatar_img.info)

        get_avatar = self.client.get(avatar_url)
        self.assertEqual(get_avatar.status_code, 200)
        self.assertGreater(len(get_avatar.content), 20)

        # 路径穿越防护
        self.assertIsNone(theater_rp.resolve_avatar_path("../chat.db"))
        self.assertIsNone(theater_rp.resolve_avatar_path("sub/a.webp"))
        bad_res = self.client.get("/api/theater/personas/avatar/..%2Fchat.db")
        self.assertEqual(bad_res.status_code, 404)

        # 手动上传替换旧头像
        manual_img = Image.new("RGB", (64, 64), (240, 100, 40))
        manual_buf = io.BytesIO()
        manual_img.save(manual_buf, format="PNG")
        up_res = self.client.post(
            f"/api/theater/personas/{pid}/avatar",
            files={"file": ("avatar.png", manual_buf.getvalue(), "image/png")},
        )
        self.assertEqual(up_res.status_code, 200, up_res.text)
        new_avatar_url = up_res.json()["avatar"]
        self.assertNotEqual(new_avatar_url, avatar_url)
        self.assertFalse(saved_file.exists())

        new_file = self.root / "theater_avatars" / new_avatar_url[len(theater_rp.AVATAR_URL_PREFIX):]
        self.assertTrue(new_file.is_file())

        # 删除头像 & 再传后随角色整删清理
        del_av = self.client.delete(f"/api/theater/personas/{pid}/avatar")
        self.assertEqual(del_av.status_code, 200)
        self.assertEqual(del_av.json()["persona"]["avatar"], "")
        self.assertFalse(new_file.exists())

        up_res2 = self.client.post(
            f"/api/theater/personas/{pid}/avatar",
            files={"file": ("avatar2.png", manual_buf.getvalue(), "image/png")},
        )
        self.assertEqual(up_res2.status_code, 200)
        file2 = self.root / "theater_avatars" / up_res2.json()["avatar"][len(theater_rp.AVATAR_URL_PREFIX):]
        self.assertTrue(file2.is_file())

        del_persona = self.client.delete(f"/api/theater/personas/{pid}")
        self.assertEqual(del_persona.status_code, 200)
        self.assertFalse(file2.exists())

    def test_ai_message_edit_updates_content_and_variant(self):
        conv = self.client.post("/api/theater/conversations", json={"title": "编辑测试", "model": "m1"}).json()
        cid = conv["id"]

        variants = [
            {"content": "第一版旧文本", "reasoning_content": "", "created_at": 1.0, "model": "m1", "lore_hits": []},
            {"content": "第二版旧文本", "reasoning_content": "", "created_at": 2.0, "model": "m1", "lore_hits": []},
        ]
        conn = sqlite3.connect(self.root / "chat.db")
        conn.execute(
            "INSERT INTO theater_messages (id, conv_id, role, content, created_at, variants, variant_index) "
            "VALUES (?,?,?,?,?,?,?)",
            ("ai_1", cid, "assistant", "第二版旧文本", 10.0, json.dumps(variants, ensure_ascii=False), 1),
        )
        conn.commit()
        conn.close()

        with patch.object(route.manager, "broadcast", new=self.broadcast):
            res = self.client.put("/api/theater/messages/ai_1", json={"content": "修订后的第二版"})
        self.assertEqual(res.status_code, 200, res.text)

        msgs = self.client.get(f"/api/theater/conversations/{cid}/messages").json()
        self.assertEqual(msgs[0]["content"], "修订后的第二版")

        conn = sqlite3.connect(self.root / "chat.db")
        row = conn.execute("SELECT variants, variant_index FROM theater_messages WHERE id='ai_1'").fetchone()
        conn.close()
        saved_variants = json.loads(row[0])
        self.assertEqual(saved_variants[0]["content"], "第一版旧文本")
        self.assertEqual(saved_variants[1]["content"], "修订后的第二版")

    async def test_continue_and_empty_error(self):
        conv = self.client.post("/api/theater/conversations", json={"title": "续写线", "model": "m1"}).json()
        cid = conv["id"]

        # 空对话续写报错
        empty_res = self.client.post(f"/api/theater/conversations/{cid}/continue", json={})
        self.assertEqual(empty_res.status_code, 400)

        conn = sqlite3.connect(self.root / "chat.db")
        conn.execute(
            "INSERT INTO theater_messages (id, conv_id, role, content, created_at) VALUES (?,?,?,?,?)",
            ("u1", cid, "user", "我推开了档案室的门。", 1.0),
        )
        conn.execute(
            "INSERT INTO theater_messages (id, conv_id, role, content, created_at) VALUES (?,?,?,?,?)",
            ("a1", cid, "assistant", "屋内只剩一盏台灯亮着。", 2.0),
        )
        conn.commit()
        conn.close()

        captured = []

        async def fake_stream_ai(history, model, usage_meta, **kw):
            captured.append(history)
            yield "他慢条斯理地合上卷宗，目光落到你袖口的雨渍上。"

        with patch.object(route, "stream_ai", new=fake_stream_ai), \
             patch.object(route.manager, "broadcast", new=self.broadcast):
            sse_res = await route.continue_message(cid, route.TheaterContinueRequest())
            events = await self._drain_sse(sse_res)

        self.assertTrue(any(e.get("type") == "debug" for e in events))
        self.assertTrue(any("[续写指令]" in str(m.get("content") or "") for m in captured[0]))

        msgs = self.client.get(f"/api/theater/conversations/{cid}/messages").json()
        self.assertEqual(len(msgs), 3)
        self.assertEqual(msgs[2]["role"], "assistant")
        self.assertIn("合上卷宗", msgs[2]["content"])

    async def test_stop_generation_empty_partial_and_regenerate(self):
        conv = self.client.post("/api/theater/conversations", json={"title": "中止测试", "model": "m1"}).json()
        cid = conv["id"]

        # 1) 发送后尚未输出任何内容即停止：不能保存空白 AI 消息
        entered = asyncio.Event()

        async def empty_wait_stream(history, model, usage_meta, cancel_event=None, **kw):
            entered.set()
            if cancel_event is not None:
                await cancel_event.wait()
            if False:
                yield ""

        with patch.object(route, "stream_ai", new=empty_wait_stream), \
             patch.object(route.manager, "broadcast", new=self.broadcast):
            resp = await route.send_message(cid, route.MsgCreate(content="你好"))
            await asyncio.wait_for(entered.wait(), timeout=2.0)
            stop_out = await route.stop_generation(cid)
            self.assertTrue(stop_out["stopped"])
            events = await self._drain_sse(resp)

        stopped_ev = next((e for e in events if e.get("type") == "stopped"), None)
        self.assertIsNotNone(stopped_ev)
        self.assertTrue(stopped_ev["empty"])
        msgs_after_empty = self.client.get(f"/api/theater/conversations/{cid}/messages").json()
        self.assertEqual([m["role"] for m in msgs_after_empty], ["user"])

        # 2) 生成一部分后停止：刷出安全缓冲区并持久化已有正文
        part_entered = asyncio.Event()
        partial_chunk = "A" * 160 + "尾段缓冲文字"

        async def partial_wait_stream(history, model, usage_meta, cancel_event=None, **kw):
            yield partial_chunk
            part_entered.set()
            if cancel_event is not None:
                await cancel_event.wait()

        with patch.object(route, "stream_ai", new=partial_wait_stream), \
             patch.object(route.manager, "broadcast", new=self.broadcast):
            resp2 = await route.send_message(cid, route.MsgCreate(content="继续说"))
            await asyncio.wait_for(part_entered.wait(), timeout=2.0)
            await route.stop_generation(cid)
            events2 = await self._drain_sse(resp2)

        stopped_ev2 = next((e for e in events2 if e.get("type") == "stopped"), None)
        self.assertIsNotNone(stopped_ev2)
        self.assertFalse(stopped_ev2["empty"])

        msgs_after_part = self.client.get(f"/api/theater/conversations/{cid}/messages").json()
        ai_saved = msgs_after_part[-1]
        self.assertEqual(ai_saved["role"], "assistant")
        self.assertEqual(ai_saved["content"], partial_chunk)

        # 3) 重新生成尚未输出即停止：恢复原版且不增加空版本
        regen_entered = asyncio.Event()

        async def regen_empty_stream(history, model, usage_meta, cancel_event=None, **kw):
            regen_entered.set()
            if cancel_event is not None:
                await cancel_event.wait()
            if False:
                yield ""

        with patch.object(route, "stream_ai", new=regen_empty_stream), \
             patch.object(route.manager, "broadcast", new=self.broadcast):
            resp3 = await route.regenerate_message(
                cid, route.TheaterRegenerateRequest(message_id=ai_saved["id"], model="m1")
            )
            await asyncio.wait_for(regen_entered.wait(), timeout=2.0)
            await route.stop_generation(cid)
            events3 = await self._drain_sse(resp3)

        regen_stopped = next((e for e in events3 if e.get("type") == "stopped"), None)
        self.assertIsNotNone(regen_stopped)
        self.assertTrue(regen_stopped["empty"])
        self.assertTrue(regen_stopped["regenerate"])
        reloaded = self.client.get(f"/api/theater/messages/{ai_saved['id']}").json()
        self.assertEqual(reloaded["content"], partial_chunk)
        self.assertEqual(reloaded["variant_count"], 1)

    def test_fork_conversation_prefix_and_bindings(self):
        up_res = self.client.post("/api/theater/user-personas", json={"name": "沈知", "description": "调查员"})
        up_id = up_res.json()["item"]["id"]

        conv = self.client.post(
            "/api/theater/conversations",
            json={
                "title": "主时间线",
                "model": "m1",
                "lorebook_ids": ["lb_a"],
                "preset_id": "preset_1",
                "user_persona_id": up_id,
                "director_note": {"enabled": True, "pov": "third", "note": "悬疑冷调"},
            },
        ).json()
        cid = conv["id"]

        conn = sqlite3.connect(self.root / "chat.db")
        rows = [
            ("u1", cid, "user", "第一轮提问", 1.0),
            ("a1", cid, "assistant", "第一轮回答", 2.0),
            ("u2", cid, "user", "第二轮提问", 3.0),
            ("a2", cid, "assistant", "第二轮回答", 4.0),
        ]
        conn.executemany(
            "INSERT INTO theater_messages (id, conv_id, role, content, created_at) VALUES (?,?,?,?,?)",
            rows,
        )
        conn.commit()
        conn.close()

        bad_fork = self.client.post(f"/api/theater/conversations/{cid}/fork", json={"message_id": "nope"})
        self.assertEqual(bad_fork.status_code, 404)

        with patch.object(route.manager, "broadcast", new=self.broadcast):
            fork_res = self.client.post(f"/api/theater/conversations/{cid}/fork", json={"message_id": "a1"})
        self.assertEqual(fork_res.status_code, 200, fork_res.text)
        body = fork_res.json()
        self.assertEqual(body["copied_messages"], 2)
        forked = body["conversation"]
        self.assertNotEqual(forked["id"], cid)
        self.assertIn("· 分支", forked["title"])
        self.assertEqual(forked["user_persona_id"], up_id)
        self.assertEqual(forked["director_note"]["pov"], "third")
        self.assertEqual(forked["director_note"]["note"], "悬疑冷调")
        self.assertEqual(forked["preset_id"], "preset_1")
        self.assertEqual(forked["lorebook_ids"], ["lb_a"])

        fork_msgs = self.client.get(f"/api/theater/conversations/{forked['id']}/messages").json()
        self.assertEqual([m["content"] for m in fork_msgs], ["第一轮提问", "第一轮回答"])
        self.assertNotEqual(fork_msgs[0]["id"], "u1")

        # 原对话完整保留 4 条
        src_msgs = self.client.get(f"/api/theater/conversations/{cid}/messages").json()
        self.assertEqual(len(src_msgs), 4)

    async def test_independent_reasoning_effort_and_global_isolation(self):
        config.SETTINGS["siwc_reasoning_effort"] = "low"

        init_get = self.client.get("/api/theater/rp-settings")
        self.assertEqual(init_get.status_code, 200)
        self.assertEqual(init_get.json()["reasoning_effort"], "")

        bad_put = self.client.put("/api/theater/rp-settings", json={"reasoning_effort": "ultra"})
        self.assertEqual(bad_put.status_code, 400)

        put_high = self.client.put("/api/theater/rp-settings", json={"reasoning_effort": "high"})
        self.assertEqual(put_high.status_code, 200)
        self.assertEqual(put_high.json()["reasoning_effort"], "high")
        # 全局设置保持不变
        self.assertEqual(config.SETTINGS["siwc_reasoning_effort"], "low")

        conv = self.client.post("/api/theater/conversations", json={"title": "推理设置", "model": "m1"}).json()
        cid = conv["id"]

        seen_efforts = []

        async def fake_stream_ai(history, model, usage_meta, **kw):
            seen_efforts.append(usage_meta.get("reasoning_effort"))
            yield "收到"

        with patch.object(route, "stream_ai", new=fake_stream_ai), \
             patch.object(route.manager, "broadcast", new=self.broadcast):
            await self._drain_sse(await route.send_message(cid, route.MsgCreate(content="问题一")))
            await self._drain_sse(await route.continue_message(cid, route.TheaterContinueRequest()))
            msgs = self.client.get(f"/api/theater/conversations/{cid}/messages").json()
            ai_id = next(m["id"] for m in msgs if m["role"] == "assistant")
            await self._drain_sse(
                await route.regenerate_message(cid, route.TheaterRegenerateRequest(message_id=ai_id, model="m1"))
            )

            self.client.put("/api/theater/rp-settings", json={"reasoning_effort": ""})
            await self._drain_sse(await route.send_message(cid, route.MsgCreate(content="问题二")))

        self.assertEqual(seen_efforts, ["high", "high", "high", None])
        self.assertEqual(config.SETTINGS["siwc_reasoning_effort"], "low")

    async def test_user_personas_crud_prompt_and_cleanup(self):
        # 角色卡里用 {{user}}
        persona_res = self.client.post(
            "/api/theater/personas",
            json={"name": "顾沉", "persona": "你是顾沉，正对着{{user}}审阅档案。"},
        )
        pid = persona_res.json()["id"]

        up_res = self.client.post(
            "/api/theater/user-personas",
            json={"name": "沈知", "description": "深夜来访的黑衣调查员，左眉尾有一道旧疤。"},
        )
        self.assertEqual(up_res.status_code, 200)
        uid = up_res.json()["item"]["id"]

        upd = self.client.put(f"/api/theater/user-personas/{uid}", json={"name": "林澈"})
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.json()["item"]["name"], "林澈")

        conv = self.client.post(
            "/api/theater/conversations",
            json={"title": "马甲测试", "persona_id": pid, "model": "m1", "with_greeting": False},
        ).json()
        cid = conv["id"]

        with patch.object(route.manager, "broadcast", new=self.broadcast):
            bind_res = self.client.put(
                f"/api/theater/conversations/{cid}/user-persona",
                json={"user_persona_id": uid},
            )
        self.assertEqual(bind_res.status_code, 200)
        self.assertEqual(bind_res.json()["user_persona_id"], uid)

        captured_histories = []

        async def fake_stream_ai(history, model, usage_meta, **kw):
            captured_histories.append(history)
            yield "他抬眼看向林澈。"

        with patch.object(route, "stream_ai", new=fake_stream_ai), \
             patch.object(route.manager, "broadcast", new=self.broadcast), \
             patch.object(route, "load_worldbook", return_value={"user_name": "默认称呼", "ai_name": "岚"}):
            await self._drain_sse(await route.send_message(cid, route.MsgCreate(content="敲门声响起。")))

        prefix_texts = [
            str(m.get("content") or "")
            for m in captured_histories[0]
            if m.get("_ctx") == "persona"
        ]
        joined = "\n".join(prefix_texts)
        self.assertIn("正对着林澈审阅档案", joined)
        self.assertIn("[玩家身份设定 - 林澈]", joined)
        self.assertIn("黑衣调查员", joined)

        # 删除对话清理绑定，删除马甲彻底清除
        self.client.delete(f"/api/theater/conversations/{cid}")
        self.assertEqual(theater_rp.get_conv_user_persona_id(cid), "")

        del_up = self.client.delete(f"/api/theater/user-personas/{uid}")
        self.assertEqual(del_up.status_code, 200)
        self.assertIsNone(theater_rp.get_user_persona(uid))


if __name__ == "__main__":
    unittest.main()
