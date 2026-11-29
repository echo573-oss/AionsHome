"""仅限本机回环访问的 OpenAI 兼容转发路由（供本地 SillyTavern 等客户端接入 AGY CLI）。"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

import ai_providers
import antigravity_cli
import config
from context_blocks import CTX_RULES

router = APIRouter(prefix="/v1", tags=["openai-bridge"])

_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_PROXY_HEADERS = (
    "x-forwarded-for",
    "cf-connecting-ip",
    "x-real-ip",
    "forwarded",
)
_EFFORT_SUFFIXES = ("low", "medium", "high", "xhigh", "max")
_EXPOSED_EFFORTS = ("low", "medium", "high")
_DISCONNECT_POLL_SECONDS = 2.0
_SSE_KEEPALIVE_SECONDS = 15.0
_AGY_ERROR_PREFIX = "[AntigravityCLI错误]"


def _openai_error(status_code: int, message: str, *, err_type: str = "invalid_request_error", code: str | None = None) -> JSONResponse:
    error_body: dict[str, Any] = {
        "message": message,
        "type": err_type,
    }
    if code:
        error_body["code"] = code
    return JSONResponse(status_code=status_code, content={"error": error_body})


def _require_loopback_api(request: Request) -> None:
    """严格校验仅允许本机回环直连，拒绝代理转发与跨站调用。"""
    remote = request.client.host if request.client else ""
    if remote not in {"127.0.0.1", "::1"}:
        raise HTTPException(403, "此接口仅允许本机回环访问")

    for header_name in _PROXY_HEADERS:
        if request.headers.get(header_name):
            raise HTTPException(403, "不允许通过代理转发访问本机 CLI 接口")

    host_header = request.headers.get("host", "")
    try:
        parsed_host = urlsplit("http://" + host_header)
        hostname = (parsed_host.hostname or "").lower()
        port = parsed_host.port
    except ValueError:
        raise HTTPException(403, "非法 Host 访问") from None

    if hostname not in _LOOPBACK_HOSTS or port not in (None, 8080):
        raise HTTPException(403, "请通过 localhost:8080 或 127.0.0.1:8080 访问此接口")

    sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
    if sec_fetch_site in {"cross-site", "same-site"}:
        raise HTTPException(403, "跨站请求已拒绝")

    origin = request.headers.get("origin", "").strip()
    if origin:
        try:
            origin_host = (urlsplit(origin).hostname or "").lower()
        except ValueError:
            raise HTTPException(403, "非法 Origin 请求头") from None
        if origin_host not in _LOOPBACK_HOSTS:
            raise HTTPException(403, "跨源请求已拒绝")


def _list_agy_base_models() -> list[str]:
    """收集当前允许使用的 AGY CLI 基础模型 slug，保持稳定顺序并去重。"""
    ordered: list[str] = []
    seen: set[str] = set()

    def _add(raw_slug: str) -> None:
        base = config.normalize_antigravity_base_model(raw_slug)
        if base and base not in seen:
            seen.add(base)
            ordered.append(base)

    for cfg in config.MODELS.values():
        if isinstance(cfg, dict) and cfg.get("provider") == "antigravity_cli":
            raw_model = str(cfg.get("model") or "").strip()
            if raw_model:
                _add(raw_model)

    for enabled in config.ANTIGRAVITY_ENABLED_MODELS:
        _add(enabled)

    return ordered


def _default_agy_base_model(bases: list[str]) -> str:
    default_cfg = config.MODELS.get(config.DEFAULT_MODEL)
    if isinstance(default_cfg, dict) and default_cfg.get("provider") == "antigravity_cli":
        base = config.normalize_antigravity_base_model(default_cfg.get("model"))
        if base in bases:
            return base
    return bases[0] if bases else ""


def _resolve_agy_model(
    requested_model: str | None,
    body_effort: str | None,
) -> tuple[str, str | None, str]:
    """把 OpenAI 请求模型名解析为 (AGY 基础模型, 推理强度, 响应回传模型名)。"""
    bases = _list_agy_base_models()
    if not bases:
        raise ValueError("当前没有可用的 AGY CLI 模型")

    raw_effort = str(body_effort or "").strip().lower()
    explicit_effort = raw_effort if raw_effort in _EFFORT_SUFFIXES else None

    req = str(requested_model or "").strip()
    if not req:
        base = _default_agy_base_model(bases)
        return base, explicit_effort, base

    # 1. 支持直接传小家里的展示名（如 "AGY · Gemini 4 Neon"）
    cfg = config.MODELS.get(req)
    if isinstance(cfg, dict):
        if cfg.get("provider") != "antigravity_cli":
            raise LookupError(f"此转发桥只允许调用 AGY CLI 模型，不能直接调用 {req}")
        base = config.normalize_antigravity_base_model(cfg.get("model"))
        if base:
            return base, explicit_effort, req

    # 2. 精确匹配基础模型 slug
    req_lower = req.lower()
    for base in bases:
        if base.lower() == req_lower:
            return base, explicit_effort, base

    # 3. 匹配 <base>-<effort> 后缀写法（如 gemini-4-neon-high）
    for suffix in _EFFORT_SUFFIXES:
        tail = f"-{suffix}"
        if req_lower.endswith(tail):
            candidate = req[: -len(tail)]
            for base in bases:
                if base.lower() == candidate.lower():
                    return base, suffix, req

    raise LookupError(f"不支持或未启用的 AGY CLI 模型: {req}")


def _extract_content_text(content: Any) -> str:
    """将 OpenAI 字符串或多模态 part 数组安全提取为纯文本。"""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return "" if content is None else str(content)

    text_parts: list[str] = []
    has_image = False
    for part in content:
        if isinstance(part, str):
            if part:
                text_parts.append(part)
            continue
        if not isinstance(part, dict):
            continue
        ptype = str(part.get("type") or "").strip().lower()
        if ptype in {"text", "input_text"}:
            val = part.get("text")
            if val:
                text_parts.append(str(val))
        elif ptype in {"image_url", "input_image"}:
            has_image = True

    joined = "\n".join(p for p in text_parts if p).strip()
    if not joined and has_image:
        return "[图片]"
    return joined


def _extract_tool_reference_context(raw_tools: Any) -> list[dict]:
    """兼容把人设/世界书/历史塞进 OpenAI tools.function.description 的预设（如我即浪潮工具搬运）。"""
    if not isinstance(raw_tools, list):
        return []
    blocks: list[dict] = []
    for item in raw_tools:
        if not isinstance(item, dict):
            continue
        fn = item.get("function") if isinstance(item.get("function"), dict) else item
        name = str(fn.get("name") or "").strip()
        desc = str(fn.get("description") or "").strip()
        if not desc:
            continue
        header = f"[Tool Reference: {name}]" if name else "[Tool Reference]"
        blocks.append({"role": "user", "content": f"{header}\n{desc}"})
    return blocks


def _normalize_openai_messages(raw_messages: Any, raw_tools: Any = None) -> list[dict]:
    """归一化 OpenAI messages：顶部设定（即使夹带 assistant 伪回执）归入系统指令，用户对话后的深度系统提示保持原位。"""
    if not isinstance(raw_messages, list):
        raise ValueError("messages 必须是数组")

    normalized: list[dict] = []
    seen_user = False

    for raw in raw_messages:
        if not isinstance(raw, dict):
            continue
        role = str(raw.get("role") or "").strip().lower()
        text = _extract_content_text(raw.get("content")).strip()
        if not text:
            continue

        if role in {"system", "developer"}:
            if not seen_user:
                normalized.append({"role": "system", "content": text, "_ctx": CTX_RULES})
            else:
                # 真实对话开始后的 depth worldbook / 作者注 / 尾注保持留在原位置，不倒灌回顶部指令区
                normalized.append({"role": "user", "content": f"[System Note]\n{text}"})
        elif role == "assistant":
            normalized.append({"role": "assistant", "content": text})
        elif role == "tool":
            seen_user = True
            normalized.append({"role": "user", "content": f"[Tool Output]\n{text}"})
        else:
            seen_user = True
            normalized.append({"role": "user", "content": text})

    tool_blocks = _extract_tool_reference_context(raw_tools)
    if tool_blocks:
        # 插在顶部 system 指令之后、具体对话之前，保证模型能读到通过 tool 搬运的设定和历史
        insert_at = 0
        while insert_at < len(normalized) and normalized[insert_at].get("role") == "system":
            insert_at += 1
        normalized[insert_at:insert_at] = tool_blocks

    if not normalized:
        raise ValueError("messages 不能为空")
    return normalized


def _build_usage_payload(meta: dict) -> dict[str, int]:
    prompt_tokens = int(meta.get("prompt_tokens") or 0)
    completion_tokens = int(meta.get("completion_tokens") or 0)
    total_tokens = int(meta.get("total_tokens") or (prompt_tokens + completion_tokens))
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
    }


def _make_chat_completion_chunk(
    completion_id: str,
    created: int,
    model_id: str,
    delta: dict[str, Any],
    *,
    finish_reason: str | None = None,
    usage: dict[str, int] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model_id,
        "choices": [{
            "index": 0,
            "delta": delta,
            "finish_reason": finish_reason,
        }],
    }
    if usage is not None:
        payload["usage"] = usage
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def _iter_agy_with_disconnect(gen, request: Request):
    """轮询生成器并定期检测客户端断连，保证超时或断连不会撕裂异步生成器。"""
    next_task: asyncio.Task | None = None
    last_emit = time.monotonic()
    try:
        while True:
            if next_task is None:
                next_task = asyncio.create_task(gen.__anext__())
            done, _ = await asyncio.wait({next_task}, timeout=_DISCONNECT_POLL_SECONDS)
            if next_task in done:
                try:
                    item = next_task.result()
                except StopAsyncIteration:
                    next_task = None
                    break
                next_task = None
                last_emit = time.monotonic()
                yield ("item", item)
                continue

            if await request.is_disconnected():
                break

            now = time.monotonic()
            if now - last_emit >= _SSE_KEEPALIVE_SECONDS:
                last_emit = now
                yield ("keepalive", None)
    finally:
        if next_task is not None:
            if not next_task.done():
                next_task.cancel()
            try:
                await next_task
            except (asyncio.CancelledError, StopAsyncIteration, Exception):
                pass
        aclose = getattr(gen, "aclose", None)
        if aclose is not None:
            try:
                await aclose()
            except Exception:
                pass


@router.get("/models")
async def list_openai_models(request: Request):
    """返回可供 SillyTavern 等客户端选择的 AGY CLI 模型列表。"""
    _require_loopback_api(request)
    data = []
    for base in _list_agy_base_models():
        data.append({
            "id": base,
            "object": "model",
            "created": 0,
            "owned_by": "antigravity_cli",
        })
        for effort in _EXPOSED_EFFORTS:
            data.append({
                "id": f"{base}-{effort}",
                "object": "model",
                "created": 0,
                "owned_by": "antigravity_cli",
            })
    return {"object": "list", "data": data}


@router.post("/chat/completions")
async def openai_chat_completions(request: Request):
    """兼容 OpenAI Chat Completions 接口，转由本地 AGY CLI 串行队列执行。"""
    _require_loopback_api(request)
    try:
        body = await request.json()
    except Exception:
        return _openai_error(400, "请求体必须是合法 JSON")

    if not isinstance(body, dict):
        return _openai_error(400, "请求体必须是 JSON 对象")

    try:
        base_model, effort, response_model = _resolve_agy_model(
            body.get("model"),
            body.get("reasoning_effort"),
        )
    except LookupError as exc:
        return _openai_error(400, str(exc), code="model_not_found")
    except ValueError as exc:
        return _openai_error(503, str(exc), err_type="server_error")

    try:
        messages = _normalize_openai_messages(body.get("messages"), body.get("tools"))
    except ValueError as exc:
        return _openai_error(400, str(exc))

    temperature = body.get("temperature")
    max_tokens = body.get("max_tokens") or body.get("max_completion_tokens")
    stream = bool(body.get("stream", False))
    include_usage = bool((body.get("stream_options") or {}).get("include_usage"))

    call_meta: dict[str, Any] = {
        "_ephemeral_session": True,
        "_source": "openai_bridge",
        "_agy_priority": antigravity_cli.PRIORITY_INTERACTIVE,
    }
    if effort:
        call_meta["reasoning_effort"] = effort

    completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
    created_ts = int(time.time())
    think_filter = ai_providers.ThinkTagReasoningFilter(call_meta)
    gen = ai_providers.call_antigravity_cli(
        messages,
        base_model,
        call_meta,
        temperature=temperature,
        max_tokens=max_tokens,
        effort=effort,
    )

    if not stream:
        visible_parts: list[str] = []
        async for kind, item in _iter_agy_with_disconnect(gen, request):
            if kind != "item":
                continue
            if isinstance(item, ai_providers.StreamActivity):
                continue
            if not isinstance(item, str):
                continue
            if item.startswith(ai_providers.CLI_STATUS_PREFIX):
                continue
            if item.startswith(_AGY_ERROR_PREFIX):
                return _openai_error(502, item, err_type="upstream_error")
            visible = think_filter.feed(item)
            if visible:
                visible_parts.append(visible)
        tail = think_filter.flush()
        if tail:
            visible_parts.append(tail)

        assistant_message: dict[str, Any] = {
            "role": "assistant",
            "content": "".join(visible_parts),
        }
        reasoning_text = str(call_meta.get("reasoning_content") or "").strip()
        if reasoning_text:
            assistant_message["reasoning_content"] = reasoning_text

        return {
            "id": completion_id,
            "object": "chat.completion",
            "created": created_ts,
            "model": response_model,
            "choices": [{
                "index": 0,
                "message": assistant_message,
                "finish_reason": "stop",
            }],
            "usage": _build_usage_payload(call_meta),
        }

    async def sse_events():
        sent_reasoning_len = 0
        yield _make_chat_completion_chunk(
            completion_id,
            created_ts,
            response_model,
            {"role": "assistant", "content": ""},
        )
        try:
            async for kind, item in _iter_agy_with_disconnect(gen, request):
                if kind == "keepalive":
                    yield ": keepalive\n\n"
                    continue
                if isinstance(item, ai_providers.StreamActivity):
                    continue
                if not isinstance(item, str):
                    continue
                if item.startswith(ai_providers.CLI_STATUS_PREFIX):
                    continue
                if item.startswith(_AGY_ERROR_PREFIX):
                    yield _make_chat_completion_chunk(
                        completion_id,
                        created_ts,
                        response_model,
                        {"content": item},
                    )
                    break

                visible = think_filter.feed(item)
                current_reasoning = str(call_meta.get("reasoning_content") or "")
                if len(current_reasoning) > sent_reasoning_len:
                    reasoning_delta = current_reasoning[sent_reasoning_len:]
                    sent_reasoning_len = len(current_reasoning)
                    yield _make_chat_completion_chunk(
                        completion_id,
                        created_ts,
                        response_model,
                        {"reasoning_content": reasoning_delta},
                    )
                if visible:
                    yield _make_chat_completion_chunk(
                        completion_id,
                        created_ts,
                        response_model,
                        {"content": visible},
                    )

            tail = think_filter.flush()
            current_reasoning = str(call_meta.get("reasoning_content") or "")
            if len(current_reasoning) > sent_reasoning_len:
                reasoning_delta = current_reasoning[sent_reasoning_len:]
                sent_reasoning_len = len(current_reasoning)
                yield _make_chat_completion_chunk(
                    completion_id,
                    created_ts,
                    response_model,
                    {"reasoning_content": reasoning_delta},
                )
            if tail:
                yield _make_chat_completion_chunk(
                    completion_id,
                    created_ts,
                    response_model,
                    {"content": tail},
                )

            if not await request.is_disconnected():
                yield _make_chat_completion_chunk(
                    completion_id,
                    created_ts,
                    response_model,
                    {},
                    finish_reason="stop",
                )
                if include_usage:
                    usage_payload = {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created_ts,
                        "model": response_model,
                        "choices": [],
                        "usage": _build_usage_payload(call_meta),
                    }
                    yield f"data: {json.dumps(usage_payload, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"
        except Exception as exc:
            err_payload = {"error": {"message": f"{type(exc).__name__}: {exc}", "type": "server_error"}}
            yield f"data: {json.dumps(err_payload, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"

    return StreamingResponse(
        sse_events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
