"""ElevenLabs Agents（WebRTC）私聊语音通话与 Custom LLM 回调桥接。"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import hmac
import logging
import re
import secrets
from threading import Lock
import time
from typing import Any, Mapping
from uuid import uuid4

import httpx

from ai_providers import CLI_STATUS_PREFIX, stream_ai
from config import DEFAULT_MODEL, SETTINGS, get_key, load_codex_custom_instructions, load_worldbook
from context_blocks import CTX_MEMORY, build_persona_prefix, insert_context_message
from context_builder import _build_recall_query, fetch_merged_timeline, render_merged_timeline, render_transcript_note
from database import get_db
import elevenlabs_tts
from memory import (
    build_surfacing_memories,
    fetch_source_details,
    format_recalled_memories_for_prompt,
    instant_digest,
    recall_memories,
    select_recalled_memories,
)
from tts import _has_unclosed_tag, _strip_tags
from tts_directives import strip_unsupported_directives
from ws import manager

log = logging.getLogger(__name__)

CUSTOM_LLM_PATH = "/api/voice/elevenlabs-llm/chat/completions"
MIN_SECRET_LEN = 24
AGENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,128}$")
VOICE_CALL_STYLE_HINT = (
    "[实时语音通话中] 当前正在与对方进行实时语音通话，你的回复会直接朗读出来。"
    "请像平时打电话一样用自然口语回复，简短分句，不要使用 Markdown 排版、列表、代码块或括号动作描写。"
)

_SESSION_TTL = 1800.0
_SESSION_CAP = 64
_sessions: OrderedDict[str, tuple[float, str]] = OrderedDict()
_latest_conv: tuple[float, str] | None = None
_session_lock = Lock()


class ElevenLabsAgentError(RuntimeError):
    """ElevenLabs Agents 配置或接口异常。"""


def generate_llm_secret() -> str:
    return secrets.token_urlsafe(32)


def agent_config_status() -> dict:
    enabled = bool(SETTINGS.get("elevenlabs_agent_enabled", False))
    agent_id = str(SETTINGS.get("elevenlabs_agent_agent_id") or "").strip()
    secret = str(SETTINGS.get("elevenlabs_agent_llm_secret") or "").strip()
    has_api_key = bool(get_key("elevenlabs"))
    has_secret = len(secret) >= MIN_SECRET_LEN
    configured = bool(has_api_key and AGENT_ID_RE.fullmatch(agent_id) and has_secret)
    return {
        "enabled": enabled,
        "configured": configured,
        "agent_id": agent_id,
        "has_secret": has_secret,
        "has_api_key": has_api_key,
    }


def _header_value(headers: Any, name: str) -> str:
    target = name.lower()
    if isinstance(headers, Mapping):
        for key, value in headers.items():
            if str(key).lower() == target:
                return str(value or "").strip()
        return ""
    if hasattr(headers, "get"):
        return str(headers.get(name) or headers.get(target) or "").strip()
    for raw_key, raw_val in headers or ():
        key = raw_key.decode("latin-1") if isinstance(raw_key, bytes) else str(raw_key)
        if key.lower() == target:
            return (raw_val.decode("latin-1") if isinstance(raw_val, bytes) else str(raw_val)).strip()
    return ""


def extract_bearer_token(headers: Any) -> str:
    auth = _header_value(headers, "authorization")
    if auth:
        parts = auth.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1].strip()
    return _header_value(headers, "x-elevenlabs-llm-secret")


def verify_custom_llm_headers(headers: Any) -> bool:
    if not bool(SETTINGS.get("elevenlabs_agent_enabled", False)):
        return False
    secret = str(SETTINGS.get("elevenlabs_agent_llm_secret") or "").strip()
    if len(secret) < MIN_SECRET_LEN:
        return False
    token = extract_bearer_token(headers)
    if not token:
        return False
    return hmac.compare_digest(token.encode("utf-8"), secret.encode("utf-8"))


def _prune_sessions(now: float) -> None:
    global _latest_conv
    for sid, (expires, _) in list(_sessions.items()):
        if expires <= now:
            del _sessions[sid]
    if _latest_conv and _latest_conv[0] <= now:
        _latest_conv = None


def register_agent_session(conv_id: str, *, now: float | None = None) -> str:
    global _latest_conv
    clean_conv = str(conv_id or "").strip()
    sid = f"el_{secrets.token_urlsafe(12)}"
    stamp = time.monotonic() if now is None else now
    with _session_lock:
        _prune_sessions(stamp)
        if clean_conv:
            _sessions[sid] = (stamp + _SESSION_TTL, clean_conv)
            _sessions.move_to_end(sid)
            if len(_sessions) > _SESSION_CAP:
                _sessions.popitem(last=False)
            _latest_conv = (stamp + _SESSION_TTL, clean_conv)
    return sid


def resolve_session_conv_id(extra_body: dict | None = None, *, now: float | None = None) -> str:
    extra = extra_body if isinstance(extra_body, dict) else {}
    direct_conv = str(extra.get("conv_id") or "").strip()
    if direct_conv:
        return direct_conv
    sid = str(extra.get("session_id") or "").strip()
    stamp = time.monotonic() if now is None else now
    with _session_lock:
        _prune_sessions(stamp)
        if sid and sid in _sessions:
            return _sessions[sid][1]
        if _latest_conv:
            return _latest_conv[1]
    return ""


def clear_agent_sessions() -> None:
    global _latest_conv
    with _session_lock:
        _sessions.clear()
        _latest_conv = None


async def list_agents() -> list[dict]:
    key = get_key("elevenlabs")
    if not key:
        raise ElevenLabsAgentError("请先在设置中填写 ElevenLabs API Key")
    try:
        async with asyncio.timeout(20):
            async with elevenlabs_tts.client() as conn:
                resp = await conn.get(
                    f"{elevenlabs_tts.API}/v1/convai/agents",
                    headers={"xi-api-key": key},
                )
        if resp.status_code != 200:
            raise ElevenLabsAgentError(f"读取 ElevenLabs Agent 列表失败（HTTP {resp.status_code}）")
        data = resp.json()
        agents = []
        for item in data.get("agents") or []:
            agent_id = str(item.get("agent_id") or "").strip()
            if agent_id:
                agents.append({"agent_id": agent_id, "name": str(item.get("name") or agent_id).strip()})
        return agents
    except ElevenLabsAgentError:
        raise
    except (httpx.HTTPError, TimeoutError, ValueError) as exc:
        raise ElevenLabsAgentError(f"无法连接 ElevenLabs Agent 接口：{type(exc).__name__}") from None


async def request_conversation_token(agent_id: str) -> str:
    clean_id = str(agent_id or "").strip()
    if not AGENT_ID_RE.fullmatch(clean_id):
        raise ElevenLabsAgentError("ElevenLabs Agent ID 格式无效")
    key = get_key("elevenlabs")
    if not key:
        raise ElevenLabsAgentError("请先在设置中填写 ElevenLabs API Key")
    try:
        async with asyncio.timeout(20):
            async with elevenlabs_tts.client() as conn:
                resp = await conn.get(
                    f"{elevenlabs_tts.API}/v1/convai/conversation/token",
                    headers={"xi-api-key": key},
                    params={"agent_id": clean_id},
                )
        if resp.status_code != 200:
            raise ElevenLabsAgentError(f"获取 ElevenLabs 通话令牌失败（HTTP {resp.status_code}）")
        token = str((resp.json() or {}).get("token") or "").strip()
        if not token:
            raise ElevenLabsAgentError("ElevenLabs 未返回有效通话令牌")
        return token
    except ElevenLabsAgentError:
        raise
    except (httpx.HTTPError, TimeoutError, ValueError) as exc:
        raise ElevenLabsAgentError(f"连接 ElevenLabs 获取通话令牌失败：{type(exc).__name__}") from None


class SpeechTagFilter:
    """增量过滤模型流式输出中的内部指令标签与 Markdown 排版，仅保留口语正文。"""

    def __init__(self) -> None:
        self._buffer = ""

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        if chunk.startswith(CLI_STATUS_PREFIX):
            return ""
        self._buffer += chunk
        if _has_unclosed_tag(self._buffer) and len(self._buffer) < 240:
            return ""
        return self._drain()

    def flush(self) -> str:
        if not self._buffer:
            return ""
        return self._drain()

    def _drain(self) -> str:
        raw = self._buffer
        self._buffer = ""
        cleaned = strip_unsupported_directives(_strip_tags(raw))
        return cleaned


async def ensure_private_conv_id(conv_id: str) -> str:
    clean = str(conv_id or "").strip()
    async with get_db() as db:
        if clean:
            cur = await db.execute("SELECT id FROM conversations WHERE id=?", (clean,))
            if await cur.fetchone():
                return clean
        cur = await db.execute("SELECT id FROM conversations ORDER BY updated_at DESC LIMIT 1")
        row = await cur.fetchone()
        if row:
            return str(row[0])
        now = time.time()
        new_id = f"conv_{int(now * 1000)}"
        await db.execute(
            "INSERT INTO conversations (id, title, model, created_at, updated_at) VALUES (?,?,?,?,?)",
            (new_id, "语音通话", DEFAULT_MODEL, now, now),
        )
        await db.commit()
        return new_id


async def _insert_and_broadcast_message(conv_id: str, role: str, content: str) -> dict:
    now = time.time()
    msg_id = f"msg_{int(now * 1000)}_{uuid4().hex[:6]}"
    msg_data = {
        "id": msg_id,
        "conv_id": conv_id,
        "role": role,
        "content": content,
        "created_at": now,
        "attachments": [],
    }
    async with get_db() as db:
        await db.execute(
            "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
            (msg_id, conv_id, role, content, now, "[]"),
        )
        await db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conv_id))
        await db.commit()
    try:
        await manager.broadcast({"type": "msg_created", "data": msg_data})
    except Exception:
        pass
    return msg_data


async def _build_voice_turn_history(conv_id: str, user_text: str) -> tuple[list[dict], str]:
    from routes.chat import (
        _build_private_context_messages,
        _inject_private_background_and_toc,
        _insert_private_recalled_memory,
        _load_conv_runtime_settings,
    )

    model_key, include_group = await _load_conv_runtime_settings(conv_id)
    merged = await fetch_merged_timeline(
        "aion", 24, conv_id=conv_id, include_group=include_group, include_peer_dm=include_group
    )
    history = render_merged_timeline(merged, "aion", include_note=False)
    actual_recent = [m for m in history if m.get("role") in ("user", "assistant")][-3:]

    wb = load_worldbook()
    ai_name = wb.get("ai_name") or "AI"
    user_name = wb.get("user_name") or "用户"
    prefix = build_persona_prefix(
        wb,
        persona_title=f"[系统设定 - {ai_name}人设]",
        user_title=f"[系统设定 - {user_name}信息]",
        codex_instructions=load_codex_custom_instructions(),
    )
    if prefix:
        history = prefix + history
    cap_idx = len(prefix) if prefix else 0

    context_messages = await _build_private_context_messages(
        user_name=user_name,
        ai_name=ai_name,
        model_key=model_key,
        whisper_mode=False,
        conv_id=conv_id,
        query_text=user_text,
        voice_runtime_text=VOICE_CALL_STYLE_HINT,
    )
    history[cap_idx:cap_idx] = context_messages
    inject_offset = len(context_messages)

    transcript_note = render_transcript_note()
    if transcript_note is not None:
        history.insert(cap_idx + inject_offset, transcript_note)
        inject_offset += 1

    surfaced, surfaced_ids, recalled, matched_mems, detail_text = [], set(), [], [], ""
    try:
        async with asyncio.timeout(2.5):
            digest_result = await instant_digest(actual_recent)
            recall_keywords = digest_result.get("keywords", [])
            topic = digest_result.get("topic", "")
            recall_query = _build_recall_query(
                topic,
                recall_keywords,
                query_text=user_text,
                recent_messages=actual_recent,
                status=digest_result.get("status", ""),
            )
            surfacing_topic = "" if recall_query else topic
            (surfaced, surfaced_ids), (matched_mems, _) = await asyncio.gather(
                build_surfacing_memories(surfacing_topic, recall_keywords, worldbook_persona=wb.get("ai_persona")),
                recall_memories(recall_query, query_keywords=recall_keywords, top_k=6, worldbook_persona=wb.get("ai_persona"))
                if recall_query else asyncio.sleep(0, result=([], [])),
            )
            if recall_query:
                recalled = select_recalled_memories(matched_mems, None, surfaced=surfaced, surfaced_ids=surfaced_ids)
                if (digest_result.get("is_search_needed") or digest_result.get("require_detail")) and recalled:
                    top_source = next((r for r in recalled if r.get("source_start_ts")), None)
                    detail_text = await fetch_source_details([top_source], recall_keywords) if top_source else ""
    except Exception:
        pass

    bg_count = await _inject_private_background_and_toc(
        history,
        cap_idx + inject_offset,
        conv_id=conv_id,
        merged=merged,
        surfaced=surfaced,
        recalled=recalled,
        toc_meta=None,
    )
    inject_offset += bg_count
    if recalled:
        mem_lines = format_recalled_memories_for_prompt(recalled)
        mem_block = f"[相关记忆]\n你脑海中与当前话题相关的记忆：\n{mem_lines}"
        if detail_text:
            mem_block += (
                "\n\n[记忆来源原文]\n以下是相关记忆挂载的来源原文；"
                f"旧记忆没有精确来源时才会按时间范围回退筛选原文：\n{detail_text}"
            )
        _insert_private_recalled_memory(
            history,
            cap_idx + inject_offset,
            mem_block,
            matched_mems=matched_mems,
            surfaced=surfaced,
            surfaced_ids=surfaced_ids,
            recalled=recalled,
            detail_text=detail_text,
        )
    elif detail_text:
        insert_context_message(history, cap_idx + inject_offset, CTX_MEMORY, detail_text)

    return history, model_key


async def stream_private_voice_turn(conv_id: str, user_text: str):
    """处理一轮来自 ElevenLabs Agents 的私聊通话：入库用户话 -> 调用主模型流式清洗输出 -> 入库 AI 回复。"""
    clean_user = str(user_text or "").strip()
    if not clean_user:
        return

    resolved_conv = await ensure_private_conv_id(conv_id)
    await _insert_and_broadcast_message(resolved_conv, "user", clean_user)

    history, model_key = await _build_voice_turn_history(resolved_conv, clean_user)
    usage_meta = {"_conv_id": resolved_conv, "_turn_id": f"voice_{int(time.time() * 1000)}"}
    tag_filter = SpeechTagFilter()
    spoken_parts: list[str] = []

    try:
        async for chunk in stream_ai(history, model_key, usage_meta):
            out = tag_filter.feed(chunk)
            if out:
                spoken_parts.append(out)
                yield out
        tail = tag_filter.flush()
        if tail:
            spoken_parts.append(tail)
            yield tail
    finally:
        reply_text = "".join(spoken_parts).strip()
        if reply_text:
            try:
                await asyncio.shield(_insert_and_broadcast_message(resolved_conv, "assistant", reply_text))
            except Exception:
                pass
