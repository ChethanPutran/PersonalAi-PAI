"""pai-bus stands alone: it imports nothing from the PAI backend or the device agent."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "pai_bus"
FORBIDDEN = ("pai", "pai_device", "pai_update")


def _imported_roots(path: Path) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            roots.add(node.module.split(".")[0])
    return roots


def test_no_module_imports_pai() -> None:
    offenders = {
        f"{path.name}: {root}" for path in SRC.glob("*.py") for root in _imported_roots(path) if root in FORBIDDEN
    }
    assert not offenders, f"pai-bus must not import the PAI runtime: {sorted(offenders)}"


def test_importing_every_module_loads_no_pai_package() -> None:
    modules = sorted(f"pai_bus.{p.stem}" for p in SRC.glob("*.py") if p.stem != "__init__")
    code = (
        "import importlib, sys\n"
        f"for m in {modules!r}: importlib.import_module(m)\n"
        "bad = sorted(n for n in sys.modules if n.split('.')[0] in ('pai', 'pai_device', 'pai_update'))\n"
        "print(','.join(bad))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ""


def test_the_bus_imports_and_runs_without_nats() -> None:
    """``nats-py`` is an optional extra: hide it and the bus must still import, start and deliver."""
    code = (
        "import asyncio, sys\n"
        "sys.modules['nats'] = None\n"  # makes `import nats` raise ImportError
        "from pai_bus import EventBus, EventBusConfig\n"
        "from pai_bus.config import NATSConfig\n"
        "async def main():\n"
        "    bus = EventBus(EventBusConfig(nats_enabled=True, nats=NATSConfig(url='nats://127.0.0.1:1')))\n"
        "    await bus.start()\n"
        "    got = []\n"
        "    await bus.subscribe('a.b', lambda e: got.append(e.event_type))\n"
        "    await bus.publish('a.b')\n"
        "    await bus._event_queue.join()\n"
        "    print(got, bus.distributed)\n"
        "    await bus.shutdown()\n"
        "asyncio.run(main())\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "['a.b'] False"
