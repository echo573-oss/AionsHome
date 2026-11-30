"""私聊和聊天室共用的在线记忆召回时限。"""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from threading import Event
from time import monotonic
from typing import TypeVar

import aiosqlite

# 4.5 秒是对话侧的等待上限；预留一点余量让 SQLite 取消与关闭连接。
RECALL_BUDGET_SECONDS = 4.25
LOCAL_RECALL_RESERVE_SECONDS = 1.0

T = TypeVar("T")


class _RecallDeadlineExceeded(Exception):
    pass


class RecallBudget:
    def __init__(self) -> None:
        self._loop = asyncio.get_running_loop()
        self.deadline = self._loop.time() + RECALL_BUDGET_SECONDS

    def check(self) -> None:
        # asyncio 的计时器只有在线程让出事件循环时才会触发；同步排序须主动检查。
        if self._loop.time() >= self.deadline:
            raise _RecallDeadlineExceeded

    def sqlite_timeout_ms(self, preferred_ms: int) -> int:
        self.check()
        return max(1, min(preferred_ms, int((self.deadline - self._loop.time()) * 1000)))

    @asynccontextmanager
    async def guard_sqlite(self, db):
        """让已提交到 SQLite 工作线程的长查询也遵守时限。"""
        self.check()
        if not isinstance(db, aiosqlite.Connection):
            yield
            return
        stop = Event()
        cutoff = monotonic() + (self.deadline - self._loop.time())
        try:
            await db.set_progress_handler(lambda: stop.is_set() or monotonic() >= cutoff, 1000)
            yield
        except aiosqlite.OperationalError:
            # 原生查询可能比事件循环的超时回调更早报告中断。
            self.check()
            raise
        finally:
            stop.set()
            await db.set_progress_handler(None, 0)

    async def embedding(
        self,
        fetch: Callable[..., Awaitable[list[float] | None]],
        text: str,
    ) -> list[float] | None:
        until = self.deadline - LOCAL_RECALL_RESERVE_SECONDS
        remaining = until - self._loop.time()
        if remaining <= 0:
            return None
        timer = asyncio.timeout_at(until)
        try:
            async with timer:
                return await fetch(text, timeout=remaining)
        except TimeoutError:
            if not timer.expired():
                raise
            return None


async def run_recall(
    work: Callable[[RecallBudget], Awaitable[T]], *, empty_result: T,
) -> T:
    budget = RecallBudget()
    timer = asyncio.timeout_at(budget.deadline)
    try:
        async with timer:
            result = await work(budget)
            budget.check()
        return result
    except _RecallDeadlineExceeded:
        return empty_result
    except TimeoutError:
        if not timer.expired():
            raise
        return empty_result
