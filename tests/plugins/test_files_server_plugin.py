"""The Files plugin for server devices: it is offered to servers only, mirrors the desktop capabilities, and keeps every
path inside the allowed folders (and out of system and secret folders), whatever the parameters say."""
import asyncio
import base64
import importlib.util
import json
import os
from pathlib import Path

import pytest

from pai.plugins.store import LocalArtifactStore
from pai.plugins.config_schema import defaults, validate
from pai.plugins.packager import PluginPackager
from pai.plugins.registry import PluginRegistry

REGISTRY = Path(__file__).resolve().parents[2] / "plugin_registry" / "plugins"
PLUGIN_DIR = REGISTRY / "files_server" / "1.1.0" / "linux"


def load_module():
    spec = importlib.util.spec_from_file_location("files_server_under_test", PLUGIN_DIR / "artifact" / "files_server_plugin.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


MOD = load_module()


def manifest(path=PLUGIN_DIR / "manifest.json"):
    return json.loads(path.read_text())


# ------------------------------------------------------------------------------------- the manifest and the registry

def test_it_is_a_python_plugin_for_server_devices_only():
    m = manifest()
    assert m["id"] == "files_server" and m["type"] == "python"
    assert m["runtime"]["kind"] == "server" and m["deviceTypes"] == ["server"]
    assert (PLUGIN_DIR / "artifact" / "files_server_plugin.py").is_file()


def test_it_offers_exactly_the_desktop_files_capabilities_with_the_same_confirmation_rules():
    desktop = {c["id"]: c for c in manifest(REGISTRY / "files" / "1.1.1" / "linux" / "manifest.json")["capabilities"]}
    server = {c["id"]: c for c in manifest()["capabilities"]}
    assert set(server) == set(desktop) == set(MOD.CAPABILITIES)
    for cid, cap in server.items():
        assert bool(cap.get("requireConfirmation")) == bool(desktop[cid].get("requireConfirmation")), cid
        assert cap["permissions"] == ["filesystem"]


def test_the_settings_defaults_are_valid_safe_and_include_redaction_patterns():
    schema = manifest()["configSchema"]
    d = defaults(schema)
    assert d["allowedPaths"] == ["/tmp/pai", "/data/pai"] and d["readOnly"] is False and d["redactPatterns"] == []
    assert "~/.ssh" in d["deniedPaths"] and "~/.aws" in d["deniedPaths"]
    assert validate(schema, d)["allowedPaths"] == ["/tmp/pai", "/data/pai"]
    assert validate(schema, {"redactPatterns": [r"ACME-\d+"]})["redactPatterns"] == [r"ACME-\d+"]
    for bad in ({"redactPatterns": ["x"] * 21}, {"allowedPaths": ["relative/path"]}, {"nope": 1}):
        with pytest.raises(Exception):
            validate(schema, bad)


@pytest.mark.asyncio
async def test_the_registry_offers_it_to_servers_and_not_to_desktops(tmp_path):
    packages = tmp_path / "pkgs"
    packages.mkdir()
    reg = PluginRegistry(REGISTRY, LocalArtifactStore(packages), PluginPackager(packages))
    await reg.initialize()
    linux = await reg.get_compatible_plugins("linux", "x86_64")
    for_device = lambda kind: {p.id for p in linux if not p.deviceTypes or kind in p.deviceTypes}      # noqa: E731
    assert "files_server" in for_device("server") and "browser_linux" in for_device("server")
    assert "files_server" not in for_device("desktop") and "files" in for_device("desktop")
    assert "files" not in for_device("server")                       # the native one still is not a server plugin
    newest = max((d.name for d in (REGISTRY / "files_server").iterdir() if d.is_dir()), key=lambda v: tuple(int(x) for x in v.split(".")))
    assert reg.get_plugin("files_server").version == newest


# ------------------------------------------------------------------------------------------------------- behaviour

@pytest.fixture
def box(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv(MOD.ROOTS_ENV, str(root))
    plugin = MOD.create_plugin({})

    def call(cap, **params):
        return asyncio.run(plugin.invoke(cap, params))
    call.root = root
    return call


def test_write_read_stat_list_round_trip(box):
    f = box.root / "runs" / "train.log"
    w = box("files.write", path=str(f), content="step 1\nstep 2\n")
    assert w["ok"] and w["bytes_written"] == 14 and f.read_text() == "step 1\nstep 2\n"          # parent folders are created
    assert box("files.write", path=str(f), content="step 3\n", append=True)["ok"]
    r = box("files.read", path=str(f))
    assert r == {"ok": True, "path": str(f), "size": 21, "content": "step 1\nstep 2\nstep 3\n", "encoding": "raw"}
    s = box("files.stat", path=str(f))
    assert s["exists"] and s["is_file"] and not s["is_dir"] and s["size"] == 21 and isinstance(s["modified_epoch"], int)
    assert box("files.stat", path=str(box.root / "nope")) == {"ok": True, "exists": False, "path": str(box.root / "nope")}
    ls = box("files.list", path=str(box.root / "runs"))
    assert ls["ok"] and ls["count"] == 1 and ls["entries"].startswith("train.log\tfile\t21\t20") and ls["truncated"] is False
    deep = box("files.list", path=str(box.root), recursive=True)
    assert {line.split("\t")[1] for line in deep["entries"].splitlines()} == {"dir", "file"}


def test_list_limit_and_truncation(box):
    for i in range(5):
        (box.root / f"f{i}").write_text("x")
    out = box("files.list", path=str(box.root), limit=2)
    assert out["count"] == 2 and out["truncated"] is True


def test_read_limits_binary_and_the_maxbytes_alias(box):
    big = box.root / "big.txt"
    big.write_text("a" * 100)
    too = box("files.read", path=str(big), maxBytes=10)
    assert too["ok"] is False and too["error"] == "file_too_large" and too["size"] == 100 and too["max_bytes"] == 10
    assert box("files.read", path=str(big), max_bytes=10)["error"] == "file_too_large"            # the native spelling too
    assert box("files.read", path=str(big), maxBytes=100)["ok"]
    blob = box.root / "b.bin"
    blob.write_bytes(b"ab\x00cd")
    refused = box("files.read", path=str(blob))
    assert refused["error"] == "binary_file" and "binary=true" in refused["hint"]
    ok = box("files.read", path=str(blob), binary=True)
    assert ok["encoding"] == "base64" and base64.b64decode(ok["content"]) == b"ab\x00cd"
    assert box("files.read", path=str(box.root))["error"] == "not_a_file"
    assert box("files.read", path=str(box.root / "missing"))["error"] == "file_not_found"


def test_copy_move_delete(box):
    a, b = box.root / "a.txt", box.root / "sub" / "b.txt"
    a.write_text("hello")
    assert box("files.copy", source=str(a), destination=str(b))["ok"] and b.read_text() == "hello" and a.exists()
    c = box.root / "moved" / "c.txt"
    assert box("files.move", source=str(b), destination=str(c))["ok"] and c.read_text() == "hello" and not b.exists()
    d = box.root / "tree"
    (d / "x").mkdir(parents=True)
    (d / "x" / "y.txt").write_text("1")
    assert box("files.copy", source=str(d), destination=str(box.root / "tree2"))["ok"]
    assert (box.root / "tree2" / "x" / "y.txt").read_text() == "1"
    nonempty = box("files.delete", path=str(d))
    assert nonempty["error"] == "delete_failed" and "recursive" in nonempty["hint"]
    assert box("files.delete", path=str(d), recursive=True)["ok"] and not d.exists()
    assert box("files.delete", path=str(a))["ok"] and not a.exists()
    assert box("files.delete", path=str(a))["ok"]                                      # already gone is fine
    assert box("files.copy", source=str(box.root / "none"), destination=str(box.root / "z"))["error"] == "file_not_found"


def test_a_folder_cannot_be_copied_or_moved_into_itself_and_the_root_is_never_deleted(box):
    d = box.root / "d"
    d.mkdir()
    assert box("files.copy", source=str(d), destination=str(d / "inner"))["error"] == "bad_parameter"
    assert box("files.move", source=str(d), destination=str(d / "inner"))["error"] == "bad_parameter"
    assert box("files.delete", path=str(box.root), recursive=True)["error"] == "cannot_delete_root"
    assert box("files.move", source=str(box.root), destination=str(box.root / "x"))["error"] == "cannot_delete_root"
    assert box.root.exists()


def test_paths_outside_the_allowed_folders_are_refused_for_every_capability(box, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    for cap, params in [("files.list", {"path": str(tmp_path)}), ("files.read", {"path": str(outside)}),
                        ("files.write", {"path": str(outside), "content": "x"}), ("files.stat", {"path": str(outside)}),
                        ("files.delete", {"path": str(outside)}),
                        ("files.copy", {"source": str(outside), "destination": str(box.root / "in.txt")}),
                        ("files.copy", {"source": str(box.root / "a"), "destination": str(outside)}),
                        ("files.move", {"source": str(outside), "destination": str(box.root / "in.txt")})]:
        got = box(cap, **params)
        assert got["ok"] is False and got["error"] == "path_outside_allowed_roots", (cap, got)
    assert outside.read_text() == "secret"


def test_dotdot_and_symlinks_cannot_leave_the_allowed_folder(box, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    sneaky = str(box.root / ".." / "outside.txt")
    assert box("files.read", path=sneaky)["error"] == "path_outside_allowed_roots"
    (box.root / "link").symlink_to(outside)
    assert box("files.read", path=str(box.root / "link"))["error"] == "path_outside_allowed_roots"
    (box.root / "dirlink").symlink_to(tmp_path)
    assert box("files.write", path=str(box.root / "dirlink" / "new.txt"), content="x")["error"] == "path_outside_allowed_roots"
    assert not (tmp_path / "new.txt").exists()


def test_a_recursive_listing_never_enters_a_symlinked_folder(box, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    (other / "hidden.txt").write_text("x")
    (box.root / "toother").symlink_to(other)
    out = box("files.list", path=str(box.root), recursive=True)
    assert "hidden.txt" not in out["entries"] and "toother" in out["entries"]


def test_system_and_secret_folders_stay_closed_even_when_the_whole_disk_is_allowed(monkeypatch, tmp_path):
    monkeypatch.setenv(MOD.ROOTS_ENV, "/")
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "id_rsa").write_text("KEY")
    plugin = MOD.create_plugin({})
    for path in ("/etc/hostname", "/proc/self/environ", str(tmp_path / ".ssh" / "id_rsa"), "/root/x", "/dev/null"):
        got = asyncio.run(plugin.invoke("files.read", {"path": path}))
        assert got["ok"] is False and got["error"] == "path_denied", (path, got)
    assert asyncio.run(plugin.invoke("files.write", {"path": "/etc/pai-test", "content": "x"}))["error"] == "path_denied"


def test_the_default_folders_apply_when_the_agent_has_set_none(monkeypatch, tmp_path):
    monkeypatch.delenv(MOD.ROOTS_ENV, raising=False)
    plugin = MOD.create_plugin({})
    assert MOD.allowed_roots() == [os.path.realpath("/tmp/pai"), os.path.realpath("/data/pai")]
    got = asyncio.run(plugin.invoke("files.read", {"path": str(tmp_path / "x")}))
    assert got["error"] == "path_outside_allowed_roots"


def test_bad_input_is_a_plain_failure_never_a_crash(box):
    plugin = MOD.create_plugin({})
    assert asyncio.run(plugin.invoke("files.nope", {}))["error"] == "unknown_capability"
    assert box("files.read")["error"] == "missing_required_param"
    assert box("files.read", path="a\x00b")["error"] == "bad_parameter"
    assert box("files.write", path=str(box.root / "x"))["error"] == "missing_required_param"
    assert box("files.write", path=str(box.root), content="x")["error"] == "is_a_directory"
    assert asyncio.run(plugin.invoke("files.stat", "not a dict"))["error"] == "missing_required_param"


def test_the_device_agents_result_contract_accepts_what_it_returns(box):
    from pai_device.plugins import contract_result
    good = contract_result(box("files.stat", path=str(box.root)))
    bad = contract_result(box("files.read", path="/etc/hostname"))
    assert good["ok"] is True and bad["ok"] is False and bad["error"] and bad["message"]


def _names(out):
    return [line.split("\t")[0] for line in out["entries"].splitlines()]


def test_list_sorts_by_size_time_and_other_keys(box):
    import os
    for name, size, mtime in (("a.log", 10, 300), ("b.log", 300, 100), ("c.txt", 50, 200), ("d.log", 100, 400)):
        f = box.root / name
        f.write_text("x" * size)
        os.utime(f, (mtime, mtime))
    (box.root / "sub").mkdir()
    p = str(box.root)
    assert _names(box("files.list", path=p, sort="size", type="file")) == ["b.log", "d.log", "c.txt", "a.log"]   # biggest first
    assert _names(box("files.list", path=p, sort="size", order="asc", type="file"))[0] == "a.log"
    assert _names(box("files.list", path=p, sort="modified", type="file")) == ["d.log", "a.log", "c.txt", "b.log"]  # newest first
    assert _names(box("files.list", path=p, sort="extension", type="file"))[-1] == "c.txt"
    top = box("files.list", path=p, sort="size", limit=2, pattern="*.LOG")                 # the 2 biggest logs, ONE call
    assert _names(top) == ["b.log", "d.log"] and top["truncated"] is True
    assert _names(box("files.list", path=p, type="dir")) == ["sub"]
    assert box("files.list", path=p, sort="colour")["error"] == "bad_parameter"
    assert box("files.list", path=p, order="sideways")["error"] == "bad_parameter"


def test_list_without_sort_keeps_the_name_order_and_early_stop(box):
    for n in ("b", "a", "c"):
        (box.root / n).write_text("x")
    assert _names(box("files.list", path=str(box.root), limit=2)) == ["a", "b"]
