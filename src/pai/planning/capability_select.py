"""Pick the capabilities worth showing the planner for one request.

The planner prompt lists every capability the user can reach (50+ with a few plugins), with full parameter
schemas. Most requests need two or three. ``select_capabilities`` ranks them against the goal and keeps the
top few, so the prompt shrinks and the planning call gets faster.

It is deliberately cheap and conservative:

* pure Python, no model, no I/O (microseconds, replayable offline against recorded traces);
* when it is not sure, it says so (``Selection.confident is False``) and the caller keeps the FULL list;
* a capability's siblings (``files.*``) travel together, so a plan that needs ``files.list`` before
  ``files.read`` is never cut in half;
* the caller still falls back to the full list if the plan names a capability that was not offered.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pai.common.enums.planning import CapabilityWordRanking
from pai.orchestration.builtin_metadata import family_keywords

# Always offered: answering the user and asking them a question. Everything else, the scheduler, the task list and the
# shell included, has to fit the request (owner's decision, 2026-12-30).
ALWAYS_PREFIXES = ("chat.",)

# Words people use that the capability text does not. Keys are capability families (the part before the
# dot) or full ids; values are extra words that point at them.
SYNONYMS: dict[str, str] = {
    "camera": "photo picture selfie snap image shoot webcam video record capture",
    "screen": "screenshot screen capture display",
    "files": "file folder directory document documents download downloads path copy move delete rename "
    "save read write list pdf txt home desktop",
    "browser": "web website url link google search internet page navigate site online book fill form",
    "app": "application launch open start close quit program run viewer",
    "audio": "sound music play speak say volume loud quiet mute voice",
    "media": "music song video playlist pause resume next previous skip track play",
    "notifications": "notification notify alert popup message send dismiss know",
    "clipboard": "clipboard copy paste copied",
    "contacts": "contact contacts person phone number call email friend name",
    "location": "location where gps place coordinates map address nearby nearest closest near locate position",
    "device": "device devices connected online offline signed account battery info system status storage memory cpu specs android version os mobile model",
    "flashlight": "flashlight torch light lamp",
    "keyboard": "keyboard type typing key press keystroke",
    "mouse": "mouse cursor click move scroll pointer",
    "input": "input control keyboard mouse remote",
    "schedule": "schedule scheduled remind reminder later every daily weekly monthly hourly nightly weekday morning evening "
    "monday tuesday wednesday thursday friday saturday sunday recurring repeat cron",
    "task": "task tasks running progress pending started cancel request",
    "shell": "shell terminal command run script bash exec execute install process xdg viewer",
    "computer": "click tap type swipe scroll screen control ui interface press",
    "system": "server health cpu memory ram disk space storage uptime load usage hostname kernel info resources busy slow",
    "process": "process processes pid kill stop terminate running program hog heavy top ps task",
    "network": "network connect connection reachable ping port host dns internet online latency check",
    "service": "service services systemd systemctl daemon running active failed status nginx",
    "git": "git repo repository commit commits branch branches diff changes changed log history status uncommitted pull push merge",
    "docker": "docker container containers image compose logs restart stop start running stats",
    "phone": "phone call dial sms text message ring",
    "desktop": "desktop wallpaper window windows workspace",
    "web": "web online internet search lookup find latest current recent release version info information result title link snippet",
    "calc": "calculate calculation compute arithmetic math percent percentage sum total evaluate expression",
    "text": "summarize summary sum shorten rewrite recap condense text lines content",
    "research": "paper papers preprint preprints arxiv scholar academic study studies journal publication literature citation citations",
    # A goal says "output to /tmp/x", while the description says "write ... to a file":
    # the id-specific words put files.write in reach without making every "files.*" match "output".
    "files.write": "write output save store dump export produce",
    "files.count": "count lines wc long many",
    "files.hash": "hash checksum digest sha sha1 sha256 sha512 md5",
    "files.read": "read open show view content contents inside say",
    "files.read_many": "read each several every",
    "files.list": "list folder directory newest latest recent",
    "files.grep": "grep search inside containing lines match errors warnings",
    "files.grep_groups": "errors warnings summary summarize report frequent often kinds log",
    "files.copy": "copy duplicate backup clone",
    "files.move": "move rename",
    "files.delete": "delete remove erase clean",
    "files.mkdir": "create make new folder directory",
    "files.stat": "size modified date exists",
    "files.du": "size biggest largest usage",
    "files.diff": "compare difference differ versus",
    "files.archive": "zip compress archive tar",
    "files.extract": "unzip extract unpack",
    "notes.create": "note jot save remember write",
    "notes.search": "find note about",
    "notes.update": "append add change edit",
    "notifications.send": "notify alert tell ping popup",
    "todo.add": "todo remind reminder task buy",
    "todo.list": "todos tasks pending due",
    "git.diff": "changed changes uncommitted modified",
    "git.log": "commits history recent last",
    "docker.logs": "logs log output errors",
    "docker.ps": "containers running list",
    "app.open": "open launch start show",
    "document.create": "spreadsheet report docx xlsx csv table",
    "transfer.send": "send transfer copy phone laptop desktop server",
    "text.summarize": "summarize summary short recap condense gist",
}

# Words that always bring a family in, however it ranks: "notify me when it arrives" ends many plans, and a family that
# loses the top-N race would leave the planner to misuse schedule.create for it.
ALSO_WHEN: dict[str, str] = {
    "notifications": "notify notified notification alert know",
    "schedule": "remind reminder schedule every daily weekly monthly hourly nightly weekday recurring cron",
}

MIN_GOAL_TOKENS = 2  # fewer words than this is a follow-up whose meaning is in the history
# A family with a rare id/synonym hit scores well above this (weight 2-3 x the IDF factor); a family matched only
# by a common description word stays below it. Those strong families join the top-ranked ones, so a multi-action
# goal does not hide files.write or notes.create behind four higher-scoring topic families.
_STRONG_FAMILY_SCORE = 6.0
# BM25 has its own scale: a family joins the top ones when its best tool scores this share of the best tool.
_BM25_STRONG_SHARE = 0.35
_BM25_MIN_SCORE = 1.0
_BM25_K1, _BM25_B = 1.5, 0.75  # the usual values
_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    "a an the to of in on at for and or is it me my i you your do does did can could would please "
    "this that with from by be as are was what how when where who which up out into then also just "
    "some any all".split()
)


_ES_AFTER = ("s", "x", "z", "ch", "sh")  # "boxes" -> "box", "matches" -> "match"; but "notes" -> "note", "files" -> "file"


def _stem(word: str) -> str:
    for suffix in ("ing", "ies", "es", "ed", "s"):
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            base = word[: -len(suffix)]
            if suffix == "es" and not base.endswith(_ES_AFTER):
                return word[:-1]  # only the "s": the "e" belongs to the word (note+s, device+s)
            return base + ("y" if suffix == "ies" else "")
    return word


def tokens(text: str) -> list[str]:
    normalized = (text or "").lower().replace("%", " percent ")
    return [_stem(w) for w in _WORD.findall(normalized) if w not in _STOP and len(w) > 1]


def _family(cap_id: str) -> str:
    return cap_id.split(".", 1)[0]


def _capability_words(cap_id: str, entry: Mapping[str, Any]) -> dict[str, float]:
    """Weighted bag of words describing one capability."""
    words: dict[str, float] = {}

    def add(text: str, weight: float) -> None:
        for t in tokens(text):
            words[t] = max(words.get(t, 0.0), weight)

    add(cap_id.replace(".", " ").replace("_", " "), 3.0)
    synonyms = {**SYNONYMS, **family_keywords()}  # built-in families bring their own words (BuiltinPlugin.keywords)
    add(synonyms.get(cap_id, "") + " " + synonyms.get(_family(cap_id), ""), 2.0)
    add(str(entry.get("description") or ""), 1.0)
    params = entry.get("parameters")
    props = params.get("properties") if isinstance(params, dict) else None
    if isinstance(props, dict):
        add(" ".join(str(k) for k in props), 0.5)
    return words


def _capability_text(cap_id: str, entry: Mapping[str, Any]) -> list[str]:
    """The words BM25 counts for one capability: the same sources as ``_capability_words``, unweighted."""
    synonyms = {**SYNONYMS, **family_keywords()}
    params = entry.get("parameters")
    props = params.get("properties") if isinstance(params, dict) else None
    parts = [
        re.sub(r"[._]", " ", cap_id),
        synonyms.get(cap_id, ""),
        synonyms.get(_family(cap_id), ""),
        str(entry.get("description") or ""),
        " ".join(str(k) for k in props) if isinstance(props, dict) else "",
    ]
    return tokens(" ".join(parts))


def _weighted_scores(goal_tokens: set[str], capabilities: Mapping[str, Mapping[str, Any]]) -> dict[str, float]:
    """Sum over the goal's words of (where the word stands in the capability) x (how rare it is)."""
    # Inverse document frequency over capability descriptions: "file" in 8 of 50 matters less than "torch".
    bags = {cid: _capability_words(cid, entry) for cid, entry in capabilities.items()}
    df = Counter(w for bag in bags.values() for w in bag)
    n = len(bags)
    scores: dict[str, float] = {}
    for cid, bag in bags.items():
        s = sum(bag[w] * (1.0 + math.log((n + 1) / (df[w] + 0.5))) for w in goal_tokens if w in bag)
        if s:
            scores[cid] = s
    return scores


def _bm25_scores(goal_tokens: set[str], capabilities: Mapping[str, Mapping[str, Any]]) -> dict[str, float]:
    """Okapi BM25, each capability being one document."""
    docs = {cid: Counter(_capability_text(cid, entry)) for cid, entry in capabilities.items()}
    lengths = {cid: sum(doc.values()) for cid, doc in docs.items()}
    average = sum(lengths.values()) / max(1, len(docs)) or 1.0
    df = Counter(w for doc in docs.values() for w in doc)
    n = len(docs)
    scores: dict[str, float] = {}
    for cid, doc in docs.items():
        norm = _BM25_K1 * (1 - _BM25_B + _BM25_B * lengths[cid] / average)
        s = sum(
            math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5)) * doc[w] * (_BM25_K1 + 1) / (doc[w] + norm)
            for w in goal_tokens
            if w in doc
        )
        if s:
            scores[cid] = s
    return scores


@dataclass(frozen=True)
class Selection:
    ids: list[str]  # capabilities to show the planner (sorted)
    confident: bool  # False -> show everything
    reason: str = ""
    scores: dict[str, float] = field(default_factory=dict)


def select_capabilities(
    goal: str,
    capabilities: Mapping[str, Mapping[str, Any]],
    *,
    top_families: int = 4,
    min_total: int = 12,
    sticky: Iterable[str] = (),
    min_score: float = 2.0,
    ranking: CapabilityWordRanking = CapabilityWordRanking.WEIGHTED,
) -> Selection:
    """Choose which of ``capabilities`` to show the planner for ``goal``.

    ``sticky`` ids (e.g. what the previous turn used) are always kept, so "do that again" works.
    With ``min_total`` or fewer capabilities in all there is nothing worth cutting.
    """
    all_ids = sorted(capabilities)
    if len(all_ids) <= min_total:
        return Selection(all_ids, False, "few_capabilities")

    goal_tokens = set(tokens(goal))
    if len(goal_tokens) < MIN_GOAL_TOKENS:
        # "again", "yes", "do it": the meaning is in the history, not the words.
        return Selection(all_ids, False, "too_short")

    bm25 = ranking is CapabilityWordRanking.BM25
    scores = (_bm25_scores if bm25 else _weighted_scores)(goal_tokens, capabilities)
    ranked = sorted(scores, key=lambda c: (-scores[c], c))
    if not ranked or scores[ranked[0]] < (_BM25_MIN_SCORE if bm25 else min_score):
        return Selection(all_ids, False, "no_match", scores)
    strong = _BM25_STRONG_SHARE * scores[ranked[0]] if bm25 else _STRONG_FAMILY_SCORE

    # Keep the best few FAMILIES (plugins), with every sibling that matched anything: a plan that needs
    # files.list before files.read is never cut in half, and one plugin cannot crowd out the others.
    families: list[str] = []
    for cid in ranked:
        if _family(cid) not in families:
            families.append(_family(cid))
        if len(families) >= top_families:
            break
    # Also keep every family with a strong (rare) match, even if four higher-scoring topic families came first.
    family_scores: dict[str, float] = {}
    for cid, score in scores.items():
        family = _family(cid)
        family_scores[family] = max(family_scores.get(family, 0.0), score)
    families.extend(f for f, score in family_scores.items() if score >= strong and f not in families)
    family_set = set(families)
    chosen: set[str] = {cid for cid in all_ids if _family(cid) in family_set}
    for cid in all_ids:
        if cid.startswith(ALWAYS_PREFIXES):
            chosen.add(cid)
    goal_stems = set(goal_tokens)
    for fam, words in ALSO_WHEN.items():
        if goal_stems & set(tokens(words)):
            chosen.update(c for c in all_ids if _family(c) == fam)
    chosen.update(c for c in sticky if c in capabilities)

    if len(chosen) >= len(all_ids) - 2:
        return Selection(all_ids, False, "nothing_to_cut", scores)
    return Selection(sorted(chosen), True, "ranked", scores)


def restrict(capabilities: Mapping[str, Any], selection: Selection) -> dict[str, Any]:
    """The capabilities to show: only the selected ones when the selection is confident."""
    if not selection.confident:
        return dict(capabilities)
    keep = set(selection.ids)
    return {cid: entry for cid, entry in capabilities.items() if cid in keep}


def missing_from(task_capabilities: Iterable[str | None], shown: Mapping[str, Any]) -> list[str]:
    """Capabilities a plan names that were not offered (the signal to re-plan with everything)."""
    return sorted({c for c in task_capabilities if c and c not in shown})


_CAP_ID = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+")


def named_in(texts: Iterable[str], capabilities: Mapping[str, Any]) -> list[str]:
    """Capability ids from ``capabilities`` that appear in ``texts`` (a verifier or validation message)."""
    found: set[str] = set()
    for text in texts:
        found.update(m for m in _CAP_ID.findall(text or "") if m in capabilities)
    return sorted(found)


def widen(shown: Mapping[str, Any], capabilities: Mapping[str, Any], extra: Iterable[str]) -> dict[str, Any]:
    """``shown`` plus the whole family of every id in ``extra``: the re-plan after a miss keeps the saving
    instead of falling back to the full list."""
    families = {_family(c) for c in extra if c in capabilities}
    out = dict(shown)
    out.update({cid: e for cid, e in capabilities.items() if _family(cid) in families})
    return out
