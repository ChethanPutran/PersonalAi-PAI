"""Proposed fixes (Step 6; stdlib only): turn a diagnosis into steps the USER can take. Nothing is ever executed.

`propose(graph, diagnosis)` is a pure function of the diagnosis and the recorded trace. A proposal is text plus a pointer to
the place where the owner makes the change themselves (an app screen, and for people the REST route it uses, shown for
reference). The system never calls that route: an owner's per-device switch (remote use, install) is the owner's decision, an
install or enable goes through the normal approval path, and every change is audited where it is made. Each proposal says
which switch or approval it needs so nothing here suggests bypassing one. `auto_executable` is always False and a test keeps
it so.

Only verified or circumstantial causes get a proposal; an `unknown` or `low` diagnosis gets none (nothing to fix is claimed).

`Proposal` and the `Ledger` (which proposals were shown, and whether the failure stopped recurring afterwards; in memory,
bounded, not persisted) are generic and live in ``pai_causal.proposals``; ``Ledger`` here diagnoses with PAI's rules.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable

from pai.causal.analyzer import PAI_RULES, task_capability
from pai.causal.schema import ROUTER_DECISION
from pai_causal import proposals as engine
from pai_causal.analyzer import Diagnosis, device_of
from pai_causal.graph import CausalGraph
from pai_causal.models import NodeKind
from pai_causal.proposals import DEFAULT_MAX_RECORDS, Proposal


def _alternatives(graph: CausalGraph, failure_id: str | None, avoid: str | None) -> list[str]:
    """Other devices the router recorded as able to run this step (ranked), for "run it somewhere else"."""
    node = graph.node(failure_id) if failure_id else None
    if node is None:
        return []
    out: list[str] = []
    for d in graph.descendants(node.id):
        if d.kind == NodeKind.DECISION and d.name.startswith(ROUTER_DECISION):
            for c in (d.attributes.get("decision") or {}).get("candidates") or []:
                dev = c.get("device_id") if isinstance(c, dict) else None
                if dev and dev != avoid and dev not in out:
                    out.append(str(dev))
    return out


def propose(graph: CausalGraph, diagnosis: Diagnosis) -> list[Proposal]:
    """Steps the user can take for a verified or circumstantial cause; none for a `low` or `unknown` diagnosis."""
    cause = diagnosis.root_cause
    if cause is None or diagnosis.unknown or diagnosis.confidence in ("low", "unknown"):
        return []
    failure = graph.node(diagnosis.failure_id) if diagnosis.failure_id else None
    facts = cause.facts or {}
    device = facts.get("device") or (device_of(graph, failure) if failure else None)
    plugin = facts.get("plugin")
    cap = task_capability(failure) if failure else None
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


class Ledger(engine.Ledger):
    """The pai-causal ledger, diagnosing later runs with PAI's rules."""

    def __init__(self, max_records: int = DEFAULT_MAX_RECORDS, clock: Callable[[], float] = time.time) -> None:
        super().__init__(max_records, clock, PAI_RULES)


LEDGER = Ledger()
