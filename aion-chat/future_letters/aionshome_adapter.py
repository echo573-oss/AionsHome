"""现役 AionsHome 宿主适配器（唯一耦合现役小家模块的薄边界层）。

职责：
- 复用 chat_branching（7d662a9）实现「重访旧日」与时间分层「随机回忆」，并注册 target_type="future_letter"。
- 复用 persona_lab_core / persona_lab_adapters 只读获取正常人格基线与模型能力（不耦合 persona_lab_* 表）。
- 复用 system_logs.private_model_call() + ai_providers.stream_ai() 实现零日志/零热会话/严格模型锁定调用。
- 复用 active_memory_search / rooms / life_diary 提供受角色权限约束的只读探索工具。
"""
from __future__ import annotations

import asyncio
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import aiosqlite

import config
from ai_providers import CLI_STATUS_PREFIX, StreamActivity, stream_ai
from chat_branching import (
    BranchSnapshot,
    BranchTargetAdapter,
    extract_branch_snapshot,
    register_branch_target,
)
from config import MODELS, is_model_deprecated, load_worldbook, resolve_model_key
from context_blocks import build_persona_prefix
from context_builder import fetch_merged_timeline, render_merged_timeline
from database import get_db
from system_logs import is_private_model_call, private_model_call

from .campaign import WritingCampaignManager
from .manifest import BranchExcerpt, ModelInvocationResult
from .session_runner import ModelLockError
from .store import FutureLettersStore


class AionsHomeFutureLettersHost:
    """现役 AionsHome 的 FutureLettersHostAdapter 实现。"""

    def get_data_dir(self) -> Path:
        return Path(config.DATA_DIR)

    def _worldbook(self) -> dict[str, Any]:
        try:
            return dict(load_worldbook() or {})
        except Exception:
            return {}

    def list_actors(self) -> list[dict[str, Any]]:
        import persona_lab_adapters  # noqa: F401
        from persona_lab_core import get_persona_adapter

        wb = self._worldbook()
        user_name = str(wb.get("user_name") or "我").strip() or "我"
        actors: list[dict[str, Any]] = [
            {
                "id": "user",
                "display_name": user_name,
                "role": "human",
                "can_ai_write": False,
                "default_model_key": "",
            }
        ]
        for pid in ("aion", "connor"):
            try:
                adapter = get_persona_adapter(pid)
                formal = adapter.get_formal_config()
                actors.append({
                    "id": pid,
                    "display_name": adapter.get_display_name(),
                    "role": "persona",
                    "can_ai_write": True,
                    "default_model_key": str(formal.get("model_key") or ""),
                })
            except Exception:
                continue
        return actors

    def get_actor_display_name(self, actor_id: str) -> str:
        aid = str(actor_id or "").strip().lower()
        if aid == "all":
            return "未来的大家"
        for item in self.list_actors():
            if item["id"] == aid:
                return str(item["display_name"])
        return actor_id

    def list_available_models(self) -> list[dict[str, Any]]:
        from persona_lab_core import list_lab_models

        return [m for m in list_lab_models() if m.get("allowed_in_lab")]

    def validate_locked_model(self, model_key: str) -> dict[str, Any]:
        """严格校验锁定模型：绝不回退到无关默认模型，停用或未审计线路直接拒绝。"""
        from persona_lab_core import get_model_lab_capabilities

        raw = str(model_key or "").strip()
        if not raw:
            raise ValueError("必须明确指定锁定模型")
        caps = get_model_lab_capabilities(raw)
        if not caps.get("allowed_in_lab"):
            raise ValueError(caps.get("disabled_reason") or f"模型 {raw} 不允许用于隔离写信")
        resolved = str(caps.get("resolved_key") or caps.get("model_key") or raw)
        if resolved not in MODELS:
            raise ValueError(f"模型 {raw} 不存在于当前模型表")
        if is_model_deprecated(resolved):
            raise ValueError(f"模型 {resolved} 已停用")
        # 再做一次 resolve_model_key 核对，防止 stream_ai 内部发生意外改写
        if resolve_model_key(resolved) != resolved:
            raise ValueError(f"模型 {resolved} 解析结果漂移，已拒绝调用")
        return {
            "model_key": resolved,
            "name": str(caps.get("name") or resolved),
            "provider": str(caps.get("provider") or ""),
            "model_id": str(caps.get("model_id") or ""),
            "supports": dict(caps.get("supports") or {}),
        }

    def get_persona_context_baseline(
        self,
        actor_id: str,
        *,
        mode: str,
        model_key: str,
    ) -> dict[str, Any]:
        import persona_lab_adapters  # noqa: F401
        from config import load_codex_custom_instructions
        from persona_lab_core import get_persona_adapter

        pid = str(actor_id or "").strip().lower()
        adapter = get_persona_adapter(pid)
        formal = adapter.get_formal_config()
        wb = self._worldbook()
        ai_name = adapter.get_display_name()
        user_name = str(wb.get("user_name") or "用户").strip() or "用户"
        persona_text = str(formal.get("persona_text") or "")

        if pid == "aion":
            system_messages = build_persona_prefix(
                wb,
                persona_title=f"[系统设定 - {ai_name}人设]",
                user_title=f"[系统设定 - {user_name}信息]",
                codex_instructions=load_codex_custom_instructions(),
                persona_text=persona_text,
            )
            persona_source = "worldbook:ai_persona"
        else:
            system_messages = build_persona_prefix(
                wb,
                persona_title=f"[系统设定 - {ai_name}人设]",
                user_title=f"[系统设定 - {user_name}信息]",
                persona_text=persona_text,
                include_system_prompt=False,
            )
            persona_source = f"chatroom:{pid}_persona"

        return {
            "actor_id": pid,
            "display_name": ai_name,
            "persona_source": persona_source,
            "system_messages": system_messages,
            "formal_model_key": str(formal.get("model_key") or ""),
            "mode": mode,
            "model_key": model_key,
        }

    async def get_present_context_excerpt(self, actor_id: str, *, limit: int = 12) -> str:
        pid = str(actor_id or "").strip().lower()
        if pid not in ("aion", "connor"):
            return ""
        merged = await fetch_merged_timeline(
            pid,
            max(4, min(20, int(limit or 12))),
            include_group=True,
            include_peer_dm=False,
        )
        if not merged:
            return ""
        rendered = render_merged_timeline(
            merged,
            pid,
            include_image_attachments=False,
            include_note=False,
        )
        lines: list[str] = []
        for item in rendered[-limit:]:
            sender = item.get("_timeline_sender") or item.get("role") or ""
            text = str(item.get("content") or "").strip()
            if text:
                lines.append(f"- [{sender}] {text[:320]}")
        return "\n".join(lines)

    async def extract_branch_excerpt(
        self,
        actor_id: str,
        source_window_id: str,
        source_message_id: str,
        *,
        history_limit: int = 24,
    ) -> BranchExcerpt:
        snap = await extract_branch_snapshot(
            actor_id,
            source_window_id,
            source_message_id,
            history_limit=history_limit,
        )
        return _snapshot_to_excerpt(snap)

    async def sample_random_memory_excerpt(
        self,
        actor_id: str,
        *,
        exclude_window_ids: set[str] | None = None,
        history_limit: int = 20,
    ) -> BranchExcerpt | None:
        """跨时间分层均匀随机抽样（先均匀抽年月桶，再抽窗口与锚点），避免偏向近期或高频日期。"""
        pid = str(actor_id or "").strip().lower()
        if pid not in ("aion", "connor"):
            return None
        excluded = set(exclude_window_ids or set())

        async with get_db() as db:
            db.row_factory = aiosqlite.Row
            if pid == "aion":
                cur = await db.execute(
                    """
                    SELECT m.conv_id AS window_id, m.id AS message_id, m.created_at
                    FROM messages m
                    JOIN conversations c ON c.id = m.conv_id
                    WHERE m.role IN ('user', 'assistant') AND length(trim(COALESCE(m.content, ''))) > 0
                    """
                )
            else:
                cur = await db.execute(
                    """
                    SELECT m.room_id AS window_id, m.id AS message_id, m.created_at
                    FROM chatroom_messages m
                    JOIN chatroom_rooms r ON r.id = m.room_id
                    WHERE r.type = 'connor_1v1'
                      AND m.sender IN ('user', 'connor')
                      AND length(trim(COALESCE(m.content, ''))) > 0
                    """
                )
            rows = await cur.fetchall()

        if not rows:
            return None

        # 按 YYYY-MM 分层装桶，桶内再按 window_id 分组
        buckets: dict[str, dict[str, list[str]]] = {}
        for r in rows:
            ts = float(r["created_at"] or 0.0)
            month_key = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m") if ts > 0 else "unknown"
            wid = str(r["window_id"])
            mid = str(r["message_id"])
            buckets.setdefault(month_key, {}).setdefault(wid, []).append(mid)

        # 优先使用含未抽过窗口的月份桶
        preferred_months = [
            mk for mk, wmap in buckets.items() if any(wid not in excluded for wid in wmap)
        ]
        month_pool = preferred_months or list(buckets.keys())
        chosen_month = month_pool[secrets.randbelow(len(month_pool))]
        win_map = buckets[chosen_month]
        preferred_wins = [wid for wid in win_map if wid not in excluded]
        win_pool = preferred_wins or list(win_map.keys())
        chosen_win = win_pool[secrets.randbelow(len(win_pool))]
        msg_ids = win_map[chosen_win]
        chosen_msg = msg_ids[secrets.randbelow(len(msg_ids))]

        snap = await extract_branch_snapshot(
            pid,
            chosen_win,
            chosen_msg,
            history_limit=history_limit,
        )
        return _snapshot_to_excerpt(snap)

    async def explore_readonly_tool(
        self,
        actor_id: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        pid = str(actor_id or "").strip().lower()
        args = arguments if isinstance(arguments, dict) else {}

        if tool_name == "search_memory":
            from active_memory_search import MemorySearchRequest, search_actor_memories

            if pid not in ("aion", "connor"):
                return {"ok": False, "error": "当前成员无独立记忆库"}
            query = str(args.get("query") or "").strip()[:80]
            if not query:
                return {"ok": False, "error": "query 不能为空"}
            mode = str(args.get("mode") or "relevant").strip().lower()
            if mode not in ("relevant", "latest", "earliest"):
                mode = "relevant"
            req = MemorySearchRequest(
                query=query,
                mode=mode,  # type: ignore[arg-type]
                date_text=str(args.get("date") or "").strip(),
                range_text=str(args.get("range") or "").strip(),
                include_detail=bool(args.get("detail", False)),
                history=bool(args.get("history", False)),
                source_id=str(args.get("open") or "").strip()[:160],
                study=bool(args.get("study", False)),
            )
            results = await search_actor_memories(pid, [req], study_audience=(pid,))
            return {
                "ok": True,
                "count": len(results),
                "items": [
                    {
                        "id": r.memory_id,
                        "store": r.store,
                        "content": str(r.content or "")[:400],
                        "occurred_at": r.occurred_at,
                        "sources": [str(s)[:240] for s in (r.sources or [])[:2]],
                    }
                    for r in results[:8]
                ],
            }

        if tool_name == "list_room_notes":
            from rooms import list_room_notes

            data = await list_room_notes(pid, viewer_id=pid)
            notes = data.get("notes") if isinstance(data, dict) else []
            return {
                "ok": True,
                "notes": [
                    {
                        "id": n.get("id"),
                        "title": n.get("title") or "",
                        "mood": n.get("mood") or "",
                        "status": n.get("status") or "",
                        "created_at": n.get("created_at"),
                    }
                    for n in (notes or [])[:25]
                ],
            }

        if tool_name == "read_room_note":
            from rooms import list_room_notes

            note_id = str(args.get("note_id") or "").strip()
            if not note_id:
                return {"ok": False, "error": "note_id 不能为空"}
            data = await list_room_notes(pid, viewer_id=pid)
            notes = data.get("notes") if isinstance(data, dict) else []
            hit = next((n for n in (notes or []) if str(n.get("id")) == note_id), None)
            if not hit:
                return {"ok": False, "error": "未找到有权查看的笔记"}
            return {
                "ok": True,
                "note": {
                    "id": hit.get("id"),
                    "title": hit.get("title") or "",
                    "mood": hit.get("mood") or "",
                    "content": str(hit.get("content") or "")[:3000],
                    "created_at": hit.get("created_at"),
                },
            }

        if tool_name == "list_life_diary_dates":
            import life_diary

            root = life_diary.diary_root()
            if not root.exists():
                return {"ok": True, "dates": []}
            limit = max(1, min(30, int(args.get("limit") or 15)))
            files = sorted(root.rglob("*.md"), reverse=True)
            dates = [f.stem for f in files if len(f.stem) == 10][:limit]
            return {"ok": True, "dates": dates}

        if tool_name == "read_life_diary":
            import life_diary

            date_str = str(args.get("date") or "").strip()
            if len(date_str) != 10 or date_str[4] != "-" or date_str[7] != "-":
                return {"ok": False, "error": "date 格式需为 YYYY-MM-DD"}
            target = life_diary.file_for(date_str)
            if not target.is_file():
                return {"ok": False, "error": f"未找到 {date_str} 的生活日记"}
            text = target.read_text(encoding="utf-8", errors="replace")
            return {"ok": True, "date": date_str, "content": text[:3000]}

        return {"ok": False, "error": f"未知只读探索工具：{tool_name}"}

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
        spec = self.validate_locked_model(locked_model_key)
        resolved_key = spec["model_key"]
        supports = spec["supports"]

        call_meta: dict[str, Any] = {
            "_ephemeral_session": True,
            "_sandbox_no_tools": True,
            "_strict_model_lock": True,
            "_source": f"future_letters:{actor_id}",
        }
        if supports.get("reasoning_effort") and reasoning_effort:
            call_meta["reasoning_effort"] = reasoning_effort
        eff_temp = temperature if supports.get("temperature") else None
        eff_max_tokens = max_tokens if supports.get("max_tokens") else None

        cancel_event = asyncio.Event()
        parts: list[str] = []
        started = time.monotonic()

        with private_model_call():
            in_private = is_private_model_call()
            if not in_private:
                raise ModelLockError("未能进入 private_model_call 隔离上下文", code="isolation:violation")
            async for chunk in stream_ai(
                messages,
                resolved_key,
                meta=call_meta,
                temperature=eff_temp,
                max_tokens=eff_max_tokens,
                cancel_event=cancel_event,
                include_device_context=False,
            ):
                if cancel_checker and cancel_checker():
                    cancel_event.set()
                    break
                if isinstance(chunk, StreamActivity):
                    continue
                if isinstance(chunk, str) and chunk.startswith(CLI_STATUS_PREFIX):
                    continue
                if chunk:
                    parts.append(str(chunk))

        duration_ms = round((time.monotonic() - started) * 1000)
        if call_meta.get("provider_error"):
            raise ModelLockError(
                f"锁定模型调用报错：{call_meta['provider_error']}",
                code="model:providerError",
            )

        actual_key = str(call_meta.get("_model_key") or resolved_key)
        return ModelInvocationResult(
            text="".join(parts),
            actual_model_key=actual_key,
            actual_provider=spec["provider"],
            actual_model_id=spec["model_id"],
            persona_source=f"aionshome:{actor_id}",
            usage={
                "duration_ms": duration_ms,
                "prompt_tokens": call_meta.get("prompt_tokens") or call_meta.get("input_tokens"),
                "completion_tokens": call_meta.get("completion_tokens") or call_meta.get("output_tokens"),
            },
            private_isolated=True,
            ephemeral_session=bool(call_meta.get("_ephemeral_session") is True),
        )


def _snapshot_to_excerpt(snap: BranchSnapshot) -> BranchExcerpt:
    return BranchExcerpt(
        persona_id=snap.persona_id,
        source_type=snap.source_type,
        source_window_id=snap.source_window_id,
        source_window_title=snap.source_window_title,
        source_message_id=snap.source_message_id,
        source_message_created_at=snap.source_message_created_at,
        source_message_preview=snap.source_message_preview,
        messages=[m.to_dict() for m in snap.messages],
        meta=snap.to_branch_meta(),
    )


# ── 单例访问（自动跟随 config.DATA_DIR，支持测试隔离目录切换） ──
_host_singleton = AionsHomeFutureLettersHost()
_stores_by_dir: dict[str, FutureLettersStore] = {}
_managers_by_dir: dict[str, WritingCampaignManager] = {}


def get_host() -> AionsHomeFutureLettersHost:
    return _host_singleton


def get_store() -> FutureLettersStore:
    data_dir = _host_singleton.get_data_dir().resolve()
    key = str(data_dir)
    store = _stores_by_dir.get(key)
    if store is None:
        store = FutureLettersStore(data_dir)
        _stores_by_dir[key] = store
    return store


def get_campaign_manager() -> WritingCampaignManager:
    data_dir = _host_singleton.get_data_dir().resolve()
    key = str(data_dir)
    mgr = _managers_by_dir.get(key)
    if mgr is None:
        mgr = WritingCampaignManager(get_store(), _host_singleton)
        _managers_by_dir[key] = mgr
    return mgr


# ── 注册通用历史分支目标适配器：target_type="future_letter" ──
class FutureLetterBranchTarget(BranchTargetAdapter):
    """将任意正式私聊历史点分支为一次隔离的「重访旧日」写信机会（默认待启动，不擅自消耗额度）。"""

    target_type = "future_letter"

    async def create_target_from_snapshot(
        self,
        snapshot: BranchSnapshot,
        *,
        title: str = "",
        config_overrides: dict[str, Any] | None = None,
        trigger_reply: bool = False,
    ) -> dict[str, Any]:
        ov = dict(config_overrides or {})
        host = get_host()
        locked_model = str(ov.get("model_key") or "").strip()
        if not locked_model:
            for actor in host.list_actors():
                if actor["id"] == snapshot.persona_id:
                    locked_model = str(actor.get("default_model_key") or "")
                    break
        if locked_model:
            spec = host.validate_locked_model(locked_model)
            locked_model = spec["model_key"]

        store = get_store()
        opp = store.create_standalone_opportunity(
            actor_id=snapshot.persona_id,
            writing_mode="revisit_branch",
            locked_model_key=locked_model,
            prompt_hint=str(title or f"重访旧日 · {snapshot.source_window_title}").strip()[:200],
            branch_spec={
                "source_window_id": snapshot.source_window_id,
                "source_window_title": snapshot.source_window_title,
                "source_message_id": snapshot.source_message_id,
                "history_limit": snapshot.history_limit,
            },
            origin="chat_branch",
        )
        return {
            "target_type": self.target_type,
            "opportunity": opp,
            "branch_meta": snapshot.to_branch_meta(),
            "auto_started": False,
        }


register_branch_target(FutureLetterBranchTarget())


# ── 正式聊天中的零正文写信申请入口（绝不接收或存储信件正文） ──
def queue_formal_chat_writing_request(
    *,
    actor_id: str,
    prompt_hint: str = "",
    writing_mode: str = "quiet_solitude",
    source_window_id: str = "",
) -> dict[str, Any]:
    """供正式私聊/聊天室调用：只登记一次隔离写信申请，不接收、不记录任何信件正文。"""
    from .domain import WRITING_MODES

    pid = str(actor_id or "").strip().lower()
    if pid not in ("aion", "connor"):
        raise ValueError(f"不支持的写信人格：{actor_id}")
    mode = str(writing_mode or "quiet_solitude").strip().lower()
    if mode not in WRITING_MODES:
        mode = "quiet_solitude"
    host = get_host()
    default_model = ""
    for actor in host.list_actors():
        if actor["id"] == pid:
            default_model = str(actor.get("default_model_key") or "")
            break
    store = get_store()
    branch_spec = {"source_window_id": source_window_id} if source_window_id else {}
    return store.create_standalone_opportunity(
        actor_id=pid,
        writing_mode=mode,
        locked_model_key=default_model,
        prompt_hint=str(prompt_hint or "").strip()[:240],
        branch_spec=branch_spec,
        origin="formal_chat_request",
    )


_FORMAL_CHAT_LETTER_REQ_RE = re.compile(
    r"[\[［【]\s*FUTURE_LETTER_REQUEST\s*[：:]\s*([^\]］】]+)[\]］】]",
    re.IGNORECASE,
)


async def process_formal_chat_letter_requests(
    text: str,
    *,
    actor: str,
    source_window_id: str = "",
) -> tuple[str, list[dict[str, Any]]]:
    """在正式私聊/聊天室中解析无正文的隔离写信申请指令并剥离标记（每轮最多 1 条）。

    硬边界：正式聊天通道严禁承载信件正文，仅登记一条简短灵感提示进入独立写信队列。
    """
    raw = str(text or "")
    matches = _FORMAL_CHAT_LETTER_REQ_RE.findall(raw)
    if not matches:
        return raw, []
    cleaned = _FORMAL_CHAT_LETTER_REQ_RE.sub("", raw).strip()
    try:
        from capabilities import is_capability_enabled

        if not is_capability_enabled("future_letters"):
            return cleaned, []
    except Exception:
        pass

    created: list[dict[str, Any]] = []
    first = str(matches[0] or "").strip()
    if first:
        parts = [p.strip() for p in re.split(r"[|｜]", first, maxsplit=1)]
        hint = parts[0][:240]
        mode = parts[1].lower() if len(parts) > 1 and parts[1] else "quiet_solitude"
        try:
            opp = await asyncio.to_thread(
                queue_formal_chat_writing_request,
                actor_id=actor,
                prompt_hint=hint,
                writing_mode=mode,
                source_window_id=source_window_id,
            )
            created.append(opp)
        except Exception:
            pass
    return cleaned, created

