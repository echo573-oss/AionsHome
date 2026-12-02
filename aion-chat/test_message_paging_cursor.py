"""历史消息翻页游标的回归测试。

背景：同一秒内发出的多条消息，created_at 完全相同。旧的翻页实现只用
时间戳做游标（created_at < before），于是同一秒的其余消息会被跳过，
翻页时消息会"凭空少掉"。

修复方式是引入 (created_at, rowid) 复合游标：请求里带上上一页最早那条
消息的 ID，服务端用行号做第二级排序键精确切分。

这里固定住三件事：
1. 同秒消息翻页不丢、不重
2. 定位跳转（messages_around）能准确取到目标及其前后
3. 不带 before_id 的旧调用方式仍然可用（向后兼容）
"""
import asyncio
import unittest

from fastapi.testclient import TestClient

from main import app
from database import init_db, get_db


# 从真实允许的本机入口进入，验证分页逻辑而不是匿名访问拦截。
client = TestClient(app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50000))

CONV_ID = 'conv-paging-cursor'
ARCHIVE_CONV_ID = 'conv_lan_ordered_raw_paging'
ROOM_ID = 'room-paging-cursor'


async def _seed_same_second_messages(count=6):
    """写入同一秒内的 count 条消息，外加一条更早的，构造真实的翻页场景。"""
    async with get_db() as db:
        await db.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?,?,?,?)",
            (CONV_ID, 'paging cursor', 1000.0, 2000.0))
        # 更早的一条，用于确认第一页边界
        await db.execute(
            "INSERT INTO messages (id, conv_id, role, content, created_at) VALUES (?,?,?,?,?)",
            ('msg-older', CONV_ID, 'user', 'older', 1000.0))
        for index in range(count):
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at) VALUES (?,?,?,?,?)",
                (f'msg-same-{index}', CONV_ID, 'user', f'same-second-{index}', 2000.0))
        await db.commit()


async def _seed_archive_messages():
    """写入时间戳倒序的原始导入对话，校验按 rowid 正向分页。"""
    async with get_db() as db:
        await db.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?,?,?,?)",
            (ARCHIVE_CONV_ID, 'archive order', 1000.0, 3000.0))
        for idx, ts in enumerate([3000.0, 2000.0, 1000.0, 2500.0]):
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at) VALUES (?,?,?,?,?)",
                (f'raw-{idx}', ARCHIVE_CONV_ID, 'user', f'raw-{idx}', ts))
        await db.commit()


async def _seed_chatroom_same_second_messages(count=6):
    async with get_db() as db:
        await db.execute(
            "INSERT INTO chatroom_rooms (id, title, type, created_at, updated_at) VALUES (?,?,?,?,?)",
            (ROOM_ID, 'room paging cursor', 'group', 1000.0, 2000.0))
        await db.execute(
            "INSERT INTO chatroom_messages (id, room_id, sender, content, created_at) VALUES (?,?,?,?,?)",
            ('cr-older', ROOM_ID, 'user', 'older', 1000.0))
        for index in range(count):
            await db.execute(
                "INSERT INTO chatroom_messages (id, room_id, sender, content, created_at) VALUES (?,?,?,?,?)",
                (f'cr-same-{index}', ROOM_ID, 'user', f'same-{index}', 2000.0))
        await db.commit()


async def _clear():
    async with get_db() as db:
        await db.execute("DELETE FROM messages WHERE conv_id IN (?,?)", (CONV_ID, ARCHIVE_CONV_ID))
        await db.execute("DELETE FROM conversations WHERE id IN (?,?)", (CONV_ID, ARCHIVE_CONV_ID))
        await db.execute("DELETE FROM chatroom_messages WHERE room_id=?", (ROOM_ID,))
        await db.execute("DELETE FROM chatroom_rooms WHERE id=?", (ROOM_ID,))
        await db.commit()


def _seed_other_conversation():
    async def run():
        async with get_db() as db:
            await db.execute(
                "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?,?,?,?)",
                ('conv-other', 'other', 1000.0, 2000.0))
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at) VALUES (?,?,?,?,?)",
                ('msg-other', 'conv-other', 'user', 'other', 2000.0))
            await db.commit()
    return run()


async def _conversation_exists(conv_id):
    async with get_db() as db:
        cursor = await db.execute(
            "SELECT id, updated_at FROM conversations WHERE id=?",
            (conv_id,),
        )
        return await cursor.fetchone() is not None


def _drop_other_conversation():
    async def run():
        async with get_db() as db:
            await db.execute("DELETE FROM messages WHERE conv_id=?", ('conv-other',))
            await db.execute("DELETE FROM conversations WHERE id=?", ('conv-other',))
            await db.commit()
    return run()


def _message_order(message_id):
    """消息在时间轴上的位置；同秒内按写入顺序（rowid）排列。"""
    if message_id == 'msg-older':
        return (1000.0, 0)
    index = int(message_id.rsplit('-', 1)[1])
    return (2000.0, index)


class MessagePagingCursorTests(unittest.TestCase):
    def setUp(self):
        # The test process redirects DB_PATH to a temporary directory, but the
        # schema still has to be created there before the fixtures can insert.
        asyncio.run(init_db())
        asyncio.run(_clear())
        asyncio.run(_seed_same_second_messages())
        self.assertTrue(asyncio.run(_conversation_exists(CONV_ID)))

    def tearDown(self):
        asyncio.run(_clear())

    def _messages(self, **params):
        response = client.get(f'/api/conversations/{CONV_ID}/messages', params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_same_second_messages_are_not_skipped_when_paging(self):
        """翻页到同秒消息的末尾时，同一秒的其它消息仍然要能取到。"""
        # 接口统一按时间正序返回（旧的在前）
        first = self._messages(limit=3)
        self.assertEqual([m['id'] for m in first], ['msg-same-3', 'msg-same-4', 'msg-same-5'])

        # 带上上一页最早一条的 ID，才能在同一秒内继续往下翻
        oldest = first[0]
        second = self._messages(limit=3, before=oldest['created_at'], before_id=oldest['id'])
        self.assertEqual([m['id'] for m in second], ['msg-same-0', 'msg-same-1', 'msg-same-2'])

        # 继续翻到更早一秒的那条
        oldest2 = second[0]
        third = self._messages(limit=3, before=oldest2['created_at'], before_id=oldest2['id'])
        self.assertEqual([m['id'] for m in third], ['msg-older'])

        # 全部取到且没有重复
        seen = [m['id'] for m in first + second + third]
        self.assertEqual(len(seen), len(set(seen)))
        self.assertEqual(len(seen), 7)

    def test_paging_without_before_id_keeps_legacy_behaviour(self):
        """旧的调用方式（只传 before）不能因为游标改动而失效。"""
        rows = self._messages(limit=3, before=2000.0)
        self.assertTrue(all(m['created_at'] < 2000.0 for m in rows))
        self.assertEqual([m['id'] for m in rows], ['msg-older'])

    def test_messages_around_locates_target_among_same_second_messages(self):
        """定位跳转要能在同秒消息里准确找到目标，并带上前后各若干条。"""
        response = client.get(f'/api/conversations/{CONV_ID}/messages-around/msg-same-3',
                               params={'limit': 2})
        self.assertEqual(response.status_code, 200, response.text)
        rows = response.json()
        ids = [m['id'] for m in rows]
        self.assertIn('msg-same-3', ids)
        # 目标之前应包含更早的同秒消息
        self.assertIn('msg-same-2', ids)
        self.assertIn('msg-same-4', ids)
        # 结果按时间正序返回（旧的在前）
        self.assertEqual(ids, sorted(ids, key=_message_order))

    def test_messages_around_ignores_messages_from_other_conversations(self):
        """定位查询必须限定在同一个会话内，不能串到别的会话。"""
        asyncio.run(_seed_other_conversation())
        try:
            self.assertTrue(asyncio.run(_conversation_exists('conv-other')))
            response = client.get(f'/api/conversations/{CONV_ID}/messages-around/msg-same-3',
                                   params={'limit': 5})
            self.assertEqual(response.status_code, 200, response.text)
            ids = [m['id'] for m in response.json()]
            self.assertNotIn('msg-other', ids)

            foreign_target = client.get(f'/api/conversations/{CONV_ID}/messages-around/msg-other',
                                        params={'limit': 5})
            self.assertEqual(foreign_target.status_code, 200, foreign_target.text)
            self.assertEqual(foreign_target.json(), [])
        finally:
            asyncio.run(_drop_other_conversation())

    def test_downward_paging_after_cursor_handles_same_second_and_fallbacks(self):
        """私聊向下翻页支持同秒游标续加载，不丢不重且按时间正序返回。"""
        first = self._messages(limit=3, after=1000.0, after_id='msg-older')
        self.assertEqual([m['id'] for m in first], ['msg-same-0', 'msg-same-1', 'msg-same-2'])

        last1 = first[-1]
        second = self._messages(limit=3, after=last1['created_at'], after_id=last1['id'])
        self.assertEqual([m['id'] for m in second], ['msg-same-3', 'msg-same-4', 'msg-same-5'])

        last2 = second[-1]
        third = self._messages(limit=3, after=last2['created_at'], after_id=last2['id'])
        self.assertEqual(third, [])

        # 仅传 after（兼容旧写法）或 after_id 已删除时退回按时间戳过滤
        by_ts = self._messages(limit=3, after=1000.0)
        self.assertEqual([m['id'] for m in by_ts], ['msg-same-0', 'msg-same-1', 'msg-same-2'])
        deleted_cursor = self._messages(limit=3, after=1000.0, after_id='missing-id')
        self.assertEqual([m['id'] for m in deleted_cursor], ['msg-same-0', 'msg-same-1', 'msg-same-2'])
        missing_only = self._messages(limit=3, after_id='missing-id')
        self.assertEqual(missing_only, [])

    def test_archive_order_downward_paging_uses_rowid_order(self):
        """原始归档顺序对话向下翻页按导入 rowid 正向推进，不被倒序时间戳打乱。"""
        asyncio.run(_seed_archive_messages())
        resp1 = client.get(f'/api/conversations/{ARCHIVE_CONV_ID}/messages',
                           params={'limit': 2, 'after': 3000.0, 'after_id': 'raw-0'})
        self.assertEqual(resp1.status_code, 200, resp1.text)
        page1 = resp1.json()
        self.assertEqual([m['id'] for m in page1], ['raw-1', 'raw-2'])

        resp2 = client.get(f'/api/conversations/{ARCHIVE_CONV_ID}/messages',
                           params={'limit': 2, 'after': page1[-1]['created_at'], 'after_id': page1[-1]['id']})
        self.assertEqual(resp2.status_code, 200, resp2.text)
        self.assertEqual([m['id'] for m in resp2.json()], ['raw-3'])

    def test_chatroom_bidirectional_paging_and_around_bounds(self):
        """聊天室支持同秒双向翻页，且 around 精确返回 has_more_older / has_more_newer。"""
        asyncio.run(_seed_chatroom_same_second_messages())

        def room_msgs(**params):
            r = client.get(f'/api/chatroom/rooms/{ROOM_ID}/messages', params=params)
            self.assertEqual(r.status_code, 200, r.text)
            return r.json()

        latest = room_msgs(limit=3)
        self.assertEqual([m['id'] for m in latest], ['cr-same-3', 'cr-same-4', 'cr-same-5'])
        older = room_msgs(limit=3, before=latest[0]['created_at'], before_id=latest[0]['id'])
        self.assertEqual([m['id'] for m in older], ['cr-same-0', 'cr-same-1', 'cr-same-2'])
        oldest = room_msgs(limit=3, before=older[0]['created_at'], before_id=older[0]['id'])
        self.assertEqual([m['id'] for m in oldest], ['cr-older'])

        fwd1 = room_msgs(limit=3, after=oldest[0]['created_at'], after_id=oldest[0]['id'])
        self.assertEqual([m['id'] for m in fwd1], ['cr-same-0', 'cr-same-1', 'cr-same-2'])
        fwd2 = room_msgs(limit=3, after=fwd1[-1]['created_at'], after_id=fwd1[-1]['id'])
        self.assertEqual([m['id'] for m in fwd2], ['cr-same-3', 'cr-same-4', 'cr-same-5'])
        self.assertEqual(room_msgs(limit=3, after=fwd2[-1]['created_at'], after_id=fwd2[-1]['id']), [])

        # 中间消息：前后都有更多
        mid = client.get(f'/api/chatroom/rooms/{ROOM_ID}/messages/around/cr-same-2',
                         params={'before_count': 10, 'after_count': 2})
        self.assertEqual(mid.status_code, 200, mid.text)
        mid_data = mid.json()
        self.assertTrue(mid_data['ok'])
        self.assertEqual([m['id'] for m in mid_data['messages']],
                         ['cr-older', 'cr-same-0', 'cr-same-1', 'cr-same-2', 'cr-same-3', 'cr-same-4'])
        self.assertFalse(mid_data['has_more_older'])
        self.assertTrue(mid_data['has_more_newer'])

        # 刚好包住尾部时 has_more_newer 必须为 False
        exact = client.get(f'/api/chatroom/rooms/{ROOM_ID}/messages/around/cr-same-2',
                           params={'before_count': 10, 'after_count': 3})
        self.assertEqual(exact.status_code, 200, exact.text)
        exact_data = exact.json()
        self.assertFalse(exact_data['has_more_older'])
        self.assertFalse(exact_data['has_more_newer'])

        # after_count=0 时仍能探测到后面还有消息
        zero_after = client.get(f'/api/chatroom/rooms/{ROOM_ID}/messages/around/cr-same-2',
                                params={'before_count': 10, 'after_count': 0})
        self.assertEqual(zero_after.status_code, 200, zero_after.text)
        self.assertTrue(zero_after.json()['has_more_newer'])
        self.assertEqual(zero_after.json()['messages'][-1]['id'], 'cr-same-2')


if __name__ == '__main__':
    unittest.main()
