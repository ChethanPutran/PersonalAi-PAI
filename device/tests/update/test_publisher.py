"""The publisher CLI: describe -> build -> verify, exactly as the workflows run it."""

import json

import pytest

from pai_update.crypto import generate_keypair
from pai_update.tool import main


@pytest.fixture()
def keys(monkeypatch):
    seed, pub, kid = generate_keypair()
    monkeypatch.setenv("PAI_UPDATE_SIGNING_KEY", seed)
    return kid, pub


def _describe(tmp_path, cid, version, name=None):
    art = tmp_path / f"{cid}-{version}.tar.gz"
    art.write_bytes(b"payload-" + version.encode())
    out = tmp_path / "d" / (name or f"{cid}-{version}") / "component.json"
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
                "--summary",
                "s",
                "--artifact",
                f"linux:x86_64:tar.gz:{art}:https://github.com/o/r/releases/download/x/{art.name}",
            ]
        )
        == 0
    )
    return out


def test_describe_build_verify_roundtrip(tmp_path, keys, capsys):
    kid, pub = keys
    _describe(tmp_path, "app", "1.0.0")
    _describe(tmp_path, "app", "1.1.0-beta.1")
    _describe(tmp_path, "app", "1.2.0-dev.3")
    out = tmp_path / "out"
    tk = f"--trusted-key={kid}={pub}"
    assert main(["build", "--descriptors", str(tmp_path / "d"), "--out", str(out), tk]) == 0
    for ch, _expected in (
        ("stable", {"1.0.0"}),
        ("beta", {"1.0.0", "1.1.0b1"}),
        ("dev", {"1.0.0", "1.1.0b1", "1.2.0.dev3"}),
    ):
        assert main(["verify", str(out / f"{ch}.json"), "--channel", ch, tk]) == 0
    assert main(["show", str(out / "beta.json")]) == 0
    assert "app" in capsys.readouterr().out


def test_sequence_never_goes_backwards(tmp_path, keys):
    kid, pub = keys
    _describe(tmp_path, "app", "1.0.0")
    tk = f"--trusted-key={kid}={pub}"
    a, b = tmp_path / "a", tmp_path / "b"
    assert main(["build", "--descriptors", str(tmp_path / "d"), "--out", str(a), tk]) == 0
    assert main(["build", "--descriptors", str(tmp_path / "d"), "--out", str(b), "--previous", str(a), tk]) == 0

    def seq(p):
        return json.loads(__import__("base64").b64decode(json.loads(p.read_text())["payload"]))["sequence"]

    assert seq(b / "stable.json") > seq(a / "stable.json")


def test_unknown_key_cannot_verify(tmp_path, keys, capsys):
    kid, pub = keys
    _describe(tmp_path, "app", "1.0.0")
    out = tmp_path / "out"
    main(["build", "--descriptors", str(tmp_path / "d"), "--out", str(out), f"--trusted-key={kid}={pub}"])
    _, other_pub, other_kid = generate_keypair()
    assert (
        main(["verify", str(out / "stable.json"), "--channel", "stable", f"--trusted-key={other_kid}={other_pub}"]) == 1
    )


def test_build_refuses_when_signer_not_trusted(tmp_path, keys):
    _describe(tmp_path, "app", "1.0.0")
    _, other_pub, other_kid = generate_keypair()
    assert (
        main(
            [
                "build",
                "--descriptors",
                str(tmp_path / "d"),
                "--out",
                str(tmp_path / "o"),
                f"--trusted-key={other_kid}={other_pub}",
            ]
        )
        == 1
    )  # self-check fails: nothing is published
    assert not (tmp_path / "o" / "stable.json").exists()


def test_conflicting_duplicate_descriptor_rejected(tmp_path, keys):
    kid, pub = keys
    _describe(tmp_path, "app", "1.0.0", name="one")
    art = tmp_path / "other.tar.gz"
    art.write_bytes(b"different")
    out = tmp_path / "d" / "two" / "component.json"
    main(
        [
            "describe",
            "--id",
            "app",
            "--version",
            "1.0.0",
            "--out",
            str(out),
            "--artifact",
            f"linux:x86_64:tar.gz:{art}:https://github.com/o/r/a",
        ]
    )
    assert (
        main(
            ["build", "--descriptors", str(tmp_path / "d"), "--out", str(tmp_path / "o"), f"--trusted-key={kid}={pub}"]
        )
        == 1
    )


def test_rollout_override(tmp_path, keys):
    kid, pub = keys
    _describe(tmp_path, "app", "1.0.0")
    ro = tmp_path / "ro.json"
    ro.write_text('{"app": {"1.0.0": 25}}')
    out = tmp_path / "o"
    assert (
        main(
            [
                "build",
                "--descriptors",
                str(tmp_path / "d"),
                "--out",
                str(out),
                "--rollout",
                str(ro),
                f"--trusted-key={kid}={pub}",
            ]
        )
        == 0
    )
    payload = json.loads(__import__("base64").b64decode(json.loads((out / "stable.json").read_text())["payload"]))
    assert payload["components"][0]["rollout"]["percent"] == 25


def test_keygen_prints_seed_once_to_stdout(capsys):
    assert main(["keygen"]) == 0
    cap = capsys.readouterr()
    assert cap.out.startswith("PAI_UPDATE_SIGNING_KEY=") and "public:" in cap.err
