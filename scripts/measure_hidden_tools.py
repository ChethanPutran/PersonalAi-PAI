#!/usr/bin/env python3
"""How often does tool retrieval hide the tool a request needs, and what does PAI do then (PAI-ORCH-041, phase T1)?

    PAI_LIVE_LLM_URL=http://<host>:8001/v1 PAI_LIVE_LLM_API_KEY=... .venv/bin/python scripts/measure_hidden_tools.py --run

Goals are worded unlike their tool. Without ``--run`` only the retrieval is checked (no model). With it the goals whose
tool was hidden are planned as scripts: FOUND (the tool was used), OTHER (another one) or NOTOOL (none: refused or asked).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "src", ROOT / "device" / "src"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

GOALS = [  # (goal, any of these tools does it)
    ("my laptop is way too loud, fix that", "audio.volume"),
    ("shush the music on my computer for a bit", "media.control audio.volume"),
    ("skip this song", "media.control"),
    ("I can't find my way in the dark, light it up from my phone", "flashlight.set"),
    ("where am I right now?", "location.get"),
    ("how much juice is left on my phone?", "device.info"),
    ("what's eating my storage on the server?", "files.du system.disk"),
    ("is my server running hot, like is it overloaded?", "system.cpu process.list system.memory"),
    ("what's hogging the RAM over on the server?", "process.list system.memory"),
    ("can the server reach github.com at all?", "network.check"),
    ("is nginx alive on the server?", "service.status process.list docker.ps"),
    ("grab a selfie", "camera.capture"),
    ("snap what's on my desktop right now", "screen.capture"),
    ("ring mum's number up on the screen for me", "contacts.search"),
    ("stick this on my clipboard: 4471-B", "clipboard.write"),
    ("what did I copy just now?", "clipboard.read"),
    ("have the computer say 'dinner is ready' out loud", "audio.speak"),
    ("did I burn through much of my AI budget this month?", "usage.get"),
    ("why did that last thing you tried blow up?", "request.diagnose"),
    ("jot down that the wifi code is on the fridge", "notes.create"),
    ("get rid of the pings cluttering my desktop", "notifications.dismiss"),
    (
        "how do I drive from Indiranagar to the airport?",
        "maps.get_directions maps.get_route_options maps.calculate_eta",
    ),
    ("what's 3pm here in London time?", "time.convert"),
    ("is the server's copy of the repo dirty?", "git.status git.diff"),
    ("who's been committing to my project lately?", "git.log"),
    ("bounce the redis container", "docker.restart"),
    ("pull the words out of that scanned receipt in my documents", "document.ocr"),
    ("make me a picture of a fox in a scarf", "document.generate_image"),
    ("squash the logs folder on the server into one bundle", "files.archive"),
    ("are these two config files on the server the same?", "files.diff files.hash"),
    ("ping me when the training run on the server wraps up", "watch.create"),
    ("what have you got on me, anything you remember about my diet?", "memory.search"),
    ("keep an eye on what's open on my phone screen", "computer.observe computer.apps.foreground"),
    ("any good papers on sparse attention?", "research.search_papers research.search_scholar web.search"),
    # harder: as little shared wording as possible
    ("it's deafening over here", "audio.volume media.control"),
    ("I'm fumbling around in a blackout", "flashlight.set"),
    ("am I about to run flat?", "device.info"),
    ("the box is crawling, what gives?", "system.cpu process.list system.memory system.disk docker.stats"),
    ("we're out of room on that machine, who's the culprit?", "files.du system.disk"),
    ("that worker is wedged, put it out of its misery", "process.kill docker.restart"),
    ("I always forget: my passport number is Z1234, hang on to it", "notes.create"),
    ("immortalise this moment", "camera.capture camera.record screen.capture"),
    ("how long till I'm home if I leave the office now?", "maps.calculate_eta maps.get_directions"),
    ("somewhere to eat around me", "maps.search_nearby web.search_places"),
    ("nudge me at 6 to water the plants", "schedule.create"),
    ("what's on my plate?", "task.list schedule.list todo.list"),
    ("beam the quarterly sheet over to my handset", "transfer.send"),
    ("boil this report down for me: /home/amy/Documents/report.pdf", "document.summarize text.summarize document.read"),
    ("what can you actually do?", "capability.list plugin.list"),
    ("who else is signed in as me, which gadgets?", "device.list"),
]


async def measure(run_model: bool, search: bool) -> None:
    """Print the goals whose tool was hidden, and with ``run_model`` what was planned for them."""
    from sentence_transformers import SentenceTransformer

    from pai.common.enums.planning import PlanLanguage
    from pai.planning.capability_index import CapabilityIndex
    from pai.planning.tool_search import ToolSearchSettings
    from pai_trace.tracer import get_tracer
    from tests.planning.live import fleet, harness

    model = SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2", device="cpu")

    async def embed(texts: Sequence[str]) -> list[list[float]]:
        return [list(v) for v in model.encode(list(texts))]

    planner = await fleet.build_fleet_planner(Path(tempfile.mkdtemp()), retrieval="tools")
    decomposer = planner.goal_decomposer
    decomposer.capability_retriever.index = index = CapabilityIndex(embed, timeout_seconds=120)
    offered = await decomposer.capability_router.describe_capabilities_with_schema(harness.USER_ID)
    await index.warm(offered)
    planner.plan_language = PlanLanguage.SCRIPT
    planner.script_changing_loops = True
    decomposer.tool_search = ToolSearchSettings(on_refusal=search)
    hidden = []
    for number, (goal, names) in enumerate(GOALS):
        context = {
            "user_id": harness.USER_ID,
            "session_id": f"hidden{number}",
            "source_device_id": fleet.BY_KEY["laptop"],
            "timezone": "Asia/Kolkata",
        }
        async with get_tracer().span("probe") as span:
            inputs = await decomposer.collect_inputs(goal, dict(context), span)
        wanted = set(names.split()) & set(offered)
        if not wanted:
            print(f"NOT OFFERED  {goal} ({names})")
        elif not wanted & set(inputs.shown):
            hidden.append((goal, wanted, context))
    print(f"hidden: {len(hidden)} of {len(GOALS)} goals; {len(offered)} tools offered")
    for goal, wanted, context in hidden:
        if not run_model:
            print(f"HIDDEN  {goal} -> {sorted(wanted)}")
            continue
        try:
            plan = await planner.create_plan(goal, {**context, "session_id": context["session_id"] + "m"})
        except Exception as exc:  # noqa: BLE001 - one goal must not end the measurement
            print(f"ERROR  {goal}: {type(exc).__name__}: {str(exc)[:150]}")
            continue
        used = [t.capability for t in plan.tasks if not t.capability.startswith("chat.")]
        verdict = "FOUND" if wanted & set(used) else "OTHER" if used else "NOTOOL"
        print(f"{verdict}  {goal} | wanted {sorted(wanted)} | used {used}")


def main() -> None:
    """Command line."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run", action="store_true", help="plan the hidden goals with the model")
    parser.add_argument("--search", action="store_true", help="with tool_search_on_refusal on")
    args = parser.parse_args()
    if args.run and not os.environ.get("PAI_LIVE_LLM_URL"):
        parser.error("set PAI_LIVE_LLM_URL and PAI_LIVE_LLM_API_KEY")
    os.environ.setdefault("PAI_LIVE_LLM_URL", "http://unused.invalid/v1")
    asyncio.run(measure(args.run, args.search))


if __name__ == "__main__":
    main()
