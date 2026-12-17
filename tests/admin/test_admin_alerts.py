"""Admin alerts routes on the real app (PAI-OBS-010): admin only, list/filter, acknowledge, resolve, rules, a rule
change saved to the overrides file and applied at once, "check now", off = 404."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from pai.alerts.models import DeviceSignal, Signals
from pai.config import settings_admin as S
from pai.config.models.alerts import AlertsConfig


class _FixedSignals:
    def __init__(self, signals: Signals) -> None:
        self.signals = signals

    async def read(self) -> Signals:
        return self.signals.model_copy(deep=True)


@pytest.fixture
def alerts(harness, tmp_path):
    """The running AlertService with hand-made signals and the overrides file in a temp folder; restored after."""
    ctx = harness.ctx
    service = ctx.alerts
    old_signals, old_config, old_path = service._signals, service.config, ctx.settings_overrides_path
    old_running = ctx.running_settings
    seen = datetime.now(UTC) - timedelta(minutes=30)
    service._signals = _FixedSignals(
        Signals(devices=[DeviceSignal(id="dev-alert-1", name="Desk Linux", online=False, last_seen=seen)])
    )
    service.apply_config(AlertsConfig())
    ctx.settings_overrides_path = str(tmp_path / "overrides.yaml")
    try:
        yield service
    finally:
        service._signals, ctx.settings_overrides_path, ctx.running_settings = old_signals, old_path, old_running
        service.apply_config(old_config)


def test_routes_are_admin_only(harness, alerts) -> None:
    c, user = harness.client, harness.user["h"]
    for method, path in [
        ("GET", "/api/v1/admin/alerts"),
        ("GET", "/api/v1/admin/alerts/rules"),
        ("POST", "/api/v1/admin/alerts/check"),
        ("POST", "/api/v1/admin/alerts/x/acknowledge"),
        ("POST", "/api/v1/admin/alerts/x/resolve"),
        ("PUT", "/api/v1/admin/alerts/rules/device_offline"),
    ]:
        assert c.request(method, path, headers=user, json={}).status_code == 403, path
        assert c.request(method, path, json={}).status_code in (401, 403), path


def test_check_list_acknowledge_resolve(harness, alerts) -> None:
    report = harness.post("/alerts/check").json()
    assert report["fired"] >= 1
    page = harness.get("/alerts", params={"open": "true", "rule": "device_offline"}).json()
    mine = [a for a in page["items"] if a["subject_id"] == "dev-alert-1"]
    assert len(mine) == 1 and mine[0]["state"] == "firing" and mine[0]["title"] == "Device Desk Linux went offline"
    alert_id = mine[0]["id"]

    ack = harness.post(f"/alerts/{alert_id}/acknowledge").json()
    assert ack["state"] == "acknowledged" and ack["acknowledged_by"] == harness.admin["id"]
    assert harness.get("/alerts", params={"state": "acknowledged"}).json()["acknowledged"] >= 1

    done = harness.post(f"/alerts/{alert_id}/resolve").json()
    assert done["state"] == "resolved" and done["resolved_by"] == harness.admin["id"]
    assert harness.post("/alerts/nope/resolve").status_code == 404
    assert harness.get("/alerts", params={"state": "bogus"}).status_code == 422
    assert harness.get("/alerts", params={"limit": 0}).status_code == 422
    actions = {e.metadata.get("action") for e in harness.audit_events()}
    assert {"alert_acknowledge", "alert_resolve"} <= actions


def test_rule_change_is_saved_and_applied(harness, alerts) -> None:
    r = harness.client.put(
        "/api/v1/admin/alerts/rules/device_offline",
        headers=harness.H,
        json={"threshold": 45, "severity": "critical", "notify": False},
    )
    assert r.status_code == 200, r.text
    rule = next(x for x in r.json()["rules"] if x["rule"] == "device_offline")
    assert rule["threshold"] == 45 and rule["severity"] == "critical" and rule["notify"] is False
    assert rule["description"] == "A paired device has been offline for 45 minutes"
    saved = S.load_yaml_dict(harness.ctx.settings_overrides_path)
    assert saved["alerts"]["rules"]["device_offline"] == {"threshold": 45, "severity": "critical", "notify": False}
    assert alerts.config.rules.device_offline.threshold == 45
    assert harness.ctx.running_settings["alerts"]["rules"]["device_offline"]["threshold"] == 45
    # validated before anything is written
    bad = harness.client.put("/api/v1/admin/alerts/rules/device_offline", headers=harness.H, json={"threshold": -1})
    assert bad.status_code == 422
    assert harness.client.put("/api/v1/admin/alerts/rules/nope", headers=harness.H, json={}).status_code == 422


def test_off_answers_404(harness, alerts) -> None:
    alerts.apply_config(AlertsConfig(enabled=False))
    assert harness.get("/alerts").status_code == 404
    assert harness.get("/alerts/rules").json()["detail"] == "alerts are off on this server"
