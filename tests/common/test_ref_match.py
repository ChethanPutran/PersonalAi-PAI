"""resolve_ref: an id, else the one item with that name; agents and watches use it for their id parameters."""

import pytest

from pai.common.ref_match import AmbiguousRef, norm, resolve_ref

ITEMS = [{"id": "a1", "name": "Training run"}, {"id": "b2", "name": "Backup"}, {"id": "c3", "name": "backup!"}]


def _r(ref):
    return resolve_ref(ref, ITEMS, id_of=lambda i: i["id"], name_of=lambda i: i["name"], noun="watch")


def test_id_wins_then_a_single_name_then_nothing():
    assert _r("b2")["id"] == "b2"
    assert _r("training_run")["id"] == "a1" and _r("TRAINING  RUN")["id"] == "a1"
    assert _r("nothing") is None and _r("") is None and _r(None) is None


def test_two_items_with_the_same_name_are_ambiguous_and_listed():
    with pytest.raises(AmbiguousRef, match=r"b2.*c3"):
        _r("backup")


def test_norm():
    assert norm("Stretch_reminder!") == norm("stretch reminder") == "stretch reminder"


def test_a_name_in_another_script_is_a_name_too():
    rows = ["दूध 2", "दही 2", "ಹಾಲು", "Café"]
    find = lambda ref: resolve_ref(ref, rows, id_of=lambda r: "", name_of=lambda r: r)
    assert [find(r) for r in ("दही 2!", "ಹಾಲು", "CAFE\u0301", "2", "दूध")] == ["दही 2", "ಹಾಲು", "Café", None, None]
    assert norm("कि") != norm("का"), "vowel signs tell words apart"


async def test_agent_and_watch_capabilities_accept_the_name():
    from types import SimpleNamespace

    from pai.agent.handlers import build_agent_capabilities
    from pai.watch.handlers import build_watch_capabilities

    seen = {}

    class Runtime:
        def list(self, user_id, state=None):
            return [SimpleNamespace(id="ag1", name="Inbox helper")]

        async def cancel(self, user_id, agent_id):
            seen["agent"] = agent_id
            return SimpleNamespace(id=agent_id, state=SimpleNamespace(value="cancelled"))

    class Service:
        def list(self, user_id, active_only=False):
            return [{"id": "w1", "name": "LLM training"}]

        async def stop(self, user_id, watch_id):
            seen["watch"] = watch_id
            return {"id": watch_id}

    cancel = {c.id: c for c in build_agent_capabilities(Runtime())}["agent.cancel"]
    await cancel.handler({"agent_id": "inbox helper"}, user_id="u")
    stop = {c.id: c for c in build_watch_capabilities(Service())}["watch.stop"]
    await stop.handler({"watch_id": "llm_training"}, user_id="u")
    assert seen == {"agent": "ag1", "watch": "w1"}
