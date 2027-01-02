"""Task-to-task references (Phase 1 of design_docs/01_orchestration/dag_planner/task_references_design.md).

A planner may write, as the WHOLE value of a task parameter, a reference to an earlier task's output:

    "content": {"$ref": {"task": "task_2", "path": "/text"}}

`path` is an optional JSON Pointer (RFC 6901) into the output; omitted = the whole output. The DAG scheduler replaces the
reference with the real value just before the task runs, so authorization, the confirmation dialog and the audit log all
see the final parameters. This module is pure (no I/O) and never calls a model.

Phase 1 scope: inline values only (text, json, number, boolean, list). Files and raw bytes are refused
(`reference_kind_unsupported`); they arrive with the artifact store in Phase 2. References are top-level parameter values
only (no nesting, no string templating).
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pai.orchestration.builtin_metadata import literal_parameters
from pai.planning.large_values import largest_value
from pai.security.consent.binding import BOUND_PARAMETERS
from pai.tasks.values import ValueKind, describe_output
from pai_trace.sensitive import referenced_parameters

REF_KEY = "$ref"
#: `{"$item": "/pointer"}`: the current item of a `foreach` task (design PAI-ORCH-006, planning/foreach.py).
ITEM_KEY = "$item"
#: A value PAI works out from a script when the results it needs are there: ``{"$computed": "<its text>"}``. Written by the
#: compiler only (planning/script/compile.py); the text is for people and is never run.
COMPUTED_KEY = "$computed"
#: Where a fan-out step's output keeps one entry per item, in input order (`foreach.ForeachResult.results`).
FANOUT_RESULTS_KEY = "results"
#: The value a `collect` slot holds for an item that failed or has no value at the path: the gap stays visible.
GAP_KEY = "_error"
#: Of one step. Each value is bounded (large_values) and taints the step on its own, so this only bounds the work.
MAX_REFS_PER_TASK = 12
MAX_POINTER_LEN = 200
_BOTH_COORDINATES = re.compile(r"/lat(?:itude)?\s*,\s*(?:lng:|lon:)?\s*/?(?:lng|lon|longitude)")
_REF_INSIDE_TEXT = re.compile(r'\$ref(?:\s*\(\s*"?[\w-]+|"?\s*:\s*\{\s*"?task"?\s*:)')

#: Control-plane capabilities: what they do is decided by their parameters, so those must be literals the user can see.
NO_REF_FAMILIES = ("shell.", "input.", "keyboard.", "computer.", "transfer.", "agent.", "chat.", "schedule.", "watch.")
#: Parameters that choose WHERE something goes: never filled from another task's output.
NO_REF_PARAMETERS = frozenset({"device", "device_id", "to_device", "from_device", "target_device", "preferred_device"})

_SCHEMA_TYPES = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
}
_SUPPORTED_KINDS = {ValueKind.TEXT, ValueKind.JSON, ValueKind.NUMBER, ValueKind.BOOLEAN, ValueKind.LIST}

#: Metadata key (set by the planner from the capability schema, never by the model) with each referenced parameter's
#: declared JSON-schema type, so the value can be type-checked when it is known.
EXPECTED_TYPES_KEY = "ref_param_types"


_MAX_REF_SCAN_DEPTH = 8


class Aggregator(StrEnum):
    """How a later task reads the results of a fan-out step (ADR-0003: a fixed code table, never planner logic)."""

    COLLECT = "collect"  # the value at `path` of every item's result, in input order; a failed item is a gap


# An index into a list the earlier step returned EMPTY ("summarize the first document" when there are none).
EMPTY_LIST_CODE = "reference_empty"


class RefError(ValueError):
    """A reference that is invalid, refused, or could not be resolved. `code` is stable; the message is for people."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True)
class TaskRef:
    """One parsed `$ref`: the producing step, a JSON Pointer into its output and, for a fan-out step, the aggregator."""

    task: str
    pointer: str = ""
    aggregate: Aggregator | None = None

    def to_dict(self) -> dict[str, Any]:
        """The `$ref` object as a plan writes it."""
        body: dict[str, Any] = {"task": self.task, **({"path": self.pointer} if self.pointer else {})}
        if self.aggregate is not None:
            body["aggregate"] = self.aggregate.value
        return {REF_KEY: body}


def is_ref(value: Any) -> bool:
    return isinstance(value, dict) and REF_KEY in value


def parse_ref(value: Any) -> TaskRef:
    """`{"$ref": {"task": "<id>", "path": "/json/pointer"}}` exactly; anything else is invalid."""
    if not isinstance(value, dict) or set(value) != {REF_KEY} or not isinstance(value[REF_KEY], dict):
        raise RefError("reference_invalid", f'a reference is exactly {{"{REF_KEY}": {{"task": ..., "path": ...}}}}')
    body = value[REF_KEY]
    extra = set(body) - {"task", "path", "aggregate"}
    task, path = body.get("task"), body.get("path", "")
    if extra or not isinstance(task, str) or not task or not isinstance(path, str):
        raise RefError(
            "reference_invalid", 'a reference has a "task" id, an optional "path" string and an optional "aggregate"'
        )
    aggregate = _parse_aggregate(body.get("aggregate"))
    if path and not path.startswith("/"):
        raise RefError("reference_invalid", f'path {path!r} must be a JSON Pointer starting with "/"')
    if len(path) > MAX_POINTER_LEN:
        raise RefError("reference_invalid", "path is too long")
    if sum(1 for t in path.split("/")[1:] if t == WILDCARD) > 1:
        raise RefError("reference_invalid", f'path {path!r} may contain at most one "{WILDCARD}"')
    return TaskRef(task=task, pointer=path, aggregate=aggregate)


def _parse_aggregate(value: Any) -> Aggregator | None:
    """The registered aggregator a reference names (None when it names none); anything else is refused."""
    if value is None:
        return None
    try:
        return Aggregator(value) if isinstance(value, str) else Aggregator(str(value))
    except ValueError:
        known = ", ".join(a.value for a in Aggregator)
        raise RefError("reference_invalid", f"aggregate {value!r} is not one of: {known}") from None


def _contains_ref(value: Any, depth: int = 0) -> bool:
    if depth > _MAX_REF_SCAN_DEPTH:
        return False
    if isinstance(value, dict):
        return REF_KEY in value or any(_contains_ref(v, depth + 1) for v in value.values())
    if isinstance(value, list):
        return any(_contains_ref(v, depth + 1) for v in value)
    return False


def _contains_item(value: Any, depth: int = 0) -> bool:
    if depth > _MAX_REF_SCAN_DEPTH:
        return False
    if isinstance(value, dict):
        return ITEM_KEY in value or any(_contains_item(v, depth + 1) for v in value.values())
    if isinstance(value, list):
        return any(_contains_item(v, depth + 1) for v in value)
    return False


def contains_reference(parameters: Any) -> bool:
    """True when any parameter value (at any depth) holds a reference or a fan-out item. For callers that do not
    support them (a scheduled action has no plan to read from)."""
    return isinstance(parameters, Mapping) and any(_contains_ref(v) or _contains_item(v) for v in parameters.values())


def computed(text: str) -> dict[str, str]:
    """The placeholder of a parameter that a script works out later."""
    return {COMPUTED_KEY: text}


def is_computed(value: Any) -> bool:  # Any: a parameter value
    """True for a ``{"$computed": ...}`` placeholder."""
    return isinstance(value, dict) and set(value) == {COMPUTED_KEY}


def is_item(value: Any) -> bool:
    """True for a `{"$item": ...}` value."""
    return isinstance(value, dict) and ITEM_KEY in value


def parse_item(value: Any) -> str:
    """`{"$item": "/json/pointer"}` exactly (`""` = the whole item); the pointer into the current item."""
    if not isinstance(value, dict) or set(value) != {ITEM_KEY}:
        raise RefError("reference_invalid", f'an item is exactly {{"{ITEM_KEY}": "/pointer"}}')
    pointer = value[ITEM_KEY]
    if pointer is None:
        pointer = ""
    if not isinstance(pointer, str) or (pointer and not pointer.startswith("/")):
        raise RefError(
            "reference_invalid", f'{ITEM_KEY} is a JSON Pointer starting with "/" (or "" for the whole item)'
        )
    if len(pointer) > MAX_POINTER_LEN or WILDCARD in pointer.split("/")[1:]:
        raise RefError("reference_invalid", f"{ITEM_KEY} {pointer!r} is too long or holds {WILDCARD!r}")
    return pointer


def find_items(parameters: Mapping[str, Any]) -> dict[str, str]:
    """The `$item` values among a task's top-level parameters: parameter -> pointer into the item. Nested ones are
    errors (an item is a whole parameter value, like a reference)."""
    items: dict[str, str] = {}
    for key, value in (parameters or {}).items():
        if is_item(value):
            items[key] = parse_item(value)
        elif not is_ref(value) and _contains_item(value):
            raise RefError("reference_invalid", f"parameter {key!r}: an item must be the whole value, not nested")
    return items


def item_pointer(list_pointer: str, index: int, pointer: str) -> str:
    """The pointer, in the producer's output, of `pointer` inside item `index` of the list at `list_pointer`."""
    return f"{list_pointer}/{index}{pointer}"


def find_refs(parameters: Mapping[str, Any]) -> dict[str, TaskRef]:
    """The references among a task's top-level parameters. Nested references and too many of them are errors."""
    refs: dict[str, TaskRef] = {}
    for key, value in (parameters or {}).items():
        if is_ref(value):
            refs[key] = parse_ref(value)
        elif _contains_ref(value):
            raise RefError("reference_invalid", f"parameter {key!r}: a reference must be the whole value, not nested")
    if len(refs) > MAX_REFS_PER_TASK:
        raise RefError("reference_invalid", f"at most {MAX_REFS_PER_TASK} references per task")
    return refs


def with_whole_position(capability: str, parameters: dict[str, Any]) -> dict[str, Any]:
    """A maps position given as both of its coordinates (``"/latitude, /longitude"``) means the whole result.

    A pointer names one field, so the plan would be refused; but both coordinates together can mean nothing else, and
    the whole result is what a ``maps.*`` position takes."""
    if not capability.startswith("maps."):
        return parameters
    out = dict(parameters)
    for name, value in parameters.items():
        body = value.get(REF_KEY) if is_ref(value) and set(value) == {REF_KEY} else None
        if isinstance(body, dict) and _BOTH_COORDINATES.fullmatch(str(body.get("path") or "")):
            out[name] = {REF_KEY: {k: v for k, v in body.items() if k != "path"}}
    return out


def embedded_reference_parameters(parameters: Mapping[str, Any]) -> list[str]:
    """Parameters whose text has a reference written INSIDE it (``"Disk: $ref(task_3)/entries"``).

    Nothing fills it in: the note or file would hold those characters, and the step waits for nothing. Only the forms
    that name a step count, so a JSON schema (``"$ref": "#/definitions/x"``) is still ordinary text."""
    return [k for k, v in (parameters or {}).items() if isinstance(v, str) and _REF_INSIDE_TEXT.search(v)]


def quoted_reference_parameters(parameters: Mapping[str, Any]) -> list[str]:
    """Parameters whose value is a reference written as TEXT (`"{\\"$ref\\": ...}"`, a quoted string).

    Such a value is not a reference: it would run as those characters (saved into a note, written into a file) and it
    reads no task, so taint never sees the data it stands for (live tiers, b_search_and_save_links)."""
    out: list[str] = []
    for key, value in (parameters or {}).items():
        text = value.strip() if isinstance(value, str) else ""
        if not (text.startswith("{") and REF_KEY in text):
            continue
        try:
            decoded = json.loads(text)
        except ValueError:
            continue
        if is_ref(decoded):
            out.append(key)
    return out


def server_file_to_transfer(capability: str | None, param: str, producer: str | None, pointer: str) -> bool:
    """The one allowed reference into transfer.send: `path` takes the whole file a SERVER producer made (artifact.create).
    The id is minted by the server for this user, and the transfer still asks the user every time (once only)."""
    from pai.planning.artifacts import SERVER_PRODUCERS

    return (
        capability == "transfer.send"
        and param == "path"
        and producer in SERVER_PRODUCERS
        and pointer in ("", SERVER_PRODUCERS[producer])
    )


def ref_denied(
    capability: str | None,
    param: str,
    *,
    producer: str | None = None,
    pointer: str = "",
    lenient_server_file: bool = False,
) -> str | None:
    """Why a reference may not be used for this parameter (None = allowed).

    `lenient_server_file`: the caller does not know the producer yet (the decomposer); the verifier and the scheduler
    check it with the producer."""
    cap = capability or ""
    if (
        cap == "transfer.send"
        and param == "path"
        and (lenient_server_file or server_file_to_transfer(cap, param, producer, pointer))
    ):
        return None
    if cap in BOUND_PARAMETERS or cap.startswith(NO_REF_FAMILIES):
        return (
            f"{cap} runs only with parameters the user can see in the plan, so it cannot take values from another task"
        )
    if param.lower() in NO_REF_PARAMETERS:
        return f"parameter {param!r} chooses where something goes, so it must be written in the plan"
    if param in literal_parameters(cap):
        return f"parameter {param!r} of {cap} says who receives it, so it must be written in the plan"
    return None


WILDCARD = "*"


def resolve_pointer(value: Any, pointer: str) -> Any:
    """Follow a JSON Pointer. Raises RefError(reference_unresolved) when a step does not exist.

    One extension (design_docs/01_orchestration/dag_planner/task_references_design.md, section 28): a `*` token on a LIST applies the rest of the pointer to
    every element and returns the list of results; any element that lacks the path fails the whole reference."""
    if not pointer:
        return value
    return _walk(value, [raw.replace("~1", "/").replace("~0", "~") for raw in pointer.split("/")[1:]], pointer)


def _walk(value: Any, tokens: list[str], pointer: str) -> Any:
    for i, token in enumerate(tokens):
        if isinstance(value, dict) and token in value:
            value = value[token]
        elif token == WILDCARD and isinstance(value, list):
            rest = tokens[i + 1 :]
            out = []
            for n, item in enumerate(value):
                try:
                    out.append(_walk(item, rest, pointer))
                except RefError as exc:
                    raise RefError("reference_unresolved", f"{str(exc).split(': ', 1)[-1]} (element {n})") from None
            return out
        elif isinstance(value, list) and token.isascii() and token.isdigit() and int(token) < len(value):
            value = value[int(token)]
        elif isinstance(value, list) and not value and token.isascii() and token.isdigit():
            # The earlier step found nothing (an empty list): not a plan error, and the user should hear it plainly
            # (tasks/user_errors.py `source_empty`), not "an internal planning problem".
            where = "/" + "/".join(tokens[:i]) if i else "its result"
            raise RefError(
                EMPTY_LIST_CODE,
                f"the earlier step returned an empty list at {where!r}, so {pointer!r} has nothing to use",
            )
        else:
            raise RefError(
                "reference_unresolved", f"path {pointer!r} does not exist in the output (stopped at {token!r})"
            )
    return value


def _device_data(output: Any) -> Any:
    """The result inside a device envelope, else None. Devices answer ``{"ok": true, "data": {...}}`` while a plugin's
    manifest ``outputSchema`` (and so the planner's ``result:`` line) describes only the inside."""
    if isinstance(output, dict) and "ok" in output and isinstance(output.get("data"), dict):
        return output["data"]
    return None


def resolve_in_output(output: Any, pointer: str) -> Any:
    """`resolve_pointer`, reading a device result the way its manifest describes it: inside the envelope first, then
    on the whole output, so ``/text`` and ``/data/text`` both reach a device's ``text``."""
    inner = _device_data(output)
    if inner is not None:
        try:
            return resolve_pointer(inner, pointer)
        except RefError:
            pass
    return resolve_pointer(output, pointer)


def resolve_parameters(
    parameters: Mapping[str, Any],
    outputs: Mapping[str, Any],
    *,
    expected_types: Mapping[str, str] | None = None,
    fanouts: Collection[str] = (),
    capability: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Replace each reference with the value it points to.

    `outputs` maps a completed task's SPEC id to its output. Returns (resolved parameters, input records). The records
    say where each value came from and describe it (kind, size, sha256); they never contain the value.
    `fanouts`: the spec ids of fan-out steps (`foreach`); a reference to one must name an aggregator, and only a
    reference to one may. `capability` decides how large a value may be (`large_values`).
    Raises RefError on anything that is missing, unsupported, too large or of the wrong type.
    """
    refs = find_refs(parameters)
    resolved = dict(parameters)
    records: list[dict[str, Any]] = []
    for param, ref in refs.items():
        if ref.task not in outputs:
            raise RefError("reference_unresolved", f"task {ref.task!r} produced no output to use for {param!r}")
        if (ref.task in fanouts) != (ref.aggregate is not None):
            raise RefError("reference_invalid", aggregate_problem(param, ref, ref.task in fanouts))
        value = (
            collect_values(outputs[ref.task], ref.pointer)
            if ref.aggregate is Aggregator.COLLECT
            else resolve_in_output(outputs[ref.task], ref.pointer)
        )
        if value is None or (isinstance(value, (str, list, dict)) and len(value) == 0):
            raise RefError("reference_unresolved", f"the value for {param!r} from {ref.task!r} is empty")
        desc = describe_output(value)
        if desc.kind not in _SUPPORTED_KINDS:
            raise RefError(
                "reference_kind_unsupported",
                f"{param!r} from {ref.task!r} is a {desc.kind.value}; only text, json, numbers, booleans and lists can be passed between tasks",
            )
        if desc.size_bytes > (limit := largest_value(capability, param)):
            raise RefError(
                "reference_too_large",
                f"{param!r} from {ref.task!r} is {desc.size_bytes} bytes (limit {limit})",
            )
        want = (expected_types or {}).get(param)
        if want in _SCHEMA_TYPES and not _SCHEMA_TYPES[want](value):
            raise RefError(
                "reference_type_mismatch",
                f"{param!r} needs {want} but {ref.task!r}{ref.pointer} is {desc.kind.value}; nothing is converted automatically",
            )
        resolved[param] = value
        record = {"param": param, "from_task": ref.task, "path": ref.pointer, **desc.to_dict()}
        if ref.aggregate is not None:
            record["aggregate"] = ref.aggregate.value
        records.append(record)
    return resolved, records


def aggregate_problem(param: str, ref: TaskRef, producer_fans_out: bool) -> str:
    """Why a reference to (or not to) a fan-out step is malformed (the caller knows that it is)."""
    if producer_fans_out:
        return (
            f"{param!r} reads {ref.task!r}, which runs once per item: say how to combine the results with "
            f'"aggregate": "{Aggregator.COLLECT.value}" (the value at "path" of every item, in order)'
        )
    return f'{param!r}: "aggregate" is only for a step that runs once per item (foreach); {ref.task!r} does not'


def collect_values(output: Any, pointer: str) -> list[Any]:
    """`collect`: the value at `pointer` of every item's result of a fan-out step, in input order.

    An item that failed, or whose result has nothing at `pointer`, keeps its place as `{"_error": <code>}`: nothing is
    dropped or guessed, so a consumer always sees which items are missing."""
    entries = output.get(FANOUT_RESULTS_KEY) if isinstance(output, Mapping) else None
    if not isinstance(entries, list):
        raise RefError("reference_unresolved", "the fan-out step produced no list of results")
    out: list[Any] = []
    for entry in entries:
        if not isinstance(entry, Mapping) or not entry.get("ok"):
            code = entry.get("failure_class") if isinstance(entry, Mapping) else None
            out.append({GAP_KEY: str(code or "failed")})
            continue
        try:
            out.append(resolve_in_output(entry.get("output"), pointer))
        except RefError:
            out.append({GAP_KEY: "reference_unresolved"})
    return out


@contextmanager
def hide_referenced(params: Iterable[str]) -> Iterator[None]:
    """While active, traces show these parameter names as a placeholder instead of the value (see observability.sensitive)."""
    with referenced_parameters(params):
        yield
