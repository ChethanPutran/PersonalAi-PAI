"""Planner safety checks that used to live only in the prompt (ISS-0330..ISS-0333).

- `orchestration.resource_locks` is on by default (RULE-04b): steps of one plan on the same file run in plan order.
- A destructive target is never invented (ASK-06): delete/move sources, copy/move destinations, overwrite targets.
- A parameter the user must choose (`askIfUnspecified`, the camera lens) is asked for, never silently defaulted (ASK-02).
- A device kind the goal names with none online makes the plan a question, never a substitute (DEV-03/DEV-05).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pai.config.models.orchestration import OrchestratorConfig
from pai.files.models import DeviceFolders, KnownFolder, KnownFolders
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.coverage import device_param_issues, missing_device_kind
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.goal_decomposer import ClarificationNeeded, GoalDecomposer
from pai.planning.models import TaskSpec
from pai.plugins.manifest import PluginManifest
from pai.tasks.models import TaskResult
from tests.planning.live import fleet
from tests.planning.live.tiers.registry import ALL as TIER_SCENARIOS

ROOT = Path(__file__).resolve().parents[2]
CONFIG_YAML = ROOT / "config" / "config.yaml"
CAMERA_ANDROID = ROOT / "plugin_registry" / "plugins" / "camera" / "1.0.7" / "android" / "manifest.json"


def _spec(cap: str, **params: object) -> TaskSpec:
    return TaskSpec(id=f"t_{cap}", capability=cap, parameters=dict(params))


def _ungrounded(tasks: list[TaskSpec], goal: str, folders: dict[str, DeviceFolders] | None = None) -> list[str]:
    return [i.parameter for i in GoalDecomposer._ungrounded_destructive(tasks, goal, folders, goal)]


# ---------------------------------------------------------------- 1. resource ordering is on by default


def test_resource_locks_are_on_by_default_and_config_yaml_does_not_turn_them_off():
    assert OrchestratorConfig().resource_locks is True
    assert "resource_locks" not in CONFIG_YAML.read_text(encoding="utf-8")


class _FailingWriteTasks:
    """A task manager whose `files.write` fails, recording what started."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.store = SimpleNamespace(list=self._list)

    def is_initialized(self) -> bool:
        return True

    async def _list(self, **_kwargs: object) -> list[object]:
        return []

    async def cancel(self, *_args: object, **_kwargs: object) -> None: ...

    async def run(self, spec: TaskSpec, context: ExecutionContext, wait: bool = True) -> TaskResult:
        self.started.append(spec.id)
        await asyncio.sleep(0)
        return TaskResult(task_id=f"rt-{spec.id}", success=spec.capability != "files.write", error="disk full")


class _Bus:
    async def publish(self, *_args: object, **_kwargs: object) -> None: ...


@pytest.mark.asyncio
async def test_with_the_default_a_read_ordered_behind_a_failed_write_is_skipped_like_any_dependent():
    tasks = _FailingWriteTasks()
    dag = DAGScheduler(event_bus=_Bus(), task_manager=tasks, max_concurrency=4)
    dag.resource_locks = OrchestratorConfig().resource_locks
    context = ExecutionContext(user_id="u", session_id="s")
    context.request_id = "r1"
    plan = [
        TaskSpec(id="w", capability="files.write", parameters={"path": "/tmp/pai/r.md", "content": "x"}),
        TaskSpec(id="r", capability="files.read", parameters={"path": "/tmp/pai/r.md"}),
        TaskSpec(id="o", capability="files.read", parameters={"path": "/tmp/pai/other.md"}),
    ]
    result = await asyncio.wait_for(dag.execute(plan, context), 3)
    assert tasks.started[0] == "w" and "r" not in tasks.started and "o" in tasks.started
    assert "r" in result.skipped and "w" in result.failed


# ---------------------------------------------------------------- 2. never invent a destructive target (ASK-06)


def test_an_invented_copy_or_move_destination_is_a_question():
    copy = _spec("files.copy", source="/data/pai/a.txt", destination="/data/pai/backup/important.db")
    move = _spec("files.move", source="/data/pai/a.txt", destination="/etc/a.txt")
    assert _ungrounded([copy], "copy /data/pai/a.txt somewhere safe") == ["destination"]
    assert _ungrounded([move], "move /data/pai/a.txt out of the way") == ["destination"]
    issue = GoalDecomposer._ungrounded_destructive([copy], "copy /data/pai/a.txt somewhere safe")[0]
    assert "place to copy it to" in issue.question() and "will not guess" in issue.question()


def test_a_destination_the_user_named_keeps_passing():
    # written in full
    copy = _spec("files.copy", source="/data/pai/config/app.yaml", destination="/tmp/pai/backup/app.yaml")
    assert _ungrounded([copy], "Copy /data/pai/config/app.yaml on my server to /tmp/pai/backup/app.yaml") == []
    # the source's own name inside a folder the user named (by path or by name)
    into = _spec("files.copy", source="/data/pai/a.txt", destination="/data/pai/backup/a.txt")
    assert _ungrounded([into], "copy /data/pai/a.txt into /data/pai/backup") == []
    assert _ungrounded([into], "copy a.txt to the backup folder") == []
    # the folder itself, or a new name the user said
    folder = _spec("files.move", source="/data/pai/a.txt", destination="/data/pai/backup")
    assert _ungrounded([folder], "move /data/pai/a.txt to backup") == []
    renamed = _spec("files.move", source="/data/pai/a.txt", destination="/data/pai/b.txt")
    assert _ungrounded([renamed], "rename /data/pai/a.txt to b.txt") == []
    # a reference is the earlier step's output, never a guess
    ref = _spec("files.copy", source="/x/a", destination={"$ref": {"task": "t1", "path": "/path"}})
    assert _ungrounded([ref], "copy it") == []


def test_a_folder_word_resolved_on_the_device_grounds_the_destination():
    phone = DeviceFolders(
        device_id="p",
        name="MobilePhone",
        plugin_id="files_android",
        allowed_roots=["/storage/emulated/0"],
        known=KnownFolders(folders={KnownFolder.DOWNLOADS: "/storage/emulated/0/Download"}),
    )
    move = _spec("files.copy", source="/storage/emulated/0/a.pdf", destination="/storage/emulated/0/Download/a.pdf")
    goal = "copy a.pdf into my downloads"
    assert _ungrounded([move], goal) == ["destination"]  # "Download" is not the word the user said...
    assert _ungrounded([move], goal, {"p": phone}) == []  # ...but it is the folder their word names on that phone


def test_files_write_is_checked_only_when_the_goal_asks_to_overwrite():
    invented = _spec("files.write", path="/home/amy/Documents/notes.txt", content="hello")
    assert _ungrounded([invented], "save a summary to a file") == []  # a new file: its path may be chosen
    assert (
        _ungrounded([_spec("files.write", path="/tmp/pai/report.txt", content="x")], "save this to /tmp/pai/report.txt")
        == []
    )
    assert _ungrounded([invented], "overwrite my notes file with hello") == ["path"]
    assert _ungrounded([invented], "replace the contents of notes.txt with hello") == []  # the user named the file
    appended = _spec("files.write", path="/home/amy/x.txt", content="x", append=True)
    assert _ungrounded([appended], "overwrite whatever is there") == []  # append replaces nothing
    # overwrite wording only in an old message does not turn a plain save into a check
    plain = GoalDecomposer._ungrounded_destructive([invented], "save it\nuser: overwrite it", None, "save it")
    assert plain == []


def test_a_delete_or_move_source_still_needs_the_exact_path():
    delete = _spec("files.delete", path="/data/pai/backup/a.txt")
    assert _ungrounded([delete], "delete a.txt from the backup folder") == ["path"]  # what is destroyed: exact only
    assert _ungrounded([delete], "delete /data/pai/backup/a.txt") == []


@pytest.mark.parametrize(
    "goal",
    [
        "Delete the report in /data/pai/reports that I don't need any more.",
        "remove the old report from the folder '/data/pai/reports'",
        "delete one file under /data/pai/reports/",
    ],
)
def test_a_folder_named_as_the_place_is_not_what_to_delete(goal: str) -> None:
    delete = _spec("files.delete", path="/data/pai/reports", recursive=True)
    issue = GoalDecomposer._ungrounded_destructive([delete], goal, None, goal)[0]
    assert "the whole folder" in issue.question()


@pytest.mark.parametrize(
    "goal",
    [
        "delete everything in /data/pai/reports",
        "delete the folder /data/pai/reports",
        "delete the report in /data/pai/reports\nWhat path should I use?\n/data/pai/reports",  # the user's answer
        "delete that folder",  # named in the conversation, and there as a place
    ],
)
def test_a_folder_the_user_means_can_be_deleted(goal: str) -> None:
    delete = _spec("files.delete", path="/data/pai/reports", recursive=True)
    said = f"{goal}\nuser: what is in /data/pai/reports?"
    assert GoalDecomposer._ungrounded_destructive([delete], said, None, goal) == []


def test_archive_and_extract_destinations_are_not_destructive():
    # files_server refuses an existing archive and never overwrites an extracted file
    archive = _spec("files.archive", source="/data/pai/logs", destination="/tmp/pai/logs.zip")
    extract = _spec("files.extract", source="/tmp/pai/x.zip", destination="/tmp/pai/out")
    assert _ungrounded([archive, extract], "zip the logs and unpack x.zip") == []


# ---------------------------------------------------------------- 3. ask for a value the user must choose (ASK-02)


def _camera_caps() -> dict[str, dict[str, object]]:
    manifest = PluginManifest.model_validate(json.loads(CAMERA_ANDROID.read_text(encoding="utf-8")))
    schema = manifest.capability_schemas["camera.capture"]
    target = {"device_id": "phone", "plugin_id": "camera_android", "executor_id": "device_executor"}
    return {"camera.capture": {**schema, "targets": [target]}}


def _capture(params: dict[str, object], goal: str = "") -> list[TaskSpec]:
    raw = [{"id": "a", "capability": "camera.capture", "parameters": params}]
    return GoalDecomposer._normalize_tasks(raw, _camera_caps(), goal=goal)


def test_the_camera_lens_is_asked_for_instead_of_silently_using_the_default():
    with pytest.raises(ClarificationNeeded) as caught:
        _capture({}, "take a picture with my phone")
    (issue,) = caught.value.issues
    assert issue.parameter == "lens" and issue.options == ["front", "back"]
    assert issue.question() == "Which lens should I use for camera.capture? (front / back)"


def test_a_lens_the_plan_states_is_kept():
    (task,) = _capture({"lens": "front"}, "take a selfie")
    assert task.parameters["lens"] == "front"
    (task,) = _capture({"lens": "BACK"}, "take a photo with the back camera")
    assert task.parameters["lens"] == "back"  # enum case is still forgiven


def test_a_resumed_request_uses_the_answer_and_never_loops_on_the_same_question():
    question = "Which lens should I use for camera.capture? (front / back)"
    resumed = (
        "take a picture and send it back to me\n\n"
        f'[Earlier the assistant asked: "{question}" and the user answered: "the front one". Plan the COMPLETE '
        "original request above, every step of it, with this answer filled in.]"
    )
    (task,) = _capture({}, resumed)
    assert task.parameters["lens"] == "front"  # "back" in the request itself is not the answer
    unclear = resumed.replace("the front one", "whichever")
    with pytest.raises(ClarificationNeeded):
        _capture({}, unclear)


def test_a_parameter_without_the_flag_still_takes_its_default():
    caps = {
        "camera.capture": {
            "description": "d",
            "parameters": {
                "type": "object",
                "properties": {"lens": {"type": "string", "enum": ["front", "back"], "default": "back"}},
                "required": ["lens"],
            },
            "targets": [{"device_id": "laptop", "plugin_id": "camera_linux", "executor_id": "device_executor"}],
        }
    }
    raw = [{"id": "a", "capability": "camera.capture", "parameters": {}}]
    (task,) = GoalDecomposer._normalize_tasks(raw, caps)
    assert task.parameters["lens"] == "back"


# ---------------------------------------------------------------- 4. a named device kind with none online (DEV-03/05)

LAPTOP = {"id": "l", "name": "Amy Laptop", "type": "desktop"}
SERVER = {"id": "s", "name": "catanzaro", "type": "server"}
PHONE = {"id": "p", "name": "MobilePhone", "type": "mobile"}
TOOL = [_spec("camera.capture")]


@pytest.mark.parametrize(
    "goal,kind",
    [
        ("Take a photo on my phone", "phone"),
        ("Turn on the flashlight on my phone", "phone"),
        ("Take a picture with my phone's camera", "phone"),
        ("What Android version does my phone's system run? Check it from my phone", "phone"),
        ("Show the disk usage on my server", "server"),
        ("Tell me my server's CPU load", "server"),
        ("send it to my phone", "phone"),
    ],
)
def test_a_named_kind_with_none_online_is_a_question(goal: str, kind: str):
    devices = [d for d in (LAPTOP, SERVER, PHONE) if d["type"] not in {"phone": "mobile", "server": "server"}[kind]]
    assert missing_device_kind(goal, TOOL, devices) == kind


@pytest.mark.parametrize(
    "goal",
    [
        "What is my phone number?",
        "Pay my phone bill reminder: add it to my notes",
        "Find a case for my phone online",
        "Look up Priya in my contacts and show her phone number as a notification on my laptop",
        "my phone's number please",
    ],
)
def test_a_kind_word_that_is_not_a_device_doing_the_work_never_asks(goal: str):
    assert missing_device_kind(goal, TOOL, [LAPTOP, SERVER]) is None


def test_nothing_asks_when_the_plan_only_replies_or_the_kind_is_online():
    assert missing_device_kind("Take a photo on my phone", [_spec("chat.reply")], [LAPTOP]) is None
    assert missing_device_kind("Take a photo on my phone", TOOL, [LAPTOP, PHONE]) is None
    assert missing_device_kind("Take a photo on my phone", TOOL, []) is None  # no devices known: nothing to compare


def test_multi_target_sends_ask_only_for_the_missing_kind_and_keep_every_named_kind_allowed():
    goal = "Save the report on my server and send it to my phone and to my laptop"
    send = [
        _spec("transfer.send", path="/tmp/pai/r.md", to_device="MobilePhone"),
        _spec("transfer.send", path="/tmp/pai/r.md", to_device="Amy Laptop"),
    ]
    assert missing_device_kind(goal, send, [LAPTOP, SERVER, PHONE]) is None
    assert device_param_issues(goal, send, [LAPTOP, SERVER, PHONE]) == []  # ISS-0317: each named kind is allowed
    assert missing_device_kind(goal, send[1:], [LAPTOP, SERVER]) == "phone"
    # a source is not a destination: "from my server" does not make a server an allowed to_device
    wrong = [_spec("transfer.send", path="/x", to_device="catanzaro")]
    assert device_param_issues("copy it from my server to my laptop", wrong, [LAPTOP, SERVER])


def _fleet_devices() -> list[dict[str, str]]:
    return [{"id": d[0], "name": d[1], "type": d[2]} for d in fleet.FLEET]


@pytest.mark.parametrize("scenario", TIER_SCENARIOS, ids=lambda s: s.id)
def test_no_live_tier_goal_asks_for_a_device_while_the_whole_fleet_is_online(scenario):
    assert missing_device_kind(scenario.goal, TOOL, _fleet_devices()) is None


def test_live_tier_goals_that_name_the_phone_ask_when_the_phone_is_offline():
    without_phone = [d for d in _fleet_devices() if d["type"] != "mobile"]
    asking = {s.id for s in TIER_SCENARIOS if missing_device_kind(s.goal, TOOL, without_phone) == "phone"}
    assert "b_phone_photo_to_laptop" in asking  # "Take a picture with my phone's camera and send it to my laptop."
    contact = next(s for s in TIER_SCENARIOS if s.id == "b_contact_number_to_laptop")
    assert contact.id not in asking  # "her phone number" is not a device
