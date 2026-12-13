import subprocess
import sys

from pai.config import paths


def test_legacy_overrides_are_copied_once_and_never_overwrite(tmp_path):
    old = tmp_path / "config" / "overrides.yaml"
    old.parent.mkdir()
    old.write_text("voice:\n  stt: vosk\n")
    new = tmp_path / "data" / "overrides.yaml"

    assert paths.migrate_legacy_overrides(str(new), str(old)) is True
    assert new.read_text() == "voice:\n  stt: vosk\n"

    new.write_text("voice:\n  stt: airouter\n")  # an admin saved something since
    assert paths.migrate_legacy_overrides(str(new), str(old)) is False
    assert new.read_text() == "voice:\n  stt: airouter\n"


def test_nothing_happens_without_a_new_location_or_an_old_file(tmp_path):
    old = tmp_path / "overrides.yaml"
    assert paths.migrate_legacy_overrides(str(old), str(old)) is False  # same place: no-op
    assert paths.migrate_legacy_overrides(str(tmp_path / "x" / "o.yaml"), str(old)) is False  # no old file


def test_env_var_moves_the_file_the_config_and_the_admin_page_use(tmp_path):
    target = tmp_path / "data" / "overrides.yaml"
    code = (
        "from pai.config.paths import OVERRIDES_FILE as A; from pai.config.settings_admin import OVERRIDES_FILE as B; "
        "from pai.config.app import Config; "
        "print(A); print(B); print(Config.model_config['yaml_file'][-1])"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={"PAI_OVERRIDES_FILE": str(target), "PATH": "/usr/bin", "PYTHONPATH": ":".join(sys.path)},
    )
    assert out.stdout.split() == [str(target)] * 3, out.stderr[-400:]
    default = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={"PATH": "/usr/bin", "PYTHONPATH": ":".join(sys.path)},
    )
    assert default.stdout.split() == ["config/overrides.yaml"] * 3
