"""The read side of the audit log (pai.security.audit.view, PAI-SEC-014): rows, categories, filters, paging."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from pai.security.audit.logger import AuditLogger
from pai.security.audit.models import AuditEventType
from pai.security.audit.repository import InMemoryAuditRepository
from pai.security.audit.view import (
    AuditCategory,
    AuditNames,
    AuditOutcome,
    AuditQuery,
    AuditTargetKind,
    query_rows,
    to_row,
)

NAMES = AuditNames({"admin": "sam@example.com", "u2": "priya@example.com"}, {"d1": "Desk Linux"})


def _log() -> tuple[AuditLogger, InMemoryAuditRepository]:
    repo = InMemoryAuditRepository(max_events=50)
    return AuditLogger(repo), repo


def test_admin_actions_read_like_the_board() -> None:
    log, _ = _log()
    plugin = log.record(
        AuditEventType.ADMIN_ACTION,
        user_id="admin",
        capability="admin.user_plugin_disable",
        metadata={"action": "user_plugin_disable", "target_user": "u2", "plugin": "web_search"},
    )
    row = to_row(plugin, NAMES)
    assert (row.actor, row.action, row.target) == (
        "sam@example.com",
        "Disabled plugin",
        "web_search for priya@example.com",
    )
    assert row.category is AuditCategory.PLUGINS and row.target_kind is AuditTargetKind.PLUGIN and row.target_id == "u2"

    device = to_row(
        log.record(AuditEventType.ADMIN_ACTION, user_id="admin", metadata={"action": "device_delete", "device": "d1"}),
        NAMES,
    )
    assert (device.action, device.target, device.category) == ("Deleted device", "Desk Linux", AuditCategory.DEVICES)

    limit = to_row(
        log.record(AuditEventType.USAGE_LIMIT_CHANGED, user_id="admin", allowed=True, metadata={"target_user": "u2"}),
        NAMES,
    )
    assert (limit.action, limit.target, limit.category) == (
        "Changed monthly limit",
        "priya@example.com",
        AuditCategory.USERS,
    )

    admin = to_row(
        log.record(
            AuditEventType.ADMIN_ACTION,
            user_id="admin",
            metadata={"action": "user_update", "target_user": "u2", "changed": "is_admin", "is_admin": "True"},
        ),
        NAMES,
    )
    assert (admin.action, admin.target) == ("Granted admin access", "priya@example.com")

    unknown = to_row(log.record(AuditEventType.ADMIN_ACTION, user_id="gone", metadata={"action": "test_tts"}), NAMES)
    assert unknown.actor is None and unknown.action == "Test tts" and unknown.category is AuditCategory.RUNS


def test_outcomes_routine_and_secret_keys() -> None:
    log, _ = _log()
    denied = to_row(log.record(AuditEventType.TERMINAL_DENIED, user_id="u2", device_id="d1", allowed=False), NAMES)
    assert denied.outcome is AuditOutcome.DENIED and denied.category is AuditCategory.ACCESS and not denied.routine
    started = to_row(
        log.record(AuditEventType.EXECUTION_STARTED, user_id="u2", plugin_id="files", capability="files.read"), NAMES
    )
    assert started.routine and started.outcome is AuditOutcome.NONE
    meta = {"token": "t", "client_secret": "s", "password_hash": "h", "nested": {"a": 1}, "count": 2, "why": "x" * 999}
    row = to_row(log.record(AuditEventType.CONSENT_REVOKED, user_id="u2", metadata=meta), NAMES)
    assert set(row.details) == {"count", "why"} and len(str(row.details["why"])) == 300


def test_query_filters_pages_newest_first_and_counts_per_category() -> None:
    log, repo = _log()
    for i in range(4):
        log.record(
            AuditEventType.ADMIN_ACTION, user_id="admin", metadata={"action": "user_update", "target_user": f"x{i}"}
        )
    log.record(AuditEventType.TERMINAL_DENIED, user_id="u2", device_id="d1", allowed=False, reason="switch off")
    log.record(AuditEventType.EXECUTION_COMPLETED, user_id="u2")

    page = query_rows(repo.events, AuditQuery(), NAMES, offset=0, limit=3, capacity=50)
    assert page.matched == 5 and page.kept == 6 and page.capacity == 50 and not page.persisted
    assert page.rows[0].action == "Terminal refused"  # newest first, routine hidden
    assert page.counts[AuditCategory.USERS] == 4 and page.counts[AuditCategory.ACCESS] == 1
    assert page.oldest_at == repo.events[0].timestamp

    users = query_rows(repo.events, AuditQuery(category=AuditCategory.USERS), NAMES, offset=2, limit=10, capacity=50)
    assert users.matched == 4 and [r.target for r in users.rows] == ["x1", "x0"]
    assert users.counts[AuditCategory.ACCESS] == 1  # counts ignore the category filter

    assert query_rows(repo.events, AuditQuery(user="x2"), NAMES, capacity=50).matched == 1
    assert query_rows(repo.events, AuditQuery(q="DESK linux"), NAMES, capacity=50).matched == 1
    assert query_rows(repo.events, AuditQuery(outcome=AuditOutcome.DENIED), NAMES, capacity=50).matched == 1
    assert query_rows(repo.events, AuditQuery(routine=True), NAMES, capacity=50).matched == 6
    future = datetime.now(UTC) + timedelta(days=1)
    assert query_rows(repo.events, AuditQuery(since=future.replace(tzinfo=None)), NAMES, capacity=50).matched == 0
    assert query_rows(repo.events, AuditQuery(until=future), NAMES, capacity=50).matched == 5


def test_an_empty_log() -> None:
    page = query_rows([], AuditQuery(), NAMES, capacity=10_000)
    assert page.rows == [] and page.matched == 0 and page.oldest_at is None and sum(page.counts.values()) == 0
