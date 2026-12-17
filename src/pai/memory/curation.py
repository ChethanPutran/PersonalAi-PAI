"""Model-based memory curation (design PAI-MEM-011): decide, after each turn, what is worth remembering.

The rule-based ``FactExtractor`` only knows a handful of sentence shapes ("I live in X", "call me X"), so almost
everything a user says about themselves ("my location is X", "I work at IISc", "my wife is Priya") was never stored.
``MemoryCurator`` asks a model (route ``memory_extract``) for ONE typed JSON object per turn:

  * ``keep``      whether the turn is worth recalling later (small talk, bare retries, technical failures are not);
  * ``gist``      one sentence about the turn: what the episodic log and the vector index keep instead of the transcript;
  * ``facts``     typed facts about the user (closed ``FactKind`` set) with a stable key so a newer value replaces an
                  older one;
  * ``entities``  people / places / organisations the user named, with a closed relation set, for the knowledge graph.

The model reads untrusted text and its answer is untrusted, so the code decides what survives, not the model:

  * every fact and entity must quote its evidence WORD FOR WORD from the USER's message (``_quoted``), and every word
    of the value / name must be in that quote (``_supported``): a fact invented from the assistant reply, a tool
    result or a guess has no such quote and is dropped (the model DID try this live: "find stations near me" quoted
    as evidence for a location the reply had guessed);
  * kinds, entity types and relations are closed enums; keys are re-slugged; values are short and length-capped;
  * the gist is model text about the whole turn (it may echo the reply), so it is stored as ASSISTANT/untrusted;
  * everything still passes ``MemoryGuard`` in ``MemoryManager`` (provenance, injection scan, key rules, rate limit).

Any failure (model off, timeout, usage limit, unparsable answer) returns ``None`` and the caller falls back to the rule
extractor and the plain transcript, exactly as before.
"""

from __future__ import annotations

import asyncio
import json
import re
from enum import StrEnum
from typing import Any

from loguru import logger
from pydantic import BaseModel, Field, ValidationError

from pai.common.enums.llm import LLMRouteName
from pai.config.models.memory import MemoryCurationConfig
from pai.llm.guarded_call import fence
from pai.llm.models import LLMMessage, LLMRequest
from pai.memory.extraction import ExtractedFact, FactKind
from pai.observability.tracer import get_tracer

PROMPT_ID = "memory.extract"
_USER_TAG = "USER_MESSAGE"
_REPLY_TAG = "ASSISTANT_REPLY"
_INSTRUCTION = "Curate this turn now. Answer with the JSON object only."
_MAX_KEY_CHARS = 40
_MAX_VALUE_CHARS = 80
_MAX_EVIDENCE_CHARS = 200
_MAX_GIST_CHARS = 300
_MAX_TOPICS = 3
_MAX_TOPIC_CHARS = 30
_MAX_NAME_CHARS = 60
_MIN_EVIDENCE_CHARS = 3
_ANSWER_TOKENS = 900
_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)
_SPACES = re.compile(r"\s+")
_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'})


class EntityType(StrEnum):
    """What a named entity is (knowledge-graph label; fixed because labels are interpolated into Cypher)."""

    PERSON = "person"
    PLACE = "place"
    ORGANIZATION = "organization"
    PET = "pet"
    THING = "thing"


class Relation(StrEnum):
    """How an entity relates to the user (knowledge-graph relationship type; fixed for the same reason)."""

    SPOUSE = "spouse"
    PARTNER = "partner"
    PARENT = "parent"
    CHILD = "child"
    SIBLING = "sibling"
    RELATIVE = "relative"
    FRIEND = "friend"
    COLLEAGUE = "colleague"
    MANAGER = "manager"
    LIVES_IN = "lives_in"
    IS_AT = "is_at"
    FROM = "from"
    WORKS_AT = "works_at"
    STUDIES_AT = "studies_at"
    MEMBER_OF = "member_of"
    OWNS = "owns"
    KNOWS = "knows"


# Relations that say where THE USER lives / works / is. The model was seen (live) turning "my wife Priya works at
# Infosys" into "the user works_at Infosys", so for these the quote must have the user as its subject ("I ...").
_SELF_RELATIONS = frozenset(
    {Relation.LIVES_IN, Relation.IS_AT, Relation.FROM, Relation.WORKS_AT, Relation.STUDIES_AT, Relation.MEMBER_OF}
)
_FIRST_PERSON = re.compile(r"\b(?:i|i'm|im|i've|i'd|i'll)\b")


class CuratedEntity(BaseModel):
    """A person / place / thing the user named, checked against the user's own words."""

    name: str
    type: EntityType
    relation: Relation
    evidence: str
    confidence: float = Field(ge=0.0, le=1.0)


class TurnDigest(BaseModel):
    """What the curator decided for one turn (after the code checks)."""

    keep: bool = True
    gist: str = ""
    topics: list[str] = Field(default_factory=list)
    facts: list[ExtractedFact] = Field(default_factory=list)
    entities: list[CuratedEntity] = Field(default_factory=list)
    dropped: int = 0  # facts / entities the model proposed that failed a check (unquoted, low confidence, bad shape)


class _RawFact(BaseModel):
    kind: str
    key: str
    value: str
    evidence: str = ""
    confidence: float = 0.0
    explicit: bool = False


class _RawEntity(BaseModel):
    name: str
    type: str
    relation: str
    evidence: str = ""
    confidence: float = 0.0


class _RawDigest(BaseModel):
    keep: bool = True
    gist: str = ""
    topics: list[str] = Field(default_factory=list)
    facts: list[_RawFact] = Field(default_factory=list)
    entities: list[_RawEntity] = Field(default_factory=list)


def _schema() -> dict[str, Any]:
    """JSON schema for constrained decoding (sent only to providers that support it; the parser re-checks anyway)."""
    conf = {"type": "number", "minimum": 0, "maximum": 1}
    text = {"type": "string"}
    return {
        "type": "object",
        "properties": {
            "keep": {"type": "boolean"},
            "gist": text,
            "topics": {"type": "array", "items": text, "maxItems": _MAX_TOPICS},
            "facts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": [k.value for k in FactKind]},
                        "key": text,
                        "value": text,
                        "evidence": text,
                        "confidence": conf,
                        "explicit": {"type": "boolean"},
                    },
                    "required": ["kind", "key", "value", "evidence", "confidence"],
                },
            },
            "entities": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": text,
                        "type": {"type": "string", "enum": [t.value for t in EntityType]},
                        "relation": {"type": "string", "enum": [r.value for r in Relation]},
                        "evidence": text,
                        "confidence": conf,
                    },
                    "required": ["name", "type", "relation", "evidence", "confidence"],
                },
            },
        },
        "required": ["keep", "gist", "facts", "entities"],
    }


def _norm(text: str) -> str:
    return _SPACES.sub(" ", text.translate(_QUOTES)).strip().lower()


def _quoted(evidence: str, user_text: str) -> bool:
    """True when ``evidence`` appears word for word (case, spacing and curly quotes aside) in the user's message."""
    ev = _norm(evidence).strip(" .,!;:\"'")
    return len(ev) >= _MIN_EVIDENCE_CHARS and ev in _norm(user_text)


_WORD = re.compile(r"[a-z0-9]+")


def _supported(value: str, evidence: str) -> bool:
    """Every word of ``value`` occurs in ``evidence``: the value is the user's own words, not something the model took
    from the reply and pinned to an unrelated quote ("find stations near me" is no evidence for "Kolkata")."""
    said = set(_WORD.findall(_norm(evidence)))
    return all(w in said for w in _WORD.findall(_norm(value)))


def _key_slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:_MAX_KEY_CHARS]


def _short(text: str, limit: int) -> str:
    return _SPACES.sub(" ", text).strip()[:limit]


def parse_answer(raw: str) -> _RawDigest | None:
    """The model's JSON object (code fences / chatter around it tolerated), or None."""
    match = _JSON_OBJECT.search(raw or "")
    if not match:
        return None
    try:
        return _RawDigest.model_validate(json.loads(match.group(0)))
    except (json.JSONDecodeError, ValidationError) as exc:
        logger.debug("memory curator answer not usable: {}", exc)
        return None


def check_digest(raw: _RawDigest, user_text: str, config: MemoryCurationConfig) -> TurnDigest:
    """Apply the code-side rules to the model's proposal; whatever fails a rule is dropped (and counted), never fixed."""
    digest = TurnDigest(
        keep=raw.keep,
        gist=_short(raw.gist, _MAX_GIST_CHARS),
        topics=[t for t in (_short(t, _MAX_TOPIC_CHARS) for t in raw.topics[:_MAX_TOPICS]) if t],
    )
    seen: set[str] = set()
    for f in raw.facts:
        try:
            kind = FactKind(f.kind.strip().lower())
        except ValueError:
            digest.dropped += 1
            continue
        slot = _key_slug(f.key)
        value = _short(f.value, _MAX_VALUE_CHARS + 1)
        key = f"{kind.value}.{slot}"
        if (
            not slot
            or not value
            or len(value) > _MAX_VALUE_CHARS
            or f.confidence < config.min_confidence
            or not _quoted(f.evidence, user_text)
            or not _supported(value, f.evidence)
            or key in seen
            or len(digest.facts) >= config.max_facts
        ):
            digest.dropped += 1
            continue
        seen.add(key)
        digest.facts.append(
            ExtractedFact(
                kind=kind,
                key=key,
                value=value,
                explicit=f.explicit,
                confidence=f.confidence,
                evidence=_short(f.evidence, _MAX_EVIDENCE_CHARS),
            )
        )
    names: set[tuple[str, str]] = set()
    for e in raw.entities:
        try:
            etype, relation = EntityType(e.type.strip().lower()), Relation(e.relation.strip().lower())
        except ValueError:
            digest.dropped += 1
            continue
        name = _short(e.name, _MAX_NAME_CHARS + 1)
        ident = (_key_slug(name), relation.value)
        if (
            not ident[0]
            or len(name) > _MAX_NAME_CHARS
            or e.confidence < config.min_confidence
            or not _quoted(e.evidence, user_text)
            or not _supported(name, e.evidence)
            or (relation in _SELF_RELATIONS and not _FIRST_PERSON.search(_norm(e.evidence)))
            or ident in names
            or len(digest.entities) >= config.max_entities
        ):
            digest.dropped += 1
            continue
        names.add(ident)
        digest.entities.append(
            CuratedEntity(
                name=name,
                type=etype,
                relation=relation,
                evidence=_short(e.evidence, _MAX_EVIDENCE_CHARS),
                confidence=e.confidence,
            )
        )
    return digest


class MemoryCurator:
    """Asks the ``memory_extract`` model what to remember from one turn; returns a checked ``TurnDigest`` or None."""

    def __init__(self, *, llm: Any, prompts: Any, config: MemoryCurationConfig) -> None:
        self.llm = llm
        self.prompts = prompts
        self.config = config
        self.failures = 0  # calls that fell back to the rule extractor (admin / tests)

    def configure(self, config: MemoryCurationConfig) -> None:
        self.config = config

    @property
    def enabled(self) -> bool:
        return bool(self.config.enabled and self.llm is not None and self.prompts is not None)

    async def curate(self, user_text: str, reply_text: str, *, success: bool) -> TurnDigest | None:
        """One curation call. Never raises: any failure is logged and returns None (the caller falls back)."""
        if not self.enabled or not user_text.strip():
            return None
        tracer = get_tracer()
        async with tracer.span("memory.curate", user_text_length=len(user_text), success=success) as span:
            try:
                digest = await asyncio.wait_for(
                    self._ask(user_text, reply_text, success=success), timeout=self.config.timeout_seconds
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - timeout, usage limit, provider error: fall back to the rules
                self.failures += 1
                span.set_error(f"{type(exc).__name__}: {exc}"[:200])
                logger.info("memory curation fell back to rules: {}: {}", type(exc).__name__, exc)
                return None
            if digest is None:
                self.failures += 1
                span.set_attribute("outcome", "unparsable")
                return None
            span.set_attribute("keep", digest.keep)
            span.set_attribute("facts", [f.key for f in digest.facts])
            span.set_attribute("entities", len(digest.entities))
            span.set_attribute("dropped", digest.dropped)
            return digest

    async def _ask(self, user_text: str, reply_text: str, *, success: bool) -> TurnDigest | None:
        limit = self.config.input_max_chars
        system = self.prompts.get(PROMPT_ID).render(
            fact_kinds=", ".join(k.value for k in FactKind),
            entity_types=", ".join(t.value for t in EntityType),
            relations=", ".join(r.value for r in Relation),
        )
        user_block, _ = fence(user_text, _USER_TAG, limit=limit)
        reply_block, _ = fence(reply_text or "(no reply)", _REPLY_TAG, limit=limit)
        outcome = "" if success else "\nThe turn FAILED (the request did not complete).\n"
        content = (
            f"Task: {_INSTRUCTION}\n{outcome}\n"
            f"<<<BEGIN_{_USER_TAG}>>>\n{user_block}\n<<<END_{_USER_TAG}>>>\n\n"
            f"<<<BEGIN_{_REPLY_TAG}>>>\n{reply_block}\n<<<END_{_REPLY_TAG}>>>"
        )
        response = await self.llm.generate_request(
            LLMRequest(
                messages=[LLMMessage(role="system", content=system), LLMMessage(role="user", content=content)],
                temperature=0.0,
                max_tokens=_ANSWER_TOKENS,
                json_schema=_schema(),
            ),
            route=LLMRouteName.MEMORY_EXTRACT,
        )
        raw = parse_answer(response.content or "")
        if raw is None:
            return None
        # Evidence is checked against exactly what the model was shown of the user's message.
        return check_digest(raw, user_text[:limit], self.config)


__all__ = ["CuratedEntity", "EntityType", "MemoryCurator", "Relation", "TurnDigest", "check_digest", "parse_answer"]
