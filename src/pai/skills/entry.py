"""What a chat message means for skills: the one place the orchestrator asks. Fixed words only, no model."""

from __future__ import annotations

import re
from typing import Any

from pai.skills.commands import RUN_ACTIONS, SKILL_COMMAND, SkillAction, draft_command
from pai.skills.phrases import normalise
from pai.skills.run import SkillStrategy
from pai.skills.service import SkillService, parse_run_command

_CONTINUE = frozenset({"continue", "go on", "continue the skill", "please continue"})
_STOP = frozenset({"stop", "stop the skill", "stop here"})
_REDO = re.compile(r"change(?: it| this| that)?\s?:\s?(?P<note>.+)", re.I | re.S)
_MAX_ANSWER_CHARS = 600


def _answer_command(message: str) -> str | None:
    """The command an answer to a checkpoint stands for ("continue", "stop", "change it: shorter"), else None."""
    if len(message) > _MAX_ANSWER_CHARS:
        return None
    said = normalise(message)
    if said in _CONTINUE:
        return f"/{SKILL_COMMAND} {SkillAction.CONTINUE}"
    if said in _STOP:
        return f"/{SKILL_COMMAND} {SkillAction.STOP}"
    redo = _REDO.fullmatch(message.strip())
    return f"/{SKILL_COMMAND} {SkillAction.REDO} {redo['note'].strip()}" if redo else None


async def as_command(
    service: SkillService, user_id: str, session_id: str | None, message: str, *, answering: bool
) -> str:
    """``message``, or the skill command it stands for. ``answering``: PAI just asked something in this chat, so the
    message is the answer to that."""
    if not service.config.enabled or not message.strip() or message.lstrip().startswith("/"):
        return message
    drafted = draft_command(message)
    if drafted is not None:
        return drafted
    if answering:
        return message
    answer = _answer_command(message)
    if answer is not None and await service.is_waiting(user_id, session_id):
        return answer
    return await service.command_for_phrase(user_id, message) or message


def _run_action(message: str) -> tuple[SkillAction, str] | None:
    """``/skill continue [name]`` and ``/skill redo <what>``: they run steps, so they are requests, not commands."""
    command, _, rest = message.strip().partition(" ")
    word, *what = rest.split(maxsplit=1) or [""]
    if command.lower() != f"/{SKILL_COMMAND}" or word.lower() not in RUN_ACTIONS:
        return None
    return SkillAction(word.lower()), what[0] if what else ""


def starts_run(message: str) -> bool:
    """Whether a message runs the steps of a skill."""
    return parse_run_command(message) is not None or _run_action(message) is not None


async def open_run(
    service: SkillService, user_id: str, message: str, *, request_id: str, session_id: str | None
) -> SkillStrategy:
    """The run a message for which ``starts_run`` is true asks for. ``SkillError`` says why it cannot run."""
    action = _run_action(message)
    if action is None:
        return await service.launch(user_id, message, request_id=request_id, session_id=session_id)
    word, rest = action
    if word is SkillAction.REDO:
        return await service.go_on(user_id, session_id, note=rest)
    return await service.go_on(user_id, session_id, name=rest)


def with_question(result: dict[str, Any], strategy: SkillStrategy) -> dict[str, Any]:
    """The result of a run that stopped at a checkpoint, with the question and how to answer it under its reply."""
    question = strategy.waiting_question
    if question is None:
        return result
    ask = f"**{question}**\nSay `continue`, `change it: ...` or `stop`."
    results = [dict(r) for r in result.get("results") or []]
    for entry in reversed(results):
        if entry.get("reply"):
            entry["reply"] = f"{entry['reply']}\n\n{ask}"
            break
    return {**result, "results": results}
