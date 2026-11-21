"""CLI prompt 的通道渲染与两条上下文铁律。

AGENTS.md 记着同一个坑踩过两次：给**每条**历史行打 `_ctx=CTX_TRANSCRIPT`，
结果 `ai_providers._build_cli_prompt()` 把每条都当成"读法说明"（后写覆盖先写，
只剩最后一条）且不放进对话段 —— 私聊在 codex_cli / gemini_cli / antigravity_cli
三条线路上直接丢掉用户原话和整段历史（实测最终 prompt 只剩 74 字符，聊天室对照组 250）。

这里把正确用法锁死：读法说明唯一一条，历史消息一律带 _ctx。
"""
import unittest

from ai_providers import _build_cli_prompt, _find_codex_thread_overlap


def _msg(role, content, ctx=None, sender=None):
    message = {"role": role, "content": content}
    if ctx is not None:
        message["_ctx"] = ctx
    if sender is not None:
        message["_timeline_sender"] = sender
    return message


class ChannelRenderingTests(unittest.TestCase):
    def test_three_channels_get_their_own_labels(self):
        prompt = _build_cli_prompt([
            _msg("system", "你是岚", ctx="persona"),
            _msg("user", "现在是下午三点", ctx="runtime"),
            _msg("user", "记住我喜欢散步", ctx="memory"),
            _msg("user", "今天天气怎么样"),
        ])
        self.assertIn("[System Instruction]", prompt)
        self.assertIn("你是岚", prompt)
        self.assertIn("[Current State]", prompt)
        self.assertIn("现在是下午三点", prompt)
        self.assertIn("[Reference Data]", prompt)
        self.assertIn("记住我喜欢散步", prompt)

    def test_state_and_data_come_before_conversation(self):
        prompt = _build_cli_prompt([
            _msg("system", "人设", ctx="persona"),
            _msg("user", "状态事实", ctx="runtime"),
            _msg("user", "资料事实", ctx="memory"),
            _msg("user", "真实提问"),
        ])
        self.assertLess(prompt.index("[Current State]"), prompt.index("[Reference Data]"))
        self.assertLess(prompt.index("[Reference Data]"), prompt.index("[User]"))

    def test_consecutive_same_role_is_merged(self):
        prompt = _build_cli_prompt([
            _msg("user", "第一句"),
            _msg("user", "第二句"),
            _msg("assistant", "回复一"),
            _msg("assistant", "回复二"),
        ])
        # 两段连续同角色各合成一块，不能出现伪 multi-turn
        self.assertEqual(prompt.count("[User]"), 1)
        self.assertEqual(prompt.count("[Assistant]"), 2)  # 1 块回复 + 末尾的回合标记
        self.assertIn("第一句", prompt)
        self.assertIn("第二句", prompt)
        self.assertIn("回复一", prompt)
        self.assertIn("回复二", prompt)


class TranscriptNoteTests(unittest.TestCase):
    def test_single_transcript_note_keeps_full_conversation(self):
        """唯一一条读法说明：说明 + 用户原话 + 历史回复必须同时出现在 prompt 里。"""
        prompt = _build_cli_prompt([
            _msg("user", "历史消息里包含你之前说过的内容", ctx="transcript"),
            _msg("user", "今天天气怎么样"),
            _msg("assistant", "外面有点风，适合散步"),
            _msg("user", "那我们晚上去"),
        ])
        self.assertIn("历史消息里包含你之前说过的内容", prompt)
        self.assertIn("今天天气怎么样", prompt)
        self.assertIn("外面有点风，适合散步", prompt)
        self.assertIn("那我们晚上去", prompt)

    def test_transcript_note_sits_next_to_the_conversation(self):
        """读法说明要并进对话段第一块，不能隔着状态与资料两整块。"""
        prompt = _build_cli_prompt([
            _msg("user", "状态事实", ctx="runtime"),
            _msg("user", "资料事实", ctx="memory"),
            _msg("user", "读法说明", ctx="transcript"),
            _msg("user", "真实提问"),
        ])
        note_at = prompt.index("读法说明")
        question_at = prompt.index("真实提问")
        state_at = prompt.index("[Current State]")
        data_at = prompt.index("[Reference Data]")
        self.assertGreater(note_at, data_at, "说明应在资料块之后")
        self.assertLess(note_at, question_at, "说明应紧挨在真实对话之前")
        self.assertLess(abs(note_at - question_at), 200, "说明与对话之间不该隔着整块内容")

    def test_history_without_ctx_is_never_dropped(self):
        """历史消息不带 _ctx 时必须完整进对话段（铁律的正面保障）。"""
        history = [f"历史第{i}句" for i in range(12)]
        messages = [_msg("user", "读法说明", ctx="transcript")]
        for i, text in enumerate(history):
            messages.append(_msg("user" if i % 2 == 0 else "assistant", text))
        prompt = _build_cli_prompt(messages)
        for text in history:
            self.assertIn(text, prompt)

    def test_multiple_transcript_markers_only_keep_the_last(self):
        """多条读法说明只会保留最后一条 —— 这正是"多打标记只会丢历史"的坑。"""
        prompt = _build_cli_prompt([
            _msg("user", "第一条说明", ctx="transcript"),
            _msg("user", "第二条说明", ctx="transcript"),
            _msg("user", "真实提问"),
        ])
        self.assertIn("第二条说明", prompt)
        self.assertNotIn("第一条说明", prompt)


class TimelineSenderTests(unittest.TestCase):
    def test_real_user_sender_is_rendered_as_user_turn(self):
        """_timeline_sender="user" 的历史行必须落在 [User] 块里。"""
        prompt = _build_cli_prompt([
            _msg("user", "历史里真人说过的话", sender="user"),
            _msg("assistant", "历史里 AI 说的话", sender="assistant"),
            _msg("user", "现在的提问"),
        ])
        user_block = prompt.split("[User]")[1]
        self.assertIn("历史里真人说过的话", user_block)
        # AI 那句必须落在 [Assistant] 块里，不能混进用户块
        assistant_at = prompt.index("[Assistant]")
        self.assertGreater(prompt.index("历史里 AI 说的话"), assistant_at)


class CodexOverlapTests(unittest.TestCase):
    def test_returns_none_without_history(self):
        self.assertIsNone(_find_codex_thread_overlap([], []))
        self.assertIsNone(_find_codex_thread_overlap(["a"], []))

    def test_detects_full_overlap(self):
        # 会话必须比重叠段更长：这里找的是"已发内容是更长会话的前缀"
        self.assertEqual(_find_codex_thread_overlap(["a", "b", "c"], ["a", "b", "c", "d"]), 3)

    def test_detects_partial_overlap_at_the_tail(self):
        self.assertEqual(
            _find_codex_thread_overlap(["x", "a", "b", "c"], ["a", "b", "c", "d"]), 3
        )

    def test_no_match_returns_none(self):
        self.assertIsNone(_find_codex_thread_overlap(["a", "b", "c"], ["x", "y", "z"]))


if __name__ == "__main__":
    unittest.main()
