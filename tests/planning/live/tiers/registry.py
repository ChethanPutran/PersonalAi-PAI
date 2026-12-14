"""Every tier scenario, by tier and id."""

from __future__ import annotations

from tests.planning.live.tiers.spec import Scenario, Tier
from tests.planning.live.tiers.tier0 import TIER0
from tests.planning.live.tiers.tier_b import TIERB
from tests.planning.live.tiers.tier_c import TIERC

ALL: tuple[Scenario, ...] = (*TIER0, *TIERB, *TIERC)
BY_ID: dict[str, Scenario] = {s.id: s for s in ALL}
BY_TIER: dict[Tier, tuple[Scenario, ...]] = {Tier.BASIC: TIER0, Tier.MEDIUM: TIERB, Tier.COMPLEX: TIERC}
