"""聊天消息 SVG 独立附件提取、安全清洗与上下文过滤单元测试。"""
from __future__ import annotations

import unittest

import ai_providers
import chat_svg_attachments
import config
import context_builder
from routes import chat as chat_route


SIMPLE_SVG = (
    '<svg viewBox="0 0 120 80" xmlns="http://www.w3.org/2000/svg">'
    '<rect width="120" height="80" rx="12" fill="#f7efe5"/>'
    '<circle cx="60" cy="40" r="22" fill="#d97757"/>'
    "</svg>"
)

UNSAFE_SVG = (
    '<svg viewBox="0 0 100 100" onload="alert(1)">'
    "<script>alert('xss')</script>"
    "<foreignObject width='50' height='50'><div>bad</div></foreignObject>"
    '<circle cx="50" cy="50" r="30" fill="tomato" onclick="steal()"/>'
    "</svg>"
)


class TestChatSvgAttachments(unittest.TestCase):
    def test_extracts_fenced_svg_to_upload_and_strips_source(self):
        text = f"给你画了个小红太阳：\n\n```svg\n{SIMPLE_SVG}\n```\n\n喜欢吗？"
        cleaned, urls = chat_svg_attachments.extract_svg_attachments(text)

        self.assertEqual(len(urls), 1)
        self.assertTrue(urls[0].startswith("/uploads/svg_"))
        self.assertTrue(urls[0].endswith(".svg"))
        self.assertNotIn("<svg", cleaned)
        self.assertNotIn("```svg", cleaned)
        self.assertIn("给你画了个小红太阳：", cleaned)
        self.assertIn("喜欢吗？", cleaned)

        saved = config.UPLOADS_DIR / urls[0].split("/")[-1]
        self.assertTrue(saved.exists())
        saved_text = saved.read_text(encoding="utf-8")
        self.assertIn("http://www.w3.org/2000/svg", saved_text)
        self.assertIn("<circle", saved_text)

    def test_strips_locked_size_inline_style_from_root_svg(self):
        styled_svg = (
            '<svg viewBox="0 0 360 240" width="360" height="240" '
            'style="width: 320px; height: 210px; display: block; margin: 8px 0;">'
            '<rect width="360" height="240" fill="#eee"/>'
            "</svg>"
        )
        _, urls = chat_svg_attachments.extract_svg_attachments(styled_svg)
        self.assertEqual(len(urls), 1)
        saved_text = (config.UPLOADS_DIR / urls[0].split("/")[-1]).read_text(encoding="utf-8")
        root_tag = saved_text[: saved_text.find(">") + 1]
        self.assertNotIn("320px", root_tag)
        self.assertNotIn("210px", root_tag)
        self.assertIn("display: block", root_tag)

    def test_same_svg_is_idempotent(self):
        _, urls1 = chat_svg_attachments.extract_svg_attachments(f"```svg\n{SIMPLE_SVG}\n```")
        _, urls2 = chat_svg_attachments.extract_svg_attachments(f"```SVG\n{SIMPLE_SVG}\n```")
        self.assertEqual(urls1, urls2)

    def test_sanitizes_unsafe_svg_elements_and_events(self):
        cleaned, urls = chat_svg_attachments.extract_svg_attachments(UNSAFE_SVG)
        self.assertEqual(cleaned, "")
        self.assertEqual(len(urls), 1)
        saved = config.UPLOADS_DIR / urls[0].split("/")[-1]
        saved_text = saved.read_text(encoding="utf-8").lower()
        self.assertNotIn("<script", saved_text)
        self.assertNotIn("foreignobject", saved_text)
        self.assertNotIn("onload", saved_text)
        self.assertNotIn("onclick", saved_text)
        self.assertIn("<circle", saved_text)

    def test_skips_non_svg_code_fences_and_inline_code(self):
        text = (
            "示例：\n"
            f"```html\n{SIMPLE_SVG}\n```\n"
            f"行内代码 `{SIMPLE_SVG}` 不应被提取。"
        )
        cleaned, urls = chat_svg_attachments.extract_svg_attachments(text)
        self.assertEqual(urls, [])
        self.assertEqual(cleaned, text)

    def test_keeps_invalid_or_empty_svg_untouched(self):
        broken = "```svg\n<svg viewBox='0 0 10 10'><rect></svg>\n```"
        cleaned, urls = chat_svg_attachments.extract_svg_attachments(broken)
        self.assertEqual(urls, [])
        self.assertEqual(cleaned, broken)

        empty_svg = "```svg\n<svg viewBox='0 0 10 10'></svg>\n```"
        cleaned2, urls2 = chat_svg_attachments.extract_svg_attachments(empty_svg)
        self.assertEqual(urls2, [])
        self.assertEqual(cleaned2, empty_svg)

    def test_respects_max_items_limit(self):
        blocks = [
            f'```svg\n<svg viewBox="0 0 40 40"><circle cx="20" cy="20" r="{i + 5}"/></svg>\n```'
            for i in range(6)
        ]
        cleaned, urls = chat_svg_attachments.extract_svg_attachments("\n\n".join(blocks))
        self.assertEqual(len(urls), chat_svg_attachments.MAX_CHAT_SVG_ATTACHMENTS)
        self.assertIn("<circle", cleaned)

    def test_private_reply_extractor_handles_svg(self):
        cleaned, atts = chat_route._extract_reply_image_attachments(
            f"看看这张图：\n```svg\n{SIMPLE_SVG}\n```"
        )
        self.assertEqual(cleaned, "看看这张图：")
        self.assertEqual(len(atts), 1)
        self.assertTrue(atts[0].endswith(".svg"))

    def test_context_and_providers_do_not_send_svg_as_binary_vision_image(self):
        _, urls = chat_svg_attachments.extract_svg_attachments(SIMPLE_SVG)
        svg_url = urls[0]

        self.assertFalse(context_builder._is_timeline_image_attachment(svg_url))
        self.assertFalse(
            context_builder._is_timeline_image_attachment(
                {"url": svg_url, "mime_type": "image/svg+xml"}
            )
        )

        history = [{"role": "user", "content": "看我画的图", "attachments": [svg_url]}]
        openai_msgs = ai_providers.build_multimodal_messages(history)
        parts = openai_msgs[0]["content"]
        self.assertIsInstance(parts, list)
        self.assertFalse(any(p.get("type") == "image_url" for p in parts))
        self.assertTrue(any("SVG" in (p.get("text") or "") for p in parts))

        gemini_contents = ai_providers.build_gemini_contents(history)
        gparts = gemini_contents[0]["parts"]
        self.assertFalse(any("inline_data" in p for p in gparts))
        self.assertTrue(any("SVG" in (p.get("text") or "") for p in gparts))

        cli_images = ai_providers._collect_cli_media_paths(history, "image/")
        self.assertEqual(cli_images, ())


if __name__ == "__main__":
    unittest.main()
