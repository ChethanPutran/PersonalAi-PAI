import base64
import hashlib
import io
import os
import tarfile
from datetime import timedelta

import pytest

from pai_update import crypto
from pai_update.errors import (ExpiredError, IntegrityError, ManifestError, NoTrustedKeys, ReplayError,
                               SignatureError, UnsafeArchiveError)
from pai_update.models import ENVELOPE_FORMAT, Artifact, ComponentRelease, Envelope
from pai_update.verify import safe_extract_tar, sha256_file, verify_file
from pai_update.versioning import Channel, channel_allows, is_newer, release_channel

from .helpers import NOW, artifact_for, manifest, new_signer, release, signed, tar_gz, trust_for


# ---------------------------------------------------------------- versions and channels
@pytest.mark.parametrize("v,ch", [
    ("1.2.0", Channel.STABLE), ("v2.0.0", Channel.STABLE), ("1.2.0.post1", Channel.STABLE),
    ("1.3.0-beta.1", Channel.BETA), ("1.3.0rc2", Channel.BETA),
    ("1.3.0-dev.20261204", Channel.DEV), ("1.3.0a1", Channel.DEV), ("1.3.0b1.dev3", Channel.DEV)])
def test_channel_is_derived_from_the_version(v, ch):
    assert release_channel(v) == ch


def test_channel_visibility():
    assert channel_allows(Channel.STABLE, Channel.STABLE)
    assert not channel_allows(Channel.STABLE, Channel.BETA)
    assert channel_allows(Channel.BETA, Channel.STABLE) and channel_allows(Channel.BETA, Channel.BETA)
    assert not channel_allows(Channel.BETA, Channel.DEV)
    assert all(channel_allows(Channel.DEV, c) for c in Channel)


def test_is_newer_orders_prereleases_before_the_final():
    assert is_newer("1.3.0", "1.3.0-beta.2") and not is_newer("1.3.0-beta.2", "1.3.0")
    assert not is_newer("garbage", "1.0.0") and not is_newer("1.0.0", None)


# ---------------------------------------------------------------- models
def test_a_release_cannot_claim_a_more_stable_channel_than_its_version():
    with pytest.raises(ValueError, match="labelled stable"):
        ComponentRelease(id="app", version="1.3.0-dev.1", channel=Channel.STABLE)


def test_artifact_rules():
    good = dict(platform="linux", format="tar.gz", sha256="a" * 64, size=1)
    Artifact(url="https://x/y.tar.gz", **good)
    with pytest.raises(ValueError, match="https"):
        Artifact(url="http://x/y.tar.gz", **good)
    with pytest.raises(ValueError, match="sha256"):
        Artifact(url="https://x/y", platform="linux", format="tar.gz", sha256="XYZ", size=1)
    with pytest.raises(ValueError, match="digest"):
        Artifact(platform="docker", format="oci", image="ghcr.io/o/i", digest="latest")
    Artifact(platform="docker", format="oci", image="ghcr.io/o/i", digest="sha256:" + "b" * 64)


def test_bad_ids_and_specifiers_are_rejected():
    with pytest.raises(ValueError):
        ComponentRelease(id="../etc", version="1.0.0", channel=Channel.STABLE)
    with pytest.raises(ValueError):
        ComponentRelease(id="app", version="1.0.0", channel=Channel.STABLE, requires={"backend": "~~1"})


def test_most_specific_artifact_wins():
    a_any = Artifact(platform="any", format="tar.gz", url="https://x/a", sha256="a" * 64, size=1)
    a_lin = Artifact(platform="linux", format="tar.gz", url="https://x/b", sha256="b" * 64, size=1)
    a_arm = Artifact(platform="linux", arch="arm64", format="tar.gz", url="https://x/c", sha256="c" * 64, size=1)
    r = ComponentRelease(id="app", version="1.0.0", channel=Channel.STABLE, artifacts=[a_any, a_lin, a_arm])
    assert r.artifact_for("linux", "arm64") is a_arm
    assert r.artifact_for("linux", "x86_64") is a_lin
    assert r.artifact_for("android", "arm64") is a_any


def test_unknown_payload_fields_are_ignored_for_forward_compatibility():
    r = ComponentRelease.model_validate({"id": "app", "version": "1.0.0", "channel": "stable", "future": 1})
    assert r.id == "app"


# ---------------------------------------------------------------- signatures
def _manifest(**kw):
    return manifest(Channel.STABLE, [release("app", "1.1.0", b"x")], **kw)


def test_a_signed_manifest_verifies():
    s = new_signer()
    m = crypto.verify_manifest(signed(_manifest(), s), trust_for(s), expected_channel=Channel.STABLE, now=NOW)
    assert m.releases_for("app")[0].version == "1.1.0"


def test_no_trusted_key_means_nothing_is_ever_accepted():
    s = new_signer()
    with pytest.raises(NoTrustedKeys):
        crypto.verify_manifest(signed(_manifest(), s), crypto.TrustStore({}), expected_channel=Channel.STABLE, now=NOW)


def test_unknown_signer_and_tampered_payload_are_rejected():
    good, evil = new_signer(), new_signer()
    with pytest.raises(SignatureError):
        crypto.verify_manifest(signed(_manifest(), evil), trust_for(good), expected_channel=Channel.STABLE, now=NOW)
    env = Envelope.model_validate_json(signed(_manifest(), good))
    payload = bytearray(base64.b64decode(env.payload))
    payload[payload.index(b"1.1.0"[0])] ^= 0x01                               # flip one bit of the signed bytes
    env.payload = base64.b64encode(bytes(payload)).decode()
    with pytest.raises(SignatureError):
        crypto.verify_manifest(env.model_dump_json().encode(), trust_for(good), expected_channel=Channel.STABLE, now=NOW)


def test_signature_without_the_domain_prefix_is_not_a_manifest_signature():
    s = new_signer()
    env = Envelope.model_validate_json(signed(_manifest(), s))
    payload = base64.b64decode(env.payload)
    raw_sig = s._key.sign(payload)                                            # signed WITHOUT DOMAIN
    env.signatures[0].sig = base64.b64encode(raw_sig).decode()
    with pytest.raises(SignatureError):
        crypto.verify_manifest(env.model_dump_json().encode(), trust_for(s), expected_channel=Channel.STABLE, now=NOW)


def test_revoked_key_is_rejected_and_threshold_needs_distinct_keys():
    a, b = new_signer(), new_signer()
    store = crypto.TrustStore({a.key_id: a.public_b64(), b.key_id: b.public_b64()}, revoked=[a.key_id])
    with pytest.raises(SignatureError):
        store.verify(Envelope.model_validate_json(signed(_manifest(), a)))
    two = crypto.TrustStore({a.key_id: a.public_b64(), b.key_id: b.public_b64()}, threshold=2)
    with pytest.raises(SignatureError):                                        # same key twice is still one key
        two.verify(Envelope.model_validate_json(signed(_manifest(), a, a)))
    two.verify(Envelope.model_validate_json(signed(_manifest(), a, b)))


def test_key_id_must_match_the_public_key():
    a, b = new_signer(), new_signer()
    with pytest.raises(ValueError, match="does not match"):
        crypto.TrustStore({a.key_id: b.public_b64()})


def test_channel_confusion_expiry_replay_and_schema():
    s = new_signer()
    trust = trust_for(s)
    beta = manifest(Channel.BETA, [release("app", "1.1.0", b"x")])
    with pytest.raises(ManifestError, match="expected stable"):                # a beta file served as stable
        crypto.verify_manifest(signed(beta, s), trust, expected_channel=Channel.STABLE, now=NOW)
    with pytest.raises(ExpiredError):
        crypto.verify_manifest(signed(_manifest(), s), trust, expected_channel=Channel.STABLE,
                               now=NOW + timedelta(days=31))
    with pytest.raises(ReplayError):
        crypto.verify_manifest(signed(_manifest(sequence=5), s), trust, expected_channel=Channel.STABLE, now=NOW,
                               last_sequence=6)
    crypto.verify_manifest(signed(_manifest(sequence=6), s), trust, expected_channel=Channel.STABLE, now=NOW,
                           last_sequence=6)                                   # the same manifest again is fine
    m = _manifest()
    env = crypto.make_envelope(m, [s])
    import json
    head = json.loads(base64.b64decode(env.payload))
    head["schema_version"] = 99
    raw = json.dumps(head, sort_keys=True, separators=(",", ":")).encode()
    env2 = Envelope(format=ENVELOPE_FORMAT, payload=base64.b64encode(raw).decode(), signatures=[s.sign(raw)])
    with pytest.raises(ManifestError, match="newer than this updater"):
        crypto.verify_manifest(env2.model_dump_json().encode(), trust, expected_channel=Channel.STABLE, now=NOW)


def test_garbage_and_oversize_input():
    s = new_signer()
    for raw in (b"", b"not json", b"{}", b'{"format":"x","payload":"!!!","signatures":[]}'):
        with pytest.raises(ManifestError):
            crypto.verify_manifest(raw, trust_for(s), expected_channel=Channel.STABLE, now=NOW)
    with pytest.raises(ManifestError, match="too large"):
        crypto.verify_manifest(b"x" * (crypto.MAX_ENVELOPE_BYTES + 1), trust_for(s),
                               expected_channel=Channel.STABLE, now=NOW)


def test_signing_key_round_trip_and_keygen():
    seed, pub, kid = crypto.generate_keypair()
    s = crypto.Signer.from_seed_b64(seed)
    assert s.key_id == kid and s.public_b64() == pub
    with pytest.raises(ValueError):
        crypto.Signer.from_seed_b64(base64.b64encode(b"short").decode())


# ---------------------------------------------------------------- integrity + archives
def test_verify_file(tmp_path):
    f = tmp_path / "a.bin"
    f.write_bytes(b"hello")
    verify_file(f, hashlib.sha256(b"hello").hexdigest(), 5)
    with pytest.raises(IntegrityError, match="size"):
        verify_file(f, hashlib.sha256(b"hello").hexdigest(), 6)
    with pytest.raises(IntegrityError, match="sha256"):
        verify_file(f, hashlib.sha256(b"hellO").hexdigest(), 5)
    assert sha256_file(f) == hashlib.sha256(b"hello").hexdigest()


def _tar(tmp_path, members):
    p = tmp_path / "t.tar.gz"
    with tarfile.open(p, "w:gz") as tar:
        for info, data in members:
            tar.addfile(info, io.BytesIO(data) if data is not None else None)
    return p


def _file(name, data=b"x", mode=0o644):
    i = tarfile.TarInfo(name)
    i.size, i.mode = len(data), mode
    return i, data


def test_extraction_keeps_the_execute_bit_and_drops_dangerous_bits(tmp_path):
    p = _tar(tmp_path, [_file("bin/run", b"#!/bin/sh\n", 0o4777), _file("lib/a.so", b"1", 0o666)])
    n = safe_extract_tar(p, tmp_path / "out")
    assert n == 2
    assert os.stat(tmp_path / "out/bin/run").st_mode & 0o7777 == 0o755
    assert os.stat(tmp_path / "out/lib/a.so").st_mode & 0o7777 == 0o644


@pytest.mark.parametrize("name", ["../evil", "/abs/evil", "a/../../evil"])
def test_path_traversal_is_refused_and_leaves_nothing_behind(tmp_path, name):
    p = _tar(tmp_path, [_file("ok.txt"), _file(name)])
    with pytest.raises(UnsafeArchiveError):
        safe_extract_tar(p, tmp_path / "out")
    assert not (tmp_path / "out").exists() and not (tmp_path / "evil").exists()


def test_symlinks_that_escape_and_writes_through_them_are_refused(tmp_path):
    link = tarfile.TarInfo("lnk")
    link.type, link.linkname = tarfile.SYMTYPE, "../../etc"
    with pytest.raises(UnsafeArchiveError, match="escapes"):
        safe_extract_tar(_tar(tmp_path, [(link, None)]), tmp_path / "o1")
    abs_link = tarfile.TarInfo("lnk")
    abs_link.type, abs_link.linkname = tarfile.SYMTYPE, "/etc"
    with pytest.raises(UnsafeArchiveError, match="absolute"):
        safe_extract_tar(_tar(tmp_path, [(abs_link, None)]), tmp_path / "o2")
    inner = tarfile.TarInfo("d")
    inner.type, inner.linkname = tarfile.SYMTYPE, "sub"                          # inside: fine
    safe_extract_tar(_tar(tmp_path, [(inner, None)]), tmp_path / "o3")


def test_hardlinks_devices_and_duplicates_are_refused(tmp_path):
    hl = tarfile.TarInfo("h")
    hl.type, hl.linkname = tarfile.LNKTYPE, "ok.txt"
    with pytest.raises(UnsafeArchiveError):
        safe_extract_tar(_tar(tmp_path, [_file("ok.txt"), (hl, None)]), tmp_path / "o1")
    dev = tarfile.TarInfo("dev")
    dev.type = tarfile.CHRTYPE
    with pytest.raises(UnsafeArchiveError):
        safe_extract_tar(_tar(tmp_path, [(dev, None)]), tmp_path / "o2")
    with pytest.raises(UnsafeArchiveError, match="twice"):
        safe_extract_tar(_tar(tmp_path, [_file("a"), _file("a")]), tmp_path / "o3")


def test_archive_bombs_are_refused(tmp_path):
    p = _tar(tmp_path, [_file(f"f{i}") for i in range(5)])
    with pytest.raises(UnsafeArchiveError, match="too large"):
        safe_extract_tar(p, tmp_path / "o1", max_files=3)
    with pytest.raises(UnsafeArchiveError, match="too large"):
        safe_extract_tar(p, tmp_path / "o2", max_total_bytes=3)


def test_extraction_target_must_be_new(tmp_path):
    (tmp_path / "out").mkdir()
    with pytest.raises(UnsafeArchiveError, match="exists"):
        safe_extract_tar(_tar(tmp_path, [_file("a")]), tmp_path / "out")
