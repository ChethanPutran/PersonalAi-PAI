"""``web_search:`` settings (pai.websearch). API keys are NOT here: they live in .env."""
from enum import StrEnum
from typing import Optional

from pydantic import BaseModel, Field


class SearchProviderName(StrEnum):
    DUCKDUCKGO = "duckduckgo"    # no key (HTML endpoint, best effort)
    SEARXNG = "searxng"          # self-hosted, no key, needs searxng_url
    BRAVE = "brave"              # WEB_SEARCH__BRAVE_API_KEY
    TAVILY = "tavily"            # WEB_SEARCH__TAVILY_API_KEY
    SERPER = "serper"            # WEB_SEARCH__SERPER_API_KEY
    SERPAPI = "serpapi"          # WEB_SEARCH__SERPAPI_API_KEY


class WebSearchConfig(BaseModel):
    # Which provider answers `web.search`. Switch it in Settings; it applies to the running server (reload).
    provider: SearchProviderName = SearchProviderName.DUCKDUCKGO
    max_results: int = Field(default=5, ge=1, le=20)
    timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    safe_search: bool = True
    searxng_url: Optional[str] = None     # e.g. http://localhost:8080 (only for provider: searxng)
