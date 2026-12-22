"""Every router module imports and every package's ``__all__`` names something real (ISS-0276, ISS-0277)."""

from __future__ import annotations

import importlib
import pkgutil

import pytest

import pai
import pai.api.routes as routes_pkg

ROUTER_MODULES = sorted(m.name for m in pkgutil.iter_modules(routes_pkg.__path__))
PACKAGES = sorted(
    m.name for m in pkgutil.walk_packages(pai.__path__, prefix="pai.", onerror=lambda _n: None) if m.ispkg
)


@pytest.mark.parametrize("name", ROUTER_MODULES)
def test_router_module_imports(name: str) -> None:
    try:
        importlib.import_module(f"pai.api.routes.{name}")
    except ModuleNotFoundError as err:
        # A missing THIRD-PARTY package is an environment matter; a missing pai module is a broken import.
        if (err.name or "").split(".")[0] == "pai":
            raise
        pytest.skip(f"optional dependency missing: {err.name}")


@pytest.mark.parametrize("name", PACKAGES)
def test_dunder_all_names_exist(name: str) -> None:
    module = importlib.import_module(name)
    missing = [n for n in getattr(module, "__all__", []) if not hasattr(module, n)]
    assert not missing, f"{name}.__all__ lists names it does not define: {missing}"
