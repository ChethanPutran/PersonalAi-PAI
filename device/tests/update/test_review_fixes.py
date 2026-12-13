"""Regressions for the findings of the security review."""

import base64
import io
import json
import tarfile
from pathlib import Path

import pytest

from pai_update.builder import component_for_tag, load_descriptors
from pai_update.crypto import generate_keypair
from pai_update.errors import ManifestError, UnsafeArchiveError
from pai_update.models import Artifact
from pai_update.state import StateStore
from pai_update.tool import main
from pai_update.verify import safe_extract_tar


def _tar(members) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, kind, arg in members:
            ti = tarfile.TarInfo(name)
            if kind == "dir":
                ti.type, ti.mode = tarfile.DIRTYPE, 0o700
            elif kind == "sym":
                ti.type, ti.linkname = tarfile.SYMTYPE, arg
            tar.addfile(ti)
    return buf.getvalue()


def test_chained_symlink_escape_is_refused_and_nothing_outside_changes(tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir(mode=0o700)
    arc = tmp_path / "a.tar.gz"
    arc.write_bytes(
        _tar(
            [
                ("a", "dir", None),
                ("a/b", "dir", None),
                ("a/b/y", "sym", "../.."),
                ("x", "sym", "a/b/y/../victim"),
                ("x", "dir", None),
            ]
        )
    )
    with pytest.raises(UnsafeArchiveError):
        safe_extract_tar(arc, tmp_path / "out")
    assert (victim.stat().st_mode & 0o777) == 0o700
    assert not (tmp_path / "out").exists()


def test_transient_read_error_does_not_wipe_state(tmp_path, monkeypatch):
    st = StateStore(tmp_path / "s.json")
    with st.transaction() as s:
        s.sequences["stable"] = 42
    real = Path.read_text

    def flaky(self, *a, **k):
        if self.name == "s.json":
            raise PermissionError("EACCES")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", flaky)
    with pytest.raises(PermissionError):
        st.read()
    monkeypatch.undo()
    assert st.read().sequences["stable"] == 42  # still there, not quarantined
    assert not list(tmp_path.glob("*.corrupt*"))


def test_ids_with_trailing_newline_are_rejected():
    with pytest.raises(ValueError):  # pydantic ValidationError
        Artifact(platform="linux", format="tar.gz", url="https://github.com/o/r/x", sha256="a" * 64 + "\n", size=1)


def test_tag_to_component():
    assert component_for_tag("app/v1.2.0") == ("app", "1.2.0")
    assert component_for_tag("plugin/desktop/v1.0.0") == ("plugin:desktop", "1.0.0")
    with pytest.raises(ManifestError):
        component_for_tag("whatever")


def _desc(tmp, tag, cid, version, url):
    art = tmp / "f.bin"
    art.write_bytes(b"x")
    out = tmp / "d" / tag / "component.json"
    assert (
        main(
            [
                "describe",
                "--id",
                cid,
                "--version",
                version,
                "--out",
                str(out),
                "--artifact",
                f"linux:any:tar.gz:{art}:{url}",
            ]
        )
        == 0
    )


def test_signer_rejects_descriptor_for_another_component_or_foreign_url(tmp_path):
    _desc(tmp_path, "app/v1.0.0", "agent", "99.0.0", "https://github.com/o/r/releases/download/app%2Fv1.0.0/x.tar.gz")
    with pytest.raises(ManifestError):  # folder says app 1.0.0, content says agent 99
        load_descriptors(tmp_path / "d", repository="o/r", require_tag_dirs=True)


def test_signer_rejects_urls_outside_the_repository(tmp_path):
    _desc(tmp_path, "agent/v1.0.0", "agent", "1.0.0", "https://github.com/evil/repo/releases/download/x/x.tar.gz")
    with pytest.raises(ManifestError):
        load_descriptors(tmp_path / "d", repository="o/r", require_tag_dirs=True)
    _desc(tmp_path, "agent/v1.0.1", "agent", "1.0.1", "https://github.com/o/r/releases/download/agent/v1.0.1/x.tar.gz")


def test_forged_previous_manifest_cannot_ratchet_the_sequence(tmp_path, monkeypatch, capsys):
    seed, pub, kid = generate_keypair()
    monkeypatch.setenv("PAI_UPDATE_SIGNING_KEY", seed)
    _desc(tmp_path, "agent/v1.0.0", "agent", "1.0.0", "https://github.com/o/r/releases/download/agent/v1.0.0/x.tar.gz")
    prev = tmp_path / "prev"
    prev.mkdir()
    payload = base64.b64encode(json.dumps({"sequence": 10**15}).encode()).decode()
    (prev / "stable.json").write_text(
        json.dumps({"format": "pai-update-envelope/1", "payload": payload, "signatures": []})
    )
    out = tmp_path / "out"
    assert (
        main(
            [
                "build",
                "--descriptors",
                str(tmp_path / "d"),
                "--out",
                str(out),
                "--previous",
                str(prev),
                "--repository",
                "o/r",
                "--require-tag-dirs",
                f"--trusted-key={kid}={pub}",
            ]
        )
        == 0
    )
    seq = json.loads(base64.b64decode(json.loads((out / "stable.json").read_text())["payload"]))["sequence"]
    assert seq < 10**12 and "ignoring previous" in capsys.readouterr().err
