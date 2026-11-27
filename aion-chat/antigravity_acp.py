"""AGY ACP 文字与原图线路；只复用通过小家上下文校验的会话。"""

import asyncio
import base64
from contextlib import aclosing, suppress
import hashlib
import json
import mimetypes
from pathlib import Path
import time

import antigravity_cli as agy
from generation_control import terminate_process_tree
from system_logs import record_cli_prompt


_MAX_SESSIONS = 3
_IDLE_TTL = 15 * 60
_HANDSHAKE_TIMEOUT = 30
# AGY 1.5 的无工具陪伴 agent 仍会公布这三个内置斜杠命令。
_COMPANION_COMMANDS = {"plan", "grill-me", "learn"}


def image_label(path: str) -> str:
    """用稳定的图片编号对齐消息与图片块，不把磁盘路径发给模型。"""
    return "图片 " + hashlib.sha256(path.encode("utf-8")).hexdigest()[:12]


class _Session:
    def __init__(self, process):
        self.process = process
        self.stderr = asyncio.create_task(agy._read_stderr(process.stderr))
        self.session_id = None
        self.request_id = 0
        self.commands = {}
        self.last_used = time.monotonic()
        self.state = None
        self.accepts_images = False
        self.image_paths: tuple[str, ...] = ()

    async def close(self):
        self.state = None
        with suppress(OSError):
            self.process.stdin.close()
        try:
            await terminate_process_tree(self.process)
        finally:
            self.stderr.cancel()
            await asyncio.gather(self.stderr, return_exceptions=True)

    async def _send(self, **message):
        wire = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False)
        self.process.stdin.write((wire + "\n").encode("utf-8"))
        await self.process.stdin.drain()

    async def _request(self, method, params):
        self.request_id += 1
        await self._send(id=self.request_id, method=method, params=params)
        return self.request_id

    async def _read(self):
        raw = await self.process.stdout.readline()
        if not raw:
            raise agy.AntigravityError("ACP 连接已关闭，请检查登录和网络")
        message = json.loads(raw)
        if not isinstance(message, dict):
            raise ValueError("invalid ACP message")
        method = message.get("method")
        if method and "id" in message:
            if method == "session/request_permission":
                await self._send(id=message["id"], result={"outcome": {"outcome": "cancelled"}})
            else:
                await self._send(id=message["id"], error={"code": -32601, "message": "Unsupported method"})
            return {}, {}
        if method == "session/update":
            params = message["params"]
            session_id = params["sessionId"]
            update = params["update"]
            kind = update.get("sessionUpdate")
            if self.session_id is not None and session_id != self.session_id:
                return {}, {}
            if kind in {"tool_call", "tool_call_update"}:
                raise agy.AntigravityError("ACP 文字实验线路不允许原生工具，已停止")
            if kind == "available_commands_update":
                commands = {command["name"] for command in update["availableCommands"]}
                if commands - _COMPANION_COMMANDS:
                    raise agy.AntigravityError("ACP 未确认无工具陪伴模式，已停止")
                self.commands[session_id] = commands
            return {}, update if session_id == self.session_id else {}
        return ({} if method else message), {}

    @staticmethod
    def _result(message):
        if "error" in message:
            error = message["error"]
            code = error.get("code")
            raise agy.AntigravityError(f"ACP 请求失败（{code}），请检查模型、登录、额度或网络")
        return message["result"]

    async def _rpc(self, method, params):
        request_id = await self._request(method, params)
        while True:
            message, _ = await self._read()
            if message.get("id") == request_id:
                return self._result(message)

    async def configure(self, workspace, model, effort):
        init = await self._rpc("initialize", {
            "protocolVersion": 1, "clientCapabilities": {},
            "clientInfo": {"name": "AionsHome", "version": "1"},
        })
        if init.get("protocolVersion") != 1:
            raise agy.AntigravityError("ACP 协议版本不兼容")
        self.accepts_images = init.get("agentCapabilities", {}).get("promptCapabilities", {}).get("image") is True
        result = await self._rpc("session/new", {"cwd": str(workspace), "mcpServers": []})
        self.session_id = result["sessionId"]
        options = result["configOptions"]
        for key, desired in (("model", model), ("thought_level", effort)):
            option = next((option for option in options if option["id"] == key), {})
            if option.get("currentValue") != desired:
                choices = {item.get("value") for item in option.get("options", ()) if isinstance(item, dict)}
                if key == "thought_level" and choices and desired not in choices:
                    names = "、".join(level for level in ("low", "medium", "high", "xhigh", "max") if level in choices)
                    raise agy.AntigravityError(f"当前模型不支持所选思考档位，可用：{names or '请查看 AGY 配置'}")
                reply = await self._rpc("session/set_config_option", {
                    "sessionId": self.session_id, "configId": key, "value": desired,
                })
                options = reply["configOptions"]
        selected = {option["id"]: option.get("currentValue") for option in options}
        if selected.get("model") != model or selected.get("thought_level") != effort:
            raise agy.AntigravityError("ACP 未确认所选模型或思考档位")
        while self.session_id not in self.commands:
            await self._read()

    async def reply(self, prompt, timeout, image_paths=()):
        if image_paths and not self.accepts_images:
            raise agy.AntigravityError("当前 AGY ACP 不支持原图，请改用普通 AGY 识图")
        blocks = [{"type": "text", "text": prompt}]
        for filename in image_paths:
            path = Path(filename)
            blocks.extend((
                {"type": "text", "text": f"附件：{image_label(filename)}"},
                {"type": "image", "mimeType": mimetypes.guess_type(path.name)[0],
                 "data": base64.b64encode(path.read_bytes()).decode("ascii")},
            ))
        deadline = asyncio.get_running_loop().time() + timeout
        async with asyncio.timeout_at(deadline):
            request_id = await self._request("session/prompt", {
                "sessionId": self.session_id, "prompt": blocks,
            })
        text = []
        while True:
            async with asyncio.timeout_at(deadline):
                message, update = await self._read()
            if message.get("id") == request_id:
                result = self._result(message)
                if result.get("stopReason") != "end_turn" or not "".join(text).strip():
                    raise agy.AntigravityError("ACP 没有返回完整正文")
                yield "done", ("".join(text), result.get("usage") or {})
                return
            content = update.get("content") or {}
            part = content.get("text") if content.get("type") == "text" else None
            if isinstance(part, str) and part:
                if update.get("sessionUpdate") == "agent_message_chunk":
                    text.append(part)
                    yield "text", part
                elif update.get("sessionUpdate") == "agent_thought_chunk":
                    yield "thought", part


_sessions: dict[str, _Session] = {}


async def close_sessions():
    sessions = list(_sessions.values())
    _sessions.clear()
    await asyncio.gather(*(session.close() for session in sessions), return_exceptions=True)


async def stream(prompt, model, effort, *, timeout, scope=None, resolve_turn=None, priority=None, image_paths=()):
    """持久会话沿用 AGY 的优先级队列；未完成时销毁，不自动重放。"""
    binary = agy.find_binary()
    if not binary:
        raise agy.AntigravityError("未找到 agy CLI")
    agy.require_chat_permissions()
    async with agy._requests.hold(priority):
        workspace = agy.prepare_chat_workspace(agy.DATA_DIR / "antigravity-acp").resolve()
        now = time.monotonic()
        for key, cached in tuple(_sessions.items()):
            if cached.process.returncode is not None or now - cached.last_used >= _IDLE_TTL:
                del _sessions[key]
                await cached.close()
        session = _sessions.pop(scope, None) if scope else None
        completed = False
        try:
            stats = {"full_prompt_chars": len(prompt), "sent_prompt_chars": len(prompt)}
            reuse = False
            # ACP 会话仍保有先前传过的原图；原图离开上下文时不能继续使用旧会话。
            image_expired = bool(session and set(session.image_paths).difference(image_paths))
            if resolve_turn:
                prompt, _, reuse, stats = resolve_turn(session.state if session and not image_expired else None)
                if image_expired:
                    stats = {**stats, "cache_miss_reason": "图片已离开上下文"}
            if not reuse and session:
                await session.close()
                session = None
            already_sent = set(session.image_paths) if reuse else set()
            outgoing_images = tuple(path for path in image_paths if path not in already_sent)
            await record_cli_prompt(prompt, instructions_file=workspace / ".agents" / "agents" / f"{agy.AGENT_NAME}.md")
            yield "session", (reuse, stats)
            if session is None:
                process = await asyncio.create_subprocess_exec(
                    binary, "acp", "--stdio", "--agent", agy.AGENT_NAME,
                    "--include-default-customizations=false", cwd=workspace, env=agy._cli_env(),
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE, limit=8 * 1024 * 1024, **agy._process_options(),
                )
                session = _Session(process)
                async with asyncio.timeout(_HANDSHAKE_TIMEOUT):
                    await session.configure(workspace, model, effort)
            async with aclosing(session.reply(prompt, timeout, outgoing_images)) as events:
                async for kind, data in events:
                    if kind == "done":
                        reply, usage = data
                        if scope and resolve_turn:
                            if len(_sessions) >= _MAX_SESSIONS:
                                oldest = min(_sessions, key=lambda key: _sessions[key].last_used)
                                await _sessions.pop(oldest).close()
                            session.state = {**stats, "last_reply_text": reply}
                            session.image_paths = tuple(image_paths)
                            session.last_used = time.monotonic()
                            _sessions[scope] = session
                            completed = True
                        yield "usage", usage
                    else:
                        yield kind, data
        except TimeoutError as error:
            raise agy.AntigravityError("ACP 握手或回复超时") from error
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise agy.AntigravityError("ACP 响应格式不兼容") from error
        finally:
            if session is not None and not completed:
                await session.close()
