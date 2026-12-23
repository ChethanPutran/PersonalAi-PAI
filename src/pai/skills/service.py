"""The skills of a user: storing them, starting a run and following it (PAI-ORCH-023).

It decides nothing about permissions and executes nothing: ``launch`` returns a planning strategy that the orchestrator
runs like any other request, with every gate.
"""

from __future__ import annotations

import difflib
import itertools
import shlex
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pai.common.enums.skills import LintLevel, OnFailure, SkillKind, SkillRunStatus, SkillSource
from pai.config.models.skills import SkillsConfig
from pai.config.settings_admin import dump_yaml
from pai.core.lifecycle import Lifecycle
from pai.event_bus.events import EventType
from pai.llm.cost import current_user
from pai.planning.references import find_refs
from pai.planning.strategies.hierarchical import HierarchicalLimits, HierarchicalRun
from pai.planning.strategies.outline import OutlineStepStatus, clip
from pai.security.audit.logger import AuditLogger
from pai.security.audit.models import AuditEventType
from pai.skills.draft import MAX_DESCRIPTION_CHARS, MIN_DESCRIPTION_CHARS, DraftError, SkillDrafter
from pai.skills.files import BUILTIN_ID_PREFIX, load_builtin_skills
from pai.skills.from_plan import NotASkillError, acts, draft_from_plans
from pai.skills.guides import GuideChoice, GuideSelector
from pai.skills.lint import LintContext, errors, lint
from pai.skills.models import (
    MAX_PARAMETER_VALUE_CHARS,
    BuiltinUse,
    LintIssue,
    ParameterValue,
    Skill,
    SkillDraft,
    SkillRunInfo,
    SkillsOverview,
    SkillUse,
    slugify,
)
from pai.skills.pause import PauseError, SkillPauses, StepOutputs
from pai.skills.phrases import normalise, skill_for
from pai.skills.placeholders import PlaceholderError
from pai.skills.run import (
    LAUNCH_RECORD_KEY,
    PausedRun,
    SkillLaunch,
    SkillRun,
    SkillStrategy,
    build_launch,
    skill_limits,
)
from pai.storage.models import SkillModel, SkillRunModel
from pai.storage.repositories.skill import SkillLimitError, SkillNameTakenError, SkillRepository
from pai.utils.timezone import get_tz, validate_timezone
from pai_bus import EventBus

RUN_COMMAND = "run"
MAX_RUNS_LISTED = 100
MAX_PENDING_DRAFTS = 500  # users with an unsaved draft; the oldest is dropped
MAX_NOTE_CHARS = 500  # what the user wants changed at a checkpoint
MAX_NAME_WORDS = 8  # how much of a /run message may be the skill's name


class SkillError(Exception):
    """Something the user can act on. ``code`` is stable, the message is shown as it is."""

    def __init__(self, code: str, message: str, *, status: int = 409, issues: Iterable[LintIssue] = ()) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.issues = list(issues)


@dataclass(frozen=True)
class PendingDraft:
    """A draft PAI wrote that its user has not saved yet, and what the check says about it."""

    draft: SkillDraft
    issues: list[LintIssue]


class CapabilitySource(Protocol):
    """What the service asks about capabilities (``CapabilityRouter`` implements it)."""

    async def describe_capabilities_with_schema(self, user_id: str) -> dict[str, dict[str, Any]]: ...


class PlanSource(Protocol):
    """Where finished requests are kept (``PlanRepository`` implements it)."""

    async def list_recent(self, user_id: str, *, limit: int = 50) -> list[dict[str, Any]]: ...

    async def list_for_goal(self, goal_id: str, *, user_id: str | None = None) -> list[dict[str, Any]]: ...


def skill_from_row(row: SkillModel) -> Skill:
    """A stored skill as the model everything else uses."""
    fields = {name: getattr(row, name) for name in Skill.model_fields if hasattr(row, name)}
    return Skill.model_validate({**fields, "source": SkillSource.USER})


def run_from_row(row: SkillRunModel) -> SkillRunInfo:
    """A stored run record."""
    return SkillRunInfo.model_validate(row, from_attributes=True)


def changed_lines(mine: SkillDraft, theirs: SkillDraft) -> list[str]:
    """What is different between two skills, line by line, as a person can read it."""

    def lines(draft: SkillDraft) -> list[str]:
        data = draft.model_dump(mode="json", by_alias=True, exclude_defaults=True)
        body = data.pop("body", "")
        return [*dump_yaml(data).splitlines(), *body.splitlines()]

    return [line for line in difflib.ndiff(lines(mine), lines(theirs)) if line.startswith(("- ", "+ "))]


def run_command(skill: Skill, values: Mapping[str, ParameterValue]) -> str:
    """The chat message that starts a run: ``/run weekly-report recipient=dana``."""
    return " ".join([f"/{RUN_COMMAND}", skill.slug, *(shlex.quote(f"{k}={v}") for k, v in values.items())])


def parse_run_command(text: str) -> list[str] | None:
    """The words after ``/run``; None when it is another message."""
    try:
        parts = shlex.split(text.strip())
    except ValueError:  # an unbalanced quote (what's): split on spaces, as every other command does
        parts = text.split()
    if not parts or parts[0].lower() != f"/{RUN_COMMAND}":
        return None
    return parts[1:]


def read_values(skill: Skill, arguments: list[str]) -> dict[str, ParameterValue]:
    """``name=value`` arguments; words without a name fill the one required parameter that is still missing."""
    names = {p.name for p in skill.parameters}
    values: dict[str, ParameterValue] = {}
    loose: list[str] = []
    for argument in arguments:
        name, sign, value = argument.partition("=")
        if sign and name in names:
            values[name] = value
        else:
            loose.append(argument)
    open_names = [p.name for p in skill.parameters if p.required and p.name not in values]
    if loose and len(open_names) == 1:
        values[open_names[0]] = " ".join(loose)
    elif loose:
        raise SkillError(
            "unknown_parameter",
            f"{skill.name} does not know {loose[0]!r}. It takes: {', '.join(sorted(names)) or 'nothing'}.",
            status=422,
        )
    return values


def missing_needs(skill: Skill, offered: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """What the skill cannot run without and the user does not have right now: plugins it requires, then the
    capabilities of its fixed steps (not of a step whose failure the skill accepts)."""
    providers = {str(t.get("plugin_id")) for entry in offered.values() for t in entry.get("targets") or []}
    families = {capability.split(".")[0] for capability in offered}
    needs = [name for name in skill.requires if name not in providers and name not in families]
    needs += [
        step.do for step in skill.steps if step.do and step.on_failure is OnFailure.STOP and step.do not in offered
    ]
    return list(dict.fromkeys(needs))


class _RunTracker:
    """Follows one run: the live checklist events and the record's current step."""

    def __init__(self, service: SkillService, launch: SkillLaunch) -> None:
        self._service = service
        self._launch = launch
        self._seen: dict[int, OutlineStepStatus] = {}

    async def changed(self, run: HierarchicalRun) -> None:
        if run.outline is None:
            return
        steps = run.outline.steps
        ids = {
            "run_id": self._launch.run_id,
            "skill_id": self._launch.skill_id,
            "request_id": run.context.get("request_id"),
            "session_id": run.context.get("session_id"),
            "user_id": run.context.get("user_id"),
        }
        if not self._seen:
            await self._service.publish(
                EventType.SKILL_RUN,
                {
                    **ids,
                    "name": self._launch.name,
                    "steps": [{"step": s.id, "title": s.goal, "status": s.status.value} for s in steps],
                },
            )
            changed = [s for s in steps if s.status is not OutlineStepStatus.PENDING]
        else:
            changed = [s for s in steps if self._seen.get(s.id) is not s.status]
            for step in changed:
                await self._service.publish(
                    EventType.SKILL_STEP,
                    {**ids, "step": step.id, "title": step.goal, "status": step.status.value, "note": step.note},
                )
        self._seen = {s.id: s.status for s in steps}
        if isinstance(run, SkillRun) and run.question is not None:
            await self._service.publish(
                EventType.SKILL_WAITING,
                {
                    **ids,
                    "name": self._launch.name,
                    "step": run.waiting,
                    "question": run.question,
                    "can_change": run.can_change,
                },
            )
        started = [s.id for s in changed if s.status in (OutlineStepStatus.RUNNING, OutlineStepStatus.FAILED)]
        if started:
            await self._service.set_current_step(self._launch.run_id, max(started))


class SkillService(Lifecycle):
    """Built-in and user skills, and their runs."""

    def __init__(
        self,
        config: SkillsConfig,
        session_factory: async_sessionmaker[AsyncSession],
        capabilities: CapabilitySource,
        *,
        is_known_capability: Callable[[str], bool],
        event_bus: EventBus,
        audit: AuditLogger,
        limits: Callable[[], HierarchicalLimits],
        references_enabled: bool,
        timezone_of: Callable[[str], Awaitable[str | None]] | None = None,
        drafter: SkillDrafter | None = None,
        plans: PlanSource | None = None,
        outputs: StepOutputs | None = None,
    ) -> None:
        self.config = config
        self._sessions = session_factory
        self._capabilities = capabilities
        self._is_known = is_known_capability
        self._bus = event_bus
        self._audit = audit
        self._limits = limits
        self._references = references_enabled
        self._timezone_of = timezone_of
        self._drafter = drafter
        self._plans = plans
        self.guides = GuideSelector(lambda: self.config, self.list_all, self.needs)
        self._pauses = SkillPauses(session_factory, plans, outputs)
        #: user id -> the last draft PAI wrote for them. In memory on purpose: only a save stores a skill.
        self._pending: OrderedDict[str, PendingDraft] = OrderedDict()
        self._builtin: dict[str, Skill] = {}
        self._initialized = False

    async def initialize(self) -> None:
        """Read the built-in skills and close the runs a stopped server left open."""
        if self._initialized:
            return
        self._builtin = load_builtin_skills(Path(self.config.directory))
        async with self._sessions.begin() as session:
            await SkillRepository(session).stop_running()
        await self._pauses.expire(self.config.checkpoint_timeout_hours)
        self._initialized = True

    async def shutdown(self) -> None:
        """Nothing is held open."""
        self._initialized = False

    def is_initialized(self) -> bool:
        """Whether ``initialize`` ran."""
        return self._initialized

    def update_config(self, config: SkillsConfig) -> None:
        """New switch and limits (Settings reload)."""
        self.config = config

    # ------------------------------------------------------------------ reading

    async def list_all(self, user_id: str) -> list[Skill]:
        """The user's skills by name, then the built-in ones they have no copy of."""
        async with self._sessions() as session:
            repo = SkillRepository(session)
            mine = [skill_from_row(r) for r in await repo.list_for_user(user_id)]
            off = await repo.switched_off(user_id)
        copied = {s.forked_from for s in mine}
        return mine + [
            s.model_copy(update={"enabled": s.id not in off}) for s in self._builtin.values() if s.id not in copied
        ]

    async def _builtin_for(self, user_id: str, slug: str) -> Skill | None:
        """A built-in skill, off when this user switched it off."""
        skill = self._builtin.get(slug)
        if skill is None:
            return None
        async with self._sessions() as session:
            off = await SkillRepository(session).switched_off(user_id)
        return skill.model_copy(update={"enabled": skill.id not in off})

    async def get(self, user_id: str, skill_id: str) -> Skill:
        """One skill by id. Someone else's reads as not found."""
        if skill_id.startswith(BUILTIN_ID_PREFIX):
            builtin = await self._builtin_for(user_id, skill_id.removeprefix(BUILTIN_ID_PREFIX))
            if builtin is not None:
                return builtin
        else:
            async with self._sessions() as session:
                row = await SkillRepository(session).get(user_id, skill_id)
            if row is not None:
                return skill_from_row(row)
        raise SkillError("skill_not_found", "skill not found", status=404)

    async def _find_named(self, user_id: str, words: list[str]) -> tuple[Skill, list[str]]:
        """The skill the first words name (the longest name wins: ``check my server``) and the words after it."""
        spoken = list(itertools.takewhile(lambda word: "=" not in word, words))
        for count in range(min(len(spoken), MAX_NAME_WORDS), 0, -1):
            try:
                return await self.find(user_id, " ".join(words[:count])), words[count:]
            except SkillError:
                continue
        raise SkillError(
            "skill_not_found", f"You have no skill called {' '.join(words)!r}. /skills lists them.", status=404
        )

    async def find(self, user_id: str, name: str) -> Skill:
        """One skill by the name a person types: the user's own first, then a built-in one."""
        slug = slugify(name)
        async with self._sessions() as session:
            row = await SkillRepository(session).get_by_slug(user_id, slug)
        if row is not None:
            return skill_from_row(row)
        builtin = await self._builtin_for(user_id, slug)
        if builtin is not None:
            return builtin
        raise SkillError("skill_not_found", f"You have no skill called {name!r}. /skills lists them.", status=404)

    async def last_runs(self, user_id: str) -> dict[str, SkillRunInfo]:
        """skill id -> its newest run."""
        async with self._sessions() as session:
            rows = await SkillRepository(session).last_runs(user_id)
        return {skill_id: run_from_row(row) for skill_id, row in rows.items()}

    async def mostly_failing(self, user_id: str, skills: Iterable[Skill]) -> set[str]:
        """The ids of the skills whose current version mostly failed for this user."""
        async with self._sessions() as session:
            use = await SkillRepository(session).use_by_version(user_id)
        return {s.id for s in skills if use.get((s.id, s.version), SkillUse()).mostly_fails}

    async def overview(self) -> SkillsOverview:
        """Use and failure counts for the admin panel."""
        async with self._sessions() as session:
            repo = SkillRepository(session)
            use, off, copies = await repo.use_of_builtin(), await repo.count_switched_off(), await repo.count_copies()
            own, own_skills = await repo.use_of_own(), await repo.count_own()
        builtin = [
            BuiltinUse(
                **use.get(s.id, SkillUse()).model_dump(),
                **s.model_dump(include={"id", "name", "description", "kind", "version"}),
                switched_off=off.get(s.id, 0),
                copies=copies.get(s.id, 0),
            )
            for s in self._builtin.values()
        ]
        return SkillsOverview(
            enabled=self.config.enabled,
            days=self.config.run_retention_days,
            builtin=builtin,
            own=own,
            own_skills=own_skills,
        )

    async def runs(self, user_id: str, *, skill_id: str | None = None, limit: int = 50) -> list[SkillRunInfo]:
        """The user's runs, newest first."""
        async with self._sessions() as session:
            rows = await SkillRepository(session).list_runs(
                user_id, skill_id=skill_id, limit=min(limit, MAX_RUNS_LISTED)
            )
        return [run_from_row(r) for r in rows]

    async def needs(self, user_id: str, skills: Iterable[Skill]) -> dict[str, list[str]]:
        """skill id -> what is missing to run it."""
        offered = await self._capabilities.describe_capabilities_with_schema(user_id)
        return {skill.id: missing_needs(skill, offered) for skill in skills}

    # ------------------------------------------------------------------ writing (an authenticated owner only)

    async def check(self, user_id: str, draft: SkillDraft) -> list[LintIssue]:
        """Everything the linter says about a draft."""
        return lint(
            draft,
            LintContext(
                is_known=self._is_known,
                offered=await self._capabilities.describe_capabilities_with_schema(user_id),
                max_body_chars=self.config.max_body_chars,
                references_enabled=self._references,
            ),
        )

    # ------------------------------------------------------------------ PAI writes a skill (a draft; nothing is stored)

    async def draft(self, user_id: str, description: str, *, current: SkillDraft | None = None) -> PendingDraft:
        """Let the model write a skill, or change ``current`` as described, and keep it as the user's unsaved draft."""
        wanted = description.strip()
        if self._drafter is None:
            raise SkillError("draft_unavailable", "This server cannot write skills.", status=503)
        if not MIN_DESCRIPTION_CHARS <= len(wanted) <= MAX_DESCRIPTION_CHARS:
            raise SkillError(
                "bad_description",
                f"Say in {MIN_DESCRIPTION_CHARS} to {MAX_DESCRIPTION_CHARS} characters what the skill should do.",
                status=422,
            )
        offered = await self._capabilities.describe_capabilities_with_schema(user_id)
        token = current_user.set(user_id)  # the call is this user's usage, and stops at their limit
        try:
            draft, issues = await self._drafter.write(
                user_id,
                wanted,
                offered=offered,
                references=self._references,
                lint=lambda written: self.check(user_id, written),
                current=current,
            )
        except DraftError as err:
            logger.warning("Skills: no usable draft for user={}: {}", user_id, err)
            raise SkillError(
                "draft_failed", "I couldn't write that skill. Try describing it step by step.", status=502
            ) from err
        finally:
            current_user.reset(token)
        return self._hold(user_id, PendingDraft(draft=draft, issues=issues))

    async def draft_from_last(self, user_id: str, session_id: str | None, *, name: str = "") -> PendingDraft:
        """The last request of this chat that did something, as an unsaved draft ("Save as skill"). No model."""
        recent = await self._plans.list_recent(user_id) if self._plans is not None else []
        last = next((r for r in recent if r["session_id"] == session_id and acts(r)), None)
        if self._plans is None or last is None:
            raise SkillError("nothing_to_save", "There is no finished request in this chat to save.", status=404)
        rows = await self._plans.list_for_goal(last["goal_id"], user_id=user_id)
        if any(LAUNCH_RECORD_KEY in (r["extra"] or {}) for r in rows):
            raise SkillError("already_a_skill", "That was a skill already. /skills lists yours.")
        try:
            draft, notes = draft_from_plans(rows, name=name)
        except NotASkillError as err:
            raise SkillError("not_a_skill", str(err)) from err
        return self._hold(user_id, PendingDraft(draft=draft, issues=[*await self.check(user_id, draft), *notes]))

    def _hold(self, user_id: str, pending: PendingDraft) -> PendingDraft:
        self._pending[user_id] = pending
        self._pending.move_to_end(user_id)
        while len(self._pending) > MAX_PENDING_DRAFTS:
            self._pending.popitem(last=False)
        return pending

    def pending_draft(self, user_id: str) -> PendingDraft | None:
        """The draft PAI wrote for this user that is not saved yet."""
        return self._pending.get(user_id)

    def discard_draft(self, user_id: str) -> None:
        """Forget the unsaved draft."""
        self._pending.pop(user_id, None)

    async def save_draft(self, user_id: str) -> Skill:
        """Store the unsaved draft because the user said so."""
        pending = self.pending_draft(user_id)
        if pending is None:
            raise SkillError("no_draft", "There is no draft to save.", status=404)
        skill, _issues = await self.create(user_id, pending.draft)
        return skill

    async def _taken_phrases(self, user_id: str, draft: SkillDraft, skill_id: str | None) -> list[LintIssue]:
        """A phrase must start one process. A guide's phrases start nothing, so they may be shared."""
        wanted = {normalise(phrase): phrase for phrase in draft.triggers}
        if not wanted or draft.kind is SkillKind.GUIDE:
            return []
        return [
            LintIssue(level=LintLevel.ERROR, message=f"The phrase {wanted[said]!r} already starts {other.name}.")
            for other in await self.list_all(user_id)
            if other.id != skill_id and other.kind is SkillKind.PROCEDURE
            for said in wanted.keys() & {normalise(t) for t in other.triggers}
        ]

    async def _checked(self, user_id: str, draft: SkillDraft, skill_id: str | None = None) -> list[LintIssue]:
        issues = await self.check(user_id, draft)
        issues += await self._taken_phrases(user_id, draft, skill_id)
        bad = errors(issues)
        if bad:
            raise SkillError("skill_invalid", bad[0].message, status=422, issues=issues)
        return issues

    async def create(self, user_id: str, draft: SkillDraft) -> tuple[Skill, list[LintIssue]]:
        """Store a new skill; returns it with the linter's warnings."""
        self._refuse_builtin_name(draft)
        issues = await self._checked(user_id, draft)
        try:
            async with self._sessions.begin() as session:
                row = await SkillRepository(session).create(
                    user_id, slugify(draft.name), draft, limit=self.config.max_per_user
                )
                skill = skill_from_row(row)
        except SkillLimitError as err:
            raise SkillError("skill_limit", f"You can keep up to {self.config.max_per_user} skills.") from err
        except SkillNameTakenError as err:
            raise SkillError("skill_name_taken", f"You already have a skill called {err}.") from err
        self._record(AuditEventType.SKILL_CHANGED, user_id, skill.id, "created")
        self.discard_draft(user_id)  # saved from chat or from the editor: it is no longer waiting
        return skill, issues

    async def update(self, user_id: str, skill_id: str, draft: SkillDraft) -> tuple[Skill, list[LintIssue]]:
        """Replace the content of one of the user's skills. A run already going keeps the version it started with."""
        self._refuse_builtin(skill_id)
        self._refuse_builtin_name(draft, (await self.get(user_id, skill_id)).forked_from)
        issues = await self._checked(user_id, draft, skill_id)
        try:
            async with self._sessions.begin() as session:
                repo = SkillRepository(session)
                row = await repo.get(user_id, skill_id)
                if row is None:
                    raise SkillError("skill_not_found", "skill not found", status=404)
                skill = skill_from_row(await repo.update(row, slugify(draft.name), draft))
        except SkillNameTakenError as err:
            raise SkillError("skill_name_taken", f"You already have a skill called {err}.") from err
        self._record(AuditEventType.SKILL_CHANGED, user_id, skill_id, "updated", version=skill.version)
        return skill, issues

    async def set_enabled(self, user_id: str, skill_id: str, enabled: bool) -> Skill:
        """Switch a skill on or off for this user."""
        if skill_id.startswith(BUILTIN_ID_PREFIX):
            builtin = await self.get(user_id, skill_id)
            async with self._sessions.begin() as session:
                await SkillRepository(session).switch_builtin(user_id, skill_id, enabled)
            self._record(AuditEventType.SKILL_CHANGED, user_id, skill_id, "enabled" if enabled else "disabled")
            return builtin.model_copy(update={"enabled": enabled})
        async with self._sessions.begin() as session:
            row = await SkillRepository(session).get(user_id, skill_id)
            if row is None:
                raise SkillError("skill_not_found", "skill not found", status=404)
            row.enabled = enabled
            skill = skill_from_row(row)
        self._record(AuditEventType.SKILL_CHANGED, user_id, skill_id, "enabled" if enabled else "disabled")
        return skill

    async def delete(self, user_id: str, skill_id: str) -> None:
        """Delete one of the user's skills and its run records."""
        self._refuse_builtin(skill_id)
        async with self._sessions.begin() as session:
            if not await SkillRepository(session).delete(user_id, skill_id):
                raise SkillError("skill_not_found", "skill not found", status=404)
        self._record(AuditEventType.SKILL_CHANGED, user_id, skill_id, "deleted")

    def _refuse_builtin(self, skill_id: str) -> None:
        if skill_id.startswith(BUILTIN_ID_PREFIX):
            raise SkillError("skill_read_only", "This skill comes with PAI and cannot be changed.", status=403)

    def _refuse_builtin_name(self, draft: SkillDraft, copied_from: str | None = None) -> None:
        """``/run <name>`` must mean one skill; a copy stands in for the skill it was made from."""
        builtin = self._builtin.get(slugify(draft.name))
        if builtin is not None and builtin.id != copied_from:
            raise SkillError("skill_name_taken", f"{draft.name} is the name of a skill that comes with PAI.")

    # ------------------------------------------------------------------ the user's own copy of a built-in skill

    async def copy(self, user_id: str, skill_id: str) -> Skill:
        """A copy of a built-in skill the user can change. It takes the place of the built-in one until it is deleted."""
        if not skill_id.startswith(BUILTIN_ID_PREFIX):
            raise SkillError("not_builtin", "Only a skill that comes with PAI can be copied.")
        builtin = await self.get(user_id, skill_id)
        try:
            async with self._sessions.begin() as session:
                row = await SkillRepository(session).create(
                    user_id,
                    builtin.slug,
                    builtin.draft(),
                    limit=self.config.max_per_user,
                    copy_of=(builtin.id, builtin.version),
                )
                skill = skill_from_row(row)
        except SkillLimitError as err:
            raise SkillError("skill_limit", f"You can keep up to {self.config.max_per_user} skills.") from err
        except SkillNameTakenError as err:
            raise SkillError("already_copied", f"You already have your own {builtin.name}.") from err
        self._record(AuditEventType.SKILL_CHANGED, user_id, skill.id, "copied", copied_from=builtin.id)
        return skill

    def newer_original(self, skill: Skill) -> Skill | None:
        """The built-in skill a copy was made from, when PAI brought a newer version of it since."""
        original = self._builtin.get((skill.forked_from or "").removeprefix(BUILTIN_ID_PREFIX))
        return original if original is not None and original.version > (skill.forked_from_version or 0) else None

    async def original_changes(self, user_id: str, skill_id: str) -> tuple[Skill, list[str]]:
        """The newer original of a copy, and the lines that taking it would remove (``-``) and add (``+``)."""
        skill = await self.get(user_id, skill_id)
        original = self._newer_or_refuse(skill)
        return original, changed_lines(skill.draft(), original.draft())

    async def settle_original(self, user_id: str, skill_id: str, *, take: bool) -> Skill:
        """Replace a copy by the newer original, or keep it and stop mentioning that version."""
        async with self._sessions.begin() as session:
            repo = SkillRepository(session)
            row = await repo.get(user_id, skill_id)
            if row is None:
                raise SkillError("skill_not_found", "skill not found", status=404)
            original = self._newer_or_refuse(skill_from_row(row))
            row.forked_from_version = original.version
            if take:
                try:
                    await repo.update(row, original.slug, original.draft())
                except SkillNameTakenError as err:
                    raise SkillError("skill_name_taken", f"You already have a skill called {err}.") from err
            skill = skill_from_row(row)
        self._record(AuditEventType.SKILL_CHANGED, user_id, skill_id, "updated from PAI" if take else "kept")
        return skill

    def _newer_or_refuse(self, skill: Skill) -> Skill:
        original = self.newer_original(skill)
        if original is None:
            raise SkillError("nothing_newer", f"PAI has no newer version of {skill.name}.")
        return original

    # ------------------------------------------------------------------ running

    async def prepare(self, user_id: str, skill: Skill, values: Mapping[str, ParameterValue]) -> SkillLaunch:
        """Check that ``skill`` can run with these values and fix them. Nothing runs when this raises ``SkillError``."""
        if not self.config.enabled:
            raise SkillError("skills_disabled", "Skills are switched off on this server.", status=403)
        if skill.kind is SkillKind.GUIDE:
            raise SkillError(
                "not_runnable", f"{skill.name} is a guide. There is nothing to run: PAI reads it when it fits a request."
            )
        if not skill.enabled:
            raise SkillError("skill_off", f"{skill.name} is switched off. Turn it on with /skill on {skill.slug}.")
        known = {p.name for p in skill.parameters}
        unknown = sorted(set(values) - known)
        if unknown:
            raise SkillError("unknown_parameter", f"{skill.name} has no parameter {unknown[0]!r}.", status=422)
        filled = {p.name: p.default for p in skill.parameters if p.default is not None} | {
            name: value.strip() if isinstance(value, str) else value for name, value in values.items()
        }
        too_long = [n for n, v in filled.items() if len(str(v)) > MAX_PARAMETER_VALUE_CHARS]
        if too_long:
            raise SkillError(
                "value_too_long",
                f"{too_long[0]} is too long (at most {MAX_PARAMETER_VALUE_CHARS} characters).",
                status=422,
            )
        missing = [p for p in skill.parameters if p.required and str(filled.get(p.name, "")) == ""]
        if missing:
            asked = ", ".join(f"{p.name} ({p.description})" if p.description else p.name for p in missing)
            example = " ".join(f"{p.name}=..." for p in missing)
            raise SkillError(
                "missing_parameter",
                f"{skill.name} needs {asked}. Send: /{RUN_COMMAND} {skill.slug} {example}",
                status=422,
            )
        if not self._references and any(find_refs(step.arguments) for step in skill.steps):
            raise SkillError(
                "references_disabled",
                f"{skill.name} passes results from step to step, which is switched off on this server "
                "(orchestration.task_references).",
            )
        needs = (await self.needs(user_id, [skill]))[skill.id]
        if needs:
            raise SkillError(
                "skill_needs",
                f"{skill.name} did not start: it needs {', '.join(needs)}, which is switched off, not installed or "
                "on a device that is offline. Nothing was run.",
            )
        try:
            return build_launch(
                skill, {k: v for k, v in filled.items() if k in known}, run_id=uuid4().hex, now=await self._now(user_id)
            )
        except PlaceholderError as err:
            raise SkillError("bad_value", f"{skill.name}: {err}.", status=422) from err

    async def _now(self, user_id: str) -> datetime:
        zone = await self._timezone_of(user_id) if self._timezone_of else None
        if zone:
            from zoneinfo import ZoneInfo

            try:
                return datetime.now(ZoneInfo(validate_timezone(zone)))
            except ValueError:
                logger.debug("Skills: the profile time zone {!r} is unknown", zone)
        return datetime.now(get_tz())

    async def dry_run(self, user_id: str, text: str) -> tuple[Skill | None, GuideChoice]:
        """What a message would do with this user's skills: the process it starts, else the guides it gets."""
        started = skill_for(text, await self.list_all(user_id))
        if started is not None:
            return started, GuideChoice()
        return None, await self.guides.choose(user_id, text)

    async def command_for_phrase(self, user_id: str, message: str) -> str | None:
        """``/run <skill>`` when the whole message is a phrase that starts one of the user's skills, else None."""
        if not self.config.enabled or len(message) > MAX_PARAMETER_VALUE_CHARS:
            return None
        skill = skill_for(message, await self.list_all(user_id))
        return run_command(skill, {}) if skill is not None else None

    async def launch(
        self, user_id: str, message: str, *, request_id: str, session_id: str | None = None
    ) -> SkillStrategy:
        """The run a ``/run`` message asks for, recorded as started. ``SkillError`` says why it cannot run."""
        words = parse_run_command(message)
        if not words:
            raise SkillError("skill_not_named", "Say which skill: /run <name>. /skills lists them.", status=422)
        skill, arguments = await self._find_named(user_id, words)
        launch = await self.prepare(user_id, skill, read_values(skill, arguments))
        launch = launch.model_copy(update={"goal_id": request_id})
        await self.record_start(
            user_id, launch.run_id, skill.id, skill.version, launch.parameters, request_id=request_id, session_id=session_id
        )
        return self._strategy(launch)

    async def record_start(
        self,
        user_id: str,
        run_id: str,
        skill_id: str,
        version: int,
        values: dict[str, ParameterValue],
        *,
        request_id: str,
        session_id: str | None,
    ) -> None:
        """Record a run that starts now (a request, or a schedule)."""
        now = datetime.now(UTC)
        async with self._sessions.begin() as session:
            repo = SkillRepository(session)
            await repo.prune_runs(now - timedelta(days=self.config.run_retention_days))
            await repo.add_run(
                SkillRunModel(
                    id=run_id,
                    user_id=user_id,
                    skill_id=skill_id,
                    skill_version=version,
                    request_id=request_id,
                    session_id=session_id,
                    parameters=values,
                    status=SkillRunStatus.RUNNING.value,
                    started_at=now,
                )
            )
        self._record(AuditEventType.SKILL_RUN, user_id, skill_id, "started", run_id=run_id)

    def _strategy(self, launch: SkillLaunch, paused: PausedRun | None = None) -> SkillStrategy:
        return SkillStrategy(launch, skill_limits(launch, self._limits()), _RunTracker(self, launch), paused)

    # ------------------------------------------------------------------ checkpoints

    async def is_waiting(self, user_id: str, session_id: str | None) -> bool:
        """Whether a run of this chat waits for the user."""
        await self._pauses.expire(self.config.checkpoint_timeout_hours)
        return await self._pauses.find(user_id, session_id) is not None

    async def _waiting(self, user_id: str, session_id: str | None, name: str) -> SkillRunModel:
        await self._pauses.expire(self.config.checkpoint_timeout_hours)
        skill = await self.find(user_id, name) if name else None
        run = await self._pauses.find(user_id, session_id, skill.id if skill else None)
        if run is None:
            raise SkillError("nothing_waiting", "No skill is waiting for you here.", status=404)
        return run

    async def go_on(self, user_id: str, session_id: str | None, *, name: str = "", note: str = "") -> SkillStrategy:
        """The rest of a run that stopped at a checkpoint; with ``note``, that step once more first."""
        if not self.config.enabled:
            raise SkillError("skills_disabled", "Skills are switched off on this server.", status=403)
        run = await self._waiting(user_id, session_id, name)
        try:
            paused = await self._pauses.load(run)
        except PauseError as err:
            raise SkillError("run_not_kept", str(err)) from err
        step = paused.launch.steps[paused.step - 1]
        if note and step.do is not None:
            raise SkillError(
                "fixed_step",
                f"Step {paused.step} always does the same thing, so it cannot be changed here. "
                "Say continue or stop, or edit the skill.",
            )
        if not await self._pauses.claim(run.id, SkillRunStatus.RUNNING, session_id=session_id):
            raise SkillError("already_answered", "That was answered already.")
        self._record(AuditEventType.SKILL_RUN, user_id, run.skill_id, "continued", run_id=run.id)
        return self._strategy(paused.launch, replace(paused, note=clip(note, MAX_NOTE_CHARS)))

    async def stop_waiting(self, user_id: str, session_id: str | None, *, name: str = "") -> None:
        """End a run that waits: its remaining steps are not run."""
        run = await self._waiting(user_id, session_id, name)
        if not await self._pauses.claim(run.id, SkillRunStatus.STOPPED):
            raise SkillError("already_answered", "That was answered already.")
        self._record(AuditEventType.SKILL_RUN, user_id, run.skill_id, SkillRunStatus.STOPPED.value, run_id=run.id)

    async def relaunch(self, record: Mapping[str, Any]) -> SkillStrategy:
        """The strategy of a run a restart interrupted, from its plan record: the steps it started with."""
        launch = SkillLaunch.model_validate(record[LAUNCH_RECORD_KEY])
        async with self._sessions.begin() as session:
            await SkillRepository(session).set_run(launch.run_id, status=SkillRunStatus.RUNNING)
        return self._strategy(launch)

    async def finish(self, user_id: str, launch: SkillLaunch, status: SkillRunStatus) -> None:
        """Record how a run ended."""
        await self.record_end(user_id, launch.run_id, launch.skill_id, status)

    async def record_end(self, user_id: str, run_id: str, skill_id: str, status: SkillRunStatus) -> None:
        """Record how a run ended. Bookkeeping: it never fails the request."""
        try:
            async with self._sessions.begin() as session:
                ended = None if status is SkillRunStatus.WAITING else datetime.now(UTC)
                await SkillRepository(session).set_run(run_id, status=status, finished_at=ended)
        except Exception as exc:  # noqa: BLE001 - boundary: the request itself already has its answer
            logger.warning("Skills: the end of run {} was not recorded: {}", run_id, exc)
        self._record(AuditEventType.SKILL_RUN, user_id, skill_id, status.value, run_id=run_id)

    async def set_current_step(self, run_id: str, step: int) -> None:
        """Remember the last step that started."""
        async with self._sessions.begin() as session:
            await SkillRepository(session).set_run(run_id, current_step=step)

    async def publish(self, event: EventType, payload: dict[str, Any]) -> None:
        """Put a checklist event on the bus."""
        await self._bus.publish(event.value, payload, source="skills")

    def _record(self, event: AuditEventType, user_id: str, skill_id: str, action: str, **extra: Any) -> None:
        self._audit.record(
            event,
            user_id=user_id,
            allowed=True,
            reason=f"skill {action}",
            metadata={"skill_id": skill_id, "action": action, **extra},
        )


def status_of(result: Mapping[str, Any], *, waiting: bool = False) -> SkillRunStatus:
    """How the run ended, from the orchestrator's final result."""
    if result.get("cancelled"):
        return SkillRunStatus.STOPPED
    if waiting:
        return SkillRunStatus.WAITING
    return SkillRunStatus.COMPLETED if result.get("status") == "completed" else SkillRunStatus.FAILED
