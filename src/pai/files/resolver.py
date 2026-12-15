"""Turn a folder name the user said into an absolute path on ONE device.

Pure functions, no file system access: the backend never resolves a name against its own working directory (a relative
path used to be, which put "Downloads" under the backend's ``/app`` and always failed the folder check). Inputs are the
device's own facts: what it reported (``KnownFolders``), its allowed roots and its home. Design: PAI-PLG-015, section 5.2.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Sequence

from pai.files.models import KnownFolder, KnownFolders, PathProblem, PathProblemCode, PathSource, ResolvedPath

# Words a user says for a known folder (case-folded, whole first path segment). Fixed table: a model never adds to it.
_ALIASES: dict[str, KnownFolder] = {
    "home": KnownFolder.HOME,
    "download": KnownFolder.DOWNLOADS,
    "downloads": KnownFolder.DOWNLOADS,
    "document": KnownFolder.DOCUMENTS,
    "documents": KnownFolder.DOCUMENTS,
    "docs": KnownFolder.DOCUMENTS,
    "my documents": KnownFolder.DOCUMENTS,
    "picture": KnownFolder.PICTURES,
    "pictures": KnownFolder.PICTURES,
    "photos": KnownFolder.PICTURES,
    "images": KnownFolder.PICTURES,
    "dcim": KnownFolder.DCIM,
    "camera": KnownFolder.DCIM,
    "music": KnownFolder.MUSIC,
    "video": KnownFolder.VIDEOS,
    "videos": KnownFolder.VIDEOS,
    "movies": KnownFolder.VIDEOS,
    "root": KnownFolder.ROOT,
    "storage": KnownFolder.ROOT,
}
#: The folder words a user may say ("my Downloads"), for checks that need to know a goal named a folder by its word.
FOLDER_WORDS: frozenset[str] = frozenset(_ALIASES)

# Platform defaults used only when a device has not reported its folders. An Android device is recognised by the
# folders its plugin is allowed to use; the result is marked PathSource.FALLBACK so traces show it was a guess.
_ANDROID_ROOT_PREFIXES = ("/storage/emulated/", "/sdcard", "/data/user/")
_ANDROID_STORAGE_ROOT = "/storage/emulated/0"
_ANDROID_FOLDER_NAMES: dict[KnownFolder, str] = {
    KnownFolder.DOWNLOADS: "Download",
    KnownFolder.DOCUMENTS: "Documents",
    KnownFolder.PICTURES: "Pictures",
    KnownFolder.DCIM: "DCIM",
    KnownFolder.MUSIC: "Music",
    KnownFolder.VIDEOS: "Movies",
}
_MAX_TEXT_LENGTH = 4096
_WINDOWS_PATH = re.compile(r"^[A-Za-z]:[\\/]|^\\\\")  # C:\... and \\server\... (Windows is future work, PAI-PLG-015)

# A model often writes a folder word with a leading slash ("/Downloads", "/Documents"). That is not a real absolute path
# on any device PAI serves, so such a first segment is read as the alias, unless the path lies inside an allowed root.
# "home", "root" and "storage" are excluded: "/home/amy" and "/storage/emulated/0" ARE real absolute paths.
_SLASH_ALIASES = frozenset(a for a, k in _ALIASES.items() if k not in (KnownFolder.HOME, KnownFolder.ROOT))


def _invalid(text: str, why: str) -> PathProblem:
    return PathProblem(code=PathProblemCode.INVALID, text=text, message=f"'{text[:80]}' is not a usable path: {why}.")


def _join(base: str, segments: Sequence[str]) -> str:
    return posixpath.normpath(posixpath.join(base, *segments)) if segments else posixpath.normpath(base)


def _android_default(folder: KnownFolder, allowed_roots: Sequence[str]) -> str | None:
    if not any(r.startswith(_ANDROID_ROOT_PREFIXES) for r in allowed_roots):
        return None
    if folder is KnownFolder.ROOT:
        return _ANDROID_STORAGE_ROOT
    name = _ANDROID_FOLDER_NAMES.get(folder)
    return posixpath.join(_ANDROID_STORAGE_ROOT, name) if name else None


def _folder_path(
    folder: KnownFolder, folders: KnownFolders | None, allowed_roots: Sequence[str], device_home: str | None
) -> tuple[str, PathSource] | None:
    """The absolute path of a known folder on this device, and how we know it."""
    reported = folders.get(folder) if folders is not None else None
    if reported and reported.startswith("/"):
        return posixpath.normpath(reported), PathSource.ALIAS
    if folder is KnownFolder.HOME and device_home:
        return posixpath.normpath(device_home), PathSource.HOME
    if folder is KnownFolder.ROOT and allowed_roots:
        # "root" is not a universal word ("/" is a denied system folder on Linux): it is the top of what this
        # device lets PAI see.
        first = next((r for r in allowed_roots if r.startswith("/")), None)
        if first:
            return posixpath.normpath(first), PathSource.ALIAS
    fallback = _android_default(folder, allowed_roots)
    return (fallback, PathSource.FALLBACK) if fallback else None


def resolve_path(
    text: str,
    *,
    folders: KnownFolders | None = None,
    allowed_roots: Sequence[str] = (),
    device_home: str | None = None,
) -> ResolvedPath | PathProblem:
    """Resolve ``text`` to an absolute path on the device described by the other arguments.

    Order: an absolute path (normalised, kept); ``~`` (the DEVICE's home); a known-folder alias, optionally followed by
    a sub-path; a relative path under the device's single allowed root. ``..`` is refused in anything but an absolute
    path. Never reads the file system and never uses the backend's working directory.
    """
    raw = (text or "").strip()
    if not raw or "\x00" in raw or len(raw) > _MAX_TEXT_LENGTH:
        return _invalid(raw, "it is empty, too long or has an invalid character")

    if _WINDOWS_PATH.match(raw):
        return _invalid(raw, "Windows paths are not supported yet")

    segments = [s for s in raw.replace("\\", "/").split("/") if s not in ("", ".")]
    if raw.startswith("/"):
        normalised = posixpath.normpath(raw)
        inside = any(normalised == r or normalised.startswith(r.rstrip("/") + "/") for r in allowed_roots)
        slash_word = bool(segments) and segments[0].casefold() in _SLASH_ALIASES
        if not slash_word or inside:
            return ResolvedPath(text=raw, path=normalised, source=PathSource.ABSOLUTE)
    if ".." in segments:
        return _invalid(raw, "'..' is not allowed in a relative path")

    if raw == "~" or raw.startswith("~/"):
        home = folders.get(KnownFolder.HOME) if folders is not None else None
        home = home or device_home
        if not home:
            return PathProblem(
                code=PathProblemCode.UNKNOWN_FOLDER,
                text=raw,
                message="This device has not told PAI where its home folder is, so '~' cannot be resolved.",
            )
        return ResolvedPath(
            text=raw, path=_join(home, segments[1:] if raw.startswith("~/") else []), source=PathSource.HOME
        )

    if not segments:
        return _invalid(raw, "it names no folder")

    for take in (2, 1):  # "my documents" is two words, most aliases one
        head = " ".join(segments[:take]).casefold()
        alias = _ALIASES.get(head) if len(segments) >= take else None
        if alias is None:
            continue
        found = _folder_path(alias, folders, allowed_roots, device_home)
        if found is None:
            return PathProblem(
                code=PathProblemCode.UNKNOWN_FOLDER,
                text=raw,
                message=f"This device has not told PAI where its {alias.value} folder is.",
            )
        base, source = found
        return ResolvedPath(text=raw, path=_join(base, segments[take:]), source=source, alias=alias)

    roots = list(dict.fromkeys(r for r in allowed_roots if r.startswith("/")))
    if len(roots) == 1:
        return ResolvedPath(text=raw, path=_join(roots[0], segments), source=PathSource.ROOT_JOIN)
    return PathProblem(
        code=PathProblemCode.AMBIGUOUS if roots else PathProblemCode.UNKNOWN_FOLDER,
        text=raw,
        message=(
            f"'{raw[:80]}' is a relative path and this device allows {len(roots)} folders. Say which one."
            if roots
            else f"'{raw[:80]}' is a relative path and PAI does not know any folder on this device to place it in."
        ),
        candidates=roots,
    )
