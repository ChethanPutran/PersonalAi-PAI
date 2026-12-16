"""Which look (``quiet`` or ``hud``) clients use, read from the RUNNING settings (PAI-FE-011; see README.md).

The value lives in ``PAIAppContext.running_settings`` so a settings reload (``pai.config.reload``, group
``appearance``) changes it without a restart: nothing else holds a copy.
"""

import re
from collections.abc import Mapping
from typing import Any

from loguru import logger
from pydantic import ValidationError

from pai.common.enums.appearance import DEFAULT_LOOK, AppLook
from pai.config.models.appearance import AppearanceConfig

__all__ = ["current_look", "look_of_app", "stamp_look"]

# The first <html ...> tag of a page; the look goes in as a data attribute so CSS can select on it before any script runs.
_HTML_TAG = re.compile(r"<html(?P<attrs>[^>]*)>", re.IGNORECASE)
_LOOK_ATTR = re.compile(r"\sdata-look=\"[^\"]*\"")


def current_look(running_settings: Mapping[str, Any] | None) -> AppLook:
    """The configured look, or the default when the settings are missing or unreadable (never raises)."""
    section = (running_settings or {}).get("appearance") or {}
    try:
        return AppearanceConfig.model_validate(section).look
    except ValidationError as err:
        logger.warning("appearance: unreadable running setting, using {}: {}", DEFAULT_LOOK.value, err.errors()[:1])
        return DEFAULT_LOOK


def stamp_look(html: str, look: AppLook) -> str:
    """Put ``data-look="<look>"`` on the page's ``<html>`` tag (replacing one already there). A page without an
    ``<html>`` tag is returned unchanged."""

    def _replace(match: re.Match[str]) -> str:
        attrs = _LOOK_ATTR.sub("", match.group("attrs"))
        return f'<html{attrs} data-look="{look.value}">'

    return _HTML_TAG.sub(_replace, html, count=1)


def look_of_app(app: Any) -> AppLook:
    """The look for a page served by ``app`` (a FastAPI app). An app without a PAI context (a test, a page served
    before start-up finished) gets the default."""
    context = getattr(getattr(app, "state", None), "context", None)
    return current_look(getattr(context, "running_settings", None))
