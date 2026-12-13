"""UpdateManager: check, download, verify, install, confirm, roll back. One class, no host-specific code.

Lifecycle of one update (per component, independent of every other component):

    check      fetch the signed channel manifest (ETag), verify signature + channel + expiry + sequence, pick the newest
               compatible release (policy.select_updates)
    download   resumable, size capped, sha256 + size checked against the SIGNED manifest, kept in a staging directory
    stage      the installer prepares the new version next to the running one; nothing running changes
    activate   a PendingConfirm record is written FIRST (so a crash in the middle still rolls back), then the installer
               switches atomically
    restart    the host restarts the process (exit code 75 under the launcher) or, for installers that need none, the
               health check runs immediately
    confirm    the new version proves itself (health probe, or surviving ``confirm_after_seconds``); older versions are
               pruned. If it does not, or crashes ``max_boot_attempts`` times, ``startup()`` rolls back, blacklists the
               version and the previous one is running again.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import random
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .crypto import TrustStore, verify_manifest
from .errors import (
    DownloadError,
    InstallError,
    IntegrityError,
    PolicyBlocked,
    UpdateError,
)
from .installers.base import Installer
from .models import UpdateManifest
from .policy import Candidate, Rejection, select_updates
from .settings import UpdateSettings
from .source import ManifestSource
from .state import BadVersion, PendingConfirm, StagedUpdate, StateStore, utcnow
from .verify import verify_file
from .versioning import Channel

logger = logging.getLogger("pai_update")

EX_RESTART = 75  # exit code that asks the launcher to start the (new) current version
LAUNCHER_ENV = "PAI_UPDATE_LAUNCHER"  # set by the launcher; it counts boots itself

EmitFn = Callable[[str, dict[str, Any]], Awaitable[None] | None]
RestartFn = Callable[[str, list[str]], Awaitable[None]]


@dataclass
class CheckResult:
    candidates: list[Candidate] = field(default_factory=list)
    rejections: list[Rejection] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)  # channel -> message
    checked_at: datetime | None = None


@dataclass
class InstallResult:
    component_id: str
    version: str
    status: str  # confirmed | restart_pending | rolled_back
    detail: str = ""


@dataclass
class StartupReport:
    rolled_back: list[str] = field(default_factory=list)
    awaiting_confirmation: list[str] = field(default_factory=list)


def _safe_name(url: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._-]", "_", url.split("?")[0].rsplit("/", 1)[-1])
    return name or "artifact"


def _dirname(component_id: str) -> str:
    return component_id.replace(":", "_")


class UpdateManager:
    def __init__(
        self,
        *,
        settings: UpdateSettings,
        state: StateStore,
        source: ManifestSource,
        installers: Mapping[str, Installer],
        platform: str,
        arch: str,
        staging_dir: Path,
        trust: TrustStore | None = None,
        reported: Callable[[], Mapping[str, str]] | None = None,
        context_versions: Callable[[], Mapping[str, str]] | None = None,
        restart: RestartFn | None = None,
        emit: EmitFn | None = None,
        can_install_now: Callable[[], bool | Awaitable[bool]] | None = None,
        health_probe: Callable[[str], Awaitable[bool]] | None = None,
        before_check: Callable[[], Awaitable[None]] | None = None,
        clock: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self.settings, self.state, self.source = settings, state, source
        self.installers = dict(installers)
        self.platform, self.arch = platform, arch
        self.staging = Path(staging_dir)
        self.staging.mkdir(parents=True, exist_ok=True)
        self.trust = trust or settings.trust_store()
        self._reported, self._context = reported, context_versions
        self._restart, self._emit = restart, emit
        self._can_install_now, self._probe = can_install_now, health_probe
        self._before_check = before_check  # host hook: e.g. (re)build installers for installed plugins
        self._clock, self._sleep, self._rng = clock, sleep, rng
        self._locks: dict[str, asyncio.Lock] = {}
        self._check_lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._manifests: dict[Channel, UpdateManifest] = {}
        self.last_result = CheckResult()
        self.progress: dict[str, dict[str, int]] = {}

    # ------------------------------------------------------------------ helpers
    def _lock(self, component_id: str) -> asyncio.Lock:
        return self._locks.setdefault(component_id, asyncio.Lock())

    async def _publish(self, event: str, **payload: Any) -> None:
        if not self._emit:
            return
        try:
            r = self._emit(event, payload)
            if inspect.isawaitable(r):
                await r
        except Exception:  # observability must never break an update
            logger.exception("update event handler failed: %s", event)

    async def installed_versions(self) -> dict[str, str | None]:
        out: dict[str, str | None] = {}
        for cid, inst in self.installers.items():
            out[cid] = await inst.current_version()
        if self._reported:
            for cid, ver in self._reported().items():
                out.setdefault(cid, ver)
        return out

    def is_bad(self, component_id: str, version: str) -> bool:
        return version in self.state.read().components.get(component_id, _EMPTY).bad

    # ------------------------------------------------------------------ check
    async def _load_manifest(self, channel: Channel) -> UpdateManifest:
        st = self.state.read()
        cache = self.staging / f"manifest-{channel.value}.json"
        etag = st.etags.get(channel.value) if cache.exists() else None
        last_seq = st.sequences.get(channel.value, 0)
        try:
            fetched = await self.source.fetch_manifest(channel, etag)
        except DownloadError:
            if cache.exists():  # offline: the last VERIFIED manifest is still good
                return verify_manifest(
                    cache.read_bytes(), self.trust, expected_channel=channel, now=self._clock(), last_sequence=last_seq
                )
            raise
        raw = cache.read_bytes() if fetched is None else fetched.raw
        manifest = verify_manifest(raw, self.trust, expected_channel=channel, now=self._clock(), last_sequence=last_seq)
        if fetched is not None:
            tmp = cache.with_name(cache.name + ".tmp")
            tmp.write_bytes(raw)
            os.replace(tmp, cache)
        with self.state.transaction() as s:
            s.sequences[channel.value] = max(s.sequences.get(channel.value, 0), manifest.sequence)
            if fetched is not None and fetched.etag:
                s.etags[channel.value] = fetched.etag
        return manifest

    async def verified_raw(self, channel: Channel) -> bytes:
        """The latest signature-verified envelope bytes for ``channel`` (for relaying to clients, which verify again)."""
        await self._load_manifest(channel)
        return (self.staging / f"manifest-{channel.value}.json").read_bytes()

    async def check(self) -> CheckResult:
        async with self._check_lock:
            if self._before_check:
                try:
                    await self._before_check()
                except Exception:
                    logger.exception("before_check hook failed")
            installed = await self.installed_versions()
            errors: dict[str, str] = {}
            manifests: dict[Channel, UpdateManifest] = {}
            for ch in self.settings.channels_in_use(list(installed)):
                try:
                    manifests[ch] = await self._load_manifest(ch)
                except UpdateError as exc:
                    errors[ch.value] = f"{exc.code}: {exc}"
                    logger.warning("update check (%s) failed: %s", ch.value, exc)
                    await self._publish("update.check_failed", channel=ch.value, code=exc.code, error=str(exc))
                except Exception as exc:  # pragma: no cover - defensive
                    errors[ch.value] = f"error: {exc}"
                    logger.exception("update check (%s) crashed", ch.value)
            self._manifests = manifests
            result = self._select(installed, manifests)
            result.errors = errors
            result.checked_at = self._clock()
            with self.state.transaction() as s:
                s.last_check_at = result.checked_at
                s.last_check_error = "; ".join(errors.values()) or None
                for cid, ver in installed.items():
                    if ver is not None:
                        s.component(cid).installed = ver
            for c in result.candidates:
                await self._publish(
                    "update.available",
                    component=c.component_id,
                    version=c.version,
                    installed=c.installed,
                    channel=c.release.channel.value,
                    summary=c.release.changelog.summary,
                    breaking=c.release.changelog.breaking,
                )
            self.last_result = result
            return result

    def _select(self, installed: Mapping[str, str | None], manifests: Mapping[Channel, UpdateManifest]) -> CheckResult:
        st = self.state.read()
        candidates, rejections = select_updates(
            manifests,
            settings=self.settings,
            platform=self.platform,
            arch=self.arch,
            installed=installed,
            context_versions=self._context() if self._context else None,
            bad=lambda c, v: v in st.components.get(c, _EMPTY).bad,
            device_id=st.install_id,
        )
        return CheckResult(candidates, rejections, {}, self.last_result.checked_at)

    # ------------------------------------------------------------------ download
    def _download_path(self, c: Candidate) -> Path:
        return self.staging / "downloads" / _dirname(c.component_id) / f"{c.version}-{_safe_name(c.artifact.url)}"

    async def download(self, c: Candidate) -> Path | None:
        installer = self._installer(c.component_id)
        if not installer.needs_download:
            return None
        async with self._lock(c.component_id):
            return await self._download_locked(c)

    async def _download_locked(self, c: Candidate) -> Path:
        dest = self._download_path(c)
        comp = self.state.read().components.get(c.component_id, _EMPTY)
        if comp.staged and comp.staged.version == c.version and dest.exists():
            try:
                verify_file(dest, c.artifact.sha256, c.artifact.size)  # a kept download is re-verified, always
                return dest
            except IntegrityError:
                dest.unlink(missing_ok=True)

        def progress(done: int, total: int) -> None:
            self.progress[c.component_id] = {"done": done, "total": total}

        await self._publish("update.downloading", component=c.component_id, version=c.version)
        try:
            await self.source.download(c.artifact, dest, progress)
            verify_file(dest, c.artifact.sha256, c.artifact.size)
        except (IntegrityError, DownloadError) as exc:
            dest.unlink(missing_ok=True)
            await self._fail(c.component_id, c.version, exc)
            raise
        finally:
            self.progress.pop(c.component_id, None)
        with self.state.transaction() as s:
            s.component(c.component_id).staged = StagedUpdate(
                version=c.version, path=str(dest), sha256=c.artifact.sha256, size=c.artifact.size, at=self._clock()
            )
            s.component(c.component_id).log("downloaded", c.version)
        await self._publish("update.downloaded", component=c.component_id, version=c.version)
        return dest

    # ------------------------------------------------------------------ install / confirm / rollback
    def _installer(self, component_id: str) -> Installer:
        inst = self.installers.get(component_id)
        if inst is None:
            raise PolicyBlocked(f"{component_id} is not installed by this updater (it is only reported)")
        return inst

    async def install(self, c: Candidate) -> InstallResult:
        policy = self.settings.policy_for(c.component_id)
        if not policy.enabled or not c.installable:
            raise PolicyBlocked(f"updates of {c.component_id} are not allowed here")
        installer = self._installer(c.component_id)
        async with self._lock(c.component_id):
            comp = self.state.read().components.get(c.component_id, _EMPTY)
            if comp.pending:
                raise PolicyBlocked(f"{c.component_id} {comp.pending.version} is still awaiting confirmation")
            if c.version in comp.bad:
                raise PolicyBlocked(f"{c.component_id} {c.version} failed before and was rolled back")
            file = await self._download_locked(c) if installer.needs_download else None
            await self._publish("update.installing", component=c.component_id, version=c.version)
            try:
                await installer.stage(c.release, c.artifact, file)
            except Exception as exc:
                await self._fail(c.component_id, c.version, exc)
                if isinstance(exc, UpdateError):
                    raise
                raise InstallError(str(exc)) from exc
            previous = await installer.current_version()
            now = self._clock()
            with self.state.transaction() as s:  # write-ahead: BEFORE anything switches
                cs = s.component(c.component_id)
                cs.pending = PendingConfirm(
                    version=c.version,
                    previous=previous,
                    activated_at=now,
                    deadline=now + timedelta(seconds=self.settings.confirm_timeout_seconds),
                    restart_required=installer.requires_restart,
                )
                cs.log("activating", c.version, f"from {previous}")
            try:
                await installer.activate(c.release, previous)
            except Exception as exc:  # noqa: BLE001 - boundary: an activation failure rolls back and is reported
                logger.error("activating %s %s failed: %s", c.component_id, c.version, exc)
                await self._rollback_locked(c.component_id, f"activation failed: {exc}", restart=False)
                return InstallResult(c.component_id, c.version, "rolled_back", str(exc))
            await self._publish(
                "update.installed",
                component=c.component_id,
                version=c.version,
                previous=previous,
                restart_required=installer.requires_restart,
            )
            if installer.requires_restart:
                if self._restart:
                    await self._restart("update", [c.component_id])
                    await self._publish("update.restart_requested", component=c.component_id)
                return InstallResult(c.component_id, c.version, "restart_pending")
            healthy = False
            try:
                healthy = await installer.health(c.release) and (not self._probe or await self._probe(c.component_id))
            except Exception as exc:  # noqa: BLE001 - boundary: a failed health check counts as unhealthy
                logger.error("health check of %s failed: %s", c.component_id, exc)
            if healthy:
                await self._confirm_locked(c.component_id)
                return InstallResult(c.component_id, c.version, "confirmed")
            await self._rollback_locked(c.component_id, "health check failed after the update", restart=False)
            return InstallResult(c.component_id, c.version, "rolled_back", "health check failed")

    async def bootstrap(self, component_id: str) -> InstallResult:
        """First install of a component this installer manages but that is not installed yet."""
        installer = self._installer(component_id)
        if await installer.current_version() is not None:
            raise PolicyBlocked(f"{component_id} is already installed")
        manifests = {ch: await self._load_manifest(ch) for ch in self.settings.channels_in_use([component_id])}
        cands, rej = select_updates(
            manifests,
            settings=self.settings,
            platform=self.platform,
            arch=self.arch,
            installed={component_id: "0.0.0"},
            context_versions=self._context() if self._context else None,
            device_id=self.state.read().install_id,
        )
        if not cands:
            raise PolicyBlocked(f"no installable release of {component_id}: " + "; ".join(r.reason for r in rej))
        return await self.install(cands[0])

    async def confirm(self, component_id: str) -> None:
        async with self._lock(component_id):
            await self._confirm_locked(component_id)

    async def _confirm_locked(self, component_id: str) -> None:
        with self.state.transaction() as s:
            cs = s.component(component_id)
            if not cs.pending:
                return
            version, previous = cs.pending.version, cs.pending.previous
            cs.installed, cs.previous, cs.pending = version, previous, None
            if cs.staged:
                Path(cs.staged.path).unlink(missing_ok=True)
            cs.staged = None
            cs.failures.pop(version, None)
            cs.last_error = None
            cs.log("confirmed", version)
        keep = {v for v in (version, previous) if v}
        inst = self.installers.get(component_id)
        if inst:
            try:
                await inst.cleanup(keep)
            except Exception:
                logger.exception("cleanup after update failed")
        logger.info("%s %s confirmed", component_id, version)
        await self._publish("update.confirmed", component=component_id, version=version)

    async def rollback(self, component_id: str, reason: str = "requested by the user") -> bool:
        async with self._lock(component_id):
            return await self._rollback_locked(component_id, reason, restart=True)

    async def _rollback_locked(self, component_id: str, reason: str, *, restart: bool) -> bool:
        st = self.state.read().components.get(component_id, _EMPTY)
        failed = st.pending.version if st.pending else st.installed
        target = st.pending.previous if st.pending else st.previous
        installer = self._installer(component_id)
        if failed is None or target is None:
            with self.state.transaction() as s:
                cs = s.component(component_id)
                cs.pending, cs.last_error = None, f"cannot roll back ({reason}): no earlier version is known"
                if failed:
                    cs.bad[failed] = BadVersion(reason=reason, at=self._clock())
            await self._publish(
                "update.failed", component=component_id, version=failed, error=reason, rolled_back=False
            )
            return False
        try:
            await installer.rollback(target, failed)
        except Exception as exc:
            logger.exception("ROLLBACK of %s to %s FAILED", component_id, target)
            with self.state.transaction() as s:
                s.component(component_id).last_error = f"rollback to {target} failed: {exc}"
                s.component(component_id).log("rollback_failed", target, str(exc))
            await self._publish(
                "update.failed", component=component_id, version=failed, error=str(exc), rolled_back=False
            )
            return False
        with self.state.transaction() as s:
            cs = s.component(component_id)
            cs.bad[failed] = BadVersion(reason=reason, at=self._clock())
            cs.installed, cs.previous, cs.pending = target, None, None
            if cs.staged:
                Path(cs.staged.path).unlink(missing_ok=True)
            cs.staged, cs.last_error = None, reason
            cs.log("rolled_back", failed, f"to {target}: {reason}")
        logger.warning("%s rolled back %s -> %s (%s)", component_id, failed, target, reason)
        await self._publish(
            "update.rolled_back", component=component_id, version=failed, restored=target, reason=reason
        )
        if restart and installer.requires_restart and self._restart:
            await self._restart("rollback", [component_id])
        return True

    async def _fail(self, component_id: str, version: str, exc: BaseException) -> None:
        now = self._clock()
        with self.state.transaction() as s:
            cs = s.component(component_id)
            n = cs.failures.get(version, 0) + 1
            cs.failures[version] = n
            cs.last_error = f"{version}: {exc}"
            if n >= _BACKOFF_DOUBLING_FROM_FAILURE:  # 1h, 2h, 4h ... capped at a day
                cs.retry_after[version] = now + timedelta(hours=min(24, 2 ** (n - 2)))
            cs.log("failed", version, str(exc))
        logger.warning("update of %s to %s failed: %s", component_id, version, exc)
        await self._publish(
            "update.failed", component=component_id, version=version, error=str(exc), code=getattr(exc, "code", "error")
        )

    # ------------------------------------------------------------------ startup / confirmation watch
    async def startup(self) -> StartupReport:
        """Call once, early, in the NEW process. Decides: keep going, or roll back right now."""
        report = StartupReport()
        launcher = os.environ.get(LAUNCHER_ENV) == "1"  # the launcher already counted this boot
        for cid in [c for c, cs in self.state.read().components.items() if cs.pending]:
            if cid not in self.installers:
                continue
            now = self._clock()
            with self.state.transaction() as s:
                p = s.component(cid).pending
                if p is None:
                    continue
                if not launcher:
                    p.boot_attempts += 1
                if p.boot_attempts <= 1:
                    p.deadline = now + timedelta(seconds=self.settings.confirm_timeout_seconds)
                attempts, expired = p.boot_attempts, now > p.deadline and p.boot_attempts > 1
            if attempts > self.settings.max_boot_attempts or expired:
                why = (
                    f"{attempts} starts without confirmation"
                    if attempts > self.settings.max_boot_attempts
                    else "the new version never confirmed it was healthy"
                )
                if await self.rollback(cid, why):
                    report.rolled_back.append(cid)
            else:
                report.awaiting_confirmation.append(cid)
        return report

    async def watch_pending(self, stop: asyncio.Event) -> None:
        """Confirm a pending update once healthy; roll back if it is not healthy before the deadline."""
        waited = 0.0
        while not stop.is_set():
            pending = {c: cs.pending for c, cs in self.state.read().components.items() if cs.pending}
            if not pending:
                await self._wait(stop, 5.0)  # stay alive: an install may start later
                continue
            for cid, p in pending.items():
                inst = self.installers.get(cid)
                if inst is None:
                    continue
                if inst.requires_restart and p.boot_attempts < 1:
                    continue  # the NEW version has not started yet: it cannot be confirmed by the old process
                healthy = False
                if self._probe:
                    try:
                        healthy = await self._probe(cid)
                    except Exception:  # noqa: BLE001 - a failing probe counts as unhealthy
                        healthy = False
                else:
                    healthy = waited >= self.settings.confirm_after_seconds
                if healthy:
                    await self.confirm(cid)
                elif self._clock() > p.deadline:
                    await self.rollback(cid, "health check did not pass before the deadline")
            await self._wait(stop, 2.0 if self._probe else 1.0)
            waited += 2.0 if self._probe else 1.0

    # ------------------------------------------------------------------ background loop
    def wake(self) -> None:
        """Ask the loop to run a cycle now (e.g. the user pressed 'check for updates')."""
        self._wake.set()

    async def _wait(self, stop: asyncio.Event, seconds: float) -> None:
        waiters = [
            asyncio.ensure_future(stop.wait()),
            asyncio.ensure_future(self._wake.wait()),
            asyncio.ensure_future(self._sleep(seconds)),
        ]
        try:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for w in waiters:
                w.cancel()
            await asyncio.gather(*waiters, return_exceptions=True)
        self._wake.clear()

    def next_delay(self, failures: int = 0) -> float:
        base = self.settings.check_interval_hours * 3600
        if failures:
            base = min(base, 60 * 2 ** min(failures, 10))
        spread = self.settings.jitter
        return max(1.0, base * (1 - spread + 2 * spread * self._rng()))

    async def run_forever(self, stop: asyncio.Event, *, initial_delay: float = 30.0) -> None:
        if not self.settings.enabled:
            logger.info("updates are disabled")
            return
        watcher = asyncio.create_task(self.watch_pending(stop))
        failures = 0
        delay = initial_delay * (0.5 + self._rng())
        try:
            while not stop.is_set():
                await self._wait(stop, delay)
                if stop.is_set():
                    break
                try:
                    await self.run_cycle()
                    failures = 0
                except Exception:
                    failures += 1
                    logger.exception("update cycle failed")
                delay = self.next_delay(failures)
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)

    async def _install_allowed_now(self) -> bool:
        w = self.settings.install_window
        if w and not w.allows(self._clock()):
            return False
        if self._can_install_now:
            r = self._can_install_now()
            return bool(await r if inspect.isawaitable(r) else r)
        return True

    @staticmethod
    def _order(cands: list[Candidate]) -> list[Candidate]:
        """A release that requires another component that is also updating goes after it."""
        ids = {c.component_id for c in cands}
        done: list[Candidate] = []
        left = list(cands)
        while left:
            for c in left:
                if not (set(c.release.requires) & ids) - {d.component_id for d in done} - {c.component_id}:
                    done.append(c)
                    left.remove(c)
                    break
            else:
                done.extend(left)
                break
        return done

    async def run_cycle(self) -> CheckResult:
        """One pass: check, then download and install what the policy allows."""
        result = await self.check()
        now = self._clock()
        for _ in range(5):  # re-select: an install may unblock another
            progressed = False
            for c in self._order(result.candidates):
                if not c.installable:
                    continue
                pol = self.settings.policy_for(c.component_id)
                cs = self.state.read().components.get(c.component_id, _EMPTY)
                if cs.pending or cs.retry_after.get(c.version, now) > now:
                    continue
                try:
                    if pol.auto_download:
                        await self.download(c)
                    if pol.auto_install and await self._install_allowed_now():
                        r = await self.install(c)
                        progressed = progressed or r.status == "confirmed"
                        if r.status == "restart_pending":
                            return result  # the process is about to restart
                except PolicyBlocked as exc:
                    logger.info("update of %s held back: %s", c.component_id, exc)
                except UpdateError as exc:
                    logger.warning("update of %s failed: %s", c.component_id, exc)
            if not progressed:
                break
            result = self._select(await self.installed_versions(), self._manifests)
        self.last_result = result
        return result

    # ------------------------------------------------------------------ status
    async def status(self) -> dict[str, Any]:
        st = self.state.read()
        installed = await self.installed_versions()
        comps: dict[str, Any] = {}
        avail = {c.component_id: c for c in self.last_result.candidates}
        for cid in sorted(set(installed) | set(st.components)):
            cs = st.components.get(cid, _EMPTY)
            c = avail.get(cid)
            comps[cid] = {
                "installed": installed.get(cid) or cs.installed,
                "previous": cs.previous,
                "channel": self.settings.channel_for(cid).value,
                "managed": cid in self.installers,
                "pending": cs.pending.model_dump(mode="json") if cs.pending else None,
                "staged": cs.staged.version if cs.staged else None,
                "available": None
                if c is None
                else {
                    "version": c.version,
                    "channel": c.release.channel.value,
                    "installable": c.installable,
                    "summary": c.release.changelog.summary,
                    "breaking": c.release.changelog.breaking,
                    "restart": c.release.restart,
                },
                "known_bad": sorted(cs.bad),
                "last_error": cs.last_error,
                "history": [h.model_dump(mode="json") for h in cs.history[-5:]],
            }
        return {
            "enabled": self.settings.enabled,
            "channel": self.settings.channel.value,
            "last_check_at": st.last_check_at.isoformat() if st.last_check_at else None,
            "last_check_error": st.last_check_error,
            "trusted_keys": self.trust.key_ids,
            "rejections": [r.__dict__ for r in self.last_result.rejections],
            "components": comps,
        }


from .state import ComponentState as _CS  # noqa: E402

_BACKOFF_DOUBLING_FROM_FAILURE = 2  # failure count from which the retry wait doubles

_EMPTY = _CS()
