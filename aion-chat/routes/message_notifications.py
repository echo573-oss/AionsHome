"""首页红点对账：只返回每个会话最后一条收到的消息坐标。"""

import time

from fastapi import APIRouter, Response

from database import get_db


router = APIRouter(prefix="/api/message-notifications", tags=["message-notifications"])


@router.get("/latest")
async def latest_incoming_messages(response: Response):
    response.headers["Cache-Control"] = "no-store"
    # 首次打开只以当时的历史为基线，不把刚到的消息算进旧历史。
    as_of = time.time()
    async with get_db() as db:
        cursor = await db.execute("""
            SELECT 'chat', c.id, m.id, m.created_at
              FROM conversations c JOIN messages m ON m.id = (
                SELECT id FROM messages WHERE conv_id = c.id AND role = 'assistant'
                ORDER BY created_at DESC, id DESC LIMIT 1
              )
            UNION ALL
            SELECT CASE WHEN r.type='connor_1v1' THEN 'lumi' ELSE 'chatroom' END, r.id, m.id, m.created_at
              FROM chatroom_rooms r JOIN chatroom_messages m ON m.id = (
                SELECT id FROM chatroom_messages WHERE room_id = r.id AND sender NOT IN ('user', 'system', '')
                ORDER BY created_at DESC, id DESC LIMIT 1
              )
        """)
        rows = await cursor.fetchall()
    return {
        "as_of": as_of,
        "latest": [
            {"kind": kind, "scope_id": scope, "id": msg_id, "created_at": created_at}
            for kind, scope, msg_id, created_at in rows
        ],
    }
