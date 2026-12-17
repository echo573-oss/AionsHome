"""聊天消息 SVG 绘图提取、安全清洗与独立附件落盘模块。

将私聊 / 聊天室消息中的 ```` ```svg ... ``` ```` 代码块或独立 ``<svg>...</svg>`` 片段：
1. 复用 ``future_letters.svg_sanitizer.sanitize_svg_illustration`` 做白名单安全清洗；
2. 以内容哈希命名保存为 ``config.UPLOADS_DIR`` 下的独立 ``.svg`` 文件（天然幂等去重）；
3. 从消息正文中剥离冗长 SVG 源码，避免后续对话上下文持续携带大量代码消耗 token。
"""
from __future__ import annotations

import hashlib
import re

import config
from future_letters.svg_sanitizer import sanitize_svg_illustration

MAX_CHAT_SVG_ATTACHMENTS = 4

# 按顺序扫描：
# 1. fenced 代码块（``` 或 ~~~）：仅当语言为 svg 时尝试提取，其他语言代码块原样跳过
# 2. 行内代码（`...`）：原样跳过
# 3. 独立完整的 <svg ...>...</svg> 片段：尝试提取
_TOKEN_RE = re.compile(
    r"(?P<fence>(?P<fence_mark>`{3,}|~{3,})[ \t]*(?P<fence_lang>[^\r\n`~]*?)[ \t]*\r?\n(?P<fence_body>[\s\S]*?)\r?\n?[ \t]*(?P=fence_mark)[ \t]*(?=\r?\n|$))"
    r"|(?P<inline>`[^`\r\n]+`)"
    r"|(?P<raw_svg><svg\b[\s\S]*?</svg>)",
    re.IGNORECASE,
)


def _save_sanitized_svg(sanitized_svg: str) -> str:
    """将已清洗的 SVG 写入当前 UPLOADS_DIR 并返回 /uploads/... URL。"""
    payload = sanitized_svg.encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()[:12]
    filename = f"svg_{digest}.svg"
    uploads_dir = config.UPLOADS_DIR
    uploads_dir.mkdir(parents=True, exist_ok=True)
    dest = uploads_dir / filename
    if not dest.exists():
        dest.write_bytes(payload)
    return f"/uploads/{filename}"


def extract_svg_attachments(text: str, *, max_items: int = MAX_CHAT_SVG_ATTACHMENTS) -> tuple[str, list[str]]:
    """从消息文本中提取并清洗 SVG，保存为独立附件文件并从正文剥离源码。

    返回 ``(cleaned_text, svg_urls)``；解析或安全校验不通过的片段会原样保留在正文中。
    """
    source = str(text or "")
    if "<svg" not in source.lower():
        return source, []

    urls: list[str] = []
    seen_urls: set[str] = set()
    extracted_count = 0

    def _try_extract(candidate: str, original: str) -> str:
        nonlocal extracted_count
        if extracted_count >= max_items:
            return original
        try:
            result = sanitize_svg_illustration(candidate)
        except ValueError:
            return original
        url = _save_sanitized_svg(result.sanitized_svg)
        extracted_count += 1
        if url not in seen_urls:
            seen_urls.add(url)
            urls.append(url)
        return ""

    def _replace(match: re.Match[str]) -> str:
        if match.group("inline") is not None:
            return match.group(0)
        if match.group("fence") is not None:
            lang = (match.group("fence_lang") or "").strip().lower().split()[0] if (match.group("fence_lang") or "").strip() else ""
            if lang != "svg":
                return match.group(0)
            return _try_extract(match.group("fence_body") or "", match.group(0))
        raw_svg = match.group("raw_svg")
        if raw_svg is not None:
            return _try_extract(raw_svg, match.group(0))
        return match.group(0)

    cleaned = _TOKEN_RE.sub(_replace, source)
    if not urls:
        return source, []
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, urls
