#!/usr/bin/env python3
"""Generate the paraphrased goals of the live planner tiers ONCE and write them to a JSON file for review (PAI-ORCH-033).

    PAI_PARAPHRASE_LLM_URL=http://<host>:8001/v1 PAI_PARAPHRASE_LLM_MODEL=Qwen/Qwen3-32B-AWQ \\
    PAI_PARAPHRASE_LLM_API_KEY=... .venv/bin/python scripts/generate_tier_paraphrases.py [--only <id>] [--out FILE]

Offline from the tests' point of view: the output is reviewed and committed as
``tests/planning/live/tiers/paraphrases.json``; no test calls a model. Use a model that is NOT the planner model the
measurements use, so the wording is not tuned to it. For every scenario the model is asked for three rewordings in three
styles (``paraphrase.STYLES``: terse, polite and long, a question or a different word order) that keep every concrete
value. Each answer is checked with ``paraphrase.problems`` (values kept, nothing added, not a near-copy); a rejected
style is asked again with the reasons, up to ``--attempts`` times. What still fails is written with its problems listed
on stderr, to be fixed by hand (record the index in ``hand_fixed``). Existing entries are kept unless ``--force``.
The key comes from the environment only and is never printed or written; at most ``--concurrency`` requests at a time.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import httpx

    from tests.planning.live.tiers.spec import Scenario

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "src", ROOT / "device" / "src"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

DEFAULT_CONCURRENCY = 4
DEFAULT_ATTEMPTS = 6
REQUEST_TIMEOUT_SECONDS = 120.0
TEMPERATURE = 0.9

STYLE_HINTS = {
    "terse": "terse: as short as a busy person would type it, no politeness, fragments are fine",
    "polite_long": "polite and longer: a friendly full request with a little context-free padding (no new facts)",
    "question_reordered": "a question, or the parts in a different order, with different verbs and nouns than the original",
}

INSTRUCTIONS = """You rewrite one message a user sent to their personal assistant, which controls their own devices.
Write it the way a different person would say the SAME request.
Rules:
- Keep the meaning exactly: the same actions, the same order of dependence, nothing more and nothing less.
- Keep every concrete value EXACTLY as written (same characters): paths, file names, URLs, host names, e-mail addresses,
  numbers (keep digits as digits and number words as words), names, titles, quoted text and the words listed below.
- Keep the device words (phone, laptop, server) and the time words (today, daily, weekday...) that the message uses.
- Add nothing: no new value, no new device, no new step, no new instruction, no assumption.
- If the message is vague (for example "the file" or "it"), stay exactly as vague: do not guess what it refers to.
- Use different wording from the original: do not copy its phrasing.
Answer with JSON only, one key per requested style, each value a single rewritten message."""


def _request_body(
    model: str, goal: str, styles: list[str], must_keep: list[str], feedback: dict[str, list[str]]
) -> dict:
    lines = [f"Message: {goal}", f"Values to keep exactly: {json.dumps(must_keep) if must_keep else '(none)'}"]
    lines.append("Styles wanted (JSON keys):")
    lines += [f"- {s}: {STYLE_HINTS[s]}" for s in styles]
    for style, why in feedback.items():
        lines.append(f"An earlier '{style}' answer was rejected because: {'; '.join(why)}. Fix that.")
    return {
        "model": model,
        "messages": [{"role": "system", "content": INSTRUCTIONS}, {"role": "user", "content": "\n".join(lines)}],
        "temperature": TEMPERATURE,
        "max_tokens": 600,
        "chat_template_kwargs": {"enable_thinking": False},  # Qwen3 on vLLM: no reasoning text before the JSON
    }


def _parse(text: str) -> dict[str, str]:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return {}
    try:
        found = json.loads(match.group(0))
    except json.JSONDecodeError:
        return {}
    return {k: v.strip() for k, v in found.items() if isinstance(v, str)} if isinstance(found, dict) else {}


async def _paraphrase(
    client: httpx.AsyncClient, url: str, model: str, sid: str, goal: str, attempts: int
) -> tuple[list[str], dict[str, list[str]], int]:
    """(paraphrases in STYLES order, remaining problems per style, extra requests spent on rejected styles)."""
    from tests.planning.live.tiers import paraphrase

    must_keep = sorted(paraphrase.literals(goal, sid))
    must_keep += [w for w in (*paraphrase.DEVICE_WORDS, *paraphrase.SCHEDULE_WORDS) if re.search(rf"\b{w}", goal, re.I)]
    chosen: dict[str, str] = {}
    rejected: dict[str, str] = {}  # the last rejected text per style: a human fixes it rather than write from nothing
    last_problem: dict[str, list[str]] = {}
    retries = 0
    for attempt in range(attempts):
        wanted = [s for s in paraphrase.STYLES if s not in chosen]
        if not wanted:
            break
        retries += attempt > 0
        body = _request_body(model, goal, wanted, must_keep, last_problem)
        response = await client.post(f"{url}/chat/completions", json=body)
        response.raise_for_status()
        answer = _parse(response.json()["choices"][0]["message"]["content"] or "")
        for style in wanted:
            text = answer.get(style, "")
            why = paraphrase.problems(goal, text, sid)
            if not why and any(text.lower() == other.lower() for other in chosen.values()):
                why = ["same as another paraphrase"]
            if why:
                last_problem[style] = why
                if text:
                    rejected[style] = text
            else:
                chosen[style] = text
                last_problem.pop(style, None)
    out = [chosen.get(s) or rejected.get(s, "") for s in paraphrase.STYLES]
    return out, {s: last_problem.get(s, ["no answer"]) for s in paraphrase.STYLES if s not in chosen}, retries


async def main(args: argparse.Namespace) -> int:
    import httpx

    from tests.planning.live.llm_key import live_llm_key
    from tests.planning.live.tiers import paraphrase
    from tests.planning.live.tiers.registry import ALL

    url = os.environ.get("PAI_PARAPHRASE_LLM_URL", "").rstrip("/")
    model = os.environ.get("PAI_PARAPHRASE_LLM_MODEL", "Qwen/Qwen3-32B-AWQ")
    if not url:
        print("set PAI_PARAPHRASE_LLM_URL (an OpenAI-compatible /v1 endpoint)", file=sys.stderr)
        return 2
    key = live_llm_key("", url, other_env="PAI_PARAPHRASE_LLM_API_KEY")  # on AIRouter only the key made for tests
    existing = paraphrase.load(args.out)
    entries = dict(existing.scenarios)
    todo = [s for s in ALL if (not args.only or s.id in args.only) and (args.force or s.id not in entries)]
    gate = asyncio.Semaphore(args.concurrency)
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    stats = {"scenarios": 0, "retried_requests": 0, "unresolved": 0}
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS, headers=headers) as client:

        async def one(s: Scenario) -> None:
            async with gate:
                texts, unresolved, retries = await _paraphrase(client, url, model, s.id, s.goal, args.attempts)
            entries[s.id] = paraphrase.ScenarioParaphrases(original=s.goal, paraphrases=texts)
            stats["scenarios"] += 1
            stats["retried_requests"] += retries
            for style, why in unresolved.items():
                stats["unresolved"] += 1
                print(f"UNRESOLVED {s.id} [{style}]: {'; '.join(why)}", file=sys.stderr)
            print(f"  {s.id}: {retries} extra request(s)", file=sys.stderr, flush=True)

        await asyncio.gather(*(one(s) for s in todo))
    order = {s.id: i for i, s in enumerate(ALL)}
    doc = paraphrase.ParaphraseFile(
        generator={
            "model": model,
            "date": datetime.now(UTC).date().isoformat(),
            "script": "scripts/generate_tier_paraphrases.py",
            "styles": ", ".join(paraphrase.STYLES),
        },
        scenarios=dict(sorted(entries.items(), key=lambda kv: order.get(kv[0], len(order)))),
    )
    args.out.write_text(json.dumps(doc.model_dump(), indent=1, ensure_ascii=False) + "\n")
    print(json.dumps(stats))
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    from tests.planning.live.tiers.paraphrase import PARAPHRASES_FILE

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=PARAPHRASES_FILE, help="JSON file to update")
    ap.add_argument("--only", action="append", default=[], help="only this scenario id (repeatable)")
    ap.add_argument("--force", action="store_true", help="regenerate scenarios that already have paraphrases")
    ap.add_argument("--attempts", type=int, default=DEFAULT_ATTEMPTS, help="requests per scenario at most")
    ap.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY, help="requests at the same time (max 4)")
    args = ap.parse_args(argv)
    args.concurrency = max(1, min(args.concurrency, DEFAULT_CONCURRENCY))
    return args


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse_args())))
