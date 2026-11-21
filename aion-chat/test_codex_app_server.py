import asyncio
import json
import subprocess
import unittest

from codex_app_server import (
    CodexAppServerError,
    _CodexSessionPool,
    build_codex_app_server_command,
    close_codex_sessions,
    stream_codex_app_server,
)


class _FakeStdin:
    def __init__(self, process):
        self.process = process
        self.messages = []
        self.closed = False

    def write(self, raw):
        self.messages.append(json.loads(raw.decode("utf-8")))

    async def drain(self):
        return None

    def close(self):
        self.closed = True
        self.process.returncode = 0

    async def wait_closed(self):
        return None


class _FakeReader:
    def __init__(self, messages):
        self.lines = [
            json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n"
            for message in messages
        ]

    async def readline(self):
        if self.lines:
            return self.lines.pop(0)
        return b""

    async def read(self, _size=-1):
        return b""


class _FakeProcess:
    def __init__(self, messages):
        self.returncode = None
        self.stdout = _FakeReader(messages)
        self.stderr = _FakeReader([])
        self.stdin = _FakeStdin(self)
        self.terminated = False
        self.killed = False

    async def wait(self):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9


def _happy_messages(final_text="你好，宝宝。"):
    return [
        {"id": 1, "result": {"userAgent": "test"}},
        {"id": 2, "result": {"thread": {"id": "thr_1"}}},
        {"id": 3, "result": {"turn": {"id": "turn_1"}}},
        {
            "method": "item/reasoning/summaryTextDelta",
            "params": {"itemId": "reason_1", "summaryIndex": 0, "delta": "先理解问题"},
        },
        {
            "method": "item/reasoning/summaryPartAdded",
            "params": {"itemId": "reason_1", "summaryIndex": 1},
        },
        {
            "method": "item/reasoning/summaryTextDelta",
            "params": {"itemId": "reason_1", "summaryIndex": 1, "delta": "再组织回答"},
        },
        {
            "method": "item/agentMessage/delta",
            "params": {"itemId": "msg_1", "delta": "你好，"},
        },
        {"method": "warning", "params": {"message": "non-fatal"}},
        {
            "method": "item/agentMessage/delta",
            "params": {"itemId": "msg_1", "delta": "宝宝。"},
        },
        {
            "method": "thread/tokenUsage/updated",
            "params": {
                "tokenUsage": {
                    "total": {
                        "inputTokens": 12,
                        "cachedInputTokens": 3,
                        "outputTokens": 8,
                        "reasoningOutputTokens": 4,
                        "totalTokens": 20,
                    }
                }
            },
        },
        {
            "method": "item/completed",
            "params": {"item": {"type": "agentMessage", "id": "msg_1", "text": final_text}},
        },
        {
            "method": "turn/completed",
            "params": {"turn": {"id": "turn_1", "status": "completed", "items": []}},
        },
    ]


class CodexAppServerCommandTests(unittest.TestCase):
    def test_command_is_stdio_app_server_with_overrides(self):
        command = build_codex_app_server_command(
            "node", "codex.js", ['model_verbosity="high"']
        )

        self.assertEqual(command[:2], ["node", "codex.js"])
        self.assertEqual(command[-2:], ["app-server", "--stdio"])
        self.assertIn('-c', command)
        self.assertIn('model_verbosity="high"', command)
        self.assertNotIn("exec", command)


class CodexAppServerStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_streams_text_reasoning_usage_and_sends_safe_params(self):
        process = _FakeProcess(_happy_messages())

        async def spawn(*_args, **kwargs):
            self.assertEqual(kwargs.get("creationflags", 0), getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return process

        events = [
            event
            async for event in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={"CODEX_HOME": "isolated"},
                cwd="workspace",
                model="gpt-5.6-sol",
                prompt="完整提示词",
                image_paths=[r"C:\images\one.png"],
                reasoning_summary="auto",
                spawn=spawn,
            )
        ]

        text_events = [event.text for event in events if event.kind == "text_delta"]
        self.assertEqual("".join(text_events), "你好，宝宝。")
        self.assertLess(len(text_events), 2)
        self.assertEqual(
            "".join(event.text for event in events if event.kind == "reasoning_delta"),
            "先理解问题\n\n再组织回答",
        )
        usage = [event.usage for event in events if event.kind == "usage"][-1]
        self.assertEqual(usage["inputTokens"], 12)
        self.assertTrue(any(event.kind == "activity" for event in events))

        sent = process.stdin.messages
        self.assertEqual([message.get("method") for message in sent[:4]], [
            "initialize", "initialized", "thread/start", "turn/start",
        ])
        thread_params = sent[2]["params"]
        self.assertEqual(thread_params["model"], "gpt-5.6-sol")
        self.assertEqual(thread_params["cwd"], "workspace")
        self.assertEqual(thread_params["approvalPolicy"], "never")
        self.assertEqual(thread_params["sandbox"], "read-only")
        self.assertTrue(thread_params["ephemeral"])
        turn_params = sent[3]["params"]
        self.assertEqual(turn_params["summary"], "auto")
        self.assertEqual(turn_params["input"][0], {"type": "text", "text": "完整提示词"})
        self.assertEqual(
            turn_params["input"][1],
            {"type": "localImage", "path": r"C:\images\one.png"},
        )
        self.assertTrue(process.stdin.closed)

    async def test_completed_snapshot_only_yields_missing_suffix(self):
        process = _FakeProcess(_happy_messages("你好，宝宝。尾巴"))

        async def spawn(*_args, **_kwargs):
            return process

        events = [
            event
            async for event in stream_codex_app_server(
                ["codex", "app-server"],
                env={},
                cwd="workspace",
                model="model",
                prompt="prompt",
                image_paths=[],
                reasoning_summary="auto",
                spawn=spawn,
            )
        ]

        text_events = [event.text for event in events if event.kind == "text_delta"]
        self.assertEqual("".join(text_events), "你好，宝宝。尾巴")
        self.assertLess(len(text_events), 3)

    async def test_failed_turn_raises_protocol_error_and_closes_process(self):
        messages = _happy_messages()[:3] + [
            {
                "method": "turn/completed",
                "params": {
                    "turn": {
                        "id": "turn_1",
                        "status": "failed",
                        "error": {"message": "quota exhausted"},
                    }
                },
            }
        ]
        process = _FakeProcess(messages)

        async def spawn(*_args, **_kwargs):
            return process

        with self.assertRaisesRegex(CodexAppServerError, "quota exhausted"):
            async for _ in stream_codex_app_server(
                ["codex", "app-server"],
                env={}, cwd="workspace", model="model", prompt="prompt",
                image_paths=[], reasoning_summary="auto", spawn=spawn,
            ):
                pass

        methods = [message.get("method") for message in process.stdin.messages]
        self.assertIn("turn/interrupt", methods)
        self.assertTrue(process.stdin.closed)


class _MultiTurnProcess:
    def __init__(self, *, fail_on_turn: int | None = None):
        self.returncode = None
        self.messages = []
        self.responses = asyncio.Queue()
        self.terminated = False
        self.killed = False
        self.stdin = _MultiTurnStdin(self)
        self.stdout = _QueueReader(self.responses)
        self.stderr = _FakeReader([])
        self.thread_seq = 0
        self.turn_seq = 0
        self.fail_on_turn = fail_on_turn

    async def wait(self):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15
        self.responses.put_nowait(b"")

    def kill(self):
        self.killed = True
        self.returncode = -9
        self.responses.put_nowait(b"")


class _MultiTurnStdin:
    def __init__(self, process: _MultiTurnProcess):
        self.process = process
        self.closed = False

    def write(self, raw):
        msg = json.loads(raw.decode("utf-8"))
        self.process.messages.append(msg)
        method = msg.get("method")
        req_id = msg.get("id")
        if method == "initialize":
            self._emit({"id": req_id, "result": {"userAgent": "multi-test"}})
        elif method == "thread/start":
            self.process.thread_seq += 1
            self._emit({"id": req_id, "result": {"thread": {"id": f"thr_{self.process.thread_seq}"}}})
        elif method == "turn/start":
            self.process.turn_seq += 1
            tnum = self.process.turn_seq
            tid = msg["params"]["threadId"]
            self._emit({"id": req_id, "result": {"turn": {"id": f"turn_{tnum}"}}})
            if self.process.fail_on_turn == tnum:
                self._emit({
                    "method": "turn/completed",
                    "params": {"turn": {"id": f"turn_{tnum}", "status": "failed", "error": {"message": "boom"}}},
                })
                return
            reply = f"回复{tnum}:{tid}"
            self._emit({"method": "item/agentMessage/delta", "params": {"delta": reply}})
            self._emit({
                "method": "thread/tokenUsage/updated",
                "params": {
                    "tokenUsage": {
                        "total": {"inputTokens": tnum * 100, "cachedInputTokens": (tnum - 1) * 90, "outputTokens": tnum * 10},
                        "last": {"inputTokens": 100, "cachedInputTokens": 90 if tnum > 1 else 0, "outputTokens": 10},
                    }
                },
            })
            self._emit({"method": "turn/completed", "params": {"turn": {"id": f"turn_{tnum}", "status": "completed"}}})

    def _emit(self, payload: dict):
        self.process.responses.put_nowait(
            json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n"
        )

    async def drain(self):
        return None

    def close(self):
        self.closed = True
        self.process.returncode = 0
        self.process.responses.put_nowait(b"")

    async def wait_closed(self):
        return None


class _QueueReader:
    def __init__(self, queue: asyncio.Queue):
        self.queue = queue

    async def readline(self):
        return await self.queue.get()

    async def read(self, _size=-1):
        return b""


class CodexAppServerPersistentSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        await close_codex_sessions()

    async def test_persistent_session_reuses_process_and_thread_and_prefers_last_usage(self):
        spawned: list[_MultiTurnProcess] = []

        async def spawn(*_args, **_kwargs):
            proc = _MultiTurnProcess()
            spawned.append(proc)
            return proc

        def make_resolver(prompt_text: str, reuse_if_active: bool):
            def resolve(active):
                if active and reuse_if_active:
                    return prompt_text, [], True, {"turn_count": int(active["turn_count"]) + 1}
                return prompt_text, [], False, {"turn_count": 1}
            return resolve

        turn1 = [
            ev async for ev in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={}, cwd="ws", model="gpt-5.6-sol",
                prompt="first", image_paths=[], reasoning_summary="auto",
                spawn=spawn, session_key="chat_a", resolve_turn=make_resolver("first", False),
            )
        ]
        turn2 = [
            ev async for ev in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={}, cwd="ws", model="gpt-5.6-sol",
                prompt="second", image_paths=[], reasoning_summary="auto",
                spawn=spawn, session_key="chat_a", resolve_turn=make_resolver("delta2", True),
            )
        ]

        self.assertEqual(len(spawned), 1)
        methods = [m.get("method") for m in spawned[0].messages]
        self.assertEqual(methods.count("initialize"), 1)
        self.assertEqual(methods.count("thread/start"), 1)
        self.assertEqual(methods.count("turn/start"), 2)
        self.assertIn("回复1:thr_1", "".join(e.text for e in turn1 if e.kind == "text_delta"))
        self.assertIn("回复2:thr_1", "".join(e.text for e in turn2 if e.kind == "text_delta"))
        usage2 = [e.usage for e in turn2 if e.kind == "usage"][-1]
        self.assertEqual(usage2["inputTokens"], 100)
        self.assertEqual(usage2["cachedInputTokens"], 90)

    async def test_changed_command_replaces_worker_and_closes_old_process(self):
        spawned: list[_MultiTurnProcess] = []

        async def spawn(*_args, **_kwargs):
            proc = _MultiTurnProcess()
            spawned.append(proc)
            return proc

        _ = [
            ev async for ev in stream_codex_app_server(
                ["node", "codex.js", "-c", 'model_verbosity="low"', "app-server", "--stdio"],
                env={}, cwd="ws", model="gpt-5.6-sol",
                prompt="one", image_paths=[], reasoning_summary="auto",
                spawn=spawn, session_key="chat_cfg",
            )
        ]
        _ = [
            ev async for ev in stream_codex_app_server(
                ["node", "codex.js", "-c", 'model_verbosity="high"', "app-server", "--stdio"],
                env={}, cwd="ws", model="gpt-5.6-sol",
                prompt="two", image_paths=[], reasoning_summary="auto",
                spawn=spawn, session_key="chat_cfg",
            )
        ]

        self.assertEqual(len(spawned), 2)
        self.assertTrue(spawned[0].stdin.closed)
        self.assertIsNone(spawned[1].returncode)

    async def test_failed_turn_resets_worker_process_cleanly(self):
        spawned: list[_MultiTurnProcess] = []

        async def spawn(*_args, **_kwargs):
            proc = _MultiTurnProcess(fail_on_turn=1 if not spawned else None)
            spawned.append(proc)
            return proc

        with self.assertRaisesRegex(CodexAppServerError, "boom"):
            async for _ in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={}, cwd="ws", model="gpt-5.6-sol",
                prompt="fail", image_paths=[], reasoning_summary="auto",
                spawn=spawn, session_key="chat_err",
            ):
                pass

        self.assertTrue(spawned[0].stdin.closed)
        recovered = [
            ev async for ev in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={}, cwd="ws", model="gpt-5.6-sol",
                prompt="ok", image_paths=[], reasoning_summary="auto",
                spawn=spawn, session_key="chat_err",
            )
        ]
        self.assertEqual(len(spawned), 2)
        self.assertIn("回复1:thr_1", "".join(e.text for e in recovered if e.kind == "text_delta"))

    async def test_session_pool_never_evicts_or_closes_busy_workers(self):
        pool = _CodexSessionPool(max_workers=2)
        gate_a = asyncio.Event()
        gate_b = asyncio.Event()
        started_a = asyncio.Event()
        started_b = asyncio.Event()
        procs: dict[str, _MultiTurnProcess] = {}

        bg_tasks = set()

        async def _complete_when_released(proc, turn_id, reply_text, gate, started):
            started.set()
            await gate.wait()
            proc.stdin._emit({"method": "item/agentMessage/delta", "params": {"delta": reply_text}})
            proc.stdin._emit({
                "method": "turn/completed",
                "params": {"turn": {"id": turn_id, "status": "completed", "items": []}},
            })

        async def spawn(*_args, **_kwargs):
            # cmd[-1] is just for uniqueness via prompt passed at turn/start; bind via gate queues
            proc = _MultiTurnProcess()
            proc._gated = None
            orig_write = proc.stdin.write

            def gated_write(raw):
                msg = json.loads(raw.decode("utf-8"))
                if msg.get("method") == "turn/start":
                    text = msg["params"]["input"][0]["text"]
                    if text.startswith("hold-a"):
                        procs["a"] = proc
                        proc.messages.append(msg)
                        proc.turn_seq += 1
                        tid = f"turn_{proc.turn_seq}"
                        proc.stdin._emit({"id": msg["id"], "result": {"turn": {"id": tid}}})
                        t = asyncio.create_task(_complete_when_released(proc, tid, "完成A", gate_a, started_a))
                        bg_tasks.add(t)
                        t.add_done_callback(bg_tasks.discard)
                        return
                    if text.startswith("hold-b"):
                        procs["b"] = proc
                        proc.messages.append(msg)
                        proc.turn_seq += 1
                        tid = f"turn_{proc.turn_seq}"
                        proc.stdin._emit({"id": msg["id"], "result": {"turn": {"id": tid}}})
                        t = asyncio.create_task(_complete_when_released(proc, tid, "完成B", gate_b, started_b))
                        bg_tasks.add(t)
                        t.add_done_callback(bg_tasks.discard)
                        return
                    procs[text] = proc
                orig_write(raw)

            proc.stdin.write = gated_write
            return proc

        async def run_one(session_key, prompt):
            return "".join([
                ev.text
                async for ev in pool.stream_turn(
                    session_key,
                    ["node", "codex.js", "app-server", "--stdio"],
                    env={}, cwd="ws", model="gpt-5.6-sol",
                    prompt=prompt, image_paths=[], reasoning_summary="auto",
                    spawn=spawn,
                )
                if ev.kind == "text_delta"
            ])

        try:
            # 1) 工人 a 挂起中（较早），工人 b 快速完成（较新但已空闲），再起工人 c 只能淘汰空闲的 b
            task_a = asyncio.create_task(run_one("sess-a", "hold-a"))
            await asyncio.wait_for(started_a.wait(), timeout=5.0)
            res_b = await asyncio.wait_for(run_one("sess-b", "quick-b"), timeout=5.0)
            self.assertEqual("回复1:thr_1", res_b)
            self.assertTrue(pool._workers["sess-a"].is_busy())
            self.assertFalse(pool._workers["sess-b"].is_busy())

            res_c = await asyncio.wait_for(run_one("sess-c", "quick-c"), timeout=5.0)
            self.assertEqual("回复1:thr_1", res_c)
            self.assertIn("sess-a", pool._workers)
            self.assertNotIn("sess-b", pool._workers)
            self.assertTrue(procs["quick-b"].stdin.closed)
            self.assertFalse(procs["a"].stdin.closed)

            gate_a.set()
            self.assertEqual("完成A", await asyncio.wait_for(task_a, timeout=5.0))

            # 2) 所有 worker 都正忙时触发新会话，也不得关闭任何正在执行的 worker
            gate_a.clear()
            started_a.clear()
            task_a2 = asyncio.create_task(run_one("sess-a", "hold-a"))
            task_b2 = asyncio.create_task(run_one("sess-b2", "hold-b"))
            await asyncio.wait_for(asyncio.gather(started_a.wait(), started_b.wait()), timeout=5.0)
            res_c2 = await asyncio.wait_for(run_one("sess-c2", "quick-c2"), timeout=5.0)
            self.assertEqual("回复1:thr_1", res_c2)
            self.assertFalse(procs["a"].stdin.closed)
            self.assertFalse(procs["b"].stdin.closed)
            gate_a.set()
            gate_b.set()
            self.assertEqual("完成A", await asyncio.wait_for(task_a2, timeout=5.0))
            self.assertEqual("完成B", await asyncio.wait_for(task_b2, timeout=5.0))

            # 3) runtime 失配时即使旧 worker 仍忙且等过排水超时，旧 worker 也应在回合结束后被彻底关闭，不得泄漏
            drain_pool = _CodexSessionPool(max_workers=3, mismatch_drain_timeout=0.05)
            old_gate = asyncio.Event()
            old_started = asyncio.Event()
            seen_procs = []

            async def spawn_mismatch(*_args, **_kwargs):
                is_old = len(seen_procs) == 0
                proc = _MultiTurnProcess()
                if is_old:
                    orig_write = proc.stdin.write

                    def gated_old(raw):
                        msg = json.loads(raw.decode("utf-8"))
                        if msg.get("method") == "turn/start":
                            proc.messages.append(msg)
                            proc.turn_seq += 1
                            tid = f"turn_{proc.turn_seq}"
                            proc.stdin._emit({"id": msg["id"], "result": {"turn": {"id": tid}}})
                            t = asyncio.create_task(_complete_when_released(proc, tid, "旧", old_gate, old_started))
                            bg_tasks.add(t)
                            t.add_done_callback(bg_tasks.discard)
                            return
                        orig_write(raw)

                    proc.stdin.write = gated_old
                seen_procs.append(proc)
                return proc

            async def run_with_pool(cmd, prompt):
                return "".join([
                    ev.text
                    async for ev in drain_pool.stream_turn(
                        "sess-mismatch", cmd, env={}, cwd="ws", model="gpt-5.6-sol",
                        prompt=prompt, image_paths=[], reasoning_summary="auto", spawn=spawn_mismatch,
                    )
                    if ev.kind == "text_delta"
                ])

            old_task = asyncio.create_task(run_with_pool(["node", "codex.js", "-c", "model=a", "app-server", "--stdio"], "old"))
            await asyncio.wait_for(old_started.wait(), timeout=5.0)
            new_res = await asyncio.wait_for(
                run_with_pool(["node", "codex.js", "-c", "model=b", "app-server", "--stdio"], "new"),
                timeout=5.0,
            )
            self.assertEqual("回复1:thr_1", new_res)
            self.assertFalse(seen_procs[0].stdin.closed)
            old_gate.set()
            self.assertEqual("旧", await asyncio.wait_for(old_task, timeout=5.0))
            self.assertTrue(seen_procs[0].stdin.closed)
            self.assertEqual(set(), drain_pool._draining_workers)
            await drain_pool.close_all()
        finally:
            gate_a.set()
            gate_b.set()
            await pool.close_all()

    async def test_expired_thread_reports_ttl_expired_miss_reason(self):
        spawned: list[_MultiTurnProcess] = []
        observed: list[tuple[bool, dict]] = []

        async def spawn(*_args, **_kwargs):
            proc = _MultiTurnProcess()
            spawned.append(proc)
            return proc

        def resolve(active):
            if active:
                return "delta", [], True, {
                    "turn_count": int(active["turn_count"]) + 1,
                    "cache_miss_reason": "",
                }
            return "full", [], False, {
                "turn_count": 1,
                "cache_miss_reason": "no_active_session",
            }

        def on_resolved(_p, _imgs, reused, next_meta):
            observed.append((reused, dict(next_meta or {})))

        self.assertEqual(_CodexSessionPool()._max_workers, 6)

        _ = [
            ev async for ev in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={}, cwd="ws", model="gpt-5.6-sol",
                prompt="full", image_paths=[], reasoning_summary="auto",
                spawn=spawn, session_key="ttl_check",
                resolve_turn=resolve, on_turn_resolved=on_resolved,
                idle_ttl_seconds=0.01,
            )
        ]
        await asyncio.sleep(0.03)
        _ = [
            ev async for ev in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={}, cwd="ws", model="gpt-5.6-sol",
                prompt="full", image_paths=[], reasoning_summary="auto",
                spawn=spawn, session_key="ttl_check",
                resolve_turn=resolve, on_turn_resolved=on_resolved,
                idle_ttl_seconds=0.01,
            )
        ]
        self.assertEqual(len(observed), 2)
        self.assertFalse(observed[0][0])
        self.assertEqual(observed[0][1]["cache_miss_reason"], "no_active_session")
        self.assertFalse(observed[1][0])
        self.assertEqual(observed[1][1]["cache_miss_reason"], "ttl_expired")


if __name__ == "__main__":
    unittest.main()
