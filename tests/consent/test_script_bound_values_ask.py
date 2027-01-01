"""A container from ``docker.ps`` in an action that asks every time (PAI-ORCH-045, 4.5), at the real gate."""

from __future__ import annotations

import pytest

from tests.consent.test_reading_question import Bench, bench

__all__ = ["bench"]

pytestmark = pytest.mark.asyncio

RESTART_ALL = """
for c in server.docker.ps():
    server.docker.restart(c.name)
"""
RESTART_TWICE = """
server.docker.restart("web")
server.docker.restart(server.docker.ps()[0].name)
"""


def _restarted(bench: Bench) -> list[str]:
    return [f["parameters"]["container"] for f in bench.kit.invokes if f["capability"] == "docker.restart"]


async def _past_the_list(bench: Bench) -> None:
    """Allow ``docker.ps``, if it asks."""
    waiting = await bench.waiting()
    if [task.capability for task in waiting] == ["docker.ps"]:
        await bench.confirm(waiting[0])


async def test_every_container_is_its_own_line_and_only_the_allowed_one_is_restarted(bench: Bench) -> None:
    bench.start(RESTART_ALL, changing_loops=True)
    await _past_the_list(bench)
    waiting = await bench.waiting()
    assert sorted(task.parameters["container"] for task in waiting) == ["db", "web"]
    (group,) = (await bench.http.get("/approvals")).json()["groups"]
    assert [item["alone"] for item in group["items"]] == [True, True]
    for item in group["items"]:
        assert item["confirmation"]["allowed_scopes"] == ["once"]
        assert "container" in item["confirmation"]["untrusted_inputs"]
    by_name = {
        item["confirmation"]["parameters_summary"][0]["value_preview"]: item["task_id"] for item in group["items"]
    }
    assert by_name.keys() == {"web", "db"}
    answer = {"approve": [by_name["db"]], "decline": [by_name["web"]]}
    assert (await bench.http.post(f"/approvals/{group['id']}", json=answer)).status_code == 200
    await bench.result()
    assert _restarted(bench) == ["db"]


async def test_an_approval_for_this_session_does_not_cover_a_name_from_a_result(bench: Bench) -> None:
    """The same container, allowed for the session where the plan names it: the one from the list asks all the same."""
    bench.start(RESTART_TWICE, grouped=False)
    first = next(task for task in await bench.waiting() if task.capability == "docker.restart")
    assert first.parameters == {"container": "web"}
    allowed = await bench.confirm(first, scope="session", binding={"mode": "exact", "keys": []})
    assert allowed.status_code == 200, allowed.text
    await _past_the_list(bench)
    (second,) = await bench.waiting()
    assert second.parameters == {"container": "web"}
    assert _restarted(bench) == ["web"]
    await bench.deny(second)
    await bench.result()
    assert _restarted(bench) == ["web"]
