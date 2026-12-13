"""Artifacts survive a server restart for as long as their TTL allows (PAI-ORCH-025, ISS-0002)."""

import hashlib
import json

import pytest

from pai.transfer.artifacts import MAX_PER_USER, ArtifactError, ArtifactStore

USER, OTHER = "u1", "u2"


def store(tmp_path, now, ttl=3600.0):
    s = ArtifactStore(tmp_path / "art", ttl_seconds=ttl, clock=lambda: now[0])
    s.start()
    return s


def restart(tmp_path, now, ttl=3600.0):
    return store(tmp_path, now, ttl)


def test_an_artifact_survives_a_restart_with_owner_content_and_origin(tmp_path):
    now = [1000.0]
    a = store(tmp_path, now).create(USER, b"hello world", name="r.txt", origin={"capability": "artifact.create"})
    s2 = restart(tmp_path, now)
    got = s2.get(USER, a.id)
    assert (
        got.path.read_bytes() == b"hello world"
        and got.name == "r.txt"
        and got.origin == {"capability": "artifact.create"}
    )
    assert got.sha256 == hashlib.sha256(b"hello world").hexdigest() and got.media_type == "text/plain"


def test_the_owner_check_still_applies_after_a_restart(tmp_path):
    now = [1000.0]
    a = store(tmp_path, now).create(USER, b"x", name="a.txt")
    with pytest.raises(ArtifactError):
        restart(tmp_path, now).get(OTHER, a.id)


def test_a_restart_does_not_extend_the_ttl(tmp_path):
    now = [1000.0]
    a = store(tmp_path, now, ttl=100).create(USER, b"x", name="a.txt")
    now[0] = 1050.0
    s2 = restart(tmp_path, now, ttl=100)
    assert s2.get(USER, a.id).expires_at == 1100.0
    now[0] = 1101.0
    with pytest.raises(ArtifactError):
        s2.get(USER, a.id)
    assert not (tmp_path / "art" / a.id).exists() and not (tmp_path / "art" / f"{a.id}.json").exists()


def test_an_expired_artifact_is_removed_at_start(tmp_path):
    now = [1000.0]
    a = store(tmp_path, now, ttl=10).create(USER, b"x", name="a.txt")
    now[0] = 2000.0
    s2 = restart(tmp_path, now, ttl=10)
    assert s2.snapshot() == [] and list((tmp_path / "art").iterdir()) == []
    with pytest.raises(ArtifactError):
        s2.get(USER, a.id)


def test_orphans_and_unreadable_sidecars_are_removed(tmp_path):
    now = [1000.0]
    s = store(tmp_path, now)
    keep = s.create(USER, b"keep", name="k.txt")
    d = tmp_path / "art"
    (d / "art_0123456789abcdef").write_bytes(b"data without a sidecar")  # crash between data and sidecar
    (d / "art_fedcba9876543210.json").write_text("{not json")  # sidecar without data / corrupt
    (d / "art_tmp_aaaaaaaaaaaaaaaa").write_bytes(b"temp")
    (d / "art_tmp_bbbbbbbbbbbbbbbb.json").write_text("{}")
    s2 = restart(tmp_path, now)
    assert sorted(p.name for p in d.iterdir()) == sorted([keep.id, f"{keep.id}.json"])
    assert [i["id"] for i in s2.snapshot()] == [keep.id]


@pytest.mark.parametrize(
    "tamper",
    [
        lambda m: m.update(user_id=""),
        lambda m: m.update(sha256="zz"),
        lambda m: m.update(size=999),
        lambda m: m.update(id="art_ffffffffffffffff"),
        lambda m: m.update(v=2),
        lambda m: m.update(expires_at="soon"),
        lambda m: m.update(origin="str"),
        lambda m: m.update(name="x" * 600),
    ],
)
def test_a_tampered_sidecar_is_dropped_with_its_file(tmp_path, tamper):
    now = [1000.0]
    a = store(tmp_path, now).create(USER, b"abc", name="a.txt")
    meta_path = tmp_path / "art" / f"{a.id}.json"
    m = json.loads(meta_path.read_text())
    tamper(m)
    meta_path.write_text(json.dumps(m))
    s2 = restart(tmp_path, now)
    assert s2.snapshot() == [] and list((tmp_path / "art").iterdir()) == []


def test_a_path_in_the_sidecar_is_never_used(tmp_path):
    now = [1000.0]
    a = store(tmp_path, now).create(USER, b"abc", name="a.txt")
    outside = tmp_path / "secret.txt"
    outside.write_bytes(b"abc")
    meta_path = tmp_path / "art" / f"{a.id}.json"
    m = json.loads(meta_path.read_text())
    m["path"] = str(outside)
    meta_path.write_text(json.dumps(m))
    got = restart(tmp_path, now).get(USER, a.id)
    assert got.path == tmp_path / "art" / a.id


def test_a_changed_file_fails_the_checksum_on_first_read_and_is_removed(tmp_path):
    now = [1000.0]
    a = store(tmp_path, now).create(USER, b"abc", name="a.txt")
    (tmp_path / "art" / a.id).write_bytes(b"xyz")  # same size, other bytes
    s2 = restart(tmp_path, now)
    with pytest.raises(ArtifactError):
        s2.get(USER, a.id)
    assert list((tmp_path / "art").iterdir()) == []


def test_a_file_with_another_size_is_dropped_at_start(tmp_path):
    now = [1000.0]
    a = store(tmp_path, now).create(USER, b"abc", name="a.txt")
    (tmp_path / "art" / a.id).write_bytes(b"abcdef")
    assert restart(tmp_path, now).snapshot() == []


def test_remove_and_sweep_delete_the_sidecar_too(tmp_path):
    now = [1000.0]
    s = store(tmp_path, now, ttl=10)
    a, b = s.create(USER, b"1", name="a"), s.create(USER, b"2", name="b")
    s.remove(USER, a.id)
    now[0] = 5000.0
    s.sweep()
    assert list((tmp_path / "art").iterdir()) == [] and b.id not in {i["id"] for i in s.snapshot()}


def test_the_quota_counts_restored_artifacts(tmp_path):
    now = [1000.0]
    s = store(tmp_path, now)
    for i in range(MAX_PER_USER):
        s.create(USER, b"x", name=f"{i}.txt")
    s2 = restart(tmp_path, now)
    with pytest.raises(ArtifactError):
        s2.create(USER, b"x", name="one-too-many.txt")
    s2.create(OTHER, b"x", name="ok.txt")


def test_the_files_and_sidecars_are_private(tmp_path):
    now = [1000.0]
    a = store(tmp_path, now).create(USER, b"x", name="a.txt")
    d = tmp_path / "art"
    assert (d / a.id).stat().st_mode & 0o777 == 0o600 and (d / f"{a.id}.json").stat().st_mode & 0o777 == 0o600


def test_a_failed_sidecar_write_leaves_nothing_behind(tmp_path, monkeypatch):
    now = [1000.0]
    s = store(tmp_path, now)
    monkeypatch.setattr(ArtifactStore, "_write_meta", lambda self, art: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        s.create(USER, b"x", name="a.txt")
    assert list((tmp_path / "art").iterdir()) == [] and s.snapshot() == []
