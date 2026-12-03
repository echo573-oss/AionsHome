import asyncio
import base64
from collections import OrderedDict
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, Request
import httpx

import xhs_share
from context_blocks import CTX_EXTERNAL, context_kind
from generation_control import _allows_authenticated_reads
from link_preview import build_link_preview_attachments
from routes import xhs_lite as xhs_routes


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

    def test_page_numbers_allow_full_width_digits_and_counting_from_end(self):
        self.assertEqual(xhs_share._wanted_pages("第２张和倒数第二张", 8), {2, 7})

    async def test_one_read_per_turn_and_photo_removed_after_reply_task(self):
        source = {"role": "user", "_timeline_sender": "user", "content": NOTE}
        image = base64.b64encode(b"\xff\xd8\xfffixture").decode()
        post = {"status": "ok", "headline": "这是标题", "body": "这是正文", "total": 3,
                "photos": [{"page": 3, "data": image}, {"page": 1, "data": image}]}
        scope = SimpleNamespace(allows_authenticated_reads=True)
        read = AsyncMock(return_value=post)
        with TemporaryDirectory() as folder, patch.object(xhs_share, "UPLOADS_DIR", Path(folder)), patch.object(
            xhs_share, "current_generation", return_value=scope,
        ), patch.object(xhs_share, "_read_post", read), patch.object(xhs_share, "_CACHE", OrderedDict()):
            async def reply():
                initial = await build_link_preview_attachments(NOTE)
                self.assertTrue(initial[0]["xhs"])
                preview = await xhs_share.fill_shared_preview(NOTE, initial)
                self.assertEqual(preview[0]["title"], "这是标题")
                self.assertNotIn("photos", preview[0])
                for _ in range(2):
                    messages = [source]
                    meta = {"_room_log": {"room_id": "room"}}
                    await xhs_share.add_shared_post(messages, NOTE, meta=meta, room_messages=[{"sender": "user", "content": NOTE}])
                    self.assertEqual(context_kind(messages[0]), CTX_EXTERNAL)
                    self.assertIn("这是正文", messages[0]["content"])
                    paths = [x.removeprefix("/uploads/") for x in messages[1]["attachments"]]
                    self.assertEqual([Path(path).name for path in paths], ["post-01.jpg", "post-03.jpg"])
                    self.assertTrue(all(Path(folder, path).is_file() for path in paths))
                    self.assertNotIn("attachments", source)
                    self.assertTrue(meta["_ephemeral_session"])
                    self.assertEqual(meta["小红书资料"]["交给聊天线路的图页"], [1, 3])
                followup = [source]
                await xhs_share.add_shared_post(followup, f"{NOTE}\n倒数第一张写的什么？")
                self.assertEqual(len(followup[1]["attachments"]), 1)
                self.assertTrue(followup[1]["attachments"][0].endswith("post-03.jpg"))
                other = [{"role": "user", "_timeline_sender": "user", "content": "换个话题"}]
                await xhs_share.add_shared_post(other, "换个话题")
                self.assertEqual(len(other), 1)
                self.assertNotIn("attachments", other[0])
                return paths
            paths = await asyncio.create_task(reply())
            await asyncio.sleep(0)
            self.assertTrue(all(not Path(folder, path).exists() for path in paths))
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
        ), patch.object(xhs_share, "_CACHE", OrderedDict()):
            messages = []
            await xhs_share.add_shared_post(messages, NOTE)
        self.assertIn("没有读到正文", messages[0]["content"])
        self.assertIn("需要登录", messages[0]["content"])
        self.assertNotIn("attachments", messages[0])

    async def test_details_endpoint_is_same_origin_only_and_not_cacheable(self):
        app = FastAPI()
        app.include_router(xhs_routes.router)
        reader = AsyncMock(return_value={"status": "ok", "body": "正文", "total": 3, "photos": []})
        path = "/api/xhs-lite/shared-note"
        origin = "http://localhost:8080"
        with patch.object(xhs_routes, "read_shared_post", reader):
            transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
            async with httpx.AsyncClient(transport=transport, base_url=origin) as client:
                denied = await client.post(path, json={"url": NOTE})
                self.assertEqual(denied.status_code, 403)
                invalid = await client.post(path, headers={"Origin": origin}, json={"url": "https://other.invalid/note"})
                self.assertEqual(invalid.status_code, 422)
                allowed = await client.post(path, headers={"Origin": origin}, json={"url": NOTE})
                self.assertEqual(allowed.status_code, 200)
                self.assertEqual(allowed.headers["cache-control"], "no-store")
                self.assertEqual(allowed.json()["total"], 3)
        reader.assert_awaited_once_with(NOTE)
