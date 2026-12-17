"""Admin policies per plugin (design PAI-PLG-017): "Enabled for new users" and "Ask before each use".

- **Enabled for new users** (built-in plugins only: a device plugin needs an install, which only the device's owner can
  allow): an account created from now on starts with the plugin switched on. Existing accounts are never changed.
- **Ask before each use** (any plugin): every capability of the plugin asks the person each time it runs, for this run
  only. Remembered approvals, pre-approvals (schedules, the admin tester) and agent session grants do not answer for it,
  and a schedule refuses it (nobody is there to approve). It only TIGHTENS: it never removes an approval a manifest, the
  risk registry or the user's settings require.

The policies live in the ``plugin_policies`` table and are cached in memory. ``asks_each_use`` is fail-closed: while the
table cannot be read, every plugin action asks (an outage must never turn the policy off silently).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import Any

from loguru import logger
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from pai.storage.models import PluginPolicyModel, utc_now
from pai.storage.repositories.plugin import UserPluginRepository

#: Task metadata key set by the server when a policy makes a task ask (never read from a plan).
ADMIN_ASKS_KEY = "admin_asks_each_use"
#: What the confirmation dialog says about why it asks.
ASK_EACH_USE_REASON = "Your admin asks for approval each time this plugin is used."
#: Why a schedule cannot hold such an action.
ASK_EACH_USE_SCHEDULE_REASON = "your admin asks for approval each time this plugin is used"


class PluginPolicy(BaseModel):
    """The admin's policy for one plugin (all off when no row exists)."""

    plugin_id: str
    enabled_for_new_users: bool = False
    ask_each_use: bool = False
    updated_by: str | None = None
    updated_at: datetime | None = None


class PluginPolicyService:
    """Reads and changes plugin policies; answers "must this action ask?" from an in-memory copy.

    ``session_factory()`` returns a fresh ``AsyncSession``. ``builtin_plugin_of(capability)`` names the built-in plugin
    a backend capability belongs to (or None), so a policy on ``notes`` covers ``notes.create`` run by the backend.
    """

    def __init__(
        self,
        session_factory: Callable[[], AsyncSession],
        builtin_plugin_of: Callable[[str], str | None] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._builtin_plugin_of = builtin_plugin_of or (lambda _cap: None)
        self._policies: dict[str, PluginPolicy] | None = None
        self._lock = asyncio.Lock()

    def _cached(self) -> dict[str, PluginPolicy] | None:
        return self._policies

    async def _load(self) -> dict[str, PluginPolicy] | None:
        """The policies from the table, cached; None when the table cannot be read (the caller fails closed)."""
        if self._policies is not None:
            return self._policies
        async with self._lock:
            cached = self._cached()  # another caller may have loaded it while this one waited for the lock
            if cached is not None:
                return cached
            try:
                async with self._session_factory() as session:
                    rows = (await session.execute(select(PluginPolicyModel))).scalars().all()
            except (SQLAlchemyError, OSError) as exc:  # unreadable: every action asks until it can be read
                logger.error("plugin policies unreadable, every plugin action will ask: {}", exc)
                return None
            self._policies = {r.plugin_id: _to_policy(r) for r in rows}
            return self._policies

    async def all_policies(self) -> list[PluginPolicy]:
        """Every plugin that has a policy row."""
        return sorted((await self._load() or {}).values(), key=lambda p: p.plugin_id)

    async def get(self, plugin_id: str) -> PluginPolicy:
        """This plugin's policy (all off when it has none)."""
        return (await self._load() or {}).get(plugin_id) or PluginPolicy(plugin_id=plugin_id)

    def plugin_for(self, plugin_id: str | None, capability: str) -> str | None:
        """The plugin a policy is looked up under: the task's own plugin, else the built-in family of the capability."""
        if plugin_id and plugin_id != "builtin":
            return plugin_id
        return self._builtin_plugin_of(capability)

    async def asks_each_use(self, plugin_id: str | None, capability: str) -> bool:
        """Must this action ask, for this run only, whatever else would have answered for it? Fail-closed."""
        policies = await self._load()
        if policies is None:
            return True
        pid = self.plugin_for(plugin_id, capability)
        return bool(pid and pid in policies and policies[pid].ask_each_use)

    async def new_user_plugins(self) -> list[str]:
        """Plugins an account created now starts with switched on."""
        return [p.plugin_id for p in await self.all_policies() if p.enabled_for_new_users]

    async def set(
        self,
        plugin_id: str,
        *,
        admin_id: str,
        enabled_for_new_users: bool | None = None,
        ask_each_use: bool | None = None,
    ) -> PluginPolicy:
        """Change a plugin's policy (fields left None keep their value). Written first, cached after."""
        async with self._session_factory() as session:
            row = await session.get(PluginPolicyModel, plugin_id)
            if row is None:
                row = PluginPolicyModel(plugin_id=plugin_id, enabled_for_new_users=False, ask_each_use=False)
                session.add(row)
            if enabled_for_new_users is not None:
                row.enabled_for_new_users = enabled_for_new_users
            if ask_each_use is not None:
                row.ask_each_use = ask_each_use
            row.updated_by = admin_id
            row.updated_at = utc_now()
            await session.commit()
            policy = _to_policy(row)
        async with self._lock:
            if self._policies is not None:
                self._policies[plugin_id] = policy
        return policy

    async def apply_new_user_defaults(
        self, session: AsyncSession, user_id: str, allowed: Callable[[str], bool]
    ) -> list[str]:
        """Switch on, in the account's own transaction, the plugins an admin marked "Enabled for new users".

        ``allowed(plugin_id)`` says whether a plugin may be switched on this way (a registered built-in plugin), so a
        policy left on a plugin that no longer exists does nothing. Returns the plugins switched on."""
        chosen = [p for p in await self.new_user_plugins() if allowed(p)]
        repo = UserPluginRepository(session)
        for plugin_id in chosen:
            await repo.set_enabled(user_id, plugin_id, True)
        return chosen


def _to_policy(row: Any) -> PluginPolicy:
    return PluginPolicy(
        plugin_id=row.plugin_id,
        enabled_for_new_users=bool(row.enabled_for_new_users),
        ask_each_use=bool(row.ask_each_use),
        updated_by=row.updated_by,
        updated_at=row.updated_at,
    )


async def apply_new_account_defaults(context: Any, session: AsyncSession, user_id: str) -> list[str]:
    """For a just-created account (same transaction): switch on the built-in plugins an admin marked "Enabled for new
    users". A failure is logged and creates the account without them (the user can still switch them on)."""
    orchestrator = getattr(context, "orchestrator", None)
    policies: PluginPolicyService | None = getattr(
        getattr(orchestrator, "security_manager", None), "plugin_policies", None
    )
    plugin_manager = getattr(orchestrator, "plugin_manager", None)
    if policies is None or plugin_manager is None:
        return []
    try:
        return await policies.apply_new_user_defaults(session, user_id, plugin_manager.is_builtin_plugin)
    except SQLAlchemyError as exc:  # the account is created without the defaults; logged
        logger.error("could not switch on the default plugins for new account {}: {}", user_id, exc)
        return []
