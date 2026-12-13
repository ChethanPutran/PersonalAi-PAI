"""The native (C++) Files plugin for Linux desktops, loaded through the device agent's own ctypes adapter."""

from __future__ import annotations

import ctypes
import json
import os
import shutil
from ctypes import CFUNCTYPE, POINTER, Structure, c_char_p, c_int, c_size_t, c_void_p
from pathlib import Path

import pytest

DIR = Path(__file__).resolve().parents[2] / "plugin_registry" / "plugins" / "files"
LIB = DIR / "1.2.1" / "linux" / "artifact" / "libpai_files.so"
pytestmark = pytest.mark.skipif(
    not LIB.exists(), reason="libpai_files.so 1.2.1 is not built (plugin_registry/shared/build_linux.sh files@1.2.1)"
)


class _KV(Structure):
    _fields_ = [("key", c_char_p), ("value", c_char_p)]


class _KVList(Structure):
    _fields_ = [("items", POINTER(_KV)), ("count", c_size_t)]


class _Module(Structure):
    _fields_ = [
        ("abi_version", c_int),
        ("name", CFUNCTYPE(c_char_p)),
        ("capabilities", CFUNCTYPE(POINTER(c_char_p), POINTER(c_size_t))),
        ("permissions", CFUNCTYPE(POINTER(c_char_p), POINTER(c_size_t))),
        ("invoke", CFUNCTYPE(c_int, c_char_p, POINTER(_KVList), POINTER(_KVList), POINTER(c_void_p))),
        ("request_permissions", c_void_p),
        ("free_kv_list", CFUNCTYPE(None, POINTER(_KVList))),
        ("free_string", CFUNCTYPE(None, c_void_p)),
    ]


class Native:
    """The plugin through its C ABI (plugin_registry/interface/c/pai_plugin_abi.h): string parameters in, strings out."""

    def __init__(self, lib: Path):
        self.lib = ctypes.CDLL(str(lib))
        self.lib.pai_plugin_module_create.restype = POINTER(_Module)
        self.m = self.lib.pai_plugin_module_create().contents

    def invoke(self, capability: str, params: dict) -> dict:
        items = (_KV * max(1, len(params)))(*[_KV(k.encode(), v.encode()) for k, v in params.items()])
        plist, out, err = _KVList(items, len(params)), _KVList(), c_void_p()
        self.m.invoke(capability.encode(), ctypes.byref(plist), ctypes.byref(out), ctypes.byref(err))
        result = {out.items[i].key.decode(): out.items[i].value.decode("utf-8", "replace") for i in range(out.count)}
        self.m.free_kv_list(ctypes.byref(out))
        if err:
            self.m.free_string(err)
        return result


def truthy(v):
    return v is True or v == "true"


@pytest.fixture
def box(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv("PAI_FILES_ROOTS", str(root))
    plugin = Native(LIB)

    def call(cap, **params):
        return plugin.invoke(cap, {k: (str(v).lower() if isinstance(v, bool) else str(v)) for k, v in params.items()})

    call.root = root
    return call


def names(out):
    return [line.split("\t")[0] for line in out["entries"].splitlines()]


def logfile(box, name, lines):
    f = box.root / name
    f.write_text("".join(f"{x}\n" for x in lines))
    return f


def test_the_manifest_matches_what_the_library_offers():
    m = json.loads((DIR / "1.2.1" / "linux" / "manifest.json").read_text())
    ids = {c["id"] for c in m["capabilities"]}
    assert (
        m["version"] == "1.2.1"
        and {"files.grep", "files.du", "files.hash", "files.diff", "files.mkdir", "files.archive", "files.extract"}
        <= ids
    )
    src = (DIR / "1.2.1" / "linux" / "src" / "files_plugin.cpp").read_text()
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
    assert box("files.list", path=p, sort="name")["entries"].splitlines()[0].split("\t")[3].endswith("Z")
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


def test_mkdir_hash_diff_du_and_stat_extras(box):
    import hashlib

    d = box.root / "x" / "y"
    assert (
        truthy(box("files.mkdir", path=str(d))["ok"]) and d.is_dir() and truthy(box("files.mkdir", path=str(d))["ok"])
    )
    assert box("files.mkdir", path=str(box.root / "p" / "q"), parents="false")["error"] == "file_not_found"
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
    assert int(du["total_bytes"]) >= 100 and any(ln.startswith("sub\tdir\t100\t1") for ln in du["entries"].splitlines())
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
