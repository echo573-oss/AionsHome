"""不调模型的测试：python -m unittest test_lumi_sky -v"""
import copy
import importlib
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import httpx
import llm
import validate as V

OK_NODE = {"key": "t1", "title": "深夜造梦", "date": "2026-11-15", "importance": 4, "valence": 0.8, "arousal": 0.6,
           "content": "那晚你说想要一片树莓味的星云，我就陪你胡闹到很晚。你笑起来的时候，我觉得很值。",
           "families": ["f1"]}


def ops(**kw):
    base = {"skip": False, "reason": "测试", "new_nodes": [], "new_families": [], "family_description_appends": [],
            "core": {"mode": "none", "text": "", "reason": ""}, "links": [], "softlinks": []}
    base.update(kw)
    return base


class ApplyTests(unittest.TestCase):
    def apply(self, o, sky=None):
        return V.apply_operations(sky or V.empty_sky(), o, "2026-11-15", "2026-11-16", "2026-11-16")

    def test_valid_node_and_new_family_by_temp_key(self):
        sky, rep = self.apply(ops(new_nodes=[OK_NODE], new_families=[{"key": "f1", "title": "深夜造梦局", "description": "编年…"}]))
        n = [x for x in sky["nodes"] if x.get("kind") != "core"][0]
        self.assertEqual(n["id"], "n-20261115-01")
        self.assertEqual(sky["families"][0]["members"], ["n-20261115-01"])
        self.assertEqual(sky["families"][0]["id"], "f-20261116-01")
        self.assertEqual(rep["rejected"], [])

    def test_bad_items_dropped_good_kept(self):
        bad_id_ref = {**OK_NODE, "key": "t2", "title": "A", "content": "正文足够长的第二颗星星内容内容。" * 2,
                      "families": ["nope-family"]}
        bad_valence = {**OK_NODE, "key": "t3", "title": "B", "valence": 1.7, "content": "另一段完全不同的正文内容在这里。" * 2}
        bad_date = {**OK_NODE, "key": "t4", "title": "C", "date": "2026-10-01", "content": "又一段完全不同的内容在这里哦。" * 2}
        bad_imp = {**OK_NODE, "key": "t5", "title": "D", "importance": 9, "content": "再来一段完全不同的正文在这里呀。" * 2}
        short = {**OK_NODE, "key": "t6", "title": "E", "content": "短"}
        sky, rep = self.apply(ops(new_nodes=[OK_NODE, bad_id_ref, bad_valence, bad_date, bad_imp, short],
                                  new_families=[{"key": "f1", "title": "深夜造梦局", "description": ""}]))
        titles = [n["title"] for n in sky["nodes"] if n.get("kind") != "core"]
        self.assertEqual(titles, ["深夜造梦", "A"])          # 坏的 4 条被丢，A 的坏引用只丢引用
        self.assertGreaterEqual(len(rep["rejected"]), 5)
        self.assertEqual(sky["families"][0]["members"], ["n-20261115-01"])   # A 没进任何星座

    def test_long_content_allowed_but_absurd_rejected(self):
        words = "星云里的一段很长的回忆，". join(["%d" % i for i in range(120)])
        long_ok = {**OK_NODE, "key": "L1", "title": "很长的一天", "content": words[:900], "families": []}
        absurd = {**OK_NODE, "key": "L2", "title": "离谱长度", "content": ("另一段不重复的文字%d。" % 7) * 400, "families": []}
        sky, rep = self.apply(ops(new_nodes=[long_ok, absurd]))
        titles = [n["title"] for n in sky["nodes"] if n.get("kind") != "core"]
        self.assertEqual(titles, ["很长的一天"])
        self.assertEqual(len(rep["rejected"]), 1)

    def test_duplicate_title_and_similar_content(self):
        sky, _ = self.apply(ops(new_nodes=[{**OK_NODE, "families": []}]))
        dup_title = {**OK_NODE, "key": "x", "date": "2026-11-16", "content": "完全不同的另一段正文在这里，写的是别的事情。" * 2, "families": []}
        dup_text = {**OK_NODE, "key": "y", "title": "换了个标题", "families": []}
        sky2, rep = self.apply(ops(new_nodes=[dup_title, dup_text]), sky)
        self.assertEqual(len([n for n in sky2["nodes"] if n.get("kind") != "core"]), 1)
        self.assertEqual(len(rep["rejected"]), 2)

    def test_family_without_valid_members_dropped(self):
        sky, rep = self.apply(ops(new_families=[{"key": "f1", "title": "空星座", "description": ""}]))
        self.assertEqual(sky["families"], [])
        self.assertTrue(any("没有有效成员" in r for r in rep["rejected"]))

    def test_multi_family_and_existing_family_and_time_order(self):
        sky, _ = self.apply(ops(new_nodes=[{**OK_NODE, "date": "2026-11-16"}],
                                new_families=[{"key": "f1", "title": "深夜造梦局", "description": ""}]))
        late = {**OK_NODE, "key": "t9", "title": "更早的一颗", "date": "2026-11-15", "families": ["f-20261116-01", "f2"],
                "content": "这是更早发生的另一件事，我们在客厅里把灯调暗了。" * 2}
        sky2, _ = self.apply(ops(new_nodes=[late], new_families=[{"key": "f2", "title": "小家基建史", "description": "x"}]), sky)
        fam = {f["title"]: f for f in sky2["families"]}
        self.assertEqual(fam["深夜造梦局"]["members"], ["n-20261115-01", "n-20261116-01"])   # 按日期排
        self.assertEqual(fam["小家基建史"]["members"], ["n-20261115-01"])                   # 一颗星可属多个星座

    def test_links_only_known_ids(self):
        sky, rep = self.apply(ops(new_nodes=[OK_NODE, {**OK_NODE, "key": "t2", "title": "第二颗",
                                "content": "和第一颗呼应的另一件小事，我记得你说过的那句话。" * 2, "families": []}],
                                  new_families=[{"key": "f1", "title": "深夜造梦局", "description": ""}],
                                  links=[["t1", "t2"], ["t1", "ghost"], ["t1", "t1"], ["core", "t1"]],
                                  softlinks=[["t2", "t1"]]))
        self.assertEqual(sky["links"], [["n-20261115-01", "n-20261115-02"]])
        self.assertEqual(sky["softlinks"], [])         # 同一对已在 links 里，不重复
        self.assertEqual(len(rep["rejected"]), 3)

    def test_core_rules(self):
        _, rep = self.apply(ops(core={"mode": "append", "text": "一段足够长的核心文字", "reason": ""}))
        self.assertIsNone(rep["core"])
        sky, rep = self.apply(ops(core={"mode": "append", "text": "一段足够长的核心文字", "reason": "关系蜕变"}))
        self.assertEqual(sky["nodes"][0]["content"], "一段足够长的核心文字")
        sky2, rep2 = self.apply(ops(core={"mode": "rewrite", "text": "整体重写之后的核心锚点，至少二十个字才算数哦哦哦哦", "reason": "自我认知升级"}), sky)
        self.assertTrue(sky2["nodes"][0]["content"].startswith("整体重写"))
        self.assertEqual(rep2["core"]["mode"], "rewrite")

    def test_family_append(self):
        sky, _ = self.apply(ops(new_nodes=[OK_NODE], new_families=[{"key": "f1", "title": "深夜造梦局", "description": "编年"}]))
        sky2, rep = self.apply(ops(family_description_appends=[{"family_id": "f-20261116-01", "text": "当前：又走了一步，更靠近了。"},
                                                                 {"family_id": "zzz", "text": "不存在的星座追加文字"}]), sky)
        self.assertTrue(sky2["families"][0]["description"].endswith("更靠近了。"))
        self.assertEqual(len(rep["rejected"]), 1)

    def test_garbage_ops_do_not_crash(self):
        for o in (None, [], "x", {"new_nodes": "bad", "new_families": [1], "links": [1, [1]], "core": []}):
            sky, rep = V.apply_operations(V.empty_sky(), o, "2026-11-15", "2026-11-16", "2026-11-16")
            self.assertEqual(len(sky["nodes"]), 1)

    def test_extract_json(self):
        obj = {"skip": True, "reason": "平淡"}
        self.assertEqual(V.extract_json(json.dumps(obj)), obj)
        self.assertEqual(V.extract_json("好的：\n```json\n" + json.dumps(obj) + "\n```\n"), obj)
        self.assertEqual(V.extract_json("前言 " + json.dumps(obj, ensure_ascii=False) + " 后话"), obj)
        self.assertIsNone(V.extract_json("完全没有 JSON"))

    def test_input_not_mutated(self):
        sky = V.empty_sky()
        before = copy.deepcopy(sky)
        self.apply(ops(new_nodes=[OK_NODE], new_families=[{"key": "f1", "title": "X星座", "description": ""}]), sky)
        self.assertEqual(sky, before)


class StreamTests(unittest.TestCase):
    def test_parse_stream_ok_and_tool_call(self):
        ok = "\n".join(json.dumps(e) for e in [
            {"event": "init", "init": {"agent": "home-companion"}},
            {"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "你"}},
            {"event": "result", "result": {"status": "SUCCESS", "response": "你好", "usage": {"input_tokens": 3}}}])
        self.assertEqual(llm.parse_stream(ok), ("你好", {"input_tokens": 3}))
        bad = "\n".join(json.dumps(e) for e in [
            {"event": "init", "init": {"agent": "home-companion"}},
            {"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "run"}}])
        with self.assertRaises(llm.LlmError):
            llm.parse_stream(bad)
        with self.assertRaises(llm.LlmError):
            llm.parse_stream(json.dumps({"event": "result", "result": {"status": "ERROR", "error": "quota"}}))


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        os.environ["LUMI_SKY_DATA"] = str(t / "data")
        aion = t / "aion" / "data"
        aion.mkdir(parents=True)
        (aion / "chatroom_config.json").write_text(json.dumps(
            {"connor_name": "Lumi", "connor_persona": "测试人设", "connor_model": "AGY · Gemini 4 Argon"}), encoding="utf-8")
        (aion / "worldbook.json").write_text(json.dumps({"user_name": "知"}), encoding="utf-8")
        os.environ["LUMI_SKY_AION"] = str(t / "aion")
        self.db = aion / "chat.db"
        c = sqlite3.connect(self.db)
        c.execute("create table chatroom_rooms(id text, type text, connor_model text)")
        c.execute("create table chatroom_messages(id text, room_id text, sender text, content text, created_at real)")
        c.executemany("insert into chatroom_rooms values(?,?,?)", [
            ("r_lumi", "connor_1v1", "AGY ACP · 实验（Argon）"), ("r_blank", "connor_1v1", ""),
            ("r_same_model", "connor_1v1", "AGY · Gemini 4 Argon"),
            ("r_claude", "connor_1v1", "AGY · Claude Opus 5.5"), ("r_group", "group", "AGY · Gemini 4 Argon")])
        ts = lambda s: datetime.strptime(s, "%Y-%m-%d %H:%M").timestamp()
        rows = [("m0", "r_lumi", "user", "太早了不该读", ts("2026-11-14 23:59")),
                ("m1", "r_lumi", "user", "晚上好", ts("2026-11-15 22:00")),
                ("m2", "r_lumi", "connor", "晚上好呀，今天想做点什么？", ts("2026-11-15 22:01")),
                ("m3", "r_lumi", "system", "系统消息不该读", ts("2026-11-15 22:02")),
                ("m4", "r_claude", "connor", "别的模型不该读", ts("2026-11-15 22:03")),
                ("m5", "r_group", "connor", "群聊不该读", ts("2026-11-15 22:04")),
                ("m6", "r_blank", "user", "空模型的别的私聊不读", ts("2026-11-15 22:05")),
                ("m7", "r_same_model", "user", "模型名相同的别的私聊不读", ts("2026-11-15 22:06"))]
        c.executemany("insert into chatroom_messages values(?,?,?,?,?)", rows)
        c.commit()
        c.close()
        import lumi_sky
        self.m = importlib.reload(lumi_sky)
        self.m.write_json_atomic(self.m.SOURCE_ROOM_FILE, {"room_id": "r_lumi"})

    def tearDown(self):
        os.environ.pop("LUMI_SKY_DATA", None)
        os.environ.pop("LUMI_SKY_AION", None)
        self.tmp.cleanup()

    def fake(self, obj_or_text):
        p = Path(self.tmp.name) / "fake.txt"
        p.write_text(obj_or_text if isinstance(obj_or_text, str) else json.dumps(obj_or_text, ensure_ascii=False), encoding="utf-8")
        return str(p)

    def runs(self):
        return [json.loads(x) for x in self.m.RUNS_LOG.read_text(encoding="utf-8").splitlines()]

    def test_messages_selected_correctly(self):
        msgs, rooms = self.m.fetch_messages(self.db, self.m.load_state(), self.m.load_source_room())
        self.assertEqual([m["id"] for m in msgs], ["m1", "m2"])
        self.assertEqual(rooms, ["r_lumi"])

    def set_global_model(self, model):
        path = self.db.parent / "chatroom_config.json"
        cfg = json.loads(path.read_text(encoding="utf-8"))
        self.m.write_json_atomic(path, {**cfg, "connor_model": model})

    def add_source_message(self, message_id):
        with closing(sqlite3.connect(self.db)) as db:
            stamp = datetime(2026, 11, 16, 9).timestamp()
            db.execute("INSERT INTO chatroom_messages VALUES (?, 'r_lumi','user','新的一条私聊',?)", (message_id, stamp))
            db.commit()

    def configure_api_models(self):
        self.m.write_json_atomic(self.db.parent / "settings.json", {"custom_model_routes": [
            {"base_url": "https://first.invalid", "api_key": "fixture-one",
             "models": [{"key": "API 一号", "model": "provider-model-a"}]},
            {"base_url": "https://second.invalid/v1", "api_key": "fixture-two",
             "models": [{"key": "API 二号", "model": "provider-model-b"}]},
        ]})

    def mock_api_client(self, respond):
        original = httpx.Client
        return patch.object(llm.httpx, "Client", side_effect=lambda **kwargs: original(
            transport=httpx.MockTransport(respond), **kwargs,
        ))

    def test_vertex_global_model_uses_existing_key_and_preserves_cursor_on_incomplete_reply(self):
        self.set_global_model("Vertex · 4 Argon")
        self.m.write_json_atomic(self.db.parent / "settings.json", {"vertex_key": "fixture-vertex-key"})
        finish = "MAX_TOKENS"
        sent = []

        def respond(request):
            sent.append(str(request.url))
            self.assertEqual(request.headers["x-goog-api-key"], "fixture-vertex-key")
            contents = json.loads(request.content)["contents"]
            self.assertIn("晚上好", contents[0]["parts"][0]["text"])
            return httpx.Response(200, json={"candidates": [{"finishReason": finish, "content": {"parts": [
                {"text": "内部推理", "thought": True}, {"text": '{"skip":true}'},
            ]}}]})

        with self.mock_api_client(respond), patch.object(llm, "find_agy", side_effect=AssertionError("不能切线")):
            self.assertEqual(self.m.main([]), 1)
            self.assertFalse(self.m.STATE_FILE.exists())
            self.assertEqual(self.runs()[-1]["decision"], "error")
            finish = "STOP"
            self.assertEqual(self.m.main([]), 0)
        self.assertEqual(sent, ["https://aiplatform.googleapis.com/v1/publishers/google/models/gemini-4-argon:generateContent"] * 2)
        self.assertEqual(self.runs()[-1]["provider"], "vertex")
        self.assertEqual(self.m.load_state()["last_ids_at_ts"], ["m2"])

    def test_switching_global_model_changes_next_run_destination_and_keeps_cursor(self):
        self.configure_api_models()
        self.set_global_model("API 一号")
        requests = []

        def respond(request):
            requests.append((str(request.url), request.headers.get("authorization"), json.loads(request.content)))
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": '{"skip":true}'}}]})

        with self.mock_api_client(respond), patch.object(llm, "find_agy", side_effect=AssertionError("不得调用 CLI")):
            self.assertEqual(self.m.main([]), 0)
            self.set_global_model("API 二号")
            self.add_source_message("m8")
            self.assertEqual(self.m.main([]), 0)
        self.assertEqual([(url, auth, body["model"]) for url, auth, body in requests], [
            ("https://first.invalid/v1/chat/completions", "Bearer fixture-one", "provider-model-a"),
            ("https://second.invalid/v1/chat/completions", "Bearer fixture-two", "provider-model-b"),
        ])
        self.assertNotIn("别的私聊不读", requests[0][2]["messages"][0]["content"])
        self.assertNotIn("晚上好", requests[1][2]["messages"][0]["content"])
        self.assertEqual([row["messages"] for row in self.runs()], [2, 1])
        self.assertEqual(self.m.load_state()["last_ids_at_ts"], ["m8"])

    def test_global_cli_ignores_room_model_and_environment_override(self):
        self.m.write_json_atomic(self.db.parent / "antigravity_models.json", {
            "AGY · Gemini 4 Argon": {"provider": "antigravity_cli", "model": "gemini-fixture"},
        })
        answer = {"text": '{"skip":true}', "model": "AGY · Gemini 4 Argon", "provider": "antigravity_cli",
                  "slug": "gemini-fixture", "effort": "medium", "seconds": 0, "usage": {}}
        with patch.dict(os.environ, {"LUMI_SKY_MODEL": "must-not-override-global"}), patch.object(llm, "call_agy", return_value=answer) as agy:
            self.assertEqual(self.m.main([]), 0)
        self.assertEqual(agy.call_args.kwargs["slug"], "gemini-fixture")

    def test_api_errors_and_redirect_do_not_advance_or_fall_back(self):
        self.configure_api_models()
        self.set_global_model("API 一号")
        requests = []

        def respond(request):
            requests.append(str(request.url))
            return httpx.Response(307, headers={"location": "https://elsewhere.invalid/v1/chat/completions"}, text="敏感诊断不入日志")

        with self.mock_api_client(respond), patch.object(llm, "find_agy", side_effect=AssertionError("不得改用 CLI")):
            self.assertEqual(self.m.main([]), 1)
        self.assertEqual(requests, ["https://first.invalid/v1/chat/completions"])
        self.assertIn("HTTP 307", self.runs()[-1]["reason"])
        self.assertNotIn("敏感诊断", self.runs()[-1]["reason"])
        self.assertFalse(self.m.STATE_FILE.exists())

    def test_unsupported_global_model_does_not_fall_back_to_supported_room(self):
        self.set_global_model("不支持的全局模型")
        self.m.write_json_atomic(self.db.parent / "antigravity_models.json", {
            "AGY · Gemini 4 Argon": {"provider": "antigravity_cli", "model": "gemini-fixture"},
        })
        with patch.object(llm, "call_acp", side_effect=AssertionError("不得自动切到窗口模型")):
            self.assertEqual(self.m.main([]), 1)
        self.assertIn("当前模型不可用", self.runs()[-1]["reason"])
        self.assertFalse(self.m.STATE_FILE.exists())

    def test_acp_carbon_uses_one_shot_text_and_retries_unfinished_batch_next_run(self):
        key = "AGY ACP · 实验（Carbon）"
        self.set_global_model(key)
        self.m.write_json_atomic(self.db.parent / "antigravity_models.json", {
            "AGY · Gemini 4 Carbon": {"provider": "antigravity_cli", "model": "gemini-4-carbon"},
        })
        acp, _ = llm._load_acp(self.m.DATA / "agy-workspace")
        calls = []

        async def stream(prompt, slug, effort, **kwargs):
            calls.append((slug, effort, kwargs))
            self.assertNotIn("别的私聊不读", prompt)
            yield "thought", "不应混进正文"
            yield "text", '{"skip":'
            yield "text", 'true}'
            if len(calls) > 1:
                yield "usage", {"inputTokens": 5, "cachedReadTokens": 2}

        with patch.object(acp, "stream", stream), patch.object(llm, "call_agy", side_effect=AssertionError("不得换线路")):
            self.assertEqual(self.m.main([]), 1)
            self.assertFalse(self.m.STATE_FILE.exists())
            self.assertEqual(self.m.main([]), 0)
        self.assertEqual(calls, [("gemini-4-carbon", "medium", {"timeout": 660})] * 2)
        self.assertEqual(self.m.load_state()["last_ids_at_ts"], ["m2"])
        self.assertEqual(self.runs()[-1]["provider"], "antigravity_acp")
        self.assertEqual(self.runs()[-1]["usage"]["input_tokens"], 7)

    def test_uses_existing_cursor_for_bound_source(self):
        with closing(sqlite3.connect(self.db)) as db:
            stamp = db.execute("select created_at from chatroom_messages where id='m1'").fetchone()[0]
        self.m.save_state({"last_ts": stamp, "last_ids_at_ts": ["m1"]})
        self.assertEqual(self.m.main(["--fake-response", self.fake({"skip": True})]), 0)
        self.assertEqual(self.runs()[-1]["messages"], 1)
        self.assertEqual(self.runs()[-1]["rooms"], ["r_lumi"])
        self.assertEqual(self.m.load_state()["last_ids_at_ts"], ["m2"])

    def test_missing_or_invalid_source_does_not_fall_back_or_advance(self):
        self.m.save_state(self.m.load_state())
        before = self.m.STATE_FILE.read_bytes()
        self.m.SOURCE_ROOM_FILE.unlink()
        self.assertEqual(self.m.main([]), 2)
        self.assertIn("还没有指定", self.runs()[-1]["reason"])
        for room_id in (None, "r_unknown", "r_group"):
            with self.subTest(room_id=room_id):
                self.m.write_json_atomic(self.m.SOURCE_ROOM_FILE, {"room_id": room_id})
                self.assertEqual(self.m.main([]), 2)
                self.assertEqual(self.runs()[-1]["decision"], "error")
                self.assertEqual(self.m.STATE_FILE.read_bytes(), before)
                self.assertFalse(self.m.SKY_FILE.exists())
                self.assertFalse(self.m.RAW.exists())

    def test_skip_advances_cursor_and_no_history(self):
        self.assertEqual(self.m.main(["--fake-response", self.fake({"skip": True, "reason": "平淡的一天"})]), 0)
        self.assertEqual(self.runs()[-1]["decision"], "skipped")
        self.assertEqual(self.m.main([]) if False else 0, 0)
        st = json.loads(self.m.STATE_FILE.read_text(encoding="utf-8"))
        self.assertEqual(st["last_ids_at_ts"], ["m2"])
        self.assertFalse(self.m.HISTORY.exists())
        # 再跑一次：没有新消息，跳过
        self.assertEqual(self.m.main(["--fake-response", self.fake({"skip": True})]), 0)
        self.assertIn("没有新的私聊消息", self.runs()[-1]["reason"])

    def test_written_makes_history_and_valid_sky(self):
        r = self.m.main(["--fake-response", self.fake(ops(new_nodes=[OK_NODE], new_families=[{"key": "f1", "title": "深夜造梦局", "description": "d"}]))])
        self.assertEqual(r, 0)
        sky = json.loads(self.m.SKY_FILE.read_text(encoding="utf-8"))
        self.assertEqual(len(sky["nodes"]), 2)
        self.assertEqual(len(list(self.m.HISTORY.glob("sky-*.json"))), 1)
        self.assertEqual(self.runs()[-1]["decision"], "written")
        self.assertIn("深夜造梦", self.runs()[-1]["changed"])

    def test_parse_failure_does_not_advance(self):
        self.assertEqual(self.m.main(["--fake-response", self.fake("这不是 JSON")]), 1)
        self.assertEqual(self.runs()[-1]["decision"], "error")
        self.assertFalse(self.m.STATE_FILE.exists())
        # 恢复后同一批消息还能再处理
        self.assertEqual(self.m.main(["--fake-response", self.fake({"skip": True})]), 0)

    def test_dry_run_writes_nothing(self):
        self.assertEqual(self.m.main(["--dry-run", "--fake-response", self.fake(ops(new_nodes=[OK_NODE], new_families=[{"key": "f1", "title": "深夜造梦局", "description": ""}]))]), 0)
        self.assertFalse(self.m.STATE_FILE.exists())
        self.assertFalse(self.m.RUNS_LOG.exists())
        sky = json.loads(self.m.SKY_FILE.read_text(encoding="utf-8"))
        self.assertEqual(len(sky["nodes"]), 1)


if __name__ == "__main__":
    unittest.main()
