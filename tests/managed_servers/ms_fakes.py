"""Test doubles shared by the managed-server tests: the real DeviceManager except that "connected" (a live WebSocket)
is whatever the fake container says, and a provider that pretends to run containers."""
from pai.devices.models import DeviceStatus
from pai.managed_servers import ContainerState, ProviderError


class Devices:
    """The real DeviceManager, except that "connected" (a live WebSocket) is whatever the fake container says."""

    def __init__(self, real):
        self._real, self.connected = real, set()

    def __getattr__(self, name):
        return getattr(self._real, name)

    async def is_connected(self, device_id):
        return device_id in self.connected


class FakeProvider:
    name = "fake"

    def __init__(self, svc_ref):
        self.svc = svc_ref
        self.mode = "connect"                    # connect | never | exit | fail
        self.specs, self.containers, self.volumes, self.destroyed, self.stopped = [], set(), set(), [], []
        self.sandbox_name = None

    async def start(self, spec):
        if self.mode == "fail":
            raise ProviderError("image not found")
        self.specs.append(spec)
        self.volumes.add(spec.volume)
        self.containers.add(spec.name)
        if self.mode == "connect":
            row = await self.svc["svc"]._get(spec.labels["pai.server"])
            devices = self.svc["svc"]._devices
            devices.connected.add(row.device_id)
            await devices.update_status(row.device_id, DeviceStatus.ONLINE)

    async def stop(self, container):
        self.stopped.append(container)
        self.containers.discard(container)
        self.svc["svc"]._devices.connected.clear()

    async def destroy(self, container, volume):
        self.destroyed.append((container, volume))
        self.containers.discard(container)
        self.volumes.discard(volume)

    async def state(self, container):
        if container not in self.containers:
            return ContainerState.MISSING
        return ContainerState.STOPPED if self.mode == "exit" else ContainerState.RUNNING

    async def logs(self, container, tail=100):
        return "log line"

    async def sandbox(self):
        return self.sandbox_name
