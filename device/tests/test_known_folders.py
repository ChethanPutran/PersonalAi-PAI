"""The device reports the folders that exist; hostile values are dropped; an unchanged report is not resent."""

import subprocess
import sys
from pathlib import Path

import pytest

from pai_device.known_folders import KnownFoldersReporter, collect


def make_home(tmp_path: Path, dirs: list[str], xdg: str | None = None) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    for d in dirs:
        (home / d).mkdir(parents=True, exist_ok=True)
    if xdg is not None:
        (home / ".config").mkdir(exist_ok=True)
        (home / ".config/user-dirs.dirs").write_text(xdg)
    return home


def test_fallback_names_without_xdg_file_keep_only_existing(tmp_path):
    home = make_home(tmp_path, ["Downloads", "Documents"])
    folders = collect(home).folders
    assert folders == {"home": str(home), "downloads": str(home / "Downloads"), "documents": str(home / "Documents")}
    assert "root" not in folders


def test_xdg_file_with_quotes_and_home_expansion(tmp_path):
    xdg = '# comment\nXDG_DOWNLOAD_DIR="$HOME/Téléchargements"\nXDG_DOCUMENTS_DIR=\'$HOME/Docs\'\nXDG_MUSIC_DIR="$HOME/Tunes" # c\n'
    home = make_home(tmp_path, ["Téléchargements", "Docs", "Tunes"], xdg)
    folders = collect(home).folders
    assert folders["downloads"] == str(home / "Téléchargements")
    assert folders["documents"] == str(home / "Docs")
    assert folders["music"] == str(home / "Tunes")


def test_declared_but_missing_dir_is_dropped_without_fallback(tmp_path):
    home = make_home(tmp_path, ["Downloads"], 'XDG_DOWNLOAD_DIR="$HOME/Gone"\n')
    assert "downloads" not in collect(home).folders


def test_hostile_and_relative_values_are_dropped(tmp_path):
    xdg = (
        'XDG_DOWNLOAD_DIR="relative/dir"\n'
        'XDG_DOCUMENTS_DIR="$HOME/../escape"\n'
        'XDG_PICTURES_DIR="/etc/\x00x"\n'
        f'XDG_VIDEOS_DIR="/{"a" * 600}"\n'
    )
    home = make_home(tmp_path, [], xdg)
    assert collect(home).folders == {"home": str(home)}


class Api:
    def __init__(self):
        self.calls = []
        self.fail = False

    async def request_json(self, method, path, json=None):
        if self.fail:
            raise ConnectionError("offline")
        self.calls.append((method, path, json))
        return {}


@pytest.mark.asyncio
async def test_sent_once_then_only_on_change(tmp_path):
    home = make_home(tmp_path, ["Downloads"])
    api = Api()
    rep = KnownFoldersReporter(api, "dev1", home)
    assert await rep.report() is True
    assert await rep.report() is False  # reconnect, nothing changed
    assert len(api.calls) == 1
    assert api.calls[0][:2] == ("POST", "/devices/dev1/known-folders")
    (home / "Documents").mkdir()
    assert await rep.report() is True
    assert api.calls[1][2]["folders"]["documents"] == str(home / "Documents")


@pytest.mark.asyncio
async def test_failure_does_not_raise_and_is_retried(tmp_path):
    home = make_home(tmp_path, ["Downloads"])
    api = Api()
    api.fail = True
    rep = KnownFoldersReporter(api, "dev1", home)
    assert await rep.report() is False
    api.fail = False
    assert await rep.report() is True
    assert len(api.calls) == 1


@pytest.mark.asyncio
async def test_no_device_id_sends_nothing(tmp_path):
    api = Api()
    assert await KnownFoldersReporter(api, None, tmp_path).report() is False
    assert api.calls == []


def test_module_does_not_import_pai():
    code = "import sys, pai_device.known_folders; sys.exit(1 if 'pai' in sys.modules else 0)"
    root = Path(__file__).resolve().parents[1] / "src"
    res = subprocess.run([sys.executable, "-c", code], env={"PYTHONPATH": str(root)}, check=False)
    assert res.returncode == 0
