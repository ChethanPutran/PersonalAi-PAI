"""API shapes for registration, admin approval and invite codes (PAI-SEC-016)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, EmailStr, Field

from pai.common.enums.account import RegistrationMode
from pai.config.models.security import MAX_INVITE_CODE_DAYS
from pai.security.registration.rules import InviteState

MAX_INVITE_NOTE_CHARS = 80
MAX_INVITE_CODE_INPUT_CHARS = 32


class RegistrationInfo(BaseModel):
    """Public ``GET /auth/registration``: what the sign-up form should offer."""

    mode: RegistrationMode


class RegistrationPending(BaseModel):
    """``POST /auth/register`` answer (HTTP 202) for an account that waits for an admin: no token."""

    pending_approval: Literal[True] = True
    email: str


class PendingAccount(BaseModel):
    """An account waiting for approval, as the admin sees it."""

    id: str
    email: str
    created_at: datetime


class InviteView(BaseModel):
    """An invite in the admin list (never the code: only its hash is stored)."""

    id: str
    email: str | None = None
    note: str | None = None
    created_by: str
    created_at: datetime
    expires_at: datetime
    used_at: datetime | None = None
    used_by: str | None = None
    used_by_email: str | None = None
    state: InviteState


class RegistrationsOverview(BaseModel):
    """``GET /admin/registrations``: the mode, who waits and the invites."""

    mode: RegistrationMode
    invite_code_days: int
    max_pending: int
    pending: list[PendingAccount]
    invites: list[InviteView]


class NewInviteRequest(BaseModel):
    """``POST /admin/registrations/invites``. ``email`` limits the code to that address; ``days`` defaults to
    ``security.authentication.invite_code_days``."""

    email: EmailStr | None = None
    note: str | None = Field(default=None, max_length=MAX_INVITE_NOTE_CHARS)
    days: int | None = Field(default=None, ge=1, le=MAX_INVITE_CODE_DAYS)


class IssuedInvite(BaseModel):
    """The new invite WITH its code: shown to the admin once, never stored or logged in clear."""

    code: str
    invite: InviteView


class ApprovedAccount(BaseModel):
    """``POST /admin/registrations/{user_id}/approve`` answer."""

    id: str
    email: str
    status: Literal["active"] = "active"
