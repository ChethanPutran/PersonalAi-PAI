"""Regenerates frontend/test/updates/vectors.json: cross-language test vectors for the Dart updater.

    python device/tests/update/gen_vectors.py

Uses a FIXED, PUBLIC, TEST-ONLY signing seed. Never use it for real releases. `test_vectors.py` fails when the
committed file no longer matches what the Python implementation produces, so the two languages cannot drift apart.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pai_update import crypto
from pai_update.models import Artifact, ComponentRelease, Rollout
from pai_update.policy import rollout_bucket
from pai_update.versioning import Channel, release_channel, require_version

OUT = Path(__file__).resolve().parents[3] / "frontend" / "test" / "updates" / "vectors.json"
TEST_SEED = base64.b64encode(bytes(range(32))).decode()  # public on purpose: TEST ONLY
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def _release(component, version, **kw):
    art = Artifact(
        platform="android",
        arch="any",
        format="apk",
        version_code=11,
        url=f"https://github.com/o/r/releases/download/app/v{version}/pai-{version}.apk",
        sha256="ab" * 32,
        size=1234,
    )
    return ComponentRelease(id=component, version=version, channel=release_channel(version), artifacts=[art], **kw)


def _manifest(channel=Channel.STABLE, sequence=7, releases=None, expires_days=30):
    from pai_update.models import UpdateManifest

    gen = NOW - timedelta(hours=1)
    return UpdateManifest(
        schema_version=1,
        channel=channel,
        sequence=sequence,
        generated_at=gen,
        expires_at=gen + timedelta(days=expires_days),
        repository="o/r",
        components=releases
        or [_release("app", "1.1.0", requires={"backend": ">=1.0.0"}, rollout=Rollout(percent=100))],
    )


def build() -> dict:
    signer = crypto.Signer.from_seed_b64(TEST_SEED)
    other = crypto.Signer.from_seed_b64(base64.b64encode(bytes(range(1, 33))).decode())
    keys = {signer.key_id: signer.public_b64()}

    def env_of(m, *signers):
        return json.loads(crypto.make_envelope(m, signers).model_dump_json())

    good = env_of(_manifest(), signer)
    tampered = json.loads(json.dumps(good))
    p = bytearray(base64.b64decode(tampered["payload"]))
    p[p.index(b"1.1.0"[0])] ^= 1
    tampered["payload"] = base64.b64encode(bytes(p)).decode()
    payload = base64.b64decode(good["payload"])
    no_domain = {
        **good,
        "signatures": [{"keyid": signer.key_id, "sig": base64.b64encode(signer._key.sign(payload)).decode()}],
    }
    future = json.loads(payload)
    future["schema_version"] = 99
    raw = json.dumps(future, sort_keys=True, separators=(",", ":")).encode()
    future_env = {
        "format": good["format"],
        "payload": base64.b64encode(raw).decode(),
        "signatures": [json.loads(signer.sign(raw).model_dump_json())],
    }
    now = NOW.isoformat().replace("+00:00", "Z")
    cases = [
        {
            "name": "valid",
            "channel": "stable",
            "now": now,
            "last_sequence": 0,
            "envelope": good,
            "expect": {
                "ok": True,
                "sequence": 7,
                "components": [{"id": "app", "version": "1.1.0", "channel": "stable"}],
            },
        },
        {
            "name": "same_sequence_again_is_fine",
            "channel": "stable",
            "now": now,
            "last_sequence": 7,
            "envelope": good,
            "expect": {
                "ok": True,
                "sequence": 7,
                "components": [{"id": "app", "version": "1.1.0", "channel": "stable"}],
            },
        },
        {
            "name": "tampered_payload",
            "channel": "stable",
            "now": now,
            "last_sequence": 0,
            "envelope": tampered,
            "expect": {"error": "bad_signature"},
        },
        {
            "name": "signed_by_unknown_key",
            "channel": "stable",
            "now": now,
            "last_sequence": 0,
            "envelope": env_of(_manifest(), other),
            "expect": {"error": "bad_signature"},
        },
        {
            "name": "signature_without_domain_prefix",
            "channel": "stable",
            "now": now,
            "last_sequence": 0,
            "envelope": no_domain,
            "expect": {"error": "bad_signature"},
        },
        {
            "name": "channel_confusion",
            "channel": "beta",
            "now": now,
            "last_sequence": 0,
            "envelope": good,
            "expect": {"error": "bad_manifest"},
        },
        {
            "name": "expired",
            "channel": "stable",
            "now": "2027-02-01T00:00:00Z",
            "last_sequence": 0,
            "envelope": good,
            "expect": {"error": "manifest_expired"},
        },
        {
            "name": "replayed_older_manifest",
            "channel": "stable",
            "now": now,
            "last_sequence": 8,
            "envelope": good,
            "expect": {"error": "manifest_replay"},
        },
        {
            "name": "schema_too_new",
            "channel": "stable",
            "now": now,
            "last_sequence": 0,
            "envelope": future_env,
            "expect": {"error": "bad_manifest"},
        },
        {
            "name": "garbage",
            "channel": "stable",
            "now": now,
            "last_sequence": 0,
            "envelope": {"format": "x"},
            "expect": {"error": "bad_manifest"},
        },
    ]
    versions = [
        "1.2.0",
        "v2.0.0",
        "1.2.0.post1",
        "1.3.0-beta.1",
        "1.3.0rc2",
        "1.3.0-dev.20261204",
        "1.3.0a1",
        "1.3.0.dev4",
        "1.3.0b1.dev3",
    ]
    order = ["1.3.0-dev.4", "1.3.0-beta.2", "1.3.0-rc.1", "1.3.0", "1.3.0.post1", "1.3.1", "1.10.0", "2.0.0"]
    pairs = [
        [a, b, (require_version(a) > require_version(b)) - (require_version(a) < require_version(b))]
        for a in order
        for b in order
    ]
    rollout = [
        {"device": d, "component": c, "version": v, "salt": s, "bucket": rollout_bucket(d, c, v, s)}
        for d, c, v, s in [
            ("d1", "app", "1.1.0", ""),
            ("install-abc", "app", "2.0.0-beta.1", "x"),
            ("0123456789abcdef", "plugin:browser", "1.2.3", "salt"),
        ]
    ]
    return {
        "_note": "TEST KEY ONLY. Generated by device/tests/update/gen_vectors.py; do not edit by hand.",
        "public_keys": keys,
        "domain": crypto.DOMAIN.decode(),
        "cases": cases,
        "channels": [{"version": v, "channel": release_channel(v).value} for v in versions],
        "compare": pairs,
        "rollout": rollout,
    }


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(build(), indent=1, sort_keys=True) + "\n")
    print("wrote", OUT)
