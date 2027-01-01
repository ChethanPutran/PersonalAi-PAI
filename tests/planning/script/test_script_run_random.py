"""Random scripts, run by PAI with random delays, do exactly what Python does with the same script."""

from __future__ import annotations

import contextlib
import functools
import io
import json
import random
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.check import parse_script
from pai.planning.script.compile import ScriptNotSupported
from pai.planning.script.models import Printed, ScriptLimits
from pai.planning.script.program import Program
from pai.planning.script.runner import ScriptRunner
from tests.planning.live import fleet
from tests.planning.script.fleet_kit import fleet_inputs
from tests.planning.script.test_script_compile import compiled
from tests.planning.script.world import LOGS, AskedWorld, ToolFailed, World, run

SCRIPTS = 150
TRIAL: list[dict[str, str]] = json.loads(
    (Path(__file__).parent / "data" / "trial_scripts.json").read_text(encoding="utf-8")
)
READERS = ("files.list", "files.read", "files.grep", "docker.logs")


class _Asked(Exception):
    """The script asked the user something, which ends it."""


@dataclass
class Writer:
    """Writes one random script. What it calls in a loop only reads, as the compiler takes them today."""

    rng: random.Random
    attempts: bool = True  # also `try`
    lines: list[str] = field(default_factory=list)
    texts: list[str] = field(default_factory=lambda: ["'start'"])
    lists: list[str] = field(default_factory=list)
    made: list[str] = field(default_factory=lambda: ["/data/pai/notes.txt"])
    count: int = 0

    def script(self) -> str:
        """The text of the script."""
        self.lines += ["def both(one, two):", "    return summarize(one + two)", "state = 'new'"]
        self.texts.append("state")
        self._listing()
        ways = [self._listing, self._read, self._count, self._write, self._notify, self._copy, self._both, self._stop]
        ways += [self._branch, self._loop, *([self._attempt] if self.attempts else [])]
        for _ in range(self.rng.randint(3, 9)):
            self.rng.choice(ways)()
        self.lines.append(f"print({', '.join(self.texts)})")
        return "\n".join(self.lines)

    def _name(self, into: list[str]) -> str:
        self.count += 1
        into.append(f"v{self.count}")
        return into[-1]

    def _text(self) -> str:
        files = self.rng.choice(self.lists)
        return self.rng.choice(
            (
                self.rng.choice(self.texts),
                f"{files}[0].name",
                f"f'{{len({files})}} files, {{sum(f.size for f in {files})}} bytes'",
                f"', '.join(f.name for f in {files} if f.size > {self.rng.randint(0, 40)})",
                f"str({self.rng.choice(self.texts)}).upper()[:40]",
            )
        )

    def _listing(self) -> None:
        options = self.rng.choice(("", ", pattern='*.log'", ", sort='size'"))
        name = self._name([])
        self.lines.append(f"{name} = server.ls('{LOGS}'{options})")
        self.lists.append(name)

    def _path(self) -> str:
        files = self.rng.choice(self.lists)
        return self.rng.choice(
            (f"{files}[0].path", f"max({files}, key=lambda f: f.size).path", repr(self.rng.choice(self.made)))
        )

    def _read(self) -> None:
        path = self._path()
        self.lines.append(f"{self._name(self.texts)} = server.cat({path})")

    def _count(self) -> None:
        path = self._path()
        self.lines.append(f"{self._name(self.texts)} = server.grep_count('o', {path})")

    def _both(self) -> None:
        one, two = self._text(), self._text()
        self.lines.append(f"{self._name(self.texts)} = both(str({one}), str({two}))")

    def _write(self) -> None:
        path = self.rng.choice((*self.made, f"/data/pai/out{self.count}.txt", f"{LOGS}/new{self.count}.log"))
        mode = self.rng.choice("wa")
        self.lines.append(f"server.open('{path}', '{mode}').write(str({self._text()}))")
        self.made.append(path)

    def _copy(self) -> None:
        self.count += 1
        target = f"/data/pai/copy{self.count}.txt"
        self.lines.append(f"server.cp({self._path()}, '{target}')")
        self.made.append(target)

    def _notify(self) -> None:
        self.lines.append(f"{self.rng.choice(('phone', 'laptop'))}.notify('t', str({self._text()}))")

    def _block(self) -> None:
        """One to three statements under the line before. Names and files of the block are not used after it."""
        outside, texts, lists, made = self.lines, list(self.texts), list(self.lists), list(self.made)
        self.lines = []
        for _ in range(self.rng.randint(1, 3)):
            self.rng.choice((self._listing, self._read, self._count, self._write, self._notify, self._copy))()
        if self.rng.random() < 0.6:
            self.lines.append(f"state = str({self._text()})")
        self.lines = outside + [f"    {line}" for line in self.lines]
        self.texts, self.lists, self.made = texts, lists, made

    def _branch(self) -> None:
        self.lines.append(f"if len(str({self._text()})) % 3 == 0:")
        self._block()
        if self.rng.random() < 0.6:
            self.lines.append("else:")
            self._block()

    def _attempt(self) -> None:
        self.lines.append("try:")
        self._block()
        if self.rng.random() < 0.5:
            self.lines.append("    text = server.cat('/data/pai/missing.txt')")
        self.lines.append("except ToolError as error:")
        self.lines.append("    state = str(error)")
        self._block()
        if self.rng.random() < 0.4:
            self.lines.append("else:")
            self._block()

    def _loop(self) -> None:
        """A tool is called for every listed file; only the list that comes out is used after it."""
        files, number, word = self.rng.choice(self.lists), self.count, self.rng.choice("oEx")
        rows = self._name(self.texts)
        if self.rng.random() < 0.3:
            self.lines.append(f"{rows} = [server.grep_count('{word}', f.path) for f in {files} if f.size > {number}]")
            return
        self.lines += [f"{rows} = []", f"for file in {files}:"]
        if self.rng.random() < 0.4:
            self.lines += [f"    if file.size < {self.rng.randint(0, 40)}:", "        continue"]
        self.lines.append(f"    found = server.grep_count('{word}', file.path)")
        if self.rng.random() < 0.5:
            self.lines += ["    if found > 1:", "        found = server.cat(file.path)[:9]"]
        if self.attempts and self.rng.random() < 0.5:
            path = self.rng.choice(("file.path", "'/data/pai/missing.txt'"))
            self.lines += ["    try:", f"        found = f'{{found}} {{summarize(server.cat({path}))}}'"]
            self.lines += ["    except ToolError as problem:", f"        {rows}.append(str(problem))"]
        if self.rng.random() < 0.3:
            self.lines += [
                "    for word in ['o', 'ERROR']:",
                f"        {rows}.append(server.grep_count(word, file.path))",
            ]
        self.lines.append(f"    {rows}.append((file.name, found))")

    def _stop(self) -> None:
        self.lines += [f"if len(str({self._text()})) % 5 == 0:", "    ask('Which one?')"]


def in_python(script: str, world: World) -> tuple[str, bool]:
    """Run a generated script with Python itself, one call after the other. What it printed, and whether it asked."""

    def listing(path: str, **options: Any) -> list[SimpleNamespace]:
        items = world.files_list(fleet.SERVER, path, **options)["items"]
        return [SimpleNamespace(name=row["name"], size=row["size"], path=f"{path}/{row['name']}") for row in items]

    def opened(path: str, mode: str) -> SimpleNamespace:
        return SimpleNamespace(write=lambda text: world.files_write(fleet.SERVER, path, text, append=mode == "a"))

    def ask(_question: str) -> None:
        raise _Asked

    def notify(device: str) -> SimpleNamespace:
        return SimpleNamespace(notify=lambda title, text: world.notifications_send(device, title, text))

    server = SimpleNamespace(
        ls=listing,
        cat=lambda path: world.files_read(fleet.SERVER, path)["content"],
        grep_count=lambda pattern, path: world.files_grep(fleet.SERVER, pattern, path)["matches"],
        cp=lambda source, target: world.files_copy(fleet.SERVER, source, target),
        rm=lambda path: world.files_delete(fleet.SERVER, path),
        open=opened,
    )
    names = {
        "server": server,
        "phone": notify(fleet.PHONE),
        "laptop": notify(fleet.LAPTOP),
        "summarize": lambda text: world.text_summarize(None, text)["text"],
        "ask": ask,
        "ToolError": ToolFailed,
    }
    captured, asked = io.StringIO(), False
    with contextlib.redirect_stdout(captured):
        try:
            exec(script, names)
        except _Asked:
            asked = True
    return captured.getvalue(), asked


@pytest.fixture
async def inputs(tmp_path: Path) -> PlanningInputs:
    """What the planner knows in the simulated fleet."""
    return await fleet_inputs(tmp_path)


@pytest.mark.parametrize("by_user", [False, True])
@pytest.mark.parametrize("first", range(0, 4 * SCRIPTS, SCRIPTS))
async def test_pai_does_what_python_does(first: int, by_user: bool, inputs: PlanningInputs) -> None:
    """``by_user``: somebody has to allow every step, and answers in any order (PAI-ORCH-045, 4.2)."""
    asked_times = 0
    for seed in range(first, first + SCRIPTS):
        rng = random.Random(seed)
        script = Writer(rng).script()
        plain = World()
        text, asked = in_python(script, plain)
        kind = functools.partial(AskedWorld, rng=rng) if by_user else World
        ran = await run(compiled(script, inputs), kind(slow=lambda rng=rng: rng.randint(0, 6)))
        where = f"seed {seed}\n{script}\n{ran.result}"
        assert ran.result.status == "completed", where
        assert ran.world.files == plain.files, where
        assert sorted(ran.world.notified) == sorted(plain.notified), where
        assert isinstance(ran.printed, Printed), where
        assert (ran.printed.text, bool(ran.printed.question)) == (text, asked), where
        asked_times += asked
    assert 10 < asked_times < SCRIPTS - 10, "the scripts have to be of both kinds"


class Unchanged(World):
    """Its files stay as they are, so a write that is left out changes no later listing."""

    def files_write(self, device: str, path: str, content: str, append: bool = False) -> dict[str, Any]:
        return {"path": path, "bytes_written": len(content)}

    def files_copy(self, device: str, source: str, destination: str) -> dict[str, Any]:
        return {"source": source, "destination": destination}


async def test_a_failed_read_changes_no_other_value(inputs: PlanningInputs) -> None:
    """What still runs after a failure gets the values it would have got without it. (``try`` is there to change them.)"""
    skipped = 0
    for seed in range(SCRIPTS):
        rng = random.Random(seed)
        plan = compiled(Writer(rng, attempts=False).script(), inputs)
        fails = rng.choice([task.id for task in plan.tasks if task.capability in READERS])
        whole = await run(plan, Unchanged())
        broken = await run(plan, Unchanged(fails={fails}))
        for name, spec in broken.world.specs.items():
            same = whole.world.specs.get(name)
            assert same is not None and same.parameters == spec.parameters, (seed, name, fails)
        gaps = sum(outcome.rounds.failed for outcome in broken.result.outcomes.values() if outcome.rounds)
        skipped += len(broken.result.skipped) + gaps
    assert skipped > SCRIPTS / 3, "the failures have to matter"


async def test_a_stored_script_has_the_calls_it_was_compiled_with(inputs: PlanningInputs) -> None:
    """The record alone is enough: the tools and devices of the planner are not looked up again."""
    again = 0
    for entry in TRIAL:
        try:
            plan = compiled(entry["script"], inputs)
        except (ScriptNotSupported, AssertionError):  # not for this phase, or refused by the checks
            continue
        ScriptRunner.from_record(plan.record)
        made = parse_script(plan.record.text, plan.record.table, ScriptLimits())
        assert isinstance(made, Program)
        lines = {call.id: call.line for call in made.calls}
        assert {task.id: task.script.line for task in plan.tasks if task.script}.items() <= lines.items()
        again += 1
    assert again >= 28
