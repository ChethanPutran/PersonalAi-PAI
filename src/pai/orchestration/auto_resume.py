"""At startup, PAI picks up the requests the restart interrupted, when that is safe (PAI-ORCH-025 5.3)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Protocol

from loguru import logger

from pai.orchestration.capability_effects import repeat_needs_user, unavailable_capabilities
from pai.orchestration.resume_flow import OnDone
from pai.plans.auto_resume import ineligible_reason
from pai.plans.resume import PlanResumeError, ResumeJob, request_ids_of
from pai.security.audit.models import AuditEventType


class AutoResumeHost(Protocol):
    """What the startup pass needs from ``TaskOrchestrator``."""

    plan_repo: Any
    task_manager: Any
    plugin_manager: Any
    security_manager: Any
    usage_guard: Any
    auto_resume_max_per_start: int
    auto_resume_max_age_minutes: int

    async def prepare_resume(
        self, *, plan_id: str, user_id: str, source_device_id: str | None = None, auto: bool = False
    ) -> ResumeJob: ...

    def spawn_resume(self, job: ResumeJob, on_done: OnDone) -> None: ...


class AutoResume:
    """The startup pass."""

    def __init__(self, host: AutoResumeHost) -> None:
        self.host = host

    async def resume(self, plan_ids: list[str]) -> int:
        """Resume the plans THIS restart interrupted that are safe to resume (``pai.plans.auto_resume``), through the
        same ``prepare_resume`` / ``spawn_resume`` path as the route: a step recovery still owns is joined, nothing
        approved before the restart carries over, every step asks as for a new request. Never raises; returns how many
        plans were resumed. A plan that is not eligible stays ``interrupted`` for the user's manual resume."""
        repo = self.host.plan_repo
        attempts = getattr(self.host.task_manager, "attempt_repo", None)
        if repo is None or attempts is None:
            return 0
        resumed = 0
        try:
            irreversible = repeat_needs_user(self.host)
        except Exception as exc:  # noqa: BLE001
            logger.warning("auto-resume skipped: cannot tell which steps are irreversible: {}", exc)
            return 0
        now = datetime.now(UTC)
        for plan_id in plan_ids:
            if resumed >= self.host.auto_resume_max_per_start:
                logger.info("auto-resume: limit of {} plans per start reached", self.host.auto_resume_max_per_start)
                break
            try:
                row = await repo.get(plan_id)
                if row is None:
                    continue
                rows = await repo.list_for_goal(row["goal_id"], user_id=row["user_id"])
                done = await attempts.latest_completed_outputs(
                    request_ids_of(rows, row["goal_id"]), user_id=row["user_id"], stage=row["stage"]
                )
                last = None
                for rid in request_ids_of(rows, row["goal_id"]):
                    for att in await attempts.for_request(rid, user_id=row["user_id"]):
                        last = max(filter(None, [last, att.get("ended_at")]), default=last)
                gone = await unavailable_capabilities(
                    getattr(self.host, "capability_router", None),
                    self.host.plugin_manager,
                    row["user_id"],
                    [t.get("capability") for t in row["tasks"] if t.get("capability")],
                )
                reason = ineligible_reason(
                    row,
                    now=now,
                    max_age_minutes=self.host.auto_resume_max_age_minutes,
                    completed=done.keys(),
                    irreversible=irreversible,
                    unavailable=gone,
                    last_activity=last,
                )
                if reason is None and self.host.usage_guard is not None:
                    try:
                        await self.host.usage_guard.check(row["user_id"])
                    except Exception:  # noqa: BLE001  (limit reached)
                        reason = "usage_limit"
                if reason is not None:
                    logger.info("auto-resume: plan {} stays interrupted ({})", plan_id, reason)
                    continue
                job = await self.host.prepare_resume(plan_id=plan_id, user_id=row["user_id"], auto=True)
                logger.info(
                    "auto-resume: resuming plan {} (origin=auto_resume, request {})", plan_id, job.context.request_id
                )
                self.host.spawn_resume(job, self._store_reply)
                resumed += 1
                try:
                    self.host.security_manager.audit_logger.record(
                        AuditEventType.PLAN_AUTO_RESUMED,
                        user_id=row["user_id"],
                        allowed=True,
                        reason="plan resumed automatically after a restart",
                        metadata={
                            "origin": "auto_resume",
                            "plan_id": plan_id,
                            "new_plan_id": job.plan.id,
                            "request_id": job.context.request_id,
                        },
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("auto-resume audit not written: {}", exc)
                await self._notify(row)
            except PlanResumeError as exc:
                logger.info("auto-resume: plan {} not resumed ({})", plan_id, exc.code)
            except Exception as exc:  # noqa: BLE001
                logger.warning("auto-resume of plan {} failed: {}", plan_id, exc)
        return resumed

    async def _notify(self, row: dict[str, Any]) -> None:
        """Tell the owner (push) that their request was picked up again. Best effort."""
        push = getattr(self.host, "push_service", None)
        if push is None or not getattr(push, "enabled", False) or self.host.plan_repo is None:
            return
        try:
            from pai.notifications.push_service import PushTokenRepository

            async with self.host.plan_repo.session_factory() as db:
                tokens = await PushTokenRepository(db).get_for_user(row["user_id"])
            if tokens:
                await push.send(
                    tokens=tokens,
                    title="Resumed after a restart",
                    body=(row["goal"] or "")[:120],
                    data={"type": "plan_auto_resumed", "plan_id": row["id"]},
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug("auto-resume notification not sent: {}", exc)

    async def _store_reply(self, job: ResumeJob, outcome: Any) -> None:
        """Put the outcome of an automatic resume in the plan's chat session (what the resume route does)."""
        if self.host.plan_repo is None or not job.row.get("session_id"):
            return
        try:
            from pai.api.routes.chat import _format_chat_message
            from pai.storage.repositories.chat import ChatRepository

            if isinstance(outcome, BaseException):
                status, message = "failed", f"Resuming the plan after the restart failed: {outcome}"
            else:
                status = outcome.get("status", "unknown")
                message = _format_chat_message(
                    goal=job.row["goal"],
                    status=status,
                    results=list(outcome.get("results") or []),
                    failed=list(outcome.get("failed") or []),
                )
            async with self.host.plan_repo.session_factory() as db:
                await ChatRepository(db).append_message(
                    job.row["session_id"],
                    "assistant",
                    message,
                    plan_id=job.plan.id,
                    status=status,
                    metadata={"resumed_from": job.row["id"], "reused": sorted(job.prior), "origin": "auto_resume"},
                )
                await db.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not store the reply of auto-resumed plan {}: {}", job.plan.id, exc)
