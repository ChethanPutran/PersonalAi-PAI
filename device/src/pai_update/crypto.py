"""Ed25519 signing and verification of update manifests.

Trust model
  * The publisher (CI) holds a private key; clients hold only PUBLIC keys. A client with no trusted key refuses every
    update (fail closed): `NoTrustedKeys`.
  * A manifest is accepted when at least ``threshold`` DISTINCT trusted, non-revoked keys signed it.
  * Keys rotate by shipping the new public key in a release signed by the old one, then signing with both for a
    while; a leaked key is added to ``revoked`` (a client setting, or a release's built-in list).
  * The signature covers ``DOMAIN + payload``; the domain prefix stops a signature made for something else from being
    replayed as a manifest.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from .errors import ExpiredError, ManifestError, NoTrustedKeys, ReplayError, SignatureError
from .models import ENVELOPE_FORMAT, SCHEMA_VERSION, Envelope, Signature, UpdateManifest
from .versioning import Channel

DOMAIN = b"pai-update-manifest/v1\n"
MAX_ENVELOPE_BYTES = 4 * 1024 * 1024
CLOCK_SKEW_SECONDS = 24 * 3600          # devices with a wrong clock must not be locked out for small errors


def _b64d(value: str, what: str) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ManifestError(f"{what} is not valid base64") from exc


def key_id_of(public_raw: bytes) -> str:
    return hashlib.sha256(public_raw).hexdigest()[:16]


def generate_keypair() -> Tuple[str, str, str]:
    """-> (private seed b64, public key b64, key id). The private seed belongs in a CI secret, never in git."""
    priv = Ed25519PrivateKey.generate()
    seed = priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    pub = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(seed).decode(), base64.b64encode(pub).decode(), key_id_of(pub)


@dataclass(frozen=True)
class Signer:
    key_id: str
    _key: Ed25519PrivateKey

    @classmethod
    def from_seed_b64(cls, seed_b64: str) -> "Signer":
        seed = _b64d(seed_b64.strip(), "signing key")
        if len(seed) != 32:
            raise ValueError("an Ed25519 signing seed is 32 bytes")
        key = Ed25519PrivateKey.from_private_bytes(seed)
        pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        return cls(key_id_of(pub), key)

    @classmethod
    def from_env(cls, name: str = "PAI_UPDATE_SIGNING_KEY") -> "Signer":
        value = os.environ.get(name, "")
        if not value:
            raise ValueError(f"{name} is not set")
        return cls.from_seed_b64(value)

    def public_b64(self) -> str:
        raw = self._key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        return base64.b64encode(raw).decode()

    def sign(self, payload: bytes) -> Signature:
        return Signature(keyid=self.key_id, sig=base64.b64encode(self._key.sign(DOMAIN + payload)).decode())


def canonical_payload(manifest: UpdateManifest) -> bytes:
    return json.dumps(manifest.model_dump(mode="json"), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True).encode()


def make_envelope(manifest: UpdateManifest, signers: Iterable[Signer]) -> Envelope:
    payload = canonical_payload(manifest)
    sigs = [s.sign(payload) for s in signers]
    if not sigs:
        raise ValueError("at least one signer is required")
    return Envelope(format=ENVELOPE_FORMAT, payload=base64.b64encode(payload).decode(), signatures=sigs)


class TrustStore:
    """Public keys a client trusts. ``keys`` maps key id -> base64 raw 32-byte Ed25519 public key."""

    def __init__(self, keys: Mapping[str, str], revoked: Iterable[str] = (), threshold: int = 1) -> None:
        if threshold < 1:
            raise ValueError("threshold must be at least 1")
        self.threshold = threshold
        self.revoked = frozenset(revoked)
        self._keys: Dict[str, Ed25519PublicKey] = {}
        for kid, b64 in keys.items():
            raw = _b64d(b64, f"public key {kid}")
            if len(raw) != 32:
                raise ValueError(f"public key {kid} must be 32 bytes")
            if key_id_of(raw) != kid:
                raise ValueError(f"key id {kid} does not match its public key (expected {key_id_of(raw)})")
            self._keys[kid] = Ed25519PublicKey.from_public_bytes(raw)

    @property
    def key_ids(self) -> List[str]:
        return sorted(k for k in self._keys if k not in self.revoked)

    def is_empty(self) -> bool:
        return not self.key_ids

    def verify(self, envelope: Envelope) -> bytes:
        """Return the payload bytes if enough trusted keys signed them, else raise."""
        if self.is_empty():
            raise NoTrustedKeys("no trusted update key is configured; refusing to install anything")
        if envelope.format != ENVELOPE_FORMAT:
            raise ManifestError(f"unsupported envelope format {envelope.format!r}")
        payload = _b64d(envelope.payload, "payload")
        good: set[str] = set()
        for sig in envelope.signatures:
            key = self._keys.get(sig.keyid)
            if key is None or sig.keyid in self.revoked:
                continue
            try:
                key.verify(_b64d(sig.sig, "signature"), DOMAIN + payload)
            except (InvalidSignature, ManifestError):
                continue
            good.add(sig.keyid)
        if len(good) < self.threshold:
            raise SignatureError(f"manifest is signed by {len(good)} trusted key(s); {self.threshold} required")
        return payload


def verify_manifest(
    raw: bytes,
    trust: TrustStore,
    *,
    expected_channel: Channel,
    now: Optional[datetime] = None,
    last_sequence: int = 0,
) -> UpdateManifest:
    """Parse + authenticate one channel file. Order matters: nothing in the payload is looked at before the
    signature is proven."""
    if len(raw) > MAX_ENVELOPE_BYTES:
        raise ManifestError("manifest is too large")
    try:
        envelope = Envelope.model_validate_json(raw)
    except Exception as exc:
        raise ManifestError(f"manifest envelope is malformed: {exc}") from exc
    payload = trust.verify(envelope)                                   # <- authenticity first
    try:
        head: Dict[str, Any] = json.loads(payload)
    except ValueError as exc:
        raise ManifestError("manifest payload is not JSON") from exc
    if not isinstance(head, dict) or not isinstance(head.get("schema_version"), int):
        raise ManifestError("manifest has no schema_version")
    if head["schema_version"] > SCHEMA_VERSION:
        raise ManifestError(
            f"manifest schema {head['schema_version']} is newer than this updater understands "
            f"({SCHEMA_VERSION}); update the updater first")
    try:
        manifest = UpdateManifest.model_validate(head)
    except Exception as exc:
        raise ManifestError(f"manifest is invalid: {exc}") from exc
    if manifest.channel != expected_channel:                           # channel confusion
        raise ManifestError(f"this is the {manifest.channel.value} manifest, expected {expected_channel.value}")
    now = now or datetime.now(timezone.utc)
    if manifest.expires_at < now:
        raise ExpiredError(f"manifest expired at {manifest.expires_at.isoformat()}")
    if manifest.sequence < last_sequence:
        raise ReplayError(f"manifest sequence {manifest.sequence} is older than the last one seen ({last_sequence})")
    return manifest
