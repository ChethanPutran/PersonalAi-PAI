"""The container health check (compose.yaml) has no token: its endpoint must be public, and only it."""

from pai.api.middleware.auth import _PUBLIC_PATHS
from pai.common.constants import API_PREFIX


def test_system_health_is_public_but_other_system_routes_are_not():
    assert f"{API_PREFIX}/system/health" in _PUBLIC_PATHS
    for private in (f"{API_PREFIX}/system/info", f"{API_PREFIX}/system/settings", f"{API_PREFIX}/system/reload"):
        assert private not in _PUBLIC_PATHS


def test_compose_health_check_targets_a_public_path():
    import pathlib
    import re

    compose = (pathlib.Path(__file__).resolve().parents[2] / "compose.yaml").read_text()
    path = re.search(r"localhost:\$\{PAI_PORT:-8000\}(/[^'\"]+)", compose).group(1)
    assert path in _PUBLIC_PATHS
