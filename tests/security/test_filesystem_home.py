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
