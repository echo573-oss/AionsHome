"""私聊消息与增量回放共用调用方的事务。返回的事件只能在提交后广播。"""
import json
from uuid import uuid4

from config import private_ai_name
from sync_events import append_sync_event, attach_sync_seq


async def private_event(db, kind, message):
    event = {"type": kind, "data": message}
    seq = await append_sync_event(db, event)
    if seq is None:
        raise ValueError(f"不支持的私聊事件: {kind}")
    return attach_sync_seq(event, seq)


async def insert_private_message(db, message, *, touch=True):
    """不提交、不广播。调用方可在同一事务登记去重、记忆等关联数据。"""
    data = dict(message)
    attachments = list(data.get("attachments") or [])
    data["attachments"] = attachments
    decision = None
    if data["role"] == "assistant":
        from autonomy_state import strip_autonomy_state
        from expressive_voice import VOICE_SPAN, append_voice_clip, extract
        from proactive_companionship import extract_next_chat_decision

        text = data["content"]
        if VOICE_SPAN.search(text):
            text, clips = extract(text)
            if not any(isinstance(a, dict) and a.get("type") == "expressive_voice" for a in attachments):
                append_voice_clip(data, attachments, "aion", clips)
        text, decision = extract_next_chat_decision(text)
        data["content"] = strip_autonomy_state(text)
        data["sender"] = data["sender_name"] = private_ai_name()

    # 保留纯文字主回复的空值约定，音乐历史会跳过无附件记录。
    raw_attachments = json.dumps(attachments, ensure_ascii=False)
    if not attachments and message.get("attachments", []) is None:
        raw_attachments = ""
    params = (data["id"], data["conv_id"], data["role"], data["content"],
              data["created_at"], raw_attachments)
    if "reasoning_content" in data:
        cursor = await db.execute(
            "INSERT INTO messages (id,conv_id,role,content,created_at,attachments,reasoning_content) "
            "VALUES (?,?,?,?,?,?,?)", (*params, data["reasoning_content"]),
        )
    else:
        cursor = await db.execute(
            "INSERT INTO messages (id,conv_id,role,content,created_at,attachments) VALUES (?,?,?,?,?,?)",
            params,
        )
    if cursor.rowcount != 1:
        raise RuntimeError("私聊消息未写入")
    if touch:
        await db.execute("UPDATE conversations SET updated_at=? WHERE id=?",
                         (data["created_at"], data["conv_id"]))
    event = await private_event(db, "msg_created", data)
    # 仅实时路径消费一次。指令不进历史、同步包或客户端。
    if isinstance(decision, int):
        event["_next_chat_minutes"] = decision
    return event


async def insert_private_memory_records(
    db, conv_id, user_msg_id, ai_msg_id, reply_ts, records,
    *, cover: bool = True, source_label: str | None = None,
):
    if not records:
        return []

    from memory import _pack_embedding, memory_kind_for_type, memory_kind_label
    from memory_coverage import OWNER_MAIN, mark_covered

    sources = [source_label or f"private:{ai_msg_id}"]
    start_ts = reply_ts
    if user_msg_id:
        cursor = await db.execute(
            "SELECT created_at FROM messages WHERE id=? AND conv_id=? AND role='user'",
            (user_msg_id, conv_id),
        )
        user_row = await cursor.fetchone()
        if user_row:
            sources.insert(0, f"private:{user_msg_id}")
            start_ts = min(user_row[0], reply_ts)

    source_json = json.dumps(sources)
    saved = []
    for kind, content, vector in records:
        mem_id = f"mem_{uuid4().hex}"
        # 主库用 type 表示分类；显式录入不再一律当「长期重要」。
        mem_type = {"daily": "daily", "long_term": "important", "friend": "friend"}.get(
            kind, "daily",
        )
        await db.execute(
            "INSERT INTO memories (id, content, type, created_at, source_conv, embedding, keywords, "
            "importance, source_start_ts, source_end_ts, unresolved, source_msg_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (mem_id, content, mem_type, reply_ts, conv_id, _pack_embedding(vector) if vector else None,
             "", 0.5, start_ts, reply_ts, 0, source_json),
        )
        saved.append({
            "id": mem_id, "content": content, "type": mem_type, "created_at": reply_ts,
            "keywords": "", "importance": 0.5, "source_start_ts": start_ts,
            "source_end_ts": reply_ts, "source_msg_id": source_json,
            "memory_kind": memory_kind_for_type(mem_type),
            "memory_kind_label": memory_kind_label(mem_type),
        })
        # 登记这轮消息已被覆盖，digest 再次取数时跳过，避免同一段对话被记两遍。
        # 听歌在场记忆是额外一层，不把整轮对话标成已覆盖。
        if not cover:
            continue
        try:
            await mark_covered(
                db, OWNER_MAIN, sources, memory_id=mem_id, origin="explicit",
                now=reply_ts,
            )
        except Exception as cov_exc:
            print(f"[memory_record] 覆盖登记失败，不影响写入: {type(cov_exc).__name__}")
    return saved
