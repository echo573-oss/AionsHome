"""检测系统休眠/睡眠唤醒并提供统一的唤醒冷静期。"""

import asyncio
import logging
import time

logger = logging.getLogger(__name__)

# 墙钟实际流逝比预期 sleep 多出超过该阈值时，判定发生了系统休眠/挂起。
RESUME_GAP_SECONDS = 180.0
MONITOR_INTERVAL_SECONDS = 60.0

_last_resume_at: float | None = None


def mark_resumed(now_wall: float | None = None) -> float:
    """记录一次系统休眠唤醒时间（单调不倒退）。"""
    global _last_resume_at
    now = time.time() if now_wall is None else float(now_wall)
    if _last_resume_at is None or now > _last_resume_at:
        _last_resume_at = now
    return _last_resume_at


def note_sleep_elapsed(
    started_wall: float,
    expected_seconds: float,
    *,
    now_wall: float | None = None,
    gap_threshold: float = RESUME_GAP_SECONDS,
) -> bool:
    """在 asyncio.sleep 返回后检查是否经历了系统休眠。"""
    now = time.time() if now_wall is None else float(now_wall)
    elapsed = now - float(started_wall)
    if elapsed - max(0.0, float(expected_seconds)) >= float(gap_threshold):
        mark_resumed(now)
        logger.info(
            "检测到系统休眠唤醒（挂起约 %.0f 秒），进入唤醒冷静期",
            max(0.0, elapsed - max(0.0, float(expected_seconds))),
        )
        return True
    return False


def last_resume_at() -> float | None:
    return _last_resume_at


def cooldown_remaining(cooldown_seconds: float, *, now_wall: float | None = None) -> float:
    """返回距离最近一次休眠唤醒的冷静期还剩多少秒；未处于冷静期返回 0。"""
    if _last_resume_at is None or cooldown_seconds <= 0:
        return 0.0
    now = time.time() if now_wall is None else float(now_wall)
    return max(0.0, (_last_resume_at + float(cooldown_seconds)) - now)


def resumed_since(started_wall: float) -> bool:
    """判断在 started_wall 之后是否发生过系统休眠唤醒。"""
    return _last_resume_at is not None and _last_resume_at > float(started_wall)


def reset_for_tests() -> None:
    global _last_resume_at
    _last_resume_at = None


async def monitor_sleep_resume_loop(interval_seconds: float = MONITOR_INTERVAL_SECONDS) -> None:
    """轻量后台心跳：捕获短周期内的系统休眠唤醒。"""
    interval = max(1.0, float(interval_seconds))
    while True:
        started = time.time()
        await asyncio.sleep(interval)
        note_sleep_elapsed(started, interval)
