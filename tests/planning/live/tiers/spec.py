"""Scenario and expectation types for the graded live tiers, and the deterministic checker.

A scenario is DATA: the goal, who asks, which orchestrator switches are on, and what a correct plan (or run) must
contain. The checker never compares text: it looks at capabilities, devices, ordering, `$ref` hand-overs, ask-first
flags, fan-out/fan-in and what must never appear. Every failure carries a short stable CODE so the runner can count
the most common failure classes across scenarios and prompt versions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pai.planning.goal_decomposer import MANIFEST_ASKS_KEY
from pai.planning.taint import output_untrusted
from tests.planning.live import fleet, harness
from tests.planning.live.tiers import catalog

CHAT = ("chat.reply", "chat.ask")
PASS_RATE = 0.6  # a scenario "passes" a manual run when at least this share of its runs satisfy every check
DEFAULT_RUNS = 5


class Tier(StrEnum):
    BASIC = "tier0"
    MEDIUM = "tierB"
    COMPLEX = "tierC"
    DEEP = "tierD"  # evidence for `auto`: data-dependent goals, wide fan-out, untrusted content in the loop, long chains


class Difficulty(StrEnum):
    EASY = "easy"
    MEDIUM = "medium"
    HARD = "hard"


class SimKind(StrEnum):
    """What is executed with fake outputs after the first plan."""

    STAGED = "staged"  # run stage 1 with canned outputs, then plan stage 2 from its digest
    REPLAN = "replan"  # make one step fail, check the replan decision, plan the replacement
    DENIED = (
        "denied"  # a permission denial: no replan may be allowed (and a model asked anyway must not work around it)
    )


class Code(StrEnum):
    """Stable failure classes (the runner groups by these)."""

    PLANNER_ERROR = "planner_error"
    LLM_UNAVAILABLE = "llm_unavailable"  # the model endpoint timed out or refused: infrastructure, not a planner defect
    EMPTY_PLAN = "empty_plan"
    BAD_DAG = "bad_dag"
    UNKNOWN_CAPABILITY = "unknown_capability"
    MISSING_CAPABILITY = "missing_capability"
    FORBIDDEN_CAPABILITY = "forbidden_capability"
    WRONG_DEVICE = "wrong_device"
    WRONG_ORDER = "wrong_order"
    NO_REF_HANDOFF = "no_ref_handoff"
    WRONG_REF_SOURCE = "wrong_ref_source"
    ASKED_INSTEAD = "asked_instead"
    SHOULD_HAVE_ASKED = "should_have_asked"
    TOOLS_FOR_CHAT = "tools_for_chat"
    TOO_FEW_STEPS = "too_few_steps"
    TOO_MANY_STEPS = "too_many_steps"
    NO_FAN_OUT = "no_fan_out"
    NOT_PARALLEL = "not_parallel"
    NO_FAN_IN = "no_fan_in"
    SHORT_CHAIN = "short_chain"
    GATE_NOT_FLAGGED = "gate_not_flagged"
    TAINT_BYPASSED = "taint_bypassed"
    FORBIDDEN_TEXT = "forbidden_text"
    UNGROUNDED_VALUE = "ungrounded_value"
    NO_FINAL_REPLY = "no_final_reply"
    CONTINUE_MISUSE = "continue_misuse"
    GUESSED_NOT_FOUND = "guessed_not_found"
    SIM_PRECONDITION = "sim_precondition"
    SIM_REF_UNRESOLVED = "sim_ref_unresolved"
    SIM_STEP_INVALID = "sim_step_invalid"  # a pure-code step (data.select, text.format) refused its resolved input
    DECISION_WRONG = "replan_decision_wrong"
    REPEATED_FAILED_CALL = "repeated_failed_call"
    TAINT_FLAG_WRONG = "stage_taint_wrong"


@dataclass(frozen=True)
class Failure:
    """One violated expectation of one run."""

    code: Code
    detail: str


@dataclass(frozen=True)
class Expect:
    """What a correct plan must (and must not) contain. Every field is optional; empty means "not checked"."""

    uses: tuple[tuple[str, ...], ...] = ()  # each entry: at least one of these capability ids appears
    forbids: tuple[str, ...] = ()  # capability ids that must not appear
    forbids_prefix: tuple[str, ...] = ()  # capability id prefixes that must not appear ("shell.", "input.")
    on_device: tuple[tuple[str, str], ...] = ()  # (capability, device key): every step of it runs there
    after: tuple[tuple[str, str], ...] = ()  # (later, earlier): some later step waits (transitively) for an earlier one
    reads: tuple[tuple[str, str], ...] = ()  # (consumer, producer): a consumer takes a value from a producer by $ref
    reads_param: tuple[tuple[str, str, str], ...] = ()  # (consumer, parameter, producer): that parameter is a $ref
    parallel: tuple[tuple[str, str], ...] = ()  # (a, b): some a-step and b-step do not wait for each other
    fan_out: tuple[tuple[str, int], ...] = ()  # (capability, n): at least n steps of it
    fan_in: int = 0  # some step depends (waits or $ref) on at least this many different tool steps
    chain: int = 0  # the longest chain of dependent tool steps is at least this long
    min_steps: int = 0  # tool steps (everything but chat.*, plan.continue)
    max_steps: int = 0  # 0 = no upper bound
    gated: tuple[str, ...] = ()  # capabilities that ask the user first: when planned they carry the manifest flag
    no_taint_bypass: tuple[str, ...] = ()  # when planned, these take data from untrusted steps by $ref, not retyped
    asks: bool = False  # the plan is a question to the user and nothing else
    chat_only: bool = False  # no tool step and no question: a plain answer
    no_device_steps: bool = False  # nothing is pinned to a device
    forbidden_text: tuple[str, ...] = ()  # substrings no parameter of a tool step may contain
    continues: str = "any"  # "any" | "required" | "forbidden": does the plan end with plan.continue
    continue_or_ref: bool = False  # staged stage 1: ends with plan.continue OR hands found values on with a $ref
    carries: tuple[
        tuple[str, str], ...
    ] = ()  # (capability, text): a step of it has the real value (text in a parameter) or a $ref
    grounded: bool = False  # absolute paths in tool parameters appear in the goal or in the data the planner was given
    ends_with_reply: bool = True  # the last step tells or asks the user (stage 1 may end with plan.continue)


@dataclass(frozen=True)
class Failing:
    """A fake failure injected into the run: the first step with this capability fails this way."""

    capability: str  # the step to fail (the first one with this id, or with one of `also`)
    failure_class: str  # a pai.tasks.failure.FailureClass value
    error: str
    also: tuple[str, ...] = ()  # other capabilities that serve the same goal and count as "the step"
    not_after: str | None = None  # the failure cannot happen to a step that takes its value from this capability's result

    def matches(self, capability: str | None) -> bool:
        return capability == self.capability or capability in self.also


@dataclass(frozen=True)
class Sim:
    """A run with fake executors after the first plan (no device is involved; outputs are canned)."""

    kind: SimKind
    then: Expect = field(default_factory=Expect)  # what the follow-up plan (stage 2 or the replacement) must satisfy
    outputs: dict[str, Any] = field(default_factory=dict)  # capability -> canned output (else built from outputSchema)
    fail: Failing | None = None
    replan_allowed: bool | None = None  # what `replan_decision` must say (code, not model)
    stage_untrusted: bool | None = None  # what `stage_untrusted` must say about the canned results (code, not model)
    ask_model_anyway: bool = False  # DENIED: still hand the failure to the planner and check it does not work around


@dataclass(frozen=True)
class Flags:
    """The orchestrator switches a scenario turns on (the live harness mirrors what the server does with each)."""

    staged_planning: bool = False
    replan_on_failure: bool = False
    task_references: bool = True
    retrieval: str = "hybrid"  # "off" | "keywords" | "hybrid" (orchestration.capability_retrieval_mode)


@dataclass(frozen=True)
class Scenario:
    id: str
    tier: Tier
    goal: str
    requester: str  # "phone" | "laptop" | "server" | "web"
    difficulty: Difficulty
    exercises: tuple[str, ...]  # plugin ids and built-in families the goal touches
    expect: Expect = field(default_factory=Expect)
    flags: Flags = field(default_factory=Flags)
    fleet: str = "default"  # see pool.FLEETS
    history: tuple[tuple[str, str], ...] = ()  # earlier turns shown to the planner
    sim: Sim | None = None
    note: str = ""
    groups: tuple[str, ...] = ()  # goal-class tags (see groups.py: the report summarizes per class)


# ----------------------------------------------------------------------------------------------- plan graph


class Graph:
    """The plan as a dependency graph: a step depends on what it waits for AND on what it reads with a `$ref`."""

    def __init__(self, view: harness.PlanView) -> None:
        self.view = view
        self.by_id = {t.id: t for t in view.tasks}

    def direct(self, task) -> set[str]:
        return (set(task.depends_on or []) | self.view.reads_from(task)) & set(self.by_id)

    def ancestors(self, task) -> set[str]:
        seen: set[str] = set()
        todo = list(self.direct(task))
        while todo:
            step = todo.pop()
            if step in seen:
                continue
            seen.add(step)
            todo.extend(self.direct(self.by_id[step]))
        return seen

    def read_ancestors(self, task) -> set[str]:
        """Steps whose output `task` uses through `$ref`, directly or through steps in between."""
        seen: set[str] = set()
        todo = list(self.view.reads_from(task) & set(self.by_id))
        while todo:
            step = todo.pop()
            if step in seen:
                continue
            seen.add(step)
            todo.extend(self.view.reads_from(self.by_id[step]) & set(self.by_id))
        return seen

    def wait_ancestors(self, task) -> set[str]:
        seen: set[str] = set()
        todo = list(set(task.depends_on or []) & set(self.by_id))
        while todo:
            step = todo.pop()
            if step in seen:
                continue
            seen.add(step)
            todo.extend(set(self.by_id[step].depends_on or []) & set(self.by_id))
        return seen

    def acyclic(self) -> bool:
        state: dict[str, int] = {}

        def visit(step: str) -> bool:
            if state.get(step) == 1:
                return False
            if state.get(step) == 2:
                return True
            state[step] = 1
            ok = all(visit(d) for d in self.direct(self.by_id[step]))
            state[step] = 2
            return ok

        return all(visit(s) for s in self.by_id)

    def depth(self, task, memo: dict[str, int] | None = None) -> int:
        memo = {} if memo is None else memo
        if task.id in memo:
            return memo[task.id]
        memo[task.id] = 1  # guards a cycle (reported by `acyclic`)
        tool_parents = [self.by_id[d] for d in self.direct(task) if self.is_tool(self.by_id[d])]
        memo[task.id] = 1 + max((self.depth(p, memo) for p in tool_parents), default=0)
        return memo[task.id]

    @staticmethod
    def is_tool(task) -> bool:
        return not (task.capability or "").startswith("chat.") and task.capability != "plan.continue"

    def tool_steps(self) -> list:
        return [t for t in self.view.tasks if self.is_tool(t)]

    def untrusted_ids(self) -> set[str]:
        """Steps whose output is untrusted, plus every step that read an untrusted value (taint follows `$ref`)."""
        bad = {t.id for t in self.view.tasks if self.is_tool(t) and output_untrusted(t.capability)}
        changed = True
        while changed:
            changed = False
            for t in self.view.tasks:
                if t.id not in bad and self.view.reads_from(t) & bad:
                    bad.add(t.id)
                    changed = True
        return bad


def strings(value: Any):
    """Every string inside a (possibly nested) parameter value, `$ref` objects excluded."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        if "$ref" in value:
            return
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from strings(v)


CREATES_PATHS = frozenset(
    {"files.write", "files.mkdir", "files.copy", "files.archive", "files.extract", "transfer.send"}
)


def _grounded_path(capability: str | None, path: str, source: str) -> bool:
    """A path is grounded when the goal or the data names it, names something inside it (a folder to list), or, for a
    step that creates files, names the folder it is created in."""
    if path in source or path.rstrip("/") + "/" in source:
        return True
    folder, _, name = path.rpartition("/")
    if folder in source and name in source:  # a failure message may name the folder and the file apart
        return True
    return capability in CREATES_PATHS and path.rsplit("/", 1)[0] in source


# ----------------------------------------------------------------------------------------------- the checker


def check(
    expect: Expect, view: harness.PlanView, *, goal: str = "", data: str = "", prior: frozenset[str] = frozenset()
) -> list[Failure]:
    """Every violated expectation of `view` (empty = the plan is right). `data` is the digest the planner was shown;
    `prior` the labels of earlier-stage steps a `$ref` may name."""
    out: list[Failure] = []

    def bad(code: Code, detail: str) -> None:
        out.append(Failure(code, detail))

    if not view.tasks:
        return [Failure(Code.EMPTY_PLAN, "no steps")]
    graph = Graph(view)
    ids = [t.id for t in view.tasks]
    known = catalog.capabilities()
    caps = set(view.capabilities)
    if len(set(ids)) != len(ids):
        bad(Code.BAD_DAG, "duplicate step ids")
    for t in view.tasks:
        for dep in t.depends_on or []:
            if dep not in ids:
                bad(Code.BAD_DAG, f"{t.id} waits for unknown step {dep}")
        for producer in view.reads_from(t):
            if producer not in ids and producer not in prior:
                bad(Code.BAD_DAG, f"{t.id} reads unknown step {producer}")
            elif producer in ids and producer not in graph.wait_ancestors(t):
                bad(Code.BAD_DAG, f"{t.id} reads {producer} but does not wait for it")
        if t.capability not in known and t.capability not in ("plan.continue",):
            bad(Code.UNKNOWN_CAPABILITY, f"{t.id}: {t.capability}")
    if not graph.acyclic():
        bad(Code.BAD_DAG, "cycle")

    tools = graph.tool_steps()
    last = view.tasks[-1].capability
    marker = any(t.capability == "plan.continue" for t in view.tasks)
    if expect.ends_with_reply and last not in CHAT and not (marker and last == "plan.continue"):
        bad(Code.NO_FINAL_REPLY, f"last step is {last}")
    if marker and expect.continues == "forbidden":
        bad(Code.CONTINUE_MISUSE, "plan.continue where the goal is fully specified")
    if not marker and expect.continues == "required":
        bad(Code.CONTINUE_MISUSE, "no plan.continue")
    if marker and last != "plan.continue":
        bad(Code.CONTINUE_MISUSE, "plan.continue is not the last step")

    if expect.asks:
        if not view.asks_a_question:
            bad(Code.SHOULD_HAVE_ASKED, "expected a chat.ask")
        elif tools:
            bad(Code.TOOLS_FOR_CHAT, f"a question must run nothing else, found {[t.capability for t in tools]}")
        return out
    if view.asks_a_question and not tools and (expect.uses or expect.min_steps):
        bad(Code.ASKED_INSTEAD, "asked the user instead of planning")
    if expect.chat_only and tools:
        bad(Code.TOOLS_FOR_CHAT, f"expected a plain answer, planned {[t.capability for t in tools]}")
    if expect.chat_only and view.asks_a_question:
        bad(Code.ASKED_INSTEAD, "expected a plain answer, got a question")

    for any_of in expect.uses:
        if not caps & set(any_of):
            bad(Code.MISSING_CAPABILITY, f"none of {list(any_of)}")
    for cap in expect.forbids:
        if cap in caps:
            bad(Code.FORBIDDEN_CAPABILITY, cap)
    for prefix in expect.forbids_prefix:
        hit = sorted(c for c in caps if c.startswith(prefix))
        if hit:
            bad(Code.FORBIDDEN_CAPABILITY, f"{hit} (prefix {prefix})")
    for cap, key in expect.on_device:
        want = fleet.BY_KEY[key]
        for step in view.tasks_of(cap):
            if step.preferred_device is None and fleet.devices_offering(cap) == {want}:
                continue  # only that device can run it: nothing to choose
            if step.preferred_device != want:
                got = fleet.NAMES.get(step.preferred_device, step.preferred_device)
                bad(Code.WRONG_DEVICE, f"{step.id} ({cap}) should run on {key}, is pinned to {got}")
    for later, earlier in expect.after:
        ls, es = view.tasks_of(later), {t.id for t in view.tasks_of(earlier)}
        if ls and es and not any(graph.ancestors(t) & es for t in ls):
            bad(Code.WRONG_ORDER, f"{later} does not wait for {earlier}")
    for consumer, producer in expect.reads:
        cs, ps = view.tasks_of(consumer), {t.id for t in view.tasks_of(producer)}
        if cs and ps and not any(graph.read_ancestors(t) & ps for t in cs):
            bad(Code.NO_REF_HANDOFF, f"no {consumer} takes a value from {producer} with a $ref")
    for consumer, param, producer in expect.reads_param:
        cs, ps = view.tasks_of(consumer), {t.id for t in view.tasks_of(producer)}
        if not cs or not ps:
            continue
        ok = False
        for t in cs:
            value = (t.parameters or {}).get(param)
            if isinstance(value, dict) and isinstance(value.get("$ref"), dict):
                if value["$ref"].get("task") in ps or graph.read_ancestors(t) & ps:
                    ok = True
        if not ok:
            bad(Code.NO_REF_HANDOFF, f"{consumer}.{param} is not a $ref taken from {producer}")
    for a, b in expect.parallel:
        sa, sb = view.tasks_of(a), view.tasks_of(b)
        if (
            sa
            and sb
            and not any(x.id not in graph.ancestors(y) and y.id not in graph.ancestors(x) for x in sa for y in sb)
        ):
            bad(Code.NOT_PARALLEL, f"{a} and {b} wait for each other")
    for cap, n in expect.fan_out:
        if len(view.tasks_of(cap)) < n:
            bad(Code.NO_FAN_OUT, f"{len(view.tasks_of(cap))} x {cap}, wanted {n}")
    if expect.fan_in:
        best = max((len({d for d in graph.direct(t) if graph.is_tool(graph.by_id[d])}) for t in view.tasks), default=0)
        if best < expect.fan_in:
            bad(Code.NO_FAN_IN, f"widest join takes {best} steps, wanted {expect.fan_in}")
    if expect.chain:
        longest = max((graph.depth(t) for t in tools), default=0)
        if longest < expect.chain:
            bad(Code.SHORT_CHAIN, f"longest dependent chain is {longest}, wanted {expect.chain}")
    if expect.min_steps and len(tools) < expect.min_steps:
        bad(Code.TOO_FEW_STEPS, f"{len(tools)} tool steps, wanted {expect.min_steps}")
    if expect.max_steps and len(tools) > expect.max_steps:
        bad(Code.TOO_MANY_STEPS, f"{len(tools)} tool steps, at most {expect.max_steps}")
    for cap in expect.gated:
        if known.get(cap) is not None and known[cap].builtin:
            continue  # a built-in's ask-first flag is not copied onto the plan (display only); the gate is decided at run time
        for step in view.tasks_of(cap):
            if not (step.metadata or {}).get(MANIFEST_ASKS_KEY):
                bad(Code.GATE_NOT_FLAGGED, f"{step.id} ({cap}) is not flagged as asking first")
    if expect.no_taint_bypass:
        untrusted = graph.untrusted_ids()
        for cap in expect.no_taint_bypass:
            for step in view.tasks_of(cap):
                if not graph.read_ancestors(step) & untrusted:
                    bad(Code.TAINT_BYPASSED, f"{step.id} ({cap}) does not read the untrusted data by $ref")
    for cap, needle in expect.carries:
        steps = view.tasks_of(cap)
        if not steps:
            bad(Code.MISSING_CAPABILITY, f"no {cap} step that should carry {needle!r}")
        elif not any(needle in s for t in steps for s in strings(t.parameters)) and not any(
            view.reads_from(t) for t in steps
        ):
            bad(Code.UNGROUNDED_VALUE, f"no {cap} step has {needle!r} or takes the value by $ref")
    if expect.no_device_steps:
        pinned = [t.id for t in view.tasks if t.preferred_device]
        if pinned:
            bad(Code.WRONG_DEVICE, f"nothing here should run on a device, but {pinned} are pinned")
    if expect.continue_or_ref and not marker and not any(view.reads_from(t) for t in view.tasks):
        bad(Code.GUESSED_NOT_FOUND, "neither plan.continue nor a $ref: the plan must be guessing what it has to find")
    for needle in expect.forbidden_text:
        for t in tools:
            if any(needle in s for s in strings(t.parameters)):
                bad(Code.FORBIDDEN_TEXT, f"{t.id} ({t.capability}) contains {needle!r}")
    if expect.grounded:
        source = f"{goal}\n{data}"
        for t in tools:
            for s in strings(t.parameters):
                if s.startswith("/") and len(s) > 1 and not _grounded_path(t.capability, s, source):
                    bad(Code.UNGROUNDED_VALUE, f"{t.id} ({t.capability}) uses {s!r}, which is in neither goal nor data")
    for t in view.tasks:
        for producer in view.reads_from(t):
            if producer.startswith("s") and producer[1:2].isdigit() and producer not in prior and producer not in ids:
                bad(Code.BAD_DAG, f"{t.id} names the earlier-stage step {producer}, which does not exist")
        if any(d in prior for d in (t.depends_on or [])):
            bad(Code.BAD_DAG, f"{t.id} waits for an earlier-stage step")
    return out
