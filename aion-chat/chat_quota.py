"""聊天页查询 CLI 账号额度；不启动聊天、不保存账号数据。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import shutil
import tempfile

import antigravity_cli
import codex_app_server
from generation_control import terminate_process_tree

log = logging.getLogger(__name__)


class QuotaError(Exception):
    """可以安全显示给用户的查询错误。"""


def _quota_bucket(window, remaining, reset_at):
    if type(remaining) not in (int, float) or not 0 <= remaining <= 100:
        raise ValueError("invalid remaining quota")
    return {"window": window, "remaining": round(remaining, 2), "reset_at": reset_at}


def parse_agy_quota(report):
    try:
        command = report["command"]
        if report["status"] != "SUCCESS" or command["name"] != "usage":
            raise ValueError
        groups = []
        for group in command["data"]["groups"]:
            buckets = []
            for bucket in group["buckets"]:
                fraction = bucket["remaining_fraction"]
                if type(fraction) not in (float, int) or not 0 <= fraction <= 1:
                    raise ValueError
                buckets.append(_quota_bucket(
                    str(bucket.get("window") or bucket["name"]), fraction * 100, bucket.get("reset_time"),
                ))
            if buckets:
                groups.append({"name": str(group["name"]), "buckets": buckets})
        if groups:
            return groups
    except (KeyError, TypeError, ValueError, AttributeError):
        pass
    raise QuotaError("AGY 没有返回可识别的额度")


def parse_codex_quota(report):
    try:
        shared = (report.get("rateLimitsByLimitId") or {}).get("codex") or report.get("rateLimits") or {}
        if shared.get("limitId") not in (None, "codex"):
            raise ValueError
        buckets = []
        for key, fallback in (("primary", "主周期"), ("secondary", "次周期")):
            window = shared.get(key)
            if not window:
                continue
            used = window["usedPercent"]
            if type(used) not in (int, float):
                raise ValueError
            minutes = window.get("windowDurationMins")
            label = {300: "5 小时", 10080: "每周"}.get(minutes) or (f"{minutes} 分钟" if minutes else fallback)
            reset = window.get("resetsAt")
            buckets.append(_quota_bucket(
                label, 100 - used, datetime.fromtimestamp(reset, timezone.utc).isoformat() if reset else None,
            ))
        if buckets:
            return [{"name": "Codex", "buckets": buckets}]
    except (AttributeError, KeyError, OSError, OverflowError, TypeError, ValueError):
        pass
    raise QuotaError("Codex 没有返回可识别的账号额度")


async def query_agy_quota():
    binary = antigravity_cli.find_binary()
    if not binary:
        raise QuotaError("小家电脑上没有找到 AGY CLI")
    antigravity_cli.require_chat_permissions()
    with tempfile.TemporaryDirectory(prefix="aion-agy-quota-") as cwd:
        process = await asyncio.create_subprocess_exec(
            binary, "-p", "/usage", "--output-format", "json", "--print-timeout", "30s",
            "--settings", '{"disableSlashCommands":false}', cwd=cwd,
            env=await asyncio.to_thread(antigravity_cli._cli_env),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, **antigravity_cli._process_options(),
        )
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(), 45)
        except TimeoutError:
            raise QuotaError("AGY 查询超时，请检查登录和网络") from None
        finally:
            if process.returncode is None:
                await terminate_process_tree(process)
        if process.returncode:
            raise QuotaError("AGY 查询失败，请检查登录和网络")
        try:
            return parse_agy_quota(json.loads(stdout))
        except (ValueError, UnicodeError):
            raise QuotaError("AGY 没有返回可识别的额度") from None


def _codex_quota_profile(provider):
    # 按聊天线路的认证优先级选用现有配置，但不为查询复制凭据或重写配置。
    desktop, chat = Path(provider._CODEX_HOME), Path(provider._CODEX_CHAT_HOME)
    desktop_auth, chat_auth = desktop / "auth.json", chat / "auth.json"
    use_chat = chat.is_dir() and (
        not desktop_auth.is_file()
        or (chat_auth.is_file() and chat_auth.stat().st_mtime_ns >= desktop_auth.stat().st_mtime_ns)
    )
    return chat if use_chat else desktop


async def query_codex_quota():
    import os
    import ai_providers

    script = await asyncio.to_thread(ai_providers.get_codex_script)
    if not script:
        raise QuotaError("小家电脑上没有找到 Codex CLI")
    home = _codex_quota_profile(ai_providers)
    env = dict(os.environ)
    for key in ("CODEX_APP_TOOLS_PIPE_PATH", "CODEX_THREAD_ID", "CODEX_SESSION_ID",
                "CODEX_INTERNAL_ORIGINATOR_OVERRIDE", "CODEX_PERMISSION_PROFILE"):
        env.pop(key, None)
    if home == Path(ai_providers._CODEX_CHAT_HOME):
        env.update(HOME=str(home.parent), USERPROFILE=str(home.parent))
    env = await asyncio.to_thread(ai_providers._drop_dead_proxy_vars, dict(env, CODEX_HOME=str(home), NO_COLOR="1"))
    command = codex_app_server.build_codex_app_server_command(shutil.which("node") or "node", script)
    with tempfile.TemporaryDirectory(prefix="aion-codex-quota-") as cwd:
        process = await asyncio.create_subprocess_exec(
            *command, cwd=cwd, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, **antigravity_cli._process_options(),
        )
        try:
            async with asyncio.timeout(35):
                await codex_app_server._request(process, 1, "initialize", {
                    "clientInfo": {"name": "aionshome_quota", "version": "1.0"},
                }, [])
                await codex_app_server._write_json(process.stdin, {"method": "initialized", "params": {}})
                report = await codex_app_server._request(process, 2, "account/rateLimits/read", {}, [])
                return parse_codex_quota(report)
        except TimeoutError:
            raise QuotaError("Codex 查询超时，请检查登录和网络") from None
        except (codex_app_server.CodexAppServerError, EOFError, OSError):
            raise QuotaError("Codex 查询失败，请检查登录和网络") from None
        finally:
            await codex_app_server._close_process(process, interrupt_turn=None)


class QuotaMonitor:
    def __init__(self, query):
        self.query = query
        self.snapshot = {"groups": [], "updated_at": None, "error": None}
        self._in_flight: asyncio.Task | None = None

    async def refresh(self):
        # 私聊和聊天室同时点刷新时，查询同一账号只开一个 CLI 进程。
        if self._in_flight is None or self._in_flight.done():
            self._in_flight = asyncio.create_task(self._refresh())
        await asyncio.shield(self._in_flight)
        return self.snapshot

    async def _refresh(self):
        try:
            groups = await self.query()
        except QuotaError as exc:
            self.snapshot = {**self.snapshot, "error": str(exc)}
        except Exception as exc:
            log.warning("额度查询失败：%s", type(exc).__name__)
            self.snapshot = {**self.snapshot, "error": "暂时无法查询，请检查小家电脑上的 CLI"}
        else:
            self.snapshot = {
                "groups": groups, "updated_at": datetime.now(timezone.utc).isoformat(), "error": None,
            }
