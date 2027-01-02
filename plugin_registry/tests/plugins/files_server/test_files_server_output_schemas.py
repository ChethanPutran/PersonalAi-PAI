"""The Files plugin for server devices (``files_server``): every capability is called through the device agent's own
result contract (``pai_device.plugins.contract_result``), and each REAL result, success and failure, must fit the
capability's declared ``outputSchema``."""

from __future__ import annotations

import asyncio
import tarfile
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from registry_kit import latest_manifest, load_artifact

from pai_device.plugins import contract_result

MOD = load_artifact("files_server", "files_server_plugin")
MANIFEST = latest_manifest("files_server")
SCHEMAS = {c["id"]: c["outputSchema"] for c in MANIFEST["capabilities"]}
ALL_CAPABILITIES = [
    "files.list",
    "files.read",
    "files.write",
    "files.stat",
    "files.delete",
    "files.copy",
    "files.move",
    "files.grep",
    "files.count",
    "files.grep_groups",
    "files.mkdir",
    "files.hash",
    "files.diff",
    "files.du",
    "files.read_many",
    "files.archive",
    "files.extract",
]


@pytest.fixture
def box(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv(MOD.ROOTS_ENV, str(root))
    plugin = MOD.create_plugin({})

    def call(cap: str, **params: object) -> dict:
        """What the host receives: the plugin's result after the adapter made it follow the contract."""
        return contract_result(asyncio.run(plugin.invoke(cap, params)))

    call.root = root
    return call


def fits(cap: str, result: dict) -> dict:
    errors = [e.message for e in Draft202012Validator(SCHEMAS[cap]).iter_errors(result)]
    assert not errors, (cap, result, errors)
    return result


def test_the_manifest_and_the_code_name_the_same_capabilities() -> None:
    assert sorted(SCHEMAS) == sorted(ALL_CAPABILITIES) == sorted(MOD.CAPABILITIES)
    for schema in SCHEMAS.values():
        Draft202012Validator.check_schema(schema)
        assert set(schema.get("required", [])) <= set(schema["properties"])


def test_every_capability_runs_and_its_result_fits_its_output_schema(box) -> None:
    root = box.root
    a, b, c = root / "a.txt", root / "b.txt", root / "c.txt"
    assert fits("files.write", box("files.write", path=str(a), content="alpha\nbeta\n"))["bytes_written"] == 11
    assert fits("files.mkdir", box("files.mkdir", path=str(root / "d")))["ok"]
    assert fits("files.list", box("files.list", path=str(root)))["count"] == 2
    assert fits("files.read", box("files.read", path=str(a)))["content"] == "alpha\nbeta\n"
    assert fits("files.stat", box("files.stat", path=str(a)))["is_file"]
    assert not fits("files.stat", box("files.stat", path=str(root / "none")))["exists"]
    r = fits("files.copy", box("files.copy", source=str(a), destination=str(b)))
    assert (r["source"], r["destination"]) == (str(a), str(b)) and b.read_text() == a.read_text()
    r = fits("files.move", box("files.move", source=str(b), destination=str(c)))
    assert (r["source"], r["destination"]) == (str(b), str(c)) and c.exists() and not b.exists()
    assert fits("files.grep", box("files.grep", path=str(a), pattern="beta"))["matches"] == 1
    assert fits("files.grep_groups", box("files.grep_groups", path=str(a), pattern="beta"))["kinds"] == 1
    assert fits("files.count", box("files.count", path=str(a)))["size"] == a.stat().st_size
    assert len(fits("files.hash", box("files.hash", path=str(a)))["hash"]) == 64
    assert fits("files.diff", box("files.diff", path=str(a), other=str(c)))["identical"]
    assert fits("files.du", box("files.du", path=str(root)))["files"] == 2
    assert fits("files.read_many", box("files.read_many", paths=[str(a), str(c)]))["count"] == 2
    fits("files.archive", box("files.archive", source=str(root / "d"), destination=str(root / "d.tar.gz")))
    assert tarfile.is_tarfile(root / "d.tar.gz")
    fits("files.extract", box("files.extract", source=str(root / "d.tar.gz"), destination=str(root / "out")))
    r = fits("files.delete", box("files.delete", path=str(c)))
    assert r["path"] == str(c) and not c.exists()
    assert fits("files.delete", box("files.delete", path=str(c)))["ok"]  # already gone is fine


def test_a_failure_is_ok_false_with_a_code_and_a_message_for_every_capability(box) -> None:
    root = box.root
    hostile = {
        "files.list": {"path": "/etc"},
        "files.read": {"path": "/etc/passwd"},
        "files.write": {"path": "/etc/pai_must_not_exist", "content": "x"},
        "files.stat": {"path": "/etc/passwd"},
        "files.delete": {"path": "/etc/passwd"},
        "files.copy": {"source": "/etc/passwd", "destination": str(root / "x")},
        "files.move": {"source": str(root / "missing"), "destination": str(root / "y")},
        "files.grep": {"path": "/etc", "pattern": "root"},
        "files.count": {"path": "/etc/passwd"},
        "files.grep_groups": {"path": "/etc", "pattern": "root"},
        "files.mkdir": {"path": "/etc/pai_dir"},
        "files.hash": {"path": "/etc/passwd"},
        "files.diff": {"path": "/etc/passwd", "other": "/etc/passwd"},
        "files.du": {"path": "/etc"},
        "files.read_many": {"paths": ["/etc/passwd"]},
        "files.archive": {"source": "/etc", "destination": str(root / "e.tar.gz")},
        "files.extract": {"source": "/etc/passwd", "destination": str(root / "o")},
    }
    assert sorted(hostile) == sorted(ALL_CAPABILITIES)
    for cap, params in hostile.items():
        out = box(cap, **params)
        assert out["ok"] is False and out["error"] == out["error"].lower() and out["message"], (cap, out)
    assert not Path("/etc/pai_must_not_exist").exists() and not Path("/etc/pai_dir").exists()


# ------------------------------------------------------------------------------------------- files.list items


def _aligned(out: dict) -> list[dict]:
    """``items`` must be ``entries`` (same names, same order) and the ``details`` lines, as typed objects."""
    items = fits("files.list", out)["items"]
    assert [i["name"] for i in items] == out["entries"]
    assert len(items) == out["count"] == len(out["details"].splitlines())
    for item, line in zip(items, out["details"].splitlines(), strict=True):
        assert line.split("\t") == [item["name"], item["kind"], str(item["size"]), item["modified"]]
        assert isinstance(item["size"], int) and not isinstance(item["size"], bool)
        assert item["kind"] in ("file", "dir") and item["modified"].endswith("Z") and "T" in item["modified"]
    return items


def test_list_items_are_declared_as_typed_objects() -> None:
    spec = SCHEMAS["files.list"]["properties"]["items"]
    assert spec["type"] == "array" and spec["items"]["type"] == "object"
    props = spec["items"]["properties"]
    assert {k: v["type"] for k, v in props.items()} == {
        "name": "string",
        "kind": "string",
        "size": "integer",
        "modified": "string",
    }
    assert {"entries", "details"} <= set(SCHEMAS["files.list"]["properties"])  # the old fields stay


def test_list_items_follow_entries_for_sort_limit_recursive_and_pattern(box) -> None:
    import os

    root = box.root
    for name, size, mtime in (("a.log", 10, 300), ("b.log", 300, 100), ("c.txt", 50, 200), ("d.log", 100, 400)):
        f = root / name
        f.write_text("x" * size)
        os.utime(f, (mtime, mtime))
    (root / "sub").mkdir()
    (root / "sub" / "deep.log").write_text("y" * 7)
    p = str(root)
    plain = _aligned(box("files.list", path=p))
    assert [i["name"] for i in plain] == ["a.log", "b.log", "c.txt", "d.log", "sub"]
    assert plain[0] == {"name": "a.log", "kind": "file", "size": 10, "modified": "1970-01-01T00:05:00Z"}
    assert plain[-1]["kind"] == "dir" and plain[-1]["size"] == 0
    biggest = _aligned(box("files.list", path=p, sort="size", limit=2, type="file"))
    assert [(i["name"], i["size"]) for i in biggest] == [("b.log", 300), ("d.log", 100)]
    newest = _aligned(box("files.list", path=p, sort="modified", order="desc", pattern="*.LOG"))
    assert [i["name"] for i in newest] == ["d.log", "a.log", "b.log"]
    deep = _aligned(box("files.list", path=p, recursive=True))
    assert str(root / "sub" / "deep.log") in [i["name"] for i in deep]  # recursive names are paths, as in entries
    assert _aligned(box("files.list", path=p, limit=1))[0]["name"] == "a.log"
    assert _aligned(box("files.list", path=p, pattern="*.none")) == []


def test_list_items_keep_odd_names_exactly_and_the_folder_rules_still_apply(box) -> None:
    odd = "we ird ü [1].log"
    (box.root / odd).write_text("z")
    items = _aligned(box("files.list", path=str(box.root)))
    assert items[0]["name"] == odd
    for bad in ("/etc", str(box.root / ".." / ".."), "/root/.ssh"):
        out = box("files.list", path=bad)
        assert out["ok"] is False and "items" not in out, (bad, out)


# ----------------------------------------------------------- one contract with the desktop plugin (PAI-ORCH-034 phase 5)


@pytest.mark.parametrize("cap", ALL_CAPABILITIES)
def test_every_result_declares_the_failure_fields_and_a_failure_fits_the_schema(box, cap) -> None:
    props = SCHEMAS[cap]["properties"]
    assert {"error", "message", "hint"} <= set(props), cap
    assert not {"error", "message", "hint"} & set(SCHEMAS[cap].get("required", [])), cap
    fits(cap, box(cap, path="/etc/passwd", paths=["/etc/passwd"], source="/etc", destination="/etc/x", other="/etc/a"))


def test_files_mkdir_says_whether_it_created_the_folder(box) -> None:
    target = box.root / "new" / "sub"
    first = fits("files.mkdir", box("files.mkdir", path=str(target)))
    again = fits("files.mkdir", box("files.mkdir", path=str(target)))
    assert first["created"] is True and again["created"] is False and target.is_dir()


def test_files_read_reports_a_partial_read_and_whether_it_was_cut(box) -> None:
    f = box.root / "big.log"
    f.write_text("".join(f"line {i}\n" for i in range(200)))
    whole = fits("files.read", box("files.read", path=str(f), head=2))
    assert whole["part"] is True and whole["truncated"] is False and whole["returned_bytes"] == len("line 0\nline 1\n")
    cut = fits("files.read", box("files.read", path=str(f), tail=150, max_bytes=20))
    assert cut["truncated"] is True and cut["returned_bytes"] == 20 and len(cut["content"]) == 20
