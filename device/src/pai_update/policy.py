"""Which release, if any, should a component move to? Pure functions: no I/O, easy to test.

A release is rejected (with a stable reason code) when it is not newer, is outside the component's channel, violates
the user's pin / max version, needs a newer updater, depends on a component version this host does not have, is known
bad (a previous install of it was rolled back), has no artifact for this platform, or this device is not yet inside
its staged-rollout percentage. The newest release that survives is the candidate.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Dict, List, Mapping, Optional, Tuple

from packaging.specifiers import SpecifierSet

from .models import UPDATER_PROTOCOL, Artifact, ComponentRelease, UpdateManifest
from .settings import UpdateSettings
from .versioning import Channel, channel_allows, is_newer, parse_version, require_version


@dataclass(frozen=True)
class Candidate:
    release: ComponentRelease
    artifact: Artifact
    installed: Optional[str]
    channel: Channel                  # the channel the component follows
    installable: bool = True          # False when the component is managed by something else (reported only)

    @property
    def component_id(self) -> str:
        return self.release.id

    @property
    def version(self) -> str:
        return self.release.version


@dataclass(frozen=True)
class Rejection:
    component_id: str
    version: str
    code: str
    reason: str


def rollout_bucket(device_id: str, component_id: str, version: str, salt: str = "") -> int:
    """Stable 0..99 bucket for this device and release (the same device always gets the same answer)."""
    digest = hashlib.sha256(f"{salt}|{device_id}|{component_id}|{version}".encode()).digest()
    return int.from_bytes(digest[:4], "big") % 100


def requires_problem(release: ComponentRelease, known: Mapping[str, Optional[str]]) -> Optional[Tuple[str, str]]:
    for comp, spec in release.requires.items():
        have = known.get(comp)
        if have is None or parse_version(have) is None:
            return "requires_unknown", f"needs {comp} {spec} but its version is not known on this device"
        if not SpecifierSet(spec, prereleases=True).contains(require_version(have)):
            return "requires_unsatisfied", f"needs {comp} {spec}, found {have}"
    return None


def select_updates(
    manifests: Mapping[Channel, UpdateManifest],
    *,
    settings: UpdateSettings,
    platform: str,
    arch: str,
    installed: Mapping[str, Optional[str]],
    context_versions: Optional[Mapping[str, str]] = None,
    bad: Optional[Callable[[str, str], bool]] = None,
    device_id: str = "",
) -> Tuple[List[Candidate], List[Rejection]]:
    """-> (candidates, rejections). ``installed`` lists the components this host manages and their versions."""
    known: Dict[str, Optional[str]] = {**(context_versions or {}), **installed}
    candidates: List[Candidate] = []
    rejections: List[Rejection] = []

    for component_id, current in installed.items():
        policy = settings.policy_for(component_id)
        if not policy.enabled or current is None:
            continue
        channel = settings.channel_for(component_id)
        manifest = manifests.get(channel)
        if manifest is None:
            continue
        for release in manifest.releases_for(component_id):             # newest first
            if not is_newer(release.version, current):
                break                                                   # sorted: nothing newer follows
            def reject(code: str, reason: str) -> None:
                rejections.append(Rejection(component_id, release.version, code, reason))

            if not channel_allows(channel, release.channel):
                reject("channel", f"{release.channel.value} release on the {channel.value} channel")
                continue
            if policy.pin and release.version != policy.pin:
                reject("pinned", f"pinned to {policy.pin}")
                continue
            if policy.max_version and require_version(release.version) > require_version(policy.max_version):
                reject("above_max", f"above the allowed maximum {policy.max_version}")
                continue
            if release.min_updater > UPDATER_PROTOCOL:
                reject("updater_too_old", f"needs updater protocol {release.min_updater}, have {UPDATER_PROTOCOL}")
                continue
            if bad and bad(component_id, release.version):
                reject("known_bad", "an earlier install of this version failed and was rolled back")
                continue
            problem = requires_problem(release, known)
            if problem:
                reject(*problem)
                continue
            artifact = release.artifact_for(platform, arch)
            if artifact is None:
                reject("no_artifact", f"no artifact for {platform}/{arch}")
                continue
            if release.rollout.percent < 100 and \
                    rollout_bucket(device_id, component_id, release.version, release.rollout.salt) >= release.rollout.percent:
                reject("rollout", f"staged rollout at {release.rollout.percent}%, not this device yet")
                continue
            candidates.append(Candidate(release, artifact, current, channel,
                                        installable=policy.managed_by == "self"))
            break
    return candidates, rejections
