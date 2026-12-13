"""The provisioner sidecar: auth, policy (what a container may look like) and the RemoteProvider that talks to it."""

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from pai.managed_servers import ContainerSpec, ContainerState, ProviderError
from pai.managed_servers.provisioner import ProvisionerPolicy, create_provisioner_app
from pai.managed_servers.remote_provider import RemoteProvider

TOKEN = "t" * 40
NAME, VOLUME = "pai-srv-0123456789abcdef", "pai-srv-0123456789abcdef-data"
IMAGE = "pai-device:latest"


class Recorder:
    name = "docker"

    def __init__(self):
        self.calls, self.fail = [], None

    async def start(self, spec):
        if self.fail:
            raise ProviderError(self.fail)
        self.calls.append(("start", spec))

    async def stop(self, name):
        self.calls.append(("stop", name))

    async def destroy(self, name, volume):
        self.calls.append(("destroy", name, volume))

    async def state(self, name):
        self.calls.append(("state", name))
        return ContainerState.RUNNING

    async def logs(self, name, tail=100):
        self.calls.append(("logs", name, tail))
        return "hello"


def body(**kw):
    base = {
        "name": NAME,
        "volume": VOLUME,
        "image": IMAGE,
        "cpus": 2,
        "memory_mb": 4096,
        "disk_gb": 20,
        "pids": 512,
        "env": {
            "PAI_BACKEND_URL": "http://pai-api:8000",
            "PAI_ENROLL_TOKEN": "pai_enr_x",
            "PAI_DEVICE_TYPE": "server",
            "PAI_DEVICE_NAME": "box",
        },
        "labels": {"pai.server": "ab" * 16},
    }
    base.update(kw)
    return base


@pytest.fixture()
def kit():
    rec = Recorder()
    app = create_provisioner_app(rec, ProvisionerPolicy(image=IMAGE), TOKEN)
    return rec, app, TestClient(app), {"Authorization": f"Bearer {TOKEN}"}


def test_token_is_required_and_checked(kit):
    rec, _, c, ok = kit
    assert c.get("/health").json() == {"status": "ok"}
    assert c.post("/v1/containers", json=body()).status_code == 401
    assert c.post("/v1/containers", json=body(), headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.get(f"/v1/containers/{NAME}/state", headers={"Authorization": f"Basic {TOKEN}"}).status_code == 401
    assert rec.calls == []
    assert c.post("/v1/containers", json=body(), headers=ok).status_code == 200


def test_refuses_to_start_without_a_strong_token():
    for bad in ("", "short"):
        with pytest.raises(RuntimeError):
            create_provisioner_app(Recorder(), ProvisionerPolicy(image=IMAGE), bad)


@pytest.mark.parametrize(
    "change",
    [
        {"image": "evil:latest"},
        {"cpus": 64},
        {"cpus": 0},
        {"memory_mb": 10**7},
        {"memory_mb": 10},
        {"disk_gb": 5000},
        {"pids": 10**6},
        {"name": "postgres"},
        {"name": "pai-srv-../../x"},
        {"volume": "/etc"},
        {"volume": "pai-srv-ffffffffffffffff-data"},  # a volume that is not this container's
        {"env": {"LD_PRELOAD": "/x"}},
        {"env": {"PAI_ENROLL_TOKEN": "a", "DOCKER_HOST": "tcp://x"}},
        {"env": {"PAI_BACKEND_URL": "file:///etc/passwd"}},
        {"env": {"PAI_LOG_LEVEL": "LOUD"}},
        {"env": {"PAI_HEARTBEAT_INTERVAL": "1"}},
        {"env": {"PAI_RECONCILE_INTERVAL": "1"}},
        {"env": {"PAI_HOME": "/"}},
        {"env": {"PAI_LOG_DIR": "/etc"}},
        {"labels": {"pai.server": "../x"}},
    ],
)
def test_policy_refuses(kit, change):
    rec, _, c, ok = kit
    r = c.post("/v1/containers", json=body(**change), headers=ok)
    assert r.status_code == 422 and "policy" in r.json()["detail"], r.text
    assert rec.calls == []


def test_the_log_level_is_the_one_agent_setting_allowed(kit):
    rec, _, c, ok = kit
    env = body()["env"] | {"PAI_LOG_LEVEL": "DEBUG"}
    assert c.post("/v1/containers", json=body(env=env), headers=ok).status_code == 200
    assert rec.calls[0][1].env["PAI_LOG_LEVEL"] == "DEBUG"


def test_labels_and_image_come_from_the_provisioner_not_the_request(kit):
    rec, _, c, ok = kit
    c.post("/v1/containers", json=body(labels={"pai.server": "cd" * 16, "com.docker.compose.project": "x"}), headers=ok)
    spec = rec.calls[0][1]
    assert spec.labels == {"pai.managed": "true", "pai.server": "cd" * 16} and spec.image == IMAGE


def test_only_pai_managed_container_names_are_ever_touched(kit):
    rec, _, c, ok = kit
    for path in ("/v1/containers/postgres/stop", "/v1/containers/pai-api/stop"):
        assert c.post(path, headers=ok).status_code == 404
    assert c.get("/v1/containers/postgres/state", headers=ok).status_code == 404
    assert c.get("/v1/containers/postgres/logs", headers=ok).status_code == 404
    assert c.delete("/v1/containers/postgres", params={"volume": "postgres-data"}, headers=ok).status_code == 404
    assert rec.calls == []


def test_destroy_only_removes_the_containers_own_volume(kit):
    rec, _, c, ok = kit
    assert (
        c.delete(f"/v1/containers/{NAME}", params={"volume": "pai-srv-ffffffffffffffff-data"}, headers=ok).status_code
        == 422
    )
    assert c.delete(f"/v1/containers/{NAME}", params={"volume": "important-data"}, headers=ok).status_code == 422
    assert rec.calls == []
    assert c.delete(f"/v1/containers/{NAME}", params={"volume": VOLUME}, headers=ok).status_code == 200
    assert rec.calls == [("destroy", NAME, VOLUME)]


def test_provider_errors_are_a_502_with_the_message(kit):
    rec, _, c, ok = kit
    rec.fail = "image not found"
    r = c.post("/v1/containers", json=body(), headers=ok)
    assert r.status_code == 502 and r.json()["detail"] == "image not found"


def test_the_api_is_not_self_documenting(kit):
    _, _, c, _ = kit
    assert c.get("/docs").status_code == 404 and c.get("/openapi.json").status_code == 404


# ---------------------------------------------------------------- RemoteProvider <-> provisioner
def spec():
    return ContainerSpec(
        name=NAME,
        volume=VOLUME,
        image=IMAGE,
        env=body()["env"],
        cpus=2,
        memory_mb=4096,
        disk_gb=20,
        pids=512,
        labels={"pai.server": "ab" * 16},
    )


def remote(app, token=TOKEN):
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://provisioner")
    return RemoteProvider("http://provisioner", token, client=client)


def test_remote_provider_round_trip(kit):
    rec, app, _, _ = kit

    async def go():
        p = remote(app)
        await p.start(spec())
        assert await p.state(NAME) == ContainerState.RUNNING
        assert await p.logs(NAME, 5) == "hello"
        await p.stop(NAME)
        await p.destroy(NAME, VOLUME)

    asyncio.run(go())
    assert [c[0] for c in rec.calls] == ["start", "state", "logs", "stop", "destroy"]
    assert rec.calls[0][1].env["PAI_ENROLL_TOKEN"] == "pai_enr_x"


def test_remote_provider_surfaces_policy_refusals_and_bad_tokens(kit):
    _, app, _, _ = kit

    async def go():
        with pytest.raises(ProviderError, match="policy"):
            await remote(app).start(ContainerSpec(**{**spec().__dict__, "image": "evil"}))
        with pytest.raises(ProviderError, match="invalid provisioner token"):
            await remote(app, "x" * 40).stop(NAME)

    asyncio.run(go())


def test_remote_provider_says_so_when_the_provisioner_is_down_and_needs_a_token():
    async def go():
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("x"))),
            base_url="http://nowhere",
        )
        with pytest.raises(ProviderError, match="not reachable"):
            await RemoteProvider("http://nowhere", TOKEN, client=client).state(NAME)

    asyncio.run(go())
    with pytest.raises(ProviderError):
        RemoteProvider("http://x", "")


def test_info_reports_the_verified_sandbox_and_needs_the_token(kit):
    rec, _, c, ok = kit
    assert c.get("/v1/info").status_code == 401

    async def sandbox():
        return "runsc"

    rec.sandbox = sandbox
    assert c.get("/v1/info", headers=ok).json() == {"sandbox": "runsc"}


def test_info_without_a_sandbox_says_none(kit):
    _, _, c, ok = kit
    assert c.get("/v1/info", headers=ok).json() == {"sandbox": None}
