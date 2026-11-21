"""SSE 端点在后台任务失败时必须正常收尾。

原来的写法把「结束标记」放在 try/except/else 之后：只要 else 分支里抛错
（例如保存会话失败），结束标记就不会入队，生成器永久阻塞，HTTP 请求一直挂着，
既不返回也不报错。

另外覆盖受管后台任务：任务异常必须被记录，而不是只打印一行
"Task exception was never retrieved"。
"""
import asyncio
import logging
import unittest
from unittest.mock import patch

from fastapi.responses import StreamingResponse

import background_tasks
from routes import ghost_forest as gf


class FakeIdeaReq:
    def __init__(self, idea: str):
        self.idea = idea


async def _drain(response: StreamingResponse, limit: int = 50):
    """把 SSE 响应读完；超过 limit 条视为异常。"""
    events = []
    async for chunk in response.body_iterator:
        events.append(chunk)
        if len(events) >= limit:
            break
    return events


class GhostForestSseTerminationTests(unittest.IsolatedAsyncioTestCase):
    async def _run_outline(self, save_session):
        async def fake_stream(messages, model):
            yield "剧本标题：测试"

        with patch.object(gf, "load_session", return_value={"model": "m", "status": "new"}), \
             patch.object(gf, "get_persona", return_value=None), \
             patch.object(gf, "stream_ai", fake_stream), \
             patch.object(gf, "save_session", save_session):
            response = await gf.api_generate_outline("sid", FakeIdeaReq("一个脑洞"))
            # 关键：给一个上限。修复前这里会一直阻塞到超时。
            return await asyncio.wait_for(_drain(response), timeout=10)

    async def test_stream_ends_normally(self):
        calls = []

        def save_session(session):
            calls.append(session)

        events = await self._run_outline(save_session)
        self.assertTrue(events, "SSE 应当有输出")
        self.assertTrue(any('"type": "done"' in e for e in events), events)

    async def test_stream_ends_even_when_persist_fails(self):
        """保存会话失败时，生成器也必须收到结束标记，否则请求永久挂起。"""
        state = {"calls": 0}

        def save_session(session):
            state["calls"] += 1
            if state["calls"] > 1:  # 第一次是入队前的正常保存，第二次是流内保存
                raise RuntimeError("模拟落盘失败")

        events = await self._run_outline(save_session)
        self.assertTrue(any('"type": "done"' in e for e in events),
                        f"后台失败时也必须收尾，实际收到：{events}")
        self.assertGreaterEqual(state["calls"], 2)


class ManagedBackgroundTaskTests(unittest.IsolatedAsyncioTestCase):
    async def test_spawn_holds_task_until_done(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def worker():
            started.set()
            await release.wait()

        task = background_tasks.spawn(worker())
        await asyncio.wait_for(started.wait(), timeout=5)
        self.assertGreaterEqual(background_tasks.running_count(), 1)

        release.set()
        await asyncio.wait_for(task, timeout=5)
        # 任务结束后应自动移出托管集合
        for _ in range(50):
            if background_tasks.running_count() == 0:
                break
            await asyncio.sleep(0.02)
        self.assertEqual(background_tasks.running_count(), 0)

    async def test_spawn_logs_background_exception(self):
        async def boom():
            raise RuntimeError("后台炸了")

        with self.assertLogs(background_tasks.log, level=logging.ERROR) as captured:
            task = background_tasks.spawn(boom())
            # 任务本身会抛错，这里收掉异常，只验证错误被记录下来了
            await asyncio.gather(task, return_exceptions=True)
            # 让 done_callback 跑完
            await asyncio.sleep(0.05)

        self.assertTrue(any("后台炸了" in line for line in captured.output), captured.output)

    async def test_cancel_all_cancels_pending_tasks(self):
        release = asyncio.Event()

        async def worker():
            await release.wait()

        task = background_tasks.spawn(worker())
        await asyncio.sleep(0.05)
        await background_tasks.cancel_all()
        self.assertTrue(task.cancelled() or task.done())
        self.assertEqual(background_tasks.running_count(), 0)


if __name__ == "__main__":
    unittest.main()
