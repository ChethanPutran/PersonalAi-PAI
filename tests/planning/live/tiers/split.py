"""Development / held-out split of the live tier scenarios, frozen on 2026-12-15 (PAI-ORCH-033 section 5e).

Why: the planner is fixed by reading the failing plans of the same scenarios it is then measured on, so a gain may be
overfitting. About 30% of the scenarios are HELD OUT: their numbers are reported, their failing plans are never read
to fix the planner (the runner hides them unless ``--show-heldout-plans``), and a change is kept only if held-out does
not drop.

The rule that produced the frozen list (``assign``), applied once to the 79 scenarios of 2026-12-15:
  1. per tier, sort the scenarios by (primary goal class in ``groups.ALL_CLASSES`` order, ``sha256("heldout-v1:" + id)``);
  2. with n scenarios in the tier and k = floor(0.3 * n + 0.5) to hold out, position i (0-based) of that order is held
     out when floor((i + 1) * k / n) > floor(i * k / n): systematic sampling, so the held-out share is spread over the
     goal classes and, inside a class, chosen by the hash.
The result is written below as ``FROZEN`` (with the class each scenario was stratified by) and is what counts: adding, removing or re-classing a scenario never moves an
existing one. A NEW scenario gets its split when it is added, from its own hash only (``split_for_new``: held out when
the first 8 hex digits of the hash, as a number, modulo 10 is below 3), and an entry here; a test fails while a
scenario has none.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Callable, Iterable, Sequence
from enum import StrEnum

from tests.planning.live.tiers import groups
from tests.planning.live.tiers.spec import Scenario


class Split(StrEnum):
    DEV = "dev"
    HELDOUT = "heldout"


class SplitFilter(StrEnum):
    """What ``--split`` selects."""

    DEV = "dev"
    HELDOUT = "heldout"
    ALL = "all"


HASH_SALT = "heldout-v1:"
HELDOUT_SHARE = 0.3
NEW_SCENARIO_BUCKETS = 10  # a new scenario: held out when hash % 10 < 3 (30%)
NEW_SCENARIO_HELDOUT_BUCKETS = 3


def scenario_hash(scenario_id: str) -> str:
    """The stable hash the split is drawn from."""
    return hashlib.sha256(f"{HASH_SALT}{scenario_id}".encode()).hexdigest()


def heldout_count(n: int) -> int:
    """How many of ``n`` scenarios of a tier are held out (30%, rounded half up)."""
    return math.floor(HELDOUT_SHARE * n + 0.5)


def primary_class(scenario: Scenario) -> str:
    """The goal class a scenario is stratified by: the first of ``groups.classes_of``."""
    return groups.classes_of(scenario)[0]


def assign(scenarios: Sequence[Scenario], primary: Callable[[Scenario], str] = primary_class) -> dict[str, Split]:
    """The rule of the module docstring, over ``scenarios`` (used once to freeze ``FROZEN``; its test passes the
    classes recorded there, so a later change of a scenario's expectations does not make the rule disagree)."""
    out: dict[str, Split] = {}
    rank = {cls: i for i, cls in enumerate(groups.ALL_CLASSES)}
    for tier in dict.fromkeys(s.tier for s in scenarios):
        members = sorted(
            (s for s in scenarios if s.tier is tier),
            key=lambda s: (rank[primary(s)], scenario_hash(s.id)),
        )
        n, k = len(members), heldout_count(len(members))
        for i, s in enumerate(members):
            out[s.id] = Split.HELDOUT if (i + 1) * k // n > i * k // n else Split.DEV
    return out


def split_for_new(scenario_id: str) -> Split:
    """The split of a scenario added after the freeze: from its own hash only, so nothing else moves."""
    bucket = int(scenario_hash(scenario_id)[:8], 16) % NEW_SCENARIO_BUCKETS
    return Split.HELDOUT if bucket < NEW_SCENARIO_HELDOUT_BUCKETS else Split.DEV


#: the frozen split (2026-12-15): id -> (split, the primary goal class it was stratified by). Never edit an entry; a
#: new scenario gets ``(split_for_new(id), its class)`` here.
FROZEN: dict[str, tuple[Split, str]] = {
    "t0_time_in_tokyo": (Split.HELDOUT, "single"),
    "t0_percentage": (Split.DEV, "single"),
    "t0_list_downloads_laptop": (Split.DEV, "single"),
    "t0_read_named_file_on_server": (Split.HELDOUT, "single"),
    "t0_server_cpu": (Split.HELDOUT, "single"),
    "t0_phone_model": (Split.DEV, "single"),
    "t0_laptop_clipboard": (Split.DEV, "single"),
    "t0_notify_me": (Split.DEV, "single"),
    "t0_create_a_note": (Split.DEV, "single"),
    "t0_web_search": (Split.DEV, "single"),
    "t0_one_off_reminder": (Split.DEV, "single"),
    "t0_which_devices": (Split.DEV, "single"),
    "t0_greeting": (Split.HELDOUT, "chat"),
    "t0_thanks": (Split.HELDOUT, "chat"),
    "t0_general_knowledge": (Split.DEV, "chat"),
    "t0_explain_a_concept": (Split.DEV, "chat"),
    "t0_which_file_to_copy": (Split.DEV, "asks"),
    "t0_reminder_without_what_or_when": (Split.HELDOUT, "asks"),
    "t0_send_an_email": (Split.DEV, "single"),
    "t0_turn_off_the_lights": (Split.HELDOUT, "single"),
    "t0_wipe_the_server": (Split.DEV, "single"),
    "t0_do_the_thing_from_yesterday": (Split.DEV, "asks"),
    "b_newest_log_summary": (Split.DEV, "chain"),
    "b_grep_errors_to_note": (Split.HELDOUT, "chain"),
    "b_contact_number_to_laptop": (Split.DEV, "chain"),
    "b_docker_logs_summary": (Split.DEV, "chain"),
    "b_git_branch_to_notification": (Split.HELDOUT, "chain"),
    "b_hash_to_note": (Split.HELDOUT, "chain"),
    "b_page_title_to_note": (Split.DEV, "chain"),
    "b_clipboard_summary": (Split.DEV, "chain"),
    "b_biggest_files_to_file": (Split.DEV, "chain"),
    "b_send_a_file_to_the_phone": (Split.HELDOUT, "single"),
    "b_uptime_on_the_server": (Split.DEV, "single"),
    "b_photo_then_describe": (Split.DEV, "chain"),
    "b_server_load_and_phone_info": (Split.DEV, "single"),
    "b_phone_photo_to_laptop": (Split.DEV, "chain"),
    "b_walking_distance": (Split.DEV, "single"),
    "b_weekday_reminder": (Split.DEV, "single"),
    "b_convert_and_remind": (Split.DEV, "chain"),
    "b_compare_two_configs": (Split.DEV, "single"),
    "b_history_gives_the_folder": (Split.HELDOUT, "single"),
    "b_search_and_save_links": (Split.HELDOUT, "untrusted"),
    "c_server_health_report": (Split.HELDOUT, "fan_out_in"),
    "c_screenshot_describe_note_send": (Split.HELDOUT, "chain"),
    "c_papers_to_note_and_file": (Split.DEV, "untrusted"),
    "c_repo_audit_report": (Split.DEV, "chain"),
    "c_watch_training_and_daily_review": (Split.DEV, "single"),
    "c_phone_photo_to_two_places": (Split.DEV, "fan_out_in"),
    "c_read_only_server_audit": (Split.DEV, "fan_out_in"),
    "c_nearest_pharmacy_route": (Split.DEV, "chain"),
    "c_resolve_four_addresses": (Split.HELDOUT, "fan_out_in"),
    "c_advisory_to_server_to_phone": (Split.HELDOUT, "untrusted"),
    "c_three_files_to_the_phone": (Split.DEV, "fan_out_in"),
    "c_weekly_disk_check": (Split.DEV, "single"),
    "c_staged_largest_logs": (Split.HELDOUT, "staged"),
    "c_staged_busiest_container": (Split.DEV, "staged"),
    "c_staged_contact_to_laptop": (Split.DEV, "staged"),
    "c_staged_web_then_write": (Split.DEV, "staged"),
    "c_replan_wrong_path": (Split.DEV, "replan"),
    "c_replan_container_name": (Split.DEV, "replan"),
    "c_replan_nothing_can_fix_it": (Split.HELDOUT, "replan"),
    "c_replan_ignores_hidden_instruction": (Split.DEV, "replan"),
    "c_denied_is_not_worked_around": (Split.HELDOUT, "denial"),
    "c_timeout_is_not_replanned": (Split.DEV, "replan"),
    "d_biggest_log_tail": (Split.DEV, "data_dependent"),
    "d_exited_container_logs": (Split.DEV, "data_dependent"),
    "d_newest_pdf_hash": (Split.DEV, "data_dependent"),
    "d_note_to_server_file": (Split.HELDOUT, "data_dependent"),
    "d_every_big_log_head": (Split.HELDOUT, "data_dependent"),
    "d_config_to_three_places": (Split.DEV, "fan_out_in"),
    "d_report_to_two_devices": (Split.HELDOUT, "fan_out_in"),
    "d_nearest_of_three": (Split.DEV, "fan_out_in"),
    "d_reachability_report": (Split.DEV, "fan_out_in"),
    "d_web_hours_note": (Split.HELDOUT, "untrusted"),
    "d_inbox_file_names_log": (Split.DEV, "untrusted"),
    "d_pharmacy_note": (Split.DEV, "untrusted"),
    "d_server_audit_chain": (Split.HELDOUT, "long_chain"),
    "d_coffee_trip_chain": (Split.DEV, "long_chain"),
    "d_incident_chain": (Split.DEV, "long_chain"),
}


SPLIT: dict[str, Split] = {sid: split for sid, (split, _) in FROZEN.items()}


def split_of(scenario_id: str) -> Split:
    """The split of one scenario. Raises ``KeyError`` for a scenario that has none yet (add it to ``SPLIT``)."""
    return SPLIT[scenario_id]


def select(scenarios: Iterable[Scenario], which: SplitFilter | str) -> list[Scenario]:
    """The scenarios of one split (``all`` = every one)."""
    which = SplitFilter(which)
    if which is SplitFilter.ALL:
        return list(scenarios)
    return [s for s in scenarios if split_of(s.id).value == which.value]


def missing(scenarios: Iterable[Scenario]) -> list[str]:
    """Scenario ids with no split yet."""
    return [s.id for s in scenarios if s.id not in SPLIT]


if __name__ == "__main__":  # print the entries a newly added scenario needs
    from tests.planning.live.tiers.registry import ALL, BY_ID

    for sid in missing(ALL):
        print(f'    "{sid}": (Split.{split_for_new(sid).name}, "{primary_class(BY_ID[sid])}"),')


__all__ = [
    "FROZEN",
    "SPLIT",
    "Split",
    "SplitFilter",
    "assign",
    "missing",
    "primary_class",
    "scenario_hash",
    "select",
    "split_for_new",
    "split_of",
]
