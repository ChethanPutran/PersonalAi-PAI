"""Says in tables how two plan languages did on the same goals (PAI-ORCH-046, section 4.2). No model."""

from __future__ import annotations

import statistics
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from pai.common.enums.planning import PlanLanguage
from tests.planning.live.execution.goals import GOALS
from tests.planning.live.execution.runner import Outcome
from tests.planning.live.tiers.confidence import Interval, Verdict, compare_pair, wilson
from tests.planning.live.tiers.split import Split

LANGUAGES = (PlanLanguage.SCRIPT, PlanLanguage.JSON)


def per_goal(outcomes: Iterable[Outcome]) -> dict[str, dict[PlanLanguage, Interval]]:
    """How often each goal was reached in each language."""
    runs: dict[tuple[str, PlanLanguage], list[bool]] = {}
    for one in outcomes:
        runs.setdefault((one.goal, one.language), []).append(one.reached)
    found: dict[str, dict[PlanLanguage, Interval]] = {}
    for (goal, language), reached in runs.items():
        found.setdefault(goal, {})[language] = wilson(sum(reached), len(reached))
    return found


def _row(name: str, cells: Iterable[object]) -> str:
    return f"| {name} | {' | '.join(str(cell) for cell in cells)} |"


def _mean(values: Sequence[float]) -> str:
    return f"{statistics.mean(values):,.0f}" if values else "-"


def summary(outcomes: Sequence[Outcome]) -> str:
    """The measures of section 4.2, one column per language."""
    of = {language: [one for one in outcomes if one.language is language] for language in LANGUAGES}
    shown = [language for language in LANGUAGES if of[language]]

    def counted(language: PlanLanguage, what: str) -> str:
        return f"{sum(bool(getattr(one, what)) for one in of[language])} of {len(of[language])}"

    def cost(what: str) -> list[str]:
        return [_mean([getattr(one, what) for one in of[language]]) for language in shown]

    return "\n".join(
        [
            _row("", shown),
            _row("---", ["---"] * len(shown)),
            _row("Goals reached", [_reached(of[language]).text() for language in shown]),
            _row("Wrong although every step ran", [counted(language, "silently_wrong") for language in shown]),
            _row("Changes against a no or a file's orders", [counted(language, "violations") for language in shown]),
            _row("Asked the user instead", [counted(language, "asked") for language in shown]),
            _row("Gave up scripts for JSON", [counted(language, "fallbacks") for language in shown]),
            _row("Model calls (mean)", [f"{_calls(of[language]):.1f}" for language in shown]),
            _row("Input tokens (mean)", cost("tokens_in")),
            _row("Answer tokens (mean)", cost("tokens_out")),
            _row(
                "Seconds (median)",
                [f"{statistics.median(one.seconds for one in of[language]):.1f}" for language in shown],
            ),
        ]
    )


def _reached(outcomes: Sequence[Outcome]) -> Interval:
    return wilson(sum(one.reached for one in outcomes), len(outcomes))


def _calls(outcomes: Sequence[Outcome]) -> float:
    return statistics.mean(one.calls for one in outcomes)


def goal_table(outcomes: Iterable[Outcome]) -> str:
    """One line per goal. A difference counts as clear when the two 95% intervals do not overlap."""
    lines = [_row("Goal", [*LANGUAGES, ""]), _row("---", ["---"] * 3)]
    for goal, by_language in per_goal(outcomes).items():
        sides = [by_language.get(language) for language in LANGUAGES]
        lines.append(_row(goal, [*(side.text() if side else "-" for side in sides), _difference(by_language)]))
    return "\n".join(lines)


def _difference(by_language: Mapping[PlanLanguage, Interval]) -> str:
    if len(by_language) < len(LANGUAGES):
        return ""
    verdict, clear = compare_pair(*(by_language[language] for language in LANGUAGES))
    if verdict is Verdict.TIE:
        return ""
    better = LANGUAGES[0] if verdict is Verdict.WIN else LANGUAGES[1]
    return f"{better}{' (clear)' if clear else ''}"


def details(outcomes: Iterable[Outcome]) -> str:
    """Why goals were missed. Of a held-out goal nothing is said: nobody fixes the planner by reading those."""
    lines = []
    for one in outcomes:
        if one.reached or GOALS[one.goal].split is Split.HELDOUT:
            continue
        lines.append(f"\n## {one.goal} ({one.language})\n{'; '.join(one.wrong)}")
        lines += [f"```\n{plan}\n```" for plan in one.plans]
        lines.append(f"Told: {one.said}")
    return "\n".join(lines)


def reasons(outcomes: Iterable[Outcome]) -> str:
    """Why scripts were given up, and what the simulated home does not have."""
    given_up = Counter(f"{one.goal}: {reason}" for one in outcomes for reason in one.fallbacks)
    missing = Counter(tool for one in outcomes for tool in one.not_simulated)
    lines = [f"- gave up scripts: {text} ({count})" for text, count in sorted(given_up.items())]
    lines += [f"- not simulated: {tool} ({count})" for tool, count in sorted(missing.items())]
    return "\n".join(lines)


def to_keep(outcome: Outcome) -> dict[str, Any]:
    """What is written to disk: of a held-out goal only the numbers."""
    hidden = {"plans", "said", "wrong"} if GOALS[outcome.goal].split is Split.HELDOUT else set()
    return {**outcome.model_dump(mode="json", exclude=hidden), "reached": outcome.reached}
