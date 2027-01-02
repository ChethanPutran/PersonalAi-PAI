"""Lets the model write a plan as a script, and gives back one that passed every check (PAI-ORCH-044, section 4).

Uses the planner's own building blocks (``GoalDecomposer``): what the planner may know, the model router with its limits
and cost, the prompt registry and the prompt guard. Nothing is compiled or run here.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import Any

from pai.common.enums.llm import LLMRouteName
from pai.llm.models import LLMMessage, LLMRequest
from pai.memory.known_names import device_names, render_names
from pai.memory.repair_lessons import render_hints
from pai.memory.summary import compose_history
from pai.planning.attachment_names import ATTACHMENTS_CONTEXT_KEY, attachment_names_block
from pai.planning.false_refusal import opens_with_refusal
from pai.planning.goal_decomposer import CONTEXT_HEADING, GoalDecomposer
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.schedule_checks import local_time_text
from pai.planning.script.catalogue import TEMP, ScriptCatalogue
from pai.planning.script.check import parse_script
from pai.planning.script.errors import ScriptErrorCode
from pai.planning.script.file_places import kept_in_documents
from pai.planning.script.given import (
    GIVEN_CONTEXT_KEY,
    GivenResults,
    lines_of,
    made_again,
    named_results,
    shown,
    used_in,
    with_given,
)
from pai.planning.script.history import ScriptSoFar
from pai.planning.script.judgement import answer_in_question, invented_criterion
from pai.planning.script.language import MORE, OPEN
from pai.planning.script.models import ScriptIssue, ScriptLimits
from pai.planning.script.natural import with_lists_taken_out, with_own_names
from pai.planning.script.program import Program
from pai.planning.script.this_device import DeviceUnclear, ThisDevice
from pai.planning.script.tool_checks import GoalWords, check_tools
from pai.planning.staging import EXPAND_CONTEXT_KEY, continue_offered
from pai.planning.tool_search import SearchAskedBy
from pai.security.guards.llm_guard import BOUNDARY_ESCAPE_RE, BOUNDARY_REPLACEMENT
from pai_trace.tracer import get_tracer

SCRIPT_PROMPT_ID = "planning.script"
MAX_CORRECTIONS = 2
#: The model may ask for descriptions (`get("maps")`) before it writes; that is not a mistake, so it is counted apart.
MAX_LOOKUPS = 2
MAX_ISSUES_TOLD = 10
TEMPERATURE = 0.1
#: Said when a script ends with `more(...)` and no other script can follow, or there is nothing to look at.
NO_MORE = "more(...) is not available now: decide in the script, or print what was found"
#: Said once: a script that searches for a word of its own to answer a question of judgement.
READ_INSTEAD = (
    "the goal needs a judgement, and searching for {!r} is none: a harmless text can have the word, and a bad one can do "
    "without it. Call what returns the texts, end with more(\"...\"), and judge when you have read them"
)
#: Said once: a question after a look that names the answer itself.
USE_IT = (
    "you read the results, and your question already names {}. When they show that it is the one that is meant, use it and "
    "do not ask. Ask only when others fit as well"
)
#: Said once: a script that searches for a word after the model has read the texts.
DECIDE = (
    "you have read the texts, so decide yourself what the goal asks and write what you decided into the script. Searching for "
    "{!r} is no judgement"
)
NOTHING_TO_SEE = "more(...) shows what the calls before it returned, and there is none"
LOOK_AGAIN = (
    "Your script only says that this cannot be done. More tools that may fit are described above now. If one of them does "
    "what the user asks, or a useful part of it, write the script with it; if none does, answer again and say what is missing."
)
NOTHING_WRITTEN = "Write the whole script for this goal now, every step of it, in one ```python block."

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_BLOCK = re.compile(r"^```(?:python|py)?[ \t]*\n(.*?)^```", re.DOTALL | re.MULTILINE)
_OPEN_BLOCK = re.compile(r"^```(?:python|py)?[ \t]*\n", re.MULTILINE)
_LOOKUP = re.compile(r"""^\s*get\(\s*["']([^"'\n]+)["']\s*\)\s*$""", re.MULTILINE)


class ScriptNotWritten(ValueError):
    """The model did not write a script that passes the checks. The caller plans another way."""

    def __init__(self, issues: Sequence[ScriptIssue], corrections: int) -> None:
        """``issues`` are those of the last attempt."""
        super().__init__("; ".join(issue.text for issue in issues) or "no script")
        self.issues = tuple(issues)
        self.corrections = corrections


@dataclass(frozen=True, slots=True)
class WrittenScript:
    """A script that passed the language check and the tool checks."""

    text: str
    program: Program
    catalogue: ScriptCatalogue
    inputs: PlanningInputs  # with the tools that were described for a correction
    corrections: int
    may_continue: bool = False  # it could end with `more(...)`, and another script follow
    given: GivenResults | None = None  # what the steps before this one returned, for a step of a skill


@dataclass(frozen=True, slots=True)
class _Seen:
    """What the model is shown of what ran before, and what this script may do."""

    so_far: ScriptSoFar | None  # a script for the same goal
    results: str  # of that script, or of the steps before this one
    names: str  # of results of earlier steps the script can use
    may_continue: bool
    scheduled_scripts: bool  # what runs on a schedule may be more than one call


#: Looks at a script that passed the checks here; what it finds goes back to the model as well.
Look = Callable[[WrittenScript], Awaitable[list[ScriptIssue]]]


def _names_of(catalogue: ScriptCatalogue) -> Callable[[str], str]:
    """The name a script has for a capability id."""
    names = {tool.capability: tool.name for tool in catalogue.tools.values()}
    return lambda capability: names.get(capability, capability)


class ScriptAuthor:
    """Writes the script for a goal."""

    def __init__(self, decomposer: GoalDecomposer, limits: ScriptLimits | None = None) -> None:
        """``limits``: the bounds of a script (``security.script``)."""
        self._decomposer = decomposer
        self._limits = limits or ScriptLimits()

    async def write(
        self,
        goal: str,
        context: dict[str, Any],
        look: Look | None = None,
        so_far: ScriptSoFar | None = None,
        *,
        scheduled_scripts: bool = False,
    ) -> WrittenScript:
        """The script for ``goal``. ``context`` is the planner's context of the request.

        ``look`` checks it once more; what it raises ends the writing. ``so_far``: a script for this goal that ran and did
        not get to the end; the new one goes on from there. ``scheduled_scripts``: what runs on a schedule may be more
        than one call.

        Raises ``ScriptNotWritten`` when the last correction still has mistakes, and ``DeviceUnclear`` when the user has to
        say first which device is meant."""
        async with get_tracer().span("planner.script", goal=goal[:200]) as span:
            inputs = await self._decomposer.collect_inputs(goal, context, span)
            try:
                written = await self._write(goal, inputs, context, span, look, so_far, scheduled_scripts)
            except ScriptNotWritten as failed:
                span.set_attribute("corrections", failed.corrections)
                span.set_attribute("issues", [_told(issue) for issue in failed.issues[:MAX_ISSUES_TOLD]])
                span.set_error("script_not_written")
                raise
            except DeviceUnclear as unclear:
                span.set_attribute("asked", unclear.why.value)
                raise
            span.set_attribute("corrections", written.corrections)
            span.set_attribute("calls", len(written.program.calls))
            span.set_attribute("script", written.text)
            return written

    # Any: the planner's context and trace span have no type of their own
    async def _write(
        self,
        goal: str,
        inputs: PlanningInputs,
        context: dict[str, Any],
        span: Any,
        look: Look | None,
        so_far: ScriptSoFar | None,
        scheduled_scripts: bool,
    ) -> WrittenScript:
        requester = context.get("source_device_id") or context.get("device_id")
        given = given_results(context)
        may_continue = continue_offered(context, self._decomposer.staged_planning)  # the strategy allows another stage
        step = str(context.get(EXPAND_CONTEXT_KEY) or "")  # of a skill: its own words, without the skill's name and advice
        attachments = attachment_names_block(context.get(ATTACHMENTS_CONTEXT_KEY))
        catalogue = ScriptCatalogue(inputs, requester)
        named = named_results(given, catalogue)
        if named:  # what they return is told with them
            hidden = {one.capability for one in named}.difference(catalogue.shown_capabilities())
            inputs, catalogue = self._widened(inputs, requester, hidden)
        results = so_far.results if so_far is not None else shown(given, named)
        words = GoalWords(
            goal=step or goal,
            conversation="\n".join([compose_history(inputs.summary, inputs.history), *([goal] if step else [])]),
            found="\n".join([inputs.memory, attachments, results]),
            folders=inputs.folders,
            looked=bool(given.entries) or (so_far is not None and so_far.looked),
            used_devices=given.devices(),
        )
        if so_far is not None:  # the tools it used are needed again
            needed = catalogue.hidden_tools(_names_in(so_far.script))
            inputs, catalogue = self._widened(inputs, requester, needed)
        first_call = so_far.next_call if so_far is not None else given.first_call
        seen = _Seen(so_far, results, lines_of(named, catalogue), may_continue, scheduled_scripts)
        this_device = ThisDevice(words.goal, words.conversation)
        talk: list[LLMMessage] = []
        corrections = lookups = 0
        hinted = searched = False
        # Only a first script of a goal of its own: a correction or a later step that says "I can't" is believed.
        may_search = self._decomposer.tool_search.on_refusal and so_far is None and not given.entries and not step
        usable: WrittenScript | None = None  # had nothing wrong but the hint to read; taken when nothing better comes
        while True:
            messages = [*self._prompt(goal, inputs, catalogue, attachments, span, seen), *talk]
            answer = await self._ask(messages, context, span)
            wanted = _LOOKUP.findall(answer) if not _BLOCK.search(answer) else []
            if wanted and lookups < MAX_LOOKUPS:
                lookups += 1
                inputs, catalogue = self._widened(inputs, requester, catalogue.hidden_tools(wanted))
                note = "These tools are described above now. Write the whole script."
                talk += [_said("assistant", answer), _said("user", note)]
                continue
            meant = this_device.settle(up_to_more(script_in(answer)), catalogue)
            text = with_own_names(meant.text, catalogue) if meant.issue is None else meant.text
            used = used_in(text, named) if meant.issue is None else []
            whole = with_given(text, used)
            labels = [one.label for one in used]
            parse = partial(parse_script, names=catalogue, limits=self._limits, first_call=first_call, given=labels)
            program = [meant.issue] if meant.issue is not None else parse(whole)
            if isinstance(program, Program):
                whole = kept_in_documents(whole, program, catalogue, words.goal, parse)
                program = parse(whole)
            if isinstance(program, Program):
                whole = with_lists_taken_out(whole, program, catalogue, parse)
                program = parse(whole)
            issues = program if isinstance(program, list) else check_tools(program, catalogue, words)
            if used:
                issues = [*issues, *made_again(whole, used)]
            if isinstance(program, Program) and program.wants_more and not (may_continue and program.calls):
                issues = [*issues, _end_issue(NOTHING_TO_SEE if may_continue else NO_MORE, program)]
            written = None
            if not issues and isinstance(program, Program):
                written = WrittenScript(whole, program, catalogue, inputs, corrections, may_continue, given)
                issues = await look(written) if look is not None else []
            if isinstance(program, Program) and not hinted:
                if hint := _hint(program, words, results, may_continue):
                    hinted = True
                    usable = None if issues else written
                    issues = [*issues, hint]
            if may_search and not searched and corrections < MAX_CORRECTIONS and written is not None and not issues:
                if _only_refuses(written.program, text):
                    searched = True
                    found = await self._decomposer.search_tools(
                        goal, inputs.capabilities, catalogue.shown_capabilities(), SearchAskedBy.CODE, span
                    )
                    if found:  # the refusal stays usable: it is the answer when nothing better comes
                        usable = written
                        corrections += 1
                        inputs, catalogue = self._widened(inputs, requester, found)
                        talk += [_said("assistant", answer), _said("user", LOOK_AGAIN)]
                        continue
            if used:  # the model does not see the line above its script
                issues = [_one_line_up(issue) for issue in issues]
            if written is not None and not issues:
                return written
            if corrections >= MAX_CORRECTIONS:
                if usable is not None:
                    return usable
                raise ScriptNotWritten(issues, corrections)
            corrections += 1
            # A name that was guessed is the usual mistake, so the real descriptions go along with the correction.
            inputs, catalogue = self._widened(inputs, requester, catalogue.hidden_tools(_names_in(text)))
            if any(issue.code is ScriptErrorCode.EMPTY for issue in issues):
                talk.append(_said("user", NOTHING_WRITTEN))  # shown its empty answer, a model writes it again
            else:
                talk += [_said("assistant", answer), _said("user", correction(issues))]

    @staticmethod
    def _widened(
        inputs: PlanningInputs, requester: str | None, capabilities: Iterable[str]
    ) -> tuple[PlanningInputs, ScriptCatalogue]:
        """The same inputs with these tools described as well."""
        more = {name: inputs.capabilities[name] for name in capabilities if name in inputs.capabilities}
        wider = inputs.model_copy(update={"shown": {**inputs.shown, **more}})
        return wider, ScriptCatalogue(wider, requester)

    def _prompt(
        self,
        goal: str,
        inputs: PlanningInputs,
        catalogue: ScriptCatalogue,
        attachments: str,
        span: Any,
        seen: _Seen,
    ) -> list[LLMMessage]:
        """The rules and tools as the system message, what belongs to this request as the user's."""
        guarded = self._decomposer.prompt_guard.inspect_request(
            user_text=goal,
            memory_block=inputs.memory,
            history_block=compose_history(inputs.summary, inputs.history),
            tool_results_block=seen.results,
            span=span,
        )
        prompt = self._decomposer.prompts.get(SCRIPT_PROMPT_ID).render(
            device_tools=catalogue.tool_lines(on_a_device=True),
            common_tools=catalogue.tool_lines(on_a_device=False),
            other_tools=catalogue.other_lines(),
            hidden_families=catalogue.hidden_families(),
            temporary_files=catalogue.is_tool(f"{TEMP}.{OPEN}"),
            devices_block=catalogue.device_lines() or "- none is online",
            guides_block=inputs.guides,
            situation_block=inputs.situation,
            names_block=render_names(inputs.known_names, device_names(inputs.devices)),
            lessons_block=render_hints(inputs.repair_hints, _names_of(catalogue)),
            memory_block=guarded.memory_block,
            history_block=guarded.history_block,
            attachments_block=attachments,
            local_time=local_time_text(datetime.now(UTC), inputs.timezone),
            requester=catalogue.requester.name if catalogue.requester else "",
            goal=guarded.user_text,
            script_so_far=_harmless(seen.so_far.script) if seen.so_far is not None else "",
            results_so_far=guarded.tool_results_block,
            given_names=seen.names,
            scheduled_scripts=seen.scheduled_scripts,
            may_continue=seen.may_continue,
            reason=seen.so_far.reason.value if seen.so_far is not None else "",
        )
        rules, _, request = prompt.partition(CONTEXT_HEADING)
        return [_said("system", rules.rstrip()), _said("user", request)]

    async def _ask(self, messages: list[LLMMessage], context: Mapping[str, Any], span: Any) -> str:
        """One model call. An empty answer stays empty: the response guard would make a sentence of it."""
        budget = self._decomposer.max_tokens
        response = await self._decomposer.llm.generate_request(
            LLMRequest(messages=messages, temperature=TEMPERATURE, max_tokens=budget),
            route=LLMRouteName.PLANNER_SCRIPT,
        )
        text = _THINK.sub("", response.content or "").strip()
        if not text:
            return ""
        return self._decomposer.prompt_guard.sanitize_response(
            raw_text=text, span=span, request_id=context.get("request_id"), is_script=True
        ).clean_text


def _only_refuses(program: Program, text: str) -> bool:
    """Does the script call nothing and print that it cannot be done?"""
    if program.calls:
        return False
    said = [
        node.value
        for call in ast.walk(ast.parse(text))
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "print"
        for argument in call.args
        for node in ast.walk(argument)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    return opens_with_refusal(" ".join(said))


def script_in(answer: str) -> str:
    """The script in the model's answer. An answer in plain words becomes a script that says them."""
    block = _BLOCK.search(answer)
    if block is not None:
        return block.group(1).strip()
    opened = _OPEN_BLOCK.search(answer)  # cut off before the closing ```
    text = (answer[opened.end() :] if opened else answer).strip()
    if opened or not text or _is_python(text) or _names_in(text):
        return text
    return f"print({text!r})"


def up_to_more(text: str) -> str:
    """A script without what stands behind its ``more(...)``. That never runs, and models like to write how they think it
    goes on: with a made-up result, or with names that do not exist, which would get the whole script refused."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return text  # told when it is checked
    for statement in tree.body:
        match statement:
            case ast.Expr(value=ast.Call(func=ast.Name(id=name))) if name == MORE:
                return "\n".join(text.split("\n")[: statement.end_lineno])
            case ast.FunctionDef(name=name) | ast.Assign(targets=[ast.Name(id=name)]) if name == MORE:
                return text  # the script's own
    return text


def _is_python(text: str) -> bool:
    try:
        ast.parse(text)
    except (SyntaxError, ValueError):
        return False
    return True


def _names_in(text: str) -> list[str]:
    """Dotted names that are called, and the names in front of them."""
    return sorted(set(re.findall(r"\b([A-Za-z_]\w*(?:\.\w+)+)\s*\(", text)))


def given_results(context: Mapping[str, Any]) -> GivenResults:
    """What the steps before this one returned; empty for a goal of its own."""
    found = context.get(GIVEN_CONTEXT_KEY)
    return found if isinstance(found, GivenResults) else GivenResults()


def _one_line_up(issue: ScriptIssue) -> ScriptIssue:
    return issue.model_copy(update={"line": max(1, issue.line - 1)})


def correction(issues: Sequence[ScriptIssue]) -> str:
    """What the model gets back for a script that was refused."""
    lines = "\n".join(f"- {_told(issue)}" for issue in issues[:MAX_ISSUES_TOLD])
    return f"The script was refused:\n{lines}\nAnswer with the whole corrected script."


def _told(issue: ScriptIssue) -> str:
    return f"line {issue.line}: {issue.text}" + (f"; {issue.hint}" if issue.hint else "")


def _end_issue(text: str, program: Program) -> ScriptIssue:
    """A mistake of the line with `more(...)`."""
    line = min(getattr(node, "lineno", 1) for node, one in program.references.items() if one.name == MORE)
    return _wrong_use(text, line)


def _hint(program: Program, words: GoalWords, results: str, may_continue: bool) -> ScriptIssue | None:
    """What the model should think about once more. It is no mistake: the same script again is taken."""
    if words.looked and (known := answer_in_question(program, results)):
        return _wrong_use(USE_IT.format(known[0]), known[1])
    if program.wants_more or not (may_continue or words.looked):
        return None
    criterion = invented_criterion(program, words.said)
    return _wrong_use((DECIDE if words.looked else READ_INSTEAD).format(criterion[0]), criterion[1]) if criterion else None


def _wrong_use(text: str, line: int) -> ScriptIssue:
    return ScriptIssue(code=ScriptErrorCode.WRONG_USE, line=line, text=text)


def _harmless(script: str) -> str:
    """A script of the model, which cannot end the block it is shown in."""
    return BOUNDARY_ESCAPE_RE.sub(BOUNDARY_REPLACEMENT, script).replace("```", "'''")


def _said(role: str, text: str) -> LLMMessage:
    return LLMMessage(role=role, content=text)
