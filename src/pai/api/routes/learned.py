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


def _memory(request: Request) -> Any:  # MemoryManager
    memory = getattr(request.app.state.context.orchestrator, "memory_manager", None)
    if memory is None:
        raise HTTPException(404, "memory is not set up on this server")
    return memory


@router.get("", response_model=LearnedList)
async def list_learned(request: Request, user_id: str = Depends(get_current_user)) -> LearnedList:
    memory = _memory(request)
    return LearnedList(items=await learned_by(user_id, memory.repair_lessons, memory.procedural))


@router.delete("")
async def forget_all(request: Request, user_id: str = Depends(get_current_user)) -> dict[str, int]:
    memory = _memory(request)
    return {"forgotten": await forget_learned(user_id, memory.repair_lessons, memory.procedural)}


@router.delete("/{kind}/{item_id}")
async def forget_one(
    kind: LearnedKind, item_id: str, request: Request, user_id: str = Depends(get_current_user)
) -> dict[str, int]:
    memory = _memory(request)
    gone = await forget_learned(user_id, memory.repair_lessons, memory.procedural, kind, item_id)
    if not gone:
        raise HTTPException(404, "nothing learned with this id")
    return {"forgotten": gone}
