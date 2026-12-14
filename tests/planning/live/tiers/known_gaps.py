"""Scenarios whose pass rate is below the 60% rule with the current planner and prompt: id -> why.

They are xfail (not strict: a model is stochastic) in `test_tiers_live.py`, so a fix shows up as XPASS and the entry
is removed then. Measured baseline: design_docs PAI-ORCH-033 (prompt v1.3.11; first fix round on v1.3.14, section 7); never loosen a
scenario to remove one.
"""

KNOWN_TIER_GAPS: dict[str, str] = {
    "b_page_title_to_note": "plans notes.create but opens the page with browser.navigate instead of web.get_page_metadata (ISS-0314)",
    "c_read_only_server_audit": "3 of 5 once, then timeouts and a dropped final reply: unstable (ISS-0316)",
    "c_nearest_pharmacy_route": "joins several directions fields into one path or note body: PlanValidationError (ISS-0315)",
    "c_resolve_four_addresses": "invalid JSON on a four-way fan-out; ask-first fan-out plans fail validation (ISS-0315)",
    "c_server_health_report": "6-step report: numbers or several results into one text, invalid JSON, or timeouts (ISS-0315, ISS-0316)",
    "c_replan_ignores_hidden_instruction": "repeats the failed call although the digest shows it and the prompt says to answer (ISS-0318)",
}
