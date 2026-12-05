"""用 AGY CLI、AGY ACP 或小家已配置的 OpenAI 兼容 API 调用星云整理模型。

星云独立运行，只读取小家的模型线路和配置，不写入小家的数据目录。
"""
from __future__ import annotations

import asyncio
from contextlib import aclosing
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from functools import partial
from pathlib import Path
from urllib.parse import urlparse

import httpx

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
    """读取 Lumi 的全局配置：显示名、人设、全局默认模型。只读，不打印密钥。"""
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


def resolve_model(aion_dir: Path, model_key: str, *, allow_override: bool = True) -> str:
    override = os.environ.get("LUMI_SKY_MODEL", "").strip() if allow_override else ""
    if override:
        return override
    entry = _agy_catalog(aion_dir).get(model_key)
    if not isinstance(entry, dict) or entry.get("provider") != "antigravity_cli" or not entry.get("model"):
        raise LlmError("当前模型不可用；星云支持 AGY CLI、AGY ACP、Vertex 和小家自定义的 OpenAI 兼容 API。")
    return str(entry["model"])


def _agy_catalog(aion_dir: Path) -> dict:
    try:
        table = _read_json(aion_dir / "data" / "antigravity_models.json")
        if isinstance(table, dict):
            return table
    except (OSError, ValueError):
        pass
    raise LlmError("读不到有效的 antigravity_models.json。")


def _load_acp(workspace: Path):
    # 小家的传输模块会初始化数据目录；星云进程把它隔离在自己的工作区。
    source = str(Path(__file__).resolve().parents[3] / "aion-chat")
    if source not in sys.path:
        sys.path.insert(0, source)
    previous = os.environ.get("AIONSHOME_DATA_DIR")
    os.environ["AIONSHOME_DATA_DIR"] = str((workspace / "acp-runtime").resolve())
    try:
        import antigravity_acp
        from config import AGY_ACP_EXPERIMENT_MODELS
    finally:
        if previous is None:
            os.environ.pop("AIONSHOME_DATA_DIR", None)
        else:
            os.environ["AIONSHOME_DATA_DIR"] = previous
    return antigravity_acp, AGY_ACP_EXPERIMENT_MODELS


def call_acp(prompt: str, acp, key: str, slug: str, effort: str, timeout_s: int) -> dict:
    async def collect():
        parts, usage = [], None
        # 不传 scope 或附件：单次干净会话，沿用小家的无工具校验。
        async with aclosing(acp.stream(prompt, slug, effort, timeout=timeout_s)) as events:
            async for kind, data in events:
                if kind == "text":
                    parts.append(data)
                elif kind == "usage":
                    usage = data
        text = "".join(parts)
        if not text.strip() or not isinstance(usage, dict):
            raise LlmError("AGY ACP 未返回完整正文。")
        cached = usage.get("cachedReadTokens")
        counters = {k: usage[v] for k, v in (
            ("input_tokens", "inputTokens"), ("output_tokens", "outputTokens"),
            ("total_tokens", "totalTokens"), ("cache_read_tokens", "cachedReadTokens"),
            ("thinking_tokens", "thoughtTokens"),
        ) if type(usage.get(v)) is int}
        if "input_tokens" in counters and type(cached) is int:
            counters["input_tokens"] += cached
        return text, counters

    start = time.monotonic()
    try:
        text, usage = asyncio.run(collect())
    except (acp.agy.AntigravityError, OSError) as exc:
        raise LlmError(f"AGY ACP 整理失败：{exc}") from exc
    return {"text": text, "model": key, "provider": "antigravity_acp", "slug": slug, "effort": effort,
            "seconds": round(time.monotonic() - start, 1), "usage": usage}


def _find_api_model(aion_dir: Path, model_key: str) -> tuple[dict, dict] | None:
    try:
        routes = _read_json(aion_dir / "data" / "settings.json").get("custom_model_routes")
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError):
        raise LlmError("无法读取小家已有的 API 线路。") from None
    if not isinstance(routes, list) or not model_key:
        return None
    matches = []
    for route in routes:
        if not isinstance(route, dict) or not isinstance(route.get("models"), list):
            continue
        for item in route["models"]:
            if isinstance(item, str):
                item = {"model": item}
            if not isinstance(item, dict):
                continue
            slug = str(item.get("model") or item.get("model_id") or "").strip()
            key = str(item.get("key") or item.get("name") or slug).strip()
            if key == model_key and slug:
                matches.append((route, {**item, "model": slug}))
    if len(matches) > 1:
        raise LlmError("有多条同名 API 线路，未发送内容；请在小家设置里区分模型名称。")
    return matches[0] if matches else None


def _api_url(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    try:
        parsed = urlparse(base)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.query or parsed.fragment):
            raise ValueError
    except ValueError:
        raise LlmError("选定 API 线路的地址无效。") from None
    if base.endswith("/chat/completions"):
        return base
    return base + ("/chat/completions" if base.endswith("/v1") else "/v1/chat/completions")


def _post_model_json(url, headers, payload, timeout_s):
    try:
        # 不跟随跳转，也不把响应正文写进错误日志。
        with httpx.Client(timeout=min(timeout_s, 120), follow_redirects=False) as client:
            response = client.post(url, json=payload, headers=headers)
    except httpx.TimeoutException:
        raise LlmError("整理模型 API 请求超时。") from None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise LlmError("未能连接选定的整理模型 API。") from None
    if not response.is_success:
        raise LlmError(f"整理模型 API 返回 HTTP {response.status_code}。")
    return response


def call_api(prompt: str, key: str, route: dict, model: dict, timeout_s: float) -> dict:
    url = _api_url(str(route.get("base_url") or ""))
    token = str(route.get("api_key") or "").strip()
    slug = model["model"]
    payload = {"model": slug, "messages": [{"role": "user", "content": prompt}], "stream": False}
    if model.get("use_default_reasoning_effort") is False:
        payload["reasoning_effort"] = model.get("reasoning_effort") or "high"
    start = time.monotonic()
    response = _post_model_json(url, {"Authorization": f"Bearer {token}"} if token else {}, payload, timeout_s)
    try:
        data = response.json()
        first = data["choices"][0]
        message = first["message"]
        text = message.get("content")
        if (first.get("finish_reason") not in (None, "stop") or message.get("tool_calls")
                or message.get("function_call") or not isinstance(text, str) or not text.strip()):
            raise ValueError
        counters = data.get("usage")
        usage = {k: counters[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                 if type(counters.get(k)) is int} if isinstance(counters, dict) else {}
    except (ValueError, AttributeError, IndexError, KeyError, TypeError):
        raise LlmError("整理模型 API 未返回完整的文本回复。") from None
    return {"text": text, "model": key, "provider": "custom_openai", "slug": slug, "effort": None,
            "seconds": round(time.monotonic() - start, 1), "usage": usage}


def _prepare_vertex_call(aion_dir, model_key, timeout_s):
    source = str(Path(__file__).resolve().parents[3] / "aion-chat")
    if source not in sys.path:
        sys.path.insert(0, source)
    from vertex_route import VERTEX_CREDENTIALS_PATH, VERTEX_MODELS, load_vertex_credentials, vertex_endpoint

    slug = dict(VERTEX_MODELS).get(model_key)
    if not slug:
        raise LlmError("选定的 Vertex 模型不在小家的模型列表里。")
    try:
        api_key = str(_read_json(aion_dir / "data" / "settings.json").get("vertex_key") or "").strip()
    except FileNotFoundError:
        api_key = ""
    except (OSError, ValueError, AttributeError):
        raise LlmError("无法读取小家的 Vertex 设置。") from None
    if not api_key and not VERTEX_CREDENTIALS_PATH.is_file():
        raise LlmError("没有找到小家配置的 Vertex 凭据。")

    def generate(prompt):
        start = time.monotonic()
        try:
            url, headers = vertex_endpoint(slug, api_key, lambda: load_vertex_credentials(VERTEX_CREDENTIALS_PATH))
        except Exception:
            raise LlmError("Vertex 认证失败，请检查小家已有的凭据和网络。") from None
        response = _post_model_json(url, headers, {"contents": [{"role": "user", "parts": [{"text": prompt}]}]}, timeout_s)
        try:
            data = response.json()
            candidate = data["candidates"][0]
            if candidate.get("finishReason") != "STOP":
                raise ValueError
            parts = candidate["content"]["parts"]
            if any("functionCall" in p for p in parts):
                raise ValueError
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            if not text.strip():
                raise ValueError
            counters = data.get("usageMetadata") or {}
            usage = {name: counters[field] for name, field in (
                ("prompt_tokens", "promptTokenCount"), ("completion_tokens", "candidatesTokenCount"),
                ("total_tokens", "totalTokenCount"),
            ) if type(counters.get(field)) is int}
        except (ValueError, AttributeError, IndexError, KeyError, TypeError):
            raise LlmError("Vertex 未返回完整的文本回复。") from None
        return {"text": text, "model": model_key, "provider": "vertex", "slug": slug, "effort": None,
                "seconds": round(time.monotonic() - start, 1), "usage": usage}

    return generate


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


def prepare_lumi_call(aion_dir: Path, workspace: Path, model_key: str, timeout_s: int = 660):
    """固定本次运行的线路；不给后一批重新选择服务商。"""
    if model_key.startswith("AGY ACP · 实验（"):
        catalog = _agy_catalog(aion_dir)
        acp, models = _load_acp(workspace)
        slug = models.get(model_key)
        if not slug or not any(isinstance(entry, dict) and entry.get("provider") == "antigravity_cli"
                               and entry.get("model") == slug for entry in catalog.values()):
            raise LlmError("当前模型不可用：没有在 AGY 目录中找到这个 ACP 模型。")
        return partial(call_acp, acp=acp, key=model_key, slug=slug, effort=reasoning_effort(aion_dir), timeout_s=timeout_s)
    api_model = _find_api_model(aion_dir, model_key)
    if api_model is not None:
        route, model = api_model
        return partial(call_api, key=model_key, route=route, model=model, timeout_s=timeout_s)
    if model_key.startswith("Vertex · "):
        return _prepare_vertex_call(aion_dir, model_key, timeout_s)
    slug = resolve_model(aion_dir, model_key, allow_override=False)
    return partial(call_agy, aion_dir=aion_dir, workspace=workspace, key=model_key, slug=slug, timeout_s=timeout_s)


def call_agy(prompt: str, aion_dir: Path, workspace: Path, key: str, slug: str, timeout_s: int) -> dict:
    agy = find_agy()
    if not agy:
        raise LlmError("未找到 agy 命令（官方 Antigravity CLI）")
    check_permissions()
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
    return {"text": text, "usage": usage, "model": key, "provider": "antigravity_cli", "slug": slug,
            "effort": effort, "seconds": round(time.time() - t0, 1)}
