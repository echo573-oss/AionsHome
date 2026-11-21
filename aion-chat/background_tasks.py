"""受托管的后台任务。

`asyncio.create_task` 返回的 Task 如果没人持有引用，它抛异常时 asyncio 只会打印
一行 "Task exception was never retrieved"——调用方完全不知情，既没有日志线索，
也无法确认任务是否跑完。SSE 场景更糟：后台任务中途挂掉，结束标记不会入队，
生成器会永久阻塞，HTTP 请求一直挂着。

这里统一持有任务引用，并在任务结束时记录结果，把"静默失败"变成"可见失败"。
"""
from __future__ import annotations

import asyncio
import logging

log = logging.getLogger(__name__)

_running: set[asyncio.Task] = set()


def spawn(coroutine, *, name: str | None = None) -> asyncio.Task:
    """启动一个受托管的后台任务。

    返回的 Task 供调用方在需要时取消；任务结束会自动从托管集合里移除。
    """
    task = asyncio.create_task(coroutine, name=name)
    _running.add(task)
    task.add_done_callback(_finish)
    return task


def _finish(task: asyncio.Task) -> None:
    _running.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        log.error("后台任务异常终止: %s", exc, exc_info=exc)


def running_count() -> int:
    """当前仍在运行的后台任务数量（供测试与健康检查用）。"""
    return len(_running)


async def cancel_all() -> None:
    """取消所有仍在运行的后台任务（服务关闭时用）。"""
    tasks = list(_running)
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _running.clear()
