"""「寄往以后」模块能力声明与可替换宿主接口协议。

设计目标：
- 本包核心逻辑（domain / store / transfer / session_runner / campaign）仅依赖 Python 标准库，
  不 import 现役 AionsHome 的任何业务模块、路由或 Windows 专属路径。
- 未来迁入新小家时，只需按本文件协议实现一个新的宿主适配器即可完整接入。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol, runtime_checkable

MODULE_MANIFEST: dict[str, Any] = {
    "id": "future_letters",
    "name": "寄往以后",
    "version": "1.0.0",
    "kind": "artifact_module",
    "summary": "独立的时间胶囊与未来信匣：支持多情境隔离写信、四种拆封方式、应用层封存隔离与完整便携迁移。",
    "storage": {
        "database_file": "future_letters.db",
        "attachments_dir": "future_letters_attachments",
        "export_format": "future-letters-archive-v1",
    },
    "capabilities_provided": [
        "letter_seal_and_open",
        "isolated_writing_session",
        "writing_day_campaign",
        "portable_archive_export_import",
        "formal_chat_writing_intent_bridge",
        "on_demand_letter_audio",
    ],
    "host_ports_required": [
        "data_dir",
        "actor_profiles",
        "private_model_invoker",
        "readonly_context_explorer",
        "history_branch_reader",
        "on_demand_tts",
    ],
    "isolation_guarantees": [
        "sealed_body_never_returned_in_list_or_envelope",
        "random_unlock_time_hidden_until_available",
        "sealed_letter_immutable_at_db_and_api_layer",
        "writing_session_private_no_system_log_no_memory_write",
        "strict_model_lock_no_silent_fallback",
    ],
}


@dataclass(frozen=True)
class ContextBudget:
    """可配置的上下文预算（优先保留完整消息，避免激进短截断）。"""

    branch_total_chars: int = 24_000
    branch_single_message_max_chars: int = 8_000
    present_total_chars: int = 12_000
    tool_result_max_chars: int = 18_000
    session_max_chars: int = 160_000


@dataclass(frozen=True)
class ModelInvocationResult:
    """宿主执行一次私密模型调用后的真实回执（严格区分请求配置与上游实际确认身份）。"""

    text: str
    actual_model_key: str
    actual_provider: str = ""
    actual_model_id: str = ""
    confirmed_model_id: str = ""
    confirmed_provider: str = ""
    model_verification: str = "unreported"  # "verified" | "unreported" | "mismatch"
    persona_source: str = ""
    persona_config_sha256: str = ""
    usage: dict[str, Any] = field(default_factory=dict)
    private_isolated: bool = False
    ephemeral_session: bool = False


@dataclass(frozen=True)
class BranchExcerpt:
    """历史分支或随机回忆的标准只读快照（与具体宿主聊天表结构解耦）。"""

    persona_id: str
    source_type: str
    source_window_id: str
    source_window_title: str
    source_message_id: str
    source_message_created_at: float
    source_message_preview: str
    messages: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class FutureLettersHostAdapter(Protocol):
    """宿主需实现的最小可替换适配接口。"""

    def get_data_dir(self) -> Path:
        """返回模块持久化根目录（跨平台 Path，不得依赖 Windows 专属路径）。"""

    def list_actors(self) -> list[dict[str, Any]]:
        """返回可写信/收信的家庭成员列表（含 id / display_name / role / default_model_key）。"""

    def get_actor_display_name(self, actor_id: str) -> str:
        """解析成员当前显示名。"""

    def validate_locked_model(self, model_key: str) -> dict[str, Any]:
        """校验模型键并返回精确规格；未知、停用或不允许隔离调用时抛出 ValueError。"""

    def get_persona_context_baseline(
        self,
        actor_id: str,
        *,
        mode: str,
        model_key: str,
    ) -> dict[str, Any]:
        """读取该人格的基础人设、世界背景与来源标识（只读，不含密钥）。"""

    async def get_present_context_excerpt(self, actor_id: str, *, limit: int = 12) -> str:
        """仅用于「当下随笔」模式：读取近期真实聊天/活动只读摘要。"""

    async def extract_branch_excerpt(
        self,
        actor_id: str,
        source_window_id: str,
        source_message_id: str,
        *,
        history_limit: int = 24,
    ) -> BranchExcerpt:
        """用于「重访旧日」：截取固定历史对话快照。"""

    async def sample_random_memory_excerpt(
        self,
        actor_id: str,
        *,
        exclude_window_ids: set[str] | None = None,
        history_limit: int = 20,
    ) -> BranchExcerpt | None:
        """用于「随机回忆」：按时间分层均匀随机抽样一段历史对话。"""

    async def explore_readonly_tool(
        self,
        actor_id: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        """执行受控只读探索工具（记忆/房间笔记/生活日记等），严禁任何写入副作用。"""

    async def invoke_locked_private_model(
        self,
        *,
        actor_id: str,
        messages: list[dict[str, Any]],
        locked_model_key: str,
        reasoning_effort: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        cancel_checker: Callable[[], bool] | None = None,
    ) -> ModelInvocationResult:
        """在私密隔离上下文中调用严格锁定的模型；失败或模型漂移必须抛异常，绝不静默切换。"""

    async def synthesize_letter_audio(
        self,
        *,
        actor_id: str,
        kind: str,
        text: str,
        output_path: Path,
    ) -> dict[str, Any]:
        """按需合成已拆封信件的全文朗读（body）或专属语音留言（voice_note）MP3 到 output_path。"""


def get_module_manifest() -> dict[str, Any]:
    """返回模块能力声明副本。"""
    return dict(MODULE_MANIFEST)
