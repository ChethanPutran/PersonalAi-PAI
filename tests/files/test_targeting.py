"""The device ladder for steps about files (design PAI-PLG-015, 5.9.2), end to end over its three layers:
the pure function, the planner, and the task manager / selector at run time."""

import asyncio
from types import SimpleNamespace

import pytest

from pai.files import (
    DeviceCandidate,
    DeviceChoice,
    DeviceChosenBy,
    NeedsDeviceChoice,
    choose_device,
    has_path_parameter,
    is_data_bound,
)
from pai.files.targeting import PATH_PARAMETERS
from pai.orchestration.capability_router import CapabilityTarget
from pai.orchestration.device_selector import DeviceSelector
from pai.planning.device_hint import devices_of_kind_named
from pai.planning.goal_decomposer import ClarificationNeeded, GoalDecomposer
from pai.planning.models import TaskSpec
from pai.security.scopes.filesystem import PATH_KEYS
from pai.tasks.manager import TaskManager

PHONE = DeviceCandidate(id="phone", name="Pixel")
LAPTOP = DeviceCandidate(id="laptop", name="Laptop")
BOTH = [LAPTOP, PHONE]  # alphabetical by id: laptop first, the old tie-break winner


# --------------------------------------------------------------- the pure ladder


def test_the_path_parameter_set_mirrors_the_security_scope_keys():
    assert PATH_PARAMETERS == set(PATH_KEYS)


def test_the_requester_wins_over_alphabetical_order():
    got = choose_device(BOTH, requester="phone")
    assert got == DeviceChoice(device_id="phone", by=DeviceChosenBy.REQUESTER)


def test_a_named_device_beats_the_requester():
    got = choose_device(BOTH, named="laptop", requester="phone")
    assert got == DeviceChoice(device_id="laptop", by=DeviceChosenBy.NAMED)


def test_a_place_fixes_the_device_unless_one_was_named():
    assert choose_device(BOTH, place_device="laptop", requester="phone").by is DeviceChosenBy.PLACE  # type: ignore[union-attr]
    assert choose_device(BOTH, named="phone", place_device="laptop").by is DeviceChosenBy.NAMED  # type: ignore[union-attr]


def test_the_only_candidate_is_used_and_nothing_is_asked():
    assert choose_device([PHONE]).by is DeviceChosenBy.ONLY  # type: ignore[union-attr]


def test_two_candidates_and_no_requester_is_a_question_listing_the_device_names():
    got = choose_device(BOTH)
    assert isinstance(got, NeedsDeviceChoice) and got.options == ["Laptop", "Pixel"]


def test_a_requester_that_cannot_do_it_does_not_decide():
    got = choose_device(BOTH, requester="web")
    assert isinstance(got, NeedsDeviceChoice)


def test_a_named_device_that_is_not_a_candidate_is_never_replaced_silently():
    got = choose_device(BOTH, named="tablet", requester="phone")
    assert isinstance(got, NeedsDeviceChoice)


def test_no_candidates_is_none_and_there_is_no_default_device_setting():
    assert choose_device([]) is None
    from pai.config.app import Config

    assert not [name for name in Config.model_fields if "default_device" in name or "default_file_device" in name]


def test_data_bound_is_read_from_the_parameters_not_the_plugin():
    assert is_data_bound({"properties": {"path": {"type": "string"}}})
    assert is_data_bound({"properties": {"outputPath": {}}})
    assert not is_data_bound({"properties": {"query": {}}})
    assert not is_data_bound(None) and not is_data_bound({})
    assert has_path_parameter(["x", "source"]) and not has_path_parameter(["x"])


# --------------------------------------------------------------- the planner

LAPTOP_D = {"id": "laptop", "name": "Laptop", "type": "desktop"}
PHONE_D = {"id": "phone", "name": "Pixel", "type": "mobile"}
LAPTOP2_D = {"id": "laptop2", "name": "Work laptop", "type": "desktop"}


def _caps(*device_ids):
    obj = {"type": "object", "properties": {"path": {"type": "string"}, "q": {"type": "string"}}, "required": []}
    plain = {"type": "object", "properties": {"q": {"type": "string"}}, "required": []}

    def t(*ids):
        return [{"device_id": i, "plugin_id": "p", "executor_id": "device_executor", "device_type": "x"} for i in ids]

    return {
        "files.list": {"description": "l", "parameters": obj, "targets": t(*device_ids)},
        "web.thing": {"description": "w", "parameters": plain, "targets": t(*device_ids)},
        "chat.reply": {"description": "reply", "parameters": {"type": "object", "properties": {}}},
    }


def _plan(raw, devices, *, caps=None, **kw):
    return GoalDecomposer._normalize_tasks(raw, caps or _caps(*[d["id"] for d in devices]), devices=devices, **kw)


def _list(**extra):
    return [{"id": "t1", "capability": "files.list", "parameters": {"path": "Downloads"}, **extra}]


def test_planner_pins_the_requesting_device_and_records_why():
    (t,) = _plan(_list(), [LAPTOP_D, PHONE_D], requester_device="phone")
    assert t.preferred_device == "phone" and t.metadata["device_chosen_by"] == "requester"


def test_planner_asks_which_device_when_the_request_came_from_neither():
    with pytest.raises(ClarificationNeeded) as exc:
        _plan(_list(), [LAPTOP_D, PHONE_D], requester_device="web")
    (issue,) = exc.value.issues
    assert issue.parameter == "device" and issue.options == ["Laptop", "Pixel"]
    assert "Laptop / Pixel" in issue.question()


def test_a_device_the_plan_names_beats_the_requester_and_is_recorded_as_named():
    (t,) = _plan(_list(device="Laptop"), [LAPTOP_D, PHONE_D], requester_device="phone")
    assert t.preferred_device == "laptop" and t.metadata["device_chosen_by"] == "named"


def test_a_kind_named_in_the_goal_with_two_matches_asks_among_those_even_from_one_of_them():
    devices = [LAPTOP_D, LAPTOP2_D, PHONE_D]
    kind = devices_of_kind_named("list the downloads on my laptop", devices)
    assert kind == ["laptop", "laptop2"]
    with pytest.raises(ClarificationNeeded) as exc:
        _plan(_list(), devices, requester_device="laptop", kind_devices=kind)
    assert exc.value.issues[0].options == ["Laptop", "Work laptop"]


def test_one_offering_device_needs_no_pin_and_no_question():
    (t,) = _plan(_list(), [LAPTOP_D, PHONE_D], caps=_caps("laptop"), requester_device="web")
    assert t.preferred_device is None and "device_chosen_by" not in (t.metadata or {})


def test_a_step_that_is_not_about_files_is_left_to_the_router():
    raw = [{"id": "t1", "capability": "web.thing", "parameters": {"q": "x"}}]
    (t,) = _plan(raw, [LAPTOP_D, PHONE_D], requester_device="web")
    assert t.preferred_device is None


# --------------------------------------------------------------- run time: selector and task manager


def _target(dev, score=0.0, preferred=False):
    return CapabilityTarget(
        capability="files.list",
        plugin_id="p",
        device_id=dev,
        executor_id=f"x-{dev}",
        device_type="desktop",
        score=score,
        is_preferred=preferred,
    )


def _select(targets, **kw):
    ex = SimpleNamespace(in_flight_count=lambda d: 0)
    sel = DeviceSelector(
        device_manager=None, executor_manager=SimpleNamespace(get=lambda n: ex), capability_router=None
    )
    return asyncio.run(
        sel.select(user_id="u", capability="files.list", task_spec=SimpleNamespace(id="t"), targets=targets, **kw)
    )


def test_selector_prefers_the_requester_among_equal_scores_not_the_alphabetical_id():
    assert _select([_target("laptop"), _target("phone")], requester_device="phone").device_id == "phone"
    assert _select([_target("laptop"), _target("phone")]).device_id == "laptop"  # no requester: unchanged


def test_selector_never_overrides_a_better_score_or_a_pinned_device():
    assert _select([_target("laptop", score=5), _target("phone")], requester_device="phone").device_id == "laptop"
    pinned = [_target("laptop", preferred=True), _target("phone")]
    assert _select(pinned, preferred_device="laptop", requester_device="phone").device_id == "laptop"


class _Manifest:
    def __init__(self, props):
        self._spec = SimpleNamespace(parameters=SimpleNamespace(properties=props))

    def get_capability(self, capability):
        return self._spec


def _tm():
    tm = TaskManager.__new__(TaskManager)

    async def get(device_id):
        return SimpleNamespace(name=device_id.title())

    tm.device_selector = SimpleNamespace(device_manager=SimpleNamespace(get=get))
    return tm


def _pin(props, targets, requester, preferred=None):
    resolution = SimpleNamespace(
        capability="files.list", plugin_manifest=_Manifest(props), targets=[_target(d) for d in targets]
    )
    spec = TaskSpec(id="t1", capability="files.list", parameters={}, preferred_device=preferred)
    ctx = SimpleNamespace(source_device_id=requester)
    return asyncio.run(_tm()._pin_data_bound_device(spec, resolution, ctx))


def test_task_manager_pins_the_requester_for_an_unpinned_files_step():
    got = _pin({"path": {}}, ["laptop", "phone"], "phone")
    assert got.preferred_device == "phone" and got.metadata["device_chosen_by"] == "requester"


def test_task_manager_fails_with_a_plain_question_when_it_cannot_tell_which_device():
    with pytest.raises(ValueError, match=r"device_choice_needed.*Laptop, Phone"):
        _pin({"path": {}}, ["laptop", "phone"], "web")


def test_task_manager_leaves_pinned_single_device_and_non_file_steps_alone():
    assert _pin({"path": {}}, ["laptop", "phone"], "web", preferred="laptop").preferred_device == "laptop"
    assert _pin({"path": {}}, ["laptop"], "web").preferred_device is None
    assert _pin({"query": {}}, ["laptop", "phone"], "web").preferred_device is None


def test_the_run_time_failure_reads_in_plain_words():
    from pai.tasks.user_errors import explain_error

    info = explain_error(ValueError("device_choice_needed: more than one device could run files.list (Laptop, Phone)"))
    assert info.code == "device_choice_needed" and info.hint and "on my laptop" in info.hint
