"""LifespanShutdownManager 异常隔离、逆序关闭与任务取消回归测试。"""

import asyncio
import logging
import unittest

from main import LifespanShutdownManager


class LifespanShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_stop_hook_does_not_skip_tasks_remaining_producers_or_dependencies(self):
        events: list[str] = []
        logger = logging.getLogger("test_lifespan_shutdown")
        mgr = LifespanShutdownManager(logger=logger)

        task_cancelled = False

        async def bg_worker():
            nonlocal task_cancelled
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                task_cancelled = True
                events.append("task_cancelled")
                raise

        mgr.register_task("bg_worker", asyncio.create_task(bg_worker()))
        await asyncio.sleep(0)

        async def stop_post():
            events.append("stop_post")

        async def stop_kitchen_broken():
            events.append("stop_kitchen_broken")
            raise RuntimeError("kitchen stop failed")

        async def stop_life_diary():
            events.append("stop_life_diary")

        def stop_sync_worker_broken():
            events.append("stop_sync_worker_broken")
            raise OSError("sync stop failed")

        async def stop_hung():
            events.append("stop_hung")
            await asyncio.Future()

        # 按启动顺序登记（停机按逆序执行，先停后启的生产者，再释放共享依赖）
        mgr.register_producer("post", stop_post)
        mgr.register_producer("kitchen", stop_kitchen_broken)
        mgr.register_producer("life_diary", stop_life_diary)
        mgr.register_producer("sync_broken", stop_sync_worker_broken)
        mgr.register_producer("hung", stop_hung, timeout=0.05)

        async def close_embedding_broken():
            events.append("dep_embedding_broken")
            raise RuntimeError("embedding client failed")

        async def close_http():
            events.append("dep_http")

        mgr.register_dependency("embedding", close_embedding_broken)
        mgr.register_dependency("http", close_http)

        failed = await mgr.run(task_timeout=1.0)
        self.assertTrue(task_cancelled)
        self.assertEqual(
            events,
            [
                "task_cancelled",
                "stop_hung",
                "stop_sync_worker_broken",
                "stop_life_diary",
                "stop_kitchen_broken",
                "stop_post",
                "dep_embedding_broken",
                "dep_http",
            ],
        )
        self.assertEqual(failed, ["hung", "sync_broken", "kitchen", "embedding"])


if __name__ == "__main__":
    unittest.main()
