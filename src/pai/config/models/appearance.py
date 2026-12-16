"""The ``appearance:`` section: which look the Flutter app and the user web pages use (PAI-FE-011)."""

from pydantic import BaseModel, Field

from pai.common.enums.appearance import DEFAULT_LOOK, AppLook


class AppearanceConfig(BaseModel):
    """Server-wide visual style. Reloadable: clients read it at ``GET /appearance`` and web pages get it stamped in."""

    look: AppLook = Field(
        default=DEFAULT_LOOK,
        description="quiet = the calm modern look; hud = the original sci-fi heads-up-display look",
    )
