"""files_server 1.1.8: every capability that asks first says why (``confirmationReason``), the dialog shows it."""

from __future__ import annotations

import pytest
from registry_kit import latest_manifest, load_artifact

PLUGIN = load_artifact("files_server", "files_server_plugin")
CAPABILITIES = [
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
ASKS_FIRST = {
    "files.archive",
    "files.copy",
    "files.count",
    "files.grep_groups",
    "files.delete",
    "files.diff",
    "files.du",
    "files.extract",
    "files.grep",
    "files.hash",
    "files.list",
    "files.mkdir",
    "files.move",
    "files.read",
    "files.read_many",
    "files.write",
}


def _spec(cap: str) -> dict:
    return next(c for c in latest_manifest("files_server")["capabilities"] if c["id"] == cap)


def test_the_manifest_lists_exactly_the_capabilities_the_code_answers_to() -> None:
    assert sorted(CAPABILITIES) == sorted(c["id"] for c in latest_manifest("files_server")["capabilities"])
    assert sorted(CAPABILITIES) == sorted(PLUGIN.CAPABILITIES)


@pytest.mark.parametrize("cap", CAPABILITIES)
def test_a_capability_asks_first_exactly_when_it_is_meant_to_and_says_why(cap: str) -> None:
    spec = _spec(cap)
    assert bool(spec.get("requireConfirmation")) is (cap in ASKS_FIRST), cap
    reason = str(spec.get("confirmationReason") or "").strip()
    assert bool(reason) is (cap in ASKS_FIRST), f"{cap}: a reason only where it asks"
    if reason:
        assert len(reason) >= 30, f"{cap}: say what PAI wants to do"


def test_files_read_declares_max_bytes_in_snake_case_and_the_code_honours_both_spellings(tmp_path, monkeypatch) -> None:
    import asyncio

    properties = _spec("files.read")["parameters"]["properties"]
    assert "max_bytes" in properties and "maxBytes" not in properties
    root = tmp_path / "data"
    root.mkdir()
    big = root / "big.txt"
    big.write_text("x" * 100)
    monkeypatch.setenv(PLUGIN.ROOTS_ENV, str(root))
    plugin = PLUGIN.create_plugin({})

    def read(**params):
        return asyncio.run(plugin.invoke("files.read", {"path": str(big), **params}))

    assert read(max_bytes=10)["error"] == "file_too_large"
    assert read(maxBytes=10)["error"] == "file_too_large"  # the name older manifests declared
    assert read(max_bytes=1000)["ok"] is True
