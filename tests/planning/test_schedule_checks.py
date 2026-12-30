"""Reminders on the user's own calendar (ISS-0474): "at 6pm" asked at 00:25 in India, when UTC is still on the day before."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401
import pai.planning.goal_decomposer as gd
from pai.config.models.prompts import PromptRegistryConfig
from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.models import TaskSpec
from pai.planning.schedule_checks import ScheduleNote, local_time_text, schedule_note
from pai.prompts.registry import PromptRegistry

INDIA = "Asia/Kolkata"
AFTER_MIDNIGHT = datetime(2026, 12, 29, 18, 55, tzinfo=UTC)  # 00:25 on the 30th in India
GOAL = "Remind me to call Mom at 6pm"


def _note(goal: str = GOAL, *, now: datetime = AFTER_MIDNIGHT, history: str = "", told: tuple[str, ...] = (), **params):
    task = TaskSpec(id="task_1", capability="schedule.create", parameters={"title": "Call Mom", **params})
    return schedule_note([task], goal=goal, history=history, now=now, tz_name=INDIA, told=told)


def test_the_local_date_is_the_users_not_the_utc_one():
    assert (
        local_time_text(AFTER_MIDNIGHT, INDIA)
        == "Wednesday 2026-12-30 00:25 (UTC+05:30), tomorrow is Thursday 2026-12-31"
    )
    assert local_time_text(AFTER_MIDNIGHT, "UTC") == "Tuesday 2026-12-29 18:55 (UTC), tomorrow is Wednesday 2026-12-30"
    assert local_time_text(AFTER_MIDNIGHT, "Nowhere/Land") == ""


def test_a_time_on_the_utc_date_is_sent_back_with_the_next_such_time():
    note = _note(repeat="one_shot", when="2026-12-29T18:00:00+05:30")
    assert note is not None
    assert ScheduleNote.IN_THE_PAST in note
    assert "use 2026-12-30T18:00:00+05:30" in note
    assert len(note) <= 300  # longer feedback is clipped before the planner sees it
    # after 6pm the next one is tomorrow; a time without an offset is read in the user's zone
    evening = datetime(2026, 12, 30, 14, 0, tzinfo=UTC)
    assert "use 2026-12-31T18:00:00+05:30" in (_note(repeat="one_shot", when="2026-12-30T18:00:00", now=evening) or "")


@pytest.mark.parametrize(
    "params",
    [
        {"repeat": "one_shot", "when": "2026-12-30T18:00:00+05:30"},
        {"repeat": "one_shot", "when": "2026-12-29T18:54:00Z"},  # a minute late: planning was slow
        {"repeat": "one_shot", "after_seconds": 600},
        {"repeat": "one_shot", "when": {"$ref": {"task": "task_0", "path": "/iso"}}},
        {"repeat": "one_shot", "when": "six"},  # the tool's own check says what is wrong
    ],
)
def test_nothing_to_correct(params):
    assert _note(**params) is None


def test_a_request_without_a_repetition_gets_a_one_time_schedule():
    note = _note(repeat="cron", cron="0 18 * * *") or ""
    assert ScheduleNote.NOT_ASKED_TO_REPEAT in note
    assert len(note) <= 300


@pytest.mark.parametrize(
    "goal",
    [
        "Every weekday at 8am remind me to take my pills.",
        "remind me daily at 9 to stretch",
        "On Mondays at 7 remind me about the bins",
        "water the plants reminder twice a week",
        "remind me once per hour to drink",
        "हर दिन शाम 6 बजे याद दिलाना",  # wording this rule cannot read
    ],
)
def test_a_repetition_the_user_asked_for_is_kept(goal):
    assert _note(goal, repeat="cron", cron="0 18 * * *") is None


def test_a_repetition_named_earlier_in_the_chat_counts():
    assert _note("make it 7pm", history="user: remind me every day at 6pm", repeat="cron", cron="0 19 * * *") is None


def test_tomorrow_is_the_users_tomorrow():
    goal = "Remind me tomorrow at 9am to pay the rent"
    note = _note(goal, repeat="one_shot", when="2027-01-01T09:00:00+05:30") or ""  # what the live model wrote
    assert ScheduleNote.NOT_TOMORROW in note
    assert "use 2026-12-31T09:00:00+05:30" in note
    assert len(note) <= 300
    assert _note(goal, repeat="one_shot", when="2027-01-01T09:00:00+05:30", told=(note,)) is None
    assert _note(goal, repeat="one_shot", when="2026-12-31T03:30:00Z") is None


@pytest.mark.parametrize(
    "goal",
    [
        "Remind me today at 6pm about tomorrow's exam",
        "Remind me the day after tomorrow at 6pm",
        "On Friday, not tomorrow",
    ],
)
def test_tomorrow_that_is_not_the_time_changes_nothing(goal):
    assert _note(goal, repeat="one_shot", when="2027-01-01T18:00:00+05:30") is None


def test_each_note_is_given_once():
    told = (_note(repeat="cron", cron="0 18 * * *"),)
    assert _note(repeat="cron", cron="0 18 * * *", told=told) is None
    told = (_note(repeat="one_shot", when="2026-12-29T18:00:00+05:30"),)
    assert _note(repeat="one_shot", when="2026-12-29T18:00:00+05:30", told=told) is None


def test_the_planner_prompt_shows_the_local_date(monkeypatch):
    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return AFTER_MIDNIGHT.astimezone(tz)

    monkeypatch.setattr(gd, "datetime", _Clock)
    prompts = PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True))
    decomposer = GoalDecomposer.__new__(GoalDecomposer)
    decomposer.prompts = prompts
    decomposer.task_references = decomposer.task_foreach = False
    decomposer.foreach_limits = SimpleNamespace(max_items=20)
    caps = {"schedule.create": {"description": "remind", "parameters": {"type": "object", "properties": {}}}}
    prompt, template = decomposer._render_prompt(goal=GOAL, context={}, capabilities=caps, user_tz=INDIA)
    assert template.version == "v1.3.25"
    assert "THE USER'S LOCAL TIME: Wednesday 2026-12-30 00:25 (UTC+05:30), tomorrow is Thursday" in prompt
