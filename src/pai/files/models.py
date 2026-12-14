"""Typed inputs and results of the path resolver (no I/O)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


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
