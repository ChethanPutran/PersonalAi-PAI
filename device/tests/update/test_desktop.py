"""Linux desktop app: stage while running, apply at next launch, confirm, roll back, with REAL child processes."""

import time
from datetime import UTC, datetime, timedelta

import pytest

from pai_update.desktop import BINARY, DesktopUpdater, _oneshot
from pai_update.errors import PolicyBlocked
from pai_update.settings import UpdateSettings
from pai_update.versioning import Channel

from .helpers import FakeSource, artifact_for, manifest, new_signer, release, signed, tar_gz

pytestmark = pytest.mark.asyncio


def bundle_files(script: str, version: str):
    return {BINARY: f"#!/bin/sh\n{script}\n", "VERSION": version, "data/x.txt": version}


class World:
    def __init__(self, tmp_path, **settings_kw):
        self.tmp = tmp_path
        self.signer = new_signer()
        self.source = FakeSource()
        self.seq = 0
        self.settings = UpdateSettings(trusted_keys={self.signer.key_id: self.signer.public_b64()}, **settings_kw)
        self.root = tmp_path / "app"
        src = tmp_path / "bundle"
        (src / "data").mkdir(parents=True)
        (src / BINARY).write_text("#!/bin/sh\nexit 0\n")
        (src / BINARY).chmod(0o755)
        self.updater(confirm_after=0.2).setup(src, "1.0.0")

    def updater(self, **kw) -> DesktopUpdater:
        return DesktopUpdater(self.root, self.settings, source=self.source, backoff=(0,), stable_seconds=999, **kw)

    def publish(self, version: str, script: str):
        blob = tar_gz(bundle_files(script, version), exec_names=(BINARY,))
        rel = release("app", version, blob)
        self.source.serve(rel.artifacts[0], blob)
        self.seq += 1
        now = datetime.now(UTC)
        self.source.publish(
            Channel.STABLE,
            signed(manifest(Channel.STABLE, [rel], sequence=self.seq, generated=now - timedelta(hours=1)), self.signer),
        )

    async def stage(self):
        mgr = self.updater().manager(online=True, auto_install=False)
        await mgr.run_cycle()  # downloads (auto_install is off)
        return mgr


async def test_setup_refuses_a_directory_without_the_app(tmp_path):
    with pytest.raises(SystemExit):
        DesktopUpdater(tmp_path / "r").setup(tmp_path, "1.0.0")


async def test_desktop_entry_points_at_a_copied_icon(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = tmp_path / "root"
    entry = DesktopUpdater(root).write_desktop_entry(exe="pai-desktop-update")
    text = entry.read_text(encoding="utf-8")
    assert f"Icon={root / 'pai.svg'}" in text
    assert (root / "pai.svg").read_text(encoding="utf-8").lstrip().startswith("<svg")
    assert "Exec=pai-desktop-update launch" in text  # stable: no channel in the command
    assert "StartupWMClass=com.example.pai_mobile" in text


async def test_desktop_entry_keeps_a_non_default_channel(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PAI_UPDATE_CHANNEL", "dev")
    entry = DesktopUpdater(tmp_path / "root").write_desktop_entry(exe="/opt/my apps/pai-desktop-update")
    lines = entry.read_text(encoding="utf-8").splitlines()
    assert 'Exec=env PAI_UPDATE_CHANNEL=dev "/opt/my apps/pai-desktop-update" launch' in lines


async def test_update_is_staged_while_running_and_not_installed_until_next_launch(tmp_path):
    w = World(tmp_path)
    w.publish("1.1.0", "exit 0")
    mgr = await w.stage()
    assert await w.updater().installer.current_version() == "1.0.0"  # staged only
    assert mgr.state.read().components["app"].staged.version == "1.1.0"


async def test_next_launch_applies_runs_and_confirms_the_new_version(tmp_path):
    w = World(tmp_path)
    w.publish("1.1.0", "sleep 0.6; exit 0")
    await w.stage()
    assert await w.updater(confirm_after=0.2).launch() == 0
    assert await w.updater().installer.current_version() == "1.1.0"
    st = w.updater().manager(online=False).state.read().components["app"]
    assert st.pending is None and st.installed == "1.1.0" and st.previous == "1.0.0"


async def test_launch_without_network_uses_only_what_is_already_staged(tmp_path):
    w = World(tmp_path)
    w.publish("1.1.0", "exit 0")  # published but never downloaded
    t = time.monotonic()
    assert await w.updater().launch() == 0
    assert time.monotonic() - t < 5
    assert await w.updater().installer.current_version() == "1.0.0"


async def test_a_new_version_that_keeps_crashing_is_rolled_back_and_the_old_one_runs(tmp_path):
    w = World(tmp_path, max_boot_attempts=2)
    w.publish("1.1.0", "exit 1")
    await w.stage()
    assert await w.updater().launch() == 0  # ends by running 1.0.0, which exits 0
    assert await w.updater().installer.current_version() == "1.0.0"
    st = w.updater().manager(online=False).state.read().components["app"]
    assert "1.1.0" in st.bad and st.pending is None


async def test_starting_the_app_again_while_it_runs_does_no_update_work(tmp_path):
    """The second start only shows the open window: it must not install, count a start of, or roll back a version."""
    w = World(tmp_path, max_boot_attempts=2)
    started = tmp_path / "started"
    w.publish("1.1.0", f"echo x >> {started}; exit 0")
    await w.stage()
    with w.updater()._only_launcher() as first:
        assert first is True
        for _ in range(5):
            assert await w.updater().launch() == 0
        assert await w.updater().installer.current_version() == "1.0.0" and not started.exists()
    assert await w.updater().launch() == 0  # the first one ended: the staged version is applied as usual
    assert await w.updater().installer.current_version() == "1.1.0"
    assert started.read_text(encoding="utf-8").count("x") == 1


async def test_a_tampered_download_is_never_applied(tmp_path):
    w = World(tmp_path)
    w.publish("1.1.0", "exit 0")
    url = next(iter(w.source.blobs))
    good = w.source.blobs[url]
    w.source.blobs[url] = good[:-5] + b"XXXXX"
    mgr = await w.stage()  # the cycle logs the integrity failure and moves on
    assert mgr.state.read().components["app"].staged is None
    assert await w.updater().launch() == 0
    assert await w.updater().installer.current_version() == "1.0.0"


class FreshWorld(World):
    """Like World, but nothing is set up: the machine has never had the app."""

    def __init__(self, tmp_path, **settings_kw):
        self.tmp = tmp_path
        self.signer = new_signer()
        self.source = FakeSource()
        self.seq = 0
        self.settings = UpdateSettings(trusted_keys={self.signer.key_id: self.signer.public_b64()}, **settings_kw)
        self.root = tmp_path / "app"


async def test_install_with_nothing_installed_does_the_first_install(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    w = FreshWorld(tmp_path)
    w.publish("1.1.0", "sleep 0.6; exit 0")
    up = w.updater()
    assert await _oneshot(up, "install") == 0
    assert "already up to date" not in capsys.readouterr().out
    assert await up.installer.current_version() == "1.1.0"
    assert (up.installer.current_path() / BINARY).is_file()
    assert (tmp_path / "home/.local/share/applications/pai.desktop").is_file()
    st = w.updater().manager(online=False).state.read().components["app"]
    assert st.pending is None and st.installed == "1.1.0"  # nothing to roll back to: confirmed at once
    assert await w.updater(confirm_after=0.2).launch() == 0


async def test_an_update_right_after_the_first_install_is_not_blocked(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    w = FreshWorld(tmp_path)
    w.publish("1.1.0", "exit 0")
    assert await _oneshot(w.updater(), "install") == 0
    w.publish("1.2.0", "exit 0")
    assert await _oneshot(w.updater(), "install") == 0  # no launch in between
    assert await w.updater().installer.current_version() == "1.2.0"
    st = w.updater().manager(online=False).state.read().components["app"]
    assert st.pending.version == "1.2.0" and st.pending.previous == "1.1.0"  # an update still waits for its launch


async def test_install_after_the_first_install_updates_as_before(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    w = FreshWorld(tmp_path)
    w.publish("1.1.0", "exit 0")
    assert await _oneshot(w.updater(), "install") == 0
    assert await _oneshot(w.updater(), "install") == 0
    assert "already up to date" in capsys.readouterr().out
    w.publish("1.2.0", "exit 0")
    assert await _oneshot(w.updater(), "install") == 0
    assert await w.updater().installer.current_version() == "1.2.0"


async def test_first_install_with_no_release_for_this_machine_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    w = FreshWorld(tmp_path)
    blob = tar_gz(bundle_files("exit 0", "1.1.0"), exec_names=(BINARY,))
    rel = release("app", "1.1.0", blob, artifact=artifact_for(blob, platform="android", fmt="apk", name="a.apk"))
    w.source.publish(Channel.STABLE, signed(manifest(Channel.STABLE, [rel]), w.signer))
    with pytest.raises(PolicyBlocked, match="no installable release"):
        await _oneshot(w.updater(), "install")
    assert await w.updater().installer.current_version() is None


async def test_menu_entry_falls_back_to_the_running_script_when_not_on_path(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    script = tmp_path / "venv/bin/pai-desktop-update"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\n")
    monkeypatch.setattr("sys.argv", [str(script), "install"])
    text = DesktopUpdater(tmp_path / "root").write_desktop_entry().read_text(encoding="utf-8")
    assert f"Exec={script} launch" in text
