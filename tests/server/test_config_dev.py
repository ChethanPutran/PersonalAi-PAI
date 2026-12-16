import subprocess
import sys
from pathlib import Path

from pai.config import settings_admin as S

REPO = Path(__file__).resolve().parents[2]


def test_extra_files_sit_between_config_yaml_and_the_overrides(tmp_path):
    base = tmp_path / "config.yaml"
    dev = tmp_path / "config-dev.yaml"
    base.write_text("admin:\n  dev_tools: false\n  dag_history_size: 200\nvoice:\n  stt: vosk\n")
    dev.write_text("admin:\n  dev_tools: true\n")
    merged = S.load_base(base, [str(dev)])
    assert merged["admin"] == {"dev_tools": True, "dag_history_size": 200}  # per key, not per section
    assert merged["voice"]["stt"] == "vosk"
    assert S.load_base(base, [str(tmp_path / "missing.yaml")]) == S.load_yaml_dict(base)


def test_the_environment_variable_adds_the_layer_in_order(tmp_path):
    code = "from pai.config.paths import CONFIG_FILES; print('|'.join(CONFIG_FILES))"
    env = {
        "PATH": "/usr/bin",
        "PYTHONPATH": ":".join(sys.path),
        "PAI_CONFIG_EXTRA": "config/config-dev.yaml",
        "PAI_OVERRIDES_FILE": "/app/data/overrides.yaml",
    }
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=tmp_path, env=env)
    assert out.stdout.strip() == "config/config.yaml|config/config-dev.yaml|/app/data/overrides.yaml", out.stderr[-300:]
    plain = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={"PATH": "/usr/bin", "PYTHONPATH": ":".join(sys.path)},
    )
    assert plain.stdout.strip() == "config/config.yaml|config/overrides.yaml"


def test_the_shipped_dev_file_validates_with_the_real_config_and_loads_under_the_base():
    from pai.config.app import Config

    base = S.load_base(REPO / "config" / "config.yaml", [str(REPO / "config" / "config-dev.yaml")])
    assert base["admin"]["dev_tools"] is True and all(
        t["provider"] == "local" for t in base["llm_routes"].values()
    )  # every route on the local model server
    assert (
        S.validate_settings(
            Config,
            S.load_yaml_dict(REPO / "config" / "config.yaml"),
            S.load_yaml_dict(REPO / "config" / "config-dev.yaml"),
        )
        == []
    )
