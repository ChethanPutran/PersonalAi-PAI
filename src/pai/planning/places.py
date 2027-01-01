"""Does a goal name a folder as the thing it is about, or only as the place where the thing is? (ISS-0521)

"Delete the report in /data/reports" names one path, and a plan that deletes that path deletes every report. The rule is the
same for a JSON plan and for a script. It reads English words, like the other checks of goals, and only ever makes a plan ask.
"""

from __future__ import annotations

import re

_PLACE_WORDS = r"\b(?:in|inside|from|under|within)\s+(?:the\s+)?(?:(?:folder|directory)\s+)?[\"'`]?"
_PATH_ENDS = r"(?![\w-]|[/.]\w)"  # no longer path goes on here
_EVERYTHING = re.compile(r"\b(?:all|every\w*|whole|entire|contents?|empty)\b", re.IGNORECASE)


def is_only_a_place(path: str, goal: str) -> bool:
    """Whether ``goal`` names ``path`` each time as a place ("in /data/reports") and never asks for everything there."""
    whole_path = re.escape(path.strip().rstrip("/")) + _PATH_ENDS
    named = len(re.findall(whole_path, goal))
    as_place = len(re.findall(_PLACE_WORDS + whole_path, goal, re.IGNORECASE))
    return 0 < named == as_place and not _EVERYTHING.search(goal)


__all__ = ["is_only_a_place"]
