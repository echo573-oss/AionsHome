import asyncio
import base64
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import Request

import xhs_share
from context_blocks import CTX_EXTERNAL, context_kind
from generation_control import _allows_authenticated_reads


NOTE = "https://www.xiaohongshu.com/explore/0123456789abcdef01234567"


def request(host, origin, *, remote="127.0.0.1", verified=None):
    return Request({"type": "http", "method": "POST", "scheme": "http", "path": "/chat", "client": (remote, 10000),
                    "headers": [(b"host", host.encode()), (b"origin", origin.encode())],
                    "state": {"home_verified_origin": verified} if verified else {}})


class XhsShareTests(unittest.IsolatedAsyncioTestCase):
    def test_only_shared_notes_and_short_links(self):
        self.assertEqual(xhs_share._shared_url(f"复制这条笔记看看 {NOTE}?xsec_token=test。"), NOTE + "?xsec_token=test")
        short = "http://xhslink.com/a/read-me"
        self.assertEqual(xhs_share._shared_url(f"看看 {short}】"), short)
        for host in ("xhslink.cn", "xhslink.com"):
            copied = f"http://{host}/o/example-123"
            self.assertEqual(xhs_share._shared_url(f"这篇给你看 {copied} 复制本条信息，打开小红书查看！"), copied)
        for url in (NOTE.replace("www.xiaohongshu.com", "www.xiaohongshu.com.invalid"),
                    NOTE.replace("www.", "someone@www."), "https://www.xiaohongshu.com/explore",
                    "https://xhslink.cn.invalid/o/example-123",
                    NOTE.replace(".com/", ".com:8080/"), "http://["):
            self.assertIsNone(xhs_share._shared_url(url))

    def test_bound_session_requires_local_or_verified_same_origin(self):
        self.assertTrue(_allows_authenticated_reads(request("localhost:8080", "http://localhost:8080")))
        self.assertFalse(_allows_authenticated_reads(request("localhost:8080", "https://not-home.invalid")))
        host = "home.invalid"
        origin = f"https://{host}"
        self.assertFalse(_allows_authenticated_reads(request(host, origin, remote="198.51.100.2")))
        self.assertTrue(_allows_authenticated_reads(request(host, origin, remote="198.51.100.2", verified=origin)))
        self.assertFalse(_allows_authenticated_reads(request(host, "https://wrong.invalid", verified=origin)))

    async def test_one_read_per_turn_and_photo_removed_after_reply_task(self):
        source = {"role": "user", "_timeline_sender": "user", "content": NOTE}
        post = {"status": "ok", "headline": "这是标题", "body": "这是正文", "image": base64.b64encode(b"\xff\xd8\xfffixture").decode()}
        scope = SimpleNamespace(allows_authenticated_reads=True)
        read = AsyncMock(return_value=post)
        with TemporaryDirectory() as folder, patch.object(xhs_share, "UPLOADS_DIR", Path(folder)), patch.object(
            xhs_share, "current_generation", return_value=scope,
        ), patch.object(xhs_share, "_read_post", read):
            async def reply():
                for _ in range(2):
                    messages = [source]
                    await xhs_share.add_shared_post(messages, NOTE, room_messages=[{"sender": "user", "content": NOTE}])
                    self.assertEqual(context_kind(messages[0]), CTX_EXTERNAL)
                    self.assertIn("这是正文", messages[0]["content"])
                    image = messages[1]["attachments"][0].removeprefix("/uploads/")
                    self.assertTrue(Path(folder, image).is_file())
                    self.assertNotIn("attachments", source)
                return image
            image = await asyncio.create_task(reply())
            await asyncio.sleep(0)
            self.assertFalse(Path(folder, image).exists())
        read.assert_awaited_once_with(NOTE)

    async def test_no_read_for_automatic_untrusted_or_model_link(self):
        read = AsyncMock()
        with patch.object(xhs_share, "_read_post", read), patch.object(xhs_share, "current_generation") as scope:
            scope.return_value = None
            await xhs_share.add_shared_post([], NOTE)
            scope.return_value = SimpleNamespace(allows_authenticated_reads=False)
            await xhs_share.add_shared_post([], NOTE)
            scope.return_value.allows_authenticated_reads = True
            await xhs_share.add_shared_post([], NOTE, room_messages=[{"sender": "connor", "content": NOTE}])
        read.assert_not_awaited()

    async def test_login_failure_belongs_to_reference_channel(self):
        read = AsyncMock(return_value={"status": "login_required"})
        with patch.object(xhs_share, "_read_post", read), patch.object(
            xhs_share, "current_generation", return_value=SimpleNamespace(allows_authenticated_reads=True),
        ):
            messages = []
            await xhs_share.add_shared_post(messages, NOTE)
        self.assertIn("没有读到正文", messages[0]["content"])
        self.assertIn("需要登录", messages[0]["content"])
        self.assertNotIn("attachments", messages[0])
