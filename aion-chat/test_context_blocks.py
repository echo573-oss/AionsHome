"""上下文构建与模型注入的回归测试。

覆盖统一上下文结构（人设与规则 / 能力 / 运行时状态 / 记忆 / 外部资料 / 真实对话），
各模型线路的指令通道与资料通道渲染，以及主私聊、聊天室、娱乐室三条路径不再注入
"user(配置) + assistant(收到，我会…)" 这种伪对话。
"""
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import ai_providers
import chatroom
import context_builder
from context_blocks import (
    CACHE_LAYOUT_TAIL_ANCHOR,
    CTX_ABILITY,
    CTX_EXTERNAL,
    CTX_MEMORY,
    CTX_PERSONA,
    CTX_RULES,
    CTX_RUNTIME,
    CTX_TRANSCRIPT,
    DATA_NOTICE,
    LATEST_MESSAGE_CLOSE_TAG,
    LATEST_MESSAGE_OPEN_TAG,
    ContextSegment,
    apply_prompt_cache_layout,
    clear_timeline_cache_anchors,
    context_message,
    insert_context_message,
    split_context_messages,
    timeline_turn_fingerprint,
)
from context_builder import split_memory_blocks


ROOT = Path(__file__).resolve().parent

WORLD = {
    "ai_name": "Sol", "user_name": "Mira",
    "ai_persona": "AI persona", "user_persona": "User profile",
    "system_prompt": "Creative rules",
}

# 这些话术是旧版伪对话注入留下的痕迹，目标路径里不该再出现
LEGACY_ACK_PHRASES = (
    "收到，我会",
    "好的，需要时我会使用这些指令",
    "明白了，我会",
    "收到，我会在合适的时候自然提及",
    "收到，我了解当前的游戏状况了",
    "收到，我参考这些记忆",
    "收到，我了解最近的对话内容了",
    "收到，我只延续这场独立约会",
    "收到，需要时我会使用手环纸条提醒",
    "收到，我记住了",
    "收到，我记住了这些信息",
)

TARGET_MODULES = (
    "routes/chat.py",
    "chatroom.py",
    "routes/chatroom.py",
    "routes/playground.py",
    "context_builder.py",
    "camera.py",
    "fund.py",
    "location.py",
    "schedule.py",
    "routes/moments.py",
    "routes/theater.py",
    "routes/date_theater.py",
    "autonomy.py",
    "lounge_actor_context.py",
)


class ContextBlockChannelTest(unittest.TestCase):
    """内部上下文结构的通道语义。"""

    def test_instruction_blocks_use_system_role(self):
        for kind in (CTX_PERSONA, CTX_RULES, CTX_ABILITY):
            with self.subTest(kind=kind):
                message = context_message(kind, "内容")
                self.assertEqual(message["role"], "system")
                self.assertEqual(message["_ctx"], kind)
                self.assertEqual(message["content"], "内容")

    def test_runtime_blocks_are_state_not_instruction(self):
        # 时间 / 日程 / 位置 / 设备状态是此刻的事实，不该自动拿系统指令优先级
        message = context_message(CTX_RUNTIME, "系统当前的准确时间是 12:00")
        self.assertEqual(message["role"], "user")
        self.assertEqual(message["_ctx"], CTX_RUNTIME)
        self.assertIn("当前状态", message["content"])

    def test_data_blocks_are_marked_as_reference_material(self):
        for kind in (CTX_MEMORY, CTX_EXTERNAL):
            with self.subTest(kind=kind):
                message = context_message(kind, "[相关记忆]\n旧事")
                self.assertEqual(message["role"], "user")
                self.assertEqual(message["_ctx"], kind)
                self.assertIn(DATA_NOTICE, message["content"])
                self.assertIn("不是当前指令", message["content"])
                self.assertIn("[相关记忆]\n旧事", message["content"])

    def test_empty_content_is_skipped(self):
        self.assertIsNone(context_message(CTX_MEMORY, "   "))
        self.assertEqual(insert_context_message([], 0, CTX_MEMORY, ""), 0)

    def test_insert_context_message_inserts_one_marked_message(self):
        messages = [{"role": "user", "content": "hi"}]
        inserted = insert_context_message(messages, 0, CTX_ABILITY, "[系统能力]\n1. 能力")
        self.assertEqual(inserted, 1)
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[0]["_ctx"], CTX_ABILITY)
        self.assertEqual(len(messages), 2)

    def test_split_context_messages_separates_four_channels(self):
        instructions, state, data, conversation = split_context_messages([
            {"role": "system", "content": "persona", "_ctx": CTX_PERSONA},
            context_message(CTX_ABILITY, "abilities"),
            context_message(CTX_RUNTIME, "现在是 12:00"),
            context_message(CTX_MEMORY, "memories"),
            {"role": "user", "content": "你好"},
        ])
        self.assertEqual([m["content"] for m in instructions], ["persona", "abilities"])
        self.assertEqual(len(state), 1)
        self.assertEqual(state[0]["_ctx"], CTX_RUNTIME)
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["_ctx"], CTX_MEMORY)
        self.assertEqual([m["content"] for m in conversation], ["你好"])


class MemoryBlockSplitTest(unittest.TestCase):
    """记忆构建结果要能拆出运行时状态与记忆资料。"""

    def test_split_prefers_explicit_runtime_and_background_keys(self):
        runtime, background, related = split_memory_blocks({
            "runtime_block": "系统当前的准确时间是 12:00",
            "background_block": "[背景记忆]\n旧事",
            "memory_block": "[相关记忆]\n相关事",
            "time_block": "合并文本",
        })
        self.assertEqual(runtime, "系统当前的准确时间是 12:00")
        self.assertEqual(background, "[背景记忆]\n旧事")
        self.assertEqual(related, "[相关记忆]\n相关事")

    def test_split_falls_back_to_legacy_combined_time_block(self):
        runtime, background, related = split_memory_blocks({
            "time_block": "系统当前的准确时间是 12:00\n\n[背景记忆]\n旧事",
            "memory_block": "[相关记忆]\n相关事",
        })
        self.assertEqual(runtime, "系统当前的准确时间是 12:00")
        self.assertEqual(background, "[背景记忆]\n旧事")
        self.assertEqual(related, "[相关记忆]\n相关事")

    def test_split_handles_time_block_without_background(self):
        runtime, background, related = split_memory_blocks({
            "time_block": "系统当前的准确时间是 12:00",
            "memory_block": "",
        })
        self.assertEqual(runtime, "系统当前的准确时间是 12:00")
        self.assertEqual(background, "")
        self.assertEqual(related, "")


class CliPromptRenderingTest(unittest.TestCase):
    """CLI 线路（Gemini CLI / Codex CLI / Antigravity CLI）共用同一套渲染。"""

    def test_instructions_and_reference_data_use_separate_sections(self):
        prompt = ai_providers._build_cli_prompt([
            {"role": "system", "content": "persona", "_ctx": CTX_PERSONA},
            context_message(CTX_ABILITY, "abilities"),
            context_message(CTX_MEMORY, "[相关记忆]\n旧事"),
            {"role": "user", "content": "你好"},
        ])
        instruction_part, _, data_part = prompt.partition("[Reference Data]")
        self.assertIn("[System Instruction]\npersona", instruction_part)
        self.assertIn("abilities", instruction_part)
        self.assertNotIn("[相关记忆]", instruction_part)
        self.assertIn("[Reference Data]\n", prompt)
        self.assertIn("[相关记忆]\n旧事", data_part)
        self.assertIn(DATA_NOTICE, data_part)
        self.assertIn("[User]\n你好", prompt)
        self.assertTrue(prompt.rstrip().endswith("[Assistant]"))

    def test_channel_notice_appears_once_per_channel(self):
        """同一通道有多条消息时，通道说明头只保留一次。

        context_message() 给每条通道消息都加一遍说明头；日程、位置、设备
        状态各一条时，CLI prompt 里就会连着出现三遍 [当前状态]。同理，
        资料通道的近期生活、背景记忆、相关记忆会带三遍 [参考资料]。
        """
        prompt = ai_providers._build_cli_prompt([
            {"role": "system", "content": "persona", "_ctx": CTX_PERSONA},
            context_message(CTX_RUNTIME, "【设备当前状态】\n电脑：刚刚有键鼠输入。"),
            context_message(CTX_RUNTIME, "【位置信息】\n在家。"),
            context_message(CTX_RUNTIME, "系统当前的准确时间是 12:00"),
            context_message(CTX_EXTERNAL, "近期生活与待办。"),
            context_message(CTX_MEMORY, "[背景记忆]\n旧事"),
            context_message(CTX_MEMORY, "[相关记忆]\n相关事"),
            {"role": "user", "content": "你好"},
        ])
        self.assertEqual(1, prompt.count("[当前状态]"))
        self.assertEqual(1, prompt.count("[参考资料]"))
        # 正文一条都不能少
        self.assertIn("【设备当前状态】\n电脑：刚刚有键鼠输入。", prompt)
        self.assertIn("【位置信息】\n在家。", prompt)
        self.assertIn("系统当前的准确时间是 12:00", prompt)
        self.assertIn("近期生活与待办。", prompt)
        self.assertIn("[背景记忆]\n旧事", prompt)
        self.assertIn("[相关记忆]\n相关事", prompt)

    def test_reference_data_section_is_omitted_without_data(self):
        prompt = ai_providers._build_cli_prompt([
            {"role": "system", "content": "persona"},
            {"role": "user", "content": "你好"},
        ])
        self.assertNotIn("[Reference Data]", prompt)
        self.assertIn("[System Instruction]\npersona", prompt)

    def test_adapter_no_longer_guesses_fake_acknowledgements(self):
        # 旧实现靠固定话术反推伪回执；上下文全部带显式标记后，适配层不再猜
        prompt = ai_providers._build_cli_prompt([
            {"role": "user", "content": "abilities"},
            {"role": "assistant", "content": "好的，需要时我会使用这些指令。"},
            {"role": "user", "content": "你好"},
        ])
        self.assertNotIn("[System Instruction]", prompt)
        self.assertIn("[User]\nabilities", prompt)
        self.assertIn("[Assistant]\n好的，需要时我会使用这些指令。", prompt)
        self.assertIn("[User]\n你好", prompt)

    def test_real_assistant_history_is_not_collapsed(self):
        prompt = ai_providers._build_cli_prompt([
            {"role": "system", "content": "persona"},
            {"role": "user", "content": "你好"},
            {"role": "assistant", "content": "在的。"},
        ])
        self.assertIn("[Assistant]\n在的。", prompt)


class ApiChannelTest(unittest.TestCase):
    """API 线路：系统指令进 systemInstruction，记忆留在会话内容里。"""

    def test_gemini_keeps_memory_out_of_system_instruction(self):
        messages = [
            {"role": "system", "content": "persona", "_ctx": CTX_PERSONA},
            context_message(CTX_MEMORY, "[相关记忆]\n旧事"),
            {"role": "user", "content": "你好"},
        ]
        system_parts = [
            {"text": m["content"]} for m in messages
            if m["role"] == "system" and m.get("content")
        ]
        self.assertEqual(system_parts, [{"text": "persona"}])
        contents = ai_providers.build_gemini_contents(messages)
        self.assertEqual([c["role"] for c in contents], ["user", "user"])
        self.assertIn("旧事", contents[0]["parts"][0]["text"])

    def test_openai_compatible_roles_stay_system_before_user(self):
        messages = [
            {"role": "system", "content": "persona", "_ctx": CTX_PERSONA},
            context_message(CTX_ABILITY, "abilities"),
            context_message(CTX_MEMORY, "[相关记忆]\n旧事"),
            {"role": "user", "content": "你好"},
        ]
        built = ai_providers.build_multimodal_messages(messages)
        roles = [m["role"] for m in built]
        self.assertEqual(roles, ["system", "system", "user", "user"])
        self.assertEqual(roles, sorted(roles, key=lambda r: 0 if r == "system" else 1))


class PrivateChatContextTest(unittest.IsolatedAsyncioTestCase):
    """主私聊的上下文构建。"""

    async def _build(self, **overrides):
        from routes import chat as chat_routes

        segments = overrides.pop("segments", [
            ContextSegment(CTX_ABILITY, "[系统能力]\n1. 能力"),
            ContextSegment(CTX_EXTERNAL, "外部回忆"),
        ])
        with (
            patch.object(chat_routes, "build_context_segments", new=AsyncMock(return_value=segments)),
            patch.object(chat_routes, "build_play_prompt", return_value=overrides.pop("play_prompt", "")),
            patch.object(chat_routes, "build_health_summary", new=AsyncMock(return_value=overrides.pop("health", ""))),
        ):
            return await chat_routes._build_private_context_messages(
                user_name="Mira",
                ai_name="Sol",
                model_key="unit-model",
                conv_id=overrides.pop("conv_id", ""),
                query_text="你好",
            )

    async def test_no_fake_acknowledgement_messages(self):
        messages = await self._build(play_prompt="hidden-card", conv_id="conv-1")
        self.assertFalse([m for m in messages if m.get("role") == "assistant"])

    async def test_channels_are_ordered_instruction_then_state_then_data(self):
        messages = await self._build(play_prompt="hidden-card", conv_id="conv-1")
        kinds = [m["_ctx"] for m in messages]
        # 能力 → 玩法提示（规则）→ 运行时状态 → 外部资料
        # 时间线读法说明已挪到对话记录之前，由组装点插入，不在这里。
        self.assertEqual(kinds, [CTX_ABILITY, CTX_RULES, CTX_RUNTIME, CTX_EXTERNAL])
        roles = [m["role"] for m in messages]
        # 运行时状态是事实，走 user 角色；只有指令通道拿 system
        self.assertEqual(roles, ["system", "system", "user", "user"])

    async def test_ability_and_runtime_and_memory_are_all_present(self):
        messages = await self._build()
        text = "\n".join(m["content"] for m in messages)
        self.assertIn("[系统能力]\n1. 能力", text)
        self.assertIn("系统当前的准确时间是", text)
        self.assertIn("外部回忆", text)

    async def test_external_material_is_marked_as_data(self):
        messages = await self._build()
        external = next(m for m in messages if m["_ctx"] == CTX_EXTERNAL)
        self.assertIn(DATA_NOTICE, external["content"])
        self.assertEqual(external["role"], "user")


class ChatroomContextTest(unittest.IsolatedAsyncioTestCase):
    """聊天室（群聊与副角色私聊）的上下文构建。"""

    async def _build(self, builder, memory_result):
        with (
            patch.object(chatroom, "load_worldbook", return_value=WORLD),
            patch.object(chatroom, "get_chatroom_names", return_value=("Mira", "Sol", "Nova")),
            patch.object(chatroom, "_read_connor_persona", return_value="Companion persona"),
            patch.object(chatroom, "build_context_segments", AsyncMock(return_value=[
                ContextSegment(CTX_ABILITY, "[系统能力]\n1. 能力"),
                ContextSegment(CTX_EXTERNAL, "外部回忆"),
            ])),
            patch.object(chatroom, "append_intimacy_prompt"),
            patch.object(chatroom, "with_current_device_context", side_effect=lambda m, **kw: m),
            patch.object(chatroom, "fetch_merged_timeline", AsyncMock(return_value=[])),
            patch.object(chatroom, "build_memory_blocks", AsyncMock(return_value=memory_result)),
        ):
            return await builder("room", [])

    MEMORY = {
        "runtime_block": "系统当前的准确时间是 12:00",
        "background_block": "[背景记忆]\n旧事",
        "memory_block": "[相关记忆]\n相关事",
        "time_block": "系统当前的准确时间是 12:00\n\n[背景记忆]\n旧事",
        "digest_result": {},
    }

    async def test_all_three_builders_avoid_fake_dialogue(self):
        for builder in (
            chatroom.build_aion_group_context,
            chatroom.build_connor_group_context,
            chatroom.build_connor_1v1_context,
        ):
            with self.subTest(builder=builder.__name__):
                messages, _ = await self._build(builder, dict(self.MEMORY))
                self.assertFalse([m for m in messages if m.get("role") == "assistant"])

    async def test_system_instructions_always_precede_reference_material(self):
        for builder in (
            chatroom.build_aion_group_context,
            chatroom.build_connor_group_context,
            chatroom.build_connor_1v1_context,
        ):
            with self.subTest(builder=builder.__name__):
                messages, _ = await self._build(builder, dict(self.MEMORY))
                roles = [m["role"] for m in messages]
                # 指令通道拿 system 且排在最前；其余（状态 / 资料 / 时间线说明 / 对话）都是 user 侧。
                system_positions = [i for i, r in enumerate(roles) if r == "system"]
                self.assertTrue(system_positions)
                self.assertEqual(system_positions, list(range(len(system_positions))))
                # 时间线说明属于对话通道，不占 system 位
                note_messages = [m for m in messages if m.get("_ctx") == CTX_TRANSCRIPT]
                self.assertEqual(len(note_messages), 1)
                self.assertEqual(note_messages[0]["role"], "user")
                # 它必须排在最后一段对话内容之前
                self.assertEqual(roles[-1], "user")

    async def test_memory_and_abilities_survive_in_the_right_channel(self):
        messages, _ = await self._build(chatroom.build_aion_group_context, dict(self.MEMORY))
        text = "\n".join(m["content"] for m in messages)
        self.assertIn("[系统能力]\n1. 能力", text)
        self.assertIn("系统当前的准确时间是 12:00", text)
        self.assertIn("[背景记忆]\n旧事", text)
        self.assertIn("[相关记忆]\n相关事", text)
        memory_messages = [m for m in messages if m.get("_ctx") == CTX_MEMORY]
        self.assertEqual(len(memory_messages), 2)
        for message in memory_messages:
            self.assertEqual(message["role"], "user")
            self.assertIn(DATA_NOTICE, message["content"])

    async def test_persona_stays_a_system_message(self):
        messages, _ = await self._build(chatroom.build_aion_group_context, dict(self.MEMORY))
        persona = [m for m in messages if "AI persona" in m.get("content", "")]
        self.assertEqual(len(persona), 1)
        self.assertEqual(persona[0]["role"], "system")
        self.assertEqual(persona[0]["_ctx"], CTX_PERSONA)


class TranscriptOrderTest(unittest.IsolatedAsyncioTestCase):
    """真实对话的顺序不能被上下文重构打乱。"""

    async def test_timeline_keeps_original_order_and_is_last(self):
        merged = [
            {"sender": "user", "content": "第一条", "created_at": 1000.0, "attachments": "[]", "source": "group"},
            {"sender": "connor", "content": "第二条", "created_at": 2000.0, "attachments": "[]", "source": "group"},
            {"sender": "user", "content": "第三条", "created_at": 3000.0, "attachments": "[]", "source": "group"},
        ]
        with (
            patch.object(chatroom, "load_worldbook", return_value=WORLD),
            patch.object(chatroom, "get_chatroom_names", return_value=("Mira", "Sol", "Nova")),
            patch.object(chatroom, "_read_connor_persona", return_value="Companion persona"),
            patch.object(chatroom, "build_context_segments", AsyncMock(return_value=[
                ContextSegment(CTX_ABILITY, "[系统能力]\n1. 能力"),
            ])),
            patch.object(chatroom, "append_intimacy_prompt"),
            patch.object(chatroom, "with_current_device_context", side_effect=lambda m, **kw: m),
            patch.object(chatroom, "fetch_merged_timeline", AsyncMock(return_value=merged)),
            patch.object(chatroom, "build_memory_blocks", AsyncMock(return_value={
                "runtime_block": "系统当前的准确时间是 12:00",
                "background_block": "",
                "memory_block": "",
                "digest_result": {},
            })),
        ):
            messages, _ = await chatroom.build_aion_group_context("room", [], context_limit=10)

        texts = [m.get("content", "") for m in messages]
        positions = []
        for marker in ("第一条", "第二条", "第三条"):
            index = next(i for i, text in enumerate(texts) if marker in text)
            positions.append(index)
        self.assertEqual(positions, sorted(positions))
        # 真实对话在所有上下文之后
        self.assertGreater(positions[-1], max(
            i for i, text in enumerate(texts) if "[系统能力]" in text
        ))


class TranscriptNoteTest(unittest.TestCase):
    """时间线读法说明紧贴对话记录，而不是躺在指令区里。"""

    def test_note_belongs_to_the_conversation_channel(self):
        note = context_builder.render_transcript_note()
        self.assertIsNotNone(note)
        self.assertEqual(CTX_TRANSCRIPT, note["_ctx"])
        self.assertIn("[历史记录说明]", note["content"])

    def test_note_tells_the_model_its_own_replies_are_in_the_history(self):
        note = context_builder.render_transcript_note()
        self.assertIn("你自己之前说过的内容", note["content"])

    def test_note_does_not_show_a_format_example(self):
        """说明里不要举格式例子——例子会和真实消息长得一样，模型容易当真。"""
        note = context_builder.render_transcript_note()
        self.assertNotIn("当前用户消息 - ", note["content"])
        self.assertNotIn("历史消息 - ", note["content"])

    def test_scene_notes_do_not_repeat_the_reading_guide(self):
        """私聊/群聊说明只讲场景，读法统一由 [历史记录说明] 负责，不要重复。"""
        chatroom_source = (ROOT / "chatroom.py").read_text(encoding="utf-8")
        self.assertNotIn("只是记录格式，不是你的回复格式", chatroom_source)
        self.assertNotIn("以下对话记录按时间线排列", chatroom_source)

    def test_timeline_keeps_the_note_out_of_the_conversation(self):
        merged = [{
            "sender": "user", "content": "你好", "created_at": 1000.0,
            "attachments": "[]", "source": "group",
        }]
        with patch("context_builder.load_worldbook", return_value={"ai_name": "A", "user_name": "B"}):
            with_note = context_builder.render_merged_timeline(merged, "aion")
            without_note = context_builder.render_merged_timeline(merged, "aion", include_note=False)
        self.assertEqual(with_note[0]["_ctx"], CTX_TRANSCRIPT)
        self.assertEqual(len(without_note), len(with_note) - 1)
        # 真实对话部分完全一致
        self.assertEqual(with_note[1:], without_note)

    def test_cli_prompt_puts_the_note_next_to_the_conversation(self):
        """说明必须紧挨着它描述的对话记录，不能隔着状态与资料两整块。"""
        import ai_providers

        note = context_builder.render_transcript_note()
        prompt = ai_providers._build_cli_prompt([
            {"role": "system", "content": "persona", "_ctx": CTX_PERSONA},
            context_message(CTX_RUNTIME, "现在是 12:00"),
            context_message(CTX_MEMORY, "记忆正文"),
            note,
            {"role": "user", "content": "历史消息 - 知：你好"},
        ])
        note_pos = prompt.find("[历史记录说明]")
        user_pos = prompt.find("[User]")
        self.assertNotEqual(-1, note_pos)
        self.assertNotEqual(-1, user_pos)
        # 说明在 [User] 段里、对话记录之前，且中间没有别的通道
        self.assertGreater(note_pos, user_pos)
        between = prompt[user_pos:note_pos]
        self.assertNotIn("[Current State]", between)
        self.assertNotIn("[Reference Data]", between)
        # 不应该多出第二个 [User] 标签
        self.assertEqual(1, prompt.count("[User]"))
        # 说明必须紧挨着它描述的对话记录
        first_history = prompt.find("历史消息 - 知：")
        self.assertGreater(first_history, note_pos)
        self.assertLess(first_history - note_pos, 400)


class MigratedModuleTest(unittest.IsolatedAsyncioTestCase):
    """已迁移模块不再产生伪对话，且角色顺序合法。"""

    async def test_actor_context_has_no_fake_dialogue(self):
        import autonomy

        with (
            patch.object(autonomy, "load_worldbook", return_value={
                "ai_name": "Sol", "user_name": "Mira",
                "ai_persona": "AI persona", "user_persona": "User profile",
            }),
            patch.object(autonomy, "_names", return_value=("Mira", "Sol", "Nova")),
            patch.object(autonomy, "fetch_merged_timeline", AsyncMock(return_value=[])),
        ):
            messages = await autonomy._actor_context("aion", include_history=False)
        self.assertFalse([m for m in messages if m.get("role") == "assistant"])
        self.assertTrue(messages)
        for message in messages:
            self.assertEqual(message["role"], "system")
            self.assertIn(message["_ctx"], ("persona", "rules"))

    async def test_actor_context_orders_system_before_user(self):
        import autonomy

        merged = [{
            "sender": "user", "content": "你好", "created_at": 1000.0,
            "attachments": "[]", "source": "group",
        }]
        with (
            patch.object(autonomy, "load_worldbook", return_value={
                "ai_name": "Sol", "user_name": "Mira",
                "ai_persona": "AI persona", "user_persona": "User profile",
            }),
            patch.object(autonomy, "_names", return_value=("Mira", "Sol", "Nova")),
            patch.object(autonomy, "_latest_group_room_id", AsyncMock(return_value=None)),
            patch.object(autonomy, "fetch_merged_timeline", AsyncMock(return_value=merged)),
        ):
            messages = await autonomy._actor_context("aion", limit=10)
        roles = [m.get("role") for m in messages]
        self.assertEqual(roles, sorted(roles, key=lambda r: 0 if r == "system" else 1))
        self.assertFalse([m for m in messages if m.get("role") == "assistant"])


class NoFakeDialogueSourceTest(unittest.TestCase):
    """目标路径里不应再出现旧的伪对话注入。"""

    def test_target_modules_have_no_legacy_acknowledgement_phrases(self):
        for name in TARGET_MODULES:
            text = (ROOT / name).read_text(encoding="utf-8")
            for phrase in LEGACY_ACK_PHRASES:
                with self.subTest(module=name, phrase=phrase):
                    self.assertNotIn(phrase, text)


class PromptCacheLayoutTest(unittest.TestCase):
    """缓存优化排布：<latest_message> 尾针高亮、阶梯窗口锚定与一键回滚开关。"""

    def setUp(self):
        clear_timeline_cache_anchors()

    def tearDown(self):
        clear_timeline_cache_anchors()

    def _sample_messages(self):
        return [
            {"role": "system", "content": "人设正文", "_ctx": CTX_PERSONA},
            context_message(CTX_ABILITY, "[系统能力]\n1. 能力"),
            context_message(CTX_RUNTIME, "系统当前的准确时间是 2026年11月14日  23:30:00"),
            context_message(CTX_MEMORY, "[相关记忆]\n昨天一起吃了火锅"),
            context_builder.render_transcript_note(),
            {"role": "user", "content": "历史消息 - 用户：昨天晚安", "_timeline_sender": "user"},
            {"role": "user", "content": "历史消息 - AI：晚安", "_timeline_sender": "assistant"},
            {"role": "user", "content": "当前用户消息 - 用户：今天吃什么呀？", "_timeline_sender": "user"},
        ]

    def test_enabled_reorders_channels_highlights_latest_and_renders_cli_sections(self):
        reordered = apply_prompt_cache_layout(self._sample_messages(), enabled=True)
        # 顺序：指令 → 时间线说明 + 对话 → 记忆资料 → 当前状态
        kinds = [m.get("_ctx") or m.get("_timeline_sender") for m in reordered]
        self.assertEqual(
            kinds,
            [CTX_PERSONA, CTX_ABILITY, CTX_TRANSCRIPT, "user", "assistant", "user", CTX_MEMORY, CTX_RUNTIME],
        )

        # 旧历史不带标签，最新一条用户消息被 <latest_message> 包裹
        self.assertNotIn(LATEST_MESSAGE_OPEN_TAG, reordered[3]["content"])
        self.assertNotIn(LATEST_MESSAGE_OPEN_TAG, reordered[4]["content"])
        latest_content = reordered[5]["content"]
        self.assertTrue(latest_content.startswith(f"{LATEST_MESSAGE_OPEN_TAG}\n"))
        self.assertIn("当前用户消息 - 用户：今天吃什么呀？", latest_content)
        self.assertTrue(latest_content.endswith(f"\n{LATEST_MESSAGE_CLOSE_TAG}"))

        # 末尾状态通道带有回应锚点
        self.assertIn(CACHE_LAYOUT_TAIL_ANCHOR, reordered[-1]["content"])

        # CLI prompt 渲染段落顺序：[System Instruction] → [User] → [Reference Data] → [Current State] → [Assistant]
        prompt = ai_providers._build_cli_prompt(reordered)
        sys_pos = prompt.index("[System Instruction]")
        user_pos = prompt.index("[User]")
        latest_pos = prompt.index(LATEST_MESSAGE_OPEN_TAG)
        ref_pos = prompt.index("[Reference Data]")
        state_pos = prompt.index("[Current State]")
        anchor_pos = prompt.index("【回应锚点】")
        tail_pos = prompt.rindex("[Assistant]")
        self.assertLess(sys_pos, user_pos)
        self.assertLess(user_pos, latest_pos)
        self.assertLess(latest_pos, ref_pos)
        self.assertLess(ref_pos, state_pos)
        self.assertLess(state_pos, anchor_pos)
        self.assertLess(anchor_pos, tail_pos)

    def test_group_chat_second_speaker_wraps_latest_user_and_first_ai_reply(self):
        messages = [
            {"role": "system", "content": "人设正文", "_ctx": CTX_PERSONA},
            context_message(CTX_RUNTIME, "系统当前的准确时间是 12:00"),
            context_builder.render_transcript_note(),
            {"role": "user", "content": "历史消息 - 知：早安", "_timeline_sender": "user"},
            {"role": "user", "content": "当前用户消息 - 知：今晚吃啥？", "_timeline_sender": "user"},
            {"role": "user", "content": "历史消息 - 岚：我想吃火锅", "_timeline_sender": "aion"},
        ]
        reordered = apply_prompt_cache_layout(messages, enabled=True)
        conv = [m for m in reordered if "_timeline_sender" in m]
        self.assertNotIn(LATEST_MESSAGE_OPEN_TAG, conv[0]["content"])
        self.assertTrue(conv[1]["content"].startswith(f"{LATEST_MESSAGE_OPEN_TAG}\n当前用户消息 - 知：今晚吃啥？"))
        self.assertNotIn(LATEST_MESSAGE_CLOSE_TAG, conv[1]["content"])
        self.assertTrue(conv[2]["content"].endswith(f"历史消息 - 岚：我想吃火锅\n{LATEST_MESSAGE_CLOSE_TAG}"))

    def test_disabled_switch_restores_legacy_order_without_tags(self):
        import capabilities

        messages = self._sample_messages()
        with patch.object(capabilities, "is_capability_enabled", return_value=False):
            restored = apply_prompt_cache_layout(messages)
        self.assertEqual([m["content"] for m in restored], [m["content"] for m in messages])
        joined = "\n".join(m["content"] for m in restored)
        self.assertNotIn(LATEST_MESSAGE_OPEN_TAG, joined)
        self.assertNotIn("【回应锚点】", joined)

        prompt = ai_providers._build_cli_prompt(restored)
        self.assertLess(prompt.index("[System Instruction]"), prompt.index("[Current State]"))
        self.assertLess(prompt.index("[Current State]"), prompt.index("[Reference Data]"))
        self.assertLess(prompt.index("[Reference Data]"), prompt.index("[User]"))
        self.assertLess(prompt.index("[User]"), prompt.rindex("[Assistant]"))

    def test_stepped_window_keeps_history_prefix_fixed_across_turns(self):
        def build_turn(start_idx: int, count: int = 30):
            timeline = []
            for idx in range(start_idx, start_idx + count):
                sender = "user" if idx % 2 == 0 else "assistant"
                speaker = "知" if sender == "user" else "岚"
                is_last = idx == start_idx + count - 1
                prefix = "当前用户消息" if (is_last and sender == "user") else "历史消息"
                timeline.append({
                    "role": "user",
                    "content": f"{prefix} - {speaker}：第 {idx} 句",
                    "_timeline_sender": sender,
                })
            return [
                {"role": "system", "content": "人设正文", "_ctx": CTX_PERSONA},
                context_message(CTX_RUNTIME, f"系统当前的准确时间是 12:00:{start_idx:02d}"),
                context_builder.render_transcript_note(),
                *timeline,
            ]

        first_heads = []
        for turn_start in (0, 2, 4):
            reordered = apply_prompt_cache_layout(build_turn(turn_start), enabled=True)
            conv = [m for m in reordered if "_timeline_sender" in m]
            first_heads.append(conv[0]["content"])
        self.assertEqual(len(set(first_heads)), 1)

    def test_timeline_cache_window_anchors_are_isolated_by_scope_key(self):
        clear_timeline_cache_anchors()

        def build_conv(tag: str, start: int, count: int = 30) -> list[dict]:
            msgs = [
                {"role": "system", "content": "人设", "_ctx": CTX_PERSONA},
                context_message(CTX_RUNTIME, f"系统当前的准确时间是 12:00:{start:02d}"),
            ]
            for i in range(start, start + count - 1):
                msgs.append({
                    "role": "user",
                    "content": f"历史消息 - 用户：[{tag}] 相同结构对话第 {i} 句",
                    "_timeline_sender": "user" if i % 2 == 0 else "assistant",
                })
            msgs.append({"role": "user", "content": f"当前用户消息 - 用户：[{tag}] 继续 {start}", "_timeline_sender": "user"})
            return msgs

        first_a = apply_prompt_cache_layout(build_conv("A", 0), enabled=True, scope_key="conv_a")
        heads_a = [m["content"] for m in first_a if "_timeline_sender" in m][0]
        # 填充另一个作用域的 40 个不同锚点，确认不会把 conv_a 的锚点挤出
        for j in range(40):
            apply_prompt_cache_layout(build_conv(f"B{j}", 0), enabled=True, scope_key="conv_b")

        second_a = apply_prompt_cache_layout(build_conv("A", 2), enabled=True, scope_key="conv_a")
        heads_a_next = [m["content"] for m in second_a if "_timeline_sender" in m][0]
        self.assertEqual(heads_a, heads_a_next)

        # 会话 B 包含与会话 A 锚点完全同文同角色的短消息时，B 的窗口起点不能被 A 带偏截断
        clear_timeline_cache_anchors()
        conv_a_shared = build_conv("SHARED", 0, count=24)
        anchor_msg = dict(conv_a_shared[8])
        first_shared = apply_prompt_cache_layout(conv_a_shared, enabled=True, scope_key="conv_a")
        self.assertIn(anchor_msg["content"], [m["content"] for m in first_shared if "_timeline_sender" in m])

        conv_b_short = [
            {"role": "system", "content": "人设", "_ctx": CTX_PERSONA},
            context_message(CTX_RUNTIME, "系统当前的准确时间是 12:05:00"),
            *[
                {
                    "role": "user",
                    "content": (
                        anchor_msg["content"]
                        if i == 14
                        else f"历史消息 - 用户：[B] 对话第 {i} 句"
                    ),
                    "_timeline_sender": (anchor_msg["_timeline_sender"] if i == 14 else ("user" if i % 2 == 0 else "assistant")),
                }
                for i in range(21)
            ],
            {"role": "user", "content": "当前用户消息 - 用户：[B] 最新提问", "_timeline_sender": "user"},
        ]
        reordered_b = apply_prompt_cache_layout(conv_b_short, enabled=True, scope_key="conv_b")
        conv_b_out = [m for m in reordered_b if "_timeline_sender" in m]
        # conv_b 首次建锚应裁剪到 anchor_idx=min(8, 22//4)=5（len 22 - 5 = 17 条），而非误命中第 14 条 anchor_msg 跳成只剩 8 条
        self.assertEqual(17, len(conv_b_out))
        self.assertEqual("历史消息 - 用户：[B] 对话第 5 句", conv_b_out[0]["content"])

    def test_timeline_turn_fingerprint_normalizes_assistant_and_aion_senders(self):
        msg_assistant = {
            "role": "user",
            "content": "历史消息 - 岚：早安呀\n<meta>发送时间：10:01</meta>",
            "_timeline_sender": "assistant",
        }
        msg_aion = {
            "role": "user",
            "content": "历史消息 - 岚：早安呀\n<meta>发送时间：10:01</meta>",
            "_timeline_sender": "aion",
        }
        msg_user = {
            "role": "user",
            "content": "历史消息 - 岚：早安呀\n<meta>发送时间：10:01</meta>",
            "_timeline_sender": "user",
        }
        msg_connor = {
            "role": "user",
            "content": "历史消息 - 岚：早安呀\n<meta>发送时间：10:01</meta>",
            "_timeline_sender": "connor",
        }
        self.assertEqual(
            timeline_turn_fingerprint(msg_assistant),
            timeline_turn_fingerprint(msg_aion),
        )
        self.assertNotEqual(timeline_turn_fingerprint(msg_aion), timeline_turn_fingerprint(msg_user))
        self.assertNotEqual(timeline_turn_fingerprint(msg_aion), timeline_turn_fingerprint(msg_connor))

        clear_timeline_cache_anchors()

        def build_conv(sender_ai: str, start: int) -> list[dict]:
            msgs = [
                {"role": "system", "content": "人设正文", "_ctx": CTX_PERSONA},
                context_message(CTX_RUNTIME, f"系统当前的准确时间是 12:00:{start:02d}"),
            ]
            for idx in range(start, start + 24):
                is_user = idx % 2 == 0
                msgs.append({
                    "role": "user",
                    "content": f"历史消息 - {'知' if is_user else '岚'}：第 {idx} 句",
                    "_timeline_sender": "user" if is_user else sender_ai,
                })
            msgs.append({
                "role": "user",
                "content": f"当前用户消息 - 知：续聊 {start}",
                "_timeline_sender": "user",
            })
            return msgs

        first = apply_prompt_cache_layout(build_conv("assistant", 0), enabled=True, scope_key="mixed_ai")
        second = apply_prompt_cache_layout(build_conv("aion", 2), enabled=True, scope_key="mixed_ai")
        first_head = [m["content"] for m in first if "_timeline_sender" in m][0]
        second_head = [m["content"] for m in second if "_timeline_sender" in m][0]
        self.assertEqual(first_head, second_head)

    def test_micro_anchor_is_pinned_at_state_tail_and_never_deduped(self):
        messages = [
            {"role": "system", "content": "人设正文", "_ctx": CTX_PERSONA},
            context_message(CTX_RUNTIME, "【当前日程列表】\n今天没安排"),
            context_message(CTX_RUNTIME, "[此刻自己的感觉]\n我和她不用客套，说话直接轻松就好。"),
            context_message(CTX_RUNTIME, "系统当前的准确时间是 2026年11月23日  12:50:00"),
            context_message(CTX_MEMORY, "[相关记忆]\n昨天聊了咖啡"),
            context_builder.render_transcript_note(),
            {"role": "user", "content": "历史消息 - 知：早", "_timeline_sender": "user"},
            {"role": "user", "content": "当前用户消息 - 知：好困", "_timeline_sender": "user"},
        ]
        reordered = apply_prompt_cache_layout(messages, enabled=True)
        # 微锚点虽插在日程后、时间前，重排后必须被固定在 state 末尾（与回应锚点在一起）
        self.assertIn("[此刻自己的感觉]", reordered[-1]["content"])
        self.assertIn(CACHE_LAYOUT_TAIL_ANCHOR, reordered[-1]["content"])

        prompt = ai_providers._build_cli_prompt(reordered)
        self.assertLess(prompt.index("[Reference Data]"), prompt.index("[此刻自己的感觉]"))
        self.assertLess(prompt.index("[此刻自己的感觉]"), prompt.index("【回应锚点】"))

        # 增量去重会去掉未变的 schedule，但绝不会把微锚点去重掉
        state_msgs = [m for m in reordered if m.get("_ctx") == CTX_RUNTIME]
        data_msgs = [m for m in reordered if m.get("_ctx") == CTX_MEMORY]
        prev_hashes = ai_providers._collect_slow_context_hashes(data_msgs + state_msgs)
        _, kept_state, _, deduped_slots, _ = ai_providers._dedup_incremental_context_messages(
            data_msgs, state_msgs, prev_hashes, enabled=True,
        )
        self.assertIn("schedule", deduped_slots)
        self.assertTrue(any("[此刻自己的感觉]" in m["content"] for m in kept_state))

    def test_state_orders_time_first_then_facts_then_thoughts_then_micro_anchor(self):
        messages = [
            {"role": "system", "content": "人设正文", "_ctx": CTX_PERSONA},
            context_message(CTX_RUNTIME, "【当前日程列表】\n今天没安排"),
            context_message(CTX_RUNTIME, "【位置信息】\n当前位置状态：在家"),
            context_message(CTX_RUNTIME, "【设备当前状态】\n电脑：活跃"),
            context_message(
                CTX_RUNTIME,
                "[你近期留在心里的想法]\n（说明：个人念头）\n- 11-21（读日记）想试试手冲咖啡",
            ),
            context_message(CTX_RUNTIME, "[此刻自己的感觉]\n说话直接轻松就好。"),
            context_message(CTX_RUNTIME, "系统当前的准确时间是 2026年11月23日  13:02:54"),
            context_message(CTX_MEMORY, "[相关记忆]\n昨天聊了咖啡"),
            context_builder.render_transcript_note(),
            {"role": "user", "content": "历史消息 - 知：早", "_timeline_sender": "user"},
            {"role": "user", "content": "当前用户消息 - 知：中午好", "_timeline_sender": "user"},
        ]
        reordered = apply_prompt_cache_layout(messages, enabled=True)
        prompt = ai_providers._build_cli_prompt(reordered)

        pos_time = prompt.index("系统当前的准确时间是")
        pos_loc = prompt.index("【位置信息】")
        pos_dev = prompt.index("【设备当前状态】")
        pos_thoughts = prompt.index("[你近期留在心里的想法]")
        pos_anchor = prompt.index("[此刻自己的感觉]")
        pos_reply_anchor = prompt.index("【回应锚点】")
        self.assertLess(pos_time, pos_loc)
        self.assertLess(pos_loc, pos_dev)
        self.assertLess(pos_dev, pos_thoughts)
        self.assertLess(pos_thoughts, pos_anchor)
        self.assertLess(pos_anchor, pos_reply_anchor)

        state_msgs = [m for m in reordered if m.get("_ctx") == CTX_RUNTIME]
        data_msgs = [m for m in reordered if m.get("_ctx") == CTX_MEMORY]
        prev_hashes = ai_providers._collect_slow_context_hashes(data_msgs + state_msgs)
        _, kept_state, _, deduped_slots, _ = ai_providers._dedup_incremental_context_messages(
            data_msgs, state_msgs, prev_hashes, enabled=True,
        )
        self.assertIn("recent_thoughts", deduped_slots)
        self.assertTrue(any("系统当前的准确时间是" in m["content"] for m in kept_state))
        self.assertTrue(any("[此刻自己的感觉]" in m["content"] for m in kept_state))


if __name__ == "__main__":
    unittest.main()
