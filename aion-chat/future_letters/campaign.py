"""「写信日」特别活动轻量调度器（可暂停、可继续、可恢复、严格锁定模型）。

设计要点：
- 活动组织者只负责准备独立环境、调度顺序与记录非剧透进度，绝不评价信件质量、不要求重写、不代写。
- 每次机会运行在全新的独立隔离会话中，彼此绝不共享上一封信的正文或写作过程。
- 遇到锁定模型不可用、额度不足、模型漂移或调用错误，立即暂停/标记失败，绝不自动切换其他模型。
- 活动创建后默认为 `draft`（待确认），只有用户显式启动才会真正触发模型调用。
"""
from __future__ import annotations

import asyncio
from typing import Any

from .domain import WRITING_MODES, LetterError, utc_now_iso
from .manifest import FutureLettersHostAdapter
from .session_runner import ModelLockError, SessionCancelledError, run_writing_opportunity
from .store import FutureLettersStore

FIRST_TRIAL_MODES: tuple[str, ...] = ("revisit_branch", "free_roam", "quiet_solitude")


def build_opportunities_plan(
    *,
    opportunity_count: int = 3,
    allowed_modes: list[str] | None = None,
    explicit_opportunities: list[dict[str, Any]] | None = None,
    preset: str = "",
) -> tuple[list[str], list[dict[str, Any]]]:
    """根据预设或参数生成活动机会清单。"""
    if explicit_opportunities:
        cleaned: list[dict[str, Any]] = []
        modes_seen: list[str] = []
        for item in explicit_opportunities[:30]:
            mode = str(item.get("writing_mode") or "quiet_solitude").strip().lower()
            if mode not in WRITING_MODES:
                raise LetterError("campaign:badMode", f"不支持的写信模式：{mode}", status_code=422)
            if mode not in modes_seen:
                modes_seen.append(mode)
            cleaned.append({
                "writing_mode": mode,
                "prompt_hint": str(item.get("prompt_hint") or "").strip()[:400],
                "branch_spec": item.get("branch_spec") if isinstance(item.get("branch_spec"), dict) else {},
            })
        return modes_seen, cleaned

    if preset == "first_trial":
        modes = list(FIRST_TRIAL_MODES)
        return modes, [{"writing_mode": m, "prompt_hint": "", "branch_spec": {}} for m in modes]

    count = max(1, min(30, int(opportunity_count or 3)))
    raw_modes = [str(m).strip().lower() for m in (allowed_modes or list(FIRST_TRIAL_MODES)) if str(m).strip()]
    valid_modes = [m for m in raw_modes if m in WRITING_MODES]
    if not valid_modes:
        raise LetterError("campaign:badMode", "至少需要选择一个有效的写信模式", status_code=422)

    plan = [
        {"writing_mode": valid_modes[i % len(valid_modes)], "prompt_hint": "", "branch_spec": {}}
        for i in range(count)
    ]
    return valid_modes, plan


class WritingCampaignManager:
    """管理「写信日」活动与独立写信机会的异步执行、暂停、继续与恢复。"""

    def __init__(self, store: FutureLettersStore, host: FutureLettersHostAdapter):
        self.store = store
        self.host = host
        self._tasks: dict[str, asyncio.Task] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}

    def is_running(self, campaign_id: str) -> bool:
        task = self._tasks.get(campaign_id)
        return task is not None and not task.done()

    def create_campaign(
        self,
        *,
        title: str,
        actor_id: str,
        locked_model_key: str,
        opportunity_count: int = 3,
        allowed_modes: list[str] | None = None,
        explicit_opportunities: list[dict[str, Any]] | None = None,
        preset: str = "",
        reasoning_effort: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        max_exploration_rounds: int = 4,
        max_total_model_calls: int | None = None,
    ) -> dict[str, Any]:
        """创建「写信日」草稿活动（仅校验并落库，不立即调用模型）。"""
        if not str(locked_model_key or "").strip():
            raise LetterError("campaign:modelRequired", "写信日活动必须明确指定并锁定一个模型", status_code=422)
        try:
            model_spec = self.host.validate_locked_model(locked_model_key)
        except Exception as exc:
            raise ModelLockError(f"无法锁定指定模型：{exc}", code="model:unavailable") from exc

        modes, plan = build_opportunities_plan(
            opportunity_count=opportunity_count,
            allowed_modes=allowed_modes,
            explicit_opportunities=explicit_opportunities,
            preset=preset,
        )
        rounds = max(1, min(10, int(max_exploration_rounds or 4)))
        budget = (
            max(1, min(200, int(max_total_model_calls)))
            if max_total_model_calls is not None
            else max(len(plan) * rounds, len(plan) * 2)
        )
        return self.store.create_campaign(
            title=title or ("初次体验 · 写信日" if preset == "first_trial" else "写信日"),
            actor_id=actor_id,
            locked_model_key=str(model_spec.get("model_key") or locked_model_key),
            locked_provider=str(model_spec.get("provider") or ""),
            locked_model_id=str(model_spec.get("model_id") or ""),
            opportunities_spec=plan,
            allowed_modes=modes,
            reasoning_effort=reasoning_effort,
            temperature=temperature,
            max_tokens=max_tokens,
            max_exploration_rounds=rounds,
            max_total_model_calls=budget,
        )

    def start_campaign_background(self, campaign_id: str, *, retry_failed: bool = False) -> dict[str, Any]:
        campaign = self.store.get_campaign(campaign_id)
        if not campaign:
            raise LetterError("campaign:notFound", "写信活动不存在", status_code=404)
        if self.is_running(campaign_id):
            return campaign

        # 启动前再次校验锁定模型
        try:
            self.host.validate_locked_model(campaign["locked_model_key"])
        except Exception as exc:
            self.store.update_campaign_state(
                campaign_id,
                status="paused",
                pause_reason=f"锁定模型当前不可用：{exc}",
                last_error=str(exc),
            )
            raise ModelLockError(f"锁定模型不可用，已阻止启动：{exc}", code="model:unavailable") from exc

        cancel_ev = asyncio.Event()
        self._cancel_events[campaign_id] = cancel_ev

        async def _runner() -> None:
            try:
                await self.run_campaign_inline(
                    campaign_id,
                    retry_failed=retry_failed,
                    cancel_event=cancel_ev,
                )
            finally:
                if self._cancel_events.get(campaign_id) is cancel_ev:
                    self._cancel_events.pop(campaign_id, None)
                if self._tasks.get(campaign_id) is asyncio.current_task():
                    self._tasks.pop(campaign_id, None)

        self.store.update_campaign_state(
            campaign_id,
            status="running",
            pause_reason="",
            last_error="",
            started_at=utc_now_iso(),
        )
        self._tasks[campaign_id] = asyncio.create_task(_runner(), name=f"future_letters_campaign:{campaign_id}")
        return self.store.get_campaign(campaign_id) or campaign

    def pause_campaign(self, campaign_id: str, *, reason: str = "用户手动暂停") -> dict[str, Any]:
        campaign = self.store.get_campaign(campaign_id)
        if not campaign:
            raise LetterError("campaign:notFound", "写信活动不存在", status_code=404)
        ev = self._cancel_events.get(campaign_id)
        if ev is not None:
            ev.set()
        if campaign["status"] in ("running", "draft"):
            self.store.update_campaign_state(campaign_id, status="paused", pause_reason=reason)
        return self.store.get_campaign(campaign_id) or campaign

    async def run_campaign_inline(
        self,
        campaign_id: str,
        *,
        retry_failed: bool = False,
        cancel_event: asyncio.Event | None = None,
    ) -> dict[str, Any]:
        """按顺序执行活动中的待执行写信机会（也便于测试直接 await 验证）。"""
        campaign = self.store.get_campaign(campaign_id)
        if not campaign:
            raise LetterError("campaign:notFound", "写信活动不存在", status_code=404)

        self.store.update_campaign_state(
            campaign_id,
            status="running",
            pause_reason="",
            last_error="",
            started_at=utc_now_iso(),
        )
        used_calls = int(campaign.get("used_model_calls") or 0)
        max_budget = int(campaign.get("max_total_model_calls") or 24)
        used_windows: set[str] = set()

        def _is_cancelled() -> bool:
            return bool(cancel_event is not None and cancel_event.is_set())

        target_statuses = {"pending", "failed"} if retry_failed else {"pending"}
        for opp in campaign["opportunities"]:
            if opp["status"] not in target_statuses:
                continue
            if _is_cancelled():
                self.store.update_campaign_state(
                    campaign_id,
                    status="paused",
                    used_model_calls=used_calls,
                    pause_reason="活动已暂停，可随时继续剩余机会",
                )
                return self.store.get_campaign(campaign_id) or campaign

            remaining_budget = max_budget - used_calls
            if remaining_budget <= 0:
                self.store.update_campaign_state(
                    campaign_id,
                    status="paused",
                    used_model_calls=used_calls,
                    pause_reason="已达到本次活动调用预算上限，已自动暂停",
                )
                return self.store.get_campaign(campaign_id) or campaign

            self.store.update_opportunity_state(
                opp["id"],
                status="running",
                error_code="",
                error_message="",
                started_at=utc_now_iso(),
            )
            try:
                res = await run_writing_opportunity(
                    store=self.store,
                    host=self.host,
                    opportunity_id=opp["id"],
                    actor_id=opp["actor_id"],
                    writing_mode=opp["writing_mode"],
                    locked_model_key=campaign["locked_model_key"],
                    campaign_id=campaign_id,
                    prompt_hint=opp.get("prompt_hint") or "",
                    branch_spec=opp.get("branch_spec") or {},
                    reasoning_effort=campaign.get("reasoning_effort"),
                    temperature=campaign.get("temperature"),
                    max_tokens=campaign.get("max_tokens"),
                    max_exploration_rounds=int(campaign.get("max_exploration_rounds") or 4),
                    remaining_call_budget=remaining_budget,
                    exclude_window_ids=used_windows,
                    cancel_checker=_is_cancelled,
                )
                used_calls += res.model_calls_used
                if res.source_window_id:
                    used_windows.add(res.source_window_id)
                self.store.update_opportunity_state(
                    opp["id"],
                    status=res.status,
                    model_calls_used=int(opp.get("model_calls_used") or 0) + res.model_calls_used,
                    letter_ids=res.letter_ids,
                    decision_note=res.decision_note,
                    error_code=res.error_code,
                    error_message=res.error_message,
                    finished_at=utc_now_iso() if res.status == "completed" else None,
                )
                self.store.update_campaign_state(campaign_id, used_model_calls=used_calls)
                if res.status == "paused":
                    self.store.update_campaign_state(
                        campaign_id,
                        status="paused",
                        used_model_calls=used_calls,
                        pause_reason=res.error_message or "活动已暂停",
                    )
                    return self.store.get_campaign(campaign_id) or campaign
            except SessionCancelledError:
                self.store.update_opportunity_state(
                    opp["id"],
                    status="pending",
                    decision_note="已暂停，等待继续",
                )
                self.store.update_campaign_state(
                    campaign_id,
                    status="paused",
                    used_model_calls=used_calls,
                    pause_reason="活动已暂停，可随时继续剩余机会",
                )
                return self.store.get_campaign(campaign_id) or campaign
            except ModelLockError as exc:
                # 模型锁定失败或模型报错：立刻停止后续机会，绝不切模型！
                self.store.update_opportunity_state(
                    opp["id"],
                    status="failed",
                    error_code=exc.code,
                    error_message=exc.message,
                    finished_at=utc_now_iso(),
                )
                self.store.update_campaign_state(
                    campaign_id,
                    status="paused",
                    used_model_calls=used_calls,
                    pause_reason=f"锁定模型异常已停止（未切换其他模型）：{exc.message}",
                    last_error=exc.message,
                )
                return self.store.get_campaign(campaign_id) or campaign
            except Exception as exc:
                self.store.update_opportunity_state(
                    opp["id"],
                    status="failed",
                    error_code="opportunity:error",
                    error_message=str(exc),
                    finished_at=utc_now_iso(),
                )
                self.store.update_campaign_state(
                    campaign_id,
                    status="paused",
                    used_model_calls=used_calls,
                    pause_reason=f"执行中断已暂停：{exc}",
                    last_error=str(exc),
                )
                return self.store.get_campaign(campaign_id) or campaign

        refreshed = self.store.get_campaign(campaign_id)
        if refreshed:
            all_done = all(o["status"] == "completed" for o in refreshed["opportunities"])
            self.store.update_campaign_state(
                campaign_id,
                status="completed" if all_done else "paused",
                used_model_calls=used_calls,
                finished_at=utc_now_iso() if all_done else None,
            )
        return self.store.get_campaign(campaign_id) or campaign

    async def run_standalone_opportunity(
        self,
        opportunity_id: str,
        *,
        max_exploration_rounds: int = 4,
    ) -> dict[str, Any]:
        """执行单次独立的写信机会（如从历史分支创建，或由人格在日常聊天中主动申请）。"""
        opp = self.store.get_opportunity(opportunity_id)
        if not opp:
            raise LetterError("opportunity:notFound", "写信机会不存在", status_code=404)
        self.store.update_opportunity_state(
            opportunity_id,
            status="running",
            error_code="",
            error_message="",
            started_at=utc_now_iso(),
        )
        try:
            res = await run_writing_opportunity(
                store=self.store,
                host=self.host,
                opportunity_id=opportunity_id,
                actor_id=opp["actor_id"],
                writing_mode=opp["writing_mode"],
                locked_model_key=opp["locked_model_key"],
                prompt_hint=opp.get("prompt_hint") or "",
                branch_spec=opp.get("branch_spec") or {},
                max_exploration_rounds=max_exploration_rounds,
            )
            self.store.update_opportunity_state(
                opportunity_id,
                status=res.status,
                model_calls_used=res.model_calls_used,
                letter_ids=res.letter_ids,
                decision_note=res.decision_note,
                error_code=res.error_code,
                error_message=res.error_message,
                finished_at=utc_now_iso(),
            )
        except LetterError as exc:
            self.store.update_opportunity_state(
                opportunity_id,
                status="failed",
                error_code=exc.code,
                error_message=exc.message,
                finished_at=utc_now_iso(),
            )
            raise
        except Exception as exc:
            self.store.update_opportunity_state(
                opportunity_id,
                status="failed",
                error_code="opportunity:error",
                error_message=str(exc),
                finished_at=utc_now_iso(),
            )
            raise
        return self.store.get_opportunity(opportunity_id) or opp
