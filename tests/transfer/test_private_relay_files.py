"""Relay copies are created owner-only and written off the event loop (ISS-0118)."""

from __future__ import annotations

import stat
from pathlib import Path

from pai.transfer.service import _append_private, _copy_private


def test_append_private_creates_a_0600_file_and_appends(tmp_path: Path) -> None:
    blob = tmp_path / "relay.blob"
    _append_private(blob, b"abc")
    _append_private(blob, b"def")
    assert blob.read_bytes() == b"abcdef"
    assert stat.S_IMODE(blob.stat().st_mode) == 0o600


def test_copy_private_creates_a_0600_copy(tmp_path: Path) -> None:
    src = tmp_path / "src.bin"
    src.write_bytes(b"payload")
    src.chmod(0o644)
    dst = tmp_path / "dst.blob"
    _copy_private(src, dst)
    assert dst.read_bytes() == b"payload"
    assert stat.S_IMODE(dst.stat().st_mode) == 0o600
