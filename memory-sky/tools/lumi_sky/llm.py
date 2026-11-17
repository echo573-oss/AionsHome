"""调用 Lumi 当前使用的模型（AGY / Antigravity CLI）。

不 import aion-chat 的任何模块：aion-chat 的调用层会往它自己的 data\\ 里写调用记录、
并清理旧记录，而本工具承诺不改动 aion-chat 目录。所以这里只复刻最小调用路径：
直接启动官方 `agy` 命令，工作区放在 memory-sky\\data\\agy-workspace\\。
只"读" aion-chat 的几个配置文件（模型名、推理档位、人设）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse

AGENT_NAME = "home-companion"
CLI_SETTINGS = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
CHAT_DENIALS = ("write_file(*)", "command(*)", "unsandboxed(*)", "mcp(*)", "execute_url(*)")
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
EFFORTS = {"low", "medium", "high", "xhigh", "max"}


class LlmError(RuntimeError):
    pass


def _flags():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def find_agy() -> str | None:
    found = shutil.which("agy") or shutil.which("agy.exe")
    if found:
        return found
    local = os.environ.get("LOCALAPPDATA")
    cand = Path(local) / "agy" / "bin" / "agy.exe" if local else None
    return str(cand) if cand and cand.is_file() else None


def check_permissions(settings_path: Path = CLI_SETTINGS) -> None:
    """和 aion-chat 一样：agy 的官方设置里必须禁写/禁执行，否则不启动。"""
    try:
        data = json.loads(Path(settings_path).read_text(encoding="utf-8-sig"))
        denied = (data.get("permissions") or {}).get("deny", [])
        if (data.get("toolPermission") or "request-review") in {"strict", "request-review"} and all(
            rule in denied for rule in CHAT_DENIALS
        ):
            return
    except (OSError, ValueError, AttributeError):
        pass
    raise LlmError("agy 的禁写/禁执行权限配置缺失，已停止调用（检查 ~/.gemini/antigravity-cli/settings.json）")


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def lumi_config(aion_dir: Path) -> dict:
    """读取 Lumi 的配置：显示名、人设、当前模型名。只读，不打印密钥。"""
    cfg = _read_json(aion_dir / "data" / "chatroom_config.json")
    persona = (cfg.get("connor_persona") or "").strip()
    sections = cfg.get("connor_persona_sections")
    extra = []
    if isinstance(sections, dict):
        for k, v in sections.items():
            if isinstance(v, str) and v.strip():
                extra.append(v.strip())
    return {
        "name": cfg.get("connor_name") or "Lumi",
        "persona": "\n".join([p for p in [persona, *extra] if p]),
        "model_key": (cfg.get("connor_model") or "").strip(),
    }


def user_name(aion_dir: Path) -> str:
    try:
        wb = _read_json(aion_dir / "data" / "worldbook.json")
        return str(wb.get("user_name") or "知")
    except Exception:
        return "知"


def resolve_model(aion_dir: Path, model_key: str) -> str:
    override = os.environ.get("LUMI_SKY_MODEL", "").strip()
    if override:
        return override
    try:
        table = _read_json(aion_dir / "data" / "antigravity_models.json")
    except Exception as exc:
        raise LlmError(f"读不到 antigravity_models.json：{type(exc).__name__}") from exc
    entry = table.get(model_key)
    if not isinstance(entry, dict) or entry.get("provider") != "antigravity_cli" or not entry.get("model"):
        raise LlmError(f"Lumi 当前模型 {model_key!r} 不是 AGY 线路，本工具暂只支持 AGY 模型，请先在设置里切回")
    return str(entry["model"])


def reasoning_effort(aion_dir: Path) -> str:
    try:
        value = str(_read_json(aion_dir / "data" / "settings.json").get("siwc_reasoning_effort") or "").strip().lower()
    except Exception:
        value = ""
    return value if value in EFFORTS else "medium"


def _proxy_reachable(url: str) -> bool:
    try:
        p = urlparse((url or "").strip())
        host, port = (p.hostname or "").lower(), p.port
    except ValueError:
        return True
    if host not in {"127.0.0.1", "localhost", "::1"} or not port:
        return True
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


def cli_env() -> dict:
    env = {**os.environ, "NO_COLOR": "1"}
    keys = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
    proxy = env.get("AION_AGY_PROXY", "").strip()
    if proxy and _proxy_reachable(proxy):
        for k in keys:
            env[k] = proxy
    else:
        for k in keys:
            if env.get(k, "").strip() and not _proxy_reachable(env[k]):
                env.pop(k, None)
    return env


def parse_catalog(text: str) -> list[str]:
    text = _ANSI.sub("", text)
    slugs: list[str] = []
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, (dict, list)):
        rows = data.get("models", []) if isinstance(data, dict) else data
        for row in rows:
            if isinstance(row, dict) and row.get("available") is not False:
                s = row.get("slug") or row.get("id") or row.get("model")
                if isinstance(s, str) and s.strip():
                    slugs.append(s.strip())
    else:
        for line in text.splitlines():
            line = line.strip().strip("│|").strip()
            m = re.match(r"^([a-z][a-z0-9._/-]*-[a-z0-9._/-]+)\s+(.+)$", line)
            if m:
                slugs.append(m[1])
                continue
            m = re.match(r"^(.+?)\s{2,}([a-z][a-z0-9._/-]*-[a-z0-9._/-]+)\s*$", line)
            if m:
                slugs.append(m[2])
    return list(dict.fromkeys(slugs))


def pick_slug_and_effort(agy: str, slug: str, effort: str) -> tuple[str, str | None]:
    """和 aion-chat 一样：优先选带推理档位后缀的官方 slug，查不到就用 --effort。"""
    if re.search(r"-(low|medium|high|xhigh|max)$", slug.lower()):
        return slug, None
    try:
        out = subprocess.run([agy, "models"], stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
                             env=cli_env(), creationflags=_flags())
        catalog = set(parse_catalog(out.stdout.decode("utf-8", errors="replace"))) if out.returncode == 0 else set()
    except (OSError, subprocess.TimeoutExpired):
        catalog = set()
    if not catalog or slug in catalog:
        return slug, effort
    order = {
        "max": ("max", "xhigh", "high", "medium", "low"), "xhigh": ("xhigh", "high", "medium", "low", "max"),
        "high": ("high", "xhigh", "medium", "low", "max"), "medium": ("medium", "low", "high", "xhigh", "max"),
        "low": ("low", "medium", "high", "xhigh", "max"),
    }[effort]
    for e in order:
        if f"{slug}-{e}" in catalog:
            return f"{slug}-{e}", None
    return slug, effort


def prepare_workspace(workspace: Path, aion_dir: Path) -> None:
    src = aion_dir / "prompts" / "antigravity_companion.md"
    try:
        text = src.read_text(encoding="utf-8")
    except OSError as exc:
        raise LlmError(f"读不到 agy 陪伴配置 {src.name}：{type(exc).__name__}") from exc
    target = workspace / ".agents" / "agents" / f"{AGENT_NAME}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.is_file() or target.read_text(encoding="utf-8") != text:
        target.write_text(text, encoding="utf-8")


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, creationflags=_flags())
    try:
        proc.kill()
    except OSError:
        pass


def parse_stream(stdout: str) -> tuple[str, dict]:
    """解析 agy 的 stream-json 输出，返回 (完整回复, usage)。出现原生工具调用即视为错误。"""
    visible, final, initialized = "", None, False
    for line in stdout.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError as exc:
            raise LlmError("agy 输出不是官方 stream-json 格式，请检查版本和登录状态") from exc
        kind = event.get("event")
        if kind == "init":
            if (event.get("init") or {}).get("agent") != AGENT_NAME:
                raise LlmError("agy 陪伴配置未生效，已停止本次调用")
            initialized = True
        elif kind == "step_update":
            step = event.get("step_update") or {}
            if step.get("subagent_info") or step.get("step_type") == "tool" or step.get("tool_info"):
                raise LlmError("agy 出现原生工具调用，已停止：" + str(step.get("tool_name") or "unknown"))
            if step.get("step_type") == "agent_response" and initialized:
                visible += step.get("text_delta") or ""
        elif kind == "result":
            final = event.get("result") or {}
            if final.get("status") != "SUCCESS":
                raise LlmError("agy 调用结束：" + str(final.get("status") or "UNKNOWN") + " " + str(final.get("error") or "")[:300])
            response = final.get("response") or visible
            if not response:
                raise LlmError("agy 未收到完整回复，请检查登录、额度和网络")
            return response, final.get("usage") or {}
    raise LlmError("agy 没有给出最终结果（可能未登录、额度不足或网络不通）")


def call_lumi(prompt: str, aion_dir: Path, workspace: Path, timeout_s: int = 660) -> dict:
    agy = find_agy()
    if not agy:
        raise LlmError("未找到 agy 命令（官方 Antigravity CLI）")
    check_permissions()
    cfg = lumi_config(aion_dir)
    slug = resolve_model(aion_dir, cfg["model_key"])
    slug, effort = pick_slug_and_effort(agy, slug, reasoning_effort(aion_dir))
    workspace.mkdir(parents=True, exist_ok=True)
    prepare_workspace(workspace, aion_dir)
    cmd = [agy, "--agent", AGENT_NAME, "--input-format", "stream-json", "--output-format", "stream-json",
           "--disable-slash-commands", "--print-timeout", "10m", "--model", slug]
    if effort:
        cmd += ["--effort", effort]
    payload = (json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n").encode("utf-8")
    t0 = time.time()
    try:
        proc = subprocess.Popen(cmd, cwd=str(workspace), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=cli_env(), creationflags=_flags())
    except OSError as exc:
        raise LlmError(f"无法启动 agy：{type(exc).__name__}") from exc
    try:
        out, err = proc.communicate(payload, timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        _kill_tree(proc)
        raise LlmError("agy 回复超时") from exc
    finally:
        if proc.poll() is None:
            _kill_tree(proc)
    stdout = out.decode("utf-8", errors="replace")
    try:
        text, usage = parse_stream(stdout)
    except LlmError as exc:
        tail = _ANSI.sub("", err.decode("utf-8", errors="replace")).strip().splitlines()[-1:] or [""]
        raise LlmError(f"{exc}（stderr: {tail[0][:200]}）") from exc
    return {"text": text, "usage": usage, "model": cfg["model_key"], "slug": slug,
            "effort": effort, "seconds": round(time.time() - t0, 1)}
