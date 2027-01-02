"""The native (C++) Files plugin for Linux desktops (newest version), through the C ABI v2 with typed parameters."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
from native_kit import host_result, invoke, library
from registry_kit import REGISTRY, latest_version

DIR = REGISTRY / "files"
NEWEST = latest_version("files")


def truthy(v):
    return v is True or v == "true"


@pytest.fixture
def box(tmp_path):
    so = library("files", "libpai_files.so", "PAI_FILES_SO")
    root = tmp_path / "data"
    root.mkdir()
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path), "PAI_FILES_ROOTS": str(root)}

    def call(cap, **params):
        typed = {k: (str(v) if isinstance(v, Path) else v) for k, v in params.items()}
        return host_result(invoke(so, cap, typed, env))

    call.root = root
    return call


def names(out):
    # entries is the list of names (1.2.8); details keeps the tab lines, whose first field is the same name
    assert out["entries"] == [line.split("\t")[0] for line in out["details"].splitlines()]
    return out["entries"]


def logfile(box, name, lines):
    f = box.root / name
    f.write_text("".join(f"{x}\n" for x in lines))
    return f


def test_the_manifest_matches_what_the_library_offers():
    m = json.loads((DIR / NEWEST / "linux" / "manifest.json").read_text())
    ids = {c["id"] for c in m["capabilities"]}
    assert (
        m["version"] == NEWEST
        and {"files.grep", "files.du", "files.hash", "files.diff", "files.mkdir", "files.archive", "files.extract"}
        <= ids
    )
    src = (DIR / NEWEST / "linux" / "src" / "files_plugin.cpp").read_text()
    for cid in ids:
        assert f'"{cid}"' in src, cid


def test_list_sorts_filters_and_reports_time(box):
    for name, size, mtime in (("a.log", 10, 300), ("b.log", 300, 100), ("c.txt", 50, 200), ("d.log", 100, 400)):
        f = box.root / name
        f.write_text("x" * size)
        os.utime(f, (mtime, mtime))
    (box.root / "sub").mkdir()
    p = str(box.root)
    assert names(box("files.list", path=p, sort="size", type="file")) == ["b.log", "d.log", "c.txt", "a.log"]
    assert names(box("files.list", path=p, sort="size", order="asc", type="file"))[0] == "a.log"
    assert names(box("files.list", path=p, sort="modified", type="file")) == ["d.log", "a.log", "c.txt", "b.log"]
    top = box("files.list", path=p, sort="size", limit=2, pattern="*.LOG")
    assert names(top) == ["b.log", "d.log"] and truthy(top["truncated"])
    assert names(box("files.list", path=p, type="dir")) == ["sub"]
    assert names(box("files.list", path=p, min_size=100, sort="size")) == ["b.log", "d.log"]
    assert names(box("files.list", path=p, modified_after="1970-01-01T00:05:00", type="file")) == ["a.log", "d.log"]
    assert box("files.list", path=p, sort="colour")["error"] == "bad_parameter"
    assert box("files.list", path=p, modified_after="last tuesday")["error"] == "bad_parameter"
    assert box("files.list", path=p, sort="name")["details"].splitlines()[0].split("\t")[3].endswith("Z")
    assert names(box("files.list", path=p, limit=2)) == ["a.log", "b.log"]  # by name, stops at the limit


def test_read_tail_head_and_byte_range(box):
    f = logfile(box, "big.log", [f"line {i}" for i in range(1, 2001)])
    assert box("files.read", path=str(f), tail=3)["content"] == "line 1998\nline 1999\nline 2000\n"
    assert box("files.read", path=str(f), head=2)["content"] == "line 1\nline 2\n"
    assert box("files.read", path=str(f), offset=0, length=6)["content"] == "line 1"
    assert box("files.read", path=str(f), tail=2, head=2)["error"] == "bad_parameter"
    assert box("files.read", path=str(f), tail="x")["error"] == "bad_parameter"
    assert box("files.read", path=str(f), max_bytes=10)["error"] == "file_too_large"


def test_grep_finds_lines_in_a_file_and_across_a_folder(box):
    logfile(box, "a.log", ["ok", "ERROR disk full", "ok"])
    logfile(box, "b.log", ["fine", "error: timeout", "ERROR again"])
    logfile(box, "c.txt", ["ERROR in a text file"])
    (box.root / "bin.dat").write_bytes(b"\x00ERROR\x00")
    one = box("files.grep", path=str(box.root / "a.log"), pattern="ERROR", context=1)
    assert str(one["matches"]) == "1" and "a.log:2: ERROR disk full" in one["text"] and "a.log:1- ok" in one["text"]
    many = box("files.grep", path=str(box.root), pattern="error", ignore_case=True, glob="*.log")
    assert (str(many["matches"]), str(many["files_with_matches"])) == ("3", "2")
    assert str(box("files.grep", path=str(box.root), pattern="ERROR")["files_skipped"]) == "1"
    assert (
        str(
            box("files.grep", path=str(box.root), pattern=r"ERR[A-Z]+ (disk|again)", regex=True, glob="*.log")[
                "matches"
            ]
        )
        == "2"
    )
    assert box("files.grep", path=str(box.root), pattern="(", regex=True)["error"] == "bad_parameter"
    capped = box("files.grep", path=str(box.root), pattern="ERROR", ignore_case=True, max_matches=1)
    assert str(capped["matches"]) == "1" and truthy(capped["truncated"])


def test_grep_groups_tells_each_kind_of_line_once_with_its_number_and_times(box):
    lines = [f"2027-01-02 11:00:{n:02d} ERROR disk quota exceeded for user {n}" for n in range(5)]
    lines += ["2027-01-02 11:01:00 ERROR connection to 10.0.0.7:5432 refused", "2027-01-02 11:01:01 INFO ok"]
    f = logfile(box, "app.log", lines)
    out = box("files.grep_groups", path=str(f), pattern="ERROR")
    assert (out["kinds"], out["matches"], out["complete"], out["truncated"]) == (2, 6, True, False)
    assert "app.log: 6 matching lines, 2 kinds" in out["text"]
    assert "5 times, 2027-01-02 11:00:00 to 2027-01-02 11:00:04, first in line 1" in out["text"]


def test_a_file_over_50_mb_is_searched_and_every_match_counted(box):
    f = box.root / "big.log"
    f.write_bytes((b"INFO " + b"x" * 1000 + b"\n") * 60_000 + b"ERROR at the very end\n")
    assert f.stat().st_size > 50 * 1024 * 1024
    out = box("files.grep", path=str(f), pattern="ERROR")
    assert (out["total_matches"], out["files_skipped"], out["complete"]) == (1, 0, True)
    assert "big.log:60001: ERROR at the very end" in out["text"]
    assert box("files.count", path=str(f))["lines"] == 60_001


def test_a_pattern_that_repeats_a_repeat_is_refused_instead_of_running_for_ever(box):
    f = logfile(box, "a.log", ["a" * 1500 + "!"])
    for pattern in ("(a+)+$", "(a*)*b", "((ab)*c+)+"):
        out = box("files.grep", path=str(f), pattern=pattern, regex=True)
        assert (out["ok"], out["error"]) == (False, "pattern_too_slow"), pattern
        assert out["hint"]
    # a repeated group without a repeat in it, and a bounded repeat, are fine
    assert box("files.grep", path=str(f), pattern=r"(aaa)+!", regex=True)["total_matches"] == 1
    assert box("files.grep", path=str(f), pattern=r"([a-z]+!){1}", regex=True)["total_matches"] == 1


def test_grep_groups_and_count_refuse_what_they_cannot_use(box):
    f = logfile(box, "a.log", ["ERROR"])
    assert box("files.grep_groups", path=str(f), pattern="")["error"] == "bad_parameter"
    assert box("files.grep_groups", path=str(f), pattern="(", regex=True)["error"] == "bad_parameter"
    assert box("files.grep_groups", path=str(box.root / "no.log"), pattern="x")["error"] == "file_not_found"
    assert box("files.count", path=str(box.root))["error"] == "file_not_found"
    assert box("files.count", path="/etc/hostname")["ok"] is False


def test_mkdir_hash_diff_du_and_stat_extras(box):
    import hashlib

    d = box.root / "x" / "y"
    assert (
        truthy(box("files.mkdir", path=str(d))["ok"]) and d.is_dir() and truthy(box("files.mkdir", path=str(d))["ok"])
    )
    assert box("files.mkdir", path=str(box.root / "p" / "q"), parents=False)["error"] == "file_not_found"
    a, b = logfile(box, "a.txt", ["one", "two", "three"]), logfile(box, "b.txt", ["one", "TWO", "three"])
    big = box.root / "big.bin"
    big.write_bytes(os.urandom(300000))
    for f in (a, big, box.root / "empty"):
        f.write_bytes(f.read_bytes()) if f.exists() else f.write_bytes(b"")
        assert box("files.hash", path=str(f))["hash"] == hashlib.sha256(f.read_bytes()).hexdigest()
    assert box("files.hash", path=str(a), algorithm="md5")["error"] == "bad_parameter"
    same = box("files.diff", path=str(a), other=str(a))
    assert truthy(same["identical"]) and "diff" not in same
    diff = box("files.diff", path=str(a), other=str(b))
    assert not truthy(diff["identical"]) and "-two" in diff["diff"] and "+TWO" in diff["diff"] and "@@" in diff["diff"]
    (box.root / "sub").mkdir()
    (box.root / "sub" / "f").write_text("x" * 100)
    du = box("files.du", path=str(box.root))
    assert int(du["total_bytes"]) >= 100 and any(ln.startswith("sub\tdir\t100\t1") for ln in du["details"].splitlines())
    st = box("files.stat", path=str(a))
    assert st["media_type"] == "text/plain" and st["mode"].startswith("0o") and st["modified"].endswith("Z")


@pytest.mark.skipif(shutil.which("tar") is None, reason="tar is not installed")
def test_archive_and_extract_tar_gz_and_refuse_unsafe_members(box, tmp_path):
    import io
    import tarfile

    src = box.root / "proj"
    (src / "sub").mkdir(parents=True)
    (src / "a.txt").write_text("A")
    (src / "sub" / "b.txt").write_text("B")
    made = box("files.archive", source=str(src), destination=str(box.root / "out.tar.gz"))
    assert truthy(made["ok"]) and made["format"] == "tar.gz"
    assert box("files.archive", source=str(src), destination=str(box.root / "out.tar.gz"))["error"] == "already_exists"
    assert box("files.archive", source=str(src), destination=str(box.root / "x.zip"))["error"] == "bad_parameter"
    done = box("files.extract", source=str(box.root / "out.tar.gz"), destination=str(box.root / "un"))
    assert str(done["extracted"]) == "2" and (box.root / "un" / "proj" / "sub" / "b.txt").read_text() == "B"
    (box.root / "un" / "proj" / "a.txt").write_text("CHANGED")
    box("files.extract", source=str(box.root / "out.tar.gz"), destination=str(box.root / "un"))
    assert (box.root / "un" / "proj" / "a.txt").read_text() == "CHANGED"  # never overwrites
    for name, kind in (("../escape.txt", "file"), ("/abs.txt", "file"), ("ln", "link")):
        bad = box.root / f"bad_{kind}_{abs(hash(name))}.tar.gz"
        with tarfile.open(bad, "w:gz") as t:
            info = tarfile.TarInfo(name)
            if kind == "link":
                info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
                t.addfile(info)
            else:
                data = b"no"
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
        out = box("files.extract", source=str(bad), destination=str(box.root / f"safe_{kind}"))
        assert out["error"] == "unsafe_archive", name
    assert not (box.root / "escape.txt").exists()
    assert (
        box("files.extract", source=str(box.root / "proj" / "a.txt"), destination=str(box.root / "z"))["error"]
        == "bad_parameter"
    )


def test_grep_can_choose_the_biggest_or_newest_files_in_one_call(box):
    for name, size, mtime in (("a.log", 10, 300), ("b.log", 300, 100), ("c.log", 50, 200), ("d.txt", 999, 400)):
        f = box.root / name
        f.write_text("ERROR x\n" + "y" * size)
        os.utime(f, (mtime, mtime))
    p = str(box.root)
    big = box("files.grep", path=p, pattern="ERROR", glob="*.log", sort="size", max_files=2)
    assert str(big["files_scanned"]) == "2" and big["searched"].splitlines() == [
        str(box.root / "b.log"),
        str(box.root / "c.log"),
    ]
    assert [ln.split(":")[0] for ln in big["text"].splitlines()] == [str(box.root / "b.log"), str(box.root / "c.log")]
    assert box("files.grep", path=p, pattern="ERROR", glob="*.log", sort="modified", max_files=1)[
        "searched"
    ].splitlines() == [str(box.root / "a.log")]
    assert box("files.grep", path=p, pattern="ERROR", glob="*.log", sort="size", order="asc", max_files=1)[
        "searched"
    ].splitlines() == [str(box.root / "a.log")]
    assert str(box("files.grep", path=p, pattern="ERROR", glob="*.log", max_files=1)["files_scanned"]) == "1"
    assert box("files.grep", path=p, pattern="ERROR", sort="colour")["error"] == "bad_parameter"
    assert box("files.grep", path=p, pattern="ERROR", max_files="many")["error"] == "bad_parameter"


def test_a_binary_read_returns_a_blob_not_base64_and_text_is_unchanged(box, tmp_path):
    so = library("files", "libpai_files.so", "PAI_FILES_SO")
    data = bytes(range(256)) * 8
    f = box.root / "pic.png"
    f.write_bytes(data)
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path), "PAI_FILES_ROOTS": str(box.root)}
    out = invoke(so, "files.read", {"path": str(f), "binary": True}, env, blob_dir=tmp_path / "blobs")
    assert out["error"] is None and [b["name"] for b in out["blobs"]] == ["content"]
    assert out["blobs"][0]["mime_type"] == "image/png" and out["blobs"][0]["size"] == len(data)
    assert (tmp_path / "blobs" / "content.bin").read_bytes() == data
    result = host_result(out)
    assert result["encoding"] == "blob" and result["blob"]["sha256"] == out["blobs"][0]["sha256"] and "content" not in result
    assert result["size"] == len(data) and "base64" not in json.dumps(result).lower()
    # a text read of the same plugin carries no blob
    (box.root / "t.txt").write_text("hi")
    text = invoke(so, "files.read", {"path": str(box.root / "t.txt")}, env)
    assert text["blobs"] == [] and text["result"]["content"] == "hi" and text["result"]["encoding"] == "raw"
    # too big for a blob: refused with a code and a hint, nothing attached
    (box.root / "big.bin").write_bytes(b"\x00" * (8 * 1024 * 1024 + 1))
    big = invoke(so, "files.read", {"path": str(box.root / "big.bin"), "binary": True, "maxBytes": 10 * 1024 * 1024}, env)
    assert big["error"] == "file_too_large" and big["blobs"] == [] and big["result"]["max_bytes"] == 8 * 1024 * 1024


def test_every_capability_that_asks_first_says_why_and_declares_the_filesystem_permission():
    m = json.loads((DIR / NEWEST / "linux" / "manifest.json").read_text())
    for cap in m["capabilities"]:
        assert "filesystem" in cap["permissions"], cap["id"]
        if cap.get("requireConfirmation") is True:
            assert cap.get("confirmationReason", "").strip(), f"{cap['id']} asks first without saying why"


# Every capability of the newest manifest.
CAPABILITIES = [
    "files.list", "files.read", "files.write", "files.stat", "files.delete", "files.copy", "files.move",
    "files.grep", "files.grep_groups", "files.count", "files.mkdir", "files.hash", "files.diff", "files.du", "files.archive",
    "files.extract",
]  # fmt: skip


def test_the_newest_manifest_declares_max_bytes_and_the_library_honours_both_spellings(box):
    """PAI-ORCH-034 phase 5: files.read declares max_bytes (the name of the server and Android plugins); the shipped
    library reads max_bytes and the older maxBytes, so plans written with either keep working."""
    m = json.loads((DIR / NEWEST / "linux" / "manifest.json").read_text())
    assert [c["id"] for c in m["capabilities"]] == CAPABILITIES
    props = next(c for c in m["capabilities"] if c["id"] == "files.read")["parameters"]["properties"]
    assert "max_bytes" in props and "maxBytes" not in props
    f = logfile(box, "small.log", ["0123456789"] * 3)
    assert box("files.read", path=str(f), max_bytes=10)["error"] == "file_too_large"
    assert box("files.read", path=str(f), maxBytes=10)["error"] == "file_too_large"
    assert box("files.read", path=str(f), max_bytes=1000)["content"] == "0123456789\n" * 3
