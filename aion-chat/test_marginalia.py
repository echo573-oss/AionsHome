import sys
import unittest
from pathlib import Path
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parent))

import capabilities
from billiards.companionship import spoken_text as billiards_spoken_text
from context_builder import strip_tool_commands
from spicy_board.companionship import spoken_text as spicy_spoken_text
from tts import _has_unclosed_tag, _strip_tags
from wechat_mode import render_wechat_bubbles


class MarginaliaBackendTests(unittest.IsolatedAsyncioTestCase):
    def test_marginalia_capability_registered_and_default_enabled(self):
        item = next((d for d in capabilities.CAPABILITY_DEFS if d.key == "marginalia"), None)
        self.assertIsNotNone(item)
        self.assertTrue(item.default_enabled)
        self.assertEqual(item.category, "social")

    async def test_marginalia_prompt_injection_and_neutrality(self):
        with (
            patch.object(capabilities, "is_capability_enabled", side_effect=lambda k: k == "marginalia"),
            patch("capabilities.proactive_ability_text", return_value=""),
            patch("capabilities.autonomy_prompt_text", return_value=""),
        ):
            items_aion = await capabilities.build_capability_prompt_items("小主人", who="aion")
            items_connor = await capabilities.build_capability_prompt_items("小主人", who="connor")

        joined_aion = "\n".join(items_aion)
        joined_connor = "\n".join(items_connor)
        self.assertIn("[边注：xxx]", joined_aion)
        self.assertIn("每条消息最多一则", joined_aion)
        self.assertNotIn("岚", joined_aion)
        self.assertNotIn("Lumi", joined_connor)

        with (
            patch.object(capabilities, "is_capability_enabled", return_value=False),
            patch("capabilities.proactive_ability_text", return_value=""),
            patch("capabilities.autonomy_prompt_text", return_value=""),
        ):
            disabled_items = await capabilities.build_capability_prompt_items("小主人", who="aion")
        self.assertNotIn("[边注：xxx]", "\n".join(disabled_items))

        block = capabilities.format_ability_block([capabilities.MARGINALIA_ABILITY_TEXT])
        self.assertIn("[边注：xxx]", block)

    def test_strip_tool_commands_preserves_marginalia_for_storage_and_context(self):
        raw = "会。但不是每句话都有。\n[边注：第一反应想说当然会，但还是把频率说清楚。]"
        self.assertEqual(strip_tool_commands(raw), raw)

    def test_tts_strips_marginalia_variants_without_leaving_unclosed_tag(self):
        cases = [
            "会。但不是每句话都有。[边注：第一反应想说当然会，后来改了。]",
            "会。但不是每句话都有。【边注: 混用括号也应该去掉。]",
            "会。但不是每句话都有。\n[ 边注 ： 多行\n也没问题 ]",
        ]
        for text in cases:
            self.assertFalse(_has_unclosed_tag(text))
            self.assertEqual(_strip_tags(text), "会。但不是每句话都有。")

    def test_wechat_mode_strips_marginalia_and_skips_marginalia_only_message(self):
        event = {
            "data": {
                "id": "msg-with-marginalia",
                "content": "正文先这样说。[边注：其实还犹豫了另一句。]",
                "attachments": [],
            }
        }
        self.assertEqual(
            render_wechat_bubbles(event, source_label="私聊", sender_name="AI"),
            ["AI：正文先这样说。"],
        )
        only_marginalia = {
            "data": {
                "id": "msg-only-marginalia",
                "content": "[边注：只留边注时不能发空微信]",
                "attachments": [],
            }
        }
        self.assertEqual(
            render_wechat_bubbles(only_marginalia, source_label="私聊", sender_name="AI"),
            [],
        )

    def test_sidecar_companionship_spoken_text_strips_marginalia(self):
        sample = "[心里嘀咕：手稳一点。]该我了。[边注：原本想打贴库球，后来选了防守。]"
        self.assertEqual(billiards_spoken_text(sample), "该我了。")
        self.assertEqual(spicy_spoken_text(sample), "该我了。")


if __name__ == "__main__":
    unittest.main()
