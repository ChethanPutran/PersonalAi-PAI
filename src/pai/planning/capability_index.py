"""A semantic index of the tools: which tool families are closest in meaning to a request.

Every tool gives the index a few SHORT texts (its name, the first sentence of its description, its search words) and
every family its summary; a family scores as its best text. One long text per tool was worse: with the same number of
families shown, more needed ones were missing. A request with several parts ("find a paper and save it") is also
looked up part by part, because the vector of the whole sentence sits near one part only.

The index is a FILTER. On the development goals of the live planner tests 14 families keep every needed tool in 94% of
the requests, 10 in 92% (design ``task_graph_design.md`` 1.16), so it stays wide and the model or the keywords
choose from what is left. Texts come from manifests: they are only compared, never shown to a model from here.
"""

from __future__ import annotations

import asyncio
import math
import re
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

import numpy as np
from loguru import logger
from numpy.typing import NDArray

from pai.orchestration.builtin_metadata import family_keywords, family_summary
from pai.planning.capability_select import ALWAYS_PREFIXES, MIN_GOAL_TOKENS, SYNONYMS, Selection, tokens

type Vectors = NDArray[np.float32]
type Embed = Callable[[Sequence[str]], Awaitable[Sequence[Sequence[float]]]]

MAX_TEXT = 300
MAX_PARTS = 6  # of one request
MAX_VECTORS = 20_000  # texts remembered; about 30 MB
#: Nothing in the catalog is close to the request: the index has no opinion.
MIN_SIMILARITY = 0.2

_PARTS = re.compile(r"\s*(?:[,;.?!:]\s|\band\b|\bthen\b|\bafter that\b|\bbefore\b)\s*", re.IGNORECASE)


def parts_of(goal: str, most: int = MAX_PARTS) -> list[str]:
    """The request, then its parts when it has more than one."""
    parts = [p for p in _PARTS.split(goal) if len(p.split()) >= MIN_GOAL_TOKENS]
    return [goal, *parts[:most]] if len(parts) > 1 else [goal]


def _family(capability_id: str) -> str:
    return capability_id.split(".", 1)[0]


def _short(text: str) -> str:
    return " ".join(text.split())[:MAX_TEXT]


def tool_texts(capabilities: Mapping[str, Mapping[str, Any]]) -> list[tuple[str, str]]:
    """(tool, text) for the tools themselves: name, first sentence of the description, own search words."""
    words = {**SYNONYMS, **family_keywords()}
    out: list[tuple[str, str]] = []
    for cid in sorted(capabilities):
        described = str(capabilities[cid].get("description") or "").split(". ")[0]
        for text in (re.sub(r"[._]", " ", cid), described, words.get(cid, "") if "." in cid else ""):
            if short := _short(text):
                out.append((cid, short))
    return out


def index_texts(capabilities: Mapping[str, Mapping[str, Any]]) -> list[tuple[str, str]]:
    """(family, text) for everything the index compares a request with."""
    words = {**SYNONYMS, **family_keywords()}
    out = [(_family(cid), text) for cid, text in tool_texts(capabilities)]
    for family in sorted({_family(cid) for cid in capabilities}):
        out += [(family, text) for raw in (words.get(family, ""), family_summary(family)) if (text := _short(raw))]
    return out


class CapabilityIndex:
    """Ranks tool families for a request. Vectors are kept per text, so users with the same tools share them."""

    def __init__(
        self,
        embed: Embed,
        *,
        families: int = 14,
        timeout_seconds: float = 2.0,
        known: CapabilityIndex | None = None,
    ) -> None:
        """``known``: an index over the same embedding model whose vectors are taken over (a settings reload)."""
        self._embed = embed
        self._families = families
        self._per_part = math.ceil(families / 3)
        self._timeout = timeout_seconds
        self._vectors: OrderedDict[str, Vectors] = OrderedDict(known._vectors) if known is not None else OrderedDict()
        self._filling: asyncio.Task[None] | None = None

    async def narrow(
        self, goal: str, capabilities: Mapping[str, Mapping[str, Any]], *, sticky: Sequence[str] = ()
    ) -> Selection:
        """The tools of the closest families, plus those always offered and ``sticky``. Never raises: when the index
        cannot say (still being built, no embedding model, nothing close), ``confident`` is False."""
        all_ids = sorted(capabilities)
        if len(set(tokens(goal))) < MIN_GOAL_TOKENS:
            return Selection(all_ids, False, "rag_too_short")
        texts = index_texts(capabilities)
        try:
            async with asyncio.timeout(self._timeout):
                await self._fill([text for _, text in texts])
                queries = _unit(await self._embed(parts_of(goal)))
        except TimeoutError:
            return Selection(all_ids, False, "rag_not_ready")
        except Exception as exc:  # noqa: BLE001 - the embedding model is optional: other ways to choose remain
            logger.warning("capability index unavailable: {}: {}", type(exc).__name__, exc)
            return Selection(all_ids, False, "rag_failed")

        scores = queries @ np.stack([self._vectors[text] for _, text in texts]).T
        kept: set[str] = set()
        whole: dict[str, float] = {}
        for row, similarities in enumerate(scores):
            best: dict[str, float] = {}
            for (family, _), similarity in zip(texts, similarities, strict=True):
                best[family] = max(best.get(family, -1.0), float(similarity))
            if row == 0:
                whole = best
            ranked = sorted(best, key=lambda name, best=best: (-best[name], name))  # type: ignore[misc]
            kept.update(ranked[: self._families if row == 0 else self._per_part])
        if max(whole.values(), default=0.0) < MIN_SIMILARITY:
            return Selection(all_ids, False, "rag_no_match")
        chosen = {c for c in all_ids if _family(c) in kept or c.startswith(ALWAYS_PREFIXES)}
        chosen.update(c for c in sticky if c in capabilities)
        if len(chosen) >= len(all_ids) - 2:
            return Selection(all_ids, False, "nothing_to_cut")
        return Selection(sorted(chosen), True, "rag", {name: round(s, 3) for name, s in whole.items() if name in kept})

    async def tool_similarities(
        self, parts: Sequence[str], capabilities: Mapping[str, Mapping[str, Any]]
    ) -> tuple[list[dict[str, float]] | None, str]:
        """For each of ``parts``, how close every single tool is. (None, reason) when the index cannot say. Never raises."""
        texts = tool_texts(capabilities)
        try:
            async with asyncio.timeout(self._timeout):
                await self._fill([text for _, text in texts])
                queries = _unit(await self._embed(parts))
        except TimeoutError:
            return None, "rag_not_ready"
        except Exception as exc:  # noqa: BLE001 - the embedding model is optional: the words remain
            logger.warning("capability index unavailable: {}: {}", type(exc).__name__, exc)
            return None, "rag_failed"
        rows: list[dict[str, float]] = []
        for similarities in queries @ np.stack([self._vectors[text] for _, text in texts]).T:
            best: dict[str, float] = {}
            for (capability, _), similarity in zip(texts, similarities, strict=True):
                best[capability] = max(best.get(capability, -1.0), float(similarity))
            rows.append(best)
        return rows, "rag"

    async def warm(self, capabilities: Mapping[str, Mapping[str, Any]]) -> None:
        """Build the index before anybody asks, so the first request does not find it unbuilt. Never raises."""
        texts = [text for _, text in index_texts(capabilities)]
        started = time.perf_counter()
        try:
            await self._fill(texts)
        except Exception as exc:  # noqa: BLE001 - it is built on first use instead
            logger.warning("Tool index warm-up failed: {}: {}", type(exc).__name__, exc)
            return
        logger.info("Tool index ready: {} tools ({:.0f}ms)", len(capabilities), (time.perf_counter() - started) * 1000)

    async def _fill(self, texts: Sequence[str]) -> None:
        """Embed the texts not seen yet. It goes on when the request stops waiting, so the next one finds it done."""
        while missing := [t for t in dict.fromkeys(texts) if t not in self._vectors]:
            if self._filling is None or self._filling.done():
                self._filling = asyncio.create_task(self._embed_all(missing), name="capability_index.fill")
            await asyncio.shield(self._filling)

    async def _embed_all(self, texts: list[str]) -> None:
        for text, vector in zip(texts, _unit(await self._embed(texts)), strict=True):
            self._vectors[text] = vector
        while len(self._vectors) > max(MAX_VECTORS, len(texts)):
            self._vectors.popitem(last=False)


def _unit(vectors: Sequence[Sequence[float]]) -> Vectors:
    matrix = np.asarray(vectors, dtype=np.float32)
    lengths = np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-9)
    return np.asarray(matrix / lengths, dtype=np.float32)
