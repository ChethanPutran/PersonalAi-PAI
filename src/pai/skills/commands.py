"""Chat commands for skills: ``/skills``, ``/skill show|on|off <name>`` and ``/run <name>``."""

from __future__ import annotations

from typing import Any

from pai.common.enums.skills import SkillSource
from pai.orchestration.commands import ChatCommand, CommandRegistry, CommandResult
from pai.skills.models import Skill
from pai.skills.service import RUN_COMMAND, SkillError, SkillService

_SHOW_USAGE = "/skill show|on|off <name>"


def _line(skill: Skill, needs: list[str]) -> str:
    state = "" if skill.enabled else " (off)"
    missing = f" - needs {', '.join(needs)}" if needs else ""
    return (
        f"- **{skill.name}** (`/{RUN_COMMAND} {skill.slug}`){state}: {skill.description or 'no description'}{missing}"
    )


def _details(skill: Skill) -> str:
    lines = [f"**{skill.name}**{'' if skill.enabled else ' (off)'}", skill.description, ""]
    lines += [
        f"{number}. {step.label}" + (f" (`{step.do}`)" if step.do else "")
        for number, step in enumerate(skill.steps, start=1)
    ]
    if skill.parameters:
        lines += ["", "It takes:"]
        for p in skill.parameters:
            hint = "required" if p.required else f"default {p.default}" if p.default is not None else "optional"
            lines.append(f"- `{p.name}` ({hint}): {p.description}")
    return "\n".join(lines)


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

    name = "skill"
    description = "Show a skill, or switch it on or off"
    usage = _SHOW_USAGE

    def __init__(self, service: SkillService) -> None:
        self._service = service

    async def execute(self, args: list[str], *, context: Any, orchestrator: Any) -> CommandResult:
        """Show, switch on or switch off the named skill."""
        if not self._service.config.enabled:
            return CommandResult(message="Skills are switched off on this server.")
        action, name = (args[0].lower() if args else ""), " ".join(args[1:])
        if action not in ("show", "on", "off") or not name:
            return CommandResult(message=f"Usage: {_SHOW_USAGE}")
        try:
            skill = await self._service.find(context.user_id, name)
            if action == "show":
                return CommandResult(message=_details(skill))
            await self._service.set_enabled(context.user_id, skill.id, action == "on")
        except SkillError as exc:
            return CommandResult(message=str(exc))
        return CommandResult(message=f"{skill.name} is {action}.")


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
