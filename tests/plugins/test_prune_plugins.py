"""``pai-prune-plugins``: what may be retired, what is protected, and that the immutability check accepts only that."""

import json
import subprocess
from pathlib import Path

import pytest

from pai.plugins import prune
from pai.plugins import versioning as V

PYPROJECT = """[project]
name = "x"
version = "1.0.0"

[tool.pai.versions]
runtime = "1.0.0"
manifest_schema_min = 1
manifest_schema_max = 2
min_supported_app = "1.0.0"
app = "1.2.0"

[tool.pai.plugins]
registry = "plugin_registry/plugins"
base_ref = "main"
"""


def _manifest(pid: str, version: str, **runtime) -> dict:
    return {
        "schemaVersion": 1,
        "id": pid,
        "name": pid,
        "version": version,
        "type": "native",
        "author": "a",
        "license": "MIT",
        "runtime": {"kind": "device", "nativeModule": "m", "minPaiVersion": "1.0.0", **runtime},
    }


def _put(root: Path, folder: str, version: str, **runtime) -> None:
    d = root / "plugin_registry/plugins" / folder / version / "linux"
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps(_manifest(folder, version, **runtime)))
    (d / "lib.so").write_bytes(b"x")


def _git(root: Path, *args: str) -> None:
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "HOME": str(root),
    }
    subprocess.run(["git", *args], cwd=root, env=env, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    for v in ("1.0.0", "1.1.0", "1.2.0", "1.3.0", "1.4.0"):
        _put(tmp_path, "demo", v)
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "release")
    _git(tmp_path, "checkout", "-q", "-b", "feature")
    return tmp_path


def _plan(root: Path, **kw):
    policy = V.load_policy(root)
    return policy, prune.plan(root / policy.registry, policy, **kw)


def _pruned(decisions) -> set[str]:
    return {d.version for d in decisions if d.prune}


def test_the_newest_versions_are_kept_and_the_rest_can_go(repo):
    _, d = _plan(repo, keep=3)
    assert _pruned(d) == {"1.0.0", "1.1.0"}


def test_a_device_that_still_runs_a_version_protects_it(repo):
    _, d = _plan(repo, keep=2, installed={"demo": {"1.0.0"}})
    assert _pruned(d) == {"1.1.0", "1.2.0"}
    why = next(x for x in d if x.version == "1.0.0").reasons
    assert any("installed on a device" in r for r in why)


def test_the_floor_for_the_oldest_supported_app_is_never_pruned(repo):
    # 1.2.0 is the newest version the oldest supported app (1.0.0) can run: 1.3.0 and 1.4.0 need app 1.5.0
    for v in ("1.3.0", "1.4.0"):
        manifest = repo / "plugin_registry/plugins/demo" / v / "linux/manifest.json"
        raw = json.loads(manifest.read_text())
        raw["runtime"]["minAppVersion"] = "1.5.0"
        manifest.write_text(json.dumps(raw))
    _, d = _plan(repo, keep=1)
    assert "1.2.0" not in _pruned(d)
    assert any("floor" in r for r in next(x for x in d if x.version == "1.2.0").reasons)
    assert _pruned(d) == {"1.0.0", "1.1.0", "1.3.0"}


def test_the_only_version_is_never_pruned(tmp_path):
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    _put(tmp_path, "solo", "1.0.0")
    _, d = _plan(tmp_path, keep=1)
    assert _pruned(d) == set()


def test_keep_must_be_positive(repo):
    with pytest.raises(ValueError):
        _plan(repo, keep=0)


def test_apply_moves_the_versions_records_them_and_the_check_accepts_exactly_that(repo):
    policy, decisions = _plan(repo, keep=3)
    moved = prune.apply(repo, policy, decisions)
    assert {m.version for m in moved} == {"1.0.0", "1.1.0"}
    registry = repo / "plugin_registry/plugins/demo"
    assert sorted(p.name for p in registry.iterdir()) == ["1.2.0", "1.3.0", "1.4.0"]
    assert (repo / "plugin_registry/archive/demo/1.0.0/linux/manifest.json").is_file()
    recorded = json.loads((repo / "plugin_registry/prune.json").read_text())["pruned"]
    assert [(e["folder"], e["version"]) for e in recorded] == [("demo", "1.0.0"), ("demo", "1.1.0")]
    assert V.check_released(policy, repo) == []


def test_removing_a_version_that_is_not_in_prune_json_is_still_refused(repo):
    import shutil

    shutil.rmtree(repo / "plugin_registry/plugins/demo/1.0.0")
    rules = {v.rule for v in V.check_released(V.load_policy(repo), repo)}
    assert rules == {"released-version-immutable"}


def test_the_newest_version_cannot_be_pruned_and_a_listed_version_must_be_gone(repo):
    import shutil

    shutil.rmtree(repo / "plugin_registry/plugins/demo/1.4.0")
    (repo / "plugin_registry/prune.json").write_text(
        json.dumps({"pruned": [{"folder": "demo", "version": "1.4.0"}, {"folder": "demo", "version": "1.3.0"}]})
    )
    messages = [v.message for v in V.check_released(V.load_policy(repo), repo) if v.rule == "prune-list"]
    assert any("NEWEST" in m for m in messages) and any("still in the registry" in m for m in messages)


def test_the_cli_refuses_apply_without_knowing_what_devices_run(repo, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    assert prune.main(["--apply"]) == 2
    assert "refusing to --apply" in capsys.readouterr().err
    assert (repo / "plugin_registry/plugins/demo/1.0.0").exists()


def test_the_cli_lists_by_default_and_applies_with_an_installed_file(repo, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    assert prune.main(["--keep", "3"]) == 0
    assert "prune  demo/1.0.0" in capsys.readouterr().out and (repo / "plugin_registry/plugins/demo/1.0.0").exists()
    installed = repo / "installed.json"
    installed.write_text(json.dumps({"demo": ["1.0.0"]}))
    assert prune.main(["--keep", "3", "--installed", str(installed), "--apply"]) == 0
    assert not (repo / "plugin_registry/plugins/demo/1.1.0").exists()
    assert (repo / "plugin_registry/plugins/demo/1.0.0").exists()  # protected by the installed file


def test_installed_versions_can_be_read_from_the_device_plugins_table(tmp_path):
    import sqlite3

    db = tmp_path / "pai.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE device_plugins (plugin_id TEXT, version TEXT, is_installed BOOLEAN)")
    con.executemany(
        "INSERT INTO device_plugins VALUES (?, ?, ?)",
        [("demo", "1.0.0", 1), ("demo", "1.0.0", 1), ("demo", "1.1.0", 0), ("other", "2.0.0", 1)],
    )
    con.commit()
    con.close()
    assert prune.installed_from_db(f"sqlite+aiosqlite:///{db}") == {"demo": {"1.0.0"}, "other": {"2.0.0"}}
