"""``place_path`` (the entry-point helper of transfer, watch and log channels) and ``SecurityManager.place_device_path``."""

import asyncio
from types import SimpleNamespace

import pytest

from pai.files import (
    PathPlacementError,
    PathProblem,
    PathProblemCode,
    PathSource,
    ResolvedPath,
    place_path,
)
from pai.security.manager import SecurityManager
from pai.tasks.user_errors import explain_error


def _placed(path):
    async def placer(device_id, text):
        return ResolvedPath(text=text, path=path, source=PathSource.ALIAS)

    return placer


def _problem(code=PathProblemCode.UNKNOWN_FOLDER):
    async def placer(device_id, text):
        return PathProblem(code=code, text=text, message="no idea")

    return placer


@pytest.mark.asyncio
async def test_a_name_becomes_the_placed_path():
    assert await place_path(_placed("/x/Download"), "d1", "Downloads") == "/x/Download"


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["", "~", "~/a.log"])
async def test_empty_and_tilde_are_left_to_the_caller_and_the_device(text):
    assert await place_path(_placed("/never"), "d1", text) == text


@pytest.mark.asyncio
async def test_no_placer_changes_nothing():
    assert await place_path(None, "d1", "Downloads") == "Downloads"


@pytest.mark.asyncio
async def test_a_problem_is_raised_with_its_code():
    with pytest.raises(PathPlacementError) as exc:
        await place_path(_problem(PathProblemCode.AMBIGUOUS), "d1", "a.txt")
    assert exc.value.problem.code is PathProblemCode.AMBIGUOUS and str(exc.value) == "no idea"


@pytest.mark.asyncio
async def test_lenient_keeps_the_text_unless_it_is_invalid():
    assert await place_path(_problem(), "d1", "PAI Transfers/x", lenient=True) == "PAI Transfers/x"
    with pytest.raises(PathPlacementError):
        await place_path(_problem(PathProblemCode.INVALID), "d1", "bad", lenient=True)


# --- every problem code has a plain message for the user (step 7) ---


@pytest.mark.parametrize("code", list(PathProblemCode))
def test_every_path_problem_code_has_its_own_user_message(code):
    problem = PathProblem(code=code, text="x", message="technical words")
    info = explain_error(PermissionError(f"Authorization denied: {problem.message} {problem.tag()}"))
    assert info.code == f"path_{code.value}", info
    assert info.hint and info.kind == "failed"
    assert "technical words" not in info.message  # the explanation is plain; the raw text stays in `raw`
    assert "technical words" in (info.raw or "")


# --- SecurityManager.place_device_path: the Files plugin's rules on that device ---


class _Manifest:
    metadata = {"allowedRoots": ["/storage/emulated/0/Download", "/storage/emulated/0/Documents"]}


def _manager(installed=("files_android",), known=None):
    mgr = SecurityManager.__new__(SecurityManager)
    mgr.device_config_lookup = None

    async def list_device_plugins(device_id):
        return [{"plugin_id": p, "is_installed": True} for p in installed]

    mgr.plugin_manager = SimpleNamespace(
        list_device_plugins=list_device_plugins,
        get_manifest=lambda pid: _Manifest() if pid == "files_android" else None,
    )

    async def device_known(device_id):
        return dict(known or {})

    mgr._device_known = device_known
    return mgr


def _place(mgr, text):
    return asyncio.run(mgr.place_device_path("phone", text))


def test_a_name_is_placed_with_the_files_plugin_roots_and_the_reported_folders():
    got = _place(_manager(known={"downloads": "/storage/emulated/0/Download"}), "Downloads/a.pdf")
    assert isinstance(got, ResolvedPath) and got.path == "/storage/emulated/0/Download/a.pdf"


def test_the_reported_folder_wins_over_the_platform_default():
    got = _place(_manager(known={"downloads": "/mnt/sd/Dl"}), "downloads")
    assert isinstance(got, ResolvedPath) and got.path == "/mnt/sd/Dl"


def test_a_relative_name_with_two_roots_asks_which():
    got = _place(_manager(), "report.pdf")
    assert isinstance(got, PathProblem) and got.code is PathProblemCode.AMBIGUOUS


def test_a_device_without_the_files_plugin_has_no_folder_rules_to_place_a_relative_name_in():
    got = _place(_manager(installed=()), "report.pdf")
    assert isinstance(got, PathProblem)


def test_an_absolute_path_is_kept():
    got = _place(_manager(), "/storage/emulated/0/DCIM/a.jpg")
    assert isinstance(got, ResolvedPath) and got.path == "/storage/emulated/0/DCIM/a.jpg"
