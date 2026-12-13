"""The backend's updater: plugin ingestion, relay, admin endpoints and an app that boots with it."""

import io
import json
import shutil
import sys
import tarfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "leaks"))
import importlib.util

from helpers import isolated_config

_spec = importlib.util.spec_from_file_location("pai_update_test_helpers", ROOT / "device/tests/update/helpers.py")
_h = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_h)
FakeSource, artifact_for, manifest, new_signer, release, signed = (
    _h.FakeSource,
    _h.artifact_for,
    _h.manifest,
    _h.new_signer,
    _h.release,
    _h.signed,
)

from pai.server.factory import create_application
from pai.updates.plugin_installer import installed_plugin_versions
from pai_update.models import Artifact
from pai_update.versioning import Channel


def _bundle(plugin: str, version: str, src_version: str = "1.0.0", mutate=None) -> bytes:
    """A registry.tar.gz for `plugin`@version, made from the real device_info plugin's 1.0.0 folder."""
    work = Path(__import__("tempfile").mkdtemp())
    dest = work / plugin / version
    shutil.copytree(ROOT / "plugin_registry/plugins/device_info" / src_version, dest)
    for mf in dest.glob("*/manifest.json"):
        data = json.loads(mf.read_text())
        data["version"] = version
        mf.write_text(json.dumps(data))
    if mutate:
        mutate(dest)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        tar.add(work / plugin, arcname=plugin)
    shutil.rmtree(work)
    return buf.getvalue()


@pytest.fixture()
def world(tmp_path):
    reg = tmp_path / "registry"
    (reg / "device_info").mkdir(parents=True)
    shutil.copytree(ROOT / "plugin_registry/plugins/device_info/1.0.0", reg / "device_info" / "1.0.0")
    cfg = isolated_config(tmp_path)
    cfg.plugins.plugin_registry_path = reg
    cfg.plugins.plugin_local_artifact_path = tmp_path / "packages"
    cfg.update.state_dir = tmp_path / "updates"
    signer = new_signer()
    cfg.update.trusted_keys = {signer.key_id: signer.public_b64()}
    app = create_application(cfg)
    with TestClient(app) as client:
        r = client.post("/api/v1/auth/register", json={"email": "admin@example.com", "password": "correct-horse-1"})
        admin = {"Authorization": "Bearer " + r.json()["access_token"]}
        r2 = client.post("/api/v1/auth/register", json={"email": "user@example.com", "password": "correct-horse-1"})
        user = {"Authorization": "Bearer " + r2.json()["access_token"]}
        svc = app.state.context.updates
        src = FakeSource()
        svc.manager.source = src
        yield client, admin, user, svc, src, signer, reg


def _publish_plugin(src, signer, version="1.1.0", **kw):
    blob = _bundle("device_info", version, **kw)
    art = Artifact(
        platform="any",
        arch="any",
        format="registry.tar.gz",
        url=f"https://github.com/o/r/releases/download/x/{version}.tar.gz",
        sha256=__import__("hashlib").sha256(blob).hexdigest(),
        size=len(blob),
    )
    src.serve(art, blob)
    rel = release("plugin:device_info", version, blob, artifact=art, restart="none")
    src.publish(
        Channel.STABLE, signed(manifest(Channel.STABLE, [rel], sequence=int(__import__("time").time())), signer)
    )
    return blob


def test_app_boots_with_updater_and_status_is_admin_only(world):
    client, admin, user, _svc, *_ = world
    assert client.get("/api/v1/updates/status", headers=user).status_code == 403
    body = client.get("/api/v1/updates/status", headers=admin).json()
    assert body["enabled"] is True and body["under_launcher"] is False
    assert client.get("/api/v1/updates/status").status_code in (401, 403)


def test_relay_serves_the_verified_manifest_to_any_signed_in_user(world):
    client, _admin, user, _svc, src, signer, _reg = world
    _publish_plugin(src, signer)
    r = client.get("/api/v1/updates/manifest?channel=stable", headers=user)
    assert r.status_code == 200 and r.content == src.manifests[Channel.STABLE]
    assert client.get("/api/v1/updates/manifest?channel=stable").status_code in (401, 403)


def test_relay_refuses_a_manifest_signed_by_an_unknown_key(world):
    client, _admin, user, _svc, src, _signer, _reg = world
    _publish_plugin(src, new_signer())  # signed by a key nobody trusts
    r = client.get("/api/v1/updates/manifest?channel=stable", headers=user)
    assert r.status_code >= 400 and r.content != src.manifests[Channel.STABLE]


def test_admin_installs_a_plugin_update_and_can_roll_back(world):
    client, admin, user, _svc, src, signer, reg = world
    _publish_plugin(src, signer)
    chk = client.post("/api/v1/updates/check", headers=admin).json()
    assert chk["components"]["plugin:device_info"]["available"]["version"] == "1.1.0"
    r = client.post("/api/v1/updates/install", json={"component": "plugin:device_info"}, headers=admin)
    assert r.status_code == 200, r.text
    assert installed_plugin_versions(reg)["device_info"] == "1.1.0"
    assert (reg / "device_info" / "1.0.0").is_dir()  # the old version is untouched
    assert (
        client.post("/api/v1/updates/rollback", json={"component": "plugin:device_info"}, headers=admin).status_code
        == 200
    )
    assert installed_plugin_versions(reg)["device_info"] == "1.0.0"
    assert (
        client.post("/api/v1/updates/install", json={"component": "plugin:device_info"}, headers=user).status_code
        == 403
    )


def test_install_needs_a_prior_check(world):
    client, admin, *_ = world
    r = client.post("/api/v1/updates/install", json={"component": "plugin:device_info"}, headers=admin)
    assert r.status_code == 409


def test_bundle_that_overwrites_a_released_version_is_refused(world):
    client, admin, _user, _svc, src, signer, reg = world
    # claims 1.0.0 (already installed) with different content
    blob = _bundle("device_info", "1.0.0", mutate=lambda d: (d / "EXTRA.txt").write_text("x"))
    art = artifact_for(blob, fmt="registry.tar.gz", platform="any", name="x.tar.gz")
    src.serve(art, blob)
    rel = release("plugin:device_info", "1.0.1", blob, artifact=art, restart="none")  # signed as 1.0.1, holds 1.0.0
    src.publish(
        Channel.STABLE, signed(manifest(Channel.STABLE, [rel], sequence=int(__import__("time").time())), signer)
    )
    client.post("/api/v1/updates/check", headers=admin)
    r = client.post("/api/v1/updates/install", json={"component": "plugin:device_info"}, headers=admin)
    assert r.status_code >= 400
    assert installed_plugin_versions(reg)["device_info"] == "1.0.0"
    assert not (reg / "device_info" / "1.0.1").exists()


def test_tampered_bundle_never_touches_the_registry(world):
    client, admin, _user, _svc, src, signer, reg = world
    blob = _publish_plugin(src, signer)
    url = next(iter(src.blobs))
    src.blobs[url] = blob[:-10] + b"0123456789"  # same size, different bytes
    client.post("/api/v1/updates/check", headers=admin)
    r = client.post("/api/v1/updates/install", json={"component": "plugin:device_info"}, headers=admin)
    assert r.status_code >= 400
    assert installed_plugin_versions(reg)["device_info"] == "1.0.0"
