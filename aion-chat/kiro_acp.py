"""小家的 Kiro CLI V3 纯文字 ACP 适配器，不开放编码工具。"""

import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from acp_stdio import AcpProtocolError, StdioRpc
from generation_control import own_process, terminate_process_tree


_MODE = "aionshome-chat"
_PROFILE = {
    "name": _MODE,
    "description": "小家纯文字聊天",
    "prompt": "你在小家里陪用户聊天，不是编程代理。按小家提供的人设和对话上下文自然回复，不调用工具。",
    "tools": [],
    "excludedTools": ["*"],
    "includeMcpJson": False,
    "includePowers": False,
    "mcpServers": {},
    "resources": [],
    "hooks": [],
}


def find_binary():
    binary = shutil.which("kiro-cli")
    if binary:
        return binary
    for env, suffix in (("LOCALAPPDATA", ("Programs", "Kiro-Cli")), ("LOCALAPPDATA", ("Kiro-Cli",)),
                        ("ProgramFiles", ("Kiro-Cli",))):
        root = os.environ.get(env)
        if root:
            candidate = Path(root).joinpath(*suffix, "kiro-cli.exe")
            if candidate.is_file():
                return str(candidate)
    if os.name == "nt":
        # 安装器会登记自定义路径；启动小家的进程可能还没继承新的 PATH。
        import winreg

        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Kiro\CLI") as key:
                    folder, kind = winreg.QueryValueEx(key, "InstallPath")
                if kind == winreg.REG_EXPAND_SZ:
                    folder = winreg.ExpandEnvironmentStrings(folder)
                candidate = Path(folder) / "kiro-cli.exe"
                if candidate.is_absolute() and candidate.is_file():
                    return str(candidate)
            except (OSError, TypeError, ValueError):
                continue
    return None


def profile_home():
    local = os.environ.get("LOCALAPPDATA")
    return Path(local) / "AionsHome" / "Kiro" if local else Path.home() / ".aionshome-kiro"


def _environment():
    # 不把小家进程的其他服务密钥交给 CLI；登录交给专用 Kiro 用户目录。
    keys = {"path", "systemroot", "windir", "comspec", "pathext", "userprofile", "home", "appdata", "localappdata",
            "temp", "tmp", "programfiles", "programdata", "http_proxy", "https_proxy", "no_proxy", "all_proxy"}
    return {**{key: value for key, value in os.environ.items() if key.lower() in keys},
            "KIRO_HOME": str(profile_home())}


def _prepare(workspace):
    path = workspace / ".kiro" / "agents" / f"{_MODE}.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(_PROFILE, ensure_ascii=False), encoding="utf-8")


def _configuration(result, key):
    for item in result.get("configOptions") or ():
        if isinstance(item, dict) and item.get("id") == key:
            return item
    return {}


def _choice_available(option, value):
    return any(isinstance(item, dict) and item.get("value") == value for item in option.get("options", []))


def _mode_state(result):
    modes = result.get("modes") or {}
    option = _configuration(result, "mode")
    current = option.get("currentValue") or modes.get("currentModeId")
    possible = list(option.get("options") or ()) + list(modes.get("availableModes") or ())
    identities = {_MODE}
    for item in possible:
        if isinstance(item, dict) and item.get("name") == _MODE:
            value = item.get("value") or item.get("id")
            if isinstance(value, str) and value:
                identities.add(value)
    return current, identities


class _Session:
    def __init__(self, rpc):
        self.rpc = rpc
        self.id = None
        self.confirmed_mode = None
        self.configuration = {}

    async def _read(self):
        message = await self.rpc.read()
        method = message.get("method")
        if method and "id" in message:
            if method == "session/request_permission":
                await self.rpc.send(id=message["id"], result={"outcome": {"outcome": "cancelled"}})
                raise AcpProtocolError("Kiro 聊天线路不允许工具操作，已停止")
            await self.rpc.send(id=message["id"], error={"code": -32601, "message": "Unsupported method"})
            return {}, {}
        if method in ("_kiro/customAgent/not_found", "_kiro/customAgent/config_error"):
            raise AcpProtocolError("Kiro 未加载小家纯聊天模式，已停止")
        if method == "session/update":
            params = message["params"]
            if self.id is None or params.get("sessionId") != self.id:
                return {}, {}
            update = params["update"]
            kind = update.get("sessionUpdate")
            if kind in ("tool_call", "tool_call_update"):
                raise AcpProtocolError("Kiro 聊天线路不允许工具操作，已停止")
            if kind == "current_mode_update" and self.confirmed_mode is not None:
                if update.get("currentModeId") != self.confirmed_mode:
                    raise AcpProtocolError("Kiro 已离开小家纯聊天模式，已停止")
            if kind == "config_option_update":
                mode = _configuration(update, "mode").get("currentValue")
                if mode and mode != self.confirmed_mode:
                    raise AcpProtocolError("Kiro 已离开小家纯聊天模式，已停止")
                self.configuration = update
            return {}, update
        return ({} if method else message), {}

    @staticmethod
    def _result(message):
        if "error" in message:
            code = (message.get("error") or {}).get("code")
            if code == -32000:
                raise AcpProtocolError("Kiro 需要登录，请先用小家的专用登录命令登录")
            label = str(code) if isinstance(code, int) else "未知错误"
            raise AcpProtocolError(f"Kiro 请求未完成（{label}），请检查登录、额度或网络")
        return message["result"]

    async def _call(self, method, params):
        ident = await self.rpc.request(method, params)
        while True:
            message, _ = await self._read()
            if message.get("id") == ident:
                return self._result(message)

    async def _set_choice(self, key, value, label):
        result = await self._call("session/set_config_option", {
            "sessionId": self.id, "configId": key, "value": value,
        })
        if _configuration(result, key).get("currentValue") != value:
            raise AcpProtocolError(f"Kiro 未确认{label} {value}，未发送聊天内容")
        self.configuration = result

    async def configure(self, workspace, model, effort):
        hello = await self._call("initialize", {
            "protocolVersion": 1, "clientCapabilities": {},
            "clientInfo": {"name": "AionsHome", "version": "1"},
        })
        if hello.get("protocolVersion") != 1:
            raise AcpProtocolError("Kiro 的 ACP 协议版本不兼容")
        session = await self._call("session/new", {"cwd": str(workspace), "mcpServers": [],
                                                     "_meta": {"kiro": {"modeId": _MODE}}})
        self.id = session["sessionId"]
        current, approved = _mode_state(session)
        if current not in approved:
            raise AcpProtocolError("Kiro 未确认小家纯聊天模式，未发送聊天内容")
        self.confirmed_mode = current
        self.configuration = session
        # V3 可能先返回会话，再用通知告知账号实际可选的模型。
        while not (model_option := _configuration(self.configuration, "model")).get("currentValue"):
            await self._read()
        if not _choice_available(model_option, model):
            raise AcpProtocolError(f"当前 Kiro 账号不能选择 {model}，未发送聊天内容")
        if model_option["currentValue"] != model:
            await self._set_choice("model", model, "选中")
        if effort is None:
            return None
        option = _configuration(self.configuration, "effortLevel")
        effective_effort = effort
        if model == "kimi-k3" and not _choice_available(option, effort):
            # 共用选择器有四档；Kimi 只有低、高、最大三档。
            effective_effort = {"medium": "high", "xhigh": "max"}.get(effort, effort)
        if not _choice_available(option, effective_effort):
            raise AcpProtocolError(f"Kiro 的 {model} 不支持推理强度 {effort}，未发送聊天内容")
        await self._set_choice("effortLevel", effective_effort, "推理强度")
        return effective_effort

    async def reply(self, prompt):
        ident = await self.rpc.request("session/prompt", {"sessionId": self.id,
                                    "prompt": [{"type": "text", "text": prompt}]})
        has_text = False
        while True:
            response, update = await self._read()
            if response.get("id") == ident:
                if self._result(response).get("stopReason") != "end_turn" or not has_text:
                    raise AcpProtocolError("Kiro 没有返回完整正文")
                return
            part = update.get("content") or {}
            if part.get("type") != "text" or not isinstance(part.get("text"), str):
                continue
            text = part["text"]
            if update.get("sessionUpdate") == "agent_message_chunk" and text:
                has_text = has_text or bool(text.strip())
                yield "text", text
            elif update.get("sessionUpdate") == "agent_thought_chunk" and text:
                yield "thought", text


async def _drain_stderr(reader):
    while await reader.read(8192):
        pass


async def stream(prompt, *, model, effort=None, timeout=120):
    """从独立空工作区发起单次会话，不接小家或 AGY 的旧进程。"""
    binary = find_binary()
    if not binary:
        raise AcpProtocolError("未找到 Kiro CLI，请先安装 Windows 原生版")
    with tempfile.TemporaryDirectory(prefix="aionshome-kiro-") as directory:
        workspace = Path(directory).resolve()
        _prepare(workspace)
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        process = own_process(await asyncio.create_subprocess_exec(
            binary, "acp", "--agent-engine=v3", "--auth-method=cli", cwd=workspace, env=_environment(),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            limit=8 * 1024 * 1024, **options,
        ))
        stderr = asyncio.create_task(_drain_stderr(process.stderr))
        session = _Session(StdioRpc(process))
        try:
            async with asyncio.timeout(30):
                effective_effort = await session.configure(workspace, model, effort)
            yield "model", model
            if effective_effort is not None:
                yield "effort", effective_effort
            deadline = asyncio.get_running_loop().time() + timeout
            reply = session.reply(prompt)
            try:
                while True:
                    async with asyncio.timeout_at(deadline):
                        event = await anext(reply, None)
                    if event is None:
                        break
                    yield event
            finally:
                await reply.aclose()
        except TimeoutError as error:
            raise AcpProtocolError("Kiro ACP 握手或回复超时") from error
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise AcpProtocolError("Kiro ACP 响应格式不兼容") from error
        finally:
            with suppress(OSError):
                process.stdin.close()
            try:
                await terminate_process_tree(process)
            finally:
                stderr.cancel()
                await asyncio.gather(stderr, return_exceptions=True)
