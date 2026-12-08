"""High-level planning engine."""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from loguru import logger

from pai.core.lifecycle import Lifecycle
from pai.event_bus.bus import EventBus
from pai.llm.router import LLMRouter
from pai.memory.manager import MemoryManager
from pai.observability.tracer import get_tracer
from pai.observability.views import plan_view
from pai.orchestration.capability_router import CapabilityRouter
from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.models import (
    Plan,
    PlanStatus,
    TaskSpec,
)
from pai.planning.plan_verifier import PlanVerifier
from pai.storage.repositories.chat import ChatRepository


class Planner(Lifecycle):
    def __init__(
        self,
        event_bus:EventBus,
        llm_router: LLMRouter,
        capability_router: CapabilityRouter,
        memory_manager: MemoryManager,
        chat_repo: ChatRepository,
        prompt_registry,
        prompt_tracker,
        prompt_guard
    ):
        self._event_bus = event_bus
        self.llm = llm_router
        if self.llm is None:
            raise ValueError("Planner requires an LLM provider")

        self.goal_decomposer = GoalDecomposer(
            self.llm,
            capability_router=capability_router,
            memory_manager=memory_manager,
            chat_repo=chat_repo,
            prompt_registry=prompt_registry,  
            prompt_tracker=prompt_tracker,   
            prompt_guard=prompt_guard 
        )
        self.verifier = PlanVerifier(capability_router=capability_router)
        self.active_plans: Dict[str, Plan] = {}
        self._plan_lock = asyncio.Lock()
        self._initialized = False

    async def initialize(self) -> None:
        await self.goal_decomposer.initialize()
        self._initialized = True
        logger.info("Planner initialized")

    async def shutdown(self) -> None:
        self.active_plans.clear()
        await self.goal_decomposer.shutdown()
        self._initialized = False
        logger.info("Planner shutdown complete")

    def is_initialized(self) -> bool:
        return self._initialized
    
    async def get_status(self, *, user_id: Optional[str] = None) -> Dict[str, Any]:
        return {
            "initialized": self._initialized,
            "active_plans": len(self.active_plans),
        }

    def chat_only_plan(self, goal: str, context: Optional[Dict[str, Any]] = None) -> Plan:
        """A one-task plan (``chat.reply``) without calling the planner LLM: for turns the fast router
        decided are plain conversation. It is exactly the plan the planner would have returned."""
        from pai.planning.goal_decomposer import CHAT_CAPABILITY_ID, _CHAT_CAPABILITY_SPEC, GoalDecomposer
        task = TaskSpec(
            id="task_1", type=GoalDecomposer._manifest_task_type(dict(_CHAT_CAPABILITY_SPEC)),
            capability=CHAT_CAPABILITY_ID, parameters={"tone": "friendly"})
        plan = Plan(id=f"plan_{uuid.uuid4().hex[:12]}", goal=goal, tasks=[task], context=context or {},
                    metadata={"planner": "fast_chat"})
        plan.status = PlanStatus.VERIFIED
        return plan

    async def create_plan(
        self,
        goal: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> Plan:
        if not goal or not goal.strip():
            raise ValueError("Goal cannot be empty")

        context = context or {}
        tracer = get_tracer()

        async with tracer.span(
            "planner.create_plan_internal",
            goal=goal[:200],
        ) as span:

            logger.info("Creating plan for goal: {}", goal)

            # ---- 1. Decompose (already has its own span) ----
            t0 = time.perf_counter()
            task_specs = await self.goal_decomposer.decompose(goal, context)
            span.set_attribute(
                "decompose_ms",
                round((time.perf_counter() - t0) * 1000, 1),
            )
            span.set_attribute("task_count", len(task_specs))

            # ---- 2. Normalize dependencies ----
            t0 = time.perf_counter()
            self._normalize_dependencies(task_specs)
            span.set_attribute(
                "normalize_ms",
                round((time.perf_counter() - t0) * 1000, 1),
            )

            # ---- 3. Build Plan ----
            plan = Plan(
                id=f"plan_{uuid.uuid4().hex[:12]}",
                goal=goal,
                tasks=task_specs,
                context=context,
                metadata={"planner": "default"},
            )
            span.set_attribute("plan_id", plan.id)
            span.set_attribute("plan", plan_view(plan))

            logger.info(
                "Created plan {} with {} tasks",
                plan.id, len(plan.tasks),
            )

            # ---- 4. Verify ----
            async with tracer.span(
                "planner.verify",
                plan_id=plan.id,
                task_count=len(plan.tasks),
            ) as verify_span:
                t0 = time.perf_counter()
                verification = await self.verifier.verify(plan)
                verify_span.set_attribute(
                    "verify_ms",
                    round((time.perf_counter() - t0) * 1000, 1),
                )
                verify_span.set_attribute("valid", verification["valid"])
                verify_span.set_attribute("verification", verification)
                if not verification["valid"]:
                    verify_span.set_attribute(
                        "issues", verification["issues"],
                    )

            if not verification["valid"]:
                plan.status = PlanStatus.FAILED
                plan.verification_issues = verification["issues"]
                await self._publish("plan.rejected", {
                    "plan_id": plan.id,
                    "goal": plan.goal[:200],
                    "issues": verification["issues"],
                    "session_id": context.get("session_id"),
                    "user_id": context.get("user_id"),
                    "request_id": context.get("request_id"),
                })
                span.set_error(
                    "invalid_plan: " + "; ".join(verification["issues"])
                )
                raise ValueError(
                    "Invalid plan: " + "; ".join(verification["issues"])
                )

            plan.status = PlanStatus.VERIFIED
            plan.updated_at = datetime.now(timezone.utc)
            async with self._plan_lock:
                self.active_plans[plan.id] = plan

            await self._publish("plan.created", {
                "plan_id": plan.id,
                "goal": plan.goal[:500],
                "task_count": len(plan.tasks),
                "session_id": context.get("session_id"),
                "user_id": context.get("user_id"),
                "request_id": context.get("request_id"),
                "capabilities": sorted({
                    t.capability for t in plan.tasks if t.capability
                }),
            })

            logger.info(
                "Created verified plan {} with {} tasks",
                plan.id, len(plan.tasks),
            )

            return plan

    async def replan(
        self,
        plan_id: str,
        feedback: Dict[str, Any],
    ) -> Plan:
        async with self._plan_lock:
            plan = self.active_plans.get(plan_id)
        if plan is None:
            raise ValueError(f"Plan not found: {plan_id}")

        tracer = get_tracer()
        async with tracer.span(
            "planner.replan",
            original_plan_id=plan_id,
            feedback_keys=list(feedback.keys()),
        ):
            context = {
                **(plan.context or {}),
                "previous_plan_id": plan.id,
                "feedback": feedback,
            }

            new_plan = await self.create_plan(goal=plan.goal, context=context)
            new_plan.status = PlanStatus.ADAPTED
            new_plan.metadata["replanned_from"] = plan.id

            self._emit("plan.replanned",
                       {
                           "original_plan_id": plan.id,
                           "new_plan_id": new_plan.id
                       })

            return new_plan

    async def get_plan(self, plan_id: str) -> Optional[Plan]:
        async with self._plan_lock:
            return self.active_plans.get(plan_id)

    async def cancel_plan(self, plan_id: str) -> bool:
        async with self._plan_lock:
            plan = self.active_plans.get(plan_id)
            if plan is None:
                return False
            plan.status = PlanStatus.CANCELLED
            plan.updated_at = datetime.now(timezone.utc)
        return True

    @staticmethod
    def _normalize_dependencies(tasks: list[TaskSpec]) -> None:
        task_ids = {task.id for task in tasks}
        for task in tasks:
            task.depends_on = [
                dependency
                for dependency in task.depends_on
                if dependency in task_ids
            ]