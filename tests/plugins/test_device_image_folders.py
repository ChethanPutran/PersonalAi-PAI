"""The server device image has the folders its Files plugin may use by default (ISS-0478)."""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = ROOT / "docker" / "Dockerfile.device"
PLUGIN = ROOT / "plugin_registry" / "plugins" / "files_server"


def _default_folders() -> list[str]:
    newest = max(PLUGIN.iterdir(), key=lambda p: tuple(int(n) for n in p.name.split(".")))
    manifest = json.loads((newest / "linux" / "manifest.json").read_text())
    folders: list[str] = manifest["configSchema"]["properties"]["allowedPaths"]["default"]
    return folders


@pytest.mark.parametrize("command", ["mkdir -p", "chown pai:pai"])
def test_the_image_creates_the_default_folders_for_the_agent_user(command: str) -> None:
    runtime = DOCKERFILE.read_text().split(" AS runtime", 1)[1].split("USER pai", 1)[0]
    made = {folder for args in re.findall(rf"{command} ([^&\n\\]+)", runtime) for folder in args.split()}
    assert set(_default_folders()) <= made
