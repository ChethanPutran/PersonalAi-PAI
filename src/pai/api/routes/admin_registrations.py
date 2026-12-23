"""Admin Registrations page (PAI-SEC-016): accounts waiting for approval and invite codes. Admin only, every change
audited (never the code itself).

Rejecting a waiting account is deleting it: the panel calls the existing ``DELETE /system/users/{id}``, which also
clears whatever rows the account has.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession

from pai.api.dependencies import get_current_admin, get_db
from pai.app_context import PAIAppContext, get_app_context
from pai.security.registration.models import ApprovedAccount, IssuedInvite, NewInviteRequest, RegistrationsOverview
from pai.security.registration.rules import invite_days_from_settings, mode_from_settings
from pai.security.registration.service import AccountNotPendingError, RegistrationService

router = APIRouter(prefix="/admin/registrations", tags=["admin"])


def _audit(context: PAIAppContext, admin_id: str, action: str, **detail: str | None) -> None:
    if context.admin is not None:
        context.admin.audit(admin_id, action, **detail)


@router.get("", response_model=RegistrationsOverview, dependencies=[Depends(get_current_admin)])
async def registrations_overview(
    session: AsyncSession = Depends(get_db),
    context: PAIAppContext = Depends(get_app_context),
) -> RegistrationsOverview:
    """The registration mode, the accounts waiting for approval and the newest invites."""
    settings = getattr(context, "running_settings", None)
    return await RegistrationService(session).overview(
        mode=mode_from_settings(settings), invite_code_days=invite_days_from_settings(settings)
    )


@router.post("/invites", response_model=IssuedInvite, status_code=201)
async def create_invite(
    payload: NewInviteRequest,
    session: AsyncSession = Depends(get_db),
    context: PAIAppContext = Depends(get_app_context),
    admin_id: str = Depends(get_current_admin),
) -> IssuedInvite:
    """A new one-time invite code. The answer is the only place the code appears: give it to the person yourself."""
    issued = await RegistrationService(session).issue_invite(
        payload,
        created_by=admin_id,
        default_days=invite_days_from_settings(getattr(context, "running_settings", None)),
    )
    await session.commit()
    _audit(
        context,
        admin_id,
        "invite_create",
        invite=issued.invite.id,
        for_email=issued.invite.email,
        expires_at=issued.invite.expires_at.isoformat(),
    )
    return issued


@router.delete("/invites/{invite_id}", status_code=204, response_model=None)
async def revoke_invite(
    invite_id: str,
    session: AsyncSession = Depends(get_db),
    context: PAIAppContext = Depends(get_app_context),
    admin_id: str = Depends(get_current_admin),
) -> Response:
    """Withdraw an unused invite (a used one is kept as the record of who joined with it: 404)."""
    if not await RegistrationService(session).revoke_invite(invite_id):
        raise HTTPException(404, "No unused invite with this id")
    await session.commit()
    _audit(context, admin_id, "invite_revoke", invite=invite_id)
    return Response(status_code=204)


@router.post("/{user_id}/approve", response_model=ApprovedAccount)
async def approve_account(
    user_id: str,
    session: AsyncSession = Depends(get_db),
    context: PAIAppContext = Depends(get_app_context),
    admin_id: str = Depends(get_current_admin),
) -> ApprovedAccount:
    """Let an account that waits for approval sign in."""
    try:
        approved = await RegistrationService(session).approve(user_id)
    except AccountNotPendingError as err:
        raise HTTPException(404, "No account with this id is waiting for approval") from err
    await session.commit()
    _audit(context, admin_id, "user_approve", target_user=user_id)
    return approved
