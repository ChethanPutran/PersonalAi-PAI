"""Plan-time folder handling in the decomposer (design PAI-PLG-015, 5.3 and 5.5): a name is resolved when the step's
device is known, an unresolvable one is feedback the model can fix, and a step whose device is chosen later is left alone."""

import asyncio

import pytest

from pai.files import DeviceFolders, KnownFolder, KnownFolders
from pai.planning.goal_decomposer import GoalDecomposer

PHONE = DeviceFolders(
    device_id="phone",
    name="MobilePhone",
    plugin_id="files_android",
    allowed_roots=["/storage/emulated/0"],
    known=KnownFolders(folders={KnownFolder.DOWNLOADS: "/storage/emulated/0/Download"}),
)
LAPTOP = DeviceFolders(
    device_id="laptop",
    name="Amy Laptop",
    plugin_id="files",
    allowed_roots=["/home/amy"],
    known=KnownFolders(folders={KnownFolder.DOWNLOADS: "/home/amy/Downloads"}),
)
FOLDERS = {"phone": PHONE, "laptop": LAPTOP}
SCHEMA = {"parameters": {"properties": {"path": {"type": "string"}}, "required": ["path"]}}


def _entry(*devices):
    return {**SCHEMA, "targets": [{"device_id": d, "plugin_id": "files"} for d in devices]}


def _place(params, preferred, *offering):
    return GoalDecomposer._place_paths("task_1", params, preferred, _entry(*offering), FOLDERS)


def test_a_name_is_resolved_on_the_pinned_device():
    assert _place({"path": "downloads"}, "phone", "phone", "laptop")["path"] == "/storage/emulated/0/Download"
    assert _place({"path": "Downloads/x"}, "laptop", "phone", "laptop")["path"] == "/home/amy/Downloads/x"


def test_the_only_offering_device_counts_as_known():
    assert _place({"path": "downloads"}, None, "laptop")["path"] == "/home/amy/Downloads"


def test_a_step_whose_device_is_chosen_later_is_left_alone():
    assert _place({"path": "downloads"}, None, "phone", "laptop") == {"path": "downloads"}


def test_a_leading_slash_word_and_real_paths_are_handled():
    assert _place({"path": "/Downloads"}, "phone", "phone")["path"] == "/storage/emulated/0/Download"
    assert _place({"path": "/storage/emulated/0/DCIM"}, "phone", "phone")["path"] == "/storage/emulated/0/DCIM"


def test_an_unresolvable_name_is_feedback_that_lists_the_devices_folders():
    with pytest.raises(ValueError) as err:
        _place({"path": "../x"}, "laptop", "laptop")
    assert str(err.value).startswith("Task task_1: path '../x'")
    assert "Folders on this device" in str(err.value) and "/home/amy/Downloads" in str(err.value)


def test_references_tilde_and_other_parameters_are_untouched():
    params = {"path": {"$ref": {"task": "task_0"}}, "pattern": "Downloads"}
    assert _place(params, "phone", "phone") == params
    assert _place({"path": "~/x"}, "laptop", "laptop") == {"path": "~/x"}


def test_no_folder_facts_means_no_change():
    assert GoalDecomposer._place_paths("t", {"path": "downloads"}, "phone", _entry("phone"), None) == {
        "path": "downloads"
    }


def test_the_folder_map_covers_devices_that_offer_a_path_capability_only():
    async def facts(user_id, device_id, plugin_id):
        return {"phone": PHONE, "laptop": LAPTOP}.get(device_id)

    dec = GoalDecomposer.__new__(GoalDecomposer)
    dec.folder_facts = facts
    caps = {"files.list": SCHEMA, "time.now": {"parameters": {"properties": {}}}}
    routed = {
        "files.list": {"targets": [{"device_id": "phone", "plugin_id": "files_android"}]},
        "time.now": {"targets": [{"device_id": "laptop", "plugin_id": "desktop"}]},
    }
    devices = [{"id": "phone", "name": "MobilePhone", "type": "mobile"}, {"id": "laptop", "name": "L", "type": "d"}]
    got = asyncio.run(dec._folder_map("u", devices, caps, routed))
    assert list(got) == ["phone"] and got["phone"].name == "MobilePhone"


def test_a_failing_provider_does_not_stop_planning():
    async def boom(*_a):
        raise RuntimeError("down")

    dec = GoalDecomposer.__new__(GoalDecomposer)
    dec.folder_facts = boom
    routed = {"files.list": {"targets": [{"device_id": "phone", "plugin_id": "files_android"}]}}
    assert (
        asyncio.run(dec._folder_map("u", [{"id": "phone", "name": "P", "type": "m"}], {"files.list": SCHEMA}, routed))
        == {}
    )
