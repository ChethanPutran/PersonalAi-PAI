"""Typed inputs and results of the path resolver (no I/O)."""

from __future__ import annotations

import posixpath
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class KnownFolder(StrEnum):
    """The fixed set of folder names a device can report. Anything else a device sends is dropped."""

    HOME = "home"
    DOWNLOADS = "downloads"
    DOCUMENTS = "documents"
    PICTURES = "pictures"
    DCIM = "dcim"
    MUSIC = "music"
    VIDEOS = "videos"
    ROOT = "root"


class PathSource(StrEnum):
    """How a path was obtained; recorded in traces and shown in the confirmation dialog."""

    ABSOLUTE = "absolute"
    HOME = "home"
    ALIAS = "alias"
    ROOT_JOIN = "root_join"
    FALLBACK = "fallback"  # an alias placed by a platform default, not by what the device reported


class PathProblemCode(StrEnum):
    """Why a name could not become a path. Stable codes: user messages are chosen by code."""

    UNKNOWN_FOLDER = "unknown_folder"
    AMBIGUOUS = "ambiguous"
    INVALID = "invalid"


class KnownFolders(BaseModel):
    """What one device reported about its own layout (absolute paths, keyed by the fixed folder set)."""

    model_config = ConfigDict(frozen=True)

    folders: dict[KnownFolder, str] = Field(default_factory=dict)

    def get(self, folder: KnownFolder) -> str | None:
        """The reported absolute path of a folder, or None."""
        return self.folders.get(folder)


class ResolvedPath(BaseModel):
    """A name turned into an absolute path on one device."""

    model_config = ConfigDict(frozen=True)

    text: str  # what the user (or plan) wrote
    path: str  # absolute, normalised
    source: PathSource
    alias: KnownFolder | None = None


class PathProblem(BaseModel):
    """A name that could not be resolved, with a plain message and the choices when there are some."""

    model_config = ConfigDict(frozen=True)

    code: PathProblemCode
    text: str
    message: str
    candidates: list[str] = Field(default_factory=list)

    def tag(self) -> str:
        """The stable marker a failed task's error text carries, so ``pai.tasks.user_errors`` can pick the message by code."""
        return f"[path:{self.code.value}]"


class PathResolution(BaseModel):
    """The path parameters of one call after resolution: what the device should receive, or why it cannot."""

    model_config = ConfigDict(frozen=True)

    parameters: dict[str, object]
    resolved: list[ResolvedPath] = Field(default_factory=list)
    problem: PathProblem | None = None


class DeviceFolders(BaseModel):
    """What the planner and the resolver know about one device's folders (roots from the owner/manifest, reports)."""

    model_config = ConfigDict(frozen=True)

    device_id: str
    name: str
    plugin_id: str
    allowed_roots: list[str] = Field(default_factory=list)
    known: KnownFolders | None = None


_MAX_FOLDER_PATH = 512
_MAX_VOLUMES = 8


def _clean_path(value: object) -> str | None:
    """An absolute, normalised, bounded path, else None (relative, NUL, too long or odd values are dropped)."""
    if not isinstance(value, str) or not value.startswith("/") or "\x00" in value or len(value) > _MAX_FOLDER_PATH:
        return None
    return posixpath.normpath(value)


class KnownFoldersReport(BaseModel):
    """What a device says about its own layout (design PAI-PLG-015, 5.1). Advisory: it never grants access, and an
    entry that is not an absolute path, or a name outside the fixed folder set, is dropped, never an error."""

    model_config = ConfigDict(frozen=True)

    folders: dict[KnownFolder, str] = Field(default_factory=dict)
    volumes: list[str] = Field(default_factory=list)  # extra storage (an SD card), absolute paths

    @field_validator("folders", mode="before")
    @classmethod
    def _only_known_absolute(cls, value: object) -> dict[str, str]:
        if not isinstance(value, dict):
            return {}
        kept = {str(k): _clean_path(v) for k, v in value.items() if str(k) in KnownFolder._value2member_map_}
        return {k: v for k, v in kept.items() if v}

    @field_validator("volumes", mode="before")
    @classmethod
    def _bounded_volumes(cls, value: object) -> list[str]:
        if not isinstance(value, list):
            return []
        return [p for p in (_clean_path(v) for v in value[:_MAX_VOLUMES]) if p]
