"""Root settings model: config.yaml, the admin's overrides.yaml and environment variables merged into one validated
:class:`Config`. Secrets (API keys, passwords, JWT secret) live in :class:`SecretSettings` and come from ``.env`` only.
"""

import os
from typing import Any

from loguru import logger
from pydantic import Field, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

from pai.common.enums.llm import LLMProviderName, LLMRouteName
from pai.config.models.admin import AdminConfig
from pai.config.models.alerts import AlertsConfig
from pai.config.models.app import APIConfig, AppConfig, SeverConfig
from pai.config.models.appearance import AppearanceConfig
from pai.config.models.backups import BackupsConfig
from pai.config.models.channels import ChannelsConfig
from pai.config.models.context import ContextConfig
from pai.config.models.database import DatabaseConfig
from pai.config.models.devices import DeviceConfig
from pai.config.models.event_bus import EventBusConfig
from pai.config.models.executor import ExecutorConfig
from pai.config.models.features import FeatureFlagsConfig
from pai.config.models.generation import GenerationConfig
from pai.config.models.integrations import IntegrationsConfig
from pai.config.models.llm import (
    LEGACY_KEY_ENV,
    LLMContextConfig,
    LLMCostConfig,
    LLMProviderConfig,
    LLMProviderEntry,
    LLMReasoningConfig,
    ModelPrice,
    RouteTarget,
    check_llm_wiring,
    convert_legacy_llm,
    default_key_env,
)
from pai.config.models.logging import LoggingConfig
from pai.config.models.managed_servers import ManagedServersConfig
from pai.config.models.maps import MapsConfig
from pai.config.models.memory import MemoryConfig
from pai.config.models.notification_feed import NotificationFeedConfig
from pai.config.models.ocr import OcrConfig
from pai.config.models.orchestration import OrchestratorConfig, convert_old_settings
from pai.config.models.plugin import PluginConfig
from pai.config.models.prompts import PromptsConfig
from pai.config.models.redis import RedisConfig
from pai.config.models.resources import ResourceMonitorConfig
from pai.config.models.scheduler import SchedulerConfig
from pai.config.models.security import SecurityConfig
from pai.config.models.situation import SituationConfig
from pai.config.models.skills import SkillsConfig
from pai.config.models.storage import StorageConfig
from pai.config.models.suggestions import SuggestionsConfig
from pai.config.models.task_events import TaskEventsConfig
from pai.config.models.tasks import TaskConfig
from pai.config.models.tracing import TracingConfig
from pai.config.models.update import UpdateConfig
from pai.config.models.uploads import UploadsConfig
from pai.config.models.voice import VoiceConfig
from pai.config.models.watch import WatchConfig
from pai.config.models.web_search import NotesConfig, WebSearchConfig
from pai.config.paths import CONFIG_FILES


def _dotenv_value(name: str) -> str | None:
    """A variable from the .env file the secret settings read (a provider key named by `api_key_env`). Read on every call,
    not cached: a key added to .env is picked up by the next Reload system, like the other secrets."""
    from dotenv import dotenv_values

    return dotenv_values(".env").get(name) or None


_LEGACY_KEY_WARNED: set[str] = set()


def _warn_legacy_key(provider_id: str, own_env: str, *, named: bool) -> None:
    """Once per provider per process: its key came from the shared LLM_PROVIDER__API_KEY (ISS-0368)."""
    if provider_id in _LEGACY_KEY_WARNED:
        return
    _LEGACY_KEY_WARNED.add(provider_id)
    how = "names" if named else "has no key of its own and falls back to"
    todo = (
        f"move the key to {own_env} and drop its api_key_env (or the old llm_provider block)"
        if named
        else f"set {own_env} in .env"
    )
    logger.warning(
        "LLM provider {!r} {} the shared variable {}: {} (each provider reads its own key variable; a shared one "
        "sends one provider's key to another provider's host)",
        provider_id,
        how,
        LEGACY_KEY_ENV,
        todo,
    )


class SecretSettings(BaseSettings):
    """Sensitive application credentials loaded only from .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        case_sensitive=False,
        extra="ignore",
    )

    database_password: str = Field(
        default="",
        validation_alias="DATABASE__PASSWORD",
        repr=False,
    )

    redis_password: str | None = Field(
        default=None,
        validation_alias="REDIS__PASSWORD",
        repr=False,
    )

    llm_api_key: str | None = Field(
        default=None,
        validation_alias="LLM_PROVIDER__API_KEY",
        repr=False,
    )

    nats_username: str | None = Field(
        default=None,
        validation_alias="NATS__USERNAME",
        repr=False,
    )

    nats_password: str | None = Field(
        default=None,
        validation_alias="NATS__PASSWORD",
        repr=False,
    )

    nats_token: str | None = Field(
        default=None,
        validation_alias="NATS__TOKEN",
        repr=False,
    )

    neo4j_url: str | None = Field(
        default=None,
        validation_alias="NEO4J__URL",
        repr=False,
    )
    neo4j_username: str | None = Field(
        default=None,
        validation_alias="NEO4J__USERNAME",
        repr=False,
    )

    neo4j_password: str | None = Field(
        default=None,
        validation_alias="NEO4J__PASSWORD",
        repr=False,
    )

    aws_access_key_id: str | None = Field(
        default=None,
        repr=False,
    )

    aws_secret_access_key: str | None = Field(
        default=None,
        repr=False,
    )

    web_search_brave_api_key: str | None = Field(default=None, validation_alias="WEB_SEARCH__BRAVE_API_KEY", repr=False)
    web_search_tavily_api_key: str | None = Field(
        default=None, validation_alias="WEB_SEARCH__TAVILY_API_KEY", repr=False
    )
    web_search_serper_api_key: str | None = Field(
        default=None, validation_alias="WEB_SEARCH__SERPER_API_KEY", repr=False
    )
    web_search_serpapi_api_key: str | None = Field(
        default=None, validation_alias="WEB_SEARCH__SERPAPI_API_KEY", repr=False
    )
    web_search_exa_api_key: str | None = Field(default=None, validation_alias="WEB_SEARCH__EXA_API_KEY", repr=False)
    web_search_firecrawl_api_key: str | None = Field(
        default=None, validation_alias="WEB_SEARCH__FIRECRAWL_API_KEY", repr=False
    )

    generation_gemini_api_key: str | None = Field(
        default=None, validation_alias="GENERATION__GEMINI_API_KEY", repr=False
    )
    generation_api_key: str | None = Field(default=None, validation_alias="GENERATION__API_KEY", repr=False)
    maps_google_api_key: str | None = Field(default=None, validation_alias="MAPS__GOOGLE_API_KEY", repr=False)
    # The owner's app at Google, for signing in to Gmail, Calendar and Drive (docs/installation/google-services.md).
    integrations_google_client_id: str | None = Field(
        default=None, validation_alias="INTEGRATIONS__GOOGLE__CLIENT_ID", repr=False
    )
    integrations_google_client_secret: str | None = Field(
        default=None, validation_alias="INTEGRATIONS__GOOGLE__CLIENT_SECRET", repr=False
    )
    # The owner's app at Microsoft, for Outlook (docs/installation/microsoft-services.md).
    integrations_microsoft_client_id: str | None = Field(
        default=None, validation_alias="INTEGRATIONS__MICROSOFT__CLIENT_ID", repr=False
    )
    integrations_microsoft_client_secret: str | None = Field(
        default=None, validation_alias="INTEGRATIONS__MICROSOFT__CLIENT_SECRET", repr=False
    )
    web_search_semanticscholar_api_key: str | None = Field(
        default=None, validation_alias="WEB_SEARCH__SEMANTICSCHOLAR_API_KEY", repr=False
    )

    # Shared secret with the pai-provisioner sidecar (managed cloud servers). Only needed when managed_servers is enabled
    # with provider "remote". `openssl rand -hex 32`.
    provisioner_token: str = Field(default="", validation_alias="PAI_PROVISIONER_TOKEN", repr=False)

    # Signs login tokens (HS256). Must be at least 32 characters and not a placeholder: `openssl rand -hex 32`.
    # Checked at startup by pai.security.tokens.auth.configure_jwt_secret.
    jwt_secret: str = Field(
        validation_alias="SECURITY__JWT_SECRET",
        repr=False,
    )

    # Reserved for encrypting data at rest. Nothing reads it yet; it is required so a deployment already has one
    # when that lands. Generate with `openssl rand -base64 32` and never rotate it once data has been encrypted.
    encryption_key: str = Field(
        validation_alias="SECURITY__ENCRYPTION_KEY",
        repr=False,
    )


class Config(BaseSettings):
    """Non-sensitive PAI configuration loaded only from YAML."""

    model_config = SettingsConfigDict(
        # config.yaml, then PAI_CONFIG_EXTRA files (compose.dev.yaml: config/config-dev.yaml), then the settings saved from the
        # admin panel (they win; a file may not exist)
        yaml_file=list(CONFIG_FILES),
        yaml_file_encoding="utf-8",
        extra="forbid",
        validate_default=True,
    )

    # Application
    app: AppConfig = Field(default_factory=AppConfig)
    api: APIConfig = Field(default_factory=APIConfig)
    server: SeverConfig = Field(default_factory=SeverConfig)
    appearance: AppearanceConfig = Field(default_factory=AppearanceConfig)  # look of the app and web pages

    # Core components
    orchestration: OrchestratorConfig = Field(default_factory=OrchestratorConfig)
    database: DatabaseConfig
    redis: RedisConfig
    event_bus: EventBusConfig
    context: ContextConfig = Field(default_factory=ContextConfig)
    memory: MemoryConfig
    # Every LLM provider PAI may call, by id (design PAI-LLM-011): a connection (kind, endpoint, key variable), not a model.
    llm_providers: dict[str, LLMProviderEntry] = Field(default_factory=dict)
    # Every route in the catalogue (pai.common.enums.llm.LLMRouteName) -> {provider: <id>, model: <name>}. config.yaml
    # holds a default for each; a missing route, an unknown route or an unknown provider is a configuration error.
    llm_routes: dict[str, RouteTarget] = Field(default_factory=dict)
    # Deprecated single-provider block, still read from old files: converted into llm_providers / llm_routes.default at load
    # (convert_legacy_llm) and always None afterwards. Hidden from Settings.
    llm_provider: LLMProviderConfig | None = Field(default=None, exclude=True)
    # Per-role reasoning level (none / minimal / low / medium / high), e.g. planner: low, chat: none. A role left empty keeps
    # the model's own default. airouter: sent as `reasoning_effort` (only values the model lists in models.yaml); local:
    # on/off per request (`chat_template_kwargs.enable_thinking`). Design PAI-LLM-010.
    llm_reasoning: LLMReasoningConfig = Field(default_factory=LLMReasoningConfig)
    # USD per million tokens, per model id: {<model>: {input_per_million: .., output_per_million: ..}}.
    llm_pricing: dict[str, ModelPrice] = Field(default_factory=dict)  # overrides of the prices in models_file
    # The model registry: which models exist, their capabilities and prices (config/models.yaml).
    models_file: str = "config/models.yaml"
    llm_cost: LLMCostConfig = Field(default_factory=LLMCostConfig)
    llm_context: LLMContextConfig = Field(
        default_factory=LLMContextConfig
    )  # token budget per call (pai.llm.context_window)
    generation: GenerationConfig = Field(
        default_factory=GenerationConfig
    )  # image/audio/video generation (pai.generation)
    ocr: OcrConfig = Field(default_factory=OcrConfig)  # document.ocr (pai.documents.ocr)
    uploads: UploadsConfig = Field(default_factory=UploadsConfig)  # per-user upload space (pai.documents.uploads)
    maps: MapsConfig = Field(default_factory=MapsConfig)  # maps built-in plugin (pai.maps)
    web_search: WebSearchConfig = Field(default_factory=WebSearchConfig)  # web.search built-in plugin (pai.websearch)
    notes: NotesConfig = Field(default_factory=NotesConfig)  # notes.* built-in plugin (pai.notes)
    watch: WatchConfig = Field(default_factory=WatchConfig)  # watches on long-running jobs (pai.watch)
    channels: ChannelsConfig = Field(default_factory=ChannelsConfig)  # live log channels (pai.channels)
    executor: ExecutorConfig
    plugins: PluginConfig
    devices: DeviceConfig = Field(default_factory=DeviceConfig)
    # Other components
    security: SecurityConfig
    storage: StorageConfig
    logging: LoggingConfig
    tracing: TracingConfig
    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)
    tasks: TaskConfig = Field(default_factory=TaskConfig)
    task_events: TaskEventsConfig = Field(default_factory=TaskEventsConfig)
    notification_feed: NotificationFeedConfig = Field(default_factory=NotificationFeedConfig)  # the app's bell
    alerts: AlertsConfig = Field(default_factory=AlertsConfig)  # admin alerts (PAI-OBS-010)
    backups: BackupsConfig = Field(default_factory=BackupsConfig)  # admin Backups page (PAI-API-008)
    integrations: IntegrationsConfig = Field(default_factory=IntegrationsConfig)  # connected services (PAI-PLG-019)
    situation: SituationConfig = Field(default_factory=SituationConfig)  # what is going on right now (PAI-MEM-013)
    suggestions: SuggestionsConfig = Field(default_factory=SuggestionsConfig)  # PAI tells and offers (PAI-AGT-008)
    skills: SkillsConfig = Field(default_factory=SkillsConfig)  # step-by-step processes users save (PAI-ORCH-023)
    voice: VoiceConfig = Field(default_factory=VoiceConfig)
    resource_monitor: ResourceMonitorConfig = Field(default_factory=ResourceMonitorConfig)
    admin: AdminConfig = Field(default_factory=AdminConfig)
    update: UpdateConfig = Field(default_factory=UpdateConfig)
    managed_servers: ManagedServersConfig = Field(default_factory=ManagedServersConfig)
    features: FeatureFlagsConfig = Field(default_factory=FeatureFlagsConfig)
    prompts: PromptsConfig

    # Secrets are loaded independently from .env.
    secrets: SecretSettings = Field(
        default_factory=lambda: SecretSettings(),
        repr=False,
    )

    @model_validator(mode="before")
    @classmethod
    def _reject_unknown_settings(cls, data: Any) -> Any:
        """A key no model has (typo, renamed or removed setting) is an error, not a silent no-op."""
        if isinstance(data, dict):
            from pai.config.strict import format_unknown, unknown_keys

            data = convert_old_settings(data)
            bad = unknown_keys(data, cls)
            if bad:
                raise ValueError(f"unknown setting(s) in the configuration: {format_unknown(bad)}")
            data = convert_legacy_llm(data)
        return data

    @model_validator(mode="after")
    def _check_llm_wiring(self) -> "Config":
        """Every route of the catalogue goes to an enabled, configured provider (refused at load and in Settings, not
        found out by a 404 at run time)."""
        problems = check_llm_wiring(self.llm_providers, self.llm_routes, [str(r) for r in LLMRouteName])
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def llm_api_key(self, provider_id: str) -> str | None:
        """The key of one provider, read ONLY from the .env variable it names (never stored in YAML, never another
        provider's variable: ISS-0368). The shared `LLM_PROVIDER__API_KEY` is read for a provider that names it (one
        converted from the old `llm_provider` block) and, while its own variable is unset, for the one provider the old
        documentation tied to it (`LLMProviderEntry.legacy_key_fallback`); both log a warning naming the variable to set."""
        key, from_legacy = self._resolve_llm_key(provider_id)
        if key and from_legacy:
            entry = self.llm_providers[provider_id]
            named = entry.key_env(provider_id) == LEGACY_KEY_ENV
            _warn_legacy_key(
                provider_id, default_key_env(provider_id) if named else entry.key_env(provider_id), named=named
            )
        return key

    def llm_key_from_legacy(self, provider_id: str) -> bool:
        """True when this provider's key was found only in the shared `LLM_PROVIDER__API_KEY` (Settings shows it)."""
        key, from_legacy = self._resolve_llm_key(provider_id)
        return bool(key) and from_legacy

    def _resolve_llm_key(self, provider_id: str) -> tuple[str | None, bool]:
        """(key, came from the shared legacy variable). See `llm_api_key`."""
        entry = self.llm_providers[provider_id]
        name = entry.key_env(provider_id)
        if name == LEGACY_KEY_ENV:
            return self.secrets.llm_api_key or None, True
        own = os.environ.get(name) or _dotenv_value(name)
        if own or not entry.legacy_key_fallback(provider_id):
            return own, False
        return self.secrets.llm_api_key or None, True

    def llm_key_for_kind(self, kind: str) -> str | None:
        """The key of the first enabled provider of `kind` that has one (voice and generation reuse it for the same
        company's own endpoint)."""
        for pid, entry in self.llm_providers.items():
            if entry.enabled and str(entry.kind) == kind:
                key = self.llm_api_key(pid)
                if key:
                    return key
        return None

    def llm_provider_configs(self) -> dict[str, LLMProviderConfig]:
        """id -> the runtime `LLMProviderConfig` (with its key) of every enabled provider. The fallback model of each is the
        first route's model on it."""
        first_model: dict[str, str] = {}
        for target in self.llm_routes.values():
            first_model.setdefault(target.provider, target.model)
        return {
            pid: entry.to_provider_config(self.llm_api_key(pid), first_model.get(pid))
            for pid, entry in self.llm_providers.items()
            if entry.enabled
        }

    def llm_route_targets(self) -> dict[str, tuple[str, str]]:
        """route -> (provider id, model)."""
        return {name: (t.provider, t.model) for name, t in self.llm_routes.items()}

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:

        # Deliberately exclude environment and dotenv sources here.
        # All non-secret configuration comes exclusively from YAML.
        return (
            init_settings,
            # deep_merge: a key saved in overrides.yaml replaces only that key, not its whole section
            YamlConfigSettingsSource(settings_cls, deep_merge=True),
        )

    def model_post_init(self, context: Any) -> None:
        super().model_post_init(context)

        self.memory.knowledge_graph.uri = self.secrets.neo4j_url
        self.memory.knowledge_graph.username = self.secrets.neo4j_username
        self.memory.knowledge_graph.password = self.secrets.neo4j_password

        # The database password lives in .env only: add it to a server database URL that has none.
        if self.secrets.database_password and not self.database.url.startswith("sqlite"):
            from sqlalchemy.engine import make_url

            u = make_url(self.database.url)
            if u.password is None:
                self.database.url = u.set(password=self.secrets.database_password).render_as_string(hide_password=False)

        # AIRouter speech uses the same gateway: reuse an airouter LLM provider's key unless a voice-specific one is set.
        air_key = self.llm_key_for_kind(LLMProviderName.AIROUTER)
        if air_key:
            for engine in (self.voice.speech_to_text.airouter, self.voice.text_to_speech.airouter):
                if engine.api_key is None:
                    engine.api_key = air_key
