"""Settings for LLM providers, model prices, context limits and cost tracking. Which models exist and what they
cost is registered in config/models.yaml (see model_registry.py).
"""

import re as _re
from typing import Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

from pai.common.enums.llm import LLMModel, LLMProviderName, LLMRouteName, ReasoningEffort


class ModelPrice(BaseModel):
    """USD per million tokens. Input (prompt) and output (completion) are priced separately."""

    input_per_million: float = Field(default=0.0, ge=0)
    output_per_million: float = Field(default=0.0, ge=0)


_EFFORT_HELP = (
    "How long the model may think before it answers: none = off (fastest), minimal / low = a short think, "
    "medium = a normal think, high = a long think (slowest, most careful). Empty = the model's own default. "
    "A model only takes the values listed for it in config/models.yaml (reasoning_efforts), any other becomes the "
    "closest lower one it takes (else its lowest); a local server "
    "(vLLM) has only on/off, so every level but none means on. Applied live by Reload system."
)


class LLMReasoningConfig(BaseModel):
    """Per-role reasoning level (design PAI-LLM-010). Planning wants to think; chat replies want speed.

    Role names are ``llm_routes`` routes. A route left empty keeps the model's own default (for a local server: the
    provider's ``thinking``). Any other route of the catalogue may be given too (e.g. ``planner_outline: low``).
    """

    model_config = ConfigDict(extra="allow")

    planner: ReasoningEffort | None = Field(
        default=None, description="Planning (goal to task plan, strict JSON). " + _EFFORT_HELP
    )
    # The other planner steps and the fast router are fields of their own, not only "any other route": a route left
    # out keeps the MODEL's default (thinking, for most), and the shipped config sets every one of them on the way to
    # a plan (PAI-LLM-012); declared fields are also what the strict config check and the Settings editor know.
    planner_correction: ReasoningEffort | None = Field(
        default=None, description="Re-planning after the plan checker refused a plan. " + _EFFORT_HELP
    )
    planner_next_stage: ReasoningEffort | None = Field(
        default=None, description="Staged planning: the next stage. " + _EFFORT_HELP
    )
    planner_recovery: ReasoningEffort | None = Field(
        default=None, description="Re-planning the steps that failed. " + _EFFORT_HELP
    )
    planner_explore: ReasoningEffort | None = Field(
        default=None, description="Looking around after a reading step failed. " + _EFFORT_HELP
    )
    planner_step_repair: ReasoningEffort | None = Field(
        default=None, description="Correcting a step that failed on a wrong value. " + _EFFORT_HELP
    )
    planner_outline: ReasoningEffort | None = Field(
        default=None, description="Hierarchical planning: the outline. " + _EFFORT_HELP
    )
    planner_expand: ReasoningEffort | None = Field(
        default=None, description="Hierarchical planning: one outline step in detail. " + _EFFORT_HELP
    )
    planner_script: ReasoningEffort | None = Field(
        default=None, description="Writing a plan as a script, corrections included. " + _EFFORT_HELP
    )
    planner_capability_select: ReasoningEffort | None = Field(
        default=None, description="Choosing which capability families the planner is shown. " + _EFFORT_HELP
    )
    skill_draft: ReasoningEffort | None = Field(
        default=None, description="Writing a skill the user asked for. " + _EFFORT_HELP
    )
    chat: ReasoningEffort | None = Field(
        default=None, description="Chat replies and voice (latency matters). " + _EFFORT_HELP
    )
    chat_router: ReasoningEffort | None = Field(
        default=None, description="The fast router: chat only, or act? (runs before planning). " + _EFFORT_HELP
    )
    agent: ReasoningEffort | None = Field(default=None, description="Long-running ReAct agents. " + _EFFORT_HELP)
    admin_ai: ReasoningEffort | None = Field(
        default=None, description="The admin panel's troubleshooting AI. " + _EFFORT_HELP
    )
    vision: ReasoningEffort | None = Field(default=None, description="Image description. " + _EFFORT_HELP)

    @model_validator(mode="after")
    def _check_custom_roles(self) -> "LLMReasoningConfig":
        """Another route's entry must name a route of the catalogue and a level: a typo is an error, not a silently
        ignored setting."""
        routes = {str(r) for r in LLMRouteName}
        for role, value in (self.model_extra or {}).items():
            if role not in routes:
                raise ValueError(f"llm_reasoning.{role}: no such route (known: {', '.join(sorted(routes))})")
            if value is not None:
                ReasoningEffort(value)  # ValueError names the allowed values
        return self

    def as_map(self) -> dict[str, str]:
        """role -> level for every role that has one (the shape the router and the registry check take)."""
        named = {name: getattr(self, name) for name in type(self).model_fields}
        return {role: str(ReasoningEffort(v)) for role, v in {**named, **(self.model_extra or {})}.items() if v}


class LLMCostConfig(BaseModel):
    """Where token/cost totals are kept."""

    track: bool = True
    # JSONL ledger (one line per call) so totals survive restarts; null = in-memory only.
    ledger_path: str | None = "./data/llm_usage.jsonl"
    # Starting balance in USD, to show how many credits remain (informational; nothing is blocked).
    # The admin panel can set a balance at runtime, which replaces this until cleared.
    initial_credits_usd: float | None = Field(default=None, ge=0)
    credits_path: str | None = "./data/llm_credits.json"
    # The currency the admin panel shows the credit balance in and takes it in (ISO 4217 code: USD, INR, EUR...).
    # Prices and the ledger stay in USD; `usd_exchange_rate` converts (units of `currency` per 1 USD; fixed, never
    # fetched). USD = 1.
    currency: str = Field(default="USD", min_length=3, max_length=3, pattern=r"^[A-Z]{3}$")
    usd_exchange_rate: float = Field(default=1.0, gt=0, le=1e6)
    # Monthly LLM spend limit in USD for an account that has no limit of its own (an admin sets those per account).
    # null = unlimited. At the limit, new LLM calls for that user are refused until next month or a higher limit.
    default_user_limit_usd: float | None = Field(default=None, ge=0)


class LLMContextConfig(BaseModel):
    """Token budget (design PAI-LLM-009): a prompt plus its output must fit the model's context window."""

    enforce: bool = Field(
        default=True,
        description="Refuse a prompt that leaves no room for an answer and lower max_tokens to what fits. false = only record it in the trace.",
    )
    margin_tokens: int = Field(
        default=256,
        ge=0,
        description="Safety margin (the estimate runs low on code and JSON); at least 3% of the window is used when larger.",
    )
    min_output_tokens: int = Field(
        default=256, ge=1, description="Below this many tokens left for the answer, the prompt is too large."
    )
    text_seconds: float = Field(
        default=15.0,
        ge=5.0,
        le=120.0,
        description="How long one model call may take to read a long text (a file, a page) and answer. A slower model is given less of the text, and the result says that not everything was read.",
    )
    windows: dict[str, int] = Field(
        default_factory=dict,
        description="Context window in tokens per model id, as the model server really runs it (wins over models.yaml context_length), e.g. a vLLM --max-model-len.",
    )


class LLMProviderConfig(BaseModel):
    """LLM Provider configuration."""

    provider: LLMProviderName = Field(default=LLMProviderName.OPENROUTER)
    # `model` is accepted too: config.yaml says `model:`, which used to be silently ignored.
    model_name: LLMModel = Field(
        default=LLMModel.OPENROUTER_MODEL,
        validation_alias=AliasChoices("model_name", "model"),
        # any gateway model id is accepted (see LLMModel): the admin UI shows suggestions, not a closed list
        json_schema_extra={"x-open-enum": True},
    )
    api_key: str | None = Field(default=None)
    api_url: str | None = Field(default=None)
    base_url: str | None = Field(default=None)
    local_model_path: str | None = Field(default=None)
    # Local provider only (vLLM / SGLang). Qwen3-style models "think" before answering: slow, and it can use up max_tokens
    # before any reply or JSON plan is written. false (default) sends chat_template_kwargs.enable_thinking=false with every
    # request; true lets the model think. A role with an `llm_reasoning` entry overrides this for its own requests. Applied live by Reload system. Ollama ignores it (use its own `think` setting).
    thinking: bool = Field(
        default=False,
        description="Local provider: let the model think before it answers (Qwen3 style). Off is faster and keeps the planner's JSON inside max_tokens. Sent as chat_template_kwargs.enable_thinking on every request.",
    )
    temperature: float = Field(default=0.7)
    max_tokens: int = Field(default=2048)
    timeout: float = Field(default=30.0)
    max_retries: int = Field(default=3)
    retry_backoff: float = Field(default=2.0)
    # Fallback price (USD per million tokens) for any model of this provider without its own entry in
    # `llm_pricing`. Both unset = unknown, unless the gateway reports the cost itself.
    cost_per_million_input: float | None = Field(default=None, ge=0)
    cost_per_million_output: float | None = Field(default=None, ge=0)
    extra: dict[str, Any] = Field(default_factory=dict)


# ───────────────────────────────────────────── several providers, every call on a named route (PAI-LLM-011)

#: The .env variable the old single `llm_provider` block read its key from; a provider converted from that block keeps it.
LEGACY_KEY_ENV = "LLM_PROVIDER__API_KEY"
#: The one provider id the shipped config.yaml pointed at `LLM_PROVIDER__API_KEY` before every provider got its own variable
#: (ISS-0368). Only it (and a provider converted from the old `llm_provider` block) may still fall back to that variable.
LEGACY_KEY_PROVIDER_ID = "airouter"
_PROVIDER_ID = r"^[a-z0-9][a-z0-9_-]{0,39}$"
_ENV_NAME = r"^[A-Za-z_][A-Za-z0-9_]{0,127}$"


def default_key_env(provider_id: str) -> str:
    """`LLM_PROVIDERS__<ID>__API_KEY`: where a provider's key is read from when it names no variable of its own."""
    return f"LLM_PROVIDERS__{provider_id.upper().replace('-', '_')}__API_KEY"


class LLMProviderEntry(BaseModel):
    """One configured LLM provider: a CONNECTION (kind, endpoint, key variable, call defaults) that serves any number of
    models. Which model a call uses is the route's choice (`llm_routes`), not the provider's."""

    model_config = ConfigDict(extra="forbid")

    kind: LLMProviderName = Field(description="Which API this provider speaks.")
    enabled: bool = Field(default=True, description="Off = not built; a route that names it is a configuration error.")
    base_url: str | None = Field(
        default=None,
        description="The API root (for example a vLLM server's /v1). Empty = the kind's own default endpoint.",
    )
    api_key_env: str | None = Field(
        default=None,
        pattern=_ENV_NAME,
        description="Name of the .env variable that holds this provider's key (never the key itself). "
        "Empty = LLM_PROVIDERS__<ID>__API_KEY. A local server usually needs none.",
    )
    models: list[str] = Field(
        default_factory=list,
        description="Model names this provider serves, offered in the route picker (a route may still name any model).",
    )
    thinking: bool = Field(
        default=False,
        description="Local kind: let the model think before it answers (chat_template_kwargs.enable_thinking).",
    )
    temperature: float = Field(default=0.7)
    max_tokens: int = Field(default=2048, ge=1)
    timeout: float = Field(default=30.0, gt=0)
    max_retries: int = Field(default=3, ge=0)
    retry_backoff: float = Field(default=2.0, ge=0)
    cost_per_million_input: float | None = Field(default=None, ge=0)
    cost_per_million_output: float | None = Field(default=None, ge=0)
    extra: dict[str, Any] = Field(default_factory=dict)

    def key_env(self, provider_id: str) -> str:
        """The NAME of the .env variable this provider's key is read from: its own `api_key_env`, else
        `LLM_PROVIDERS__<ID>__API_KEY`. One provider's variable is never read for another (ISS-0368)."""
        return self.api_key_env or default_key_env(provider_id)

    def legacy_key_fallback(self, provider_id: str) -> bool:
        """True only for the provider the old documentation tied to `LLM_PROVIDER__API_KEY` (id `airouter`, kind
        airouter, no `api_key_env` of its own): while its own variable is unset it may still read the shared one, with a
        warning. Any other provider never does, so a key meant for one host is never sent to another."""
        return (
            self.api_key_env is None and provider_id == LEGACY_KEY_PROVIDER_ID and self.kind == LLMProviderName.AIROUTER
        )

    def to_provider_config(self, api_key: str | None, model: str | None) -> LLMProviderConfig:
        """The per-kind provider classes take an `LLMProviderConfig`; `model` is only the provider's fallback model (every
        routed request names its own)."""
        values: dict[str, Any] = {
            "provider": self.kind,
            "api_key": api_key,
            "base_url": self.base_url,
            "thinking": self.thinking,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "timeout": self.timeout,
            "max_retries": self.max_retries,
            "retry_backoff": self.retry_backoff,
            "cost_per_million_input": self.cost_per_million_input,
            "cost_per_million_output": self.cost_per_million_output,
            "extra": dict(self.extra),
        }
        if model:
            values["model_name"] = model
        return LLMProviderConfig(**values)


class RouteTarget(BaseModel):
    """Where one route's calls go: a configured provider id and a model name on it."""

    model_config = ConfigDict(extra="forbid")

    provider: str = Field(pattern=_PROVIDER_ID, description="A provider id from llm_providers.")
    model: str = Field(min_length=1, description="The model name as that provider knows it.")


def convert_legacy_llm(data: dict[str, Any]) -> dict[str, Any]:
    """Accept the old single-provider shape inside the merged configuration (design PAI-LLM-011 4.5).

    `llm_provider` becomes the provider whose id is its kind (merged over a same-id entry; key from
    `LLM_PROVIDER__API_KEY`) and its model becomes the `default` route. A route given as a plain model name runs on that
    provider, else on the only provider, else on the `default` route's provider. Returns a new dict; the input is kept.
    """
    data = dict(data)
    legacy = data.pop("llm_provider", None)
    providers: dict[str, Any] = {k: v for k, v in (data.get("llm_providers") or {}).items()}
    routes: dict[str, Any] = dict(data.get("llm_routes") or {})
    legacy_id: str | None = None
    if isinstance(legacy, dict):
        kind = str(legacy.get("provider") or LLMProviderConfig.model_fields["provider"].default)
        legacy_id = kind
        fields = LLMProviderEntry.model_fields
        entry = {k: v for k, v in legacy.items() if k in fields and k != "kind"}
        entry.setdefault("api_key_env", LEGACY_KEY_ENV)
        found = providers.get(legacy_id)
        base: dict[str, Any] = found if isinstance(found, dict) else {}
        providers[legacy_id] = {**base, **entry, "kind": kind}
        model = legacy.get("model_name") or legacy.get("model")
        if model:
            routes["default"] = {"provider": legacy_id, "model": str(model)}
    if any(isinstance(v, str) for v in routes.values()):
        fallback = legacy_id
        if fallback is None and len(providers) == 1:
            fallback = next(iter(providers))
        if fallback is None and isinstance(routes.get("default"), dict):
            fallback = routes["default"].get("provider")
        for name, value in list(routes.items()):
            if isinstance(value, str):
                if fallback is None:
                    raise ValueError(
                        f"llm_routes.{name}: '{value}' names a model but not a provider; "
                        "write {provider: <id from llm_providers>, model: <name>}"
                    )
                routes[name] = {"provider": fallback, "model": value}
    if legacy is not None or "llm_providers" in data:
        data["llm_providers"] = providers
    if routes or "llm_routes" in data:
        data["llm_routes"] = routes
    return data


def check_llm_wiring(
    providers: dict[str, LLMProviderEntry], routes: dict[str, RouteTarget], route_names: list[str]
) -> list[str]:
    """Every route in the catalogue has a target, no unknown route, every target names an enabled provider."""
    problems: list[str] = []
    for pid in providers:
        if not _re.match(_PROVIDER_ID, pid):
            problems.append(f"llm_providers.{pid}: an id is lower-case letters, digits, '_' or '-'")
    missing = [r for r in route_names if r not in routes]
    if missing:
        problems.append(f"llm_routes: missing {', '.join(missing)} (every route needs a provider and a model)")
    for name, target in routes.items():
        if name not in route_names:
            problems.append(f"llm_routes.{name}: no such route (known: {', '.join(route_names)})")
        entry = providers.get(target.provider)
        if entry is None:
            problems.append(
                f"llm_routes.{name}: provider '{target.provider}' is not in llm_providers "
                f"({', '.join(providers) or 'none configured'})"
            )
        elif not entry.enabled:
            problems.append(f"llm_routes.{name}: provider '{target.provider}' is disabled")
    return problems
