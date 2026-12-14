"""Confidence intervals, paired comparison and the adaptive-run rule for the live tier comparison (PAI-ORCH-033).

Pure functions, no model. A run either passes every check or not, so a scenario's pass rate is a binomial proportion and
gets a Wilson score interval (it behaves at 0/n and n/n and for small n, where the normal approximation does not).
"Clearly better" in the paired table means the two Wilson intervals of the scenario do not overlap.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

Z_95 = 1.959964  # two-sided 95% normal quantile
PASS_LINE = 0.6  # the pass rule of a scenario (spec.PASS_RATE)
DISAGREE_POINTS = 0.4  # strategies this far apart on a scenario: more runs
NEAR_LINE_POINTS = 0.2  # a mean this close to the pass line: more runs
DEFAULT_RUNS = 5
DEFAULT_MAX_RUNS = 10


@dataclass(frozen=True)
class Interval:
    """A proportion with its 95% Wilson interval."""

    passed: int
    runs: int
    low: float
    high: float

    @property
    def rate(self) -> float:
        return self.passed / self.runs if self.runs else 0.0

    def text(self) -> str:
        """``60% [31-83]``: the rate and the interval in whole percent."""
        if not self.runs:
            return "-"
        return f"{self.rate:.0%} [{self.low * 100:.0f}-{self.high * 100:.0f}]"


def wilson(passed: int, runs: int, z: float = Z_95) -> Interval:
    """Wilson score interval of ``passed`` successes in ``runs`` trials (0..1 bounds; (0, 1) when there are no runs)."""
    if runs <= 0:
        return Interval(0, 0, 0.0, 1.0)
    if not 0 <= passed <= runs:
        raise ValueError(f"passed={passed} outside 0..{runs}")
    p = passed / runs
    denom = 1 + z * z / runs
    centre = (p + z * z / (2 * runs)) / denom
    half = z * math.sqrt(p * (1 - p) / runs + z * z / (4 * runs * runs)) / denom
    return Interval(passed, runs, max(0.0, centre - half), min(1.0, centre + half))


class Verdict(StrEnum):
    WIN = "win"
    TIE = "tie"
    LOSS = "loss"


@dataclass(frozen=True)
class PairedRow:
    """One strategy compared with another over the scenarios both ran: wins, ties, losses, and how many are CLEAR."""

    a: str
    b: str
    wins: int
    ties: int
    losses: int
    clear_wins: int
    clear_losses: int
    scenarios: int

    @property
    def clearly_better(self) -> bool:
        """A beats B when it wins clearly more scenarios than it loses clearly (and loses none clearly)."""
        return self.clear_wins > 0 and self.clear_losses == 0


def compare_pair(a: Interval, b: Interval) -> tuple[Verdict, bool]:
    """(verdict for A, clear?) on one scenario: a win when A's rate is higher; clear when the intervals do not overlap."""
    if a.runs == 0 or b.runs == 0 or a.passed * b.runs == b.passed * a.runs:
        return Verdict.TIE, False
    verdict = Verdict.WIN if a.rate > b.rate else Verdict.LOSS
    clear = a.low > b.high if verdict is Verdict.WIN else b.low > a.high
    return verdict, clear


def paired_table(per_strategy: Mapping[str, Mapping[str, Interval]]) -> list[PairedRow]:
    """Every ordered pair of strategies (A, B) with A before B in the given order: scenario by scenario results."""
    names = list(per_strategy)
    rows: list[PairedRow] = []
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            shared = [sid for sid in per_strategy[a] if sid in per_strategy[b]]
            wins = ties = losses = clear_w = clear_l = 0
            for sid in shared:
                verdict, clear = compare_pair(per_strategy[a][sid], per_strategy[b][sid])
                if verdict is Verdict.WIN:
                    wins, clear_w = wins + 1, clear_w + clear
                elif verdict is Verdict.LOSS:
                    losses, clear_l = losses + 1, clear_l + clear
                else:
                    ties += 1
            rows.append(PairedRow(a, b, wins, ties, losses, clear_w, clear_l, len(shared)))
    return rows


def needs_more_runs(rates: Sequence[float], runs: int, max_runs: int) -> bool:
    """The adaptive rule for ONE scenario: strategies disagree by >= 40 points, or the mean rate sits within 20 points
    of the 60% line. Never beyond ``max_runs``; a lone strategy can only trigger the second condition."""
    if runs >= max_runs or not rates:
        return False
    if max(rates) - min(rates) >= DISAGREE_POINTS - 1e-9:
        return True
    return abs(sum(rates) / len(rates) - PASS_LINE) <= NEAR_LINE_POINTS + 1e-9


__all__ = [
    "DEFAULT_MAX_RUNS",
    "DEFAULT_RUNS",
    "Interval",
    "PairedRow",
    "Verdict",
    "compare_pair",
    "needs_more_runs",
    "paired_table",
    "wilson",
]
