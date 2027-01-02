"""What a review of real requests found (ISS-0564 to ISS-0568): raw search results as the reply, a dropped "yes", a
switched-off setting read as a refusal, and an unfinished request not said with the goal check off."""

from __future__ import annotations

import pytest

from pai.orchestration.fast_route import FastRouter, TurnRoute, accepts_offer
from pai.orchestration.outcome_check import render_outcome_block, unfinished_report
from pai.orchestration.retry_request import RetryDecision, decide
from pai.orchestration.script_reply import _reads_as_notes
from pai.planning.script.prepared import StepOutcome

OFFER = "Here is what I know. Would you like me to search for recent analyses?"


def _outcomes(capability: str) -> dict[str, StepOutcome]:
    return {"c1": StepOutcome(capability=capability)}


@pytest.mark.parametrize("capability", ["web.search_news", "research.search_papers", "maps.search_nearby"])
def test_lines_out_of_search_and_map_results_are_notes(capability: str) -> None:
    assert _reads_as_notes("A title\nhttps example", _outcomes(capability))
    assert not _reads_as_notes("Gymkhana Cricket Ground", _outcomes(capability))


def test_a_device_listing_is_said_whole() -> None:
    assert not _reads_as_notes("a.log\nb.log", _outcomes("files.list"))


@pytest.mark.parametrize("path", ["/data/data/app/files/photo.jpg", "C:\\Users\\me\\photo.jpg"])
def test_a_bare_file_path_is_no_reply(path: str) -> None:
    assert _reads_as_notes(path, _outcomes("camera.capture"))
    assert not _reads_as_notes(f"The photo is at {path}", _outcomes("camera.capture"))


@pytest.mark.parametrize("goal", ["Yes", "yes please", "sure, go ahead", "OK do it."])
def test_yes_to_an_offer_is_acted_on(goal: str) -> None:
    assert accepts_offer(goal, OFFER)
    router = FastRouter(object())
    assert router.quick(goal, OFFER) == (TurnRoute.ACT, "accepted_offer")


@pytest.mark.parametrize(
    ("goal", "last_reply"),
    [
        ("Yes", "Done."),
        ("Yes", ""),
        ("thanks", OFFER),
        ("no", OFFER),
        ("yes I think so too", OFFER),
        ("Yes", "How are you today?"),
    ],
)
def test_other_small_talk_stays_small_talk(goal: str, last_reply: str) -> None:
    assert not accepts_offer(goal, last_reply)


def test_try_again_after_a_switched_off_setting_runs_again() -> None:
    choice = decide({"c1": "device_setting"})
    assert choice is not None and choice.decision is RetryDecision.RERUN


def test_an_unfinished_request_is_said_without_the_goal_check() -> None:
    report = unfinished_report([])
    assert report.needs_report and "THE REQUEST IS NOT FINISHED" in render_outcome_block(report)
