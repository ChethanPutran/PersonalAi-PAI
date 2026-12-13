"""``pai-updater``: the Docker sidecar that updates the backend container.

The backend inside a container must not replace itself, so a separate small container does it:

    pai-updater run                 poll the signed manifests; pull the new image BY DIGEST; recreate the service
                                    (``docker compose up -d --no-deps pai``); roll back if it is not healthy
    pai-updater adopt VERSION DIGEST   tell it which version/digest is running now (first install only)
    pai-updater status | check | rollback

It needs the Docker socket, which is root-equivalent on the host: it is an opt-in compose profile and it only ever
pulls digests that a trusted key signed. Configuration is by environment (see deploy/gcp/docker-compose.yml).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
from collections.abc import Sequence
from pathlib import Path

from .installers.docker import DockerInstaller
from .manager import UpdateManager
from .settings import ComponentPolicy, UpdateSettings
from .source import HttpSource
from .state import StateStore
from .versioning import Channel

_ADOPT_ARGS = 2  # `adopt` takes two extra arguments

logger = logging.getLogger("pai_updater")


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None or value == "":
        raise SystemExit(f"{name} is required")
    return value


def build_manager() -> tuple[UpdateManager, DockerInstaller]:
    state_dir = Path(os.environ.get("PAI_UPDATE_STATE_DIR", "/state"))
    deploy = Path(_env("PAI_UPDATE_DEPLOY_DIR"))
    settings = UpdateSettings(
        channel=Channel(os.environ.get("PAI_UPDATE_CHANNEL", "stable")),
        repository=os.environ.get("PAI_UPDATE_REPOSITORY", "ChethanPutran/PersonalAi-PAI"),
        check_interval_hours=float(os.environ.get("PAI_UPDATE_INTERVAL_HOURS", "6")),
        components={
            "backend": ComponentPolicy(auto_install=os.environ.get("PAI_UPDATE_AUTO_INSTALL", "true") == "true")
        },
    )
    installer = DockerInstaller(
        service=os.environ.get("PAI_UPDATE_SERVICE", "pai"),
        image=_env("PAI_UPDATE_IMAGE"),
        compose_file=deploy / os.environ.get("PAI_UPDATE_COMPOSE_FILE", "docker-compose.yml"),
        base_env_files=[deploy / ".env"] if (deploy / ".env").exists() else [],
        env_file=deploy / ".env.update",
        project_name=os.environ.get("COMPOSE_PROJECT_NAME") or None,
        health_url=os.environ.get("PAI_UPDATE_HEALTH_URL") or None,
    )
    manager = UpdateManager(
        settings=settings,
        state=StateStore(state_dir / "state.json"),
        source=HttpSource(settings.base_url, allowed_hosts=settings.allowed_hosts),
        installers={"backend": installer},
        platform="docker",
        arch="any",
        staging_dir=state_dir / "staging",
        emit=lambda event, payload: logger.info("%s %s", event, json.dumps(payload, default=str)),
    )
    return manager, installer


async def _run() -> int:
    manager, _ = build_manager()
    if manager.trust.is_empty():
        logger.warning("no trusted signing key is configured; the updater will not install anything")
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await manager.startup()
    await asyncio.gather(manager.run_forever(stop, initial_delay=15.0), manager.watch_pending(stop))
    return 0


async def _once(cmd: str, extra: list[str]) -> int:
    manager, installer = build_manager()
    if cmd == "adopt":
        version, digest = extra
        meta = installer._meta()
        meta["current"] = {"version": version, "digest": digest}
        installer._write(installer.meta_file, json.dumps(meta))
        installer._write(installer.env_file, f"{installer.env_var}={installer._ref(digest)}\n")
        print(f"recorded backend {version} ({digest})")
    elif cmd == "check":
        await manager.check()
        print(json.dumps(await manager.status(), indent=2, default=str))
    elif cmd == "status":
        print(json.dumps(await manager.status(), indent=2, default=str))
    elif cmd == "rollback":
        print(
            "rolled back"
            if await manager.rollback("backend", "requested on the command line")
            else "nothing to roll back to"
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
    p = argparse.ArgumentParser(prog="pai-updater")
    p.add_argument("command", choices=["run", "adopt", "status", "check", "rollback"])
    p.add_argument("extra", nargs="*")
    args = p.parse_args(argv)
    if args.command == "adopt" and len(args.extra) != _ADOPT_ARGS:
        p.error("adopt needs VERSION and DIGEST (sha256:...)")
    try:
        return asyncio.run(_run() if args.command == "run" else _once(args.command, args.extra))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
