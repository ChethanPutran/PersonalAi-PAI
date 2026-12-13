"""Proposed fixes (Step 6; stdlib only): turn a diagnosis into steps the USER can take. Nothing is ever executed.

`propose(graph, diagnosis)` is a pure function of the diagnosis and the recorded trace. A proposal is text plus a pointer to
the place where the owner makes the change themselves (an app screen, and for people the REST route it uses, shown for
reference). The system never calls that route: an owner's per-device switch (remote use, install) is the owner's decision, an
install or enable goes through the normal approval path, and every change is audited where it is made. Each proposal says
which switch or approval it needs so nothing here suggests bypassing one. `auto_executable` is always False and a test keeps
it so.

Only verified or circumstantial causes get a proposal; an `unknown` or `low` diagnosis gets none (nothing to fix is claimed).

The `Ledger` remembers which proposals were shown and answers "did that failure stop recurring afterwards?" from later
traces. It is in memory (bounded), not persisted: a restart forgets it.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from typing import Any

from pai.causal.analyzer import Diagnosis, _capability, _device_of, diagnose, failure_origins
from pai.causal.graph import CausalGraph
from pai.causal.models import NodeKind


@dataclass
class Proposal:
    id: str
    code: str  # the diagnosed cause this answers
    title: str
    steps: list[str]
    where: str  # where the owner does it (screen); never something the system calls
    reference: str = ""  # the REST route behind it, for people (informational)
    needs: str = ""  # the owner's switch / approval it depends on
    device_id: str | None = None
    plugin_id: str | None = None
    capability: str | None = None
    auto_executable: bool = False  # never True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _alternatives(graph: CausalGraph, failure_id: str | None, avoid: str | None) -> list[str]:
    """Other devices the router recorded as able to run this step (ranked), for "run it somewhere else"."""
    node = graph.node(failure_id) if failure_id else None
    if node is None:
        return []
    out: list[str] = []
    for d in graph.descendants(node.id):
        if d.kind == NodeKind.DECISION and d.name.startswith("router.resolve"):
            for c in (d.attributes.get("decision") or {}).get("candidates") or []:
                dev = c.get("device_id") if isinstance(c, dict) else None
                if dev and dev != avoid and dev not in out:
                    out.append(str(dev))
    return out


def propose(graph: CausalGraph, diagnosis: Diagnosis) -> list[Proposal]:
    cause = diagnosis.root_cause
    if cause is None or diagnosis.unknown or diagnosis.confidence in ("low", "unknown"):
        return []
    failure = graph.node(diagnosis.failure_id) if diagnosis.failure_id else None
    facts = cause.facts or {}
    device = facts.get("device") or (_device_of(graph, failure) if failure else None)
    plugin = facts.get("plugin")
    cap = _capability(failure) if failure else None
    on = f" on {device}" if device else ""

    def make(title: str, steps: list[str], where: str, *, reference: str = "", needs: str = "") -> Proposal:
        return Proposal(
            id=f"prop_{uuid.uuid4().hex[:12]}",
            code=cause.code,
            title=title,
            steps=steps,
            where=where,
            reference=reference,
            needs=needs,
            device_id=device,
            plugin_id=plugin,
            capability=cap,
        )

    out: list[Proposal] = []
    code = cause.code
    if code == "permission_needed":
        out.append(
            make(
                f"Allow the permission{on}",
                [
                    f"Open the PAI app{on}.",
                    f"Open the {plugin or 'plugin'} plugin and allow the permission it asks for.",
                    "Ask again.",
                ],
                "PAI app on that device > Plugins",
                needs="the permission can only be granted on the device itself",
            )
        )
    elif code == "device_offline":
        out.append(
            make(
                f"Bring the device back online{on}",
                [f"Open the PAI app{on} and make sure it is connected.", "Ask again."],
                "PAI app on that device",
            )
        )
    elif code == "plugin_not_installed":
        out.append(
            make(
                f"Install and enable {plugin or 'the plugin'}{on}",
                [f"Install {plugin or 'the plugin'}{on} and enable it.", "Ask again."],
                "PAI app > Plugins",
                reference=f"POST /plugins/{plugin}/install and /enable (device_id={device})"
                if plugin and device
                else "",
                needs="installing from another device needs that device's remote-install switch; you approve the install",
            )
        )
    elif code == "no_capability":
        out.append(
            make(
                "Install a plugin that provides this",
                ["Find a plugin with this capability and install it on one of your devices.", "Ask again."],
                "PAI app > Plugins",
            )
        )
    elif code == "incompatible_version":
        out.append(
            make(
                f"Update the app{on}",
                [f"Update the PAI app{on}, or install an older plugin version.", "Ask again."],
                "PAI app on that device",
            )
        )
    elif code == "remote_access_off":
        out.append(
            make(
                f"Allow remote use of the device{on}",
                [
                    f"If you want requests from other devices to run{on}, turn on remote use for it.",
                    "Or run the request on that device itself.",
                ],
                "PAI app > Devices > that device",
                reference=f"PUT /devices/{device}/remote-access" if device else "",
                needs="this is your own per-device switch; only you can change it, and it is audited",
            )
        )
    elif code == "file_access_denied":
        out.append(
            make(
                f"Allow the folder{on}",
                [f"Allow that folder in the Files plugin settings{on}.", "Ask again."],
                "PAI app > Plugins > Files > Settings",
            )
        )
    elif code in ("device_timeout", "no_space"):
        steps = {
            "device_timeout": ["Check the device's network connection.", "Ask again."],
            "no_space": ["Free some space on the device.", "Ask again."],
        }[code]
        out.append(make("Fix the device, then retry" + on, steps, "On that device"))
    elif code == "reference_failed":
        out.append(make("Rephrase the request", ["Ask for the steps one at a time, or on the same device."], "Chat"))
    # Run it somewhere else, when the router had another device for this step.
    others = _alternatives(graph, diagnosis.failure_id, device)
    if others and code in ("device_offline", "device_timeout", "no_space", "file_access_denied", "remote_access_off"):
        out.append(make(f"Run it on {others[0]} instead", [f"Ask again and name {others[0]} as the device."], "Chat"))
    return out


# ------------------------------------------------------------------ tracking


@dataclass
class Record:
    proposal: Proposal
    user_id: str
    trace_id: str
    created_at: float
    accepted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self.proposal),
            "user_id": self.user_id,
            "trace_id": self.trace_id,
            "created_at": self.created_at,
            "accepted": self.accepted,
        }


@dataclass
class Outcome:
    proposal_id: str
    status: str  # "stopped" | "recurred" | "no later runs"
    later_runs: int
    recurrences: int
    accepted: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Ledger:
    """Which proposals were shown, and what happened afterwards. In memory, bounded (oldest dropped)."""

    def __init__(self, max_records: int = 500, clock: Callable[[], float] = time.time) -> None:
        self._max = max_records
        self._clock = clock
        self._records: dict[str, Record] = {}

    def record(self, user_id: str, trace_id: str, proposals: Iterable[Proposal]) -> list[Record]:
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
            if same is not None:  # asking /why twice about one request is not a second proposal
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
        """For whoever knows the owner acted on it (no screen reports this yet)."""
        rec = self._records.get(proposal_id)
        if rec is None:
            return False
        rec.accepted = True
        return True

    def records(self, user_id: str | None = None) -> list[Record]:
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
                root = g.node("root")
                if root is None or (root.started_at or 0.0) <= rec.created_at:
                    continue
                ran = any(n.kind == NodeKind.TASK and _capability(n) == p.capability for n in g.nodes)
                if not ran:
                    continue
                later += 1
                for origin in failure_origins(g):
                    if _capability(origin) != p.capability:
                        continue
                    d = diagnose(g, origin.id)
                    if (
                        d.root_cause is not None
                        and d.root_cause.code == p.code
                        and (p.device_id is None or _device_of(g, origin) in (None, p.device_id))
                    ):
                        recurred += 1
                        break
            status = "no later runs" if later == 0 else "recurred" if recurred else "stopped"
            out.append(Outcome(p.id, status, later, recurred, rec.accepted))
        return out


LEDGER = Ledger()
