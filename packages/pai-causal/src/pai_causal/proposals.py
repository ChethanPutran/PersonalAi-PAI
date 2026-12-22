"""Proposed fixes and whether they helped: the ``Proposal`` record and the ``Ledger`` (stdlib only, nothing executed).

Which proposal answers which cause is application knowledge (its screens, its switches), so this package has no
``propose``: an application maps a ``Diagnosis`` to ``Proposal`` objects itself. A proposal is text plus a pointer to where
the owner makes the change; ``auto_executable`` is always False.

The ``Ledger`` remembers which proposals were shown and answers "did that failure stop recurring afterwards?" from later
traces, diagnosing them with the same rules. In memory and bounded (oldest dropped), not persisted.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from typing import Any

from pai_causal.analyzer import DEFAULT_RULES, RuleSet, capability_of, device_of, diagnose, failure_origins
from pai_causal.builder import ROOT
from pai_causal.graph import CausalGraph
from pai_causal.models import NodeKind

DEFAULT_MAX_RECORDS = 500


@dataclass
class Proposal:
    """A step the USER can take to fix a diagnosed cause. Never executed by the system."""

    id: str
    code: str  # the diagnosed cause this answers
    title: str
    steps: list[str]
    where: str  # where the owner does it (screen); never something the system calls
    reference: str = ""  # the API route behind it, for people (informational)
    needs: str = ""  # the owner's switch / approval it depends on
    device_id: str | None = None
    plugin_id: str | None = None
    capability: str | None = None
    auto_executable: bool = False  # never True

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready."""
        return asdict(self)


@dataclass
class Record:
    """A proposal shown to a user about one trace."""

    proposal: Proposal
    user_id: str
    trace_id: str
    created_at: float
    accepted: bool = False

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready: the proposal's fields plus who, which trace, when, accepted."""
        return {
            **asdict(self.proposal),
            "user_id": self.user_id,
            "trace_id": self.trace_id,
            "created_at": self.created_at,
            "accepted": self.accepted,
        }


@dataclass
class Outcome:
    """What happened after a proposal was shown."""

    proposal_id: str
    status: str  # "stopped" | "recurred" | "no later runs"
    later_runs: int
    recurrences: int
    accepted: bool

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready."""
        return asdict(self)


class Ledger:
    """Which proposals were shown, and what happened afterwards. In memory, bounded (oldest dropped)."""

    def __init__(
        self,
        max_records: int = DEFAULT_MAX_RECORDS,
        clock: Callable[[], float] = time.time,
        rules: RuleSet = DEFAULT_RULES,
    ) -> None:
        self._max = max_records
        self._clock = clock
        self._rules = rules
        self._records: dict[str, Record] = {}

    def record(self, user_id: str, trace_id: str, proposals: Iterable[Proposal]) -> list[Record]:
        """Remember proposals shown to `user_id` about `trace_id`. The same proposal twice keeps its first id."""
        out = []
        for p in proposals:
            same = next(
                (
                    r
                    for r in self._records.values()
                    if (r.user_id, r.trace_id, r.proposal.code, r.proposal.title)
                    == (user_id, trace_id, p.code, p.title)
                ),
                None,
            )
            if same is not None:  # asking twice about one request is not a second proposal
                p.id = same.proposal.id
                out.append(same)
                continue
            rec = Record(p, user_id, trace_id, self._clock())
            self._records[p.id] = rec
            out.append(rec)
        while len(self._records) > self._max:
            self._records.pop(next(iter(self._records)))
        return out

    def mark_accepted(self, proposal_id: str) -> bool:
        """For whoever knows the owner acted on it."""
        rec = self._records.get(proposal_id)
        if rec is None:
            return False
        rec.accepted = True
        return True

    def records(self, user_id: str | None = None) -> list[Record]:
        """Every record, or one user's."""
        return [r for r in self._records.values() if user_id is None or r.user_id == user_id]

    def evaluate(self, graphs: Iterable[CausalGraph], user_id: str | None = None) -> list[Outcome]:
        """After each proposal: later runs of the same capability, and how many failed for the same cause again."""
        graphs = list(graphs)
        out: list[Outcome] = []
        for rec in self.records(user_id):
            p = rec.proposal
            later = recurred = 0
            for g in graphs:
                if g.trace_id == rec.trace_id:
                    continue
                root = g.node(ROOT)
                if root is None or (root.started_at or 0.0) <= rec.created_at:
                    continue
                ran = any(n.kind == NodeKind.TASK and capability_of(n, g.schema) == p.capability for n in g.nodes)
                if not ran:
                    continue
                later += 1
                for origin in failure_origins(g):
                    if capability_of(origin, g.schema) != p.capability:
                        continue
                    d = diagnose(g, origin.id, rules=self._rules)
                    if (
                        d.root_cause is not None
                        and d.root_cause.code == p.code
                        and (p.device_id is None or device_of(g, origin) in (None, p.device_id))
                    ):
                        recurred += 1
                        break
            status = "no later runs" if later == 0 else "recurred" if recurred else "stopped"
            out.append(Outcome(p.id, status, later, recurred, rec.accepted))
        return out
