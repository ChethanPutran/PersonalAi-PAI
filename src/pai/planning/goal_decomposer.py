"""Goal decomposition into declarative task specifications."""

from __future__ import annotations

import json
import posixpath
import re
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

from loguru import logger
from pydantic import BaseModel, Field

from pai.common.enums.llm import LLMRouteName
from pai.common.enums.task import TaskType
from pai.core.lifecycle import Lifecycle
from pai.dataops.format import FORMAT_ID
from pai.dataops.select import SELECT_ID
from pai.files import (
    DeviceCandidate,
    DeviceChoice,
    DeviceChosenBy,
    DeviceFolders,
    NeedsDeviceChoice,
    PathProblem,
    choose_device,
    is_data_bound,
    resolve_path,
)
from pai.files.prompt import folders_block as render_folders_block
from pai.files.resolver import FOLDER_WORDS
from pai.llm.breakdown import CAPABILITIES, HISTORY, MEMORY, USER_PROMPT, estimate_tokens, prompt_breakdown
from pai.llm.context_window import CONTEXT_FULL, ContextFull, PromptTooLarge
from pai.llm.models import LLMMessage, LLMRequest
from pai.llm.router import LLMRouter
from pai.memory.known_names import KnownName, device_names, render_names
from pai.memory.manager import MemoryManager, _looks_like_retry
from pai.memory.repair_lessons import RepairLesson, render_hints
from pai.memory.summary import HISTORY_WINDOW, compose_history
from pai.orchestration.capability_router import CapabilityRouter
from pai.planning.artifacts import (
    SELECTORS,
    file_reference_problem,
    is_file_handle_reference,
    is_file_param,
    is_path_like_param,
    templated_path_problem,
)
from pai.planning.attachment_names import ATTACHMENTS_CONTEXT_KEY, attachment_names_block
from pai.planning.capability_retrieval import CapabilityRetriever, Chooser
from pai.planning.capability_select import ALWAYS_PREFIXES, missing_from, named_in, restrict, widen
from pai.planning.coverage import TRANSFER_CAPABILITY
from pai.planning.data_ops import (
    accepts_named_values,
    format_outline,
    selected_file_problem,
    selection_output_shape,
    superlative_pick_problem,
)
from pai.planning.data_ops import normalize_parameters as normalize_data_op_parameters
from pai.planning.data_ops import plan_problem as data_op_problem
from pai.planning.device_hint import (
    KINDS,
    device_in_parameters,
    device_named_by_name,
    device_named_in,
    devices_of_kind_named,
    source_device_name,
)
from pai.planning.did_you_mean import NO_SUCH_TOOL_ADVICE, did_you_mean
from pai.planning.false_refusal import chosen_for_request, is_refusal, refusal_feedback
from pai.planning.foreach import ForeachLimits, expected_item_types, plan_foreach
from pai.planning.large_values import CONTENT_PARAMETERS
from pai.planning.models import TaskSpec
from pai.planning.nested_fields import has_fields, unknown_field_problem
from pai.planning.output_shapes import describe_shape, output_reference_problem
from pai.planning.places import is_only_a_place
from pai.planning.plan_schema import capability_enum_schema
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.references import (
    EXPECTED_TYPES_KEY,
    ITEM_KEY,
    RefError,
    TaskRef,
    aggregate_problem,
    embedded_reference_parameters,
    find_refs,
    quoted_reference_parameters,
    ref_denied,
    with_whole_position,
)
from pai.planning.requirements import COVERS_METADATA_KEY, REQUIREMENTS_BLOCK_CONTEXT_KEY, parse_covers
from pai.planning.rule_tools import with_rule_tools
from pai.planning.schedule_checks import local_time_text, schedule_note, with_repeat
from pai.planning.shell_checks import invented_folder_problem
from pai.planning.stage_first import stage_first_feedback, tried_stage_first
from pai.planning.staging import (
    CONTINUE_CAPABILITY_ID,
    EXPAND_CONTEXT_KEY,
    EXPAND_MAX_TASKS_CONTEXT_KEY,
    continue_offered,
)
from pai.planning.tool_search import (
    SearchAskedBy,
    ToolSearchSettings,
    asked_for,
    found_note,
    hidden_family_names,
    search_hidden,
)
from pai.planning.tool_text import ASK_IF_UNSPECIFIED_KEY, compact_tools
from pai.prompts.shrink import planner_steps, shrink
from pai.prompts.tracker import PromptVersionTracker
from pai.security.guards.llm_guard import PromptGuard
from pai.security.risk.effects import CapabilityEffect, effect_of
from pai.security.scopes.filesystem import PATH_KEYS
from pai.storage.repositories.chat import ChatRepository
from pai.utils.structured import parse_structured
from pai_prompts.registry import PromptRegistry, PromptTemplate
from pai_prompts.shrink import cuts_summary
from pai_trace.tracer import get_tracer, set_attribute_once

if TYPE_CHECKING:
    from pai.memory.known_names import KnownNames
    from pai.memory.repair_lessons import RepairLessons
    from pai.situation.block import SituationBlock

# Sentinels used end-to-end. They never get a DB row; the orchestrator handles them.
#   chat.reply: tell the user something. Needs no answer; the plan is simply finished.
#   chat.ask:   put ONE question to the user and wait for their answer (the next message continues the request).
CHAT_CAPABILITY_ID = "chat.reply"
CHAT_ASK_CAPABILITY_ID = "chat.ask"
CHAT_CAPABILITY_IDS = (CHAT_CAPABILITY_ID, CHAT_ASK_CAPABILITY_ID)

_CHAT_TARGETS = [
    {
        "device_id": "server",
        "executor_id": "llm_executor",
        "device_type": "server",
    },
]

_CHAT_CAPABILITY_SPEC = {
    "id": CHAT_CAPABILITY_ID,
    "description": (
        "Respond to the user conversationally, without calling any external tool or device, and without waiting for "
        "an answer. `answer` is your reply; with raw=false (the default) it is shown to the user exactly as written, "
        "so use it for greetings, small talk and questions that need no action. With raw=true `answer` is only raw "
        "material or notes and the system writes the reply from it and from the results of the earlier tasks; omit "
        "`answer` (or set raw=true) when the reply must report what the tasks did, because you write `answer` before "
        "they run."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "answer": {"type": "string", "description": "What to tell the user (shown as written when raw is false)."},
            "raw": {
                "type": "boolean",
                "default": False,
                "description": "true: `answer` is raw material the system turns into the reply; false: it IS the reply.",
            },
            "tone": {
                "type": "string",
                "enum": ["friendly", "brief", "professional"],
                "default": "friendly",
            },
        },
    },
    "task_type": TaskType.ONE_SHOT.value,
    "timeout_seconds": None,
    "targets": _CHAT_TARGETS,
}

# chat.ask has no model behind it: the orchestrator shows the planner's question as written.
_CHAT_ASK_CAPABILITY_SPEC = {
    "id": CHAT_ASK_CAPABILITY_ID,
    "description": (
        "Ask the user ONE question and wait for their answer. Use only when a required value is missing or the "
        "request fits several options and the user must choose. The plan ends here: their next message answers it "
        "and the request is planned again with that answer."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "question": {"type": "string", "description": "The one short question to ask the user."},
            "options": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Valid answers to offer, when there is a fixed set.",
            },
        },
        "required": ["question"],
    },
    "task_type": TaskType.ONE_SHOT.value,
    "timeout_seconds": None,
    "targets": [{"device_id": "server", "executor_id": "builtin_executor", "device_type": "server"}],
}

#: The planner's own search of the hidden tools, kept in the context of the re-render (PAI-ORCH-041, 5.4).
HIDDEN_FAMILIES_KEY, TOOLS_FOUND_KEY, TOOL_ASKS_KEY = "hidden_families", "tools_found", "tool_asks"


class ParameterIssue(BaseModel):
    """One required/enum parameter the planner could not resolve from the user's words."""

    task_id: str
    capability: str
    parameter: str
    reason: str  # "missing" | "invalid"
    value: Any = None
    options: list[str] = Field(default_factory=list)
    description: str = ""
    # Text to save that should have been an earlier step's output (`_ungrounded_content`): fixable by re-planning.
    from_results: bool = False

    def question(self) -> str:
        label = self.parameter.replace("_", " ")
        if self.options:
            return f"Which {label} should I use for {self.capability}? ({' / '.join(self.options)})"
        hint = f" ({self.description})" if self.description else ""
        return f"What {label} should I use for {self.capability}?{hint}"


class TargetKind(StrEnum):
    """How a destructive parameter names its target, which decides what counts as the user having named it."""

    REMOVED = "removed"  # the file is deleted or taken away: only the exact path the user or conversation gave
    DESTINATION = "destination"  # a file is written there and replaces what was there: a path in a folder they named
    SENT = "sent"  # a file leaves the device: a path or a word of its name that somebody or an earlier result said


@dataclass(frozen=True)
class DestructiveTarget:
    """One parameter whose invented value would destroy or misplace the user's data (ASK-06)."""

    param: str
    kind: TargetKind
    what: str  # how the question names it ("file to delete")
    source_param: str | None = None  # same-named copy/move: the destination may keep the source's file name
    skip_if_true: str | None = None  # a flag that makes the call harmless for this parameter (files.write append)
    only_if_goal: re.Pattern[str] | None = None  # checked only when the goal asks for this (overwrite wording)


# Text that asks to replace what a file holds. Without it a files.write is "save something new" (its path may be chosen,
# trace-tested by the tiers), with it the path names what will be destroyed.
# A whole path value the model left as a fill-in ("<file_path>", "<the file>"): nobody stated it, so it is a missing
# value (asked), never a path to run with (live tier t0_which_file_to_copy wrote one instead of asking).
_PLACEHOLDER_VALUE = re.compile(r"^\s*<[^<>{}\n]{1,80}>\s*$")
_OVERWRITE_WORDING = re.compile(r"\b(?:overwrit\w*|replac\w*|rewrit\w*|truncat\w*|clobber\w*|wipe)\b", re.I)

# Parameters of destructive capabilities that must come from the user, never from the model: a delete or move that names
# a path nobody gave is a guess about what to destroy, and a copy/move destination or an overwrite target the model made
# up replaces a file nobody named (or puts the user's file where they will not find it). These calls ask for approval when
# they run too; this keeps the plan from inventing the target in the first place. From the file plugins' own semantics
# (files, files_server, files_android, same ids): copy and move replace an existing destination, write replaces unless
# `append`; archive and extract never overwrite (they refuse an existing destination), so they are not listed.
DELETE_CAPABILITY = "files.delete"
DESTRUCTIVE_PARAMETERS: dict[str, tuple[DestructiveTarget, ...]] = {
    DELETE_CAPABILITY: (DestructiveTarget("path", TargetKind.REMOVED, "file to delete"),),
    "files.move": (
        DestructiveTarget("source", TargetKind.REMOVED, "file to move"),
        DestructiveTarget("destination", TargetKind.DESTINATION, "place to move it to", source_param="source"),
    ),
    "files.copy": (
        DestructiveTarget("destination", TargetKind.DESTINATION, "place to copy it to", source_param="source"),
    ),
    "files.write": (
        DestructiveTarget(
            "path",
            TargetKind.DESTINATION,
            "file to overwrite",
            skip_if_true="append",
            only_if_goal=_OVERWRITE_WORDING,
        ),
    ),
    "transfer.send": (DestructiveTarget("path", TargetKind.SENT, "file to send"),),
    "transfer.stage": (DestructiveTarget("path", TargetKind.SENT, "file to send"),),
}
# Words of a file name that name no file ("copy the file" -> `file.txt`, `file_path`; live tier t0_which_file_to_copy).
_NO_FILE_NAMED = frozenset({"to", "file", "files", "filename", "path", "name", "document", "copy", "send", "the", "my", "your", "this"})
_NAME_WORDS = re.compile(r"[^\W_]+")
#: where the planner prompt (v1.4.0 and later) starts, and where its per-request part does
SYSTEM_START = "## 1. ROLE"
CONTEXT_HEADING = "\n## CONTEXT\n"
_MIN_NAMED_SEGMENT = 2  # a one-letter folder or file name would match ordinary words


def capability_families(capabilities: Iterable[str]) -> list[str]:
    """The families of the capabilities shown to the planner: the part of each id before the first dot (`files` for
    `files.list`, `llm_reason` for `llm_reason`). The planner prompt renders a family's rules only for these, so a
    rule about a capability the model cannot see costs no tokens (PAI-ORCH-034 phase 4)."""
    return sorted({cid.split(".", 1)[0] for cid in capabilities if cid})


def _mentions(text: str, word: str) -> bool:
    """`word` appears in the (case-folded) `text` on its own, not inside a longer word or file name."""
    w = word.casefold()
    return len(w) >= _MIN_NAMED_SEGMENT and re.search(rf"(?<![\w.]){re.escape(w)}(?![\w])", text) is not None


def _messages(prompt: str) -> list[LLMMessage]:
    """The rules and the tools as the system message, what this request brings as the user's (prompt v1.4.0 and later;
    an older version stays one user message). Split at the FIRST heading: no later text can move into the system part."""
    rules, heading, request = prompt.partition(CONTEXT_HEADING)
    if not heading or not rules.startswith(SYSTEM_START):
        return [LLMMessage(role="user", content=prompt)]
    return [LLMMessage(role="system", content=rules.rstrip()), LLMMessage(role="user", content=heading.lstrip() + request)]


def _takes_a_path(capabilities: Mapping[str, Mapping[str, Any]]) -> bool:
    """Whether a shown tool has a folder or file parameter; without one the devices' folders are of no use to the plan."""
    return any(
        key in ((spec.get("parameters") or {}).get("properties") or {}) for spec in capabilities.values() for key in PATH_KEYS
    )


def _named_folder_paths(text: str, folders: Mapping[str, DeviceFolders] | None) -> set[str]:
    """Absolute folders the text names by a folder word ("my Downloads"), resolved on every device whose folders are known."""
    words = [w for w in FOLDER_WORDS if _mentions(text, w)] if folders else []
    out: set[str] = set()
    for facts in (folders or {}).values():
        for word in words:
            resolved = resolve_path(word, folders=facts.known, allowed_roots=facts.allowed_roots)
            if not isinstance(resolved, PathProblem):
                out.add(resolved.path)
    return out


def _answered_option(issue: ParameterIssue, goal: str) -> str | None:
    """The option the user picked when `goal` is a resumed request that holds this exact question and its answer
    (pending_question.resume_goal), else None. Only an answer naming exactly ONE option counts, so the same question is
    asked again rather than guessed."""
    if not issue.options or not goal or issue.question() not in goal:
        return None
    # Only what follows the question (the answer): the request before it may use an option word for something else
    # ("send it back to me").
    rest = goal.split(issue.question(), 1)[1].casefold()
    named = [o for o in issue.options if _mentions(rest, o)]
    return named[0] if len(named) == 1 else None


def _file_named(value: str, text: str) -> bool:
    """Whether the (case-folded) ``text`` names the file at the path ``value``: its path, its name, or a word of its name
    that means something. Lenient on purpose, so that "send my report" may become `Documents/report.pdf`."""
    path = value.strip().casefold()
    name = posixpath.basename(path.rstrip("/"))
    if not name or path in text or name in text:
        return True
    words = set(_NAME_WORDS.findall(posixpath.splitext(name)[0])) - _NO_FILE_NAMED
    return any(word in text for word in words)


def _target_named(
    value: str, target: DestructiveTarget, params: Mapping[str, Any], text: str, named_folders: set[str]
) -> bool:
    """Did the user (goal or conversation, case-folded in `text`) name this target? See `_ungrounded_destructive`."""
    raw = value.strip()
    if raw.casefold() in text:
        return True
    if target.kind is TargetKind.REMOVED:
        return False  # what is destroyed must be named exactly
    path = posixpath.normpath(raw)
    if path in named_folders:
        return True  # "move it to my Downloads": the folder itself
    name = posixpath.basename(path)
    source = params.get(target.source_param) if target.source_param else None
    source_name = posixpath.basename(posixpath.normpath(source.strip())) if isinstance(source, str) else None
    if name != source_name and _mentions(text, name):
        return True  # the user said the new name ("as b.txt") or the folder it goes to ("to backup")
    if name != source_name:
        return False  # a file name nobody said
    parent = posixpath.dirname(path)
    while parent and parent not in ("/", "."):
        if parent.casefold() in text or parent in named_folders or _mentions(text, posixpath.basename(parent)):
            return True  # the source's own name, inside a folder the user named
        parent = posixpath.dirname(parent)
    return False


# Text a plan writes into a file (CONTENT_PARAMETERS). It must come from a task's output (a reference), from words the
# user or the conversation actually contain, or be something the user asked to be composed ("write a poem into poem.txt").
# Anything else is the model making up what the file says: trace 034f5ea2 saved "I have generated a summary" in place of
# the summary that an earlier request produced. The plan becomes a question instead. It holds for every capability that
# keeps text the user will later read back as their OWN data, so invented text there is worse than in a reply (live tiers:
# a note "of the links the search found" written at plan time, before any search ran).
# The correction note when such text should have come from an earlier step: one re-plan with it, then a question.
INVENTED_RESULT_TEXT = "writes text that an earlier step is meant to produce"
_COMPOSE_WORDING = re.compile(r"\b(write|compose|draft|generate|create|make|type|put|add|list|note|jot)\b", re.I)
# Documents a person asks the assistant to AUTHOR (not to report on): their text is the model's own work even when
# earlier steps looked something up ("if mine is older, create a checklist of upgrade steps"), unlike a summary of
# what a step returned, which must come from that step's output.
_AUTHORED_DOCUMENT_WORDING = re.compile(
    r"\b(checklist|template|outline|boilerplate|skeleton|to-?do list|cheat ?sheet|agenda)\b", re.I
)


class PlanValidationError(ValueError):
    """The model's plan broke a rule (unknown capability, wrong parameter, bad reference, unknown device ...).

    A ValueError, so callers that treat any invalid plan as fatal are unchanged; the Planner catches this one type to
    plan again once with the message as feedback."""


class StageFirstSuggested(PlanValidationError):
    """The plan would become a question only because a value can come from a result (PAI-ORCH-034, section 4.5).

    Raised only while the request's strategy offers `plan.continue` and the stage-first attempt has not been made yet:
    the message is the stage-first note for the next planner call, ``question`` the `chat.ask` step the user gets if that
    attempt fails too."""

    def __init__(self, message: str, question: TaskSpec, asked: str) -> None:
        self.question = question
        self.asked = asked  # what the question is about (plan metadata `asked`)
        super().__init__(message)


GUIDES_CONTEXT_KEY = "guides_block"
SITUATION_CONTEXT_KEY = "situation_block"
LESSONS_CONTEXT_KEY = "lessons_block"
NAMES_CONTEXT_KEY = "names_block"


class GuideSource(Protocol):
    """Where the advice for a goal comes from (``pai.skills.guides.GuideSelector`` implements it)."""

    async def block_for(self, user_id: str, goal: str) -> str: ...


_LAST_CAPABILITIES_MAX_SESSIONS = 500
_MIN_DEVICES_TO_CHOOSE = 2  # the ladder only matters when more than one device could do the step
_SHOWN_CACHE_MAX = 64
_SHORT_FOLLOWUP_WORDS = 4


def has_earlier_turns(messages: Sequence[Any], goal: str) -> bool:
    """Whether the chat holds anything besides ``goal`` itself.

    The chat route stores the user's message before planning, so the newest message of a brand-new chat is the request
    being planned: that alone is not a conversation the request could be following up on (ISS-0450)."""
    if not messages:
        return False
    newest = messages[-1]
    is_current = (
        getattr(newest, "role", None) == "user"
        and str(getattr(newest, "content", "") or "").strip() == (goal or "").strip()
    )
    return len(messages) > 1 or not is_current


class DeviceCannotDo(PlanValidationError):
    """The goal names a device that does not offer a capability the plan needs there.

    Not fixed by planning again: the model would move the step to another device and the result would land somewhere
    the user did not ask for. The Planner turns it into a question (`chat.ask`) with the alternatives as options."""

    def __init__(self, task_id: str, device: str, capability: str, alternatives: list[str]) -> None:
        self.device = device
        self.capability = capability
        self.alternatives = alternatives
        names = ", ".join(alternatives) or "none"
        super().__init__(f"Task {task_id}: device {device!r} does not offer {capability}. Devices that do: {names}")

    def question(self) -> str:
        if self.alternatives:
            return (
                f"{self.device} can't do {self.capability} (the plugin that provides it is not installed or enabled "
                f"there). Do it on another device instead, or cancel?"
            )
        return (
            f"{self.device} can't do {self.capability} and none of your devices offers it (the plugin is not "
            f"installed or enabled). Enable it and ask again, or cancel?"
        )


class ClarificationNeeded(ValueError):
    """Planning is blocked on information only the user can give.

    Subclasses ValueError so code that treats any plan-validation failure as fatal still
    works; `GoalDecomposer.decompose` catches it and turns it into a clarifying chat reply.
    """

    def __init__(self, issues: list[ParameterIssue]) -> None:
        self.issues = issues
        super().__init__("; ".join(f"{i.capability}: {i.parameter} {i.reason}" for i in issues))


# Output budget for the plan. Reasoning models (e.g. the free OpenRouter ones) spend most of it on
# hidden reasoning and return null content when it runs out, so this must be generous.
PLANNER_MAX_TOKENS = 6000
PLANNER_ROOM_TOKENS = 2000  # tokens a plan needs to be written; a shrink after PromptTooLarge frees this much


#: TaskSpec.metadata key: the capability's manifest says it asks the user (display only; never read to decide anything).
MANIFEST_ASKS_KEY = "manifest_asks"


_CLOSING = "]} \t\r\n"  # may follow a complete plan: brackets the model closed twice
BROKEN_LINE_EXCERPT_CHARS = 120  # enough to see a `$ref` written inside a string, short enough to stay a hint


def _broken_line_excerpt(text: str, lineno: int, colno: int = 1) -> str:
    """The model's own line the JSON parser stopped at, for the correction note (the position alone does not say what
    is wrong on a long plan). A plan written on ONE line is cut around the place, not after its start. The model wrote
    it, so it is quoted, flattened and cut; empty when there is no such line."""
    lines = text.splitlines()
    if not 1 <= lineno <= len(lines):
        return ""
    start = max(0, colno - 1 - BROKEN_LINE_EXCERPT_CHARS * 2 // 3) if len(lines[lineno - 1]) > BROKEN_LINE_EXCERPT_CHARS else 0
    line = " ".join(lines[lineno - 1][start:].split())[:BROKEN_LINE_EXCERPT_CHARS]
    return f": {line!r}" if line else ""


def _inline_ref_hint(text: str, lineno: int) -> str:
    """When the broken line holds a `$ref` inside a longer string (the usual cause on long fan-out plans: four results
    written into one text), say what to do instead. Nothing is rewritten: the model must plan it again."""
    lines = text.splitlines()
    if not 1 <= lineno <= len(lines) or '"$ref"' not in lines[lineno - 1]:
        return ""
    return (
        " To put several results into one text, give each value to its own step or parameter, or turn a list result "
        "into text with text.render_list; never write a reference inside a sentence."
    )


def planner_route(context: Mapping[str, Any], *, correcting: bool = False) -> LLMRouteName:
    """Which planner route a decompose call uses, from the context the caller set: a recovery replan, one outline step
    (hierarchical), a later stage (staged planning), a correction after the checker refused a plan, or a first plan."""
    if context.get("recovery"):
        return LLMRouteName.PLANNER_RECOVERY
    if context.get(EXPAND_CONTEXT_KEY):
        return LLMRouteName.PLANNER_EXPAND
    if context.get("stage_results"):
        return LLMRouteName.PLANNER_NEXT_STAGE
    if correcting or context.get("plan_feedback"):
        return LLMRouteName.PLANNER_CORRECTION
    return LLMRouteName.PLANNER


def literal_parameter_problem(
    capability: str, parameters: dict[str, Any], schema: dict[str, Any], *, given: Collection[str] = ()
) -> str | None:
    """Why these written-out parameters do not fit a capability's schema (None = they do).

    ``given``: parameters that will have a value later (a reference, a placeholder); they count as present."""
    try:
        fitted_parameters(capability, parameters, schema, given=given)
    except ValueError as exc:
        return str(exc)
    return None


def _reads_for_nothing(tasks: list[TaskSpec], task: TaskSpec) -> bool:
    """Whether a script looked something up before ``task`` and no step uses it.

    Written out, the steps of a script are not linked, so this is the sign that the text should have come from there."""
    used = {name for other in tasks if other.script for name in (*other.script.reads, *other.script.decided_by)}
    earlier = tasks[: [other.id for other in tasks].index(task.id)]
    return any(
        other.id not in used and effect_of(other.capability or "", other.parameters) is CapabilityEffect.READS
        for other in earlier
    )


def made_up_text(tasks: list[TaskSpec], goal: str, history: str) -> list[ParameterIssue]:
    """Steps that save a text which neither a step returned nor the user said or asked to be written."""
    return GoalDecomposer._ungrounded_content(tasks, goal, history)


def fitted_parameters(
    capability: str, parameters: dict[str, Any], schema: dict[str, Any], *, given: Collection[str] = ()
) -> dict[str, Any]:
    """The parameters with the types the schema asks for (``"5"`` becomes 5). ``ValueError`` when they do not fit it.

    ``given``: parameters that are there and not looked at here."""
    rest = GoalDecomposer._schema_without(schema, set(given))
    fitted = GoalDecomposer._coerce_params(parameters, rest)
    GoalDecomposer._validate_params(capability, fitted, rest)
    return fitted


def checked_task(
    task_id: str,
    title: str,
    capability: str,
    parameters: dict[str, Any],
    inputs: PlanningInputs,
    *,
    later: frozenset[str],
    device: str | None,
    goal: str,
) -> TaskSpec:
    """One step of a plan that was not written as JSON, through the checks of a JSON plan.

    ``later``: parameters that get their value while the plan runs; they are neither checked nor part of the task.
    Raises ``ValueError`` (``ClarificationNeeded`` for what only the user can say)."""
    entry = inputs.capabilities[capability]
    schema = GoalDecomposer._schema_without(entry.get("parameters") or {}, set(later))
    raw = {"id": task_id, "name": title, "capability": capability, "parameters": parameters, "device": device}
    available = {capability: {**entry, "parameters": schema}}
    return GoalDecomposer._normalize_tasks(
        [raw], available, devices=inputs.devices, folders=inputs.folders, goal=goal
    )[0]


def unnamed_targets(
    tasks: list[TaskSpec], *, said: str, goal: str, found: str, folders: Mapping[str, DeviceFolders]
) -> list[ParameterIssue]:
    """Files these steps would delete, move, overwrite or send although nobody named them.

    ``said``: the goal and the conversation; ``found``: what else may name a file to send."""
    return GoalDecomposer._ungrounded_destructive(tasks, said, folders, goal, found=found)


class GoalDecomposer(Lifecycle):

    #: The user's guides that fit a goal (pai.skills.guides); wired by app_context. None = none are shown.
    guides: GuideSource | None = None
    situation: SituationBlock | None = None  # what is running now (PAI-MEM-013); wired by app_context
    lessons: RepairLessons | None = None  # what repaired a step before (PAI-MEM-014); wired by app_context
    names: KnownNames | None = None  # what the user calls things (PAI-MEM-014 R4); wired by app_context
    #: Set by the orchestrator (orchestration.task_foreach, with task_references): a step may run once per item of an
    #: earlier step's list (planning/foreach.py). Off: a plan with `foreach` is rejected. Caps set by the app context.
    task_foreach = False
    #: Set by the orchestrator (orchestration.compact_tool_text): show the tools in their short form (tool_text.py).
    compact_tool_text = False
    #: Set by the orchestrator (orchestration.tool_search_*): search the tools that were not shown (tool_search.py).
    tool_search = ToolSearchSettings()
    foreach_limits = ForeachLimits()

    def __init__(
        self,
        llm: LLMRouter,
        capability_router: CapabilityRouter,
        memory_manager: MemoryManager,
        chat_repo: ChatRepository,
        prompt_registry: PromptRegistry,
        prompt_tracker: PromptVersionTracker,
        prompt_guard: PromptGuard,
        max_tokens: int = PLANNER_MAX_TOKENS,
    ) -> None:
        self.max_tokens = max_tokens
        self.llm = llm
        self.capability_router = capability_router
        self.memory_manager = memory_manager
        self.chat_repo = chat_repo
        self.prompts = prompt_registry
        self.prompt_tracker = prompt_tracker
        self.prompt_guard = prompt_guard
        # Set by the orchestrator from config (orchestration.capability_retrieval); see planning/capability_select.py.
        self.capability_retrieval = False
        # Set by the orchestrator from config (orchestrator.constrain_capability_ids): the planner's JSON answer must
        # name one of the capability ids it was shown (constrained decoding, only where the provider supports it).
        self.constrain_capability_ids = False
        self._shown_cache: dict[Any, Any] = {}  # (user, session, goal) -> ids shown, for the widened re-plan
        self.capability_retriever = CapabilityRetriever()  # who chooses, in which order
        # Set by the orchestrator from config (orchestrator.task_references): the planner may pass one task's
        # output to a later task (planning/references.py). Off: a plan containing a reference is rejected.
        self.task_references = False
        # (user_id, device_id, plugin_id) -> that device's folders (allowed roots, reports); wired by app_context. None = the
        # planner is shown no folders and a path is not checked while planning (the run-time check still applies).
        self.folder_facts: Callable[[str, str, str], Awaitable[DeviceFolders | None]] | None = None
        # Set by the orchestrator from config (orchestrator.staged_planning): the planner may end a plan with
        # `plan.continue` (planning/staging.py). Off: that capability is neither shown nor accepted.
        self.staged_planning = False
        # Capabilities each session's last plan used (bounded, in memory): the planner keeps showing them on a
        # follow-up ("do that again"), whose words say nothing about what to use.
        self._last_capabilities: OrderedDict[str, list[str]] = OrderedDict()

    def forget_session(self, session_id: str) -> None:
        """Drop what is kept per chat (the chat was deleted)."""
        self._last_capabilities.pop(session_id, None)
        for key in [k for k in self._shown_cache if isinstance(k, tuple) and session_id in k]:
            del self._shown_cache[key]

    async def initialize(self) -> None:
        logger.info("GoalDecomposer initialized")

        for prompt_id in ["planning.goal_decomposition", "chat.reply"]:
            # Catch a variable the template uses but the meta does not declare now, not at 3am when the first user
            # runs a goal (`loop`, Jinja's own, needs no declaration).
            current = self.prompts.current_version(prompt_id)
            undeclared = self.prompts.undeclared_variables(prompt_id, version=current)
            if undeclared:
                raise RuntimeError(f"{prompt_id}@{current} references undeclared variables: {undeclared}")

    async def shutdown(self) -> None:
        logger.info("GoalDecomposer shutdown complete")

    def is_initialized(self) -> bool:
        return True

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def decompose(
        self,
        goal: str,
        context: dict[str, Any] | None = None,
        *,
        _show_all: bool = False,
        _extra: Sequence[str] = (),
    ) -> list[TaskSpec]:
        """The steps for a goal. Raises ``PlanValidationError`` with what is wrong with the model's plan.

        ``_show_all`` shows every tool; ``_extra`` are tools the last plan used without having been shown them."""
        context = context or {}
        async with get_tracer().span(
            "decomposer.decompose",
            goal=goal[:200],
        ) as span:
            if not context.get("user_id"):
                span.set_error("missing user_id")
                raise ValueError("GoalDecomposer.decompose() requires context['user_id']")
            inputs = await self.collect_inputs(goal, context, span, show_all=_show_all, missed=_extra)
            return await self._write_plan(goal, inputs, context, span)

    async def collect_inputs(
        self, goal: str, context: Mapping[str, Any], span: Any, *, show_all: bool = False, missed: Sequence[str] = ()
    ) -> PlanningInputs:
        """What the planning model may know for ``goal``. The same for every way a plan is written.

        ``show_all`` and ``missed`` are those of ``decompose``; ``span`` is the open planning span (a pai_trace span)."""
        tracer = get_tracer()
        user_id = context["user_id"]
        session_id = context.get("session_id")

        # 1. Capabilities (unchanged)
        t0 = time.perf_counter()
        router_caps = await self.capability_router.describe_capabilities_with_schema(
            user_id,
        )
        span.set_attribute(
            "capability_lookup_ms",
            round((time.perf_counter() - t0) * 1000, 1),
        )

        capabilities: dict[str, dict[str, Any]] = dict(router_caps)
        capabilities[CHAT_CAPABILITY_ID] = dict(_CHAT_CAPABILITY_SPEC)
        capabilities[CHAT_ASK_CAPABILITY_ID] = dict(_CHAT_ASK_CAPABILITY_SPEC)
        # Developer filter (admin Plugin Lab, PAI-PLG-014): plan with ONLY these capabilities (chat.* stays). The
        # restricted set is also what the plan is validated against, so a plan naming anything else is rejected and
        # re-planned like any unknown capability. Only ever narrows what the planner may use.
        only = context.get("only_capabilities")
        if only:
            keep = {str(c) for c in only} | {CHAT_CAPABILITY_ID, CHAT_ASK_CAPABILITY_ID}
            capabilities = {cid: spec for cid, spec in capabilities.items() if cid in keep}
            span.set_attribute("only_capabilities", sorted(keep))
        # `plan.continue` exists only while staged planning is on, and not in the last allowed stage.
        # The orchestrator states the request's strategy in the context (PAI-ORCH-031); without it (a direct caller)
        # the decomposer's own flag decides, as before.
        offer_continue = continue_offered(context, self.staged_planning)
        if not offer_continue:
            capabilities.pop(CONTINUE_CAPABILITY_ID, None)
        devices = await self._online_devices(user_id)
        offline = await self._offline_devices(user_id, {d["id"] for d in devices})
        offers: dict[str, set[Any]] = {}
        for cap_id, entry in router_caps.items():
            for target in entry.get("targets") or []:
                if target.get("device_id") not in (None, "self", "server"):
                    offers.setdefault(target["device_id"], set()).add(cap_id.split(".")[0])
        for d in devices:
            d["offers"] = ", ".join(sorted(offers.get(d["id"], ())))
        span.set_attribute("devices", [d["name"] for d in devices])
        folder_map = await self._folder_map(user_id, devices, capabilities, router_caps)
        span.set_attribute("folder_devices", sorted(folder_map))

        # 2. Chat history for this session
        #
        # Pulls the last N turns. The decomposer needs this even on
        # non-retry turns — "what did you just do?" requires knowing
        # the previous turn, and a follow-up like "and another one"
        # needs to know what was just produced.
        history_block = ""
        earlier_turns = False  # is there anything in the history besides the request being planned?
        if self.chat_repo is not None and session_id:
            try:
                msgs = await self.chat_repo.recent_messages(
                    session_id,
                    user_id=user_id,
                    limit=HISTORY_WINDOW,
                )
                earlier_turns = has_earlier_turns(msgs, goal)
                if msgs:
                    history_block = "\n".join(
                        f"{getattr(m, 'role', 'unknown')}: {str(getattr(m, 'content', '') or '')[:300]}"
                        for m in msgs
                    )
                    span.set_attribute(
                        "history_message_count",
                        len(msgs),
                    )
            except Exception as exc:  # noqa: BLE001 - history is optional; the plan works without it
                logger.warning(
                    "GoalDecomposer: failed to fetch history: {}",
                    exc,
                )

        # The running summary of the turns older than those (PAI-MEM-008; "" while the feature is off): data, it goes
        # into the history block ahead of the recent messages and is guarded with it.
        summary_text = ""
        summarizer = getattr(self, "session_summarizer", None)
        if summarizer is not None:
            summary_text = await summarizer.summary_for(user_id, session_id)
            if summary_text:
                span.set_attribute("history_summary_tokens", estimate_tokens(summary_text))

        # 3. Memory — ALWAYS includes session and failures.
        #
        # Rationale:
        #   • include_session=True: a non-retry follow-up like
        #     "navigate to that url" needs the previous turn to
        #     resolve "that url". Excluding the session on non-retry
        #     was the root cause of the decomposer going blind.
        #
        #   • include_failed=True: a previous *failed* attempt is
        #     still useful context — the URL/parameters it tried are
        #     what the user is asking to retry. The stale-claim filter
        #     (_is_stale_given_capabilities) already protects against
        #     "I can't do X" poison; the failed-attempt filter was
        #     hiding legitimate context.
        #
        # The `include_failed` knob on the memory manager was designed
        # for _chat_reply (where surfacing a failure as a reply would
        # mislead the user). For the decomposer the semantics are
        # different — it's planning, not replying, so failures are
        # input signal, not output noise.
        memory_block = ""
        if self.memory_manager is not None:
            memory_block = await self.memory_manager.recall_for_prompt(
                goal,
                user_id=user_id,
                limit=5,
                session_id=session_id,
                exclude_session=False,  # ← always include
                current_capabilities=set(capabilities.keys()),
                include_failed=True,  # ← always include
            )
        memory_block = memory_block[:2000]
        guides = await self.guides.block_for(user_id, goal) if self.guides is not None else ""

        span.set_attribute("capability_count", len(capabilities))
        # A replan repeats the same list (trace 6faad075: 1832 bytes): written once, the repeat points back.
        set_attribute_once(span, "capabilities", sorted(capabilities.keys()))
        span.set_attribute(
            "tool_capability_count",
            len(router_caps),
        )
        span.set_attribute("memory_block_len", len(memory_block))
        span.set_attribute("history_block_len", len(history_block))

        logger.info(
            "GoalDecomposer: user={} session={}{} tool capabilities + chat; available={}",
            user_id,
            session_id,
            len(router_caps),
            sorted(capabilities.keys()),
        )

        is_retry = _looks_like_retry(goal or "")
        span.set_attribute("is_retry", is_retry)

        # Capability retrieval: show the planner only what fits the request. Validation below still uses
        # the FULL set, so a plan that names a capability we did not show is detected and re-planned.
        shown = capabilities
        chosen_tools: list[str] = []  # what retrieval picked for this request (false_refusal)
        minimal_shown: dict[str, Any] | None = None  # a widened re-plan can fall back to this (PAI-MEM-007)
        cache_key = self._shown_key(goal, context)
        retrieval_goal = cache_key[-1]
        previous = self._shown_cache.get(cache_key)
        named = [*missed, *named_in(context.get("plan_feedback") or (), capabilities)]
        if (
            self.capability_retrieval
            and not show_all
            and not is_retry
            and previous is not None
            and (named or context.get("plan_feedback"))
        ):
            # A re-plan of the same goal: keep what was shown and add only the families the miss or the
            # feedback named. No second model call to choose again.
            shown = widen({c: capabilities[c] for c in previous if c in capabilities}, capabilities, named)
            shown = self._with_rule_tools(shown, capabilities, offer_continue)
            minimal_shown = {c: capabilities[c] for c in [*previous, *named] if c in capabilities}
            self._store_shown(cache_key, shown)
            span.set_attribute("retrieval_widened", sorted(named))
            span.set_attribute("retrieval", "widened")
            span.set_attribute("retrieval_shown", len(shown))
            span.set_attribute("retrieval_of", len(capabilities))
            self._record_retrieval_savings(span, capabilities, shown, by="none", select_ms=0.0, reason="widened")
        elif self.capability_retrieval and not show_all and not is_retry:
            select_t0 = time.perf_counter()
            sticky = list(context.get("last_capabilities") or self._last_capabilities.get(session_id or "", ()))
            follow_up = (
                bool(earlier_turns or summary_text) and len(retrieval_goal.split()) < _SHORT_FOLLOWUP_WORDS
            )
            # One span for the whole choice; the model calls (families, tools of a family) are its children.
            async with tracer.span(
                "capability_selector.select",
                mode=self.capability_retriever.mode,
                total=len(capabilities),
                sticky=sticky,
                goal=(goal or "")[:200],
            ) as sel_span:
                choice = await self.capability_retriever.choose(
                    retrieval_goal,
                    capabilities,
                    history=history_block,
                    sticky=sticky,
                    depends_on_history=follow_up,
                )
                selection, by = choice.selection, choice.by
                for note, value in choice.notes.items():
                    sel_span.set_attribute(note, value)
                sel_span.set_attribute("steps", [step.trace() for step in choice.steps])
                sel_span.set_attribute("always_offered", [prefix.rstrip(".") for prefix in ALWAYS_PREFIXES])
                if "fallback_from" in choice.notes:
                    span.set_attribute("retrieval_fallback_from", choice.notes["fallback_from"])
                sel_span.set_attribute("by", by)
                sel_span.set_attribute("reason", selection.reason)
                sel_span.set_attribute("confident", selection.confident)
                sel_span.set_attribute("selected", len(selection.ids))
            span.set_attribute("retrieval_sticky", sticky)
            # A short follow-up ("and another one") means what the history says, not what it spells. With the
            # last plan's capabilities kept, that is covered; without them, show everything. Only for a KEYWORD
            # match, which never sees the history: the model selector read it before it chose (ISS-0450).
            if by is Chooser.KEYWORDS and selection.confident and follow_up and not sticky:
                selection = type(selection)(sorted(capabilities), False, "short_followup")
            shown = restrict(capabilities, selection)
            if selection.confident:
                chosen_tools = chosen_for_request(selection.ids, sticky)
                shown = self._with_rule_tools(shown, capabilities, offer_continue)
                self._store_shown(cache_key, shown)
            span.set_attribute("retrieval", selection.reason)
            span.set_attribute("retrieval_shown", len(shown))
            span.set_attribute("retrieval_of", len(capabilities))
            self._record_retrieval_savings(
                span, capabilities, shown, by=by, select_ms=(time.perf_counter() - select_t0) * 1000
            )
        elif self.capability_retrieval:
            # retry or the re-plan after a miss: the full list is shown, nothing saved (visible in the trace)
            self._record_retrieval_savings(
                span,
                capabilities,
                capabilities,
                by="none",
                select_ms=0.0,
                reason="full_replan" if show_all else "retry",
            )
        if offer_continue and shown is not capabilities and CONTINUE_CAPABILITY_ID in capabilities:
            shown = {**shown, CONTINUE_CAPABILITY_ID: capabilities[CONTINUE_CAPABILITY_ID]}  # never filtered out

        user_tz = context.get("timezone") or (context.get("user_preferences") or {}).get("timezone") or "UTC"
        span.set_attribute("user_timezone", user_tz)

        return PlanningInputs(
            capabilities=capabilities,
            shown=shown,
            minimal_shown=minimal_shown,
            chosen_tools=chosen_tools,
            missed=list(missed),
            devices=devices,
            offline_devices=offline,
            folders=folder_map,
            history=history_block,
            summary=summary_text,
            memory=memory_block,
            guides=guides,
            repair_hints=await self._repair_hints(user_id, shown),
            known_names=await self._known_names(user_id, goal, shown),
            situation=await self.situation.block_for(
                user_id, goal, chosen_tools, timezone=user_tz, request_id=context.get("request_id")
            )
            if self.situation is not None
            else "",
            timezone=user_tz,
            is_retry=is_retry,
            offer_continue=offer_continue,
        )

    async def search_tools(
        self,
        words: str,
        capabilities: Mapping[str, dict[str, Any]],
        shown: Collection[str],
        asked_by: SearchAskedBy,
        span: Any,
    ) -> list[str]:
        """The hidden tools that fit ``words`` (``tool_search``), written to the planning span (a pai_trace span)."""
        started = time.perf_counter()
        found = await search_hidden(
            words, capabilities, shown, index=self.capability_retriever.index, limit=self.tool_search.limit
        )
        span.set_attribute("tool_search_by", asked_by.value)
        span.set_attribute("tool_search_found", found)
        span.set_attribute("tool_search_of", len(set(capabilities) - set(shown)))
        span.set_attribute("tool_search_ms", round((time.perf_counter() - started) * 1000, 1))
        return found

    async def _repair_hints(self, user_id: str | None, shown: Mapping[str, Any]) -> list[RepairLesson]:
        """What repaired a step of these tools before. A hint only: a failure to read it never stops a plan."""
        if self.lessons is None or not user_id:
            return []
        try:
            return await self.lessons.hints(user_id, shown)
        except Exception as exc:  # noqa: BLE001 - see the docstring
            logger.warning("repair lessons could not be read: {}", exc)
            return []

    async def _known_names(self, user_id: str | None, goal: str, shown: Mapping[str, Any]) -> list[KnownName]:
        """The confirmed names this goal uses. A hint only, like the lessons."""
        if self.names is None or not user_id:
            return []
        try:
            return await self.names.hints(user_id, goal, shown)
        except Exception as exc:  # noqa: BLE001 - see _repair_hints
            logger.warning("known names could not be read: {}", exc)
            return []

    @staticmethod
    def _shown_key(goal: str, context: Mapping[str, Any]) -> tuple[Any, Any, str]:
        """What the tools shown for a goal are kept under, for a second plan of the same goal.

        The last part is what capability retrieval looks at: the goal, or ONE outline step of it (hierarchical
        strategy), so the planner is shown only the capabilities that fit that step."""
        return context.get("user_id"), context.get("session_id"), str(context.get(EXPAND_CONTEXT_KEY) or goal or "")

    async def _write_plan(self, goal: str, inputs: PlanningInputs, context: dict[str, Any], span: Any) -> list[TaskSpec]:
        """Let the model write the plan as JSON, and check it."""
        user_id, session_id = context["user_id"], context.get("session_id")
        capabilities, shown, minimal_shown = inputs.capabilities, inputs.shown, inputs.minimal_shown
        devices, offline, folder_map = inputs.devices, inputs.offline_devices, inputs.folders
        history_block, summary_text, memory_block = inputs.history, inputs.summary, inputs.memory
        is_retry, offer_continue, user_tz = inputs.is_retry, inputs.offer_continue, inputs.timezone
        folders_text = render_folders_block(list(folder_map.values())) if folder_map else ""
        asks = int(context.get(TOOL_ASKS_KEY) or 0)
        may_ask = self.tool_search.by_planner and asks < self.tool_search.max_asks
        context = {**context, HIDDEN_FAMILIES_KEY: hidden_family_names(capabilities, shown) if may_ask else []}
        may_ask = may_ask and bool(context[HIDDEN_FAMILIES_KEY])
        if self.guides is not None:
            context = {**context, GUIDES_CONTEXT_KEY: inputs.guides}
        if inputs.situation:
            context = {**context, SITUATION_CONTEXT_KEY: inputs.situation}
        if inputs.known_names:
            context = {**context, NAMES_CONTEXT_KEY: render_names(inputs.known_names, device_names(inputs.devices))}
        if inputs.repair_hints:
            context = {**context, LESSONS_CONTEXT_KEY: render_hints(inputs.repair_hints)}

        inspection = self.prompt_guard.inspect_request(
            user_text=goal,
            memory_block=memory_block,
            history_block=compose_history(summary_text, history_block),
            tool_results_block=str(context.get("stage_results") or ""),  # staged planning: data, escaped
            span=span,
        )

        stage_data = str(context.get("stage_results") or "")  # staged planning: kept for any re-render below
        # 4. Build prompt
        t0 = time.perf_counter()

        prompt_parts: dict[str, str] = {}
        prompt, template = self._render_prompt(
            sections=prompt_parts,
            goal=inspection.user_text,  # boundary tokens escaped, like the two blocks below
            context=context,
            capabilities=shown,
            memory_block=inspection.memory_block,
            history_block=inspection.history_block,
            is_retry=is_retry,
            user_tz=user_tz,
            plan_feedback=self._plan_feedback_text(context),
            devices_block=self._devices_block(devices, offline),
            folders_block=folders_text,
            staged_planning=offer_continue,
            stage_results=getattr(inspection, "tool_results_block", "") if context.get("stage_results") else "",
        )
        span.set_attribute("prompt_length", len(prompt))
        prompt_tokens_by_part = prompt_breakdown(prompt, prompt_parts)
        span.set_attribute("prompt_tokens_estimate", prompt_tokens_by_part)
        span.set_attribute(
            "prompt_build_ms",
            round((time.perf_counter() - t0) * 1000, 1),
        )

        # 4b. Track usage (non-blocking, non-fatal)
        await self.prompt_tracker.record(
            template=template, rendered_text=prompt, user_id=user_id, session_id=session_id, span=span
        )

        # 5. LLM call, on the route of the kind of planning this is (design PAI-LLM-011)
        route = planner_route(context, correcting=bool(inputs.missed))
        span.set_attribute("llm_route", str(route))
        try:
            t0 = time.perf_counter()
            budget = self.max_tokens
            try:
                llm_response = await self.llm.generate_request(
                    self._planner_request(prompt, budget, prompt_tokens_by_part, shown, offer_continue, may_ask),
                    route=route,
                )
            except PromptTooLarge as too_big:
                # The prompt cannot fit the model's window (PAI-LLM-009): give up the least valuable text in a fixed
                # order (PAI-MEM-007) and call once more. Still too big after that = the clear error stands.
                def _render(st: dict[str, Any]) -> str:
                    insp = self.prompt_guard.inspect_request(
                        user_text=goal,
                        memory_block=st["memory"],
                        history_block=compose_history(st["summary"], st["history"]),
                        tool_results_block=stage_data,
                        span=span,
                    )
                    return self._render_prompt(
                        goal=insp.user_text,
                        context=context,
                        capabilities=st["shown"],
                        memory_block=insp.memory_block,
                        history_block=insp.history_block,
                        is_retry=is_retry,
                        user_tz=user_tz,
                        plan_feedback=self._plan_feedback_text(context),
                        devices_block=self._devices_block(devices, offline),
                        folders_block=folders_text,
                        staged_planning=offer_continue,
                        stage_results=insp.tool_results_block if stage_data else "",
                    )[0]

                scale = min(1.6, max(0.8, too_big.prompt_tokens / max(1, estimate_tokens(prompt))))
                room = min(budget, PLANNER_ROOM_TOKENS)  # a plan needs room to be written, not just a few tokens
                need = too_big.over_by + max(0, room - too_big.min_output)
                shrunk = shrink(
                    {
                        "shown": shown,
                        "minimal_shown": minimal_shown,
                        "history": history_block,
                        "summary": summary_text,
                        "memory": memory_block,
                    },
                    planner_steps(),
                    _render,
                    need_tokens=need,
                    scale=scale,
                )
                for k, v in cuts_summary(shrunk).items():
                    span.set_attribute(f"shrink_{k}", v)
                logger.warning(
                    "Planner prompt too large for the model window; shrank {} -> {} est. tokens ({})",
                    shrunk.tokens_before,
                    shrunk.tokens_after,
                    [c.step for c in shrunk.cuts],
                )
                if not shrunk.cuts:
                    raise
                shown = shrunk.state["shown"]
                insp = self.prompt_guard.inspect_request(
                    user_text=goal,
                    memory_block=shrunk.state["memory"],
                    history_block=compose_history(shrunk.state["summary"], shrunk.state["history"]),
                    tool_results_block=stage_data,
                    span=span,
                )
                prompt_parts = {}
                prompt, _tmpl = self._render_prompt(
                    sections=prompt_parts,
                    goal=insp.user_text,
                    context=context,
                    capabilities=shown,
                    memory_block=insp.memory_block,
                    history_block=insp.history_block,
                    is_retry=is_retry,
                    user_tz=user_tz,
                    plan_feedback=self._plan_feedback_text(context),
                    devices_block=self._devices_block(devices, offline),
                    folders_block=folders_text,
                    staged_planning=offer_continue,
                    stage_results=insp.tool_results_block if stage_data else "",
                )
                prompt_tokens_by_part = prompt_breakdown(prompt, prompt_parts)
                span.set_attribute("prompt_length", len(prompt))
                llm_response = await self.llm.generate_request(
                    self._planner_request(prompt, budget, prompt_tokens_by_part, shown, offer_continue, may_ask),
                    route=route,
                )
            if (
                llm_response.finish_reason == "length"
                and (llm_response.metadata or {}).get("truncation") == CONTEXT_FULL
            ):
                # The model's context window was full, not its output cap: a bigger max_tokens cannot help.
                span.set_error("llm_context_full")
                raise ContextFull(
                    "The planner prompt filled the model's context window, so the plan was cut off "
                    "(a larger max_tokens does not help). Shorten the request, show fewer capabilities, "
                    "or raise the model server's context length (and llm_context.windows)."
                )
            if llm_response.finish_reason == "length":
                # Reasoning ate the budget: retry once with double before giving up.
                budget *= 2
                logger.warning("Planner output truncated; retrying with max_tokens={}", budget)
                llm_response = await self.llm.generate_request(
                    self._planner_request(prompt, budget, prompt_tokens_by_part, shown, offer_continue, may_ask),
                    route=route,
                )
            span.set_attribute(
                "llm_ms",
                round((time.perf_counter() - t0) * 1000, 1),
            )
            span.set_attribute(
                "finish_reason",
                llm_response.finish_reason,
            )

            # Sanitize the LLM response to remove any sensitive information before logging or further processing.
            sanitized = self.prompt_guard.sanitize_response(
                raw_text=llm_response.content or "",
                span=span,
                request_id=context.get("request_id"),
            )
            response = sanitized.clean_text

            span.set_attribute("response_length", len(response))
            set_attribute_once(span, "response", response)
        except Exception as exc:
            logger.exception("LLM goal decomposition failed: {}", exc)
            span.set_error(f"llm_failed: {exc}")
            raise

        # Truncation guard: if the LLM hit max_tokens, the JSON is
        # almost certainly cut off. Raise a specific error so the
        # operator knows the fix is "increase max_tokens", not
        # "tighten the prompt" (which is the fix for malformed prose).
        if llm_response.finish_reason == "length":
            span.set_error("llm_output_truncated")
            raise ValueError(
                f"Planner LLM response was truncated at max_tokens={budget}. "
                "The plan JSON is incomplete. Either raise max_tokens "
                "or reduce the capability list size."
            )

        wanted = asked_for(response) if may_ask else None
        if wanted is not None:
            found = await self.search_tools(wanted, capabilities, shown, SearchAskedBy.MODEL, span)
            wider = {**shown, **{c: capabilities[c] for c in found}}
            if found and self._shown_key(goal, context) in self._shown_cache:
                self._store_shown(self._shown_key(goal, context), wider)  # a correction keeps what was found
            more = {"shown": wider, "chosen_tools": [*inputs.chosen_tools, *found]}
            return await self._write_plan(
                goal,
                inputs.model_copy(update=more),
                {**context, TOOL_ASKS_KEY: asks + 1, TOOLS_FOUND_KEY: found_note(found)},
                span,
            )

        # 6. Parse (do NOT fall back on retry —
        #    a failed retry should surface the real plan failure, not
        #    be masked by a chat.reply)
        try:
            raw_tasks = self._parse_response(response)
            span.set_attribute("raw_task_count", len(raw_tasks))

            tasks = self._normalize_tasks(
                raw_tasks,
                capabilities,
                allow_references=self.task_references,
                allow_foreach=self.task_references and self.task_foreach,
                foreach_max_per_plan=self.foreach_limits.max_per_plan,
                devices=devices,
                default_device=device_named_by_name(goal, devices) or device_named_in(goal, devices),
                requester_device=(context.get("source_device_id") or context.get("device_id")),
                kind_devices=devices_of_kind_named(goal, devices),
                prior_tasks=context.get("prior_tasks") or None,
                folders=folder_map,
                goal=goal,
            )
            schedule_fix = schedule_note(
                tasks,
                goal=goal,
                history=history_block,
                now=datetime.now(UTC),
                tz_name=user_tz,
                told=[str(f) for f in context.get("plan_feedback") or ()],
            )
            if schedule_fix:
                raise PlanValidationError(schedule_fix)
            attached = attachment_names_block(context.get(ATTACHMENTS_CONTEXT_KEY))
            ungrounded = self._ungrounded_destructive(
                tasks,
                f"{goal}\n{history_block}",
                folder_map,
                goal,
                found=f"{memory_block}\n{attached}\n{context.get('stage_results') or ''}",
            ) or self._ungrounded_content(tasks, goal, history_block)
            if ungrounded:
                span.set_attribute("ungrounded_destructive", [(i.capability, i.parameter) for i in ungrounded])
                feedback = context.get("plan_feedback") or ()
                told = any(INVENTED_RESULT_TEXT in str(f) for f in feedback)
                from_results = all(i.from_results for i in ungrounded)
                if from_results and not told:
                    raise PlanValidationError(self._invented_result_feedback(ungrounded[0], tasks, capabilities))
                if from_results and offer_continue and not tried_stage_first(feedback):
                    # Corrected once and still written by the model: run the steps that produce it first, then
                    # plan the save from what they returned (section 4.5), before asking the user.
                    first = ungrounded[0]
                    raise StageFirstSuggested(
                        stage_first_feedback(f"the `{first.parameter}` of {first.task_id} ({first.capability})"),
                        self._clarification_task(ungrounded),
                        "content",
                    )
                return [self._clarification_task(ungrounded)]
            unseen = missing_from((t.capability for t in tasks), shown)
            if unseen:
                # The plan used something the planner was not shown its schema for: plan again with all.
                logger.info("Capability retrieval missed {}; re-planning with their families added", unseen)
                span.set_attribute("retrieval_missed", unseen)
                # first miss: add the missed families; missing again after that: the full list
                return await self.decompose(goal, context, _show_all=bool(inputs.missed), _extra=unseen)
            span.set_attribute("task_count", len(tasks))
            span.set_attribute("task_ids", [t.id for t in tasks])
            span.set_attribute(
                "capabilities_used",
                sorted({t.capability for t in tasks if t.capability is not None}),
            )
            # Only a first plan: a correction, a later stage or an outline step that says "I can't" is believed.
            first_plan = not any(context.get(k) for k in ("plan_feedback", "stage_results", "recovery", EXPAND_CONTEXT_KEY))
            if first_plan and is_refusal(tasks):
                hidden_fit: list[str] = []
                if self.tool_search.on_refusal:
                    hidden_fit = await self.search_tools(goal, capabilities, shown, SearchAskedBy.CODE, span)
                if doubt := refusal_feedback(tasks, inputs.chosen_tools, hidden_fit):
                    span.set_attribute("refusal_checked", [*inputs.chosen_tools, *hidden_fit])
                    raise PlanValidationError(doubt)
            if tasks:
                self._shown_cache.pop(self._shown_key(goal, context), None)
                self._remember_capabilities(context.get("session_id"), tasks)
                return tasks
            logger.warning(
                "LLM returned an empty plan for goal={!r}; using fallback",
                goal,
            )
            span.set_attribute("used_fallback", True)
        except ClarificationNeeded as exc:
            logger.info("Planner needs clarification: {}", exc)
            span.set_attribute("clarification", True)
            return [self._clarification_task(exc.issues)]
        except ValueError as exc:
            logger.error("Plan validation failed: {}", exc)
            span.set_error(f"validation_failed: {exc}")
            if isinstance(exc, PlanValidationError):
                raise
            raise PlanValidationError(str(exc)) from exc

        # 7. Fallback
        fallback_tasks = self._fallback_decompose(goal, context, capabilities, is_retry=is_retry)
        span.set_attribute("fallback_task_count", len(fallback_tasks))
        return fallback_tasks

    async def fixed_task(
        self,
        capability: str,
        parameters: dict[str, Any],
        context: dict[str, Any],
        *,
        title: str,
        device: str | None = None,
    ) -> TaskSpec:
        """One task on its own (a skill's fixed step, a look while exploring), through the same checks as a planned one:
        no model. ``device``: the name or id of the device it has to run on.

        Raises ``ValueError`` in plain words when the capability is not offered now or the parameters do not fit."""
        user_id = str(context["user_id"])
        offered = await self.capability_router.describe_capabilities_with_schema(user_id)
        if capability not in offered:
            raise ValueError(f"{capability} is not available right now: it is switched off or its device is offline")
        devices = await self._online_devices(user_id)
        try:
            tasks = self._normalize_tasks(
                [
                    {
                        "id": "task_1",
                        "name": title,
                        "capability": capability,
                        "parameters": parameters,
                        **({"device": device} if device else {}),
                    }
                ],
                offered,
                allow_references=self.task_references,
                devices=devices,
                requester_device=(context.get("source_device_id") or context.get("device_id")),
                prior_tasks=context.get("prior_tasks") or None,
                folders=await self._folder_map(user_id, devices, {capability: offered[capability]}, offered),
            )
        except ClarificationNeeded as exc:
            raise ValueError(" ".join(issue.question() for issue in exc.issues)) from exc
        return tasks[0]

    def _remember_capabilities(self, session_id: str | None, tasks: list[TaskSpec]) -> None:
        used = sorted({t.capability for t in tasks if t.capability and t.capability != CHAT_CAPABILITY_ID})
        if not session_id or not used:
            return
        self._last_capabilities[session_id] = used
        self._last_capabilities.move_to_end(session_id)
        while len(self._last_capabilities) > _LAST_CAPABILITIES_MAX_SESSIONS:
            self._last_capabilities.popitem(last=False)

    # ------------------------------------------------------------------
    # Prompt building
    # ------------------------------------------------------------------

    async def _online_devices(self, user_id: str | None) -> list[dict[str, str]]:
        """The user's online devices as ``{id, name, type}``, for naming a device in a plan. Empty when unknown."""
        dm = getattr(self.capability_router, "device_manager", None)
        if dm is None or not user_id:
            return []
        try:
            from pai.devices.models import DeviceStatus

            devices = await dm.list_devices(user_id)
            out = []
            for d in devices:
                if getattr(d, "status", None) != DeviceStatus.ONLINE:
                    continue
                # "online" also covers a device that only keeps sending HTTP heartbeats (a browser tab): it has no live
                # connection to run a task on, and the plan would fail there (trace 194f5523 listed "Chrome on Linux").
                if not await self._has_live_connection(dm, d.id):
                    continue
                out.append(
                    {
                        "id": str(d.id),
                        "name": str(getattr(d, "name", "") or d.id),
                        "type": str(getattr(d, "device_type", "") or ""),
                    }
                )
            return out
        except Exception as exc:  # noqa: BLE001 - the plan still works without device names
            logger.warning("GoalDecomposer: could not list devices: {}", exc)
            return []

    @staticmethod
    async def _has_live_connection(dm: Any, device_id: Any) -> bool:
        """True when the device has a live connection; True too when that cannot be asked (keep the old behaviour)."""
        check = getattr(dm, "is_connected", None)
        if check is None:
            return True
        try:
            return bool(await check(str(device_id)))
        except Exception as exc:  # noqa: BLE001 - cannot be asked: keep the old behaviour
            logger.debug("GoalDecomposer: connection check failed for {}: {}", device_id, exc)
            return True

    async def _offline_devices(self, user_id: str | None, online_ids: set[str]) -> list[dict[str, str]]:
        """The user's registered devices that are NOT online with a live connection (name, kind), browser tabs left out.
        Shown to the planner so "notify my phone" with the phone offline is told as it is, never a guess."""
        dm = getattr(self.capability_router, "device_manager", None)
        if dm is None or not user_id:
            return []
        try:
            out = []
            for d in await dm.list_devices(user_id):
                if str(d.id) in online_ids or str(getattr(d, "platform", "") or "").lower() == "web":
                    continue
                out.append(
                    {
                        "id": str(d.id),
                        "name": str(getattr(d, "name", "") or d.id),
                        "type": str(getattr(d, "device_type", "") or ""),
                    }
                )
            return out
        except Exception as exc:  # noqa: BLE001 - only a hint for the planner
            logger.warning("GoalDecomposer: could not list offline devices: {}", exc)
            return []

    @staticmethod
    def _devices_block(devices: list[dict[str, str]], offline: list[dict[str, str]] | None = None) -> str:
        """One line per device. Names are the user's own text: single line, clipped, boundary tokens escaped. Offline
        devices are listed too (marked: they cannot run anything), then which kinds have no online device at all."""
        from pai.security.guards.llm_guard import BOUNDARY_ESCAPE_RE, BOUNDARY_REPLACEMENT

        def clean(value: str, limit: int) -> str:
            return BOUNDARY_ESCAPE_RE.sub(BOUNDARY_REPLACEMENT, " ".join(str(value).split())[:limit])

        lines = []
        for d in devices[:20]:
            line = f"- {clean(d['name'], 60)} ({clean(d['type'], 20) or 'device'})"
            if d.get("offers"):
                line += f" offers: {clean(d['offers'], 200)}"  # capability families, e.g. "browser, files"
            lines.append(line)
        for d in (offline or [])[:10]:
            lines.append(f"- {clean(d['name'], 60)} ({clean(d['type'], 20) or 'device'}) OFFLINE: cannot run tasks now")
        online_types = {(d.get("type") or "").lower() for d in devices}
        absent = [
            label
            for label, types in (
                ("phone", KINDS["phone"]),
                ("tablet", frozenset({"tablet"})),
                ("computer (desktop/laptop)", KINDS["desktop"]),
                ("server", KINDS["server"]),
            )
            if not online_types & types
        ]
        if absent and devices:
            lines.append("No device of these kinds is online: " + ", ".join(absent) + ".")
        return "\n".join(lines)

    @staticmethod
    def _device_for_data(
        entry: dict[str, Any],
        devices: list[dict[str, str]],
        requester_device: str | None,
        kind_devices: list[str] | None,
    ) -> DeviceChoice | NeedsDeviceChoice | None:
        """The device ladder for a step with a path parameter, over the online devices that offer the capability.

        ``None`` when there is nothing to decide (fewer than two devices offer it: the router's single answer stands).
        When the goal named a kind with several matches ("on my laptop", two laptops) only those are offered and the
        requester does not decide: the user picks. A request from a device that offers it means that device."""
        offering = {t.get("device_id") for t in entry.get("targets") or []}
        candidates = [DeviceCandidate(id=d["id"], name=d["name"]) for d in devices if d["id"] in offering]
        if kind_devices:
            candidates = [c for c in candidates if c.id in kind_devices]
        if len(candidates) < _MIN_DEVICES_TO_CHOOSE:
            return None
        return choose_device(candidates, requester=None if kind_devices else requester_device)

    @staticmethod
    def _resolve_device(
        task_id: str, capability: str, wanted: Any, entry: dict[str, Any], devices: list[dict[str, str]]
    ) -> str | None:
        """The device id a task asked for through its optional ``device`` field, or None to let the system pick.

        Only the user's own online devices can match (exact name, case-insensitive, or id), the device must offer the
        capability, and built-ins (they run on the server) ignore the field. Anything else is a plan error the model
        gets to fix. Never taken from `parameters`."""
        if wanted is None or (isinstance(wanted, str) and not wanted.strip()):
            return None
        if capability.startswith("chat."):
            return None  # a reply is written on the server, never device work (ISS-0248)
        if not isinstance(wanted, str):
            raise ValueError(f"Task {task_id}: 'device' must be a device name from the DEVICES list")
        name = " ".join(wanted.split())
        targets = entry.get("targets") or []
        if targets and all(t.get("device_id") == "self" for t in targets):
            return None  # a built-in: runs on the server, any device is moot
        by_id = [d for d in devices if d["id"] == name]
        by_name = by_id or [d for d in devices if d["name"].casefold() == name.casefold()]
        if not by_name:
            known = ", ".join(sorted(d["name"] for d in devices)) or "none known"
            raise ValueError(f"Task {task_id}: there is no online device named {name!r}. Devices: {known}")
        if len(by_name) > 1:
            raise ValueError(f"Task {task_id}: the device name {name!r} matches more than one device; use its exact id")
        device = by_name[0]
        offering = {t.get("device_id") for t in targets}
        if offering and device["id"] not in offering:
            alternatives = sorted(d["name"] for d in devices if d["id"] in offering)
            raise DeviceCannotDo(task_id, device["name"], capability, alternatives)
        return device["id"]

    async def _folder_map(
        self,
        user_id: str | None,
        devices: list[dict[str, str]],
        capabilities: dict[str, dict[str, Any]],
        router_caps: dict[str, Any],
    ) -> dict[str, DeviceFolders]:
        """device id -> folders, for the devices that offer a capability with a path parameter (at most the online ones).

        Empty when no provider is wired or nothing shown takes a path: the prompt then carries no folder block."""
        if self.folder_facts is None or not user_id:
            return {}
        names = {d["id"]: d["name"] for d in devices}
        pairs: dict[tuple[str, str], None] = {}
        for cap_id, spec in capabilities.items():
            props = ((spec.get("parameters") or {}).get("properties") or {}) if isinstance(spec, dict) else {}
            if not any(k in props for k in PATH_KEYS):
                continue
            for target in (router_caps.get(cap_id) or {}).get("targets") or []:
                device_id, plugin_id = target.get("device_id"), target.get("plugin_id")
                if device_id in names and plugin_id:
                    pairs[(str(device_id), str(plugin_id))] = None
        out: dict[str, DeviceFolders] = {}
        for device_id, plugin_id in pairs:
            try:
                facts = await self.folder_facts(user_id, device_id, plugin_id)
            except Exception as exc:  # noqa: BLE001 - folders are a hint; planning goes on without them
                logger.warning("GoalDecomposer: folders of {} unavailable: {}", device_id, exc)
                continue
            if facts is not None:
                out[device_id] = facts.model_copy(update={"name": names[device_id]})
        return out

    @staticmethod
    def _place_paths(
        task_id: str,
        params: dict[str, Any],
        preferred: str | None,
        entry: dict[str, Any],
        folders: dict[str, DeviceFolders] | None,
    ) -> dict[str, Any]:
        """Resolve the folder names in a step's path parameters when the step's device is known (pinned, or the only one
        offering the capability). A name that cannot be resolved is a plan error the model gets to fix, with the folders
        that exist; a resolved name that is merely not ALLOWED is left for the run-time check (a denial is never planned
        around). Steps whose device is chosen at run time are left alone: the run-time resolution covers them."""
        if not folders:
            return params
        device_id = preferred
        if device_id is None:
            offering = {t.get("device_id") for t in entry.get("targets") or []}
            device_id = next(iter(offering)) if len(offering) == 1 else None
        facts = folders.get(str(device_id)) if device_id else None
        if facts is None:
            return params
        out = dict(params)
        for key in PATH_KEYS:
            value = params.get(key)
            if not isinstance(value, str) or value.startswith("~"):
                continue
            outcome = resolve_path(value, folders=facts.known, allowed_roots=facts.allowed_roots)
            if isinstance(outcome, PathProblem):
                known = render_folders_block([facts])
                raise ValueError(f"Task {task_id}: {key} {value!r}: {outcome.message} Folders on this device: {known}")
            out[key] = outcome.path
        return out

    @staticmethod
    def _plan_feedback_text(context: dict[str, Any]) -> str:
        """Checker issues from the previous attempt (`context["plan_feedback"]`, written by the Planner, never by a
        user), one bullet each, single-line and clipped."""
        issues = context.get("plan_feedback") or []
        if not isinstance(issues, (list, tuple)):
            return ""
        return "\n".join(f"- {' '.join(str(i).split())[:300]}" for i in list(issues)[:5] if i)

    def _render_prompt(
        self,
        *,
        goal: str,
        context: dict[str, Any],
        capabilities: dict[str, dict[str, Any]],
        memory_block: str = "",
        history_block: str = "",
        is_retry: bool = False,
        user_tz: str = "UTC",
        plan_feedback: str = "",
        devices_block: str = "",
        folders_block: str = "",
        staged_planning: bool = False,
        stage_results: str = "",
        sections: dict[str, str] | None = None,
    ) -> tuple[str, PromptTemplate]:
        template = self.prompts.get("planning.goal_decomposition")
        # a refused plan is corrected with every detail in front of the planner
        compact = self.compact_tool_text and not plan_feedback
        capabilities_block = self._tool_text(capabilities, compact=compact)
        if sections is not None:  # the parts inserted verbatim, for the per-part token breakdown
            sections.update(
                {CAPABILITIES: capabilities_block, HISTORY: history_block, MEMORY: memory_block, USER_PROMPT: goal}
            )

        now = datetime.now(UTC)
        rendered = template.render(
            goal=goal,
            capabilities_block=capabilities_block,
            memory_block=memory_block,
            history_block=history_block,
            is_retry=is_retry,
            user_tz=user_tz,
            current_time=now.isoformat(),
            local_time=local_time_text(now, user_tz),
            chat_capability_id=CHAT_CAPABILITY_ID,
            chat_ask_capability_id=CHAT_ASK_CAPABILITY_ID,
            task_references=self.task_references,
            task_foreach=self.task_references and self.task_foreach,
            foreach_max_items=self.foreach_limits.max_items,
            plan_feedback=plan_feedback,
            devices_block=devices_block,
            folders_block=folders_block if _takes_a_path(capabilities) else "",
            staged_planning=staged_planning,
            stage_results=stage_results,
            recovery=bool(context.get("recovery")),  # replanning after a failure (orchestrator.replan_on_failure)
            # planning ONE step of an outline (hierarchical strategy): the outline arrives in `stage_results`
            expand=bool(context.get(EXPAND_CONTEXT_KEY)),
            expand_max_tasks=int(context.get(EXPAND_MAX_TASKS_CONTEXT_KEY) or 0),
            source_device=(context.get("source_device_id") or context.get("device_id")),
            families=capability_families(capabilities),
            # the requirement checklist, shown on a correction only (PAI-ORCH-035 4.1; built by code, escaped)
            requirements_block=str(context.get(REQUIREMENTS_BLOCK_CONTEXT_KEY) or ""),
            # files attached to this message: names and ids only, never their text (ISS-0421)
            attachments_block=attachment_names_block(context.get(ATTACHMENTS_CONTEXT_KEY)),
            # skills without steps that fit this goal (PAI-ORCH-023; boundary tokens escaped by their source)
            guides_block=str(context.get(GUIDES_CONTEXT_KEY) or "") if self.guides is not None else "",
            situation_block=str(context.get(SITUATION_CONTEXT_KEY) or ""),
            lessons_block=str(context.get(LESSONS_CONTEXT_KEY) or ""),
            names_block=str(context.get(NAMES_CONTEXT_KEY) or ""),
            # PAI-ORCH-041, 5.4: what can be asked for, and what a search found
            hidden_families=", ".join(context.get(HIDDEN_FAMILIES_KEY) or ()),
            tools_found=str(context.get(TOOLS_FOUND_KEY) or ""),
        )
        return rendered, template

    def _planner_request(
        self,
        prompt: str,
        budget: int,
        breakdown: dict[str, int] | None,
        shown: Mapping[str, Any],
        offer_continue: bool | None = None,
        may_ask: bool = False,
    ) -> LLMRequest:
        """The planning call. With ``constrain_capability_ids`` on, the ``capability`` fields of the answer must be ids
        the planner was shown. The router applies that only for a provider that supports it."""
        schema: dict[str, Any] | None = None
        if self.constrain_capability_ids:
            schema = capability_enum_schema(self._constrained_ids(shown, offer_continue), may_ask=may_ask)
        return LLMRequest(
            messages=_messages(prompt),
            temperature=0.1,
            max_tokens=budget,
            breakdown=breakdown,
            json_schema=schema,
            min_output_tokens=min(budget, PLANNER_ROOM_TOKENS),
        )

    def _constrained_ids(self, shown: Mapping[str, Any], offer_continue: bool | None = None) -> list[str]:
        """What the model may write in ``capability``: everything shown, the reply and ask sentinels, and
        ``plan.continue`` while staged planning offers it."""
        ids = set(shown) | set(CHAT_CAPABILITY_IDS)
        if not (self.staged_planning if offer_continue is None else offer_continue):
            ids.discard(CONTINUE_CAPABILITY_ID)
        return sorted(ids)

    def _with_rule_tools(
        self, shown: Mapping[str, dict[str, Any]], capabilities: Mapping[str, dict[str, Any]], offer_continue: bool
    ) -> dict[str, dict[str, Any]]:
        """``shown`` plus the tools the prompt's rules for those families name (``rule_tools``, ISS-0491)."""
        return with_rule_tools(
            shown,
            capabilities,
            self.prompts.get("planning.goal_decomposition"),
            task_references=self.task_references,
            staged=offer_continue,
        )

    def _store_shown(self, key: Any, shown: dict[str, Any]) -> None:
        self._shown_cache[key] = set(shown)
        while len(self._shown_cache) > _SHOWN_CACHE_MAX:  # bounded: only re-plans of a goal in flight need it
            self._shown_cache.pop(next(iter(self._shown_cache)))

    def _record_retrieval_savings(
        self,
        span: Any,
        full: dict[str, dict[str, Any]],
        shown: dict[str, dict[str, Any]],
        *,
        by: str,
        select_ms: float,
        reason: str | None = None,
    ) -> None:
        """Trace how much capability text the planner was spared, so the effect of retrieval can be judged:
        `retrieval_tokens_full` / `_shown` / `_saved` (estimated, the capability block only), `retrieval_saved_pct`,
        `retrieval_by` (keywords | llm | rag | none) and `retrieval_select_ms` (what choosing cost in time)."""
        full_tokens = estimate_tokens(self._tool_text(full, compact=self.compact_tool_text))
        shown_tokens = full_tokens if shown is full else estimate_tokens(self._tool_text(shown, compact=self.compact_tool_text))
        saved = max(0, full_tokens - shown_tokens)
        shown_families = {cid.split(".", 1)[0] for cid in shown}
        span.set_attribute("retrieval_shown_ids", sorted(shown))  # exactly what the planner was offered
        span.set_attribute("retrieval_hidden_families", sorted({cid.split(".", 1)[0] for cid in full} - shown_families))
        span.set_attribute("retrieval_by", by)
        span.set_attribute("retrieval_select_ms", round(select_ms, 1))
        span.set_attribute("retrieval_tokens_full", full_tokens)
        span.set_attribute("retrieval_tokens_shown", shown_tokens)
        span.set_attribute("retrieval_tokens_saved", saved)
        span.set_attribute("retrieval_saved_pct", round(100.0 * saved / full_tokens, 1) if full_tokens else 0.0)
        if reason:
            span.set_attribute("retrieval", reason)

    @classmethod
    def _tool_text(cls, capabilities: dict[str, dict[str, Any]], *, compact: bool) -> str:
        """The tool list as the prompt shows it: the short form (``tool_text``) or every word of the manifests."""
        return compact_tools(capabilities) if compact else cls._render_capabilities(capabilities)

    @staticmethod
    def _render_capabilities(capabilities: dict[str, dict[str, Any]]) -> str:
        lines: list[str] = []
        for cap_id in sorted(capabilities.keys()):
            entry = capabilities[cap_id]
            desc = (entry.get("description") or "").strip().replace("\n", " ")
            lines.append(f"- {cap_id}")
            if desc:
                lines.append(f"    {desc}")
            params = entry.get("parameters", {})
            props = params.get("properties") if isinstance(params, dict) else None
            if not props:
                lines.append("    parameters: none")
            else:
                lines.append("    parameters:")
                required = set(params.get("required") or [])
                for name, spec in props.items():
                    if not isinstance(spec, dict):
                        continue
                    t = describe_shape(spec) if has_fields(spec) else spec.get("type", "any")
                    extras: list[str] = []
                    if name in required and spec.get("default") is None:
                        extras.append("required")
                    if spec.get("enum"):
                        extras.append("one of: " + ", ".join(str(x) for x in spec["enum"]))
                    if spec.get("default") is not None:
                        extras.append(f"default={spec['default']!r}")
                    if spec.get(ASK_IF_UNSPECIFIED_KEY):
                        extras.append("ASK the user if not specified")
                    if spec.get("description"):
                        extras.append(str(spec["description"]).replace("\n", " "))
                    suffix = f" ({'; '.join(extras)})" if extras else ""
                    lines.append(f"      {name}: {t}{suffix}")
            if isinstance(entry.get("output"), dict):
                lines.append(f"    result: {describe_shape(entry['output'])}")
            lines.append("")
        return "\n".join(lines).rstrip()

    # ------------------------------------------------------------------
    # Parsing / normalization
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_response(response: str) -> list[dict[str, Any]]:
        text = (response or "").strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            text = "\n".join(lines).strip()

        if not text:
            return []

        try:
            parsed, end = json.JSONDecoder().raw_decode(text)
            if text[end:].strip(_CLOSING):  # a closing bracket too many after a complete plan says nothing: ignored
                raise json.JSONDecodeError("Extra data", text, end)
        except json.JSONDecodeError as exc:
            # Becomes the planner's correction note, so say what usually causes it, not just the parser's position.
            raise PlanValidationError(
                f"The reply was not valid JSON ({exc.msg} at line {exc.lineno}{_broken_line_excerpt(text, exc.lineno, exc.colno)}). "
                "Reply with ONLY one JSON array. A "
                '{"$ref": ...} must be the WHOLE value of a parameter, never written inside a string or mixed with '
                "other text; quotes inside a string must be escaped." + _inline_ref_hint(text, exc.lineno)
            ) from exc
        if not isinstance(parsed, list):
            raise ValueError("Planner response must be a JSON array")
        return parsed

    @staticmethod
    def _validate_params(
        capability: str,
        params: dict[str, Any],
        schema: dict[str, Any],
    ) -> None:
        """Raise ValueError if params violate the capability schema.

        Only covers schema-level constraints — required, enum, type.
        Domain-level constraints (shell whitelist, filesystem roots) are
        validated by the plugin at invoke time.
        """
        props = schema.get("properties") or {}
        required = schema.get("required") or []

        for key in required:
            if key not in params:
                raise ValueError(f"{capability}: missing required parameter {key!r}")

        for key, value in params.items():
            spec = props.get(key)
            if not isinstance(spec, dict):
                continue  # unknown param — plugin decides; some plugins accept extras

            # Enum check — this is the big one for LLM hallucinations
            enum = spec.get("enum")
            if enum and value not in enum:
                raise ValueError(f"{capability}: parameter {key!r} = {value!r} is not one of {enum}")

            # Type check (only fail on obvious mismatch, not on lossless coercion). `_coerce_params` already ran, so
            # a value still of the wrong type here is a real mismatch. None is "unset" (the schema default).
            t = spec.get("type")
            if value is None and t not in ("integer", "string", "boolean"):
                continue
            ok = {
                # bool is an int in Python, but never a number or an integer in a schema
                "integer": isinstance(value, int) and not isinstance(value, bool),
                "number": isinstance(value, (int, float)) and not isinstance(value, bool),
                "string": isinstance(value, str),
                "boolean": isinstance(value, bool),
                "array": isinstance(value, list),
                "object": isinstance(value, dict),
            }.get(t, True)  # no type, or one we do not know: the plugin decides
            if not ok:
                raise ValueError(f"{capability}: parameter {key!r} must be {t}, got {type(value).__name__}")

    @staticmethod
    def _check_precondition(
        capability: str,
        params: dict[str, Any],
        cap_schema: dict[str, Any],
        plugin_metadata: dict[str, Any],
    ) -> None:
        """Enforce domain-level preconditions declared in the schema.

        Currently supports `command_prefix` (shell) — the plugin still
        enforces this at invoke time; this is a fast-fail layer so the
        user isn't asked to confirm a command that will definitely be
        rejected.
        """
        pre = cap_schema.get("precondition") or {}
        if pre.get("type") != "command_prefix":
            return

        field = pre.get("field", "command")
        command = params.get(field)
        if not command:
            return

        # Resolve allowed prefixes from plugin metadata
        allowed = plugin_metadata.get("allowed_prefixes", [])

        # Command must contain no metacharacters
        forbidden = ";&|<>$`\n\r"
        if any(c in forbidden for c in command):
            raise ValueError(f"{capability}: command contains forbidden metacharacters")

        # Must match a whitelisted prefix
        trimmed = command.strip()
        ok = any(trimmed == prefix or trimmed.startswith(prefix + " ") for prefix in allowed)
        if not ok:
            raise ValueError(f"{capability}: command {trimmed[:60]!r} is not whitelisted. Allowed prefixes: {allowed}")

    @staticmethod
    def _normalize_tasks(
        raw_tasks: list[dict[str, Any]],
        available: dict[str, dict[str, Any]],
        allow_references: bool = False,
        devices: list[dict[str, str]] | None = None,
        default_device: str | None = None,
        allow_foreach: bool = False,
        foreach_max_per_plan: int = 0,
        prior_tasks: dict[str, str] | None = None,
        folders: dict[str, DeviceFolders] | None = None,
        requester_device: str | None = None,
        kind_devices: list[str] | None = None,
        goal: str = "",
    ) -> list[TaskSpec]:
        """
        Layer 1 — Schema-level validation
        Normalize raw task dicts into TaskSpec objects, validating against
        the available capabilities and their schemas.
        Raises ValueError on any validation error.
        """

        # `TaskSpec.requires_confirmation` is NOT set here, on purpose: nothing the model writes can set it (it is not read
        # from the model's output at all), and the real gate is decided at run time from the manifest, the user's grants and
        # taint (`SecurityManager.authorize` -> `task.confirm` span). So it is False in every plan view, including for a
        # capability that will ask. Read the `task.confirm` span to see whether the user was asked.
        tasks: list[TaskSpec] = []
        issues: list[ParameterIssue] = []
        seen_ids: set[str] = set()

        for index, raw in enumerate(raw_tasks):
            if not isinstance(raw, dict):
                raise ValueError(f"Invalid task at index {index}")

            capability = raw.get("capability")
            if not capability:
                raise ValueError(f"Task {index} has no capability")
            # A model (or an old conversation) may still write the retired form: chat.reply with intent=clarify.
            if (
                capability == CHAT_CAPABILITY_ID
                and isinstance(raw.get("parameters"), dict)
                and raw["parameters"].get("intent") == "clarify"
            ):
                capability = CHAT_ASK_CAPABILITY_ID

            if capability not in available:
                # Never the whole list here: every id in this message counts as asked for when the next prompt is
                # widened (`named_in`), so listing them all sent all of them to the planner (ISS-0490).
                raise ValueError(
                    f"Task {index} ({raw.get('id') or f'task_{index + 1}'}) "
                    f"requested capability {capability!r}, which is not "
                    f"available for this user. {did_you_mean(str(capability), available) or NO_SUCH_TOOL_ADVICE}"
                )

            task_id = raw.get("id") or f"task_{index + 1}"
            if task_id in seen_ids:
                raise ValueError(f"Duplicate task id {task_id!r}")
            seen_ids.add(task_id)

            schema = available[capability].get("parameters") or {}
            params_raw = raw.get("parameters") or raw.get("params") or {}
            params_in = dict(params_raw) if isinstance(params_raw, dict) else {}
            if capability in CHAT_CAPABILITY_IDS:
                params_in.pop("intent", None)  # retired parameter: the capability says what it is
            params_in = normalize_data_op_parameters(capability, params_in)
            params_in = with_whole_position(capability, with_repeat(capability, params_in))
            wanted_device = GoalDecomposer._device_from_parameters(
                capability, params_in, schema, raw.get("device"), available[capability], devices or []
            )
            quoted = quoted_reference_parameters(params_in) if capability not in CHAT_CAPABILITY_IDS else []
            if quoted:
                raise ValueError(
                    f"Task {task_id}: {quoted[0]!r} is a reference written as TEXT (a quoted string): it would be used as "
                    'those characters and reads nothing. Give the JSON object itself, as the whole value: {"$ref": '
                    '{"task": "<id>", "path": "/..."}}. A list result (such as /results) does not fill a text '
                    "parameter: turn it into text with text.render_list or text.format and reference its /text."
                )
            inside = embedded_reference_parameters(params_in) if capability not in CHAT_CAPABILITY_IDS else []
            if inside:
                raise ValueError(
                    f"Task {task_id}: {inside[0]!r} has a reference INSIDE its text: nothing fills it in, so those "
                    "characters would be used as they are. A reference is the whole value of a parameter. To build a "
                    "text from several results, add a text.format step (`template` with a {name} for each value, and one "
                    "parameter per name holding the reference; a list is written one line per item) and give "
                    'its result here: {"$ref": {"task": "<id of text.format>", "path": "/text"}}.'
                )
            for pname, pvalue in params_in.items():
                why = templated_path_problem(capability, pname, pvalue)
                if why:
                    raise ValueError(f"Task {task_id}: {why}")

            # The reply step is handed every earlier result anyway, and a reference can never fill a chat parameter.
            # A model that writes one (e.g. `text: {"$ref": ...}`) means "tell the user this": keep the order, drop the
            # reference, rather than reject a plan whose intent is clear.
            reply_waits_for: list[str] = []
            if capability in CHAT_CAPABILITY_IDS and allow_references:
                try:
                    chat_refs = find_refs(params_in)
                except RefError:
                    chat_refs = {}
                for pname, r in chat_refs.items():
                    params_in.pop(pname, None)
                    reply_waits_for.append(r.task)

            # References to an earlier task's output are set aside: they have no value yet, so the schema
            # checks below run on the other parameters, and a referenced one counts as given.
            refs = GoalDecomposer._task_references(task_id, capability, params_in, schema, allow_references)
            earlier = {t.id: t for t in tasks}

            def producer_of(step: str, _earlier: dict[str, TaskSpec] = earlier) -> str | None:
                # (an earlier STAGE's step is named s<stage>_<id>: its capability comes from the hand-over, stage_refs.py)
                hit = _earlier.get(step)
                return hit.capability if hit is not None else (prior_tasks or {}).get(step)

            def shape_of(step: str, _earlier: dict[str, TaskSpec] = earlier) -> dict[str, Any] | None:
                # A data.select's result has the shape of the items it selects from (planning/data_ops.py).
                hit = _earlier.get(step)
                if hit is not None and hit.capability in SELECTORS:
                    return selection_output_shape(hit.parameters, producer_of, shape_of)
                cap = producer_of(step)
                return (available.get(cap) or {}).get("output") if cap else None

            # `foreach` (planning/foreach.py): each `$item` is checked as the reference it becomes on item 0.
            foreach, item_refs = plan_foreach(
                task_id,
                capability,
                raw.get("foreach"),
                params_in,
                available[capability],
                enabled=allow_foreach,
                earlier=earlier,
                prior=prior_tasks or {},
                shape_of=shape_of,
            )
            for param, r in {**refs, **item_refs}.items():
                producer = producer_of(r.task)
                producer_task = earlier.get(r.task)
                fans_out = producer_task is not None and producer_task.foreach is not None
                if param in refs and fans_out != (r.aggregate is not None):
                    raise ValueError(f"Task {task_id}: {aggregate_problem(param, r, fans_out)}")
                want = ((schema.get("properties") or {}).get(param) or {}).get("type")
                if r.aggregate is not None:
                    # Every item's value, as a list: never a file or a path, and the list's type must fit.
                    if is_file_param(capability, param) or is_path_like_param(capability, param):
                        raise ValueError(
                            f"Task {task_id}: {param!r} names one file, but the results of {r.task} are a list"
                        )
                    shape = shape_of(r.task)
                    why = (
                        output_reference_problem({"type": "array", "items": shape}, f"/*{r.pointer}", want)
                        if shape
                        else None
                    )
                    if why:
                        raise ValueError(f"Task {task_id}: {param!r} collects {r.task}: {why}")
                    continue
                why = (
                    selected_file_problem(producer_task.parameters, producer_of, capability, param, r.pointer)
                    if producer in SELECTORS and producer_task is not None
                    else file_reference_problem(producer, capability, param, r.pointer)
                )
                if why:
                    raise ValueError(f"Task {task_id}: {why}")
                # A producer that declares its result shape: the path must exist there and its type must fit.
                shape = shape_of(r.task)
                why = (
                    None
                    if is_file_handle_reference(producer, capability, param, r.pointer)
                    else output_reference_problem(shape, r.pointer, want)
                )
                if why:
                    raise ValueError(f"Task {task_id}: {param!r} reads {r.task}: {why}")
                why = (
                    superlative_pick_problem(goal, producer, producer_task.parameters, shape, r.task, r.pointer)
                    if param in refs and producer_task is not None and SELECT_ID in available
                    else None
                )
                if why:
                    raise ValueError(f"Task {task_id}: {param!r} reads {r.task}: {why}")
            why = data_op_problem(capability, params_in, producer_of, shape_of, available)
            if why:
                raise ValueError(f"Task {task_id} ({capability}): {why}")
            val_schema = GoalDecomposer._schema_without(schema, set(refs) | set(item_refs))
            items_in = {k: v for k, v in params_in.items() if k in item_refs}
            params_in = {k: v for k, v in params_in.items() if k not in refs and k not in item_refs}
            params = GoalDecomposer._coerce_params(params_in, val_schema)

            # Missing / invalid required-or-enum values are the user's to decide, not ours to
            # guess: collect them and ask (defaults still win; enum case is forgiven).
            params, found = GoalDecomposer._resolve_parameter_issues(task_id, capability, params, val_schema, goal)
            if found:
                issues.extend(found)
                continue

            # Validate parameters against the capability schema.
            GoalDecomposer._validate_params(capability, params, val_schema)
            if field_problem := unknown_field_problem(params, val_schema):
                raise ValueError(f"Task {task_id} ({capability}): {field_problem}")

            # Check domain-level preconditions (e.g., shell command prefix).
            plugin_metadata = available[capability].get("metadata") or {}
            GoalDecomposer._check_precondition(capability, params, val_schema, plugin_metadata)
            folder_problem = invented_folder_problem(capability, params, goal)
            if folder_problem:
                raise ValueError(f"Task {task_id} ({capability}): {folder_problem}")
            params.update({k: r.to_dict() for k, r in refs.items()})
            params.update({k: {ITEM_KEY: v[ITEM_KEY] or ""} for k, v in items_in.items()})

            # Execution metadata is owned by the capability manifest. Whatever the LLM wrote
            # in "type" / "timeout" is ignored: an adversarial or sloppy plan can neither turn
            # a stream into a one-shot nor lift a deadline.
            if raw.get("type") is not None or raw.get("timeout") is not None:
                logger.debug("Planner supplied type/timeout for {}; ignored (manifest wins)", capability)
            entry = available[capability]
            task_type = GoalDecomposer._manifest_task_type(entry)

            name = raw.get("name")
            if not name or not isinstance(name, str):
                name = f"{capability}_task"

            spec_kwargs: dict[str, Any] = {}
            if entry.get("timeout_seconds"):
                spec_kwargs["timeout"] = float(entry["timeout_seconds"])
            if entry.get("retryable") is not None:
                spec_kwargs["retryable"] = bool(entry["retryable"])

            if capability == TRANSFER_CAPABILITY and "path" not in refs and "path" not in item_refs:
                source = source_device_name(params, default_device, devices or [])
                if source:
                    params["from_device"] = source
            preferred = GoalDecomposer._resolve_device(task_id, capability, wanted_device, entry, devices or [])
            if not preferred and default_device and not wanted_device:
                # The goal said where the work runs ("on my server") and the model left the device out: use that device
                # for every task it can run (built-ins run on the backend and ignore it).
                offering = {t.get("device_id") for t in entry.get("targets") or []}
                if default_device in offering:
                    preferred = default_device
            chosen_by = DeviceChosenBy.NAMED if preferred else None
            if not preferred and is_data_bound(schema) and not capability.startswith("chat."):
                # A step about files: the data lives on one device, so which device is a question of meaning, never
                # of load (PAI-PLG-015, 5.9.2). The ladder picks one or the user is asked.
                outcome = GoalDecomposer._device_for_data(entry, devices or [], requester_device, kind_devices)
                if isinstance(outcome, NeedsDeviceChoice):
                    issues.append(
                        ParameterIssue(
                            task_id=task_id,
                            capability=capability,
                            parameter="device",
                            reason="ambiguous",
                            options=outcome.options,
                        )
                    )
                    continue
                if outcome is not None:
                    preferred, chosen_by = outcome.device_id, outcome.by
            if preferred:
                spec_kwargs["preferred_device"] = preferred
            params = GoalDecomposer._place_paths(task_id, params, preferred, entry, folders)

            depends_on: list[Any] = []
            for dep in raw.get("depends_on") or []:  # each once; the model's order is kept
                if dep not in depends_on:
                    depends_on.append(dep)
            depends_on += [t for t in dict.fromkeys(reply_waits_for) if t not in depends_on]
            if refs:
                # Reading another task's output means waiting for it; and the schema's declared type per
                # referenced parameter is kept so the value can be checked when it exists. Set here from the
                # capability schema, never from what the model wrote.
                # (a step of an earlier stage has already run: there is nothing in THIS plan to wait for)
                depends_on += [
                    t
                    for t in dict.fromkeys(r.task for r in refs.values())
                    if t not in depends_on and t not in (prior_tasks or {})
                ]
                props = (schema.get("properties") if isinstance(schema, dict) else None) or {}
                spec_kwargs["metadata"] = {
                    EXPECTED_TYPES_KEY: {
                        k: props[k]["type"]
                        for k in refs
                        if isinstance(props.get(k), dict) and isinstance(props[k].get("type"), str)
                    }
                }
            if foreach is not None:
                # Wait for the list; each item's parameter type is checked on the real value (as for a reference).
                if foreach.task not in depends_on and foreach.task not in (prior_tasks or {}):
                    depends_on.append(foreach.task)
                types = (spec_kwargs.get("metadata") or {}).get(EXPECTED_TYPES_KEY) or {}
                spec_kwargs["metadata"] = {
                    **(spec_kwargs.get("metadata") or {}),
                    EXPECTED_TYPES_KEY: {**types, **expected_item_types(items_in, schema)},
                }
                spec_kwargs["foreach"] = foreach

            milestone = " ".join(str(raw.get("milestone") or "").split())[:60]
            if milestone:  # optional label for the part of the goal this step serves
                spec_kwargs["metadata"] = {**(spec_kwargs.get("metadata") or {}), "milestone": milestone}
            covers = parse_covers(raw.get("covers"))
            if covers:  # the requirement ids this step does (PAI-ORCH-035 4.1); code checks them, nothing runs on them
                spec_kwargs["metadata"] = {**(spec_kwargs.get("metadata") or {}), COVERS_METADATA_KEY: covers}
            if preferred and chosen_by is not None:
                # Why this device: shown in the plan view and the trace; the run-time selector keeps the pin.
                spec_kwargs["metadata"] = {**(spec_kwargs.get("metadata") or {}), "device_chosen_by": chosen_by.value}
            if entry.get("requires_confirmation"):
                # Display only: the manifest says this capability asks. The real gate is still decided at run time
                # (grants, taint, risk), so `requires_confirmation` stays False and nothing reads this key to decide.
                spec_kwargs["metadata"] = {**(spec_kwargs.get("metadata") or {}), MANIFEST_ASKS_KEY: True}
            task = TaskSpec(
                id=task_id,
                type=task_type,
                name=name,
                capability=capability,
                parameters=params,
                depends_on=depends_on,
                **spec_kwargs,
            )
            tasks.append(task)

        if issues:
            raise ClarificationNeeded(issues)

        fanouts = [t.id for t in tasks if t.foreach is not None]
        if len(fanouts) > foreach_max_per_plan and fanouts:
            raise ValueError(
                f"At most {foreach_max_per_plan} steps of one plan may run once per item (foreach); this plan has "
                f"{len(fanouts)} ({', '.join(fanouts)})"
            )
        task_ids = {t.id for t in tasks}
        chat_ids = {t.id for t in tasks if t.capability in CHAT_CAPABILITY_IDS}
        for task in tasks:
            for dep in task.depends_on:
                if dep not in task_ids:
                    raise ValueError(f"Task {task.id} depends on unknown task {dep!r}")
                if dep in chat_ids and task.capability not in CHAT_CAPABILITY_IDS:
                    raise ValueError(
                        f"Task {task.id} depends on {dep!r}, a {CHAT_CAPABILITY_ID} / {CHAT_ASK_CAPABILITY_ID} task: the "
                        f"reply is always the LAST task and nothing waits for it. Put the tool tasks first and end with "
                        f"ONE {CHAT_CAPABILITY_ID} that depends on them."
                    )

        return tasks

    @staticmethod
    def _device_from_parameters(
        capability: str,
        params: dict[str, Any],
        schema: dict[str, Any],
        wanted: Any,
        entry: dict[str, Any],
        devices: list[dict[str, str]],
    ) -> Any:
        """The step's ``device`` field, taking a device the model wrote as an undeclared PARAMETER (ISS-0350).

        `params` loses that parameter when it becomes the pin (no ``device`` written, the device offers the capability)
        or repeats the pin. Anything else is left as it was: a different pin wins, and a device that does not offer the
        capability (or a built-in, which runs on the server) keeps the old behaviour (the plugin ignores the extra
        parameter) rather than turning the plan into a question."""
        found = device_in_parameters(params, schema, devices) if not capability.startswith("chat.") else None
        if found is None:
            return wanted
        param, device = found
        if isinstance(wanted, str) and wanted.strip():
            same = " ".join(wanted.split())
            if same == device["id"] or same.casefold() == " ".join(device["name"].split()).casefold():
                params.pop(param)
            return wanted
        if device["id"] not in {t.get("device_id") for t in entry.get("targets") or []}:
            return wanted
        params.pop(param)
        logger.debug(
            "{}: device {!r} written as parameter {!r}; pinned the step there", capability, device["id"], param
        )
        return device["id"]

    @staticmethod
    def _task_references(
        task_id: str, capability: str, params: dict[str, Any], schema: dict[str, Any], allowed: bool
    ) -> dict[str, TaskRef]:
        """The references a task's parameters hold, checked. Raises ValueError (the planner's plan is rejected)."""
        try:
            refs = find_refs(params)
        except RefError as exc:
            raise ValueError(f"Task {task_id}: {exc}") from exc
        if not refs:
            return refs
        if not allowed:
            raise ValueError(f"Task {task_id}: task references are not enabled; write the value in the plan")
        props = (schema.get("properties") if isinstance(schema, dict) else None) or {}
        for param, ref in refs.items():
            if props and param not in props and not accepts_named_values(capability):
                raise ValueError(f"{capability}: unknown parameter {param!r} cannot hold a reference")
            why = ref_denied(capability, param, lenient_server_file=True)
            if why:
                raise ValueError(f"Task {task_id}: {why}")
            if ref.task == task_id:
                raise ValueError(f"Task {task_id}: {param!r} refers to its own output")
        return refs

    @staticmethod
    def _schema_without(schema: dict[str, Any], keys: set[str]) -> dict[str, Any]:
        """The parameter schema minus some parameters (those that hold references): not required, not type-checked."""
        if not keys or not isinstance(schema, dict):
            return schema
        out = dict(schema)
        out["properties"] = {k: v for k, v in (schema.get("properties") or {}).items() if k not in keys}
        out["required"] = [k for k in (schema.get("required") or []) if k not in keys]
        return out

    @staticmethod
    def _manifest_task_type(entry: dict[str, Any]) -> TaskType:
        try:
            return TaskType(entry.get("task_type") or TaskType.ONE_SHOT.value)
        except ValueError:
            return TaskType.ONE_SHOT

    @staticmethod
    def _resolve_parameter_issues(
        task_id: str,
        capability: str,
        params: dict[str, Any],
        schema: dict[str, Any],
        goal: str = "",
    ) -> tuple[dict[str, Any], list[ParameterIssue]]:
        """Fill defaults, forgive enum case, and report what only the user can decide.

        A parameter marked `askIfUnspecified` (required or not) that the plan left out is a question even when it has a
        default (ASK-02: the default is the plugin's fallback, not the user's choice), unless `goal` already holds the
        user's answer to that very question (a resumed request): then the one option the answer names is used."""
        props = (schema.get("properties") if isinstance(schema, dict) else None) or {}
        required = list((schema.get("required") if isinstance(schema, dict) else None) or [])
        out = {k: v for k, v in params.items() if v is not None}
        issues: list[ParameterIssue] = []

        def _options(spec: dict[str, Any]) -> list[str]:
            return [str(x) for x in (spec.get("enum") or [])]

        def _blank(key: str) -> bool:
            return key not in out or (isinstance(out[key], str) and not out[key].strip())

        # A path left as a fill-in is a value nobody stated, required or not: it is asked for, never run with.
        for key, value in list(out.items()):
            if isinstance(value, str) and is_path_like_param(capability, key) and _PLACEHOLDER_VALUE.match(value):
                del out[key]
                if key not in required:
                    declared: dict[str, Any] = props[key] if isinstance(props.get(key), dict) else {}
                    issues.append(
                        ParameterIssue(
                            task_id=task_id,
                            capability=capability,
                            parameter=key,
                            reason="missing",
                            options=_options(declared),
                            description=str(declared.get("description") or "")[:120],
                        )
                    )

        asked: set[str] = set()
        for key, spec in props.items():
            if not isinstance(spec, dict) or not spec.get(ASK_IF_UNSPECIFIED_KEY) or not _blank(key):
                continue
            issue = ParameterIssue(
                task_id=task_id,
                capability=capability,
                parameter=key,
                reason="missing",
                options=_options(spec),
                description=str(spec.get("description") or "")[:120],
            )
            answer = _answered_option(issue, goal)
            if answer is not None:
                out[key] = answer
                continue
            asked.add(key)
            issues.append(issue)

        for key in required:
            spec = props.get(key) if isinstance(props.get(key), dict) else {}
            if key in asked or not _blank(key):
                continue
            if spec.get("default") is not None:
                out[key] = spec["default"]  # a default always beats asking
                continue
            issues.append(
                ParameterIssue(
                    task_id=task_id,
                    capability=capability,
                    parameter=key,
                    reason="missing",
                    options=_options(spec),
                    description=str(spec.get("description") or "")[:120],
                )
            )

        for key, value in list(out.items()):
            spec = props.get(key)
            if not isinstance(spec, dict) or not spec.get("enum") or value in spec["enum"]:
                continue
            match = next((e for e in spec["enum"] if str(e).lower() == str(value).strip().lower()), None)
            if match is not None:
                out[key] = match
                continue
            issues.append(
                ParameterIssue(
                    task_id=task_id,
                    capability=capability,
                    parameter=key,
                    reason="invalid",
                    value=str(value)[:60],
                    options=_options(spec),
                    description=str(spec.get("description") or "")[:120],
                )
            )
        return out, issues

    @staticmethod
    def _ungrounded_destructive(
        tasks: list[TaskSpec],
        grounding: str,
        folders: Mapping[str, DeviceFolders] | None = None,
        goal: str | None = None,
        found: str = "",
    ) -> list[ParameterIssue]:
        """Destructive steps whose target the user never stated (ASK-06), and files to send that nobody named.

        A value is grounded when it appears in the user's goal or the recent conversation (case-insensitive), or is a
        reference to an earlier task's output. A destination (copy/move target, a file a write overwrites) is also
        grounded by its own name in that text, or, keeping the source's file name, by a folder the text names (its path,
        its name, or a folder word such as "my Downloads" resolved on the user's devices in `folders`). Anything else
        (`/tmp/pai/report` for "delete the old report", `/data/pai/x.txt` for "overwrite my notes") is the model guessing
        what to destroy or where to put it: the plan becomes a question instead. `goal` (default: `grounding`) is what the
        overwrite wording is looked for in, so an old message cannot turn a plain save into an overwrite check. A file
        to SEND may also be named by memory, an attachment or an earlier result (`found`), or be a path another step of
        the plan was given (the file it writes). A folder the goal names only as the place of what to delete is no
        target either (`places.is_only_a_place`)."""
        text = (grounding or "").casefold()
        asked = grounding if goal is None else goal
        named_folders = _named_folder_paths(text, folders)
        out: list[ParameterIssue] = []
        for t in tasks:
            params = t.parameters or {}
            for target in DESTRUCTIVE_PARAMETERS.get(t.capability or "", ()):
                value = params.get(target.param)
                if isinstance(value, dict) or value is None:  # a reference, or already a missing-value case
                    continue
                if target.skip_if_true and params.get(target.skip_if_true) in (True, "true"):
                    continue
                if target.only_if_goal is not None and not target.only_if_goal.search(asked or ""):
                    continue
                description = f"the exact path of the {target.what}; I will not guess it"
                if t.capability == DELETE_CAPABILITY and is_only_a_place(str(value), asked or ""):
                    # "delete the report in /data/reports" names the folder, and deleting that deletes every report
                    description = f"the exact path of what to delete; {value} is the whole folder it is in"
                elif target.kind is TargetKind.SENT:
                    in_plan = any(value in (o.parameters or {}).values() for o in tasks if o is not t)
                    if in_plan or _file_named(str(value), f"{text}\n{found.casefold()}"):
                        continue
                elif _target_named(str(value), target, params, text, named_folders):
                    continue
                out.append(
                    ParameterIssue(
                        task_id=t.id,
                        capability=t.capability or "",
                        parameter=target.param,
                        reason="missing",
                        description=description,
                    )
                )
        return out

    @staticmethod
    def _ungrounded_content(tasks: list[TaskSpec], goal: str, history: str) -> list[ParameterIssue]:
        """File steps whose text was neither referenced, quoted, nor asked to be composed.

        Grounded: a reference, text found in the goal or recent conversation, or any value when the goal itself asks to
        write/compose/generate (checked on the goal alone, so wording in old chat messages cannot excuse it)."""
        compose = bool(_COMPOSE_WORDING.search(goal or ""))
        authored = compose and bool(_AUTHORED_DOCUMENT_WORDING.search(goal or ""))
        text = f"{goal}\n{history}".casefold()
        by_id = {t.id: t for t in tasks}

        def has_upstream_work(task: TaskSpec) -> bool:
            """A step it depends on (directly or not) that does real work: the text should come from its output."""
            if task.script is not None:
                return _reads_for_nothing(tasks, task)
            seen, stack = set(), list(task.depends_on or [])
            while stack:
                dep = by_id.get(stack.pop())
                if dep is None or dep.id in seen:
                    continue
                seen.add(dep.id)
                if dep.capability and dep.capability not in CHAT_CAPABILITY_IDS:
                    return True
                stack.extend(dep.depends_on or [])
            return False

        out: list[ParameterIssue] = []
        for t in tasks:
            param = CONTENT_PARAMETERS.get(t.capability or "")
            value = (t.parameters or {}).get(param) if param else None
            if compose and (authored or not has_upstream_work(t)):
                continue  # asked to be composed and nothing feeds it, or a document the model is asked to author
            if isinstance(value, str) and value.strip() and value.strip().casefold() not in text:
                out.append(
                    ParameterIssue(
                        task_id=t.id,
                        capability=t.capability or "",
                        parameter=param,
                        reason="missing",
                        description="the text to save; I do not have it. Say it, or tell me which earlier result to save",
                        from_results=has_upstream_work(t),
                    )
                )
        return out

    @staticmethod
    def _invented_result_feedback(
        issue: ParameterIssue,
        tasks: Sequence[TaskSpec] = (),
        available: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> str:
        """The correction note for text written at plan time that an earlier step should produce.

        With the plan and the capabilities, it ends with a concrete text.format step over the REAL text fields of the
        steps that feed it (their declared results), so the retry has the exact shape to write (ISS-0359: the ISS-0337
        refusal fired three times in a row on `c_repo_audit_report` with the generic note alone)."""
        note = (
            f"Task {issue.task_id} ({issue.capability}) {INVENTED_RESULT_TEXT}, before that step has run: "
            f"`{issue.parameter}` must not be written by you. Give it as a reference to that step's result, "
            'the whole value {"$ref": {"task": "<id>", "path": "/..."}}; for a list result (search results, links, '
            "files) add a text.render_list or text.format step and reference its /text."
        )
        caps = available or {}
        if FORMAT_ID not in caps:
            return note
        outline = format_outline(
            issue.task_id,
            issue.parameter,
            [
                (t.id, t.capability, (caps.get(t.capability) or {}).get("output"))
                for t in GoalDecomposer._feeding_steps(issue.task_id, tasks)
                if t.capability
            ],
        )
        return f"{note} {outline}" if outline else note

    @staticmethod
    def _feeding_steps(task_id: str, tasks: Sequence[TaskSpec]) -> list[TaskSpec]:
        """The tool steps whose results a step should save: those it waits for (directly or not), else every earlier
        tool step of the plan; in plan order."""
        by_id = {t.id: t for t in tasks}
        target = by_id.get(task_id)
        if target is None:
            return []
        seen: set[str] = set()
        stack = list(target.depends_on or [])
        while stack:
            dep = stack.pop()
            if dep in seen or dep not in by_id:
                continue
            seen.add(dep)
            stack.extend(by_id[dep].depends_on or [])
        if not seen:
            seen = {t.id for t in tasks[: [t.id for t in tasks].index(task_id)]}
        return [t for t in tasks if t.id in seen and t.capability and t.capability not in CHAT_CAPABILITY_IDS]

    @staticmethod
    def _clarification_task(issues: list[ParameterIssue]) -> TaskSpec:
        """A single chat.ask that puts the one most important question to the user."""
        first = issues[0]
        return TaskSpec(
            id="task_1",
            name="Ask for missing detail",
            type=TaskType.ONE_SHOT,
            capability=CHAT_ASK_CAPABILITY_ID,
            parameters={
                "question": first.question(),
                "options": list(first.options),
            },
        )

    @staticmethod
    def _coerce_params(
        params: dict[str, Any],
        schema: dict[str, Any],
    ) -> dict[str, Any]:
        props = schema.get("properties") if isinstance(schema, dict) else None
        if not props:
            return params

        out: dict[str, Any] = {}
        for key, value in params.items():
            spec = props.get(key)
            if not isinstance(spec, dict):
                out[key] = value
                continue
            t = spec.get("type", "string")
            try:
                if value is None:
                    out[key] = spec.get("default")
                elif t == "integer":
                    out[key] = int(value)
                elif t == "number":
                    out[key] = float(value)
                elif t == "boolean":
                    if isinstance(value, str):
                        out[key] = value.lower() in {"true", "1", "yes"}
                    else:
                        out[key] = bool(value)
                elif t in ("object", "array"):
                    # Keep structured values structured (a dict used to be turned into its
                    # repr string here). A string holding JSON / a Python literal is parsed.
                    out[key] = parse_structured(value)
                elif t == "string" and isinstance(value, (int, float, bool)):
                    out[key] = str(value)
                else:
                    out[key] = value  # never corrupt what we do not understand
            except (TypeError, ValueError):
                out[key] = value
        return out

    # ------------------------------------------------------------------
    # Fallback
    # ------------------------------------------------------------------

    def _fallback_decompose(
        self,
        goal: str,
        context: dict[str, Any],
        available: dict[str, dict[str, Any]],
        is_retry: bool = False,
    ) -> list[TaskSpec]:
        goal_lower = goal.lower()

        def _pick(*candidates: str) -> str | None:
            for c in candidates:
                if c in available:
                    return c
            return None

        cap = _pick("notification.send", "notification")
        if cap and ("notify" in goal_lower or "notification" in goal_lower):
            return [
                TaskSpec(
                    id="task_1",
                    type=self._manifest_task_type(available[cap]),
                    capability=cap,
                    parameters={"title": "Notification", "message": goal},
                )
            ]

        cap = _pick("browser.navigate", "search")
        if cap and "search" in goal_lower:
            params = (
                {"url": f"https://www.google.com/search?q={goal}"} if cap == "browser.navigate" else {"query": goal}
            )
            return [
                TaskSpec(
                    id="task_1",
                    type=self._manifest_task_type(available[cap]),
                    capability=cap,
                    parameters=params,
                )
            ]

        cap = _pick("camera.capture")
        if cap and any(w in goal_lower for w in ("photo", "picture", "snap", "capture")):
            return [
                TaskSpec(
                    id="task_1",
                    type=self._manifest_task_type(available[cap]),
                    capability=cap,
                    parameters={},
                )
            ]

        cap = _pick("browser.navigate")
        url = context.get("url")
        if cap and url:
            return [
                TaskSpec(
                    id="task_1",
                    type=self._manifest_task_type(available[cap]),
                    capability=cap,
                    parameters={"url": url},
                )
            ]

        cap = _pick("llm.complete", "llm_reason")
        if cap:
            return [
                TaskSpec(
                    id="task_1",
                    type=self._manifest_task_type(available[cap]),
                    capability=cap,
                    parameters={"goal": goal},
                )
            ]

        # Before the generic chat fallback, if this is a retry,
        # something is wrong upstream — don't silently replace a real
        # action attempt with "I'm a chatbot". Let the failure surface.
        if is_retry:
            logger.error(
                "Fallback decompose on retry: no tool match for goal={!r}; "
                "refusing to emit chat.reply — retry must re-attempt the "
                "previous task. Available: {}",
                goal,
                sorted(available.keys()),
            )
            # Delegate to chat anyway so the user gets *some* reply;
            # but flag it so the trace shows the fallback fired on retry.
            # (Change to `raise ValueError(...)` if you want to fail hard.)

        # Final fallback: always allow conversational reply
        if CHAT_CAPABILITY_ID in available:
            logger.info(
                "Fallback decompose: no tool match for goal={!r}; returning chat reply",
                goal,
            )
            return [
                TaskSpec(
                    id="task_1",
                    type=self._manifest_task_type(available[CHAT_CAPABILITY_ID]),
                    capability=CHAT_CAPABILITY_ID,
                    parameters={"tone": "friendly"},
                )
            ]

        logger.error(
            "Fallback decompose: no matching capability for goal={!r}. Available: {}",
            goal,
            sorted(available.keys()),
        )
        return []
