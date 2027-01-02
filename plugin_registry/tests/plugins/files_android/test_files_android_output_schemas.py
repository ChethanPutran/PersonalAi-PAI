"""The Android Files plugin (``files_android``, Kotlin): its capabilities cannot run in CI (they need the Android
runtime and Gradle), so each one is tested through what is checkable everywhere: the manifest entry and the Kotlin
source. The fields of every ``outputSchema`` must be exactly the keys the success result of that function builds, and
every failure goes through ``failure(...)`` (``ok`` false, a snake_case ``error`` code, a ``message``).

The JVM unit tests next to the plugin (``src/test/kotlin``) exercise the behaviour itself.
"""

from __future__ import annotations

import json
import re

import pytest
from jsonschema import Draft202012Validator
from registry_kit import REGISTRY, latest_version, version_key

# The newest version that has an Android build (the folder is shared with the desktop plugin, which has newer ones).
VERSION = max(
    (d.name for d in (REGISTRY / "files").iterdir() if (d / "android" / "manifest.json").is_file()), key=version_key
)
DIR = REGISTRY / "files" / VERSION / "android"
KOTLIN = DIR / "src" / "main" / "kotlin" / "com" / "pai" / "plugins" / "files"

_SEARCH = {"ok", "path", "matches", "total_matches", "complete", "files_with_matches", "files_scanned", "files_skipped",
           "truncated", "searched", "bytes_searched", "note", "text", "hint"}
# capability id -> (Kotlin function in FileOps.kt, the success keys that function builds)
CAPABILITIES = {
    "files.list": ("list", {"ok", "path", "count", "truncated", "entries", "details", "items"}),
    "files.read": ("read", {"ok", "path", "content", "size", "truncated", "encoding", "part", "returned_bytes"}),
    "files.write": ("write", {"ok", "path", "bytes_written", "size"}),
    "files.stat": ("stat", {"ok", "path", "exists", "size", "is_dir", "is_file", "modified", "modified_epoch"}),
    "files.delete": ("delete", {"ok", "path"}),
    "files.copy": ("copy", {"ok", "source", "destination"}),
    "files.move": ("move", {"ok", "source", "destination"}),
    "files.grep": ("grep", _SEARCH),
    "files.grep_groups": ("grep", (_SEARCH - {"total_matches"}) | {"kinds"}),
    "files.count": ("count", {"ok", "path", "lines", "size"}),
}
# Every failure is built by FilesPlugin.failure(...): declared on every result since 1.2.7 (PAI-ORCH-034 phase 5, the
# same fields the desktop and server files plugins declare), so a plan can read /error on any of them.
FAILURE_KEYS = {"error", "message"}


@pytest.fixture(scope="module")
def manifest() -> dict:
    return json.loads((DIR / "manifest.json").read_text())


def _body(function: str) -> str:
    src = (KOTLIN / "FileOps.kt").read_text()
    # class members are indented by 4 spaces; `fun walk` inside `list` is deeper and belongs to it
    start = re.search(rf"^    (?:private )?fun {function}\(", src, re.M)
    assert start, f"FileOps.{function} not found"
    nxt = re.search(r"^    (?:private )?fun \w+\(", src[start.end() :], re.M)
    return src[start.start() : start.end() + nxt.start()] if nxt else src[start.start() :]


def _keys(text: str) -> set[str]:
    return set(re.findall(r'"(\w+)" to ', text))


def test_the_newest_android_version_is_the_one_with_the_schemas(manifest) -> None:
    assert manifest["id"] == "files_android" and manifest["version"] == VERSION
    assert VERSION == latest_version("files", "android")
    assert sorted(c["id"] for c in manifest["capabilities"]) == sorted(CAPABILITIES)
    assert (KOTLIN / "FilesPlugin.kt").is_file() and (DIR / "artifact").is_dir()


@pytest.mark.parametrize("cap", sorted(CAPABILITIES))
def test_the_output_schema_is_valid_and_lists_the_keys_the_kotlin_function_returns(manifest, cap) -> None:
    function, success = CAPABILITIES[cap]
    schema = next(c["outputSchema"] for c in manifest["capabilities"] if c["id"] == cap)
    Draft202012Validator.check_schema(schema)
    assert schema["type"] == "object" and set(schema.get("required", [])) <= set(schema["properties"])
    assert set(schema["properties"]) == success | FAILURE_KEYS, cap
    assert not set(schema.get("required", [])) & FAILURE_KEYS, "failure fields are present only when ok is false"
    # the source builds exactly these keys (list/stat build entries from a helper that adds the rest)
    body = _body(function)
    helpers = {"files.stat": ("entry",), "files.read": ("readPart",)}.get(cap, ())
    built = _keys(body).union(*(_keys(_body(h)) for h in helpers))
    if function in ("grep", "count"):                              # the search and its result are built in FileSearch.kt
        built |= _keys((KOTLIN / "FileSearch.kt").read_text())
    assert success <= built, (cap, success - built)
    assert FilesPluginDispatch.routes(cap) == function


def test_a_sample_success_result_of_each_function_fits_its_schema(manifest) -> None:
    samples = {
        "files.list": {
            "ok": True,
            "path": "/d",
            "truncated": False,
            "count": 1,
            "entries": ["a"],
            "details": "a\tfile\t1\t2026-12-01T10:30:00Z\n",
            "items": [{"name": "a", "kind": "file", "size": 1, "modified": "2026-12-01T10:30:00Z"}],
        },
        "files.read": {
            "ok": True,
            "path": "/d/a",
            "content": "x",
            "size": 9,
            "truncated": False,
            "encoding": "raw",
            "part": True,
            "returned_bytes": 1,
        },
        "files.write": {"ok": True, "path": "/d/a", "bytes_written": 1, "size": 1},
        "files.stat": {
            "ok": True,
            "path": "/d/a",
            "exists": True,
            "size": 1,
            "is_dir": False,
            "is_file": True,
            "modified": "2026-12-01T10:30:00Z",
            "modified_epoch": 1764585000,
        },
        "files.delete": {"ok": True, "path": "/d/a"},
        "files.copy": {"ok": True, "source": "/d/a", "destination": "/d/b"},
        "files.move": {"ok": True, "source": "/d/a", "destination": "/d/b"},
        "files.grep": {"ok": True, "path": "/d", "matches": 1, "total_matches": 1, "complete": True, "truncated": False,
                       "files_with_matches": 1, "files_scanned": 1, "files_skipped": 0, "searched": "/d/a\n",
                       "bytes_searched": 9, "text": "a:1: x\n"},
        "files.grep_groups": {"ok": True, "path": "/d", "matches": 1, "complete": True, "truncated": False, "kinds": 1,
                              "files_with_matches": 1, "files_scanned": 1, "files_skipped": 0, "searched": "/d/a\n",
                              "bytes_searched": 9, "text": "a: 1 matching line, 1 kind\n"},
        "files.count": {"ok": True, "path": "/d/a", "lines": 1, "size": 2},
    }
    assert sorted(samples) == sorted(CAPABILITIES)
    for cap, result in samples.items():
        schema = next(c["outputSchema"] for c in manifest["capabilities"] if c["id"] == cap)
        assert not list(Draft202012Validator(schema).iter_errors(result)), cap


def test_every_failure_is_ok_false_with_a_code_and_a_message_and_nothing_throws_across_the_boundary() -> None:
    plugin = (KOTLIN / "FilesPlugin.kt").read_text()
    assert 'mapOf("ok" to false, "error" to code, "message" to message)' in plugin
    assert FAILURE_KEYS == {"error", "message"}
    for code in ("unknown_capability", "permission_denied", "device_error", "no_context_attached"):
        assert f'failure("{code}"' in plugin, code
    assert "catch (t: Throwable)" in plugin and "catch (e: CancellationException)" in plugin
    ops = (KOTLIN / "FileOps.kt").read_text()
    codes = set(re.findall(r'FilesError\("(\w+)"', ops))
    assert codes and all(c == c.lower() for c in codes)


class FilesPluginDispatch:
    """The ``when (capability)`` of FilesPlugin.invoke: which FileOps function each capability id calls."""

    @staticmethod
    def routes(cap: str) -> str:
        plugin = (KOTLIN / "FilesPlugin.kt").read_text()
        hit = re.search(rf'"{re.escape(cap)}" -> o\.(\w+)\(', plugin)
        assert hit, f"{cap} is not routed in FilesPlugin.invoke"
        return hit.group(1)


def test_parameters_are_snake_case_and_the_old_camel_case_names_stay_accepted_as_aliases(manifest) -> None:
    props = {c["id"]: set(c["parameters"]["properties"]) for c in manifest["capabilities"]}
    assert "max_bytes" in props["files.read"] and "maxBytes" not in props["files.read"]
    assert "create_dirs" in props["files.write"] and "createDirs" not in props["files.write"]
    plugin = (KOTLIN / "FilesPlugin.kt").read_text()
    assert 'p["max_bytes"]' in plugin and 'p["create_dirs"]' in plugin
    assert "LegacyNames.apply(params)" in plugin
    aliases = dict(re.findall(r'"(\w+)" to "(\w+)"', (KOTLIN / "LegacyNames.kt").read_text()))
    assert aliases == {"maxBytes": "max_bytes", "createDirs": "create_dirs"}


def test_list_and_read_take_the_contract_parameters_and_binary_is_declared_unsupported(manifest) -> None:
    """PAI-ORCH-034 4.7 / ISS-0335: the same files.list filters and files.read parts as the desktop and server plugins."""
    caps = {c["id"]: c for c in manifest["capabilities"]}
    assert manifest["schemaVersion"] >= 4
    listing = set(caps["files.list"]["parameters"]["properties"])
    assert {"sort", "order", "pattern", "type", "min_size", "max_size", "modified_after", "modified_before"} <= listing
    assert {"head", "tail", "offset", "length"} <= set(caps["files.read"]["parameters"]["properties"])
    assert caps["files.read"]["unsupported"] == ["binary"]
    plugin = (KOTLIN / "FilesPlugin.kt").read_text()
    assert 'p["binary"]' in plugin and '"unsupported_parameter"' in plugin
    query = (KOTLIN / "ListQuery.kt").read_text()
    for name in ("sort", "order", "pattern", "type"):
        assert f'p["{name}"]' in query, name
    for name in ("min_size", "max_size", "modified_after", "modified_before", "head", "tail", "offset", "length"):
        assert f'("{name}")' in query, name
    entries = caps["files.list"]["outputSchema"]["properties"]["entries"]
    assert entries == {**entries, "type": "array", "items": {"type": "string"}}


def test_every_capability_meets_the_description_floor(manifest) -> None:
    for cap in manifest["capabilities"]:
        assert len(cap["description"]) >= 60, cap["id"]
        assert all(p.get("description") for p in cap["parameters"]["properties"].values()), cap["id"]
