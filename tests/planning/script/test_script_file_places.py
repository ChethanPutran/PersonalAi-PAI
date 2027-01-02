"""Where a file goes that a script makes: where the user said, otherwise PAI's Documents (PAI-ORCH-047, section 6)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio

from pai.orchestration.script_reply import SaidAs, answer_of
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.catalogue import ScriptCatalogue
from pai.planning.script.check import parse_script
from pai.planning.script.file_places import can_be_document, is_allowed, is_place_given, kept_in_documents
from pai.planning.script.models import ScriptIssue, ScriptLimits
from pai.planning.script.program import Program
from pai.planning.script.runner import ScriptRunner
from tests.planning.live import fleet
from tests.planning.live.execution.world import Home, folders_in
from tests.planning.script.fleet_kit import check, fleet_inputs, texts
from tests.planning.script.test_script_compile import compiled
from tests.planning.script.test_script_large_files import done

#: The request of 2027-01-02.
FAILED_REQUEST = (
    "On my server, find the 3 largest log files under /data/pai, summarize the errors in each, "
    "write the summary to a file called error_report.txt"
)
WRITE = "server.open('{path}', 'w').write(str(server.df()))"
KEEP = "document.open('report.txt', 'w').write(str(server.df()))"


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def inputs(tmp_path_factory: pytest.TempPathFactory) -> PlanningInputs:
    """What the planner knows in the simulated fleet."""
    return await fleet_inputs(tmp_path_factory.mktemp("fleet"))


@pytest.mark.parametrize(
    "goal",
    [
        FAILED_REQUEST,
        "Write a report about the disks of my server",
        "check the disks on my server and save the result as report.txt",
        "Summarize the logs in /data/logs, then write report.md",
        "make a file report.txt with the running containers",
        "Create a report of the errors",
    ],
)
def test_no_place_is_given(goal: str, inputs: PlanningInputs) -> None:
    assert not is_place_given(goal, ScriptCatalogue(inputs, fleet.LAPTOP).devices)


@pytest.mark.parametrize(
    "goal",
    [
        "On my server, create report.txt with the free space",
        "save the free space to my laptop as report.txt",
        "find the errors and write a report on the server",
        "write the errors to /data/pai/report.txt",
        "find the largest log and save a report next to it",
        "save a report in the Documents folder of my laptop",
        "Look at the logs and add what you find to report.txt",
        "what is the free space of my server",
        "",
    ],
)
def test_a_place_is_given_or_it_cannot_be_told(goal: str, inputs: PlanningInputs) -> None:
    assert is_place_given(goal, ScriptCatalogue(inputs, fleet.LAPTOP).devices)


def moved(script: str, goal: str, inputs: PlanningInputs) -> str:
    """The script as it is checked and run."""
    catalogue = ScriptCatalogue(inputs, fleet.LAPTOP)

    def parse(text: str) -> Program | list[ScriptIssue]:
        return parse_script(text, catalogue, ScriptLimits())

    program = parse(script)
    assert isinstance(program, Program), program
    return kept_in_documents(script, program, catalogue, goal, parse)


@pytest.mark.parametrize(
    ("script", "kept"),
    [
        (WRITE.format(path="/data/pai/report.txt"), KEEP.replace("'report.txt'", '"report.txt"')),
        (
            "n = len(server.ls('/data/pai'))\nwith server.open('/data/pai/r.txt', 'w') as f:\n    f.write(f'{n}')\nprint('It is in /data/pai/r.txt')",
            "n = len(server.ls('/data/pai'))\nwith document.open(\"r.txt\", 'w') as f:\n    f.write(f'{n}')\nprint('It is in r.txt')",
        ),
        (
            "for d in server.docker.ps():\n    server.open(f'{server.root}/ä_{d.name}.md', 'w').write(d.state)",
            "for d in server.docker.ps():\n    document.open(f'{server.root}/ä_{d.name}.md', 'w').write(d.state)",
        ),
        (  # as the local model wrote it
            "n = len(server.ls('/data/pai'))\nserver.open(server.root + '/r.txt', 'w').write(f'{n}')",
            "n = len(server.ls('/data/pai'))\ndocument.open(\"r.txt\", 'w').write(f'{n}')",
        ),
        (
            "p = server.root + '/r.txt'\nn = len(server.ls('/data/pai'))\nserver.open(p, 'w').write(f'{n}')",
            "p = server.root + '/r.txt'\nn = len(server.ls('/data/pai'))\ndocument.open(\"r.txt\", 'w').write(f'{n}')",
        ),
        (
            "n = len(server.ls('/data/pai'))\nserver.open(server.root +\n  '/r.txt', 'w').write(f'{n}')",
            "n = len(server.ls('/data/pai'))\ndocument.open(server.root +\n  '/r.txt', 'w').write(f'{n}')",
        ),
    ],
)
def test_a_file_without_a_place_goes_to_documents(script: str, kept: str, inputs: PlanningInputs) -> None:
    assert moved(script, FAILED_REQUEST, inputs) == kept
    assert not check(kept, inputs, FAILED_REQUEST)


@pytest.mark.parametrize(
    ("script", "goal"),
    [
        (WRITE.format(path="/data/pai/report.txt"), "write a report on my server about its disks"),
        (WRITE.format(path="/data/pai/report.txt"), "save the free space in /data/pai/report.txt"),
        (WRITE.format(path="/data/pai/backup.sh"), "write a backup script"),  # Documents takes no programs
        (
            WRITE.format(path="/data/pai/r.txt") + "\nserver.send('/data/pai/r.txt', to=phone)",
            "make a report of the disks, then send it to my phone",
        ),
        ("p = server.root + '/a.txt'\nserver.open(p, 'w').write('x')\nprint(server.cat(p))", "write a file"),
        ("server.open('/data/pai/a.txt', 'a').write('x')", "write a line"),
        ("server.open('/data/pai/a.txt', 'w').write('x')", "On the server there is no file yet. Make a file a.txt"),
        ("document = 1\nserver.open('/data/pai/a.txt', 'w').write(str(document))", "write a file"),
        (
            "@every('day 07:00')\ndef f():\n    server.open('/data/pai/r.md', 'w').write(str(server.df()))",
            "every morning at 7 write a report about the disks",
        ),
    ],
)
def test_a_file_that_stays_on_the_device(script: str, goal: str, inputs: PlanningInputs) -> None:
    assert moved(script, goal, inputs) == script


def test_without_the_documents_plugin_it_stays_on_the_device(inputs: PlanningInputs) -> None:
    few = {name: entry for name, entry in inputs.capabilities.items() if not name.startswith("document.")}
    without = inputs.model_copy(update={"capabilities": few, "shown": few})
    script = WRITE.format(path="/data/pai/report.txt")
    assert moved(script, FAILED_REQUEST, without) == script


def test_a_folder_that_is_not_allowed_is_told_before_anything_runs(inputs: PlanningInputs) -> None:
    (server,) = (one for one in ScriptCatalogue(inputs, fleet.LAPTOP).devices if one.name == "server")
    closed = server.model_copy(update={"allowed": ("/data/pai", "/tmp/pai")})
    assert is_allowed("/data/pai/a.txt", closed) and is_allowed("/tmp/pai", closed)
    assert not is_allowed("/home/amy/a.txt", closed) and not is_allowed("/data/pai2/a.txt", closed)
    assert is_allowed("/home/amy/a.txt", server.model_copy(update={"allowed": ()}))  # the device decides
    found = texts(check("server.open(server.home + '/r.txt', 'w').write('x')", inputs, "create r.txt on my server"))
    assert "PAI may not use files in /home/pai on server" in found and "/data/pai, /tmp/pai" in found


@pytest.mark.parametrize(
    ("name", "fits"), [("a.txt", True), ("a.docx", True), ("a.pdf", False), ("a.sh", False), ("a", False)]
)
def test_what_documents_takes(name: str, fits: bool) -> None:
    assert can_be_document(f"/data/{name}") is fits


@pytest.mark.parametrize(
    ("said", "said_as", "added"),
    [
        ("print('The report is ready.')", SaidAs.REPLY, True),
        ("print('The report is in your Documents.')", SaidAs.REPLY, False),
        ("print('The report is on the server.')", SaidAs.MATERIAL, True),  # the model puts that right
        ("", SaidAs.MATERIAL, True),
    ],
)
async def test_the_answer_says_where_the_file_is(
    said: str, said_as: SaidAs, added: bool, inputs: PlanningInputs, tmp_path: Path
) -> None:
    with folders_in(tmp_path):
        home = Home(root=tmp_path)
        script = compiled(f"{KEEP}\n{said}", inputs)
        ran = await done(f"{KEEP}\n{said}", inputs, home)
        run = SimpleNamespace(tool_tasks=script.tasks, failed=[], handled=[], outcomes=ran.result.outcomes)
        answer = await answer_of(ScriptRunner.from_record(script.record), run, not_done=False)
    assert script.tasks[1].capability == "document.create" and script.tasks[1].parameters["name"] == "report.txt"
    assert list(home.documents) == ["report.txt"]
    assert answer.said_as is said_as
    assert ("report.txt is in your Documents in PAI." in answer.text) is added
