"""Enums for plugin-related storage and settings."""

from enum import StrEnum


class ArtifactStoreType(StrEnum):
    LOCAL = "local"
    S3 = "s3"
