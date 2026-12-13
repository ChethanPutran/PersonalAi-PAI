"""task.list: a model that writes status "all" must get every task, not a crash (trace 7231c6a7)."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from pai.orchestration.builtins.tasks import build_task_capabilities
from pai.tasks.models import TaskStatus


class _Manager:
    def __init__(self):
        self.seen = None

    async def list(self, *, user_id, status, limit):
        self.seen = status
        return [
            SimpleNamespace(
                id="t1",
                name="n",
                status=TaskStatus.COMPLETED,
                capability="x",
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        ]


def _list(manager):
    return next(c for c in build_task_capabilities(manager) if c.id == "task.list")


@pytest.mark.parametrize("value", ["all", "ALL", "any", "", None, "*"])
def test_no_filter_words_list_every_task(value):
    m = _Manager()
    out = asyncio.run(_list(m).handler({"status": value} if value is not None else {}, user_id="u"))
    assert m.seen is None and out["tasks"][0]["id"] == "t1"


def test_a_real_status_filters_and_an_unknown_one_names_the_valid_ones():
    m = _Manager()
    asyncio.run(_list(m).handler({"status": "completed"}, user_id="u"))
    assert m.seen == TaskStatus.COMPLETED
    with pytest.raises(ValueError, match=r"unknown task status 'bogus'.*completed"):
        asyncio.run(_list(m).handler({"status": "bogus"}, user_id="u"))


def test_the_schema_offers_the_real_statuses():
    enum = _list(_Manager()).parameters["properties"]["status"]["enum"]
    assert "completed" in enum and "all" not in enum
