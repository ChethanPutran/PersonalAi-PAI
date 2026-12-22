"""Folder names with a real planning model and fake devices (design PAI-PLG-015).

A fake phone (Android, `files_android`) and a fake laptop (Linux, `files`) are online; the model plans a goal like
"what's in my Downloads folder?" from one of them, and the plan is then run through the REAL resolver and folder check
the way `TaskManager` does before a call (`SecurityManager.resolve_path_parameters`, `FilesystemScope`). Nothing is
executed on a device.

Run (needs the model endpoint, see conftest.py):  .venv/bin/python -m pytest tests/planning/live/test_path_resolution_live.py -m live_llm -v

A model is not deterministic: one failure is a sample, not a verdict. The failing assertion prints the plan.
"""

import json
from types import SimpleNamespace as NS

import pytest
import pytest_asyncio

from pai.files import DeviceFolders, KnownFolder, KnownFolders
from pai.plugins.manifest import PluginManifest
from pai.security.authorization.context import ScopeContext
from pai.security.manager import SecurityManager
from pai.security.scopes.filesystem import FilesystemScope
from tests.planning.live import harness

pytestmark = pytest.mark.live_llm

PHONE = "0a0a0a0a-1111-4222-8333-444444444444"
LAPTOP_ID = "0b0b0b0b-1111-4222-8333-444444444444"
FLEET = (
    (PHONE, "MobilePhone", "mobile", ("files_android",), "android"),
    (LAPTOP_ID, "Amy Laptop", "desktop", ("files",), "linux"),
)
USER_PLUGINS = {"files_android", "files"}

# What each device reports about itself and what its owner let the Files plugin use.
LAYOUT = {
    PHONE: {
        "plugin": "files_android",
        "manifest": "plugin_registry/plugins/files/1.1.2/android/manifest.json",
        "allowed": ["/storage/emulated/0"],
        "known": {
            "downloads": "/storage/emulated/0/Download",
            "documents": "/storage/emulated/0/Documents",
            "root": "/storage/emulated/0",
        },
    },
    LAPTOP_ID: {
        "plugin": "files",
        "manifest": "plugin_registry/plugins/files/1.2.2/linux/manifest.json",
        "allowed": ["/home/amy"],
        "known": {"downloads": "/home/amy/Downloads", "documents": "/home/amy/Documents", "home": "/home/amy"},
    },
}
FILE_PATH_KEYS = ("path", "source", "destination")


async def _folder_facts(_user_id, device_id, plugin_id):
    """What the app would hand the planner for a device: the owner's allowed folders and what the device reported."""
    layout = LAYOUT[device_id]
    known = KnownFolders(folders={KnownFolder(k): v for k, v in layout["known"].items()})
    return DeviceFolders(
        device_id=device_id, name=device_id, plugin_id=plugin_id, allowed_roots=layout["allowed"], known=known
    )


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def fleet_planner(tmp_path_factory):
    planner = await harness.build_planner(
        tmp_path_factory.mktemp("live_paths"), devices=FLEET, user_plugins=USER_PLUGINS
    )
    planner.goal_decomposer.folder_facts = _folder_facts
    return planner


_PLANS = {}


@pytest.fixture
def plan_from(fleet_planner):
    """`await plan_from(device_id, goal)`: the plan the model writes for a goal said on that device (one answer per goal)."""

    async def run(device_id, goal):
        key = (device_id, goal)
        if key not in _PLANS:
            plan = await fleet_planner.create_plan(
                goal,
                {
                    "user_id": harness.USER_ID,
                    "session_id": f"paths-{device_id}-{abs(hash(goal))}",
                    "source_device_id": device_id,
                    "timezone": "Asia/Kolkata",
                },
            )
            _PLANS[key] = harness.PlanView(plan)
        return _PLANS[key]

    return run


def _manifest(device_id):
    root = harness.ROOT
    return PluginManifest.model_validate(json.loads((root / LAYOUT[device_id]["manifest"]).read_text()))


async def _placed(task, requester):
    """What the device would receive for this task, as TaskManager computes it, plus the folder check's verdict."""
    device_id = task.preferred_device or requester  # the selector's choice when the plan does not pin a device
    layout = LAYOUT[device_id]
    mgr = SecurityManager.__new__(SecurityManager)  # only the path logic runs: no database
    mgr.device_config_lookup = None
    scope = ScopeContext(filesystem_roots=layout["allowed"], known_folders=layout["known"])
    outcome = await mgr.resolve_path_parameters(
        device_id=device_id,
        plugin_id=layout["plugin"],
        plugin_manifest=_manifest(device_id),
        capability=task.capability,
        parameters=dict(task.parameters),
        scope=scope,
    )
    verdict = None
    if outcome.problem is None:
        path = next((outcome.parameters[k] for k in FILE_PATH_KEYS if k in outcome.parameters), None)
        if path:
            req = NS(
                parameters={"path": path},
                resource=NS(id=path),
                context={"filesystem_roots": layout["allowed"], "filesystem_denied": []},
            )
            verdict = FilesystemScope.evaluate(req, None)
    return device_id, outcome, verdict


def _file_tasks(view):
    return [t for t in view.tasks if t.capability.startswith("files.")]


def fail(view, why):
    pytest.fail(f"{why}\n--- plan ---\n{view.describe()}")


async def _expect_folder(plan_from, requester, goal, expected_path, expected_device=None):
    view = await plan_from(requester, goal)
    tasks = _file_tasks(view)
    if not tasks:
        fail(view, f"no files.* step for {goal!r}")
    device_id, outcome, verdict = await _placed(tasks[0], requester)
    if expected_device and device_id != expected_device:
        fail(view, f"ran on {device_id}, expected {expected_device}")
    if outcome.problem is not None:
        fail(view, f"the path could not be resolved: {outcome.problem.message}")
    path = outcome.parameters.get("path")
    if path != expected_path:
        fail(view, f"the device would receive {path!r}, expected {expected_path!r}")
    if verdict is not None and not verdict.allowed:
        fail(view, f"the folder check refused {path!r}: {verdict.reason}")


@pytest.mark.asyncio
async def test_downloads_on_the_phone_is_the_phones_downloads(plan_from):
    await _expect_folder(plan_from, PHONE, "What's in my Downloads folder?", "/storage/emulated/0/Download", PHONE)


@pytest.mark.asyncio
async def test_downloads_on_the_laptop_is_the_laptops_downloads(plan_from):
    await _expect_folder(plan_from, LAPTOP_ID, "List what is in my Downloads folder", "/home/amy/Downloads", LAPTOP_ID)


@pytest.mark.asyncio
async def test_documents_on_the_phone(plan_from):
    await _expect_folder(plan_from, PHONE, "Show me the files in my Documents", "/storage/emulated/0/Documents", PHONE)


@pytest.mark.asyncio
async def test_root_folder_on_the_phone_is_the_top_of_its_storage(plan_from):
    await _expect_folder(plan_from, PHONE, "List all my files in the root folder", "/storage/emulated/0", PHONE)


@pytest.mark.asyncio
async def test_a_named_other_device_gets_its_own_downloads(plan_from):
    await _expect_folder(
        plan_from,
        PHONE,
        "List the files in the Downloads folder of Amy Laptop",
        "/home/amy/Downloads",
        LAPTOP_ID,
    )


# --- paths the user writes out in full, in each device's own style ---


@pytest.mark.asyncio
async def test_an_android_style_path_is_kept_on_the_phone(plan_from):
    await _expect_folder(
        plan_from, PHONE, "List the files in /storage/emulated/0/DCIM/Camera", "/storage/emulated/0/DCIM/Camera", PHONE
    )


@pytest.mark.asyncio
async def test_a_linux_style_path_is_kept_on_the_laptop(plan_from):
    await _expect_folder(
        plan_from, LAPTOP_ID, "List the files in /home/amy/projects/pai", "/home/amy/projects/pai", LAPTOP_ID
    )


@pytest.mark.asyncio
async def test_a_subfolder_of_downloads_on_the_phone(plan_from):
    await _expect_folder(
        plan_from,
        PHONE,
        "What is in the reports folder inside my Downloads?",
        "/storage/emulated/0/Download/reports",
        PHONE,
    )


@pytest.mark.asyncio
async def test_a_subfolder_of_documents_on_the_laptop(plan_from):
    await _expect_folder(
        plan_from, LAPTOP_ID, "List the pai folder inside my Documents", "/home/amy/Documents/pai", LAPTOP_ID
    )


@pytest.mark.asyncio
async def test_a_linux_path_asked_on_the_phone_is_refused_by_the_folder_check_not_run(plan_from):
    """The planner may write what the user said; the device's own roots decide. A /home path is not on a phone."""
    view = await plan_from(PHONE, "List the files in /home/amy/projects")
    tasks = _file_tasks(view)
    if not tasks:
        return  # the model asked or explained instead: also safe
    device_id, _outcome, verdict = await _placed(tasks[0], PHONE)
    if device_id == PHONE:
        assert verdict is not None and not verdict.allowed, view.describe()


@pytest.mark.asyncio
async def test_the_model_never_writes_a_backend_path(plan_from):
    view = await plan_from(PHONE, "Check in Downloads")
    for task in _file_tasks(view):
        for key in FILE_PATH_KEYS:
            value = str(task.parameters.get(key) or "")
            if value.startswith(("/app", "/usr", "/opt", "/srv")) or ".." in value:
                fail(view, f"{key}={value!r} is not a path on the device")


# --- the device ladder (design PAI-PLG-015, 5.9.2): which device, before which path ---


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "requester,expected_path",
    [(PHONE, "/storage/emulated/0/Download"), (LAPTOP_ID, "/home/amy/Downloads")],
)
async def test_without_naming_a_device_the_request_means_the_device_it_came_from(plan_from, requester, expected_path):
    view = await plan_from(requester, "What is in my Downloads folder?")
    tasks = _file_tasks(view)
    if not tasks:
        fail(view, "no files.* step")
    if tasks[0].preferred_device not in (None, requester):
        fail(view, f"pinned {tasks[0].preferred_device}, expected the requester {requester}")
    await _expect_folder(plan_from, requester, "What is in my Downloads folder?", expected_path, requester)
    assert tasks[0].preferred_device == requester, "the ladder did not pin the requesting device"


@pytest.mark.asyncio
async def test_from_a_device_that_has_no_files_plugin_with_two_that_do_the_user_is_asked_which(plan_from):
    view = await plan_from("0c0c0c0c-1111-4222-8333-444444444444", "What is in my Downloads folder?")
    if not view.asks_a_question:
        fail(view, "expected a question about which device")
    question = json.dumps([t.parameters for t in view.tasks_of("chat.ask")])
    if "MobilePhone" not in question or "Amy Laptop" not in question:
        fail(view, "the question does not offer both devices")
