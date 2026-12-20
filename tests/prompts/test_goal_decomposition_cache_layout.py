"""planning.goal_decomposition v1.3.20+ (PAI-LLM-012): what is the same for every request of a user (the rules, then the
capability list) comes first, what changes per request after it, so a provider's prompt cache can reuse the prefix.

Measured before the change: two goals shared 11.2k of 89k characters (the current time, to the microsecond, sat before
the 76k-character capability list), so neither another goal nor the correction call of the same goal could reuse it."""

from pai.config.models.prompts import PromptRegistryConfig
from pai.prompts.registry import PromptRegistry

CAPABILITIES = "\n".join(f"- fam{i}.cap\n    Does thing {i}.\n    parameters:\n      x: string" for i in range(40))
BASE = dict(
    capabilities_block=CAPABILITIES,
    memory_block="",
    history_block="",
    user_tz="Asia/Kolkata",
    chat_capability_id="chat.reply",
    chat_ask_capability_id="chat.ask",
    source_device="dev-1",
    task_references=True,
    devices_block="- laptop (desktop)",
    folders_block="- laptop: home = /home/u",
    staged_planning=True,
)


def _render(goal: str, time: str, version: str | None = None, **extra: object) -> str:
    prompt = PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True)).get(
        "planning.goal_decomposition", version=version
    )
    return prompt.render(**{**BASE, "goal": goal, "current_time": time, "is_retry": False, **extra})


def _shared_prefix(a: str, b: str) -> int:
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    return n


def test_two_requests_share_everything_up_to_the_end_of_the_capability_list():
    a = _render("list my files", "2026-12-20T16:20:17.992915+00:00")
    b = _render("what time is it in Tokyo?", "2026-12-20T16:21:03.001002+00:00")
    end_of_capabilities = a.index(CAPABILITIES) + len(CAPABILITIES)
    assert _shared_prefix(a, b) >= end_of_capabilities
    # before v1.3.20 the time came first and cut the shared part short
    old_a = _render("list my files", "2026-12-20T16:20:17.992915+00:00", version="v1.3.18")
    old_b = _render("what time is it in Tokyo?", "2026-12-20T16:21:03.001002+00:00", version="v1.3.18")
    assert _shared_prefix(old_a, old_b) < old_a.index(CAPABILITIES)


def test_a_correction_or_a_retry_keeps_the_first_calls_prefix():
    first = _render("list my files", "2026-12-20T16:20:17.992915+00:00")
    end_of_capabilities = first.index(CAPABILITIES) + len(CAPABILITIES)
    correction = _render("list my files", "2026-12-20T16:20:19.5+00:00", plan_feedback="- Task task_1: bad path")
    retry = _render("list my files", "2026-12-20T16:20:20.5+00:00", is_retry=True)
    assert _shared_prefix(first, correction) >= end_of_capabilities
    assert _shared_prefix(first, retry) >= end_of_capabilities


def test_the_per_request_parts_come_after_the_capability_list_and_nothing_was_lost():
    p = _render("list my files", "2026-12-20T16:20:17+00:00", is_retry=True, plan_feedback="- fix it")
    caps = p.index("## AVAILABLE CAPABILITIES")
    for section in ("## CONTEXT", "CURRENT UTC TIME: 2026-12-20T16:20:17+00:00", "The request came from device dev-1",
                    "## DEVICES", "## USER GOAL", "## RETRY", "## PLAN CORRECTION"):  # fmt: skip
        assert p.index(section) > caps, section
    assert "re-emit the tool tasks of the earlier attempt" in p
    assert "## RETRY" not in _render("list my files", "2026-12-20T16:20:17+00:00")
