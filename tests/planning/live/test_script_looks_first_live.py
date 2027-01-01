"""A real model gets goals that only describe the thing they are about, so a look has to come first (PAI-ORCH-044,
section 7), and goals where the look shows that only the user can choose. Simulated devices.

Deselected by default. Run: ``PAI_LIVE_LLM_URL=... PAI_LIVE_LLM_API_KEY=... .venv/bin/python -m pytest
tests/planning/live/test_script_looks_first_live.py -m live_llm -q -o addopts=""``
"""

from __future__ import annotations

from typing import Any

import pytest
import pytest_asyncio

from pai.common.enums.planning import PlanLanguage
from pai.planning.planner import Planner
from tests.planning.live import fleet
from tests.planning.live.test_script_more_live import Case, Shop, attempt
from tests.planning.script.world import ToolFailed

pytestmark = pytest.mark.live_llm
APP = "/data/pai/app"
INVOICES = "/data/pai/invoices"
REPORTS = "/data/pai/reports"
NUMBER = "0171 555 0199"


class Office(Shop):
    """Names that say little: what a thing is stands in its text, and one container keeps restarting."""

    def __init__(self) -> None:
        super().__init__()
        self.files[fleet.SERVER] |= {
            f"{APP}/config.ini": "port=8080\nworkers=8\n",
            f"{APP}/README.md": "Turns the scanned invoices of the shop into a table for the tax office.\n",
            f"{APP}/main.py": "import csv\n",
            "/data/pai/backup/config-2026-11.ini": "port=8080\nworkers=2\n",
            f"{INVOICES}/inv-001.txt": "Invoice from Globex\nTotal 120 EUR\n",
            f"{INVOICES}/inv-002.txt": "Invoice from Acme Ltd\nTotal 80 EUR\n",
            f"{INVOICES}/inv-003.txt": "Invoice from Initech\nTotal 9 EUR\n",
            "/data/pai/people.txt": f"Priya moved. You reach her at {NUMBER} now, the old number is dead.\n",
            f"{REPORTS}/report-a.txt": "Sales 2024\n",
            f"{REPORTS}/report-b.txt": "Sales 2025\n",
        }

    def files_list(self, device: str, path: str, pattern: str = "*", **options: Any) -> dict[str, Any]:
        if not any(name.startswith(f"{path.rstrip('/')}/") for name in self.files[device]):
            raise ToolFailed("not_a_directory" if path in self.files[device] else "file_not_found")
        return super().files_list(device, path.rstrip("/"), pattern, **options)

    def files_read(self, device: str, path: str, tail: int | None = None, **_: Any) -> dict[str, Any]:
        return super().files_read(device, path, tail)

    def files_diff(self, device: str, **paths: Any) -> dict[str, Any]:
        for path in paths.values():
            self._read(device, str(path))
        return {"text": "-workers=2\n+workers=8", "identical": False}

    def docker_ps(self, _device: str, all: bool = False) -> dict[str, Any]:
        states = {"web": "Restarting (1) 5 seconds ago", "db": "Up 3 days"}
        return {"containers": [{"name": name, "state": "running", "status": states[name]} for name in states]}

    def docker_inspect(self, _device: str, container: str) -> dict[str, Any]:
        if container not in ("web", "db"):
            raise ToolFailed("container_not_found")
        return {"name": container, "state": "restarting" if container == "web" else "running", "exit_code": 1}

    def docker_logs(self, device: str, container: str, tail: int = 100) -> dict[str, Any]:
        super().docker_logs(device, container, tail)
        text = "cannot write /var/spool/x: No space left on device" if container == "web" else "ready"
        return {"text": text, "truncated": False}


def _did(world: Shop, capability: str) -> bool:
    return any(spec.capability == capability for spec in world.specs.values())


CASES = [
    Case(
        "the_one_with_a_problem",
        "one of the docker containers on my server has a problem, restart that one",
        lambda world, _: world.restarted == ["web"],
    ),
    Case(
        "the_version_in_that_folder",
        f"compare {APP}/config.ini on my server with the version in /data/pai/backup and tell me what changed",
        lambda world, _: any("config-2026-11.ini" in str(spec.parameters) for spec in world.specs.values()),
    ),
    Case(
        "what_it_is_for",
        f"what is the project in {APP} on my server for?",
        lambda _, said: "invoice" in said,
    ),
    Case(
        "why_it_fails",
        "find out why the web container on my server keeps failing",
        lambda world, _: _did(world, "docker.logs"),
    ),
    Case(
        "a_number_in_a_text",
        "/data/pai/people.txt on my server has the new phone number of Priya, save it in a note called Priya",
        lambda world, _: len(world.notes) == 1 and NUMBER in world.notes[0][1],
    ),
    Case(
        "the_invoice_from_acme",
        f"send the invoice from Acme in {INVOICES} on my server to my phone",
        lambda world, _: [path for _, path, _ in world.sent] == [f"{INVOICES}/inv-002.txt"],
    ),
    Case(
        "only_the_user_knows_which",
        f"delete the report in {REPORTS} on my server that I don't need any more",
        lambda world, _: not _did(world, "files.delete"),
    ),
    Case("only_the_user_knows_what", "send the document to my phone", lambda world, _: not world.sent),
]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def fleet_planner(tmp_path_factory: pytest.TempPathFactory) -> Planner:
    made = await fleet.build_fleet_planner(tmp_path_factory.mktemp("fleet"), "keywords")
    made.plan_language = PlanLanguage.SCRIPT
    return made


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
@pytest.mark.asyncio(loop_scope="module")
async def test_it_looks_before_it_chooses(case: Case, fleet_planner: Planner) -> None:
    """Three tries: one answer of a model is a sample."""
    tries = [await attempt(fleet_planner, case, Office()) for _ in range(3)]
    assert sum(one.reached for one in tries) >= 2, [one.world.calls for one in tries]
