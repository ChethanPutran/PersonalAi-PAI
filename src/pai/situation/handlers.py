"""``situation.get``: the planner's or an agent's look at what is going on (PAI-MEM-013 5.5).

The result is not on the trusted list for taint: the names in it were written by people, programs and models.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from pai.common.extent import COUNTED, counted
from pai.orchestration.builtin_capabilities import BuiltinCapability
from pai.situation.models import SituationPart

if TYPE_CHECKING:
    from pai.situation.service import SituationService

SITUATION_ID = "situation.get"
_STAGE = re.compile(r":s\d+$")
_TEXT = {"type": "string"}
_PARTS = [p.value for p in SituationPart]
OUTPUT = {
    "type": "object",
    "properties": {
        **COUNTED,
        "taken_at": {"type": "string", "description": "when this was true"},
        "lines": {
            "type": "array",
            "description": "one running, waiting or failed thing each; what needs attention first",
            "items": {
                "type": "object",
                "properties": {
                    "part": _TEXT,
                    "name": _TEXT,
                    "state": _TEXT,
                    "detail": _TEXT,
                    "device": {"type": ["string", "null"]},
                    "ref": {"type": ["string", "null"], "description": "the id the tool of this part takes"},
                    "age_seconds": {"type": ["integer", "null"]},
                    "needs_attention": {"type": "boolean"},
                },
            },
        },
        "missing": {"type": "array", "items": _TEXT, "description": "parts that could not be read"},
        "dropped": {"type": "integer", "description": "lines left out by the limit"},
    },
}


def asking_request(task: Any) -> str | None:
    """The request a task belongs to, from its key ``<request>:[s<stage>:]<step>``."""
    key = str(getattr(task, "idempotency_key", None) or "")
    if ":" not in key:
        return None
    return _STAGE.sub("", key.rsplit(":", 1)[0])


def build_situation_capabilities(service: SituationService) -> list[BuiltinCapability]:
    async def _get(params: dict[str, Any], *, user_id: str, task: Any = None, **_: Any) -> dict[str, Any]:
        if not service.enabled:
            raise ValueError("Looking at what is going on is switched off on this server.")
        wanted = params.get("parts")
        parts = frozenset(SituationPart(p) for p in wanted) if wanted else None
        picture = await service.snapshot(user_id, parts, request_id=asking_request(task))
        shown = len(picture.lines)
        return {**counted(shown, shown + picture.dropped), **picture.model_dump(mode="json")}

    return [
        BuiltinCapability(
            id=SITUATION_ID,
            description=(
                "What is going on for the user right now: which devices are online, what waits for their approval or "
                "answer, running tasks, watches, agents, file transfers, the next schedules, to-dos that are due and "
                "requests that failed lately. Use it for questions like 'is anything wrong?', 'what is going on?' or "
                "'what did I miss?'. For the newest state of one job, use that job's own status tool."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "parts": {
                        "type": "array",
                        "items": {"type": "string", "enum": _PARTS},
                        "description": "Only these kinds of things. Leave out for everything.",
                    }
                },
            },
            output=OUTPUT,
            handler=_get,
            timeout_seconds=15,
        )
    ]
