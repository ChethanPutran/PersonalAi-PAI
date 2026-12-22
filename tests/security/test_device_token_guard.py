"""A device credential dies with its device (ISS-0015): the guard on its own."""

import pytest

from pai.security.tokens.device_revocation import DeviceTokenGuard


class World:
    """A stand-in for the device registry: device id -> (owner, revoked_at)."""

    def __init__(self):
        self.devices, self.calls, self.fail = {}, 0, False

    async def state_of(self, device_id):
        self.calls += 1
        if self.fail:
            raise RuntimeError("database down")
        owner, revoked = self.devices.get(device_id, (None, 0))
        return owner, revoked


def guard(world, **kw):
    now = [1000.0]
    g = DeviceTokenGuard(world.state_of, clock=lambda: now[0], **kw)
    g.now = now
    return g


@pytest.mark.asyncio
async def test_an_existing_device_of_the_same_user_is_current_and_remembered_briefly():
    w = World()
    w.devices["d1"] = ("u1", 0)
    g = guard(w, ttl=30)
    assert await g.is_current("u1", "d1", 500) and await g.is_current("u1", "d1", 500)
    assert w.calls == 1  # the second call came from memory
    g.now[0] += 31
    assert await g.is_current("u1", "d1", 500) and w.calls == 2


@pytest.mark.asyncio
async def test_someone_elses_or_unknown_device_is_refused_except_to_register():
    w = World()
    w.devices["d1"] = ("u1", 0)
    g = guard(w)
    assert not await g.is_current("u2", "d1", 500)  # someone else's
    assert not await g.is_current("u1", "ghost", 500)  # no such device
    assert await g.is_current("u1", "ghost", 500, allow_unregistered=True)  # a freshly enrolled device registering


@pytest.mark.asyncio
async def test_a_token_issued_before_or_at_the_deletion_is_dead_even_if_the_device_exists_again():
    w = World()
    w.devices["d1"] = ("u1", 600)  # deleted at 600, registered again since
    g = guard(w)
    assert not await g.is_current("u1", "d1", 599)
    assert not await g.is_current("u1", "d1", 600)
    assert await g.is_current("u1", "d1", 601)  # a token minted by a new enrollment
    w.devices["gone"] = (None, 600)
    assert not await g.is_current("u1", "gone", 599, allow_unregistered=True)  # not even to re-register
    assert await g.is_current("u1", "gone", 700, allow_unregistered=True)


@pytest.mark.asyncio
async def test_forget_makes_a_deletion_effective_at_once():
    w = World()
    w.devices["d1"] = ("u1", 0)
    g = guard(w, ttl=300)
    assert await g.is_current("u1", "d1", 500)
    w.devices["d1"] = (None, 800)  # deleted
    assert await g.is_current("u1", "d1", 500)  # still remembered ...
    g.forget("d1")
    assert not await g.is_current("u1", "d1", 500)  # ... until forget()


@pytest.mark.asyncio
async def test_a_failing_lookup_raises_and_never_says_yes():
    w = World()
    w.fail = True
    with pytest.raises(RuntimeError):
        await guard(w).is_current("u1", "d1", 500, allow_unregistered=True)


@pytest.mark.asyncio
async def test_the_memory_is_bounded():
    w = World()
    for i in range(10):
        w.devices[f"d{i}"] = ("u", 0)
    g = guard(w, max_entries=3)
    for i in range(10):
        await g.is_current("u", f"d{i}", 500)
    assert len(g._known) == 3


def test_a_device_credential_may_read_the_signed_update_manifest_relay_only():
    from pai.security.tokens.device_scope import device_path_allowed

    assert device_path_allowed("GET", "/api/v1/updates/manifest", "dev1")
    for method, path in (("POST", "/api/v1/updates/manifest"), ("POST", "/api/v1/updates/install"), ("GET", "/api/v1/updates/status")):
        assert not device_path_allowed(method, path, "dev1")
