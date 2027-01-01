"""Which device "this device" is, and when the user has to say it (PAI-ORCH-045, section 6)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from pai.common.enums.planning import PlanLanguage
from pai.planning.models import Plan
from pai.planning.planner import Planner
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.catalogue import ScriptCatalogue
from pai.planning.script.given import GIVEN_CONTEXT_KEY, GivenResults
from pai.planning.script.this_device import DeviceUnclear, ThisDevice, Unclear
from pai.planning.staging import EXPAND_CONTEXT_KEY
from tests.planning.live import fleet, harness
from tests.planning.script.fleet_kit import fleet_inputs
from tests.planning.script.test_script_author import Model
from tests.planning.script.test_script_given import LISTING, entry

SERVER, LAPTOP, PHONE = (fleet.NAMES[one] for one in (fleet.SERVER, fleet.LAPTOP, fleet.PHONE))
SHOWN = "this_device.ls(this_device.downloads)"
CONTAINERS = "this_device.docker.ps()"

pytestmark = pytest.mark.asyncio(loop_scope="module")


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def inputs(tmp_path_factory: pytest.TempPathFactory) -> PlanningInputs:
    """What the planner knows in the simulated fleet."""
    return await fleet_inputs(tmp_path_factory.mktemp("fleet"))


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def planner(tmp_path_factory: pytest.TempPathFactory) -> AsyncIterator[Planner]:
    """A planner that writes scripts."""
    made = await fleet.build_fleet_planner(tmp_path_factory.mktemp("fleet"), "keywords")
    made.plan_language, made.script_schedules = PlanLanguage.SCRIPT, True
    yield made


def asked(goal: str, script: str, inputs: PlanningInputs, said_on: str | None, before: str = "") -> DeviceUnclear:
    """The question to the user."""
    with pytest.raises(DeviceUnclear) as found:
        ThisDevice(goal, before).settle(script, ScriptCatalogue(inputs, said_on))
    return found.value


def settled(goal: str, script: str, inputs: PlanningInputs, said_on: str | None, before: str = "") -> str:
    """The script with the real device."""
    meant = ThisDevice(goal, before).settle(script, ScriptCatalogue(inputs, said_on))
    assert meant.issue is None
    return meant.text


# ------------------------------------------------------------------ a device that is known


@pytest.mark.parametrize(
    ("script", "real"),
    [
        (SHOWN, "phone.ls(phone.downloads)"),
        ('server.send("/a", to=this_device)', 'server.send("/a", to=phone)'),
        ("print(f'größer: {this_device.ls()} 😀', this_device)", "print(f'größer: {phone.ls()} 😀', phone)"),
        ('x = f"""a\n{this_device.ls("/ä")} {this_device}"""', 'x = f"""a\n{phone.ls("/ä")} {phone}"""'),
        ("print('this_device')  # this_device", "print('this_device')  # this_device"),  # only names are replaced
        ("@every('day 09:00')\ndef job():\n    this_device.ls()", "@every('day 09:00')\ndef job():\n    phone.ls()"),
        ("this_device.ls(", "this_device.ls("),  # the language check says what is wrong with it
    ],
)
async def test_the_word_becomes_the_real_device(script: str, real: str, inputs: PlanningInputs) -> None:
    assert settled("list the downloads on this phone", script, inputs, fleet.PHONE) == real


@pytest.mark.parametrize(
    "goal",
    ["the files on this device", "the files on this mobile", "the files on this android phone", "the files on here"],
)
async def test_words_that_fit_the_phone(goal: str, inputs: PlanningInputs) -> None:
    assert settled(goal, SHOWN, inputs, fleet.PHONE) == "phone.ls(phone.downloads)"


async def test_both_words_fit_a_computer(inputs: PlanningInputs) -> None:
    """A laptop often reports to be a desktop."""
    for word in ("laptop", "desktop", "computer", "PC"):
        assert settled(f"the files on this {word}", SHOWN, inputs, fleet.LAPTOP) == "laptop.ls(laptop.downloads)"


async def test_with_two_phones_it_is_the_one_in_the_hand(inputs: PlanningInputs) -> None:
    more = {"id": "other", "name": "Old Phone", "type": "mobile"}
    two = inputs.model_copy(update={"devices": [*inputs.devices, more]})
    assert settled("lock this phone", "print(this_device)", two, "other") == "print(old_phone)"
    assert settled("lock this phone", "this_device.ls()", two, fleet.PHONE) == "mobilephone.ls()"


async def test_a_device_cannot_take_the_name(inputs: PlanningInputs) -> None:
    named = [{**one, "name": "This Device"} if one["id"] == fleet.SERVER else one for one in inputs.devices]
    odd = inputs.model_copy(update={"devices": named})
    assert ScriptCatalogue(odd, None).device("this_device") is None
    assert settled("the files on this phone", "this_device.ls()", odd, fleet.PHONE) == "phone.ls()"


# ------------------------------------------------------------------ a device that is not known, or does not fit


async def test_from_the_web_the_user_is_asked_which_device(inputs: PlanningInputs) -> None:
    question = asked("list the downloads on this device", SHOWN, inputs, None)
    assert question.why is Unclear.UNKNOWN
    assert question.question == 'I can\'t tell which device you are using. Which one do you mean by "this device"?'
    assert question.options == [SERVER, LAPTOP, PHONE]


@pytest.mark.parametrize("script", [SHOWN, "laptop.ls()", "phone.ls()"])
async def test_a_name_the_model_chose_is_asked_about_as_well(script: str, inputs: PlanningInputs) -> None:
    for said_on in (None, fleet.WEB):
        question = asked("clean up this laptop", script, inputs, said_on)
        assert question.why is Unclear.UNKNOWN
        assert question.options[0] == LAPTOP, "the kind that was said comes first"


@pytest.mark.parametrize("script", [SHOWN, "laptop.ls()", "phone.ls()", "x = laptop.ls()\nphone.notify('a', 'b')"])
async def test_this_laptop_said_on_a_phone(script: str, inputs: PlanningInputs) -> None:
    question = asked("how full is this laptop?", script, inputs, fleet.PHONE)
    assert question.why is Unclear.OTHER_KIND
    assert question.question.startswith(f'You said "this laptop", but your message came from {PHONE}.')
    assert question.options[0] == LAPTOP


@pytest.mark.parametrize(
    ("goal", "script"),
    [
        ("what does this laptop cost at the moment?", "print(web.search('laptop price'))"),
        ("look up this laptop and tell me", "web.search('laptop')\nnotify('a', 'b')"),
        ("save this phone number in a note on my laptop", "laptop.open('/a', 'w').write('1')"),
        ("find the price of this phone and save it on my laptop", "laptop.open('/a', 'w').write('1')"),
        ("restart nginx on this server", "server.docker.restart('nginx')"),  # nobody holds a server
        ("show me the containers", "server.docker.ps()"),
    ],
)
async def test_where_no_device_is_meant_nobody_is_asked(goal: str, script: str, inputs: PlanningInputs) -> None:
    for said_on in (None, fleet.PHONE, fleet.LAPTOP):
        assert settled(goal, script, inputs, said_on) == script


async def test_this_laptop_may_be_the_one_that_was_talked_about(inputs: PlanningInputs) -> None:
    before = "user: how full is my laptop?\nassistant: 91 %"
    for said_on in (None, fleet.PHONE):
        assert settled("clean up this laptop", "laptop.ls()", inputs, said_on, before) == "laptop.ls()"
        meant = ThisDevice("clean up this laptop", before).settle(SHOWN, ScriptCatalogue(inputs, said_on))
        assert meant.issue is not None and meant.issue.hint == "write laptop"
    asked("clean up this laptop", "laptop.ls()", inputs, None, "user: clean up this laptop")  # that names none


async def test_without_any_device_there_is_nothing_to_choose(inputs: PlanningInputs) -> None:
    question = asked("the files on this phone", SHOWN, inputs.model_copy(update={"devices": []}), None)
    assert question.options == [] and question.question.endswith("none of your devices is connected right now.")


# ------------------------------------------------------------------ a device that cannot do it


@pytest.mark.parametrize("script", [CONTAINERS, "phone.docker.ps()", "server.docker.ps()"])
async def test_the_step_does_not_move_to_another_device(script: str, inputs: PlanningInputs) -> None:
    question = asked("which containers run on this phone?", script, inputs, fleet.PHONE)
    assert question.why is Unclear.CANNOT
    assert question.question.startswith(f"{PHONE} can't do this: docker.ps is not installed or enabled there.")
    assert question.options == [SERVER]


async def test_the_question_names_what_is_missing_as_the_plugin_screens_do(inputs: PlanningInputs) -> None:
    more = {"id": "other", "name": "Old Phone", "type": "mobile"}
    two = inputs.model_copy(update={"devices": [*inputs.devices, more]})
    script = "x = this_device.ls()\nthis_device.open('/a').read()"
    question = asked("the files on this phone", script, two, "other")
    assert question.question.startswith("Old Phone can't do this: files.list, files.read is not installed")
    assert question.options == [SERVER, LAPTOP, PHONE]


async def test_a_tool_without_a_device_in_front_counts_as_well(inputs: PlanningInputs) -> None:
    question = asked("find Anna on this laptop", "contacts.search('Anna')", inputs, fleet.LAPTOP)
    assert (question.why, question.options) == (Unclear.CANNOT, [PHONE])


async def test_another_device_although_this_one_could_do_it(inputs: PlanningInputs) -> None:
    """Said once to the model; when it insists, the user decides."""
    this, catalogue = ThisDevice("the files on this phone", ""), ScriptCatalogue(inputs, fleet.PHONE)
    first = this.settle("x = 1\nlaptop.ls()", catalogue)
    assert first.issue is not None and first.issue.line == 2
    assert first.issue.text.startswith('"this phone" is the device the request came from, phone')
    with pytest.raises(DeviceUnclear) as found:
        this.settle("laptop.ls()", catalogue)
    assert (found.value.why, found.value.options) == (Unclear.OTHER_DEVICE, [PHONE, LAPTOP])


@pytest.mark.parametrize(
    ("goal", "script"),
    [
        ("send /a from my laptop to this phone", "laptop.send('/a', to=phone)"),
        ("delete on my server what I shared from this phone", "server.rm('/a')"),
        ("check my server and tell me on this phone", "server.df()\nnotify('a', 'b')"),
        ("check the disks and tell me on this phone", "server.df()\nnotify('a', 'b')"),  # it goes to the phone
    ],
)
async def test_other_devices_the_goal_names_are_fine(goal: str, script: str, inputs: PlanningInputs) -> None:
    assert settled(goal, script, inputs, fleet.PHONE) == script


@pytest.mark.parametrize("script", [SHOWN, "phone.ls()", "laptop.ls()"])
async def test_a_device_that_is_not_connected(script: str, inputs: PlanningInputs) -> None:
    """It can send the request all the same."""
    online, offline = ([one for one in inputs.devices if (one["id"] == fleet.PHONE) is gone] for gone in (False, True))
    away = inputs.model_copy(update={"devices": online, "offline_devices": offline})
    question = asked("list the downloads on this phone", script, away, fleet.PHONE)
    assert question.why is Unclear.OFFLINE
    assert question.question.startswith(f"{PHONE} is not connected right now")
    assert PHONE not in question.options and LAPTOP in question.options


async def test_the_word_without_a_reason_is_doubted_once(inputs: PlanningInputs) -> None:
    """Only English words are known, so a model that stays with it is believed."""
    for said_on, why in ((fleet.LAPTOP, Unclear.CANNOT), (None, Unclear.UNKNOWN)):
        this, catalogue = ThisDevice("show me the containers", ""), ScriptCatalogue(inputs, said_on)
        first = this.settle(CONTAINERS, catalogue)
        assert first.issue is not None and first.issue.hint == "write server"
        with pytest.raises(DeviceUnclear) as found:
            this.settle(CONTAINERS, catalogue)
        assert found.value.why is why


# ------------------------------------------------------------------ whole plans

Ask = Callable[..., Any]


@pytest.fixture
def plan(planner: Planner) -> Ask:
    """Plan a goal with the answers of a made-up model: ``await plan(goal, said_on, *scripts)``."""

    async def make(goal: str, said_on: str | None, *scripts: str, **more: Any) -> tuple[Plan, Model]:
        planner.goal_decomposer.llm = model = Model(*(f"```python\n{one}\n```" for one in scripts))
        context = {"user_id": harness.USER_ID, "session_id": "s", "source_device_id": said_on, **more}
        return await planner.create_plan(goal, context), model

    return make


async def test_the_plan_runs_on_the_real_device(plan: Ask) -> None:
    made, _ = await plan("list the downloads on this phone", fleet.PHONE, f"print({SHOWN})")
    assert (made.tasks[0].capability, made.tasks[0].preferred_device) == ("files.list", fleet.PHONE)
    assert "this_device" not in str(made.to_dict()), "what is stored names the real one"


async def test_a_spoken_request_is_from_the_device_it_was_spoken_to(plan: Ask) -> None:
    """The voice route gives the same two values (``voice/runner.py``)."""
    made, _ = await plan("list the downloads here", fleet.LAPTOP, SHOWN, mode="voice", device_id=fleet.LAPTOP)
    assert made.tasks[0].preferred_device == fleet.LAPTOP


async def test_a_schedule_keeps_the_device_it_was_made_on(plan: Ask) -> None:
    goal = "every day at 9 tell me on this phone that it is time for a walk"
    made, _ = await plan(
        goal, fleet.PHONE, "@every('day 09:00')\ndef walk():\n    this_device.notify('Walk', 'It is time')"
    )
    assert made.tasks[0].parameters["target_device_id"] == fleet.PHONE


async def test_a_scheduled_script_keeps_it_as_well(plan: Ask) -> None:
    goal = "every day at 9 count the files in the downloads of this laptop and tell me here"
    script = (
        "@every('day 09:00')\ndef count():\n    files = this_device.ls(this_device.downloads)\n"
        "    this_device.notify('Downloads', f'{len(files)} files')"
    )
    made, _ = await plan(goal, fleet.LAPTOP, script)
    stored = str(made.tasks[0].parameters) + str(made.tasks[0].metadata)
    assert "this_device" not in stored and "laptop.ls(laptop.downloads)" in stored


async def test_the_question_is_the_whole_plan(plan: Ask) -> None:
    made, model = await plan("which containers run on this phone?", fleet.PHONE, CONTAINERS)
    [task] = made.tasks
    assert task.capability == "chat.ask"
    assert task.parameters["options"] == [SERVER, "Cancel"]
    assert made.metadata == {"planner": "script", "asked": "this_device_cannot"}
    assert len(model.asked) == 1, "the model is not asked for a way around it"


async def test_the_answer_goes_on_with_what_was_asked(plan: Ask) -> None:
    """The next message is only the name; what it is for stands in the conversation."""
    history = [
        {"role": "user", "content": "list the downloads on this device"},
        {"role": "assistant", "content": "I can't tell which device you are using. Which one do you mean?"},
    ]
    made, model = await plan(LAPTOP, None, SHOWN, "laptop.ls(laptop.downloads)", history=history)
    assert "the goal does not say this device" in model.asked[1][-1].content
    assert made.tasks[0].preferred_device == fleet.LAPTOP


async def test_a_step_of_a_skill_counts_its_own_lines(plan: Ask) -> None:
    """Results of earlier steps stand in a line above the script, which the model does not see."""
    given = GivenResults(entries=(entry(1, "c1", "files.list", LISTING),))
    step = "compare them with the files on this phone"
    _, model = await plan(
        f"my skill: {step}",
        fleet.PHONE,
        "print(len(step1))\nlaptop.ls(laptop.downloads)",
        "print(len(step1))\nthis_device.ls(this_device.downloads)",
        **{GIVEN_CONTEXT_KEY: given, EXPAND_CONTEXT_KEY: step},
    )
    assert 'line 2: "this phone" is the device the request came from' in model.asked[1][-1].content


async def test_what_is_wrong_goes_back_to_the_model(plan: Ask) -> None:
    made, model = await plan(
        "list the files in /home/amy on this laptop", fleet.LAPTOP, "phone.ls()", "this_device.ls('/home/amy')"
    )
    assert 'line 1: "this laptop" is the device the request came from, laptop' in model.asked[1][-1].content
    assert made.tasks[0].preferred_device == fleet.LAPTOP


async def test_the_prompt_says_when_to_write_it() -> None:
    """Two lines are new; the rest is the prompt before."""
    new, old = (
        Path("prompts/planning/script", f"{version}.j2").read_text().splitlines() for version in ("v1.7.0", "v1.6.0")
    )
    added = [line for line in new if line not in old]
    assert len(added) == 2 and all(line in new for line in old)
    assert "this_device.ls(this_device.downloads)" in added[0]
