# situation

One live, short picture of what is going on for a user, read from the services that own the data (design
`design_docs/05_memory_and_context/situation.md`, PAI-MEM-013). Nothing is stored or cached. A line holds only names,
fixed words, numbers and times, never a log line, a goal, a parameter, an output or an error text. Nothing calls it yet.

- `models.py`: `Situation`, `SituationLine`, `SituationPart`.
- `sources.py`: one method per part; no dict leaves this file.
- `service.py`: `SituationService.snapshot`: runs the sources under one timeout, sorts and cuts.

Tests: `.venv/bin/python -m pytest tests/situation -q`.
