"""Node / edge types of the causal execution graph.

Edges always point from CAUSE to EFFECT (or from dependency to dependent), so the *ancestors* of a failure
are its possible causes.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any, Dict, Optional


class NodeKind(StrEnum):
    GOAL = "goal"                # the user's request (the trace root)
    DECISION = "decision"        # a choice the system made (route, plugin/device resolution)
    TASK = "task"                # one planned step of the DAG
    OPERATION = "operation"      # any other traced work (executor call, LLM call, memory recall ...)
    OBSERVATION = "observation"  # evidence: a tool result, an error event
    DATA = "data"                # data handed from one step to another (filled in by later steps)
    STATE = "state"              # system state at execution time (filled in by later steps)
    EVENT = "event"              # something that happened (device disconnected ...)


class NodeStatus(StrEnum):
    OK = "ok"
    FAILED = "failed"
    SKIPPED = "skipped"          # never ran because a dependency failed
    UNFINISHED = "unfinished"    # started, no end recorded (crash, cancel, still running)


class EdgeType(StrEnum):
    TRIGGERED = "TRIGGERED"      # the call stack: parent span started child span
    DEPENDS_ON = "DEPENDS_ON"    # plan edge: dependency -> dependent (TaskSpec.depends_on)
    PRODUCED = "PRODUCED"        # a node produced this observation / data
    LIFECYCLE = "LIFECYCLE"      # the runtime task created here is the one submitted / executed there (same runtime_task_id)
    CONSUMED = "CONSUMED"        # reserved for data lineage (Step 2)
    EXECUTED_ON = "EXECUTED_ON"  # reserved: operation ran on a device (Step 2)
    FAILED_BECAUSE = "FAILED_BECAUSE"  # reserved: analyzer output (Step 3)
    REPLACED_BY = "REPLACED_BY"  # a step that failed because of its own call -> the step a replan put in its place


class Evidence(StrEnum):
    """How strongly an edge is established. Time order alone never proves causation."""
    TEMPORAL = "temporal"                    # A happened before B
    VERIFIED_DEPENDENCY = "verified_dependency"  # B was started by / planned to wait for / consumed A
    HYPOTHESIS = "hypothesis"                # an analyzer's guess that A contributed to B
    VERIFIED_CAUSAL = "verified_causal"      # reproduction showed changing A changes B


@dataclass
class CausalNode:
    id: str
    kind: NodeKind
    name: str
    status: NodeStatus = NodeStatus.OK
    started_at: Optional[float] = None
    duration_ms: Optional[float] = None
    error: Optional[str] = None
    attributes: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class CausalEdge:
    source: str
    target: str
    type: EdgeType
    evidence: Evidence = Evidence.VERIFIED_DEPENDENCY

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
