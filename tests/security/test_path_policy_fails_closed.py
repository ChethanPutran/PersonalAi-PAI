"""When the owner's folder settings cannot be read, file access is refused (ISS-0275)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from pai.security.manager import DENY_ALL_PATHS, SecurityManager
from pai.security.scopes.filesystem import FilesystemScope


async def test_a_failing_settings_lookup_denies_instead_of_falling_back_to_the_manifest() -> None:
    mgr = SecurityManager.__new__(SecurityManager)

    async def boom(device_id: str, plugin_id: str) -> dict[str, Any]:
        raise RuntimeError("database unavailable")

    mgr.device_config_lookup = boom
    policy = await mgr._device_path_policy("d1", "files")
    assert policy == DENY_ALL_PATHS and policy["read_only"] is True


async def test_no_lookup_configured_is_still_no_policy() -> None:
    mgr = SecurityManager.__new__(SecurityManager)
    mgr.device_config_lookup = None
    assert await mgr._device_path_policy("d1", "files") is None


def test_the_deny_all_policy_refuses_every_path_even_inside_an_allowed_root() -> None:
    req = SimpleNamespace(
        parameters={"path": "/data/pai/notes.txt"},
        resource=SimpleNamespace(id=None),
        context={"filesystem_roots": ["/data/pai"], "filesystem_denied": DENY_ALL_PATHS["denied"]},
    )
    assert not FilesystemScope.evaluate(req, None).allowed
