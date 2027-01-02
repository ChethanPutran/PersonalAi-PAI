"""plugin.list, capability.list, account.activity, usage.get, memory.search, time.*, calc.eval: user-scoped and read-only."""

from types import SimpleNamespace as NS

import pytest

from pai.memory.recall_models import RecalledMemory, RecalledPreference, RecallResult
from pai.memory.safety.models import MemoryLayer
from pai.orchestration.builtins.assist import build_assist_capabilities
from pai.storage.models import UserModel
from pai.storage.repositories.plugin import UserPluginRepository


class FakePM:
    def __init__(self):
        self.operations = NS(calls=[], list=self._ops)

    def get_catalog(self):
        return [
            NS(
                id="camera", name="Camera", description="Take photos. Needs permission.", version="1.0.0", builtin=False
            ),
            NS(id="files", name="Files", description="Read files", version="1.1.0", builtin=False),
        ]

    async def list_device_plugins(self, device_id):
        return {
            "d1": [
                {"plugin_id": "camera", "version": "1.0.0", "is_installed": True, "enabled_on_device": True},
                {"plugin_id": "files", "version": "1.1.0", "is_installed": False, "enabled_on_device": False},
            ]
        }.get(device_id, [])

    async def _ops(self, **kw):
        self.operations.calls.append(kw)
        return [{"id": "op1", "state": "succeeded", "device_id": "d1"}]


class FakeDM:
    def __init__(self):
        self.asked = []

    async def list_devices(self, user_id):
        self.asked.append(user_id)
        return [NS(id="d1", name="Pixel"), NS(id="d2", name="Laptop")]


class FakeRouter:
    async def describe_capabilities_with_schema(self, user_id):
        return {
            "camera.take": {"description": "Take a photo. More text here."},
            "task.list": {"description": "List tasks."},
        }


class FakeMemory:
    def __init__(self):
        self.asked = None

    async def recall(self, query, *, user_id, limit):
        self.asked = (query, user_id, limit)
        return RecallResult(
            long_term=[RecalledPreference(key="diet", value="vegetarian")],
            episodic=[RecalledMemory(layer=MemoryLayer.EPISODIC, text="We planned a trip to Goa")],
        )


def caps(session_factory, tracker=None, memory=None, pm=None, dm=None, guard=None):
    built = build_assist_capabilities(
        plugin_manager=pm or FakePM(),
        capability_router=FakeRouter(),
        device_manager=dm or FakeDM(),
        memory_manager=memory or FakeMemory(),
        session_factory=session_factory,
        get_cost_tracker=lambda: tracker,
        get_usage_guard=lambda: guard,
    )
    return {c.id: c for c in built}


def test_all_ids_and_every_capability_is_declared():
    ids = set(caps(None))
    assert ids == {
        "plugin.list",
        "capability.list",
        "account.activity",
        "usage.get",
        "memory.search",
        "calc.eval",
        "time.now",
        "time.convert",
        "request.diagnose",
        "plan.continue",
    }


@pytest.mark.asyncio
async def test_plugin_list_enabled_installed_and_scoped(session_factory):
    async with session_factory() as s:
        s.add(UserModel(id="u1", email="a@x.io", hashed_password="x"))
        await s.commit()
        repo = UserPluginRepository(s)
        await repo.set_enabled("u1", "camera", True)
        await s.commit()
    dm = FakeDM()
    out = await caps(session_factory, dm=dm)["plugin.list"].handler({}, user_id="u1")
    assert dm.asked == ["u1"]  # only the caller's devices were consulted
    cam = next(p for p in out["plugins"] if p["id"] == "camera")
    assert cam["installed_on"] == [{"device": "Pixel", "version": "1.0.0", "enabled_on_device": True}]
    assert cam["enabled"] is True and next(p for p in out["plugins"] if p["id"] == "files")["enabled"] is False
    assert cam["description"] == "Take photos."  # first sentence only
    files = next(p for p in out["plugins"] if p["id"] == "files")
    assert files["installed_on"] == [] and out["plugins"][0]["id"] == "camera"  # installed ones first
    one = await caps(session_factory, dm=dm)["plugin.list"].handler({"plugin": "FIL"}, user_id="u1")
    assert [p["id"] for p in one["plugins"]] == ["files"]
    dev = await caps(session_factory, dm=dm)["plugin.list"].handler({"device": "laptop"}, user_id="u1")
    assert dev["devices"] == ["Laptop"]


@pytest.mark.asyncio
async def test_capability_list_filters_and_trims():
    out = await caps(None)["capability.list"].handler({}, user_id="u1")
    assert out["count"] == 2 and out["capabilities"][0] == {"id": "camera.take", "description": "Take a photo."}
    only = await caps(None)["capability.list"].handler({"query": "TASK"}, user_id="u1")
    assert [c["id"] for c in only["capabilities"]] == ["task.list"]


@pytest.mark.asyncio
async def test_activity_is_scoped_and_limit_is_clamped():
    pm = FakePM()
    out = await caps(None, pm=pm)["account.activity"].handler({"limit": 9999}, user_id="u1")
    assert out["operations"][0]["id"] == "op1" and out["operations"][0]["device"] == "Pixel"
    await caps(None, pm=pm)["account.activity"].handler({"limit": "junk"}, user_id="u1")
    assert pm.operations.calls == [{"user_id": "u1", "limit": 51}, {"user_id": "u1", "limit": 11}]  # one more than shown


class Tracker:
    def summary(self, recent=0):
        return {
            "since": 1,
            "credits": {"remaining_usd": 4.2},
            "total": {"calls": 3, "cost_usd": 0.5, "secret": "x"},
            "by_route": {"chat": {"calls": 2, "cost_usd": 0.1, "prompt_tokens": 9}},
            "recent": [{"leak": 1}],
        }


@pytest.mark.asyncio
async def test_server_wide_usage_is_admin_only(session_factory):
    async with session_factory() as s:
        s.add(UserModel(id="adm", email="adm@x.io", hashed_password="x", is_admin=True))
        s.add(UserModel(id="usr", email="usr@x.io", hashed_password="x", is_admin=False))
        await s.commit()
    c = caps(session_factory, tracker=Tracker())["usage.get"]
    for who in ("usr", "nobody"):
        with pytest.raises(PermissionError):
            await c.handler({"scope": "server"}, user_id=who)
    out = await c.handler({"scope": "server"}, user_id="adm")
    assert out["scope"] == "server" and out["credits"] == {"remaining_usd": 4.2}
    assert (
        out["total"] == {"calls": 3, "cost_usd": 0.5} and "recent" not in out and out["by_route"]["chat"]["calls"] == 2
    )
    with pytest.raises(ValueError):
        await caps(session_factory, tracker=None)["usage.get"].handler({"scope": "server"}, user_id="adm")


class FakeGuard:
    def __init__(self):
        self.asked = []

    async def status(self, user_id):
        self.asked.append(user_id)
        return {"used_usd": 1.0, "limit_usd": 4.0, "exceeded": False}


@pytest.mark.asyncio
async def test_usage_defaults_to_the_callers_own_numbers_for_everyone():
    guard = FakeGuard()
    c = caps(None, guard=guard)["usage.get"]
    out = await c.handler({}, user_id="usr")  # no admin check, no tracker: only their own status
    assert out == {"scope": "you", "used_usd": 1.0, "limit_usd": 4.0, "exceeded": False} and guard.asked == ["usr"]
    await c.handler({"scope": "you"}, user_id="other")
    assert guard.asked == ["usr", "other"]
    with pytest.raises(ValueError):
        await caps(None, guard=None)["usage.get"].handler({}, user_id="usr")


@pytest.mark.asyncio
async def test_memory_search_is_per_user_and_shapes_results():
    mem = FakeMemory()
    out = await caps(None, memory=mem)["memory.search"].handler({"query": " trip ", "limit": 99}, user_id="u1")
    assert mem.asked == ("trip", "u1", 20)
    assert out["results"][0] == {"kind": "fact", "text": "diet: vegetarian"}
    assert out["results"][1]["kind"] == "conversation" and "Goa" in out["results"][1]["text"]
    with pytest.raises(ValueError):
        await caps(None, memory=mem)["memory.search"].handler({"query": "  "}, user_id="u1")


@pytest.mark.asyncio
async def test_calc_and_time_handlers(session_factory):
    c = caps(session_factory)
    assert (await c["calc.eval"].handler({"expression": "2+3*4"}))["result"] == 14
    with pytest.raises(ValueError):
        await c["calc.eval"].handler({"expression": "__import__('os')"})
    async with session_factory() as s:
        s.add(UserModel(id="u1", email="t@x.io", hashed_password="x", timezone="Asia/Tokyo"))
        await s.commit()
    assert (await c["time.now"].handler({}, user_id="u1"))["timezone"] == "Asia/Tokyo"  # the user's own zone
    assert (await c["time.now"].handler({"timezone": "UTC"}, user_id="u1"))["timezone"] == "UTC"
    out = await c["time.convert"].handler({"time": "15:00", "from_timezone": "UTC", "to_timezone": "Asia/Tokyo"})
    assert out["to"]["display"].endswith("00:00")
