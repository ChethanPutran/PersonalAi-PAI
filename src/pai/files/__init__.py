"""File path resolution: folder names and aliases to absolute paths on one device (design PAI-PLG-015)."""

from pai.files.models import (
    DeviceFolders,
    KnownFolder,
    KnownFolders,
    KnownFoldersReport,
    PathProblem,
    PathProblemCode,
    PathResolution,
    PathSource,
    ResolvedPath,
)
from pai.files.placer import PathPlacementError, PathPlacer, place_path
from pai.files.resolver import resolve_path
from pai.files.targeting import (
    DeviceCandidate,
    DeviceChoice,
    DeviceChosenBy,
    NeedsDeviceChoice,
    choose_device,
    has_path_parameter,
    is_data_bound,
)

__all__ = [
    "DeviceCandidate",
    "DeviceChoice",
    "DeviceChosenBy",
    "DeviceFolders",
    "KnownFolder",
    "KnownFolders",
    "KnownFoldersReport",
    "NeedsDeviceChoice",
    "PathPlacementError",
    "PathPlacer",
    "PathProblem",
    "PathProblemCode",
    "PathResolution",
    "PathSource",
    "ResolvedPath",
    "choose_device",
    "has_path_parameter",
    "is_data_bound",
    "place_path",
    "resolve_path",
]
