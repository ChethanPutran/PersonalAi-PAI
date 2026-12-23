"""Encryption of secrets kept in the database, with one key per purpose derived from ``SECURITY__ENCRYPTION_KEY``."""

from __future__ import annotations

import base64
import hashlib
import os

from cryptography.fernet import Fernet

_encryption_key: str | None = None


def configure_encryption_key(key: str | None) -> None:
    """Set the key secrets are encrypted with (``config.secrets.encryption_key``; called by ``create_app``)."""
    global _encryption_key
    _encryption_key = key or None


def fernet_for(purpose: str) -> Fernet:
    """The cipher of one purpose. A value written for one purpose cannot be read as another's."""
    key = _encryption_key or os.environ.get("SECURITY__ENCRYPTION_KEY")
    if not key:
        raise RuntimeError(f"SECURITY__ENCRYPTION_KEY is not set: secrets of {purpose} cannot be stored")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(f"{purpose}:{key}".encode()).digest()))
