"""The security manager: wires authorization, consent, risk, audit and tokens and gates every task run."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Collection, Mapping
from typing import TYPE_CHECKING, Any, Protocol

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from pai.common.enums.integrations import SERVER_TARGET
from pai.common.enums.permission import (
    ConsentScope,
    Origin,
    PermissionAction,
    PermissionResource,
    PrincipalType,
    RiskLevel,
)
from pai.common.manager import Manager
from pai.files import DeviceFolders, KnownFolders, PathProblem, PathResolution, ResolvedPath, resolve_path
from pai.plugins.manifest import PluginManifest
from pai.plugins.policies import ADMIN_ASKS_KEY, ASK_EACH_USE_REASON, PluginPolicyService
from pai.security.authorization.context import AuthorizationContext, ManifestFacts, ScopeContext
from pai.security.authorization.decision import AuthorizationDecision, DecisionEffect
from pai.security.authorization.enforcement import enforce
from pai.security.authorization.request import Actor, AuthorizationRequest, ResourceRef
from pai.security.permissions.requirement import PermissionRequirement
from pai.security.remote_access import remote_access_denial
from pai.security.risk.pre_approval import admin_pre_approval_covers
from pai.storage.repositories.device import DeviceRepository
from pai.storage.repositories.plugin import UserPluginRepository
from pai_bus import EventBus
from pai_trace.tracer import get_tracer

from .audit.logger import AuditLogger
from .audit.models import AuditEventType
from .audit.repository import InMemoryAuditRepository
from .authorization.manager import AuthorizationManager
from .consent import limits
from .consent.binding import (
    BindingMode,
    ParamBinding,
    binding_allowed,
    default_binding_for,
    preview_parameters,
    required_keys,
)
from .consent.manager import ConsentManager
from .consent.models import (
    ConfirmationInfo,
    ConsentError,
    ConsentGrant,
    GrantRequest,
    ParamPreview,
    PreflightDecision,
    PreflightResult,
)
from .consent.repository import InMemoryConsentRepository, SqlConsentGrantRepository
from .permissions.registry import PermissionRegistry
from .permissions.validator import PermissionValidator
from .policies.builtin.approval_policy import ApprovalPolicy
from .policies.combining import PolicyCombiner
from .policies.evaluator import PolicyEvaluator
from .policies.repository import PolicyRepository
from .risk.classifier import RiskClassifier
from .risk.registry import RiskRegistry
from .scopes.evaluator import ScopeEvaluator
from .scopes.filesystem import PATH_KEYS, device_home_from, known_folders_from, request_paths
from .tokens.issuer import TokenIssuer
from .tokens.validator import TokenValidator

if TYPE_CHECKING:
    from pai.tasks.models import Task

_ANY_BINDING = ParamBinding(mode=BindingMode.ANY)


def always_approve_from_config(authz_config: Any = None) -> frozenset[tuple[str, str]]:
    """Actions whose approval can never be remembered, per ``security.authorization.input_grant_scope``."""
    scope = getattr(authz_config, "input_grant_scope", "once") if authz_config is not None else "once"
    return ApprovalPolicy.always_approve_for(scope)


def build_authorization_manager(authz_config: Any = None, grant_repository: Any = None) -> AuthorizationManager:
    """Wire the authorization pipeline (shared by all facades).

    ``authz_config`` is ``AuthorizationConfig``: its roles drive RBAC and its
    ``rules`` become declarative policies. ``enabled=False`` keeps only the
    builtin safety policies (no RBAC / rules).
    """
    permissions = PermissionRegistry()
    always_approve = always_approve_from_config(authz_config)
    if authz_config is not None and authz_config.enabled:
        repo = PolicyRepository.with_builtins(
            role_permissions={str(r.role.value): {str(a.value) for a in r.permissions} for r in authz_config.roles},
            default_role=authz_config.default_role.value,
            rules=[r.model_dump() for r in authz_config.rules],
            always_approve=always_approve,
        )
    else:
        repo = PolicyRepository.with_builtins(always_approve=always_approve)
    return AuthorizationManager(
        permission_validator=PermissionValidator(permissions),
        policy_evaluator=PolicyEvaluator(repo),
        combiner=PolicyCombiner(),
        consent_manager=ConsentManager(InMemoryConsentRepository(), grant_repository),
        scope_evaluator=ScopeEvaluator(),
        risk_classifier=RiskClassifier(RiskRegistry.with_defaults()),
        audit_logger=AuditLogger(InMemoryAuditRepository()),
        token_issuer=TokenIssuer(),
    )


from pai.plugins.config_schema import READ_ONLY_BLOCKED, path_policy  # noqa: E402  (pure module)

#: Folder policy used when the owner's settings cannot be read: root is denied, so no path is allowed, and writes are blocked.
DENY_ALL_PATHS: dict[str, Any] = {"allowed": [], "denied": ["/"], "read_only": True}

_RISK_ORDER = [RiskLevel.LOW, RiskLevel.MEDIUM, RiskLevel.HIGH, RiskLevel.CRITICAL]


def _manifest_risk(plugin_manifest: Any, capability: str) -> Any:
    """The capability's declared ``risk`` in its manifest, or None (no manifest / not declared there)."""
    cap_spec = plugin_manifest.get_capability(capability) if plugin_manifest is not None else None
    return getattr(cap_spec, "risk", None)


def _manifest_filesystem_roots(plugin_manifest: Any) -> list[str]:
    """The plugin's own declared ``metadata.allowedRoots`` (trusted: it comes from the installed manifest).

    ``~`` is expanded by the scope evaluator. Without this nothing ever filled
    ``ScopeContext.filesystem_roots`` and every ``files.*`` call was denied with
    "No filesystem roots configured".
    """
    meta = getattr(plugin_manifest, "metadata", None) or {}
    roots = meta.get("allowedRoots") if isinstance(meta, dict) else None
    return [r for r in roots if isinstance(r, str) and r.strip()] if isinstance(roots, list) else []


def _resource_id(res_type: PermissionResource, parameters: dict[str, Any]) -> str | None:
    """Instance id of the target, taken from the call parameters.

    The scope evaluators then validate it, and the issued token binds to it.
    """
    if res_type == PermissionResource.FILESYSTEM:
        paths = request_paths(parameters)
        return paths[0] if paths else None
    value = parameters.get("url") if res_type == PermissionResource.NETWORK else None
    return str(value) if value else None


class ConnectedServices(Protocol):
    """What authorization asks about the outside services users connect (``pai.integrations``)."""

    @property
    def connectors(self) -> Mapping[str, object]:
        """The services PAI knows, by id."""
        ...

    async def offers(self, user_id: str, capability: str) -> bool:
        """May this user use this tool now?"""
        ...

    async def approval_facts(self, user_id: str, capability: str, arguments: dict[str, Any]) -> list[tuple[str, str]]:
        """What the user has to know before approving a call: (label, text) pairs."""
        ...


class SecurityManager(Manager):
    """
    Central authorization facade.

    Holds a session factory (not a session). Every method that touches
    the DB opens a short-lived session, builds a fresh repository from
    it, queries, and closes.
    """

    # security.authorization.network_hosts; a class default keeps bare-constructed managers (tests) working.
    network_hosts: tuple[str, ...] = ()
    services: ConnectedServices | None = None  # set at startup when integrations are switched on

    device_config_lookup = None  # see __init__; a class default keeps bare-constructed managers working
    name = "security_manager"

    def __init__(
        self,
        *,
        session_factory: Callable[[], AsyncSession],
        event_bus: EventBus,
        plugin_manager: Any = None,
        device_manager: Any = None,
        authorization_config: Any = None,
    ) -> None:
        super().__init__(session_factory=session_factory, event_bus=event_bus)
        # Standing approvals (session / always) are durable: SQL when there is a database.
        grants = SqlConsentGrantRepository(session_factory) if session_factory is not None else None
        self.always_approve = always_approve_from_config(authorization_config)
        self.network_hosts = tuple(getattr(authorization_config, "network_hosts", None) or ())
        self.authorization: AuthorizationManager = build_authorization_manager(authorization_config, grants)
        self.audit_logger = self.authorization.audit_logger
        self.token_issuer = self.authorization.token_issuer
        self.token_validator = TokenValidator(self.token_issuer)
        # async (device_id, plugin_id) -> {"effective": {...}}: the user's settings for a plugin on a device.
        # Wired by the app (PluginManager.get_device_config). None = no per-device settings enforced.
        self.device_config_lookup = None  # (class default below keeps bare-constructed managers working)
        self.plugin_manager = plugin_manager
        # Admin plugin policies (pai.plugins.policies), set by app_context; None = no policies.
        self.plugin_policies: PluginPolicyService | None = None
        self.device_manager = device_manager

    # ------------------------------------------------------------------
    # Authorization
    # ------------------------------------------------------------------

    async def is_authorized(self, user_id: str, plugin_id: str) -> bool:
        """Check if a user has enabled a plugin."""
        session = self.get_session()
        if session is None:
            raise RuntimeError("No session manager available for DB access.")
        try:
            repo = UserPluginRepository(session)
            return await repo.is_enabled(user_id, plugin_id)
        finally:
            await session.close()

    async def _on_initialize(self) -> None:
        if self.authorization is None:
            raise RuntimeError("SecurityManager: authorization not configured")
        if self.plugin_manager is None:
            raise RuntimeError("SecurityManager: plugin_manager not configured")
        if self.device_manager is None:
            raise RuntimeError("SecurityManager: device_manager not configured")

    async def _on_shutdown(self) -> None:
        logger.info("AuthorizationManager shutdown complete")

    async def get_status(self, *, user_id: str | None = None) -> dict[str, Any]:
        return {
            "authorization": getattr(self.authorization, "get_status", lambda: {})(),
            "plugin_manager": getattr(self.plugin_manager, "get_status", lambda: {})(),
            "device_manager": getattr(self.device_manager, "get_status", lambda: {})(),
        }

    async def _plugin_refusal(self, user_id: str, plugin_id: str) -> str | None:
        """Why this user may not use the plugin at all (None = they may). Own short-lived session."""
        session = self.get_session()
        if session is None:
            raise RuntimeError("No session manager available for DB access.")
        try:
            enabled = await UserPluginRepository(session).is_enabled(user_id, plugin_id)
        finally:
            await session.close()
        return None if enabled else "Plugin is not enabled for this user."

    async def _service_refusal(self, user_id: str, capability: str, device_id: str) -> str | None:
        """Why this user may not use a connected service's tool (None = they may)."""
        if self.services is None or device_id != SERVER_TARGET:
            return "A connected service runs on the server only."
        if await self.services.offers(user_id, capability):
            return None
        return "This service is not connected, or this action of it is switched off."

    async def authorize(
        self,
        *,
        user_id: str,
        plugin_id: str,
        capability: str,
        device_id: str,
        plugin_manifest: PluginManifest,
        parameters: dict[str, Any] | None = None,
        scope: ScopeContext | None = None,
        task_id: str | None = None,
        source_device_id: str | None = None,
        agent_id: str | None = None,
        origin: Origin | None = Origin.AGENT_AUTONOMOUS,
        approved: bool = False,
        dry_run: bool = False,
        session_id: str | None = None,
        trace_id: str | None = None,
    ) -> AuthorizationDecision:
        """Authorize a capability execution.

        Sequence: plugin enabled for user? -> manifest permissions -> one
        AuthorizationRequest per required permission through the
        AuthorizationManager (scope, risk, consent, policies, token) -> audit.

        Security contract:
        - Required permissions come ONLY from the plugin manifest (trusted).
        - Risk is classified by the static RiskRegistry, never by the caller.
        - ``context`` carries trusted server-side scope config (e.g.
            filesystem_roots); it must never be derived from LLM output.
        - ``dry_run=True`` runs the whole pipeline without audit events or tokens.
        - Fail-closed: unknown permissions, missing manifest entries for
            plugin capabilities, or any evaluation error => DENY.
        """
        rid = str(uuid.uuid4())

        def _audit(**kw: Any) -> None:
            if not dry_run:  # a dry run is a question, not a decision
                self.audit_logger.authorization(**kw)

        if plugin_manifest is None and self.plugin_manager is not None:
            plugin_manifest = self.plugin_manager.get_manifest(plugin_id)

        def _deny(reason: str) -> AuthorizationDecision:
            decision = AuthorizationDecision(DecisionEffect.DENY, reason, rid)
            _audit(
                user_id=user_id,
                plugin_id=plugin_id,
                capability=capability,
                allowed=False,
                reason=reason,
                device_id=device_id,
            )
            return decision

        tracer = get_tracer()
        async with tracer.span(
            "security.authorize",
            user_id=user_id,
            capability=capability,
            device_id=device_id,
            plugin_id=plugin_id,
        ):
            async with tracer.span(
                "security.resolve_plugin",
                capability=capability,
                pre_supplied=plugin_id is not None,
            ) as res_span:
                # 1. User plugin state — own short-lived session.
                # A connected service has no switch there: being connected is what enables it.
                is_service = self.services is not None and plugin_id in self.services.connectors
                refusal = await (
                    self._service_refusal(user_id, capability, device_id)
                    if is_service
                    else self._plugin_refusal(user_id, plugin_id)
                )
                if refusal is not None:
                    res_span.set_attribute("error", refusal)
                    return _deny(refusal)

                # 1b. Remote access: acting on a device from outside it needs the owner's opt-in
                # on THAT device (and the device must be the caller's). Covers every path that
                # authorizes a plugin run: chat plans, schedules, agents, the plugin tester. A service runs on no device.
                device_manager = getattr(self, "device_manager", None)
                if device_manager is not None and not is_service:
                    denial = await remote_access_denial(
                        device_manager,
                        user_id=user_id,
                        target_device_id=device_id,
                        source_device_id=source_device_id,
                        kind="invoke",
                    )
                    if denial is not None:
                        res_span.set_attribute("error", denial.code)
                        return _deny(denial.message)

                # 2. Required permissions from the trusted manifest.
                # Fail closed: a plugin capability without a manifest entry is denied.
                cap_spec = plugin_manifest.get_capability(capability) if plugin_manifest else None
                if cap_spec is None:
                    res_span.set_attribute("error", "capability not declared in plugin manifest")
                    return _deny(f"Capability '{capability}' is not declared in the plugin manifest.")
                resources = frozenset(cap_spec.permissions)
                # Trusted facts from the manifest; never derived from LLM output.
                facts = ManifestFacts(
                    requires_confirmation=bool(cap_spec.requireConfirmation),
                    confirmation_reason=cap_spec.confirmationReason,
                    approved=approved,
                )

            async with tracer.span(
                "security.evaluate_permissions",
                capability=capability,
                resources=list(resources),
            ):
                # 3. Resolve each manifest resource to a registered (permission, action).
                registry = self.authorization.permission_validator.registry
                decisions: list[AuthorizationDecision] = []
                requirements: list[PermissionRequirement] = []
                for resource in sorted(str(getattr(r, "value", r)) for r in resources):
                    declaration = next((d for d in registry.all() if d.name.split(".", 1)[0] == resource), None)
                    if declaration is None or not declaration.actions:
                        return _deny(f"No registered permission for manifest resource '{resource}'.")
                    requirements.append(PermissionRequirement(resource, declaration.actions[0], plugin_id))

                scope = scope or ScopeContext()
                required = set(getattr(cap_spec.parameters, "required", None) or [])
                if not required.intersection(PATH_KEYS) and not scope.filesystem_path_optional:
                    scope = scope.model_copy(update={"filesystem_path_optional": True})
                # The user's own settings for this plugin on THIS device (allowed / denied folders, read-only).
                policy = await self._device_path_policy(device_id, plugin_id)
                if policy is not None:
                    if policy["read_only"] and capability in READ_ONLY_BLOCKED:
                        return _deny("This device's file settings are read-only; change them in the plugin's settings.")
                    if policy["denied"]:
                        scope = scope.model_copy(update={"filesystem_denied": policy["denied"]})
                if not scope.filesystem_roots:
                    # Caller-supplied roots (trusted server code) win; then what the user allowed for this
                    # device; otherwise the manifest's own.
                    manifest_roots = (policy or {}).get("allowed") or _manifest_filesystem_roots(plugin_manifest)
                    if manifest_roots:
                        scope = scope.model_copy(update={"filesystem_roots": manifest_roots})
                if not scope.network_hosts and self.network_hosts:
                    # Trusted config (security.authorization.network_hosts), never LLM output.
                    scope = scope.model_copy(update={"network_hosts": list(self.network_hosts)})
                if not scope.known_folders:
                    reported = await self._device_known(device_id)
                    if reported:
                        scope = scope.model_copy(update={"known_folders": reported})

                for req_ in requirements:
                    res_type = PermissionResource(req_.permission)
                    chain = [Actor(PrincipalType.USER, user_id)]
                    if agent_id:
                        chain.append(Actor(PrincipalType.AGENT, agent_id))
                    if task_id:
                        chain.append(Actor(PrincipalType.TASK, task_id))
                    request = AuthorizationRequest(
                        subject=Actor(PrincipalType.PLUGIN, plugin_id),
                        on_behalf_of=tuple(chain),
                        action=PermissionAction(req_.action),
                        resource=ResourceRef(res_type, _resource_id(res_type, parameters or {})),
                        capability=capability,
                        source_device_id=source_device_id,
                        target_device_id=device_id,
                        parameters=parameters or {},
                        context=scope.model_dump(),
                        origin=origin,
                        session_id=session_id,
                        trace_id=trace_id,
                    )

                    auth_context = AuthorizationContext(request=request, manifest=facts)

                    decision = await self.authorization.authorize(request, auth_context, dry_run=dry_run)
                    if not decision.effect == DecisionEffect.ALLOW:
                        return decision  # first non-allow wins (deny / approval_required)
                    decisions.append(decision)

            if decisions:
                # One signed token per permission; the executor must see all of them.
                final = decisions[-1]
                final.tokens = [d.token for d in decisions if d.token]
                final.consent_grant_id = next((d.consent_grant_id for d in decisions if d.consent_grant_id), None)
                return final

            # Nothing privileged required (e.g. low-risk builtin-style capability).
            # The manifest's requireConfirmation still gates it.
            grant = None
            if facts.requires_confirmation and not approved:
                # A standing grant (session / always) the user gave earlier covers this call.
                grant = await self.consents.find_grant(
                    user_id=user_id,
                    plugin_id=plugin_id,
                    capability=capability,
                    device_id=device_id,
                    session_id=session_id,
                    parameters=dict(parameters or {}),
                )
            if facts.requires_confirmation and not approved and grant is None:
                decision = AuthorizationDecision(
                    DecisionEffect.APPROVAL_REQUIRED,
                    "Capability requires user confirmation.",
                    rid,
                    confirmation_reason=facts.confirmation_reason,
                )
                _audit(
                    user_id=user_id,
                    plugin_id=plugin_id,
                    capability=capability,
                    allowed=False,
                    reason=decision.reason,
                    device_id=device_id,
                )
                return decision
            decision = AuthorizationDecision(
                DecisionEffect.ALLOW,
                "Covered by a standing approval." if grant is not None else "No permissions required.",
                rid,
                consent_grant_id=grant.id if grant is not None else None,
            )
            _audit(
                user_id=user_id,
                plugin_id=plugin_id,
                capability=capability,
                allowed=True,
                reason=decision.reason,
                device_id=device_id,
            )
            return decision

    async def authorize_task(self, task: Any, *, approved: bool = False) -> AuthorizationDecision:
        """(Re-)authorize a runtime task from its own trusted fields, binding any
        issued token to ``task.id``.

        ``approved=True`` (user confirmed) only resolves APPROVAL_REQUIRED;
        scope/policy DENYs still stand.
        """
        auth = task.authorization
        return await self.authorize(
            user_id=task.user_id,
            plugin_id=task.plugin,
            capability=task.capability,
            device_id=task.device_id,
            plugin_manifest=None,
            parameters=task.parameters,
            scope=auth.scope,
            task_id=task.id,
            session_id=task.session_id,
            source_device_id=auth.source_device_id,
            agent_id=auth.agent_id,
            origin=auth.origin,
            # pre_approved is set only by trusted server code (a valid standing consent); it
            # is not persisted, so a recovered task must be approved again.
            approved=approved or auth.pre_approved,
        )

    async def resolve_path_parameters(
        self,
        *,
        device_id: str,
        plugin_id: str,
        plugin_manifest: PluginManifest | None,
        capability: str,
        parameters: dict[str, Any],
        scope: ScopeContext | None = None,
    ) -> PathResolution:
        """Turn the folder NAMES in a call's path parameters into absolute paths on the chosen device.

        The device must receive the same path the scope check judged, so this runs before authorization and the
        resolved value replaces the name (``Downloads`` -> ``/storage/emulated/0/Download``). Only capabilities whose
        manifest declares the filesystem permission are touched; a ``~`` path is left to the scope check, and a real absolute path comes back normalised. The
        inputs are the device's own roots and reports, never anything the model wrote (design PAI-PLG-015, 5.3).
        """
        cap_spec = plugin_manifest.get_capability(capability) if plugin_manifest else None
        permissions = {str(getattr(r, "value", r)) for r in (getattr(cap_spec, "permissions", None) or [])}
        names = [k for k in PATH_KEYS if isinstance(parameters.get(k), str) and not parameters[k].startswith("~")]
        if "filesystem" not in permissions or not names:
            return PathResolution(parameters=parameters)
        roots, known, home = await self._resolver_inputs(device_id, plugin_id, plugin_manifest, scope or ScopeContext())
        resolved: list[ResolvedPath] = []
        out = dict(parameters)
        for key in names:
            outcome = resolve_path(str(parameters[key]), folders=known, allowed_roots=roots, device_home=home)
            if isinstance(outcome, PathProblem):
                return PathResolution(parameters=parameters, resolved=resolved, problem=outcome)
            resolved.append(outcome)
            out[key] = outcome.path
        return PathResolution(parameters=out, resolved=resolved)

    async def _resolver_inputs(
        self, device_id: str, plugin_id: str | None, manifest: PluginManifest | None, scope: ScopeContext
    ) -> tuple[list[str], KnownFolders | None, str | None]:
        """What the resolver needs for one device and plugin: allowed roots, reported folders, the device's home.

        All three come from trusted server data (the owner's folder settings, the manifest, the device's own report),
        never from the request being resolved.
        """
        policy = await self._device_path_policy(device_id, plugin_id)
        roots = list(scope.filesystem_roots or (policy or {}).get("allowed") or _manifest_filesystem_roots(manifest))
        known = known_folders_from(scope.known_folders or await self._device_known(device_id))
        home = device_home_from([*roots, *((policy or {}).get("denied") or [])], known)
        return roots, known, home

    async def place_device_path(self, device_id: str, text: str) -> ResolvedPath | PathProblem:
        """Place a path the user wrote for a service that is not a device plugin (transfer, watch, log channels).

        Uses the folder rules of the Files plugin installed on that device, the same inputs the Files capabilities
        use, so "Downloads" means the same folder everywhere. Placing never grants access: the device re-checks its
        own folder rules (design PAI-PLG-015, 5.6).
        """
        from pai.documents.index import FILES_PLUGIN_IDS  # lazy: documents import the plugin layer

        plugin_id: str | None = None
        if self.plugin_manager is not None:
            installed = {
                p["plugin_id"]
                for p in await self.plugin_manager.list_device_plugins(device_id)
                if p.get("is_installed")
            }
            plugin_id = next((pid for pid in FILES_PLUGIN_IDS if pid in installed), None)
        manifest = self.plugin_manager.get_manifest(plugin_id) if plugin_id and self.plugin_manager else None
        roots, known, home = await self._resolver_inputs(device_id, plugin_id, manifest, ScopeContext())
        return resolve_path(text, folders=known, allowed_roots=roots, device_home=home)

    async def _device_known(self, device_id: str | None) -> dict[str, str]:
        """What the device reported about its folders ({} when it never did, or when there is no database)."""
        if not device_id:
            return {}

        async def _read(session: AsyncSession) -> dict[str, str]:
            record = await DeviceRepository(session).get(device_id)
            return dict((getattr(record, "known_folders", None) or {}).get("folders") or {})

        try:
            return await self._with_session(_read) or {}
        except Exception as exc:  # noqa: BLE001 - advisory data: unreadable means "not reported", never a denial
            logger.debug("SecurityManager: reported folders of {} unreadable: {}", device_id, exc)
            return {}

    async def device_folders(self, user_id: str, device_id: str, plugin_id: str) -> DeviceFolders | None:
        """The folders of ONE device for the planner and the plan-time check: the owner's allowed folders for the plugin
        there, else the manifest's own, plus what the device reported. Trusted server data only; None when the plugin
        is unknown (design PAI-PLG-015, 5.5)."""
        manifest = self.plugin_manager.get_manifest(plugin_id) if self.plugin_manager is not None else None
        if manifest is None:
            return None
        policy = await self._device_path_policy(device_id, plugin_id)
        roots = list((policy or {}).get("allowed") or _manifest_filesystem_roots(manifest))
        return DeviceFolders(
            device_id=device_id,
            name=device_id,
            plugin_id=plugin_id,
            allowed_roots=roots,
            known=known_folders_from(await self._device_known(device_id)),
        )

    async def _device_path_policy(self, device_id: str | None, plugin_id: str | None) -> dict[str, Any] | None:
        """Path settings the user chose for this plugin on this device, or None when it has none."""
        if self.device_config_lookup is None or not device_id or not plugin_id:
            return None
        try:
            state = await self.device_config_lookup(device_id, plugin_id)
        except Exception as exc:  # noqa: BLE001 - settings unavailable: refuse file access, never open up
            # Falling back to the manifest's folders would drop the user's denied folders and read-only switch.
            logger.warning(
                "device path settings for {}/{} unavailable, denying file access: {}", device_id, plugin_id, exc
            )
            return dict(DENY_ALL_PATHS)
        policy = path_policy(state.get("effective") or {})
        if not (policy["allowed"] or policy["denied"] or policy["read_only"]):
            return None
        return policy

    def verify_task_tokens(self, task: Any) -> None:
        """Raise PermissionError unless the task carries valid tokens.

        Fail-closed: no tokens, bad signature, expiry, or a token minted
        for a different plugin/capability/device/task all reject.
        """
        tokens = list(task.authorization.tokens)
        if not tokens:
            raise PermissionError("No authorization token for task")
        for token in tokens:
            try:
                self.token_validator.validate(
                    token,
                    plugin_id=task.plugin,
                    capability=task.capability,
                    device_id=task.device_id,
                    task_id=task.id,
                )
            except Exception as exc:
                self.audit_logger.authorization(
                    user_id=task.user_id,
                    plugin_id=task.plugin or "",
                    capability=task.capability,
                    allowed=False,
                    reason=f"token rejected: {exc}",
                    device_id=task.device_id,
                )
                raise PermissionError(f"Invalid authorization token: {exc}") from exc

    # ------------------------------------------------------------------
    # Confirmation scopes + standing grants (once / this session / always)
    # ------------------------------------------------------------------

    @property
    def consents(self) -> ConsentManager:
        return self.authorization.consent_manager

    def _cap_spec(self, plugin_id: str | None, capability: str, manifest: Any = None) -> tuple[Any, Any]:
        manifest = manifest or (
            self.plugin_manager.get_manifest(plugin_id) if (plugin_id and self.plugin_manager is not None) else None
        )
        return manifest, (manifest.get_capability(capability) if manifest is not None else None)

    def _always_approve(self, cap_spec: Any) -> bool:
        """Does any permission of this capability sit on ApprovalPolicy's always-approve list?"""
        if cap_spec is None:
            return False
        registry = self.authorization.permission_validator.registry
        for resource in cap_spec.permissions:
            res = str(getattr(resource, "value", resource))
            decl = next((d for d in registry.all() if d.name.split(".", 1)[0] == res), None)
            if decl is not None and decl.actions and (res, decl.actions[0]) in self.always_approve:
                return True
        return False

    async def confirmation_info_for(
        self,
        *,
        user_id: str,
        plugin_id: str | None,
        capability: str,
        device_id: str,
        parameters: dict[str, Any] | None,
        plugin_manifest: Any = None,
        reason: str | None = None,
        session_id: str | None = None,
    ) -> ConfirmationInfo:
        """What the user is asked to approve, and the broadest approval the SERVER allows.

        Risk = max(manifest risk, static registry, the pipeline's own classification), so a
        manifest cannot under-declare it. Allowed scopes come from limits.allowed_scopes().
        """
        manifest, cap_spec = self._cap_spec(plugin_id, capability, plugin_manifest)
        risk = limits.risk_of(cap_spec.risk if cap_spec is not None else RiskLevel.LOW)
        registry_level = self.authorization.risk_classifier.registry.get(capability)
        if registry_level is not None:
            risk = max(risk, limits.risk_of(registry_level), key=_RISK_ORDER.index)
        if manifest is not None and cap_spec is not None:
            try:
                dry = await self.authorize(
                    user_id=user_id,
                    plugin_id=plugin_id,
                    capability=capability,
                    device_id=device_id,
                    plugin_manifest=manifest,
                    parameters=parameters,
                    origin=Origin.USER_DIRECT,
                    session_id=session_id,
                    dry_run=True,
                    scope=ScopeContext().with_device(device_id),
                )
                risk = max(risk, limits.risk_of(dry.risk_level), key=_RISK_ORDER.index)
            except Exception as exc:  # risk stays at the manifest/registry level
                logger.debug("confirmation_info dry run failed: {}", exc)
        params = dict(parameters or {})
        facts: list[tuple[str, str]] = []
        if self.services is not None and plugin_id in self.services.connectors:
            facts = await self.services.approval_facts(user_id, capability, params)
        return ConfirmationInfo(
            facts=[ParamPreview(name=label, value_preview=text) for label, text in facts],
            capability=capability,
            plugin_id=plugin_id or "builtin",
            device_id=device_id,
            risk=risk.value,
            parameters_summary=preview_parameters(params, capability=capability, whole=bool(facts)),
            allowed_scopes=limits.allowed_scopes(
                risk, getattr(cap_spec, "maxGrantScope", None), self._always_approve(cap_spec)
            ),
            can_bind_params=bool(params),
            default_binding=default_binding_for(capability),
            required_binding_keys=list(required_keys(capability)),
            reason=reason or (cap_spec.confirmationReason if cap_spec is not None else None),
        )

    async def confirmation_info(self, task: Any) -> ConfirmationInfo:
        info = await self.confirmation_info_for(
            user_id=task.user_id,
            plugin_id=task.plugin,
            capability=task.capability,
            device_id=task.device_id or "",
            parameters=task.parameters,
            reason=task.confirmation_reason or None,
            session_id=task.session_id,
        )
        others = [c for c in (getattr(task, "metadata", None) or {}).get("agent_tools") or [] if c != task.capability]
        if others and ConsentScope.SESSION in info.allowed_scopes:
            info = info.model_copy(update={"agent_tools": others})
        untrusted = list((getattr(task, "metadata", None) or {}).get("tainted_inputs") or [])
        if untrusted:  # an approval for this run only: the text came from someone else
            info = info.model_copy(
                update={"untrusted_inputs": untrusted, "allowed_scopes": [ConsentScope.ONCE], "can_bind_params": False}
            )
        if (getattr(task, "metadata", None) or {}).get(ADMIN_ASKS_KEY):  # the admin asks each time: this run only
            info = info.model_copy(
                update={
                    "admin_asks_each_use": True,
                    "allowed_scopes": [ConsentScope.ONCE],
                    "can_bind_params": False,
                    "agent_tools": [],
                    "reason": info.reason or ASK_EACH_USE_REASON,
                }
            )
        origin = (getattr(task, "metadata", None) or {}).get("source_device_id")
        if origin:
            info = info.model_copy(update={"requested_by_device": origin})
        return info

    async def grant_agent_tools(self, task: Any, *, user_id: str, resolve: Any) -> list[str]:
        """Approve, for this session, the OTHER tools of the agent that ran ``task`` (one question, not one
        per tool). Every limit is the usual one: a tool is skipped unless a session approval is allowed for it
        (risk, manifest, always-approve actions such as camera) and may be granted for any parameters (shell
        must pin its command, so it is skipped). ``resolve(capability)`` -> (plugin_id, manifest) or None.
        Returns the capabilities that were granted."""
        granted: list[str] = []
        for cap in (task.metadata or {}).get("agent_tools") or []:
            if cap == task.capability or not binding_allowed(cap, _ANY_BINDING):
                continue
            try:
                found = await resolve(cap)
                if found is None:
                    continue
                plugin_id, manifest = found
                policies = getattr(self, "plugin_policies", None)  # absent on test doubles built without __init__
                if policies is not None and await policies.asks_each_use(plugin_id, cap):
                    continue  # the admin asks each time this plugin is used: never granted for a session
                info = await self.confirmation_info_for(
                    user_id=user_id,
                    plugin_id=plugin_id,
                    capability=cap,
                    device_id=task.device_id or "",
                    parameters={},
                    plugin_manifest=manifest,
                    session_id=task.session_id,
                )
                if ConsentScope.SESSION not in info.allowed_scopes:
                    continue
                grant = await self.consents.create_grant(
                    user_id=user_id,
                    plugin_id=info.plugin_id,
                    capability=cap,
                    device_id=task.device_id,
                    scope=ConsentScope.SESSION,
                    session_id=task.session_id,
                    binding=_ANY_BINDING,
                    parameters={},
                    risk=info.risk,
                    days=None,
                    granted_by=user_id,
                    allowed_scopes=info.allowed_scopes,
                )
            except Exception as exc:  # noqa: BLE001 - fails closed: that tool is simply not granted
                # one tool that cannot be granted never blocks the rest
                logger.debug("agent tool {} not granted: {}", cap, exc)
                continue
            self.audit_logger.consent_event(
                AuditEventType.CONSENT_GRANTED,
                user_id=user_id,
                plugin_id=info.plugin_id,
                capability=cap,
                device_id=task.device_id,
                task_id=task.id,
                reason=f"grant {grant.id} (session, with agent tools)",
                metadata={
                    "grant_id": grant.id,
                    "scope": "session",
                    "agent_id": task.metadata.get("agent_id"),
                    "session_id": grant.session_id,
                },
            )
            granted.append(cap)
        return granted

    async def find_grant_for_task(self, task: Any) -> ConsentGrant | None:
        return await self.consents.find_grant(
            user_id=task.user_id,
            plugin_id=task.plugin or "builtin",
            capability=task.capability,
            device_id=task.device_id,
            session_id=task.session_id,
            parameters=task.parameters,
        )

    async def record_grant_use(self, grant_id: str, task: Any) -> None:
        """One use per run: bump the counters and write the audit event."""
        await self.consents.record_use(grant_id)
        self.audit_logger.consent_event(
            AuditEventType.CONSENT_AUTO_APPROVED,
            user_id=task.user_id,
            plugin_id=task.plugin or "builtin",
            capability=task.capability,
            device_id=task.device_id,
            task_id=task.id,
            reason=f"auto-approved by grant {grant_id}",
            metadata={"grant_id": grant_id},
        )

    def audit_auto_approved(self, task: Any, why: str) -> None:
        """A run proceeded without a prompt for a non-grant reason (admin tester, valid schedule consent)."""
        self.audit_logger.consent_event(
            AuditEventType.CONSENT_AUTO_APPROVED,
            user_id=task.user_id,
            plugin_id=task.plugin or "builtin",
            capability=task.capability,
            device_id=task.device_id,
            task_id=task.id,
            reason=f"auto-approved: {why}",
            metadata={"why": why},
        )

    def audit_read_places(self, task: Task, *, user_id: str, allowed: Collection[str]) -> None:
        """The user allowed a script to read some places (PAI-ORCH-045, 4.1): which ones, and which they declined."""
        said: dict[bool, list[str]] = {True: [], False: []}
        for place in task.confirmation.places if task.confirmation is not None else ():
            said[place.id in allowed].append(f"{place.device_id}: {place.text}")
        if not said[True]:
            return  # a "no" ends the steps, and the audit log records what ran
        self.audit_logger.consent_event(
            AuditEventType.CONSENT_APPROVED_ONCE,
            user_id=user_id,
            plugin_id=task.plugin or "builtin",
            capability=task.capability or "",
            device_id=task.device_id,
            task_id=task.id,
            reason=f"the script may read {len(said[True])} of {len(said[True]) + len(said[False])} places",
            metadata={"allowed": said[True], "declined": said[False]},
        )

    async def grant_from_confirmation(
        self,
        task: Any,
        *,
        user_id: str,
        request: GrantRequest,
    ) -> ConsentGrant | None:
        """The user pressed Confirm with a scope/binding. Validates everything server-side;
        returns the stored grant (None for a one-time approval)."""
        info = await self.confirmation_info(task)
        if request.scope not in info.allowed_scopes:
            raise ConsentError(
                "scope_not_allowed",
                f"'{request.scope.value}' is broader than this action allows "
                f"(allowed: {[s.value for s in info.allowed_scopes]})",
            )
        meta = {"scope": request.scope.value, "binding": request.binding.model_dump(mode="json")}
        if request.scope == ConsentScope.ONCE:
            self.audit_logger.consent_event(
                AuditEventType.CONSENT_APPROVED_ONCE,
                user_id=user_id,
                plugin_id=info.plugin_id,
                capability=task.capability,
                device_id=task.device_id,
                task_id=task.id,
                reason="approved once",
                metadata=meta,
            )
            return None
        grant = await self.consents.create_grant(
            user_id=user_id,
            plugin_id=info.plugin_id,
            capability=task.capability,
            device_id=task.device_id,
            scope=request.scope,
            session_id=task.session_id,
            binding=request.binding,
            parameters=task.parameters,
            risk=info.risk,
            days=request.days,
            granted_by=user_id,
            allowed_scopes=info.allowed_scopes,
        )
        self.audit_logger.consent_event(
            AuditEventType.CONSENT_GRANTED,
            user_id=user_id,
            plugin_id=info.plugin_id,
            capability=task.capability,
            device_id=task.device_id,
            task_id=task.id,
            reason=f"grant {grant.id} ({grant.scope.value})",
            metadata={
                **meta,
                "grant_id": grant.id,
                "expires_at": grant.expires_at.isoformat(),
                "session_id": grant.session_id,
            },
        )
        return grant

    async def revoke_grant(self, user_id: str, grant_id: str) -> bool:
        grant = next((g for g in await self.consents.list_grants(user_id) if g.id == grant_id), None)
        ok = await self.consents.revoke_grant(user_id, grant_id)
        if ok and grant is not None:
            self.audit_logger.consent_event(
                AuditEventType.CONSENT_REVOKED,
                user_id=user_id,
                plugin_id=grant.plugin_id,
                capability=grant.capability,
                device_id=grant.device_id,
                allowed=False,
                reason=f"grant {grant_id} revoked",
                metadata={"grant_id": grant_id, "scope": grant.scope.value},
            )
        return ok

    async def revoke_grants(self, user_id: str, *, capability: str | None = None, device_id: str | None = None) -> int:
        n = await self.consents.revoke_grants(user_id, capability=capability, device_id=device_id)
        if n:
            self.audit_logger.consent_event(
                AuditEventType.CONSENT_REVOKED,
                user_id=user_id,
                plugin_id="*",
                capability=capability or "*",
                device_id=device_id,
                allowed=False,
                reason=f"{n} grant(s) revoked",
                metadata={"count": n},
            )
        return n

    async def preflight(
        self,
        *,
        user_id: str,
        plugin_id: str,
        plugin_manifest: Any,
        capability: str,
        device_id: str,
        parameters: dict[str, Any] | None,
        session_id: str | None,
        is_admin: bool,
        device_online: bool,
    ) -> PreflightResult:
        """Would this call be allowed / need confirmation / be denied? (no side effects but audit)

        Used by the app's LOCAL (on-device) tester before it runs natively. The admin flag is
        decided by the SERVER (never a client field); admin skips only the confirmation prompt, and
        never for a HIGH/CRITICAL or parameter-bound action (ISS-0438, ``admin_pre_approval_covers``).
        """

        def _done(decision: PreflightDecision, reason: str, info: ConfirmationInfo | None = None) -> PreflightResult:
            self.audit_logger.consent_event(
                AuditEventType.PREFLIGHT_DECISION,
                user_id=user_id,
                plugin_id=plugin_id,
                capability=capability,
                device_id=device_id,
                allowed=decision == PreflightDecision.ALLOW,
                reason=f"preflight {decision.value}: {reason}",
                metadata={"admin": is_admin, "device_online": device_online},
            )
            return PreflightResult(decision=decision, reason=reason, confirmation=info)

        if not device_online and not is_admin:
            return _done(
                PreflightDecision.DENY, "The device is offline, so this cannot be checked. Connect it and try again."
            )
        decision = await self.authorize(
            user_id=user_id,
            plugin_id=plugin_id,
            capability=capability,
            device_id=device_id,
            plugin_manifest=plugin_manifest,
            parameters=parameters,
            origin=Origin.USER_DIRECT,
            session_id=session_id,
            approved=is_admin and admin_pre_approval_covers(capability, _manifest_risk(plugin_manifest, capability)),
            dry_run=True,
            # The route has verified this is the user's own, online device; without it every
            # device-scoped permission (screen, camera, input) is denied as "Device is not allowlisted".
            scope=ScopeContext().with_device(device_id),
        )
        if decision.effect == DecisionEffect.DENY:
            return _done(PreflightDecision.DENY, decision.reason)
        if decision.effect == DecisionEffect.APPROVAL_REQUIRED:
            info = await self.confirmation_info_for(
                user_id=user_id,
                plugin_id=plugin_id,
                capability=capability,
                device_id=device_id,
                parameters=parameters,
                plugin_manifest=plugin_manifest,
                session_id=session_id,
            )
            return _done(PreflightDecision.CONFIRM, decision.reason, info)
        return _done(PreflightDecision.ALLOW, decision.reason)

    async def require_authorization(self, **kwargs: Any) -> None:
        decision = await self.authorize(**kwargs)
        enforce(decision)  # raises AuthorizationDenied (a PermissionError) unless ALLOW

    # ------------------------------------------------------------------
    # Audit helpers (no DB access — unchanged)
    # ------------------------------------------------------------------

    def audit_execution_started(
        self,
        *,
        user_id: str,
        plugin_id: str,
        capability: str,
        device_id: str | None = None,
        task_id: str | None = None,
    ) -> None:
        self.audit_logger.execution_started(
            user_id=user_id,
            plugin_id=plugin_id,
            capability=capability,
            device_id=device_id,
            task_id=task_id,
        )

    def audit_execution_completed(
        self,
        *,
        user_id: str,
        plugin_id: str,
        capability: str,
        device_id: str | None = None,
        task_id: str | None = None,
    ) -> None:
        self.audit_logger.execution_completed(
            user_id=user_id,
            plugin_id=plugin_id,
            capability=capability,
            device_id=device_id,
            task_id=task_id,
        )

    def audit_execution_failed(
        self,
        *,
        user_id: str,
        plugin_id: str,
        capability: str,
        reason: str,
        device_id: str | None = None,
        task_id: str | None = None,
    ) -> None:
        self.audit_logger.execution_failed(
            user_id=user_id,
            plugin_id=plugin_id,
            capability=capability,
            reason=reason,
            device_id=device_id,
            task_id=task_id,
        )
