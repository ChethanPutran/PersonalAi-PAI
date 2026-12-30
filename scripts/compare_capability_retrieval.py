"""Compare the ways to choose the tools the planner is shown, on the goals of the live planner tests.

For every mode: how many goals lost a tool they need, how much of the tool text the planner would still read, and how
long choosing took. No plan is made and nothing runs.

    .venv/bin/python scripts/compare_capability_retrieval.py                 # the modes without a model
    PAI_LIVE_LLM_URL=http://<host>:8001/v1 PAI_LIVE_LLM_API_KEY=... \\
        .venv/bin/python scripts/compare_capability_retrieval.py --llm --sample 60

Read it with care: the word lists behind ``keywords`` (and BM25) were written while looking at these goals, held-out
ones included, so their misses are too low for goals nobody has seen. ``--llm`` calls a real model, one call at a time.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import statistics
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pai.orchestration.builtin_plugin_list  # noqa: E402, F401 - registers the families' summaries and words
from pai.common.enums.planning import CapabilityRetrievalMode as Mode  # noqa: E402
from pai.common.enums.planning import CapabilityWordRanking as Ranking  # noqa: E402
from pai.config.models.memory import EmbeddingConfig  # noqa: E402
from pai.integrations.capabilities import tool_entry  # noqa: E402
from pai.integrations.catalog import load_connectors  # noqa: E402
from pai.orchestration.builtin_metadata import register_family_summary, register_keywords  # noqa: E402
from pai.planning.capability_index import CapabilityIndex  # noqa: E402
from pai.planning.capability_retrieval import STEPS, CapabilityRetriever, Chooser  # noqa: E402
from pai.planning.capability_select import restrict  # noqa: E402
from pai.planning.llm_capability_select import LLMCapabilitySelector  # noqa: E402
from tests.planning.live.llm_key import live_llm_key  # noqa: E402
from tests.planning.live.tiers import paraphrase  # noqa: E402
from tests.planning.live.tiers.catalog import capabilities  # noqa: E402
from tests.planning.live.tiers.registry import ALL  # noqa: E402
from tests.planning.live.tiers.split import SplitFilter, select  # noqa: E402

CHARS_PER_TOKEN = 4


class ChatModel:
    """The few lines of an OpenAI-compatible client the selector needs."""

    def __init__(self, url: str, key: str, model: str) -> None:
        self._http = httpx.AsyncClient(base_url=url.rstrip("/") + "/", headers={"Authorization": f"Bearer {key}"})
        self._model = model

    async def generate_request(self, request: Any, route: Any = None) -> SimpleNamespace:
        """One answer, without thinking (as the route is configured)."""
        reply = await self._http.post(
            "chat/completions",
            json={
                "model": self._model,
                "messages": [{"role": m.role, "content": m.content} for m in request.messages],
                "temperature": 0,
                "max_tokens": request.max_tokens,
                "chat_template_kwargs": {"enable_thinking": False},
            },
            timeout=60,
        )
        reply.raise_for_status()
        return SimpleNamespace(content=reply.json()["choices"][0]["message"]["content"])


def local_embedder(name: str = "") -> Any:
    """An embedding model on the CPU, from the local cache; the memory one when no name is given."""
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(name or EmbeddingConfig().model_name, device="cpu")

    async def embed(texts: Sequence[str]) -> Any:
        return await asyncio.to_thread(model.encode, list(texts), show_progress_bar=False)

    return embed


def connected_services() -> dict[str, dict[str, Any]]:
    """The tools of every reviewed service, as for a user who connected them all. The goals here need none of them."""
    out: dict[str, dict[str, Any]] = {}
    for spec in load_connectors(ROOT / "connectors").values():
        register_keywords(spec.id, spec.keywords)
        register_family_summary(spec.id, f"{spec.name}: {spec.description}")
        for tool, rule in spec.tools.items():
            properties = {name: {"type": "string", "description": text} for name, text in rule.parameters.items()}
            out[spec.capability_id(tool)] = tool_entry(spec, tool, {"type": "object", "properties": properties})
    return out


async def compare(args: argparse.Namespace) -> None:
    """Print one line per mode."""
    caps = {c: {"description": i.description, "parameters": i.parameters} for c, i in capabilities().items()}
    if args.services:
        caps |= connected_services()
    size = {c: len(json.dumps({k: entry.get(k) for k in ("description", "parameters")})) // CHARS_PER_TOKEN for c, entry in caps.items()}
    reworded = paraphrase.committed().scenarios
    runs = [
        (goal, scenario.expect.uses)
        for scenario in select(ALL, args.split)
        for goal in [scenario.goal, *(reworded[scenario.id].paraphrases if scenario.id in reworded else [])]
    ]
    if args.sample and args.sample < len(runs):
        runs = random.Random(0).sample(runs, args.sample)  # seeded: the same goals every time
    llm = None
    if args.llm:
        url = os.environ["PAI_LIVE_LLM_URL"]
        model = ChatModel(url, live_llm_key("", url) or "", args.model)
        llm = LLMCapabilitySelector(model, timeout_seconds=args.timeout)
    index = CapabilityIndex(local_embedder(args.embedding_model), families=args.rag_families, timeout_seconds=60)
    await index.warm(caps)

    print(f"{len(runs)} goals ({args.split}), {len(caps)} tools, about {sum(size.values())} tokens of tool text")
    print(f"{'mode':<30}{'goals missing a tool':>22}{'tools':>7}{'tokens':>8}{'tool text shown':>17}{'median ms':>11}{'fell back':>11}")
    for mode in args.modes or Mode:
        steps = STEPS[mode]
        if Chooser.LLM in steps and llm is None:
            continue
        # Word matching decides here; after a model it is only the fallback, so one ranking is enough.
        by_words = Chooser.KEYWORDS in steps and (Chooser.LLM not in steps or steps[0] is Chooser.KEYWORDS)
        for ranking in Ranking if by_words else (Ranking.WEIGHTED,):
            chooser = CapabilityRetriever(mode, ranking=ranking, keyword_families=args.keyword_families, llm=llm, index=index)
            missed, shares, times, fell_back, counts = 0, [], [], 0, []
            for goal, needed in runs:
                started = time.perf_counter()
                choice = await chooser.choose(goal, caps)
                times.append((time.perf_counter() - started) * 1000)
                shown = restrict(caps, choice.selection)
                missed += any(not any(c in shown for c in group) for group in needed)
                shares.append(sum(size[c] for c in shown) / sum(size.values()))
                counts.append(len(shown))
                fell_back += "fallback_from" in choice.notes
            name = mode.value + (" (bm25)" if ranking is Ranking.BM25 else "")
            miss = f"{missed} ({missed / len(runs):.0%})"
            print(
                f"{name:<30}{miss:>22}{statistics.mean(counts):>7.0f}{statistics.mean(shares) * sum(size.values()):>8.0f}"
                f"{statistics.mean(shares):>17.0%}{statistics.median(times):>11.0f}{fell_back:>11}"
            )


def main() -> None:
    """Command line."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--split", type=SplitFilter, default=SplitFilter.DEV, choices=list(SplitFilter))
    parser.add_argument("--sample", type=int, default=0, help="only this many goals (the same ones every time)")
    parser.add_argument("--modes", type=Mode, nargs="*", choices=list(Mode), help="only these")
    parser.add_argument("--embedding-model", default="", help="another sentence-transformers model, for the index")
    parser.add_argument("--services", action="store_true", help="as for a user who connected every service")
    parser.add_argument("--keyword-families", type=int, default=4)
    parser.add_argument("--rag-families", type=int, default=14)
    parser.add_argument("--llm", action="store_true", help="also the modes that ask a model")
    parser.add_argument("--model", default="Qwen/Qwen3-32B-AWQ")
    parser.add_argument("--timeout", type=float, default=4.0, help="seconds for the model's whole choice")
    asyncio.run(compare(parser.parse_args()))


if __name__ == "__main__":
    main()
