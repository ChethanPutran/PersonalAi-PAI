"""Where the binary results of native plugins go (C ABI v2, design PAI-PLG-016).

A native plugin hands back JSON plus blobs. The JSON never contains the bytes: it holds ``{"$blob": "<name>"}`` where the
data belongs. This module stores each blob as a private file in the device's blob folder and swaps every reference for a
descriptor (name, mime type, size, sha256 and the ABSOLUTE PATH on this device), so the result frame stays small and a
picture cannot end up in a model prompt by accident. The backend moves the bytes with the transfer service.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# The limits of plugin_registry/interface/c/pai_plugin_abi.h (a registry test keeps both in step).
MAX_BLOBS_PER_RESULT = 4
MAX_BLOB_BYTES = 8 * 1024 * 1024
MAX_RESULT_BLOB_BYTES = 16 * 1024 * 1024
MAX_RESULT_JSON_BYTES = 4 * 1024 * 1024

BLOB_REF_KEY = "$blob"
DESCRIPTOR_KEY = (
    "blob"  # the descriptor that replaces a reference: {"blob": name, "mime_type", "size", "sha256", "path"}
)
BLOB_NAME = re.compile(r"[a-z0-9_]{1,32}")
MIME_TYPE = re.compile(r"[a-z0-9][a-z0-9.+-]{0,60}/[a-z0-9][a-z0-9.+-]{0,60}")
STORE_MAX_AGE_SECONDS = 24 * 3600
STORE_MAX_BYTES = 256 * 1024 * 1024
STORE_DIR_NAME = "blobs"

_EXTENSIONS = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
    "audio/wav": "wav",
    "audio/mpeg": "mp3",
    "video/mp4": "mp4",
    "text/plain": "txt",
    "application/json": "json",
    "application/pdf": "pdf",
}

_send_roots: list[str] = []


def blob_send_roots() -> list[str]:
    """The blob folders of this process, which the transfer service may read from (a plugin's own output)."""
    return list(_send_roots)


def is_blob_file(path: str) -> bool:
    """True when ``path`` is a blob file this agent stored (a regular ``blob_*`` file directly in a blob folder).

    Symlinks are resolved first, so a link planted in the folder cannot lead anywhere else."""
    try:
        real = Path(path).expanduser().resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    if not real.is_file() or not real.name.startswith("blob_"):
        return False
    return any(real.parent == Path(root).resolve() for root in _send_roots)


class BlobError(Exception):
    """A result that breaks the blob rules. ``code`` is the contract error code (``blob_too_large``, ...)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class RawBlob:
    """One blob as the plugin returned it (already copied out of the plugin's memory)."""

    name: str
    mime_type: str
    data: bytes


def check_blobs(blobs: Sequence[RawBlob]) -> None:
    """Refuse a result that is over the caps or names a blob badly. Raises BlobError."""
    if len(blobs) > MAX_BLOBS_PER_RESULT:
        raise BlobError("blob_too_large", f"A result may carry at most {MAX_BLOBS_PER_RESULT} blobs")
    seen: set[str] = set()
    total = 0
    for b in blobs:
        total += len(b.data)
        if len(b.data) > MAX_BLOB_BYTES or total > MAX_RESULT_BLOB_BYTES:
            raise BlobError(
                "blob_too_large",
                f"The data is bigger than the {MAX_BLOB_BYTES // (1024 * 1024)} MiB a result may carry",
            )
        if not BLOB_NAME.fullmatch(b.name) or b.name in seen:
            raise BlobError("device_error", f"The plugin returned a bad or repeated blob name: {b.name!r}")
        seen.add(b.name)


class BlobStore:
    """A private, bounded folder of blob files (0600; files older than 24 h and anything over 256 MiB are removed)."""

    def __init__(self, root: Path, *, max_age: float = STORE_MAX_AGE_SECONDS, max_bytes: int = STORE_MAX_BYTES) -> None:
        self.root = Path(root)
        self.max_age = max_age
        self.max_bytes = max_bytes
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        if str(self.root) not in _send_roots:
            _send_roots.append(str(self.root))
        self.prune()

    def put(self, blob: RawBlob) -> dict[str, Any]:
        """Write one blob and return the descriptor that replaces its reference in the result."""
        mime = blob.mime_type.lower() if MIME_TYPE.fullmatch(blob.mime_type.lower()) else "application/octet-stream"
        path = self.root / f"blob_{secrets.token_hex(8)}.{_EXTENSIONS.get(mime, 'bin')}"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(blob.data)
        return {
            DESCRIPTOR_KEY: blob.name,
            "mime_type": mime,
            "size": len(blob.data),
            "sha256": hashlib.sha256(blob.data).hexdigest(),
            "path": str(path),
        }

    def attach(self, result: Any, blobs: Sequence[RawBlob]) -> Any:
        """Store ``blobs`` and replace every ``{"$blob": name}`` in ``result`` by its descriptor.

        Raises BlobError for an over-cap result or a reference to a blob that was not returned."""
        check_blobs(blobs)
        if not blobs:
            return replace_refs(result, {})
        self.prune()
        stored = [self.put(b) for b in blobs]
        return replace_refs(result, {d[DESCRIPTOR_KEY]: d for d in stored})

    def prune(self) -> None:
        """Delete expired files, then the oldest ones while the folder is over its size limit."""
        now = time.time()
        files = []
        for p in self.root.glob("blob_*"):
            try:
                st = p.stat()
            except OSError:
                continue
            if now - st.st_mtime > self.max_age:
                p.unlink(missing_ok=True)
            else:
                files.append((st.st_mtime, st.st_size, p))
        total = sum(size for _, size, _ in files)
        for _, size, p in sorted(files):
            if total <= self.max_bytes:
                break
            p.unlink(missing_ok=True)
            total -= size


def replace_refs(value: Any, descriptors: dict[str, dict[str, Any]]) -> Any:
    """A copy of ``value`` with every ``{"$blob": name}`` replaced by ``descriptors[name]``.

    A reference to a name that is not in ``descriptors`` raises BlobError (a plugin bug, never passed on)."""
    if isinstance(value, dict):
        if len(value) == 1 and isinstance(value.get(BLOB_REF_KEY), str):
            name = value[BLOB_REF_KEY]
            if name not in descriptors:
                raise BlobError("device_error", f"The result refers to a blob that was not attached: {name!r}")
            return dict(descriptors[name])
        return {k: replace_refs(v, descriptors) for k, v in value.items()}
    if isinstance(value, list):
        return [replace_refs(v, descriptors) for v in value]
    return value
