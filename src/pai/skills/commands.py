"""Chat commands for skills: ``/skills``, ``/skill show|on|off <name>``, ``/skill new|from-last|change|save|discard`` and
``/run <name>``."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any

from pai.common.enums.skills import SkillKind, SkillSource
from pai.orchestration.commands import ChatCommand, CommandRegistry, CommandResult
from pai.skills.draft import asked_skill
from pai.skills.lint import errors
from pai.skills.models import Skill, SkillDraft
from pai.skills.service import RUN_COMMAND, PendingDraft, SkillError, SkillService

SKILL_COMMAND = "skill"
_SHOW_USAGE = "/skill show|on|off <name>, /skill new <what it should do>, or /skill from-last"


#: "save this as a skill", "turn that into a skill called Disk check" (matched on a message with single spaces)
_KEEPS_LAST = re.compile(
    r"(?:please |can you |could you )?(?:save|keep|turn|make) (?:this|that|it|the last request) "
    r"(?:as|into) a (?:new )?skill(?: (?:called|named) (?P<name>.+))?",
    re.I,
)
_MAX_KEEP_CHARS = 160


class SkillAction(StrEnum):
    """The word after ``/skill``."""

    SHOW = "show"
    ON = "on"
    OFF = "off"
    NEW = "new"
    FROM_LAST = "from-last"
    CHANGE = "change"
    SAVE = "save"
    DISCARD = "discard"
    CONTINUE = "continue"
    REDO = "redo"
    STOP = "stop"


#: these run steps, so the orchestrator turns them into requests before commands are handled (``pai.skills.entry``)
RUN_ACTIONS = frozenset({SkillAction.CONTINUE, SkillAction.REDO})
_ON_A_SKILL = frozenset({SkillAction.SHOW, SkillAction.ON, SkillAction.OFF})


def _line(skill: Skill, needs: list[str]) -> str:
    state = "" if skill.enabled else " (off)"
    missing = f" - needs {', '.join(needs)}" if needs else ""
    how = "guide" if skill.kind is SkillKind.GUIDE else f"`/{RUN_COMMAND} {skill.slug}`"
    return (
        f"- **{skill.name}** ({how}){state}: {skill.description or 'no description'}{missing}"
    )


def _details(skill: SkillDraft, *, off: bool = False) -> str:
    lines = [f"**{skill.name}**{' (off)' if off else ''}", skill.description, ""]
    lines += [
        f"{number}. {step.label}"
        + (f" (`{step.do}`)" if step.do else "")
        + (f" - then waits: {step.checkpoint}" if step.checkpoint else "")
        for number, step in enumerate(skill.steps, start=1)
    ]
    if skill.parameters:
        lines += ["", "It takes:"]
        for p in skill.parameters:
            hint = "required" if p.required else f"default {p.default}" if p.default is not None else "optional"
            lines.append(f"- `{p.name}` ({hint}): {p.description}")
    if skill.triggers:
        used = "Used" if skill.kind is SkillKind.GUIDE else "Starts"
        lines += ["", f"{used} when you say: {', '.join(skill.triggers)}"]
    if skill.body:
        lines += ["", f"Guidance: {skill.body}"]
    return "\n".join(lines)


def draft_command(message: str) -> str | None:
    """The command a chat message that asks for a skill ("make me a skill that ...") stands for, else None."""
    # Spaces are collapsed and the length is capped first: this reads every chat message, so it must stay fast.
    words = " ".join(message[: _MAX_KEEP_CHARS + 1].split()).rstrip(" .!?")
    keep = _KEEPS_LAST.fullmatch(words) if len(message) <= _MAX_KEEP_CHARS else None
    if keep is not None:
        return " ".join([f"/{SKILL_COMMAND} {SkillAction.FROM_LAST}", *([keep["name"]] if keep["name"] else [])])
    wanted = asked_skill(message)
    return f"/{SKILL_COMMAND} {SkillAction.NEW} {wanted}" if wanted is not None else None


def draft_message(pending: PendingDraft) -> str:
    """A draft PAI wrote, as the chat shows it, with what to do next."""
    lines = ["Here is a draft. It is not saved yet.", "", _details(pending.draft)]
    if pending.issues:
        lines += ["", "To check:", *(f"- {f'{i.step}: ' if i.step else ''}{i.message}" for i in pending.issues)]
    keep = (
        "Fix it in the Skills tab or with `/skill change <what>` before saving"
        if errors(pending.issues)
        else "Send `/skill save` to keep it, `/skill change <what>` to change it"
    )
    return "\n".join([*lines, "", f"{keep}, or `/skill discard` to drop it. You can also edit it in the Skills tab."])


class SkillsCommand(ChatCommand):
    """``/skills``: what can be run."""

    name = "skills"
    description = "List your skills"
    usage = "/skills"

    def __init__(self, service: SkillService) -> None:
        self._service = service

    async def execute(self, args: list[str], *, context: Any, orchestrator: Any) -> CommandResult:
        """The user's skills and the built-in ones."""
        if not self._service.config.enabled:
            return CommandResult(message="Skills are switched off on this server.")
        skills = await self._service.list_all(context.user_id)
        needs = await self._service.needs(context.user_id, skills)
        mine = [_line(s, needs[s.id]) for s in skills if s.source is SkillSource.USER]
        builtin = [_line(s, needs[s.id]) for s in skills if s.source is SkillSource.BUILTIN]
        parts = [*(["**Mine**", *mine, ""] if mine else []), *(["**From PAI**", *builtin] if builtin else [])]
        return CommandResult(message="\n".join(parts) or "You have no skills yet.")


class SkillCommand(ChatCommand):
    """``/skill``: look at one skill, or switch it on or off."""

    name = SKILL_COMMAND
    description = "Show a skill, switch it on or off, or let PAI write a new one"
    usage = _SHOW_USAGE

    def __init__(self, service: SkillService) -> None:
        self._service = service

    async def execute(self, args: list[str], *, context: Any, orchestrator: Any) -> CommandResult:
        """Show or switch the named skill, or write, change, save or drop a draft."""
        if not self._service.config.enabled:
            return CommandResult(message="Skills are switched off on this server.")
        word, rest = (args[0].lower() if args else ""), " ".join(args[1:])
        if word not in SkillAction or (SkillAction(word) in _ON_A_SKILL and not rest):
            return CommandResult(message=f"Usage: {_SHOW_USAGE}")
        action, user_id = SkillAction(word), context.user_id
        try:
            if action in _ON_A_SKILL:
                return CommandResult(message=await self._on_a_skill(user_id, action, rest))
            if action in RUN_ACTIONS:
                return CommandResult(status="failed", message="A skill can only go on from your own chat.")
            if action is SkillAction.STOP:
                await self._service.stop_waiting(user_id, context.session_id, name=rest)
                return CommandResult(message="Stopped. The remaining steps were not run.")
            if action is SkillAction.FROM_LAST:
                pending = await self._service.draft_from_last(user_id, context.session_id, name=rest)
                return CommandResult(message=draft_message(pending))
            return CommandResult(message=await self._on_the_draft(user_id, action, rest))
        except SkillError as exc:
            return CommandResult(message=str(exc))

    async def _on_a_skill(self, user_id: str, action: SkillAction, name: str) -> str:
        skill = await self._service.find(user_id, name)
        if action is SkillAction.SHOW:
            return _details(skill, off=not skill.enabled)
        await self._service.set_enabled(user_id, skill.id, action is SkillAction.ON)
        return f"{skill.name} is {action}."

    async def _on_the_draft(self, user_id: str, action: SkillAction, words: str) -> str:
        if action is SkillAction.NEW:
            return draft_message(await self._service.draft(user_id, words))
        pending = self._service.pending_draft(user_id)
        if pending is None:
            return "There is no draft. Say what you want: `/skill new <what it should do>`."
        if action is SkillAction.CHANGE:
            return draft_message(await self._service.draft(user_id, words, current=pending.draft))
        if action is SkillAction.DISCARD:
            self._service.discard_draft(user_id)
            return "The draft is gone."
        skill = await self._service.save_draft(user_id)
        if skill.kind is SkillKind.GUIDE:
            return "Saved. PAI reads it when it fits a request."
        return f"Saved. Run it with `/{RUN_COMMAND} {skill.slug}`."


class RunCommand(ChatCommand):
    """``/run``: listed here for the command menu; the orchestrator turns it into a full request before commands are
    handled, because a run plans, asks and acts like any other request."""

    name = RUN_COMMAND
    description = "Run a skill"
    usage = "/run <name> [parameter=value ...]"
    acts = True

    async def execute(self, args: list[str], *, context: Any, orchestrator: Any) -> CommandResult:
        """Only reached where a skill cannot be started."""
        return CommandResult(status="failed", message="A skill can only be started from your own chat.")


def register_skill_commands(registry: CommandRegistry, service: SkillService) -> None:
    """Add the skill commands to the chat's command registry."""
    registry.register(SkillsCommand(service))
    registry.register(SkillCommand(service))
    registry.register(RunCommand())
