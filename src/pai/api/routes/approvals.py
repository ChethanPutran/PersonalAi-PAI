"""One question for several steps that wait for the user (PAI-ORCH-045, section 4.2).

``GET /approvals`` lists the open ones (after a reconnect; new ones arrive as ``approval.group`` events) and
``POST /approvals/{group_id}`` answers one. Each step can still be answered by itself with ``/tasks/{id}/confirm``.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from pai.api.dependencies import get_current_user
from pai.api.routes.tasks import ControlErrorBody
from pai.app_context import PAIAppContext, get_app_context
from pai.security.consent.models import ConsentError
from pai.tasks.answers import Answers, GroupAnswer, GroupAnswered
from pai.tasks.approval_groups import ApprovalGroup, GroupNotOpenError

router = APIRouter(prefix="/approvals", tags=["tasks"])


class ApprovalGroupList(BaseModel):
    """The open questions of the caller."""

    groups: list[ApprovalGroup]


@router.get("")
async def open_groups(
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
) -> ApprovalGroupList:
    """The caller's questions about several steps that are still open."""
    return ApprovalGroupList(groups=context.orchestrator.task_manager.groups.open_for(user_id))


@router.post("/{group_id}")
async def answer_group(
    group_id: str,
    body: GroupAnswer,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
) -> GroupAnswered:
    """Approve some steps for this run and decline others. A step that is not named stays waiting.

    404: no open question of the caller has this id (answered, over, or somebody else's). 409: it is being answered
    right now. 422: a step that is not in the question is named; nothing was answered then.
    """
    try:
        return await Answers(context.orchestrator).answer_group(group_id, user_id, body)
    except KeyError as exc:
        raise HTTPException(404, "This question is not open any more") from exc
    except GroupNotOpenError as exc:
        conflict = ControlErrorBody(code="invalid_state", message="This question is being answered already.")
        raise HTTPException(409, detail=conflict.model_dump()) from exc
    except ConsentError as exc:
        refused = ControlErrorBody(code=exc.code, message=exc.message)
        raise HTTPException(exc.status, detail=refused.model_dump()) from exc
