"""Official agy subprocess transport and a minimal companion profile."""

import asyncio
import io
import json
import os
import re
import shutil
import shlex
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse


AGENT_NAME = 'home-companion'
VISION_AGENT_NAME = 'home-companion-vision'
from config import DATA_DIR; CHAT_WORKSPACE = DATA_DIR / 'antigravity-login'
from system_logs import build_tool_execution, current_log_id, record_tool_execution, update_runtime_info
PROFILE_SOURCE = Path(__file__).parent / 'prompts' / 'antigravity_companion.md'
VISION_PROFILE_SOURCE = PROFILE_SOURCE.with_name('antigravity_companion_vision.md')
CLI_SETTINGS = Path.home() / '.gemini' / 'antigravity-cli' / 'settings.json'
CHAT_DENIALS = ('write_file(*)', 'command(*)', 'unsandboxed(*)', 'mcp(*)', 'execute_url(*)')
_requests = asyncio.Semaphore(1)
_catalog_lock = asyncio.Lock()
_catalog = []
_catalog_time = 0.0
_catalog_fail_time = 0.0
_CATALOG_TTL_SECONDS = 300.0
_CATALOG_FAILURE_COOLDOWN_SECONDS = 60.0
_ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')


class AntigravityError(RuntimeError):
    pass


def require_chat_permissions(settings_path=CLI_SETTINGS):
    """Refuse to launch unless agy's official policy forbids modifying host files."""
    try:
        settings = json.loads(Path(settings_path).read_text(encoding='utf-8-sig'))
        permissions = settings.get('permissions') if isinstance(settings, dict) else None
        denied = permissions.get('deny', []) if isinstance(permissions, dict) else []
        # agy omits request-review when saving because it is the default preset.
        if (settings.get('toolPermission') or 'request-review') in {'strict', 'request-review'} and isinstance(denied, list) and all(
            rule in denied for rule in CHAT_DENIALS
        ):
            return
    except (OSError, ValueError, AttributeError):
        pass
    raise AntigravityError('AGY 禁写/禁执行权限配置缺失，已停止调用；请恢复官方 CLI settings.json 中的审查权限与拒绝规则')


def find_binary():
    binary = shutil.which('agy') or shutil.which('agy.exe')
    if binary:
        return binary
    local = os.environ.get('LOCALAPPDATA')
    candidate = Path(local) / 'agy/bin/agy.exe' if local else None
    return str(candidate) if candidate and candidate.is_file() else None


def prepare_chat_workspace(workspace=CHAT_WORKSPACE, *, vision=False):
    workspace = Path(workspace)
    source = VISION_PROFILE_SOURCE if vision else PROFILE_SOURCE
    agent = VISION_AGENT_NAME if vision else AGENT_NAME
    text = source.read_text(encoding='utf-8')
    if vision:
        hook_source = (workspace / '.agents/hooks.json').resolve().as_posix().replace("'", "''")
        text = text.replace('hooks: [home-image-reader]', "hooks: ['" + hook_source + "']")
    target = workspace / '.agents' / 'agents' / f'{agent}.md'
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.is_file() or target.read_text(encoding='utf-8') != text:
        target.write_text(text, encoding='utf-8')
    if vision:
        hook_path = workspace / '.agents' / 'hooks.json'
        command_parts = [sys.executable, str(Path(__file__).with_name('antigravity_image_hook.py').resolve()),
                         str((workspace / '.agents/image-input.json').resolve())]
        if os.name == 'nt':
            command = subprocess.list2cmdline(command_parts)
        else:
            command = shlex.join(command_parts)
        hooks = json.loads(hook_path.read_text(encoding='utf-8')) if hook_path.exists() else {}
        hooks['home-image-reader'] = {'PreToolUse': [{'matcher': '*', 'hooks': [
            {'type': 'command', 'command': command, 'timeout': 10},
        ]}]}
        hook_path.write_text(json.dumps(hooks, ensure_ascii=False, indent=2), encoding='utf-8')
    return workspace


def build_chat_command(binary, model, timeout='10m', *, agent=AGENT_NAME, effort=None):
    command = [binary, '--agent', agent,
               '--input-format', 'stream-json', '--output-format', 'stream-json',
               '--disable-slash-commands', '--print-timeout', timeout]
    if model:
        command += ['--model', model]
    if effort and str(effort).strip().lower() in {'low', 'medium', 'high', 'xhigh', 'max'}:
        effort_val = str(effort).strip().lower()
        if not (model and re.search(r'-(low|medium|high|xhigh|max)$', str(model).strip().lower())):
            command += ['--effort', effort_val]
    return command


def _timeout_seconds(value):
    match = re.fullmatch(r'(\d+)(ms|s|m|h)?', value)
    if not match:
        return 600
    return max(1, int(match[1]) * {'ms': .001, 's': 1, 'm': 60, 'h': 3600, None: 1}[match[2]])


def _process_options():
    return {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}


def _is_proxy_reachable(proxy_url: str, timeout: float = 0.2) -> bool:
    """Return False when a loopback proxy URL points to a closed local port."""
    try:
        parsed = urlparse(str(proxy_url or '').strip())
        host = (parsed.hostname or '').strip().lower()
        port = parsed.port
    except ValueError:
        return True
    if host not in {'127.0.0.1', 'localhost', '::1'} or not port:
        return True
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _cli_env():
    env = {**os.environ, 'NO_COLOR': '1'}
    proxy_keys = ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy')
    proxy = env.get('AION_AGY_PROXY', '').strip()
    if proxy and _is_proxy_reachable(proxy):
        for key in proxy_keys:
            env[key] = proxy
    else:
        for key in proxy_keys:
            existing = env.get(key, '').strip()
            if existing and not _is_proxy_reachable(existing):
                env.pop(key, None)
    return env


def catalog_needs_refresh(ttl: float = 300.0) -> bool:
    return not _catalog or (time.monotonic() - _catalog_time >= ttl)


def parse_model_catalog(text):
    """Read model slugs from the official catalog, without inventing model IDs."""
    text = _ANSI.sub('', text)
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    result = []
    if isinstance(data, (dict, list)):
        rows = data.get('models', []) if isinstance(data, dict) else data
        for row in rows:
            if not isinstance(row, dict) or row.get('available') is False:
                continue
            slug = row.get('slug') or row.get('id') or row.get('model')
            if isinstance(slug, str) and slug.strip():
                result.append({'model': slug.strip(), 'name': row.get('name') or row.get('label') or row.get('display_name') or slug})
    else:
        # agy models prints a human-readable slug/name table.
        for line in text.splitlines():
            line = line.strip().strip('│|').strip()
            match = re.match(r'^([a-z][a-z0-9._/-]*-[a-z0-9._/-]+)\s+(.+)$', line)
            if match:
                result.append({'model': match[1], 'name': match[2].strip().strip('│|').strip()})
                continue
            match = re.match(r'^(.+?)\s{2,}([a-z][a-z0-9._/-]*-[a-z0-9._/-]+)\s*$', line)
            if match:
                result.append({'model': match[2], 'name': match[1].strip().strip('│|').strip()})
    return list({row['model']: row for row in result}.values())


async def discover_models(force=False):
    global _catalog, _catalog_time, _catalog_fail_time
    async with _catalog_lock:
        now = time.monotonic()
        if not force:
            if _catalog_time > 0 and (now - _catalog_time) < _CATALOG_TTL_SECONDS:
                return list(_catalog)
            if _catalog_fail_time > 0 and (now - _catalog_fail_time) < _CATALOG_FAILURE_COOLDOWN_SECONDS:
                # 冷却期不返回可能已过期的旧 catalog，交由上层走不映射的保守路径
                return []
        binary = find_binary()
        if not binary:
            return []
        try:
            process = await asyncio.create_subprocess_exec(
                binary, 'models', stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                env=_cli_env(), **_process_options(),
            )
            try:
                stdout, stderr = await asyncio.wait_for(process.communicate(), 30)
                if process.returncode:
                    raise AntigravityError(stderr.decode('utf-8', errors='replace')[-1000:] or '无法读取 AGY 模型列表')
                rows = parse_model_catalog(stdout.decode('utf-8', errors='replace'))
                if not rows:
                    raise AntigravityError('AGY 未返回可识别的模型列表，请先完成官方 CLI 登录')
                _catalog = rows
                _catalog_time = time.monotonic()
                _catalog_fail_time = 0.0
                return list(rows)
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
        except (AntigravityError, TimeoutError, OSError):
            _catalog_fail_time = time.monotonic()
            raise


async def _read_stderr(reader, buffer: list | None = None):
    tail = b''
    while chunk := await reader.read(4096):
        tail = (tail + chunk)[-16384:]
        if buffer is not None:
            buffer.append(tail.decode('utf-8', errors='replace'))
    return tail.decode('utf-8', errors='replace').strip()


# AGY 的 stderr 里混着大量与本次失败无关的噪音（git watcher、遥测、缓存刷新）。
# 无脑取尾部会把真正的错误行挤出窗口，只剩半截 URL，看不出原因。
# 这里按优先级挑出真正说明问题的那一行。
_ERROR_LINE_PATTERNS = (
    re.compile(r"eligibility check failed", re.I),
    re.compile(r"Validation failed", re.I),
    re.compile(r"not logged into Antigravity", re.I),
    re.compile(r"error getting token source", re.I),
    re.compile(r"^\s*Error:\s*(.+)$", re.I),
    re.compile(r"Permission denied", re.I),
    re.compile(r"quota", re.I),
    re.compile(r"rate limit", re.I),
    re.compile(r"401|403|429", re.I),
)

# AGY 的日志行首带时间戳和源码位置，展示给用户时去掉。
# 形如：E1110 16:44:16.687869       1 printmode.go:297] Print mode: ...
_LOG_LINE_PREFIX = re.compile(
    r"^[EIWF]\d{4}\s+[\d:.]+\s+\d+\s+[\w./:]+]\s*"
)


def _clean_log_line(line: str) -> str:
    """去掉 AGY 日志行首的时间戳与源码位置。"""
    return _LOG_LINE_PREFIX.sub("", str(line or "").strip()).strip()


def extract_error_line(stderr: str) -> str:
    """从 AGY 的 stderr 里挑出最能说明失败原因的一行。

    stderr 里的错误常常被后面一堆 git watcher / 遥测噪音顶掉，直接取尾部会
    只剩下半截 URL（例如 ``Get "": EOF``），看不出到底哪里出的问题。
    这里按已知错误模式逐条匹配，取第一条命中的完整行；都没命中时退回尾部。
    """
    text = str(stderr or "").strip()
    if not text:
        return ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for pattern in _ERROR_LINE_PATTERNS:
        for line in lines:
            if pattern.search(line):
                return _clean_log_line(line)
    # 没命中已知模式：取最后一条看起来像错误的信息行
    for line in reversed(lines):
        if "error" in line.lower() or "failed" in line.lower():
            return _clean_log_line(line)
    return _clean_log_line(lines[-1]) if lines else ""


def _merge_cli_error(cli_error, stderr_buffer) -> str:
    """合并 CLI 自报的 error 与 stderr 里的关键行。

    CLI 在 result 事件里给的 error 往往只有半截（URL 被截断成 ``Get "": EOF``），
    真正的原因在 stderr 里。两者信息重复时以更完整的那份为准。
    """
    primary = str(cli_error or "").strip()
    stderr_text = ""
    if stderr_buffer:
        stderr_text = str(stderr_buffer[-1] if stderr_buffer else "").strip()
    detail = extract_error_line(stderr_text)
    if not detail:
        merged = primary
    elif not primary:
        merged = detail
    elif len(detail) >= len(primary):
        # stderr 的那行通常含完整 URL，CLI 的 error 是它的截断版——直接用更完整的
        merged = detail
    else:
        merged = f"{primary} | {detail}"
    if "not recognized as a known model" in merged.lower() and "拉取模型目录" not in merged:
        merged += "（通常因 agy 启动时联网拉取模型目录超时或代理不可达导致，请检查网络/代理后重试）"
    return merged


def _resolve_agent_path(raw, workspace) -> str:
    """把 AGY 报上来的路径解析成可比较的绝对路径。

    AGY 进程的工作目录是 AGY 工作区，它给的相对路径要按工作区解析；
    直接 Path(path).resolve() 会落到服务进程自己的 cwd，永远对不上暂存附件。
    """
    candidate = Path(str(raw))
    if not candidate.is_absolute():
        candidate = Path(workspace) / candidate
    return os.path.normcase(str(candidate.resolve()))


def _stage_image(source, target):
    """Decode attachments before sending; salvage JPEGs missing their end marker."""
    from PIL import Image

    data = source.read_bytes()
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format == 'JPEG' and not data.endswith(b'\xff\xd9'):
                # Some decoders accept a missing EOI while Gemini rejects it.
                # Re-encode only the staged copy; missing pixels cannot be restored.
                with Image.open(io.BytesIO(data + b'\xff\xd9')) as recovered:
                    recovered.load()
                    target = target.with_suffix('.png')
                    if recovered.mode == 'CMYK':
                        recovered = recovered.convert('RGB')
                    recovered.save(target, format='PNG')
                    return target
            image.load()  # JPEG verify() only checks headers, not the pixel stream.
    except OSError as error:
        raise AntigravityError('图片文件无法完整解码，请重新上传图片') from error
    target.write_bytes(data)
    return target


async def stream_chat(binary, prompt, model, workspace=CHAT_WORKSPACE, timeout='10m', *, image_paths=(), audio_paths=(), effort=None):
    """Stage attachments in the sole read-allowed directory for this turn."""
    from config import antigravity_model_supports_audio

    audio_paths = audio_paths if antigravity_model_supports_audio(model) else ()
    workspace = Path(workspace)
    images_directory = workspace / 'images'
    require_chat_permissions()
    prepare_chat_workspace(workspace, vision=bool(image_paths or audio_paths))
    if not image_paths and not audio_paths:
        async for event in _stream_chat(binary, prompt, model, workspace, timeout, effort=effort):
            yield event
        return
    images_directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='turn-', dir=images_directory) as directory:
        staged = []
        for index, path in enumerate(image_paths, 1):
            source = Path(path)
            target = Path(directory) / f'image-{index}{source.suffix.lower()}'
            target = _stage_image(source, target)
            staged.append(str(target.resolve()))
        attachment_list = '\n'.join(f'图片{index}：{path}' for index, path in enumerate(staged, 1))
        for index, path in enumerate(audio_paths, 1):
            source = Path(path)
            target = Path(directory) / f'audio-{index}{source.suffix.lower()}'
            shutil.copyfile(source, target)
            staged.append(str(target.resolve()))
            attachment_list += f'\n音频{index}：{target.resolve()}'
        attachment_header = (
            'The user supplied these image/audio attachments. '
            'Use view_file to inspect these attachments before answering; do not read other files. '
            'Listen to the original audio, including tone and non-speech sounds; transcription is only a reference. '
            'Do not include internal file paths or file links in your reply.\n'
            + attachment_list
        )
        if prompt.startswith('[System Instruction]\n'):
            prompt = '[System Instruction]\n' + attachment_header + '\n\n' + prompt[len('[System Instruction]\n'):]
        else:
            prompt = '[System Instruction]\n' + attachment_header + '\n\n' + prompt
        async for event in _stream_chat(binary, prompt, model, workspace, timeout,
                                       agent=VISION_AGENT_NAME, attachment_paths=tuple(staged), effort=effort):
            yield event


async def _stream_chat(binary, prompt, model, workspace, timeout, *, agent=AGENT_NAME, attachment_paths=(), effort=None):
    """Yield visible deltas and usage; never recover replies from private databases."""
    from generation_control import own_process, terminate_process_tree

    async with _requests:
        image_manifest = Path(workspace) / '.agents/image-input.json'
        process = None
        stderr_task = None
        stderr_buffer: list[str] = []
        visible = ''
        final = None
        initialized = False
        try:
            if attachment_paths:
                image_manifest.write_text(json.dumps(attachment_paths, ensure_ascii=False), encoding='utf-8')
            from system_logs import record_cli_prompt
            await record_cli_prompt(prompt, instructions_file=Path(workspace) / '.agents' / 'agents' / f'{agent}.md')
            process = own_process(await asyncio.create_subprocess_exec(
                *build_chat_command(binary, model, timeout, agent=agent, effort=effort), cwd=str(workspace),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, limit=8 * 1024 * 1024,
                env=_cli_env(), **_process_options(),
            ))
            stderr_task = asyncio.create_task(_read_stderr(process.stderr, stderr_buffer))
            async with asyncio.timeout(_timeout_seconds(timeout) + 30):
                payload = {'event': 'user', 'message': {'content': prompt}}
                try:
                    process.stdin.write((json.dumps(payload, ensure_ascii=False) + '\n').encode('utf-8'))
                    await process.stdin.drain()
                    process.stdin.close()
                    await process.stdin.wait_closed()
                    async for line in process.stdout:
                        if not line.strip():
                            continue
                        try:
                            event = json.loads(line)
                        except ValueError as exc:
                            raise AntigravityError('AGY 输出不是官方 stream-json 格式，请检查版本和登录状态') from exc
                        kind = event.get('event')
                        if kind == 'init':
                            config = event.get('init', {})
                            if config.get('agent') != agent:
                                raise AntigravityError('AGY 陪伴配置未生效，已停止本次调用')
                            initialized = True
                            if current_log_id():
                                init_updates = {
                                    "response_model": config.get("model"),
                                    "model_version": config.get("model_version") or config.get("version"),
                                    "environment": {"agent": config.get("agent"), "init_id": config.get("session_id") or config.get("conversation_id")},
                                }
                                update_runtime_info({k: v for k, v in init_updates.items() if v})
                            # 1.2.16 advertises the global tool registry here, even with
                            # excludeDefaultComponents enabled; it is not the agent's toolset.
                            yield {'kind': 'activity'}
                        elif kind == 'step_update':
                            step = event.get('step_update', {})
                            if step.get('subagent_info'):
                                if current_log_id():
                                    record_tool_execution(build_tool_execution(
                                        call_id=step.get("step_id") or None,
                                        mechanism="cli_native",
                                        tool_name=step.get("tool_name") or "subagent",
                                        raw_command=step,
                                        parsed_action="blocked_subagent_tool",
                                        arguments=step.get("subagent_info"),
                                        status="error",
                                        error="AGY 陪伴模式出现原生工具调用，已停止：" + step.get('tool_name', 'unknown'),
                                    ))
                                raise AntigravityError('AGY 陪伴模式出现原生工具调用，已停止：' + step.get('tool_name', 'unknown'))
                            if step.get('step_type') == 'tool' or step.get('tool_info'):
                                info = step.get('tool_info') or {}
                                name = step.get('tool_name') or info.get('name')
                                params = info.get('parameters') or {}
                                path = params.get('AbsolutePath') or params.get('Path') or params.get('path') or params.get('file_path') or ''
                                allowed = {_resolve_agent_path(item, workspace) for item in attachment_paths}
                                authorized = bool(name in ('view_file', 'read_file') and path and _resolve_agent_path(path, workspace) in allowed)
                                if not authorized:
                                    err_msg = 'AGY 陪伴模式出现未授权的原生工具调用，已停止：' + (name or 'unknown')
                                    if current_log_id():
                                        record_tool_execution(build_tool_execution(
                                            call_id=step.get("step_id") or info.get("call_id"),
                                            mechanism="cli_native",
                                            tool_name=name or "unknown",
                                            raw_command=step,
                                            parsed_action=name or "unknown",
                                            arguments=params,
                                            status="error",
                                            error=err_msg,
                                        ))
                                    raise AntigravityError(err_msg)
                                if info.get('error'):
                                    err_msg = 'AGY 附件读取失败：' + str(info['error'].get('message', info['error']))
                                    if current_log_id():
                                        record_tool_execution(build_tool_execution(
                                            call_id=step.get("step_id") or info.get("call_id"),
                                            mechanism="cli_native",
                                            tool_name=name or "unknown",
                                            raw_command=step,
                                            parsed_action=name or "unknown",
                                            arguments=params,
                                            status="error",
                                            error=err_msg,
                                        ))
                                    raise AntigravityError(err_msg)
                                if current_log_id():
                                    record_tool_execution(build_tool_execution(
                                        call_id=step.get("step_id") or info.get("call_id"),
                                        mechanism="cli_native",
                                        tool_name=name or "unknown",
                                        raw_command=step,
                                        parsed_action=name or "unknown",
                                        arguments=params,
                                        result=f"authorized attachment read: {path}",
                                        status="success",
                                    ))
                                yield {'kind': 'activity'}
                                continue
                            if step.get('step_type') == 'agent_response' and initialized:
                                text = step.get('text_delta') or ''
                                if text:
                                    visible += text
                                    yield {'kind': 'text', 'text': text}
                                else:
                                    yield {'kind': 'activity'}
                            else:
                                yield {'kind': 'activity'}
                        elif kind == 'result':
                            final = event.get('result', {})
                            if final.get('status') != 'SUCCESS':
                                # CLI 自己在 result 里给的 error 常常只有半截（URL 被截断），
                                # 完整原因在 stderr 里。两者合并，让报错能看出到底哪里出问题。
                                raise AntigravityError(
                                    _merge_cli_error(final.get('error'), stderr_buffer)
                                    or f"AGY 调用结束：{final.get('status', 'UNKNOWN')}"
                                )
                            if not initialized:
                                raise AntigravityError('AGY 缺少初始化事件，无法确认陪伴模式')
                            response = final.get('response') or ''
                            if response.startswith(visible):
                                tail = response[len(visible):]
                                if tail:
                                    visible += tail
                                    yield {'kind': 'text', 'text': tail}
                            elif response != visible:
                                raise AntigravityError('AGY 流式正文与最终回复不一致')
                            if not visible:
                                raise AntigravityError('AGY 未收到完整回复，请检查登录、额度和网络')
                            # The official result completes this turn. CLI shutdown and
                            # pipe EOF may lag behind; cleanup below owns the process.
                            yield {'kind': 'completed', 'usage': final.get('usage', {}),
                                   'conversation_id': final.get('conversation_id', '')}
                            return
                except (BrokenPipeError, OSError):
                    pass
                await process.wait()
                stderr = await stderr_task
                if process.returncode or final is None or not visible:
                    detail = extract_error_line(stderr)
                    raise AntigravityError(
                        detail or 'AGY 未收到完整回复，请检查登录、额度和网络'
                    )
        except TimeoutError as exc:
            raise AntigravityError('AGY 回复超时，请稍后重试') from exc
        finally:
            try:
                if process is not None:
                    await terminate_process_tree(process)
            finally:
                if attachment_paths:
                    image_manifest.unlink(missing_ok=True)
                if stderr_task is not None:
                    if not stderr_task.done():
                        stderr_task.cancel()
                    await asyncio.gather(stderr_task, return_exceptions=True)
