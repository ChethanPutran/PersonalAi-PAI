"""LLMRouter: picks the provider and model for each call (by route), applies the usage limit and tracing."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import Any

from loguru import logger

from pai.common.enums.llm import LLMModel, LLMProviderName, LLMRouteName, ReasoningEffort
from pai.config.models.llm import LLMContextConfig, LLMProviderConfig, ModelPrice
from pai_trace.tracer import current_span_id, current_trace_id, get_tracer

from .breakdown import current_breakdown, role_breakdown
from .context_window import ContextGuard, PromptTooLarge
from .cost import CostTracker, PriceBook, compute_cost, current_route, current_user
from .models import (
    LLMMessage,
    LLMRequest,
    LLMResponse,
    LLMStreamChunk,
)
from .provider import LLMConfigurationError, LLMProvider, LLMProviderError, create_provider
from .route_health import RouteHealth
from .text_budget import ReadingPace, chars_within

# The route catalogue (design PAI-LLM-011). A catalogue route the router was not given (a router built in a test, or the
# old single-provider constructor) uses the default route; any other unknown name is an error.
WELL_KNOWN_ROUTES = frozenset(str(r) for r in LLMRouteName)


class LLMProviderBuildError(LLMConfigurationError):
    """A provider that a route uses could not be built (most often: its key variable is not set)."""


def config_router_inputs(config: Any) -> dict[str, Any]:
    """`providers`, `routes` and `key_envs` for ``LLMRouter(...)`` / ``reconfigure_from(...)`` from a loaded ``Config``."""
    return {
        "providers": config.llm_provider_configs(),
        "routes": config.llm_route_targets(),
        "key_envs": {pid: entry.key_env(pid) for pid, entry in config.llm_providers.items()},
    }


def config_route_models(config: Any) -> tuple[dict[str, str], dict[str, str]]:
    """(route -> model, route -> provider kind) for the model-registry checks and the admin "Models & prices" view."""
    models = {name: t.model for name, t in config.llm_routes.items()}
    kinds = {name: str(config.llm_providers[t.provider].kind) for name, t in config.llm_routes.items()}
    return models, kinds


def _as_model(model: str | LLMModel | None) -> LLMModel | None:
    """Route/caller models arrive as plain strings (config); providers expect LLMModel."""
    if model is None or isinstance(model, LLMModel):
        return model
    return LLMModel(model) if str(model).strip() else None


@contextlib.contextmanager
def _route_scope(route: str | None, request: LLMRequest | None = None) -> Iterator[None]:
    """Tag every LLM call made inside with its route (usage per role) and with the request's prompt
    breakdown (usage per prompt part). A request without an explicit breakdown is split by message role."""
    token = current_route.set(route or "default")
    parts = None
    if request is not None:
        parts = request.breakdown or role_breakdown(request.messages)
    btoken = current_breakdown.set(parts)
    try:
        yield
    finally:
        try:
            current_route.reset(token)
        except ValueError:  # reset from a different context (async generator resumed elsewhere)
            current_route.set(None)
        try:
            current_breakdown.reset(btoken)
        except ValueError:
            current_breakdown.set(None)


def _usage_attrs(span: Any, response: Any) -> None:
    """Tokens and cost on the router span, so a trace shows what each request used and cost."""
    u = getattr(response, "usage", None)
    if u is None:
        return
    span.set_attribute("prompt_tokens", u.prompt_tokens)
    span.set_attribute("completion_tokens", u.completion_tokens)
    span.set_attribute("total_tokens", u.total_tokens)
    if u.cost_usd is not None:
        span.set_attribute("cost_usd", round(u.cost_usd, 8))
        span.set_attribute("cost_source", u.cost_source)


_DEFAULT_OUTPUT_TOKENS = 4096  # output cap assumed for the reserve when a request sets no max_tokens


@dataclass
class ModelRoute:
    """
    Defines which provider/model should handle a request.
    """

    provider: str
    model: str | None = None


def _limited_call(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """Usage limit with a held reserve for a coroutine method of LLMRouter."""

    @functools.wraps(fn)
    async def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        user, held = await self._reserve_usage(self._worst_case_cost(args, kwargs))
        try:
            return await fn(self, *args, **kwargs)
        finally:
            self._release_usage(user, held)

    return wrapper


def _limited_stream(fn: Callable[..., Any]) -> Callable[..., AsyncIterator[Any]]:
    """Same for an async generator: the reserve is held until the stream ends or is closed."""

    @functools.wraps(fn)
    async def wrapper(self: Any, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        user, held = await self._reserve_usage(self._worst_case_cost(args, kwargs))
        try:
            async with contextlib.aclosing(fn(self, *args, **kwargs)) as chunks:
                async for chunk in chunks:
                    yield chunk
        finally:
            self._release_usage(user, held)

    return wrapper


class LLMRouter:
    """
    Central LLM routing layer for PAI.

    Responsibilities:
        - Manage configured providers
        - Select providers/models
        - Provide a common generation interface
        - Allow different agents to request different models
    """

    def __init__(
        self,
        default_config: LLMProviderConfig | None = None,
        *,
        providers: dict[str, LLMProviderConfig] | None = None,
        routes: dict[str, tuple[str, str]] | None = None,
        key_envs: dict[str, str] | None = None,
        pricing: dict[str, ModelPrice] | None = None,
        cost_tracker: CostTracker | None = None,
    ) -> None:
        """Two ways to build one: ``providers`` (id -> config) + ``routes`` (route -> (provider id, model)), the
        configured form (``llm_providers`` / ``llm_routes``); or the old ``default_config`` (one provider whose id is its
        kind, every route on its model)."""
        # Token/cost accounting shared by every provider this router creates (see pai.llm.cost).
        self.pricing: dict[str, ModelPrice] = dict(pricing or {})
        self.cost_tracker = cost_tracker
        # Per-account usage limit (pai.llm.limits.UsageGuard); set by the app. None = no limits enforced.
        self.usage_guard: Any | None = None
        self._reasoning: dict[str, str] = {}
        self._reasoning_support: dict[str, tuple[str, ...]] = {}
        # Providers that answered HTTP 400 to a JSON schema: not asked again in this process.
        self._schema_refused: set[str] = set()
        # Token budget (pai.llm.context_window): prompt + output must fit the model's window. No window known = no check.
        self.context = ContextGuard()
        # Outcome of each route's recent calls, for the llm_route_failing admin alert (pai.llm.route_health).
        self.route_health = RouteHealth()
        self._pace = ReadingPace()
        self._text_seconds = LLMContextConfig().text_seconds
        self._providers: dict[str, LLMProvider]
        self._kinds: dict[str, str]
        self._routes: dict[str, ModelRoute]
        if providers is not None:
            built, kinds, table, default = self._build(providers, routes or {}, key_envs or {})
            self._providers, self._kinds, self._routes, self.default_route = built, kinds, table, default
            logger.info(
                "Initializing LLMRouter with providers {} and {} route(s)", sorted(self._providers), len(self._routes)
            )
            return
        if default_config is None:
            raise LLMConfigurationError("LLMRouter needs `providers` + `routes` (llm_providers / llm_routes)")
        # The old single-provider form: the provider's id is its kind and every route uses its model.
        logger.info(
            "Initializing LLMRouter with default provider '{}' and model '{}'",
            default_config.provider,
            default_config.model_name,
        )
        self.default_route = ModelRoute(provider=default_config.provider, model=default_config.model_name)
        self._providers = {self.default_route.provider: self._create(default_config)}
        self._kinds = {self.default_route.provider: str(default_config.provider)}
        self._routes = {}

    def _build(
        self,
        providers: dict[str, LLMProviderConfig],
        routes: dict[str, tuple[str, str]],
        key_envs: dict[str, str],
    ) -> tuple[dict[str, LLMProvider], dict[str, str], dict[str, ModelRoute], ModelRoute]:
        """Build every provider and the route table WITHOUT touching the live router (so a reload can fail cleanly).

        A provider no route uses is skipped when it cannot be built (a hosted provider whose key is not set must not block
        a local-only setup); one a route uses raises ``LLMProviderBuildError`` naming the provider and its key variable."""
        used = {pid for pid, _ in routes.values()}
        unknown = sorted(used - set(providers))
        if unknown:
            raise LLMProviderBuildError(f"llm_routes name provider(s) that are not configured: {', '.join(unknown)}")
        built: dict[str, LLMProvider] = {}
        for pid, cfg in providers.items():
            try:
                built[pid] = self._create(cfg)
            except LLMConfigurationError as exc:
                hint = f" (set {key_envs[pid]} in .env)" if pid in key_envs and not cfg.api_key else ""
                if pid in used:
                    raise LLMProviderBuildError(f"llm_providers.{pid}: {exc}{hint}") from exc
                logger.warning("LLM provider '{}' is not used by any route and could not be built: {}{}", pid, exc, hint)
        kinds = {pid: str(providers[pid].provider) for pid in built}
        table = {name: ModelRoute(provider=pid, model=_as_model(model)) for name, (pid, model) in routes.items()}
        default = table.get(str(LLMRouteName.DEFAULT)) or next(iter(table.values()), None)
        if default is None:
            raise LLMProviderBuildError("llm_routes is empty: at least the 'default' route is needed")
        return built, kinds, table, default

    def kind_of(self, provider_id: str) -> str:
        """The provider KIND (openai, airouter, local ...) behind a provider id; kind-specific request fields depend on it."""
        # A router built without __init__ (unit tests of the helpers) has no table: an id is then its own kind.
        kinds: dict[str, str] = getattr(self, "_kinds", {})
        return kinds.get(provider_id, provider_id)

    def set_context(self, cfg: Any, registry_windows: dict[str, int] | None = None) -> None:
        self.context.configure(cfg, registry_windows)
        self._text_seconds = float(getattr(cfg, "text_seconds", self._text_seconds))

    def _measured(self, provider: str, request: LLMRequest) -> contextlib.AbstractContextManager[None]:
        """Notes how fast the model gets through a prompt. A router built without a pace (a test double) notes nothing."""
        pace: ReadingPace | None = getattr(self, "_pace", None)
        if pace is None:
            return contextlib.nullcontext()
        return pace.measured(provider, self._model_name(request), sum(len(m.content or "") for m in request.messages))

    def text_limit(self, route: LLMRouteName) -> int:
        """How many characters of a text one call on ``route`` may read: what fits the model and the time for it."""
        target = self.resolve_route(route)
        model = str(getattr(target.model, "value", target.model) or "")
        return chars_within(
            self._text_seconds, window=self.context.window_for(model), pace=self._pace.of(target.provider, model)
        )

    def _model_name(self, request: LLMRequest) -> str:
        return str(getattr(request.model, "value", request.model) or "")

    def _check_context(self, request: LLMRequest, route: str | None) -> dict[str, Any]:
        """Clamp max_tokens to what fits after the prompt, or raise PromptTooLarge. Returns trace attributes."""
        _, attrs = self.context.check(
            route or "default",
            self._model_name(request),
            request.messages,
            request.max_tokens,
            min_output=request.min_output_tokens,
        )
        clamp = attrs.pop("clamp_to", None)
        if clamp is not None and self.context.enforce:
            request.max_tokens = max(1, int(clamp))
        elif clamp is not None:
            attrs["ctx_result"] = "would_clamp"
        return attrs

    def _after_response(self, request: LLMRequest, response: LLMResponse, attrs: dict[str, Any]) -> None:
        """Calibrate the estimate from the provider's count; say WHY a 'length' stop happened."""
        usage = getattr(response, "usage", None)
        model = self._model_name(request)
        if usage is not None and attrs.get("ctx_prompt_est"):
            self.context.record_usage(model, attrs["ctx_prompt_est"], usage.prompt_tokens)
        if response.finish_reason == "length":
            window = self.context.window_for(model)
            why = self.context.classify_length(
                window, getattr(usage, "prompt_tokens", None), getattr(usage, "completion_tokens", None)
            )
            response.metadata["truncation"] = why
            attrs["ctx_result"] = why

    # ------------------------------------------------------------------
    # Reasoning effort (per role)
    # ------------------------------------------------------------------
    # airouter-style gateways take `reasoning_effort` on /chat/completions, and only for models whose models.yaml entry
    # lists the value (the gateway answers HTTP 400 to a value a model does not take). A local server (vLLM) has no
    # graded levels, only the chat-template switch `enable_thinking`: any level but "none" turns thinking on.
    _REASONING_PROVIDERS = frozenset({LLMProviderName.AIROUTER.value})
    _THINKING_SWITCH_PROVIDERS = frozenset({LLMProviderName.LOCAL.value})

    # Providers known to take a JSON Schema as `response_format` (vLLM serves it for Local). Others get no constraint.
    _STRUCTURED_OUTPUT_PROVIDERS = frozenset({LLMProviderName.LOCAL.value})
    _SCHEMA_REFUSAL_WORDS = ("response_format", "json_schema", "guided", "schema", "grammar")

    def _apply_constraint(self, request: LLMRequest, provider: str) -> bool:
        """Turn `request.json_schema` into the provider's wire parameter. True when one was added (so a refusal can be
        undone). A caller's own `response_format` in `extra` wins; an unknown provider, or one that already refused
        a schema in this process, gets none."""
        if (
            not request.json_schema
            or self.kind_of(provider) not in self._STRUCTURED_OUTPUT_PROVIDERS
            or provider in self._schema_refused
            or "response_format" in (request.extra or {})
        ):
            return False
        request.extra = {
            **(request.extra or {}),
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "constrained", "schema": request.json_schema},
            },
        }
        return True

    def _refused_schema(self, exc: Exception) -> bool:
        text = str(exc).lower()
        return "http 400" in text and any(w in text for w in self._SCHEMA_REFUSAL_WORDS)

    def set_reasoning(
        self, effort_by_role: dict[str, str] | None, supported: dict[str, tuple[str, ...]] | None = None
    ) -> None:
        self._reasoning = {str(r): str(e) for r, e in (effort_by_role or {}).items() if e}
        self._reasoning_support = {str(m): tuple(v) for m, v in (supported or {}).items()}

    def _apply_reasoning(self, request: LLMRequest, route: str | None, provider: str) -> None:
        """Add the role's reasoning level unless the caller already chose one or the provider/model can't take it.

        ``planner`` thinks and ``chat`` does not by default (config ``llm_reasoning``); a role with no entry is left
        to the model (local: the provider's ``thinking``). A level the model does not take becomes the closest one it
        does (``ReasoningEffort.closest_accepted``). A value the caller put in ``request.extra`` wins.
        """
        effort = self._reasoning.get(route or "")
        if not effort:
            return
        extra = request.extra or {}
        kind = self.kind_of(provider)
        if kind in self._REASONING_PROVIDERS:
            model = str(getattr(request.model, "value", request.model) or "")
            level = ReasoningEffort.closest_accepted(effort, self._reasoning_support.get(model, ()))
            if "reasoning_effort" not in extra and level is not None:
                request.extra = {**extra, "reasoning_effort": level.value}
        elif kind in self._THINKING_SWITCH_PROVIDERS and "chat_template_kwargs" not in extra:
            request.extra = {**extra, "chat_template_kwargs": {"enable_thinking": effort != ReasoningEffort.NONE}}

    # ------------------------------------------------------------------
    # Provider management
    # ------------------------------------------------------------------

    def register_provider(self, config: LLMProviderConfig) -> LLMProvider:
        tracer = get_tracer()
        with tracer.span(
            "router.register_provider",
            provider=config.provider,
            model=config.model_name,
        ):
            llm = self._create(config)
            self._providers[config.provider] = llm
            self._kinds[str(config.provider)] = str(config.provider)
            return llm

    def _create(self, config: LLMProviderConfig) -> LLMProvider:
        """Build a provider and hand it the price book and the shared cost tracker."""
        provider = create_provider(config)
        default = None
        cin, cout = config.cost_per_million_input, config.cost_per_million_output
        if cin is not None or cout is not None:
            default = ModelPrice(input_per_million=cin or 0.0, output_per_million=cout or 0.0)
        provider.price_book = PriceBook(self.pricing, default)
        provider.cost_tracker = self.cost_tracker
        return provider

    def reconfigure(
        self,
        default_config: LLMProviderConfig,
        *,
        routes: dict[str, str] | None = None,
        pricing: dict[str, ModelPrice] | None = None,
        close_after_seconds: float = 60.0,
        reasoning: dict[str, str] | None = None,
        reasoning_support: dict[str, tuple[str, ...]] | None = None,
        context: Any = None,
        context_windows: dict[str, int] | None = None,
    ) -> None:
        """Apply a new provider/model/routes/prices to the RUNNING router (settings reload).

        Everything that can fail (building the provider needs its API key) happens before anything is swapped, so a bad
        configuration leaves the router exactly as it was. Requests already running keep the old provider; its HTTP
        client is closed after a grace period."""
        new_pricing = dict(pricing if pricing is not None else self.pricing)
        self.pricing = new_pricing
        provider = self._create(default_config)  # may raise: nothing has been changed yet
        old = list(self._providers.values())
        default_model = default_config.model_name if default_config.model_name else self.default_route.model
        self._providers = {default_config.provider: provider}
        self._kinds = {str(default_config.provider): str(default_config.provider)}
        self.default_route = ModelRoute(provider=default_config.provider, model=default_model)
        self._routes = {}
        for role, model in (routes or {}).items():
            self.register_route(role, default_config.provider, model)
        self.set_reasoning(reasoning, reasoning_support)
        if context is not None:
            self.set_context(context, context_windows)
        logger.info(
            "LLMRouter reconfigured: provider '{}' model '{}', routes {}",
            default_config.provider,
            default_model,
            sorted(self._routes),
        )
        self._close_later(old, close_after_seconds)

    def reconfigure_from(
        self,
        providers: dict[str, LLMProviderConfig],
        routes: dict[str, tuple[str, str]],
        *,
        key_envs: dict[str, str] | None = None,
        pricing: dict[str, ModelPrice] | None = None,
        close_after_seconds: float = 60.0,
        reasoning: dict[str, str] | None = None,
        reasoning_support: dict[str, tuple[str, ...]] | None = None,
        context: Any = None,
        context_windows: dict[str, int] | None = None,
    ) -> None:
        """Apply new ``llm_providers`` / ``llm_routes`` to the RUNNING router. Every provider is built first; any error
        (a used provider without its key) raises before anything is swapped, so the router stays as it was."""
        old_pricing = self.pricing
        self.pricing = dict(pricing if pricing is not None else self.pricing)
        try:
            built, kinds, table, default = self._build(providers, routes, key_envs or {})
        except Exception:
            self.pricing = old_pricing
            raise
        old = list(self._providers.values())
        self._providers, self._kinds, self._routes, self.default_route = built, kinds, table, default
        self._schema_refused = set()
        self.set_reasoning(reasoning, reasoning_support)
        if context is not None:
            self.set_context(context, context_windows)
        logger.info("LLMRouter reconfigured: providers {}, {} route(s)", sorted(built), len(table))
        self._close_later(old, close_after_seconds)

    def _close_later(self, providers: list[LLMProvider], after_seconds: float) -> None:
        """Requests already running keep the old provider objects: close their HTTP clients after a grace period."""
        if not providers:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # no loop (a test): nothing to schedule
            return
        for p in providers:

            def _close(p: LLMProvider = p) -> asyncio.Future[None]:
                return asyncio.ensure_future(p.aclose())

            loop.call_later(after_seconds, _close)

    def route_table(self) -> dict[str, tuple[str, str]]:
        """route -> (provider id, model) as the router runs it now."""
        return {name: (r.provider, str(r.model or "")) for name, r in self._routes.items()}

    def get_provider(self, name: str) -> LLMProvider:
        if name not in self._providers:
            raise ValueError(f"Provider '{name}' is not registered.")
        return self._providers[name]

    def remove_provider(self, name: str) -> None:
        self._providers.pop(name, None)

    # ------------------------------------------------------------------
    # Routing
    # ------------------------------------------------------------------

    def register_route(
        self,
        route_name: str,
        provider: str,
        model: str | None = None,
    ) -> None:
        if provider not in self._providers:
            raise ValueError(f"Provider '{provider}' is not registered.")
        self._routes[route_name] = ModelRoute(provider=provider, model=_as_model(model))

    def current_routes(self) -> dict[str, tuple[str, str]]:
        """Every configured route -> (provider id, model): what a call on it uses right now."""
        table = {name: (r.provider, str(r.model or "")) for name, r in self._routes.items()}
        table.setdefault(str(LLMRouteName.DEFAULT), (self.default_route.provider, str(self.default_route.model or "")))
        return table

    def _record_outcome(self, route: str | None, provider: str, model: str, exc: BaseException | None) -> None:
        """Note a call's outcome for its route. Only provider failures count: a prompt too large for the window, a
        user over their limit or a caller that went away is not the model's fault."""
        health: RouteHealth | None = getattr(self, "route_health", None)  # never let the record break a call
        if health is None:
            return
        name = route or str(LLMRouteName.DEFAULT)
        if exc is None:
            health.succeeded(name, provider, model)
        elif isinstance(exc, LLMProviderError) and not isinstance(exc, PromptTooLarge):
            health.failed(name, provider, model, f"{type(exc).__name__}: {exc}")

    def resolve_route(self, route: str | None = None) -> ModelRoute:
        if route is None:
            route = str(LLMRouteName.DEFAULT)
        if route not in self._routes:
            if route in WELL_KNOWN_ROUTES:
                return self.default_route
            raise ValueError(f"Unknown LLM route '{route}'.")
        return self._routes[route]

    async def aclose(self) -> None:
        """Close every provider's HTTP/SDK client."""
        for name, provider in list(self._providers.items()):
            try:
                await provider.aclose()
            except Exception as exc:  # noqa: BLE001 - one failing provider must not stop the others closing
                logger.warning("LLM provider {} did not close cleanly: {}", name, exc)

    # ------------------------------------------------------------------
    # Streaming
    # ------------------------------------------------------------------
    def _worst_case_cost(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> float | None:
        """Most this call can cost: estimated prompt tokens x input price + ``max_tokens`` x output price.

        ``None`` (the guard then holds its fixed reserve) when the model has no price or the request cannot be read.
        The prompt is over-estimated (3 characters per token) so the hold is on the safe side."""
        try:
            first = args[0] if args else kwargs.get("request") or kwargs.get("messages")
            messages: list[LLMMessage]
            if isinstance(first, LLMRequest):
                messages, max_tokens, model = first.messages, first.max_tokens, first.model
            else:
                messages, max_tokens, model = list(first or []), kwargs.get("max_tokens", 1000), _as_model(kwargs.get("model"))
            selected = self.resolve_route(kwargs.get("route"))
            price = getattr(self.get_provider(selected.provider), "price_book", None)
            price = price.price_for(model or selected.model) if price is not None else None
            if price is None:
                return None
            prompt_tokens = sum(len(str(getattr(m, "content", "") or "")) for m in messages) // 3 + 1
            return compute_cost(prompt_tokens, max_tokens or _DEFAULT_OUTPUT_TOKENS, price)
        except (AttributeError, TypeError, KeyError, ValueError):
            return None

    async def _reserve_usage(self, worst_case_usd: float | None = None) -> tuple[str | None, float]:
        """Refuse the call if the user it is for has used up their limit, else hold a reserve until it ends
        (system work has no user: not limited)."""
        user = current_user.get()
        if user and self.usage_guard is not None:
            return user, await self.usage_guard.reserve(user, worst_case_usd)
        return None, 0.0

    def _release_usage(self, user: str | None, held: float) -> None:
        if user and held and self.usage_guard is not None:
            self.usage_guard.release(user, held)

    @_limited_stream
    async def stream_request(
        self,
        request: LLMRequest,
        *,
        route: str | None = None,
    ) -> AsyncIterator[LLMStreamChunk]:
        """Stream a pre-built LLMRequest (same routing rules as ``generate_request``)."""
        selected_route = self.resolve_route(route)
        provider = self.get_provider(selected_route.provider)
        if not request.model:
            request.model = selected_route.model
        self._apply_reasoning(request, route, selected_route.provider)
        ctx_attrs = self._check_context(request, route)
        # The span is recorded when the stream ends (record_span), not held open with `with`: a context-managed span would stay
        # set across every `yield` into the consumer's context. It names the trace and parent captured NOW.
        trace_id, parent_id = current_trace_id(), current_span_id()
        started, first_at = time.time(), None
        chunk_count, chars, usage, error, finish = 0, 0, None, None, None
        try:
            # aclosing: if the consumer stops early (barge-in, client gone) the upstream
            # connection is closed immediately instead of waiting for garbage collection.
            async with contextlib.aclosing(provider.stream(request)) as chunks:
                while True:
                    # The route tag is set only while the provider's code runs (each step), never held
                    # across a yield into the consumer's context.
                    with _route_scope(route, request):
                        try:
                            chunk = await chunks.__anext__()
                        except StopAsyncIteration:
                            break
                    if first_at is None and (chunk.delta or chunk.finish_reason):
                        first_at = time.time()
                    chunk_count += 1
                    chars += len(chunk.delta or "")
                    usage = chunk.usage or usage
                    finish = chunk.finish_reason or finish
                    yield chunk
        except BaseException as exc:  # includes GeneratorExit/CancelledError: the consumer left early
            error = (
                f"{type(exc).__name__}: {exc}" if not isinstance(exc, (GeneratorExit, asyncio.CancelledError)) else None
            )
            finish = finish or ("cancelled" if error is None else None)
            if error is not None:
                self._record_outcome(route, selected_route.provider, str(request.model), exc)
            raise
        else:
            self._record_outcome(route, selected_route.provider, str(request.model), None)
        finally:
            if trace_id:
                end = time.time()
                attrs = {
                    **ctx_attrs,
                    "route": route or "default",
                    "provider": selected_route.provider,
                    "provider_kind": self.kind_of(selected_route.provider),
                    "model": request.model,
                    "message_count": len(request.messages),
                    "chunk_count": chunk_count,
                    "response_chars": chars,
                    "duration_ms": round((end - started) * 1000, 1),
                    "finish_reason": finish,
                }
                if first_at is not None:
                    attrs["first_token_ms"] = round((first_at - started) * 1000, 1)
                if usage is not None:
                    attrs.update(
                        prompt_tokens=usage.prompt_tokens,
                        completion_tokens=usage.completion_tokens,
                        total_tokens=usage.total_tokens,
                    )
                    if usage.cost_usd is not None:
                        attrs.update(cost_usd=round(usage.cost_usd, 8), cost_source=usage.cost_source)
                get_tracer().record_span(
                    trace_id,
                    "router.stream_request",
                    start=started,
                    end=end,
                    attributes=attrs,
                    error=error,
                    parent_span_id=parent_id or "root",
                )

    # ------------------------------------------------------------------
    # Generation
    # ------------------------------------------------------------------
    @_limited_call
    async def generate_request(
        self,
        request: LLMRequest,
        *,
        route: str | None = None,
    ) -> LLMResponse:
        """Generate from a pre-built LLMRequest.

        Preserves the caller's `model`, `temperature`, `max_tokens`, and
        `extra` fields verbatim — unlike `generate()`, which overrides them
        with its own keyword arguments. Use this when the caller has already
        assembled an LLMRequest and doesn't want the router's defaults
        applied on top.
        """
        tracer = get_tracer()
        selected_route = self.resolve_route(route)
        provider = self.get_provider(selected_route.provider)
        # Only override the model if the request didn't specify one, so a
        # route-level default doesn't clobber an explicit per-request choice.
        if not request.model:
            request.model = selected_route.model
        self._apply_reasoning(request, route, selected_route.provider)
        constrained = self._apply_constraint(request, selected_route.provider)

        async with tracer.span(
            "router.generate_request",
            route=route or "default",
            provider=selected_route.provider,
            provider_kind=self.kind_of(selected_route.provider),
            model=request.model,
            message_count=len(request.messages),
        ) as span:
            ctx_attrs: dict[str, Any] = {}
            try:
                ctx_attrs = self._check_context(request, route)  # may raise PromptTooLarge
            except PromptTooLarge as exc:
                span.set_error(f"PromptTooLarge: {exc}")
                raise
            for k, v in ctx_attrs.items():
                span.set_attribute(k, v)
            t0 = time.perf_counter()
            try:
                span.set_attribute("schema_constrained", constrained)
                with _route_scope(route, request), self._measured(selected_route.provider, request):
                    try:
                        response = await provider.generate(request)
                    except Exception as exc:
                        if not (constrained and self._refused_schema(exc)):
                            raise
                        # The server does not take a schema: remember it, ask again without, never fail for it.
                        logger.warning("{} refused a JSON schema ({}); retrying without", selected_route.provider, exc)
                        self._schema_refused.add(selected_route.provider)
                        request.extra = {k: v for k, v in request.extra.items() if k != "response_format"}
                        span.set_attribute("schema_constrained", False)
                        span.set_attribute("schema_refused", True)
                        response = await provider.generate(request)
                self._after_response(request, response, ctx_attrs)
                if "ctx_result" in ctx_attrs:
                    span.set_attribute("ctx_result", ctx_attrs["ctx_result"])
                span.set_attribute(
                    "duration_ms",
                    round((time.perf_counter() - t0) * 1000, 1),
                )
                span.set_attribute("response_length", len(response.content))
                _usage_attrs(span, response)
                self._record_outcome(route, selected_route.provider, str(request.model), None)
                return response
            except Exception as exc:
                span.set_error(f"{type(exc).__name__}: {exc}")
                self._record_outcome(route, selected_route.provider, str(request.model), exc)
                raise

    @_limited_call
    async def generate(
        self,
        messages: list[LLMMessage],
        *,
        route: str | None = None,
        model: str | None = None,
        temperature: float = 0.7,
        max_tokens: int | None = 1000,
        **extra: Any,
    ) -> LLMResponse:
        tracer = get_tracer()

        selected_route = self.resolve_route(route)
        provider = self.get_provider(selected_route.provider)
        selected_model = _as_model(model) or selected_route.model

        async with tracer.span(
            "router.generate",
            route=route or "default",
            provider=selected_route.provider,
            provider_kind=self.kind_of(selected_route.provider),
            model=selected_model,
            message_count=len(messages),
        ) as span:
            # Optional: set message_count after entering the span so a type
            # bug in the caller produces a traceback pointing at *that* line
            # instead of at the span's kwarg evaluation.
            span.set_attribute("message_count", len(messages))

            span.set_attribute(
                "prompt_length",
                sum(len(m.content) for m in messages),
            )

            request = LLMRequest(
                messages=messages,
                model=selected_model,
                temperature=temperature,
                max_tokens=max_tokens,
                provider=selected_route.provider,
                extra=extra,
            )
            self._apply_reasoning(request, route, selected_route.provider)
            ctx_attrs = self._check_context(request, route)
            for k, v in ctx_attrs.items():
                span.set_attribute(k, v)

            t0 = time.perf_counter()
            try:
                with _route_scope(route, request):
                    response = await provider.generate(request)
                self._after_response(request, response, ctx_attrs)
                if "ctx_result" in ctx_attrs:
                    span.set_attribute("ctx_result", ctx_attrs["ctx_result"])
                duration_ms = (time.perf_counter() - t0) * 1000
                span.set_attribute("duration_ms", round(duration_ms, 1))
                span.set_attribute("response_length", len(response.content))
                _usage_attrs(span, response)
                self._record_outcome(route, selected_route.provider, str(selected_model), None)
                return response
            except Exception as exc:
                span.set_error(f"{type(exc).__name__}: {exc}")
                self._record_outcome(route, selected_route.provider, str(selected_model), exc)
                raise

    async def complete(
        self,
        prompt: str,
        *,
        route: str | None = None,
        model: str | None = None,
        system_prompt: str | None = None,
        temperature: float = 0.7,
        max_tokens: int | None = 1000,
        **extra: Any,
    ) -> str:
        tracer = get_tracer()
        async with tracer.span(
            "router.complete",
            route=route or "default",
            prompt_length=len(prompt),
        ) as span:
            messages = []
            if system_prompt:
                messages.append(LLMMessage(role="system", content=system_prompt))
            messages.append(LLMMessage(role="user", content=prompt))

            response = await self.generate(
                messages,
                route=route,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                **extra,
            )
            span.set_attribute("response_length", len(response.content))
            return response.content

    # ------------------------------------------------------------------
    # Health
    # ------------------------------------------------------------------

    async def health_check(
        self,
        provider: str | None = None,
    ) -> dict[str, bool]:
        tracer = get_tracer()
        async with tracer.span(
            "router.health_check",
            provider=provider or "all",
        ) as span:
            if provider:
                result = {provider: await self.get_provider(provider).health_check()}
            else:
                result = {}
                for name, instance in self._providers.items():
                    result[name] = await instance.health_check()
            span.set_attribute("results", result)
            return result
