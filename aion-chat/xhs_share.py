"""把本轮自己分享的小红书笔记作为资料交给当前聊天。"""

import asyncio
import base64
import binascii
import json
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from config import BASE_DIR, UPLOADS_DIR
from context_blocks import CTX_EXTERNAL, CTX_TRANSCRIPT, context_kind, context_message
from generation_control import current_generation, terminate_process_tree
from link_preview import extract_urls


_READER = BASE_DIR.parent / "Connor-BrowserTool" / "src" / "xhs-share.mjs"
_BROWSER_LOCK = asyncio.Lock()
_NOTE_PATH = re.compile(r"/(?:explore|discovery/item|user/profile/[0-9a-f]{24})/[0-9a-f]{24}/?", re.I)
_SHORT_HOSTS = {"xhslink.com", "xhslink.cn"}
_SHORT_PATH = re.compile(r"/(?:(?:a|o)/)?[a-zA-Z0-9_-]+/?")


def _shared_url(text: str) -> str | None:
    try:
        urls = extract_urls(text, limit=8)
    except ValueError:
        return None
    for url in urls:
        try:
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or parsed.netloc.lower() != parsed.hostname:
                continue
            if parsed.hostname in _SHORT_HOSTS and _SHORT_PATH.fullmatch(parsed.path):
                return url
            if parsed.hostname in ("xiaohongshu.com", "www.xiaohongshu.com") and _NOTE_PATH.fullmatch(parsed.path):
                return url
        except ValueError:
            continue
    return None


async def _read_post(url: str) -> dict:
    try:
        async with asyncio.timeout(25), _BROWSER_LOCK:
            proc = await asyncio.create_subprocess_exec(
                "node", str(_READER), "read", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                output, _ = await proc.communicate(url.encode("utf-8"))
                if proc.returncode == 0 and len(output) <= 1_400_000:
                    result = json.loads(output)
                    if isinstance(result, dict):
                        return result
            finally:
                if proc.returncode is None:
                    await terminate_process_tree(proc)
    except (OSError, TimeoutError, ValueError):
        pass
    return {"status": "unavailable"}


def _stage_photo(value) -> str | None:
    if not isinstance(value, str) or not value or len(value) > 1_333_336:
        return None
    folder = None
    try:
        jpg = base64.b64decode(value, validate=True)
        if not jpg.startswith(b"\xff\xd8\xff") or len(jpg) > 1_000_000:
            return None
        folder = TemporaryDirectory(prefix="xhs-share-", dir=UPLOADS_DIR)
        path = Path(folder.name) / "post.jpg"
        path.write_bytes(jpg)
        asyncio.current_task().add_done_callback(lambda _: folder.cleanup())
        return f"/uploads/{path.parent.name}/{path.name}"
    except (OSError, binascii.Error):
        if folder:
            folder.cleanup()
        return None


async def add_shared_post(messages: list, user_text: str, *, room_messages: list | None = None) -> None:
    scope = current_generation()
    if not scope or not scope.allows_authenticated_reads or not user_text:
        return
    if room_messages is not None:
        last_user = next((row for row in reversed(room_messages) if row.get("sender") == "user"), None)
        if not last_user or last_user.get("content") != user_text:
            return
    url = _shared_url(user_text)
    if not url:
        return
    # 群聊两位伴侣共用本次分享结果；下一次发送不会借用旧结果。
    read = getattr(scope, "xhs_shared_post", None)
    if not read or read[0] != url:
        result = await _read_post(url)
        photo = _stage_photo(result.get("image")) if result.get("status") == "ok" else None
        read = scope.xhs_shared_post = (url, result, photo)
    _, post, photo = read
    if post.get("status") == "ok":
        headline = str(post.get('headline') or '')[:300]
        body = str(post.get('body') or '')[:6000]
        text = f"[用户分享的小红书笔记]\n标题：{headline}\n正文：{body or '网页未提供正文'}"
        if photo:
            for idx in range(len(messages) - 1, -1, -1):
                message = messages[idx]
                if message.get("_timeline_sender") == "user":
                    attachments = message.get("attachments") or []
                    if isinstance(attachments, str):
                        try:
                            attachments = json.loads(attachments)
                        except ValueError:
                            attachments = []
                    if isinstance(attachments, list):
                        messages[idx] = {**message, "attachments": [*attachments, photo]}
                        text += "\n本轮用户消息附上了这篇笔记的首张配图。"
                    break
    else:
        reason = "专用浏览器需要登录小红书" if post.get("status") == "login_required" else "网页未能读取这篇笔记"
        text = f"[用户分享的小红书笔记]\n读取结果：{reason}。没有读到正文，用户也可以发截图。"
    index = next((i for i, item in enumerate(messages)
                  if context_kind(item) == CTX_TRANSCRIPT or "_timeline_sender" in item), len(messages))
    messages.insert(index, context_message(CTX_EXTERNAL, text))
