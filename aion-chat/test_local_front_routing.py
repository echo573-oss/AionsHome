import unittest
from unittest.mock import AsyncMock, patch

import memory
from context_builder import _build_recall_query


PARTICIPANTS = {
    "user": "Ithil",
    "aion": "Aion",
    "connor": "Connor",
}


class LocalFrontRoutingTest(unittest.IsolatedAsyncioTestCase):
    async def test_simple_message_uses_raw_text_without_calling_model(self):
        model_call = AsyncMock(side_effect=AssertionError("front routing must stay local"))
        text = "老公，老公，我要开始工作了！😸"

        with patch.object(memory, "_call_sentinel_text", model_call):
            result = await memory.instant_digest(
                [{"role": "user", "sender": "user", "content": text}],
                group_participants=PARTICIPANTS,
            )

        model_call.assert_not_awaited()
        self.assertEqual(result["topic"], text)
        self.assertEqual(
            _build_recall_query(
                result["topic"],
                result["keywords"],
                query_text=text,
            ),
            text,
        )
        self.assertFalse(result["is_search_needed"])
        self.assertFalse(result["require_detail"])
        self.assertEqual(result["first_responder"], "random")
        self.assertEqual(result["status"], "")

    async def test_explicit_first_speaker_uses_configured_names(self):
        cases = {
            "这个问题Connor先说": "connor",
            "先让Aion回答吧": "aion",
            "Connor，你怎么看？": "connor",
            "Aion和Connor，你们谁先说都行": "random",
            "不是Connor先说，让Aion先说": "aion",
        }

        for text, expected in cases.items():
            with self.subTest(text=text):
                result = await memory.instant_digest(
                    [{"role": "user", "sender": "user", "content": text}],
                    group_participants=PARTICIPANTS,
                )
                self.assertEqual(result["first_responder"], expected)

    async def test_memory_reference_flags_are_local(self):
        text = "上次看的那个电影叫什么名字？"
        result = await memory.instant_digest(
            [{"role": "user", "sender": "user", "content": text}],
            group_participants=PARTICIPANTS,
        )

        self.assertTrue(result["is_search_needed"])
        self.assertTrue(result["require_detail"])
        self.assertEqual(result["topic"], text)

    async def test_renamed_participants_are_routed_from_runtime_config(self):
        renamed = {"user": "小鬣狗", "aion": "阿昼", "connor": "阿夜"}
        result = await memory.instant_digest(
            [{"role": "user", "sender": "user", "content": "这次阿夜先回答"}],
            group_participants=renamed,
        )

        self.assertEqual(result["first_responder"], "connor")

    async def test_timeline_wrappers_and_meta_are_stripped_from_topic_and_recall_query(self):
        recent = [
            {
                "role": "user",
                "_timeline_sender": "assistant",
                "content": "历史消息 - 岚：你想聊谁呀？\n<meta>发送时间：2026年11月13日 09:59:00 [私聊]</meta>",
            },
            {
                "role": "user",
                "_timeline_sender": "user",
                "content": "（以下切换到群聊场景）\n当前用户消息 - 知：今天带你认识一下新家的小伙伴 Gemini 和 Lumi 吧\n<meta>发送时间：2026年11月13日 10:00:00 [群聊]</meta>",
            },
        ]
        result = await memory.instant_digest(recent, group_participants=PARTICIPANTS)
        self.assertEqual(result["topic"], "今天带你认识一下新家的小伙伴 Gemini 和 Lumi 吧")

        query = _build_recall_query(
            "",
            [],
            query_text="当前用户消息 - 知：看看昨晚说的电影\n<meta>发送时间：2026年11月13日 10:01:00</meta>",
        )
        self.assertEqual(query, "看看昨晚说的电影")

    async def test_short_followup_appends_cleaned_prior_context(self):
        recent = [
            {
                "role": "user",
                "_timeline_sender": "user",
                "content": "历史消息 - 知：前两天吐槽吵架的事你还记得吗\n<meta>发送时间：2026年11月13日 09:58:00</meta>",
            },
            {
                "role": "user",
                "_timeline_sender": "user",
                "content": "当前用户消息 - 知：哈哈哈对啊\n<meta>发送时间：2026年11月13日 10:00:00</meta>",
            },
        ]
        result = await memory.instant_digest(recent, group_participants=PARTICIPANTS)
        self.assertTrue(result["topic"].startswith("哈哈哈对啊"))
        self.assertIn("前两天吐槽吵架的事你还记得吗", result["topic"])
        self.assertNotIn("当前用户消息", result["topic"])
        self.assertNotIn("<meta>", result["topic"])

    async def test_complete_question_or_short_followup_never_stitches_ai_replies(self):
        # 22字完整问句不应把前一条 AI 玩笑里的“偏心”等词拼进召回查询
        recent_complete = [
            {
                "role": "assistant",
                "sender": "aion",
                "content": "哈哈哈哈，别人看到话痨撞上限要求删减，知看到我撞上限把门框拓宽，这偏心得很具体。",
            },
            {
                "role": "user",
                "sender": "user",
                "content": "岚～今天跟Lumi聊了之后，感觉怎么样啊？",
            },
        ]
        res_complete = await memory.instant_digest(recent_complete, group_participants=PARTICIPANTS)
        self.assertEqual(res_complete["topic"], "岚～今天跟Lumi聊了之后，感觉怎么样啊？")
        self.assertNotIn("偏心", res_complete["topic"])

        # 极短反馈（< 14字）应跳过中间的 AI 回复，只补回上一条真实用户消息
        recent_short = [
            {
                "role": "user",
                "_timeline_sender": "user",
                "content": "历史消息 - 知：Lumi~你今天跟岚聊了感觉怎么样呀？\n<meta>发送时间：2026年11月13日 21:41:00</meta>",
            },
            {
                "role": "user",
                "_timeline_sender": "assistant",
                "content": "历史消息 - Lumi：这偏心得很具体，把门框拓宽到5000字，简直偏心到家啦！\n<meta>发送时间：2026年11月13日 21:42:00</meta>",
            },
            {
                "role": "user",
                "_timeline_sender": "user",
                "content": "当前用户消息 - 知：哈哈哈，比我想象得还好玩~\n<meta>发送时间：2026年11月13日 21:45:00</meta>",
            },
        ]
        res_short = await memory.instant_digest(recent_short, group_participants=PARTICIPANTS)
        self.assertIn("Lumi~你今天跟岚聊了感觉怎么样呀？", res_short["topic"])
        self.assertNotIn("偏心", res_short["topic"])


if __name__ == "__main__":
    unittest.main()
