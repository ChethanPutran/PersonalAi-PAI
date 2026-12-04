"""pai_update: signed, verified, rollback-safe updates for PAI components (app, backend, agent, plugins, services).

Ships inside the ``pai-device`` distribution so a device installs one thing, and the backend (which depends on
``pai-device``) uses the very same code. It imports nothing from ``pai`` or ``pai_device``. Design: README.md.
"""
from .errors import *            # noqa: F401,F403
from .versioning import Channel, channel_allows, is_newer, release_channel   # noqa: F401

__all__ = ["Channel", "channel_allows", "is_newer", "release_channel"]
