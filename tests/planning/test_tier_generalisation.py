"""Generalisation checks of the live tiers, offline (PAI-ORCH-033 section 5e): the frozen dev / held-out split, the
committed paraphrases and their validation, the wording round-robin of the runner, and the reports (no model)."""

import asyncio
import json
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from pai.planning.models import TaskSpec
from tests.planning.live.tiers import comparison, paraphrase, runner, split
from tests.planning.live.tiers.registry import ALL, BY_ID, BY_TIER
from tests.planning.live.tiers.runner import RunOutcome, ScenarioResult
from tests.planning.live.tiers.spec import Code, Failure
from tests.planning.live.tiers.split import FROZEN, SPLIT, Split, SplitFilter

ROOT = Path(__file__).resolve().parents[2]
HELDOUT_ID = "t0_time_in_tokyo"
DEV_ID = "t0_percentage"


# ------------------------------------------------------------------ the split


def test_every_scenario_has_a_frozen_split_and_no_entry_is_stale():
    assert split.missing(ALL) == [], (
        "add the new scenario to tiers/split.py FROZEN (python -m tests.planning.live.tiers.split)"
    )
    assert set(SPLIT) <= set(BY_ID), f"entries for scenarios that no longer exist: {sorted(set(SPLIT) - set(BY_ID))}"


def test_the_frozen_list_is_what_the_documented_rule_gives():
    frozen = [BY_ID[sid] for sid in FROZEN]
    assert split.assign(frozen, primary=lambda s: FROZEN[s.id][1]) == SPLIT
    assert split.assign(list(reversed(frozen)), primary=lambda s: FROZEN[s.id][1]) == SPLIT  # order does not matter


def test_about_thirty_percent_of_every_tier_is_held_out_and_spread_over_the_classes():
    for tier, members in BY_TIER.items():
        frozen = [s for s in members if s.id in FROZEN]
        held = [s for s in frozen if SPLIT[s.id] is Split.HELDOUT]
        assert len(held) == split.heldout_count(len(frozen)), tier
        assert 0.25 <= len(held) / len(frozen) <= 0.35, tier
    by_class = Counter((cls, s) for cls, s in FROZEN.values())
    for cls in {c for _, c in FROZEN.values()}:
        total = by_class[(cls, Split.DEV)] + by_class[(cls, Split.HELDOUT)]
        if total >= 3:  # a class with three or more scenarios has some of each
            assert by_class[(cls, Split.DEV)] and by_class[(cls, Split.HELDOUT)], cls


def test_a_new_scenario_gets_its_split_from_its_own_hash_only():
    assert split.split_for_new("x_new_one") == split.split_for_new("x_new_one")
    share = sum(split.split_for_new(f"x_{i}") is Split.HELDOUT for i in range(2000)) / 2000
    assert 0.25 < share < 0.35
    assert split.scenario_hash("a") != split.scenario_hash("b") and len(split.scenario_hash("a")) == 64


def test_the_split_filter_selects_dev_heldout_or_all():
    dev, held = split.select(ALL, "dev"), split.select(ALL, SplitFilter.HELDOUT)
    assert len(dev) + len(held) == len(ALL) == len(split.select(ALL, "all"))
    assert all(SPLIT[s.id] is Split.DEV for s in dev) and all(SPLIT[s.id] is Split.HELDOUT for s in held)
    with pytest.raises(ValueError):
        split.select(ALL, "train")


def test_the_runner_script_takes_the_new_flags():
    sys.path.insert(0, str(ROOT / "scripts"))
    import run_live_planner_tiers as script

    args = script.parse_args(["--split", "dev", "--paraphrases", "3"])
    assert (args.split, args.paraphrases, args.show_heldout_plans) == ("dev", 3, False)
    assert script.parse_args([]).split == "all" and script.parse_args([]).paraphrases == 0
    with pytest.raises(SystemExit):
        script.parse_args(["--paraphrases", "4"])


# ------------------------------------------------------------------ held-out failures stay hidden


def failing_result(sid, plan_text="PLAN-TEXT-SECRET", detail="DETAIL-TEXT"):
    outcome = RunOutcome(failures=[Failure(Code.MISSING_CAPABILITY, detail)], plans=[plan_text])
    return ScenarioResult(BY_ID[sid], [outcome, RunOutcome()])


def test_held_out_failing_plans_and_details_are_not_printed_without_the_flag(capsys):
    sys.path.insert(0, str(ROOT / "scripts"))
    import run_live_planner_tiers as script

    results = [failing_result(HELDOUT_ID), failing_result(DEV_ID, "DEV-PLAN", "DEV-DETAIL")]
    script.print_failures("single_shot", "tier0", results, show_plans=True)
    out = capsys.readouterr().out
    assert HELDOUT_ID in out and "missing_capability" in out and "[held-out]" in out
    assert "PLAN-TEXT-SECRET" not in out and "DETAIL-TEXT" not in out
    assert "DEV-PLAN" in out and "DEV-DETAIL" in out
    script.print_failures("single_shot", "tier0", results, show_plans=True, show_heldout_plans=True)
    assert "PLAN-TEXT-SECRET" in capsys.readouterr().out


def test_the_json_keeps_held_out_failure_codes_but_not_plans_or_details_without_the_flag():
    held, dev = failing_result(HELDOUT_ID), failing_result(DEV_ID, "DEV-PLAN", "DEV-DETAIL")
    record = comparison.scenario_record(held)
    text = json.dumps(record)
    assert record["split"] == "heldout" and record["runs"][0]["failures"] == [{"code": "missing_capability"}]
    assert "PLAN-TEXT-SECRET" not in text and "DETAIL-TEXT" not in text
    assert "PLAN-TEXT-SECRET" in json.dumps(comparison.scenario_record(held, show_heldout_plans=True))
    record = comparison.scenario_record(dev)
    assert record["split"] == "dev" and record["runs"][0]["plans"] == ["DEV-PLAN"]
    whole = json.dumps(comparison.strategy_record([held, dev], comparison.Price()))
    assert "PLAN-TEXT-SECRET" not in whole and "DEV-PLAN" in whole


# ------------------------------------------------------------------ paraphrases


def test_every_scenario_has_three_committed_paraphrases_of_its_current_goal():
    data = paraphrase.load()
    assert data.generator.get("model") and "key" not in json.dumps(data.generator).lower()
    assert set(data.scenarios) == set(BY_ID), (
        "generate paraphrases for new scenarios (scripts/generate_tier_paraphrases.py)"
    )
    for sid, entry in data.scenarios.items():
        assert entry.original == BY_ID[sid].goal, f"{sid}: the goal changed, regenerate its paraphrases"
        assert len({p.lower() for p in entry.paraphrases}) == paraphrase.PARAPHRASES_PER_SCENARIO, sid
        assert all(0 <= i < paraphrase.PARAPHRASES_PER_SCENARIO for i in entry.hand_fixed), sid


def test_every_committed_paraphrase_keeps_the_values_adds_nothing_and_is_not_a_copy():
    bad = {
        (sid, i): why
        for sid, entry in paraphrase.load().scenarios.items()
        for i, text in enumerate(entry.paraphrases)
        if (why := paraphrase.problems(entry.original, text, sid))
    }
    assert bad == {}


def test_literals_cover_paths_files_hosts_numbers_names_and_titles():
    found = paraphrase.literals(BY_ID["b_hash_to_note"].goal, "b_hash_to_note")
    assert {"/home/amy/Downloads/setup.iso", "SHA-256", "ISO hash"} <= found
    assert {"github.com", "443", "/tmp/pai/reachability.txt"} <= paraphrase.literals(
        BY_ID["d_reachability_report"].goal
    )
    assert {"Priya"} <= paraphrase.literals(BY_ID["b_contact_number_to_laptop"].goal)
    assert {"three", "20"} <= paraphrase.literals(BY_ID["c_staged_largest_logs"].goal)
    assert {"milk", "eggs", "bread", "Shopping"} <= paraphrase.literals(
        BY_ID["t0_create_a_note"].goal, "t0_create_a_note"
    )


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Read /data/pai/notes.txt on my server.", "same as the original"),
        ("Open notes.txt on my server.", "lost the value '/data/pai/notes.txt'"),
        ("Show me /data/pai/notes.txt on the laptop.", "lost the word 'server'"),
        ("Show /data/pai/notes.txt from my server and /etc/passwd too.", "added the value '/etc/passwd'"),
        ("Show /data/pai/notes.txt from my server, then delete it.", "added an action 'delete'"),
        ("Show /data/pai/notes.txt from my server and send it to my phone.", "added the device 'phone'"),
        ("Please read /data/pai/notes.txt on my server.", "near-copy"),
        ("", "empty"),
    ],
)
def test_a_bad_paraphrase_is_rejected_with_the_reason(text, reason):
    found = paraphrase.problems("Read /data/pai/notes.txt on my server.", text)
    assert any(reason in why for why in found), found


def test_a_good_paraphrase_passes():
    assert (
        paraphrase.problems(
            "Read /data/pai/notes.txt on my server.", "Show me what /data/pai/notes.txt holds, server side."
        )
        == []
    )


# ------------------------------------------------------------------ the runner's wording round-robin


def test_runs_cycle_through_the_original_and_the_paraphrases():
    assert [paraphrase.wording_index(r, 3) for r in range(6)] == [0, 1, 2, 3, 0, 1]
    assert [paraphrase.wording_index(r, 1) for r in range(4)] == [0, 1, 0, 1]
    assert {paraphrase.wording_index(r, 0) for r in range(5)} == {0}
    with pytest.raises(ValueError):
        paraphrase.wording_index(0, 4)


class GoalRecorder:
    """A planner that remembers every goal it was asked to plan and returns one reply step."""

    def __init__(self):
        self.goals = []

    async def create_plan(self, goal, context):
        self.goals.append(goal)
        return SimpleNamespace(tasks=[TaskSpec(id="r", capability="chat.reply", parameters={})])


class Pool:
    def __init__(self, planner):
        self.planner = planner

    async def get(self, *_a):
        return self.planner


def test_the_runner_plans_each_wording_in_turn_and_records_it():
    planner = GoalRecorder()
    s = BY_ID[DEV_ID]
    result = asyncio.new_event_loop().run_until_complete(runner.run_scenario(Pool(planner), s, 4, paraphrases=3))
    texts = paraphrase.load().scenarios[s.id].paraphrases
    assert planner.goals == [s.goal, *texts]
    assert [o.wording for o in result.outcomes] == [0, 1, 2, 3] and result.scenario.goal == s.goal
    planner.goals.clear()
    plain = asyncio.new_event_loop().run_until_complete(runner.run_scenario(Pool(planner), s, 2))
    assert planner.goals == [s.goal, s.goal] and {o.wording for o in plain.outcomes} == {0}


# ------------------------------------------------------------------ reports


def runs(sid, pattern):
    """A result whose run i used wording i % 4 and passed when pattern[i] is 1."""
    outcomes = []
    for i, ok in enumerate(pattern):
        o = RunOutcome(wording=i % 4)
        if not ok:
            o.failures.append(Failure(Code.MISSING_CAPABILITY, "x"))
        outcomes.append(o)
    return ScenarioResult(BY_ID[sid], outcomes)


def test_tier_stats_show_dev_and_held_out_side_by_side_with_the_gap():
    results = [runs(DEV_ID, [1, 1, 1, 1]), runs(HELDOUT_ID, [1, 0, 0, 0])]
    stats = comparison.summarize_tier(results, comparison.Price())
    assert (stats.dev.passed, stats.dev.runs, stats.heldout.passed, stats.heldout.runs) == (4, 4, 1, 4)
    assert stats.dev_minus_heldout == 0.75 and stats.heldout.low < stats.heldout.high
    assert (stats.original_wording.passed, stats.original_wording.runs) == (2, 2)
    assert (stats.paraphrased.passed, stats.paraphrased.runs) == (3, 6)
    table = comparison.render_tier_table("tier0", {"single_shot": stats})
    assert "held-out runs" in table and "+75 pts" in table and "paraphrased" in table


def test_the_split_and_wording_report_flags_wording_sensitive_scenarios():
    results = [runs(DEV_ID, [1, 0, 0, 0, 1, 0, 0, 0]), runs(HELDOUT_ID, [1, 1, 1, 1])]
    (row,) = comparison.wording_sensitive(results)
    assert row.id == DEV_ID and row.original.rate == 1.0 and row.paraphrased.rate == 0.0 and row.split == "dev"
    text = comparison.render_split({"single_shot": results})
    assert "dev vs held-out" in text and "wording-sensitive" in text and DEV_ID in text
    record = json.loads(json.dumps(comparison.strategy_record(results, comparison.Price()), default=str))
    assert record["by_split"]["tier0"]["dev"]["runs"] == 8 and record["by_split"]["all"]["heldout"]["runs"] == 4
    assert record["wording_sensitive"][0]["id"] == DEV_ID
    assert record["scenarios"][0]["by_wording"]["original"]["runs"] == 2
    assert comparison.RESULT_FILE_VERSION == 4


def test_without_paraphrases_the_wording_block_is_left_out():
    results = [runs(DEV_ID, [1, 1]), runs(HELDOUT_ID, [1, 0])]
    for o in (o for r in results for o in r.outcomes):
        o.wording = 0
    text = comparison.render_split({"single_shot": results})
    assert "held-out" in text and "wording-sensitive" not in text
    assert comparison.wording_sensitive(results) == []


# ------------------------------------------------------------------ a hosted gateway's rate limit


class RateLimitedOnce:
    """Refuses the first plan request with the gateway's 429 text, then plans."""

    def __init__(self, refusals=1):
        self.refusals, self.calls = refusals, 0

    async def create_plan(self, goal, context):
        self.calls += 1
        if self.calls <= self.refusals:
            raise RuntimeError("AIRouter request failed: AIRouter HTTP 429: rate limit. Retry in 22 seconds.")
        return SimpleNamespace(tasks=[TaskSpec(id="r", capability="chat.reply", parameters={})])


def test_a_rate_limited_plan_request_is_made_again_after_the_named_wait(monkeypatch):
    waits = []

    async def no_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(runner, "_wait", no_sleep)
    planner = RateLimitedOnce()
    outcome = asyncio.new_event_loop().run_until_complete(runner.run_once(Pool(planner), BY_ID[DEV_ID]))
    assert planner.calls == 2 and waits == [22 + runner.RATE_LIMIT_SLACK_SECONDS]
    assert not any(f.code in (Code.PLANNER_ERROR, Code.LLM_UNAVAILABLE) for f in outcome.failures)
    stubborn = RateLimitedOnce(refusals=99)
    outcome = asyncio.new_event_loop().run_until_complete(runner.run_once(Pool(stubborn), BY_ID[DEV_ID]))
    assert stubborn.calls == runner.RATE_LIMIT_RETRIES + 1
    assert [f.code for f in outcome.failures] == [Code.LLM_UNAVAILABLE]  # the endpoint, not the planner
    assert runner.rate_limit_wait("HTTP 500") is None
    assert (
        runner.rate_limit_wait("HTTP 429") == runner.RATE_LIMIT_DEFAULT_WAIT_SECONDS + runner.RATE_LIMIT_SLACK_SECONDS
    )
