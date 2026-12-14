"""``config.orchestration`` must reach the orchestrator (it used to be built with defaults, so config.yaml was ignored)."""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import pai.app_context as app_context
from pai.config.models.orchestration import OrchestratorConfig
from pai.orchestration import orchestrator as orchestrator_module

# Settings nothing reads yet. A new field must be consumed by the orchestrator or be listed here on purpose.
KNOWN_UNUSED = {
    "max_concurrent_tasks",
    "task_timeout_seconds",
    "enable_task_retry",
    "retry_delay_seconds",
    "max_task_retries",
    "enable_reflection",
    "task_reference_file_staging",  # read by app_context (transfer wiring), not by the orchestrator
    "resource_routing",  # read by app_context (DeviceSelector wiring), not by the orchestrator
    "max_parallel_steps_per_user",  # read by app_context (DAGScheduler wiring), not by the orchestrator
    "hierarchical_max_steps",  # read by build_registry (planning/strategies/registry.py), not by the orchestrator
    "hierarchical_max_tasks_per_step",  # read by build_registry (planning/strategies/registry.py), not by the orchestrator
    "hierarchical_max_total_tasks",  # read by build_registry (planning/strategies/registry.py), not by the orchestrator
    "hierarchical_max_planner_calls",  # read by build_registry (planning/strategies/registry.py), not by the orchestrator
    "hierarchical_revise",  # read by build_registry (planning/strategies/registry.py), not by the orchestrator
}
READ_ELSEWHERE = {
    "task_reference_file_staging",
    "resource_routing",
    "max_parallel_steps_per_user",
    "hierarchical_max_steps",
    "hierarchical_max_tasks_per_step",
    "hierarchical_max_total_tasks",
    "hierarchical_max_planner_calls",
    "hierarchical_revise",
}  # in use, just not by orchestrator.py


def test_app_context_passes_the_orchestration_config():
    src = inspect.getsource(app_context.create_app_context)
    assert re.search(r"TaskOrchestrator\((?:.|\n)*?orchestrator_config\s*=\s*config\.orchestration", src)


def test_every_setting_is_consumed_or_listed_as_unused():
    src = Path(inspect.getsourcefile(orchestrator_module)).read_text()
    for name in OrchestratorConfig.model_fields:
        used = f"orchestrator_config.{name}" in src
        assert used or name in KNOWN_UNUSED, f"{name} is not read anywhere: wire it or add it to KNOWN_UNUSED"
        assert not (used and name in KNOWN_UNUSED), f"{name} is used now: remove it from KNOWN_UNUSED"


def test_a_setting_nothing_reads_says_so_in_the_settings_editor():
    for name in KNOWN_UNUSED - READ_ELSEWHERE:
        assert (OrchestratorConfig.model_fields[name].description or "").startswith("No effect"), name
