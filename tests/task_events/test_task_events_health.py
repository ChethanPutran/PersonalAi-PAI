"""The admin health page says which task event log is really running (PAI-ORCH-025 5.1). Needs no NATS server."""

import pytest

from pai.config.models.task_events import JetStreamLogConfig, TaskEventsBackend, TaskEventsConfig
from pai.event_bus.task_log import JetStreamTaskEventLog, build_task_event_log
from pai.observability.component_health import collect_health


async def _card(config: TaskEventsConfig) -> dict:
    log = await build_task_event_log(config, ["nats://127.0.0.1:1"])
    health = await collect_health(None, None, {}, log)
    return next(c for c in health if c["id"] == "task_events")


@pytest.mark.asyncio
async def test_the_memory_log_says_that_a_restart_loses_it():
    card = await _card(TaskEventsConfig())
    assert card["status"] == "ok" and card["details"] == {"Backend": "memory"}


@pytest.mark.asyncio
async def test_a_fallback_from_jetstream_is_reported_as_degraded(monkeypatch):
    async def refused(self):
        raise ConnectionRefusedError("no broker")

    monkeypatch.setattr(JetStreamTaskEventLog, "start", refused)
    config = TaskEventsConfig(backend=TaskEventsBackend.JETSTREAM, jetstream=JetStreamLogConfig())
    card = await _card(config)
    assert card["status"] == "degraded" and card["details"] == {"Backend": "memory"}
