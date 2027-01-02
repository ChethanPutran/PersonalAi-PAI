"""The native Files plugin (``files``, newest version): every capability is called, and each real result must fit its
declared ``outputSchema``.

The library is loaded through the C ABI like the host does (``native_kit``); the folder rules come from
``PAI_FILES_ROOTS``, so nothing outside a temporary folder is touched.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from native_kit import conforms, host_result, invoke, library
from registry_kit import latest_manifest

ALL_CAPABILITIES = [
    "files.list",
    "files.read",
    "files.write",
    "files.stat",
    "files.delete",
    "files.copy",
    "files.move",
    "files.grep",
    "files.grep_groups",
    "files.count",
    "files.mkdir",
    "files.hash",
    "files.diff",
    "files.du",
    "files.archive",
    "files.extract",
]


@pytest.fixture(scope="module")
def manifest() -> dict:
    return latest_manifest("files")


@pytest.fixture
def box(tmp_path: Path):
    so = library("files", "libpai_files.so", "PAI_FILES_SO")
    root = tmp_path / "data"
    root.mkdir()
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path), "PAI_FILES_ROOTS": str(root)}

    def call(cap: str, **params: object) -> dict:
        typed = {k: (str(v) if isinstance(v, Path) else v) for k, v in params.items()}
        out = invoke(so, cap, typed, env)
        out["host"] = host_result(out)
        return out

    call.root = root
    return call


def check(manifest: dict, cap: str, out: dict) -> dict:
    """The real result of `cap` must fit its declared schema as it is (real types); returns the result."""
    schema = next(c["outputSchema"] for c in manifest["capabilities"] if c["id"] == cap)
    view = out["host"]
    assert not conforms(schema, view), (cap, view, conforms(schema, view))
    return view


def test_the_manifest_names_exactly_the_capabilities_tested_here(manifest) -> None:
    assert sorted(c["id"] for c in manifest["capabilities"]) == sorted(ALL_CAPABILITIES)


def test_every_capability_runs_and_its_result_fits_its_output_schema(box, manifest) -> None:
    root = box.root
    a, c, sub = root / "a.txt", root / "c.txt", root / "sub"
    r = check(manifest, "files.write", box("files.write", path=a, content="hello\nworld\n"))
    assert r["ok"] is True and r["bytes_written"] == 12 and Path(r["path"]) == a.resolve()
    check(manifest, "files.write", box("files.write", path=a, content="more\n", append=True))
    assert a.read_text() == "hello\nworld\nmore\n"
    assert check(manifest, "files.list", box("files.list", path=root))["entries"] == ["a.txt"]
    assert check(manifest, "files.read", box("files.read", path=a))["content"] == "hello\nworld\nmore\n"
    assert check(manifest, "files.stat", box("files.stat", path=a))["is_file"] is True
    r = check(manifest, "files.copy", box("files.copy", source=a, destination=root / "b.txt"))
    assert Path(r["source"]) == a.resolve() and Path(r["destination"]) == (root / "b.txt").resolve()
    r = check(manifest, "files.move", box("files.move", source=root / "b.txt", destination=c))
    assert c.read_text() == a.read_text() and not (root / "b.txt").exists()
    assert check(manifest, "files.grep", box("files.grep", path=a, pattern="world"))["matches"] == 1
    assert check(manifest, "files.grep_groups", box("files.grep_groups", path=a, pattern="hello"))["kinds"] == 1
    assert check(manifest, "files.count", box("files.count", path=a))["lines"] == 3
    check(manifest, "files.mkdir", box("files.mkdir", path=sub))
    assert sub.is_dir()
    assert len(check(manifest, "files.hash", box("files.hash", path=a))["hash"]) == 64
    assert check(manifest, "files.diff", box("files.diff", path=a, other=c))["identical"] is True
    du = check(manifest, "files.du", box("files.du", path=root))
    assert du["files"] == 2 and du["entries"] == ["a.txt", "c.txt", "sub"] and du["items"][0]["name"] == "a.txt"
    check(manifest, "files.archive", box("files.archive", source=sub, destination=root / "sub.tar.gz"))
    check(manifest, "files.extract", box("files.extract", source=root / "sub.tar.gz", destination=root / "out"))
    r = check(manifest, "files.delete", box("files.delete", path=c))
    assert Path(r["path"]) == c.resolve() and not c.exists()


def test_a_failure_is_ok_false_with_a_snake_case_error_and_a_message_for_every_capability(box, manifest) -> None:
    outside = Path("/etc/hostname")
    hostile = {
        "files.list": {"path": "/etc"},
        "files.read": {"path": outside},
        "files.write": {"path": "/etc/pai_test_must_not_exist", "content": "x"},
        "files.stat": {"path": "../../etc/passwd"},
        "files.delete": {"path": "/etc/hostname"},
        "files.copy": {"source": outside, "destination": box.root / "x"},
        "files.move": {"source": box.root / "missing", "destination": "/etc/x"},
        "files.grep": {"path": "/etc", "pattern": "root"},
        "files.grep_groups": {"path": "/etc", "pattern": "root"},
        "files.count": {"path": outside},
        "files.mkdir": {"path": "/etc/pai_dir"},
        "files.hash": {"path": outside},
        "files.diff": {"path": outside, "other": outside},
        "files.du": {"path": "/etc"},
        "files.archive": {"source": "/etc", "destination": box.root / "e.tar.gz"},
        "files.extract": {"source": outside, "destination": box.root / "o"},
    }
    assert sorted(hostile) == sorted(ALL_CAPABILITIES)
    for cap, params in hostile.items():
        out = box(cap, **params)
        res = out["host"]
        assert res["ok"] is False and out["error"], (cap, out)
        assert out["error"] == out["error"].lower() and " " not in out["error"], (cap, out)
        assert res.get("message"), (cap, out)
    assert not Path("/etc/pai_test_must_not_exist").exists() and not Path("/etc/pai_dir").exists()


@pytest.mark.parametrize("cap", ["files.write", "files.delete", "files.copy", "files.move"])
def test_the_added_schemas_declare_the_fields_the_library_returns(manifest, cap) -> None:
    schema = next(c["outputSchema"] for c in manifest["capabilities"] if c["id"] == cap)
    assert json.dumps(schema)  # serialisable
    assert set(schema["properties"]) >= {"ok"} and schema["properties"]["ok"] == {"type": "boolean"}
    assert set(schema.get("required", [])) <= set(schema["properties"])


# ------------------------------------------------------------------------------------------- files.list items


def _aligned(manifest: dict, out: dict) -> list[dict]:
    """``entries`` (names), ``details`` (tab lines) and ``items`` (objects) are one listing in one order."""
    view = check(manifest, "files.list", out)
    items, lines = view["items"], view["details"].splitlines()
    assert len(items) == len(lines) == len(view["entries"]) == view["count"]
    assert view["entries"] == [i["name"] for i in items]
    for item, line in zip(items, lines, strict=True):
        assert line.split("\t") == [item["name"], item["kind"], str(item["size"]), item["modified"]]
        assert isinstance(item["size"], int) and not isinstance(item["size"], bool)
        assert item["kind"] in ("file", "dir") and item["modified"].endswith("Z") and "T" in item["modified"]
    return items


def test_list_items_are_declared_as_typed_objects(manifest) -> None:
    spec = next(c["outputSchema"] for c in manifest["capabilities"] if c["id"] == "files.list")["properties"]
    assert spec["entries"] == {**spec["entries"], "type": "array", "items": {"type": "string"}}  # names, as on the server
    assert spec["details"]["type"] == "string"  # the 1.2.7 text of entries
    assert spec["items"]["type"] == "array" and spec["items"]["items"]["type"] == "object"
    assert {k: v["type"] for k, v in spec["items"]["items"]["properties"].items()} == {
        "name": "string",
        "kind": "string",
        "size": "integer",
        "modified": "string",
    }


def test_list_items_follow_the_entries_lines_for_sort_limit_recursive_and_pattern(box, manifest) -> None:
    root = box.root
    for name, size, mtime in (("a.log", 10, 300), ("b.log", 300, 100), ("c.txt", 50, 200), ("d.log", 100, 400)):
        f = root / name
        f.write_text("x" * size)
        os.utime(f, (mtime, mtime))
    (root / "sub").mkdir()
    (root / "sub" / "deep.log").write_text("y" * 7)
    plain = _aligned(manifest, box("files.list", path=root))
    assert [i["name"] for i in plain] == ["a.log", "b.log", "c.txt", "d.log", "sub"]
    assert plain[0] == {"name": "a.log", "kind": "file", "size": 10, "modified": "1970-01-01T00:05:00Z"}
    assert plain[-1]["kind"] == "dir" and plain[-1]["size"] == 0
    biggest = _aligned(manifest, box("files.list", path=root, sort="size", limit=2, type="file"))
    assert [(i["name"], i["size"]) for i in biggest] == [("b.log", 300), ("d.log", 100)]
    newest = _aligned(manifest, box("files.list", path=root, sort="modified", order="desc", pattern="*.LOG"))
    assert [i["name"] for i in newest] == ["d.log", "a.log", "b.log"]
    deep = [i["name"] for i in _aligned(manifest, box("files.list", path=root, recursive=True))]
    assert any(n.endswith("/sub/deep.log") for n in deep)  # recursive names are paths, as in entries
    assert [i["name"] for i in _aligned(manifest, box("files.list", path=root, limit=1))] == ["a.log"]
    assert _aligned(manifest, box("files.list", path=root, pattern="*.none")) == []


def test_list_items_keep_odd_names_exactly_and_the_folder_rules_still_apply(box, manifest) -> None:
    odd = "we ird ü [1].log"
    (box.root / odd).write_text("z")
    assert _aligned(manifest, box("files.list", path=box.root))[0]["name"] == odd
    for bad in ("/etc", box.root / ".." / "..", "/root/.ssh"):
        res = box("files.list", path=bad)["host"]
        assert res["ok"] is False and "items" not in res, (bad, res)


# ------------------------------------------------------------------------------------- 1.2.8: the shared contract


def test_du_entries_items_and_details_are_one_listing_biggest_first(box, manifest) -> None:
    root = box.root
    (root / "small.txt").write_text("x" * 5)
    (root / "big").mkdir()
    (root / "big" / "f").write_text("y" * 500)
    (root / "mid.bin").write_text("z" * 50)
    du = check(manifest, "files.du", box("files.du", path=root, top=2))
    assert du["entries"] == ["big", "mid.bin"] and [i["name"] for i in du["items"]] == du["entries"]
    assert du["items"][0] == {"name": "big", "kind": "dir", "size": 500}
    assert du["details"].splitlines()[0] == "big\tdir\t500\t1" and len(du["details"].splitlines()) == 2


@pytest.mark.parametrize("cap", ["files.copy", "files.move"])
def test_an_existing_destination_is_refused_unless_overwrite_is_true(box, manifest, cap) -> None:
    root = box.root
    src, dst = root / "src.txt", root / "dst.txt"
    src.write_text("new")
    dst.write_text("old")
    r = check(manifest, cap, box(cap, source=src, destination=dst))
    assert r["ok"] is False and box(cap, source=src, destination=dst)["error"] == "destination_exists" and r["message"]
    assert dst.read_text() == "old" and src.exists()
    (root / "link").symlink_to(root / "nowhere")  # a dangling link is an existing destination too
    assert box(cap, source=src, destination=root / "link")["error"] == "destination_exists"
    r = check(manifest, cap, box(cap, source=src, destination=dst, overwrite=True))
    assert r["ok"] is True and dst.read_text() == "new" and src.exists() == (cap == "files.copy")
    assert box(cap, source=dst, destination=root / "x", overwrite="yes")["error"] == "bad_parameter"
    # the folder rules hold whatever overwrite says
    assert box(cap, source=dst, destination="/etc/pai_must_not_exist", overwrite=True)["host"]["ok"] is False
    assert not Path("/etc/pai_must_not_exist").exists()


def test_create_dirs_false_refuses_a_missing_parent_and_true_is_the_default(box, manifest) -> None:
    root = box.root
    r = check(manifest, "files.write", box("files.write", path=root / "no" / "f.txt", content="x", create_dirs=False))
    assert r["ok"] is False and r["message"] and not (root / "no").exists()
    assert box("files.write", path=root / "no" / "f.txt", content="x", create_dirs=False)["error"] == "parent_missing"
    assert check(manifest, "files.write", box("files.write", path=root / "no" / "f.txt", content="x"))["ok"] is True
    assert box("files.write", path=root / "f2.txt", content="x", create_dirs=False)["host"]["ok"] is True
    assert box("files.write", path=root / "f3.txt", content="x", create_dirs="no")["error"] == "bad_parameter"


def test_every_parameter_is_described_and_binary_is_declared(manifest) -> None:
    for cap in manifest["capabilities"]:
        assert len(cap["description"]) >= 60, cap["id"]
        for name, spec in cap["parameters"].get("properties", {}).items():
            assert spec.get("description"), (cap["id"], name)
    read = next(c for c in manifest["capabilities"] if c["id"] == "files.read")
    assert read["parameters"]["properties"]["binary"]["type"] == "boolean" and not read.get("unsupported")
