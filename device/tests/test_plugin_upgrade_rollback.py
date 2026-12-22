"""ISS-0158: a failed upgrade restores the previous version (running) and removes the new one; a failed first install leaves nothing."""

import pytest

from pai_device.plugins import DevicePluginManager

GOOD = (
    "class P:\n"
    "    async def invoke(self, capability, parameters):\n"
    "        return {'ok': True, 'v': VERSION}\n"
    "    async def shutdown(self):\n"
    "        return None\n"
    "def create_plugin(config=None):\n"
    "    return P()\n"
)
BROKEN = "raise RuntimeError('does not start')\n"


def _manifest(version):
    return {"id": "demo", "version": version, "schemaVersion": 2, "type": "python", "capabilities": ["demo.run"]}


def _artifact(tmp_path, name, version, body):
    path = tmp_path / name
    path.write_text(f"VERSION = {version!r}\n{body}")
    return path


@pytest.mark.asyncio
async def test_a_failed_upgrade_brings_the_old_version_back_running(tmp_path):
    mgr = DevicePluginManager(tmp_path / "plugins")
    await mgr.install("demo", "1.0.0", _manifest("1.0.0"), _artifact(tmp_path, "v1.py", "1", GOOD), None)
    assert (await mgr.invoke("demo.run", {}))["v"] == "1"

    with pytest.raises(RuntimeError, match="does not start"):
        await mgr.install("demo", "1.0.1", _manifest("1.0.1"), _artifact(tmp_path, "v2.py", "2", BROKEN), None)

    assert mgr.is_running("demo")
    assert mgr._plugins["demo"].version == "1.0.0"
    assert (await mgr.invoke("demo.run", {}))["v"] == "1"
    assert not (tmp_path / "plugins" / "demo" / "1.0.1").exists()
    assert (tmp_path / "plugins" / "demo" / "1.0.0").exists()
    await mgr.shutdown()


@pytest.mark.asyncio
async def test_a_failed_first_install_leaves_nothing_registered_or_on_disk(tmp_path):
    mgr = DevicePluginManager(tmp_path / "plugins")
    with pytest.raises(RuntimeError):
        await mgr.install("demo", "1.0.0", _manifest("1.0.0"), _artifact(tmp_path, "v1.py", "1", BROKEN), None)
    assert not mgr.has("demo")
    assert not (tmp_path / "plugins" / "demo" / "1.0.0").exists()
