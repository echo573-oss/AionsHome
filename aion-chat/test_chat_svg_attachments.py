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

    def test_extract_svg_media_splits_static_and_interactive_into_independent_files(self):
        import chat_web_cards

        anim_svg = (
            '<svg viewBox="0 0 120 80">'
            '<title>点亮小灯</title>'
            '<script>alert(1)</script>'
            '<circle id="lamp" cx="60" cy="40" r="20" fill="#444" onclick="alert(2)">'
            '<animate attributeName="fill" values="#444;#ffd166" dur="0.4s" begin="lamp.click" fill="freeze"/>'
            '</circle>'
            '</svg>'
        )
        mixed = f"静图：\n{SIMPLE_SVG}\n动图：\n{anim_svg}"
        cleaned, static_urls, web_cards = chat_svg_attachments.extract_svg_media(mixed, allow_interactive=True)
        self.assertEqual(cleaned, "静图：\n\n动图：")
        self.assertEqual(len(static_urls), 1)
        self.assertTrue(static_urls[0].startswith("/uploads/svg_"))
        self.assertEqual(len(web_cards), 1)
        card = web_cards[0]
        self.assertEqual(card["type"], "web_card")
        self.assertEqual(card["format"], "svg")
        self.assertEqual(card["title"], "点亮小灯")
        self.assertTrue(card["url"].startswith("/uploads/svg_anim_"))
        self.assertNotIn("html", card)

        saved_source = chat_web_cards.load_card_svg_source(card)
        self.assertIn("lamp.click", saved_source)
        self.assertNotIn("<script", saved_source.lower())
        self.assertNotIn("onclick", saved_source.lower())

    def test_chat_svgs_auto_archive_to_actor_album(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import album
        from routes import chat as chat_route

        anim_svg = (
            '<svg viewBox="0 0 120 80"><title>闪光星星</title>'
            '<circle id="star" cx="60" cy="40" r="18" fill="#ffd166">'
            '<animate attributeName="r" values="18;24;18" dur="0.8s" begin="star.click"/></circle></svg>'
        )
        with tempfile.TemporaryDirectory() as album_tmp:
            store = album.AlbumStore(Path(album_tmp))
            with patch.object(album, "get_album_store", return_value=store):
                _, atts = chat_route._extract_reply_image_attachments(f"送你两张：\n{SIMPLE_SVG}\n{anim_svg}")
                self.assertEqual(len(atts), 2)
                aion_photos = store.list_photos(album_id="aion")["photos"]
                self.assertEqual(len(aion_photos), 2)
                self.assertEqual({p["kind"] for p in aion_photos}, {"svg", "svg_interactive"})

                # 聊天室 Connor 归档进 Connor 相册
                _, static_urls, cards = chat_svg_attachments.extract_svg_media(f"{SIMPLE_SVG}\n{anim_svg}", allow_interactive=True)
                chat_svg_attachments.archive_chat_svgs_to_album(static_urls, cards, actor="connor")
                connor_photos = store.list_photos(album_id="connor")["photos"]
                self.assertEqual(len(connor_photos), 2)
                self.assertEqual({p["kind"] for p in connor_photos}, {"svg", "svg_interactive"})

    def test_web_cards_rename_and_edit_endpoint(self):
        import asyncio
        import json
        from unittest.mock import AsyncMock, patch
        import database
        import tempfile
        from pathlib import Path
        from test_private_sync import FrameSink
        from routes import web_cards as web_card_routes

        anim_svg = (
            '<svg viewBox="0 0 100 100"><title>旧标题</title>'
            '<circle id="dot" cx="50" cy="50" r="15" fill="#999">'
            '<animate attributeName="r" values="15;25;15" dur="1s" begin="dot.click"/>'
            '</circle></svg>'
        )
        new_svg = (
            '<svg viewBox="0 0 100 100"><title>暖黄小灯</title>'
            '<circle id="dot" cx="50" cy="50" r="20" fill="#ffd166">'
            '<animate attributeName="r" values="20;28;20" dur="1s" begin="dot.click"/>'
            '</circle></svg>'
        )

        async def _run():
            await database.init_db()
            _, _, cards = chat_svg_attachments.extract_svg_media(anim_svg, allow_interactive=True)
            card = cards[0]
            async with database.get_db() as db:
                await db.execute(
                    "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?,?,?,?)",
                    ("conv_wc", "测试", 1.0, 1.0),
                )
                await db.execute(
                    "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
                    ("msg_wc", "conv_wc", "assistant", "看动画", 2.0, json.dumps([card], ensure_ascii=False)),
                )
                await db.commit()

            sink = FrameSink()
            with patch("ws.manager.active", [sink]), patch("sentinel_dispatch.observe_message_event"), patch("ws._offer_wechat_mode_event"):
                res1 = await web_card_routes.change_card(
                    "private",
                    "msg_wc",
                    card["id"],
                    web_card_routes.CardChange(revision=1, title="星星灯"),
                )
                self.assertEqual(res1["card"]["title"], "星星灯")
                self.assertEqual(res1["card"]["revision"], 2)

                with patch("ai_providers.simple_ai_call", new=AsyncMock(return_value=new_svg)):
                    res2 = await web_card_routes.change_card(
                        "private",
                        "msg_wc",
                        card["id"],
                        web_card_routes.CardChange(revision=2, instruction="改成暖黄色"),
                    )
                self.assertEqual(res2["card"]["title"], "暖黄小灯")
                self.assertEqual(res2["card"]["revision"], 3)
                self.assertNotEqual(res2["card"]["url"], card["url"])

            self.assertEqual([frame["sync_seq"] for frame in sink.frames], [1, 2])

        with tempfile.TemporaryDirectory() as tmp, patch.object(database, "DB_PATH", Path(tmp) / "cards.db"):
            asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
