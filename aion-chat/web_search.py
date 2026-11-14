from __future__ import annotations

import asyncio
import os
import re
from typing import Any

import httpx

from config import SETTINGS
from expressive_voice_markup import LEGACY_OPEN, OPEN, VOICE_SPAN


TAVILY_SEARCH_URL = "https://api.tavily.com/search"
TAVILY_EXTRACT_URL = "https://api.tavily.com/extract"
WEB_SEARCH_CMD_PATTERN = re.compile(r"\[WEB_SEARCH\s*[：:]\s*([^\]]+)\]", re.IGNORECASE)
WEB_EXTRACT_CMD_PATTERN = re.compile(r"\[WEB_EXTRACT\s*[：:]\s*([^\]]+)\]", re.IGNORECASE)
# 搜索指令的选项段：[WEB_SEARCH:查询|选项]。沿用 [MEMORY_SEARCH:查询|选项] 的写法。
WEB_SEARCH_OPTION_SEPARATOR = re.compile(r"[|｜]")
_WEB_CMD_START_RE = re.compile(
    rf"(?P<voice>{OPEN}|{LEGACY_OPEN})|"
    r"(?:\[|［|【)\s*(?:(?:WEB_SEARCH|WEB_EXTRACT|WEATHER|MEMORY_SEARCH|SELFIE|DRAW)\s*[：:]|BAND_VIBRATE\s*:"
    r"|BAND_NOTE_(?:SINGLE|CALL)\s*[：:]|APP_(?:LOCK|TEMP_UNLOCK|UNLOCK)\s*:"
    r"|DEVICE_(?:LOCK|TEMP_UNLOCK)\s*:|DEVICE_UNLOCK"
    r"|(?:COME_HOME|LOOK_AT_ME)\s*:"
    r"|拍拍抱枕:|PAT\s*[：:]|小游戏\s*[：:])",
    re.IGNORECASE,
)
_MAX_QUERIES = 3
_MAX_EXTRACT_URLS = 3
_SEARCH_MAX_CHARS_PER_ITEM = 1000
_EXTRACT_SINGLE_MAX_CHARS = 12000
_EXTRACT_TOTAL_BUDGET_CHARS = 18000
_EXTRACT_MIN_CHARS_PER_ITEM = 5000
# Tavily 支持的取值，模型给的非法值一律忽略。
_TAVILY_TOPICS = {"general", "news", "finance"}
_TAVILY_TIME_RANGES = {"day", "week", "month", "year"}
_TAVILY_SEARCH_DEPTHS = {"basic", "advanced", "fast", "ultra-fast"}
_TAVILY_EXTRACT_DEPTHS = {"basic", "advanced"}


class TavilyError(RuntimeError):
    pass


def tavily_api_key() -> str:
    return (SETTINGS.get("tavily_api_key") or os.environ.get("TAVILY_API_KEY") or "").strip()


def is_web_search_available() -> bool:
    return bool(tavily_api_key())


def parse_web_search_command(raw: str) -> tuple[str, dict[str, Any]]:
    """拆出 [WEB_SEARCH:查询|选项] 里的查询文本和 Tavily 参数。

    选项沿用 [MEMORY_SEARCH:查询|选项] 的写法，用 | 分隔，键值对用 = 连接。
    非法或无法识别的选项直接丢弃，不影响查询本身。
    """
    text = (raw or "").strip()
    if not text:
        return "", {}
    parts = [part.strip() for part in WEB_SEARCH_OPTION_SEPARATOR.split(text)]
    query = parts[0]
    options: dict[str, Any] = {}
    for option in parts[1:]:
        if not option:
            continue
        key, _, value = option.partition("=")
        key = key.strip().lower()
        value = value.strip()
        if key == "fresh" and not value:
            # 简写：总是实时抓取，不走缓存副本。
            options["max_age_hours"] = 0
        elif key == "topic" and value.lower() in _TAVILY_TOPICS:
            options["topic"] = value.lower()
        elif key == "time_range" and value.lower() in _TAVILY_TIME_RANGES:
            options["time_range"] = value.lower()
        elif key == "max_age_hours":
            try:
                hours = int(value)
            except ValueError:
                continue
            if -1 <= hours <= 720:
                options["max_age_hours"] = hours
        elif key == "depth" and value.lower() in _TAVILY_SEARCH_DEPTHS:
            options["search_depth"] = value.lower()
    return query, options


def parse_web_extract_command(raw: str) -> tuple[str, dict[str, Any]]:
    """拆出 [WEB_EXTRACT:URL|选项] 里的网址和 Tavily Extract 参数。"""
    text = (raw or "").strip()
    if not text:
        return "", {}
    parts = [part.strip() for part in WEB_SEARCH_OPTION_SEPARATOR.split(text)]
    url = parts[0].strip().strip("<>").strip()
    options: dict[str, Any] = {}
    for option in parts[1:]:
        if not option:
            continue
        key, sep, value = option.partition("=")
        key = key.strip().lower()
        value = value.strip()
        if key == "advanced" and not sep:
            options["extract_depth"] = "advanced"
        elif key == "depth" and value.lower() in _TAVILY_EXTRACT_DEPTHS:
            options["extract_depth"] = value.lower()
        elif key == "query" and value:
            options["query"] = value
    return url, options


def clean_web_command_text(text: str) -> str:
    cleaned = WEB_SEARCH_CMD_PATTERN.sub("", text or "")
    cleaned = WEB_EXTRACT_CMD_PATTERN.sub("", cleaned)
    return cleaned.strip()


def _command_dedupe_key(kind: str, target: str, options: dict[str, Any]) -> tuple[str, str]:
    normalized = target.casefold() if kind == "search" else target
    opts = tuple(sorted((k, str(v)) for k, v in options.items()))
    return kind, f"{normalized}|{opts}"


def web_command_keys(searches: list[str], extracts: list[str]) -> set[tuple[str, str]]:
    """计算一组搜索/网页读取指令的规范化去重键。"""
    keys: set[tuple[str, str]] = set()
    for raw in searches:
        query, options = parse_web_search_command(str(raw or ""))
        if query:
            keys.add(_command_dedupe_key("search", query, options))
    for raw in extracts:
        url, options = parse_web_extract_command(str(raw or ""))
        if url:
            keys.add(_command_dedupe_key("extract", url, options))
    return keys


def _collect_unique_commands(
    raw_items: list[str],
    *,
    kind: str,
    seen: set[tuple[str, str]] | None = None,
) -> list[tuple[str, str, dict[str, Any]]]:
    """按类型解析、去重并截断一组联网指令，返回 `(原始文本, 目标, 选项)`。"""
    specs = {
        "search": (parse_web_search_command, _MAX_QUERIES),
        "extract": (parse_web_extract_command, _MAX_EXTRACT_URLS),
    }
    parser, limit = specs[kind]
    tracked = seen if seen is not None else set()
    collected: list[tuple[str, str, dict[str, Any]]] = []
    for raw in raw_items:
        text = str(raw or "").strip()
        if not text:
            continue
        target, options = parser(text)
        if not target:
            continue
        key = _command_dedupe_key(kind, target, options)
        if key in tracked:
            continue
        tracked.add(key)
        collected.append((text, target, options))
        if len(collected) >= limit:
            break
    return collected


def extract_followup_web_commands(
    text: str,
    *,
    executed_keys: set[tuple[str, str]] | None = None,
) -> tuple[list[str], list[str]]:
    """从后续回复中提取尚未执行过的联网搜索或网页读取指令。"""
    seen = set(executed_keys or ())
    searches = [
        raw
        for raw, _, _ in _collect_unique_commands(
            WEB_SEARCH_CMD_PATTERN.findall(text or ""),
            kind="search",
            seen=seen,
        )
    ]
    extracts = [
        raw
        for raw, _, _ in _collect_unique_commands(
            WEB_EXTRACT_CMD_PATTERN.findall(text or ""),
            kind="extract",
            seen=seen,
        )
    ]
    return searches, extracts


def followup_web_verification_hint(remaining_rounds: int) -> str:
    """根据剩余追查轮数生成联网结果回灌时的二次指令约束。"""
    if remaining_rounds > 0:
        return (
            "如果以上结果已足以回答，请不要再输出 [WEB_SEARCH:...] 或 [WEB_EXTRACT:...]。"
            "只有当确实还有关键网页正文未读取、或必须继续核实时，才可再输出一次指令补充读取。"
        )
    return "本轮请直接根据以上结果回答，不要再输出 [WEB_SEARCH:...] 或 [WEB_EXTRACT:...]。"


def format_tavily_context(payload: dict, *, kind: str = "search", max_chars_per_item: int = 700) -> str:
    if not isinstance(payload, dict):
        return "【联网搜索结果】\n系统没有收到有效结果。"

    title = "联网搜索结果" if kind == "search" else "网页读取结果"
    lines = [f"【{title}】"]
    query = _clean_text(payload.get("query"))
    if query:
        lines.append(f"查询：{query}")

    answer = _clean_text(payload.get("answer"))
    if answer:
        lines.append(f"简短答案：{_truncate(answer, max_chars_per_item)}")

    results = payload.get("results")
    if not isinstance(results, list):
        results = []

    for idx, item in enumerate(results[:5], start=1):
        if not isinstance(item, dict):
            continue
        item_title = _clean_text(item.get("title")) or _clean_text(item.get("url")) or f"结果 {idx}"
        url = _clean_text(item.get("url"))
        date = _clean_text(item.get("published_date"))
        if kind == "extract":
            snippet = _clean_text(item.get("raw_content") or item.get("content"))
        else:
            snippet = _clean_text(item.get("content") or item.get("snippet") or item.get("description"))
        lines.append("")
        lines.append(f"{idx}. {item_title}")
        if url:
            lines.append(f"URL：{url}")
        if date:
            lines.append(f"发布时间：{date}")
        if snippet:
            truncated = _truncate(snippet, max_chars_per_item)
            if kind == "extract" and len(snippet) > max_chars_per_item:
                lines.append(f"内容：{truncated}\n（网页正文共 {len(snippet)} 字符，已截取前 {max_chars_per_item} 字符）")
            else:
                lines.append(f"内容：{truncated}")

    failed = payload.get("failed_results")
    if isinstance(failed, list) and failed:
        lines.append("")
        lines.append(f"未成功读取：{len(failed)} 个来源")
        for item in failed[:5]:
            if isinstance(item, dict):
                f_url = _clean_text(item.get("url"))
                f_err = _clean_text(item.get("error") or item.get("reason") or item.get("detail"))
                if f_url and f_err:
                    lines.append(f"- {f_url}（{f_err}）")
                elif f_url:
                    lines.append(f"- {f_url}")
                elif f_err:
                    lines.append(f"- {f_err}")
            elif item:
                lines.append(f"- {_clean_text(item)}")

    usage = payload.get("usage")
    if isinstance(usage, dict) and usage.get("credits") is not None:
        lines.append("")
        lines.append(f"本次 Tavily credits：{usage.get('credits')}")

    return "\n".join(lines).strip()


def format_web_system_message(actor_name: str, searches: list[str], extracts: list[str]) -> str:
    parts: list[str] = []
    for raw in searches[:_MAX_QUERIES]:
        query, _ = parse_web_search_command(raw)
        if query.strip():
            parts.append(f"搜索「{query.strip()}」")
    for raw in extracts[:_MAX_EXTRACT_URLS]:
        url, _ = parse_web_extract_command(raw)
        if url.strip():
            parts.append(f"读取网页「{url.strip()}」")
    action = "、".join(parts) if parts else "联网查询"
    return f"{actor_name}发起了联网搜索：{action}"


async def tavily_search(
    query: str,
    *,
    max_results: int = 5,
    timeout: float = 30.0,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    query = query.strip()
    if not query:
        raise TavilyError("搜索内容为空")
    key = tavily_api_key()
    if not key:
        raise TavilyError("未配置 Tavily API key")
    payload = {
        "query": query,
        # 让 Tavily 按查询意图自动配置 topic / time_range 等参数；默认使用 advanced 深度，显式传入的选项优先。
        "auto_parameters": True,
        "search_depth": "advanced",
        "max_results": max(1, min(8, int(max_results or 5))),
        "include_answer": True,
        "include_raw_content": False,
        "include_images": False,
        "include_usage": True,
    }
    payload.update(options or {})
    try:
        return await _post_tavily(TAVILY_SEARCH_URL, key, payload, timeout=timeout)
    except TavilyError as error:
        # 免费额度下 max_age_hours 的实时抓取可能因容量被拒（434）。退回缓存副本重试，
        # 保住这次搜索本身，而不是整条失败。
        if "max_age_hours" not in payload or "[434]" not in str(error):
            raise
        retry = {k: v for k, v in payload.items() if k != "max_age_hours"}
        return await _post_tavily(TAVILY_SEARCH_URL, key, retry, timeout=timeout)


async def tavily_extract(
    url: str,
    *,
    query: str = "",
    extract_depth: str = "advanced",
    timeout: float = 30.0,
) -> dict[str, Any]:
    url = url.strip()
    if not url:
        raise TavilyError("网页地址为空")
    key = tavily_api_key()
    if not key:
        raise TavilyError("未配置 Tavily API key")
    depth = extract_depth.strip().lower() if isinstance(extract_depth, str) else "advanced"
    if depth not in _TAVILY_EXTRACT_DEPTHS:
        depth = "advanced"
    payload: dict[str, Any] = {
        "urls": [url],
        "extract_depth": depth,
        "format": "markdown",
        "include_images": False,
        "include_usage": True,
        "timeout": min(max(timeout, 1.0), 60.0),
    }
    if query.strip():
        payload["query"] = query.strip()
        payload["chunks_per_source"] = 3
    try:
        return await _post_tavily(TAVILY_EXTRACT_URL, key, payload, timeout=timeout + 5)
    except TavilyError as error:
        if depth != "advanced" or "[434]" not in str(error):
            raise
        retry = dict(payload, extract_depth="basic")
        return await _post_tavily(TAVILY_EXTRACT_URL, key, retry, timeout=timeout + 5)


def _extract_char_limit(url_count: int) -> int:
    if url_count <= 1:
        return _EXTRACT_SINGLE_MAX_CHARS
    return min(
        _EXTRACT_SINGLE_MAX_CHARS,
        max(_EXTRACT_MIN_CHARS_PER_ITEM, _EXTRACT_TOTAL_BUDGET_CHARS // url_count),
    )


def _prepare_web_tasks(
    searches: list[str],
    extracts: list[str],
) -> tuple[list[tuple[str, dict[str, Any]]], list[tuple[str, dict[str, Any]]]]:
    search_tasks = [
        (query, options)
        for _, query, options in _collect_unique_commands(searches, kind="search")
    ]
    extract_tasks = [
        (url, options)
        for _, url, options in _collect_unique_commands(extracts, kind="extract")
    ]
    return search_tasks, extract_tasks


async def run_web_commands(searches: list[str], extracts: list[str]) -> list[str]:
    search_tasks, extract_tasks = _prepare_web_tasks(searches, extracts)
    if not search_tasks and not extract_tasks:
        return []

    extract_max_chars = _extract_char_limit(len(extract_tasks))

    async def _run_search(query: str, options: dict[str, Any]) -> str:
        payload = await tavily_search(query, options=options)
        return format_tavily_context(payload, kind="search", max_chars_per_item=_SEARCH_MAX_CHARS_PER_ITEM)

    async def _run_extract(url: str, options: dict[str, Any]) -> str:
        payload = await tavily_extract(
            url,
            query=options.get("query", ""),
            extract_depth=options.get("extract_depth", "advanced"),
        )
        return format_tavily_context(payload, kind="extract", max_chars_per_item=extract_max_chars)

    specs: list[tuple[str, str]] = (
        [("search", query) for query, _ in search_tasks]
        + [("extract", url) for url, _ in extract_tasks]
    )
    coros = (
        [_run_search(query, options) for query, options in search_tasks]
        + [_run_extract(url, options) for url, options in extract_tasks]
    )
    outcomes = await asyncio.gather(*coros, return_exceptions=True)

    contexts: list[str] = []
    errors: list[BaseException] = []
    success_count = 0
    for (kind, target), outcome in zip(specs, outcomes):
        if isinstance(outcome, BaseException):
            errors.append(outcome)
            if kind == "search":
                contexts.append(f"【联网搜索结果】\n查询：{target}\n搜索失败：{outcome}")
            else:
                contexts.append(f"【网页读取结果】\nURL：{target}\n读取失败：{outcome}")
        else:
            success_count += 1
            contexts.append(outcome)

    if success_count == 0 and errors:
        raise errors[0]
    return contexts


class WebCommandStreamFilter:
    """Suppress hidden tool tags from streamed UI and TTS chunks."""

    def __init__(self):
        self._pending = ""
        self._in_command = False

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        buf = self._pending + chunk
        self._pending = ""
        out: list[str] = []

        while buf:
            if self._in_command:
                ends = [pos for pos in (buf.find("]"), buf.find("］"), buf.find("】")) if pos >= 0]
                end = min(ends) if ends else -1
                if end < 0:
                    return "".join(out)
                buf = buf[end + 1:]
                self._in_command = False
                continue

            match = _WEB_CMD_START_RE.search(buf)
            if match:
                out.append(buf[:match.start()])
                if match['voice']:
                    voice = VOICE_SPAN.match(buf, match.start())
                    if not (voice['close'] or voice['legacy_close']):
                        self._pending = buf[match.start():]
                        return "".join(out)
                    buf = buf[voice.end():]
                    continue
                buf = buf[match.end():]
                self._in_command = True
                continue

            keep = _possible_command_prefix_len(buf)
            if keep:
                out.append(buf[:-keep])
                self._pending = buf[-keep:]
            else:
                out.append(buf)
            break

        return "".join(out)

    def flush(self) -> str:
        pending = self._pending
        self._pending = ""
        if VOICE_SPAN.match(pending):
            return ""
        if self._in_command:
            self._in_command = False
            return ""
        return pending


async def _post_tavily(url: str, key: str, payload: dict[str, Any], *, timeout: float) -> dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(url, json=payload, headers=headers)
    if resp.status_code >= 400:
        detail = resp.text[:300]
        raise TavilyError(f"Tavily 请求失败 [{resp.status_code}]: {detail}")
    data = resp.json()
    if not isinstance(data, dict):
        raise TavilyError("Tavily 返回了非 JSON 对象")
    return data


def _clean_text(value: Any) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _truncate(text: str, max_chars: int) -> str:
    max_chars = max(80, int(max_chars or 700))
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + "..."


def _possible_command_prefix_len(text: str) -> int:
    voice_prefix = re.search(r'[\[【［]语(?:音\s*)?$', text)
    if voice_prefix:
        return len(voice_prefix[0])
    # Keep an incomplete memory tag even when whitespace arrives in its own chunk.
    memory_prefix = re.search(r"[\[［【]\s*([A-Za-z_]*)\s*$", text)
    if memory_prefix and "MEMORY_SEARCH".startswith(memory_prefix.group(1).upper()):
        return len(text) - memory_prefix.start()
    memory_probes = tuple(
        f"{opening}{spacing}MEMORY_SEARCH{colon}"
        for opening in ("[", "［", "【")
        for spacing in ("", " ")
        for colon in (":", "：")
    )
    probes = (
        "[WEB_SEARCH:", "[WEB_SEARCH：", "[WEB_EXTRACT:", "[WEB_EXTRACT：",
        "[WEATHER:", "[WEATHER：",
        "[BAND_VIBRATE:", "[SELFIE:", "[DRAW:",
        "[BAND_NOTE_SINGLE:", "[BAND_NOTE_SINGLE：",
        "[BAND_NOTE_CALL:", "[BAND_NOTE_CALL：",
        "[APP_LOCK:", "[APP_TEMP_UNLOCK:", "[APP_UNLOCK:",
        "[DEVICE_LOCK:", "[DEVICE_TEMP_UNLOCK:", "[DEVICE_UNLOCK]",
        "[COME_HOME:", "[LOOK_AT_ME:",
        "[拍拍抱枕:", "[PAT:", "[PAT：", "[小游戏:", "[小游戏：",
    ) + memory_probes
    max_len = min(len(text), max(len(item) for item in probes) - 1)
    upper = text.upper()
    for size in range(max_len, 0, -1):
        suffix = upper[-size:]
        if any(probe.upper().startswith(suffix) for probe in probes):
            return size
    return 0
