"""Answers that need no model (PAI-MEM-013 7.3)."""

from datetime import UTC, datetime

import pytest

from pai.planning.models import Plan, TaskSpec
from pai.situation.direct import answer, plan_of
from pai.situation.models import Situation, SituationLine, SituationPart

NOW = datetime(2027, 1, 2, 10, 0, tzinfo=UTC)


def watch(name: str = "training", state: str = "active") -> SituationLine:
    return SituationLine(part=SituationPart.WATCHES, name=name, state=state, ref=f"wch_{name}")


def picture(*lines: SituationLine, missing: tuple[SituationPart, ...] = ()) -> Situation:
    return Situation(taken_at=NOW, lines=list(lines), missing=list(missing))


def test_stop_it_acts_only_when_exactly_one_job_runs():
    failed = SituationLine(part=SituationPart.FAILURES, name="watch.create", state="failed")
    found = answer("stop it", picture(watch(), watch("old", "finished"), failed))
    assert (found.capability, found.parameters) == ("watch.stop", {"watch_id": "training"})


def test_stop_it_asks_when_several_run_and_says_when_none_does():
    asked = answer("please stop that one", picture(watch("alpha"), watch("bert")))
    assert not asked.capability and "alpha" in asked.reply and "bert" in asked.reply
    assert answer("cancel it", picture(watch("old", "finished"))).reply == "Nothing is running that I could stop."


@pytest.mark.parametrize("part", [SituationPart.WAITING, SituationPart.WORK, SituationPart.SCHEDULES])
def test_stop_it_goes_to_the_planner_when_it_could_mean_something_else(part):
    other = SituationLine(part=part, name="x", state="running", ref="t1")
    assert answer("stop it", picture(watch(), other)) is None
    assert answer("stop it", picture(watch(), missing=(SituationPart.AGENTS,))) is None


@pytest.mark.parametrize("goal", ["stop it and delete the log", "stop the music", "how is my day going?", "hello"])
def test_a_longer_or_other_message_is_left_to_the_planner(goal):
    assert answer(goal, picture(watch())) is None


def test_how_and_the_overview_are_sentences():
    device = SituationLine(part=SituationPart.DEVICES, name="box", state="online", detail="server")
    assert 'watch "training": active' in answer("how is it going?", picture(watch())).reply
    whole = answer("is anything wrong?", picture(device)).reply
    assert whole == "Nothing needs your attention.\n\nOnline: box."


def test_a_stop_is_a_step_and_the_reply_waits_for_it():
    plain = Plan(goal="stop it", tasks=[TaskSpec(id="task_1", capability="chat.reply")])
    plan = plan_of(answer("stop it", picture(watch())), plain)
    assert [t.capability for t in plan.tasks] == ["watch.stop", "chat.reply"]
    assert plan.tasks[1].depends_on == ["stop"] and "answer" not in plan.tasks[1].parameters
