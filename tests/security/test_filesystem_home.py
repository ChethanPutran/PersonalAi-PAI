"""`~` in a device's allowed folders is the DEVICE's home, never the backend's."""

from types import SimpleNamespace

from pai.security.scopes.filesystem import FilesystemScope, infer_device_home


def _eval(path, roots, denied=(), **ctx):
    req = SimpleNamespace(
        parameters={"path": path},
        resource=SimpleNamespace(id=path),
        context={"filesystem_roots": list(roots), "filesystem_denied": list(denied), **ctx},
    )
    return FilesystemScope.evaluate(req, None)


def test_tilde_root_matches_the_devices_home_not_the_backends():
    r = _eval("/home/chethan/Desktop/a.py", ["~/Desktop", "/home/chethan/Documents"])
    assert r.allowed, r.reason


def test_explicit_device_home_wins():
    assert _eval("/Users/amy/Desktop/a", ["~/Desktop"], device_home="/Users/amy").allowed


def test_other_users_home_is_still_outside():
    assert not _eval("/home/other/Desktop/a", ["~/Desktop", "/home/chethan/Documents"]).allowed


def test_unknown_home_is_not_invented():
    assert infer_device_home(["~/Desktop", "/tmp/pai"]) is None


def test_ambiguous_home_is_not_guessed():
    assert infer_device_home(["/home/a/x", "/home/b/y"]) is None


def test_denied_tilde_folder_applies_on_the_device_home():
    r = _eval("/home/chethan/Desktop/secret/a", ["/home/chethan"], denied=["~/Desktop/secret"])
    assert not r.allowed


DESKTOP_DEFAULTS = ["~/Documents", "~/Downloads", "~/Desktop", "/tmp/pai", "/data/pai"]
FLUTTER_VERSION = "/home/chethan/Desktop/flutter_sdk/flutter/version"


def test_default_folders_use_the_home_the_device_reported():
    """ISS-0485: with only `~` entries the desktop's own Desktop folder counted as outside."""
    r = _eval(FLUTTER_VERSION, DESKTOP_DEFAULTS, known_folders={"home": "/home/chethan"})
    assert r.allowed, r.reason


def test_reported_home_allows_only_the_owners_folders():
    known = {"home": "/home/chethan"}
    assert not _eval("/home/chethan/private/a", DESKTOP_DEFAULTS, known_folders=known).allowed
    assert not _eval("/home/other/Desktop/a", DESKTOP_DEFAULTS, known_folders=known).allowed
    assert not _eval("/home/chethan/Desktop/.ssh/k", DESKTOP_DEFAULTS, ["~/Desktop/.ssh"], known_folders=known).allowed


def test_the_owners_entries_win_over_the_report():
    roots = ["~/Desktop", "/home/chethan/Documents"]
    assert not _eval("/home/other/Desktop/a", roots, known_folders={"home": "/home/other"}).allowed


def test_a_root_home_is_ignored():
    assert not _eval("/etc/passwd", ["~"], known_folders={"home": "/"}).allowed


def test_unknown_home_says_what_to_do():
    r = _eval(FLUTTER_VERSION, DESKTOP_DEFAULTS)
    assert not r.allowed
    assert "home folder" in r.reason
    assert "full path" in r.reason
