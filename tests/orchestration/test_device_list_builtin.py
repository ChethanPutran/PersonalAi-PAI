"""device.list: the user's own devices, online first, nobody else's."""

from types import SimpleNamespace as NS

import pytest

from pai.orchestration.builtins.devices import build_device_capabilities


class FakeDM:
    def __init__(self, devices, connected):
        self._d, self._c = devices, set(connected)
        self.asked = None

    async def list_devices(self, user_id):
        self.asked = user_id
        return self._d

    async def is_connected(self, device_id):
        return device_id in self._c


def dev(id, name, status="offline"):
    return NS(
        id=id,
        name=name,
        status=status,
        platform="android",
        device_type="phone",
        os_version="14",
        app_version="1.0",
        last_seen=None,
        capabilities=[1, 2],
    )


@pytest.mark.asyncio
async def test_lists_online_first_and_counts():
    dm = FakeDM(
        [dev("a", "Zed phone"), dev("b", "Alpha laptop"), dev("c", "Browser", status="online")], connected={"b"}
    )
    (cap,) = build_device_capabilities(dm)
    out = await cap.handler({}, user_id="u1")
    assert dm.asked == "u1"
    assert [d["id"] for d in out["devices"]] == ["b", "c", "a"]
    assert out["online"] == 2 and out["total"] == 3


@pytest.mark.asyncio
async def test_online_only_filter():
    dm = FakeDM([dev("a", "A"), dev("b", "B")], connected={"b"})
    (cap,) = build_device_capabilities(dm)
    out = await cap.handler({"online_only": True}, user_id="u1")
    assert [d["id"] for d in out["devices"]] == ["b"]


@pytest.mark.asyncio
async def test_needs_a_user():
    (cap,) = build_device_capabilities(FakeDM([], []))
    with pytest.raises(ValueError):
        await cap.handler({}, user_id=None)
