"""将人格测试窗口的原子能力以结构化工具开放给维修室 Agent，复用维修室原生权限与方案审批机制。

权限边界：
- 只读查询类工具（模型/窗口列表/详情/聊天记录）在维修室讨论和执行阶段均可用。
- 写操作与消耗模型额度的自动试聊工具（创建/修改配置/复制/启动/控制自动代聊）
  必须复用维修室既有的「先出方案 → 用户审核确认 → 执行回合(writing=True)」审批边界。
- 通过本机主服务 HTTP 接口执行，确保与主进程内存中的自动代聊任务与前端实时同步。
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


def _tool_spec(name: str, description: str, properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": list(required) if required is not None else [],
            "additionalProperties": False,
        },
    }


READ_ONLY_TOOL_NAMES = frozenset({
    "persona_lab_list_personas_and_models",
    "persona_lab_list_windows",
    "persona_lab_get_window",
    "persona_lab_read_messages",
})

MUTATING_TOOL_NAMES = frozenset({
    "persona_lab_create_window",
    "persona_lab_update_config",
    "persona_lab_clone_window",
    "persona_lab_start_auto_chat",
    "persona_lab_control_auto_chat",
})

ALL_PERSONA_LAB_TOOL_NAMES = READ_ONLY_TOOL_NAMES | MUTATING_TOOL_NAMES

PERSONA_LAB_TOOLS: list[dict[str, Any]] = [
    _tool_spec(
        "persona_lab_list_personas_and_models",
        "查询人格测试窗口支持的人格列表、正式配置基线，以及可用模型和各模型实际支持的参数能力（只读）。",
        {},
    ),
    _tool_spec(
        "persona_lab_list_windows",
        "列出测试窗口及其模型、状态与消息数量。可按 persona_id（如 aion 或 connor）筛选（只读）。",
        {"persona_id": {"type": "string"}},
    ),
    _tool_spec(
        "persona_lab_get_window",
        "查看指定测试窗口的生效配置快照、自动试聊进度、状态及用量统计（只读）。",
        {"window_id": {"type": "string"}},
        required=["window_id"],
    ),
    _tool_spec(
        "persona_lab_read_messages",
        "分页读取指定测试窗口的完整聊天记录（含发言来源、召回记忆及已拦截工具请求）（只读）。",
        {
            "window_id": {"type": "string"},
            "offset": {"type": "integer", "minimum": 0},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200},
        },
        required=["window_id"],
    ),
    _tool_spec(
        "persona_lab_create_window",
        "创建一个人格测试窗口并保存生效配置快照。仅在用户确认方案后的执行阶段可用。",
        {
            "persona_id": {"type": "string"},
            "title": {"type": "string"},
            "config_overrides": {"type": "object"},
        },
        required=["persona_id"],
    ),
    _tool_spec(
        "persona_lab_update_config",
        "更新指定测试窗口的配置覆盖并刷新生效配置快照。仅在用户确认方案后的执行阶段可用。",
        {
            "window_id": {"type": "string"},
            "config_overrides": {"type": "object"},
        },
        required=["window_id", "config_overrides"],
    ),
    _tool_spec(
        "persona_lab_clone_window",
        "复制已有测试窗口的配置创建新的空白测试窗口（不复制聊天记录）。仅在用户确认方案后的执行阶段可用。",
        {
            "window_id": {"type": "string"},
            "title": {"type": "string"},
            "config_overrides": {"type": "object"},
        },
        required=["window_id"],
    ),
    _tool_spec(
        "persona_lab_start_auto_chat",
        "为指定测试窗口启动后台自由聊天自动试聊（支持代聊模型、风格提示词、聊天指导、第一条消息和轮数）。仅在用户确认方案后的执行阶段可用。",
        {
            "window_id": {"type": "string"},
            "agent_model_key": {"type": "string"},
            "agent_prompt": {"type": "string"},
            "guidance": {"type": "string"},
            "opening_message": {"type": "string"},
            "max_rounds": {"type": "integer", "minimum": 1, "maximum": 50},
            "append_rounds": {"type": "boolean"},
            "reasoning_effort": {"type": "string"},
            "temperature": {"type": "number"},
            "max_tokens": {"type": "integer"},
        },
        required=["window_id"],
    ),
    _tool_spec(
        "persona_lab_control_auto_chat",
        "控制指定测试窗口的自动试聊：action 取 pause / resume / stop；resume 时可传 additional_rounds 追加轮数。仅在用户确认方案后的执行阶段可用。",
        {
            "window_id": {"type": "string"},
            "action": {"type": "string", "enum": ["pause", "resume", "stop"]},
            "additional_rounds": {"type": "integer", "minimum": 1, "maximum": 50},
        },
        required=["window_id", "action"],
    ),
]


def _default_local_base_url() -> str:
    env_url = str(os.environ.get("AIONSHOME_LOCAL_BASE_URL") or "").strip().rstrip("/")
    if env_url:
        return env_url
    port = str(os.environ.get("AIONSHOME_PORT") or "8080").strip()
    return f"http://127.0.0.1:{port}"


def _http_call(method: str, path: str, payload: dict[str, Any] | None = None, *, base_url: str | None = None) -> dict[str, Any]:
    root = (base_url or _default_local_base_url()).rstrip("/")
    url = f"{root}{path}"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method.upper(),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Origin": root,
            "X-Repair-Request": "1",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(body).get("detail") or body
        except Exception:
            detail = body
        raise RuntimeError(f"主服务返回错误 ({exc.code}): {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"无法连接小家主服务 ({root})：{exc.reason}") from exc


def execute_persona_lab_tool(
    name: str,
    arguments: dict[str, Any],
    *,
    writing: bool,
    http_caller=None,
) -> dict[str, Any]:
    """执行维修室人格测试工具，强制检查维修室审批状态（writing）。"""
    if name not in ALL_PERSONA_LAB_TOOL_NAMES:
        raise ValueError(f"未知人格测试工具: {name}")
    if name in MUTATING_TOOL_NAMES and not writing:
        raise PermissionError(
            "创建/修改测试窗口或启动/控制自动试聊需要先在维修室向用户说明方案并获得确认（点击「开始」或明确同意后执行）。"
        )

    args = dict(arguments or {})
    caller = http_caller or _http_call

    if name == "persona_lab_list_personas_and_models":
        return caller("GET", "/api/persona-lab/personas", None)

    if name == "persona_lab_list_windows":
        pid = str(args.get("persona_id") or "").strip()
        qs = f"?persona_id={urllib.parse.quote(pid)}" if pid else ""
        return caller("GET", f"/api/persona-lab/windows{qs}", None)

    if name == "persona_lab_get_window":
        wid = urllib.parse.quote(str(args["window_id"]))
        return caller("GET", f"/api/persona-lab/windows/{wid}", None)

    if name == "persona_lab_read_messages":
        wid = urllib.parse.quote(str(args["window_id"]))
        offset = max(0, int(args.get("offset", 0)))
        limit = max(1, min(200, int(args.get("limit", 50))))
        return caller("GET", f"/api/persona-lab/windows/{wid}/messages?offset={offset}&limit={limit}", None)

    if name == "persona_lab_create_window":
        return caller(
            "POST",
            "/api/persona-lab/windows",
            {
                "persona_id": str(args["persona_id"]).strip(),
                "title": str(args.get("title") or "").strip(),
                "config_overrides": dict(args.get("config_overrides") or {}),
            },
        )

    if name == "persona_lab_update_config":
        wid = urllib.parse.quote(str(args["window_id"]))
        return caller(
            "PUT",
            f"/api/persona-lab/windows/{wid}/config",
            {"config_overrides": dict(args.get("config_overrides") or {})},
        )

    if name == "persona_lab_clone_window":
        wid = urllib.parse.quote(str(args["window_id"]))
        return caller(
            "POST",
            f"/api/persona-lab/windows/{wid}/clone",
            {
                "title": str(args.get("title") or "").strip(),
                "config_overrides": dict(args.get("config_overrides") or {}),
            },
        )

    if name == "persona_lab_start_auto_chat":
        wid = urllib.parse.quote(str(args["window_id"]))
        body = {k: v for k, v in args.items() if k != "window_id" and v is not None}
        return caller("POST", f"/api/persona-lab/windows/{wid}/auto-chat/start", body)

    if name == "persona_lab_control_auto_chat":
        wid = urllib.parse.quote(str(args["window_id"]))
        action = str(args.get("action") or "").strip().lower()
        if action not in ("pause", "resume", "stop"):
            raise ValueError("action 仅支持 pause / resume / stop")
        body = {}
        if action == "resume" and args.get("additional_rounds") is not None:
            body["additional_rounds"] = int(args["additional_rounds"])
        return caller("POST", f"/api/persona-lab/windows/{wid}/auto-chat/{action}", body)

    raise ValueError(f"未处理的工具: {name}")
