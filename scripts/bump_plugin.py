#!/usr/bin/env python3
"""Thin wrapper kept for `python scripts/bump_plugin.py ...`; the code is `pai.plugins.bump` (also `bump-plugin`)."""

from __future__ import annotations

import sys
from pathlib import Path


def _run() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
    from pai.plugins.bump import main

    return main()


if __name__ == "__main__":
    raise SystemExit(_run())
