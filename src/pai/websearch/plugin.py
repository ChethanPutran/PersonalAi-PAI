"""The built-in `web_search` plugin, declared: its catalog entry (the user turns it on in Settings > Plugins) and family.

Handlers: `pai.websearch.handlers`.
"""

from __future__ import annotations

from pai.orchestration.builtin_plugins import BuiltinPlugin
from pai.plugins.manifest_enums import PluginLanguage, RuntimeKind
from pai.plugins.manifest_info import PluginInfo
from pai.plugins.manifest_models import PluginRuntime
from pai.version import RUNTIME_VERSION
from pai.websearch.handlers import build_web_search_capabilities

WEB_SEARCH_PLUGIN_ID = "web_search"
WEB_SEARCH_CAPABILITIES = (
    "web.search",
    "web.search_news",
    "web.search_images",
    "web.search_videos",
    "web.search_places",
    "research.search_papers",
    "research.search_scholar",
    "web.get_page_metadata",
    "web.resolve_url",
)


def web_search_plugin_info() -> PluginInfo:
    return PluginInfo(
        id=WEB_SEARCH_PLUGIN_ID,
        name="Web search",
        version="1.0.0",
        description="Search the web and read result titles, links and snippets. Provided by the PAI backend; the provider is set by the admin.",
        type=PluginLanguage.PYTHON,
        runtimeKind=RuntimeKind.SERVER,
        runtimeSpec=PluginRuntime(kind=RuntimeKind.SERVER, nativeModule="pai.websearch", minPaiVersion=RUNTIME_VERSION),
        capabilities=list(WEB_SEARCH_CAPABILITIES),
        requiresConfirmation=False,
        builtin=True,
    )


PLUGIN = BuiltinPlugin(
    id="web_search",
    title="Web search",
    summaries={
        "web": "Search the web, news and images, and read what a web page is about",
        "research": "Search academic papers (arXiv, Google Scholar)",
    },
    prefixes=("web.", "research."),
    requires=("web_search",),
    info=web_search_plugin_info,
    build=lambda deps: build_web_search_capabilities(deps["web_search"]),
)
