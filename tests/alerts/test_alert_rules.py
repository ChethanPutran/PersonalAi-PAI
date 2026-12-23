"""Admin alert rules (PAI-OBS-010): each rule over hand-made signals, and the shared descriptions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from pai.alerts.models import (
    CloudServerSignal,
    DatabaseSignal,
    DeviceSignal,
    LLMRouteSignal,
    ProviderSignal,
    RequestWindow,
    ResourceSignal,
    Signals,
    UsageSignal,
)
from pai.alerts.rules import RESOLVED_TITLES, RULE_NAMES, RULES, describe
from pai.config.models.alerts import RULE_UNITS, AlertRuleConfig, AlertRuleName, AlertsConfig

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
CFG = AlertsConfig()


def _run(rule: AlertRuleName, signals: Signals, **cfg: float) -> list | None:
    rc = CFG.rules.get(rule).model_copy(update=cfg)
    return RULES[rule](signals, rc, CFG, NOW)


def test_every_rule_has_a_function_name_unit_description_and_resolved_title() -> None:
    for rule in AlertRuleName:
        assert rule in RULES and rule in RULE_NAMES and rule in RULE_UNITS and rule in RESOLVED_TITLES
        assert describe(rule, CFG.rules.get(rule), CFG)


@pytest.mark.parametrize("rule", list(AlertRuleName))
def test_a_missing_signal_skips_the_rule(rule: AlertRuleName) -> None:
    signals = Signals()
    assert _run(rule, signals) is None


def test_device_offline_after_threshold_and_not_for_old_devices() -> None:
    s = Signals(
        devices=[
            DeviceSignal(id="d1", name="Desk Linux", online=False, last_seen=NOW - timedelta(minutes=12)),
            DeviceSignal(id="d2", name="Pixel", online=False, last_seen=NOW - timedelta(minutes=3)),
            DeviceSignal(id="d3", name="Laptop", online=True, last_seen=NOW - timedelta(hours=5)),
            DeviceSignal(id="d4", name="Old", online=False, last_seen=NOW - timedelta(days=30)),
            DeviceSignal(id="d5", name="Never", online=False, last_seen=None),
        ]
    )
    found = {f.subject_id: f for f in _run(AlertRuleName.DEVICE_OFFLINE, s) or []}
    assert set(found) == {"d1", "d4"}
    assert found["d1"].title == "Device Desk Linux went offline" and found["d1"].can_open
    assert found["d1"].detail == "Offline for 12 minutes"
    assert not found["d4"].can_open  # older than the lookback: keeps an open alert, never opens one


def test_device_offline_naive_last_seen_is_utc() -> None:
    s = Signals(devices=[DeviceSignal(id="d1", name="A", online=False, last_seen=datetime(2026, 12, 17, 11, 0))])
    assert len(_run(AlertRuleName.DEVICE_OFFLINE, s) or []) == 1


def test_provider_failing_only_for_providers_in_use_with_open_circuit() -> None:
    s = Signals(
        providers=[
            ProviderSignal(family="web_search", provider="brave", in_use=True, circuit_open=True, last_failure="429"),
            ProviderSignal(family="web_search", provider="tavily", in_use=False, circuit_open=True),
            ProviderSignal(family="maps", provider="osm", in_use=True, circuit_open=False),
        ]
    )
    found = _run(AlertRuleName.PROVIDER_FAILING, s) or []
    assert [f.subject_id for f in found] == ["web_search:brave"]
    assert found[0].title == "brave (web search) stopped answering" and found[0].detail == "Last failure: 429"


def test_request_failures_needs_enough_requests_and_the_share() -> None:
    few = Signals(requests=RequestWindow(total=4, failed=4, window_minutes=15))
    assert _run(AlertRuleName.REQUEST_FAILURES, few) == []
    low = Signals(requests=RequestWindow(total=10, failed=4, window_minutes=15))
    assert _run(AlertRuleName.REQUEST_FAILURES, low) == []
    high = Signals(requests=RequestWindow(total=10, failed=6, window_minutes=15))
    found = _run(AlertRuleName.REQUEST_FAILURES, high) or []
    assert len(found) == 1 and found[0].title == "60% of requests failed"
    assert found[0].detail == "6 of 10 requests in the last 15 minutes"


def test_usage_near_limit_ignores_unlimited_users() -> None:
    s = Signals(
        usage=[
            UsageSignal(user_id="u1", label="priya@example.com", percent=82.5),
            UsageSignal(user_id="u2", label="sam@example.com", percent=40),
            UsageSignal(user_id="u3", label="free@example.com", percent=None),
        ]
    )
    found = _run(AlertRuleName.USAGE_NEAR_LIMIT, s) or []
    assert [f.subject_id for f in found] == ["u1"]
    assert found[0].title == "priya@example.com reached 80% of the monthly limit"


def test_database_unreachable_or_slow() -> None:
    assert _run(AlertRuleName.DATABASE_UNHEALTHY, Signals(database=DatabaseSignal(ok=True, latency_ms=3))) == []
    slow = _run(AlertRuleName.DATABASE_UNHEALTHY, Signals(database=DatabaseSignal(ok=True, latency_ms=900))) or []
    assert slow[0].title == "The database is slow" and slow[0].detail == "Round trip 900 ms"
    down = Signals(database=DatabaseSignal(ok=False, error="OperationalError: refused"))
    found = _run(AlertRuleName.DATABASE_UNHEALTHY, down) or []
    assert found[0].title == "The database is not answering" and "refused" in found[0].detail


def test_device_resources_disk_or_memory_over_threshold() -> None:
    s = Signals(
        resources=[
            ResourceSignal(device_id="d1", name="Desk Linux", disk_pct=95.5, memory_pct=40),
            ResourceSignal(device_id="d2", name="Pixel", disk_pct=50, memory_pct=91),
            ResourceSignal(device_id="d3", name="Laptop", disk_pct=None, memory_pct=None),
        ]
    )
    found = {f.subject_id: f for f in _run(AlertRuleName.DEVICE_RESOURCES_HIGH, s) or []}
    assert set(found) == {"d1", "d2"}
    assert found["d1"].detail == "Disk 95.5% full" and found["d2"].detail == "Memory 91% full"


def test_server_quota_only_with_a_limit() -> None:
    s = Signals(
        cloud_servers=[
            CloudServerSignal(id="s1", label="priya's server", used_hours=40, limit_hours=40),
            CloudServerSignal(id="s2", label="b", used_hours=10, limit_hours=40),
            CloudServerSignal(id="s3", label="c", used_hours=900, limit_hours=None),
        ]
    )
    found = _run(AlertRuleName.SERVER_QUOTA, s) or []
    assert [f.subject_id for f in found] == ["s1"]
    assert found[0].title == "priya's server used 100% of its monthly hours"
    assert [f.subject_id for f in _run(AlertRuleName.SERVER_QUOTA, s, threshold=20) or []] == ["s1", "s2"]


def test_description_uses_the_current_threshold() -> None:
    rc = AlertRuleConfig(threshold=25)
    assert describe(AlertRuleName.DEVICE_OFFLINE, rc, CFG) == "A paired device has been offline for 25 minutes"


def test_llm_route_failing_after_threshold_calls_in_a_row() -> None:
    """ISS-0422: AIRouter retired a model and every reply quietly failed; nothing told the admin."""
    routes = [
        LLMRouteSignal(
            route="chat",
            provider="airouter",
            model="inclusionai/ling-3.0-flash",
            consecutive_failures=3,
            last_error="LLMProviderError: AIRouter HTTP 404 (invalid request or auth)",
        ),
        LLMRouteSignal(route="planner", provider="airouter", model="deepseek/deepseek-v4-flash-0731"),
        LLMRouteSignal(route="tool_text", provider="airouter", model="x", consecutive_failures=2),
    ]
    found = _run(AlertRuleName.LLM_ROUTE_FAILING, Signals(llm_routes=routes), threshold=3)
    assert [f.subject_id for f in found] == ["chat"]
    assert found[0].title == "Model route chat is failing"
    assert "inclusionai/ling-3.0-flash on airouter" in found[0].detail and "HTTP 404" in found[0].detail
    assert _run(AlertRuleName.LLM_ROUTE_FAILING, Signals(llm_routes=[]), threshold=3) == []
