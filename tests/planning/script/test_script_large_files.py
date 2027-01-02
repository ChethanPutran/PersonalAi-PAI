"""Scripts over files that are too big to read: the real Files plugin, real sizes, and nothing left out in silence.

The request that failed on 2027-01-02 is among them (PAI-ORCH-047, ISS-0542).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pai.documents.structure import MAX_PARTS
from pai.llm.models import LLMRequest
from pai.llm.text_budget import DEFAULT_TEXT_CHARS
from pai.orchestration.script_reply import SaidAs, answer_of
from pai.planning.large_values import MAX_INLINE_BYTES, MAX_KEPT_BYTES
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.host import is_cut, seen
from pai.planning.script.models import Printed, ScriptLimits
from pai.planning.script.runner import ScriptRunner
from pai.planning.script.shell_names import FILE_TEXT, READ_AT_MOST, SHELL_TOOLS
from tests.planning.live import fleet
from tests.planning.live.execution.world import Home, folders_in
from tests.planning.script.fleet_kit import fleet_inputs
from tests.planning.script.test_script_compile import compiled
from tests.planning.script.world import LOGS, Ran, run

REPORT = "/data/pai/error_report.txt"
#: The sizes of the day, and one that no device may ever load whole.
SIZES = {"app.log": 17_282_477, "http_access.log": 12_200_000, "debug.log": 6_900_000}
ONE_GB = 1024**3
NOT_EVERYTHING = "Not everything was read"
LINE = "2027-01-02 11:43:00 INFO  request served in 12 ms by worker 3\n"

Logs = Callable[[dict[str, int]], Home]


class Reader:
    """A model that says how much it was given."""

    def __init__(self) -> None:
        self.given: list[int] = []

    async def generate_request(self, request: LLMRequest, *, route: str) -> SimpleNamespace:
        text = request.messages[-1].content.split("<<<BEGIN_TEXT>>>\n")[1].split("\n<<<END_TEXT>>>")[0]
        self.given.append(len(text))
        return SimpleNamespace(content=f"{text.count('ERROR')} errors [{route}]")


@pytest.fixture
async def inputs(tmp_path: Path) -> PlanningInputs:
    """What the planner knows in the simulated fleet."""
    return await fleet_inputs(tmp_path)


@pytest.fixture
def logs(tmp_path: Path) -> Iterator[Logs]:
    """A home whose server has logs of the given sizes, each with an error in its first and in its last line."""

    def made(sizes: dict[str, int]) -> Home:
        home = Home(root=root, llm=Reader())
        folder = root / "server" / LOGS.lstrip("/")
        for old in folder.iterdir():
            old.unlink()
        for name, size in sizes.items():
            error = f"ERROR {name}\n"
            with (folder / name).open("wb") as file:
                file.write((error + LINE * min(20_000, size // len(LINE))).encode()[: size - len(error)])
                file.seek(size - len(error))  # what lies between has no bytes on the disk
                file.write(error.encode())
        return home

    root = tmp_path / "home"
    root.mkdir()
    with folders_in(root):
        yield made


async def done(script: str, inputs: PlanningInputs, home: Home) -> Ran:
    """Run a script that has to work."""
    ran = await run(compiled(script, inputs), home)
    assert not home.broken, home.broken
    assert ran.result.status == "completed", ran.result
    return ran


async def test_the_request_that_failed_now_says_what_it_did_not_read(inputs: PlanningInputs, logs: Logs) -> None:
    home = logs(SIZES)
    script = f"""
largest_logs = server.ls("/data/pai", pattern="*.log", recursive=True, sort="size", limit=3)
summary = ""
for log in largest_logs:
    content = server.cat(log.path)
    summary += f"File: {{log.name}}\\nSummary: {{summarize(content, instruction='List all errors and issues')}}\\n\\n"
server.open("{REPORT}", "w").write(summary)
"""
    await done(script, inputs, home)
    report = home.text_of(fleet.SERVER, REPORT)
    assert report.count("File: ") == report.count(NOT_EVERYTHING) == len(SIZES)
    read = {int(number.replace(",", "")) for number in re.findall(r"the first ([\d,]+) characters", report)}
    assert all(MAX_PARTS * DEFAULT_TEXT_CHARS - 1_000 < number <= READ_AT_MOST for number in read)
    parts = [size for size in home.llm.given if size > DEFAULT_TEXT_CHARS - 100]
    assert len(parts) == MAX_PARTS * len(SIZES) and max(parts) <= DEFAULT_TEXT_CHARS


async def test_searching_finds_the_errors_wherever_they_are(inputs: PlanningInputs, logs: Logs) -> None:
    home = logs({name: READ_AT_MOST * 4 for name in SIZES})
    script = f"""
report = ""
for log in server.ls("{LOGS}", sort="size", limit=3):
    found = server.grep("error|exception|critical|fatal", log.path, ignore_case=True, regex=True)
    report += f"{{log.name}}: {{summarize(found) if found else 'no errors'}}\\n"
server.open("{REPORT}", "w").write(report)
"""
    await done(script, inputs, home)
    report = home.text_of(fleet.SERVER, REPORT)
    assert report.count("2 errors") == len(SIZES)
    assert NOT_EVERYTHING not in report


async def test_the_errors_of_a_log_by_kind(inputs: PlanningInputs, logs: Logs) -> None:
    """The numbers are counted by the device, so a report can hold them as they are (ISS-0545)."""
    home = logs({})
    lines = [f"2027-01-02 10:{n // 60 % 60:02}:{n % 60:02} ERROR disk full for user {n}\n{LINE}" for n in range(3000)]
    (home.root / "server" / LOGS.lstrip("/") / "app.log").write_text("".join(lines) + "ERROR card refused\n")
    script = f"""
path = "{LOGS}/app.log"
print(server.grep_groups("error", path, ignore_case=True))
print(server.grep_count("ERROR", path), server.wc(path).lines)
"""
    ran = await done(script, inputs, home)
    assert isinstance(ran.printed, Printed)
    _, disk, card, numbers = filter(None, ran.printed.text.splitlines())
    assert disk.startswith("  3000 times, 2027-01-02 10:00:00 to ") and card.startswith("  once")
    assert numbers == "3001 6001"


@pytest.mark.parametrize(
    ("output", "number", "cut"),
    [
        ({"matches": 1000, "truncated": True}, 1000, True),  # a plugin that counts only what it returns
        ({"matches": 7, "truncated": False}, 7, False),
        ({"matches": 1000, "truncated": True, "total_matches": 4321, "complete": True}, 4321, False),
        ({"matches": 1000, "truncated": True, "total_matches": 4321, "complete": False}, 4321, True),
        ({"matches": 0, "truncated": False, "total_matches": 0, "complete": True}, 0, False),
    ],
)
def test_a_count_is_over_everything_when_the_plugin_says_so(output: dict[str, Any], number: int, cut: bool) -> None:
    view = next(tool.view for tool in SHELL_TOOLS if tool.name == "grep_count")
    assert seen(view, output) == number
    assert is_cut(view, output) is cut


def test_what_was_not_searched_is_part_of_the_text() -> None:
    view = next(tool.view for tool in SHELL_TOOLS if tool.name == "grep_groups")
    output = {"text": "app.log: 2 matching lines, 1 kind\n", "truncated": True, "note": "Not everything was searched."}
    assert seen(view, output).endswith("\nNot everything was searched.") and is_cut(view, output)


@pytest.mark.parametrize(
    ("size", "characters", "cut"),
    [(2_000, 2_000, False), (READ_AT_MOST, READ_AT_MOST, False), (ONE_GB, READ_AT_MOST, True)],
)
@pytest.mark.parametrize("read", ["server.cat(path)", "server.open(path).read()"])
async def test_a_file_of_any_size_is_read_as_far_as_was_promised(
    read: str, size: int, characters: int, cut: bool, inputs: PlanningInputs, logs: Logs
) -> None:
    home = logs({"app.log": size})
    script = compiled(f'path = "{LOGS}/app.log"\nprint(len({read}))', inputs)
    ran = await run(script, home)
    assert isinstance(ran.printed, Printed) and ran.printed.text == f"{characters}\n"
    (output,) = ran.result.outcomes["c1"].outputs()
    assert is_cut(FILE_TEXT, output) is cut
    said = SimpleNamespace(tool_tasks=script.tasks, failed=[], handled=[], outcomes=ran.result.outcomes)
    answer = await answer_of(ScriptRunner.from_record(script.record), said, not_done=False)
    assert answer.said_as is (SaidAs.MATERIAL if cut else SaidAs.REPLY)  # a length of a part is no answer


def test_what_a_script_reads_fits_what_it_may_hold() -> None:
    assert MAX_INLINE_BYTES < READ_AT_MOST < MAX_KEPT_BYTES <= ScriptLimits().max_value_chars
    hint = next(tool.hint for tool in SHELL_TOOLS if tool.name == "cat")
    assert f"first {READ_AT_MOST // 1000} KB" in hint


async def test_the_last_lines_of_a_huge_log(inputs: PlanningInputs, logs: Logs) -> None:
    home = logs({"app.log": SIZES["app.log"], "web.log": 500})
    path = f"{LOGS}/web.log"
    ran = await done(f'print(summarize(server.cat("{path}", tail=2)))', inputs, home)
    assert isinstance(ran.printed, Printed)
    assert ran.printed.text.startswith("1 errors") and NOT_EVERYTHING not in ran.printed.text  # it asked for 2 lines


@pytest.mark.parametrize(("words", "whole"), [(12_000, True), (20_000, False)])
async def test_letters_of_more_than_one_byte(words: int, whole: bool, inputs: PlanningInputs, logs: Logs) -> None:
    """A file is read in bytes and a text in letters."""
    home = logs({})
    (home.root / "server" / LOGS.lstrip("/") / "hindi.log").write_text("त्रुटि " * words, encoding="utf-8")
    assert (words * len("त्रुटि ".encode()) < READ_AT_MOST) is whole
    ran = await done(f'print(summarize(server.cat("{LOGS}/hindi.log")))', inputs, home)
    assert isinstance(ran.printed, Printed) and (NOT_EVERYTHING not in ran.printed.text) is whole


def _text_log(home: Home, name: str) -> None:
    """A log of 200,000 bytes without a gap."""
    path = home.root / "server" / LOGS.lstrip("/") / name
    path.write_text((LINE * 4_000)[:200_000], encoding="utf-8")


async def test_a_text_over_64_kb_gets_into_a_file(inputs: PlanningInputs, logs: Logs) -> None:
    home = logs({})
    _text_log(home, "app.log")
    script = f'server.open("/data/pai/copy.txt", "w").write(server.cat("{LOGS}/app.log") + "end")'
    await done(script, inputs, home)
    assert len(home.text_of(fleet.SERVER, "/data/pai/copy.txt")) == 200_003


async def test_the_first_lines_of_a_huge_log_may_be_saved(inputs: PlanningInputs, logs: Logs) -> None:
    home = logs({"app.log": SIZES["app.log"]})
    script = f'server.open("/data/pai/first.txt", "w").write(server.cat("{LOGS}/app.log")[:500])'
    await done(script, inputs, home)
    assert len(home.text_of(fleet.SERVER, "/data/pai/first.txt")) == 500


async def test_a_text_no_step_may_hand_on(inputs: PlanningInputs, logs: Logs) -> None:
    home = logs({})
    _text_log(home, "app.log")
    _text_log(home, "web.log")
    script = f"""
both = [server.cat(log.path) for log in server.ls("{LOGS}")]
server.open("/data/pai/all.txt", "w").write(both[0])
server.open("/data/pai/twice.txt", "w").write(both[0] + both[1][:60_000] + both[1][:60_000])
"""
    ran = await run(compiled(script, inputs), home)
    assert "a text gets too long" in str(ran.result)
    assert len(home.text_of(fleet.SERVER, "/data/pai/all.txt")) == 200_000


async def test_a_text_that_is_kept_is_never_cut_in_silence(inputs: PlanningInputs, logs: Logs) -> None:
    home = logs({"app.log": SIZES["app.log"]})
    script = f'server.open("/data/pai/copy.txt", "w").write(server.cat("{LOGS}/app.log") + "end")'
    ran = await run(compiled(script, inputs), home)
    assert ran.result.status != "completed"
    assert home.text_of(fleet.SERVER, "/data/pai/copy.txt") == ""
    assert "value_is_a_part" in str(ran.result) and "with cp" in str(ran.result)


async def test_only_the_summary_gets_the_remark(inputs: PlanningInputs, logs: Logs) -> None:
    """``extract`` is used as a value, so the reply has to say it instead."""
    home = logs({"app.log": SIZES["app.log"]})
    script = compiled(f'print(extract(server.cat("{LOGS}/app.log"), "the number of errors"))', inputs)
    ran = await run(script, home)
    assert isinstance(ran.printed, Printed) and NOT_EVERYTHING not in ran.printed.text
    said: Any = SimpleNamespace(tool_tasks=script.tasks, failed=[], handled=[], outcomes=ran.result.outcomes)
    answer = await answer_of(ScriptRunner.from_record(script.record), said, not_done=False)
    assert answer.said_as is SaidAs.MATERIAL
