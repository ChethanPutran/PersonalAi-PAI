"""Admin Audit log API (PAI-SEC-014): GET /api/v1/admin/audit and /export.

Admin only, newest first, filtered and paged; rows carry what the in-memory audit events hold, never a password, token
or an authorization's raw request; the admin changes made in the Users/Devices pages are recorded so the screen shows them.
"""

from __future__ import annotations

import json
import uuid

from pai.security.audit.models import AuditEventType

AUDIT = "/api/v1/admin/audit"


def _logger(harness):
    return harness.ctx.orchestrator.security_manager.audit_logger


def _get(harness, **params):
    r = harness.client.get(AUDIT, headers=harness.H, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_only_an_admin_reads_the_log(harness) -> None:
    c = harness.client
    assert c.get(AUDIT).status_code == 401
    assert c.get(AUDIT, headers=harness.user["h"]).status_code == 403
    assert c.get(AUDIT + "/export", headers=harness.user["h"]).status_code == 403
    page = _get(harness)
    # security.audit.persist is on by default: the page comes from the audit_events table (ISS-0010)
    assert page["persisted"] is True and page["capacity"] is None and page["retention_days"] == 90


def test_the_stored_log_survives_a_restart(harness) -> None:
    """A new repository over the same database (what a restart builds) still shows the events."""
    from pai.security.audit.db_repository import DbAuditRepository
    from pai.security.audit.view import AuditNames, AuditQuery

    mark = f"restart-{uuid.uuid4().hex[:8]}"
    _logger(harness).record(AuditEventType.CHANNEL_DENIED, user_id=harness.user["id"], allowed=False, reason=mark)
    assert [r["reason"] for r in _get(harness, q=mark)["rows"]] == [mark]

    fresh = DbAuditRepository(harness.ctx.database.factory, retention_days=90)
    assert fresh.events == []
    page = harness.client.portal.call(fresh.page, AuditQuery(q=mark), AuditNames())  # on the app's event loop
    assert [r.reason for r in page.rows] == [mark]


def test_admin_changes_are_recorded_and_shown_with_names(harness) -> None:
    c, h = harness.client, harness.H
    email = f"audit-{uuid.uuid4().hex[:8]}@example.com"
    created = c.post("/api/v1/system/users", headers=h, json={"email": email, "password": "password123"})
    assert created.status_code == 201, created.text
    uid = created.json()["id"]
    assert c.patch(f"/api/v1/system/users/{uid}", headers=h, json={"password": "another-pass-123"}).status_code == 200

    rows = _get(harness, category="users", user=uid)["rows"]
    actions = [r["action"] for r in rows]
    assert actions[:2] == ["Changed account", "Created user"]  # newest first
    changed = rows[0]
    assert changed["actor"] == "admin@example.com" and changed["actor_id"] == harness.admin["id"]
    assert changed["target"] == email and changed["target_kind"] == "user" and changed["target_id"] == uid
    assert changed["details"]["changed"] == "password"
    blob = json.dumps(rows)
    assert "another-pass-123" not in blob and "password123" not in blob

    assert c.delete(f"/api/v1/system/users/{uid}", headers=h).status_code == 204
    deleted = _get(harness, user=uid, q="deleted user")["rows"]
    assert [r["action"] for r in deleted] == ["Deleted user"]
    assert deleted[0]["target"] == uid  # the account is gone: its id stays


def test_filters_paging_and_counts(harness) -> None:
    log = _logger(harness)
    tag = uuid.uuid4().hex[:10]
    for i in range(5):
        log.record(
            AuditEventType.TERMINAL_DENIED,
            user_id=harness.user["id"],
            device_id=f"dev-{tag}",
            allowed=False,
            reason=f"switch off {tag} {i}",
        )
    log.record(
        AuditEventType.CONSENT_GRANTED,
        user_id=harness.user["id"],
        plugin_id="files",
        capability="files.read",
        allowed=True,
        reason=f"grant {tag}",
    )
    log.record(
        AuditEventType.EXECUTION_STARTED,
        user_id=harness.user["id"],
        plugin_id="files",
        capability="files.read",
        task_id=f"t-{tag}",
    )

    page = _get(harness, q=tag, limit=2)
    assert page["matched"] == 6  # routine execution hidden by default
    assert [r["reason"] for r in page["rows"]] == [f"grant {tag}", f"switch off {tag} 4"]
    assert page["counts"]["access"] == 6
    second = _get(harness, q=tag, limit=2, offset=2)
    assert [r["reason"] for r in second["rows"]] == [f"switch off {tag} 3", f"switch off {tag} 2"]

    denied = _get(harness, q=tag, outcome="denied")
    assert denied["matched"] == 5 and all(r["outcome"] == "denied" for r in denied["rows"])
    assert _get(harness, q=tag, type="consent_granted")["matched"] == 1
    assert _get(harness, q=tag, routine="true")["matched"] == 7
    assert _get(harness, q=tag, category="devices")["matched"] == 0
    assert _get(harness, q=tag, since="2999-01-01T00:00:00")["matched"] == 0
    assert _get(harness, q=tag, until="2000-01-01T00:00:00Z")["matched"] == 0

    bad = harness.client.get(AUDIT, headers=harness.H, params={"limit": 500})
    assert bad.status_code == 422


def test_no_secrets_or_raw_requests_reach_a_row(harness) -> None:
    log = _logger(harness)
    tag = uuid.uuid4().hex[:10]
    log.record(
        AuditEventType.SECURITY_CONFIGURATION_CHANGED,
        user_id=harness.admin["id"],
        reason=f"rotated {tag}",
        metadata={
            "api_key": "sk-should-not-show",
            "password": "hunter2",
            "request": {"parameters": {"x": 1}},
            "kind": "jwt",
        },
    )
    row = _get(harness, q=tag)["rows"][0]
    assert row["details"] == {"kind": "jwt"}
    assert "sk-should-not-show" not in json.dumps(row) and "hunter2" not in json.dumps(row)


def test_export_downloads_every_matching_row(harness) -> None:
    log = _logger(harness)
    tag = uuid.uuid4().hex[:10]
    for i in range(3):
        log.record(AuditEventType.CHANNEL_DENIED, user_id=harness.user["id"], allowed=False, reason=f"exp {tag} {i}")
    r = harness.client.get(AUDIT + "/export", headers=harness.H, params={"q": tag})
    assert r.status_code == 200
    assert r.headers["content-disposition"].startswith('attachment; filename="pai-audit-')
    body = r.json()
    assert body["matched"] == 3 and len(body["rows"]) == 3
