"""Shared fixtures for the plugin registry tests (``plugin_registry/tests``).

Run them from the repo root: ``.venv/bin/python -m pytest plugin_registry/tests -q``. Helpers that parametrize at
collection time live in ``registry_kit.py`` (this folder is on ``sys.path`` through pytest's rootdir handling).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from registry_kit import ENTRIES, REGISTRY, Entry, latest_manifest, load_artifact


@pytest.fixture(scope="session")
def registry_root() -> Path:
    return REGISTRY


@pytest.fixture(scope="session")
def entries() -> list[Entry]:
    return ENTRIES


@pytest.fixture(scope="session")
def load_plugin():
    """``load_plugin("git_server", "git_server_plugin")``: the latest artifact of a registry plugin, as a module."""
    return load_artifact


@pytest.fixture(scope="session")
def manifest_of():
    """``manifest_of("git_server")``: the latest linux manifest of a registry plugin, as a dict."""
    return latest_manifest
