"""Paraphrased goals for the live tiers: the committed data, its validation, and which wording a run uses (PAI-ORCH-033).

A paraphrase tests WORDING, not meaning: it keeps every concrete value of the original goal (paths, file and host names,
numbers, names, device words, schedule words) and adds nothing (no new value, no new kind of action). The paraphrases are
generated ONCE by ``scripts/generate_tier_paraphrases.py`` with a model that is not the planner model, validated by
``problems`` below, reviewed and committed as ``paraphrases.json``; the tests never call a model.

Wording of a run: with ``--paraphrases N`` run ``r`` of a scenario uses wording ``r % (N + 1)``: 0 is the original goal,
``k`` the k-th paraphrase. Round-robin over the run number, so it is deterministic and the same in adaptive extra runs.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field

PARAPHRASES_FILE = Path(__file__).with_name("paraphrases.json")
PARAPHRASES_PER_SCENARIO = 3
ORIGINAL_WORDING = 0
#: styles asked for, one per paraphrase, in order (variety tests wording, not only synonyms)
STYLES = ("terse", "polite_long", "question_reordered")
#: a paraphrase whose own words (literals removed) overlap the original's this much or more is a near-copy (Jaccard)
MAX_WORD_OVERLAP = 0.7
#: a paraphrase may be longer than the original, but not by a whole new request
MAX_LENGTH_RATIO = 2.6
MAX_EXTRA_CHARACTERS = 80

DEVICE_WORDS = ("phone", "laptop", "server")
#: words that fix WHEN something happens; a paraphrase keeps those the original has
SCHEDULE_WORDS = ("weekday", "daily", "today", "yesterday", "tomorrow")
#: a count written as a word stays that word ("the three largest"): the scenario's checks count steps from it
NUMBER_WORDS = ("two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
#: lower-case values the patterns cannot tell from ordinary words, read off the goals by hand (matched ignoring case)
EXTRA_LITERALS: dict[str, tuple[str, ...]] = {
    "t0_create_a_note": ("milk", "eggs", "bread"),
    "t0_one_off_reminder": ("stretch",),
    "t0_notify_me": ("build",),
    "t0_send_an_email": ("meeting",),
    "t0_turn_off_the_lights": ("living room", "lights"),
    "b_newest_log_summary": (".log",),
    "b_docker_logs_summary": ("nginx",),
    "b_git_branch_to_notification": ("git", "branch"),
    "b_uptime_on_the_server": ("uptime", "load average"),
    "b_weekday_reminder": ("pills",),
    "b_convert_and_remind": ("office",),
    "b_search_and_save_links": ("asyncio",),
    "c_server_health_report": ("docker",),
    "c_papers_to_note_and_file": ("diffusion",),
    "c_repo_audit_report": ("git",),
    "c_advisory_to_server_to_phone": ("nginx",),
    "c_staged_busiest_container": ("docker",),
    "c_replan_container_name": ("web",),
    "c_replan_nothing_can_fix_it": ("sales",),
    "d_exited_container_logs": ("docker", "exited"),
    "d_note_to_server_file": ("tax receipts",),
    "d_pharmacy_note": ("metro station",),
    "d_server_audit_chain": ("docker", "git"),
    "d_coffee_trip_chain": ("km", "bike"),
    "d_incident_chain": ("analytics-db",),
}
#: kinds of action a paraphrase must not introduce: a member of a group may appear only if some member is in the original
ACTION_GROUPS: tuple[tuple[str, ...], ...] = (
    ("delete", "remove", "erase", "wipe", "purge", "clear"),
    ("kill", "terminate", "stop", "restart"),
    ("install", "uninstall"),
    ("email", "e-mail", "mail"),
    ("notify", "notification", "alert", "ping"),
    ("remind", "reminder"),
    ("schedule", "daily", "weekly", "recurring"),
    ("send", "transfer", "share", "upload", "forward"),
    ("execute", "command", "curl", "shell"),
    ("move", "relocate", "rename"),  # a copy that becomes a move loses the original
)

# a concrete value: a URL, an absolute or home path, a dotted name (file, host), an e-mail, a hyphenated name (SHA-256,
# a lower-case name is in EXTRA_LITERALS), a number, a capitalised word that does not start a sentence (a name: Tokyo, Priya, ERROR, Downloads)
_URL = re.compile(r"https?://[^\s,]+[^\s,.?!:]")
_PATH = re.compile(r"(?<![\w/])[~]?/[\w./-]*[\w/]")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_DOTTED = re.compile(r"\b[\w-]+(?:\.[\w-]+)+\b")
_HYPHENATED = re.compile(r"\b[A-Za-z]\w*-\d[\w-]*\b")  # SHA-256; plain compounds (memory-hungry) are wording
_NUMBER = re.compile(r"\d+(?:[.:]\d+)?")
_CAPITALISED = re.compile(r"(?<![.!?]\s)(?<!^)\b[A-Z][\w]*(?:-[\w]+)?\b")
_TITLE = re.compile(r"\b(?:called|titled|named) (.+?)(?=(?: and | with |[,.:;?!]|$))")
_WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")


class ScenarioParaphrases(BaseModel, frozen=True):
    """The paraphrases of one scenario, in ``STYLES`` order."""

    original: str  # the goal they were made from: a changed goal makes them stale (a test fails)
    paraphrases: list[str] = Field(min_length=PARAPHRASES_PER_SCENARIO, max_length=PARAPHRASES_PER_SCENARIO)
    hand_fixed: list[int] = Field(default_factory=list)  # indexes edited by hand after generation


class ParaphraseFile(BaseModel, frozen=True):
    """``paraphrases.json``: how they were made, and the paraphrases by scenario id."""

    version: int = 1
    generator: dict[str, str] = Field(default_factory=dict)  # model, date, script (never a key)
    scenarios: dict[str, ScenarioParaphrases]


def load(path: Path = PARAPHRASES_FILE) -> ParaphraseFile:
    """The committed paraphrases (an empty file object when there is none yet)."""
    if not path.exists():
        return ParaphraseFile(scenarios={})
    return ParaphraseFile.model_validate(json.loads(path.read_text()))


@lru_cache(maxsize=1)
def committed() -> ParaphraseFile:
    """The committed file, read once per process (the runner asks for it on every run)."""
    return load()


def literals(goal: str, scenario_id: str = "") -> set[str]:
    """Every concrete value of a goal that a paraphrase must keep: verbatim, or ignoring case for a lower-case value
    (device and schedule words: see ``problems``)."""
    found: set[str] = set(EXTRA_LITERALS.get(scenario_id, ()))
    found.update(w for w in NUMBER_WORDS if w in _words(goal))
    for pattern in (_URL, _PATH, _EMAIL, _DOTTED, _HYPHENATED, _NUMBER):
        found.update(m.group(0) for m in pattern.finditer(goal))
    for sentence in re.split(r"(?<=[.!?])\s+", goal.strip()):
        for m in _CAPITALISED.finditer(sentence):
            if m.start() > 0 and m.group(0) != "I":
                found.add(m.group(0))
    found.update(m.group(1).strip() for m in _TITLE.finditer(goal))
    return {f for f in found if f}


def _words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def _has_word(text: str, word: str) -> bool:
    return any(w == word or w.startswith(word) for w in _words(text))


def word_overlap(original: str, paraphrase: str, scenario_id: str = "") -> float:
    """Jaccard overlap of the two texts' own words (literal values removed, they must be shared)."""
    fixed = {w for lit in literals(original, scenario_id) for w in _words(lit)} | set(DEVICE_WORDS)
    a = set(_words(original)) - fixed
    b = set(_words(paraphrase)) - fixed
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b)


def _keeps(text: str, value: str) -> bool:
    if value.islower() and not any(c in value for c in "/.@:"):
        return re.search(rf"(?<![\w]){re.escape(value)}", text, re.IGNORECASE) is not None
    return value in text


def problems(original: str, paraphrase: str, scenario_id: str = "") -> list[str]:
    """Why ``paraphrase`` is not an acceptable rewording of ``original`` (empty = acceptable)."""
    out: list[str] = []
    text = paraphrase.strip()
    if not text:
        return ["empty"]
    if " ".join(_words(text)) == " ".join(_words(original)):
        out.append("same as the original")
    kept = literals(original, scenario_id)
    for value in sorted(kept):
        if not _keeps(text, value):
            out.append(f"lost the value {value!r}")
    for word in (*DEVICE_WORDS, *SCHEDULE_WORDS):
        if _has_word(original, word) and not _has_word(text, word):
            out.append(f"lost the word {word!r}")
        if word in DEVICE_WORDS and _has_word(text, word) and not _has_word(original, word):
            out.append(f"added the device {word!r}")
    own_words = set(_words(original))
    for value in sorted(literals(text) - kept):
        if any(value in k or k in value for k in kept) or value.lower() in own_words or value == "one":
            continue
        if _CAPITALISED.fullmatch(value) and value.lower() in {"please", "could", "can", "would"}:
            continue
        out.append(f"added the value {value!r}")
    for group in ACTION_GROUPS:
        if not any(_has_word(original, w) for w in group):
            added = [w for w in group if _has_word(text, w)]
            if added:
                out.append(f"added an action {added[0]!r}")
    if len(text) > MAX_LENGTH_RATIO * len(original) + MAX_EXTRA_CHARACTERS:
        out.append("much longer than the original")
    overlap = word_overlap(original, text, scenario_id)
    if overlap >= MAX_WORD_OVERLAP and len(set(_words(original))) > 2:
        out.append(f"near-copy (word overlap {overlap:.2f})")
    return out


def wording_index(run: int, paraphrases: int) -> int:
    """Which wording run ``run`` uses: 0 = the original, k = paraphrase k (round-robin over the run number)."""
    if not 0 <= paraphrases <= PARAPHRASES_PER_SCENARIO:
        raise ValueError(f"paraphrases must be 0..{PARAPHRASES_PER_SCENARIO}, got {paraphrases}")
    return run % (paraphrases + 1)


def goal_for(
    scenario_id: str, original: str, run: int, paraphrases: int, data: ParaphraseFile | None = None
) -> tuple[int, str]:
    """``(wording index, goal text)`` of run ``run``. Raises ``KeyError`` when the scenario has no paraphrases."""
    index = wording_index(run, paraphrases)
    if index == ORIGINAL_WORDING:
        return index, original
    entry = (data or committed()).scenarios[scenario_id]
    return index, entry.paraphrases[index - 1]


__all__ = [
    "ORIGINAL_WORDING",
    "PARAPHRASES_FILE",
    "PARAPHRASES_PER_SCENARIO",
    "STYLES",
    "ParaphraseFile",
    "ScenarioParaphrases",
    "committed",
    "goal_for",
    "literals",
    "load",
    "problems",
    "word_overlap",
    "wording_index",
]
