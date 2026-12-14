"""The plugin C ABI header has ONE definition: plugin_registry/interface/c/pai_plugin_abi.h.

Nothing else may carry its own copy (that is how the hosts drifted before): the app builds (Linux runner, Android
JNI loader) add plugin_registry/interface/c to their include path, and plugin_registry/shared keeps a forwarder so
plugins that build with `-I shared` still compile.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CANONICAL = ROOT / "plugin_registry/interface/c/pai_plugin_abi.h"
FORWARDER = ROOT / "plugin_registry/shared/pai_plugin_abi.h"
SKIP_DIRS = {".git", ".venv", "node_modules", "build", ".gradle", ".dart_tool"}
HOST_CMAKE = [
    ROOT / "frontend/linux/runner/CMakeLists.txt",
    ROOT / "frontend/android/app/src/main/cpp/CMakeLists.txt",
]


def _superseded_release(p: Path) -> bool:
    """A header inside an older, released plugin version (or an archived, pruned one): those folders never change (immutable), so they
    keep the copy they shipped with. Only the newest version of each plugin has to use the shared header."""
    parts = p.relative_to(ROOT).parts
    if parts[:2] == ("plugin_registry", "archive"):
        return True  # pruned versions (plugin_registry/prune.json) keep the copy they shipped with
    if parts[:2] != ("plugin_registry", "plugins"):
        return False
    versions = [d.name for d in (ROOT / "plugin_registry/plugins" / parts[2]).iterdir() if d.is_dir()]
    newest = max(versions, key=lambda v: tuple(int(x) for x in v.split(".")))
    return parts[3] != newest


def _all_headers():
    for p in ROOT.rglob("pai_plugin_abi.h"):
        if not SKIP_DIRS.intersection(p.relative_to(ROOT).parts) and not _superseded_release(p):
            yield p


def test_exactly_one_definition_plus_forwarder():
    found = {p.relative_to(ROOT).as_posix() for p in _all_headers()}
    assert found == {"plugin_registry/interface/c/pai_plugin_abi.h", "plugin_registry/shared/pai_plugin_abi.h"}, found
    assert "#define PAI_PLUGIN_ABI_VERSION" in CANONICAL.read_text()
    assert "PAI_PLUGIN_ABI_VERSION" not in FORWARDER.read_text()      # the forwarder defines nothing
    assert '#include "../interface/c/pai_plugin_abi.h"' in FORWARDER.read_text()


def test_app_builds_use_the_canonical_header():
    for cm in HOST_CMAKE:
        assert "plugin_registry/interface/c" in cm.read_text(), f"{cm.relative_to(ROOT)} must add it to the include path"
