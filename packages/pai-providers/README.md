# pai-providers

One contract for providers of outside services (a search API, a maps API, a speech engine...), an ordered failover
chain over interchangeable providers, and usage allowances. Taken out of PAI so other projects can use it. It depends on
`pai-trace` (one `provider.chain` span per call), `pydantic`, `httpx` and `loguru`, and imports nothing from PAI (a test
enforces this).

- **`ServiceProvider`**: `name`, `needs_key`, `api_key`, `check()`, `health()` and `readiness()` (snapshots that never
  call the service: ready, missing key / URL, invalid URL, unsupported operation, unavailable), plus
  `describe_http_error()` / `http_error()` so every provider words "answered HTTP 503" / "could not be reached" the same
  way and never leaks the URL, the key or the reply body.
- **`ProviderError` + `ProviderFailure`**: one error type whose message is safe to show a user. `unreachable`,
  `timeout`, `server_error`, `rate_limited`, `auth`, `not_configured`, `unsupported` and `bad_reply` fail over to the
  next provider; `bad_request` and an error with NO kind (not found, bad input) never do.
- **`ProviderChain`**: tries the READY providers in order, each at most once per operation, within a time budget of
  `2 x timeout_seconds`. Per-provider circuit breaker: 3 failures in 60 s, or one 429 / refused key, open it for
  `cooldown_seconds`; then one trial request is let through. Results carry `provider` and, after a failover, `tried`.
- **Allowances**: `ProviderQuota` (`limit`, `period` day|month|once, `cost_per_call`, `reserve`, `expires`) makes a
  provider metered. Every attempt is counted in a `QuotaLedger` (optionally a JSON file, so counts survive a restart)
  BEFORE the call; a used-up provider is `quota_exhausted` until its period renews. `AutoStrategy.WEIGHTED` refills the
  metered providers' places in the order by a weighted draw (calls left / time left) so each allowance lasts its period;
  unmetered providers keep their place.
- **`ProviderProbes`**: an operator-started live probe (one real call), rate limited per provider; never changes
  readiness or a circuit.

## Install

```bash
# from a checkout of the PAI repository (pai-trace first: pai-providers depends on it)
uv add --editable ../PersonalAi-PAI/packages/pai-trace ../PersonalAi-PAI/packages/pai-providers
# or straight from git
uv add "pai-trace @ git+https://github.com/<owner>/PersonalAi-PAI#subdirectory=packages/pai-trace" \
       "pai-providers @ git+https://github.com/<owner>/PersonalAi-PAI#subdirectory=packages/pai-providers"
```

## Define a provider family

```python
import httpx
from pai_providers import ProviderError, ProviderFailure, ServiceProvider


class WeatherError(ProviderError):
    """The family's own error type (optional)."""


class WeatherProvider(ServiceProvider):
    kind = "weather"            # the word in messages
    family = "weather"          # the group of interchangeable providers
    env_group = "WEATHER"       # key variable: WEATHER_<NAME>_API_KEY by default
    error_class = WeatherError

    def operations(self) -> frozenset[str]:
        return frozenset({"forecast"})

    async def forecast(self, city: str) -> str:
        raise NotImplementedError


class OpenMeteo(WeatherProvider):
    name = "openmeteo"

    async def forecast(self, city: str) -> str:
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                reply = await client.get("https://api.example/forecast", params={"q": city})
                reply.raise_for_status()
        except httpx.HTTPError as exc:
            raise self.http_error(exc) from exc   # failure kind from the status / transport error
        if not reply.json():
            raise WeatherError(f"No forecast for {city}.")   # no kind: the input, never failed over
        return reply.json()["summary"]


class PaidWeather(WeatherProvider):
    name = "paid"
    needs_key = True

    def __init__(self, api_key: str | None) -> None:
        self.api_key = api_key
```

Your own key convention: set `key_env_template` (`"{group}_{name}_API_KEY"` by default) or override `key_env_var()`,
and override `missing_key_message()` / `missing_key_detail()` for the wording (PAI's says "Set it in .env (...) or pick
another provider in Settings").

## Build a chain

```python
from pai_providers import ProviderChain

chain = ProviderChain(
    "weather",
    {"openmeteo": OpenMeteo(), "paid": PaidWeather(os.environ.get("WEATHER_PAID_API_KEY"))},
    order=["paid", "openmeteo"],
    timeout_seconds=10,
    cooldown_seconds=120,
)

result = await chain.run("forecast", lambda p: p.forecast("Oslo"))
result.value, result.provider, result.tried_dicts()

[r.model_dump() for r in chain.readiness()]     # for a status page: state, circuit, last failure, quota
```

`fn` is the WHOLE operation on one provider, so a multi-step operation restarts on the next provider and never mixes two
providers' answers. `chain.run_on(name, ...)` runs on one provider only (an id that only it understands). The chain's
state is in memory: build a new chain to reset the circuits.

## Add allowances

```python
from pathlib import Path
from pai_providers import AutoStrategy, ProviderQuota, QuotaLedger, QuotaPeriod

ledger = QuotaLedger(Path("data/provider_usage/weather.json"))   # one per process; keep it when you rebuild the chain
chain = ProviderChain(
    "weather",
    providers,
    order=["openmeteo", "paid", "other_paid"],
    timeout_seconds=10,
    cooldown_seconds=120,
    strategy=AutoStrategy.WEIGHTED,
    quotas={
        "paid": ProviderQuota(limit=1000, period=QuotaPeriod.MONTH, reserve=50),
        "other_paid": ProviderQuota(limit=2500, period=QuotaPeriod.ONCE, cost_per_call=2),
    },
    ledger=ledger,
)
```

The ledger counts only this process's calls; use `reserve` for use of the same key elsewhere. `ProviderQuota`,
`QuotaPeriod` and `AutoStrategy` are plain Pydantic models / enums you can embed in your own settings.

## Tests

```bash
uv run --package pai-providers pytest packages/pai-providers/tests -q
```

Tests never call a real provider. In PAI: design doc `design_docs/12_builtin_plugins/pai_providers_package.md`
(PAI-BIP-011).
