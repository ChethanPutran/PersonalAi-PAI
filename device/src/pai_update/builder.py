"""Publisher side: turn ``component.json`` descriptors into signed per-channel manifests.

Each release job writes one descriptor next to its artifacts (see ``tool.describe``). The manifest job collects
every descriptor, builds ``stable.json`` / ``beta.json`` / ``dev.json`` (a channel lists its own releases plus the
more stable ones, newest few per component), signs them, and SELF-CHECKS each file with the same code clients use
before anything is uploaded: a bad file never leaves CI.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence

from .crypto import Signer, TrustStore, make_envelope, verify_manifest
from .errors import ManifestError
from .models import SCHEMA_VERSION, ComponentRelease, UpdateManifest
from .versioning import Channel, channel_allows, require_version

DEFAULT_VALIDITY_DAYS = 30        # clients refuse an expired manifest; the scheduled refresh job re-signs weekly
KEEP_PER_COMPONENT = 3            # newest releases kept per component (enables rollback targets and pins)


def component_for_tag(tag: str) -> tuple[str, str]:
    """``app/v1.2.0`` -> ("app", "1.2.0"); ``plugin/desktop/v1.0.0`` -> ("plugin:desktop", "1.0.0")."""
    parts = tag.strip("/").split("/")
    if not parts[-1].startswith("v"):
        raise ManifestError(f"not a release tag: {tag!r}")
    version = parts[-1][1:]
    if len(parts) == 2 and parts[0] in ("app", "backend", "agent"):
        return parts[0], version
    if len(parts) == 3 and parts[0] in ("plugin", "service"):
        return f"{parts[0]}:{parts[1]}", version
    raise ManifestError(f"not a release tag: {tag!r}")


def load_descriptors(root: Path, *, repository: str = "", require_tag_dirs: bool = False) -> List[ComponentRelease]:
    """Every ``component.json`` below ``root``; a descriptor may hold one release or a list.

    A descriptor is ATTACKER-CONTROLLED data when it comes from a mutable GitHub release, so the signer insists that
    (``require_tag_dirs``) it sits in a folder named after its release tag and describes exactly that component and
    version, and (``repository``) that every artifact URL is one of this repository's own release downloads.
    """
    out: List[ComponentRelease] = []
    prefix = f"https://github.com/{repository}/releases/download/" if repository else ""
    for path in sorted(root.rglob("component.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            items = data if isinstance(data, list) else [data]
            releases = [ComponentRelease.model_validate(i) for i in items]
            if require_tag_dirs:
                cid, ver = component_for_tag(path.parent.relative_to(root).as_posix())
                for r in releases:
                    if r.id != cid or str(require_version(r.version)) != str(require_version(ver)):
                        raise ManifestError(f"descriptor says {r.id} {r.version} but its release tag is {cid} {ver}")
            if prefix:
                for r in releases:
                    for a in r.artifacts:
                        if a.format != "oci" and not a.url.startswith(prefix):
                            raise ManifestError(f"{r.id} {r.version}: artifact URL is outside {prefix}")
            out.extend(releases)
        except ManifestError:
            raise
        except Exception as exc:
            raise ManifestError(f"{path}: invalid descriptor: {exc}") from exc
    return out


def apply_rollout(releases: Sequence[ComponentRelease], overrides: Mapping[str, Mapping[str, int]]) -> None:
    """``overrides``: {"app": {"1.2.0": 25}} sets the staged-rollout percent without rebuilding anything."""
    for rel in releases:
        pct = overrides.get(rel.id, {}).get(rel.version)
        if pct is not None:
            if not 0 <= int(pct) <= 100:
                raise ManifestError(f"rollout for {rel.id} {rel.version} must be 0-100")
            rel.rollout.percent = int(pct)


def _dedupe(releases: Iterable[ComponentRelease]) -> List[ComponentRelease]:
    seen: Dict[tuple, ComponentRelease] = {}
    for r in releases:
        key = (r.id, str(require_version(r.version)))
        if key in seen and seen[key].model_dump() != r.model_dump():
            raise ManifestError(f"{r.id} {r.version} is described twice with different content")
        seen[key] = r
    return list(seen.values())


def select_for_channel(releases: Sequence[ComponentRelease], channel: Channel, keep: int = KEEP_PER_COMPONENT
                       ) -> List[ComponentRelease]:
    by_id: Dict[str, List[ComponentRelease]] = {}
    for r in releases:
        if channel_allows(channel, r.channel):
            by_id.setdefault(r.id, []).append(r)
    chosen: List[ComponentRelease] = []
    for rels in by_id.values():
        rels.sort(key=lambda r: require_version(r.version), reverse=True)
        chosen.extend(rels[:keep])
    return sorted(chosen, key=lambda r: (r.id, str(require_version(r.version))))


def build_manifest(releases: Sequence[ComponentRelease], channel: Channel, *, repository: str,
                   previous_sequence: int = 0, now: Optional[datetime] = None,
                   validity_days: int = DEFAULT_VALIDITY_DAYS) -> UpdateManifest:
    now = now or datetime.now(timezone.utc)
    if previous_sequence > int(now.timestamp()) + 86400:
        raise ManifestError(f"previous sequence {previous_sequence} is implausibly far in the future; refusing to build on it")
    sequence = max(int(now.timestamp()), previous_sequence + 1)       # strictly increasing, even if the clock is off
    return UpdateManifest(
        schema_version=SCHEMA_VERSION, channel=channel, sequence=sequence, generated_at=now,
        expires_at=now + timedelta(days=validity_days), repository=repository,
        components=select_for_channel(_dedupe(releases), channel))


def build_all(releases: Sequence[ComponentRelease], signers: Sequence[Signer], trust: TrustStore, *,
              repository: str, out_dir: Path, previous: Optional[Mapping[str, int]] = None,
              now: Optional[datetime] = None, validity_days: int = DEFAULT_VALIDITY_DAYS) -> Dict[str, Path]:
    """Write ``<channel>.json`` for every channel. Raises (writing nothing further) if a file would not verify."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: Dict[str, Path] = {}
    for channel in Channel:
        manifest = build_manifest(releases, channel, repository=repository, now=now, validity_days=validity_days,
                                  previous_sequence=int((previous or {}).get(channel.value, 0)))
        raw = make_envelope(manifest, signers).model_dump_json().encode()
        verify_manifest(raw, trust, expected_channel=channel, now=now,
                        last_sequence=int((previous or {}).get(channel.value, 0)) + 1)     # the clients' own check
        path = out_dir / f"{channel.value}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_bytes(raw)
        tmp.replace(path)
        written[channel.value] = path
    return written
