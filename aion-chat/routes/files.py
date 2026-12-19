"""
文件管理路由：上传、聊天记录文件 CRUD、导出
"""

import time, re, mimetypes
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile
from uuid import uuid4

from fastapi import APIRouter, UploadFile, File, HTTPException
from pydantic import BaseModel

from config import (
    UPLOADS_DIR, CHATS_DIR, ALLOWED_TYPES,
    load_worldbook, load_file_index, save_file_index, sanitize_filename,
)
from database import get_db
from ws import manager
from sync_log import append_sync_event, attach_sync_seq

router = APIRouter()


def _chat_file_path(filename):
    # 索引也可能保留旧版本留下的不安全路径。
    if not isinstance(filename, str) or not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]+\.md', filename, re.I):
        return None
    if PureWindowsPath(filename).is_reserved():
        return None
    path = CHATS_DIR / filename
    if path.is_symlink() or path.resolve().parent != CHATS_DIR.resolve():
        return None
    return path


def _replace_chat_file(path, content):
    # 先写同目录临时文件；失败时原文件不动。
    tmp = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            tmp = Path(handle.name)
            handle.write(content)
        tmp.replace(path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


# ── 导出对话到 .md 文件 ───────────────────────────
async def export_conversation(conv_id: str):
    import aiosqlite
    async with get_db() as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM conversations WHERE id=?", (conv_id,))
        conv = await cur.fetchone()
        if not conv:
            return
        cur = await db.execute("SELECT * FROM messages WHERE conv_id=? ORDER BY created_at", (conv_id,))
        msgs = await cur.fetchall()

    lines = [f"# {conv['title']}", f"> 模型: {conv['model']}", f"> ID: {conv_id}", ""]
    wb = load_worldbook()
    u_name = wb.get("user_name", "你")
    a_name = wb.get("ai_name", "AI")
    for m in msgs:
        if m["role"] in ("cam_user", "cam_log", "cam_trigger"):
            continue
        role = u_name if m["role"] == "user" else a_name
        ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(m["created_at"]))
        lines.append(f"### {role} · {ts}")
        lines.append("")
        lines.append(m["content"])
        lines.append("")

    idx = load_file_index()
    old_filename = idx.get(conv_id)
    old_path = _chat_file_path(old_filename)
    safe_title = sanitize_filename(conv['title'])[:180] or f"chat-{uuid4().hex}"
    filename = f"{safe_title}.md"
    filepath = _chat_file_path(filename)
    if filepath is None:
        safe_title = f"chat-{uuid4().hex}"
        filename = f"{safe_title}.md"
        filepath = CHATS_DIR / filename

    occupied = {name.casefold() for cid, name in idx.items() if cid != conv_id and isinstance(name, str)}
    if filename.casefold() in occupied or (filepath.exists() and filepath != old_path):
        counter = 2
        while True:
            filename = f"{safe_title} ({counter}).md"
            filepath = _chat_file_path(filename)
            if filepath is not None and filename.casefold() not in occupied and not filepath.exists():
                break
            counter += 1

    _replace_chat_file(filepath, "\n".join(lines))
    idx[conv_id] = filename
    save_file_index(idx)
    if old_path is not None and old_path != filepath and old_path.name.casefold() not in occupied:
        old_path.unlink(missing_ok=True)


def delete_exported_file(conv_id: str):
    idx = load_file_index()
    filename = idx.pop(conv_id, None)
    if filename:
        filepath = _chat_file_path(filename)
        if filepath is not None and not any(isinstance(name, str) and name.casefold() == filename.casefold() for name in idx.values()):
            filepath.unlink(missing_ok=True)
        save_file_index(idx)


def parse_chat_file(content: str):
    lines = content.replace('\r\n', '\n').split('\n')
    title = model = conv_id = ""
    messages = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith('# '):
            title = line[2:].strip()
        elif line.startswith('> 模型: '):
            model = line[len('> 模型: '):].strip()
        elif line.startswith('> ID: '):
            conv_id = line[len('> ID: '):].strip()
        elif line.startswith('### '):
            break
        i += 1

    wb = load_worldbook()
    a_name = wb.get("ai_name", "AI")
    speaker_prefixes = tuple(f"### {name} ·" for name in (wb.get("user_name", "你"), a_name))
    msg_re = re.compile(r'^### (.+?) · (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})$')
    cur_role = cur_time = None
    cur_lines = []
    while i < len(lines):
        m = msg_re.match(lines[i])
        if m:
            if cur_role is not None:
                messages.append({"role": "user" if cur_role != a_name else "assistant",
                                 "content": '\n'.join(cur_lines).strip(),
                                 "created_at": time.mktime(time.strptime(cur_time, "%Y-%m-%d %H:%M:%S"))})
            cur_role, cur_time, cur_lines = m.group(1), m.group(2), []
        elif lines[i].startswith(speaker_prefixes):
            raise ValueError("消息标题的日期格式不正确")
        else:
            cur_lines.append(lines[i])
        i += 1
    if cur_role is not None:
        messages.append({"role": "user" if cur_role != a_name else "assistant",
                         "content": '\n'.join(cur_lines).strip(),
                         "created_at": time.mktime(time.strptime(cur_time, "%Y-%m-%d %H:%M:%S"))})
    return {"title": title, "model": model, "conv_id": conv_id, "messages": messages}


# ── 上传 ──────────────────────────────────────────
@router.post("/api/upload")
async def upload_file(file: UploadFile = File(...)):
    from document_attachments import (
        build_document_metadata,
        is_document_upload,
        validate_document_bytes,
    )

    content = await file.read()
    # 通用文档附件（第一版支持 .md / .txt）
    if is_document_upload(file.filename or "", file.content_type or ""):
        try:
            spec, text = validate_document_bytes(
                content, file.filename or "", file.content_type or ""
            )
        except ValueError as exc:
            return {"error": str(exc)}
        fname = f"{int(time.time()*1000)}{spec.ext}"
        fpath = UPLOADS_DIR / fname
        fpath.write_bytes(content)
        url = f"/uploads/{fname}"
        return build_document_metadata(
            url=url,
            name=file.filename or fname,
            spec=spec,
            size_bytes=len(content),
            text=text,
        )

    # 浏览器可能附带 codec 参数，如 audio/webm;codecs=opus，取分号前部分比较
    base_type = (file.content_type or "").split(";")[0].strip()
    if base_type not in ALLOWED_TYPES:
        return {"error": f"不支持的文件类型: {file.content_type}"}
    ext = mimetypes.guess_extension(base_type) or ".bin"
    if ext == '.jpe': ext = '.jpg'
    fname = f"{int(time.time()*1000)}{ext}"
    fpath = UPLOADS_DIR / fname
    if len(content) > 100 * 1024 * 1024:
        return {"error": "文件太大，最大 100MB"}
    fpath.write_bytes(content)
    url = f"/uploads/{fname}"
    return {"url": url, "type": file.content_type, "name": file.filename}


@router.get("/api/documents/content")
async def read_document_attachment_content(url: str, name: str = ""):
    """按站内相对 URL 安全读取已上传文档原文，供聊天界面点击查看原文使用。"""
    from document_attachments import (
        build_document_metadata,
        extract_document_text,
        get_document_format,
        resolve_document_path,
    )

    fpath = resolve_document_path(url)
    if fpath is None or not fpath.is_file():
        raise HTTPException(404, "文档不存在或无法访问")
    spec = get_document_format(name or fpath.name)
    if spec is None:
        raise HTTPException(400, "不支持的文档格式")
    try:
        text = extract_document_text(fpath)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    meta = build_document_metadata(
        url=url.split("?", 1)[0].strip(),
        name=name or fpath.name,
        spec=spec,
        size_bytes=fpath.stat().st_size,
        text=text,
    )
    return {**meta, "content": text}


# ── 文件列表 / 读取 / 保存 ────────────────────────
class FileContent(BaseModel):
    content: str

@router.get("/api/files")
async def list_files():
    idx = load_file_index()
    result = []
    for cid, fname in idx.items():
        fp = _chat_file_path(fname)
        if fp is not None and fp.is_file():
            result.append({"conv_id": cid, "filename": fname, "size": fp.stat().st_size})
    return result

@router.get("/api/files/{conv_id}")
async def read_chat_file(conv_id: str):
    idx = load_file_index()
    fname = idx.get(conv_id)
    if not fname:
        return {"error": "文件不存在"}
    fp = _chat_file_path(fname)
    if fp is None or not fp.is_file():
        return {"error": "文件不存在"}
    return {"content": fp.read_text(encoding='utf-8'), "filename": fname}

@router.put("/api/files/{conv_id}")
async def save_chat_file(conv_id: str, body: FileContent):
    import window_toc
    toc_changed = False
    async with get_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute("SELECT title, model FROM conversations WHERE id=?", (conv_id,))
        conversation = await cursor.fetchone()
        if conversation is None:
            await db.rollback()
            raise HTTPException(404, "对话不存在")
        try:
            parsed = parse_chat_file(body.content)
        except (ValueError, OverflowError, OSError) as exc:
            await db.rollback()
            raise HTTPException(422, "消息时间格式有误，原对话未更改") from exc
        if not parsed["messages"]:
            await db.rollback()
            raise HTTPException(422, "未找到有效消息，原对话未更改")
        if parsed["conv_id"] and parsed["conv_id"] != conv_id:
            await db.rollback()
            raise HTTPException(422, "文件与当前对话不匹配，原对话未更改")

        title = parsed["title"] or conversation[0]
        model = parsed["model"] or conversation[1]
        await db.execute("UPDATE conversations SET title=?, model=?, updated_at=? WHERE id=?",
                         (title, model, time.time(), conv_id))
        await db.execute("DELETE FROM messages WHERE conv_id=? AND role NOT IN ('cam_user', 'cam_log', 'cam_trigger')",
                         (conv_id,))
        for m in parsed["messages"]:
            msg_id = f"msg_{uuid4().hex}"
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at) VALUES (?,?,?,?,?)",
                (msg_id, conv_id, m["role"], m["content"], m["created_at"])
            )
        # 整窗替换只要求各端按既有 file_synced 重新取页，不把历史当作新消息。
        changed = {"type": "conv_updated", "data": {"id": conv_id, "title": title, "model": model}}
        refresh = {"type": "file_synced", "data": {"conv_id": conv_id}}
        changed = attach_sync_seq(changed, await append_sync_event(db, changed))
        refresh = attach_sync_seq(refresh, await append_sync_event(db, refresh))
        idx = load_file_index()
        fp = _chat_file_path(idx.get(conv_id))
        occupied = {name.casefold() for cid, name in idx.items() if cid != conv_id and isinstance(name, str)}
        if fp is None or fp.name.casefold() in occupied:
            fp = CHATS_DIR / f"chat-{uuid4().hex}.md"
        _replace_chat_file(fp, body.content)
        if idx.get(conv_id) != fp.name:
            idx[conv_id] = fp.name
            save_file_index(idx)
        toc_changed = await window_toc.reset_scope_after_replace_in_tx(db, "private", conv_id)
        await db.commit()

    window_toc.cancel_scope_runtime("private", conv_id)
    await manager.broadcast(changed)
    await manager.broadcast(refresh)
    if toc_changed:
        await window_toc.notify_toc_updated("private", conv_id)
    return {"ok": True}
