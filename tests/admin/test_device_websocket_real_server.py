"""A device's WebSocket through a REAL uvicorn process. Other tests use Starlette's test client, which has no uvicorn in
it, so they say nothing about the handshake, frame sizes, close codes and shutdown of the server PAI runs on."""

import json
import signal
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from admin_helpers import start_isolated_server, stop_server
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import ClientConnection, connect

API = "/api/v1"
ACCOUNT = {"email": "socket@example.com", "password": "correct-horse-1"}
DEVICE = {
    "name": "Work laptop",
    "device_type": "desktop",
    "app_version": "1.0.0",
    "runtime_version": "1.0.0",
    "platform": "linux",
    "platform_version": "6",
    "os_version": "6.1",
    "architecture": "x86_64",
}
BIG_FRAME = 3 * 1024 * 1024  # larger than the 1 MiB default of many WebSocket libraries


class Bench:
    """A running server with one signed-in user and one registered device."""

    def __init__(self, info: dict) -> None:
        self.info = info
        self.http = httpx.Client(base_url=info["url"] + API, timeout=30)
        self.http.post("/auth/register", json=ACCOUNT)
        self.token = self.http.post("/auth/login", json=ACCOUNT).json()["access_token"]
        self.http.headers["Authorization"] = f"Bearer {self.token}"
        self.device = self.http.post("/devices/register", json={"device": DEVICE}).json()["device_id"]

    def open(self, token: str) -> ClientConnection:
        url = self.info["url"].replace("http", "ws", 1)
        return connect(f"{url}{API}/devices/{self.device}/ws?token={token}", max_size=None)


@pytest.fixture
def bench(tmp_path: Path) -> Iterator[Bench]:
    info = start_isolated_server(tmp_path)
    bench = Bench(info)
    yield bench
    bench.http.close()
    stop_server(info)


def wait_for(ws: ClientConnection, kind: str) -> dict:
    end = time.monotonic() + 10
    while time.monotonic() < end:
        frame = json.loads(ws.recv(timeout=10))
        if frame.get("type") == kind:
            return frame
    raise AssertionError(f"no {kind} frame")


def test_a_device_socket_works_and_closes_through_the_real_server(bench: Bench) -> None:
    with bench.open("not-a-token") as refused:
        assert wait_for(refused, "error")["code"] == "invalid_token"
        with pytest.raises(ConnectionClosed) as closed:
            refused.recv(timeout=10)
        assert closed.value.rcvd is not None and closed.value.rcvd.code == 4401

    with bench.open(bench.token) as ws:
        wait_for(ws, "connected")
        ws.ping().wait(10)
        ws.send(json.dumps({"type": "unknown.bench", "data": "x" * BIG_FRAME}))
        assert ws.ping().wait(10), "the socket did not survive a big frame"
        assert bench.http.get("/account/devices").status_code == 200

        started = time.monotonic()
        bench.info["proc"].send_signal(signal.SIGTERM)
        with pytest.raises(ConnectionClosed):  # told to go, not left hanging
            while True:
                ws.recv(timeout=20)
        bench.info["proc"].wait(20)
        assert time.monotonic() - started < 20
