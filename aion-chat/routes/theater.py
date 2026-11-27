"""
小剧场路由：完全独立于主聊天，不涉及记忆库 / 系统能力 / 日程 / 摄像头等
仅保留：对话 CRUD、消息 CRUD、SSE 流式 AI 回复、TTS
"""

import json, time, asyncio, uuid
from datetime import datetime
from typing import Annotated, Literal, Optional, List
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from config import (
    CODEX_INSTRUCTIONS_HEADER,
    DATA_DIR,
    DEFAULT_MODEL,
    MODELS,
    SETTINGS,
    THEATER_TTS_CACHE_DIR,
    THEATER_TTS_SEGMENT_DELETE_DELAY_SECONDS,
    atomic_write_json,
    load_codex_custom_instructions,
    load_worldbook,
)
from database import get_db
from ws import manager
import theater_studio
import theater_lore
import theater_presets
import theater_toc
import theater_director
import theater_export
import theater_rp
from ai_providers import stream_ai, CLI_STATUS_PREFIX
from stream_safety import (
    THEATER_STREAM_POLICY,
    StreamSafetyResult,
    consume_safe_stream,
)
from tts import TTSStreamer
from theater_tts_cache import delete_message_audio_files, list_message_audio_segments
from background_tasks import spawn
from system_logs import theater_log_context
from theater_logs import purge_conversation as purge_theater_logs

router = APIRouter(prefix="/api/theater", tags=["theater"])

THEATER_TTS_MIN_CHARS = 300
THEATER_TTS_MAX_CHARS = 500
THEATER_TTS_AUDIO_PREFIX = "/api/theater/tts/audio"
_active_theater_tts: dict[str, tuple[str, TTSStreamer]] = {}
_deleted_theater_conversations: set[str] = set()
_active_generations: dict[str, dict[str, object]] = {}


def _register_generation(conv_id: str, msg_id: str) -> asyncio.Event:
    cancel_event = asyncio.Event()
    prev = _active_generations.get(conv_id)
    if prev and isinstance(prev.get("cancel_event"), asyncio.Event):
        prev["cancel_event"].set()
    _active_generations[conv_id] = {"msg_id": msg_id, "cancel_event": cancel_event}
    return cancel_event


def _unregister_generation(conv_id: str, cancel_event: asyncio.Event) -> None:
    cur = _active_generations.get(conv_id)
    if cur and cur.get("cancel_event") is cancel_event:
        _active_generations.pop(conv_id, None)


def _stop_generation(conv_id: str) -> bool:
    cur = _active_generations.get(conv_id)
    stopped = False
    if cur and isinstance(cur.get("cancel_event"), asyncio.Event):
        cur["cancel_event"].set()
        stopped = True
    _cancel_theater_tts_for_conversation(conv_id)
    return stopped


async def _cancellable_stream(source_gen, cancel_event: asyncio.Event):
    it = source_gen.__aiter__()
    try:
        while not cancel_event.is_set():
            next_task = asyncio.create_task(it.__anext__())
            cancel_task = asyncio.create_task(cancel_event.wait())
            try:
                done, pending = await asyncio.wait(
                    {next_task, cancel_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
            except Exception:
                for t in (next_task, cancel_task):
                    if not t.done():
                        t.cancel()
                raise
            for p in pending:
                p.cancel()
                try:
                    await p
                except (asyncio.CancelledError, StopAsyncIteration, Exception):
                    pass
            if cancel_task in done and cancel_event.is_set():
                if not next_task.done():
                    next_task.cancel()
                try:
                    await next_task
                except (asyncio.CancelledError, StopAsyncIteration, Exception):
                    pass
                break
            try:
                yield next_task.result()
            except StopAsyncIteration:
                break
    finally:
        aclose = getattr(it, "aclose", None)
        if aclose is not None:
            try:
                await aclose()
            except Exception:
                pass


async def _consume_theater_stream(source, queue, tts_streamer=None, live_id=None) -> StreamSafetyResult:
    async def on_commit(chunk: str) -> None:
        if live_id:
            theater_studio.append_live(live_id, chunk)
        await queue.put({"type": "chunk", "content": chunk})
        if tts_streamer:
            await tts_streamer.feed_async(chunk)

    result = await consume_safe_stream(
        source,
        THEATER_STREAM_POLICY,
        on_commit,
    )
    if result.notice:
        await queue.put({"type": "chunk", "content": f"\n\n[{result.notice}]"})
    return result


@router.get("/tts/segments/{msg_id}")
async def list_tts_segments(msg_id: str):
    segments = list_message_audio_segments(msg_id, THEATER_TTS_CACHE_DIR)
    return {
        "segments": [
            {"seq": seq, "url": f"{THEATER_TTS_AUDIO_PREFIX}/{path.stem}"}
            for seq, path in segments
        ]
    }


def _register_theater_tts(conv_id: str, msg_id: str, streamer: TTSStreamer):
    if conv_id in _deleted_theater_conversations:
        streamer.cancel()
        return False
    _active_theater_tts[msg_id] = (conv_id, streamer)
    return True


def _unregister_theater_tts(msg_id: str, streamer: TTSStreamer):
    registered = _active_theater_tts.get(msg_id)
    if registered and registered[1] is streamer:
        _active_theater_tts.pop(msg_id, None)


def _cancel_theater_tts_message(msg_id: str):
    registered = _active_theater_tts.pop(msg_id, None)
    if registered:
        registered[1].cancel()


def _cancel_theater_tts_for_conversation(conv_id: str):
    message_ids = [
        msg_id for msg_id, (active_conv_id, _) in _active_theater_tts.items()
        if active_conv_id == conv_id
    ]
    for msg_id in message_ids:
        _cancel_theater_tts_message(msg_id)


async def _flush_and_cleanup_theater_tts(tts_streamer: TTSStreamer, msg_id: str):
    """Wait for every late writer, then remove audio if its message was deleted."""
    try:
        await tts_streamer.flush(wait_for_merge=True)
    finally:
        async with get_db() as db:
            cur = await db.execute("SELECT 1 FROM theater_messages WHERE id=?", (msg_id,))
            message_exists = await cur.fetchone() is not None
        if not message_exists:
            await asyncio.to_thread(
                delete_message_audio_files, [msg_id], THEATER_TTS_CACHE_DIR
            )


async def _persist_theater_assistant_message(
    conv_id: str,
    msg_id: str,
    content: str,
    created_at: float,
    reasoning_content: str = "",
    lore_hits: Optional[list] = None,
) -> bool:
    """Atomically persist a late reply only while its conversation still exists."""
    columns = ["id", "conv_id", "role", "content", "created_at", "attachments", "reasoning_content"]
    values = [msg_id, conv_id, "assistant", content, created_at, "[]", reasoning_content]
    if lore_hits:
        # 只有触发了世界书才写这一列（老库在 init_db 迁移前也能照常保存）
        columns.append("lore_hits")
        values.append(json.dumps(lore_hits, ensure_ascii=False))
    async with get_db() as db:
        cur = await db.execute(
            f"INSERT INTO theater_messages ({', '.join(columns)}) "
            f"SELECT {','.join('?' * len(columns))} WHERE EXISTS "
            "(SELECT 1 FROM theater_conversations WHERE id=?)",
            (*values, conv_id),
        )
        persisted = cur.rowcount == 1
        if persisted:
            await db.execute(
                "UPDATE theater_conversations SET updated_at=? WHERE id=?",
                (created_at, conv_id),
            )
        await db.commit()
    if persisted:
        await theater_toc.after_write(conv_id)
    return persisted


# ── 重新生成多版本（swipes） ──
# 设计同小说章节 versions：版本列表以 JSON 存在记录本身上（theater_messages.variants），
# content / reasoning_content 永远等于当前选中的版本，所以上下文、TTS、导出等旧逻辑无需改动。
# variants 为空表示旧消息只有一版（向后兼容，第一次重新生成时再把原文收进列表）。
THEATER_MAX_VARIANTS = 10


def _parse_variants(raw) -> list:
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except Exception:
        return []
    return [v for v in data if isinstance(v, dict)] if isinstance(data, list) else []


def _public_message(row) -> dict:
    """数据库行 → 前端消息：解析附件，只暴露版本数量和当前序号，不下发全部版本正文。"""
    d = dict(row)
    try:
        d["attachments"] = json.loads(d.get("attachments") or "[]") if d.get("attachments") else []
    except Exception:
        d["attachments"] = []
    variants = _parse_variants(d.pop("variants", ""))
    count = len(variants) or 1
    try:
        index = int(d.get("variant_index") or 0)
    except (TypeError, ValueError):
        index = 0
    d["variant_count"] = count
    d["variant_index"] = min(max(index, 0), count - 1)
    d["lore_hits"] = _parse_json_list(d.get("lore_hits"))
    return d


def _parse_json_list(raw) -> list:
    if isinstance(raw, list):
        return raw
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except Exception:
        return []
    return data if isinstance(data, list) else []


def _variant_snapshot(content: str, reasoning_content: str, created_at: float, model: str = "",
                      lore_hits=None) -> dict:
    return {
        "content": content or "",
        "reasoning_content": reasoning_content or "",
        "created_at": created_at,
        "model": model or "",
        "lore_hits": _parse_json_list(lore_hits),
    }


async def _has_later_user_message(db, conv_id: str, created_at: float) -> bool:
    cur = await db.execute(
        "SELECT 1 FROM theater_messages WHERE conv_id=? AND role='user' AND created_at>? LIMIT 1",
        (conv_id, created_at),
    )
    return await cur.fetchone() is not None


async def _persist_theater_regenerated_variant(
    conv_id: str,
    msg_id: str,
    content: str,
    created_at: float,
    reasoning_content: str = "",
    model: str = "",
    lore_hits: Optional[list] = None,
) -> Optional[dict]:
    """把新生成的回复追加为该消息的一个新版本并设为当前版本；消息已被删除则返回 None。"""
    import aiosqlite
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT rowid AS _rowid, * FROM theater_messages WHERE id=? AND conv_id=? AND role='assistant'",
            (msg_id, conv_id),
        )
        row = await cur.fetchone()
        if not row:
            return None
        variants = _parse_variants(row["variants"])
        if not variants:
            variants = [_variant_snapshot(row["content"], row["reasoning_content"] or "", row["created_at"],
                                          lore_hits=_row_value(row, "lore_hits"))]
        variants.append(_variant_snapshot(content, reasoning_content, created_at, model, lore_hits))
        variants = variants[-THEATER_MAX_VARIANTS:]
        index = len(variants) - 1
        await db.execute(
            "UPDATE theater_messages SET content=?, reasoning_content=?, variants=?, variant_index=?, lore_hits=? WHERE id=?",
            (content, reasoning_content, json.dumps(variants, ensure_ascii=False), index,
             json.dumps(lore_hits or [], ensure_ascii=False), msg_id),
        )
        await db.execute(
            "UPDATE theater_conversations SET updated_at=? WHERE id=?",
            (created_at, conv_id),
        )
        invalidated = row["content"] != content and await theater_toc.invalidate_after_change(db, conv_id, row)
        await db.commit()
        cur = await db.execute("SELECT * FROM theater_messages WHERE id=?", (msg_id,))
        updated = await cur.fetchone()
    await theater_toc.after_write(conv_id, invalidated=invalidated)
    return _public_message(updated) if updated else None


def _row_value(row, key, default=None):
    try:
        return row[key]
    except (IndexError, KeyError):
        return default


# ── 关键词世界书 + {{char}}/{{user}} 宏 ──
def _find_persona(persona_id: str) -> Optional[dict]:
    if not persona_id:
        return None
    for p in _load_personas():
        if p.get("id") == persona_id:
            return p
    return None


def _theater_names(persona: Optional[dict], conv_id: str = "") -> tuple[str, str]:
    user_name = ""
    if conv_id:
        up = theater_rp.get_conv_user_persona(conv_id)
        if up and up.get("name"):
            user_name = str(up["name"]).strip()
    if not user_name:
        try:
            wb = load_worldbook()
        except Exception:
            wb = {}
        user_name = str(wb.get("user_name") or "").strip() or "你"
    char_name = str((persona or {}).get("name") or "").strip() or "角色"
    return char_name, user_name


async def _table_has_column(db, table: str, column: str) -> bool:
    try:
        cur = await db.execute(f"PRAGMA table_info({table})")
        return any(row[1] == column for row in await cur.fetchall())
    except Exception:
        return False


async def _conversation_lorebook_ids(conv_id: str) -> list:
    try:
        async with get_db() as db:
            cur = await db.execute("SELECT lorebook_ids FROM theater_conversations WHERE id=?", (conv_id,))
            row = await cur.fetchone()
    except Exception:
        return []
    return [str(x) for x in _parse_json_list(row[0] if row else None)]


async def _conversation_preset_id(conv_id: str) -> str:
    try:
        async with get_db() as db:
            if not await _table_has_column(db, "theater_conversations", "preset_id"):
                return ""
            cur = await db.execute("SELECT preset_id FROM theater_conversations WHERE id=?", (conv_id,))
            row = await cur.fetchone()
            return str(row[0] or "").strip() if row else ""
    except Exception:
        return ""


async def _resolve_active_preset(conv_id: str, model_key: str) -> Optional[dict]:
    conv_pid = await _conversation_preset_id(conv_id)
    if conv_pid == theater_presets.PRESET_DISABLED_SENTINEL:
        return None
    target_id = conv_pid or theater_presets.get_model_default(model_key)
    return theater_presets.get_preset(target_id) if target_id else None


async def _prepare_theater_request(
    conv_id: str,
    persona_id: str,
    model_key: str,
    raw_history: list,
    *,
    continue_mode: bool = False,
) -> tuple[list, list, Optional[dict]]:
    """组装对话请求：纯文本出站正则 + 人设/世界书前缀 + 文风预设（动静切分保缓存）。"""
    from context_blocks import CTX_RULES, context_message

    history = [dict(m) for m in (raw_history or [])]
    persona = _find_persona(persona_id)
    char_name, user_name = _theater_names(persona, conv_id)
    active_preset = await _resolve_active_preset(conv_id, model_key)

    rules = theater_presets.active_regex_rules(active_preset["id"] if active_preset else "")
    if rules:
        history = theater_presets.apply_prompt_regex(
            history, rules, char_name=char_name, user_name=user_name
        )

    prefix, dynamic_lore_block, lore_hits = await _build_theater_context_blocks(
        conv_id, persona_id, history
    )

    if active_preset:
        last_user_msg = next(
            (str(m.get("content") or "") for m in reversed(history) if m.get("role") == "user"),
            "",
        )
        last_char_msg = next(
            (str(m.get("content") or "") for m in reversed(history) if m.get("role") == "assistant"),
            "",
        )
        last_msg = str(history[-1].get("content") or "") if history else ""
        compiled = theater_presets.compile_preset(
            active_preset,
            char_name=char_name,
            user_name=user_name,
            last_user_message=last_user_msg,
            last_char_message=last_char_msg,
            last_message=last_msg,
        )
        if compiled["static_text"]:
            static_msg = context_message(CTX_RULES, f"[文风预设]\n{compiled['static_text']}")
            if static_msg is not None:
                insert_idx = 1 if (prefix and "[角色设定]" in str(prefix[0].get("content") or "")) else 0
                prefix.insert(insert_idx, static_msg)
        if compiled["dynamic_text"]:
            tail_block = f"[本轮文风与写作指引]\n{compiled['dynamic_text']}"
            last_user_idx = next(
                (i for i in range(len(history) - 1, -1, -1) if history[i].get("role") == "user"),
                -1,
            )
            if last_user_idx >= 0:
                existing = str(history[last_user_idx].get("content") or "")
                history[last_user_idx]["content"] = f"{tail_block}\n\n{existing}" if existing else tail_block
            else:
                history.append({"role": "user", "content": tail_block})

    if (MODELS.get(model_key) or {}).get("provider") == "codex_cli":
        codex_instructions = load_codex_custom_instructions(SETTINGS)
        if codex_instructions:
            codex_msg = context_message(CTX_RULES, f"{CODEX_INSTRUCTIONS_HEADER}\n{codex_instructions}")
            if codex_msg is not None:
                prefix.insert(0, codex_msg)

    if continue_mode:
        continue_prompt = (
            "[续写指令]\n"
            "请紧接上一条回复自然继续推进剧情与对话，保持相同视角、文风和人设，不要重复前文已写过的内容。"
        )
        if history and history[-1].get("role") == "user":
            existing_tail = str(history[-1].get("content") or "")
            history[-1]["content"] = f"{existing_tail}\n\n{continue_prompt}" if existing_tail else continue_prompt
        else:
            history.append({"role": "user", "content": continue_prompt})

    director_text = theater_director.compile_director_note(
        theater_director.get_note(conv_id),
        char_name=char_name,
        user_name=user_name,
    )
    if director_text:
        note_block = (
            "[导演便签 · 本轮即时指引]\n"
            "（以下为后台导演要求，请在本轮回复中直接落实，不要在正文中提及或复述便签本身）\n"
            f"{director_text}"
        )
        last_user_idx = next(
            (i for i in range(len(history) - 1, -1, -1) if history[i].get("role") == "user"),
            -1,
        )
        if last_user_idx >= 0:
            existing = str(history[last_user_idx].get("content") or "")
            history[last_user_idx]["content"] = f"{note_block}\n\n{existing}" if existing else note_block
        else:
            history.append({"role": "user", "content": note_block})

    if dynamic_lore_block:
        # 关键词动态触发的世界书放在最后一位，避免前置变动破坏历史对话前缀缓存；
        # 若最后一条是 assistant（例如重生成续写回复），绝不回写更早的用户消息，改追加为独立尾块。
        if history and history[-1].get("role") == "user":
            existing = str(history[-1].get("content") or "")
            history[-1]["content"] = (
                f"{dynamic_lore_block}\n\n{existing}" if existing else dynamic_lore_block
            )
        else:
            history.append({"role": "user", "content": dynamic_lore_block})

    preset_meta = {"id": active_preset["id"], "name": active_preset["name"]} if active_preset else None
    return prefix + history, lore_hits, preset_meta


async def _build_theater_context_blocks(
    conv_id: str,
    persona_id: str,
    history: list,
) -> tuple[list, str, list]:
    """人设 + 玩家马甲 + 常驻世界书进前缀，关键词动态世界书进尾部。返回 (prefix, dynamic_lore_block, hits)。"""
    from context_blocks import CTX_PERSONA, context_message
    persona = _find_persona(persona_id)
    char_name, user_name = _theater_names(persona, conv_id)
    prefix = []
    persona_text = theater_lore.apply_macros((persona or {}).get("persona", ""), char_name, user_name)
    if persona_text:
        persona_message = context_message(CTX_PERSONA, f"[角色设定]\n{persona_text}")
        if persona_message is not None:
            prefix.append(persona_message)
    up = theater_rp.get_conv_user_persona(conv_id) if conv_id else None
    if up and str(up.get("description") or "").strip():
        up_text = theater_lore.apply_macros(str(up["description"]).strip(), char_name, user_name)
        if up_text:
            up_msg = context_message(CTX_PERSONA, f"[玩家身份设定 - {user_name}]\n{up_text}")
            if up_msg is not None:
                prefix.append(up_msg)
    book_ids = []
    for bid in list((persona or {}).get("lorebook_ids") or []) + await _conversation_lorebook_ids(conv_id):
        if bid not in book_ids:
            book_ids.append(bid)
    hits = []
    dynamic_lore_block = ""
    if book_ids:
        books = {b["id"]: b for b in theater_lore.load_books()}
        selected = [books[b] for b in book_ids if b in books]
        entries, hits = theater_lore.activate(selected, history)
        constant_entries, dynamic_entries = theater_lore.split_lore_entries(entries)
        const_block = theater_lore.format_lore_block(
            constant_entries,
            char_name,
            user_name,
            header=theater_lore.CONSTANT_LORE_HEADER,
        )
        if const_block:
            lore_message = context_message(CTX_PERSONA, const_block)
            if lore_message is not None:
                prefix.append(lore_message)
        dynamic_lore_block = theater_lore.format_lore_block(
            dynamic_entries,
            char_name,
            user_name,
        )
    return prefix, dynamic_lore_block, hits


async def _build_theater_prefix(conv_id: str, persona_id: str, history: list) -> tuple[list, list]:
    """人设 + 玩家马甲 + 常驻世界书前缀（兼容旧调用签名）。"""
    prefix, _dynamic, hits = await _build_theater_context_blocks(conv_id, persona_id, history)
    return prefix, hits


async def _insert_persona_greeting(conv_id: str, persona_id: str) -> Optional[dict]:
    """角色卡开场白：对话还没有消息时插入，备选开场白作为可左右翻的版本。"""
    persona = _find_persona(persona_id)
    greetings = [g for g in ((persona or {}).get("greetings") or []) if isinstance(g, str) and g.strip()]
    if not greetings:
        return None
    char_name, user_name = _theater_names(persona, conv_id)
    texts = [theater_lore.apply_macros(g, char_name, user_name) for g in greetings][:THEATER_MAX_VARIANTS]
    now = time.time()
    msg_id = f"tm_{int(now * 1000)}_greet"
    variants = [_variant_snapshot(t, "", now, "开场白") for t in texts]
    async with get_db() as db:
        db.row_factory = __import__("aiosqlite").Row
        cur = await db.execute(
            "SELECT 1 FROM theater_messages WHERE conv_id=? AND role IN ('user','assistant') LIMIT 1", (conv_id,)
        )
        if await cur.fetchone():
            return None
        await db.execute(
            "INSERT INTO theater_messages (id, conv_id, role, content, created_at, attachments, variants, variant_index) "
            "SELECT ?,?,?,?,?,?,?,? WHERE EXISTS (SELECT 1 FROM theater_conversations WHERE id=?)",
            (msg_id, conv_id, "assistant", texts[0], now, "[]",
             json.dumps(variants, ensure_ascii=False) if len(variants) > 1 else "", 0, conv_id),
        )
        await db.commit()
        cur = await db.execute("SELECT * FROM theater_messages WHERE id=?", (msg_id,))
        row = await cur.fetchone()
    if not row:
        return None
    msg = _public_message(row)
    await manager.broadcast({"type": "theater_msg_created", "data": msg})
    return msg


class _StreamingReasoningMeta(dict):
    """Mirror reasoning_content assignments into the theater SSE queue."""

    def __init__(self, queue: asyncio.Queue):
        super().__init__()
        self._queue = queue

    def __setitem__(self, key, value):
        previous = str(self.get(key) or "") if key == "reasoning_content" else ""
        super().__setitem__(key, value)
        if key != "reasoning_content":
            return
        current = str(value or "")
        delta = current[len(previous):] if current.startswith(previous) else current
        if delta:
            self._queue.put_nowait({"type": "reasoning", "content": delta})

# ── 角色预设文件路径 ──
PERSONAS_PATH = DATA_DIR / "theater_personas.json"


def _load_personas() -> list:
    if PERSONAS_PATH.exists():
        try:
            return json.loads(PERSONAS_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return []


def _save_personas(data: list):
    atomic_write_json(PERSONAS_PATH, data)


# ── Pydantic 模型 ──
class PersonaCreate(BaseModel):
    name: str = "新角色"
    persona: str = ""
    avatar: Optional[str] = None
    lorebook_ids: List[str] = []
    greetings: List[str] = []


class PersonaUpdate(BaseModel):
    name: Optional[str] = None
    persona: Optional[str] = None
    avatar: Optional[str] = None
    lorebook_ids: Optional[List[str]] = None
    greetings: Optional[List[str]] = None


class ConvCreate(BaseModel):
    title: str = "新剧场"
    persona_id: str = ""
    model: str = DEFAULT_MODEL
    lorebook_ids: List[str] = []
    preset_id: str = ""
    with_greeting: bool = True
    director_note: Optional[dict] = None
    user_persona_id: Optional[str] = None


class ConvUpdate(BaseModel):
    title: Optional[str] = None
    persona_id: Optional[str] = None
    model: Optional[str] = None
    lorebook_ids: Optional[List[str]] = None
    preset_id: Optional[str] = None
    director_note: Optional[dict] = None
    user_persona_id: Optional[str] = None


class DirectorNoteUpdate(BaseModel):
    enabled: bool = True
    pov: str = ""
    length: str = ""
    speech: str = ""
    note: str = ""


class MsgCreate(BaseModel):
    content: str
    context_limit: int = 20
    attachments: List[str] = []
    temperature: Optional[float] = None
    tts_enabled: bool = False
    tts_voice: str = ""
    reasoning_effort: Optional[str] = None


class TheaterContinueRequest(BaseModel):
    context_limit: int = 20
    temperature: Optional[float] = None
    tts_enabled: bool = False
    tts_voice: str = ""
    reasoning_effort: Optional[str] = None


class TheaterForkRequest(BaseModel):
    message_id: str
    title: str = ""


class MsgUpdate(BaseModel):
    content: str


class VariantSelect(BaseModel):
    index: int


class TheaterRegenerateRequest(BaseModel):
    message_id: str
    model: str
    persona_id: str = ""


# ══════════════════════════════════════════════════
#  角色 CRUD
# ══════════════════════════════════════════════════

@router.get("/personas")
async def list_personas():
    return _load_personas()


@router.post("/personas")
async def create_persona(body: PersonaCreate):
    personas = _load_personas()
    p = {
        "id": str(uuid.uuid4())[:8],
        "name": body.name,
        "persona": body.persona,
        "created_at": time.time(),
    }
    if body.avatar:
        p["avatar"] = str(body.avatar)
    if body.lorebook_ids:
        p["lorebook_ids"] = [str(x) for x in body.lorebook_ids][:50]
    if body.greetings:
        p["greetings"] = [str(g) for g in body.greetings][:THEATER_MAX_VARIANTS]
    personas.append(p)
    _save_personas(personas)
    return p


@router.put("/personas/{pid}")
async def update_persona(pid: str, body: PersonaUpdate):
    personas = _load_personas()
    for p in personas:
        if p["id"] == pid:
            if body.name is not None:
                p["name"] = body.name
            if body.persona is not None:
                p["persona"] = body.persona
            if body.avatar is not None:
                old_avatar = str(p.get("avatar") or "")
                new_avatar = str(body.avatar or "")
                if old_avatar and old_avatar != new_avatar:
                    theater_rp.delete_avatar_url(old_avatar)
                p["avatar"] = new_avatar
            if body.lorebook_ids is not None:
                p["lorebook_ids"] = [str(x) for x in body.lorebook_ids][:50]
            if body.greetings is not None:
                p["greetings"] = [str(g) for g in body.greetings if str(g).strip()][:THEATER_MAX_VARIANTS]
            _save_personas(personas)
            return p
    return {"error": "not found"}


@router.delete("/personas/{pid}")
async def delete_persona(pid: str):
    personas = _load_personas()
    kept = []
    for p in personas:
        if p.get("id") == pid:
            theater_rp.delete_avatar_url(str(p.get("avatar") or ""))
        else:
            kept.append(p)
    _save_personas(kept)
    return {"ok": True}


# ══════════════════════════════════════════════════
#  对话 CRUD
# ══════════════════════════════════════════════════

@router.get("/conversations")
async def list_conversations():
    notes_map = theater_director.load_all_notes()
    up_bindings = theater_rp.load_user_personas_store().get("bindings") or {}
    async with get_db() as db:
        db.row_factory = __import__("aiosqlite").Row
        cur = await db.execute(
            "SELECT c.*, "
            "(SELECT COUNT(*) FROM theater_messages m WHERE m.conv_id = c.id AND m.role IN ('user','assistant')) AS message_count "
            "FROM theater_conversations c ORDER BY c.updated_at DESC"
        )
        rows = await cur.fetchall()
        result = []
        for r in rows:
            d = dict(r)
            d["lorebook_ids"] = _parse_json_list(d.get("lorebook_ids"))
            d["preset_id"] = str(d.get("preset_id") or "")
            d["director_note"] = notes_map.get(d["id"]) or theater_director.default_note()
            d["user_persona_id"] = str(up_bindings.get(d["id"]) or "")
            result.append(d)
        return result


@router.post("/conversations")
async def create_conversation(body: ConvCreate):
    now = time.time()
    conv_id = f"tc_{int(now * 1000)}"
    requested_up = str(body.user_persona_id or "").strip()
    if requested_up and not theater_rp.get_user_persona(requested_up):
        raise HTTPException(status_code=400, detail="玩家马甲不存在")

    async with get_db() as db:
        lorebook_ids = [str(x) for x in body.lorebook_ids][:50]
        has_preset_col = await _table_has_column(db, "theater_conversations", "preset_id")
        requested_preset = str(body.preset_id or "")
        if not has_preset_col and requested_preset.strip():
            raise HTTPException(
                status_code=503,
                detail="当前数据库尚未完成 preset_id 迁移，暂不支持保存文风预设设置，请重启服务以完成迁移",
            )
        saved_preset = requested_preset if has_preset_col else ""
        if has_preset_col:
            await db.execute(
                "INSERT INTO theater_conversations (id, title, persona_id, model, created_at, updated_at, lorebook_ids, preset_id) VALUES (?,?,?,?,?,?,?,?)",
                (conv_id, body.title, body.persona_id, body.model, now, now, json.dumps(lorebook_ids), saved_preset),
            )
        else:
            await db.execute(
                "INSERT INTO theater_conversations (id, title, persona_id, model, created_at, updated_at, lorebook_ids) VALUES (?,?,?,?,?,?,?)",
                (conv_id, body.title, body.persona_id, body.model, now, now, json.dumps(lorebook_ids)),
            )
        await db.commit()
    saved_note = (
        theater_director.save_note(conv_id, body.director_note)
        if body.director_note is not None
        else theater_director.default_note()
    )
    bound_up = theater_rp.bind_conv_user_persona(conv_id, requested_up) if requested_up else ""
    conv = {"id": conv_id, "title": body.title, "persona_id": body.persona_id,
            "model": body.model, "created_at": now, "updated_at": now,
            "lorebook_ids": lorebook_ids, "preset_id": saved_preset,
            "director_note": saved_note, "user_persona_id": bound_up}
    _deleted_theater_conversations.discard(conv_id)
    await manager.broadcast({"type": "theater_conv_created", "data": conv})
    if body.with_greeting and body.persona_id:
        await _insert_persona_greeting(conv_id, body.persona_id)
    return conv


@router.put("/conversations/{conv_id}")
async def update_conversation(conv_id: str, body: ConvUpdate):
    saved_note = None
    bound_up = None
    if body.user_persona_id is not None:
        try:
            bound_up = theater_rp.bind_conv_user_persona(conv_id, body.user_persona_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    async with get_db() as db:
        if body.preset_id is not None and not await _table_has_column(db, "theater_conversations", "preset_id"):
            raise HTTPException(
                status_code=503,
                detail="当前数据库尚未完成 preset_id 迁移，暂不支持保存文风预设设置，请重启服务以完成迁移",
            )
        if body.title is not None:
            await db.execute("UPDATE theater_conversations SET title=?, updated_at=? WHERE id=?",
                             (body.title, time.time(), conv_id))
        if body.persona_id is not None:
            await db.execute("UPDATE theater_conversations SET persona_id=?, updated_at=? WHERE id=?",
                             (body.persona_id, time.time(), conv_id))
        if body.model is not None:
            await db.execute("UPDATE theater_conversations SET model=?, updated_at=? WHERE id=?",
                             (body.model, time.time(), conv_id))
        if body.lorebook_ids is not None:
            await db.execute("UPDATE theater_conversations SET lorebook_ids=?, updated_at=? WHERE id=?",
                             (json.dumps([str(x) for x in body.lorebook_ids][:50]), time.time(), conv_id))
        if body.preset_id is not None:
            await db.execute("UPDATE theater_conversations SET preset_id=?, updated_at=? WHERE id=?",
                             (body.preset_id, time.time(), conv_id))
        if body.director_note is not None:
            saved_note = theater_director.save_note(conv_id, body.director_note)
            await db.execute("UPDATE theater_conversations SET updated_at=? WHERE id=?",
                             (time.time(), conv_id))
        if bound_up is not None:
            await db.execute("UPDATE theater_conversations SET updated_at=? WHERE id=?",
                             (time.time(), conv_id))
        await db.commit()
    if body.persona_id:
        # 空剧场换上带开场白的角色：自动放上开场白
        await _insert_persona_greeting(conv_id, body.persona_id)
    payload = {"id": conv_id, **(body.dict(exclude_none=True))}
    if saved_note is not None:
        payload["director_note"] = saved_note
    if bound_up is not None:
        payload["user_persona_id"] = bound_up
    await manager.broadcast({"type": "theater_conv_updated", "data": payload})
    return {"ok": True}


@router.put("/conversations/{conv_id}/director-note")
async def update_director_note(conv_id: str, body: DirectorNoteUpdate):
    async with get_db() as db:
        cur = await db.execute("SELECT 1 FROM theater_conversations WHERE id=?", (conv_id,))
        if not await cur.fetchone():
            raise HTTPException(status_code=404, detail="剧场不存在")
        saved = theater_director.save_note(conv_id, body.model_dump())
        await db.execute(
            "UPDATE theater_conversations SET updated_at=? WHERE id=?",
            (time.time(), conv_id),
        )
        await db.commit()
    await manager.broadcast({
        "type": "theater_conv_updated",
        "data": {"id": conv_id, "director_note": saved},
    })
    return {"ok": True, "director_note": saved}


@router.delete("/conversations/{conv_id}")
async def delete_conversation(conv_id: str):
    import window_toc

    _deleted_theater_conversations.add(conv_id)
    _stop_generation(conv_id)
    message_ids = []
    try:
        async with get_db() as db:
            await db.execute("PRAGMA foreign_keys = ON")
            cur = await db.execute("SELECT id FROM theater_messages WHERE conv_id=?", (conv_id,))
            message_ids = [row[0] for row in await cur.fetchall()]
            await db.execute("DELETE FROM theater_conversations WHERE id=?", (conv_id,))
            await window_toc.delete_scope_in_tx(db, theater_toc.SCOPE, conv_id)
            await db.commit()
    except Exception:
        _deleted_theater_conversations.discard(conv_id)
        raise
    window_toc.cancel_scope_runtime(theater_toc.SCOPE, conv_id)
    try:
        await asyncio.to_thread(purge_theater_logs, conv_id)
    except Exception:
        import logging

        logging.getLogger(__name__).exception("清理剧场系统日志失败")
    theater_director.delete_note(conv_id)
    theater_rp.cleanup_conversation(conv_id)
    await theater_studio.cleanup_conversation(conv_id)
    await asyncio.to_thread(
        delete_message_audio_files, message_ids, THEATER_TTS_CACHE_DIR
    )
    await manager.broadcast({"type": "theater_conv_deleted", "data": {"id": conv_id}})
    return {"ok": True}


@router.get("/conversations/{conv_id}/export")
async def export_conversation(
    conv_id: str,
    format: Literal["jsonl", "txt"] = "jsonl",
    character_name: Annotated[str, Query(max_length=120)] = "",
    user_name: Annotated[str, Query(max_length=120)] = "",
    include_swipes: bool = True,
    include_reasoning: bool = False,
):
    """Export a theater conversation as SillyTavern-compatible JSONL or plain TXT."""
    import aiosqlite

    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT id, title, persona_id, created_at FROM theater_conversations WHERE id=?",
            (conv_id,),
        )
        conv = await cur.fetchone()
        if not conv:
            raise HTTPException(status_code=404, detail="剧场不存在")
        default_char, default_user = _theater_names(_find_persona(conv["persona_id"] or ""), conv_id)
        final_char = character_name.strip() or default_char
        final_user = user_name.strip() or default_user

        msg_cur = await db.execute(
            "SELECT id, role, content, created_at, reasoning_content, variants, variant_index "
            "FROM theater_messages WHERE conv_id=? AND role IN ('user', 'assistant') "
            "ORDER BY created_at ASC, rowid ASC",
            (conv_id,),
        )
        messages = [dict(r) for r in await msg_cur.fetchall()]

    try:
        data = await asyncio.to_thread(
            theater_export.build_chat_export,
            conv["title"],
            messages,
            format,
            character_name=final_char,
            user_name=final_user,
            created_at=conv["created_at"],
            include_swipes=include_swipes,
            include_reasoning=include_reasoning,
        )
    except theater_export.ExportError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    title = str(conv["title"] or "").strip() or "小剧场对话"
    base = f"{final_char} - {title}" if (format == "jsonl" and final_char and final_char.lower() not in title.lower()) else title
    out_name = theater_export.filename(base, format)
    media_type = "application/x-ndjson; charset=utf-8" if format == "jsonl" else "text/plain; charset=utf-8"
    return Response(
        data,
        media_type=media_type,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(out_name)}",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# ══════════════════════════════════════════════════
#  消息 CRUD
# ══════════════════════════════════════════════════

@router.get("/conversations/{conv_id}/messages")
async def list_messages(conv_id: str, limit: int = Query(50, ge=1, le=500), before: Optional[float] = Query(None)):
    async with get_db() as db:
        db.row_factory = __import__("aiosqlite").Row
        if before:
            cur = await db.execute(
                "SELECT * FROM theater_messages WHERE conv_id=? AND created_at<? ORDER BY created_at DESC LIMIT ?",
                (conv_id, before, limit),
            )
        else:
            cur = await db.execute(
                "SELECT * FROM theater_messages WHERE conv_id=? ORDER BY created_at DESC LIMIT ?",
                (conv_id, limit),
            )
        rows = await cur.fetchall()
        rows = list(reversed(rows))
        return [_public_message(r) for r in rows]


@router.get("/conversations/{conv_id}/replay/{msg_id}")
async def replay_message(conv_id: str, msg_id: str):
    async with get_db() as db:
        db.row_factory = __import__("aiosqlite").Row
        replay = await theater_toc.read_replay(db, conv_id, msg_id)
    if replay is None:
        raise HTTPException(status_code=404, detail="这条剧场原话已不存在")
    return replay


@router.delete("/messages/{msg_id}")
async def delete_message(msg_id: str):
    _cancel_theater_tts_message(msg_id)
    await theater_studio.invalidate_message(msg_id)
    deleted_conv_id = None
    invalidated = False
    async with get_db() as db:
        db.row_factory = __import__("aiosqlite").Row
        cur = await db.execute(
            "SELECT rowid AS _rowid, conv_id, created_at FROM theater_messages WHERE id=?", (msg_id,)
        )
        row = await cur.fetchone()
        if row:
            deleted_conv_id = row["conv_id"]
            await db.execute("DELETE FROM theater_messages WHERE id=?", (msg_id,))
            invalidated = await theater_toc.invalidate_after_change(db, deleted_conv_id, row)
            await db.commit()
    if deleted_conv_id:
        await theater_toc.after_write(deleted_conv_id, invalidated=invalidated)
        await asyncio.to_thread(
            delete_message_audio_files, [msg_id], THEATER_TTS_CACHE_DIR
        )
        await manager.broadcast({"type": "theater_msg_deleted", "data": {"id": msg_id, "conv_id": deleted_conv_id}})
    return {"ok": True}


@router.put("/messages/{msg_id}")
async def update_message(msg_id: str, body: MsgUpdate):
    await theater_studio.invalidate_message(msg_id)
    async with get_db() as db:
        db.row_factory = __import__("aiosqlite").Row
        cur = await db.execute(
            "SELECT rowid AS _rowid, conv_id, created_at, content, variants, variant_index "
            "FROM theater_messages WHERE id=?", (msg_id,)
        )
        existing = await cur.fetchone()
        variants = _parse_variants(existing["variants"]) if existing else []
        if variants:
            # 编辑的是当前选中的那一版
            index = min(max(int(existing["variant_index"] or 0), 0), len(variants) - 1)
            variants[index]["content"] = body.content
            await db.execute(
                "UPDATE theater_messages SET content=?, variants=? WHERE id=?",
                (body.content, json.dumps(variants, ensure_ascii=False), msg_id),
            )
        else:
            await db.execute("UPDATE theater_messages SET content=? WHERE id=?", (body.content, msg_id))
        invalidated = bool(existing and existing["content"] != body.content) and (
            await theater_toc.invalidate_after_change(db, existing["conv_id"], existing)
        )
        await db.commit()
        cur = await db.execute("SELECT * FROM theater_messages WHERE id=?", (msg_id,))
        msg = await cur.fetchone()
        if msg:
            await manager.broadcast({"type": "theater_msg_updated", "data": _public_message(msg)})
    if existing:
        await theater_toc.after_write(existing["conv_id"], invalidated=invalidated)
    return {"ok": True}


@router.get("/messages/{msg_id}")
async def get_message(msg_id: str):
    async with get_db() as db:
        db.row_factory = __import__("aiosqlite").Row
        cur = await db.execute("SELECT * FROM theater_messages WHERE id=?", (msg_id,))
        row = await cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="theater message not found")
    return _public_message(row)


@router.post("/messages/{msg_id}/variant")
async def select_message_variant(msg_id: str, body: VariantSelect):
    """左右翻版本：把指定版本设为当前版本，之后的上下文都用它。"""
    live = theater_studio._live.get(msg_id)
    if live and not live.get("done"):
        raise HTTPException(status_code=409, detail="这条回复正在生成中")
    async with get_db() as db:
        db.row_factory = __import__("aiosqlite").Row
        cur = await db.execute("SELECT rowid AS _rowid, * FROM theater_messages WHERE id=?", (msg_id,))
        row = await cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="theater message not found")
        if row["role"] != "assistant":
            raise HTTPException(status_code=400, detail="only AI messages have versions")
        variants = _parse_variants(row["variants"])
        if not variants:
            variants = [_variant_snapshot(row["content"], row["reasoning_content"] or "", row["created_at"],
                                          lore_hits=_row_value(row, "lore_hits"))]
        if body.index < 0 or body.index >= len(variants):
            raise HTTPException(status_code=400, detail="version index out of range")
        if await _has_later_user_message(db, row["conv_id"], row["created_at"]):
            raise HTTPException(status_code=409, detail="之后已经继续对话，这条回复的版本已锁定")
        current = min(max(int(row["variant_index"] or 0), 0), len(variants) - 1)
        if body.index == current:
            return _public_message(row)
        chosen = variants[body.index]
        await db.execute(
            "UPDATE theater_messages SET content=?, reasoning_content=?, variant_index=?, lore_hits=? WHERE id=?",
            (chosen.get("content", ""), chosen.get("reasoning_content", ""), body.index,
             json.dumps(_parse_json_list(chosen.get("lore_hits")), ensure_ascii=False), msg_id),
        )
        invalidated = row["content"] != chosen.get("content", "") and (
            await theater_toc.invalidate_after_change(db, row["conv_id"], row)
        )
        await db.commit()
        cur = await db.execute("SELECT * FROM theater_messages WHERE id=?", (msg_id,))
        updated = _public_message(await cur.fetchone())
    # 语音缓存属于旧版本正文，切换后作废
    _cancel_theater_tts_message(msg_id)
    await theater_studio.invalidate_message(msg_id)
    await theater_toc.after_write(row["conv_id"], invalidated=invalidated)
    await manager.broadcast({"type": "theater_msg_updated", "data": updated})
    return updated


# ══════════════════════════════════════════════════
#  发送消息 / 续写 / 停止 / 分叉 / 重新生成
# ══════════════════════════════════════════════════

async def _stream_theater_reply(
    *,
    conv_id: str,
    persona_id: str,
    model_key: str,
    ai_msg_id: str,
    history: list,
    temperature: Optional[float] = None,
    tts_enabled: bool = False,
    tts_voice: str = "",
    continue_mode: bool = False,
    regenerate: bool = False,
    reasoning_effort: Optional[str] = None,
    recap: str = "",
):
    # 只保留最后一条用户消息的附件
    last_user_idx = -1
    for i in range(len(history) - 1, -1, -1):
        if history[i].get("role") == "user":
            last_user_idx = i
            break
    for i, msg in enumerate(history):
        if i != last_user_idx:
            msg["attachments"] = []

    prepared_history, lore_hits, _preset_meta = await _prepare_theater_request(
        conv_id, persona_id, model_key, history, continue_mode=continue_mode
    )
    if recap:
        from context_blocks import CTX_MEMORY, context_message

        # 不参与世界书关键词扫描；固定人设前缀不因目录刷新而改变。
        block = context_message(CTX_MEMORY, recap)
        if block is not None:
            first_dialogue = next(
                (i for i, msg in enumerate(prepared_history) if not msg.get("_ctx")),
                len(prepared_history),
            )
            prepared_history.insert(first_dialogue, block)

    _q: asyncio.Queue = asyncio.Queue()
    theater_studio.begin_live(ai_msg_id, conv_id)
    usage_meta: dict = _StreamingReasoningMeta(_q)
    resolved_effort = theater_rp.resolve_effort(reasoning_effort)
    if resolved_effort:
        usage_meta["reasoning_effort"] = resolved_effort

    cancel_event = _register_generation(conv_id, ai_msg_id)

    tts_streamer = None
    if tts_enabled and tts_voice:
        tts_streamer = TTSStreamer(
            ai_msg_id,
            tts_voice,
            manager,
            min_chars=THEATER_TTS_MIN_CHARS,
            max_chars=THEATER_TTS_MAX_CHARS,
            cache_dir=THEATER_TTS_CACHE_DIR,
            audio_url_prefix=THEATER_TTS_AUDIO_PREFIX,
            merge_segments=True,
            delete_segments_after_seconds=THEATER_TTS_SEGMENT_DELETE_DELAY_SECONDS,
            cache_max_bytes=None,
            event_data={"conv_id": conv_id},
            max_segments=140,
        )
        _register_theater_tts(conv_id, ai_msg_id, tts_streamer)

    async def _bg_generate():
        try:
            start_payload: dict = {"id": ai_msg_id, "type": "start"}
            if regenerate:
                start_payload["regenerate"] = True
            if continue_mode:
                start_payload["continue"] = True
            await _q.put(start_payload)
            if lore_hits:
                await _q.put({"type": "lore", "msg_id": ai_msg_id, "hits": lore_hits})

            async def content_stream():
                async for chunk in _cancellable_stream(
                    stream_ai(
                        prepared_history,
                        model_key,
                        usage_meta,
                        temperature=temperature,
                        cancel_event=cancel_event,
                        include_device_context=False,
                    ),
                    cancel_event,
                ):
                    if chunk.startswith(CLI_STATUS_PREFIX):
                        await _q.put({"type": "cli_status", "text": chunk[len(CLI_STATUS_PREFIX):]})
                        continue
                    yield chunk

            operation = "regenerate" if regenerate else "continue" if continue_mode else "reply"
            with theater_log_context(conv_id, operation, msg_id=ai_msg_id, recap=bool(recap), raw_count=len(history)):
                stream_result = await _consume_theater_stream(
                    content_stream(),
                    _q,
                    tts_streamer,
                    live_id=ai_msg_id,
                )
            was_cancelled = cancel_event.is_set()
            full_text = stream_result.committed_text
            if stream_result.notice and not was_cancelled:
                full_text = f"{full_text}\n\n[{stream_result.notice}]"

            full_text = full_text.strip()
            reasoning_content = str(usage_meta.get("reasoning_content") or "").strip()

            if was_cancelled:
                if not full_text and not reasoning_content:
                    if regenerate:
                        async with get_db() as db:
                            db.row_factory = __import__("aiosqlite").Row
                            cur = await db.execute("SELECT * FROM theater_messages WHERE id=?", (ai_msg_id,))
                            row = await cur.fetchone()
                        if row:
                            await manager.broadcast({"type": "theater_msg_updated", "data": _public_message(row)})
                    await _q.put({
                        "type": "stopped",
                        "msg_id": ai_msg_id,
                        "empty": True,
                        "regenerate": regenerate,
                    })
                    return

                now2 = time.time()
                if regenerate:
                    ai_msg = await _persist_theater_regenerated_variant(
                        conv_id, ai_msg_id, full_text, now2, reasoning_content, model_key, lore_hits
                    )
                    if not ai_msg:
                        return
                    await manager.broadcast({"type": "theater_msg_updated", "data": ai_msg})
                    await _q.put({
                        "type": "stopped",
                        "msg_id": ai_msg_id,
                        "empty": False,
                        "regenerate": True,
                        "variant_index": ai_msg["variant_index"],
                        "variant_count": ai_msg["variant_count"],
                    })
                else:
                    message_persisted = await _persist_theater_assistant_message(
                        conv_id, ai_msg_id, full_text, now2, reasoning_content, lore_hits
                    )
                    if not message_persisted:
                        return
                    ai_msg = {
                        "id": ai_msg_id,
                        "conv_id": conv_id,
                        "role": "assistant",
                        "content": full_text,
                        "created_at": now2,
                        "attachments": [],
                        "reasoning_content": reasoning_content,
                        "lore_hits": lore_hits,
                    }
                    await manager.broadcast({"type": "theater_msg_created", "data": ai_msg})
                    await _q.put({
                        "type": "stopped",
                        "msg_id": ai_msg_id,
                        "empty": False,
                        "regenerate": False,
                    })
                return

            if regenerate:
                if not full_text and not reasoning_content:
                    # 什么都没生成：不追加空版本，让前端恢复显示原来的当前版本
                    async with get_db() as db:
                        db.row_factory = __import__("aiosqlite").Row
                        cur = await db.execute("SELECT * FROM theater_messages WHERE id=?", (ai_msg_id,))
                        row = await cur.fetchone()
                    if row:
                        await manager.broadcast({"type": "theater_msg_updated", "data": _public_message(row)})
                    await _q.put({"type": "error", "message": "没有生成内容，已保留原来的版本"})
                    return

                now2 = time.time()
                ai_msg = await _persist_theater_regenerated_variant(
                    conv_id, ai_msg_id, full_text, now2, reasoning_content, model_key, lore_hits
                )
                if not ai_msg:
                    return

                await manager.broadcast({"type": "theater_msg_updated", "data": ai_msg})
                await _q.put({
                    "type": "debug",
                    "model": model_key,
                    "msg_id": ai_msg_id,
                    "usage": usage_meta if usage_meta else None,
                    "variant_index": ai_msg["variant_index"],
                    "variant_count": ai_msg["variant_count"],
                })
                return

            if continue_mode and not full_text and not reasoning_content:
                await _q.put({"type": "error", "message": "没有生成续写内容"})
                return

            now2 = time.time()
            message_persisted = await _persist_theater_assistant_message(
                conv_id, ai_msg_id, full_text, now2, reasoning_content, lore_hits
            )
            if not message_persisted:
                return

            ai_msg = {
                "id": ai_msg_id,
                "conv_id": conv_id,
                "role": "assistant",
                "content": full_text,
                "created_at": now2,
                "attachments": [],
                "reasoning_content": reasoning_content,
                "lore_hits": lore_hits,
            }
            await manager.broadcast({"type": "theater_msg_created", "data": ai_msg})
            await _q.put({
                "type": "debug",
                "model": model_key,
                "msg_id": ai_msg_id,
                "usage": usage_meta if usage_meta else None,
            })
        except Exception:
            import traceback
            traceback.print_exc()
        finally:
            _unregister_generation(conv_id, cancel_event)
            theater_studio.finish_live(ai_msg_id)
            if tts_streamer:
                try:
                    await _flush_and_cleanup_theater_tts(tts_streamer, ai_msg_id)
                except Exception:
                    pass
                finally:
                    _unregister_theater_tts(ai_msg_id, tts_streamer)
            await _q.put({"type": "done"})

    spawn(_bg_generate())

    async def generate():
        while True:
            data = await _q.get()
            if data.get("type") == "done":
                break
            yield f"data: {json.dumps(data, ensure_ascii=False)}\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream")


@router.post("/conversations/{conv_id}/send")
async def send_message(conv_id: str, body: MsgCreate):
    now = time.time()
    msg_id = f"tm_{int(now * 1000)}"

    att_json = json.dumps(body.attachments, ensure_ascii=False) if body.attachments else "[]"
    async with get_db() as db:
        await db.execute(
            "INSERT INTO theater_messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
            (msg_id, conv_id, "user", body.content, now, att_json),
        )
        await db.execute("UPDATE theater_conversations SET updated_at=? WHERE id=?", (now, conv_id))
        await db.commit()

    user_msg = {"id": msg_id, "conv_id": conv_id, "role": "user",
                "content": body.content, "created_at": now, "attachments": body.attachments}
    await manager.broadcast({"type": "theater_msg_created", "data": user_msg})

    # 读取对话的模型、角色和历史消息
    async with get_db() as db:
        db.row_factory = __import__("aiosqlite").Row
        cur = await db.execute("SELECT model, persona_id FROM theater_conversations WHERE id=?", (conv_id,))
        conv = await cur.fetchone()
        model_key = conv["model"] if conv else DEFAULT_MODEL
        persona_id = conv["persona_id"] if conv else ""

        history, recap = await theater_toc.load_request_history(db, conv_id, body.context_limit)

    ai_msg_id = f"tm_{int(time.time() * 1000)}_ai"
    return await _stream_theater_reply(
        conv_id=conv_id,
        persona_id=persona_id,
        model_key=model_key,
        ai_msg_id=ai_msg_id,
        history=history,
        temperature=body.temperature,
        tts_enabled=body.tts_enabled,
        tts_voice=body.tts_voice,
        reasoning_effort=body.reasoning_effort,
        recap=recap,
    )


@router.post("/conversations/{conv_id}/continue")
async def continue_message(conv_id: str, body: Optional[TheaterContinueRequest] = None):
    req = body or TheaterContinueRequest()
    async with get_db() as db:
        db.row_factory = __import__("aiosqlite").Row
        cur = await db.execute("SELECT model, persona_id FROM theater_conversations WHERE id=?", (conv_id,))
        conv = await cur.fetchone()
        if not conv:
            raise HTTPException(status_code=404, detail="theater conversation not found")
        model_key = conv["model"] or DEFAULT_MODEL
        persona_id = conv["persona_id"] or ""

        history, recap = await theater_toc.load_request_history(db, conv_id, req.context_limit)

    if not history:
        raise HTTPException(status_code=400, detail="当前对话还没有消息，无法续写")

    ai_msg_id = f"tm_{int(time.time() * 1000)}_ai"
    return await _stream_theater_reply(
        conv_id=conv_id,
        persona_id=persona_id,
        model_key=model_key,
        ai_msg_id=ai_msg_id,
        history=history,
        temperature=req.temperature,
        tts_enabled=req.tts_enabled,
        tts_voice=req.tts_voice,
        continue_mode=True,
        reasoning_effort=req.reasoning_effort,
        recap=recap,
    )


@router.post("/conversations/{conv_id}/stop")
async def stop_generation(conv_id: str):
    stopped = _stop_generation(conv_id)
    return {"ok": True, "stopped": stopped}


@router.post("/conversations/{conv_id}/fork")
async def fork_conversation(conv_id: str, body: TheaterForkRequest):
    async with get_db() as db:
        db.row_factory = __import__("aiosqlite").Row
        cur = await db.execute("SELECT * FROM theater_conversations WHERE id=?", (conv_id,))
        conv = await cur.fetchone()
        if not conv:
            raise HTTPException(status_code=404, detail="theater conversation not found")

        cur = await db.execute(
            "SELECT rowid, created_at FROM theater_messages WHERE id=? AND conv_id=?",
            (body.message_id, conv_id),
        )
        target = await cur.fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="theater message not found")

        target_created_at = target["created_at"]
        target_rowid = target["rowid"]
        cur = await db.execute(
            "SELECT * FROM theater_messages WHERE conv_id=? "
            "AND (created_at < ? OR (created_at = ? AND rowid <= ?)) "
            "ORDER BY created_at ASC, rowid ASC",
            (conv_id, target_created_at, target_created_at, target_rowid),
        )
        src_rows = await cur.fetchall()

        now = time.time()
        new_conv_id = f"tc_{int(now * 1000)}_{uuid.uuid4().hex[:4]}"
        new_title = body.title.strip() or f"{str(_row_value(conv, 'title', '') or '剧场').strip()} · 分支"
        persona_id = str(_row_value(conv, "persona_id", "") or "")
        model_key = str(_row_value(conv, "model", "") or DEFAULT_MODEL)
        lorebook_ids = [str(x) for x in _parse_json_list(_row_value(conv, "lorebook_ids", "[]"))][:50]
        has_preset_col = await _table_has_column(db, "theater_conversations", "preset_id")
        preset_id = str(_row_value(conv, "preset_id", "") or "") if has_preset_col else ""

        if has_preset_col:
            await db.execute(
                "INSERT INTO theater_conversations (id, title, persona_id, model, created_at, updated_at, lorebook_ids, preset_id) VALUES (?,?,?,?,?,?,?,?)",
                (new_conv_id, new_title, persona_id, model_key, now, now, json.dumps(lorebook_ids), preset_id),
            )
        else:
            await db.execute(
                "INSERT INTO theater_conversations (id, title, persona_id, model, created_at, updated_at, lorebook_ids) VALUES (?,?,?,?,?,?,?)",
                (new_conv_id, new_title, persona_id, model_key, now, now, json.dumps(lorebook_ids)),
            )

        msg_cur = await db.execute("PRAGMA table_info(theater_messages)")
        msg_cols = {row[1] for row in await msg_cur.fetchall()}
        copy_cols = ["id", "conv_id", "role", "content", "created_at", "attachments"]
        for opt_col in ("reasoning_content", "variants", "variant_index", "lore_hits"):
            if opt_col in msg_cols:
                copy_cols.append(opt_col)
        placeholders = ",".join("?" * len(copy_cols))
        insert_sql = f"INSERT INTO theater_messages ({', '.join(copy_cols)}) VALUES ({placeholders})"

        for row in src_rows:
            new_msg_id = f"tm_{uuid.uuid4().hex[:12]}"
            values = []
            for col in copy_cols:
                if col == "id":
                    values.append(new_msg_id)
                elif col == "conv_id":
                    values.append(new_conv_id)
                else:
                    values.append(_row_value(row, col))
            await db.execute(insert_sql, tuple(values))

        await db.commit()

    all_notes = theater_director.load_all_notes()
    if conv_id in all_notes:
        saved_note = theater_director.save_note(new_conv_id, all_notes[conv_id])
    else:
        saved_note = theater_director.default_note()
    bound_up = theater_rp.copy_conv_bindings(conv_id, new_conv_id)
    _deleted_theater_conversations.discard(new_conv_id)

    new_conv = {
        "id": new_conv_id,
        "title": new_title,
        "persona_id": persona_id,
        "model": model_key,
        "created_at": now,
        "updated_at": now,
        "lorebook_ids": lorebook_ids,
        "preset_id": preset_id,
        "director_note": saved_note,
        "user_persona_id": bound_up,
    }
    await manager.broadcast({"type": "theater_conv_created", "data": new_conv})
    return {"conversation": new_conv, "copied_messages": len(src_rows)}


# ── 重新生成（保留多个版本，可左右翻） ──
@router.post("/conversations/{conv_id}/regenerate")
async def regenerate_message(conv_id: str, body: TheaterRegenerateRequest,
                             context_limit: int = 20, temperature: Optional[float] = None,
                             tts_enabled: bool = False, tts_voice: str = "",
                             reasoning_effort: Optional[str] = None):
    live = theater_studio._live.get(body.message_id)
    if live and not live.get("done"):
        raise HTTPException(status_code=409, detail="这条回复正在生成中")
    async with get_db() as db:
        db.row_factory = __import__("aiosqlite").Row
        cur = await db.execute("SELECT model, persona_id FROM theater_conversations WHERE id=?", (conv_id,))
        conv = await cur.fetchone()
        if not conv:
            raise HTTPException(status_code=404, detail="theater conversation not found")

        cur = await db.execute(
            "SELECT rowid, role, created_at FROM theater_messages WHERE id=? AND conv_id=?",
            (body.message_id, conv_id),
        )
        target = await cur.fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="theater message not found")
        if target["role"] != "assistant":
            raise HTTPException(status_code=400, detail="only AI messages can be regenerated")
        target_created_at = target["created_at"]
        target_rowid = target["rowid"]

        model_key = body.model.strip() or conv["model"] or DEFAULT_MODEL
        persona_id = body.persona_id
        now = time.time()
        # 旧回复不再删除：原地生成新版本，旧版本留在 variants 里可以翻回去
        await db.execute(
            "UPDATE theater_conversations SET model=?, persona_id=?, updated_at=? WHERE id=?",
            (model_key, persona_id, now, conv_id),
        )
        await db.commit()

        # 上下文只取这条回复之前的消息（与原位置一致，不把它挪到末尾）
        history, recap = await theater_toc.load_request_history(
            db, conv_id, context_limit, before=(target_created_at, target_rowid)
        )

    ai_msg_id = body.message_id
    _cancel_theater_tts_message(ai_msg_id)
    await theater_studio.invalidate_message(ai_msg_id)
    await asyncio.to_thread(
        delete_message_audio_files, [ai_msg_id], THEATER_TTS_CACHE_DIR
    )

    return await _stream_theater_reply(
        conv_id=conv_id,
        persona_id=persona_id,
        model_key=model_key,
        ai_msg_id=ai_msg_id,
        history=history,
        temperature=temperature,
        tts_enabled=tts_enabled,
        tts_voice=tts_voice,
        regenerate=True,
        reasoning_effort=reasoning_effort,
        recap=recap,
    )


router.include_router(theater_studio.router)

from routes import theater_logs as _theater_log_routes  # noqa: E402  系统日志
router.include_router(_theater_log_routes.router)

from routes import theater_lore as _theater_lore_routes  # noqa: E402  世界书 / 角色卡导入
router.include_router(_theater_lore_routes.router)

from routes import theater_presets as _theater_presets_routes  # noqa: E402  ST 预设 / 纯文本正则
router.include_router(_theater_presets_routes.router)

from routes import theater_rp as _theater_rp_routes  # noqa: E402  角色头像 / 玩家马甲 / 剧场独立思考强度
router.include_router(_theater_rp_routes.router)
