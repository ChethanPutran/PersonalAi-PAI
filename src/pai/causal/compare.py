"""What changed between two runs of the same kind of request ("the last success and this failure")?

Pure diff of what the traces recorded: the state snapshot (runtime version, prompt versions, device status and remote-use
switches), what the router offered per capability, and each planned task's outcome. It states differences, not causes:
a difference is a lead for a person (or the analyzer), never a verdict.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from pai.causal.analyzer import _capability, _snapshot
from pai.causal.graph import CausalGraph
from pai.causal.models import NodeKind

DEVICE_FIELDS = ("status", "allow_remote_invoke", "allow_remote_install", "app_version")


@dataclass
class Change:
    area: str  # "state" | "prompt" | "routing" | "task"
    subject: str
    before: Any
    after: Any
    note: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compare(good: CausalGraph, bad: CausalGraph) -> list[Change]:
    out: list[Change] = []
    out += _state_changes(_snapshot(good), _snapshot(bad))
    out += _routing_changes(good, bad)
    out += _task_changes(good, bad)
    return out


def _state_changes(a: dict[str, Any], b: dict[str, Any]) -> list[Change]:
    out: list[Change] = []
    if a.get("runtime_version") != b.get("runtime_version"):
        out.append(
            Change(
                "state",
                "runtime_version",
                a.get("runtime_version"),
                b.get("runtime_version"),
                "PAI itself was updated between the two runs",
            )
        )
    pa, pb = a.get("prompts") or {}, b.get("prompts") or {}
    for pid in sorted(set(pa) | set(pb)):
        if pa.get(pid) != pb.get(pid):
            out.append(Change("prompt", pid, pa.get(pid), pb.get(pid), "the prompt version changed"))
    da = {d.get("id"): d for d in a.get("devices") or [] if isinstance(d, dict)}
    db = {d.get("id"): d for d in b.get("devices") or [] if isinstance(d, dict)}
    for dev in sorted(set(da) | set(db), key=str):
        if dev not in da or dev not in db:
            out.append(
                Change(
                    "state",
                    f"device {dev}",
                    "present" if dev in da else "absent",
                    "present" if dev in db else "absent",
                    "the device list differs",
                )
            )
            continue
        for f in DEVICE_FIELDS:
            if da[dev].get(f) != db[dev].get(f):
                name = db[dev].get("name") or dev
                out.append(
                    Change("state", f"device {name}: {f}", da[dev].get(f), db[dev].get(f), f"{f} changed on {name}")
                )
        out += _plugin_changes(str(db[dev].get("name") or dev), da[dev].get("plugins"), db[dev].get("plugins"))
    return out


def _plugin_changes(name: str, a: Any, b: Any) -> list[Change]:
    """Plugin versions, enabled switches and permissions on one device. Skipped when either run did not record them
    (a plain chat turn, or the list could not be read): unknown is not a change."""
    if not isinstance(a, dict) or not isinstance(b, dict):
        return []
    out: list[Change] = []
    for pid in sorted(set(a) | set(b)):
        if pid not in a or pid not in b:
            out.append(
                Change(
                    "state",
                    f"plugin {pid} on {name}",
                    "installed" if pid in a else "absent",
                    "installed" if pid in b else "absent",
                    f"{pid} was {'installed on' if pid in b else 'removed from'} {name}",
                )
            )
            continue
        pa, pb = a[pid] or {}, b[pid] or {}
        if pa.get("version") != pb.get("version"):
            out.append(
                Change(
                    "state",
                    f"plugin {pid} on {name}: version",
                    pa.get("version"),
                    pb.get("version"),
                    f"{pid} on {name} was updated",
                )
            )
        if pa.get("enabled") != pb.get("enabled"):
            out.append(
                Change(
                    "state",
                    f"plugin {pid} on {name}: enabled",
                    pa.get("enabled"),
                    pb.get("enabled"),
                    f"{pid} was {'turned on' if pb.get('enabled') else 'turned off'} on {name}",
                )
            )
        qa, qb = pa.get("permissions") or {}, pb.get("permissions") or {}
        for perm in sorted(set(qa) | set(qb)):
            if qa.get(perm) != qb.get(perm):
                out.append(
                    Change(
                        "state",
                        f"plugin {pid} on {name}: permission {perm}",
                        qa.get(perm),
                        qb.get(perm),
                        f"the {perm} permission of {pid} on {name} changed",
                    )
                )
    return out


def _routing(graph: CausalGraph) -> dict[str, dict[str, set[str]]]:
    out: dict[str, dict[str, set[str]]] = {}
    for n in graph.nodes:
        if n.kind != NodeKind.DECISION or not n.name.startswith("router.resolve"):
            continue
        dec = n.attributes.get("decision") or {}
        cap = str(n.attributes.get("capability") or "?")
        slot = out.setdefault(cap, {"offered": set(), "rejected": set()})
        slot["offered"] |= {
            f"{c.get('device_id')}/{c.get('plugin_id')}" for c in dec.get("candidates") or [] if isinstance(c, dict)
        }
        slot["rejected"] |= {
            f"{r.get('device')}/{r.get('plugin')}: {r.get('reason')}"
            for r in dec.get("rejected") or []
            if isinstance(r, dict)
        }
    return out


def _routing_changes(good: CausalGraph, bad: CausalGraph) -> list[Change]:
    ra, rb = _routing(good), _routing(bad)
    out: list[Change] = []
    for cap in sorted(set(ra) & set(rb)):
        for key, word in (("offered", "offered"), ("rejected", "left out")):
            lost, gained = ra[cap][key] - rb[cap][key], rb[cap][key] - ra[cap][key]
            if lost or gained:
                out.append(
                    Change(
                        "routing",
                        f"{cap}: {word}",
                        sorted(ra[cap][key]),
                        sorted(rb[cap][key]),
                        f"{word}: no longer {sorted(lost)}, newly {sorted(gained)}",
                    )
                )
    return out


def _tasks(graph: CausalGraph) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for n in graph.nodes:
        if n.kind == NodeKind.TASK:
            out[str(n.attributes.get("task_id") or n.id)] = n  # a retry overwrites: the last attempt counts
    return out


def _task_changes(good: CausalGraph, bad: CausalGraph) -> list[Change]:
    ta, tb = _tasks(good), _tasks(bad)
    out: list[Change] = []
    for tid in sorted(set(ta) & set(tb)):
        a, b = ta[tid], tb[tid]
        if _capability(a) != _capability(b):
            out.append(Change("task", tid, _capability(a), _capability(b), "the plan used a different capability"))
        elif a.status != b.status:
            out.append(
                Change(
                    "task",
                    f"{tid} ({_capability(b)})",
                    a.status.value,
                    b.status.value,
                    "outcome changed" + (f": {b.error}" if b.error else ""),
                )
            )
    for tid in sorted(set(tb) - set(ta)):
        out.append(Change("task", tid, None, _capability(tb[tid]), "a step that the earlier run did not have"))
    for tid in sorted(set(ta) - set(tb)):
        out.append(Change("task", tid, _capability(ta[tid]), None, "a step that this run does not have"))
    return out
