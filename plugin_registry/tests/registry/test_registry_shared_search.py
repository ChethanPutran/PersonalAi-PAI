"""files.grep, files.grep_groups and files.count answer the same on a server (Python) and on a desktop (C++).

The planner writes one plan and reads one result, whichever device runs it. The phone's plugin (Kotlin) holds the same
cases in its own unit tests (``SearchTest.kt``), which run in its build.
"""

from __future__ import annotations

import os
import random
from pathlib import Path
from typing import Any

import pytest
from native_kit import invoke, library
from registry_kit import load_artifact

WHEN = (
    "2027-01-02 11:43:{s:02d},120 ",
    "2027-01-02T11:43:{s:02d}+05:30 ",
    "02/Jan/2027:11:43:{s:02d} +0530 ",
    "Jan  2 11:43:{s:02d} ",
    "11:43:{s:02d}.5 ",
    "",
)
WHAT = (
    "ERROR disk quota exceeded for user {n}",
    "ERROR connection to 10.0.{n}.7:5432 refused",
    "Error: request deadbeef-1234-{n:04d}-cafe failed after 1.5s",
    "WARN retry {n} of 3 at 0x7ffd{n:04x}",
    "INFO served /api/v1/items/{n} in {n}ms",
    "ERROR   trailing spaces   ",
    "error in lower case, ünïcode {n}",
    "abc-def value AbCdEf012345678 done",
    "ERROR " + "x" * 600 + " end {n}",
    "",
)


def write_log(path: Path, lines: int, seed: int, ending: str = "\n") -> None:
    rng = random.Random(seed)
    out = [
        rng.choice(WHEN).format(s=rng.randrange(60)) + rng.choice(WHAT).format(n=rng.randrange(40))
        for _ in range(lines)
    ]
    path.write_bytes((ending.join(out) + ending).encode("utf-8"))


@pytest.fixture(scope="module")
def box(tmp_path_factory):
    so = library("files", "libpai_files.so", "PAI_FILES_SO")
    server = load_artifact("files_server", "files_server_plugin")
    root = tmp_path_factory.mktemp("logs")
    write_log(root / "app.log", 900, 1)
    write_log(root / "web.log", 400, 2, ending="\r\n")
    (root / "nested").mkdir()
    write_log(root / "nested" / "old.log", 150, 3)
    (root / "nested" / "notes.txt").write_text("ERROR no line end")
    (root / "bin.dat").write_bytes(b"\x00ERROR\x00")
    for age, name in enumerate(("app.log", "web.log", "nested/old.log")):
        os.utime(root / name, (1_800_000_000 - age * 100, 1_800_000_000 - age * 100))
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(root), "PAI_FILES_ROOTS": str(root)}

    def both(capability: str, **params: Any) -> tuple[dict, dict]:
        params = {"path": str(root), **params}
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("PAI_FILES_ROOTS", str(root))
            theirs = server._OPS[capability](dict(params))
        return theirs, invoke(so, capability, params, env)["result"]

    both.root = root
    return both


SEARCHES = {
    "plain": {"pattern": "ERROR"},
    "words": {"pattern": "error|warn", "regex": True, "ignore_case": True},
    "regex": {"pattern": r"ERROR (disk|connection) \w+", "regex": True},
    "regex ignore case": {"pattern": r"^.*warn \w+ \d+", "regex": True, "ignore_case": True},
    "context": {"pattern": "ERROR disk", "context": 2, "max_matches": 7},
    "one match": {"pattern": "ERROR", "max_matches": 1},
    "glob": {"pattern": "ERROR", "glob": "*.TXT".lower()},
    "largest": {"pattern": "ERROR", "sort": "size", "max_files": 2},
    "newest": {"pattern": "ERROR", "sort": "modified", "max_files": 1},
    "by name, backwards": {"pattern": "ERROR", "sort": "name", "order": "desc"},
    "nothing": {"pattern": "no such line"},
}


@pytest.mark.parametrize("name", SEARCHES)
@pytest.mark.parametrize("capability", ["files.grep", "files.grep_groups"])
def test_a_search_finds_the_same(box, capability: str, name: str) -> None:
    params = dict(SEARCHES[name])
    if capability == "files.grep_groups":
        params.pop("context", None)
        params.pop("max_matches", None)
    theirs, ours = box(capability, **params)
    assert theirs["ok"] is True
    assert ours == theirs


def test_one_file_is_labelled_by_its_name(box) -> None:
    theirs, ours = box("files.grep_groups", path=str(box.root / "app.log"), pattern="ERROR")
    assert ours == theirs and ours["text"].startswith("app.log: ")


@pytest.mark.parametrize("name", ["app.log", "nested/notes.txt"])
def test_the_lines_are_counted_the_same(box, name: str) -> None:
    theirs, ours = box("files.count", path=str(box.root / name))
    assert ours == theirs and ours["ok"] is True
