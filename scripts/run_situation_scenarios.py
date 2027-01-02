"""Run the live group `situation` with the block off and on (PAI-MEM-013 section 7).

    PAI_LIVE_LLM_URL=http://host:8001/v1 PAI_LIVE_LLM_API_KEY=... .venv/bin/python scripts/run_situation_scenarios.py --runs 5

Calls a real model. Prints how often each group was right; failing plans of held-out scenarios are not shown.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import tempfile
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from loguru import logger  # noqa: E402

from pai.common.enums.planning import PlanLanguage  # noqa: E402
from pai.config.models.situation import SituationConfig  # noqa: E402
from pai.devices.models import DeviceStatus  # noqa: E402
from pai.situation.block import SituationBlock  # noqa: E402
from pai.situation.handlers import build_situation_capabilities  # noqa: E402
from pai.situation.service import SituationService  # noqa: E402
from pai.situation.sources import SituationSources  # noqa: E402
from tests.planning.live import harness  # noqa: E402
from tests.planning.live.situation.scenarios import SCENARIOS, Scenario, judge  # noqa: E402


def sources(s: Scenario) -> SituationSources:
    now = datetime.now(UTC)
    watches = [
        {**w, "finished_at": now.isoformat() if w["finished_at"] == "NOW" else w["finished_at"]} for w in s.watches
    ]
    agents = [
        SimpleNamespace(
            id=f"agent-{i}", name=name, state=harness_state(), steps=3, created_at=now, started_at=now, finished_at=None
        )
        for i, name in enumerate(s.agents, 1)
    ]
    transfers = [
        {
            "id": f"xfer-{i}",
            "filename": name,
            "status": "downloading",
            "percent": 40.0,
            "to_name": "catanzaro",
            "created_at": now.isoformat(),
        }
        for i, name in enumerate(s.transfers, 1)
    ]

    async def list_devices(user_id: str) -> list[SimpleNamespace]:
        return [
            SimpleNamespace(
                id=d[0],
                name=d[1],
                status=DeviceStatus.ONLINE,
                device_type=SimpleNamespace(value=d[2]),
                allow_resource_reporting=False,
                last_seen=now,
            )
            for d in harness.DEVICES
        ]

    def agent_list(user_id: str, state: object = None) -> list[SimpleNamespace]:
        return [a for a in agents if state is None or a.state is state]

    return SituationSources(
        devices=SimpleNamespace(list_devices=list_devices),
        watches=SimpleNamespace(list=lambda user_id: watches),
        agents=SimpleNamespace(list=agent_list),
        transfers=SimpleNamespace(list=lambda user_id: transfers),
    )


def harness_state() -> object:
    from pai.agent.models import AgentState

    return AgentState.RUNNING


async def run_once(planner: object, s: Scenario, in_planner: bool, run: int) -> str:
    config = SituationConfig(enabled=True, in_planner=in_planner)
    service = SituationService.from_config(sources(s), config)
    planner.goal_decomposer.situation = SituationBlock(service)
    planner.goal_decomposer.capability_router.builtin_registry.register(build_situation_capabilities(service)[0])
    planner.goal_decomposer.capability_router.invalidate()
    context = {
        "user_id": harness.USER_ID,
        "session_id": f"situation-{s.id}-{run}",
        "timezone": "Asia/Kolkata",
        "source_device_id": harness.LAPTOP,
    }
    try:
        plan = await planner.create_plan(s.goal, context)
    except Exception as exc:  # noqa: BLE001 - an invalid plan is a result too
        return f"{type(exc).__name__}: {str(exc)[:120]}"
    return judge(s, plan)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--split", choices=("dev", "heldout", "all"), default="all")
    args = parser.parse_args()
    logger.remove()
    chosen = [s for s in SCENARIOS if args.split == "all" or s.held_out == (args.split == "heldout")]
    with tempfile.TemporaryDirectory() as tmp:
        planner = await harness.build_planner(Path(tmp), user_plugins=harness.USER_ENABLED_PLUGINS)
        planner.plan_language = PlanLanguage.SCRIPT
        planner.script_changing_loops = True
        for in_planner in (False, True):
            groups: dict[str, list[int]] = defaultdict(lambda: [0, 0])
            print(f"\n== in_planner: {in_planner} (model {harness.LLM_MODEL}, {args.runs} runs)")
            for s in chosen:
                results = [await run_once(planner, s, in_planner, run) for run in range(args.runs)]
                right = sum(1 for r in results if not r)
                total = groups[s.group.value]
                total[0] += right
                total[1] += args.runs
                why = next((r for r in results if r), "")
                shown = "(held out)" if s.held_out else why[:150]
                print(f"  {s.id:22} {right}/{args.runs}  {shown if why else ''}", flush=True)
            for name, (right, total_runs) in groups.items():
                print(f"  group {name:18} {right}/{total_runs}")


if __name__ == "__main__":
    asyncio.run(main())
