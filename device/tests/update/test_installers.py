import asyncio
import hashlib
import json
import os
import sys
import zipfile
from pathlib import Path

import httpx
import pytest

from pai_update.errors import HealthCheckFailed, InstallError
from pai_update.installers import DockerInstaller, SlotInstaller, VenvInstaller
from pai_update.models import Artifact

from .helpers import release, tar_gz


def pkg(tmp_path, version, files=None, name=None):
    blob = tar_gz(files or {"bin/run": "#!/bin/sh\n", "VERSION": version}, exec_names=("bin/run",))
    f = tmp_path / (name or f"pkg-{version}.tar.gz")
    f.write_bytes(blob)
    rel = release("app", version, blob)
    return rel, rel.artifacts[0], f


# ---------------------------------------------------------------- slot installer
async def test_stage_does_not_change_what_is_running(tmp_path):
    inst = SlotInstaller(tmp_path / "root", "app")
    r1, a1, f1 = pkg(tmp_path, "1.0.0")
    await inst.stage(r1, a1, f1)
    await inst.activate(r1, None)
    r2, a2, f2 = pkg(tmp_path, "1.1.0")
    await inst.stage(r2, a2, f2)
    assert await inst.current_version() == "1.0.0"                       # staged, not active
    assert (inst.slot_path("1.1.0") / "VERSION").read_text() == "1.1.0"
    await inst.activate(r2, "1.0.0")
    assert await inst.current_version() == "1.1.0"
    assert (inst.current / "VERSION").read_text() == "1.1.0"             # through the symlink
    await inst.rollback("1.0.0", "1.1.0")
    assert await inst.current_version() == "1.0.0"


async def test_required_files_and_bad_formats_leave_no_trace(tmp_path):
    inst = SlotInstaller(tmp_path / "root", "app", required_files=["bin/run"])
    r, a, f = pkg(tmp_path, "1.0.0", {"README": "no entry point here"})
    with pytest.raises(InstallError, match="missing bin/run"):
        await inst.stage(r, a, f)
    assert not any(inst.slots.iterdir())                                 # no half-installed slot, no .stage-* dir
    apk = Artifact(platform="android", format="apk", url="https://x/a.apk", sha256="a" * 64, size=1)
    with pytest.raises(InstallError, match="cannot unpack"):
        await inst.stage(r, apk, f)
    with pytest.raises(InstallError, match="no downloaded file"):
        await inst.stage(r, a, None)


async def test_reinstalling_the_active_version_is_refused_but_a_staged_one_is_replaced(tmp_path):
    inst = SlotInstaller(tmp_path / "root", "app")
    r, a, f = pkg(tmp_path, "1.0.0")
    await inst.stage(r, a, f)
    await inst.stage(r, a, f)                                            # staged twice: fine
    await inst.activate(r, None)
    with pytest.raises(InstallError, match="already the active"):
        await inst.stage(r, a, f)


async def test_cleanup_keeps_only_the_listed_versions(tmp_path):
    inst = SlotInstaller(tmp_path / "root", "plugin:browser")
    for v in ("1.0.0", "1.1.0", "1.2.0"):
        r, a, f = pkg(tmp_path, v)
        await inst.stage(r, a, f)
    (inst.slots / ".stage-leftover").mkdir()
    await inst.activate(r, None)
    await inst.cleanup({"1.2.0", "1.1.0"})
    assert sorted(p.name for p in inst.slots.iterdir()) == ["1.1.0", "1.2.0"]
    assert inst.base.name == "plugin_browser"                            # ':' never reaches the filesystem


async def test_rollback_to_a_missing_slot_fails_cleanly(tmp_path):
    inst = SlotInstaller(tmp_path / "root", "app")
    with pytest.raises(InstallError, match="not on disk"):
        await inst.rollback("0.9.0", "1.0.0")


# ---------------------------------------------------------------- venv installer
def make_wheel(path: Path, name="pkgdemo", version="1.0.0", body="X = 1\n"):
    dist = f"{name}-{version}.dist-info"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(f"{name}/__init__.py", body)
        z.writestr(f"{dist}/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
        z.writestr(f"{dist}/WHEEL", "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        z.writestr(f"{dist}/RECORD", "")


async def venv_or_skip(tmp_path):
    from pai_update.installers.base import run_command
    rc, out = await run_command([sys.executable, "-m", "venv", str(tmp_path / "probe")], timeout=120)
    if rc != 0:
        pytest.skip(f"cannot create a virtualenv here: {out[-200:]}")


async def test_venv_installer_installs_a_wheel_into_a_private_environment(tmp_path):
    await venv_or_skip(tmp_path)
    wheel = tmp_path / "pkgdemo-1.0.0-py3-none-any.whl"
    make_wheel(wheel)
    blob = wheel.read_bytes()
    art = Artifact(platform="any", format="wheel", url="https://x/p.whl", sha256=hashlib.sha256(blob).hexdigest(),
                   size=len(blob))
    rel = release("backend", "1.0.0", blob, artifact=art)
    inst = VenvInstaller(tmp_path / "root", "backend", package="pkgdemo", pip_args=["--no-index"])
    await inst.stage(rel, art, wheel)
    await inst.activate(rel, None)
    py = inst.current / "venv" / "bin" / "python"
    out = await asyncio.create_subprocess_exec(str(py), "-c", "import pkgdemo; print(pkgdemo.X)",
                                               stdout=asyncio.subprocess.PIPE)
    assert (await out.communicate())[0].strip() == b"1"


async def test_a_failing_smoke_test_stops_the_install_before_anything_switches(tmp_path):
    await venv_or_skip(tmp_path)
    wheel = tmp_path / "pkgdemo-1.0.0-py3-none-any.whl"
    make_wheel(wheel)
    blob = wheel.read_bytes()
    art = Artifact(platform="any", format="wheel", url="https://x/p.whl", sha256=hashlib.sha256(blob).hexdigest(),
                   size=len(blob))
    rel = release("backend", "1.0.0", blob, artifact=art)
    inst = VenvInstaller(tmp_path / "root", "backend", package="pkgdemo", pip_args=["--no-index"],
                         smoke=["{python}", "-c", "raise SystemExit(3)"])
    with pytest.raises(InstallError, match="smoke test failed"):
        await inst.stage(rel, art, wheel)
    assert await inst.current_version() is None and not any(inst.slots.iterdir())


# ---------------------------------------------------------------- docker installer
class FakeDocker:
    def __init__(self, fail=None):
        self.calls, self.fail = [], fail

    async def __call__(self, argv, **kw):
        self.calls.append(list(argv))
        if self.fail and self.fail in argv:
            return 1, "boom"
        return 0, ""


def oci(digest):
    return Artifact(platform="docker", format="oci", image="ghcr.io/o/pai-backend", digest=digest)


def docker_inst(tmp_path, runner, handler=None, **kw):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler or (lambda r: httpx.Response(200))))

    async def nosleep(_):
        return None

    return DockerInstaller(service="pai", image="ghcr.io/o/pai-backend", compose_file=tmp_path / "c.yml",
                           env_file=tmp_path / "images.env", health_url="https://h/health", runner=runner,
                           http=client, sleep=nosleep, **kw)


async def test_docker_update_pulls_by_digest_points_the_env_file_and_recreates_the_service(tmp_path):
    run = FakeDocker()
    inst = docker_inst(tmp_path, run)
    d1, d2 = "sha256:" + "1" * 64, "sha256:" + "2" * 64
    r1 = release("backend", "1.0.0", b"x", artifact=oci(d1))
    await inst.stage(r1, oci(d1), None)
    await inst.activate(r1, None)
    r2 = release("backend", "1.1.0", b"x", artifact=oci(d2))
    await inst.stage(r2, oci(d2), None)
    await inst.activate(r2, "1.0.0")
    assert run.calls[0] == ["docker", "pull", f"ghcr.io/o/pai-backend@{d1}"]            # never a mutable tag
    assert (tmp_path / "images.env").read_text() == f"PAI_BACKEND_IMAGE=ghcr.io/o/pai-backend@{d2}\n"
    assert run.calls[-1][:3] == ["docker", "compose", "-f"] and run.calls[-1][-4:] == ["up", "-d", "--no-deps", "pai"]
    assert await inst.current_version() == "1.1.0"
    await inst.rollback("1.0.0", "1.1.0")
    assert (tmp_path / "images.env").read_text() == f"PAI_BACKEND_IMAGE=ghcr.io/o/pai-backend@{d1}\n"
    assert await inst.current_version() == "1.0.0"


async def test_docker_failures_are_reported(tmp_path):
    d = "sha256:" + "1" * 64
    r = release("backend", "1.0.0", b"x", artifact=oci(d))
    with pytest.raises(InstallError, match="docker pull failed"):
        await docker_inst(tmp_path, FakeDocker(fail="pull")).stage(r, oci(d), None)
    with pytest.raises(InstallError, match="oci artifact"):
        await docker_inst(tmp_path, FakeDocker()).stage(
            r, Artifact(platform="any", format="tar.gz", url="https://x/a", sha256="a" * 64, size=1), None)
    inst = docker_inst(tmp_path, FakeDocker(), handler=lambda req: httpx.Response(500), health_timeout=0.05)
    await inst.stage(r, oci(d), None)
    with pytest.raises(HealthCheckFailed):
        await inst.activate(r, None)
    with pytest.raises(InstallError, match="nothing staged"):
        await docker_inst(tmp_path, FakeDocker()).activate(r, None)
    with pytest.raises(InstallError, match="no record"):
        await docker_inst(tmp_path, FakeDocker()).rollback("0.1.0", "1.0.0")
