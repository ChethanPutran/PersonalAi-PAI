"""The app looks a client can be told to use (``appearance.look``, PAI-FE-011).

Kept in ``pai.common.enums`` so the configuration models can use it without importing the API layer.
"""

from enum import StrEnum


class AppLook(StrEnum):
    """The visual style of the app and the user web pages. The value is what the setting, the
    ``GET /appearance`` answer and the web pages' ``data-look`` attribute carry."""

    QUIET = "quiet"  # calm layered surfaces, one accent for what matters (the 2026-12 redesign)
    HUD = "hud"  # the original sci-fi heads-up-display look


#: What a client gets when nothing is configured.
DEFAULT_LOOK = AppLook.QUIET
