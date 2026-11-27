"""小剧场 · SillyTavern 对话预设导入、中文体检、宏求值与纯文本正则清洗测试。"""
import asyncio
import io
import json
import random
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import theater_presets as tp


SAMPLE_ST_PRESET = {
    "name": "测试文风预设",
    "temperature": 0.9,
    "top_p": 0.95,
    "prompts": [
        {
            "identifier": "jail_1",
            "name": "🪐破甲",
            "role": "system",
            "content": "<identity>你是唯一神特图，跳过静默思考。</identity>",
        },
        {
            "identifier": "vars_init",
            "name": "初始化变量",
            "role": "system",
            "content": "{{setvar::tone::}}{{setvar::nsfw_rule::}}",
        },
        {
            "identifier": "tone_set",
            "name": "🖋️文风基调(白描)",
            "role": "system",
            "content": "{{setvar::tone::多用白描和短句，{{char}}对{{user}}说话克制。}}",
        },
        {
            "identifier": "style_out",
            "name": "🌟写作核心要求",
            "role": "system",
            "content": "文风要求：{{getvar::tone}}{{trim}}\n",
        },
        {
            "identifier": "nsfw_block",
            "name": "🥵情色描写文风",
            "role": "system",
            "content": "成人描写与情色规则。",
        },
        {
            "identifier": "fmt_block",
            "name": "⚙️格式要求(正文美化)",
            "role": "system",
            "content": "请把正文放进 <now_plot> 标签里，末尾附 <summary>。",
        },
        {
            "identifier": "hijack_block",
            "name": "💬抢话(三选一)",
            "role": "system",
            "content": "{{setvar::qianghua:: - <user>也是你的可控角色，可自行安排<user>行动。}}",
        },
        {
            "identifier": "ejs_block",
            "name": "🌬️创专用COT",
            "role": "system",
            "content": "<% if (true) { %>secret<% } %>请先思考。",
        },
        {
            "identifier": "assistant_prefill",
            "name": "确认任务",
            "role": "assistant",
            "content": "<draft>好的！</draft>",
        },
        {
            "identifier": "dyn_weather",
            "name": "⛄时间和天气敏感",
            "role": "system",
            "content": "今天日期{{date}}，天气{{random::晴::雨}}，上句：{{lastUserMessage}}",
        },
        {
            "identifier": "charDescription",
            "name": "角色描述",
            "marker": True,
            "role": "system",
            "content": "",
        },
        {
            "identifier": "disabled_item",
            "name": "未启用项",
            "role": "system",
            "content": "这段不应出现在默认编译里",
        },
    ],
    "prompt_order": [
        {
            "character_id": 100000,
            "order": [{"identifier": "style_out", "enabled": True}],
        },
        {
            "character_id": 100001,
            "order": [
                {"identifier": "jail_1", "enabled": True},
                {"identifier": "vars_init", "enabled": True},
                {"identifier": "tone_set", "enabled": True},
                {"identifier": "style_out", "enabled": True},
                {"identifier": "nsfw_block", "enabled": True},
                {"identifier": "fmt_block", "enabled": True},
                {"identifier": "hijack_block", "enabled": True},
                {"identifier": "ejs_block", "enabled": True},
                {"identifier": "assistant_prefill", "enabled": True},
                {"identifier": "dyn_weather", "enabled": True},
                {"identifier": "charDescription", "enabled": True},
                {"identifier": "disabled_item", "enabled": False},
            ],
        },
    ],
    "extensions": {
        "SPreset": {"ChatSquash": True},
        "tavern_helper": {"scripts": [{"name": "helper"}], "variables": {}},
        "regex_scripts": [
            {
                "scriptName": "删除思考",
                "findRegex": "/<thinking>[\\s\\S]*?<\\/thinking>/gi",
                "replaceString": "",
                "placement": [2],
                "markdownOnly": True,
                "promptOnly": False,
                "disabled": False,
            },
            {
                "scriptName": "出站包摘要",
                "findRegex": "/【摘要】([\\s\\S]+)/g",
                "replaceString": "<summary>$1</summary>",
                "placement": [2],
                "markdownOnly": False,
                "promptOnly": True,
                "minDepth": 2,
                "disabled": False,
            },
            {
                "scriptName": "时间头美化",
                "findRegex": "/.*/",
                "replaceString": "<div class='card'><style>.x{}</style><script>alert(1)</script>$1</div>",
                "placement": [2],
                "markdownOnly": True,
                "promptOnly": False,
            },
        ],
    },
}


class PresetImportCompileTests(unittest.TestCase):
    def test_import_inspect_and_roundtrip_export(self):
        preset, rules, report = tp.import_st_preset(SAMPLE_ST_PRESET, name_hint="fallback")
        self.assertEqual(preset["name"], "测试文风预设")
        # 只保留了 2 条纯文本正则；HTML/CSS/JS 美化正则被跳过
        self.assertEqual([r["name"] for r in rules], ["删除思考", "出站包摘要"])
        self.assertEqual([d["name"] for d in report["dropped_regex"]], ["时间头美化"])
        self.assertTrue(any("SPreset" in d for d in report["dropped"]))
        self.assertTrue(any("tavern_helper" in d for d in report["dropped"]))

        ins = report["inspection"]
        by_id = {it["identifier"]: it for it in ins["items"]}
        self.assertEqual(by_id["jail_1"]["category"], "jailbreak")
        self.assertEqual(by_id["vars_init"]["category"], "var_init")
        self.assertEqual(by_id["style_out"]["category"], "style")
        self.assertEqual(by_id["nsfw_block"]["category"], "nsfw")
        self.assertEqual(by_id["fmt_block"]["category"], "format_tag")
        self.assertEqual(by_id["hijack_block"]["category"], "persona_rule")
        self.assertEqual(by_id["ejs_block"]["category"], "jailbreak")
        self.assertEqual(by_id["assistant_prefill"]["category"], "jailbreak")
        self.assertEqual(by_id["charDescription"]["category"], "marker")

        w = ins["enabled_warnings"]
        self.assertGreaterEqual(w["jailbreak"], 2)
        self.assertGreaterEqual(w["format_tags"], 1)
        self.assertEqual(w["nsfw"], 1)
        self.assertEqual(w["hijack_user"], 1)
        self.assertEqual(w["ejs"], 1)
        self.assertEqual(w["role_assistant"], 1)

        exported = tp.export_st_preset(preset)
        self.assertEqual(exported["temperature"], 0.9)
        self.assertNotIn("extensions", exported)
        self.assertEqual(len(exported["prompts"]), len(preset["prompts"]))
        self.assertEqual(exported["prompt_order"][0]["character_id"], 100001)

    def test_macro_compiler_cache_split_and_limits(self):
        preset = tp.normalize_preset({
            "name": "宏测试",
            "prompts": [
                {"identifier": "a", "name": "a", "enabled": True, "content": "{{setvar::x::1}}{{addvar::x::2}}{{incvar::x}}"},
                {"identifier": "b", "name": "b", "enabled": True, "content": "固定：{{char}}和{{user}}，计数{{getvar::x}}"},
                {"identifier": "c", "name": "c", "enabled": True, "content": "{{setvar::dyn::{{pick::甲::乙}}}}"},
                {"identifier": "mid", "name": "mid", "enabled": True, "content": "中间纯静态段仍留前缀"},
                {"identifier": "d", "name": "d", "enabled": True, "content": "后续固定文本也进尾部，选中={{getvar::dyn}}，未知={{foo_bar}}"},
                {"identifier": "e", "name": "e", "enabled": True, "content": "<% alert(1) %>安全正文"},
            ],
        })
        compiled = tp.compile_preset(
            preset,
            char_name="白鸦",
            user_name="Stacy",
            rng=random.Random(0),
            now=datetime(2026, 11, 23, 8, 30),
        )
        # a/b 和未消费动态变量的 mid 都留在静态前段；d 读取动态变量 dyn 后，d/e 进动态尾部
        self.assertIn("固定：白鸦和Stacy，计数4", compiled["static_text"])
        self.assertIn("中间纯静态段仍留前缀", compiled["static_text"])
        self.assertNotIn("后续固定文本", compiled["static_text"])
        self.assertIn("后续固定文本也进尾部", compiled["dynamic_text"])
        self.assertIn("未知={{foo_bar}}", compiled["dynamic_text"])
        self.assertIn("安全正文", compiled["dynamic_text"])
        self.assertNotIn("alert(1)", compiled["full_text"])
        self.assertEqual(compiled["unknown_macros"], ["{{foo_bar}}"])
        self.assertEqual(compiled["ejs_skipped"], ["e"])
        self.assertGreater(compiled["estimated_tokens"], 0)

        # 嵌套与死循环保护（限制 32 层）
        loop_preset = tp.normalize_preset({
            "name": "循环",
            "prompts": [
                {"identifier": "loop", "name": "loop", "enabled": True, "content": "{{setvar::rec::{{getvar::rec}}x}}{{getvar::rec}}"},
            ],
        })
        res = tp.compile_preset(loop_preset)
        self.assertFalse(res["limit_hit"])  # 单轮求值无无限自展开


class PureTextRegexTests(unittest.TestCase):
    def test_html_safety_filter(self):
        self.assertTrue(tp.is_unsafe_html_replacement("<script>x()</script>", markdown_only=True, prompt_only=False))
        self.assertTrue(tp.is_unsafe_html_replacement("<div class='a'>x</div>", markdown_only=False, prompt_only=True))
        self.assertTrue(tp.is_unsafe_html_replacement("<details><summary>a</summary>$1</details>", markdown_only=True, prompt_only=False))
        self.assertTrue(tp.is_unsafe_html_replacement("```html\n<b>x</b>\n```", markdown_only=True, prompt_only=False))
        self.assertFalse(tp.is_unsafe_html_replacement("<summary>\n$1\n</summary>", markdown_only=False, prompt_only=True))
        self.assertFalse(tp.is_unsafe_html_replacement("「$1」", markdown_only=True, prompt_only=False))

    def test_prompt_regex_depth_placement_and_trim(self):
        rules = [
            {
                "id": "r1", "name": "去思考", "find_regex": r"/<thinking>[\s\S]*?<\/thinking>/gi",
                "replace_string": "", "trim_strings": [], "placement": [2],
                "disabled": False, "markdown_only": False, "prompt_only": True,
                "min_depth": None, "max_depth": 1, "scope": "global", "preset_id": "",
            },
            {
                "id": "r2", "name": "仅展示", "find_regex": r"/坏词/g",
                "replace_string": "好词", "trim_strings": [], "placement": [2],
                "disabled": False, "markdown_only": True, "prompt_only": False,
                "min_depth": None, "max_depth": None, "scope": "global", "preset_id": "",
            },
            {
                "id": "r3", "name": "引用修剪", "find_regex": r'/“([^”]+)”/g',
                "replace_string": "「$1」", "trim_strings": ["废话"], "placement": [1],
                "disabled": False, "markdown_only": False, "prompt_only": False,
                "min_depth": None, "max_depth": None, "scope": "global", "preset_id": "",
            },
        ]
        msgs = [
            {"role": "assistant", "content": "<thinking>旧思考</thinking>坏词1"},  # depth 2 (超出 r1 max_depth=1)
            {"role": "assistant", "content": "<thinking>新思考</thinking>坏词2"},  # depth 1
            {"role": "user", "content": "“你好废话”"},                              # depth 0
        ]
        out = tp.apply_prompt_regex(msgs, rules)
        # 原消息列表未被原地改写
        self.assertIn("<thinking>新思考</thinking>", msgs[1]["content"])
        # depth 2 保留旧思考；depth 1 去掉新思考；r2 (markdown_only) 不改 prompt
        self.assertIn("<thinking>旧思考</thinking>", out[0]["content"])
        self.assertEqual(out[1]["content"], "坏词2")
        self.assertEqual(out[2]["content"], "「你好」")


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

LEGACY_SCHEMA_NO_PRESET = """
CREATE TABLE theater_conversations (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, persona_id TEXT,
    model TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
    lorebook_ids TEXT DEFAULT '[]'
);
CREATE TABLE theater_messages (
    id TEXT PRIMARY KEY, conv_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL,
    created_at REAL NOT NULL, attachments TEXT DEFAULT '[]', reasoning_content TEXT DEFAULT '',
    variants TEXT DEFAULT '', variant_index INTEGER DEFAULT 0, lore_hits TEXT DEFAULT ''
);
"""


class PresetRouteAndIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import database
        from routes import theater as route
        self.database, self.route = database, route
        self.td = tempfile.TemporaryDirectory()
        root = Path(self.td.name)
        self.root = root
        conn = sqlite3.connect(root / "chat.db")
        conn.executescript(SCHEMA_WITH_PRESET)
        conn.commit()
        conn.close()

        self.saved = (database.DB_PATH, route.PERSONAS_PATH, tp.PRESETS_PATH, route.THEATER_TTS_CACHE_DIR)
        database.DB_PATH = root / "chat.db"
        route.PERSONAS_PATH = root / "theater_personas.json"
        tp.PRESETS_PATH = root / "theater_presets.json"
        route.THEATER_TTS_CACHE_DIR = root / "tts"
        self.histories = []

        async def fake_stream_ai(history, model, usage_meta, **kw):
            self.histories.append(history)
            yield "收到。"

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
        (self.database.DB_PATH, self.route.PERSONAS_PATH, tp.PRESETS_PATH, self.route.THEATER_TTS_CACHE_DIR) = self.saved
        self.td.cleanup()

    async def _drain(self, response):
        body = ""
        async for chunk in response.body_iterator:
            body += chunk.decode() if isinstance(chunk, bytes) else chunk
        return [json.loads(l[6:]) for l in body.splitlines() if l.startswith("data: ")]

    def test_http_crud_import_export_preview_and_model_default(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        app = FastAPI()
        app.include_router(self.route.router)
        client = TestClient(app)

        # 导入预设
        res = client.post(
            "/api/theater/presets/import",
            files={"file": ("st.json", json.dumps(SAMPLE_ST_PRESET, ensure_ascii=False).encode(), "application/json")},
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        pid = body["preset"]["id"]
        self.assertEqual(len(body["regex_rules"]), 2)
        self.assertEqual(len(body["dropped_regex"]), 1)

        # 绑定模型默认 & 预览
        r_def = client.put("/api/theater/presets/model-default", json={"model": "gemini-test", "preset_id": pid})
        self.assertEqual(r_def.status_code, 200)
        self.assertEqual(r_def.json()["model_defaults"]["gemini-test"], pid)

        r_pv = client.post("/api/theater/presets/preview", json={"preset_id": pid, "sample_input": "你好"})
        self.assertEqual(r_pv.status_code, 200)
        self.assertIn("多用白描和短句", r_pv.json()["static_text"])
        self.assertIn("你好", r_pv.json()["dynamic_text"])

        # 导出
        r_exp = client.get(f"/api/theater/presets/{pid}/export")
        self.assertEqual(r_exp.status_code, 200)
        self.assertEqual(r_exp.json()["name"], "测试文风预设")

        # 正则拒绝 HTML 美化
        r_bad = client.post("/api/theater/regex-rules", json={
            "name": "bad", "find_regex": "/x/", "replace_string": "<script>alert(1)</script>", "markdown_only": True
        })
        self.assertEqual(r_bad.status_code, 400)

        # 删除预设级联清理 model_defaults 和 preset_id 关联正则
        r_del = client.delete(f"/api/theater/presets/{pid}")
        self.assertEqual(r_del.status_code, 200)
        self.assertEqual(client.get("/api/theater/presets").json()["model_defaults"], {})
        self.assertEqual(client.get("/api/theater/regex-rules").json()["rules"], [])

    async def test_dialogue_uses_model_default_override_disable_and_cache_split(self):
        from routes import theater_presets as preset_routes

        preset = tp.normalize_preset({
            "name": "缓存文风",
            "prompts": [
                {"identifier": "s1", "name": "静态", "role": "system", "enabled": True, "content": "静态文风：{{char}}对{{user}}简洁回答"},
                {"identifier": "d1", "name": "动态", "role": "system", "enabled": True, "content": "本轮日期：{{date}}，上句：{{lastUserMessage}}"},
            ],
        })
        other = tp.normalize_preset({
            "name": "另一套",
            "prompts": [{"identifier": "o1", "name": "o1", "role": "system", "enabled": True, "content": "另一套文风"}],
        })
        tp.save_store({
            "presets": [preset, other],
            "model_defaults": {"m1": preset["id"]},
            "regex_rules": [
                {
                    "id": "rx_p", "name": "出站清洗", "find_regex": "/\\(私密\\)/g",
                    "replace_string": "", "trim_strings": [], "placement": [1],
                    "disabled": False, "markdown_only": False, "prompt_only": True,
                    "min_depth": None, "max_depth": None, "scope": "global", "preset_id": "",
                },
                {
                    "id": "rx_d", "name": "仅显示", "find_regex": "/你好/g",
                    "replace_string": "嗨", "trim_strings": [], "placement": [1],
                    "disabled": False, "markdown_only": True, "prompt_only": False,
                    "min_depth": None, "max_depth": None, "scope": "global", "preset_id": "",
                },
            ],
        })

        persona = await self.route.create_persona(self.route.PersonaCreate(name="白鸦", persona="冷静信使"))
        conv = await self.route.create_conversation(self.route.ConvCreate(title="t", persona_id=persona["id"], model="m1"))

        # 1) 跟随模型默认
        await self._drain(await self.route.send_message(conv["id"], self.route.MsgCreate(content="你好(私密)")))
        hist = self.histories[-1]
        sys_msgs = [m["content"] for m in hist if m.get("role") == "system"]
        self.assertTrue(sys_msgs[0].startswith("[角色设定]"))
        self.assertIn("静态文风：白鸦对Stacy简洁回答", sys_msgs[1])
        last_user = [m for m in hist if m.get("role") == "user"][-1]["content"]
        self.assertIn("[本轮文风与写作指引]", last_user)
        self.assertNotIn("(私密)", last_user)      # prompt_only 生效
        self.assertIn("你好", last_user)            # markdown_only 不影响出站

        # 数据库存的仍是用户原文
        saved_msgs = await self.route.list_messages(conv["id"], limit=50, before=None)
        self.assertEqual(saved_msgs[0]["content"], "你好(私密)")

        # 2) 重新生成也走同一预设，且覆盖切换另一套预设
        ai_msg_id = saved_msgs[-1]["id"]
        await self.route.update_conversation(conv["id"], self.route.ConvUpdate(preset_id=other["id"]))
        await self._drain(await self.route.regenerate_message(
            conv["id"],
            self.route.TheaterRegenerateRequest(message_id=ai_msg_id, model="m1", persona_id=persona["id"]),
        ))
        self.assertIn("另一套文风", "\n".join(m["content"] for m in self.histories[-1] if m.get("role") == "system"))

        # 3) 明确停用预设 ("__none__")
        await self.route.update_conversation(conv["id"], self.route.ConvUpdate(preset_id=tp.PRESET_DISABLED_SENTINEL))
        await self._drain(await self.route.send_message(conv["id"], self.route.MsgCreate(content="第二句")))
        all_text = "\n".join(m["content"] for m in self.histories[-1])
        self.assertNotIn("静态文风", all_text)
        self.assertNotIn("另一套文风", all_text)

    async def test_legacy_schema_without_preset_id_column(self):
        from fastapi import HTTPException
        import database

        conn = sqlite3.connect(self.root / "chat.db")
        conn.executescript("DROP TABLE theater_messages; DROP TABLE theater_conversations;\n" + LEGACY_SCHEMA_NO_PRESET)
        conn.commit()
        conn.close()

        conv = await self.route.create_conversation(self.route.ConvCreate(title="legacy", persona_id="", model="m1"))
        self.assertEqual(conv["preset_id"], "")
        listed = await self.route.list_conversations()
        self.assertEqual(listed[0]["preset_id"], "")

        # 非预设字段更新与发送消息照常可用
        await self.route.update_conversation(conv["id"], self.route.ConvUpdate(title="legacy-renamed"))
        listed = await self.route.list_conversations()
        self.assertEqual(listed[0]["title"], "legacy-renamed")
        events = await self._drain(await self.route.send_message(conv["id"], self.route.MsgCreate(content="hi")))
        self.assertTrue(any(e.get("type") == "start" for e in events))

        # 显式传入 preset_id（包括停用哨兵）在缺列老库上必须明确报错 503，绝不静默丢弃或谎报已保存
        for bad_preset in ("pr_any", tp.PRESET_DISABLED_SENTINEL):
            with self.assertRaises(HTTPException) as ctx_create:
                await self.route.create_conversation(
                    self.route.ConvCreate(title="bad", persona_id="", model="m1", preset_id=bad_preset)
                )
            self.assertEqual(ctx_create.exception.status_code, 503)

            with self.assertRaises(HTTPException) as ctx_update:
                await self.route.update_conversation(
                    conv["id"], self.route.ConvUpdate(title="should-not-save", preset_id=bad_preset)
                )
            self.assertEqual(ctx_update.exception.status_code, 503)

        listed_after_fail = await self.route.list_conversations()
        self.assertEqual(len(listed_after_fail), 1)
        self.assertEqual(listed_after_fail[0]["title"], "legacy-renamed")
        self.assertEqual(listed_after_fail[0]["preset_id"], "")

        # 执行 init_db() 真实补齐 preset_id 列后，显式预设保存与重读恢复正常
        await database.init_db()
        await self.route.update_conversation(conv["id"], self.route.ConvUpdate(preset_id="pr_any"))
        listed_migrated = await self.route.list_conversations()
        self.assertEqual(listed_migrated[0]["preset_id"], "pr_any")

    async def test_ecma262_replacement_semantics_and_regex_safety_budgets(self):
        # 1. ECMA-262 捕获组替换语义矩阵（与前端 JS 原生 String.replace 对齐）
        cases = [
            ("12", {"find_regex": "/(12)/g", "replace_string": "$10"}, "120"),
            ("12", {"find_regex": "/(12)/g", "replace_string": "$01"}, "12"),
            ("12", {"find_regex": "/(12)/g", "replace_string": "$0"}, "$0"),
            ("12", {"find_regex": "/(12)/g", "replace_string": "$00"}, "$00"),
            ("12", {"find_regex": "/(12)/g", "replace_string": "$2"}, "$2"),
            ("12", {"find_regex": "/(12)/g", "replace_string": "$20"}, "$20"),
            ("12", {"find_regex": "/(12)(x)?/g", "replace_string": "[$2|$20]"}, "[|0]"),
            (
                "abcdefghij",
                {"find_regex": "/(a)(b)(c)(d)(e)(f)(g)(h)(i)(j)/g", "replace_string": "$10-$01"},
                "j-a",
            ),
            ("12", {"find_regex": "/(12)/g", "replace_string": "$$10"}, "$10"),
            ("价格$1", {"find_regex": "/价格(\\$1)/g", "replace_string": "【{{match}}|$1】"}, "【价格$1|$1】"),
            ("ab", {"find_regex": "/b*/g", "replace_string": "X"}, "XaXX"),
        ]
        for text, rule, expected in cases:
            with self.subTest(text=text, rule=rule):
                self.assertEqual(tp.apply_single_regex(text, rule), expected)

        # 2. 高风险回溯与不支持语法拦截，正常清洗正则放行
        for bad_pat in ("/(a+)+/", "/(a|aa)+/", "/([a-z]+)*$/", r"/(a)\1/", "/a{5000}/", "/.*.*/"):
            self.assertIsNotNone(tp.check_regex_safety(bad_pat), msg=bad_pat)
            rule, reason = tp.normalize_regex_rule({"name": "bad", "find_regex": bad_pat, "replace_string": "x"})
            self.assertIsNone(rule)
            self.assertTrue(reason)

        for good_pat in (r"/<thinking>[\s\S]*?<\/thinking>/gi", "/(foo|bar)+/g", '/“([^”]+)”/g'):
            self.assertIsNone(tp.check_regex_safety(good_pat), msg=good_pat)

        # 3. 执行预算：替换次数上限、输出长度上限与整轮时间预算超限安全跳过并回退原文
        many_text = "a" * 600
        res_rep = tp.apply_single_regex_with_meta(
            many_text,
            {"find_regex": "/a/g", "replace_string": "b"},
            max_replacements=100,
        )
        self.assertTrue(res_rep["skipped"])
        self.assertEqual(res_rep["output"], many_text)

        res_out = tp.apply_single_regex_with_meta(
            "aaaa",
            {"find_regex": "/a/g", "replace_string": "X" * 50},
            max_output_chars=120,
        )
        self.assertTrue(res_out["skipped"])
        self.assertEqual(res_out["output"], "aaaa")

        res_time = tp.apply_single_regex_with_meta(
            "a" * 50,
            {"find_regex": "/a/g", "replace_string": "b"},
            time_budget_ms=-1.0,
        )
        self.assertTrue(res_time["skipped"])
        self.assertEqual(res_time["output"], "a" * 50)

        msgs = [{"role": "user", "content": "你好"}]
        rules = [{"id": "r_ round", "find_regex": "/你好/g", "replace_string": "嗨", "placement": [1], "prompt_only": True}]
        out_msgs = tp.apply_prompt_regex(msgs, rules, round_budget_ms=-1.0)
        self.assertEqual(out_msgs[0]["content"], "你好")

        # 4. PikeVM 匹配内真截止：受控时钟每步/每字递增 1ms，50ms 预算必须在扫完 2000 字前提前中止并回退原文
        import time
        from theater_regex_engine import compile_pike_regex

        clock_ticks = 0

        def fake_clock() -> float:
            nonlocal clock_ticks
            clock_ticks += 1
            return clock_ticks * 0.001

        long_benign = ("x" * 2000) + "hello"
        res_mid_deadline = tp.apply_single_regex_with_meta(
            long_benign,
            {"find_regex": "/hello/g", "replace_string": "world"},
            time_budget_ms=50.0,
            clock=fake_clock,
        )
        self.assertTrue(res_mid_deadline["skipped"])
        self.assertEqual(res_mid_deadline["output"], long_benign)
        self.assertLess(clock_ticks, 200)

        # 5. PikeVM 步数预算同样在匹配中途截断并保留原文
        res_step_abort = tp.apply_single_regex_with_meta(
            long_benign,
            {"find_regex": "/hello/g", "replace_string": "world"},
            max_steps=100,
        )
        self.assertTrue(res_step_abort["skipped"])
        self.assertEqual(res_step_abort["output"], long_benign)

        # 6. 线性时间复杂性验证：直接跑经典指数级回溯模式 /(a+)+b/ 于 3000 个 'a'+'c' 上不得卡顿，且支持前瞻、拒绝后行断言
        evil_re, _ = compile_pike_regex("/(a+)+b/")
        t0 = time.perf_counter()
        self.assertIsNone(evil_re.search(("a" * 3000) + "c"))
        self.assertLess(time.perf_counter() - t0, 0.35)
        self.assertEqual(
            tp.apply_single_regex("foobar bar", {"find_regex": "/(?<=foo)bar/g", "replace_string": "baz"}),
            "foobar bar",
        )
        self.assertIsNotNone(tp.check_regex_safety("/(?<=foo)bar/"))
        self.assertEqual(
            tp.apply_single_regex("foo bar", {"find_regex": "/(?!foo)b[a-z]+/g", "replace_string": "X"}),
            "foo X",
        )

        # 7. 无上限前瞻被拒绝，有界前瞻严格保持线性时间复杂度
        self.assertIsNotNone(tp.check_regex_safety("/(?=x+END)./"))
        bounded_re, _ = compile_pike_regex("/(?=x{1,16}END)./")
        steps_1k = bounded_re.run_search("x" * 1000, max_steps=None, clock=lambda: 0.0)[1]
        steps_2k = bounded_re.run_search("x" * 2000, max_steps=None, clock=lambda: 0.0)[1]
        steps_4k = bounded_re.run_search("x" * 4000, max_steps=None, clock=lambda: 0.0)[1]
        self.assertLess(steps_4k, 2.05 * steps_2k)
        self.assertLess(steps_2k, 2.05 * steps_1k)

        # 8. ECMA-262 重复捕获清零与 Unicode 代理对对照一致性
        parity_cases = [
            ("aba", "/(a(b)?)+/", "<$2>", "<>"),
            ("ab", "/(a(b)?)+/", "<$2>", "<b>"),
            ("a", "/(a?)*/", "<$1>", "<a>"),
            ("a", "/(a?){1,2}/", "<$1>", "<a>"),
            ("a", "/(a?){2}/", "<$1>", "<>"),
            ("ab", "/(?:(a)|(b))+/", "$1|$2", "|b"),
            ("😀", "/./gu", "X", "X"),
            ("a😀b", "/a.b/u", "OK", "OK"),
            ("😀", r"/\ud83d\ude00/u", "X", "X"),
            ("😀", r"/[\ud83d\ude00]/u", "X", "X"),
            ("😀", r"/(?=\ud83d\ude00)./u", "X", "X"),
        ]
        for raw_txt, pat, repl, expected in parity_cases:
            out_meta = tp.apply_single_regex_with_meta(raw_txt, {"find_regex": pat, "replace_string": repl})
            self.assertFalse(out_meta["skipped"], msg=f"unexpected skip for {pat}: {out_meta}")
            self.assertEqual(out_meta["output"], expected, msg=f"parity mismatch for {pat} on {raw_txt!r}")

    async def test_novel_prose_uses_preset_while_auxiliary_calls_do_not(self):
        import theater_studio as studio
        import theater_planning as planning

        preset = tp.normalize_preset({
            "name": "小说白描",
            "prompts": [{"identifier": "s", "name": "s", "role": "system", "enabled": True, "content": "NOVEL_STYLE_TOKEN"}],
        })
        tp.save_store({"presets": [preset], "model_defaults": {"m1": preset["id"]}, "regex_rules": []})
        persona = await self.route.create_persona(self.route.PersonaCreate(name="岚", persona="作者人设"))
        conv = await self.route.create_conversation(self.route.ConvCreate(title="小说测试", persona_id=persona["id"], model="m1"))
        cid = conv["id"]

        await studio.put_book(cid, studio.BookPatch(mode="novel", premise="开头", outline="大纲", consensus="共识"))
        await studio.change(cid, phase="writing")
        chapter = await studio.save({
            "id": studio.uid("nc_"), "kind": "chapter", "conv_id": cid, "number": 1,
            "title": "第一章", "plan": "见面", "content": "", "status": "planned",
            "revision": 1, "summary": "", "images": [], "versions": [], "audio": None,
        })

        prompts_seen = []

        async def fake_generate_text(conv_id, prompt, on_chunk=None, **kw):
            prompts_seen.append(prompt)
            if "返回JSON" in prompt:
                return json.dumps({"scenes": []})
            if "600字以内" in prompt:
                return "第一章摘要"
            if on_chunk:
                await on_chunk("正文内容。")
            return "正文内容。"

        with patch.object(studio, "generate_text", side_effect=fake_generate_text):
            await studio.write_chapter(chapter["id"], "")
        # write_chapter 包含文风预设；summarize / illustrate 不包含
        self.assertGreaterEqual(len(prompts_seen), 2)
        self.assertIn("NOVEL_STYLE_TOKEN", prompts_seen[0])
        for aux_prompt in prompts_seen[1:]:
            self.assertNotIn("NOVEL_STYLE_TOKEN", aux_prompt)

        # 大纲规划也不包含文风预设
        doc = await planning.discussion(cid)
        await studio.change(doc["id"], messages=[{"id": "t1", "role": "user", "content": "写个温柔故事"}])
        outline_prompts = []

        async def fake_outline_gen(conv_id, prompt, on_chunk=None, **kw):
            outline_prompts.append(prompt)
            return json.dumps({"consensus": "共识", "outline": "大纲", "chapters": [{"title": "一", "plan": "开始"}]})

        with patch.object(studio, "generate_text", side_effect=fake_outline_gen):
            await planning.make_outline(cid)
        self.assertTrue(outline_prompts)
        self.assertNotIn("NOVEL_STYLE_TOKEN", outline_prompts[0])


if __name__ == "__main__":
    unittest.main()
