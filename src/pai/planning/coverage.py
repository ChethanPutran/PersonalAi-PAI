"""Does the plan contain the kind of step the goal asks for?

A deterministic check (no model) that catches the plan that does only the first half of a goal: "open the page,
summarize it and save it in a file" planned as just ``browser.navigate``. The verifier reports a gap as an issue, so
a plan that cannot do what was asked is never executed and never reported as done.

Deliberately narrow: each rule needs unmistakable wording in the goal AND the absence of every capability that could
do the job. Anything doubtful passes (the reply step also refuses to claim work that did not run).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from re import Pattern
from typing import Any

from pai.planning.device_hint import KINDS
from pai.planning.models import TaskSpec
from pai.planning.references import is_ref, parse_ref
from pai.planning.stage_first import probe_problems
from pai.planning.staging import has_continue

CHAT_CAPABILITY = "chat.reply"
CHAT_ASK_CAPABILITY = "chat.ask"
CHAT_CAPABILITIES = (CHAT_CAPABILITY, CHAT_ASK_CAPABILITY)


@dataclass(frozen=True)
class CoverageRule:
    name: str
    wanted: Pattern[str]  # wording in the goal that asks for this kind of step
    capabilities: tuple[str, ...]  # any one of these satisfies it
    issue: str
    needs_offered: bool = False  # only a gap when one of `capabilities` is actually offered to this user


_SAVE_RULE = "save_to_file"
_SAVE_VERB = r"(?:save|saved|saving|write|store|put|export|dump|persist)"
_SAVE_TARGET = r"(?:file|folder|director(?:y|ies)|disk|path|/[\w.~-]+)"

SAVE_TO_FILE_ISSUE = (
    "The goal asks to save something to a file or folder, but no step in the plan writes a file "
    "(expected one of: files.write, document.create, artifact.create, transfer.send). Plan the write as its own step."
)

# "put the last lines of /var/log/app.log into a new note": the path is what is read, and the note is where it goes.
_INTO = r"\b(?:in|into|to|as)\s+(?:(?:a|an|my|the|another)\s+)?(?:\w+\s+){0,2}?"
_INTO_A_NOTE = re.compile(rf"{_INTO}notes?\b", re.I)
_INTO_A_FILE = re.compile(rf"{_INTO}(?:files?|folder|director(?:y|ies))\b|\b(?:into|to|as|under)\s+[~/]", re.I)
_WRITES_A_NOTE = frozenset({"notes.create", "notes.update"})


def _kept_as_a_note(rule: CoverageRule, goal: str, planned: Collection[str | None]) -> bool:
    """What the goal asks to keep goes into a note, and the plan writes one (ISS-0529)."""
    return (
        rule.name == _SAVE_RULE
        and not _WRITES_A_NOTE.isdisjoint(planned)
        and _INTO_A_NOTE.search(goal) is not None
        and _INTO_A_FILE.search(goal) is None
    )


RULES: tuple[CoverageRule, ...] = (
    CoverageRule(
        name=_SAVE_RULE,
        # "save ... in a file", "write it to /tmp/x", "store the summary under /home/pai/..." (same sentence-ish span)
        wanted=re.compile(rf"\b{_SAVE_VERB}\b[^.\n]{{0,120}}?(?:{_SAVE_TARGET})", re.I),
        capabilities=(
            *("files.write", "artifact.create", "files.copy", "files.move", "transfer.send", "shell.exec"),
            "document.create",
        ),
        issue=SAVE_TO_FILE_ISSUE,
    ),
    CoverageRule(
        name="web_search",
        # a request to look something up OUTSIDE the user's own data: research papers, "search the web" (ISS-0361: "find
        # 3 recent papers about ..." was planned as notes.search over the user's own notes)
        wanted=re.compile(
            r"\b(?:research|academic|scientific|scholarly|recent|latest|new)\s+(?:papers?|articles?|publications?)\b"
            r"|\bpapers?\s+(?:about|on)\b"
            r"|\b(?:search|look\s+up|look|browse)\s+(?:\w+\s+){0,3}?(?:on|in)?\s*(?:the\s+)?(?:web|internet|online)\b"
            r"|\b(?:do|some)\s+research\b",
            re.I,
        ),
        capabilities=(
            "web.search",
            "web.search_news",
            "web.search_images",
            "web.search_videos",
            "web.search_places",
            "research.search_papers",
            "research.search_scholar",
        ),
        issue=(
            "The goal asks to look something up on the web or in research papers, but no step searches there "
            "(expected one of: research.search_papers, research.search_scholar for papers; web.search for the web). "
            "The user's own notes, files or documents are not the web: plan the search as its own step and build on "
            "its results."
        ),
        needs_offered=True,
    ),
    CoverageRule(
        name="notify",
        # a REQUEST to be told ("notify me", "alert me", "send me a notification"), not the word in any other sentence
        wanted=re.compile(
            r"\b(?:notify|alert|ping)\s+(?:me|us)\b|\bsend\s+(?:me\s+|us\s+)?(?:a\s+)?notifications?\b", re.I
        ),
        capabilities=("notifications.send",),
        issue=(
            "The goal asks to notify the user, and notifications.send is available, but no step sends a notification. "
            "Add it as the last step, after what it reports on."
        ),
        needs_offered=True,
    ),
)


def coverage_issues(goal: str, tasks: Iterable[TaskSpec], offered: Collection[str] | None = None) -> list[str]:
    """Issues for every rule the goal triggers that the plan does not cover. Empty = nothing to report.

    `offered` = the capability ids this user can use now. A rule marked `needs_offered` only fires when `offered` is given
    and holds one of its capabilities (what no device offers is a limitation to report, see `unmet_requests`)."""
    text = (goal or "").strip()
    task_list = list(tasks)
    if not text or not task_list:
        return []
    # A plan that only asks the user a question is an honest answer: nothing is claimed, nothing runs.
    tool_tasks = [t for t in task_list if t.capability and t.capability not in CHAT_CAPABILITIES]
    if not tool_tasks and all(t.capability == CHAT_ASK_CAPABILITY for t in task_list):
        return []
    # A stage that ends with `plan.continue` is not the whole plan: the rest is planned from its results, and that
    # stage's plan is checked here in its turn (a gap reported now would make the planner drop the stage).
    if has_continue(task_list):
        return []
    have = {t.capability for t in tool_tasks}
    return [
        r.issue
        for r in RULES
        if r.wanted.search(text)
        and not have.intersection(r.capabilities)
        and not _kept_as_a_note(r, text, have)
        and (not r.needs_offered or (offered is not None and set(offered).intersection(r.capabilities)))
    ]


# "notify me when it arrives": a transfer tells the user itself, when the file has arrived or could not be sent.
_ON_ARRIVAL = re.compile(
    r"\b(?:notify|alert|ping)\s+(?:me|us)\s+(?:when|once|after|as\s+soon\s+as)\b[^.\n]{0,60}?"
    r"\b(?:arriv\w*|received|delivered|sent|transferred|there)\b",
    re.I,
)


def _transfer_notifies(rule: CoverageRule, goal: str, planned: Collection[str | None]) -> bool:
    """The notification asked for is the one a planned transfer sends anyway (ISS-0484)."""
    return rule.name == "notify" and TRANSFER_CAPABILITY in planned and _ON_ARRIVAL.search(goal) is not None


def unmet_requests(goal: str, tasks: Iterable[TaskSpec], offered: Collection[str] | None) -> list[str]:
    """What the goal asks for that the plan does not do and cannot, as notes for the closing reply.

    Only for a rule whose capability nobody offers right now (trace 194f5523: "notify me" was dropped without a word,
    because no connected device offers notifications.send). A gap that IS offered is `coverage_issues`' job. Unknown
    availability (`offered` None) reports nothing."""
    text = (goal or "").strip()
    task_list = list(tasks)
    if offered is None or not text or not task_list:
        return []
    have = {t.capability for t in task_list}
    return [
        f"Not done: the goal also asks for a step like '{r.name}', but none of its capabilities "
        f"({', '.join(r.capabilities)}) is available on a connected device. Tell the user it was not done and why."
        for r in RULES
        if r.needs_offered
        and r.wanted.search(text)
        and not have.intersection(r.capabilities)
        and not set(offered).intersection(r.capabilities)
        and not _transfer_notifies(r, text, have)
    ]


_MIN_DEVICE_NAME_CHARS = 3  # shorter device names are too ambiguous to look for in a goal
_DEVICE_PREPOSITION = r"(?:in|on|at|to|into|onto|from|using|via|with|inside)"


def device_issues(goal: str, tasks: Iterable[TaskSpec], devices: Iterable[dict[str, Any]]) -> list[str]:
    """The goal names one of the user's devices ("save it in catanzaro") but no step is set to run there.

    ``devices`` are ``{"id", "name"}`` dicts (online devices). A device counts as named only after a preposition
    ("in/on/at ... <name>"), whole words, case-insensitive, so a name inside other words never matches. One step set to
    the device is enough: the user may have named it for just the part that matters (where the file goes)."""
    text = (goal or "").strip()
    task_list = list(tasks)
    tool_tasks = [t for t in task_list if t.capability and t.capability not in CHAT_CAPABILITIES]
    if not text or not tool_tasks:
        return []
    if has_continue(task_list) and not probe_problems(task_list):
        return []  # a first stage that only reads: the named device may be the next stage's (one that acts is checked)
    out: list[str] = []
    for d in devices or []:
        name = " ".join(str(d.get("name") or "").split())
        if len(name) < _MIN_DEVICE_NAME_CHARS:
            continue
        pattern = rf"\b{_DEVICE_PREPOSITION}\s+(?:my\s+|the\s+)?{re.escape(name)}(?![\w-])"
        if re.search(pattern, text, re.I) and not any(t.preferred_device == d.get("id") for t in tool_tasks):
            out.append(
                f'The goal names the device "{name}", but no step is set to run on it. Add "device": "{name}" '
                f"to the step(s) that must run there, and choose capabilities that device offers (see DEVICES)."
            )
    return out


# ---------------------------------------------------------------------------------------------------------------------
# Devices named by a PARAMETER (transfer.send to_device / from_device), not by the task's `device` field
# ---------------------------------------------------------------------------------------------------------------------

DEVICE_PARAMETERS = ("to_device", "from_device")
_SEND_TARGET = re.compile(
    r"\b(?:to|onto|into|notify|alert|ping|message|text|buzz|(?:notify|alert|remind|message|text|ping)\s+me\s+(?:on|via))"
    r"\s+(?:my|the)\s+("
    + "|".join(sorted(KINDS, key=len, reverse=True))
    + r")\b(?!\s+(?:number|bill|app|case|charger|battery|screen))",
    re.I,
)


_KIND_ALTERNATION = "|".join(sorted(KINDS, key=len, reverse=True))
# Words after a kind that make it something the user owns or pays for, not a device that does the work ("my phone
# number", "my phone bill", "my laptop charger").
_NOT_A_TARGET = r"(?:number|numbers|bill|plan|contract|case|cover|charger|cable|warranty|insurance|carrier)"
# Where the work happens or what it is done with ("take a photo on my phone", "from my server", "with my laptop's camera",
# "my server's CPU load"): the same kinds as `_SEND_TARGET`, for `missing_device_kind` only. `device_param_issues` keeps
# `_SEND_TARGET` alone: a source ("from my phone") must not become an allowed `to_device` kind.
_WORK_TARGET = re.compile(
    r"(?:\b(?:on|in|at|from|with|using|via|through)\s+(?:my|the)\s+(?:(?:cloud|remote|linux|home|work)\s+)?("
    + _KIND_ALTERNATION
    + r")\b(?!'s)|\bmy\s+("
    + _KIND_ALTERNATION
    + r")'s\b)(?!\s+"
    + _NOT_A_TARGET
    + r"\b)",
    re.I,
)


def _named_kinds(goal: str) -> list[tuple[str, frozenset[str]]]:
    """Every kind the goal names as a device that does part of the work: the send/notify targets of `_wanted_kinds`,
    then the places of `_WORK_TARGET`, in that order, one per distinct class (DEV-03/DEV-05)."""
    found = _wanted_kinds(goal)
    for m in _WORK_TARGET.finditer(goal or ""):
        word = (m.group(1) or m.group(2)).lower()
        if KINDS[word] not in [types for _, types in found]:
            found.append((word, KINDS[word]))
    return found


def _find_device(value: str, devices: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    wanted = " ".join(str(value).split())
    for d in devices:
        if wanted == str(d.get("id")) or wanted.casefold() == " ".join(str(d.get("name") or "").split()).casefold():
            return d
    return None


def _wanted_kinds(goal: str) -> list[tuple[str, frozenset[str]]]:
    """Every (word the user used, the device types it can mean) for "send it to my phone" / "notify my mobile", in
    goal order, one per distinct class. A goal may name several targets ("to my server's /data/pai and also to my
    laptop"): each transfer may go to ANY of them. A laptop and a desktop are one class (a laptop is often reported as
    "desktop")."""
    found: list[tuple[str, frozenset[str]]] = []
    for m in _SEND_TARGET.finditer(goal or ""):
        word = m.group(1).lower()
        if KINDS[word] not in [types for _, types in found]:
            found.append((word, KINDS[word]))
    return found


def _wanted_kind(goal: str) -> tuple[str, frozenset[str]] | None:
    """The first kind the goal names as the target (see `_wanted_kinds`); None when it names none."""
    kinds = _wanted_kinds(goal)
    return kinds[0] if kinds else None


def device_param_issues(goal: str, tasks: Iterable[TaskSpec], devices: Iterable[dict[str, Any]]) -> list[str]:
    """A step names a device in `to_device` / `from_device` that is not one of the user's connected devices, or whose
    KIND is not the one the goal names ("to my phone" must not go to a desktop; trace 194f5523). Text for a re-plan."""
    devs = list(devices or [])
    if not devs:
        return []
    names = ", ".join(sorted(f"{d['name']} ({d.get('type') or 'device'})" for d in devs))
    kinds = _wanted_kinds(goal)
    allowed = frozenset().union(*(types for _, types in kinds)) if kinds else frozenset()
    words = " or ".join(word for word, _ in kinds)
    out: list[str] = []
    for t in tasks:
        for param in DEVICE_PARAMETERS:
            value = (t.parameters or {}).get(param)
            if not isinstance(value, str) or not value.strip():
                continue
            d = _find_device(value, devs)
            if d is None:
                out.append(
                    f'Step {t.id}: {param} is "{value}", which is not one of the connected devices ({names}). '
                    f"Use the exact name of a listed device, or ask the user with chat.ask."
                )
            elif param == "to_device" and kinds and (d.get("type") or "") not in allowed:
                same = [x["name"] for x in devs if x.get("type") in allowed]
                out.append(
                    f'Step {t.id}: the goal sends the file to the user\'s {words}, but to_device is "{d["name"]}", a '
                    f"{d.get('type') or 'device'}. "
                    + (
                        f'Use "{same[0]}".'
                        if same
                        else f"No {words} is connected: do not substitute another device, ask the user with chat.ask."
                    )
                )
    return out


def missing_device_kind(goal: str, tasks: Iterable[TaskSpec], devices: Iterable[dict[str, Any]]) -> str | None:
    """The kind the goal names as a device that does the work ("take a photo on my phone", "from my server", "send it to
    my phone") when NO connected device is of that kind and the plan acts anyway (a step names another device in
    `to_device`, or any tool step runs). Another device would be a substitute the user did not ask for, and re-planning
    cannot invent a phone: the only honest plan is a question. Every named kind is checked, so a goal naming several
    targets asks only when one of them is missing (ISS-0317 keeps each of them allowed as `to_device`)."""
    devs = list(devices or [])
    if not devs:
        return None
    absent = next(
        (k for k in _named_kinds(goal) if not any((d.get("type") or "").lower() in k[1] for d in devs)), None
    )
    if absent is None:
        return None
    for t in tasks:
        value = (t.parameters or {}).get("to_device")
        if isinstance(value, str) and value.strip():
            return absent[0]
        if t.capability and t.capability not in CHAT_CAPABILITIES:
            return absent[0]
    return None


# ---------------------------------------------------------------------------------------------------------------------
# A copy between two devices planned as a copy on one device
# ---------------------------------------------------------------------------------------------------------------------

#: capabilities that copy or move a file on ONE device (both paths are on the device the step runs on)
SINGLE_DEVICE_COPIES = ("files.copy", "files.move")
TRANSFER_CAPABILITY = "transfer.send"
_TWO_DEVICES = 2  # a copy BETWEEN devices names at least two
_COPY_VERB = r"(?:copy|copies|copying|move|moving|transfer|send|put|sync)"


def _goal_devices(goal: str, devices: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
    """(device classes the goal names, classes it names as the DESTINATION of a copy). A class is a set of device
    types written as a sorted string (a laptop and a desktop are one); a device named by its own name counts as its
    type's class. Destination = after a copy/move/send verb in the same sentence (a file name's dot does not end it),
    ``to|onto|into (my|the) <kind or name>``."""
    named = {",".join(sorted(types)) for _, types in _named_kinds(goal)}
    words = [(w, ",".join(sorted(KINDS[w]))) for w in KINDS]
    for d in devices:
        name = " ".join(str(d.get("name") or "").split())
        kind = str(d.get("type") or "").lower()
        cls = next((c for w, c in words if kind in KINDS[w]), kind)
        if len(name) >= _MIN_DEVICE_NAME_CHARS and cls:
            words.append((name, cls))
            if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", goal or "", re.I):
                named.add(cls)
    destinations: set[str] = set()
    for word, cls in words:
        target = rf"\b(?:to|onto|into)\s+(?:my\s+|the\s+)?{re.escape(word)}(?:'s)?(?![\w-])"
        pattern = rf"\b{_COPY_VERB}\b(?:(?!\.\s)[^\n]){{0,160}}?{target}"
        if re.search(pattern, goal or "", re.I):
            destinations.add(cls)
    return named, destinations


def _retyped_files(tasks: list[TaskSpec]) -> list[str]:
    """Ids of ``files.write`` steps whose whole content is what a ``files.read`` returned on ANOTHER device."""
    reads = {t.id: t.preferred_device for t in tasks if t.capability == "files.read"}
    out: list[str] = []
    for task in tasks:
        content = (task.parameters or {}).get("content") if task.capability == "files.write" else None
        source = reads.get(parse_ref(content).task) if is_ref(content) else None
        if source and task.preferred_device and source != task.preferred_device:
            out.append(task.id)
    return out


def cross_device_copy_issues(
    goal: str, tasks: Iterable[TaskSpec], devices: Iterable[dict[str, Any]], offered: Collection[str] | None = None
) -> list[str]:
    """The goal copies files from one device to ANOTHER ("from my laptop's Documents to my phone's Documents") but the
    plan copies them with files.copy / files.move, which only work inside one device (also when it transfers as well:
    the copy is then a step that does nothing the user asked for).

    Needs two different device classes named in the goal, one of them as the destination of a copy/move/send verb, and
    `transfer.send` offered (when `offered` is known). Text for a re-plan; the plan is rejected if it stays that way."""
    task_list = list(tasks)
    copies = [t for t in task_list if t.capability in SINGLE_DEVICE_COPIES]
    retyped = _retyped_files(task_list)
    if not copies and not retyped:
        return []
    if offered is not None and TRANSFER_CAPABILITY not in offered:
        return []
    named, destinations = _goal_devices(goal, list(devices or []))
    if len(named) < _TWO_DEVICES or not destinations:
        return []
    if not copies:
        return [
            f"Steps {', '.join(retyped)}: they read a file as text on one device and write that text on another, which "
            f"breaks every file that is not plain text. Use {TRANSFER_CAPABILITY} instead of both: one step per file, "
            "path = the file on the device it is on now (no reading or listing first), from_device = that device, "
            "to_device = the exact name of the device it goes to (see DEVICES)"
        ]
    steps = ", ".join(t.id for t in copies)
    # A plan that ALSO transfers (live tier: three files.copy onto the same path, then transfer.send of a made-up
    # relative path) is told the copies are not needed: transfer.send reads the original file where it is.
    also = (
        f" The plan already has {TRANSFER_CAPABILITY}: drop the {copies[0].capability} steps and send the original "
        "files where they are now (their full paths)."
        if any(t.capability == TRANSFER_CAPABILITY for t in task_list)
        else ""
    )
    return [
        f"Steps {steps}: {copies[0].capability} copies a file inside ONE device, but the goal moves files from one "
        f"device to another. Use {TRANSFER_CAPABILITY} instead: one step per file, path = the file on the device it is "
        "on now, from_device = that device, to_device = the exact name of the device it goes to (see DEVICES), and "
        f"dest_path = the destination folder when the goal names one.{also}"
    ]


# ---------------------------------------------------------------------------------------------------------------------
# A listing that only feeds one grep per entry
# ---------------------------------------------------------------------------------------------------------------------

_ENTRY_PTR = re.compile(r"^/entries/\d+$")


def redundant_listing_issues(tasks: Iterable[TaskSpec]) -> list[str]:
    """`files.list` (with sort/limit/pattern) followed by a `files.grep` per entry. One `files.grep` with `glob`, `sort` and
    `max_files` does it in one call and one approval (trace 194f5523: 4 steps and 3 approvals for 1). Text for a re-plan."""
    task_list = list(tasks)
    by_id = {t.id: t for t in task_list}
    for t in task_list:
        if t.capability != "files.grep":
            continue
        ref = (t.parameters or {}).get("path")
        r = ref.get("$ref") if isinstance(ref, dict) else None
        src = by_id.get((r or {}).get("task")) if isinstance(r, dict) else None
        if (
            src is not None
            and src.capability == "files.list"
            and _ENTRY_PTR.match(str(r.get("path") or ""))
            and any(k in (src.parameters or {}) for k in ("sort", "limit", "pattern"))
        ):
            return [
                f"Steps {src.id} and {t.id}: the plan lists files and then searches each entry. One files.grep does both: "
                f"path = the folder, glob = the file pattern, sort = size (or modified), max_files = how many. Replace "
                f"the files.list step and the per-file files.grep steps with that one step, and use its `text` once."
            ]
    return []
