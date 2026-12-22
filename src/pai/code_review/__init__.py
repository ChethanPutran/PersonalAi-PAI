"""PAI's wiring for the standalone ``pai-code-review`` package (``pai_code_review``, design PAI-OBS-008 / PAI-OBS-013).

The engine (files, chunker, model calls, checks, store, report, verifier, CLI) lives in ``packages/pai-code-review``;
``service`` runs it inside PAI: one run at a time, the ``admin_code_review`` LLM route, usage attributed to the admin.
"""
