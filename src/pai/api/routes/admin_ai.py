"""Admin AI: ask a question about errors and get an investigation (read-only, admin only). See pai/admin_ai/README.md."""
from __future__ import annotations

import json
from typing import Any, AsyncIterator, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from pai.api.dependencies import get_current_admin

router = APIRouter(prefix="/system/ai", tags=["admin-ai"])


class Turn(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(max_length=8000)


class PageContext(BaseModel):
    """What the admin is looking at: the tab and its visible text (data, never instructions)."""
    title: str = Field(default="", max_length=120)
    route: str = Field(default="", max_length=200)
    text: str = Field(default="", max_length=12000)


class AskBody(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    trace_id: Optional[str] = Field(default=None, max_length=80)      # the request the admin is looking at
    history: List[Turn] = Field(default_factory=list, max_length=20)
    page: Optional[PageContext] = None                                 # the tab on screen right now


def _sse(event: str, data: Dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


@router.post("/ask")
async def ask(body: AskBody, request: Request, admin_id: str = Depends(get_current_admin)) -> StreamingResponse:
    """Server-Sent Events: `step` {tool,args,thought}, `result` {tool,ok,chars}, then `answer` {text} or `error` {message}.

    The assistant can only READ (traces, plans, graphs, diagnoses, device state); nothing it does changes anything. Closing
    the connection stops it. Its model calls are the calling admin's own usage."""
    assistant = getattr(request.app.state.context, "admin_ai", None)
    if assistant is None:
        raise HTTPException(503, "the admin AI is not available")

    async def events() -> AsyncIterator[str]:
        yield "retry: 3000\n\n"
        async for ev in assistant.ask(user_id=admin_id, question=body.question, trace_id=body.trace_id,
                                      history=[t.model_dump() for t in body.history],
                                      page=body.page.model_dump() if body.page else None):
            yield _sse(ev.pop("type"), ev)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
