"""`notify-send` gets `--` before the title, so a title or body starting with `-` is text, not an option (ISS-0169)."""

from __future__ import annotations

import subprocess
from typing import Any

import pytest

from pai_device.agent import notifications


def test_linux_notification_ends_options_before_the_text(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_run(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(notifications.shutil, "which", lambda _n: "/usr/bin/notify-send")
    monkeypatch.setattr(notifications.subprocess, "run", fake_run)
    assert notifications._notify_linux("--urgency=critical", "-h body") is True
    argv = seen[0]
    assert argv[argv.index("--") + 1 :] == ["--urgency=critical", "-h body"]
