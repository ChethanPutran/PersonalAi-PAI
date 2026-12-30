"""The Files plugin for server devices: it is offered to servers only, mirrors the desktop capabilities, and keeps every
path inside the allowed folders (and out of system and secret folders), whatever the parameters say."""

import asyncio
import base64
import importlib.util
import json
import os
from pathlib import Path

import pytest
from registry_kit import latest_version

REGISTRY = Path(__file__).resolve().parents[3] / "plugins"
PLUGIN_DIR = REGISTRY / "files_server" / latest_version("files_server") / "linux"


def load_module():
    spec = importlib.util.spec_from_file_location(
        "files_server_under_test", PLUGIN_DIR / "artifact" / "files_server_plugin.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


MOD = load_module()


def manifest(path=PLUGIN_DIR / "manifest.json"):
    return json.loads(path.read_text())


# ------------------------------------------------------------------------------------------------- the manifest


def test_it_is_a_python_plugin_for_server_devices_only():
    m = manifest()
    assert m["id"] == "files_server" and m["type"] == "python"
    assert m["runtime"]["kind"] == "server" and m["deviceTypes"] == ["server"]
    assert (PLUGIN_DIR / "artifact" / "files_server_plugin.py").is_file()


def test_it_offers_the_desktop_files_capabilities_with_the_same_confirmation_rules_and_more():
    desktop = {c["id"]: c for c in manifest(REGISTRY / "files" / latest_version("files", "linux") / "linux" / "manifest.json")["capabilities"]}
    server = {c["id"]: c for c in manifest()["capabilities"]}
    assert set(server) == set(MOD.CAPABILITIES) and set(desktop) < set(
        server
    )  # the server device does more (grep, du ...)
    for cid, cap in server.items():
        if cid in desktop:
            assert bool(cap.get("requireConfirmation")) == bool(desktop[cid].get("requireConfirmation")), cid
        assert cap["permissions"] == ["filesystem"]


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
    assert w["ok"] and w["bytes_written"] == 14 and f.read_text() == "step 1\nstep 2\n"  # parent folders are created
    assert box("files.write", path=str(f), content="step 3\n", append=True)["ok"]
    r = box("files.read", path=str(f))
    assert r == {"ok": True, "path": str(f), "size": 21, "content": "step 1\nstep 2\nstep 3\n", "encoding": "raw"}
    s = box("files.stat", path=str(f))
    assert s["exists"] and s["is_file"] and not s["is_dir"] and s["size"] == 21 and isinstance(s["modified_epoch"], int)
    assert box("files.stat", path=str(box.root / "nope")) == {
        "ok": True,
        "exists": False,
        "path": str(box.root / "nope"),
    }
    ls = box("files.list", path=str(box.root / "runs"))
    assert (
        ls["ok"]
        and ls["count"] == 1
        and ls["details"].startswith("train.log\tfile\t21\t20")
        and ls["truncated"] is False
    )
    deep = box("files.list", path=str(box.root), recursive=True)
    assert {line.split("\t")[1] for line in deep["details"].splitlines()} == {"dir", "file"}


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
    assert box("files.read", path=str(big), max_bytes=10)["error"] == "file_too_large"  # the native spelling too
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
    assert box("files.delete", path=str(a))["ok"]  # already gone is fine
    assert (
        box("files.copy", source=str(box.root / "none"), destination=str(box.root / "z"))["error"] == "file_not_found"
    )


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
    for cap, params in [
        ("files.list", {"path": str(tmp_path)}),
        ("files.read", {"path": str(outside)}),
        ("files.write", {"path": str(outside), "content": "x"}),
        ("files.stat", {"path": str(outside)}),
        ("files.delete", {"path": str(outside)}),
        ("files.copy", {"source": str(outside), "destination": str(box.root / "in.txt")}),
        ("files.copy", {"source": str(box.root / "a"), "destination": str(outside)}),
        ("files.move", {"source": str(outside), "destination": str(box.root / "in.txt")}),
    ]:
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
    assert (
        box("files.write", path=str(box.root / "dirlink" / "new.txt"), content="x")["error"]
        == "path_outside_allowed_roots"
    )
    assert not (tmp_path / "new.txt").exists()


def test_a_recursive_listing_never_enters_a_symlinked_folder(box, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    (other / "hidden.txt").write_text("x")
    (box.root / "toother").symlink_to(other)
    out = box("files.list", path=str(box.root), recursive=True)
    assert "hidden.txt" not in out["details"] and "toother" in out["details"]


def test_system_and_secret_folders_stay_closed_even_when_the_whole_disk_is_allowed(monkeypatch, tmp_path):
    monkeypatch.setenv(MOD.ROOTS_ENV, "/")
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "id_rsa").write_text("KEY")
    plugin = MOD.create_plugin({})
    for path in ("/etc/hostname", "/proc/self/environ", str(tmp_path / ".ssh" / "id_rsa"), "/root/x", "/dev/null"):
        got = asyncio.run(plugin.invoke("files.read", {"path": path}))
        assert got["ok"] is False and got["error"] == "path_denied", (path, got)
    assert (
        asyncio.run(plugin.invoke("files.write", {"path": "/etc/pai-test", "content": "x"}))["error"] == "path_denied"
    )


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
    return [line.split("\t")[0] for line in out["details"].splitlines()]


def test_list_sorts_by_size_time_and_other_keys(box):
    import os

    for name, size, mtime in (("a.log", 10, 300), ("b.log", 300, 100), ("c.txt", 50, 200), ("d.log", 100, 400)):
        f = box.root / name
        f.write_text("x" * size)
        os.utime(f, (mtime, mtime))
    (box.root / "sub").mkdir()
    p = str(box.root)
    assert _names(box("files.list", path=p, sort="size", type="file")) == [
        "b.log",
        "d.log",
        "c.txt",
        "a.log",
    ]  # biggest first
    assert _names(box("files.list", path=p, sort="size", order="asc", type="file"))[0] == "a.log"
    assert _names(box("files.list", path=p, sort="modified", type="file")) == [
        "d.log",
        "a.log",
        "c.txt",
        "b.log",
    ]  # newest first
    assert _names(box("files.list", path=p, sort="extension", type="file"))[-1] == "c.txt"
    top = box("files.list", path=p, sort="size", limit=2, pattern="*.LOG")  # the 2 biggest logs, ONE call
    assert _names(top) == ["b.log", "d.log"] and top["truncated"] is True
    assert _names(box("files.list", path=p, type="dir")) == ["sub"]
    assert box("files.list", path=p, sort="colour")["error"] == "bad_parameter"
    assert box("files.list", path=p, order="sideways")["error"] == "bad_parameter"


def test_list_without_sort_keeps_the_name_order_and_early_stop(box):
    for n in ("b", "a", "c"):
        (box.root / n).write_text("x")
    assert _names(box("files.list", path=str(box.root), limit=2)) == ["a", "b"]


# ------------------------------------------------------------------------------------- inside files, size, compare, pack


def _log(box, name, lines):
    f = box.root / name
    f.write_text("".join(f"{x}\n" for x in lines))
    return f


def test_read_tail_head_and_byte_range_on_a_big_file(box):
    f = _log(box, "big.log", [f"line {i}" for i in range(1, 2001)])
    assert box("files.read", path=str(f), tail=3, maxBytes=1000)["content"] == "line 1998\nline 1999\nline 2000\n"
    assert box("files.read", path=str(f), head=2)["content"] == "line 1\nline 2\n"
    assert box("files.read", path=str(f), offset=0, length=6)["content"] == "line 1"
    assert box("files.read", path=str(f), tail=2, head=2)["error"] == "bad_parameter"
    assert box("files.read", path=str(f), tail="x")["error"] == "bad_parameter"
    assert box("files.read", path=str(f), maxBytes=10)["error"] == "file_too_large"  # whole read still limited


def test_a_catastrophic_regex_is_stopped_quickly_and_the_agent_loop_keeps_running(box):
    """ISS-0156: (a+)+$ on 26 'a's + 'b' took 5.3 s (and froze the process: re holds the GIL)."""
    import asyncio
    import time

    (box.root / "evil.txt").write_text("a" * 26 + "b\n")
    gaps = []

    async def go():
        async def ticker():
            last = time.monotonic()
            while True:
                await asyncio.sleep(0.02)
                now = time.monotonic()
                gaps.append(now - last)
                last = now

        t = asyncio.create_task(ticker())
        out = await MOD.create_plugin({}).invoke(
            "files.grep", {"path": str(box.root / "evil.txt"), "pattern": "(a+)+$", "regex": True}
        )
        t.cancel()
        return out

    start = time.monotonic()
    out = asyncio.run(go())
    assert time.monotonic() - start < 4 and out["ok"] is False and out["error"] == "pattern_too_slow"
    assert max(gaps) < 0.5  # the event loop was never blocked
    assert (
        box("files.grep", path=str(box.root / "evil.txt"), pattern="(a+)+$", regex=True, max_matches=1)["error"]
        == "pattern_too_slow"
    )


def test_a_normal_regex_still_matches_through_the_worker(box):
    (box.root / "ok.txt").write_text("x1\nERR 5\nERR 7\n")
    out = box("files.grep", path=str(box.root / "ok.txt"), pattern=r"ERR \d", regex=True)
    assert out["ok"] and out["matches"] == 2


def test_grep_finds_lines_in_one_file_and_across_a_folder(box):
    _log(box, "a.log", ["ok", "ERROR disk full", "ok"])
    _log(box, "b.log", ["fine", "error: timeout", "ERROR again"])
    _log(box, "c.txt", ["ERROR in a text file"])
    (box.root / "bin.dat").write_bytes(b"\x00ERROR\x00")
    one = box("files.grep", path=str(box.root / "a.log"), pattern="ERROR", context=1)
    assert one["matches"] == 1 and "a.log:2: ERROR disk full" in one["text"] and "a.log:1- ok" in one["text"]
    many = box("files.grep", path=str(box.root), pattern="error", ignore_case=True, glob="*.log")
    assert many["matches"] == 3 and many["files_with_matches"] == 2 and many["files_skipped"] == 0
    assert box("files.grep", path=str(box.root), pattern="ERROR")["files_skipped"] == 1  # the binary file
    assert (
        box("files.grep", path=str(box.root), pattern=r"ERR\w+ (disk|again)", regex=True, glob="*.log")["matches"] == 2
    )
    assert box("files.grep", path=str(box.root), pattern="(", regex=True)["error"] == "bad_parameter"
    capped = box("files.grep", path=str(box.root), pattern="ERROR", ignore_case=True, max_matches=1)
    assert capped["matches"] == 1 and capped["truncated"] is True


def test_list_filters_by_size_and_time(box):
    import os

    for name, size, mtime in (("old.log", 500, 1000000000), ("new.log", 5, 1700000000), ("big.log", 900, 1750000000)):
        f = box.root / name
        f.write_text("x" * size)
        os.utime(f, (mtime, mtime))
    p = str(box.root)
    assert _names(box("files.list", path=p, min_size=100, sort="size")) == ["big.log", "old.log"]
    assert _names(box("files.list", path=p, modified_after="2023-01-01", sort="name")) == ["big.log", "new.log"]
    assert _names(box("files.list", path=p, modified_before=1500000000)) == ["old.log"]
    assert box("files.list", path=p, modified_after="last tuesday")["error"] == "bad_parameter"


def test_mkdir_hash_diff_du_and_stat_extras(box):
    import hashlib

    d = box.root / "x" / "y"
    assert box("files.mkdir", path=str(d))["ok"] and d.is_dir() and box("files.mkdir", path=str(d))["ok"]
    assert box("files.mkdir", path=str(box.root / "p" / "q"), parents=False)["error"] == "file_not_found"
    a, b = _log(box, "a.txt", ["one", "two", "three"]), _log(box, "b.txt", ["one", "TWO", "three"])
    h = box("files.hash", path=str(a))
    assert (
        h["hash"] == hashlib.sha256(a.read_bytes()).hexdigest()
        and h["algorithm"] == "sha256"
        and h["size"] == a.stat().st_size
    )
    assert box("files.hash", path=str(a), algorithm="sha512")["error"] == "bad_parameter"
    same = box("files.diff", path=str(a), other=str(a))
    assert same["identical"] is True and "diff" not in same
    diff = box("files.diff", path=str(a), other=str(b))
    assert diff["identical"] is False and "-two" in diff["diff"] and "+TWO" in diff["diff"]
    (box.root / "sub").mkdir()
    (box.root / "sub" / "f").write_text("x" * 100)
    du = box("files.du", path=str(box.root))
    assert du["total_bytes"] >= 100 and du["details"].splitlines()[0].startswith("sub\tdir\t100\t1")
    # 1.1.11 (shared contract): entries is a list of names, items the same children as objects, biggest first.
    assert du["entries"][0] == "sub" and du["items"][0] == {"name": "sub", "kind": "dir", "size": 100}
    assert [i["name"] for i in du["items"]] == du["entries"]
    st = box("files.stat", path=str(a))
    assert st["media_type"] == "text/plain" and st["mode"].startswith("0o") and st["modified"].endswith("Z")


def test_read_many_checks_every_path_and_reports_failures(box):
    a, b = _log(box, "a.txt", ["alpha"]), _log(box, "b.txt", ["beta"])
    out = box("files.read_many", paths=[str(a), str(b), str(box.root / "missing.txt")])
    assert (
        out["count"] == 2
        and "alpha" in out["text"]
        and "beta" in out["text"]
        and out["failed"][0]["error"] == "file_not_found"
    )
    assert box("files.read_many", paths=[str(a), "/etc/passwd"])["error"] == "path_denied"  # nothing is read
    assert box("files.read_many", paths=[])["error"] == "missing_required_param"
    assert box("files.read_many", paths=[str(a)] * 21)["error"] == "bad_parameter"


def test_archive_and_extract_round_trip_and_refuse_unsafe_members(box):
    import io
    import tarfile
    import zipfile

    src = box.root / "proj"
    (src / "sub").mkdir(parents=True)
    (src / "a.txt").write_text("A")
    (src / "sub" / "b.txt").write_text("B")
    for fmt, name in (("zip", "out.zip"), ("tar.gz", "out.tar.gz")):
        made = box("files.archive", source=str(src), destination=str(box.root / name), format=fmt)
        assert made["ok"] and made["files"] == 2
        assert box("files.archive", source=str(src), destination=str(box.root / name))["error"] == "already_exists"
        done = box("files.extract", source=str(box.root / name), destination=str(box.root / f"un_{fmt}"))
        assert done["extracted"] == 2 and (box.root / f"un_{fmt}" / "proj" / "sub" / "b.txt").read_text() == "B"
        again = box("files.extract", source=str(box.root / name), destination=str(box.root / f"un_{fmt}"))
        assert again["extracted"] == 0 and again["skipped"] == 2  # never overwrites
    evil = box.root / "evil.zip"
    with zipfile.ZipFile(evil, "w") as z:
        z.writestr("../escape.txt", "no")
        z.writestr("/abs.txt", "no")
        z.writestr("fine.txt", "yes")
    out = box("files.extract", source=str(evil), destination=str(box.root / "safe"))
    assert out["extracted"] == 1 and out["skipped"] == 2
    assert not (box.root / "escape.txt").exists() and (box.root / "safe" / "fine.txt").read_text() == "yes"
    link = box.root / "link.tar"
    with tarfile.open(link, "w") as t:
        info = tarfile.TarInfo("ln")
        info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
        t.addfile(info)
        data = io.BytesIO(b"ok")
        t.addfile(tarfile.TarInfo("real.txt"), data) if False else None
    assert box("files.extract", source=str(link), destination=str(box.root / "l"))["extracted"] == 0
    assert (
        box("files.extract", source=str(box.root / "proj" / "a.txt"), destination=str(box.root / "z"))["error"]
        == "bad_parameter"
    )


def test_grep_can_choose_the_biggest_or_newest_files_in_one_call(box):
    import os

    for name, size, mtime in (("a.log", 10, 300), ("b.log", 300, 100), ("c.log", 50, 200), ("d.txt", 999, 400)):
        f = box.root / name
        f.write_text("ERROR x\n" + "y" * size)
        os.utime(f, (mtime, mtime))
    p = str(box.root)
    big = box("files.grep", path=p, pattern="ERROR", glob="*.log", sort="size", max_files=2)
    assert big["files_scanned"] == 2 and big["searched"].splitlines() == [
        str(box.root / "b.log"),
        str(box.root / "c.log"),
    ]
    assert [ln.split(":")[0] for ln in big["text"].splitlines()] == [str(box.root / "b.log"), str(box.root / "c.log")]
    new = box("files.grep", path=p, pattern="ERROR", glob="*.log", sort="modified", max_files=1)
    assert new["searched"].splitlines() == [str(box.root / "a.log")]
    small = box("files.grep", path=p, pattern="ERROR", glob="*.log", sort="size", order="asc", max_files=1)
    assert small["searched"].splitlines() == [str(box.root / "a.log")]
    assert box("files.grep", path=p, pattern="ERROR", glob="*.log", max_files=1)["files_scanned"] == 1
    assert box("files.grep", path=p, pattern="ERROR", sort="colour")["error"] == "bad_parameter"
    assert box("files.grep", path=p, pattern="ERROR", max_files="many")["error"] == "bad_parameter"


def test_overwrite_and_create_dirs_follow_the_shared_contract(box):
    """1.1.11 (PAI-ORCH-034 4.7): an existing destination is replaced only with overwrite true (as on Android), and
    create_dirs false refuses a missing parent folder."""
    a, b = box.root / "a.txt", box.root / "b.txt"
    a.write_text("new")
    b.write_text("old")
    for cap in ("files.copy", "files.move"):
        refused = box(cap, source=str(a), destination=str(b))
        assert refused["ok"] is False and refused["error"] == "destination_exists" and "overwrite" in refused["message"]
        assert b.read_text() == "old" and a.exists()
    assert box("files.copy", source=str(a), destination=str(b), overwrite=True)["ok"] and b.read_text() == "new"
    a.write_text("newer")
    assert box("files.move", source=str(a), destination=str(b), overwrite=True)["ok"] and b.read_text() == "newer"
    assert not a.exists()
    missing = box.root / "no" / "such" / "f.txt"
    refused = box("files.write", path=str(missing), content="x", create_dirs=False)
    assert refused["error"] == "parent_missing" and not missing.parent.exists()
    assert box("files.write", path=str(missing), content="x")["ok"] and missing.read_text() == "x"
    # The checks never widen the allowed folders: an outside destination is still refused first.
    outside = box.root.parent / "outside.txt"
    assert box("files.copy", source=str(b), destination=str(outside), overwrite=True)["ok"] is False
    assert not outside.exists()


def test_the_agents_own_folder_and_shell_startup_files_are_closed_and_hard_links_refused(monkeypatch, tmp_path):
    """ISS-0161: ~/.pai (device token) and rc files with home allowed; a hard link inside a root is not opened."""
    monkeypatch.setenv(MOD.ROOTS_ENV, str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".pai" / "state").mkdir(parents=True)
    (tmp_path / ".pai" / "state" / "device_token").write_text("TOKEN")
    (tmp_path / ".bashrc").write_text("echo hi")
    plugin = MOD.create_plugin({})
    for path in (".pai/state/device_token", ".bashrc"):
        for cap, extra in (("files.read", {}), ("files.write", {"content": "x"})):
            got = asyncio.run(plugin.invoke(cap, {"path": str(tmp_path / path), **extra}))
            assert got["error"] == "path_denied", (cap, path, got)
    (tmp_path / "a.txt").write_text("data")
    os.link(tmp_path / "a.txt", tmp_path / "b.txt")
    got = asyncio.run(plugin.invoke("files.read", {"path": str(tmp_path / "b.txt")}))
    assert got["error"] == "path_denied"


def test_grep_shares_the_matches_between_the_files_it_searches(box):
    for name, lines in (("big.log", 5000), ("mid.log", 3000), ("small.log", 5)):
        (box.root / name).write_text("".join(f"ERROR {name} {n}\n" for n in range(lines)))
    out = box("files.grep", path=str(box.root), pattern="ERROR", glob="*.log", sort="size", max_files=3)
    per_file = {n: out["text"].count(f"ERROR {n}") for n in ("big.log", "mid.log", "small.log")}
    assert per_file["small.log"] == 5 and abs(per_file["big.log"] - per_file["mid.log"]) <= 1
    assert sum(per_file.values()) == out["matches"] == 200
    assert out["files_with_matches"] == out["files_scanned"] == 3 and out["truncated"] is True


def test_grep_text_fits_a_later_step_and_keeps_every_file(box):
    for name in ("a.log", "b.log", "c.log"):
        (box.root / name).write_text(("x" * 1200 + " ERROR here " + "y" * 700 + "\n") * 500)
    out = box("files.grep", path=str(box.root), pattern="ERROR", max_matches=1000)
    assert len(out["text"].encode()) <= MOD.GREP_TEXT_MAX and out["truncated"] is True
    assert all(f"{name}:1:" in out["text"] for name in ("a.log", "b.log", "c.log"))
    lines = out["text"].splitlines()
    assert len(lines) == out["matches"] and all("ERROR here" in line for line in lines)  # cut around the match


def test_grep_in_many_files_still_stops_at_the_cap(box):
    for n in range(MOD.GREP_SHARED_FILES + 5):
        (box.root / f"{n:02}.log").write_text("ERROR\n" * 3)
    out = box("files.grep", path=str(box.root), pattern="ERROR", max_matches=4)
    assert out["matches"] == 4 and out["files_scanned"] == 2 and out["truncated"] is True
