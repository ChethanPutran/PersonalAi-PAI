"""What a script reads, as places for one question (PAI-ORCH-045, section 4.1). Pure code, nothing runs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401 - registers the built-ins' risks
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.places import (
    _WORDS,
    FILES,
    ReadPlace,
    may_be_grouped,
    only_known_values,
    place_of,
    read_steps,
    without_inner,
)
from pai.planning.taint import CONDITION
from tests.planning.live import fleet
from tests.planning.script.fleet_kit import fleet_inputs
from tests.planning.script.test_script_compile import compiled
from tests.planning.script.world import LOGS

REGISTRY = Path(__file__).resolve().parents[3] / "plugin_registry" / "plugins"


@pytest.fixture
async def inputs(tmp_path: Path) -> PlanningInputs:
    """What the planner knows in the simulated fleet."""
    return await fleet_inputs(tmp_path)


def _folder(path: str, device: str = fleet.SERVER) -> ReadPlace:
    return ReadPlace(device_id=device, capability=FILES, folder=path)


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        (f'for f in server.ls("{LOGS}"):\n    print(server.cat(f.path))', {"c1": {LOGS}, "c2": {LOGS}}),
        ('print(server.cat("/data/pai/notes.txt"))', {"c1": {"/data/pai/notes.txt"}}),  # the file, not its folder
        (
            f'files = server.ls("{LOGS}") + server.ls("/data/pai/inbox")\nfor f in files:\n    print(server.cat(f.path))',
            {"c1": {LOGS}, "c2": {"/data/pai/inbox"}, "c3": {LOGS, "/data/pai/inbox"}},
        ),
        ('print(server.cat("/etc/hosts"))\nprint(server.ls("/home/amy"))', {}),  # too wide for one question
        (f'server.open("{LOGS}/x.txt", "w").write("hi")\nserver.rm("{LOGS}/y.txt")', {}),  # only what reads
    ],
)
async def test_the_places_of_a_script(script: str, expected: dict[str, set[str]], inputs: PlanningInputs) -> None:
    found = read_steps(compiled(script, inputs).tasks)
    assert {step: {place.folder for place in one.places} for step, one in found.items()} == expected
    assert all(place.device_id == fleet.SERVER for one in found.values() for place in one.places)


async def test_a_tool_without_a_path_is_a_place_of_its_own(inputs: PlanningInputs) -> None:
    found = read_steps(compiled('print(server.docker.logs("web"))', inputs).tasks)
    ((place,),) = [one.places for one in found.values()]
    assert (place.capability, place.folder, place.text) == ("docker.logs", None, "logs of containers")


async def test_a_step_in_a_loop_is_marked(inputs: PlanningInputs) -> None:
    found = read_steps(compiled(f'for f in server.ls("{LOGS}"):\n    print(server.cat(f.path))', inputs).tasks)
    assert {step: one.in_loop for step, one in found.items()} == {"c1": False, "c2": True}


@pytest.mark.parametrize(
    ("path", "covered"),
    [
        (f"{LOGS}/app.log", True),
        (LOGS, True),
        (f"{LOGS}/2026/a.log", True),
        (f"{LOGS}/./a.log", True),
        (f"{LOGS}//a.log", True),
        (f"{LOGS}/a\nb.log", True),  # a name may be odd, it still lies in the folder
        (f"/{LOGS}/a.log", False),  # `//data` is another path on some systems
        (f"{LOGS}/x/../../secret.txt", False),
        (f"{LOGS}-old/a.log", False),  # only begins like it
        (f"{LOGS}/../secret.txt", False),
        ("/data/pai", False),
        ("logs/app.log", False),
        ("~/logs", False),
        ("", False),
        (None, False),
    ],
)
def test_a_folder_covers_what_is_in_it_and_nothing_else(path: str | None, covered: bool) -> None:
    place = _folder(LOGS)
    assert place_of(fleet.SERVER, "files.read", {"path": path}, [place]) == (place if covered else None)


def test_a_place_is_of_one_device_and_one_kind() -> None:
    places = [_folder(LOGS), ReadPlace(device_id=fleet.SERVER, capability="docker.logs")]
    assert place_of(fleet.LAPTOP, "files.read", {"path": f"{LOGS}/a"}, places) is None
    assert place_of(None, "files.read", {"path": f"{LOGS}/a"}, places) is None
    assert place_of(fleet.SERVER, "docker.inspect", {"container": "web"}, places) is None
    assert place_of(fleet.SERVER, "docker.logs", {"container": "web"}, places) == places[1]


def test_every_path_of_a_call_has_to_be_inside() -> None:
    place = _folder(LOGS)
    inside, outside = f"{LOGS}/a", "/data/pai/notes.txt"
    assert place_of(fleet.SERVER, "files.diff", {"path": inside, "other": inside}, [place]) == place
    assert place_of(fleet.SERVER, "files.diff", {"path": inside, "other": outside}, [place]) is None
    assert place_of(fleet.SERVER, "files.diff", {"path": inside}, [place]) is None
    assert place_of(fleet.SERVER, "files.read_many", {"paths": [inside, outside]}, [place]) is None


def test_a_path_cannot_disguise_the_question() -> None:
    assert _folder("/data/a\nb\u202ec d").text == "/data/a?b?c d"


def test_a_folder_stands_for_those_inside_it() -> None:
    outer, inner, beside = _folder("/data/pai"), _folder(LOGS), _folder("/data/pai-old")
    elsewhere = _folder(LOGS, fleet.LAPTOP)
    assert set(without_inner([inner, outer, beside, elsewhere, inner])) == {outer, beside, elsewhere}


@pytest.mark.parametrize(
    ("capability", "grouped"),
    [
        ("files.read", True),
        ("docker.logs", True),
        ("files.write", False),
        ("files.delete", False),
        ("shell.exec", False),
        ("transfer.send", False),
        ("process.kill", False),
        ("camera.capture", False),
        ("made.up", False),
    ],
)
def test_only_harmless_reading_is_grouped(capability: str, grouped: bool) -> None:
    assert may_be_grouped(capability) is grouped


def test_which_untrusted_values_a_place_answers_for() -> None:
    assert only_known_values(["path"], "files.read")
    assert only_known_values(["path", CONDITION], "files.read")
    assert only_known_values([CONDITION], "docker.logs")
    assert not only_known_values(["pattern"], "files.grep")  # what is searched for came from someone else's text
    assert not only_known_values(["container"], "docker.logs")
    assert not only_known_values(["stage_results"], "files.read")


def test_every_reading_tool_that_asks_has_words() -> None:
    asking = {
        capability["id"]
        for manifest in REGISTRY.glob("*/*/*/manifest.json")
        for capability in json.loads(manifest.read_text())["capabilities"]
        if capability.get("requireConfirmation") and may_be_grouped(capability["id"])
    }
    assert "docker.logs" in asking, "the manifests were not found"
    assert {name for name in asking if not name.startswith("files.")} <= set(_WORDS)
