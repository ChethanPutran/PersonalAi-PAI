"""Scenarios whose pass rate is below the 60% rule with the current planner and prompt: id -> why.

They are xfail (not strict: a model is stochastic) in `test_tiers_live.py`, so a fix shows up as XPASS and the entry
is removed then. Filled from the measured baseline (design_docs PAI-PLN-016); never loosen a scenario to remove one.
"""

KNOWN_TIER_GAPS: dict[str, str] = {}
