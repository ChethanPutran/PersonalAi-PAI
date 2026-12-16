"""Root settings model: config.yaml, the admin's overrides.yaml and environment variables merged into one validated
:class:`Config`. Secrets (API keys, passwords, JWT secret) live in :class:`SecretSettings` and come from ``.env`` only.
"""

from typing import Any

from pydantic import Field, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

from pai.config.models.admin import AdminConfig
from pai.config.models.app import APIConfig, AppConfig, SeverConfig
from pai.config.models.appearance import AppearanceConfig
from pai.config.models.channels import ChannelsConfig
from pai.config.models.context import ContextConfig
from pai.config.models.database import DatabaseConfig
from pai.config.models.devices import DeviceConfig
from pai.config.models.event_bus import EventBusConfig
from pai.config.models.executor import ExecutorConfig
from pai.config.models.features import FeatureFlagsConfig
from pai.config.models.generation import GenerationConfig
from pai.config.models.llm import LLMContextConfig, LLMCostConfig, LLMProviderConfig, LLMReasoningConfig, ModelPrice
from pai.config.models.logging import LoggingConfig
from pai.config.models.managed_servers import ManagedServersConfig
from pai.config.models.maps import MapsConfig
from pai.config.models.memory import MemoryConfig
from pai.config.models.ocr import OcrConfig
from pai.config.models.orchestration import OrchestratorConfig
from pai.config.models.plugin import PluginConfig
from pai.config.models.prompts import PromptsConfig
from pai.config.models.redis import RedisConfig
from pai.config.models.resources import ResourceMonitorConfig
from pai.config.models.scheduler import SchedulerConfig
from pai.config.models.security import SecurityConfig
from pai.config.models.storage import StorageConfig
from pai.config.models.task_events import TaskEventsConfig
from pai.config.models.tasks import TaskConfig
from pai.config.models.tracing import TracingConfig
from pai.config.models.update import UpdateConfig
from pai.config.models.voice import VoiceConfig
from pai.config.models.watch import WatchConfig
from pai.config.models.web_search import NotesConfig, WebSearchConfig
from pai.config.paths import CONFIG_FILES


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
    llm_provider: LLMProviderConfig
    # Per-role model overrides on the same provider, e.g. {planner: <model>, chat: <model>, agent: <model>}.
    # A role left out uses llm_provider.model.
    llm_routes: dict[str, str] = Field(default_factory=dict)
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

            bad = unknown_keys(data, cls)
            if bad:
                raise ValueError(f"unknown setting(s) in the configuration: {format_unknown(bad)}")
        return data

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

        self.llm_provider.api_key = self.secrets.llm_api_key
        # AIRouter speech uses the same gateway: reuse the LLM key unless a voice-specific one is set.
        if self.llm_provider.provider.value == "airouter" and self.secrets.llm_api_key:
            for engine in (self.voice.speech_to_text.airouter, self.voice.text_to_speech.airouter):
                if engine.api_key is None:
                    engine.api_key = self.secrets.llm_api_key
