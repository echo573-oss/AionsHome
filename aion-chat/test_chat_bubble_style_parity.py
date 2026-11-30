import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent


class ChatBubbleStyleParityTests(unittest.TestCase):
    def _css_block(self, css, marker, start=0):
        marker_pos = css.index(marker, start)
        open_pos = css.index("{", marker_pos)
        depth = 0
        for i in range(open_pos, len(css)):
            if css[i] == "{":
                depth += 1
            elif css[i] == "}":
                depth -= 1
                if depth == 0:
                    return css[open_pos + 1:i]
        self.fail(f"CSS block for {marker!r} was not closed")

    def _decls(self, block):
        decls = {}
        for raw in block.split(";"):
            if ":" not in raw:
                continue
            key, value = raw.split(":", 1)
            decls[key.strip()] = value.strip()
        return decls

    def _chat_bubble_blocks(self, chat_css):
        theme_start = chat_css.index(".chat-area::before")
        mobile_start = chat_css.index("@media (max-width: 768px)")
        themed_mobile_start = chat_css.index("@media (max-width: 768px)", theme_start)
        narrow_start = chat_css.index("@media (max-width: 430px)")
        return [
            self._css_block(chat_css, ".msg-bubble {"),
            self._css_block(chat_css, ".msg-bubble {", mobile_start),
            self._css_block(chat_css, ".msg-bubble {", theme_start),
            self._css_block(chat_css, ".msg-bubble {", themed_mobile_start),
            self._css_block(chat_css, ".msg-bubble {", narrow_start),
        ]

    def test_main_chat_bubble_size_matches_chatroom(self):
        root = ROOT / "static"
        chat_css = (root / "chat.css").read_text(encoding="utf-8")
        chatroom_css = (root / "chatroom.css").read_text(encoding="utf-8")

        chatroom_bubble = self._decls(self._css_block(chatroom_css, ".bubble {"))
        expected = {
            "padding": chatroom_bubble["padding"],
            "border-radius": chatroom_bubble["border-radius"],
            "font-size": chatroom_bubble["font-size"],
            "line-height": chatroom_bubble["line-height"],
        }

        for block in self._chat_bubble_blocks(chat_css):
            bubble = self._decls(block)
            for key, value in expected.items():
                if key == "font-size" and value == "var(--chatroom-message-font-size)": value = "13.5px"
                self.assertEqual(
                    bubble.get(key),
                    value,
                    f"{key} should stay aligned with chatroom bubble sizing",
                )

    def test_private_bubbles_keep_tail_corners_and_chatroom_bubbles_stay_rounded(self):
        root = ROOT / "static"
        chat_css = (root / "chat.css").read_text(encoding="utf-8")
        chatroom_css = (root / "chatroom.css").read_text(encoding="utf-8")
        theme_start = chat_css.index(".chat-area::before")
        themed_mobile_start = chat_css.index("@media (max-width: 768px)", theme_start)

        rounded = self._decls(self._css_block(chatroom_css, ".message-row .msg-content .bubble {"))
        self.assertEqual(rounded.get("border-radius"), "15px")
        for who, corner in (("user", "right"), ("assistant", "left")):
            for start in (0, theme_start, themed_mobile_start):
                with self.subTest(who=who, start=start):
                    block = self._css_block(chat_css, f".msg-row.{who} .msg-bubble {{", start)
                    self.assertEqual(self._decls(block).get(f"border-bottom-{corner}-radius"), "4px")

    def test_private_and_chatroom_assistant_bubbles_keep_their_theme_colors(self):
        root = ROOT / "static"
        chat_css = (root / "chat.css").read_text(encoding="utf-8")
        chatroom_css = (root / "chatroom.css").read_text(encoding="utf-8")

        chat_selector = ".msg-row.assistant .msg-bubble {"
        room_selector = ".message-row.aion .msg-content :is(.bubble, .ai-message-content) {"
        light = 'body[data-theme="light"] '
        chat_base = self._decls(self._css_block(chat_css, chat_selector))
        self.assertEqual(chat_base.get("background"), "var(--ai-bg)")

        for theme, private_accent, room_color in (
            ("dark", "rgba(41,150,136,0.44)", "#FFF3E0"),
            ("light", "rgba(224,250,239,0.71)", "#EBECD8"),
        ):
            with self.subTest(theme=theme):
                prefix = light if theme == "light" else ""
                chat_style = self._decls(self._css_block(
                    chat_css, prefix + chat_selector, chat_css.index(".chat-area::before"),
                ))
                room_style = self._decls(self._css_block(chatroom_css, prefix + room_selector))
                self.assertIn(private_accent, chat_style.get("background", ""))
                self.assertEqual(room_style.get("background", "").removesuffix(" !important"), room_color)
                self.assertTrue(chat_style.get("box-shadow"))
                self.assertTrue(room_style.get("box-shadow"))


if __name__ == "__main__":
    unittest.main()
