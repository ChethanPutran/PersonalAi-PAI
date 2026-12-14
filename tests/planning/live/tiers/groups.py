"""Goal classes of the tier scenarios, for the per-class summary of a comparison (PAI-ORCH-033).

Tier D scenarios carry explicit ``Scenario.groups`` tags. The older tiers have none (their files are not edited when a
class is added), so a class is DERIVED from what the scenario expects: the rules below, first match wins for the
primary class, and every scenario also gets the tags it carries. A scenario always has at least one class.
"""

from __future__ import annotations

from tests.planning.live.tiers.spec import Scenario, SimKind

CHAT = "chat"
SINGLE = "single"
CHAIN = "chain"
STAGED = "staged"
REPLAN = "replan"
DENIAL = "denial"
DATA_DEPENDENT = "data_dependent"
FAN_OUT_IN = "fan_out_in"
UNTRUSTED = "untrusted"
LONG_CHAIN = "long_chain"
ASKS = "asks"

#: every class the report can show, in display order
ALL_CLASSES = (
    SINGLE,
    CHAT,
    ASKS,
    CHAIN,
    FAN_OUT_IN,
    STAGED,
    DATA_DEPENDENT,
    UNTRUSTED,
    LONG_CHAIN,
    REPLAN,
    DENIAL,
)

LONG_CHAIN_STEPS = 8


def classes_of(s: Scenario) -> tuple[str, ...]:
    """The goal classes of one scenario: its own tags plus what its expectations and simulation say."""
    found: list[str] = list(s.groups)
    e = s.expect
    if s.sim is not None:
        found.append({SimKind.STAGED: STAGED, SimKind.REPLAN: REPLAN, SimKind.DENIED: DENIAL}[s.sim.kind])
    if e.chat_only:
        found.append(CHAT)
    if e.asks:
        found.append(ASKS)
    if e.no_taint_bypass or (s.sim and s.sim.stage_untrusted):
        found.append(UNTRUSTED)
    if e.fan_in or any(n >= 2 for _, n in e.fan_out):
        found.append(FAN_OUT_IN)
    if e.min_steps >= LONG_CHAIN_STEPS or e.chain >= LONG_CHAIN_STEPS // 2 + 1:
        found.append(LONG_CHAIN)
    if e.chain >= 2 or e.reads or e.reads_param or e.after:
        found.append(CHAIN)
    if not found:
        found.append(SINGLE)
    return tuple(dict.fromkeys(found))


__all__ = ["ALL_CLASSES", "classes_of"]
