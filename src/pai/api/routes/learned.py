"""What PAI has learned from the caller's requests (PAI-MEM-014 5.3). Owner only; forgetting is for good."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from pai.api.dependencies import get_current_user
from pai.memory.learned import Learned, LearnedKind, forget_learned, learned_by

router = APIRouter(prefix="/account/learned", tags=["account"])


class LearnedList(BaseModel):
    items: list[Learned]


class Proposal(BaseModel):
    id: str
    text: str


class ProposalList(BaseModel):
    proposals: list[Proposal]


def _names(memory: Any) -> Any:  # KnownNames | None
    return getattr(memory, "known_names", None)


def _memory(request: Request) -> Any:  # MemoryManager
    memory = getattr(request.app.state.context.orchestrator, "memory_manager", None)
    if memory is None:
        raise HTTPException(404, "memory is not set up on this server")
    return memory


@router.get("", response_model=LearnedList)
async def list_learned(request: Request, user_id: str = Depends(get_current_user)) -> LearnedList:
    memory = _memory(request)
    items = await learned_by(user_id, memory.repair_lessons, memory.procedural, _names(memory))
    return LearnedList(items=items)


@router.get("/proposals", response_model=ProposalList)
async def list_proposals(request: Request, user_id: str = Depends(get_current_user)) -> ProposalList:
    """Names PAI asks about: nothing is used until the owner says yes here."""
    names = _names(_memory(request))
    found = await names.proposals(user_id) if names is not None else []
    return ProposalList(proposals=[Proposal(id=n.id, text=f"Remember that “{n.phrase}” is {n.value}?") for n in found])


@router.post("/names/{proposal_id}")
async def confirm_name(proposal_id: str, request: Request, user_id: str = Depends(get_current_user)) -> dict[str, bool]:
    names = _names(_memory(request))
    if names is None or not await names.confirm(user_id, proposal_id):
        raise HTTPException(404, "no open question with this id")
    return {"remembered": True}


@router.delete("/proposals/{proposal_id}")
async def decline_name(proposal_id: str, request: Request, user_id: str = Depends(get_current_user)) -> dict[str, bool]:
    names = _names(_memory(request))
    if names is None or not await names.decline(user_id, proposal_id):
        raise HTTPException(404, "no open question with this id")
    return {"declined": True}


@router.delete("")
async def forget_all(request: Request, user_id: str = Depends(get_current_user)) -> dict[str, int]:
    memory = _memory(request)
    gone = await forget_learned(user_id, memory.repair_lessons, memory.procedural, names=_names(memory))
    return {"forgotten": gone}


@router.delete("/{kind}/{item_id}")
async def forget_one(
    kind: LearnedKind, item_id: str, request: Request, user_id: str = Depends(get_current_user)
) -> dict[str, int]:
    memory = _memory(request)
    gone = await forget_learned(user_id, memory.repair_lessons, memory.procedural, kind, item_id, _names(memory))
    if not gone:
        raise HTTPException(404, "nothing learned with this id")
    return {"forgotten": gone}
