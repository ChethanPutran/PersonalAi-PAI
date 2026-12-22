"""Causal execution graph for PAI: turn a stored request trace into a graph that can be searched for causes.

The engine is the standalone ``pai_causal`` package; this wires it with PAI's span vocabulary (``schema.PAI_SCHEMA``),
PAI's root-cause rules (``analyzer.PAI_RULES``), PAI's compare differs, the router replay and PAI's fix proposals.
"""

from pai.causal.analyzer import diagnose
from pai.causal.compare import compare
from pai.causal.patterns import analyze_traces
from pai.causal.proposals import LEDGER, Ledger, propose
from pai.causal.replay import Probe, ReplayReport, run_replay, verify_cause
from pai.causal.schema import PAI_SCHEMA, GraphBuilder, build_graph, build_graph_from_file
from pai_causal.analyzer import Cause, Diagnosis
from pai_causal.builder import load_events
from pai_causal.compare import Change
from pai_causal.graph import CausalGraph
from pai_causal.models import CausalEdge, CausalNode, EdgeType, Evidence, NodeKind, NodeStatus
from pai_causal.patterns import PatternReport
from pai_causal.proposals import Proposal

__all__ = [
    "LEDGER",
    "PAI_SCHEMA",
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
    "Probe",
    "Proposal",
    "ReplayReport",
    "analyze_traces",
    "build_graph",
    "build_graph_from_file",
    "compare",
    "diagnose",
    "load_events",
    "propose",
    "run_replay",
    "verify_cause",
]
