"""pai-providers: one contract for providers of outside services, a failover chain and usage allowances.

* `ServiceProvider` (``contract``): name, key, readiness, health and one wording for HTTP failures.
* `ProviderError` / `ProviderFailure` (``errors``): the one error type and the kinds that decide failover.
* `ProviderChain` (``chain``): ordered failover with a per-provider circuit breaker and a time budget.
* `QuotaLedger` (``quota``) with `ProviderQuota` / `QuotaPeriod` / `AutoStrategy` (``settings``): allowances that are
  counted before each call and, with the weighted strategy, spread over their period.
* `ProviderProbes` (``probe``): operator-started live probes, rate limited per provider.

Standalone: depends on ``pai-trace``, ``pydantic``, ``httpx`` and ``loguru`` only. Usage: the package README.
"""

from pai_providers.chain import (
    CHAIN_BUDGET_TIMEOUTS,
    CIRCUIT_FAILURE_THRESHOLD,
    CIRCUIT_WINDOW_SECONDS,
    ChainAttempt,
    ChainResult,
    ChainSkip,
    ProviderChain,
    auto_readiness_warning,
)
from pai_providers.contract import (
    CircuitState,
    ProviderFamilyView,
    ProviderHealth,
    ProviderMode,
    Readiness,
    ReadinessState,
    ServiceProvider,
)
from pai_providers.errors import (
    CIRCUIT_FAILURES,
    FAILOVER_FAILURES,
    OPEN_AT_ONCE_FAILURES,
    ProviderError,
    ProviderFailure,
    classify_http_error,
    classify_status,
)
from pai_providers.probe import PROBE_MIN_INTERVAL_SECONDS, ProbeRateLimitedError, ProbeResult, ProviderProbes
from pai_providers.quota import QuotaLedger, QuotaStatus
from pai_providers.settings import AutoStrategy, ProviderQuota, QuotaPeriod

__version__ = "0.1.0"

__all__ = [
    "CHAIN_BUDGET_TIMEOUTS",
    "CIRCUIT_FAILURES",
    "CIRCUIT_FAILURE_THRESHOLD",
    "CIRCUIT_WINDOW_SECONDS",
    "FAILOVER_FAILURES",
    "OPEN_AT_ONCE_FAILURES",
    "PROBE_MIN_INTERVAL_SECONDS",
    "AutoStrategy",
    "ChainAttempt",
    "ChainResult",
    "ChainSkip",
    "CircuitState",
    "ProbeRateLimitedError",
    "ProbeResult",
    "ProviderChain",
    "ProviderError",
    "ProviderFailure",
    "ProviderFamilyView",
    "ProviderHealth",
    "ProviderMode",
    "ProviderProbes",
    "ProviderQuota",
    "QuotaLedger",
    "QuotaPeriod",
    "QuotaStatus",
    "Readiness",
    "ReadinessState",
    "ServiceProvider",
    "auto_readiness_warning",
    "classify_http_error",
    "classify_status",
]
