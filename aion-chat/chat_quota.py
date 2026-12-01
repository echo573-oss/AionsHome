"""聊天页查询 CLI 账号额度；不启动聊天、不保存账号数据。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
import math
from pathlib import Path
import shutil
import tempfile

import antigravity_cli
import codex_app_server
import kiro_acp
from acp_stdio import AcpProtocolError, StdioRpc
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


def parse_kiro_quota(report):
    def add_bucket(buckets, window, used, limit, reset_at=None):
        if not all(type(value) in (int, float) and math.isfinite(value) for value in (used, limit)):
            return
        if used < 0 or limit <= 0:
            return
        remaining = max(0, limit - used)
        buckets.append({
            **_quota_bucket(window, remaining / limit * 100, reset_at),
            "credits_remaining": round(remaining, 2), "credits_limit": round(limit, 2),
        })

    if isinstance(report, dict) and report.get("success") is False:
        raise QuotaError("Kiro 暂时无法查询额度，请检查登录和网络")
    try:
        data = report["data"]
        plan = data.get("planName")
        reset = data.get("billingCycleReset")
        buckets = []
        for pool in data.get("usageBreakdowns") or ():
            if pool.get("resourceType") == "CREDIT":
                add_bucket(buckets, "订阅额度", pool.get("used"), pool.get("limit"),
                           reset if isinstance(reset, str) else None)
        for key, label in (("bonusCredits", "赠送额度"), ("addOnCredits", "加购额度")):
            for pool in data.get(key) or ():
                add_bucket(buckets, label, pool.get("used"), pool.get("total"))
        if buckets:
            return [{"name": plan if isinstance(plan, str) and plan.strip() else "Kiro 积分", "buckets": buckets}]
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
        pass
    raise QuotaError("Kiro 没有返回可识别的积分额度")


async def _kiro_usage_request(rpc, method, params):
    ident = await rpc.request(method, params)
    while True:
        reply = await rpc.read()
        if reply.get("method"):
            if "id" in reply:
                # 只读账号查询不需要工具、浏览器登录或其他客户端操作。
                raise QuotaError("Kiro 额度查询需要额外操作，请检查小家的 Kiro 登录")
            continue
        if reply.get("id") != ident:
            continue
        if "error" in reply:
            code = (reply.get("error") or {}).get("code")
            if code == -32601:
                raise QuotaError("当前 Kiro CLI 不支持账号额度查询，请更新后再试")
            if code == -32000:
                raise QuotaError("Kiro 需要登录，请先登录小家的 Kiro CLI")
            raise QuotaError("Kiro 查询失败，请检查登录和网络")
        return reply["result"]


async def query_kiro_quota():
    binary = kiro_acp.find_binary()
    if not binary:
        raise QuotaError("小家电脑上没有找到 Kiro CLI")
    with tempfile.TemporaryDirectory(prefix="aion-kiro-quota-") as cwd:
        process = await asyncio.create_subprocess_exec(
            binary, "acp", "--agent-engine=v3", "--auth-method=cli",
            cwd=cwd, env=kiro_acp._environment(),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, **antigravity_cli._process_options(),
        )
        try:
            async with asyncio.timeout(25):
                rpc = StdioRpc(process)
                hello = await _kiro_usage_request(rpc, "initialize", {
                    "protocolVersion": 1, "clientCapabilities": {},
                    "clientInfo": {"name": "AionsHome", "version": "1"},
                })
                if hello.get("protocolVersion") != 1:
                    raise QuotaError("当前 Kiro CLI 的协议版本不兼容")
                # 有些 V3 版本支持这个只读方法却没有列在能力清单里；只试固定方法，不开会话。
                return parse_kiro_quota(await _kiro_usage_request(rpc, "_kiro/account/getUsage", {}))
        except TimeoutError:
            raise QuotaError("Kiro 查询超时，请检查登录和网络") from None
        except (AcpProtocolError, OSError, AttributeError, KeyError, TypeError, ValueError):
            raise QuotaError("Kiro 查询未完成，请检查 CLI、登录和网络") from None
        finally:
            await terminate_process_tree(process)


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
