"""pai-causal: turn a stored request trace (pai-trace JSONL) into a causal graph and explain why it failed.

Deterministic and offline: no model call, nothing executed. Which spans are tasks, decisions and state is said by a
``TraceSchema`` (``DEFAULT_SCHEMA`` is a convention another project can follow); which anomalies explain a failure is
said by a ``RuleSet`` of small rule functions. Standalone: it imports nothing from the PAI backend.
"""

from pai_causal.analyzer import (
    DEFAULT_MESSAGES,
    DEFAULT_RULES,
    Cause,
    Diagnosis,
    Rule,
    RuleSet,
    diagnose,
    error_text_rule,
    failure_origins,
    make_cause,
)
from pai_causal.builder import GraphBuilder, build_graph, build_graph_from_file, load_events
from pai_causal.compare import Change, compare
from pai_causal.graph import CausalGraph
from pai_causal.models import CausalEdge, CausalNode, EdgeType, Evidence, NodeKind, NodeStatus
from pai_causal.patterns import PatternReport, analyze_traces
from pai_causal.proposals import Ledger, Proposal
from pai_causal.schema import DEFAULT_SCHEMA, BuildContext, TraceSchema
from pai_causal.view import diagnosis_view, graph_view

__version__ = "0.1.0"

__all__ = [
    "DEFAULT_MESSAGES",
    "DEFAULT_RULES",
    "DEFAULT_SCHEMA",
    "BuildContext",
    "CausalEdge",
    "CausalGraph",
    "CausalNode",
    "Cause",
    "Change",
    "Diagnosis",
    "EdgeType",
    "Evidence",
    "GraphBuilder",
    "Ledger",
    "NodeKind",
    "NodeStatus",
    "PatternReport",
    "Proposal",
    "Rule",
    "RuleSet",
    "TraceSchema",
    "__version__",
    "analyze_traces",
    "build_graph",
    "build_graph_from_file",
    "compare",
    "diagnose",
    "diagnosis_view",
    "error_text_rule",
    "failure_origins",
    "graph_view",
    "load_events",
    "make_cause",
]
