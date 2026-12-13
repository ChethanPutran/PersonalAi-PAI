"""Where the backend WRITES its settings, decided in one place.

`config/overrides.yaml` (what the admin Settings page saves) used to live in the bind-mounted `./config` folder, which belongs
to the host user, so a backend running as another uid (the image uses uid 1000) could not write it without somebody opening
the folder with chmod. `PAI_OVERRIDES_FILE` moves it to a folder the backend owns (compose sets `/app/data/overrides.yaml`, the
data volume); unset, nothing changes (`config/overrides.yaml`).

If the new file does not exist yet but the old one does, the old one is copied once, so saved settings are not lost.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

BASE_FILE = "config/config.yaml"
LEGACY_OVERRIDES_FILE = "config/overrides.yaml"
OVERRIDES_FILE = (os.environ.get("PAI_OVERRIDES_FILE") or "").strip() or LEGACY_OVERRIDES_FILE

#: Extra config layers between config.yaml and the overrides, from `PAI_CONFIG_EXTRA` (comma separated, later wins per key).
#: compose.dev.yaml sets `config/config-dev.yaml`, the development settings kept in git; production sets nothing.
EXTRA_CONFIG_FILES = tuple(p.strip() for p in (os.environ.get("PAI_CONFIG_EXTRA") or "").split(",") if p.strip())

#: Every file the Config reads, in merge order (a missing file is skipped).
CONFIG_FILES = (BASE_FILE, *EXTRA_CONFIG_FILES, OVERRIDES_FILE)


def migrate_legacy_overrides(target: str = OVERRIDES_FILE, legacy: str = LEGACY_OVERRIDES_FILE) -> bool:
    """Copy the old overrides file to a new location once. Best effort (a failure just means starting without them)."""
    if target == legacy:
        return False
    src, dst = Path(legacy), Path(target)
    try:
        if dst.exists() or not src.is_file():
            return False
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        return True
    except OSError:
        return False


migrate_legacy_overrides()
