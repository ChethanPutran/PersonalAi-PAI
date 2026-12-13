"""Shared test fixtures: signed manifests, tar archives, an in-memory source."""

from __future__ import annotations

import hashlib
import io
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pai_update.crypto import Signer, TrustStore, generate_keypair, make_envelope
from pai_update.models import Artifact, ComponentRelease, UpdateManifest
from pai_update.source import FetchedManifest
from pai_update.versioning import Channel, release_channel

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def new_signer() -> Signer:
    seed, _pub, _kid = generate_keypair()
    return Signer.from_seed_b64(seed)


def trust_for(*signers: Signer, threshold: int = 1) -> TrustStore:
    return TrustStore({s.key_id: s.public_b64() for s in signers}, threshold=threshold)


def tar_gz(files: dict[str, bytes | str], *, exec_names: tuple = ()) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            raw = data.encode() if isinstance(data, str) else data
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            info.mode = 0o755 if name in exec_names else 0o644
            tar.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


def artifact_for(blob: bytes, *, platform="linux", arch="any", fmt="tar.gz", name="pkg.tar.gz") -> Artifact:
    return Artifact(
        platform=platform,
        arch=arch,
        format=fmt,
        url=f"https://github.com/o/r/releases/download/x/{name}",
        sha256=hashlib.sha256(blob).hexdigest(),
        size=len(blob),
    )


def release(component: str, version: str, blob: bytes, **kw) -> ComponentRelease:
    art = kw.pop("artifact", None) or artifact_for(blob, name=f"{component.replace(':', '_')}-{version}.tar.gz")
    return ComponentRelease(id=component, version=version, channel=release_channel(version), artifacts=[art], **kw)


def manifest(
    channel: Channel,
    releases: list[ComponentRelease],
    *,
    sequence: int = 1,
    generated: datetime = NOW - timedelta(hours=1),
    ttl: timedelta = timedelta(days=30),
) -> UpdateManifest:
    return UpdateManifest(
        schema_version=1,
        channel=channel,
        sequence=sequence,
        generated_at=generated,
        expires_at=generated + ttl,
        repository="o/r",
        components=releases,
    )


def signed(m: UpdateManifest, *signers: Signer) -> bytes:
    return make_envelope(m, signers).model_dump_json().encode()


class FakeSource:
    """Serves signed manifests and artifact bytes from memory, like GitHub would."""

    def __init__(self) -> None:
        self.manifests: dict[Channel, bytes] = {}
        self.blobs: dict[str, bytes] = {}
        self.fetches = 0
        self.downloads = 0
        self.offline = False

    def publish(self, channel: Channel, raw: bytes) -> None:
        self.manifests[channel] = raw

    def serve(self, art: Artifact, blob: bytes) -> None:
        self.blobs[art.url] = blob

    async def fetch_manifest(self, channel: Channel, etag: str | None = None) -> FetchedManifest | None:
        from pai_update.errors import DownloadError, ManifestError

        self.fetches += 1
        if self.offline:
            raise DownloadError("network is down")
        if channel not in self.manifests:
            raise ManifestError("nothing published")
        return FetchedManifest(self.manifests[channel], None)

    async def download(self, artifact, dest: Path, progress=None) -> Path:
        from pai_update.errors import DownloadError

        self.downloads += 1
        if self.offline:
            raise DownloadError("network is down")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self.blobs[artifact.url])
        return dest
