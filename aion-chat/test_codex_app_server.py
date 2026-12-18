import asyncio
import json
import subprocess
import unittest
from unittest.mock import patch

from codex_app_server import (
    CodexAppServerError,
    _CodexSessionPool,
    _stream_turn_events,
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

    async def test_sends_local_audio_inputs_only_when_audio_paths_provided(self):
        for audio_paths, expected_tail in (
            ([r"C:\audio\voice.wav"], [{"type": "localAudio", "path": r"C:\audio\voice.wav"}]),
            ([], []),
        ):
            with self.subTest(audio_paths=audio_paths):
                process = _FakeProcess(_happy_messages())

                async def spawn(*_args, **_kwargs):
                    return process

                events = [
                    event
                    async for event in stream_codex_app_server(
                        ["node", "codex.js", "app-server", "--stdio"],
                        env={},
                        cwd="workspace",
                        model="gpt-6.3-astra",
                        prompt="完整提示词",
                        image_paths=[],
                        audio_paths=audio_paths,
                        reasoning_summary="auto",
                        spawn=spawn,
                    )
                ]
                self.assertTrue(any(event.kind == "completed" for event in events))
                turn_params = process.stdin.messages[3]["params"]
                self.assertEqual(
                    turn_params["input"],
                    [{"type": "text", "text": "完整提示词"}, *expected_tail],
                )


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
            if tnum == 2:
                self._emit({"method": "item/completed", "params": {
                    "threadId": tid, "turnId": "turn_2", "item": {"type": "contextCompaction"},
                }})
            self._emit({
                "method": "thread/tokenUsage/updated",
                "params": {
                    "tokenUsage": {
                        "modelContextWindow": 258400,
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
    async def test_total_and_late_events_are_not_context_measurements(self):
        state = {"threadId": "current", "turnId": "new"}
        events = [
            {"method": "thread/tokenUsage/updated", "params": {"tokenUsage": {
                "total": {"inputTokens": 900000}, "modelContextWindow": None,
            }}},
            {"method": "thread/compacted", "params": {"threadId": "old"}},
            {"method": "thread/tokenUsage/updated", "params": {
                "turnId": "old", "tokenUsage": {"last": {"inputTokens": 150}},
            }},
            {"method": "turn/completed", "params": {"turn": {"status": "completed"}}},
        ]
        async for _ in _stream_turn_events(None, pending=events, turn_out=state):
            pass
        self.assertIsNone(state["last_input"])
        self.assertIsNone(state["window"])
        self.assertNotIn("compacted", state)

    async def asyncTearDown(self):
        await close_codex_sessions()

    @patch("codex_app_server.update_runtime_info")
    async def test_persistent_session_reuses_process_and_thread_and_prefers_last_usage(self, runtime):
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
        env = runtime.call_args.args[0]["environment"]
        self.assertEqual(env["previous_input_tokens"], 100)
        self.assertEqual(env["codex_last_input_tokens"], 100)
        self.assertEqual(env["codex_model_context_window"], 258400)
        self.assertTrue(env["codex_compaction_observed"])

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

    async def test_idle_ttl_is_30_minutes_and_reused_disconnect_reconnects_cleanly(self):
        import codex_app_server as cas

        self.assertEqual(cas._DEFAULT_THREAD_IDLE_TTL_SECONDS, 1800.0)

        spawned: list[_MultiTurnProcess] = []
        observed: list[tuple[bool, dict]] = []

        async def spawn(*_args, **_kwargs):
            proc = _MultiTurnProcess()
            if len(spawned) == 0:
                orig_write = proc.stdin.write

                def fail_turn2(raw):
                    msg = json.loads(raw.decode("utf-8"))
                    if msg.get("method") == "turn/start" and proc.turn_seq >= 1:
                        proc.responses.put_nowait(b"")
                        return
                    return orig_write(raw)

                proc.stdin.write = fail_turn2
            spawned.append(proc)
            return proc

        def resolve(active):
            if active:
                return "delta", [], True, {"turn_count": int(active["turn_count"]) + 1, "cache_miss_reason": ""}
            return "full", [], False, {"turn_count": 1, "cache_miss_reason": "no_active_session"}

        def on_resolved(_p, _imgs, reused, next_meta):
            observed.append((reused, dict(next_meta or {})))

        _ = [
            ev async for ev in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={}, cwd="ws", model="gpt-5.6-sol",
                prompt="full", image_paths=[], reasoning_summary="auto",
                spawn=spawn, session_key="reconnect_check",
                resolve_turn=resolve, on_turn_resolved=on_resolved,
            )
        ]
        turn2 = [
            ev async for ev in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={}, cwd="ws", model="gpt-5.6-sol",
                prompt="full", image_paths=[], reasoning_summary="auto",
                spawn=spawn, session_key="reconnect_check",
                resolve_turn=resolve, on_turn_resolved=on_resolved,
            )
        ]

        self.assertEqual(len(spawned), 2)
        self.assertEqual(observed[1][0], True)
        self.assertEqual(observed[2][0], False)
        self.assertEqual(observed[2][1]["cache_miss_reason"], "session_reconnect")
        self.assertIn("回复1:thr_1", "".join(e.text for e in turn2 if e.kind == "text_delta"))

    async def test_server_rejection_is_not_retried_while_thread_not_found_recovers(self):
        # 1. 热轮服务端明确业务拒绝（非断连白名单）时，不触发重建重试
        spawned_reject: list[_MultiTurnProcess] = []

        async def spawn_reject(*_args, **_kwargs):
            proc = _MultiTurnProcess(fail_on_turn=2 if not spawned_reject else None)
            spawned_reject.append(proc)
            return proc

        def resolve(active):
            if active:
                return "delta", [], True, {"turn_count": int(active["turn_count"]) + 1, "cache_miss_reason": ""}
            return "full", [], False, {"turn_count": 1, "cache_miss_reason": "no_active_session"}

        _ = [
            ev async for ev in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={}, cwd="ws", model="gpt-5.6-sol",
                prompt="full", image_paths=[], reasoning_summary="auto",
                spawn=spawn_reject, session_key="reject_no_retry", resolve_turn=resolve,
            )
        ]
        with self.assertRaisesRegex(CodexAppServerError, "boom"):
            _ = [
                ev async for ev in stream_codex_app_server(
                    ["node", "codex.js", "app-server", "--stdio"],
                    env={}, cwd="ws", model="gpt-5.6-sol",
                    prompt="full", image_paths=[], reasoning_summary="auto",
                    spawn=spawn_reject, session_key="reject_no_retry", resolve_turn=resolve,
                )
            ]
        self.assertEqual(len(spawned_reject), 1)

        # 2. thread not found 属于可恢复会话失效错误，应冷启动重建
        await close_codex_sessions()
        spawned_missing: list[_MultiTurnProcess] = []

        async def spawn_missing(*_args, **_kwargs):
            proc = _MultiTurnProcess()
            if len(spawned_missing) == 0:
                orig_write = proc.stdin.write

                def missing_thread_turn2(raw):
                    msg = json.loads(raw.decode("utf-8"))
                    if msg.get("method") == "turn/start" and proc.turn_seq >= 1:
                        proc.stdin._emit({"id": msg["id"], "error": {"message": "thread not found"}})
                        return
                    return orig_write(raw)

                proc.stdin.write = missing_thread_turn2
            spawned_missing.append(proc)
            return proc

        recovered = [
            ev async for ev in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={}, cwd="ws", model="gpt-5.6-sol",
                prompt="full", image_paths=[], reasoning_summary="auto",
                spawn=spawn_missing, session_key="missing_thread_recover", resolve_turn=resolve,
            )
        ]
        self.assertIn("回复1:thr_1", "".join(e.text for e in recovered if e.kind == "text_delta"))
        turn2_rec = [
            ev async for ev in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={}, cwd="ws", model="gpt-5.6-sol",
                prompt="full", image_paths=[], reasoning_summary="auto",
                spawn=spawn_missing, session_key="missing_thread_recover", resolve_turn=resolve,
            )
        ]
        self.assertEqual(len(spawned_missing), 2)
        self.assertIn("回复1:thr_1", "".join(e.text for e in turn2_rec if e.kind == "text_delta"))

    async def test_cancel_during_reconnect_initialize_leaves_no_uninitialized_worker(self):
        from codex_app_server import _SESSION_POOL

        spawned: list[_MultiTurnProcess] = []
        init2_started = asyncio.Event()

        async def spawn(*_args, **_kwargs):
            proc = _MultiTurnProcess()
            idx = len(spawned)
            orig_write = proc.stdin.write
            if idx == 0:
                def eof_turn2(raw):
                    msg = json.loads(raw.decode("utf-8"))
                    if msg.get("method") == "turn/start" and proc.turn_seq >= 1:
                        proc.responses.put_nowait(b"")
                        return
                    return orig_write(raw)

                proc.stdin.write = eof_turn2
            elif idx == 1:
                def hang_init(raw):
                    msg = json.loads(raw.decode("utf-8"))
                    if msg.get("method") == "initialize":
                        proc.messages.append(msg)
                        init2_started.set()
                        return
                    return orig_write(raw)

                proc.stdin.write = hang_init
            spawned.append(proc)
            return proc

        def resolve(active):
            if active:
                return "delta", [], True, {"turn_count": int(active["turn_count"]) + 1}
            return "full", [], False, {"turn_count": 1}

        _ = [
            ev async for ev in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={}, cwd="ws", model="gpt-5.6-sol",
                prompt="full", image_paths=[], reasoning_summary="auto",
                spawn=spawn, session_key="cancel_init_key", resolve_turn=resolve,
            )
        ]

        async def run_turn2():
            return [
                ev async for ev in stream_codex_app_server(
                    ["node", "codex.js", "app-server", "--stdio"],
                    env={}, cwd="ws", model="gpt-5.6-sol",
                    prompt="full", image_paths=[], reasoning_summary="auto",
                    spawn=spawn, session_key="cancel_init_key", resolve_turn=resolve,
                )
            ]

        task2 = asyncio.create_task(run_turn2())
        await asyncio.wait_for(init2_started.wait(), timeout=3.0)
        task2.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task2

        worker = _SESSION_POOL._workers["cancel_init_key"]
        self.assertFalse(worker.is_alive())
        self.assertFalse(worker.is_ready())
        self.assertIsNone(worker.process)
        self.assertIsNone(worker.stderr_task)
        self.assertTrue(spawned[1].stdin.closed)

        # 下一轮必须重新初始化并正常回复，而不是跳过 initialize
        turn3 = [
            ev async for ev in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={}, cwd="ws", model="gpt-5.6-sol",
                prompt="full", image_paths=[], reasoning_summary="auto",
                spawn=spawn, session_key="cancel_init_key", resolve_turn=resolve,
            )
        ]
        self.assertEqual(len(spawned), 3)
        self.assertIn("initialize", [m.get("method") for m in spawned[2].messages])
        self.assertIn("回复1:thr_1", "".join(e.text for e in turn3 if e.kind == "text_delta"))

    async def test_mixed_rejection_and_disconnect_text_never_retries_on_reused_turn(self):
        def resolve(active):
            if active:
                return "delta", [], True, {"turn_count": int(active["turn_count"]) + 1, "cache_miss_reason": ""}
            return "full", [], False, {"turn_count": 1, "cache_miss_reason": "no_active_session"}

        for payload_fn in (
            lambda req_id: {"id": req_id, "error": {"message": "Quota exceeded; connection closed"}},
            lambda _req_id: {"method": "error", "params": {"error": {"message": "thread not found; rate limit 429", "code": 429}}},
            lambda _req_id: {"method": "turn/completed", "params": {"turn": {"id": "turn_2", "status": "failed", "error": {"message": "Quota exceeded; connection closed"}}}},
            # 纯嵌套拒绝码（外层通用码 -32000，内层 data 含 429 / RESOURCE_EXHAUSTED，正文只写 thread not found）也必须禁止重试
            lambda req_id: {"id": req_id, "error": {"code": -32000, "message": "thread not found", "data": {"code": 429}}},
            lambda _req_id: {"method": "error", "params": {"error": {"code": -32000, "message": "thread not found", "data": {"status": "RESOURCE_EXHAUSTED"}}}},
        ):
            await close_codex_sessions()
            spawned: list[_MultiTurnProcess] = []

            async def spawn(*_args, _fn=payload_fn, _spawned=spawned, **_kwargs):
                proc = _MultiTurnProcess()
                if len(_spawned) == 0:
                    orig_write = proc.stdin.write

                    def write_mixed(raw):
                        msg = json.loads(raw.decode("utf-8"))
                        if msg.get("method") == "turn/start" and proc.turn_seq >= 1:
                            proc.messages.append(msg)
                            ev = _fn(msg["id"])
                            if ev.get("method") in ("error", "turn/completed"):
                                proc.stdin._emit({"id": msg["id"], "result": {"turn": {"id": "turn_2"}}})
                            proc.stdin._emit(ev)
                            return
                        return orig_write(raw)

                    proc.stdin.write = write_mixed
                _spawned.append(proc)
                return proc

            _ = [
                ev async for ev in stream_codex_app_server(
                    ["node", "codex.js", "app-server", "--stdio"],
                    env={}, cwd="ws", model="gpt-5.6-sol",
                    prompt="full", image_paths=[], reasoning_summary="auto",
                    spawn=spawn, session_key="codex_mixed_reject", resolve_turn=resolve,
                )
            ]
            with self.assertRaises(CodexAppServerError):
                _ = [
                    ev async for ev in stream_codex_app_server(
                        ["node", "codex.js", "app-server", "--stdio"],
                        env={}, cwd="ws", model="gpt-5.6-sol",
                        prompt="full", image_paths=[], reasoning_summary="auto",
                        spawn=spawn, session_key="codex_mixed_reject", resolve_turn=resolve,
                    )
                ]
            self.assertEqual(len(spawned), 1)

    async def test_cancel_during_reconnect_initialize_bounds_hung_pipe_and_reaps_stderr(self):
        import codex_app_server as cas
        from unittest.mock import patch

        class _HungReader:
            async def readline(self):
                await asyncio.get_running_loop().create_future()
                return b""

        class _HungWaitClosedProcess(_MultiTurnProcess):
            def __init__(self):
                super().__init__()
                self.stderr = _HungReader()
                orig_close = self.stdin.close

                def non_exiting_close():
                    self.stdin.closed = True

                async def never_wait_closed():
                    await asyncio.get_running_loop().create_future()

                self.stdin.close = non_exiting_close
                self.stdin.wait_closed = never_wait_closed
                self._orig_close = orig_close

        spawned: list[_MultiTurnProcess] = []
        init2_started = asyncio.Event()

        async def spawn(*_args, **_kwargs):
            idx = len(spawned)
            if idx == 0:
                proc = _MultiTurnProcess()
                orig_write = proc.stdin.write

                def eof_turn2(raw):
                    msg = json.loads(raw.decode("utf-8"))
                    if msg.get("method") == "turn/start" and proc.turn_seq >= 1:
                        proc.responses.put_nowait(b"")
                        return
                    return orig_write(raw)

                proc.stdin.write = eof_turn2
            else:
                proc = _HungWaitClosedProcess()
                orig_write = proc.stdin.write

                def hang_init(raw):
                    msg = json.loads(raw.decode("utf-8"))
                    if msg.get("method") == "initialize":
                        proc.messages.append(msg)
                        init2_started.set()
                        return
                    return orig_write(raw)

                proc.stdin.write = hang_init
            spawned.append(proc)
            return proc

        def resolve(active):
            if active:
                return "delta", [], True, {"turn_count": int(active["turn_count"]) + 1}
            return "full", [], False, {"turn_count": 1}

        with patch.object(cas, "_CLOSE_PIPE_TIMEOUT_SECONDS", 0.05), patch.object(
            cas, "_CLOSE_PROCESS_WAIT_SECONDS", 0.08
        ):
            _ = [
                ev async for ev in stream_codex_app_server(
                    ["node", "codex.js", "app-server", "--stdio"],
                    env={}, cwd="ws", model="gpt-5.6-sol",
                    prompt="full", image_paths=[], reasoning_summary="auto",
                    spawn=spawn, session_key="hung_pipe_cancel", resolve_turn=resolve,
                )
            ]

            async def run_turn2():
                return [
                    ev async for ev in stream_codex_app_server(
                        ["node", "codex.js", "app-server", "--stdio"],
                        env={}, cwd="ws", model="gpt-5.6-sol",
                        prompt="full", image_paths=[], reasoning_summary="auto",
                        spawn=spawn, session_key="hung_pipe_cancel", resolve_turn=resolve,
                    )
                ]

            task2 = asyncio.create_task(run_turn2())
            await asyncio.wait_for(init2_started.wait(), timeout=2.0)
            worker = cas._SESSION_POOL._workers["hung_pipe_cancel"]
            captured_stderr_task = worker.stderr_task
            self.assertIsNotNone(captured_stderr_task)

            task2.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task2, timeout=2.0)

        self.assertIsNone(worker.process)
        self.assertIsNone(worker.stderr_task)
        self.assertTrue(captured_stderr_task.done())
        self.assertTrue(spawned[1].killed)
        self.assertIsNotNone(spawned[1].returncode)

    async def test_persistent_session_forwards_turn_audio_without_repeating_previous_audio(self):
        proc = _MultiTurnProcess()

        async def spawn(*_args, **_kwargs):
            return proc

        turn_plan = [
            ("full1", [], False, {"turn_count": 1, "turn_audio_paths": [r"C:\audio\turn1.webm"]}),
            ("delta2", [], True, {"turn_count": 2, "turn_audio_paths": []}),
            ("delta3", [], True, {"turn_count": 3, "turn_audio_paths": [r"C:\audio\turn3.wav"]}),
        ]
        call_idx = 0

        def resolve(_active):
            nonlocal call_idx
            item = turn_plan[call_idx]
            call_idx += 1
            return item

        for full_audios in (
            [r"C:\audio\turn1.webm"],
            [r"C:\audio\turn1.webm"],
            [r"C:\audio\turn1.webm", r"C:\audio\turn3.wav"],
        ):
            _ = [
                ev async for ev in stream_codex_app_server(
                    ["node", "codex.js", "app-server", "--stdio"],
                    env={},
                    cwd="ws",
                    model="gpt-6.3-astra",
                    prompt="full",
                    image_paths=[],
                    audio_paths=full_audios,
                    reasoning_summary="auto",
                    spawn=spawn,
                    session_key="audio_dedup_session",
                    resolve_turn=resolve,
                )
            ]

        turn_starts = [m["params"]["input"] for m in proc.messages if m.get("method") == "turn/start"]
        self.assertEqual(
            turn_starts,
            [
                [{"type": "text", "text": "full1"}, {"type": "localAudio", "path": r"C:\audio\turn1.webm"}],
                [{"type": "text", "text": "delta2"}],
                [{"type": "text", "text": "delta3"}, {"type": "localAudio", "path": r"C:\audio\turn3.wav"}],
            ],
        )

    async def test_developer_instructions_sent_in_thread_start_and_system_messages_lifted(self):
        import ai_providers

        proc = _MultiTurnProcess()

        async def spawn(*_args, **_kwargs):
            return proc

        _ = [
            ev async for ev in stream_codex_app_server(
                ["node", "codex.js", "app-server", "--stdio"],
                env={},
                cwd="ws",
                model="gpt-6.3-astra",
                prompt="hello",
                image_paths=[],
                reasoning_summary="auto",
                developer_instructions="persona-in-developer",
                spawn=spawn,
            )
        ]
        thread_start = next(m for m in proc.messages if m.get("method") == "thread/start")
        self.assertEqual(thread_start["params"].get("developerInstructions"), "persona-in-developer")

        dev, rest = ai_providers._split_codex_chat_messages([
            {"role": "system", "content": "你是 Aion"},
            {"role": "system", "content": "系统能力规则"},
            {"role": "user", "content": "早安"},
        ])
        self.assertIn("你是 Aion", dev)
        self.assertIn("系统能力规则", dev)
        self.assertEqual(rest, [{"role": "user", "content": "早安"}])


if __name__ == "__main__":
    unittest.main()
