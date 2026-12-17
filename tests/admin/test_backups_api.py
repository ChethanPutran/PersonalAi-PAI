"""Admin Backups routes (PAI-API-008): admin only, back up now, list, download by id only, delete, schedule, audit."""

from __future__ import annotations

import io
import tarfile

import pytest

from pai.config import settings_admin as S

BASE = "/api/v1/admin/backups"


def test_backup_routes_are_admin_only(harness) -> None:
    c = harness.client
    for method, path, kw in [
        ("get", BASE, {}),
        ("post", BASE, {}),
        ("get", f"{BASE}/20261217T030000Z/download", {}),
        ("delete", f"{BASE}/20261217T030000Z", {}),
        ("put", f"{BASE}/schedule", {"json": {"enabled": True}}),
    ]:
        assert getattr(c, method)(path, **kw).status_code == 401
        assert getattr(c, method)(path, headers=harness.user["h"], **kw).status_code == 403


def test_back_up_now_list_download_delete(harness) -> None:
    c, h = harness.client, harness.H
    r = c.post(BASE, headers=h)
    assert r.status_code == 200, r.text
    rec = r.json()
    assert rec["status"] == "succeeded", rec
    assert rec["trigger"] == "manual" and rec["started_by"] == harness.admin["id"]
    assert "database" in rec["parts"] and rec["tables"] > 0

    listing = c.get(BASE, headers=h).json()
    assert listing["backups"][0]["id"] == rec["id"]
    assert "pai.backups.restore" in listing["restore_command"]
    assert listing["running"] is False

    d = c.get(f"{BASE}/{rec['id']}/download", headers=h)
    assert d.status_code == 200 and d.headers["content-type"] == "application/gzip"
    with tarfile.open(fileobj=io.BytesIO(d.content)) as tar:
        names = tar.getnames()
        assert names[0] == "manifest.json" and "db/users.jsonl" in names
        assert not any(".env" in n for n in names)
        users = tar.extractfile("db/users.jsonl").read()
        assert b"admin@example.com" in users

    actions = [e.metadata.get("action") for e in harness.audit_events()]
    assert "backup_create" in actions and "backup_download" in actions

    assert c.delete(f"{BASE}/{rec['id']}", headers=h).status_code == 200
    assert c.get(f"{BASE}/{rec['id']}/download", headers=h).status_code == 404
    assert c.delete(f"{BASE}/{rec['id']}", headers=h).status_code == 404


@pytest.mark.parametrize("bad", ["..%2F..%2Fetc%2Fpasswd", "index.json", "..", "20261217T030000Z.tar.gz"])
def test_download_takes_ids_not_paths(harness, bad: str) -> None:
    r = harness.client.get(f"{BASE}/{bad}/download", headers=harness.H)
    assert r.status_code == 404


@pytest.fixture
def isolated_settings(harness, tmp_path):
    ctx = harness.ctx
    old_path, old_cfg = ctx.settings_overrides_path, ctx.backups.config
    ctx.settings_overrides_path = str(tmp_path / "overrides.yaml")
    try:
        yield ctx
    finally:
        ctx.settings_overrides_path = old_path
        ctx.backups.update_config(old_cfg)


def test_schedule_is_saved_and_applied_live(harness, isolated_settings) -> None:
    c, h = harness.client, harness.H
    r = c.put(
        f"{BASE}/schedule", headers=h, json={"enabled": True, "schedule": "weekly", "at": "04:30", "keep_last": 30}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert (
        body["enabled"] is True and body["schedule"] == "weekly" and body["at"] == "04:30" and body["keep_last"] == 30
    )
    assert body["next_run"] is not None
    saved = S.load_yaml_dict(isolated_settings.settings_overrides_path)
    assert saved["backups"]["schedule"] == "weekly" and saved["backups"]["keep_last"] == 30
    assert isolated_settings.backups.config.at == "04:30"

    bad = c.put(f"{BASE}/schedule", headers=h, json={"at": "25:99"})
    assert bad.status_code == 422
    assert isolated_settings.backups.config.at == "04:30"  # nothing applied
