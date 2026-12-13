"""Test doubles for the channel tests: a fake device fleet, a fake clock, an audit recorder."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

USER = "alice"
OTHER = "mallory"


class Clock:
    def __init__(self):
        self.t = 1000.0
        self.base = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self):
        return self.t

    def wall(self):
        return self.base + timedelta(seconds=self.t - 1000.0)

    def advance(self, s):
        self.t += s


class Fleet:
    """A device manager: records every frame sent to a device; ``down`` devices refuse."""

    def __init__(self):
        self.table = {
            "srv": SimpleNamespace(
                id="srv", name="GPU server", user_id=USER, allow_remote_invoke=True, allow_log_streaming=True
            ),
            "phone": SimpleNamespace(
                id="phone", name="Phone", user_id=USER, allow_remote_invoke=False, allow_log_streaming=True
            ),
            "evil": SimpleNamespace(
                id="evil", name="Evil", user_id=OTHER, allow_remote_invoke=True, allow_log_streaming=True
            ),
        }
        self.online = {"srv", "phone", "evil"}
        self.sent = []

    async def get(self, i):
        return self.table.get(i)

    async def is_connected(self, i):
        return i in self.online

    async def list_devices(self, user_id):
        return [d for d in self.table.values() if d.user_id == user_id]

    async def send(self, did, frame):
        if did not in self.online:
            raise RuntimeError("not connected")
        self.sent.append((did, frame))

    def of(self, did, type_):
        return [f for d, f in self.sent if d == did and f["type"] == type_]


class Audit:
    def __init__(self):
        self.events = []

    def __call__(self, event, **kw):
        self.events.append((event, kw))
