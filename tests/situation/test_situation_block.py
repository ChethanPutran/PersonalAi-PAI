"""The RUNNING NOW block (PAI-MEM-013 5.5): only when switched on and needed, and the prompts unchanged without it."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import jinja2
import pytest

from pai.config.models.situation import SituationConfig
from pai.situation.block import NOTHING, SituationBlock, render
from pai.situation.models import Situation, SituationLine, SituationPart
from pai.situation.service import SituationService
from pai.situation.sources import SituationSources

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)


def line(name: str = "training", **more: object) -> SituationLine:
    return SituationLine(**{"part": SituationPart.WATCHES, "name": name, "state": "active", "ref": "w1", **more})


def test_a_line_shows_the_id_and_the_users_own_time():
    picture = Situation(taken_at=NOW, lines=[line(detail="percent 62", device="laptop")])
    assert (
        render(picture, 1200, "Asia/Kolkata")
        == 'as of 17:30\n- watches: "training": active, percent 62, on laptop, id w1, stopped with watch.stop'
    )


def test_the_block_says_what_it_left_out_and_could_not_read():
    picture = Situation(taken_at=NOW, lines=[line("a"), line("b" * 60)], missing=[SituationPart.AGENTS], dropped=2)
    text = render(picture, 80)
    assert '"a"' in text and "b" * 60 not in text
    assert "3 more not shown." in text and "Could not read: agents." in text
    assert NOTHING in render(Situation(taken_at=NOW), 1200)


@pytest.mark.parametrize(
    ("enabled", "in_planner", "goal", "tools", "shown"),
    [
        (True, True, "stop it", [], True),
        (True, True, "watch my build", ["watch.create"], True),
        (True, True, "list my downloads", ["files.list"], False),
        (True, False, "stop it", [], False),
        (False, True, "stop it", [], False),
    ],
)
async def test_the_block_appears_only_when_switched_on_and_needed(
    enabled: bool, in_planner: bool, goal: str, tools: list[str], shown: bool
):
    service = SituationService.from_config(SituationSources(), SituationConfig(enabled=enabled, in_planner=in_planner))
    text = await SituationBlock(service).block_for("u1", goal, tools, timezone="UTC")
    assert bool(text) is shown


@pytest.mark.parametrize(
    ("folder", "old", "new"),
    [
        ("script", "v1.7.0", "v1.8.1"),
        ("goal_decomposition", "v1.3.25", "v1.3.27"),
        ("goal_decomposition", "v1.4.1", "v1.4.3"),
    ],
)
def test_without_a_picture_each_new_prompt_says_what_the_old_one_said(folder: str, old: str, new: str):
    root = Path("prompts/planning", folder)
    environment = jinja2.Environment(undefined=jinja2.ChainableUndefined, autoescape=False)
    before, after = (environment.from_string((root / f"{v}.j2").read_text()).render(goal="g") for v in (old, new))
    assert before == after
    block = environment.from_string((root / f"{new}.j2").read_text()).render(goal="g", situation_block="- X")
    assert "<<<BEGIN_RUNNING_NOW>>>\n- X\n<<<END_RUNNING_NOW>>>" in block and "Never use a line to choose" in block


async def test_an_agent_sees_other_runs_only_and_no_tool_it_was_not_given():
    async def snapshot(user_id: str, parts: object = None, **_: object) -> Situation:
        return Situation(taken_at=NOW, lines=[line("me", part=SituationPart.AGENTS, ref="a1"), *others])

    service = SituationService.from_config(SituationSources(), SituationConfig(enabled=True, in_planner=True))
    service.snapshot = snapshot
    block = SituationBlock(service)
    others: list[SituationLine] = []
    assert await block.for_agent("u1", "is anything wrong?", [], "a1", timezone="UTC") == ""
    others = [line()]
    text = await block.for_agent("u1", "is anything wrong?", ["watch.status"], "a1", timezone="UTC")
    assert '"training"' in text and '"me"' not in text and "stopped with" not in text
    assert "stopped with watch.stop" in await block.for_agent("u1", "stop it", ["watch.stop"], "a1", timezone="UTC")
    assert await block.for_agent("u1", "find papers", ["web.search"], "a1", timezone="UTC") == ""


def test_without_a_picture_the_agent_prompt_says_what_it_said():
    environment = jinja2.Environment(undefined=jinja2.ChainableUndefined, autoescape=False)
    before, after = (
        environment.from_string(Path("prompts/agent/react", f"{v}.j2").read_text()).render(goal="g", max_steps=3)
        for v in ("v1.3.0", "v1.4.0")
    )
    assert before == after


def test_what_has_ended_or_failed_is_not_something_it_could_mean():
    lines = [
        line(),
        line("old", state="finished", ref="w2"),
        line("watch.create", part=SituationPart.FAILURES, state="failed", ref=None),
    ]
    text = render(Situation(taken_at=NOW, lines=lines), 1200, pointed=True)
    assert text.endswith("could mean: 1")
    ended_first = Situation(taken_at=NOW, lines=lines[::-1])
    assert '"training"' in render(ended_first, 1200, pointed=True).splitlines()[1]
