"""DockerProvider builds a locked-down command and keeps secrets out of argv."""

import asyncio

import pytest

from pai.managed_servers import ContainerSpec, ContainerState, ProviderError
from pai.managed_servers.docker_provider import DockerProvider


def spec(**kw):
    base = dict(
        name="pai-srv-abc",
        volume="pai-srv-abc-data",
        image="pai-device:latest",
        env={"PAI_ENROLL_TOKEN": "pai_enr_SECRET", "PAI_BACKEND_URL": "http://b"},
        cpus=2,
        memory_mb=4096,
        disk_gb=20,
        pids=512,
        labels={"pai.managed": "true"},
    )
    base.update(kw)
    return ContainerSpec(**base)


class Recorder:
    def __init__(self, replies=None):
        self.calls, self.env_file_text, self.replies = [], None, replies or {}

    async def __call__(self, argv, env):
        self.calls.append(list(argv))
        if "--env-file" in argv:
            self.env_file_text = open(argv[argv.index("--env-file") + 1]).read()
        for key, reply in self.replies.items():
            if key in argv:
                return reply
        return 0, ""


def run(coro):
    return asyncio.run(coro)


def test_run_command_is_locked_down_and_never_mounts_the_docker_socket():
    rec = Recorder()
    run(DockerProvider(runner=rec, runtime="runsc", network="pai_managed").start(spec()))
    cmd = next(c for c in rec.calls if c[1] == "run")
    joined = " ".join(cmd)
    for needed in (
        "--cap-drop ALL",
        "no-new-privileges",
        "--cpus 2",
        "--memory 4096m",
        "--pids-limit 512",
        "--runtime runsc",
        "--network pai_managed",
        "--label pai.managed=true",
    ):
        assert needed in joined, needed
    assert "docker.sock" not in joined and "--privileged" not in joined and "-p " not in joined
    assert "--storage-opt" not in joined  # opt-in only
    assert cmd[-1] == "pai-device:latest"


def test_secrets_go_through_a_temporary_env_file_not_argv_and_the_file_is_removed():
    import os

    rec = Recorder()
    run(DockerProvider(runner=rec).start(spec()))
    assert "pai_enr_SECRET" not in " ".join(" ".join(c) for c in rec.calls)
    assert "PAI_ENROLL_TOKEN=pai_enr_SECRET" in rec.env_file_text
    path = next(c for c in rec.calls if c[1] == "run")
    assert not os.path.exists(path[path.index("--env-file") + 1])


def test_disk_quota_only_when_enabled():
    rec = Recorder()
    run(DockerProvider(runner=rec, enforce_disk_quota=True).start(spec()))
    assert "size=20g" in " ".join(next(c for c in rec.calls if c[1] == "run"))


def test_unsafe_names_are_refused():
    for bad in ("x; rm -rf /", "-v", "a b", ""):
        with pytest.raises(ProviderError):
            run(DockerProvider(runner=Recorder()).start(spec(name=bad)))
    with pytest.raises(ProviderError):
        run(DockerProvider(runner=Recorder()).start(spec(volume="/etc")))


def test_docker_failure_becomes_a_provider_error_with_the_first_line():
    rec = Recorder({"run": (125, "\nUnable to find image 'x'\nmore")})
    with pytest.raises(ProviderError, match="Unable to find image"):
        run(DockerProvider(runner=rec).start(spec()))


def test_state_and_idempotent_stop_and_destroy():
    p = DockerProvider(runner=Recorder({"inspect": (0, "true\n")}))
    assert run(p.state("c")) == ContainerState.RUNNING
    assert run(DockerProvider(runner=Recorder({"inspect": (0, "false\n")})).state("c")) == ContainerState.STOPPED
    assert run(DockerProvider(runner=Recorder({"inspect": (1, "No such object")})).state("c")) == ContainerState.MISSING
    rec = Recorder({"volume": (1, "Error: No such volume: v")})
    run(DockerProvider(runner=rec).destroy("c", "v"))  # a missing volume is fine
    assert any(c[1] == "rm" for c in rec.calls)
    with pytest.raises(ProviderError):
        run(DockerProvider(runner=Recorder({"volume": (1, "volume is in use")})).destroy("c", "v"))


def test_an_unwritable_temp_dir_is_a_clear_provider_error(monkeypatch):
    import tempfile

    def boom(*a, **k):
        raise FileNotFoundError(2, "No usable temporary directory")

    monkeypatch.setattr(tempfile, "mkstemp", boom)
    with pytest.raises(ProviderError, match="temporary environment file"):
        run(DockerProvider(runner=Recorder()).start(spec()))


def test_sandbox_is_the_configured_runtime_only_when_the_daemon_has_it():
    has = {"info": (0, '{"runc":{"path":"runc"},"runsc":{"path":"/usr/bin/runsc"}}\n')}
    assert run(DockerProvider(runner=Recorder(has), runtime="runsc").sandbox()) == "runsc"
    assert run(DockerProvider(runner=Recorder(has), runtime="kata").sandbox()) is None  # configured but not installed
    assert run(DockerProvider(runner=Recorder(has)).sandbox()) is None  # none configured
    assert run(DockerProvider(runner=Recorder({"info": (1, "daemon down")}), runtime="runsc").sandbox()) is None
    assert run(DockerProvider(runner=Recorder({"info": (0, "not json")}), runtime="runsc").sandbox()) is None
