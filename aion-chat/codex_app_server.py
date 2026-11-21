"""Request-scoped Codex App Server client over newline-delimited stdio JSON-RPC."""

from __future__ import annotations

from generation_control import terminate_process_tree
from system_logs import build_tool_execution, current_log_id, record_tool_execution, update_runtime_info

import asyncio
from collections import deque
import contextlib
import json
import subprocess
import time
from dataclasses import dataclass
from typing import AsyncIterator, Awaitable, Callable


_TEXT_BATCH_CHARS = 24
_TEXT_BATCH_SECONDS = 0.05
_DEFAULT_THREAD_IDLE_TTL_SECONDS = 900.0
_MISMATCH_DRAIN_WAIT_SECONDS = 2.0


class CodexAppServerError(RuntimeError):
    """A bounded, user-safe App Server transport or turn failure."""


@dataclass(frozen=True)
class CodexAppServerEvent:
    kind: str
    text: str = ""
    usage: dict | None = None
    image: dict | None = None


def build_codex_app_server_command(
    node: str,
    script: str,
    overrides: list[str] | tuple[str, ...] = (),
) -> list[str]:
    command = [node, script]
    for override in overrides:
        command.extend(["-c", override])
    command.extend(["app-server", "--stdio"])
    return command


async def _write_json(stdin, message: dict) -> None:
    stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
    await stdin.drain()


async def _read_json_line(stdout) -> dict:
    while True:
        raw = await stdout.readline()
        if not raw:
            raise EOFError("Codex App Server closed its output stream")
        try:
            message = json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            continue
        if isinstance(message, dict):
            return message


async def _request(
    process,
    request_id: int,
    method: str,
    params: dict,
    pending: list[dict],
) -> dict:
    await _write_json(
        process.stdin,
        {"method": method, "id": request_id, "params": params},
    )
    while True:
        message = await _read_json_line(process.stdout)
        if message.get("id") != request_id:
            pending.append(message)
            continue
        error = message.get("error")
        if error:
            detail = error.get("message") if isinstance(error, dict) else str(error)
            raise CodexAppServerError(f"{method} failed: {detail}")
        result = message.get("result")
        return result if isinstance(result, dict) else {}


async def _capture_stderr(stderr, limit: int = 64 * 1024) -> str:
    collected = bytearray()
    while len(collected) < limit:
        chunk = await stderr.read(min(8192, limit - len(collected)))
        if not chunk:
            break
        collected.extend(chunk)
    return collected.decode("utf-8", errors="replace").strip()


async def _close_process(process, *, interrupt_turn: tuple[str, str] | None) -> None:
    if interrupt_turn and process.returncode is None:
        thread_id, turn_id = interrupt_turn
        with contextlib.suppress(Exception):
            await _write_json(
                process.stdin,
                {
                    "method": "turn/interrupt",
                    "id": 99_999,
                    "params": {"threadId": thread_id, "turnId": turn_id},
                },
            )

    if getattr(process, "stdin", None) is not None:
        with contextlib.suppress(Exception):
            process.stdin.close()
            wait_closed = getattr(process.stdin, "wait_closed", None)
            if wait_closed is not None:
                await wait_closed()

    if process.returncode is None:
        try:
            await asyncio.wait_for(process.wait(), timeout=1.5)
        except TimeoutError:
            await terminate_process_tree(process)
            try:
                await asyncio.wait_for(process.wait(), timeout=1.5)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                with contextlib.suppress(Exception):
                    await process.wait()
    else:
        with contextlib.suppress(Exception):
            await process.wait()


def _final_agent_text(message: dict) -> str:
    if message.get("method") != "item/completed":
        return ""
    item = (message.get("params") or {}).get("item") or {}
    if item.get("type") != "agentMessage":
        return ""
    return str(item.get("text") or "")


async def _drain_stderr(stderr, tail: deque[str] | None = None, limit_lines: int = 40) -> None:
    while True:
        chunk = await stderr.readline()
        if not chunk:
            break
        if tail is not None:
            text = chunk.decode("utf-8", errors="replace").rstrip()
            if text:
                tail.append(text)
                while len(tail) > limit_lines:
                    tail.popleft()


async def _stream_turn_events(
    process,
    *,
    pending: list[dict],
    image_results: bool = False,
    turn_out: dict | None = None,
) -> AsyncIterator[CodexAppServerEvent]:
    assembled_text = ""
    text_buffer = ""
    last_text_flush = time.monotonic()
    final_text = ""
    reasoning_started = False

    while True:
        message = pending.pop(0) if pending else await _read_json_line(process.stdout)
        method = str(message.get("method") or "")
        params = message.get("params") or {}

        if image_results and method in ("item/started", "item/completed"):
            item = params.get("item") or {}
            if item.get("type") == "imageGeneration":
                kind = "image_started" if method == "item/started" else "image"
                yield CodexAppServerEvent(kind, image=item)
                continue

        if method == "item/agentMessage/delta":
            delta = str(params.get("delta") or "")
            if delta:
                assembled_text += delta
                text_buffer += delta
                now = time.monotonic()
                if (
                    len(text_buffer) >= _TEXT_BATCH_CHARS
                    or now - last_text_flush >= _TEXT_BATCH_SECONDS
                ):
                    yield CodexAppServerEvent("text_delta", text=text_buffer)
                    text_buffer = ""
                    last_text_flush = now
                else:
                    # Keep the idle watchdog alive while tiny fragments are
                    # coalesced into fewer downstream UI/TTS updates.
                    yield CodexAppServerEvent("activity")
            continue

        if method == "item/reasoning/summaryPartAdded":
            if reasoning_started:
                yield CodexAppServerEvent("reasoning_delta", text="\n\n")
            yield CodexAppServerEvent("activity")
            continue

        if method == "item/reasoning/summaryTextDelta":
            delta = str(params.get("delta") or "")
            if delta:
                reasoning_started = True
                yield CodexAppServerEvent("reasoning_delta", text=delta)
            continue

        if method == "thread/tokenUsage/updated":
            token_usage = params.get("tokenUsage") or {}
            usage = token_usage.get("last") or token_usage.get("total") or token_usage
            if isinstance(usage, dict):
                yield CodexAppServerEvent("usage", usage=usage)
            yield CodexAppServerEvent("activity")
            continue

        completed_text = _final_agent_text(message)
        if completed_text:
            final_text = completed_text

        if method == "item/completed" and current_log_id():
            item = params.get("item") or {}
            item_type = str(item.get("type") or "")
            if item_type and item_type not in ("agentMessage", "reasoning", "userMessage", "imageGeneration"):
                item_status = "error" if (item.get("status") in ("failed", "error") or item.get("error")) else "success"
                err_obj = item.get("error")
                err_text = err_obj.get("message") if isinstance(err_obj, dict) else (str(err_obj) if err_obj else None)
                tool_name = item.get("tool") or item.get("command") or item_type
                record_tool_execution(build_tool_execution(
                    call_id=item.get("id") or None,
                    mechanism="cli_native",
                    tool_name=str(tool_name),
                    raw_command=item,
                    parsed_action=item_type,
                    arguments=item.get("arguments") or item.get("input") or item.get("command"),
                    result=item.get("output") or item.get("aggregatedOutput") or item.get("result") or item.get("status"),
                    status=item_status,
                    error=err_text,
                ))

        if method == "error":
            if params.get("willRetry") is True:
                yield CodexAppServerEvent("activity")
                continue
            error = params.get("error") or params
            detail = error.get("message") if isinstance(error, dict) else str(error)
            raise CodexAppServerError(detail or "Codex App Server error")

        if method == "turn/completed":
            turn = params.get("turn") or {}
            status = str(turn.get("status") or "")
            if status != "completed":
                error = turn.get("error") or {}
                detail = error.get("message") if isinstance(error, dict) else str(error)
                raise CodexAppServerError(detail or f"Codex turn {status or 'failed'}")
            resolved_final = final_text or assembled_text
            if final_text.startswith(assembled_text):
                suffix = final_text[len(assembled_text):]
                if suffix:
                    assembled_text += suffix
                    text_buffer += suffix
            if text_buffer:
                yield CodexAppServerEvent("text_delta", text=text_buffer)
                text_buffer = ""
            if turn_out is not None:
                turn_out["completed"] = True
                turn_out["final_text"] = resolved_final
            yield CodexAppServerEvent("completed")
            break

        if method:
            yield CodexAppServerEvent("activity")


async def _initialize_process(process, pending: list[dict], next_id: int = 1) -> tuple[dict, int]:
    init_result = await _request(
        process,
        next_id,
        "initialize",
        {
            "clientInfo": {
                "name": "aionshome_chat",
                "title": "AionsHome Chat",
                "version": "1.0.0",
            }
        },
        pending,
    )
    await _write_json(process.stdin, {"method": "initialized", "params": {}})
    return init_result, next_id + 1


async def _start_ephemeral_thread(
    process,
    pending: list[dict],
    request_id: int,
    *,
    model: str,
    cwd: str,
) -> dict:
    return await _request(
        process,
        request_id,
        "thread/start",
        {
            "model": model,
            "cwd": cwd,
            "approvalPolicy": "never",
            "sandbox": "read-only",
            "ephemeral": True,
        },
        pending,
    )


def _record_thread_runtime(init_result: dict | None, thread_result: dict | None, thread_id: str, **extra) -> None:
    if not current_log_id():
        return
    env_info = {
        "user_agent": init_result.get("userAgent") if isinstance(init_result, dict) else None,
        "thread_id": thread_id,
        "model_provider": thread_result.get("modelProvider") if isinstance(thread_result, dict) else None,
    }
    env_info.update({k: v for k, v in extra.items() if v is not None})
    update_runtime_info({
        "response_model": thread_result.get("model") if isinstance(thread_result, dict) else None,
        "environment": {k: v for k, v in env_info.items() if v not in (None, "")},
    })


class _CodexSessionWorker:
    """Persistent App Server subprocess + single active ephemeral thread."""

    def __init__(self, command: tuple[str, ...], cwd: str, env: dict):
        self.command = command
        self.cwd = cwd
        self.env = dict(env)
        self.process = None
        self.stderr_task: asyncio.Task | None = None
        self.stderr_tail: deque[str] = deque()
        self.init_result: dict = {}
        self.thread_result: dict = {}
        self.thread_id: str = ""
        self.thread_meta: dict | None = None
        self.last_used_at: float = time.monotonic()
        self.next_request_id: int = 1
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None
        self._active_turns: int = 0
        self._idle_event: asyncio.Event | None = None
        self._idle_event_loop: asyncio.AbstractEventLoop | None = None

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock = asyncio.Lock()
            self._lock_loop = loop
        return self._lock

    def _get_idle_event(self) -> asyncio.Event:
        loop = asyncio.get_running_loop()
        if self._idle_event is None or self._idle_event_loop is not loop:
            self._idle_event = asyncio.Event()
            if not self.is_busy():
                self._idle_event.set()
            self._idle_event_loop = loop
        return self._idle_event

    def _begin_turn(self) -> None:
        self._active_turns += 1
        if self._idle_event is not None:
            self._idle_event.clear()

    def _end_turn(self) -> None:
        self._active_turns = max(0, self._active_turns - 1)
        if self._idle_event is not None and not self.is_busy():
            self._idle_event.set()

    async def wait_idle(self, timeout: float | None = None) -> bool:
        if not self.is_busy():
            return True
        try:
            await asyncio.wait_for(self._get_idle_event().wait(), timeout=timeout)
        except TimeoutError:
            return not self.is_busy()
        return not self.is_busy()

    def is_busy(self) -> bool:
        return self._active_turns > 0 or (self._lock is not None and self._lock.locked())

    def matches_runtime(self, command: tuple[str, ...], cwd: str) -> bool:
        return self.command == command and self.cwd == cwd

    def is_alive(self) -> bool:
        return self.process is not None and getattr(self.process, "returncode", 0) is None

    async def close(self, *, interrupt_turn: tuple[str, str] | None = None) -> None:
        process = self.process
        stderr_task = self.stderr_task
        self.process = None
        self.stderr_task = None
        self.thread_id = ""
        self.thread_meta = None
        self.init_result = {}
        self.thread_result = {}
        self.next_request_id = 1
        if process is not None:
            await _close_process(process, interrupt_turn=interrupt_turn)
        if stderr_task is not None and not stderr_task.done():
            stderr_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await stderr_task

    async def stream_turn(
        self,
        *,
        env: dict,
        model: str,
        prompt: str,
        image_paths: list[str] | tuple[str, ...],
        reasoning_summary: str,
        image_results: bool = False,
        spawn: Callable[..., Awaitable[object]] | None = None,
        resolve_turn: Callable[[dict | None], tuple[str, list[str], bool, dict]] | None = None,
        on_turn_resolved: Callable[[str, list[str], bool, dict], Awaitable[None] | None] | None = None,
        idle_ttl_seconds: float = _DEFAULT_THREAD_IDLE_TTL_SECONDS,
    ) -> AsyncIterator[CodexAppServerEvent]:
        async with self._get_lock():
            now = time.monotonic()
            if not self.is_alive():
                await self.close()
                self.stderr_tail.clear()
                spawn_process = spawn or asyncio.create_subprocess_exec
                self.process = await spawn_process(
                    *self.command,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=self.cwd,
                    env=env,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    limit=(64 if image_results else 8) * 1024 * 1024,
                )
                self.stderr_task = asyncio.create_task(_drain_stderr(self.process.stderr, self.stderr_tail))
                pending_init: list[dict] = []
                try:
                    self.init_result, self.next_request_id = await _initialize_process(
                        self.process, pending_init, 1
                    )
                except Exception:
                    await self.close()
                    raise

            was_expired = bool(self.thread_meta and (now - self.last_used_at > idle_ttl_seconds))
            if was_expired:
                self.thread_id = ""
                self.thread_meta = None
            self.last_used_at = now

            active_state = (
                {"thread_id": self.thread_id, **self.thread_meta}
                if (self.thread_id and self.thread_meta)
                else None
            )
            if resolve_turn is not None:
                turn_prompt, turn_images, reuse_thread, next_meta = resolve_turn(active_state)
            else:
                turn_prompt, turn_images, reuse_thread, next_meta = (
                    prompt, list(image_paths), False, {}
                )

            reused = bool(reuse_thread and self.thread_id)
            if (
                was_expired
                and not reused
                and isinstance(next_meta, dict)
                and next_meta.get("cache_miss_reason") in (None, "", "no_active_session")
            ):
                next_meta = {**next_meta, "cache_miss_reason": "ttl_expired"}
            if on_turn_resolved is not None:
                res = on_turn_resolved(turn_prompt, list(turn_images), reused, next_meta)
                if asyncio.iscoroutine(res):
                    await res

            pending: list[dict] = []
            turn_id = ""
            turn_out = {"completed": False, "final_text": ""}
            try:
                if not reused:
                    req_id = self.next_request_id
                    self.next_request_id += 1
                    self.thread_result = await _start_ephemeral_thread(
                        self.process, pending, req_id, model=model, cwd=self.cwd
                    )
                    self.thread_id = str((self.thread_result.get("thread") or {}).get("id") or "")
                    if not self.thread_id:
                        raise CodexAppServerError("thread/start returned no thread id")
                    self.thread_meta = None

                _record_thread_runtime(
                    self.init_result,
                    self.thread_result,
                    self.thread_id,
                    thread_reused=reused,
                )

                inputs = [{"type": "text", "text": turn_prompt}]
                inputs.extend(
                    {"type": "localImage", "path": str(path)}
                    for path in turn_images
                )
                req_id = self.next_request_id
                self.next_request_id += 1
                turn_result = await _request(
                    self.process,
                    req_id,
                    "turn/start",
                    {
                        "threadId": self.thread_id,
                        "input": inputs,
                        "summary": reasoning_summary,
                    },
                    pending,
                )
                turn_id = str((turn_result.get("turn") or {}).get("id") or "")
                if not turn_id:
                    raise CodexAppServerError("turn/start returned no turn id")

                async for event in _stream_turn_events(
                    self.process,
                    pending=pending,
                    image_results=image_results,
                    turn_out=turn_out,
                ):
                    yield event
            except EOFError as error:
                detail = "\n".join(self.stderr_tail).strip()
                raise CodexAppServerError(detail or str(error)) from error
            finally:
                if turn_out["completed"]:
                    self.last_used_at = time.monotonic()
                    saved_meta = dict(next_meta or {})
                    saved_meta["last_reply_text"] = turn_out["final_text"]
                    saved_meta["turn_count"] = int(saved_meta.get("turn_count") or 1)
                    self.thread_meta = saved_meta
                else:
                    interrupt = (self.thread_id, turn_id) if (self.thread_id and turn_id) else None
                    await self.close(interrupt_turn=interrupt)


class _CodexSessionPool:
    """Tracks persistent App Server workers by logical session key."""

    def __init__(self, max_workers: int = 6, mismatch_drain_timeout: float = _MISMATCH_DRAIN_WAIT_SECONDS):
        self._max_workers = max(1, int(max_workers))
        self._mismatch_drain_timeout = max(0.0, float(mismatch_drain_timeout))
        self._workers: dict[str, _CodexSessionWorker] = {}
        self._draining_workers: set[_CodexSessionWorker] = set()

    async def stream_turn(
        self,
        session_key: str,
        command: list[str],
        *,
        env: dict,
        cwd: str,
        model: str,
        prompt: str,
        image_paths: list[str] | tuple[str, ...],
        reasoning_summary: str,
        image_results: bool = False,
        spawn: Callable[..., Awaitable[object]] | None = None,
        resolve_turn: Callable[[dict | None], tuple[str, list[str], bool, dict]] | None = None,
        on_turn_resolved: Callable[[str, list[str], bool, dict], Awaitable[None] | None] | None = None,
        idle_ttl_seconds: float = _DEFAULT_THREAD_IDLE_TTL_SECONDS,
    ) -> AsyncIterator[CodexAppServerEvent]:
        cmd_tuple = tuple(command)
        worker = self._workers.get(session_key)
        if worker is not None and not worker.matches_runtime(cmd_tuple, cwd):
            # 先弹出旧 runtime worker 并登记为 draining：短等结束后立刻 close；超时则交给回合收尾关闭，防止泄漏和无限占锁
            popped = self._workers.pop(session_key, None)
            target = popped if popped is not None else worker
            self._draining_workers.add(target)
            if await target.wait_idle(timeout=self._mismatch_drain_timeout):
                self._draining_workers.discard(target)
                await target.close()
            worker = None
        if worker is None:
            while len(self._workers) >= self._max_workers:
                idle_keys = [k for k, w in self._workers.items() if not w.is_busy()]
                if not idle_keys:
                    # 池中所有 worker 都在运行中：宁可短暂超限也不杀掉进行中的回合
                    break
                oldest_key = min(
                    idle_keys,
                    key=lambda k: self._workers[k].last_used_at,
                )
                old_worker = self._workers.pop(oldest_key)
                await old_worker.close()
            worker = _CodexSessionWorker(cmd_tuple, cwd, env)
            self._workers[session_key] = worker

        worker._begin_turn()
        try:
            async for event in worker.stream_turn(
                env=env,
                model=model,
                prompt=prompt,
                image_paths=image_paths,
                reasoning_summary=reasoning_summary,
                image_results=image_results,
                spawn=spawn,
                resolve_turn=resolve_turn,
                on_turn_resolved=on_turn_resolved,
                idle_ttl_seconds=idle_ttl_seconds,
            ):
                yield event
        finally:
            worker._end_turn()
            if worker in self._draining_workers and not worker.is_busy():
                self._draining_workers.discard(worker)
                with contextlib.suppress(Exception):
                    await worker.close()

    async def close_all(self) -> None:
        workers = list(self._workers.values()) + list(self._draining_workers)
        self._workers.clear()
        self._draining_workers.clear()
        for worker in workers:
            with contextlib.suppress(Exception):
                await worker.close()


_SESSION_POOL = _CodexSessionPool()


async def close_codex_sessions() -> None:
    """Close all persistent Codex App Server workers on shutdown or in tests."""
    await _SESSION_POOL.close_all()


async def stream_codex_app_server(
    command: list[str],
    *,
    env: dict,
    cwd: str,
    model: str,
    prompt: str,
    image_paths: list[str] | tuple[str, ...],
    reasoning_summary: str,
    image_results: bool = False,
    spawn: Callable[..., Awaitable[object]] | None = None,
    session_key: str | None = None,
    resolve_turn: Callable[[dict | None], tuple[str, list[str], bool, dict]] | None = None,
    on_turn_resolved: Callable[[str, list[str], bool, dict], Awaitable[None] | None] | None = None,
    idle_ttl_seconds: float = _DEFAULT_THREAD_IDLE_TTL_SECONDS,
) -> AsyncIterator[CodexAppServerEvent]:
    """Start one App Server turn (ephemeral one-shot or pooled persistent thread) and stream events."""

    if session_key:
        async for event in _SESSION_POOL.stream_turn(
            session_key,
            command,
            env=env,
            cwd=cwd,
            model=model,
            prompt=prompt,
            image_paths=image_paths,
            reasoning_summary=reasoning_summary,
            image_results=image_results,
            spawn=spawn,
            resolve_turn=resolve_turn,
            on_turn_resolved=on_turn_resolved,
            idle_ttl_seconds=idle_ttl_seconds,
        ):
            yield event
        return

    spawn_process = spawn or asyncio.create_subprocess_exec
    process = await spawn_process(
        *command,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
        env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        limit=(64 if image_results else 8) * 1024 * 1024,
    )
    stderr_task = asyncio.create_task(_capture_stderr(process.stderr))
    pending: list[dict] = []
    thread_id = ""
    turn_id = ""
    turn_out = {"completed": False, "final_text": ""}

    try:
        init_result, next_id = await _initialize_process(process, pending, 1)
        thread_result = await _start_ephemeral_thread(
            process, pending, next_id, model=model, cwd=cwd
        )
        next_id += 1
        thread_id = str((thread_result.get("thread") or {}).get("id") or "")
        if not thread_id:
            raise CodexAppServerError("thread/start returned no thread id")
        _record_thread_runtime(init_result, thread_result, thread_id)

        inputs = [{"type": "text", "text": prompt}]
        inputs.extend(
            {"type": "localImage", "path": str(path)}
            for path in image_paths
        )
        turn_result = await _request(
            process,
            next_id,
            "turn/start",
            {
                "threadId": thread_id,
                "input": inputs,
                "summary": reasoning_summary,
            },
            pending,
        )
        turn_id = str((turn_result.get("turn") or {}).get("id") or "")
        if not turn_id:
            raise CodexAppServerError("turn/start returned no turn id")

        async for event in _stream_turn_events(
            process,
            pending=pending,
            image_results=image_results,
            turn_out=turn_out,
        ):
            yield event

    except EOFError as error:
        detail = ""
        if stderr_task.done():
            with contextlib.suppress(Exception):
                detail = stderr_task.result()
        raise CodexAppServerError(detail or str(error)) from error
    finally:
        await _close_process(
            process,
            interrupt_turn=(thread_id, turn_id) if turn_id and not turn_out["completed"] else None,
        )
        if not stderr_task.done():
            stderr_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await stderr_task
