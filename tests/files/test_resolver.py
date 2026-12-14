"""The path resolver: names to absolute paths on one device, never against the backend (PAI-PLG-015)."""

import os

import pytest

from pai.files import KnownFolder, KnownFolders, PathProblem, PathProblemCode, PathSource, resolve_path

ANDROID_ROOTS = [
    "/storage/emulated/0/Android/data/com.example.pai_mobile/files",
    "/sdcard/Android/data/com.example.pai_mobile/files",
]
PHONE = KnownFolders(
    folders={
        KnownFolder.DOWNLOADS: "/storage/emulated/0/Download",
        KnownFolder.DOCUMENTS: "/storage/emulated/0/Documents",
        KnownFolder.ROOT: "/storage/emulated/0",
    }
)


def test_absolute_path_is_kept_and_normalised():
    got = resolve_path("/data/pai/../pai/a.txt")
    assert got.path == "/data/pai/a.txt" and got.source is PathSource.ABSOLUTE


@pytest.mark.parametrize("word", ["Downloads", "downloads", "Download", "DOWNLOADS"])
def test_alias_uses_the_devices_reported_folder(word):
    got = resolve_path(word, folders=PHONE, allowed_roots=ANDROID_ROOTS)
    assert got.path == "/storage/emulated/0/Download" and got.source is PathSource.ALIAS
    assert got.alias is KnownFolder.DOWNLOADS


def test_alias_with_a_sub_path():
    got = resolve_path("downloads/reports/q1.pdf", folders=PHONE)
    assert got.path == "/storage/emulated/0/Download/reports/q1.pdf"


def test_two_word_alias():
    assert resolve_path("my documents", folders=PHONE).path == "/storage/emulated/0/Documents"


def test_the_backends_working_directory_is_never_used(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    got = resolve_path("Downloads", folders=PHONE)
    assert not got.path.startswith(str(tmp_path)) and not got.path.startswith(os.getcwd())


def test_android_defaults_are_a_marked_fallback_when_nothing_was_reported():
    got = resolve_path("Downloads", allowed_roots=ANDROID_ROOTS)
    assert got.path == "/storage/emulated/0/Download" and got.source is PathSource.FALLBACK


def test_unreported_folder_on_an_unknown_platform_is_a_problem_not_a_guess():
    got = resolve_path("Downloads", allowed_roots=["/data/pai"])
    assert isinstance(got, PathProblem) and got.code is PathProblemCode.UNKNOWN_FOLDER


def test_tilde_is_the_devices_home():
    assert resolve_path("~/notes", device_home="/home/amy").path == "/home/amy/notes"
    assert resolve_path("~", folders=KnownFolders(folders={KnownFolder.HOME: "/Users/amy"})).path == "/Users/amy"


def test_tilde_without_a_known_home_is_a_problem():
    assert isinstance(resolve_path("~/x"), PathProblem)


def test_root_means_the_top_allowed_root_on_a_server():
    got = resolve_path("root", allowed_roots=["/data/pai", "/tmp/pai"])
    assert got.path == "/data/pai" and got.alias is KnownFolder.ROOT


def test_relative_path_goes_under_the_single_allowed_root():
    got = resolve_path("logs/app.log", allowed_roots=["/data/pai"])
    assert got.path == "/data/pai/logs/app.log" and got.source is PathSource.ROOT_JOIN


def test_relative_path_with_several_roots_is_ambiguous_and_lists_them():
    got = resolve_path("logs/app.log", allowed_roots=["/data/pai", "/tmp/pai"])
    assert isinstance(got, PathProblem) and got.code is PathProblemCode.AMBIGUOUS
    assert got.candidates == ["/data/pai", "/tmp/pai"]


@pytest.mark.parametrize("bad", ["", "   ", "a\x00b", "../etc/passwd", "downloads/../../etc", "x" * 5000])
def test_hostile_or_empty_text_is_refused(bad):
    got = resolve_path(bad, folders=PHONE, allowed_roots=["/data/pai"])
    assert isinstance(got, PathProblem) and got.code is PathProblemCode.INVALID


def test_a_reported_relative_folder_is_ignored():
    odd = KnownFolders(folders={KnownFolder.DOWNLOADS: "relative/Download"})
    got = resolve_path("downloads", folders=odd, allowed_roots=["/data/pai"])
    assert isinstance(got, PathProblem)


@pytest.mark.parametrize("written", ["/Downloads", "/downloads/reports", "/Documents"])
def test_a_folder_word_with_a_leading_slash_is_the_alias_not_a_path_at_the_filesystem_root(written):
    # seen from a real planning model: it writes "/Downloads" for "my Downloads folder"
    got = resolve_path(written, folders=PHONE, allowed_roots=["/storage/emulated/0"])
    assert got.source is PathSource.ALIAS and got.path.startswith("/storage/emulated/0/")


def test_real_absolute_paths_that_start_with_an_alias_looking_word_are_kept():
    assert resolve_path("/home/amy/a", folders=PHONE).source is PathSource.ABSOLUTE
    assert resolve_path("/storage/emulated/0/x", folders=PHONE).source is PathSource.ABSOLUTE
    # inside an allowed root it is a real path even when the word matches an alias
    got = resolve_path("/Music/a.mp3", folders=PHONE, allowed_roots=["/Music"])
    assert got.source is PathSource.ABSOLUTE and got.path == "/Music/a.mp3"


# --- the same resolver for both path styles: Android storage paths and Linux home paths ---

ANDROID = {"roots": ["/storage/emulated/0"], "folders": PHONE}
LINUX = {
    "roots": ["/home/amy"],
    "folders": KnownFolders(folders={KnownFolder.DOWNLOADS: "/home/amy/Downloads", KnownFolder.HOME: "/home/amy"}),
}


@pytest.mark.parametrize(
    ("device", "written", "expected"),
    [
        (ANDROID, "/storage/emulated/0/DCIM/Camera", "/storage/emulated/0/DCIM/Camera"),
        (ANDROID, "Downloads/reports", "/storage/emulated/0/Download/reports"),
        (ANDROID, "/Downloads/reports", "/storage/emulated/0/Download/reports"),
        (LINUX, "/home/amy/projects/pai", "/home/amy/projects/pai"),
        (LINUX, "Downloads/reports", "/home/amy/Downloads/reports"),
        (LINUX, "~/projects/pai", "/home/amy/projects/pai"),
        (LINUX, "projects/pai", "/home/amy/projects/pai"),
    ],
)
def test_each_style_resolves_on_its_own_device(device, written, expected):
    got = resolve_path(written, folders=device["folders"], allowed_roots=device["roots"])
    assert got.path == expected


@pytest.mark.parametrize("written", ["C:\\Users\\amy\\Downloads", "C:/Users/amy", "\\\\server\\share"])
def test_windows_paths_are_refused_not_misread_as_relative(written):
    got = resolve_path(written, allowed_roots=["/home/amy"])
    assert isinstance(got, PathProblem) and got.code is PathProblemCode.INVALID
