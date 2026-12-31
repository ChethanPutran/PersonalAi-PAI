"""Single tools for a request: what is picked, what comes along, and when a connected service takes part."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401 - registers the families' words
from pai.common.enums.integrations import MCP_EXECUTOR
from pai.common.enums.planning import CapabilityRetrievalMode as Mode
from pai.integrations.capabilities import tool_entry
from pai.integrations.catalog import load_connectors
from pai.integrations.wiring import register_connector
from pai.planning.capability_index import CapabilityIndex, parts_of
from pai.planning.capability_retrieval import CapabilityRetriever, Chooser
from pai.planning.capability_select import Selection
from pai.planning.tool_pick import (
    CHOOSE_ITEM,
    JOIN_RESULTS,
    MAX_PARTS,
    is_service,
    pick_tools,
    with_companions,
    without_paths,
)
from tests.planning.live.tiers.catalog import capabilities

FLUTTER = (
    "Search the web for the latest stable Flutter release, compare it with the version in "
    "/home/u/Desktop/flutter_sdk/flutter on my desktop, and if mine is older, create a checklist file of upgrade "
    "steps and open it."
)
CONNECTED = ("outlook", "github", "notion", "google_calendar", "google_drive")


@pytest.fixture(scope="module")
def tools() -> dict[str, dict[str, object]]:
    """Every built-in and plugin tool, plus those of a few connected services."""
    out: dict[str, dict[str, object]] = {
        c: {"description": i.description, "parameters": i.parameters} for c, i in capabilities().items()
    }
    specs = load_connectors(Path(__file__).parents[2] / "connectors")
    plugins = SimpleNamespace(register_service=lambda manifest: None)
    for service in CONNECTED:
        register_connector(specs[service], plugins)  # type: ignore[arg-type]
        for tool, rule in specs[service].tools.items():
            properties = {name: {"type": "string", "description": text} for name, text in rule.parameters.items()}
            entry = tool_entry(specs[service], tool, {"type": "object", "properties": properties})
            out[specs[service].capability_id(tool)] = entry
    return out


def pick(goal: str, tools: dict[str, dict[str, object]], **kw: object) -> Selection:
    return pick_tools(parts_of(without_paths(goal), MAX_PARTS), tools, **kw)  # type: ignore[arg-type]


def services_in(selection: Selection) -> set[str]:
    return {c.split(".")[0] for c in selection.ids} & set(CONNECTED)


def test_the_flutter_request_keeps_its_tools_and_loses_the_rest(tools):
    chosen = pick(FLUTTER, tools)
    assert chosen.confident and len(chosen.ids) < 60 < len(tools) / 3
    assert {"web.search", "files.list", "files.read", "files.write", "app.open", "chat.reply"} <= set(chosen.ids)
    assert services_in(chosen) == set()


@pytest.mark.parametrize(
    ("goal", "service", "tool"),
    [
        ("Find the mail from Dana about the invoice", "outlook", "outlook.search_mail"),
        ("What is new in my inbox?", "outlook", "outlook.search_mail"),
        ("List my open GitHub pull requests", "github", "github.list_pull_requests"),
        ("Which meetings do I have tomorrow?", "google_calendar", "google_calendar.list_events"),
        ("Upload the report to my Drive", "google_drive", "google_drive.search_files"),
    ],
)
def test_a_service_takes_part_when_the_request_points_at_it(tools, goal, service, tool):
    chosen = pick(goal, tools)
    assert service in services_in(chosen) and tool in chosen.ids


@pytest.mark.parametrize(
    "goal", ["Send a message to my phone", "Read the file report.txt on my desktop", "Take a photo with my phone"]
)
def test_a_word_that_ordinary_tools_claim_too_does_not_bring_a_service_in(tools, goal):
    assert services_in(pick(goal, tools)) == set()


def test_a_service_close_in_meaning_takes_part_without_its_words(tools):
    near = [{c: 0.9 if c == "outlook.search_mail" else 0.1 for c in tools}]
    goal = "did Dana write back yet"
    assert "outlook" not in services_in(pick(goal, tools))
    assert "outlook.search_mail" in pick(goal, tools, similarities=near).ids
    vague = [{c: 0.3 if c.startswith("github.") else 0.1 for c in tools}]  # the closest, but not close
    assert services_in(pick("what is 18% of 2450", tools, similarities=vague)) == set()


def test_the_last_part_of_a_long_request_keeps_its_tool(tools):
    goal = (
        "Inspect my container, check its stats, read its log, check the memory, check the disk, write a summary to "
        "/tmp/a.md, hash that file, then copy it to /tmp/b.md"
    )
    assert "files.copy" in pick(goal, tools).ids


def test_a_tool_brings_what_it_is_used_with(tools):
    assert {"files.list", "files.read"} <= with_companions(["files.copy"], tools)
    assert "outlook.search_mail" in with_companions(["outlook.get_mail"], tools)  # its text names it
    assert with_companions(["files.copy"], {"files.copy": {}}) == {"files.copy"}  # only what the user has


def test_words_inside_a_path_are_not_the_request():
    assert without_paths("Copy /data/archive/app.yaml to ~/backup/docker/") == "Copy  file  to  file "
    assert without_paths("open https://example.com/docker/logs") == "open https://example.com/docker/logs"


def test_no_clue_shows_everything_and_the_last_plans_tools_stay(tools):
    for goal in ("again", "quux frobnicate"):
        assert not pick(goal, tools).confident and pick(goal, tools).ids == sorted(tools)
    assert "camera.record" in pick("search the web for flutter", tools, sticky=["camera.record", "gone.tool"]).ids


def test_only_an_mcp_target_is_a_service():
    assert is_service({"targets": [{"executor_id": MCP_EXECUTOR}]})
    assert not is_service({"targets": [{"executor_id": "device_executor"}]}) and not is_service({})


async def embed(texts):
    return [[1.0, float("web" in t.lower()), float("file" in t.lower())] for t in texts]


async def test_the_mode_works_with_and_without_the_index(tools):
    ready = CapabilityRetriever(Mode.TOOLS, index=CapabilityIndex(embed, timeout_seconds=30))
    choice = await ready.choose(FLUTTER, tools)
    assert choice.by is Chooser.TOOLS and choice.selection.reason == "tools" and choice.notes["rag_reason"] == "rag"

    async def slow(texts):
        await asyncio.sleep(5)
        return await embed(texts)

    for index in (None, CapabilityIndex(slow, timeout_seconds=0.01)):
        choice = await CapabilityRetriever(Mode.TOOLS, index=index).choose(FLUTTER, tools)
        assert choice.selection.confident and "files.read" in choice.selection.ids  # by its words, not everything
        assert choice.selection.reason == "tools_words_only"


async def test_a_short_follow_up_needs_the_last_plans_tools(tools):
    retriever = CapabilityRetriever(Mode.TOOLS)
    alone = await retriever.choose("and another photo", tools, depends_on_history=True)
    assert not alone.selection.confident and alone.selection.reason == "short_followup"
    after = await retriever.choose("and another photo", tools, sticky=["camera.capture"], depends_on_history=True)
    assert after.selection.confident and "camera.capture" in after.selection.ids


async def test_a_warm_index_only_embeds_the_request_and_a_reload_keeps_it(tools):
    seen: list[int] = []

    async def counting(texts):
        seen.append(len(texts))
        return await embed(texts)

    index = CapabilityIndex(counting, timeout_seconds=30)
    await index.warm(tools)
    assert len(seen) == 1
    reloaded = CapabilityIndex(counting, timeout_seconds=30, known=index)
    await reloaded.tool_similarities(["find a file"], tools)
    await reloaded.narrow("find a file on the web", tools)
    assert seen[1:] == [1, 1]  # the requests only


async def test_a_failing_warm_up_is_not_an_error():
    async def broken(texts):
        raise RuntimeError("no model")

    await CapabilityIndex(broken).warm({"files.read": {"description": "Read"}})


@pytest.mark.parametrize(
    ("goal", "joins", "chooses"),
    [
        ("Find the docker container that has exited, and show me its last log lines", True, True),
        ("Look up Priya in my contacts and show her phone number as a notification on my laptop.", True, False),
    ],
)
def test_a_request_with_parts_gets_the_tools_that_join_its_steps(tools, goal, joins, chooses):
    ids = pick_tools(parts_of(goal), tools).ids
    assert (JOIN_RESULTS in ids, CHOOSE_ITEM in ids) == (joins, chooses)


def test_a_request_with_one_part_has_nothing_to_join(tools):
    assert JOIN_RESULTS not in pick_tools(parts_of("List the docker containers"), tools).ids
