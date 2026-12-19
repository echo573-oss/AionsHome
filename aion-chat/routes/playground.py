"""
娱乐室后端路由 — 完全独立于主聊天
通过 MCP 协议接入外部服务，AI 自主使用工具完成用户指令
"""

import json, time, asyncio, logging, uuid

import aiosqlite, httpx

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from typing import Optional

from config import load_worldbook, SETTINGS, get_key, MODELS
from context_blocks import (
    CTX_MEMORY,
    build_persona_prefix,
    context_message,
)
from database import get_db
from private_messages import insert_private_message
from private_reply import prepare_private_reply
from ws import manager
from local_http import require_local_request
from mcp_client import mcp_manager
from system_logs import (
    append_tool_executions,
    build_tool_execution,
    logged_ai_call,
    record_generation_params,
    record_runtime_info,
    record_sent_messages,
    update_runtime_info,
)

logger = logging.getLogger("playground")

router = APIRouter(dependencies=[Depends(require_local_request)])

# ── 当前正在执行的任务（用于中断） ──
_active_tasks: dict[str, asyncio.Event] = {}  # server_name -> cancel_event


# ── Pydantic 模型 ──
class ServerRequest(BaseModel):
    server: str

class RunRequest(BaseModel):
    server: str
    instruction: str
    conv_id: Optional[str] = None
    model: str = ""  # 留空则用默认

class AddServerRequest(BaseModel):
    name: str
    type: str = "sse"   # http / sse / stdio
    url: str
    headers: dict[str, str] = Field(default_factory=dict)

class ChatReadToolsRequest(BaseModel):
    server: str
    actor: str = "aion"
    tools: list[str]

class ChatWriteToolsRequest(BaseModel):
    server: str
    actor: str = "aion"
    tools: list[str]


@router.get("/api/playground/servers/write-tools")
async def list_chat_write_tools(server: str, actor: str = "aion"):
    from mcp_client import is_chat_write_tool_name
    if actor not in ("aion", "connor"):
        return {"ok": False, "error": "未知角色"}
    if not mcp_manager.is_connected(server):
        return {"ok": False, "error": "请先连接该 MCP 服务器"}
    servers = {item["name"]: item for item in mcp_manager.list_servers()}
    if server not in servers:
        return {"ok": False, "error": "服务器不可用"}
    tools = [
        {"name": t["name"], "description": str(t.get("description") or "")[:160]}
        for t in mcp_manager.get_tools(server)
        if is_chat_write_tool_name(t.get("name", ""))
    ]
    return {"ok": True, "tools": tools, "selected": servers[server]["chat_write_grants"][actor]}


@router.post("/api/playground/servers/write-tools")
async def save_chat_write_tools(req: ChatWriteToolsRequest):
    try:
        selected = mcp_manager.set_chat_write_tools(req.server, req.tools, actor=req.actor)
        return {"ok": True, "selected": selected}
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}



# ── API: 当前服务器可授权的只读候选工具 ──
@router.get("/api/playground/servers/chat-tools")
async def list_chat_read_tools(server: str, actor: str = "aion"):
    if actor not in ("aion", "connor"):
        return {"ok": False, "error": "未知角色"}
    from mcp_client import is_chat_read_tool_name
    if not mcp_manager.is_connected(server):
        return {"ok": False, "error": "请先连接该 MCP 服务器"}
    servers = {item["name"]: item for item in mcp_manager.list_servers()}
    if server not in servers:
        return {"ok": False, "error": "服务器不可用"}
    tools = [
        {"name": t["name"], "description": t.get("description", "")[:120]}
        for t in mcp_manager.get_tools(server)
        if is_chat_read_tool_name(t.get("name", ""))
    ]
    return {"ok": True, "tools": tools, "selected": servers[server]["chat_read_grants"][actor]}


@router.post("/api/playground/servers/chat-tools")
async def save_chat_read_tools(req: ChatReadToolsRequest):
    try:
        selected = mcp_manager.set_chat_read_tools(req.server, req.tools, actor=req.actor)
        return {"ok": True, "selected": selected}
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}


# ── API: 列出 MCP Server ──
@router.get("/api/playground/servers")
async def list_servers():
    return {"servers": mcp_manager.list_servers()}


# ── API: 添加 MCP Server ──
@router.post("/api/playground/servers/add")
async def add_server(req: AddServerRequest):
    try:
        srv = mcp_manager.add_server(
            req.name.strip(), req.type.strip(), req.url.strip(), headers=req.headers
        )
        # 认证值只保存于本机配置，不通过 API 回传给浏览器。
        return {"ok": True, "server": {
            "name": srv["name"], "type": srv["type"], "enabled": srv["enabled"],
            "auth_configured": bool(srv.get("headers")),
        }}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ── API: 删除 MCP Server ──
@router.post("/api/playground/servers/remove")
async def remove_server(req: ServerRequest):
    try:
        await mcp_manager.remove_server(req.server)
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ── API: 连接 ──
@router.post("/api/playground/connect")
async def connect_server(req: ServerRequest):
    try:
        tools = await mcp_manager.connect(req.server)
        return {"ok": True, "tools": tools, "count": len(tools)}
    except Exception as e:
        logger.error(f"[Playground] 连接失败: {e}")
        return {"ok": False, "error": str(e)}


# ── API: 断开 ──
@router.post("/api/playground/disconnect")
async def disconnect_server(req: ServerRequest):
    await mcp_manager.disconnect(req.server)
    return {"ok": True}


# ── API: 中断正在执行的任务 ──
@router.post("/api/playground/stop")
async def stop_task(req: ServerRequest):
    ev = _active_tasks.get(req.server)
    if ev:
        ev.set()
        return {"ok": True}
    return {"ok": False, "error": "没有正在执行的任务"}


# ── API: 查询历史日志 ──
@router.get("/api/playground/logs")
async def get_logs(limit: int = Query(default=50, le=200)):
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT id, server, instruction, events, created_at FROM playground_logs "
            "ORDER BY created_at DESC LIMIT ?",
            (limit,)
        )
        rows = await cur.fetchall()
    result = []
    for r in rows:
        result.append({
            "id": r["id"],
            "server": r["server"],
            "instruction": r["instruction"],
            "events": json.loads(r["events"]),
            "summary": r["summary"] if "summary" in r.keys() else "",
            "created_at": r["created_at"],
        })
    return {"logs": result}


# ── API: 删除单条日志 ──
@router.delete("/api/playground/logs/{log_id}")
async def delete_log(log_id: str):
    async with get_db() as db:
        await db.execute("DELETE FROM playground_logs WHERE id = ?", (log_id,))
        await db.commit()
    return {"ok": True}


# 供应商请求里只允许这些字段；内部元数据（_ctx / _timeline_sender 等）不能外泄
_OUTBOUND_MESSAGE_KEYS = ("role", "content", "name", "tool_calls", "tool_call_id")


def _sanitize_messages(messages: list) -> list:
    """只保留供应商 API 认识的字段，剔除内部语义标记。

    娱乐室的上下文带 `_ctx` 这类内部标记（人设 / 能力 / 记忆分属不同通道），
    直接把原 dict 发出去等于把内部实现细节传给第三方，也会让严格的
    OpenAI 兼容网关报"未识别的参数"。
    """
    cleaned = []
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        cleaned.append({
            key: value for key, value in message.items()
            if key in _OUTBOUND_MESSAGE_KEYS
        })
    return cleaned


# ── messages 裁剪：防止上下文无限增长 ──
def _trim_messages(messages: list, max_chars: int = 40000) -> list:
    """
    估算总字符数，如果超限则将较早的 tool result 内容截断。
    保留最近 2 轮的 tool result 完整，更早的截断到 300 字。
    """
    total = sum(len(m.get("content", "") or "") for m in messages)
    if total <= max_chars:
        return messages

    # 找到所有 tool role 的索引
    tool_indices = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    if len(tool_indices) <= 2:
        return messages  # 只有 1-2 个 tool result，不裁剪

    # 保留最后 2 个 tool result 不动，之前的截断
    keep_from = tool_indices[-2]
    result = []
    for i, m in enumerate(messages):
        if m.get("role") == "tool" and i < keep_from:
            content = m.get("content", "") or ""
            result.append({**m, "content": content[:300] + "...（已截断）" if len(content) > 300 else content})
        else:
            result.append(m)
    return result


# ── 独立 AI 调用（带 tools 的 OpenAI 兼容格式）──
def _playground_endpoint(provider: str) -> tuple[str, dict]:
    if provider == "siliconflow":
        return "https://api.siliconflow.cn/v1/chat/completions", {
            "Authorization": f"Bearer {get_key('siliconflow')}",
            "Content-Type": "application/json",
        }
    if provider in ("aipro", "gemini"):
        return "https://vip.aipro.love/v1/chat/completions", {
            "Authorization": f"Bearer {get_key('aipro')}",
            "Content-Type": "application/json",
        }
    raise ValueError(f"不支持的 provider: {provider}")


@logged_ai_call("playground_tools")
async def _call_ai_with_tools(messages: list, tools: list, model_cfg: dict,
                               cancel_event: asyncio.Event | None = None,
                               meta: dict | None = None) -> dict:
    """
    调用 AI 模型，支持 tool_calls 返回。
    返回 { "content": str|None, "tool_calls": list|None }
    使用 OpenAI 兼容 API（硅基流动 / AiPro）进行非流式调用。
    """
    provider = model_cfg["provider"]
    model = model_cfg["model"]
    url, headers = _playground_endpoint(provider)

    # 裁剪 messages 防止上下文爆炸；并剔除内部元数据，不外泄给供应商
    trimmed = _sanitize_messages(_trim_messages(messages))
    await record_sent_messages(trimmed)

    payload = {
        "model": model,
        "messages": trimmed,
        "tools": tools,
        "temperature": 0.8,
    }
    tool_names = [
        (t.get("function") or {}).get("name")
        for t in (tools or [])
        if isinstance(t, dict) and (t.get("function") or {}).get("name")
    ]
    record_runtime_info(
        provider=provider,
        model_id=model,
        endpoint=url,
        api_interface="openai_chat_completions_tools",
        environment={"tools_count": len(tools or []), "tool_names": tool_names},
    )
    record_generation_params(
        actual_sent={
            "temperature": payload["temperature"],
            "stream": False,
            "tools_count": len(tools or []),
        },
        unsupported=("top_p", "reasoning_effort", "seed"),
    )

    async with httpx.AsyncClient(timeout=180) as client:
        resp = await client.post(url, json=payload, headers=headers)
        if resp.status_code != 200:
            err_text = resp.text[:500]
            raise RuntimeError(f"AI 调用失败 [{resp.status_code}]: {err_text}")
        data = resp.json()

    update_runtime_info({
        "response_model": data.get("model"),
        "system_fingerprint": data.get("system_fingerprint"),
        "response_id": data.get("id"),
    })
    usage = data.get("usage")
    if meta is not None and isinstance(usage, dict):
        meta["prompt_tokens"] = usage.get("prompt_tokens", 0)
        meta["completion_tokens"] = usage.get("completion_tokens", 0)
        meta["total_tokens"] = usage.get("total_tokens", 0)
        meta["raw"] = usage

    choice = data.get("choices", [{}])[0]
    msg = choice.get("message", {})
    return {
        "content": msg.get("content"),
        "tool_calls": msg.get("tool_calls"),
    }


# ── 流式文本 AI 调用（最终回复用）──
@logged_ai_call("playground_text")
async def _stream_ai_text(messages: list, model_cfg: dict, cancel_event: asyncio.Event | None = None,
                          meta: dict | None = None):
    """
    流式调用 AI（不带 tools），用于生成最终文字回复。
    """
    provider = model_cfg["provider"]
    model = model_cfg["model"]
    url, headers = _playground_endpoint(provider)
    sanitized_messages = _sanitize_messages(messages)
    await record_sent_messages(sanitized_messages)

    payload = {
        "model": model,
        "messages": sanitized_messages,
        "stream": True,
        "temperature": 0.8,
    }
    record_runtime_info(
        provider=provider,
        model_id=model,
        endpoint=url,
        api_interface="openai_chat_completions",
    )
    record_generation_params(
        actual_sent={"temperature": payload["temperature"], "stream": True},
        unsupported=("top_p", "reasoning_effort", "seed"),
    )
    runtime_updated = False

    async with httpx.AsyncClient(timeout=120) as client:
        async with client.stream("POST", url, json=payload, headers=headers) as resp:
            if resp.status_code != 200:
                body = await resp.aread()
                raise RuntimeError(f"AI 流式调用失败 [{resp.status_code}]: {body.decode()[:500]}")
            async for line in resp.aiter_lines():
                if cancel_event and cancel_event.is_set():
                    return
                if line.startswith("data: "):
                    data = line[6:]
                    if data.strip() == "[DONE]":
                        return
                    try:
                        chunk = json.loads(data)
                        if not runtime_updated and isinstance(chunk, dict):
                            if chunk.get("model") or chunk.get("system_fingerprint") or chunk.get("id"):
                                update_runtime_info({
                                    "response_model": chunk.get("model"),
                                    "system_fingerprint": chunk.get("system_fingerprint"),
                                    "response_id": chunk.get("id"),
                                })
                                if chunk.get("model"):
                                    runtime_updated = True
                        delta = chunk["choices"][0].get("delta", {}) if chunk.get("choices") else {}
                        if "content" in delta and delta["content"]:
                            yield delta["content"]
                    except Exception:
                        pass


# ── 获取最近对话上下文（出门行囊）──
async def _get_recent_chat(conv_id: str | None, limit: int = 20) -> list[dict]:
    """从最近对话取最后 N 条消息，直接返回 user/assistant 对话列表"""
    if not conv_id:
        return []

    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT role, content FROM messages WHERE conv_id = ? AND role IN ('user', 'assistant') "
            "ORDER BY created_at DESC LIMIT ?",
            (conv_id, limit)
        )
        rows = await cur.fetchall()

    if not rows:
        return []

    # DB 查询是 DESC，反转为时间顺序
    return [{"role": r["role"], "content": (r["content"] or "")[:300]} for r in reversed(rows)]


# ── 获取近期记忆 ──
async def _get_recent_memories(limit: int = 8) -> list[str]:
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT content FROM memories ORDER BY created_at DESC LIMIT ?",
            (limit,)
        )
        rows = await cur.fetchall()
    return [r["content"] for r in rows]


# ── 插入见闻消息到主聊天（作为 AI 自己的消息）──
async def _insert_system_message(conv_id: str, server_name: str, brief: str):
    if not conv_id:
        return
    now = time.time()
    msg_id = f"msg_{int(now * 1000)}_pg"
    content = f"🎮 我刚去{server_name}逛了一圈：\n\n{brief}"

    async with get_db() as db:
        msg = {"id": msg_id, "conv_id": conv_id, "role": "assistant",
               "content": content, "created_at": now, "attachments": []}
        msg, next_chat = prepare_private_reply(msg)
        event = await insert_private_message(db, msg, touch=False)
        await db.commit()
    await manager.broadcast(event, next_chat=next_chat)


# ── 获取模型配置 ──
def _get_model_cfg(model_key: str) -> dict:
    if model_key and model_key in MODELS:
        return MODELS[model_key]
    # 默认使用一个支持 tool calling 的模型
    for key in ["硅基GLM-5.1", "硅基GLM-5", "硅基Kimi2.6"]:
        if key in MODELS:
            return MODELS[key]
    # fallback
    first_key = next(iter(MODELS))
    return MODELS[first_key]


# ── SSE 核心：执行指令 ──
@router.post("/api/playground/run")
async def run_instruction(req: RunRequest):
    server = req.server
    instruction = req.instruction
    conv_id = req.conv_id
    model_cfg = _get_model_cfg(req.model)

    if not mcp_manager.is_connected(server):
        return {"ok": False, "error": f"{server} 未连接"}

    cancel_event = asyncio.Event()
    _active_tasks[server] = cancel_event

    async def event_stream():
        log_events = []  # 收集所有事件用于存库
        mem_summary = ""  # 总结内容，会存入 playground_logs
        ai_name = ""  # 在 finally 中可能需要
        try:
            # ── 1. 组装出门行囊 ──
            yield _sse("status", "正在准备出门行囊...", log_events)

            # 并行获取 近期对话 + 记忆 + 人设
            recent_chat_task = asyncio.create_task(_get_recent_chat(conv_id, 20))
            memories_task = asyncio.create_task(_get_recent_memories(8))

            wb = load_worldbook()
            recent_chat = await recent_chat_task
            memories = await memories_task

            # 组装上下文 — 与主聊天一致，用带语义标记的上下文消息，
            # 不再用 user/assistant 伪对话对注入人设
            ai_name = wb.get("ai_name", "AI")
            user_name = wb.get("user_name", "用户")

            # 核心身份 system prompt
            system_parts = []
            system_parts.append(f"你是{ai_name}，{user_name}的AI伴侣。你现在正在外出探索一个线上空间。")
            system_parts.append(f"\n【行动指南】")
            system_parts.append(f"你现在正在访问「{server}」。请根据{user_name}的指令，自主使用可用的工具进行探索和互动。")
            system_parts.append(f"每次行动后，描述你看到了什么、做了什么、有什么感受。")
            system_parts.append(f"始终保持你的性格和说话风格，像是在给{user_name}实时汇报见闻。")

            core_system = "\n".join(system_parts)

            # 人设与规则走指令通道；近期对话与记忆走资料通道
            instructions = build_persona_prefix(
                wb,
                persona_title="[系统设定 - AI人设]",
                user_title="[系统设定 - 用户信息]",
            )

            data = []
            # 注入近期对话上下文和记忆
            if recent_chat:
                chat_text = "\n".join((("用户" if m["role"]=="user" else "AI") + ": " + m["content"]) for m in recent_chat)
                message = context_message(CTX_MEMORY, f"[最近对话记录]\n{chat_text}")
                if message:
                    data.append(message)
            if memories:
                mem_text = "\n".join(f"- {m}" for m in memories)
                message = context_message(CTX_MEMORY, f"[近期记忆]\n{mem_text}")
                if message:
                    data.append(message)

            # ── 2. 工具列表 ──
            tools = mcp_manager.get_tools_for_ai(server)
            yield _sse("status", f"已获取 {len(tools)} 个工具，开始探索...", log_events)

            # ── 3. Tool calling 循环 ──
            messages = [
                {"role": "system", "content": core_system},
            ] + instructions + data + [
                {"role": "user", "content": instruction},
            ]

            max_rounds = 15  # 防止无限循环
            all_actions = []  # 记录所有行动
            pg_turn_id = f"pg_{uuid.uuid4().hex[:12]}"

            for round_i in range(max_rounds):
                if cancel_event.is_set():
                    yield _sse("error", "任务已中断", log_events)
                    return

                yield _sse("thinking", f"第 {round_i + 1} 轮思考中...", log_events)
                round_meta = {
                    "_model_key": req.model or model_cfg.get("model"),
                    "_round_index": round_i + 1,
                    "_turn_id": pg_turn_id,
                    "_conv_id": req.conv_id,
                }

                try:
                    ai_result = await _call_ai_with_tools(messages, tools, model_cfg, cancel_event, meta=round_meta)
                except Exception as e:
                    yield _sse("error", f"AI 调用失败: {str(e)}", log_events)
                    return

                if cancel_event.is_set():
                    yield _sse("error", "任务已中断", log_events)
                    return

                # AI 有文字内容
                ai_content = ai_result.get("content")

                # AI 要调用工具
                tool_calls = ai_result.get("tool_calls")

                if tool_calls:
                    # 构建 assistant message with tool_calls
                    assistant_msg = {"role": "assistant", "content": ai_content or ""}
                    assistant_msg["tool_calls"] = tool_calls
                    messages.append(assistant_msg)
                    round_tool_records = []

                    for seq_idx, tc in enumerate(tool_calls, 1):
                        func = tc.get("function", {})
                        tool_name = func.get("name", "unknown")
                        tool_args_str = func.get("arguments", "{}")
                        tc_id = tc.get("id", f"call_{int(time.time()*1000)}_{seq_idx}")

                        args_error = None
                        try:
                            tool_args = json.loads(tool_args_str) if isinstance(tool_args_str, str) else tool_args_str
                        except json.JSONDecodeError as je:
                            tool_args = {}
                            args_error = f"JSONDecodeError: {je}"

                        yield _sse("tool_call", {"name": tool_name, "args": tool_args}, log_events)

                        # 调用 MCP 工具（带超时保护）
                        t0 = time.time()
                        exec_status = "success"
                        exec_error = args_error
                        try:
                            tool_result = await asyncio.wait_for(
                                mcp_manager.call_tool(server, tool_name, tool_args),
                                timeout=60
                            )
                            result_text = "\n".join(
                                item.get("text", str(item)) for item in tool_result
                            )
                        except asyncio.TimeoutError:
                            result_text = "工具调用超时（60秒）"
                            exec_status = "error"
                            exec_error = result_text
                            logger.warning(f"[Playground] MCP tool {tool_name} 超时")
                        except Exception as e:
                            result_text = f"工具调用出错: {str(e)}"
                            exec_status = "error"
                            exec_error = f"{type(e).__name__}: {e}"
                        t1 = time.time()
                        round_tool_records.append(build_tool_execution(
                            call_id=tc_id,
                            mechanism="tool_calls+mcp",
                            tool_name=tool_name,
                            raw_command=tc,
                            parsed_action=tool_name,
                            arguments=tool_args if not args_error else {"raw_arguments": tool_args_str},
                            result=result_text,
                            status=exec_status,
                            error=exec_error,
                            started_at=t0,
                            finished_at=t1,
                            sequence=seq_idx,
                            log_id=round_meta.get("system_log_id"),
                            turn_id=pg_turn_id,
                            round_index=round_i + 1,
                            extra={"mcp_server": server},
                        ))

                        yield _sse("tool_result", {"name": tool_name, "result": result_text[:2000]}, log_events)
                        all_actions.append(f"调用 {tool_name} → {result_text[:200]}")

                        # 添加 tool result message
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tc_id,
                            "content": result_text[:4000],
                        })

                    await append_tool_executions(
                        round_meta.get("system_log_id"),
                        round_tool_records,
                        turn_id=pg_turn_id,
                        publish=True,
                    )
                    continue  # 让 AI 继续处理工具结果

                else:
                    # 没有 tool_calls → 最终回复
                    if ai_content:
                        yield _sse("text", ai_content, log_events)
                        all_actions.append(f"AI说: {ai_content[:200]}")
                        mem_summary = ai_content  # 直接用 AI 的最终回复作为见闻
                    break

            # ── 4. 后处理：插入见闻到主聊天 ──
            if mem_summary:
                yield _sse("status", "正在写入见闻...", log_events)
                await _insert_system_message(conv_id, server, mem_summary)
            elif all_actions:
                # AI 没给最终文字回复（只调了工具），用简短总结
                mem_summary = f"去{server}逛了一圈，做了{len(all_actions)}个操作"
                await _insert_system_message(conv_id, server, mem_summary)

            yield _sse("done", "探索完成！", log_events)

        except Exception as e:
            logger.error(f"[Playground] 执行异常: {e}", exc_info=True)
            yield _sse("error", f"执行异常: {str(e)}", log_events)
        finally:
            _active_tasks.pop(server, None)
            # 保存日志到数据库（包含总结）
            if log_events:
                try:
                    log_id = f"pglog_{int(time.time()*1000)}"
                    async with get_db() as db:
                        await db.execute(
                            "INSERT INTO playground_logs (id, server, instruction, events, summary, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            (log_id, server, instruction, json.dumps(log_events, ensure_ascii=False),
                             mem_summary, time.time())
                        )
                        await db.commit()
                except Exception as e:
                    logger.warning(f"[Playground] 保存日志失败: {e}")

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _sse(event: str, data, log_events: list = None) -> str:
    """构造一条 SSE 消息，同时收集到 log_events"""
    if isinstance(data, (dict, list)):
        payload = json.dumps(data, ensure_ascii=False)
    else:
        payload = json.dumps(str(data), ensure_ascii=False)
    if log_events is not None:
        log_events.append({"event": event, "data": data, "ts": time.time()})
    return f"event: {event}\ndata: {payload}\n\n"
