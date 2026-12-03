"""把本轮自己分享的小红书笔记作为资料交给当前聊天。"""

import asyncio
import base64
import binascii
from collections import OrderedDict
from io import BytesIO
import json
import re
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from config import BASE_DIR, UPLOADS_DIR
from context_blocks import CTX_EXTERNAL, CTX_TRANSCRIPT, context_kind, context_message
from generation_control import current_generation, terminate_process_tree
from link_preview import extract_urls, is_xhs_note_url
from system_logs import logged_ai_call, record_runtime_info


_READER = BASE_DIR.parent / "Connor-BrowserTool" / "src" / "xhs-share.mjs"
_BROWSER_LOCK = asyncio.Lock()
_CACHE: OrderedDict[str, tuple[float, dict]] = OrderedDict()
_CACHE_LOCK = asyncio.Lock()
_CACHE_TTL = 10 * 60


class PostUnavailable(RuntimeError):
    """把读帖失败记入独立日志，但不让它中断聊天。"""


def _shared_url(text: str) -> str | None:
    try:
        urls = extract_urls(text, limit=8)
    except ValueError:
        return None
    return next((url for url in urls if is_xhs_note_url(url)), None)


async def _read_post(url: str) -> dict:
    try:
        async with asyncio.timeout(45), _BROWSER_LOCK:
            proc = await asyncio.create_subprocess_exec(
                "node", str(_READER), "read", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                output, _ = await proc.communicate(url.encode("utf-8"))
                if proc.returncode == 0 and len(output) <= 12_100_000:
                    result = json.loads(output)
                    if isinstance(result, dict):
                        return result
            finally:
                if proc.returncode is None:
                    await terminate_process_tree(proc)
    except (OSError, TimeoutError, ValueError):
        pass
    return {"status": "unavailable"}


def _photo_bytes(value) -> bytes | None:
    if not isinstance(value, str) or not value or len(value) > 1_333_336:
        return None
    try:
        jpg = base64.b64decode(value, validate=True)
        return jpg if jpg.startswith(b"\xff\xd8\xff") and len(jpg) <= 750_000 else None
    except binascii.Error:
        return None


def _normalize_photos(post: dict) -> list[dict]:
    items = post.get("photos")
    if not isinstance(items, list):
        return []
    photos = {}
    for item in items[:24]:
        if not isinstance(item, dict) or type(page := item.get("page")) is not int or not 1 <= page <= 100:
            continue
        data = item.get("data")
        if _photo_bytes(data):
            photos.setdefault(page, {"page": page, "data": data})
    return [photos[page] for page in sorted(photos)]


@logged_ai_call("xhs_share", model="读取小红书笔记")
async def _read_with_log(url: str, result: dict, meta: dict) -> str:
    result.update(await _read_post(url))
    result["photos"] = _normalize_photos(result)
    total = result.get("total")
    if type(total) is not int or not 1 <= total <= 100:
        result["total"] = total = None
    pages = [photo["page"] for photo in result["photos"]]
    meta["读帖"] = {"状态": {"ok": "已读取", "login_required": "需要登录"}.get(result.get("status"), "未能读取"),
                 "网页图数": total, "读到页码": pages, "正文字符": len(str(result.get("body") or "")),
                 "正文过长已截取": bool(result.get("body_truncated"))}
    record_runtime_info(provider="xhs_share", api_interface="专用浏览器 · 只读图文")
    if result.get("status") != "ok":
        raise PostUnavailable(meta["读帖"]["状态"])
    return f"{meta['读帖']['状态']}，读到配图 {len(pages)} 张。"


async def read_shared_post(url: str) -> dict:
    """调用方必须先验证小家入口身份。缓存只保留原帖资料，不进入聊天记录。"""
    if not is_xhs_note_url(url):
        return {"status": "unavailable", "photos": []}
    async with _CACHE_LOCK:
        now = time.monotonic()
        for key, (stamp, _) in list(_CACHE.items()):
            if now - stamp >= _CACHE_TTL:
                del _CACHE[key]
        if url in _CACHE:
            _CACHE.move_to_end(url)
            return _CACHE[url][1]
        result: dict = {}
        try:
            await _read_with_log(url, result, {})
        except PostUnavailable:
            pass
        if result.get("status") == "ok":
            _CACHE[url] = (time.monotonic(), result)
            while len(_CACHE) > 4:
                _CACHE.popitem(last=False)
        return result


def _cover(post: dict) -> str:
    photo = next((item for item in post.get("photos", []) if item["page"] == 1), None)
    if not photo:
        return ""
    try:
        with Image.open(BytesIO(_photo_bytes(photo["data"]))) as source:
            source.thumbnail((220, 220))
            output = BytesIO()
            source.convert("RGB").save(output, "JPEG", quality=75)
        return base64.b64encode(output.getvalue()).decode("ascii")
    except (OSError, ValueError, TypeError):
        return ""


async def fill_shared_preview(text: str, attachments: list) -> list:
    """只为真人这次分享的首篇笔记增强卡片，不从模型生成的链接触发浏览器。"""
    scope = current_generation()
    url = _shared_url(text) if scope and scope.allows_authenticated_reads else None
    if not url or not any(isinstance(item, dict) and item.get("url") == url and item.get("xhs") for item in attachments):
        return attachments
    post = await read_shared_post(url)
    scope.xhs_shared_post = (url, post)
    if post.get("status") != "ok":
        return attachments
    fields = {"title": str(post.get("headline") or "小红书笔记")[:120], "author": str(post.get("author") or "")[:100],
              "description": str(post.get("body") or "")[:180], "cover": _cover(post), "photo_total": post.get("total")}
    return [{**item, **fields} if isinstance(item, dict) and item.get("url") == url and item.get("xhs") else item
            for item in attachments]


def _wanted_pages(user_text: str, total) -> set[int]:
    digits = "零一二三四五六七八九"
    pages = set()
    for relative, number in re.findall(r"(倒数\s*第?\s*|第\s*)(\d{1,2}|[一二三四五六七八九十两]{1,3})\s*(?:张|页)", user_text):
        number = number.replace("两", "二")
        if number.isdecimal():
            page = int(number)
        elif "十" in number:
            left, right = number.split("十", 1)
            if len(left) > 1 or len(right) > 1 or "十" in right:
                continue
            page = (digits.index(left) if left else 1) * 10 + (digits.index(right) if right else 0)
        elif len(number) == 1:
            page = digits.index(number)
        else:
            continue
        if relative.startswith("倒数"):
            if total is None:
                continue
            page = total + 1 - page
        if page > 0:
            pages.add(page)
    return pages


def _stage_photos(photos: list[dict]) -> dict[int, str]:
    if not photos:
        return {}
    try:
        folder = TemporaryDirectory(prefix="xhs-share-", dir=UPLOADS_DIR)
    except OSError:
        return {}
    asyncio.current_task().add_done_callback(lambda _: folder.cleanup())
    staged = {}
    for photo in photos:
        if not (jpg := _photo_bytes(photo["data"])):
            continue
        path = Path(folder.name) / f"post-{photo['page']:02}.jpg"
        try:
            path.write_bytes(jpg)
        except OSError:
            continue
        staged[photo["page"]] = f"/uploads/{path.parent.name}/{path.name}"
    return staged


async def add_shared_post(messages: list, user_text: str, *, meta: dict | None = None, room_messages: list | None = None) -> None:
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
        read = scope.xhs_shared_post = (url, await read_shared_post(url))
    _, post = read
    if post.get("status") == "ok":
        headline = str(post.get('headline') or '')[:300]
        author = str(post.get('author') or '')[:100]
        body = str(post.get('body') or '')[:12000]
        text = f"[用户分享的小红书笔记]\n标题：{headline}"
        if author:
            text += f"\n作者：{author}"
        text += f"\n正文：{body or '网页未提供正文'}"
        if post.get("body_truncated"):
            text += "\n正文过长，此处只提供前半部分。"
        total = post.get("total")
        picked = _wanted_pages(user_text, total)
        photos = post.get("photos") or []
        if picked:
            photos = [photo for photo in photos if photo["page"] in picked]
        staged = _stage_photos(photos)
        all_pages = [photo["page"] for photo in post.get("photos", [])]
        total_label = str(total) if total is not None else "未知"
        text += f"\n网页图数：{total_label}；本次读到的图页：{all_pages}。"
        delivered = []
        if staged:
            for idx in range(len(messages) - 1, -1, -1):
                message = messages[idx]
                if message.get("_timeline_sender") == "user" and url in str(message.get("content") or ""):
                    attachments = message.get("attachments") or []
                    if isinstance(attachments, str):
                        try:
                            attachments = json.loads(attachments)
                        except ValueError:
                            attachments = []
                    if isinstance(attachments, list):
                        delivered = list(staged)
                        numbered = "、".join(f"第 {page} 张" for page in delivered)
                        messages[idx] = {
                            **message, "attachments": [*attachments, *staged.values()],
                            "content": str(message.get("content") or "") + f"\n（附图按顺序对应小红书笔记：{numbered}）",
                        }
                    break
        text += f"\n本轮随消息交给模型的图页：{delivered}。"
        if picked - set(delivered):
            text += f" 未能提供用户问到的图页：{sorted(picked - set(delivered))}。"
        if meta is not None:
            meta["_ephemeral_session"] = True
            meta["小红书资料"] = {"网页图数": total, "已读图页": all_pages, "交给聊天线路的图页": delivered}
    else:
        reason = "专用浏览器需要登录小红书" if post.get("status") == "login_required" else "网页未能读取这篇笔记"
        text = f"[用户分享的小红书笔记]\n读取结果：{reason}。没有读到正文，用户也可以发截图。"
    index = next((i for i, item in enumerate(messages)
                  if context_kind(item) == CTX_TRANSCRIPT or "_timeline_sender" in item), len(messages))
    messages.insert(index, context_message(CTX_EXTERNAL, text))
