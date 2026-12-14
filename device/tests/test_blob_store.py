"""Blob handling for native plugin results (C ABI v2, design PAI-PLG-016)."""

import hashlib
import os
import stat
import time

import pytest

from pai_device.blobs import (
    MAX_BLOB_BYTES,
    MAX_BLOBS_PER_RESULT,
    BlobError,
    BlobStore,
    RawBlob,
    blob_send_roots,
    check_blobs,
    replace_refs,
)


def test_blob_is_stored_privately_and_described(tmp_path):
    store = BlobStore(tmp_path / "blobs")
    data = bytes(range(256))
    result = store.attach(
        {"ok": True, "image": {"$blob": "frame"}, "width": 640}, [RawBlob("frame", "image/png", data)]
    )
    d = result["image"]
    assert result["ok"] is True and result["width"] == 640
    assert d["blob"] == "frame" and d["mime_type"] == "image/png" and d["size"] == 256
    assert d["sha256"] == hashlib.sha256(data).hexdigest()
    assert d["path"].endswith(".png") and open(d["path"], "rb").read() == data
    assert stat.S_IMODE(os.stat(d["path"]).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(tmp_path / "blobs").st_mode) == 0o700
    assert str(tmp_path / "blobs") in blob_send_roots()


def test_references_can_sit_anywhere(tmp_path):
    store = BlobStore(tmp_path)
    blobs = [RawBlob("a", "image/jpeg", b"1"), RawBlob("b", "image/jpeg", b"22")]
    r = store.attach({"ok": True, "frames": [{"$blob": "a"}, {"nested": {"$blob": "b"}}]}, blobs)
    assert r["frames"][0]["size"] == 1 and r["frames"][1]["nested"]["size"] == 2


def test_unknown_mime_type_is_stored_as_binary(tmp_path):
    d = BlobStore(tmp_path).attach({"x": {"$blob": "p"}}, [RawBlob("p", "../../evil", b"1")])["x"]
    assert d["mime_type"] == "application/octet-stream" and d["path"].endswith(".bin")
    assert os.path.dirname(d["path"]) == str(tmp_path)


def test_dangling_reference_is_a_plugin_error(tmp_path):
    with pytest.raises(BlobError) as e:
        BlobStore(tmp_path).attach({"x": {"$blob": "missing"}}, [])
    assert e.value.code == "device_error"


def test_caps():
    with pytest.raises(BlobError) as e:
        check_blobs([RawBlob("a", "x/y", b"z" * (MAX_BLOB_BYTES + 1))])
    assert e.value.code == "blob_too_large"
    with pytest.raises(BlobError):
        check_blobs([RawBlob(f"b{i}", "x/y", b"z") for i in range(MAX_BLOBS_PER_RESULT + 1)])
    with pytest.raises(BlobError):
        check_blobs([RawBlob("A B", "x/y", b"z")])
    with pytest.raises(BlobError):
        check_blobs([RawBlob("a", "x/y", b""), RawBlob("a", "x/y", b"")])


def test_nothing_is_written_for_a_refused_result(tmp_path):
    with pytest.raises(BlobError):
        BlobStore(tmp_path).attach({}, [RawBlob("a", "x/y", b"z" * (MAX_BLOB_BYTES + 1))])
    assert not list(tmp_path.glob("blob_*"))


def test_old_and_excess_files_are_pruned(tmp_path):
    store = BlobStore(tmp_path, max_age=100, max_bytes=10)
    old = tmp_path / "blob_old.bin"
    old.write_bytes(b"x")
    os.utime(old, (time.time() - 1000, time.time() - 1000))
    for i in range(3):
        p = tmp_path / f"blob_new{i}.bin"
        p.write_bytes(b"123456")
        os.utime(p, (time.time() - 3 + i, time.time() - 3 + i))
    store.prune()
    left = sorted(p.name for p in tmp_path.glob("blob_*"))
    assert "blob_old.bin" not in left and left == ["blob_new2.bin"]


def test_replace_refs_copies_and_leaves_other_values():
    src = {"a": [1, None, True], "b": {"c": "$blob"}}
    assert replace_refs(src, {}) == src


def test_a_user_value_that_looks_like_a_reference_needs_a_real_blob():
    # a one-key object with a string "$blob" IS a reference, so a plugin cannot smuggle a path through it
    with pytest.raises(BlobError):
        replace_refs({"x": {"$blob": "/etc/passwd"}}, {})


def test_only_stored_blob_files_may_be_sent(tmp_path):
    from pai_device.blobs import is_blob_file

    store = BlobStore(tmp_path / "blobs")
    d = store.attach({"x": {"$blob": "p"}}, [RawBlob("p", "image/png", b"1")])["x"]
    assert is_blob_file(d["path"])
    (tmp_path / "blobs" / "other.txt").write_text("x")
    assert not is_blob_file(str(tmp_path / "blobs" / "other.txt"))  # not a blob_ file
    (tmp_path / "blobs" / "blob_link.png").symlink_to("/etc/hostname")
    assert not is_blob_file(str(tmp_path / "blobs" / "blob_link.png"))  # resolves outside the folder
    assert not is_blob_file(str(tmp_path / "blob_x.png"))


def test_the_transfer_policy_lets_a_stored_blob_leave_without_folder_rules(tmp_path):
    from pai_device.transfer.handler import transfer_refusal

    d = BlobStore(tmp_path / "blobs").attach({"x": {"$blob": "p"}}, [RawBlob("p", "image/png", b"1")])["x"]
    assert transfer_refusal(d["path"], {}, "files.read", installed=True) is None
    assert transfer_refusal("/etc/hostname", {}, "files.read", installed=True) is not None
    assert (
        transfer_refusal(d["path"], {}, "files.write", installed=True) is not None
    )  # receiving into it is not allowed
