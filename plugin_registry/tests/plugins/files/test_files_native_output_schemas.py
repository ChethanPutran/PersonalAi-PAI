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
from native_kit import coerce_to_schema, conforms, host_view, invoke, library
from registry_kit import latest_manifest

# The four capabilities whose schema was added with 1.2.3 describe the text the library really returns; the older
# ones declare logical types (integer, boolean) for the same text values: see `coerce_to_schema`.
NEW_IN_1_2_3 = {"files.write", "files.delete", "files.copy", "files.move"}
ALL_CAPABILITIES = [
    "files.list",
    "files.read",
    "files.write",
    "files.stat",
    "files.delete",
    "files.copy",
    "files.move",
    "files.grep",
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
        text = {k: (str(v).lower() if isinstance(v, bool) else str(v)) for k, v in params.items()}
        return invoke(so, cap, text, env)

    call.root = root
    return call


def check(manifest: dict, cap: str, out: dict) -> dict:
    """The real result of `cap` must fit its declared schema; returns the result."""
    schema = next(c["outputSchema"] for c in manifest["capabilities"] if c["id"] == cap)
    view = host_view(out["result"])
    if cap not in NEW_IN_1_2_3:
        view = coerce_to_schema(schema, view)
    assert not conforms(schema, view), (cap, view, conforms(schema, view))
    return out["result"]


def test_the_manifest_names_exactly_the_capabilities_tested_here(manifest) -> None:
    assert sorted(c["id"] for c in manifest["capabilities"]) == sorted(ALL_CAPABILITIES)


def test_every_capability_runs_and_its_result_fits_its_output_schema(box, manifest) -> None:
    root = box.root
    a, c, sub = root / "a.txt", root / "c.txt", root / "sub"
    r = check(manifest, "files.write", box("files.write", path=a, content="hello\nworld\n"))
    assert r["ok"] == "true" and r["bytes_written"] == "12" and Path(r["path"]) == a.resolve()
    check(manifest, "files.write", box("files.write", path=a, content="more\n", append=True))
    assert a.read_text() == "hello\nworld\nmore\n"
    assert check(manifest, "files.list", box("files.list", path=root))["entries"].startswith("a.txt")
    assert check(manifest, "files.read", box("files.read", path=a))["content"] == "hello\nworld\nmore\n"
    assert check(manifest, "files.stat", box("files.stat", path=a))["is_file"] == "true"
    r = check(manifest, "files.copy", box("files.copy", source=a, destination=root / "b.txt"))
    assert Path(r["source"]) == a.resolve() and Path(r["destination"]) == (root / "b.txt").resolve()
    r = check(manifest, "files.move", box("files.move", source=root / "b.txt", destination=c))
    assert c.read_text() == a.read_text() and not (root / "b.txt").exists()
    assert check(manifest, "files.grep", box("files.grep", path=a, pattern="world"))["matches"] == "1"
    check(manifest, "files.mkdir", box("files.mkdir", path=sub))
    assert sub.is_dir()
    assert len(check(manifest, "files.hash", box("files.hash", path=a))["hash"]) == 64
    assert check(manifest, "files.diff", box("files.diff", path=a, other=c))["identical"] == "true"
    assert check(manifest, "files.du", box("files.du", path=root))["files"] == "2"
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
        res = host_view(out["result"])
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
