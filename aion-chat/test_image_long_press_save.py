import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def read_static(name: str) -> str:
    return (ROOT / "static" / name).read_text(encoding="utf-8")


class ImageLongPressSaveTests(unittest.TestCase):
    def test_private_chat_images_have_long_press_save_actions(self):
        js = read_static("chat.js")

        self.assertIn("function imageInteractionAttrs()", js)
        self.assertIn('onpointerdown="startImageLongPress(event, ChatImagePreview.original(this))"', js)
        self.assertIn('oncontextmenu="showImageSaveMenu(ChatImagePreview.original(this)); return false;"', js)
        self.assertGreaterEqual(js.count("imageInteractionAttrs()"), 3)

    def test_chatroom_images_have_long_press_save_actions(self):
        js = read_static("chatroom.js")

        self.assertIn("function imageInteractionAttrs()", js)
        self.assertIn('onpointerdown="startImageLongPress(event, ChatImagePreview.original(this))"', js)
        self.assertIn('oncontextmenu="showImageSaveMenu(ChatImagePreview.original(this)); return false;"', js)
        self.assertGreaterEqual(js.count("imageInteractionAttrs()"), 3)

    def test_both_pages_use_android_image_saver_bridge(self):
        for name in ("chat", "chatroom"):
            with self.subTest(page=name):
                self.assertIn('src="/static/image-viewer.js?v=', read_static(f"{name}.html"))
                js = read_static(f"{name}.js")
                self.assertIn("saveImage(url).catch", js)
                self.assertIn("return window.AionImageViewer.saveOriginal(url", js)
        viewer = read_static("image-viewer.js")
        self.assertIn("frame.AionImageSaver?.save", viewer)
        self.assertIn("saver.save(data,filename)", viewer)
        activity = ROOT.parent / "AionApp/app/src/main/java/com/aion/chat/WebViewActivity.java"
        self.assertIn('}, "AionImageSaver");', activity.read_text(encoding="utf-8"))



if __name__ == "__main__":
    unittest.main()
