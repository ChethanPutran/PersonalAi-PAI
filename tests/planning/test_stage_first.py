"""Try one stage before asking (PAI-ORCH-034, section 4.5).

When the plan would become a question only because a value comes from a result (which file a listing shows, the text an
earlier step returns) and the strategy offers `plan.continue`, the planner plans once more for a read-only first stage.
The question is asked only if that attempt fails, and a probe stage never holds a step that changes something or asks
first."""

import asyncio
import json
from types import SimpleNamespace

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401
from pai.planning.coverage import coverage_issues, device_issues
from pai.planning.goal_decomposer import CHAT_ASK_CAPABILITY_ID, PlanValidationError, StageFirstSuggested
from pai.planning.models import TaskSpec
from pai.planning.plan_verifier import PlanVerifier
from pai.planning.planner import FILE_FROM_TEXT, Planner
from pai.planning.stage_first import (
    PROBE_CAPABILITY_IDS,
    STAGE_FIRST_MARK,
    probe_problems,
    stage_first_feedback,
    tried_stage_first,
)
from pai.planning.staging import OFFER_CONTINUE_CONTEXT_KEY, continue_offered
from pai.security.risk.registry import CAPABILITY_RISK_REGISTRY

STAGED = {"user_id": "u", OFFER_CONTINUE_CONTEXT_KEY: True}
SINGLE = {"user_id": "u", OFFER_CONTINUE_CONTEXT_KEY: False}
PATH_ERROR = f"Task task_2: 'path' {FILE_FROM_TEXT} (task_1), not text"


def t(id_, cap, deps=(), **params):
    return TaskSpec(id=id_, capability=cap, parameters=params, depends_on=list(deps))


def LIST_THEN_CONTINUE():
    return [
        t("task_1", "files.list", path="/data/pai", sort="modified", order="desc", limit=1),
        t("task_2", "plan.continue", ["task_1"], reason="needs the newest file's name"),
    ]


class _Decomposer:
    """Raises or returns the scripted answers in order and records the feedback it was given."""

    def __init__(self, *answers, entries=None):
        self.answers, self.calls = list(answers), []
        self.capability_router = _Router(entries) if entries is not None else None

    async def decompose(self, goal, context=None, *, _show_all=False):
        self.calls.append((context or {}).get("plan_feedback"))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class _Router:
    def __init__(self, entries):
        self.entries = entries

    async def describe_capabilities_with_schema(self, user_id):
        return self.entries


def _planner(decomposer):
    p = Planner.__new__(Planner)
    p._event_bus = None
    p.goal_decomposer = decomposer
    p.verifier = PlanVerifier(None)

    async def _noop(*a, **k):
        return None

    p._publish = _noop
    return p


def _plan(dec, goal="hash the newest pdf in /data/pai", context=STAGED):
    return asyncio.run(_planner(dec).create_plan(goal, dict(context)))


# ---------------------------------------------------------------- pure rules


def test_continue_is_offered_by_the_strategy_or_the_default_and_never_in_the_last_stage():
    assert continue_offered({OFFER_CONTINUE_CONTEXT_KEY: True}, False)
    assert not continue_offered({OFFER_CONTINUE_CONTEXT_KEY: False}, True)
    assert continue_offered({}, True) and not continue_offered({}, False)
    assert not continue_offered({OFFER_CONTINUE_CONTEXT_KEY: True, "stage": 2, "max_stages": 2}, True)
    assert continue_offered({OFFER_CONTINUE_CONTEXT_KEY: True, "stage": 2, "max_stages": 3}, True)


def test_a_probe_stage_holds_only_listed_readers_that_never_ask():
    assert probe_problems(LIST_THEN_CONTINUE()) == []
    assert probe_problems([*LIST_THEN_CONTINUE(), t("r", "chat.reply")]) == []
    for cap in ("files.write", "files.delete", "shell.exec", "transfer.send", "camera.capture", "notes.create"):
        assert probe_problems([t("x", cap), t("c", "plan.continue")]) == [f"x ({cap})"]
    # a reader whose manifest asks first is not a probe step either
    assert probe_problems(LIST_THEN_CONTINUE(), {"files.list": {"requires_confirmation": True}}) == [
        "task_1 (files.list)"
    ]


def test_no_probe_capability_is_high_risk_or_a_known_asking_one():
    from pai.common.enums.permission import RiskLevel

    for cap in PROBE_CAPABILITY_IDS:
        assert CAPABILITY_RISK_REGISTRY.get(cap, RiskLevel.MEDIUM) in (RiskLevel.LOW, RiskLevel.MEDIUM), cap
    assert not {"web.get_page_metadata", "web.resolve_url", "image.describe"} & PROBE_CAPABILITY_IDS


def test_the_note_is_recognised_in_later_feedback():
    note = stage_first_feedback("which file(s) to use")
    assert STAGE_FIRST_MARK in note and "plan.continue" in note
    assert tried_stage_first(["x", note]) and not tried_stage_first(["x"]) and not tried_stage_first(None)


def test_a_first_stage_is_not_reported_for_steps_its_next_stage_will_plan():
    goal = "find the newest log in /data/pai and save its last lines to a file in /data/pai/out.txt"
    assert coverage_issues(goal, [t("a", "files.list", path="/data/pai")])  # the whole plan: a gap
    assert coverage_issues(goal, LIST_THEN_CONTINUE()) == []  # a first stage: the save comes next
    devices = [{"id": "d1", "name": "catanzaro"}]
    goal = "copy the newest log to catanzaro"
    assert device_issues(goal, LIST_THEN_CONTINUE(), devices) == []
    # a first stage that ACTS is still checked: it must run where the user said
    acting = [t("w", "files.write", path="/x", content="y"), t("c", "plan.continue", ["w"])]
    assert device_issues(goal, acting, devices)


# ---------------------------------------------------------------- a file the listing would choose (Planner._ask_for_paths)


def test_a_file_only_a_listing_can_choose_is_looked_up_first_instead_of_asked():
    dec = _Decomposer(PlanValidationError(PATH_ERROR), PlanValidationError(PATH_ERROR), LIST_THEN_CONTINUE())
    plan = _plan(dec)
    assert [x.capability for x in plan.tasks] == ["files.list", "plan.continue"]  # no reply: it comes with stage two
    assert plan.metadata["stage_first"] == "staged" and "asked" not in plan.metadata
    assert len(dec.calls) == 3 and tried_stage_first(dec.calls[2])
    assert "plan_feedback" not in plan.context


def test_without_a_stage_to_offer_the_user_is_asked_as_before():
    dec = _Decomposer(PlanValidationError(PATH_ERROR), PlanValidationError(PATH_ERROR))
    plan = _plan(dec, context=SINGLE)
    assert [x.capability for x in plan.tasks] == [CHAT_ASK_CAPABILITY_ID] and plan.metadata["asked"] == "file_choice"
    assert len(dec.calls) == 2
    # the last allowed stage offers no further stage either
    dec = _Decomposer(PlanValidationError(PATH_ERROR), PlanValidationError(PATH_ERROR))
    plan = _plan(dec, context={**STAGED, "stage": 2, "max_stages": 2})
    assert plan.metadata["asked"] == "file_choice" and len(dec.calls) == 2


@pytest.mark.parametrize(
    "attempt",
    [
        PlanValidationError(PATH_ERROR),  # the same mistake again
        [
            t("task_1", "files.list", path="/data/pai"),
            t("task_2", "files.delete", ["task_1"], path="/data/pai/a"),
            t("task_3", "plan.continue", ["task_2"]),
        ],  # a probe that changes something
        [t("task_1", "shell.exec", command="ls -t /data/pai"), t("task_2", "plan.continue", ["task_1"])],
        [t("task_1", "plan.continue", reason="nothing to run")],  # no finding step at all
        [t("task_1", "files.list", ["task_2"], path="/data/pai"), t("task_2", "plan.continue", ["task_1"])],  # a cycle
    ],
    ids=["same_error", "deletes", "shell", "no_probe", "invalid"],
)
def test_a_failed_attempt_asks_the_question_it_replaced(attempt):
    dec = _Decomposer(PlanValidationError(PATH_ERROR), PlanValidationError(PATH_ERROR), attempt)
    plan = _plan(dec)
    assert [x.capability for x in plan.tasks] == [CHAT_ASK_CAPABILITY_ID] and plan.metadata["asked"] == "file_choice"
    assert len(dec.calls) == 3  # one attempt, never a loop


def test_a_reader_that_asks_first_on_this_users_devices_is_not_a_probe():
    entries = {"files.list": {"requires_confirmation": True}}
    dec = _Decomposer(
        PlanValidationError(PATH_ERROR), PlanValidationError(PATH_ERROR), LIST_THEN_CONTINUE(), entries=entries
    )
    assert _plan(dec).metadata["asked"] == "file_choice"


def test_a_whole_valid_plan_from_the_attempt_is_kept():
    whole = [t("task_1", "files.hash", path="/data/pai/report.pdf")]
    dec = _Decomposer(PlanValidationError(PATH_ERROR), PlanValidationError(PATH_ERROR), whole)
    plan = _plan(dec)
    assert [x.capability for x in plan.tasks] == ["files.hash", "chat.reply"]
    assert plan.metadata["stage_first"] == "planned_whole"


# ---------------------------------------------------------------- text an earlier step should produce (decomposer)


def test_the_decomposers_stage_first_suggestion_is_tried_once_then_its_question_is_asked():
    question = TaskSpec(id="task_1", capability=CHAT_ASK_CAPABILITY_ID, parameters={"question": "What text?"})
    suggestion = StageFirstSuggested(stage_first_feedback("the `content` of task_2"), question, "content")
    staged = [t("task_1", "web.search", query="asyncio tutorials"), t("task_2", "plan.continue", ["task_1"])]
    plan = _plan(_Decomposer(suggestion, staged), goal="find asyncio tutorials and save them in /data/pai/a.txt")
    assert [x.capability for x in plan.tasks] == ["web.search", "plan.continue"]

    dec = _Decomposer(suggestion, PlanValidationError("Task task_2 (files.write) writes text that ..."))
    plan = _plan(dec)
    assert plan.tasks == [question] and plan.metadata["asked"] == "content"


# ---------------------------------------------------------------- the decomposer side, with a scripted model

SEARCH_GOAL = "Search the web for the three best tutorials on asyncio and save the links to the file /data/pai/a.txt"
INVENTED = "1. https://realpython.com/async-io-python/"


def _search_then_write(body):
    return json.dumps(
        [
            {"id": "task_1", "name": "s", "capability": "web.search", "parameters": {"query": "asyncio"}},
            {
                "id": "task_2",
                "name": "w",
                "capability": "files.write",
                "parameters": {"path": "/data/pai/a.txt", "content": body},
                "depends_on": ["task_1"],
            },
        ]
    )


_S = {"type": "string"}
CAPS = {
    "web.search": {
        "description": "search",
        "parameters": {"type": "object", "properties": {"query": _S}, "required": ["query"]},
        "output": {"type": "object", "properties": {"results": {"type": "array", "items": {"type": "object"}}}},
    },
    "files.write": {
        "description": "write",
        "parameters": {"type": "object", "properties": {"path": _S, "content": _S}, "required": ["path"]},
    },
    "chat.reply": {"description": "reply", "parameters": {"type": "object", "properties": {}}},
}


def _decomposer(monkeypatch, replies):
    """A real GoalDecomposer with a scripted model (the same wiring as test_saved_text_grounding)."""
    import pai.planning.goal_decomposer as gd
    from pai.config.models.prompts import PromptRegistryConfig
    from pai.prompts.registry import PromptRegistry

    class LLM:
        async def generate_request(self, req, route=None):
            return SimpleNamespace(content=replies.pop(0), finish_reason="stop")

    class Router:
        async def describe_capabilities_with_schema(self, user_id):
            return dict(CAPS)

    class Guard:
        def inspect_request(self, **kw):
            return SimpleNamespace(user_text=kw.get("user_text", ""), memory_block="", history_block="")

        def sanitize_response(self, raw_text, **kw):
            return SimpleNamespace(clean_text=raw_text)

    class Tracker:
        async def record(self, **kw): ...

    class Span:
        def set_attribute(self, *a): ...
        def set_error(self, *a): ...

    class Tracer:
        def span(self, *a, **k):
            class C:
                async def __aenter__(s):
                    return Span()

                async def __aexit__(s, *e):
                    return False

            return C()

    monkeypatch.setattr(gd, "get_tracer", lambda: Tracer())
    d = gd.GoalDecomposer(
        LLM(),
        Router(),
        None,
        None,
        PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True)),
        Tracker(),
        Guard(),
    )
    d.task_references = True
    return d


async def test_invented_text_after_the_correction_suggests_a_stage_when_one_is_offered(monkeypatch):
    d = _decomposer(monkeypatch, [_search_then_write(INVENTED)] * 3)
    with pytest.raises(PlanValidationError, match="earlier step is meant to produce") as first:
        await d.decompose(SEARCH_GOAL, dict(STAGED))
    told = {**STAGED, "plan_feedback": [str(first.value)]}
    with pytest.raises(StageFirstSuggested) as second:
        await d.decompose(SEARCH_GOAL, told)
    assert STAGE_FIRST_MARK in str(second.value) and second.value.question.capability == CHAT_ASK_CAPABILITY_ID
    # without a stage to offer: the question, as before
    [ask] = await d.decompose(SEARCH_GOAL, {**SINGLE, "plan_feedback": [str(first.value)]})
    assert ask.capability == CHAT_ASK_CAPABILITY_ID
