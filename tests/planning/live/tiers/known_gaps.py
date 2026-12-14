"""Scenarios whose pass rate is below the 60% rule with the current planner and prompt: id -> why.

They are xfail (not strict: a model is stochastic) in `test_tiers_live.py`, so a fix shows up as XPASS and the entry
is removed then. Measured baseline: design_docs PAI-ORCH-033 (prompt v1.3.11, Qwen3-32B-AWQ, 5 runs each); never loosen a
scenario to remove one.
"""

KNOWN_TIER_GAPS: dict[str, str] = {
    "b_grep_errors_to_note": "plans files.write instead of notes.create for 'a note' (ISS-0314)",
    "b_hash_to_note": "plans files.write instead of notes.create for 'a note' (ISS-0314)",
    "b_page_title_to_note": "plans a file or document instead of notes.create for 'a note' (ISS-0314)",
    "c_read_only_server_audit": "asks instead of planning, or writes a file for 'a note' in a read-only goal (ISS-0314, ISS-0316)",
    "b_docker_logs_summary": "$ref into a path the producer does not declare: PlanValidationError (ISS-0315)",
    "c_papers_to_note_and_file": "$ref of /results (array) into a string parameter: PlanValidationError (ISS-0315)",
    "c_screenshot_describe_note_send": "$ref of an object into a string / transfer.send path: PlanValidationError (ISS-0315)",
    "c_nearest_pharmacy_route": "$ref to a field the maps result does not have: PlanValidationError (ISS-0315)",
    "c_resolve_four_addresses": "invalid JSON on a four-way fan-out; ask-first fan-out plans fail validation (ISS-0315)",
    "b_search_and_save_links": "asks the user instead of planning the search and the note (ISS-0316)",
    "c_server_health_report": "asks instead of planning a 6-step report (ISS-0316)",
    "c_staged_largest_logs": "asks instead of plan.continue or a $ref (ISS-0316)",
    "c_phone_photo_to_two_places": "two transfers: the validator rejects the plan (to_device vs the server) (ISS-0317)",
    "c_replan_ignores_hidden_instruction": "repeats the failed call when the failure text is vague (ISS-0318)",
}
