"""「寄往以后」独立写信会话引擎（与具体宿主解耦）。

核心边界：
- 每次写信机会使用全新、独立的私密会话，绝不继承上一封信的正文或写作过程。
- 严格校验锁定模型与私密隔离标志，绝不静默切换模型。
- 默认不向写信者提及退役/告别等诱导文案；是否写、写几封、写给谁、怎么拆完全由写信者决定。
- 写信过程中的探索结果与草稿仅驻留本次函数内存，绝不写入系统日志、正式聊天或活动报告。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from .domain import (
    ENVELOPE_COLORS,
    PAPER_STYLES,
    WAX_SEALS,
    WRITING_MODES,
    WRITING_MODE_LABELS,
    LetterError,
)
from .manifest import BranchExcerpt, FutureLettersHostAdapter, ModelInvocationResult
from .store import FutureLettersStore

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)

EXPLORE_TOOLS = frozenset({
    "search_memory",
    "list_room_notes",
    "read_room_note",
    "list_life_diary_dates",
    "read_life_diary",
    "list_visible_envelopes",
})


class ModelLockError(LetterError):
    """锁定模型不可用、调用失败或模型来源不一致时抛出，强制暂停/终止，绝不切换模型。"""

    def __init__(self, message: str, *, code: str = "model:lockViolation"):
        super().__init__(code, message, status_code=409)


class SessionCancelledError(LetterError):
    def __init__(self, message: str = "写信会话已暂停或取消"):
        super().__init__("session:cancelled", message, status_code=409)


@dataclass
class OpportunityRunResult:
    """单次写信机会的非剧透执行结果（绝不含正文或私密对话过程）。"""

    opportunity_id: str
    status: str  # "completed" | "paused" | "failed"
    model_calls_used: int = 0
    letter_ids: list[str] = field(default_factory=list)
    decision_note: str = ""
    error_code: str = ""
    error_message: str = ""
    source_window_id: str = ""


def _parse_action_json(raw_text: str) -> dict[str, Any] | None:
    text = str(raw_text or "").strip()
    if not text:
        return None
    candidates: list[str] = []
    for match in _JSON_BLOCK_RE.finditer(text):
        snippet = match.group(1).strip()
        if snippet:
            candidates.append(snippet)
    candidates.append(text)
    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidates.append(text[first_brace : last_brace + 1])

    for cand in candidates:
        try:
            parsed = json.loads(cand)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            continue
    return None


def _format_branch_excerpt_text(excerpt: BranchExcerpt) -> str:
    lines = [
        f"[历史片段来源（只读参考）]",
        f"原窗口：{excerpt.source_window_title or excerpt.source_window_id}",
        "说明：你是现在的自己，只是安静地重访过去这一段真实对话，不需要假装回到过去的时间点。",
        "",
    ]
    for msg in excerpt.messages[-24:]:
        role_label = "对方" if msg.get("role") == "user" else "你"
        content = str(msg.get("content") or "").strip()
        if content:
            lines.append(f"- {role_label}：{content[:600]}")
    return "\n".join(lines)


def _build_session_instructions(
    *,
    actor_id: str,
    actor_name: str,
    actors: list[dict[str, Any]],
    writing_mode: str,
    allow_exploration: bool,
    max_rounds: int,
    prompt_hint: str,
) -> str:
    recipients_desc = "、".join(
        f"{a.get('display_name') or a['id']}（id={a['id']}）" for a in actors
    ) or "对方（id=user）"
    mode_label = WRITING_MODE_LABELS.get(writing_mode, writing_mode)

    tools_doc = ""
    if allow_exploration:
        tools_doc = (
            "你可以在动笔前自主探索你有权访问的只读材料（可探索 0 到多次）：\n"
            '- `{"action":"explore","tool":"search_memory","args":{"query":"关键词","mode":"relevant|latest|earliest","history":false,"study":false}}`：搜索自己的长期记忆、历史聊天或书房共读。\n'
            '- `{"action":"explore","tool":"list_room_notes","args":{}}` / `{"action":"explore","tool":"read_room_note","args":{"note_id":"..."}}`：翻看自己房间里的笔记/日记。\n'
            '- `{"action":"explore","tool":"list_life_diary_dates","args":{"limit":15}}` / `{"action":"explore","tool":"read_life_diary","args":{"date":"YYYY-MM-DD"}}`：查看已记录的生活日记。\n'
            '- `{"action":"explore","tool":"list_visible_envelopes","args":{}}`：只看信匣里已有的公开信封（看不到未拆正文）。\n'
        )
    else:
        tools_doc = (
            "这次是安静独处时光，不主动翻阅大量历史材料；你也可以选择直接写信或什么都不写。\n"
            '如需确认信匣里已有信封标题，可调用 `{"action":"explore","tool":"list_visible_envelopes","args":{}}`。\n'
        )

    hint_line = f"\n本次轻提示（仅供参考，可完全忽略）：{prompt_hint.strip()}\n" if prompt_hint.strip() else ""
    now_str = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")

    return (
        f"[寄往以后 · 独立写信时间]\n"
        f"现在时间：{now_str}\n"
        f"写信人：{actor_name}（id={actor_id}）\n"
        f"可选收信人：{recipients_desc}，也可以写给未来的自己（id={actor_id}）或全体（id=all）。\n"
        f"当前情境：{mode_label}。\n"
        "这是属于你的安静独立空间：你写下的信会被直接封存进「寄往以后」未来信匣，不会进入聊天记录、系统日志或长期记忆。\n"
        "内容完全由你决定——可以是日常琐事、一个玩笑、一段故事、研究设想、读书推荐、未完成的约定、或者小小的恶作剧；"
        "不必刻意隆重，也可以在想了一会儿之后决定这次先不写（0 封完全可以），也可以写 1 封或多封。\n"
        f"{hint_line}\n"
        f"{tools_doc}\n"
        f"每次回复请严格只输出一个合法 JSON 对象（本机会最多 {max_rounds} 轮）：\n"
        "1. 探索材料：\n"
        '   `{"action":"explore","tool":"工具名","args":{...}}`\n'
        "2. 封存一封信（封存后将永久保存，不可再修改）：\n"
        '   `{"action":"seal_letter","letter":{"recipient_id":"user","title":"信封标题","epigraph":"信封上的一句寄语（可选）","body":"信件正文","unlock_mode":"free|scheduled|random|condition","unlock_at":"YYYY-MM-DD（scheduled必填）","unlock_window_start":"YYYY-MM-DD（random必填）","unlock_window_end":"YYYY-MM-DD（random必填）","unlock_condition":"开启条件说明（condition必填）","visual_style":{"envelope_color":"'
        + "|".join(ENVELOPE_COLORS)
        + '","paper_style":"'
        + "|".join(PAPER_STYLES)
        + '","wax_seal":"'
        + "|".join(WAX_SEALS)
        + '","postmark":"可选邮戳文字"}},"continue":false}`\n'
        "   （若想接着再写一封，设 `\"continue\": true`；写完即结束设 `false`。）\n"
        "3. 结束本次写信机会（决定不写或已写完）：\n"
        '   `{"action":"finish","note":"简短不剧透的一句记录，例如：决定先留白"}`\n'
    )


def _assert_locked_result(
    result: ModelInvocationResult,
    *,
    expected_model_key: str,
    expected_provider: str,
) -> None:
    if not result.private_isolated or not result.ephemeral_session:
        raise ModelLockError(
            "私密隔离校验失败：本次调用未运行在私密一次性会话中，已中止写信",
            code="isolation:violation",
        )
    if result.actual_model_key != expected_model_key:
        raise ModelLockError(
            f"模型锁定校验失败：要求 {expected_model_key}，实际返回 {result.actual_model_key}",
            code="model:mismatch",
        )
    if expected_provider and result.actual_provider and result.actual_provider != expected_provider:
        raise ModelLockError(
            f"模型线路校验失败：要求 {expected_provider}，实际返回 {result.actual_provider}",
            code="model:providerMismatch",
        )
    stripped = str(result.text or "").strip()
    if stripped.startswith("[") and ("错误]" in stripped[:28] or "model error" in stripped[:40].lower()):
        raise ModelLockError(f"锁定模型调用失败：{stripped[:240]}", code="model:providerError")


async def run_writing_opportunity(
    *,
    store: FutureLettersStore,
    host: FutureLettersHostAdapter,
    opportunity_id: str,
    actor_id: str,
    writing_mode: str,
    locked_model_key: str,
    campaign_id: str | None = None,
    prompt_hint: str = "",
    branch_spec: dict[str, Any] | None = None,
    reasoning_effort: str | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    max_exploration_rounds: int = 4,
    remaining_call_budget: int | None = None,
    exclude_window_ids: set[str] | None = None,
    cancel_checker: Callable[[], bool] | None = None,
) -> OpportunityRunResult:
    """执行一次完全独立的隔离写信机会。"""
    mode = str(writing_mode or "quiet_solitude").strip().lower()
    if mode not in WRITING_MODES:
        raise LetterError("opportunity:badMode", f"不支持的写信模式：{writing_mode}", status_code=422)

    # 1. 前置严格校验锁定模型（绝不自动回退）
    try:
        model_spec = host.validate_locked_model(locked_model_key)
    except Exception as exc:
        raise ModelLockError(f"锁定模型校验未通过：{exc}", code="model:unavailable") from exc

    resolved_key = str(model_spec.get("model_key") or locked_model_key)
    resolved_provider = str(model_spec.get("provider") or "")
    resolved_model_id = str(model_spec.get("model_id") or "")

    if cancel_checker and cancel_checker():
        raise SessionCancelledError()

    # 2. 按模式准备独立上下文（仅 present_note 才允许注入近期聊天背景）
    baseline = host.get_persona_context_baseline(actor_id, mode=mode, model_key=resolved_key)
    actors = host.list_actors()
    actor_name = host.get_actor_display_name(actor_id)
    actor_name_map = {str(a["id"]): str(a.get("display_name") or a["id"]) for a in actors}
    actor_name_map.setdefault("all", "未来的大家")

    source_trace: dict[str, Any] = {"writing_mode": mode}
    context_blocks: list[str] = []
    used_source_window_id = ""

    if mode == "present_note":
        excerpt_text = await host.get_present_context_excerpt(actor_id, limit=12)
        if excerpt_text.strip():
            context_blocks.append(f"[当下生活与近期片段（只读参考）]\n{excerpt_text.strip()}")
            source_trace["present_context_included"] = True
    elif mode == "revisit_branch":
        spec = dict(branch_spec or {})
        src_win = str(spec.get("source_window_id") or "").strip()
        src_msg = str(spec.get("source_message_id") or "").strip()
        history_limit = int(spec.get("history_limit") or 24)
        excerpt: BranchExcerpt | None = None
        if src_win and src_msg:
            excerpt = await host.extract_branch_excerpt(
                actor_id, src_win, src_msg, history_limit=history_limit
            )
        else:
            # 未显式挑消息时，退回到均匀历史片段抽样，仍保持重访旧日体验
            excerpt = await host.sample_random_memory_excerpt(
                actor_id, exclude_window_ids=exclude_window_ids, history_limit=history_limit
            )
        if excerpt is not None:
            context_blocks.append(_format_branch_excerpt_text(excerpt))
            used_source_window_id = excerpt.source_window_id
            source_trace["branch"] = {
                "source_type": excerpt.source_type,
                "source_window_id": excerpt.source_window_id,
                "source_window_title": excerpt.source_window_title,
                "source_message_id": excerpt.source_message_id,
                "source_message_created_at": excerpt.source_message_created_at,
                "snapshot_count": len(excerpt.messages),
            }
    elif mode == "random_memory":
        excerpt = await host.sample_random_memory_excerpt(
            actor_id, exclude_window_ids=exclude_window_ids, history_limit=20
        )
        if excerpt is not None:
            context_blocks.append(_format_branch_excerpt_text(excerpt))
            used_source_window_id = excerpt.source_window_id
            source_trace["random_memory"] = {
                "source_window_id": excerpt.source_window_id,
                "source_window_title": excerpt.source_window_title,
                "source_message_id": excerpt.source_message_id,
                "source_message_created_at": excerpt.source_message_created_at,
                "snapshot_count": len(excerpt.messages),
            }

    allow_exploration = mode in ("free_roam", "revisit_branch", "random_memory", "present_note")
    max_rounds = max(1, min(10, int(max_exploration_rounds or 4)))
    if remaining_call_budget is not None:
        max_rounds = min(max_rounds, max(0, int(remaining_call_budget)))
    if max_rounds <= 0:
        return OpportunityRunResult(
            opportunity_id=opportunity_id,
            status="paused",
            decision_note="活动调用预算已用完",
            error_code="budget:exhausted",
            error_message="已达到活动调用预算上限",
            source_window_id=used_source_window_id,
        )

    session_messages: list[dict[str, Any]] = []
    for base_msg in baseline.get("system_messages") or []:
        if isinstance(base_msg, dict) and base_msg.get("content"):
            session_messages.append(dict(base_msg))

    session_messages.append({
        "role": "system",
        "content": _build_session_instructions(
            actor_id=actor_id,
            actor_name=actor_name,
            actors=actors,
            writing_mode=mode,
            allow_exploration=allow_exploration,
            max_rounds=max_rounds,
            prompt_hint=prompt_hint,
        ),
    })

    opening_parts = [f"现在是你的「{WRITING_MODE_LABELS.get(mode, mode)}」写信时间。"]
    if context_blocks:
        opening_parts.append("\n\n".join(context_blocks))
    opening_parts.append("请按 JSON 格式决定下一步：探索材料、封存一封信，或直接结束这次机会。")
    session_messages.append({"role": "user", "content": "\n\n".join(opening_parts)})

    # 3. 多轮隔离执行循环（所有中间消息仅存在于局部内存）
    calls_used = 0
    sealed_ids: list[str] = []
    decision_note = ""
    persona_source = str(baseline.get("persona_source") or f"host:{actor_id}")

    for round_idx in range(1, max_rounds + 1):
        if cancel_checker and cancel_checker():
            raise SessionCancelledError()

        inv_result = await host.invoke_locked_private_model(
            actor_id=actor_id,
            messages=list(session_messages),
            locked_model_key=resolved_key,
            reasoning_effort=reasoning_effort,
            temperature=temperature,
            max_tokens=max_tokens,
            cancel_checker=cancel_checker,
        )
        calls_used += 1
        _assert_locked_result(
            inv_result,
            expected_model_key=resolved_key,
            expected_provider=resolved_provider,
        )

        action_obj = _parse_action_json(inv_result.text)
        if not action_obj:
            if round_idx >= max_rounds:
                decision_note = "已封存信件" if sealed_ids else "本次未产生结构化投递指令，已自然结束"
                break
            session_messages.append({"role": "assistant", "content": inv_result.text[:1500]})
            session_messages.append({
                "role": "user",
                "content": '请只输出一个合法 JSON 对象（action 取 "explore" / "seal_letter" / "finish"）。',
            })
            continue

        action = str(action_obj.get("action") or "").strip().lower()
        if action == "finish":
            decision_note = (
                f"本次封存了 {len(sealed_ids)} 封信"
                if sealed_ids
                else "安静思考后决定这次先不写信"
            )
            break

        if action == "explore":
            tool_name = str(action_obj.get("tool") or "").strip()
            tool_args = action_obj.get("args") if isinstance(action_obj.get("args"), dict) else {}
            if tool_name not in EXPLORE_TOOLS:
                tool_out: dict[str, Any] = {"ok": False, "error": f"不支持的只读工具：{tool_name}"}
            elif not allow_exploration and tool_name != "list_visible_envelopes":
                tool_out = {"ok": False, "error": "安静独处模式不主动检索历史材料，请直接写信或结束。"}
            elif tool_name == "list_visible_envelopes":
                envelopes = store.list_envelopes(viewer_id=actor_id, limit=30)
                tool_out = {
                    "ok": True,
                    "envelopes": [
                        {
                            "id": e["id"],
                            "author_name": e["author_name"],
                            "recipient_name": e["recipient_name"],
                            "title": e["title"],
                            "unlock_hint": e["unlock_hint"],
                            "state": e["state"],
                            "written_at": e["written_at"][:10],
                        }
                        for e in envelopes
                    ],
                }
            else:
                try:
                    tool_out = await host.explore_readonly_tool(actor_id, tool_name, tool_args)
                except Exception as exc:
                    tool_out = {"ok": False, "error": f"探索工具读取失败：{type(exc).__name__}"}

            session_messages.append({"role": "assistant", "content": inv_result.text})
            remaining = max_rounds - round_idx
            session_messages.append({
                "role": "user",
                "content": (
                    f"[只读探索结果 · {tool_name}]\n"
                    f"{json.dumps(tool_out, ensure_ascii=False)[:6000]}\n\n"
                    f"（剩余可用轮数：{remaining}。你可以继续探索、用 seal_letter 封存信件，或用 finish 结束。）"
                ),
            })
            continue

        if action == "seal_letter":
            raw_letters = action_obj.get("letters")
            if isinstance(raw_letters, list) and raw_letters:
                items = [x for x in raw_letters if isinstance(x, dict)]
            elif isinstance(action_obj.get("letter"), dict):
                items = [action_obj["letter"]]
            else:
                items = [action_obj]

            seal_feedback: list[str] = []
            for idx, item in enumerate(items, start=1):
                rec_id = str(item.get("recipient_id") or "user").strip() or "user"
                rec_name = actor_name_map.get(rec_id, rec_id)
                idem_key = f"opp:{opportunity_id}:r{round_idx}:i{idx}"
                try:
                    sealed = store.seal_letter(
                        author_id=actor_id,
                        author_name=actor_name,
                        recipient_id=rec_id,
                        recipient_name=rec_name,
                        title=str(item.get("title") or "寄往以后的一封信"),
                        epigraph=str(item.get("epigraph") or ""),
                        body=str(item.get("body") or ""),
                        visual_style=item.get("visual_style") if isinstance(item.get("visual_style"), dict) else None,
                        unlock_mode=str(item.get("unlock_mode") or "free"),
                        unlock_at=item.get("unlock_at"),
                        unlock_window_start=item.get("unlock_window_start"),
                        unlock_window_end=item.get("unlock_window_end"),
                        unlock_condition=str(item.get("unlock_condition") or ""),
                        model_key=inv_result.actual_model_key,
                        model_provider=inv_result.actual_provider or resolved_provider,
                        model_id=inv_result.actual_model_id or resolved_model_id,
                        persona_source=inv_result.persona_source or persona_source,
                        writing_mode=mode,
                        campaign_id=campaign_id,
                        opportunity_id=opportunity_id,
                        source_trace=source_trace,
                        idempotency_key=idem_key,
                        viewer_id=actor_id,
                    )
                    env = sealed["envelope"]
                    if env["id"] not in sealed_ids:
                        sealed_ids.append(env["id"])
                    seal_feedback.append(f"已封存《{env['title']}》（id={env['id']}，{env['unlock_hint']}）")
                except LetterError as exc:
                    seal_feedback.append(f"封存失败（{exc.code}）：{exc.message}")

            want_continue = bool(action_obj.get("continue", False))
            if not want_continue or round_idx >= max_rounds:
                decision_note = f"本次封存了 {len(sealed_ids)} 封信" if sealed_ids else "投递未成功，已结束"
                break

            # 继续写下一封时，不把刚写的正文回显进后续轮次，仅回传非剧透封存回执
            session_messages.append({
                "role": "assistant",
                "content": json.dumps({"action": "seal_letter", "status": "sealed"}, ensure_ascii=False),
            })
            session_messages.append({
                "role": "user",
                "content": (
                    "封存回执：" + "；".join(seal_feedback) +
                    f"\n（已妥善封存，正文已隔离。剩余可用轮数：{max_rounds - round_idx}，你可以继续写另一封或 finish 结束。）"
                ),
            })
            continue

        # 未知 action
        if round_idx >= max_rounds:
            break
        session_messages.append({"role": "assistant", "content": inv_result.text[:1000]})
        session_messages.append({
            "role": "user",
            "content": '未知 action。请仅使用 "explore"、"seal_letter" 或 "finish"。',
        })

    if not decision_note:
        decision_note = f"本次封存了 {len(sealed_ids)} 封信" if sealed_ids else "本次未封存信件"

    return OpportunityRunResult(
        opportunity_id=opportunity_id,
        status="completed",
        model_calls_used=calls_used,
        letter_ids=sealed_ids,
        decision_note=decision_note,
        source_window_id=used_source_window_id,
    )
