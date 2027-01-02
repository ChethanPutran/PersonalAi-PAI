# situation

One live, short picture of what is going on for a user, read from the services that own the data (design
`design_docs/05_memory_and_context/situation.md`, PAI-MEM-013). Nothing is stored or cached. A line holds only names,
fixed words, numbers and times, never a log line, a goal, a parameter, an output or an error text. The one user is the built-in step
`situation.get` (LOW risk, no approval, listed only while `situation.enabled` is on; its result is untrusted).

- `models.py`: `Situation`, `SituationLine`, `SituationPart`.
- `sources.py`: one method per part; no dict leaves this file.
- `service.py`: `SituationService.snapshot`: runs the sources under one timeout, sorts and cuts.
- `select.py`: which parts a request needs, from its words. While the picture is on, "stop it" and "is anything wrong?"
  are planned, never answered as small talk.
- `block.py`: the RUNNING NOW block of both planner prompts and of an agent run (once, at its start, never the run
  itself), while `situation.in_planner` is on too.
- `plugin.py`, `handlers.py`: the `situation.get` step. Settings: `situation:` (reload group `situation`).

Tests: `.venv/bin/python -m pytest tests/situation -q`.
