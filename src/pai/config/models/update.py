"""``update:`` in config.yaml: the backend's automatic updater (see ``device/src/pai_update/README.md``).

Everything from ``UpdateSettings`` (channel, interval, trusted keys, per-component policy, ...) plus the few things
that only make sense on a server.
"""

from pathlib import Path
from typing import Literal

from pydantic import Field

from pai_update.settings import UpdateSettings


class UpdateConfig(UpdateSettings):
    #: where update state, staged downloads and installed slots live
    state_dir: Path = Path("./data/updates")
    #: ``auto``: install the backend itself only when it runs under ``pai-update-launcher`` (otherwise report it);
    #: Docker deployments are updated by the ``pai-updater`` sidecar, never by the app inside the container.
    backend_mode: Literal["auto", "report"] = "auto"
    #: serve the verified signed manifest to the user's devices at GET /updates/manifest
    relay_manifests: bool = True
    #: install newer plugin versions of plugins already in the registry automatically (a plugin nobody installed is
    #: never added; per-plugin control: ``components: {"plugin:desktop": {auto_install: false}}``)
    auto_update_plugins: bool = True
    relay_cache_seconds: int = Field(default=300, ge=10)
