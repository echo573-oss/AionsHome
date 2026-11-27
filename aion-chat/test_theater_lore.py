"""小剧场关键词世界书 + 角色卡导入（纯逻辑 + 路由级）。"""
import asyncio
import base64
import io
import json
import random
import sqlite3
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import AsyncMock, patch

import theater_lore as lore


def _book(entries, **kw):
    return lore.normalize_book({"id": "b1", "name": "测试书", "entries": entries, **kw})


def _msgs(*texts):
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": t} for i, t in enumerate(texts)]


def _png(chunks: dict, compressed: bool = False) -> bytes:
    def chunk(t, body):
        return struct.pack(">I", len(body)) + t + body + struct.pack(">I", zlib.crc32(t + body) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    out = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
    for k, v in chunks.items():
        if compressed:
            out += chunk(b"zTXt", k.encode() + b"\x00\x00" + zlib.compress(v.encode("latin-1")))
        else:
            out += chunk(b"tEXt", k.encode() + b"\x00" + v.encode("latin-1"))
    out += chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00")) + chunk(b"IEND", b"")
    return out


def _b64(obj) -> str:
    return base64.b64encode(json.dumps(obj, ensure_ascii=False).encode("utf-8")).decode("ascii")


V2_CARD = {
    "spec": "chara_card_v2",
    "spec_version": "2.0",
    "data": {
        "name": "团子",
        "description": "{{char}}是一只橘猫，叫{{user}}主人。<div style='color:red'>状态栏</div><script>steal()</script>",
        "personality": "懒、贪吃",
        "scenario": "{{user}}的老家",
        "first_mes": "喵～{{user}}回来啦！",
        "alternate_greetings": ["（团子蹭了蹭你的腿）", "<img src=x onerror=alert(1)>今天吃什么？"],
        "mes_example": "<START>\n{{user}}: 饿吗\n{{char}}: 喵！",
        "creator_notes": "测试用卡",
        "system_prompt": "{{original}}\n保持猫的口吻",
        "post_history_instructions": "",
        "extensions": {
            "regex_scripts": [{"scriptName": "美化", "findRegex": "/x/", "replaceString": "<script>bad()</script>"}],
            "TavernHelper_scripts": [{"content": "alert(1)"}],
            "depth_prompt": {"prompt": "{{char}}偶尔会打呼噜", "depth": 4},
        },
        "character_book": {
            "name": "团子的世界",
            "scan_depth": 3,
            "entries": [
                {"keys": ["老家"], "content": "老家在江南小镇，有一棵桂花树。", "enabled": True,
                 "insertion_order": 10, "id": 0, "comment": "老家", "extensions": {"position": 0}},
                {"keys": ["小鱼干"], "secondary_keys": ["藏"], "selective": True, "content": "{{char}}把小鱼干藏在沙发下。",
                 "enabled": True, "insertion_order": 20, "id": 1, "comment": "零食"},
                {"keys": ["停用"], "content": "不该出现", "enabled": False, "insertion_order": 1, "id": 2},
            ],
        },
    },
}

V3_CARD = {
    "spec": "chara_card_v3",
    "spec_version": "3.0",
    "data": {
        "name": "白鸦",
        "description": "沉默的信使。",
        "first_mes": "信，送到了。",
        "alternate_greetings": [],
        "extensions": {},
        "assets": [{"type": "icon", "uri": "ccdefault:"}],
    },
}

ST_WORLD = {
    "entries": {
        "0": {"uid": 0, "key": ["团子", "胖猫"], "keysecondary": [], "comment": "团子", "content": "团子是橘猫。",
              "constant": False, "selective": True, "selectiveLogic": 0, "order": 100, "position": 0,
              "disable": False, "probability": 100, "useProbability": True, "depth": 4, "scanDepth": None,
              "caseSensitive": None, "matchWholeWords": None, "group": "", "automationId": ""},
        "1": {"uid": 1, "key": ["雨"], "keysecondary": ["伞", "雨衣"], "comment": "雨天（排除带伞）",
              "content": "下雨时团子躲在窗台。", "constant": False, "selective": True, "selectiveLogic": 2,
              "order": 50, "position": 1, "disable": False, "probability": 100, "useProbability": False},
        "2": {"uid": 2, "key": [], "comment": "世界观", "content": "这是一个人和猫能说话的世界。",
              "constant": True, "order": 1, "position": 0, "disable": False},
        "3": {"uid": 3, "key": ["/月亮|月光/"], "comment": "月夜", "content": "月夜里团子会唱歌。",
              "constant": False, "order": 5, "disable": False},
    }
}


class LoreMatchingTests(unittest.TestCase):
    def test_primary_secondary_exclude_constant_regex(self):
        book, _ = lore.import_worldbook(ST_WORLD, "w")
        entries, hits = lore.activate([book], _msgs("今天带胖猫出门"))
        self.assertEqual([h["title"] for h in hits], ["世界观", "团子"])
        self.assertEqual(hits[1]["keys"], ["胖猫"])
        self.assertTrue(hits[0]["constant"])
        # 排除词：提到雨但带了伞 → 不触发
        _e, hits = lore.activate([book], _msgs("外面下雨了，我带了伞"))
        self.assertNotIn("雨天（排除带伞）", [h["title"] for h in hits])
        _e, hits = lore.activate([book], _msgs("外面下雨了"))
        self.assertIn("雨天（排除带伞）", [h["title"] for h in hits])
        # 正则
        _e, hits = lore.activate([book], _msgs("窗外的月光"))
        self.assertIn("月夜", [h["title"] for h in hits])

    def test_and_any_and_all_case_and_disable(self):
        book = _book([
            {"uid": 0, "key": ["Lumi"], "keysecondary": ["猫", "狗"], "selectiveLogic": 0, "content": "A"},
            {"uid": 1, "key": ["Lumi"], "keysecondary": ["猫", "狗"], "selectiveLogic": 3, "content": "B"},
            {"uid": 2, "key": ["lumi"], "content": "C", "disable": True},
        ])
        _e, hits = lore.activate([book], _msgs("LUMI 养了猫"))
        self.assertEqual([h["uid"] for h in hits], [0])
        _e, hits = lore.activate([book], _msgs("lumi 养了猫和狗"))
        self.assertEqual(sorted(h["uid"] for h in hits), [0, 1])

    def test_scan_depth_and_entry_override(self):
        book = _book([
            {"uid": 0, "key": ["桂花"], "content": "桂花树"},
            {"uid": 1, "key": ["桂花"], "content": "远处的桂花", "scanDepth": 10},
        ], scan_depth=2)
        history = _msgs("说起桂花", "嗯", "好", "今天天气不错")
        _e, hits = lore.activate([book], history)
        self.assertEqual([h["uid"] for h in hits], [1])

    def test_budget_keeps_constant_then_high_order_and_inserts_by_order(self):
        book = _book([
            {"uid": 0, "key": ["x"], "content": "a" * 60, "order": 1},
            {"uid": 1, "key": ["x"], "content": "b" * 60, "order": 50},
            {"uid": 2, "constant": True, "content": "c" * 60, "order": 100},
        ], budget_chars=130)
        entries, hits = lore.activate([book], _msgs("x"))
        self.assertEqual([e["uid"] for e in entries], [1, 2])  # 0 被预算挤掉；按 order 升序插入

    def test_probability_and_recursion(self):
        book = _book([
            {"uid": 0, "key": ["猫"], "content": "提到老家", "probability": 0, "useProbability": True},
        ])
        self.assertEqual(lore.activate([book], _msgs("猫"))[1], [])
        rec = _book([
            {"uid": 0, "key": ["猫"], "content": "猫想起了老家"},
            {"uid": 1, "key": ["老家"], "content": "老家在江南"},
        ], recursive=True)
        self.assertEqual(sorted(h["uid"] for h in lore.activate([rec], _msgs("猫"))[1]), [0, 1])
        rec["recursive"] = False
        self.assertEqual([h["uid"] for h in lore.activate([rec], _msgs("猫"))[1]], [0])

    def test_macros_and_block(self):
        entries, _ = lore.activate([_book([{"uid": 0, "key": ["a"], "comment": "设定", "content": "{{char}}爱{{user}}"}])], _msgs("a"))
        block = lore.format_lore_block(entries, "团子", "Stacy")
        self.assertIn("[世界书 · 本轮触发的设定]", block)
        self.assertIn("【设定】\n团子爱Stacy", block)
        self.assertEqual(lore.apply_macros("{{original}}<BOT> 和 <USER>", "甲", "乙"), "甲 和 乙")

    def test_keys_split_chinese_separators(self):
        self.assertEqual(lore.split_keys("团子、胖猫，橘猫\n/月亮|月光/"), ["团子", "胖猫", "橘猫", "/月亮|月光/"])


class LoreImportExportTests(unittest.TestCase):
    def test_st_round_trip(self):
        book, notes = lore.import_worldbook(ST_WORLD, "w")
        exported = lore.export_worldbook(book)
        self.assertEqual(set(exported["entries"]), {"0", "1", "2", "3"})
        e1 = exported["entries"]["1"]
        self.assertEqual((e1["key"], e1["keysecondary"], e1["selectiveLogic"], e1["position"]), (["雨"], ["伞", "雨衣"], 2, 1))
        self.assertTrue(exported["entries"]["2"]["constant"])
        again, _ = lore.import_worldbook(json.loads(json.dumps(exported)), "w")
        self.assertEqual([(e["uid"], e["key"], e["content"]) for e in again["entries"]],
                         [(e["uid"], e["key"], e["content"]) for e in book["entries"]])

    def test_card_character_book_format(self):
        book, _ = lore.import_worldbook(V2_CARD["data"]["character_book"])
        self.assertEqual(book["name"], "团子的世界")
        self.assertEqual(book["scan_depth"], 3)
        by_uid = {e["uid"]: e for e in book["entries"]}
        self.assertEqual(by_uid[1]["keysecondary"], ["藏"])
        self.assertTrue(by_uid[2]["disable"])
        self.assertEqual(by_uid[0]["order"], 10)

    def test_rejects_non_worldbook(self):
        with self.assertRaises(ValueError):
            lore.import_worldbook({"name": "x"})


class CardParsingTests(unittest.TestCase):
    def test_v2_png(self):
        card = lore.parse_card(lore.read_card_bytes(_png({"chara": _b64(V2_CARD)})))
        self.assertEqual(card["name"], "团子")
        self.assertNotIn("<script", card["description"])
        self.assertNotIn("<div", card["description"])
        self.assertNotIn("steal()", card["description"])
        self.assertIn("<START>", card["mes_example"])
        self.assertEqual(card["alternate_greetings"], ["（团子蹭了蹭你的腿）", "今天吃什么？"])
        self.assertIn("正则脚本 regex_scripts", card["dropped"])
        self.assertIn("酒馆助手脚本", card["dropped"])
        self.assertGreaterEqual(card["sanitized"], 3)
        self.assertIsNotNone(card["character_book"])
        text = lore.compose_persona_text(card)
        self.assertIn("【性格】\n懒、贪吃", text)
        self.assertIn("【角色备注】\n{{char}}偶尔会打呼噜", text)
        self.assertNotIn("replaceString", json.dumps(card, ensure_ascii=False))

    def test_v3_png_prefers_ccv3_and_ztxt(self):
        data = _png({"chara": _b64(V2_CARD), "ccv3": _b64(V3_CARD)}, compressed=True)
        card = lore.parse_card(lore.read_card_bytes(data))
        self.assertEqual((card["spec"], card["name"], card["first_mes"]), ("chara_card_v3", "白鸦", "信，送到了。"))
        self.assertIn("资源列表 assets（不下载外部资源）", card["dropped"])

    def test_json_and_v1_and_errors(self):
        card = lore.parse_card(lore.read_card_bytes(json.dumps({"name": "旧卡", "description": "v1", "first_mes": "hi"}).encode()))
        self.assertEqual((card["spec"], card["name"]), ("chara_card_v1", "旧卡"))
        with self.assertRaises(ValueError):
            lore.read_card_bytes(_png({"other": "x"}))
        with self.assertRaises(ValueError):
            lore.read_card_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * (lore.MAX_CARD_PNG_BYTES + 1))
        with self.assertRaises(ValueError):
            lore.read_card_bytes(b"not a card")


SCHEMA = """
CREATE TABLE theater_conversations (id TEXT PRIMARY KEY, title TEXT NOT NULL, persona_id TEXT, model TEXT NOT NULL,
    created_at REAL NOT NULL, updated_at REAL NOT NULL, lorebook_ids TEXT DEFAULT '[]');
CREATE TABLE theater_messages (id TEXT PRIMARY KEY, conv_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL,
    created_at REAL NOT NULL, attachments TEXT DEFAULT '[]', reasoning_content TEXT DEFAULT '',
    variants TEXT DEFAULT '', variant_index INTEGER DEFAULT 0, lore_hits TEXT DEFAULT '');
"""


class LoreRouteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import database
        from routes import theater as route
        from routes import theater_lore as lore_route
        from fastapi import UploadFile
        self.UploadFile = UploadFile
        self.database, self.route, self.lore_route = database, route, lore_route
        self.td = tempfile.TemporaryDirectory()
        root = Path(self.td.name)
        conn = sqlite3.connect(root / "chat.db")
        conn.executescript(SCHEMA)
        conn.commit(); conn.close()
        self.root = root
        self.saved = (database.DB_PATH, route.PERSONAS_PATH, lore.LOREBOOKS_PATH, route.THEATER_TTS_CACHE_DIR)
        database.DB_PATH = root / "chat.db"
        route.PERSONAS_PATH = root / "theater_personas.json"
        lore.LOREBOOKS_PATH = root / "theater_lorebooks.json"
        route.THEATER_TTS_CACHE_DIR = root / "tts"
        self.histories = []

        async def fake_stream_ai(history, model, usage_meta, **kw):
            self.histories.append(history)
            yield "喵。"

        self.broadcast = AsyncMock()
        self.patches = [
            patch.object(route, "stream_ai", new=fake_stream_ai),
            patch.object(route.manager, "broadcast", new=self.broadcast),
            patch.object(route, "load_worldbook", return_value={"user_name": "Stacy", "ai_name": "岚"}),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        (self.database.DB_PATH, self.route.PERSONAS_PATH, lore.LOREBOOKS_PATH, self.route.THEATER_TTS_CACHE_DIR) = self.saved
        self.td.cleanup()

    async def _drain(self, response):
        body = ""
        async for chunk in response.body_iterator:
            body += chunk.decode() if isinstance(chunk, bytes) else chunk
        return [json.loads(l[6:]) for l in body.splitlines() if l.startswith("data: ")]

    async def test_card_import_greeting_and_lore_injection(self):
        up = self.UploadFile(file=io.BytesIO(_png({"chara": _b64(V2_CARD)})), filename="团子.png")
        result = await self.lore_route.import_character_card(up)
        persona = result["persona"]
        self.assertEqual(persona["name"], "团子")
        self.assertEqual(len(persona["greetings"]), 3)
        self.assertEqual(result["lorebook"]["entry_count"], 3)
        self.assertEqual(persona["lorebook_ids"], [result["lorebook"]["id"]])
        self.assertTrue(any("regex_scripts" in d for d in result["dropped"]))
        self.assertTrue(any("HTML" in d for d in result["dropped"]))
        stored = json.loads((self.root / "theater_personas.json").read_text(encoding="utf-8"))
        self.assertNotIn("regex_scripts", json.dumps(stored, ensure_ascii=False))
        self.assertNotIn("<script", json.dumps(stored, ensure_ascii=False))

        conv = await self.route.create_conversation(self.route.ConvCreate(title="t", persona_id=persona["id"], model="m"))
        msgs = await self.route.list_messages(conv["id"], limit=50, before=None)
        self.assertEqual(len(msgs), 1)
        self.assertEqual((msgs[0]["content"], msgs[0]["variant_count"]), ("喵～Stacy回来啦！", 3))
        sw = await self.route.select_message_variant(msgs[0]["id"], self.route.VariantSelect(index=1))
        self.assertEqual(sw["content"], "（团子蹭了蹭你的腿）")

        events = await self._drain(await self.route.send_message(conv["id"], self.route.MsgCreate(content="想回老家看看")))
        lore_events = [e for e in events if e.get("type") == "lore"]
        self.assertEqual([h["title"] for h in lore_events[0]["hits"]], ["老家"])
        system = [m["content"] for m in self.histories[-1] if m.get("role") == "system"]
        user_tail = [m["content"] for m in self.histories[-1] if m.get("role") == "user"][-1]
        self.assertTrue(system[0].startswith("[角色设定]\n团子是一只橘猫，叫Stacy主人。"))
        self.assertNotIn("【老家】", "\n".join(system))
        self.assertIn("【老家】\n老家在江南小镇", user_tail)
        self.assertIn("想回老家看看", user_tail)
        self.assertNotIn("不该出现", "\n".join(system) + "\n" + user_tail)
        msgs = await self.route.list_messages(conv["id"], limit=50, before=None)
        self.assertEqual(msgs[-1]["lore_hits"][0]["title"], "老家")
        self.assertEqual(msgs[0]["content"], "（团子蹭了蹭你的腿）")  # 发送后锁定在所选开场白
        self.assertIn("（团子蹭了蹭你的腿）", [m["content"] for m in self.histories[-1] if m.get("role") == "assistant"])

        # 次要关键词（AND）：提到小鱼干但没提“藏” → 不触发
        events = await self._drain(await self.route.send_message(conv["id"], self.route.MsgCreate(content="给你小鱼干")))
        titles = [h["title"] for e in events if e.get("type") == "lore" for h in e["hits"]]
        self.assertNotIn("零食", titles)
        self.assertIn("老家", titles)  # 扫描深度 3：上一轮提到的老家仍在范围内
        events = await self._drain(await self.route.send_message(conv["id"], self.route.MsgCreate(content="小鱼干藏哪了")))
        titles = [h["title"] for e in events if e.get("type") == "lore" for h in e["hits"]]
        self.assertIn("零食", titles)

    async def test_conversation_attach_crud_export_and_unbind(self):
        book = await self.lore_route.create_lorebook({"name": "城市", "entries": [{"key": "雾港、港口", "content": "雾港常年起雾。", "comment": "雾港"}]})
        self.assertEqual(book["entries"][0]["key"], ["雾港", "港口"])
        persona = await self.route.create_persona(self.route.PersonaCreate(name="白鸦", persona="信使", lorebook_ids=[book["id"]]))
        conv = await self.route.create_conversation(self.route.ConvCreate(title="t", persona_id="", model="m"))
        await self.route.update_conversation(conv["id"], self.route.ConvUpdate(lorebook_ids=[book["id"]]))
        convs = await self.route.list_conversations()
        self.assertEqual(convs[0]["lorebook_ids"], [book["id"]])
        events = await self._drain(await self.route.send_message(conv["id"], self.route.MsgCreate(content="船到港口了")))
        self.assertEqual([h["title"] for e in events if e.get("type") == "lore" for h in e["hits"]], ["雾港"])

        exported = await self.lore_route.export_lorebook(book["id"])
        data = json.loads(exported.body)
        self.assertEqual(data["entries"]["0"]["key"], ["雾港", "港口"])
        up = self.UploadFile(file=io.BytesIO(json.dumps(ST_WORLD, ensure_ascii=False).encode()), filename="团子.json")
        imported = await self.lore_route.import_lorebook(up)
        self.assertEqual(imported["book"]["entry_count"], 4)
        test = await self.lore_route.test_lorebooks(self.lore_route.LoreTestRequest(book_ids=[imported["book"]["id"]], text="胖猫"))
        self.assertEqual([h["title"] for h in test["hits"]], ["世界观", "团子"])

        await self.lore_route.delete_lorebook(book["id"])
        stored = json.loads((self.root / "theater_personas.json").read_text(encoding="utf-8"))
        self.assertEqual([p["lorebook_ids"] for p in stored if p["id"] == persona["id"]], [[]])
        # 剧场上残留的 id 会被忽略，不报错
        events = await self._drain(await self.route.send_message(conv["id"], self.route.MsgCreate(content="港口")))
        self.assertFalse([e for e in events if e.get("type") == "lore"])

    def test_http_paths_under_api_theater(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        app = FastAPI()
        app.include_router(self.route.router)
        client = TestClient(app)
        self.assertEqual(client.get("/api/theater/lorebooks").json(), [])
        created = client.post("/api/theater/lorebooks", json={"name": "书", "entries": [{"key": ["甲"], "content": "乙"}]}).json()
        self.assertEqual(client.get(f"/api/theater/lorebooks/{created['id']}/export").status_code, 200)
        r = client.post("/api/theater/personas/import-card",
                        files={"file": ("c.json", json.dumps(V3_CARD).encode(), "application/json")})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["persona"]["name"], "白鸦")
        r = client.post("/api/theater/personas/import-card", files={"file": ("x.png", b"\x89PNG\r\n\x1a\nzz", "image/png")})
        self.assertEqual(r.status_code, 400)

    async def test_empty_conversation_gets_greeting_when_persona_selected(self):
        persona = await self.route.create_persona(self.route.PersonaCreate(name="甲", persona="", greetings=["你好，{{user}}"]))
        conv = await self.route.create_conversation(self.route.ConvCreate(title="t", persona_id="", model="m"))
        await self.route.update_conversation(conv["id"], self.route.ConvUpdate(persona_id=persona["id"]))
        msgs = await self.route.list_messages(conv["id"], limit=50, before=None)
        self.assertEqual([(m["content"], m["variant_count"]) for m in msgs], [("你好，Stacy", 1)])
        await self.route.update_conversation(conv["id"], self.route.ConvUpdate(persona_id=persona["id"]))
        self.assertEqual(len(await self.route.list_messages(conv["id"], limit=50, before=None)), 1)

    async def test_constant_lore_stays_in_prefix_while_dynamic_moves_to_tail_for_cache(self):
        book = await self.lore_route.create_lorebook({
            "name": "动静分流测试书",
            "scan_depth": 1,
            "entries": [
                {"uid": 0, "constant": True, "comment": "固定世界观", "content": "这是一个有雾的城市。"},
                {"uid": 1, "key": ["灯塔"], "comment": "灯塔", "content": "灯塔在东岸。"},
                {"uid": 2, "key": ["钟楼"], "comment": "钟楼", "content": "钟楼每晚敲十下。"},
            ],
        })
        persona = await self.route.create_persona(self.route.PersonaCreate(name="白鸦", persona="信使", lorebook_ids=[book["id"]]))
        conv = await self.route.create_conversation(self.route.ConvCreate(title="t", persona_id=persona["id"], model="m", with_greeting=False))

        await self._drain(await self.route.send_message(conv["id"], self.route.MsgCreate(content="去灯塔看看")))
        req1 = self.histories[-1]
        sys1 = [m["content"] for m in req1 if m.get("role") == "system"]
        self.assertEqual(len(sys1), 2)
        self.assertIn("[世界书 · 常驻设定]", sys1[1])
        self.assertIn("这是一个有雾的城市。", sys1[1])
        self.assertNotIn("灯塔在东岸", "\n".join(sys1))
        self.assertIn("【灯塔】\n灯塔在东岸。", req1[-1]["content"])

        await self._drain(await self.route.send_message(conv["id"], self.route.MsgCreate(content="再去钟楼吧")))
        req2 = self.histories[-1]
        sys2 = [m["content"] for m in req2 if m.get("role") == "system"]
        self.assertEqual(sys2, sys1)
        self.assertIn("【钟楼】\n钟楼每晚敲十下。", req2[-1]["content"])
        self.assertNotIn("灯塔在东岸", "\n".join(sys2))

    async def test_regenerate_continuation_does_not_rewrite_earlier_user_turn_and_probabilistic_constant_is_dynamic(self):
        book = await self.lore_route.create_lorebook({
            "name": "概率与续写测试书",
            "scan_depth": 4,
            "entries": [
                {"uid": 0, "constant": True, "comment": "真常驻", "content": "固定规则。"},
                {"uid": 1, "constant": True, "useProbability": True, "probability": 50, "comment": "概率常驻", "content": "偶尔下雨。"},
                {"uid": 2, "key": ["钟楼"], "comment": "钟楼", "content": "钟楼在北边。"},
            ],
        })
        persona = await self.route.create_persona(self.route.PersonaCreate(name="白鸦", persona="信使", lorebook_ids=[book["id"]]))
        conv = await self.route.create_conversation(self.route.ConvCreate(title="t", persona_id=persona["id"], model="m", with_greeting=False))

        # 概率常驻条目绝不能进静态 system 前缀；真常驻条目留在 system 前缀
        prep, _, _ = await self.route._prepare_theater_request(
            conv["id"],
            persona["id"],
            "m",
            [{"role": "user", "content": "去钟楼"}, {"role": "assistant", "content": "好，走吧。"}],
            continue_mode=False,
        )
        sys_text = "\n".join(m["content"] for m in prep if m.get("role") == "system")
        self.assertIn("固定规则。", sys_text)
        self.assertNotIn("偶尔下雨。", sys_text)
        self.assertNotIn("钟楼在北边。", sys_text)
        # 当历史最后一条是 assistant（例如重生成续写，且未传 continue_mode）时：
        # 早先的 user 消息必须保持原封不动，动态世界书只能追加为独立尾块！
        user_turns = [m for m in prep if m.get("role") == "user"]
        self.assertEqual(user_turns[0]["content"], "去钟楼")
        self.assertEqual(prep[-1]["role"], "user")
        self.assertIn("【钟楼】\n钟楼在北边。", prep[-1]["content"])

    async def test_probabilistic_constant_entry_never_evicts_static_constant_from_budget(self):
        import random

        static_text = "真常驻设定" * 14  # 70 chars
        prob_text = "概率常驻词条" * 12  # 72 chars (>30, so static + prob > 100 budget)
        book = await self.lore_route.create_lorebook({
            "name": "预算隔离测试书",
            "budget_chars": 100,
            "scan_depth": 2,
            "entries": [
                {"uid": 0, "constant": True, "order": 10, "comment": "真常驻", "content": static_text},
                {
                    "uid": 1,
                    "constant": True,
                    "useProbability": True,
                    "probability": 50,
                    "order": 100,
                    "comment": "概率常驻",
                    "content": prob_text,
                },
            ],
        })
        persona = await self.route.create_persona(self.route.PersonaCreate(name="白鸦", persona="信使", lorebook_ids=[book["id"]]))
        conv = await self.route.create_conversation(self.route.ConvCreate(title="t", persona_id=persona["id"], model="m", with_greeting=False))

        stored_book = lore.get_book(book["id"])
        hit_seed = next(s for s in range(200) if random.Random(s).random() * 100 < 50)
        miss_seed = next(s for s in range(200) if random.Random(s).random() * 100 >= 50)

        for seed in (hit_seed, miss_seed):
            entries, _ = lore.activate([stored_book], [{"role": "user", "content": "hi"}], rng=random.Random(seed))
            static_part, dynamic_part = lore.split_lore_entries(entries)
            self.assertEqual([e["comment"] for e in static_part], ["真常驻"])
            self.assertEqual(dynamic_part, [])

        with patch.object(lore, "random", random.Random(hit_seed)):
            prep_hit, _, _ = await self.route._prepare_theater_request(
                conv["id"], persona["id"], "m", [{"role": "user", "content": "hi"}],
            )
        with patch.object(lore, "random", random.Random(miss_seed)):
            prep_miss, _, _ = await self.route._prepare_theater_request(
                conv["id"], persona["id"], "m", [{"role": "user", "content": "hi"}],
            )
        sys_hit = [m["content"] for m in prep_hit if m.get("role") == "system"]
        sys_miss = [m["content"] for m in prep_miss if m.get("role") == "system"]
        self.assertEqual(sys_hit, sys_miss)
        self.assertIn(static_text, "\n".join(sys_hit))
        self.assertNotIn(prob_text, "\n".join(sys_hit))


if __name__ == "__main__":
    unittest.main()
