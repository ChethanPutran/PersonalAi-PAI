"""A folder NAME is placed on the device, never under the backend's working directory (PAI-PLG-015, ISS-0292)."""

from types import SimpleNamespace

from pai.security.scopes.filesystem import FilesystemScope

APP_ROOTS = ["/storage/emulated/0/Android/data/com.example.pai_mobile/files"]


def _eval(path, roots, **ctx):
    req = SimpleNamespace(
        parameters={"path": path},
        resource=SimpleNamespace(id=path),
        context={"filesystem_roots": list(roots), "filesystem_denied": [], **ctx},
    )
    return FilesystemScope.evaluate(req, None)


def test_downloads_on_a_phone_is_denied_with_the_real_path_not_a_backend_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # the backend's cwd must not matter
    r = _eval("Downloads", APP_ROOTS)
    assert not r.allowed
    assert "/storage/emulated/0/Download" in r.reason and str(tmp_path) not in r.reason


def test_downloads_is_allowed_when_the_owner_allowed_that_folder():
    r = _eval("Downloads", ["/storage/emulated/0/Download"])
    assert r.allowed, r.reason


def test_a_reported_folder_wins_over_the_platform_default():
    r = _eval("Downloads", ["/mnt/sd/Dl"], known_folders={"downloads": "/mnt/sd/Dl"})
    assert r.allowed, r.reason


def test_a_relative_path_with_several_roots_asks_which():
    r = _eval("a.txt", ["/data/pai", "/tmp/pai"])
    assert not r.allowed and "allows 2 folders" in r.reason


def test_a_single_root_places_a_relative_path_inside_it():
    assert _eval("notes/a.txt", ["/data/pai"]).allowed


def test_dotdot_in_a_name_is_refused():
    assert not _eval("downloads/../../etc/passwd", ["/storage/emulated/0/Download"]).allowed


def test_absolute_and_tilde_behaviour_is_unchanged():
    assert _eval("/data/pai/a", ["/data/pai"]).allowed
    assert not _eval("/etc/passwd", ["/data/pai"]).allowed


# --- SecurityManager.resolve_path_parameters: the device receives the path the check judged ---

import asyncio

from pai.security.manager import SecurityManager


class _Cap:
    permissions = ["filesystem"]


class _Manifest:
    metadata = {"allowedRoots": ["/storage/emulated/0/Download"]}

    def get_capability(self, capability):
        return _Cap() if capability == "files.list" else None


def _resolve(parameters, capability="files.list"):
    mgr = SecurityManager.__new__(SecurityManager)  # no database needed: only the pure path logic runs
    mgr.device_config_lookup = None
    return asyncio.run(
        mgr.resolve_path_parameters(
            device_id="d1",
            plugin_id="files_android",
            plugin_manifest=_Manifest(),
            capability=capability,
            parameters=parameters,
        )
    )


def test_the_name_is_replaced_by_the_absolute_path_the_device_will_receive():
    got = _resolve({"path": "Downloads", "pattern": "*.pdf"})
    assert got.problem is None
    assert got.parameters == {"path": "/storage/emulated/0/Download", "pattern": "*.pdf"}
    assert got.resolved[0].text == "Downloads"


def test_absolute_paths_and_other_capabilities_are_left_alone():
    assert _resolve({"path": "/data/x"}).parameters == {"path": "/data/x"}
    assert _resolve({"path": "Downloads"}, capability="other.cap").parameters == {"path": "Downloads"}


def test_an_unresolvable_name_returns_the_problem_and_keeps_the_parameters():
    got = _resolve({"path": "../etc"})
    assert got.problem is not None and got.parameters == {"path": "../etc"}


def test_a_linux_style_path_on_an_android_device_and_the_reverse_are_outside_the_roots():
    assert not _eval("/home/amy/projects", ["/storage/emulated/0"]).allowed
    assert not _eval("/storage/emulated/0/DCIM", ["/home/amy"]).allowed
    assert _eval("/storage/emulated/0/DCIM", ["/storage/emulated/0"]).allowed
    assert _eval("/home/amy/projects", ["/home/amy"]).allowed


def test_the_named_path_denial_still_maps_to_the_friendly_outside_roots_message():
    from pai.tasks.user_errors import explain_error

    reason = _eval("Downloads", APP_ROOTS).reason
    assert explain_error(PermissionError(f"Authorization denied: {reason}")).code == "path_outside_roots"
