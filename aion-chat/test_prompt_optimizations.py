import time
import unittest
from unittest.mock import AsyncMock, patch

import capabilities
import expressive_voice
from context_blocks import CTX_ABILITY, CTX_TRANSCRIPT
from database import get_db, init_db
from routes import chat as chat_routes
from routes import chatroom as chatroom_routes


class PromptOptimizationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await init_db()

    def test_cli_file_storage_defaults_disabled(self):
        item = next(d for d in capabilities.CAPABILITY_DEFS if d.key == "cli_file_storage")
        self.assertFalse(item.default_enabled)

    def test_format_ability_block_only_cites_enabled_examples(self):
        block = capabilities.format_ability_block(
            [
                "[WEATHER:城市名] — 查询国内天气",
                "[内心戏] — [心里嘀咕：xxx]",
            ]
        )
        self.assertIn("[WEATHER:城市名]", block)
        self.assertNotIn("[CAM_CHECK]", block)
        self.assertNotIn("[查看动态:n]", block)
        self.assertIn("联网查询等动作", block)
        self.assertNotIn("点歌", block)
        self.assertNotIn("生图", block)
        self.assertIn("不要模仿或输出任何 <meta> 标签", block)

    def test_expressive_voice_prompt_allows_chinese_and_english(self):
        self.assertIn("中英文皆可", expressive_voice.PROMPT_ELEVENLABS)
        self.assertIn("[sighs]", expressive_voice.PROMPT_ELEVENLABS)
        self.assertNotIn("优先用英语", expressive_voice.PROMPT_ELEVENLABS)
        self.assertNotIn("soft moan", expressive_voice.PROMPT_ELEVENLABS)

    def test_each_expressive_voice_line_gets_its_own_prompt(self):
        with patch.dict(expressive_voice.SETTINGS, {"expressive_voice_provider": "elevenlabs"}):
            self.assertEqual(expressive_voice.prompt(), expressive_voice.PROMPT_ELEVENLABS)
        with patch.dict(expressive_voice.SETTINGS, {"expressive_voice_provider": "minimax"}):
            self.assertEqual(expressive_voice.prompt(), expressive_voice.PROMPT_MINIMAX)
        # MiniMax 那条必须教圆括号语气词，否则模型写的指导会被丢掉
        self.assertIn("(sighs)", expressive_voice.PROMPT_MINIMAX)
        self.assertNotIn("[breathy]", expressive_voice.PROMPT_MINIMAX)

    async def test_capability_items_trimmed_and_neutralized(self):
        with (
            patch.object(capabilities, "is_capability_enabled", return_value=True),
            patch.object(capabilities, "_is_web_search_available", return_value=True),
            patch("chatroom.get_chatroom_names", return_value=("小主人", "汐", "墨")),
        ):
            items_aion = await capabilities.build_capability_prompt_items("小主人", who="aion")
            items_connor = await capabilities.build_capability_prompt_items("小主人", who="connor")

        joined_aion = "\n".join(items_aion)
        joined_connor = "\n".join(items_connor)
        self.assertIn("[WEB_SEARCH:最新金价|fresh]", joined_aion)
        self.assertIn("[WEB_EXTRACT:完整URL]", joined_aion)
        self.assertIn("一轮最多 3 条", joined_aion)
        self.assertNotIn("今天北京天气", joined_aion)
        self.assertIn("「汐的房间」", joined_aion)
        self.assertIn("「墨的房间」", joined_connor)
        self.assertNotIn("岚的房间", joined_aion)
        self.assertNotIn("Lumi", joined_connor)
        self.assertIn("根据上下文", joined_aion)
        self.assertIn("不要固定", joined_aion)
        self.assertNotIn("过敏药", joined_aion)
        self.assertNotIn("开思亭", joined_aion)

    async def test_private_weather_followup_injects_full_context_and_labeled_history(self):
        now = time.time()
        async with get_db() as db:
            await db.execute(
                "INSERT INTO conversations (id, title, model, created_at, updated_at) VALUES (?,?,?,?,?)",
                ("conv_weather_test", "私聊", "test-model", now, now),
            )
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
                ("msg_u1", "conv_weather_test", "user", "帮我看看东京天气", now - 2, "[]"),
            )
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
                ("msg_a1", "conv_weather_test", "assistant", "[WEATHER:东京]", now - 1, "[]"),
            )
            await db.commit()

        captured = []

        async def fake_stream(messages, model_key, _meta=None, **_kwargs):
            captured.extend(messages)
            yield "东京那边还没查到。"

        with (
            patch.object(chat_routes, "query_amap_weather_for_cities", new=AsyncMock(return_value="未查到")),
            patch.object(chat_routes, "load_worldbook", return_value={"ai_name": "Aion", "user_name": "测试用户"}),
            patch.object(chat_routes, "load_codex_custom_instructions", return_value=""),
            patch.object(capabilities, "is_capability_enabled", return_value=True),
            patch.object(capabilities, "_is_web_search_available", return_value=True),
            patch.object(capabilities, "_is_weather_search_available", return_value=True),
            patch.object(chat_routes.manager, "any_tts_enabled", return_value=False),
            patch.object(chat_routes.manager, "broadcast", new=AsyncMock()),
            patch.object(chat_routes, "export_conversation", new=AsyncMock()),
            patch("schedule._process_background_reply_commands", new=AsyncMock(side_effect=lambda t, **_kw: t)),
            patch.object(chat_routes, "stream_ai", new=fake_stream),
        ):
            await chat_routes.perform_weather_check("conv_weather_test", "test-model", ["东京"])

        ability_msgs = [m for m in captured if m.get("_ctx") == CTX_ABILITY]
        transcript_msgs = [m for m in captured if m.get("_ctx") == CTX_TRANSCRIPT]
        self.assertTrue(any("[系统能力]" in m["content"] and "[WEB_SEARCH:" in m["content"] for m in ability_msgs))
        self.assertFalse(any("[WEATHER:城市名]" in m["content"] for m in ability_msgs))
        self.assertTrue(any("历史消息 - 测试用户：帮我看看东京天气" in m["content"] and "[私聊]" in m["content"] for m in transcript_msgs))
        self.assertTrue(any("历史消息 - Aion：[WEATHER:东京]" in m["content"] for m in transcript_msgs))
        self.assertTrue(any("[历史记录说明]" in m["content"] for m in transcript_msgs))

    async def test_chatroom_connor_activity_followup_keeps_persona_abilities_and_transcript_note(self):
        captured = []

        async def fake_connor_stream(messages, model_key, _meta=None):
            captured.extend(messages)
            yield "刚看你忙完。"

        sample_msgs = [
            {"id": "cm1", "sender": "user", "content": "我在写东西", "created_at": time.time() - 5},
        ]
        with (
            patch("activity.get_activity_summary_for_prompt", return_value="正在编辑文档"),
            patch("chatroom._read_connor_persona", return_value="CONNOR_TEST_PERSONA"),
            patch("config.load_worldbook", return_value={"ai_name": "Aion", "user_name": "测试用户"}),
            patch.object(capabilities, "is_capability_enabled", return_value=True),
            patch.object(capabilities, "_is_web_search_available", return_value=True),
            patch.object(chatroom_routes, "_load_room_and_messages", new=AsyncMock(return_value=({"id": "r1"}, sample_msgs))),
            patch.object(chatroom_routes, "_stream_connor_model", new=fake_connor_stream),
            patch.object(chatroom_routes, "_save_msg", new=AsyncMock()),
            patch("schedule._process_background_reply_commands", new=AsyncMock(side_effect=lambda t, **_kw: t)),
        ):
            await chatroom_routes._chatroom_activity_check("r1", "connor", "test-model", 3)

        self.assertTrue(any("CONNOR_TEST_PERSONA" in str(m.get("content") or "") for m in captured))
        ability_msgs = [m for m in captured if m.get("_ctx") == CTX_ABILITY]
        self.assertTrue(any("[系统能力]" in m["content"] for m in ability_msgs))
        self.assertFalse(any("[查看动态:n]" in m["content"] for m in ability_msgs))
        self.assertTrue(any(m.get("_ctx") == CTX_TRANSCRIPT and "[历史记录说明]" in m["content"] for m in captured))


if __name__ == "__main__":
    unittest.main()
