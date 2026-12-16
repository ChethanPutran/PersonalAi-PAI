"""``web_search:`` and ``notes:`` settings (pai.websearch, pai.notes). API keys are NOT here: they live in .env."""

from enum import StrEnum

from pydantic import BaseModel, Field, field_validator

from .provider_order import (
    DEFAULT_COOLDOWN_SECONDS,
    MAX_COOLDOWN_SECONDS,
    MIN_COOLDOWN_SECONDS,
    AutoStrategy,
    ProviderQuota,
    check_auto_order,
    check_quotas,
    order_field_schema,
    provider_field_schema,
)


class SearchProviderName(StrEnum):
    DUCKDUCKGO = "duckduckgo"  # no key (HTML endpoint, best effort)
    SEARXNG = "searxng"  # self-hosted, no key, needs searxng_url
    BRAVE = "brave"  # WEB_SEARCH__BRAVE_API_KEY
    TAVILY = "tavily"  # WEB_SEARCH__TAVILY_API_KEY
    SERPER = "serper"  # WEB_SEARCH__SERPER_API_KEY
    SERPAPI = "serpapi"  # WEB_SEARCH__SERPAPI_API_KEY
    EXA = "exa"  # WEB_SEARCH__EXA_API_KEY
    FIRECRAWL = "firecrawl"  # WEB_SEARCH__FIRECRAWL_API_KEY
    AUTO = "auto"  # try auto_order, failing over to the next ready provider (PAI-BIP-010)


#: the real providers (every member but AUTO)
SEARCH_PROVIDERS: tuple[SearchProviderName, ...] = tuple(
    p for p in SearchProviderName if p is not SearchProviderName.AUTO
)
#: ``auto`` with no auto_order: free providers only (searxng is skipped until searxng_url is set), never a paid one
SEARCH_FREE_ORDER: tuple[SearchProviderName, ...] = (SearchProviderName.DUCKDUCKGO, SearchProviderName.SEARXNG)


class WebSearchConfig(BaseModel):
    # Which provider answers `web.search` (auto = auto_order with failover). Switch it in Settings; it applies to the
    # running server (reload).
    provider: SearchProviderName = Field(
        default=SearchProviderName.DUCKDUCKGO, json_schema_extra=provider_field_schema("web_search")
    )
    # Only with provider: auto. Tried in this order; only READY providers are used. Unset = free providers only.
    auto_order: list[SearchProviderName] | None = Field(
        default=None, json_schema_extra=order_field_schema("web_search", [p.value for p in SEARCH_PROVIDERS])
    )
    # How long a provider that keeps failing (or answered 429 / refused the key) is skipped in auto mode.
    auto_cooldown_seconds: float = Field(
        default=DEFAULT_COOLDOWN_SECONDS, ge=MIN_COOLDOWN_SECONDS, le=MAX_COOLDOWN_SECONDS
    )
    # Only with provider: auto. ordered = auto_order as written; weighted = the providers that have a quota below are
    # drawn each request by how much allowance they have left for the rest of their period (the others keep their place).
    auto_strategy: AutoStrategy = AutoStrategy.ORDERED
    # Per provider: the plan's allowance, e.g. {"tavily": {"limit": 1000, "period": "month"}}. In auto mode a provider
    # whose allowance (minus reserve) is used up is skipped until it renews. PAI counts its own calls only.
    quotas: dict[SearchProviderName, ProviderQuota] = Field(default_factory=dict)
    max_results: int = Field(default=5, ge=1, le=20)
    timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    safe_search: bool = True
    searxng_url: str | None = None  # e.g. http://localhost:8080 (for provider searxng, also inside auto)

    _check_order = field_validator("auto_order")(check_auto_order)
    _check_quotas = field_validator("quotas")(check_quotas)

    def effective_auto_order(self) -> list[str]:
        """The providers ``auto`` tries, in order: ``auto_order``, else the free default."""
        return [p.value for p in (self.auto_order or SEARCH_FREE_ORDER)]

    def quota_map(self) -> dict[str, ProviderQuota]:
        """``quotas`` keyed by provider name."""
        return {p.value: q for p, q in self.quotas.items()}


class NotesStorage(StrEnum):
    DATABASE = "database"  # one table (`notes`) in the PAI database
    FILES = "files"  # one JSON file per note under files_dir/<user>/


class NotesConfig(BaseModel):
    storage: NotesStorage = NotesStorage.DATABASE  # changing it needs a restart; notes are not copied across
    files_dir: str = "data/notes"
    max_notes_per_user: int = Field(default=5000, ge=1)
    max_chars_per_note: int = Field(default=20_000, ge=100)
