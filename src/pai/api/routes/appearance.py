"""``GET /appearance``: which look the app and web pages use (PAI-FE-011). Public: the sign-in screen needs it too."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from pai.app_context import PAIAppContext, get_app_context
from pai.appearance import current_look
from pai.common.enums.appearance import AppLook

router = APIRouter(tags=["appearance"])


class AppearanceOut(BaseModel):
    """The server's visual style for clients. No user data."""

    look: AppLook


@router.get("/appearance", response_model=AppearanceOut)
async def get_appearance(context: PAIAppContext = Depends(get_app_context)) -> AppearanceOut:
    """The configured look (``appearance.look``), as the running server has it after the last settings reload."""
    return AppearanceOut(look=current_look(context.running_settings))
