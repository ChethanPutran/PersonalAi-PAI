"""Choose single tools for a request, not whole families (retrieval mode ``tools``).

Every tool is scored by its words and, when the index is ready, by its meaning; the best few for the whole request and
for each of its parts are kept. Two things then make a short list usable:

* **Companions.** A picked tool brings what it is used with: the everyday tools of its family (``files.list`` with
  ``files.read``) and every sibling its own description names ("the message_id from search_mail").
* **Connected services are opt-in per request.** A service (mail, GitHub, a server the user added) has many tools with
  everyday words in them, so it takes part only when the request points at it (``services_meant``).

Pure: no model and no I/O. When it cannot tell, ``Selection.confident`` is False and the planner is shown everything.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

from pai.common.enums.integrations import MCP_EXECUTOR
from pai.orchestration.builtin_metadata import family_keywords, family_summary
from pai.planning.capability_select import ALSO_WHEN, ALWAYS_PREFIXES, MIN_GOAL_TOKENS, SYNONYMS, Selection, tokens

type Entry = Mapping[str, Any]
type Scores = Mapping[str, float]

TOOLS_PER_REQUEST = 8  # best tools for the request as a whole
TOOLS_PER_PART = 7  # and for each part of it ("find ..., then save ...")
TOOLS_PER_SERVICE = 6  # of a connected service the request points at
SMALL_FAMILY = 3  # a family this small is kept whole when one of its tools is picked
MIN_SIMILARITY = 0.2  # below this nothing in the catalog is close to the request
CLEAR_SIMILARITY = 0.5  # a service's tool that is the closest of all, and at least this close, means that service
MAX_PARTS = 12  # of one request; picking costs little, and a part left out loses its tools
CLOSE_ENOUGH = 0.5  # for one part: a tool has to score this share of the part's best tool
_WORDS_WEIGHT = 3.0  # the best word match of a request scores this much ...
_MEANING_WEIGHT = 0.5  # ... and one standard deviation of similarity this much
_MIN_PART_TOKENS = 1
#: A search of the hidden tools (tool_search.py) takes a tool only when it is clearly meant: this close in meaning, or a
#: word of the request is in its name or search words. The word scores alone are relative: something is always best.
FOUND_SIMILARITY = 0.4

# How much a word counts by where it stands in a tool.
_NAME, _OWN, _DESCRIPTION, _FAMILY, _PARAMETER = 3.0, 2.5, 1.0, 1.0, 0.3

#: family -> the tools that plans with any of its tools usually need as well.
COMPANIONS: dict[str, tuple[str, ...]] = {
    "agent": ("agent.start",),
    "app": ("app.open",),
    "browser": ("browser.navigate",),
    "computer": ("computer.observe", "computer.click", "computer.type"),
    "device": ("device.list",),
    "docker": ("docker.ps", "docker.logs"),
    "document": ("document.list", "document.read", "document.create"),
    "files": ("files.list", "files.read", "files.write"),
    "git": ("git.status", "git.log"),
    "maps": ("maps.geocode", "maps.search_places"),
    "notes": ("notes.search", "notes.create"),
    "todo": ("todo.list", "todo.add"),
    "transfer": ("transfer.send",),
    "watch": ("watch.create",),
    "web": ("web.search",),
}

#: What joins the steps of a request with several parts. No request asks for these tools by name, so neither its words
#: nor its meaning find them: one text from several results, and one item out of a list when the request chooses one.
#: (Offered with every request, ``data.select`` was also used where there is nothing to choose.)
JOIN_RESULTS, CHOOSE_ITEM = "text.format", "data.select"
_CHOOSES = re.compile(r"\b(?:the ones?|that (?:has|have|is|are|was|were)|which|whose|nearest|closest|only)\b", re.IGNORECASE)

_PATH = re.compile(r"(?<![\w:/])~?(?:/[\w.@+-]+)+/?")
_IDENTIFIER = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")
#: Words of a service's name that say nothing about which service is meant.
_VAGUE_NAME_WORDS = frozenset(tokens("google microsoft account work custom server my app mcp"))
#: Search words of a service that are as often about something else ("call the office", "a dependency graph").
_VAGUE_SEARCH_WORDS = frozenset(tokens("office graph"))


def without_paths(goal: str) -> str:
    """The request with each path replaced by "file": the words inside ``/data/archive/config`` are not what is asked."""
    return _PATH.sub(" file ", goal)


def family_of(capability: str) -> str:
    """``files`` for ``files.read``."""
    return capability.split(".", 1)[0]


def is_service(entry: Entry) -> bool:
    """Is this a tool of a service the user connected (PAI-PLG-019)?"""
    targets = entry.get("targets") or ()
    return any(isinstance(t, Mapping) and t.get("executor_id") == MCP_EXECUTOR for t in targets)


def _bag(capability: str, entry: Entry, words: Mapping[str, str]) -> dict[str, float]:
    bag: dict[str, float] = {}

    def add(text: str, weight: float) -> None:
        for token in tokens(text):
            bag[token] = max(bag.get(token, 0.0), weight)

    add(re.sub(r"[._]", " ", capability), _NAME)
    add(words.get(capability, ""), _OWN)
    add(words.get(family_of(capability), ""), _FAMILY)
    add(str(entry.get("description") or ""), _DESCRIPTION)
    add(" ".join(_parameters(entry)), _PARAMETER)
    return bag


def _parameters(entry: Entry) -> Mapping[str, Any]:
    schema = entry.get("parameters")
    properties = schema.get("properties") if isinstance(schema, Mapping) else None
    return properties if isinstance(properties, Mapping) else {}


def _word_scores(text: str, bags: Mapping[str, Mapping[str, float]], seen_in: Mapping[str, int]) -> dict[str, float]:
    """The words of ``text`` found in each tool, a rare word counting more. The best tool scores ``_WORDS_WEIGHT``."""
    wanted = set(tokens(text))
    scores = {
        capability: sum(bag[w] * (1.0 + math.log((len(bags) + 1) / (seen_in[w] + 0.5))) for w in wanted if w in bag)
        for capability, bag in bags.items()
    }
    best = max(scores.values(), default=0.0)
    return {c: _WORDS_WEIGHT * s / best for c, s in scores.items() if s} if best else {}


def _meaning_scores(similarities: Scores, among: Collection[str]) -> dict[str, float]:
    """How far above the average of ``among`` each tool's similarity is, in standard deviations."""
    values = {c: similarities[c] for c in among if c in similarities}
    if not values:
        return {}
    mean = sum(values.values()) / len(values)
    spread = math.sqrt(sum((v - mean) ** 2 for v in values.values()) / len(values)) or 1.0
    return {c: _MEANING_WEIGHT * (v - mean) / spread for c, v in values.items()}


def _best(rows: Iterable[tuple[int, float, Scores]]) -> set[str]:
    out: set[str] = set()
    for keep, share, scores in rows:
        least = share * max(scores.values(), default=0.0)
        out.update(c for c in sorted(scores, key=lambda c: (-scores[c], c))[:keep] if scores[c] >= least)
    return out


def _named_siblings(capability: str, entry: Entry, siblings: Collection[str]) -> set[str]:
    """Tools of the same family that this one's own text names."""
    texts = [str(entry.get("description") or "")]
    texts += [str(p.get("description") or "") for p in _parameters(entry).values() if isinstance(p, Mapping)]
    prefix = family_of(capability) + "."
    named = {prefix + name for text in texts for name in _IDENTIFIER.findall(text)}
    named |= {c for c in siblings if any(c in text for text in texts)}
    return (named & set(siblings)) - {capability}


def with_companions(picked: Iterable[str], capabilities: Mapping[str, Entry]) -> set[str]:
    """``picked`` plus what those tools are used with (one step, so a chain of mentions cannot bring a family back)."""
    out = set(picked)
    families: dict[str, list[str]] = {}
    for capability in capabilities:
        families.setdefault(family_of(capability), []).append(capability)
    for capability in sorted(out):
        siblings = families.get(family_of(capability), [])
        if len(siblings) <= SMALL_FAMILY:
            out.update(siblings)
            continue
        out.update(c for c in COMPANIONS.get(family_of(capability), ()) if c in capabilities)
        out.update(_named_siblings(capability, capabilities[capability], siblings))
    return out


def services_meant(
    goal: str,
    services: Collection[str],
    ordinary: Mapping[str, Entry],
    closest: Collection[str] = (),
) -> set[str]:
    """The connected services (families) this request points at.

    One of three: a word of the service's name; one of its search words that no ordinary tool also claims by its name or
    search words ("inbox" yes, "message" no); or one of its tools is the closest in meaning to a part of the request (``closest``)."""
    words = {**SYNONYMS, **family_keywords()}
    wanted = set(tokens(goal))
    claimed: set[str] = set()
    for capability in ordinary:
        claimed.update(tokens(re.sub(r"[._]", " ", capability)))
        claimed.update(tokens(f"{words.get(capability, '')} {words.get(family_of(capability), '')}"))
    out = {family_of(c) for c in closest} & set(services)
    for service in services:
        name = family_summary(service).partition(":")[0]
        called = set(tokens(f"{service.replace('_', ' ')} {name}")) - _VAGUE_NAME_WORDS
        if wanted & (called | (set(tokens(words.get(service, ""))) - claimed - _VAGUE_SEARCH_WORDS)):
            out.add(service)
    return out


def pick_tools(
    parts: Sequence[str],
    capabilities: Mapping[str, Entry],
    *,
    similarities: Sequence[Scores] | None = None,
    sticky: Iterable[str] = (),
) -> Selection:
    """The tools to show for a request. ``parts``: the request, then its parts (``capability_index.parts_of``), without
    paths; ``similarities``: per part, how close each tool is in meaning (None = the index is not ready: words only)."""
    everything = sorted(capabilities)
    if not parts or len(set(tokens(parts[0]))) < MIN_GOAL_TOKENS:
        return Selection(everything, False, "too_short")
    always = {c for c in everything if c.startswith(ALWAYS_PREFIXES)}
    service_tools = {c for c in everything if is_service(capabilities[c])}
    ordinary = {c: capabilities[c] for c in everything if c not in service_tools}

    rows = list(similarities or [])
    closest = {top for row in rows if row and row[top := max(sorted(row), key=row.__getitem__)] >= CLEAR_SIMILARITY}
    meant = services_meant(parts[0], {family_of(c) for c in service_tools}, ordinary, closest)

    words = {**SYNONYMS, **family_keywords()}
    pool = {c: e for c, e in capabilities.items() if c not in always and (c in ordinary or family_of(c) in meant)}
    bags = {c: _bag(c, e, words) for c, e in pool.items()}
    seen_in = Counter(w for bag in bags.values() for w in bag)
    by_part: list[dict[str, float]] = []
    matched = False
    for number, part in enumerate(parts):
        scores = _word_scores(part, bags, seen_in)
        matched = matched or bool(scores)
        for capability, score in (_meaning_scores(rows[number], pool) if number < len(rows) else {}).items():
            scores[capability] = scores.get(capability, 0.0) + score
        by_part.append(scores)
    if not matched and max((max(row.values(), default=0.0) for row in rows), default=0.0) < MIN_SIMILARITY:
        return Selection(everything, False, "no_match")

    def ranked(of: Collection[str], whole: int, each: int) -> set[str]:
        return _best(
            (whole if n == 0 else each, 0.0 if n == 0 else CLOSE_ENOUGH, {c: s for c, s in scores.items() if c in of})
            for n, scores in enumerate(by_part)
        )

    picked = ranked(ordinary, TOOLS_PER_REQUEST, TOOLS_PER_PART)
    for service in meant:
        picked |= ranked({c for c in service_tools if family_of(c) == service}, TOOLS_PER_SERVICE, 1)
    asked = set(tokens(parts[0]))
    for family, trigger in ALSO_WHEN.items():
        if asked & set(tokens(trigger)):
            picked |= {c for c in ordinary if family_of(c) == family}
    if len(parts) > 1:
        picked |= ({JOIN_RESULTS} | ({CHOOSE_ITEM} if _CHOOSES.search(parts[0]) else set())) & ordinary.keys()
    chosen = with_companions(picked, capabilities) | always | {c for c in sticky if c in capabilities}
    if len(chosen) >= len(everything) - 2:
        return Selection(everything, False, "nothing_to_cut")
    best = {c: round(max(s.get(c, 0.0) for s in by_part), 2) for c in chosen if any(c in s for s in by_part)}
    return Selection(sorted(chosen), True, "tools" if rows else "tools_words_only", best)


def found_by_search(
    parts: Sequence[str], hidden: Mapping[str, Entry], *, similarities: Sequence[Scores] | None = None
) -> list[str]:
    """The tools of ``hidden`` that clearly fit ``parts``, best first. Empty = nothing does.

    A connected service takes part only when the request points at it, as in ``pick_tools``."""
    rows = list(similarities or [])
    services = {c for c, e in hidden.items() if is_service(e)}
    ordinary = {c: e for c, e in hidden.items() if c not in services}
    meant = services_meant(parts[0], {family_of(c) for c in services}, ordinary)
    pool = {c: e for c, e in hidden.items() if c in ordinary or family_of(c) in meant}
    words = {**SYNONYMS, **family_keywords()}
    bags = {c: _bag(c, e, words) for c, e in pool.items()}
    seen_in = Counter(w for bag in bags.values() for w in bag)
    scores: dict[str, float] = {}
    for number, part in enumerate(parts):
        wanted = set(tokens(part))
        row = rows[number] if number < len(rows) else {}
        by_words = _word_scores(part, bags, seen_in)
        by_meaning = _meaning_scores(row, pool)
        for capability, bag in bags.items():
            named = any(bag.get(word, 0.0) >= _OWN for word in wanted)
            if not named and row.get(capability, 0.0) < FOUND_SIMILARITY:
                continue
            score = by_words.get(capability, 0.0) + by_meaning.get(capability, 0.0)
            scores[capability] = max(score, scores.get(capability, score))
    return sorted(scores, key=lambda c: (-scores[c], c))
